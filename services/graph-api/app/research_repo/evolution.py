"""Evolution campaign lifecycle and bundle export methods."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.admission import (
    decide_admission,
    make_admission_replay_input,
)
from app.analysis_versions import canonical_json
from app.candidate_verification import (
    CandidateCheckResult,
)
from app.episodes import workspace_group_id
from app.evolution import (
    EvolutionCampaign,
    EvolutionEvaluation,
    MetricSample,
    freeze_finalists,
    make_confirmation_evaluation,
    make_evaluation,
    record_confirmation,
    reserve_generation,
    select_parents,
    settle_generation,
    start_campaign,
    stop_campaign,
)
from app.observability import emit_event
from app.problem_spec import (
    ProblemSpecSnapshot,
)
from app.research_case import (
    ResearchCaseReceipt,
    quality_summary,
)
from app.research_case_worker import SEEDS as RESEARCH_CASE_SEEDS
from app.research_compiler import (
    CompileContext,
    CompiledCandidate,
    TransformationActivity,
)
from app.research_lock import lock_research_workspace
from app.research_repo.base import ResearchBaseMixin
from app.research_repo.errors import (
    IdempotencyConflictError,
    ResearchAuthorizationError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)

logger = logging.getLogger(__name__)


class EvolutionMixin:
    @staticmethod
    def _validate_evolution_write(actor_id: str, idempotency_key: str) -> None:
        if not actor_id.strip() or len(actor_id) > 200 or not actor_id.isascii():
            raise ResearchAuthorizationError("A bounded trusted actor identity is required.")
        if (
            not idempotency_key
            or len(idempotency_key) > 200
            or not idempotency_key.isascii()
        ):
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")

    async def start_evolution_campaign(
        self,
        *,
        workspace_id: str,
        spec_id: str,
        actor_id: str,
        idempotency_key: str,
    ) -> tuple[EvolutionCampaign, bool]:
        """Create the one immutable-spec evolution stream; never restart existing state."""
        self._validate_evolution_write(actor_id, idempotency_key)
        group_id = workspace_group_id(workspace_id)
        intent_hash = self._stable_hash([workspace_id, spec_id, actor_id])
        receipt_key = (
            f"{group_id}:evolution-start:"
            f"{hashlib.sha256(idempotency_key.encode('ascii')).hexdigest()}"
        )

        if self.driver is None:
            receipt = self._mem_idemp.get(receipt_key)
            if receipt is not None:
                if receipt["intent_hash"] != intent_hash:
                    raise IdempotencyConflictError(
                        "Evolution start retry key conflicts with prior content."
                    )
                return EvolutionCampaign.model_validate_json(receipt["payload"]), True
            spec_record = self._mem_specs.get(spec_id)
            if spec_record is None or spec_record["group_id"] != group_id:
                raise ResearchReferenceNotFoundError(
                    "ProblemSpec was not found in this workspace."
                )
            spec = ProblemSpecSnapshot.model_validate_json(spec_record["payload"])
            expected = start_campaign(spec, actor_id=actor_id)
            existing = self._mem_evolutions.get(expected.evolution_id)
            if existing is not None and existing["group_id"] != group_id:
                raise ResearchAuthorizationError(
                    "Evolution campaign belongs to another workspace."
                )
            campaign = (
                EvolutionCampaign.model_validate_json(existing["payload"])
                if existing is not None
                else expected
            )
            payload = canonical_json(campaign.model_dump(mode="json"))
            if existing is None:
                self._mem_evolutions[campaign.evolution_id] = {
                    "group_id": group_id,
                    "workspace_id": workspace_id,
                    "spec_id": spec_id,
                    "payload": payload,
                    "revision": 0,
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            self._mem_idemp[receipt_key] = {
                "intent_hash": intent_hash,
                "payload": payload,
            }
            return campaign, existing is not None

        async with self.driver.session(database=self.database) as session:
            campaign, replayed = await session.execute_write(
                self._tx_start_evolution_campaign,
                group_id,
                workspace_id,
                spec_id,
                actor_id,
                receipt_key,
                intent_hash,
            )
        emit_event(
            "evolution_campaign_transition",
            workspace_id=workspace_id,
            evolution_id=campaign.evolution_id,
            spec_id=campaign.spec.spec_id,
            campaign_id=campaign.spec.campaign_id,
            phase="started",
            generation=campaign.generation,
            status=campaign.status,
            winner_ids=list(campaign.winner_ids),
            finalist_count=len(campaign.finalist_ids),
            replayed=replayed,
        )
        return campaign, replayed

    @staticmethod
    async def _tx_start_evolution_campaign(
        tx,
        group_id: str,
        workspace_id: str,
        spec_id: str,
        actor_id: str,
        receipt_key: str,
        intent_hash: str,
    ) -> tuple[EvolutionCampaign, bool]:
        await lock_research_workspace(tx, group_id)
        receipt = await ResearchBaseMixin._read_create_receipt(
            tx, receipt_key, group_id, intent_hash
        )
        if receipt is not None:
            return EvolutionCampaign.model_validate_json(receipt), True
        result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id,group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=spec_id,
            group=group_id,
        )
        row = await result.single()
        if row is None:
            raise ResearchReferenceNotFoundError(
                "ProblemSpec was not found in this workspace."
            )
        spec = ProblemSpecSnapshot.model_validate_json(row["payload"])
        expected = start_campaign(spec, actor_id=actor_id)
        existing_result = await tx.run(
            "MATCH (e:EvolutionCampaign {evolution_id:$evolution_id}) "
            "RETURN e.group_id AS group_id,e.payload AS payload LIMIT 1",
            evolution_id=expected.evolution_id,
        )
        existing = await existing_result.single()
        reused = existing is not None
        if existing is not None:
            if existing["group_id"] != group_id:
                raise ResearchAuthorizationError(
                    "Evolution campaign belongs to another workspace."
                )
            campaign = EvolutionCampaign.model_validate_json(existing["payload"])
        else:
            campaign = expected
            payload = canonical_json(campaign.model_dump(mode="json"))
            await tx.run(
                "MATCH (s:ProblemSpec {spec_id:$spec_id,group_id:$group}) "
                "CREATE (e:EvolutionCampaign {evolution_id:$evolution_id,group_id:$group,"
                "workspace_id:$workspace_id,spec_id:$spec_id,payload:$payload,revision:0,"
                "updated_at:$updated_at}) CREATE (s)-[:HAS_EVOLUTION]->(e)",
                spec_id=spec_id,
                group=group_id,
                workspace_id=workspace_id,
                evolution_id=campaign.evolution_id,
                payload=payload,
                updated_at=datetime.now(UTC).isoformat(),
            )
        payload = canonical_json(campaign.model_dump(mode="json"))
        await ResearchBaseMixin._save_create_receipt(
            tx, receipt_key, group_id, intent_hash, payload
        )
        return campaign, reused

    async def get_evolution_campaign(
        self, *, workspace_id: str, evolution_id: str
    ) -> EvolutionCampaign | None:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            record = self._mem_evolutions.get(evolution_id)
            if record is None or record["group_id"] != group_id:
                return None
            return EvolutionCampaign.model_validate_json(record["payload"])
        result = await self.driver.execute_query(
            "MATCH (e:EvolutionCampaign {evolution_id:$evolution_id,group_id:$group}) "
            "RETURN e.payload AS payload LIMIT 1",
            evolution_id=evolution_id,
            group=group_id,
            database_=self.database,
        )
        if not result.records:
            return None
        return EvolutionCampaign.model_validate_json(result.records[0]["payload"])

    async def list_evolution_campaigns(
        self, *, workspace_id: str, limit: int = 20, offset: int = 0
    ) -> tuple[list[EvolutionCampaign], int]:
        group_id = workspace_group_id(workspace_id)
        limit, offset = min(max(limit, 1), 50), max(offset, 0)
        if self.driver is None:
            records = sorted(
                (
                    item
                    for item in self._mem_evolutions.values()
                    if item["group_id"] == group_id
                ),
                key=lambda item: item["updated_at"],
                reverse=True,
            )
            return (
                [
                    EvolutionCampaign.model_validate_json(item["payload"])
                    for item in records[offset : offset + limit]
                ],
                len(records),
            )
        result = await self.driver.execute_query(
            "MATCH (e:EvolutionCampaign {group_id:$group}) "
            "WITH e ORDER BY e.updated_at DESC,e.evolution_id DESC "
            "WITH collect(e.payload) AS payloads "
            "RETURN payloads[$offset..$stop] AS page,size(payloads) AS total",
            group=group_id,
            offset=offset,
            stop=offset + limit,
            database_=self.database,
        )
        row = result.records[0]
        return (
            [EvolutionCampaign.model_validate_json(item) for item in row["page"]],
            int(row["total"]),
        )

    async def _mutate_evolution_campaign(
        self,
        *,
        workspace_id: str,
        evolution_id: str,
        actor_id: str,
        idempotency_key: str,
        operation: str,
        intent: object,
        mutate: Callable[[EvolutionCampaign], EvolutionCampaign],
        validate: Callable[[Any], Awaitable[None]] | None = None,
    ) -> tuple[EvolutionCampaign, bool]:
        self._validate_evolution_write(actor_id, idempotency_key)
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode("ascii")).hexdigest()
        receipt_key = f"{group_id}:evolution:{evolution_id}:{operation}:{key_hash}"
        intent_hash = self._stable_hash([workspace_id, evolution_id, actor_id, operation, intent])

        if self.driver is None:
            if validate is not None:
                raise ResearchStoreError("Evidence-backed evolution requires durable storage.")
            receipt = self._mem_idemp.get(receipt_key)
            if receipt is not None:
                if receipt["intent_hash"] != intent_hash:
                    raise IdempotencyConflictError(
                        "Evolution retry key conflicts with prior content."
                    )
                return EvolutionCampaign.model_validate_json(receipt["payload"]), True
            record = self._mem_evolutions.get(evolution_id)
            if record is None or record["group_id"] != group_id:
                raise ResearchReferenceNotFoundError(
                    "Evolution campaign was not found in this workspace."
                )
            campaign = mutate(EvolutionCampaign.model_validate_json(record["payload"]))
            payload = canonical_json(campaign.model_dump(mode="json"))
            record.update(
                payload=payload,
                revision=int(record["revision"]) + 1,
                updated_at=datetime.now(UTC).isoformat(),
            )
            self._mem_idemp[receipt_key] = {
                "intent_hash": intent_hash,
                "payload": payload,
            }
            return campaign, False

        async def write(tx):
            await lock_research_workspace(tx, group_id)
            receipt = await self._read_create_receipt(
                tx, receipt_key, group_id, intent_hash
            )
            if receipt is not None:
                return EvolutionCampaign.model_validate_json(receipt), True
            if validate is not None:
                await validate(tx)
            result = await tx.run(
                "MATCH (e:EvolutionCampaign {evolution_id:$evolution_id,group_id:$group}) "
                "RETURN e.payload AS payload,e.revision AS revision LIMIT 1",
                evolution_id=evolution_id,
                group=group_id,
            )
            row = await result.single()
            if row is None:
                raise ResearchReferenceNotFoundError(
                    "Evolution campaign was not found in this workspace."
                )
            campaign = mutate(EvolutionCampaign.model_validate_json(row["payload"]))
            payload = canonical_json(campaign.model_dump(mode="json"))
            update = await tx.run(
                "MATCH (e:EvolutionCampaign {evolution_id:$evolution_id,group_id:$group,"
                "revision:$revision}) SET e.payload=$payload,e.revision=$revision+1,"
                "e.updated_at=$updated_at RETURN e.revision AS revision",
                evolution_id=evolution_id,
                group=group_id,
                revision=int(row["revision"]),
                payload=payload,
                updated_at=datetime.now(UTC).isoformat(),
            )
            if await update.single() is None:
                raise ResearchStoreError("Evolution campaign changed concurrently.")
            await self._save_create_receipt(
                tx, receipt_key, group_id, intent_hash, payload
            )
            return campaign, False

        async with self.driver.session(database=self.database) as session:
            campaign, replayed = await session.execute_write(write)
        emit_event(
            "evolution_campaign_transition",
            workspace_id=workspace_id,
            evolution_id=campaign.evolution_id,
            spec_id=campaign.spec.spec_id,
            campaign_id=campaign.spec.campaign_id,
            phase=operation,
            generation=campaign.generation,
            status=campaign.status,
            winner_ids=list(campaign.winner_ids),
            finalist_count=len(campaign.finalist_ids),
            replayed=replayed,
        )
        return campaign, replayed

    async def reserve_evolution_generation(
        self,
        *,
        workspace_id: str,
        evolution_id: str,
        candidate_slots: int,
        compute_reserved: float,
        actor_id: str,
        idempotency_key: str,
        request_context: object = None,
    ) -> tuple[EvolutionCampaign, bool]:
        return await self._mutate_evolution_campaign(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            operation="reserve",
            intent=[candidate_slots, compute_reserved] if request_context is None else (
                [candidate_slots, compute_reserved, request_context]
            ),
            mutate=lambda campaign: reserve_generation(
                campaign,
                candidate_slots=candidate_slots,
                compute_reserved=compute_reserved,
                actor_id=actor_id,
            ),
        )

    async def select_evolution_parents(
        self,
        *,
        workspace_id: str,
        evolution_id: str,
        count: int,
        seed: int,
        actor_id: str,
        idempotency_key: str,
    ) -> tuple[EvolutionCampaign, bool]:
        return await self._mutate_evolution_campaign(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            operation="select",
            intent=[count, seed],
            mutate=lambda campaign: select_parents(
                campaign,
                count=count,
                seed=seed,
                actor_id=actor_id,
            )[0],
        )

    async def freeze_evolution_finalists(
        self,
        *,
        workspace_id: str,
        evolution_id: str,
        finalist_ids: tuple[str, ...],
        actor_id: str,
        idempotency_key: str,
    ) -> tuple[EvolutionCampaign, bool]:
        return await self._mutate_evolution_campaign(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            operation="freeze-finalists",
            intent=finalist_ids,
            mutate=lambda campaign: freeze_finalists(
                campaign, finalist_ids, actor_id=actor_id
            ),
        )

    async def stop_evolution_campaign(
        self,
        *,
        workspace_id: str,
        evolution_id: str,
        actor_id: str,
        idempotency_key: str,
    ) -> tuple[EvolutionCampaign, bool]:
        return await self._mutate_evolution_campaign(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            operation="stop",
            intent=[],
            mutate=lambda campaign: stop_campaign(campaign, actor_id=actor_id),
        )

    async def settle_evolution_from_results(
        self, *, workspace_id: str, evolution_id: str, reservation_id: str | None,
        candidate_results: tuple[tuple[str, str], ...], actor_id: str, idempotency_key: str,
        search_parent_ids: tuple[str, ...] = (), confirmation: bool = False,
    ) -> tuple[EvolutionCampaign, bool]:
        """Resolve every metric and gate inside the same transaction as campaign settlement."""
        evaluations: list[EvolutionEvaluation] = []
        candidates: list[CompiledCandidate] = []
        group = workspace_group_id(workspace_id)

        async def validate(tx):
            evaluations.clear()
            candidates.clear()
            campaign_row = await (await tx.run(
                "MATCH (e:EvolutionCampaign {evolution_id:$id,group_id:$group}) "
                "RETURN e.payload AS payload", id=evolution_id, group=group,
            )).single()
            if campaign_row is None:
                raise ResearchReferenceNotFoundError("Evolution campaign was not found.")
            campaign = EvolutionCampaign.model_validate_json(campaign_row["payload"])
            if search_parent_ids:
                selection = campaign.selections[-1] if campaign.selections else None
                if selection is None or selection.candidate_ids != search_parent_ids:
                    raise ResearchValidationError("Search parents must be the persisted selection.")
            for candidate_id, result_id in candidate_results:
                candidate, spec, _ = await self._tx_prepare_candidate_numerical_fixture(
                    tx, group, workspace_id, candidate_id, RESEARCH_CASE_SEEDS[0],
                )
                if spec.content_hash != campaign.spec.content_hash:
                    raise ResearchValidationError("Candidate is outside the frozen campaign.")
                row = await (await tx.run(
                    "MATCH (c:ResearchCandidate {candidate_id:$id,group_id:$group})-"
                    "[:HAS_CANDIDATE_CHECK]->(k:ResearchCandidateCheck {group_id:$group}) "
                    "RETURN k.payload AS payload ORDER BY k.created_at DESC LIMIT 1",
                    id=candidate_id, group=group,
                )).single()
                check = CandidateCheckResult.model_validate_json(row["payload"]) if row else None
                context = await self._tx_protocol_admission_context(
                    tx, group, candidate, spec, check,
                    result_id=None if confirmation else result_id,
                    mapping_freshness="current", mapping_usable=True,
                )
                if context is None:
                    raise ResearchValidationError("Scoped search evidence is missing.")
                result_row = await (await tx.run(
                    "MATCH (c:ResearchCandidate {candidate_id:$candidate,group_id:$group})-"
                    "[:HAS_EXPERIMENT_RESULT]->(r:ResearchExperimentResult "
                    "{result_id:$result,group_id:$group}) RETURN r.payload AS payload",
                    candidate=candidate_id, result=result_id, group=group,
                )).single()
                if result_row is None:
                    raise ResearchReferenceNotFoundError("Evaluation result was not found.")
                result = ResearchCaseReceipt.model_validate_json(result_row["payload"])
                role = "holdout" if confirmation else "search"
                if result.evaluation_role != role or (
                    result.evolution_id not in {None, evolution_id}
                ) or (confirmation and result.evolution_id != evolution_id):
                    raise ResearchValidationError("Result cannot be used in this campaign phase.")
                # Resolve and validate the exact result binding, even when selection
                # uses the latest search receipt for the current human-scope gate.
                await self._tx_protocol_admission_context(
                    tx, group, candidate, spec, check, result_id=result_id,
                    mapping_freshness="current", mapping_usable=True,
                )
                decision = decide_admission(
                    context, action="can_enter_parent_pool", actor_id=actor_id,
                )
                replay_input = make_admission_replay_input(context, decision)
                await tx.run(
                    "MATCH (c:ResearchCandidate {candidate_id:$candidate,group_id:$group}) "
                    "MERGE (d:ResearchAdmissionDecision {decision_id:$id,group_id:$group}) "
                    "ON CREATE SET d.workspace_id=$workspace,d.candidate_id=$candidate,"
                    "d.policy_version=$policy,d.payload=$payload,d.replay_input_payload=$input,"
                    "d.created_at=$created MERGE (c)-[:HAS_ADMISSION_DECISION]->(d)",
                    candidate=candidate_id, group=group, id=decision.decision_id,
                    workspace=workspace_id, policy=decision.policy_version,
                    payload=canonical_json(decision.model_dump(mode="json")),
                    input=canonical_json(replay_input.model_dump(mode="json")),
                    created=decision.decided_at.isoformat(),
                )
                eligible = decision.allowed and result.quality_constraints_met
                cost = float(result.search_cost["wall_time_ms"]) / 1000
                metric = spec.definition.metrics
                if len(metric) != 1 or metric[0].name != result.primary_metric:
                    raise ResearchValidationError(
                        "The registered pilot supports its frozen metric only."
                    )
                metrics = (MetricSample(
                    name=metric[0].name, unit=metric[0].unit, direction=metric[0].direction,
                    value=quality_summary(result.trials, role)[0],
                ),) if eligible else ()
                refs = (result.result_id, *decision.input_result_ids)
                if confirmation and eligible:
                    evaluation = make_confirmation_evaluation(
                        candidate, spec=spec, metrics=metrics, result_ids=refs,
                        compute_cost=cost, admission=decision,
                    )
                else:
                    outcome = "eligible" if eligible else "invalid"
                    if any(item.outcome == "timeout" for item in result.trials):
                        outcome = "timeout"
                    elif any(item.outcome == "error" for item in result.trials):
                        outcome = "infrastructure_error"
                    evaluation = make_evaluation(
                        candidate, spec=spec, outcome=outcome, metrics=metrics,
                        result_ids=refs, compute_cost=cost, admission=decision,
                        failure_reason=None if eligible else (
                            "protocol_quality_or_current_admission_not_supported"
                        ), search_parent_ids=search_parent_ids,
                    )
                    if confirmation:
                        payload = evaluation.model_dump(mode="json", exclude={"evaluation_id"})
                        if not evaluation.search_parent_ids:
                            payload.pop("search_parent_ids", None)
                        payload["data_role"] = "holdout"
                        evaluation = EvolutionEvaluation(
                            evaluation_id="eev_" + self._stable_hash(payload)[:32], **payload,
                        )
                evaluations.append(evaluation)
                candidates.append(candidate)
                for parent_id in search_parent_ids:
                    await tx.run(
                        "MATCH (c:ResearchCandidate {candidate_id:$child,group_id:$group}) "
                        "MATCH (p:ResearchCandidate {candidate_id:$parent,group_id:$group}) "
                        "MERGE (c)-[:EVOLVED_FROM {evolution_id:$evolution}]->(p)",
                        child=candidate_id, parent=parent_id, group=group, evolution=evolution_id,
                    )

        return await self._mutate_evolution_campaign(
            workspace_id=workspace_id, evolution_id=evolution_id, actor_id=actor_id,
            idempotency_key=idempotency_key, operation="confirm" if confirmation else "settle",
            intent=[reservation_id, candidate_results, search_parent_ids], validate=validate,
            mutate=lambda campaign: record_confirmation(
                campaign, tuple(evaluations), actor_id=actor_id,
            ) if confirmation else settle_generation(
                campaign, reservation_id=reservation_id, evaluations=tuple(evaluations),
                resolved_candidates=tuple(candidates), actor_id=actor_id,
            ),
        )

    async def evolution_candidate_context(self, *, workspace_id: str, candidate_id: str):
        candidate, spec, parent = await self.prepare_registered_research_case(
            workspace_id=workspace_id, candidate_id=candidate_id,
        )
        rows, _, _ = await self.driver.execute_query(
            "MATCH (a:TransformationActivity {group_id:$group})-[:PRODUCED]->"
            "(c:ResearchCandidate {candidate_id:$id,group_id:$group}) "
            "RETURN a.payload AS payload ORDER BY a.created_at DESC LIMIT 1",
            id=candidate_id, group=workspace_group_id(workspace_id), database_=self.database,
        )
        if not rows:
            raise ResearchReferenceNotFoundError("Candidate compiler context is missing.")
        activity = TransformationActivity.model_validate_json(rows[0]["payload"])
        if activity.compiler_context_json is None:
            raise ResearchValidationError("Evolution requires a versioned compiler context.")
        return candidate, spec, parent, CompileContext.model_validate_json(
            activity.compiler_context_json
        )

    async def export_evolution_bundle(self, *, workspace_id: str, evolution_id: str):
        from app.evolution_replay import make_evolution_bundle

        campaign = await self.get_evolution_campaign(
            workspace_id=workspace_id, evolution_id=evolution_id,
        )
        if campaign is None:
            raise ResearchReferenceNotFoundError("Evolution campaign was not found.")
        ids = sorted({e.candidate_id for e in campaign.evaluations})
        if not ids or len(ids) > 32:
            raise ResearchValidationError("Pilot replay needs 1–32 evaluated candidates.")
        bundles = []
        for candidate_id in ids:
            rows, _, _ = await self.driver.execute_query(
                "MATCH (a:TransformationActivity {group_id:$group})-[:PRODUCED]->"
                "(c:ResearchCandidate {candidate_id:$id,group_id:$group}) "
                "RETURN a.activity_id AS id ORDER BY a.created_at DESC LIMIT 1",
                group=workspace_group_id(workspace_id), id=candidate_id, database_=self.database,
            )
            if not rows:
                raise ResearchStoreError("Evolution compiler activity is missing.")
            bundles.append(await self.export_compiler_replay_bundle(
                workspace_id=workspace_id, candidate_id=candidate_id, activity_id=rows[0]["id"],
            ))
        return make_evolution_bundle(campaign, bundles)
