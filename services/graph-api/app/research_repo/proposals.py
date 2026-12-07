"""Research proposal drafting, recording, listing, and human review."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.analysis_versions import canonical_json
from app.episodes import workspace_group_id
from app.observability import emit_event
from app.problem_spec import (
    ProblemSpecSnapshot,
)
from app.proposals import (
    ProposalCreateResponse,
    ProposalDraft,
    ProposalReviewCreateRequest,
    ProposalReviewRecord,
    ProposalReviewResponse,
    ResearchProposal,
    _parse_model_output,
    parse_source_span_id,
    validate_model_proposal,
)
from app.research_compiler import (
    CompiledCandidate,
)
from app.research_lock import lock_research_workspace
from app.research_repo.base import ResearchBaseMixin
from app.research_repo.errors import (
    IdempotencyConflictError,
    ProposalGenerationBudgetExceededError,
    ProposalGenerationInProgressError,
    ResearchAuthorizationError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)
from app.transformation_dsl import (
    LowerMixtureToConcatenation,
    MixPositiveFeatureMaps,
    validate_transform,
)

logger = logging.getLogger(__name__)


class ProposalsMixin:
    async def record_proposal(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        output_json: str,
        idempotency_key: str,
    ) -> ProposalCreateResponse:
        """Resolve proposal references and append an untrusted proposal atomically."""
        if self.driver is None:
            raise ResearchStoreError("Proposal persistence requires durable research storage.")
        if not actor_id.strip():
            raise ResearchValidationError("A trusted proposer identity is required.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        group_id = workspace_group_id(workspace_id)
        receipt_key = (
            f"{group_id}:proposal:{actor_id}:{hashlib.sha256(idempotency_key.encode()).hexdigest()}"
        )
        intent_hash = self._stable_hash([workspace_id, actor_id, output_json])
        async with self.driver.session(database=self.database) as session:
            res = await session.execute_write(
                self._tx_record_proposal,
                group_id,
                workspace_id,
                actor_id,
                output_json,
                receipt_key,
                idempotency_key,
                intent_hash,
            )
        emit_event(
            "proposal_recorded",
            workspace_id=workspace_id,
            proposal_id=res.proposal.proposal_id,
            spec_id=res.proposal.problem_spec_id,
            replayed=res.replayed,
        )
        return res

    async def _tx_record_proposal(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        actor_id: str,
        output_json: str,
        receipt_key: str,
        idempotency_key: str,
        intent_hash: str,
    ) -> ProposalCreateResponse:
        await lock_research_workspace(tx, group_id)
        receipt = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
        if receipt is not None:
            saved = json.loads(receipt)
            return ProposalCreateResponse(proposal=saved["proposal"], replayed=True)

        draft = ProposalDraft.model_validate(_parse_model_output(output_json))
        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=draft.problem_spec_id,
            group=group_id,
        )

        spec_row = await spec_result.single()
        if spec_row is None:
            raise ResearchReferenceNotFoundError("ProblemSpec was not found in this workspace.")
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])

        parent_rows_result = await tx.run(
            "UNWIND $ids AS ref_id "
            "OPTIONAL MATCH (c:ResearchCandidate {candidate_id:ref_id, group_id:$group}) "
            "OPTIONAL MATCH (e:Evidence {uuid:ref_id, group_id:$group}) "
            "RETURN ref_id,c.payload AS candidate_payload,e.kind AS evidence_kind,"
            "e.payload AS evidence_payload",
            ids=list(draft.parent_ids),
            group=group_id,
        )
        parent_rows = [row async for row in parent_rows_result]
        resolved_parent_kinds: dict[str, str] = {}
        resolved_parent_candidates: dict[str, CompiledCandidate] = {}
        for row in parent_rows:
            parent_id = str(row["ref_id"])
            if row["candidate_payload"] is not None:
                parent = CompiledCandidate.model_validate_json(row["candidate_payload"])
                if (
                    parent.problem_spec_id != spec.spec_id
                    or parent.problem_spec_hash != spec.content_hash
                    or parent.workspace_id != workspace_id
                ):
                    raise ResearchValidationError("Proposal candidate parent uses another spec.")
                resolved_parent_kinds[parent_id] = "candidate"
                resolved_parent_candidates[parent_id] = parent
            elif row["evidence_payload"] is not None and row["evidence_kind"] == "Equation":
                resolved_parent_kinds[parent_id] = "equation"
            else:
                raise ResearchReferenceNotFoundError(
                    "Proposal parent was not found as a candidate or equation in this workspace."
                )
        if len(resolved_parent_kinds) != len(draft.parent_ids):
            raise ResearchReferenceNotFoundError("Proposal parent references are not unique.")

        source_spans = [
            {
                "id": span_id,
                "entity_id": parse_source_span_id(span_id)[0],
                "anchor": parse_source_span_id(span_id)[1],
            }
            for span_id in draft.source_span_ids
        ]
        span_result = await tx.run(
            "UNWIND $spans AS span "
            "MATCH (e:Evidence {uuid:span.entity_id, group_id:$group}) "
            "WHERE e.kind IN ['Section','Equation'] "
            "RETURN span.id AS span_id,e.uuid AS entity_id,e.kind AS evidence_kind,"
            "e.payload AS payload",
            spans=source_spans,
            group=group_id,
        )
        resolved_spans: dict[str, str] = {}
        source_equation_ids: set[str] = set()
        async for row in span_result:
            payload = self._payload_object(str(row["payload"]), label="proposal source")
            span_id = str(row["span_id"])
            _entity_id, expected_anchor = parse_source_span_id(span_id)
            if (
                payload.get("anchor_is_source") is False
                or payload.get("anchor") != expected_anchor
                or str(row["entity_id"]) != _entity_id
            ):
                raise ResearchValidationError("Proposal source span is not a current HTML anchor.")
            resolved_spans[span_id] = _entity_id
            if row["evidence_kind"] == "Equation":
                source_equation_ids.add(_entity_id)
        if len(resolved_spans) != len(draft.source_span_ids):
            raise ResearchReferenceNotFoundError(
                "Proposal source span was not found in this workspace."
            )

        transform, _manifest = validate_transform(
            draft.transform, spec.definition.allowed_transforms
        )
        if transform.target_node_id not in resolved_parent_kinds:
            raise ResearchValidationError("Proposal transform target must be one of its parents.")
        if isinstance(transform, MixPositiveFeatureMaps):
            symbol_ids = (transform.bindings.left, transform.bindings.right)
            symbol_result = await tx.run(
                "UNWIND $symbol_ids AS symbol_id "
                "MATCH (s:Evidence {uuid:symbol_id,group_id:$group,kind:'Symbol'}) "
                "MATCH (e:Evidence {group_id:$group,kind:'Equation'})-"
                "[:EVIDENCE_RELATION {group_id:$group}]->(s) "
                "RETURN symbol_id,collect(DISTINCT e.uuid) AS equations",
                symbol_ids=list(symbol_ids),
                group=group_id,
            )
            symbol_owners = {
                str(row["symbol_id"]): set(map(str, row["equations"]))
                async for row in symbol_result
            }
            resolved_binding_equations: list[str] = []
            for symbol_id in symbol_ids:
                owners = symbol_owners.get(symbol_id, set()) & source_equation_ids
                if not owners:
                    raise ResearchReferenceNotFoundError(
                        "Proposal feature-map binding was not found in its source spans."
                    )
                if len(owners) != 1:
                    raise ResearchValidationError(
                        "Proposal feature-map binding has ambiguous source ownership."
                    )
                if not owners <= set(draft.parent_ids):
                    raise ResearchValidationError(
                        "Proposal feature-map binding is not one of its declared parents."
                    )
                resolved_binding_equations.append(next(iter(owners)))
            if resolved_binding_equations[0] == resolved_binding_equations[1]:
                raise ResearchValidationError("Proposal feature-map bindings must be distinct.")
        elif isinstance(transform, LowerMixtureToConcatenation):
            mixture = resolved_parent_candidates.get(transform.bindings.mixture)
            if (
                mixture is None
                or mixture.operator != "mix_positive_feature_maps"
                or transform.target_node_id != mixture.candidate_id
            ):
                raise ResearchValidationError(
                    "Proposal lowering must target its registered mixture candidate."
                )
            required_source_ids = {
                ref.entity_id.split(":", maxsplit=1)[0]
                for ref in mixture.parents
                if not ref.entity_id.startswith("cand_")
            }
            if not required_source_ids <= source_equation_ids:
                raise ResearchValidationError(
                    "Proposal lowering is missing a source span from its mixture lineage."
                )
        proposal = validate_model_proposal(
            output_json,
            workspace_id=workspace_id,
            spec=spec,
            allowed_parent_ids=frozenset(resolved_parent_kinds),
            allowed_source_span_ids=frozenset(resolved_spans),
            allowed_target_node_ids=frozenset(resolved_parent_kinds),
        )
        payload = canonical_json(proposal.model_dump(mode="json"))
        now = datetime.now(UTC).isoformat()
        saved_result = await tx.run(
            "MERGE (p:ResearchProposal {proposal_id:$proposal_id}) "
            "ON CREATE SET p.group_id=$group,p.workspace_id=$workspace,"
            "p.problem_spec_id=$spec_id,p.content_hash=$content_hash,p.payload=$payload,"
            "p.created_by=$actor_id,p.created_at=$created_at "
            "RETURN p.group_id AS group_id,p.payload AS payload",
            proposal_id=proposal.proposal_id,
            group=group_id,
            workspace=workspace_id,
            spec_id=spec.spec_id,
            content_hash=proposal.content_hash,
            payload=payload,
            actor_id=actor_id,
            created_at=now,
        )
        saved_row = await saved_result.single(strict=True)
        if saved_row["group_id"] != group_id or saved_row["payload"] != payload:
            raise IdempotencyConflictError("Proposal identity conflicts with immutable content.")

        link_result = await tx.run(
            "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
            "MATCH (s:ProblemSpec {spec_id:$spec_id,group_id:$group}) "
            "MERGE (p)-[:PROPOSED_FOR]->(s) RETURN p.proposal_id AS proposal_id",
            proposal_id=proposal.proposal_id,
            spec_id=spec.spec_id,
            group=group_id,
        )
        if await link_result.single() is None:
            raise ResearchReferenceNotFoundError("Proposal ProblemSpec disappeared during write.")

        for parent_id, kind in resolved_parent_kinds.items():
            if kind == "candidate":
                query = (
                    "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                    "MATCH (r:ResearchCandidate {candidate_id:$parent_id,group_id:$group}) "
                    "MERGE (p)-[:PROPOSED_FROM_CANDIDATE]->(r) RETURN r.candidate_id AS id"
                )
            else:
                query = (
                    "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                    "MATCH (r:Evidence {uuid:$parent_id,group_id:$group,kind:'Equation'}) "
                    "MERGE (p)-[:PROPOSED_FROM_EQUATION]->(r) RETURN r.uuid AS id"
                )
            parent_link = await tx.run(
                query,
                proposal_id=proposal.proposal_id,
                parent_id=parent_id,
                group=group_id,
            )
            if await parent_link.single() is None:
                raise ResearchReferenceNotFoundError("Proposal parent disappeared during write.")
        for span_id, entity_id in resolved_spans.items():
            _source_id, anchor = parse_source_span_id(span_id)
            source_link = await tx.run(
                "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                "MATCH (e:Evidence {uuid:$entity_id,group_id:$group}) "
                "MERGE (p)-[:CITES_SOURCE_SPAN {source_span_id:$span_id,anchor:$anchor}]->(e) "
                "RETURN e.uuid AS uuid",
                proposal_id=proposal.proposal_id,
                entity_id=entity_id,
                span_id=span_id,
                anchor=anchor,
                group=group_id,
            )
            if await source_link.single() is None:
                raise ResearchReferenceNotFoundError("Proposal source disappeared during write.")

        response_payload = canonical_json({"proposal": proposal.model_dump(mode="json")})
        await self._save_create_receipt(tx, receipt_key, group_id, intent_hash, response_payload)
        return ProposalCreateResponse(proposal=proposal, replayed=False)

    async def reserve_proposal_generation(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        intent_hash: str,
        reserve_usd: Decimal,
        daily_limit_usd: Decimal,
    ) -> dict[str, Any]:
        """Reserve worst-case provider cost before calling the model; retries never re-spend."""
        if self.driver is None:
            raise ResearchStoreError("Proposal generation requires durable research storage.")
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        operation_key = f"{group_id}:proposal-generation:{actor_id}:{key_hash}"
        async with self.driver.session(database=self.database) as session:
            reservation = await session.execute_write(
                self._tx_reserve_proposal_generation,
                group_id,
                operation_key,
                intent_hash,
                reserve_usd,
                daily_limit_usd,
            )
        emit_event(
            "proposal_spend_transition",
            workspace_id=workspace_id,
            status=reservation["status"],
            reserve_usd=str(reserve_usd),
            replayed=reservation["status"] == "completed",
        )
        return reservation

    @staticmethod
    async def _tx_reserve_proposal_generation(
        tx,
        group_id: str,
        operation_key: str,
        intent_hash: str,
        reserve_usd: Decimal,
        daily_limit_usd: Decimal,
    ) -> dict[str, Any]:
        await lock_research_workspace(tx, group_id)
        result = await tx.run(
            "MATCH (r:ResearchIdempotency {key:$key}) "
            "RETURN r.group_id AS group_id,r.intent_hash AS intent_hash,"
            "r.operation_status AS status,r.operation_payload AS payload LIMIT 1",
            key=operation_key,
        )
        row = await result.single()
        if row is not None:
            if row["group_id"] != group_id or row["intent_hash"] != intent_hash:
                raise IdempotencyConflictError(
                    "Proposal generation key conflicts with prior intent."
                )
            if row["status"] in {"completed", "generated"}:
                return {"status": row["status"], "payload": row["payload"]}
            raise ProposalGenerationInProgressError(
                "Proposal generation for this key is already reserved or failed."
            )

        today = datetime.now(UTC).date().isoformat()
        quota_result = await tx.run(
            "MATCH (q:ResearchProposalQuota {group_id:$group}) "
            "RETURN q.day AS day,q.reserved_usd AS reserved_usd LIMIT 1",
            group=group_id,
        )
        quota = await quota_result.single()
        already_reserved = (
            Decimal(str(quota["reserved_usd"])) if quota and quota["day"] == today else Decimal(0)
        )
        if already_reserved + reserve_usd > daily_limit_usd:
            raise ProposalGenerationBudgetExceededError(
                "Daily proposal generation budget exceeded."
            )
        await (
            await tx.run(
                "MERGE (q:ResearchProposalQuota {group_id:$group}) "
                "SET q.day=$day,q.reserved_usd=$reserved RETURN q.group_id AS group_id",
                group=group_id,
                day=today,
                reserved=str(already_reserved + reserve_usd),
            )
        ).single(strict=True)
        payload = canonical_json({})
        await ResearchBaseMixin._save_create_receipt(
            tx, operation_key, group_id, intent_hash, payload
        )
        await (
            await tx.run(
                "MATCH (r:ResearchIdempotency {key:$key}) "
                "SET r.operation_status='reserved',r.operation_payload=$payload "
                "RETURN r.key AS key",
                key=operation_key,
                payload=payload,
            )
        ).single(strict=True)
        return {"status": "reserved", "payload": None}

    async def save_generated_proposal_draft(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        intent_hash: str,
        output_json: str,
    ) -> None:
        await self._update_proposal_generation_operation(
            workspace_id=workspace_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            intent_hash=intent_hash,
            status="generated",
            payload=output_json,
        )

    async def complete_proposal_generation(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        intent_hash: str,
        response_json: str,
    ) -> None:
        await self._update_proposal_generation_operation(
            workspace_id=workspace_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            intent_hash=intent_hash,
            status="completed",
            payload=response_json,
        )

    async def _update_proposal_generation_operation(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        intent_hash: str,
        status: str,
        payload: str,
    ) -> None:
        if self.driver is None:
            raise ResearchStoreError("Proposal generation requires durable research storage.")
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        operation_key = f"{group_id}:proposal-generation:{actor_id}:{key_hash}"
        async with self.driver.session(database=self.database) as session:
            await session.execute_write(
                self._tx_update_proposal_generation_operation,
                group_id,
                operation_key,
                intent_hash,
                status,
                payload,
            )
        emit_event(
            "proposal_spend_transition",
            workspace_id=workspace_id,
            status=status,
        )

    @staticmethod
    async def _tx_update_proposal_generation_operation(
        tx,
        group_id: str,
        operation_key: str,
        intent_hash: str,
        status: str,
        payload: str,
    ) -> None:
        await lock_research_workspace(tx, group_id)
        result = await tx.run(
            "MATCH (r:ResearchIdempotency {key:$key,group_id:$group,intent_hash:$intent_hash}) "
            "SET r.operation_status=$status,r.operation_payload=$payload RETURN r.key AS key",
            key=operation_key,
            group=group_id,
            intent_hash=intent_hash,
            status=status,
            payload=payload,
        )
        if await result.single() is None:
            raise ResearchStoreError("Proposal generation reservation was lost.")

    async def list_research_proposals(
        self,
        *,
        workspace_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return validated, bounded proposal history for one workspace."""
        if self.driver is None:
            raise ResearchStoreError("Proposal history requires durable research storage.")
        group_id = workspace_group_id(workspace_id)
        limit, offset = max(1, min(limit, 50)), min(max(offset, 0), 100_000)
        async with self.driver.session(database=self.database) as session:
            count_row = await (
                await session.run(
                    "MATCH (p:ResearchProposal {group_id:$group}) RETURN count(p) AS total",
                    group=group_id,
                )
            ).single(strict=True)
            page = await session.run(
                "MATCH (p:ResearchProposal {group_id:$group}) "
                "OPTIONAL MATCH (p)-[:HAS_REVIEW]->"
                "(r:ResearchProposalReview {group_id:$group}) "
                "WITH p,r ORDER BY r.reviewed_at DESC,r.review_id DESC "
                "WITH p,collect(r.payload) AS review_payloads "
                "RETURN p.payload AS payload,p.created_at AS created_at,"
                "review_payloads "
                "ORDER BY p.created_at DESC,p.proposal_id ASC SKIP $offset LIMIT $limit",
                group=group_id,
                offset=offset,
                limit=limit,
            )
            rows = [row async for row in page]

        items: list[dict[str, Any]] = []
        for row in rows:
            proposal = ResearchProposal.model_validate_json(row["payload"])
            if proposal.workspace_id != workspace_id:
                raise ResearchStoreError("Stored proposal has an invalid workspace scope.")
            created_at = row["created_at"]
            if not isinstance(created_at, str) or len(created_at) > 64:
                raise ResearchStoreError("Stored proposal timestamp is invalid.")
            review_payloads = row["review_payloads"] or []
            if len(review_payloads) > 1:
                raise ResearchStoreError("Proposal has conflicting immutable review records.")
            review = (
                ProposalReviewRecord.model_validate_json(review_payloads[0])
                if review_payloads and review_payloads[0] is not None
                else None
            )
            if review is not None and (
                review.workspace_id != workspace_id
                or review.proposal_id != proposal.proposal_id
                or review.proposal_hash != proposal.content_hash
            ):
                raise ResearchStoreError("Stored proposal review has an invalid scope.")
            items.append(
                {
                    "proposal": proposal.model_dump(mode="json"),
                    "created_at": created_at,
                    "review": review.model_dump(mode="json") if review else None,
                }
            )
        return items, int(count_row["total"])

    async def review_research_proposal(
        self,
        *,
        workspace_id: str,
        proposal_id: str,
        reviewer_id: str,
        reviewer_role: str,
        request: ProposalReviewCreateRequest,
        idempotency_key: str,
    ) -> ProposalReviewResponse:
        """Append one human decision; acceptance permits compilation only."""
        if self.driver is None:
            raise ResearchStoreError("Proposal review requires durable research storage.")
        if not reviewer_id.strip() or not reviewer_id.isascii():
            raise ResearchAuthorizationError("A trusted human reviewer is required.")
        if reviewer_role not in {"researcher", "reviewer", "admin"}:
            raise ResearchAuthorizationError("A human reviewer role is required.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode("ascii")).hexdigest()
        actor_hash = hashlib.sha256(reviewer_id.encode("ascii")).hexdigest()
        receipt_key = f"{group_id}:proposal-review:{actor_hash}:{key_hash}"
        intent_hash = self._stable_hash(
            [
                workspace_id,
                proposal_id,
                reviewer_id,
                reviewer_role,
                request.model_dump(mode="json"),
            ]
        )
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(
                self._tx_review_research_proposal,
                group_id,
                workspace_id,
                proposal_id,
                reviewer_id,
                reviewer_role,
                request,
                receipt_key,
                intent_hash,
            )

    @staticmethod
    async def _tx_review_research_proposal(
        tx,
        group_id: str,
        workspace_id: str,
        proposal_id: str,
        reviewer_id: str,
        reviewer_role: str,
        request: ProposalReviewCreateRequest,
        receipt_key: str,
        intent_hash: str,
    ) -> ProposalReviewResponse:
        await lock_research_workspace(tx, group_id)
        receipt = await ResearchBaseMixin._read_create_receipt(
            tx, receipt_key, group_id, intent_hash
        )
        if receipt is not None:
            saved = json.loads(receipt)
            review = ProposalReviewRecord.model_validate(saved["review"])
            return ProposalReviewResponse(review=review, replayed=True)

        result = await tx.run(
            "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
            "OPTIONAL MATCH (p)-[:HAS_REVIEW]->(existing:ResearchProposalReview "
            "{group_id:$group}) "
            "RETURN p.payload AS payload,p.workspace_id AS workspace_id,"
            "p.created_by AS created_by,collect(existing.payload) AS reviews LIMIT 1",
            proposal_id=proposal_id,
            group=group_id,
        )
        row = await result.single()
        if row is None:
            raise ResearchReferenceNotFoundError("Proposal was not found in this workspace.")
        proposal = ResearchProposal.model_validate_json(row["payload"])
        if row["workspace_id"] != workspace_id or proposal.workspace_id != workspace_id:
            raise ResearchReferenceNotFoundError("Proposal was not found in this workspace.")
        if row["created_by"] == reviewer_id:
            raise ResearchAuthorizationError("The proposal's service author cannot review it.")
        if row["reviews"]:
            raise ResearchValidationError("This immutable proposal already has a final review.")

        # Pydantic's JSON datetime form normalizes UTC to ``Z``; hash that exact form.
        reviewed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        review_identity = {
            "workspace_id": workspace_id,
            "proposal_id": proposal.proposal_id,
            "proposal_hash": proposal.content_hash,
            "reviewer_id": reviewer_id,
            "reviewer_role": reviewer_role,
            "decision": request.decision,
            "notes": request.notes,
            "reviewed_at": reviewed_at,
            "schema_version": "proposal-review.v1",
        }
        review_hash = hashlib.sha256(canonical_json(review_identity).encode("utf-8")).hexdigest()
        review = ProposalReviewRecord(
            review_id=f"prev_{review_hash[:32]}",
            review_hash=review_hash,
            **review_identity,
        )
        payload = canonical_json(review.model_dump(mode="json"))
        await tx.run(
            "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
            "CREATE (r:ResearchProposalReview {review_id:$review_id,group_id:$group,"
            "workspace_id:$workspace_id,decision:$decision,proposal_hash:$proposal_hash,"
            "reviewed_at:$reviewed_at,payload:$payload}) "
            "CREATE (p)-[:HAS_REVIEW]->(r)",
            proposal_id=proposal.proposal_id,
            review_id=review.review_id,
            group=group_id,
            workspace_id=workspace_id,
            decision=review.decision,
            proposal_hash=proposal.content_hash,
            reviewed_at=review.reviewed_at.isoformat(),
            payload=payload,
        )
        response_payload = canonical_json({"review": review.model_dump(mode="json")})
        await ResearchBaseMixin._save_create_receipt(
            tx, receipt_key, group_id, intent_hash, response_payload
        )
        return ProposalReviewResponse(review=review, replayed=False)
