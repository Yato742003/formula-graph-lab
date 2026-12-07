"""Admission, verification, numerical fixtures, and registered research cases."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime

from app.admission import (
    AdmissionContext,
    AdmissionEvaluationRequest,
    AdmissionEvaluationResponse,
    decide_admission,
    make_admission_replay_input,
)
from app.analysis_versions import canonical_json
from app.candidate_verification import (
    CANDIDATE_CHECKER_VERSION,
    CandidateCheckResponse,
    CandidateCheckResult,
    discharged_obligations,
    verify_compiled_candidate,
)
from app.compatibility import (
    CompatibilityAssessment,
    PortMapping,
)
from app.episodes import workspace_group_id
from app.evolution import (
    EvolutionCampaign,
)
from app.numerical_verification import (
    NumericalFixtureReceipt,
    NumericalFixtureReceiptResponse,
    build_numerical_suite_input,
    numerical_fixture_input_hash,
)
from app.observability import emit_event
from app.problem_spec import (
    ProblemSpecSnapshot,
    definition_hash,
)
from app.research_case import (
    ImplementationBindingReceipt,
    ResearchCaseReceipt,
    ResearchCaseReceiptResponse,
    ResearchCaseReviewRequest,
    ResearchProtocolReview,
    make_implementation_binding,
    phase_budget_ms,
    protocol_admission_context,
    protocol_scope_key,
    validate_registered_spec,
)
from app.research_case_worker import SEEDS as RESEARCH_CASE_SEEDS
from app.research_compiler import (
    CompiledCandidate,
    ParentRef,
    _verify_candidate_identity,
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


class CandidateOpsMixin:
    async def evaluate_candidate_admission(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        request: AdmissionEvaluationRequest,
        idempotency_key: str,
    ) -> AdmissionEvaluationResponse:
        """Persist one immutable V0 decision; current D2 records fail closed."""
        if self.driver is None:
            raise ResearchStoreError("Admission decisions require durable research storage.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        group_id = workspace_group_id(workspace_id)
        receipt_key = f"{group_id}:admission:{hashlib.sha256(idempotency_key.encode()).hexdigest()}"
        intent_hash = self._stable_hash(
            [workspace_id, candidate_id, actor_id, request.model_dump(mode="json")]
        )
        async with self.driver.session(database=self.database) as session:
            res = await session.execute_write(
                self._tx_evaluate_candidate_admission,
                group_id,
                workspace_id,
                candidate_id,
                actor_id,
                request,
                receipt_key,
                intent_hash,
            )
        emit_event(
            "admission_policy_decision",
            workspace_id=workspace_id,
            candidate_id=candidate_id,
            decision_id=res.decision.decision_id,
            action=res.decision.action,
            claim_scope=res.decision.claim_scope,
            allowed=res.decision.allowed,
            outcome=res.decision.outcome,
            rule_id=res.decision.rule_id,
            replayed=res.replayed,
        )
        return res

    async def _tx_evaluate_candidate_admission(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        request: AdmissionEvaluationRequest,
        receipt_key: str,
        intent_hash: str,
    ) -> AdmissionEvaluationResponse:
        await lock_research_workspace(tx, group_id)
        receipt = await ResearchBaseMixin._read_create_receipt(
            tx, receipt_key, group_id, intent_hash
        )
        if receipt is not None:
            saved = json.loads(receipt)
            return AdmissionEvaluationResponse(
                decision=saved["decision"],
                replayed=True,
            )

        candidate_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        candidate_row = await candidate_result.single()
        if candidate_row is None:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")
        candidate = CompiledCandidate.model_validate_json(candidate_row["payload"])
        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=candidate.problem_spec_id,
            group=group_id,
        )
        spec_row = await spec_result.single()
        if spec_row is None:
            raise ResearchReferenceNotFoundError(
                "Candidate ProblemSpec was not found in this workspace."
            )
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])

        check_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group})-"
            "[:HAS_CANDIDATE_CHECK]->(r:ResearchCandidateCheck {group_id:$group}) "
            "RETURN r.check_id AS check_id, r.payload AS payload "
            "ORDER BY r.created_at DESC LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        check_row = await check_result.single()
        candidate_check = (
            CandidateCheckResult.model_validate_json(check_row["payload"])
            if check_row is not None
            else None
        )
        if candidate_check is not None and (
            candidate_check.check_id != check_row["check_id"]
            or candidate_check.candidate_id != candidate.candidate_id
            or candidate_check.workspace_id != workspace_id
            or candidate_check.candidate_hash != candidate.content_hash
        ):
            raise ResearchStoreError("Stored candidate check has an invalid scope or identity.")

        mapping_freshness, mapping_usable = await self._candidate_mapping_admission_status(
            tx,
            group_id=group_id,
            candidate=candidate,
        )

        # The synthetic fixture is diagnostic, not paper-artifact or experiment
        # evidence; V0 must not promote it. Runtime verification, protocol, and
        # quota are still unavailable and stay fail-closed.
        context = AdmissionContext(
            candidate=candidate,
            spec=spec,
            verification=candidate_check.vector if candidate_check else None,
            discharged_obligation_names=tuple(sorted(discharged_obligations(candidate_check))),
            symbolic_result_ids=(candidate_check.check_id,) if candidate_check else (),
            mapping_freshness=mapping_freshness,
            mapping_usable=mapping_usable,
        )
        protocol_context = await self._tx_protocol_admission_context(
            tx, group_id, candidate, spec, candidate_check,
            mapping_freshness=mapping_freshness, mapping_usable=mapping_usable,
        )
        if protocol_context is not None:
            context = protocol_context
        decision = decide_admission(
            context,
            action=request.action,
            claim_scope=request.claim_scope or "mathematical",
            actor_id=actor_id,
        )
        replay_input = make_admission_replay_input(context, decision)
        payload = canonical_json(decision.model_dump(mode="json"))
        replay_payload = canonical_json(replay_input.model_dump(mode="json"))
        await tx.run(
            "CREATE (d:ResearchAdmissionDecision {decision_id:$decision_id, "
            "group_id:$group, workspace_id:$workspace, candidate_id:$candidate_id, "
            "policy_version:$policy_version, payload:$payload, "
            "replay_input_payload:$replay_payload, created_at:$created_at})",
            decision_id=decision.decision_id,
            group=group_id,
            workspace=workspace_id,
            candidate_id=candidate_id,
            policy_version=decision.policy_version,
            payload=payload,
            replay_payload=replay_payload,
            created_at=decision.decided_at.isoformat(),
        )
        await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "MATCH (d:ResearchAdmissionDecision {decision_id:$decision_id, group_id:$group}) "
            "CREATE (c)-[:HAS_ADMISSION_DECISION]->(d)",
            candidate_id=candidate_id,
            decision_id=decision.decision_id,
            group=group_id,
        )
        response_payload = canonical_json({"decision": decision.model_dump(mode="json")})
        await ResearchBaseMixin._save_create_receipt(
            tx, receipt_key, group_id, intent_hash, response_payload
        )
        return AdmissionEvaluationResponse(decision=decision, replayed=False)

    async def _tx_protocol_admission_context(
        self, tx, group_id, candidate, spec, check, *,
        mapping_freshness, mapping_usable, result_id=None,
    ) -> AdmissionContext | None:
        if check is None or len(candidate.parents) != 1:
            return None
        row = await (await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id,group_id:$group})-"
            "[:HAS_IMPLEMENTATION_BINDING]->(b:ResearchImplementationBinding {group_id:$group})-"
            "[:PRODUCED_EXPERIMENT_RESULT]->(r:ResearchExperimentResult {group_id:$group}) "
            "WHERE ($result_id IS NULL AND r.evaluation_role='search') OR r.result_id=$result_id "
            "RETURN b.payload AS binding,r.payload AS result "
            "ORDER BY r.created_at DESC,r.result_id DESC LIMIT 1",
            candidate_id=candidate.candidate_id, group=group_id, result_id=result_id,
        )).single()
        if row is None:
            return None
        parent_row = await (await tx.run(
            "MATCH (p:ResearchCandidate {candidate_id:$id,group_id:$group}) "
            "RETURN p.payload AS payload", id=candidate.parents[0].entity_id, group=group_id,
        )).single()
        if parent_row is None:
            raise ResearchStoreError("Protocol evidence parent is missing.")
        result = ResearchCaseReceipt.model_validate_json(row["result"])
        binding = ImplementationBindingReceipt.model_validate_json(row["binding"])
        review = await (await tx.run(
            "MATCH (v:ResearchProtocolReview {group_id:$group,scope_key:$scope_key}) "
            "RETURN v.decision AS decision,v.review_id AS review_id "
            "ORDER BY v.reviewed_at DESC,v.review_id DESC LIMIT 1",
            group=group_id, scope_key=protocol_scope_key(binding),
        )).single()
        return protocol_admission_context(
            candidate, spec, CompiledCandidate.model_validate_json(parent_row["payload"]),
            check, binding, result,
            reviewed=review is not None and review["decision"] == "accept_protocol_scope",
            review_id=review["review_id"] if review is not None else None,
            mapping_freshness=mapping_freshness, mapping_usable=mapping_usable,
            # Eligibility does not spend quota; execution reserves it in ResearchQueue.
            quota_available=True,
        )

    async def review_research_case(
        self, *, workspace_id: str, candidate_id: str, actor_id: str, actor_role: str,
        idempotency_key: str, request: ResearchCaseReviewRequest,
    ) -> dict[str, object]:
        self._validate_evolution_write(actor_id, idempotency_key)
        if actor_role not in {"researcher", "reviewer", "admin"}:
            raise ResearchAuthorizationError("Only a human may review protocol scope.")
        if self.driver is None:
            raise ResearchStoreError("Protocol reviews require durable storage.")
        group = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        receipt_key = f"{group}:protocol-review:{key_hash}"
        intent = self._stable_hash([candidate_id, actor_id, request.model_dump(mode="json")])

        async def write(tx):
            await lock_research_workspace(tx, group)
            saved = await self._read_create_receipt(tx, receipt_key, group, intent)
            if saved is not None:
                return json.loads(saved)
            row = await (await tx.run(
                "MATCH (c:ResearchCandidate {candidate_id:$candidate,group_id:$group})-"
                "[:HAS_EXPERIMENT_RESULT]->(r:ResearchExperimentResult {result_id:$result,"
                "group_id:$group,evaluation_role:'search'}) "
                "MATCH (c)-[:HAS_CANDIDATE_CHECK]->(k:ResearchCandidateCheck {group_id:$group}) "
                "MATCH (c)-[:HAS_IMPLEMENTATION_BINDING]->(b:ResearchImplementationBinding "
                "{group_id:$group})-[:PRODUCED_EXPERIMENT_RESULT]->(r) "
                "RETURN r.payload AS result,k.payload AS check,b.payload AS binding "
                "ORDER BY k.created_at DESC LIMIT 1",
                candidate=candidate_id, result=request.result_id, group=group,
            )).single()
            if row is None:
                raise ResearchReferenceNotFoundError(
                    "Scoped search result or checker was not found."
                )
            result = ResearchCaseReceipt.model_validate_json(row["result"])
            check = CandidateCheckResult.model_validate_json(row["check"])
            binding = ImplementationBindingReceipt.model_validate_json(row["binding"])
            if result.evaluation_role != "search" or check.candidate_hash != result.candidate_hash:
                raise ResearchValidationError("Protocol review evidence does not match.")
            payload = {
                "review_id": "prv_" + self._stable_hash([receipt_key, intent])[:32],
                "candidate_id": candidate_id, "result_id": result.result_id,
                "check_id": check.check_id, "candidate_hash": result.candidate_hash,
                "problem_spec_hash": result.problem_spec_hash,
                "reviewer_id": actor_id, "reviewer_role": actor_role,
                "decision": request.decision, "notes": request.notes,
                "scope": "synthetic_operator_only_no_product_claim",
                "scope_key": protocol_scope_key(binding),
                "authorization": "bounded_parameter_search_for_this_frozen_feature_map_family",
                "reviewed_at": datetime.now(UTC).isoformat(),
            }
            payload = ResearchProtocolReview.model_validate(payload).model_dump(mode="json")
            await tx.run(
                "MATCH (r:ResearchExperimentResult {result_id:$result,group_id:$group}) "
                "CREATE (v:ResearchProtocolReview {review_id:$review_id,group_id:$group,"
                "check_id:$check_id,scope_key:$scope_key,decision:$decision,"
                "reviewed_at:$reviewed_at,payload:$payload}) "
                "CREATE (r)-[:HAS_PROTOCOL_REVIEW]->(v)",
                result=result.result_id, group=group, review_id=payload["review_id"],
                check_id=check.check_id, decision=request.decision,
                scope_key=payload["scope_key"],
                reviewed_at=payload["reviewed_at"], payload=canonical_json(payload),
            )
            await self._save_create_receipt(tx, receipt_key, group, intent, canonical_json(payload))
            return payload

        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(write)

    async def verify_candidate(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        idempotency_key: str,
    ) -> CandidateCheckResponse:
        """Resolve immutable candidate parents, run V1, and append its receipt."""
        if self.driver is None:
            raise ResearchStoreError("Candidate verification requires durable research storage.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        receipt_key = f"{group_id}:candidate-check:{CANDIDATE_CHECKER_VERSION}:{key_hash}"
        intent_hash = self._stable_hash([workspace_id, candidate_id, CANDIDATE_CHECKER_VERSION])
        async with self.driver.session(database=self.database) as session:
            response = await session.execute_write(
                self._tx_verify_candidate,
                group_id,
                workspace_id,
                candidate_id,
                receipt_key,
                intent_hash,
            )
        emit_event("candidate_check_receipt", workspace_id=workspace_id,
                   candidate_id=candidate_id, check_id=response.check.check_id,
                   checker_version=response.check.checker_version, scope=response.check.scope,
                   outcome=response.check.outcome, replayed=response.replayed)
        return response

    async def _tx_verify_candidate(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        candidate_id: str,
        receipt_key: str,
        intent_hash: str,
    ) -> CandidateCheckResponse:
        await lock_research_workspace(tx, group_id)
        receipt = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
        if receipt is not None:
            saved = json.loads(receipt)
            return CandidateCheckResponse(check=saved["check"], replayed=True)

        result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        row = await result.single()
        if row is None:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")
        candidate = CompiledCandidate.model_validate_json(row["payload"])
        parent_candidate = None
        if candidate.operator == "lower_mixture_to_concatenation":
            parent_result = await tx.run(
                "MATCH (p:ResearchCandidate {candidate_id:$parent_id, group_id:$group}) "
                "RETURN p.payload AS payload LIMIT 1",
                parent_id=candidate.parents[0].entity_id if candidate.parents else "",
                group=group_id,
            )
            parent_row = await parent_result.single()
            if parent_row is None:
                raise ResearchReferenceNotFoundError("Candidate's mixture parent was not found.")
            parent_candidate = CompiledCandidate.model_validate_json(parent_row["payload"])

        check = verify_compiled_candidate(candidate, parent_candidate=parent_candidate)
        payload = canonical_json(check.model_dump(mode="json"))
        existing_result = await tx.run(
            "MATCH (r:ResearchCandidateCheck {check_id:$check_id}) "
            "RETURN r.group_id AS group_id, r.payload AS payload LIMIT 1",
            check_id=check.check_id,
        )
        existing = await existing_result.single()
        if existing is not None:
            saved_check = CandidateCheckResult.model_validate_json(existing["payload"])
            if existing["group_id"] != group_id or saved_check.model_dump(
                exclude={"created_at"}
            ) != check.model_dump(exclude={"created_at"}):
                raise IdempotencyConflictError(
                    "Candidate check identity conflicts with stored data."
                )
            check = saved_check
            payload = existing["payload"]
        else:
            await tx.run(
                "CREATE (r:ResearchCandidateCheck {check_id:$check_id, group_id:$group, "
                "workspace_id:$workspace_id, candidate_id:$candidate_id, "
                "checker_version:$checker_version, payload:$payload, created_at:$created_at})",
                check_id=check.check_id,
                group=group_id,
                workspace_id=workspace_id,
                candidate_id=candidate_id,
                checker_version=check.checker_version,
                payload=payload,
                created_at=check.created_at.isoformat(),
            )
            await tx.run(
                "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
                "MATCH (r:ResearchCandidateCheck {check_id:$check_id, group_id:$group}) "
                "MERGE (c)-[:HAS_CANDIDATE_CHECK]->(r)",
                candidate_id=candidate_id,
                check_id=check.check_id,
                group=group_id,
            )
        response_payload = canonical_json({"check": check.model_dump(mode="json")})
        await self._save_create_receipt(tx, receipt_key, group_id, intent_hash, response_payload)
        return CandidateCheckResponse(check=check, replayed=False)

    async def _candidate_mapping_admission_status(
        self,
        tx,
        *,
        group_id: str,
        candidate: CompiledCandidate,
    ) -> tuple[str, bool]:
        """Re-resolve a candidate's frozen mapping and all source parents."""
        if candidate.mapping_id is None:
            return "unknown", False
        result = await tx.run(
            "MATCH (m:CompatibilityMapping {mapping_id:$mapping_id, group_id:$group}) "
            "OPTIONAL MATCH (m)-[:HAS_REVIEW]->(r:CompatibilityReview {group_id:$group}) "
            "RETURN m.mapping_payload AS mapping_payload, "
            "m.assessment_payload AS assessment_payload, collect(r.payload) AS reviews LIMIT 1",
            mapping_id=candidate.mapping_id,
            group=group_id,
        )
        row = await result.single()
        if row is None:
            return "unknown", False
        mapping = PortMapping.model_validate_json(row["mapping_payload"])
        try:
            dependencies = await self._current_compatibility_dependencies(
                tx,
                group_id=group_id,
                mapping=mapping,
            )
        except (ResearchReferenceNotFoundError, ResearchValidationError):
            return "stale", False
        effective_mapping, assessment = self._effective_compatibility(
            mapping,
            CompatibilityAssessment.model_validate_json(row["assessment_payload"]),
            dependencies,
            row["reviews"],
        )

        root_candidate = candidate
        if candidate.operator == "lower_mixture_to_concatenation":
            parent_id = candidate.parents[0].entity_id
            parent_result = await tx.run(
                "MATCH (p:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
                "RETURN p.payload AS payload LIMIT 1",
                candidate_id=parent_id,
                group=group_id,
            )
            parent_row = await parent_result.single()
            if parent_row is None:
                return "stale", False
            root_candidate = CompiledCandidate.model_validate_json(parent_row["payload"])
            _verify_candidate_identity(root_candidate)

        if (
            root_candidate.operator != "mix_positive_feature_maps"
            or len(root_candidate.parents) != 3
        ):
            return assessment.freshness, False
        expected_sources = tuple(
            (item.entity_id, item.version, item.content_hash) for item in root_candidate.parents[1:]
        )
        current_sources = tuple(
            (item.entity_id, item.version, item.content_hash) for item in dependencies
        )
        try:
            current_target, _ = await self._resolve_compiler_target(
                tx,
                group_id=group_id,
                target_id=root_candidate.parents[0].entity_id,
            )
        except (ResearchReferenceNotFoundError, ResearchValidationError):
            return "stale", False
        usable = (
            candidate.mapping_id == mapping.mapping_id
            and root_candidate.mapping_id == mapping.mapping_id
            and effective_mapping.explicit_binding_reviewed
            and assessment.status == "compatible"
            and assessment.usable
            and expected_sources == current_sources
            and current_target == root_candidate.parents[0]
        )
        return assessment.freshness, usable

    async def append_candidate_numerical_fixture(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        idempotency_key: str,
        result: NumericalFixtureReceipt,
    ) -> NumericalFixtureReceiptResponse:
        """Append a bound synthetic V2 receipt; never authorize execution or admission."""
        if self.driver is None:
            raise ResearchStoreError("Numerical fixture receipts require durable research storage.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        result = NumericalFixtureReceipt.model_validate(result.model_dump(mode="python"))
        group_id, receipt_key, intent_hash = self.numerical_fixture_receipt_identity(
            workspace_id=workspace_id,
            candidate_id=candidate_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            result=result,
        )
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(
                self._tx_append_candidate_numerical_fixture,
                group_id,
                workspace_id,
                candidate_id,
                actor_id,
                receipt_key,
                intent_hash,
                result,
            )

    def numerical_fixture_receipt_identity(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        idempotency_key: str,
        result: NumericalFixtureReceipt,
    ) -> tuple[str, str, str]:
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        receipt_key = f"{group_id}:numerical-fixture:{key_hash}"
        intent_hash = self._stable_hash(
            [workspace_id, candidate_id, actor_id, result.run_id, result.result_hash]
        )
        return group_id, receipt_key, intent_hash

    async def prepare_candidate_numerical_fixture(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        seed: int,
    ) -> tuple[CompiledCandidate, ProblemSpecSnapshot, CompiledCandidate | None]:
        """Resolve immutable inputs and recheck current compatibility before reservation."""
        if self.driver is None:
            raise ResearchStoreError(
                "Numerical fixture preparation requires durable research storage."
            )
        if type(seed) is not int or not 0 <= seed <= 2**31 - 1:
            raise ResearchValidationError("A bounded numerical seed is required.")
        group_id = workspace_group_id(workspace_id)
        async with self.driver.session(database=self.database) as session:
            return await session.execute_read(
                self._tx_prepare_candidate_numerical_fixture,
                group_id,
                workspace_id,
                candidate_id,
                seed,
            )

    async def _tx_prepare_candidate_numerical_fixture(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        candidate_id: str,
        seed: int,
    ) -> tuple[CompiledCandidate, ProblemSpecSnapshot, CompiledCandidate | None]:
        candidate_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        candidate_row = await candidate_result.single()
        if candidate_row is None:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")
        candidate = CompiledCandidate.model_validate_json(candidate_row["payload"])
        _verify_candidate_identity(candidate)
        if candidate.workspace_id != workspace_id:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")

        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=candidate.problem_spec_id,
            group=group_id,
        )
        spec_row = await spec_result.single()
        if spec_row is None:
            raise ResearchReferenceNotFoundError(
                "Candidate ProblemSpec was not found in this workspace."
            )
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])
        if (
            definition_hash(spec.definition) != spec.content_hash
            or spec.workspace_id != workspace_id
            or spec.content_hash != candidate.problem_spec_hash
            or seed not in spec.definition.seeds
        ):
            raise ResearchValidationError(
                "Candidate does not match the frozen ProblemSpec or seed."
            )

        parent_candidate = None
        if candidate.operator == "lower_mixture_to_concatenation":
            if len(candidate.parents) != 1:
                raise ResearchValidationError("Lowering candidate has invalid parent lineage.")
            parent_result = await tx.run(
                "MATCH (p:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
                "RETURN p.payload AS payload LIMIT 1",
                candidate_id=candidate.parents[0].entity_id,
                group=group_id,
            )
            parent_row = await parent_result.single()
            if parent_row is None:
                raise ResearchReferenceNotFoundError("Candidate's mixture parent was not found.")
            parent_candidate = CompiledCandidate.model_validate_json(parent_row["payload"])
            _verify_candidate_identity(parent_candidate)
            if candidate.parents[0] != ParentRef(
                entity_id=parent_candidate.candidate_id,
                version=1,
                content_hash=parent_candidate.content_hash,
            ):
                raise ResearchValidationError("Candidate parent reference is stale.")

        try:
            build_numerical_suite_input(
                candidate,
                spec,
                seed=seed,
                parent_candidate=parent_candidate,
            )
        except ValueError as exc:
            raise ResearchValidationError(str(exc)) from exc
        freshness, usable = await self._candidate_mapping_admission_status(
            tx, group_id=group_id, candidate=candidate
        )
        if freshness != "current" or not usable:
            raise ResearchValidationError(
                "Candidate compatibility mapping is not current and usable."
            )
        return candidate, spec, parent_candidate

    async def _tx_append_candidate_numerical_fixture(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        receipt_key: str,
        intent_hash: str,
        result: NumericalFixtureReceipt,
    ) -> NumericalFixtureReceiptResponse:
        await lock_research_workspace(tx, group_id)
        saved = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
        if saved is not None:
            payload = json.loads(saved)
            return NumericalFixtureReceiptResponse(result=payload["result"], replayed=True)

        candidate_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        candidate_row = await candidate_result.single()
        if candidate_row is None:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")
        candidate = CompiledCandidate.model_validate_json(candidate_row["payload"])
        _verify_candidate_identity(candidate)
        if (
            result.workspace_id != workspace_id
            or result.actor_id != actor_id
            or result.candidate_id != candidate.candidate_id
            or result.candidate_hash != candidate.content_hash
            or result.parent_refs != candidate.parents
            or result.problem_spec_id != candidate.problem_spec_id
            or result.problem_spec_hash != candidate.problem_spec_hash
        ):
            raise ResearchValidationError(
                "Numerical fixture receipt does not match its candidate scope."
            )

        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=candidate.problem_spec_id,
            group=group_id,
        )
        spec_row = await spec_result.single()
        if spec_row is None:
            raise ResearchReferenceNotFoundError(
                "Candidate ProblemSpec was not found in this workspace."
            )
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])
        if (
            definition_hash(spec.definition) != spec.content_hash
            or spec.content_hash != candidate.problem_spec_hash
            or result.dtype != spec.definition.dtype
            or result.seed not in spec.definition.seeds
        ):
            raise ResearchValidationError(
                "Numerical fixture receipt does not match its frozen ProblemSpec."
            )

        parent_candidate = None
        if candidate.operator == "lower_mixture_to_concatenation":
            if len(candidate.parents) != 1:
                raise ResearchValidationError("Lowering candidate has invalid parent lineage.")
            parent_result = await tx.run(
                "MATCH (p:ResearchCandidate {candidate_id:$parent_id, group_id:$group}) "
                "RETURN p.payload AS payload LIMIT 1",
                parent_id=candidate.parents[0].entity_id,
                group=group_id,
            )
            parent_row = await parent_result.single()
            if parent_row is None:
                raise ResearchReferenceNotFoundError("Candidate's mixture parent was not found.")
            parent_candidate = CompiledCandidate.model_validate_json(parent_row["payload"])
            _verify_candidate_identity(parent_candidate)
            if candidate.parents[0] != ParentRef(
                entity_id=parent_candidate.candidate_id,
                version=1,
                content_hash=parent_candidate.content_hash,
            ):
                raise ResearchValidationError("Numerical fixture parent reference is stale.")

        expected_input = build_numerical_suite_input(
            candidate,
            spec,
            seed=result.seed,
            parent_candidate=parent_candidate,
        )
        if result.suite_version != expected_input[
            "suite_version"
        ] or result.input_hash != numerical_fixture_input_hash(expected_input):
            raise ResearchValidationError(
                "Numerical fixture input does not match resolved server inputs."
            )

        freshness, usable = await self._candidate_mapping_admission_status(
            tx, group_id=group_id, candidate=candidate
        )
        if freshness != "current" or not usable:
            raise ResearchValidationError(
                "Candidate compatibility mapping is not current and usable."
            )

        payload = canonical_json(result.model_dump(mode="json"))
        existing_result = await tx.run(
            "MATCH (r:ResearchNumericalFixtureResult {result_id:$result_id}) "
            "RETURN r.group_id AS group_id, r.payload AS payload LIMIT 1",
            result_id=result.result_id,
        )
        existing = await existing_result.single()
        if existing is not None and (
            existing["group_id"] != group_id or existing["payload"] != payload
        ):
            raise IdempotencyConflictError(
                "Numerical fixture result identity conflicts with stored data."
            )
        if existing is None:
            await tx.run(
                "CREATE (r:ResearchNumericalFixtureResult {result_id:$result_id, group_id:$group, "
                "workspace_id:$workspace_id, candidate_id:$candidate_id, "
                "suite_version:$suite_version, "
                "created_at:$created_at, payload:$payload})",
                result_id=result.result_id,
                group=group_id,
                workspace_id=workspace_id,
                candidate_id=candidate_id,
                suite_version=result.suite_version,
                created_at=result.created_at.isoformat(),
                payload=payload,
            )
        await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "MATCH (r:ResearchNumericalFixtureResult {result_id:$result_id, group_id:$group}) "
            "MERGE (c)-[:HAS_NUMERICAL_FIXTURE_RESULT]->(r)",
            candidate_id=candidate_id,
            result_id=result.result_id,
            group=group_id,
        )
        response_payload = canonical_json({"result": result.model_dump(mode="json")})
        await self._save_create_receipt(tx, receipt_key, group_id, intent_hash, response_payload)
        return NumericalFixtureReceiptResponse(result=result, replayed=False)

    async def prepare_registered_research_case(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
    ) -> tuple[CompiledCandidate, ProblemSpecSnapshot, CompiledCandidate]:
        """Resolve the one registered V3 protocol from immutable server records."""
        candidate, spec, parent = await self.prepare_candidate_numerical_fixture(
            workspace_id=workspace_id,
            candidate_id=candidate_id,
            seed=RESEARCH_CASE_SEEDS[0],
        )
        try:
            validate_registered_spec(spec)
        except ValueError as exc:
            raise ResearchValidationError(str(exc)) from exc
        if parent is None:
            raise ResearchValidationError(
                "The registered research case requires a lowered mixture candidate."
            )
        return candidate, spec, parent

    async def authorize_protocol_phase(
        self, *, workspace_id: str, candidate_id: str, evaluation_role: str,
        evolution_id: str | None,
    ) -> None:
        if self.driver is None:
            raise ResearchStoreError("Scoped research execution requires durable storage.")
        async with self.driver.session(database=self.database) as session:
            await session.execute_read(
                self._tx_authorize_protocol_phase, workspace_group_id(workspace_id),
                candidate_id, evaluation_role, evolution_id,
                True,
            )

    async def require_protocol_scope_review(self, binding: ImplementationBindingReceipt) -> None:
        rows, _, _ = await self.driver.execute_query(
            "MATCH (r:ResearchProtocolReview {group_id:$group,scope_key:$scope}) "
            "RETURN r.decision AS decision ORDER BY r.reviewed_at DESC,r.review_id DESC LIMIT 1",
            group=workspace_group_id(binding.workspace_id), scope=protocol_scope_key(binding),
            database_=self.database,
        )
        if not rows or rows[0]["decision"] != "accept_protocol_scope":
            raise ResearchValidationError("The frozen feature-map family needs human scope review.")

    @staticmethod
    async def _tx_authorize_protocol_phase(
        tx, group, candidate_id, role, evolution_id, execution_start=False,
    ):
        if role == "search" and evolution_id is None:
            return
        if role not in {"search", "holdout"} or evolution_id is None:
            raise ResearchValidationError(
                "Only scoped search or locked holdout execution is allowed."
            )
        row = await (await tx.run(
            "MATCH (e:EvolutionCampaign {evolution_id:$id,group_id:$group}) "
            "MATCH (c:ResearchCandidate {candidate_id:$candidate,group_id:$group}) "
            "RETURN e.payload AS campaign,c.payload AS candidate",
            id=evolution_id, candidate=candidate_id, group=group,
        )).single()
        if row is None:
            raise ResearchReferenceNotFoundError("Campaign or candidate was not found.")
        campaign = EvolutionCampaign.model_validate_json(row["campaign"])
        candidate = CompiledCandidate.model_validate_json(row["candidate"])
        if candidate.problem_spec_hash != campaign.spec.content_hash:
            raise ResearchValidationError("Candidate is outside the frozen campaign.")
        if role == "holdout" and (
            campaign.status != "finalists_frozen" or candidate_id not in campaign.finalist_ids
        ):
            raise ResearchValidationError("Holdout is locked until this finalist is frozen.")
        if role == "search" and campaign.status != "active":
            raise ResearchValidationError("Search cannot resume after finalist freeze or stop.")
        if execution_start:
            elapsed = (datetime.now(UTC) - campaign.events[0].occurred_at).total_seconds() * 1000
            if elapsed + phase_budget_ms(role) > campaign.spec.definition.budget.wall_time_ms:
                raise ResearchValidationError("The frozen wall-time budget cannot fit this phase.")

    def research_case_receipt_identity(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        idempotency_key: str,
        binding: ImplementationBindingReceipt,
        result: ResearchCaseReceipt,
    ) -> tuple[str, str, str]:
        group_id = workspace_group_id(workspace_id)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        receipt_key = f"{group_id}:research-case:{key_hash}"
        intent_hash = self._stable_hash([
            workspace_id,
            candidate_id,
            actor_id,
            binding.binding_hash,
            result.result_hash,
        ])
        return group_id, receipt_key, intent_hash

    async def append_registered_research_case(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        idempotency_key: str,
        binding: ImplementationBindingReceipt,
        result: ResearchCaseReceipt,
    ) -> ResearchCaseReceiptResponse:
        if self.driver is None:
            raise ResearchStoreError("Research-case receipts require durable storage.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        binding = ImplementationBindingReceipt.model_validate(
            binding.model_dump(mode="python")
        )
        result = ResearchCaseReceipt.model_validate(result.model_dump(mode="python"))
        group_id, receipt_key, intent_hash = self.research_case_receipt_identity(
            workspace_id=workspace_id,
            candidate_id=candidate_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            binding=binding,
            result=result,
        )
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(
                self._tx_append_registered_research_case,
                group_id,
                workspace_id,
                candidate_id,
                actor_id,
                receipt_key,
                intent_hash,
                binding,
                result,
            )

    async def _tx_append_registered_research_case(
        self,
        tx,
        group_id: str,
        workspace_id: str,
        candidate_id: str,
        actor_id: str,
        receipt_key: str,
        intent_hash: str,
        binding: ImplementationBindingReceipt,
        result: ResearchCaseReceipt,
    ) -> ResearchCaseReceiptResponse:
        await lock_research_workspace(tx, group_id)
        saved = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
        if saved is not None:
            payload = json.loads(saved)
            return ResearchCaseReceiptResponse(
                binding=payload["binding"], result=payload["result"], replayed=True
            )

        candidate_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
        )
        candidate_row = await candidate_result.single()
        if candidate_row is None:
            raise ResearchReferenceNotFoundError("Candidate was not found in this workspace.")
        candidate = CompiledCandidate.model_validate_json(candidate_row["payload"])
        _verify_candidate_identity(candidate)
        if candidate.workspace_id != workspace_id or len(candidate.parents) != 1:
            raise ResearchValidationError("Research case does not match its workspace candidate.")

        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=candidate.problem_spec_id,
            group=group_id,
        )
        spec_row = await spec_result.single()
        parent_result = await tx.run(
            "MATCH (p:ResearchCandidate {candidate_id:$parent_id, group_id:$group}) "
            "RETURN p.payload AS payload LIMIT 1",
            parent_id=candidate.parents[0].entity_id,
            group=group_id,
        )
        parent_row = await parent_result.single()
        if spec_row is None or parent_row is None:
            raise ResearchReferenceNotFoundError(
                "Research-case ProblemSpec or candidate parent was not found."
            )
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])
        parent = CompiledCandidate.model_validate_json(parent_row["payload"])
        _verify_candidate_identity(parent)
        try:
            expected_binding = make_implementation_binding(
                candidate,
                spec,
                parent_candidate=parent,
                execution_image=binding.execution_image,
                now=binding.created_at,
                execution_profile=binding.execution_profile,
                legacy=binding.schema_version == "implementation-binding.v1",
            )
        except ValueError as exc:
            raise ResearchValidationError(str(exc)) from exc
        if expected_binding != binding:
            raise ResearchValidationError(
                "Implementation binding does not match current server-owned inputs."
            )
        if (
            result.workspace_id != workspace_id
            or result.actor_id != actor_id
            or result.candidate_id != candidate.candidate_id
            or result.candidate_hash != candidate.content_hash
            or result.parent_refs != candidate.parents
            or result.problem_spec_id != spec.spec_id
            or result.problem_spec_hash != spec.content_hash
            or result.binding_id != binding.binding_id
            or result.binding_hash != binding.binding_hash
            or result.protocol_hash != binding.protocol_hash
            or result.execution_profile != binding.execution_profile
        ):
            raise ResearchValidationError("Research-case result does not match its binding.")
        freshness, usable = await self._candidate_mapping_admission_status(
            tx, group_id=group_id, candidate=candidate
        )
        if freshness != "current" or not usable:
            raise ResearchValidationError(
                "Candidate compatibility mapping is not current and usable."
            )

        if result.evaluation_role != "legacy_full":
            await self._tx_authorize_protocol_phase(
                tx, group_id, candidate_id, result.evaluation_role, result.evolution_id,
            )
        binding_payload = canonical_json(binding.model_dump(mode="json"))
        result_payload = canonical_json(result.model_dump(mode="json"))
        for label, identity, payload in (
            ("ResearchImplementationBinding", binding.binding_id, binding_payload),
            ("ResearchExperimentResult", result.result_id, result_payload),
        ):
            identity_field = (
                "binding_id" if label == "ResearchImplementationBinding" else "result_id"
            )
            existing_result = await tx.run(
                f"MATCH (r:{label} {{{identity_field}:$identity}}) "
                "RETURN r.group_id AS group_id, r.payload AS payload LIMIT 1",
                identity=identity,
            )
            existing = await existing_result.single()
            if existing is not None and (
                existing["group_id"] != group_id or existing["payload"] != payload
            ):
                raise IdempotencyConflictError(
                    "Research-case evidence identity conflicts with stored data."
                )
            if existing is None:
                await tx.run(
                    f"CREATE (r:{label} {{{identity_field}:$identity, group_id:$group, "
                    "workspace_id:$workspace, candidate_id:$candidate_id, "
                    "created_at:$created_at, payload:$payload, evaluation_role:$evaluation_role})",
                    identity=identity,
                    group=group_id,
                    workspace=workspace_id,
                    candidate_id=candidate_id,
                    created_at=(
                        binding.created_at if label == "ResearchImplementationBinding"
                        else result.created_at
                    ).isoformat(),
                    payload=payload,
                    evaluation_role=result.evaluation_role,
                )
        await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "MATCH (b:ResearchImplementationBinding {binding_id:$binding_id, group_id:$group}) "
            "MATCH (r:ResearchExperimentResult {result_id:$result_id, group_id:$group}) "
            "MERGE (c)-[:HAS_IMPLEMENTATION_BINDING]->(b) "
            "MERGE (b)-[:PRODUCED_EXPERIMENT_RESULT]->(r) "
            "MERGE (c)-[:HAS_EXPERIMENT_RESULT]->(r)",
            candidate_id=candidate_id,
            binding_id=binding.binding_id,
            result_id=result.result_id,
            group=group_id,
        )
        response_payload = canonical_json({
            "binding": binding.model_dump(mode="json"),
            "result": result.model_dump(mode="json"),
        })
        await self._save_create_receipt(tx, receipt_key, group_id, intent_hash, response_payload)
        return ResearchCaseReceiptResponse(
            binding=binding, result=result, replayed=False
        )
