"""Compiled candidate synthesis, listing, and offline replay bundle export."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.admission import (
    AdmissionDecision,
    AdmissionReplayInput,
)
from app.analysis_versions import canonical_json, source_hash
from app.candidate_verification import (
    CandidateCheckResult,
)
from app.compatibility import (
    CompatibilityAssessment,
    CompatibilityReview,
    PortMapping,
    ResolvedDependency,
    compute_dependency_fingerprint,
)
from app.episodes import workspace_group_id
from app.numerical_verification import (
    NumericalFixtureReceipt,
)
from app.observability import emit_event
from app.problem_spec import (
    ProblemSpecSnapshot,
)
from app.proposals import (
    ProposalReviewRecord,
    ResearchProposal,
    parse_source_span_id,
)
from app.replay_bundle import (
    CompilerReplayBundle,
    ReplaySourceReference,
    make_compiler_replay_bundle,
)
from app.research_case import (
    ImplementationBindingReceipt,
    ResearchCaseReceipt,
    ResearchProtocolReview,
)
from app.research_compiler import (
    CompileCandidateRequest,
    CompileCandidateResponse,
    CompileContext,
    CompiledCandidate,
    TransformationActivity,
    _verify_candidate_identity,
    compile_transform,
)
from app.research_lock import lock_research_workspace
from app.research_repo.errors import (
    IdempotencyConflictError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)
from app.symbol_contracts import ContractReview
from app.transformation_dsl import (
    LowerMixtureToConcatenation,
    validate_transform,
)

logger = logging.getLogger(__name__)


class CompilerMixin:
    async def compile_candidate(
        self,
        *,
        request: CompileCandidateRequest,
        actor_id: str,
        idempotency_key: str,
    ) -> CompileCandidateResponse:
        """Resolve, compile, and atomically append candidate, activity, and receipt."""
        if self.driver is None:
            raise ResearchStoreError("Candidate compilation requires durable research storage.")
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise ResearchValidationError("A bounded ASCII idempotency key is required.")
        group_id = workspace_group_id(request.workspace_id)
        receipt_key = (
            f"{group_id}:candidate-compile:{hashlib.sha256(idempotency_key.encode()).hexdigest()}"
        )
        intent_hash = self._stable_hash(request.model_dump(mode="json"))
        async with self.driver.session(database=self.database) as session:
            response = await session.execute_write(
                self._tx_compile_candidate,
                group_id,
                request,
                actor_id,
                receipt_key,
                idempotency_key,
                intent_hash,
            )
        emit_event("candidate_compiled", workspace_id=request.workspace_id,
                   candidate_id=response.candidate.candidate_id,
                   spec_id=response.candidate.problem_spec_id,
                   candidate_hash=response.candidate.content_hash,
                   parents=[p.model_dump(mode="json") for p in response.candidate.parents],
                   compiler_version=response.candidate.compiler_version,
                   activity_id=response.activity.activity_id, replayed=response.replayed)
        return response

    async def _tx_compile_candidate(
        self,
        tx,
        group_id: str,
        request: CompileCandidateRequest,
        actor_id: str,
        receipt_key: str,
        idempotency_key: str,
        intent_hash: str,
    ) -> CompileCandidateResponse:
        await lock_research_workspace(tx, group_id)
        receipt = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
        if receipt is not None:
            saved = json.loads(receipt)
            return CompileCandidateResponse(
                candidate=saved["candidate"],
                activity=saved["activity"],
                replayed=True,
            )

        proposal = None
        if request.proposal_id is not None:
            proposal_result = await tx.run(
                "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                "OPTIONAL MATCH (p)-[:HAS_REVIEW]->"
                "(r:ResearchProposalReview {group_id:$group}) "
                "WITH p,r ORDER BY r.reviewed_at DESC,r.review_id DESC "
                "WITH p,collect(r.payload) AS reviews "
                "RETURN p.payload AS payload,p.workspace_id AS workspace_id,reviews LIMIT 1",
                proposal_id=request.proposal_id,
                group=group_id,
            )
            proposal_row = await proposal_result.single()
            if proposal_row is None:
                raise ResearchReferenceNotFoundError("Proposal was not found in this workspace.")
            proposal = ResearchProposal.model_validate_json(proposal_row["payload"])
            if proposal_row["workspace_id"] != request.workspace_id or (
                proposal.workspace_id != request.workspace_id
            ):
                raise ResearchReferenceNotFoundError("Proposal was not found in this workspace.")
            review_payloads = proposal_row["reviews"] or []
            if len(review_payloads) != 1 or review_payloads[0] is None:
                raise ResearchValidationError(
                    "An immutable human review is required before proposal compilation."
                )
            review = ProposalReviewRecord.model_validate_json(review_payloads[0])
            if (
                review.workspace_id != request.workspace_id
                or review.proposal_id != proposal.proposal_id
                or review.proposal_hash != proposal.content_hash
            ):
                raise ResearchStoreError("Proposal review has an invalid scope.")
            if review.decision != "accept_for_compilation":
                raise ResearchValidationError("Rejected proposals cannot be compiled.")

        spec_result = await tx.run(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=request.spec_id,
            group=group_id,
        )
        spec_row = await spec_result.single()
        if spec_row is None:
            raise ResearchReferenceNotFoundError("ProblemSpec was not found in this workspace.")
        spec = ProblemSpecSnapshot.model_validate_json(spec_row["payload"])
        if proposal is not None and (
            proposal.problem_spec_id != spec.spec_id
            or proposal.problem_spec_hash != spec.content_hash
            or proposal.problem_spec_id != request.spec_id
            or proposal.transform_json != canonical_json(request.transform)
        ):
            raise ResearchValidationError(
                "Proposal compilation must use its exact frozen spec and stored transform."
            )
        transform, _ = validate_transform(request.transform, spec.definition.allowed_transforms)
        if proposal is not None:
            if (
                proposal.operator != transform.operator
                or proposal.operator_version != transform.operator_version
            ):
                raise ResearchValidationError(
                    "Proposal operator does not match its stored transform."
                )
            if transform.target_node_id not in proposal.parent_ids:
                raise ResearchValidationError("Proposal target is not one of its stored parents.")
            if isinstance(transform, LowerMixtureToConcatenation):
                if (
                    request.parent_candidate_id != transform.bindings.mixture
                    or request.parent_candidate_id not in proposal.parent_ids
                ):
                    raise ResearchValidationError(
                        "Proposal compilation must use its stored mixture parent."
                    )
            elif request.parent_candidate_id is not None:
                raise ResearchValidationError(
                    "This proposal does not authorize a replacement candidate parent."
                )

            for span_id in proposal.source_span_ids:
                source_id, anchor = parse_source_span_id(span_id)
                source_result = await tx.run(
                    "MATCH (e:Evidence {uuid:$source_id,group_id:$group}) "
                    "WHERE e.kind IN ['Section','Equation'] "
                    "RETURN e.kind AS kind,e.payload AS payload LIMIT 1",
                    source_id=source_id,
                    group=group_id,
                )
                source_row = await source_result.single()
                if source_row is None:
                    raise ResearchReferenceNotFoundError(
                        "Proposal source span is no longer available in this workspace."
                    )
                source_payload = self._payload_object(
                    str(source_row["payload"]), label="proposal source"
                )
                if (
                    source_payload.get("anchor_is_source") is False
                    or source_payload.get("anchor") != anchor
                ):
                    raise ResearchValidationError("Proposal source anchor is no longer current.")

            parent_result = await tx.run(
                "UNWIND $parent_ids AS parent_id "
                "OPTIONAL MATCH (c:ResearchCandidate {candidate_id:parent_id,group_id:$group}) "
                "OPTIONAL MATCH (e:Evidence {uuid:parent_id,group_id:$group,kind:'Equation'}) "
                "RETURN parent_id,c.payload AS candidate_payload,e.uuid AS equation_id",
                parent_ids=list(proposal.parent_ids),
                group=group_id,
            )
            resolved_parent_ids: set[str] = set()
            async for parent_row in parent_result:
                parent_id = str(parent_row["parent_id"])
                if parent_row["candidate_payload"] is not None:
                    parent = CompiledCandidate.model_validate_json(parent_row["candidate_payload"])
                    if (
                        parent.workspace_id != request.workspace_id
                        or parent.problem_spec_id != proposal.problem_spec_id
                        or parent.problem_spec_hash != proposal.problem_spec_hash
                    ):
                        raise ResearchValidationError(
                            "Proposal parent no longer matches its frozen workspace and spec."
                        )
                    resolved_parent_ids.add(parent_id)
                elif parent_row["equation_id"] == parent_id:
                    resolved_parent_ids.add(parent_id)
            if resolved_parent_ids != set(proposal.parent_ids):
                raise ResearchReferenceNotFoundError(
                    "A proposal parent is no longer available in this workspace."
                )

        mapping_result = await tx.run(
            "MATCH (m:CompatibilityMapping {mapping_id:$mapping_id, group_id:$group}) "
            "OPTIONAL MATCH (m)-[:HAS_REVIEW]->(r:CompatibilityReview {group_id:$group}) "
            "RETURN m.mapping_payload AS mapping_payload, "
            "m.assessment_payload AS assessment_payload, collect(r.payload) AS reviews LIMIT 1",
            mapping_id=request.mapping_id,
            group=group_id,
        )
        mapping_row = await mapping_result.single()
        if mapping_row is None:
            raise ResearchReferenceNotFoundError(
                "Compatibility mapping was not found in this workspace."
            )
        mapping = PortMapping.model_validate_json(mapping_row["mapping_payload"])
        left, left_dependency = await self._resolve_compiler_feature_map(
            tx,
            group_id=group_id,
            workspace_id=request.workspace_id,
            port=mapping.producer_port,
        )
        right, right_dependency = await self._resolve_compiler_feature_map(
            tx,
            group_id=group_id,
            workspace_id=request.workspace_id,
            port=mapping.consumer_port,
        )
        dependencies = (left_dependency, right_dependency)
        effective_mapping, assessment = self._effective_compatibility(
            mapping,
            CompatibilityAssessment.model_validate_json(mapping_row["assessment_payload"]),
            dependencies,
            mapping_row["reviews"],
        )

        parent_candidate = None
        if request.parent_candidate_id is not None:
            parent_result = await tx.run(
                "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
                "RETURN c.payload AS payload LIMIT 1",
                candidate_id=request.parent_candidate_id,
                group=group_id,
            )
            parent_row = await parent_result.single()
            if parent_row is None:
                raise ResearchReferenceNotFoundError(
                    "Parent candidate was not found in this workspace."
                )
            parent_candidate = CompiledCandidate.model_validate_json(parent_row["payload"])
            if not parent_candidate.parents:
                raise ResearchValidationError("Parent candidate has no source lineage.")
            target_parent = parent_candidate.parents[0]
            target_dependency = ResolvedDependency(
                entity_id=target_parent.entity_id,
                version=target_parent.version,
                content_hash=target_parent.content_hash,
            )
        else:
            if isinstance(transform, LowerMixtureToConcatenation):
                raise ResearchValidationError(
                    "Concatenation lowering requires a parent_candidate_id."
                )
            target_parent, target_dependency = await self._resolve_compiler_target(
                tx,
                group_id=group_id,
                target_id=transform.target_node_id,
            )

        context = CompileContext(
            workspace_id=request.workspace_id,
            target_node_id=target_parent.entity_id,
            target_parent=target_parent,
            target_dependency=target_dependency,
            spec=spec,
            left=left,
            right=right,
            mapping=effective_mapping,
            assessment=assessment,
            dependencies=dependencies,
            current_dependency_fingerprint=compute_dependency_fingerprint(dependencies),
        )
        try:
            candidate = compile_transform(
                request.transform,
                context=context,
                parent_candidate=parent_candidate,
            )
        except ValueError as exc:
            raise ResearchValidationError(str(exc)) from exc

        activity_id = f"act_{uuid5(NAMESPACE_URL, f'{group_id}/{idempotency_key}').hex}"
        compiler_context_json = canonical_json(context.model_dump(mode="json"))
        activity = TransformationActivity(
            activity_id=activity_id,
            candidate_id=candidate.candidate_id,
            candidate_hash=candidate.content_hash,
            workspace_id=request.workspace_id,
            actor_id=actor_id,
            operator=candidate.operator,
            operator_version=candidate.operator_version,
            mapping_id=candidate.mapping_id,
            source_proposal_id=proposal.proposal_id if proposal is not None else None,
            semantics_class=candidate.semantics_class,
            request_json=canonical_json(request.transform),
            parents=candidate.parents,
            created_at=datetime.now(UTC).isoformat(),
            schema_version="transformation-activity.v2",
            compiler_context_json=compiler_context_json,
            compiler_context_hash=hashlib.sha256(
                compiler_context_json.encode("utf-8")
            ).hexdigest(),
        )
        candidate_payload = canonical_json(candidate.model_dump(mode="json"))
        activity_payload = canonical_json(activity.model_dump(mode="json"))
        existing_result = await tx.run(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id}) "
            "RETURN c.group_id AS group_id, c.payload AS payload LIMIT 1",
            candidate_id=candidate.candidate_id,
        )
        existing = await existing_result.single()
        if existing is not None:
            if existing["group_id"] != group_id or existing["payload"] != candidate_payload:
                raise IdempotencyConflictError(
                    "Candidate identity conflicts with existing content."
                )
        else:
            await tx.run(
                "CREATE (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group, "
                "workspace_id:$workspace, content_hash:$content_hash, payload:$payload})",
                candidate_id=candidate.candidate_id,
                group=group_id,
                workspace=request.workspace_id,
                content_hash=candidate.content_hash,
                payload=candidate_payload,
            )
        await tx.run(
            "CREATE (a:TransformationActivity {activity_id:$activity_id, group_id:$group, "
            "workspace_id:$workspace, candidate_id:$candidate_id, payload:$payload})",
            activity_id=activity.activity_id,
            group=group_id,
            workspace=request.workspace_id,
            candidate_id=candidate.candidate_id,
            payload=activity_payload,
        )
        await tx.run(
            "MATCH (a:TransformationActivity {activity_id:$activity_id, group_id:$group}) "
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "MERGE (a)-[:PRODUCED]->(c)",
            activity_id=activity.activity_id,
            candidate_id=candidate.candidate_id,
            group=group_id,
        )
        if proposal is not None:
            proposal_link = await tx.run(
                "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                "MATCH (a:TransformationActivity {activity_id:$activity_id,group_id:$group}) "
                "MERGE (p)-[:HAS_COMPILATION]->(a) RETURN a.activity_id AS activity_id",
                proposal_id=proposal.proposal_id,
                activity_id=activity.activity_id,
                group=group_id,
            )
            if await proposal_link.single() is None:
                raise ResearchReferenceNotFoundError("Proposal disappeared during compilation.")
        candidate_parent_ids = [
            item.entity_id for item in activity.parents if item.entity_id.startswith("cand_")
        ]
        for candidate_parent_id in candidate_parent_ids:
            parent_link = await tx.run(
                "MATCH (a:TransformationActivity {activity_id:$activity_id, group_id:$group}) "
                "MATCH (p:ResearchCandidate {candidate_id:$parent_id, group_id:$group}) "
                "MERGE (a)-[:TRANSFORMS_FROM]->(p) RETURN p.candidate_id AS candidate_id",
                activity_id=activity.activity_id,
                parent_id=candidate_parent_id,
                group=group_id,
            )
            if await parent_link.single() is None:
                raise ResearchReferenceNotFoundError(
                    "Candidate parent disappeared during compilation."
                )
        response_payload = canonical_json(
            {
                "candidate": candidate.model_dump(mode="json"),
                "activity": activity.model_dump(mode="json"),
            }
        )
        await self._save_create_receipt(tx, receipt_key, group_id, intent_hash, response_payload)
        return CompileCandidateResponse(candidate=candidate, activity=activity, replayed=False)

    async def list_research_candidates(
        self,
        *,
        workspace_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return a bounded, workspace-scoped history read model."""
        if self.driver is None:
            raise ResearchStoreError("Candidate history requires durable research storage.")
        group_id = workspace_group_id(workspace_id)
        limit, offset = max(1, min(limit, 50)), max(0, offset)
        async with self.driver.session(database=self.database) as session:
            count_row = await (
                await session.run(
                    "MATCH (c:ResearchCandidate {group_id:$group}) RETURN count(c) AS total",
                    group=group_id,
                )
            ).single()
            page = await session.run(
                "MATCH (c:ResearchCandidate {group_id:$group}) "
                "OPTIONAL MATCH (a:TransformationActivity {group_id:$group})-[:PRODUCED]->(c) "
                "WITH c,a ORDER BY a.created_at DESC "
                "WITH c,collect(a.payload)[0] AS activity,max(a.created_at) AS latest "
                "ORDER BY latest DESC,c.candidate_id ASC SKIP $offset LIMIT $limit "
                "RETURN c.candidate_id AS candidate_id,c.payload AS candidate,activity",
                group=group_id,
                offset=offset,
                limit=limit,
            )
            rows = [row async for row in page]
            candidate_ids = [row["candidate_id"] for row in rows]
            checks: dict[str, str] = {}
            admissions: dict[str, str] = {}
            numerical_fixtures: dict[str, str] = {}
            research_cases: dict[str, dict[str, str]] = {}
            if candidate_ids:
                check_rows = await session.run(
                    "MATCH (c:ResearchCandidate {group_id:$group})-[:HAS_CANDIDATE_CHECK]->"
                    "(r:ResearchCandidateCheck {group_id:$group}) "
                    "WHERE c.candidate_id IN $ids WITH c,r ORDER BY r.created_at DESC "
                    "WITH c.candidate_id AS candidate_id,collect(r.payload)[0] AS payload "
                    "RETURN candidate_id,payload",
                    group=group_id,
                    ids=candidate_ids,
                )
                checks = {row["candidate_id"]: row["payload"] async for row in check_rows}
                admission_rows = await session.run(
                    "MATCH (c:ResearchCandidate {group_id:$group})-[:HAS_ADMISSION_DECISION]->"
                    "(d:ResearchAdmissionDecision {group_id:$group}) "
                    "WHERE c.candidate_id IN $ids WITH c,d ORDER BY d.created_at DESC "
                    "WITH c.candidate_id AS candidate_id,collect(d.payload)[0] AS payload "
                    "RETURN candidate_id,payload",
                    group=group_id,
                    ids=candidate_ids,
                )
                admissions = {row["candidate_id"]: row["payload"] async for row in admission_rows}
                fixture_rows = await session.run(
                    "MATCH (c:ResearchCandidate {group_id:$group})-"
                    "[:HAS_NUMERICAL_FIXTURE_RESULT]->(r:ResearchNumericalFixtureResult "
                    "{group_id:$group}) WHERE c.candidate_id IN $ids "
                    "WITH c,r ORDER BY r.created_at DESC "
                    "WITH c.candidate_id AS candidate_id,collect(r.payload)[0] AS payload "
                    "RETURN candidate_id,payload",
                    group=group_id,
                    ids=candidate_ids,
                )
                numerical_fixtures = {
                    row["candidate_id"]: row["payload"] async for row in fixture_rows
                }
                research_case_rows = await session.run(
                    "MATCH (c:ResearchCandidate {group_id:$group})-"
                    "[:HAS_IMPLEMENTATION_BINDING]->"
                    "(b:ResearchImplementationBinding {group_id:$group})-"
                    "[:PRODUCED_EXPERIMENT_RESULT]->"
                    "(r:ResearchExperimentResult {group_id:$group}) "
                    "WHERE c.candidate_id IN $ids WITH c,b,r ORDER BY r.created_at DESC "
                    "WITH c.candidate_id AS candidate_id, "
                    "collect({binding:b.payload,result:r.payload})[0] AS payload "
                    "RETURN candidate_id,payload",
                    group=group_id,
                    ids=candidate_ids,
                )
                research_cases = {
                    row["candidate_id"]: row["payload"]
                    async for row in research_case_rows
                }

        items: list[dict[str, Any]] = []
        for row in rows:
            candidate = CompiledCandidate.model_validate_json(row["candidate"])
            _verify_candidate_identity(candidate)
            activity = (
                TransformationActivity.model_validate_json(row["activity"])
                if row["activity"] is not None
                else None
            )
            if activity is not None and (
                activity.candidate_id != candidate.candidate_id
                or activity.workspace_id != workspace_id
            ):
                raise ResearchStoreError("Stored candidate activity has an invalid scope.")
            check = (
                CandidateCheckResult.model_validate_json(checks[candidate.candidate_id])
                if candidate.candidate_id in checks
                else None
            )
            if check is not None and (
                check.candidate_id != candidate.candidate_id
                or check.workspace_id != workspace_id
                or check.candidate_hash != candidate.content_hash
            ):
                raise ResearchStoreError("Stored candidate check has an invalid scope.")
            admission = (
                AdmissionDecision.model_validate_json(admissions[candidate.candidate_id])
                if candidate.candidate_id in admissions
                else None
            )
            if admission is not None and (
                admission.candidate_id != candidate.candidate_id
                or admission.workspace_id != workspace_id
            ):
                raise ResearchStoreError("Stored candidate decision has an invalid scope.")
            numerical_fixture = (
                NumericalFixtureReceipt.model_validate_json(
                    numerical_fixtures[candidate.candidate_id]
                )
                if candidate.candidate_id in numerical_fixtures
                else None
            )
            if numerical_fixture is not None and (
                numerical_fixture.candidate_id != candidate.candidate_id
                or numerical_fixture.workspace_id != workspace_id
                or numerical_fixture.candidate_hash != candidate.content_hash
                or numerical_fixture.problem_spec_id != candidate.problem_spec_id
                or numerical_fixture.problem_spec_hash != candidate.problem_spec_hash
                or numerical_fixture.parent_refs != candidate.parents
                or numerical_fixture.performance_claim
            ):
                raise ResearchStoreError("Stored numerical fixture has an invalid scope.")
            research_case = research_cases.get(candidate.candidate_id)
            if research_case is not None:
                if not isinstance(research_case, dict):
                    raise ResearchStoreError("Stored research case has an invalid payload.")
                binding = ImplementationBindingReceipt.model_validate_json(
                    research_case["binding"]
                )
                experiment = ResearchCaseReceipt.model_validate_json(
                    research_case["result"]
                )
                if (
                    binding.workspace_id != workspace_id
                    or binding.candidate_id != candidate.candidate_id
                    or binding.candidate_hash != candidate.content_hash
                    or experiment.workspace_id != workspace_id
                    or experiment.candidate_id != candidate.candidate_id
                    or experiment.candidate_hash != candidate.content_hash
                    or experiment.binding_id != binding.binding_id
                    or experiment.binding_hash != binding.binding_hash
                ):
                    raise ResearchStoreError("Stored research case has an invalid scope.")

            candidate_data = candidate.model_dump(mode="json")
            candidate_data.pop("ir_json")
            activity_data = activity.model_dump(mode="json") if activity is not None else None
            if activity_data is not None:
                activity_data.pop("request_json")
                activity_data.pop("candidate_hash", None)
                activity_data.pop("compiler_context_hash", None)
                activity_data.pop("compiler_context_json", None)
            check_data = check.model_dump(mode="json") if check is not None else None
            if check_data is not None:
                check_data.pop("witness")
            fixture_data = None
            if numerical_fixture is not None:
                fixture_data = {
                    "result_id": numerical_fixture.result_id,
                    "result_hash": numerical_fixture.result_hash,
                    "candidate_id": numerical_fixture.candidate_id,
                    "problem_spec_id": numerical_fixture.problem_spec_id,
                    "outcome": numerical_fixture.outcome,
                    "created_at": numerical_fixture.created_at.isoformat(),
                    "suite_version": numerical_fixture.suite_version,
                    "execution_image": numerical_fixture.execution_image,
                    "seed": numerical_fixture.seed,
                    "dtype": numerical_fixture.dtype,
                    "tolerance": numerical_fixture.tolerance,
                    "checks": numerical_fixture.checks,
                    "error_code": numerical_fixture.error_code,
                    "fixture_scope": numerical_fixture.fixture_scope,
                    "performance_claim": False,
                }
            research_case_data = None
            if research_case is not None:
                research_case_data = {
                    "binding": binding.model_dump(mode="json"),
                    "result": experiment.model_dump(mode="json"),
                    "replayed": False,
                }
            items.append(
                {
                    "candidate": candidate_data,
                    "activity": activity_data,
                    "check": check_data,
                    "admission": admission.model_dump(mode="json") if admission else None,
                    "numerical_fixture": fixture_data,
                    "research_case": research_case_data,
                }
            )
        return items, int(count_row["total"]) if count_row else 0

    async def export_compiler_replay_bundle(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        activity_id: str,
    ) -> CompilerReplayBundle:
        """Export exact replay inputs and source locators, never raw paper HTML."""
        if self.driver is None:
            raise ResearchStoreError("Replay bundle export requires durable research storage.")
        group_id = workspace_group_id(workspace_id)
        async with self.driver.session(database=self.database) as session:
            result = await session.run(
                "MATCH (c:ResearchCandidate {candidate_id:$candidate_id,group_id:$group,"
                "workspace_id:$workspace_id}) "
                "MATCH (a:TransformationActivity {activity_id:$activity_id,group_id:$group,"
                "workspace_id:$workspace_id,candidate_id:$candidate_id})-[:PRODUCED]->(c) "
                "RETURN c.payload AS candidate,a.payload AS activity LIMIT 1",
                candidate_id=candidate_id,
                activity_id=activity_id,
                group=group_id,
                workspace_id=workspace_id,
            )
            row = await result.single()
            if row is None:
                raise ResearchReferenceNotFoundError("Candidate activity was not found.")
            candidate = CompiledCandidate.model_validate_json(row["candidate"])
            activity = TransformationActivity.model_validate_json(row["activity"])
            if activity.schema_version != "transformation-activity.v2":
                raise ResearchValidationError(
                    "This legacy activity lacks the immutable compiler snapshot "
                    "required for replay."
                )
            if activity.compiler_context_json is None:
                raise ResearchStoreError("Stored compiler activity has no replay context.")
            context = CompileContext.model_validate_json(activity.compiler_context_json)

            parent_ids = sorted(
                parent.entity_id for parent in candidate.parents
                if parent.entity_id.startswith("cand_")
            )
            parents_by_id: dict[str, CompiledCandidate] = {}
            if parent_ids:
                parent_result = await session.run(
                    "MATCH (p:ResearchCandidate {group_id:$group,workspace_id:$workspace_id}) "
                    "WHERE p.candidate_id IN $ids RETURN p.candidate_id AS id,p.payload AS payload",
                    group=group_id,
                    workspace_id=workspace_id,
                    ids=parent_ids,
                )
                async for parent_row in parent_result:
                    parent = CompiledCandidate.model_validate_json(parent_row["payload"])
                    _verify_candidate_identity(parent)
                    parents_by_id[str(parent_row["id"])] = parent
                if set(parents_by_id) != set(parent_ids):
                    raise ResearchStoreError("A replay bundle candidate parent is unavailable.")

            equation_ids = sorted({
                context.target_parent.entity_id,
                context.left.port.equation_id,
                context.right.port.equation_id,
            })
            if any(item.startswith("cand_") for item in equation_ids):
                raise ResearchStoreError(
                    "Compiler context has an invalid source equation reference."
                )
            source_result = await session.run(
                "MATCH (e:Evidence {group_id:$group,kind:'Equation'}) "
                "WHERE e.uuid IN $ids "
                "OPTIONAL MATCH (p:Evidence {group_id:$group,kind:'PaperVersion',"
                "paper_id:e.paper_id,paper_version:e.paper_version}) "
                "RETURN e.uuid AS equation_id,e.payload AS equation_payload,"
                "e.source_sha256 AS equation_hash,e.paper_id AS paper_id,"
                "e.paper_version AS paper_version,p.uuid AS paper_version_id,"
                "p.payload AS paper_payload,p.source_sha256 AS paper_hash",
                group=group_id,
                ids=equation_ids,
            )
            sources: list[ReplaySourceReference] = []
            source_keys: set[str] = set()
            contract_review_requirements = {
                (context.left.port.equation_id, context.left.port.symbol_name):
                    context.left.contract_hash,
                (context.right.port.equation_id, context.right.port.symbol_name):
                    context.right.contract_hash,
            }
            contract_reviews: list[Any] = []
            async for source_row in source_result:
                equation_id = str(source_row["equation_id"])
                equation_payload = self._payload_object(
                    str(source_row["equation_payload"]), label="replay source equation"
                )
                paper_payload = self._payload_object(
                    str(source_row["paper_payload"]), label="replay source paper"
                ) if source_row["paper_payload"] is not None else {}
                version = source_row["paper_version"]
                if (
                    type(version) is not int
                    or not isinstance(source_row["paper_version_id"], str)
                    or not isinstance(source_row["paper_hash"], str)
                ):
                    raise ResearchValidationError(
                        "Replay bundle requires a versioned, hash-addressable HTML source."
                    )
                sources.append(ReplaySourceReference(
                    equation_id=equation_id,
                    equation_source_hash=(
                        source_row["equation_hash"]
                        if isinstance(source_row["equation_hash"], str)
                        else source_hash(str(source_row["equation_payload"]))
                    ),
                    paper_id=str(source_row["paper_id"]),
                    paper_version=version,
                    paper_version_id=source_row["paper_version_id"],
                    paper_html_hash=source_row["paper_hash"],
                    source_url=str(paper_payload.get("source_url") or ""),
                    anchor=str(equation_payload.get("anchor") or ""),
                    anchor_is_source=equation_payload.get("anchor_is_source") is True,
                ))
                source_keys.add(f"equation:{equation_id}:{version}")
                source_keys.add(f"paper:{source_row['paper_version_id']}:{version}")

                for (review_equation_id, symbol_name), expected_hash in (
                    contract_review_requirements.items()
                ):
                    if review_equation_id != equation_id:
                        continue
                    review_result = await session.run(
                        "MATCH (r:ContractReview {group_id:$group})-[:REVIEWS]->"
                        "(e:Evidence {uuid:$equation_id,group_id:$group,kind:'Equation'}) "
                        "WHERE r.symbol_name=$symbol_name RETURN r.payload AS payload "
                        "ORDER BY r.reviewed_at DESC,r.uuid DESC LIMIT 16",
                        group=group_id,
                        equation_id=equation_id,
                        symbol_name=symbol_name,
                    )
                    matched = None
                    async for review_row in review_result:
                        review = ContractReview.model_validate_json(review_row["payload"])
                        if (
                            review.decision == "accepted"
                            and review.reviewed_contract is not None
                            and self._stable_hash(
                                review.reviewed_contract.model_dump(mode="json")
                            ) == expected_hash
                        ):
                            matched = review
                            break
                    if matched is None:
                        raise ResearchStoreError(
                            "The exact contract review used by the compiler is unavailable."
                        )
                    contract_reviews.append(matched)
            if {item.equation_id for item in sources} != set(equation_ids):
                raise ResearchValidationError(
                    "A compiler source no longer resolves to an authorized HTML equation."
                )

            lineage_result = await session.run(
                "MATCH (a:LineageAssertion {group_id:$group}) "
                "WHERE a.source_key IN $keys OR a.target_key IN $keys "
                "OPTIONAL MATCH (a)-[:HAS_REVIEW]->(r:LineageReview {group_id:$group}) "
                "WITH a,r ORDER BY r.reviewed_at DESC,r.review_id DESC "
                "WITH a,collect(r.payload) AS reviews ORDER BY a.created_at,a.assertion_id "
                "RETURN a.payload AS payload,reviews LIMIT 201",
                group=group_id,
                keys=sorted(source_keys),
            )
            lineage_rows = [item async for item in lineage_result]
            if len(lineage_rows) > 200:
                raise ResearchValidationError("Replay bundle source lineage exceeds 200 records.")
            lineage = [
                self._lineage_record_with_reviews(item["payload"], item["reviews"])
                for item in lineage_rows
            ]

            compatibility_result = await session.run(
                "MATCH (m:CompatibilityMapping {mapping_id:$mapping_id,group_id:$group})-"
                "[:HAS_REVIEW]->(r:CompatibilityReview {group_id:$group}) "
                "RETURN r.payload AS payload ORDER BY r.reviewed_at,r.review_id LIMIT 17",
                mapping_id=context.mapping.mapping_id,
                group=group_id,
            )
            compatibility_reviews = [
                CompatibilityReview.model_validate_json(item["payload"])
                async for item in compatibility_result
            ]
            if len(compatibility_reviews) > 16:
                raise ResearchValidationError("Replay bundle has too many mapping reviews.")

            proposal = None
            proposal_review = None
            if activity.source_proposal_id is not None:
                proposal_result = await session.run(
                    "MATCH (p:ResearchProposal {proposal_id:$proposal_id,group_id:$group}) "
                    "OPTIONAL MATCH (p)-[:HAS_REVIEW]->"
                    "(r:ResearchProposalReview {group_id:$group}) "
                    "WITH p,r ORDER BY r.reviewed_at DESC,r.review_id DESC "
                    "RETURN p.payload AS proposal,collect(r.payload) AS reviews LIMIT 1",
                    proposal_id=activity.source_proposal_id,
                    group=group_id,
                )
                proposal_row = await proposal_result.single()
                if proposal_row is None:
                    raise ResearchStoreError("Compiled proposal provenance is unavailable.")
                proposal = ResearchProposal.model_validate_json(proposal_row["proposal"])
                review_payloads = [item for item in proposal_row["reviews"] if item is not None]
                if len(review_payloads) != 1:
                    raise ResearchStoreError("Proposal review provenance is incomplete.")
                proposal_review = ProposalReviewRecord.model_validate_json(review_payloads[0])

            check_result = await session.run(
                "MATCH (:ResearchCandidate {candidate_id:$candidate_id,group_id:$group})-"
                "[:HAS_CANDIDATE_CHECK]->(r:ResearchCandidateCheck {group_id:$group}) "
                "RETURN r.payload AS payload ORDER BY r.created_at,r.check_id LIMIT 33",
                candidate_id=candidate_id,
                group=group_id,
            )
            checks = [CandidateCheckResult.model_validate_json(item["payload"])
                      async for item in check_result]
            admission_result = await session.run(
                "MATCH (:ResearchCandidate {candidate_id:$candidate_id,group_id:$group})-"
                "[:HAS_ADMISSION_DECISION]->(r:ResearchAdmissionDecision {group_id:$group}) "
                "RETURN r.payload AS payload, r.replay_input_payload AS replay_input_payload "
                "ORDER BY r.created_at,r.decision_id LIMIT 33",
                candidate_id=candidate_id,
                group=group_id,
            )
            admissions = []
            admission_replay_inputs = []
            async for item in admission_result:
                admissions.append(AdmissionDecision.model_validate_json(item["payload"]))
                if item["replay_input_payload"] is not None:
                    admission_replay_inputs.append(
                        AdmissionReplayInput.model_validate_json(item["replay_input_payload"])
                    )
            fixture_result = await session.run(
                "MATCH (:ResearchCandidate {candidate_id:$candidate_id,group_id:$group})-"
                "[:HAS_NUMERICAL_FIXTURE_RESULT]->(r:ResearchNumericalFixtureResult "
                "{group_id:$group}) RETURN r.payload AS payload "
                "ORDER BY r.created_at,r.result_id LIMIT 33",
                candidate_id=candidate_id,
                group=group_id,
            )
            fixtures = [NumericalFixtureReceipt.model_validate_json(item["payload"])
                        async for item in fixture_result]
            research_case_result = await session.run(
                "MATCH (:ResearchCandidate {candidate_id:$candidate_id,group_id:$group})-"
                "[:HAS_IMPLEMENTATION_BINDING]->"
                "(b:ResearchImplementationBinding {group_id:$group})-"
                "[:PRODUCED_EXPERIMENT_RESULT]->"
                "(r:ResearchExperimentResult {group_id:$group}) "
                "RETURN b.payload AS binding,r.payload AS result "
                "ORDER BY r.created_at,r.result_id LIMIT 33",
                candidate_id=candidate_id,
                group=group_id,
            )
            implementation_bindings = []
            research_cases = []
            async for item in research_case_result:
                implementation_bindings.append(
                    ImplementationBindingReceipt.model_validate_json(item["binding"])
                )
                research_cases.append(
                    ResearchCaseReceipt.model_validate_json(item["result"])
                )
            review_ids = {ref for item in admission_replay_inputs for ref in item.review_result_ids}
            review_rows = await session.run(
                "MATCH (r:ResearchProtocolReview {group_id:$group}) "
                "WHERE r.review_id IN $ids RETURN r.payload AS payload ORDER BY r.review_id",
                group=group_id, ids=sorted(review_ids),
            )
            protocol_reviews = [ResearchProtocolReview.model_validate_json(item["payload"])
                                async for item in review_rows]

        if any(len(items) > 32 for items in (
            checks, admissions, fixtures, implementation_bindings, research_cases
        )):
            raise ResearchValidationError("Replay bundle result history exceeds its bounded limit.")
        try:
            return make_compiler_replay_bundle(
                workspace_id=workspace_id,
                candidate=candidate,
                activity=activity,
                parent_candidates=tuple(parents_by_id[key] for key in parent_ids),
                sources=tuple(sources),
                lineage_assertions=tuple(lineage),
                compatibility_reviews=tuple(compatibility_reviews),
                contract_reviews=tuple(contract_reviews),
                proposal=proposal,
                proposal_review=proposal_review,
                candidate_checks=tuple(checks),
                admission_decisions=tuple(admissions),
                admission_replay_inputs=tuple(admission_replay_inputs),
                numerical_fixtures=tuple(fixtures),
                implementation_bindings=tuple(implementation_bindings),
                research_cases=tuple(research_cases),
                protocol_reviews=tuple(protocol_reviews),
            )
        except ValueError as exc:
            raise ResearchStoreError(
                "Stored candidate records cannot form a replay bundle."
            ) from exc
