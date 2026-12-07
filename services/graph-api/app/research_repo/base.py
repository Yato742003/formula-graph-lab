"""Core connection lifecycle and shared endpoint/receipt helpers."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

from app.analysis_versions import canonical_json, source_hash
from app.compatibility import (
    PortDescriptor,
    PortReference,
    ResolvedDependency,
)
from app.research_compiler import (
    ParentRef,
    ResolvedFeatureMap,
)
from app.research_repo.errors import (
    IdempotencyConflictError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)
from app.symbol_contracts import ReviewedContractValue

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.research_store import Neo4jResearchStore


class ResearchBaseMixin:
    def __init__(self, driver=None, *, database: str = "neo4j"):
        self.driver = driver
        self.database = database
        # In-memory storage for offline testing when driver is None
        self._mem_specs: dict[str, dict[str, Any]] = {}
        self._mem_idemp: dict[str, dict[str, Any]] = {}
        self._mem_campaigns: dict[str, dict[str, Any]] = {}
        self._mem_assertions: dict[str, dict[str, Any]] = {}
        self._mem_lineage_reviews: dict[str, list[dict[str, Any]]] = {}
        self._mem_papers: dict[str, dict[str, Any]] = {}
        self._mem_compat_mappings: dict[str, dict[str, Any]] = {}
        self._mem_compat_assessments: dict[str, dict[str, Any]] = {}
        self._mem_compat_reviews: dict[str, list[dict[str, Any]]] = {}
        self._mem_evolutions: dict[str, dict[str, Any]] = {}

    @classmethod
    def connect(
        cls, uri: str, user: str, password: str, *, database: str = "neo4j"
    ) -> Neo4jResearchStore:
        from neo4j import AsyncGraphDatabase

        return cls(AsyncGraphDatabase.driver(uri, auth=(user, password)), database=database)

    async def close(self) -> None:
        if self.driver is not None:
            await self.driver.close()

    async def initialize(self) -> None:
        if self.driver is None:
            return
        constraints = [
            ("ProblemSpec", "fgl_problem_spec_id", "spec_id"),
            ("ResearchCampaign", "fgl_research_campaign_id", "campaign_id"),
            ("ResearchIdempotency", "fgl_research_idempotency_key", "key"),
            ("LineageAssertion", "fgl_lineage_assertion_id", "assertion_id"),
            ("LineageReview", "fgl_lineage_review_id", "review_id"),
            ("CompatibilityMapping", "fgl_compatibility_mapping_id", "mapping_id"),
            ("CompatibilityReview", "fgl_compatibility_review_id", "review_id"),
            ("ResearchCandidate", "fgl_research_candidate_id", "candidate_id"),
            ("ResearchCandidateCheck", "fgl_research_candidate_check_id", "check_id"),
            ("ResearchProposal", "fgl_research_proposal_id", "proposal_id"),
            ("ResearchProposalReview", "fgl_research_proposal_review_id", "review_id"),
            ("ResearchAdmissionDecision", "fgl_research_admission_decision_id", "decision_id"),
            (
                "ResearchNumericalFixtureResult",
                "fgl_research_numerical_fixture_result_id",
                "result_id",
            ),
            ("TransformationActivity", "fgl_transformation_activity_id", "activity_id"),
            ("ResearchPaperCoverage", "fgl_research_paper_coverage_id", "coverage_id"),
            ("ResearchWorkspaceLock", "fgl_research_workspace_lock", "group_id"),
            ("EvolutionCampaign", "fgl_evolution_campaign_id", "evolution_id"),
        ]
        for label, constraint, prop in constraints:
            await self.driver.execute_query(
                f"CREATE CONSTRAINT {constraint} IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE",
                database_=self.database,
            )

    @staticmethod
    def _payload_object(payload: str, *, label: str) -> dict[str, Any]:
        try:
            value = json.loads(payload)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ResearchStoreError(f"Stored {label} payload is invalid.") from exc
        if not isinstance(value, dict):
            raise ResearchStoreError(f"Stored {label} payload is invalid.")
        return value

    @staticmethod
    def _stable_hash(value: object) -> str:
        return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()

    async def _resolve_lineage_endpoint(
        self,
        session,
        *,
        group_id: str,
        endpoint,
    ):
        """Resolve a browser-supplied paper/equation reference to immutable Evidence."""
        kind = "PaperVersion" if endpoint.kind == "paper" else "Equation"
        result = await session.run(
            """
            MATCH (e:Evidence {group_id: $group, kind: $kind})
            WHERE (e.uuid = $identifier OR e.logical_id = $identifier OR
                   ($kind = 'PaperVersion' AND e.paper_id = $identifier))
              AND ($version IS NULL OR e.paper_version = $version)
            RETURN e.uuid AS uuid, e.paper_version AS version
            LIMIT 2
            """,
            group=group_id,
            kind=kind,
            identifier=endpoint.id,
            version=endpoint.version,
        )
        rows = [row async for row in result]
        if len(rows) != 1:
            raise ResearchReferenceNotFoundError(
                "Source endpoint was not found uniquely in this workspace."
            )
        row = rows[0]
        version = row["version"]
        if version is None:
            raise ResearchReferenceNotFoundError("Source endpoint has no immutable version.")
        return endpoint.model_copy(update={"id": str(row["uuid"]), "version": int(version)})

    async def _resolve_lineage_evidence(
        self,
        session,
        *,
        group_id: str,
        evidence,
        endpoint_ids: set[str],
    ):
        result = await session.run(
            """
            MATCH (e:Evidence {group_id: $group})
            WHERE e.kind IN ['Section', 'Equation']
              AND (e.uuid = $identifier OR e.logical_id = $identifier)
            OPTIONAL MATCH (e)-[r:EVIDENCE_RELATION {group_id: $group}]-()
            OPTIONAL MATCH path = (e)-[:EVIDENCE_RELATION*1..3]-
                                  (endpoint:Evidence {group_id: $group})
            WHERE endpoint.uuid IN $endpoint_ids
              AND all(n IN nodes(path) WHERE n.group_id = $group)
              AND all(edge IN relationships(path) WHERE edge.group_id = $group)
            RETURN e.uuid AS uuid, e.payload AS payload, e.source_sha256 AS source_sha256,
                   collect(DISTINCT r.source_anchor) AS anchors,
                   collect(DISTINCT endpoint.uuid) AS endpoint_ids
            LIMIT 2
            """,
            group=group_id,
            identifier=evidence.source_entity_id,
            endpoint_ids=list(endpoint_ids),
        )
        rows = [row async for row in result]
        if len(rows) != 1 or (
            str(rows[0]["uuid"]) not in endpoint_ids and not rows[0]["endpoint_ids"]
        ):
            raise ResearchReferenceNotFoundError(
                "Lineage evidence was not found in the asserted endpoint scope."
            )
        row = rows[0]
        payload = str(row["payload"])
        payload_object = self._payload_object(payload, label="evidence")
        if payload_object.get("anchor_is_source") is False:
            raise ResearchValidationError(
                "Generated anchors cannot act as original source evidence."
            )
        anchors = {str(anchor) for anchor in row["anchors"] if anchor}
        payload_anchor = payload_object.get("anchor")
        if isinstance(payload_anchor, str) and payload_anchor:
            anchors.add(payload_anchor)
        if evidence.anchor not in anchors:
            raise ResearchValidationError("Lineage evidence anchor is not source-backed.")
        actual_hash = row["source_sha256"]
        if not isinstance(actual_hash, str) or len(actual_hash) != 64:
            actual_hash = source_hash(payload)
        if evidence.source_hash != actual_hash:
            raise ResearchValidationError("Lineage evidence hash does not match its source.")
        return evidence.model_copy(
            update={"source_entity_id": str(row["uuid"]), "source_hash": actual_hash}
        )

    async def _resolve_compatibility_port(
        self,
        session,
        *,
        group_id: str,
        port: PortDescriptor | PortReference,
    ) -> tuple[PortDescriptor, ResolvedDependency]:
        """Resolve one port from Equation/Symbol/ContractReview records, never request claims."""
        equation_result = await session.run(
            """
            MATCH (e:Evidence {group_id: $group, kind: 'Equation'})
            WHERE e.uuid = $identifier OR e.logical_id = $identifier
            RETURN e.uuid AS uuid, e.payload AS payload, e.paper_version AS version
            LIMIT 2
            """,
            group=group_id,
            identifier=port.equation_id,
        )
        equations = [row async for row in equation_result]
        if len(equations) != 1:
            raise ResearchReferenceNotFoundError(
                "Port equation was not found uniquely in this workspace."
            )
        equation = equations[0]
        version = int(equation["version"] or 1)
        if port.version != version:
            raise ResearchValidationError("Port version does not match the stored equation.")

        symbols_result = await session.run(
            """
            MATCH (e:Evidence {uuid: $equation_id, group_id: $group, kind: 'Equation'})
                  -[:EVIDENCE_RELATION {group_id: $group}]->
                  (s:Evidence {group_id: $group, kind: 'Symbol'})
            RETURN s.uuid AS uuid, s.payload AS payload
            """,
            group=group_id,
            equation_id=equation["uuid"],
        )
        symbols = []
        async for row in symbols_result:
            symbol_payload = self._payload_object(str(row["payload"]), label="symbol")
            if symbol_payload.get("notation") == port.symbol_name:
                symbols.append((row, symbol_payload))
        if len(symbols) != 1:
            raise ResearchReferenceNotFoundError(
                "Port symbol was not found uniquely in the stored equation scope."
            )
        symbol, symbol_payload = symbols[0]

        reviews_result = await session.run(
            """
            MATCH (r:ContractReview {group_id: $group})-[:REVIEWS]->
                  (e:Evidence {uuid: $equation_id, group_id: $group, kind: 'Equation'})
            WHERE r.symbol_name = $symbol_name
            RETURN r.uuid AS uuid, r.payload AS payload, r.reviewed_at AS reviewed_at
            ORDER BY r.reviewed_at DESC, r.uuid DESC
            LIMIT 1
            """,
            group=group_id,
            equation_id=equation["uuid"],
            symbol_name=port.symbol_name,
        )
        review = await reviews_result.single()
        contract = symbol_payload
        review_payload: dict[str, Any] | None = None
        accepted_contract = False
        if review is not None:
            review_payload = self._payload_object(str(review["payload"]), label="contract review")
            reviewed_contract = review_payload.get("reviewed_contract")
            if (
                review_payload.get("decision") == "accepted"
                and review_payload.get("scope") == str(equation["uuid"])
                and isinstance(reviewed_contract, dict)
            ):
                contract = reviewed_contract
                accepted_contract = True

        shape_value = contract.get("shape")
        shape = tuple(shape_value) if isinstance(shape_value, list) else None
        domain = {
            "positive": "strictly_positive_real",
            "non_negative": "non_negative_real",
        }.get(str(contract.get("domain", "unknown")), str(contract.get("domain", "unknown")))
        if accepted_contract and contract.get("category") == "function":
            domain = contract.get("feature_output_domain") or "unknown"
        if domain not in {
            "real",
            "strictly_positive_real",
            "non_negative_real",
            "integer",
            "positive_integer",
            "complex",
            "probability_simplex",
            "unit_interval",
            "boolean",
            "unknown",
        }:
            domain = "unknown"
        resolved = PortDescriptor(
            equation_id=str(equation["uuid"]),
            version=version,
            scoped_symbol_id=str(symbol["uuid"]),
            symbol_name=port.symbol_name,
            domain=domain,
            domain_is_reviewed=accepted_contract,
            shape=shape,
            normalization=(
                contract.get("normalization", "unknown") if accepted_contract else "unknown"
            ),
            mask=contract.get("mask", "missing") if accepted_contract else "missing",
            causal=contract.get("causal") if accepted_contract else None,
            resource_class=(
                contract.get("resource_class", "unknown") if accepted_contract else "unknown"
            ),
        )
        analysis_result = await session.run(
            """
            MATCH (a:FormulaAnalysisVersion {group_id: $group})-[:ANALYZES]->
                  (e:Evidence {uuid: $equation_id, group_id: $group, kind: 'Equation'})
            WHERE coalesce(a.retired, false) = false
            RETURN a.uuid AS uuid, a.source_hash AS source_hash, a.payload AS payload
            ORDER BY a.created_at DESC, a.uuid DESC
            LIMIT 1
            """,
            group=group_id,
            equation_id=equation["uuid"],
        )
        analysis = await analysis_result.single()
        dependency_hash = self._stable_hash(
            {
                "equation": self._payload_object(str(equation["payload"]), label="equation"),
                "symbol_uuid": str(symbol["uuid"]),
                "symbol": symbol_payload,
                "analysis": dict(analysis) if analysis is not None else None,
                "review": review_payload,
            }
        )
        return resolved, ResolvedDependency(
            entity_id=f"{equation['uuid']}:{symbol['uuid']}",
            version=version,
            content_hash=dependency_hash,
        )

    async def _resolve_compiler_feature_map(
        self,
        session,
        *,
        group_id: str,
        workspace_id: str,
        port: PortDescriptor,
    ) -> tuple[ResolvedFeatureMap, ResolvedDependency]:
        resolved, dependency = await self._resolve_compatibility_port(
            session,
            group_id=group_id,
            port=port,
        )
        if not resolved.domain_is_reviewed or resolved.domain != "strictly_positive_real":
            raise ResearchValidationError("Feature maps require a reviewed positive-real contract.")

        equation_result = await session.run(
            "MATCH (e:Evidence {uuid:$uuid, group_id:$group, kind:'Equation'}) "
            "RETURN e.payload AS payload, e.source_sha256 AS source_hash LIMIT 1",
            uuid=resolved.equation_id,
            group=group_id,
        )
        equation = await equation_result.single()
        if equation is None:
            raise ResearchReferenceNotFoundError("Feature-map equation is unavailable.")
        source_payload_text = str(equation["payload"])
        source_digest = equation["source_hash"]
        if not isinstance(source_digest, str) or len(source_digest) != 64:
            source_digest = source_hash(source_payload_text)

        review_result = await session.run(
            "MATCH (r:ContractReview {group_id:$group})-[:REVIEWS]->"
            "(e:Evidence {uuid:$uuid, group_id:$group, kind:'Equation'}) "
            "WHERE r.symbol_name=$symbol_name "
            "RETURN r.payload AS payload ORDER BY r.reviewed_at DESC, r.uuid DESC LIMIT 1",
            group=group_id,
            uuid=resolved.equation_id,
            symbol_name=resolved.symbol_name,
        )
        review_row = await review_result.single()
        if review_row is None:
            raise ResearchValidationError("A human feature-map contract review is required.")
        review = self._payload_object(str(review_row["payload"]), label="contract review")
        if review.get("decision") != "accepted" or review.get("scope") != resolved.equation_id:
            raise ResearchValidationError("The current feature-map contract is not accepted.")
        try:
            contract = ReviewedContractValue.model_validate(review.get("reviewed_contract"))
        except (TypeError, ValueError) as exc:
            raise ResearchValidationError("The stored feature-map contract is invalid.") from exc
        if contract.feature_rank is None:
            raise ResearchValidationError(
                "A reviewed feature-map rank is required for compilation."
            )
        return (
            ResolvedFeatureMap(
                workspace_id=workspace_id,
                port=resolved,
                source_hash=source_digest,
                contract_hash=self._stable_hash(contract.model_dump(mode="json")),
                dependency_hash=dependency.content_hash,
                feature_rank=contract.feature_rank,
            ),
            dependency,
        )

    async def _resolve_compiler_target(
        self,
        session,
        *,
        group_id: str,
        target_id: str,
    ) -> tuple[ParentRef, ResolvedDependency]:
        result = await session.run(
            "MATCH (e:Evidence {group_id:$group, kind:'Equation'}) "
            "WHERE e.uuid=$identifier OR e.logical_id=$identifier "
            "RETURN e.uuid AS uuid, e.payload AS payload, e.source_sha256 AS source_hash, "
            "e.paper_version AS version LIMIT 2",
            group=group_id,
            identifier=target_id,
        )
        rows = [row async for row in result]
        if len(rows) != 1:
            raise ResearchReferenceNotFoundError(
                "Target equation was not found uniquely in this workspace."
            )
        row = rows[0]
        if str(row["uuid"]) != target_id:
            raise ResearchValidationError("Target must use its canonical stored equation ID.")
        raw_payload = str(row["payload"])
        source_digest = row["source_hash"]
        if not isinstance(source_digest, str) or len(source_digest) != 64:
            source_digest = source_hash(raw_payload)
        analysis_result = await session.run(
            "MATCH (a:FormulaAnalysisVersion {group_id:$group})-[:ANALYZES]->"
            "(e:Evidence {uuid:$uuid, group_id:$group, kind:'Equation'}) "
            "WHERE coalesce(a.retired,false)=false "
            "RETURN a.uuid AS uuid, a.source_hash AS source_hash, a.payload AS payload "
            "ORDER BY a.created_at DESC, a.uuid DESC LIMIT 1",
            group=group_id,
            uuid=target_id,
        )
        analysis = await analysis_result.single()
        dependency_hash = self._stable_hash(
            {
                "source_hash": source_digest,
                "equation": self._payload_object(raw_payload, label="target equation"),
                "analysis": dict(analysis) if analysis is not None else None,
            }
        )
        version = int(row["version"] or 1)
        parent = ParentRef(entity_id=target_id, version=version, content_hash=dependency_hash)
        return parent, ResolvedDependency(
            entity_id=target_id,
            version=version,
            content_hash=dependency_hash,
        )

    @staticmethod
    async def _read_create_receipt(
        tx,
        key: str,
        group_id: str,
        intent_hash: str,
    ) -> str | None:
        result = await tx.run(
            "MATCH (r:ResearchIdempotency {key: $key}) "
            "RETURN r.group_id AS group_id, r.intent_hash AS intent_hash, "
            "r.payload AS payload LIMIT 1",
            key=key,
        )
        row = await result.single()
        if row is None:
            return None
        if row["group_id"] != group_id or row["intent_hash"] != intent_hash:
            raise IdempotencyConflictError("Create retry key conflicts with prior content.")
        return row["payload"]

    @staticmethod
    async def _save_create_receipt(
        tx,
        key: str,
        group_id: str,
        intent_hash: str,
        payload: str,
    ) -> None:
        result = await tx.run(
            "MERGE (r:ResearchIdempotency {key: $key}) "
            "ON CREATE SET r.group_id = $group, r.intent_hash = $intent_hash, "
            "r.payload = $payload "
            "RETURN r.group_id AS group_id, r.intent_hash AS intent_hash, "
            "r.payload AS payload",
            key=key,
            group=group_id,
            intent_hash=intent_hash,
            payload=payload,
        )
        row = await result.single(strict=True)
        if (
            row["group_id"] != group_id
            or row["intent_hash"] != intent_hash
            or row["payload"] != payload
        ):
            raise IdempotencyConflictError("Create retry key conflicts with prior content.")
