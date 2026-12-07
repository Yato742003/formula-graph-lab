"""Compatibility mapping create/list/review methods."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.analysis_versions import canonical_json
from app.compatibility import (
    COMPATIBILITY_POLICY_VERSION,
    CompatibilityAssessment,
    CompatibilityEvidence,
    CompatibilityReview,
    PortMapping,
    PortMappingCreateRequest,
    ResolvedDependency,
    assess_mapping,
    compute_dependency_fingerprint,
    generate_mapping_id,
)
from app.episodes import workspace_group_id
from app.research_lock import lock_research_workspace
from app.research_repo.errors import (
    IdempotencyConflictError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)

logger = logging.getLogger(__name__)


class CompatibilityMixin:
    @staticmethod
    def _compatibility_reviews(
        review_payloads: list[str] | list[dict[str, Any]],
    ) -> list[CompatibilityReview]:
        return [
            CompatibilityReview.model_validate_json(item)
            if isinstance(item, str)
            else CompatibilityReview.model_validate(item)
            for item in review_payloads
            if item is not None
        ]

    @classmethod
    def _effective_compatibility(
        cls,
        mapping: PortMapping,
        initial: CompatibilityAssessment,
        dependencies: tuple[ResolvedDependency, ...],
        review_payloads: list[str] | list[dict[str, Any]],
    ) -> tuple[PortMapping, CompatibilityAssessment]:
        reviews = cls._compatibility_reviews(review_payloads)
        if initial.policy_version != COMPATIBILITY_POLICY_VERSION:
            return mapping, initial.model_copy(
                update={
                    "freshness": "stale",
                    "usable": False,
                    "reasons": tuple(sorted(set((*initial.reasons, "policy_version_changed")))),
                }
            )
        latest = (
            max(reviews, key=lambda item: (item.reviewed_at, item.review_id)) if reviews else None
        )
        effective_mapping = mapping
        binding_approved = (
            latest is not None
            and latest.decision == "reviewed"
            and latest.dependency_fingerprint == initial.dependency_fingerprint
        )
        if binding_approved:
            effective_mapping = mapping.model_copy(update={"explicit_binding_reviewed": True})
        assessment = assess_mapping(
            effective_mapping,
            dependencies,
            expected_fingerprint=initial.dependency_fingerprint,
        )
        if latest is not None and binding_approved:
            assessment = assessment.model_copy(
                update={
                    "reasons": tuple(sorted(set((*assessment.reasons, "human_binding_approved")))),
                    "evidence_refs": (latest.review_id,),
                }
            )
        if latest is not None and latest.decision == "rejected":
            assessment = assessment.model_copy(
                update={
                    "status": "incompatible",
                    "usable": False,
                    "reasons": tuple(sorted(set((*assessment.reasons, "human_review_rejected")))),
                }
            )
        return effective_mapping, assessment

    async def _current_compatibility_dependencies(
        self,
        session,
        *,
        group_id: str,
        mapping: PortMapping,
    ) -> tuple[ResolvedDependency, ...]:
        _, producer = await self._resolve_compatibility_port(
            session,
            group_id=group_id,
            port=mapping.producer_port,
        )
        _, consumer = await self._resolve_compatibility_port(
            session,
            group_id=group_id,
            port=mapping.consumer_port,
        )
        return producer, consumer

    async def create_compatibility_mapping(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        actor_role: str,
        request: PortMappingCreateRequest,
        idempotency_key: str | None = None,
        resolved_dependencies: tuple[ResolvedDependency, ...] | None = None,
        evidence: tuple[CompatibilityEvidence, ...] = (),
    ) -> tuple[PortMapping, CompatibilityAssessment]:
        """Create an immutable mapping from server-resolved source contracts only."""
        del actor_id, actor_role
        if resolved_dependencies or evidence:
            raise ResearchValidationError(
                "Compatibility dependencies and evidence are server-resolved."
            )
        if request.conversion_rule is not None:
            raise ResearchValidationError(
                "Conversion rules require the Sprint 5B DSL and are not executable in 5A."
            )
        if self.driver is None:
            raise ResearchStoreError(
                "Source-backed compatibility requires configured research storage."
            )

        group_id = workspace_group_id(workspace_id)
        receipt_key = (
            f"{group_id}:compatibility-create:{idempotency_key}" if idempotency_key else None
        )
        intent_hash = self._stable_hash(request.model_dump(mode="json"))

        async def create(tx):
            await lock_research_workspace(tx, group_id)
            if receipt_key:
                receipt = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
                if receipt is not None:
                    mapping_payload, assessment_payload = json.loads(receipt)
                    return (
                        PortMapping.model_validate(mapping_payload),
                        CompatibilityAssessment.model_validate(assessment_payload),
                    )
            producer, producer_dependency = await self._resolve_compatibility_port(
                tx,
                group_id=group_id,
                port=request.producer_port,
            )
            consumer, consumer_dependency = await self._resolve_compatibility_port(
                tx,
                group_id=group_id,
                port=request.consumer_port,
            )
            mapping_id = generate_mapping_id(
                workspace_id, producer, consumer, (producer_dependency, consumer_dependency)
            )
            mapping = PortMapping(
                mapping_id=mapping_id,
                workspace_id=workspace_id,
                producer_port=producer,
                consumer_port=consumer,
                explicit_binding_reviewed=False,
                conversion_rule=None,
                embedding_similarity=request.embedding_similarity,
            )
            assessment = assess_mapping(mapping, (producer_dependency, consumer_dependency))
            saved = await self._tx_create_compatibility_mapping(
                tx,
                group_id,
                workspace_id,
                mapping,
                assessment,
            )
            if receipt_key:
                await self._save_create_receipt(
                    tx,
                    receipt_key,
                    group_id,
                    intent_hash,
                    canonical_json([item.model_dump(mode="json") for item in saved]),
                )
            return saved

        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(create)

    @staticmethod
    async def _tx_create_compatibility_mapping(
        tx,
        group_id: str,
        workspace_id: str,
        mapping: PortMapping,
        assessment: CompatibilityAssessment,
    ) -> tuple[PortMapping, CompatibilityAssessment]:
        raw_mapping = canonical_json(mapping.model_dump(mode="json"))
        raw_assessment = canonical_json(assessment.model_dump(mode="json"))
        existing_result = await tx.run(
            """
            MATCH (m:CompatibilityMapping {mapping_id: $mapping_id})
            RETURN m.group_id AS group_id, m.mapping_payload AS mapping_payload,
                   m.assessment_payload AS assessment_payload
            LIMIT 1
            """,
            mapping_id=mapping.mapping_id,
        )
        existing = await existing_result.single()
        if existing is not None:
            if existing["group_id"] != group_id or existing["mapping_payload"] != raw_mapping:
                raise IdempotencyConflictError(
                    "Compatibility mapping identity conflicts with immutable content."
                )
            return (
                PortMapping.model_validate_json(existing["mapping_payload"]),
                CompatibilityAssessment.model_validate_json(existing["assessment_payload"]),
            )
        await tx.run(
            """
            CREATE (m:CompatibilityMapping {mapping_id: $mapping_id, group_id: $group,
                                             workspace_id: $workspace_id,
                                             mapping_payload: $mapping_payload,
                                             assessment_payload: $assessment_payload})
            """,
            mapping_id=mapping.mapping_id,
            group=group_id,
            workspace_id=workspace_id,
            mapping_payload=raw_mapping,
            assessment_payload=raw_assessment,
        )
        return mapping, assessment

    async def get_compatibility_mapping(
        self,
        *,
        workspace_id: str,
        mapping_id: str,
    ) -> tuple[PortMapping, CompatibilityAssessment] | None:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            raise ResearchStoreError(
                "Current compatibility dependencies require configured research storage."
            )

        async with self.driver.session(database=self.database) as session:
            result = await session.run(
                """
                MATCH (m:CompatibilityMapping {mapping_id: $mapping_id, group_id: $group})
                OPTIONAL MATCH (m)-[:HAS_REVIEW]->(r:CompatibilityReview {group_id: $group})
                RETURN m.mapping_payload AS mapping_payload,
                       m.assessment_payload AS assessment_payload,
                       collect(r.payload) AS reviews
                LIMIT 1
                """,
                mapping_id=mapping_id,
                group=group_id,
            )
            row = await result.single()
            if row is None:
                return None
            mapping = PortMapping.model_validate_json(row["mapping_payload"])
            dependencies = await self._current_compatibility_dependencies(
                session,
                group_id=group_id,
                mapping=mapping,
            )
            return self._effective_compatibility(
                mapping,
                CompatibilityAssessment.model_validate_json(row["assessment_payload"]),
                dependencies,
                row["reviews"],
            )

    async def list_compatibility_mappings(
        self,
        *,
        workspace_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        if self.driver is None:
            raise ResearchStoreError(
                "Current compatibility dependencies require configured research storage."
            )
        group_id = workspace_group_id(workspace_id)
        async with self.driver.session(database=self.database) as session:
            count_result = await session.run(
                "MATCH (m:CompatibilityMapping {group_id: $group}) RETURN count(m) AS total",
                group=group_id,
            )
            count_row = await count_result.single()
            rows = await session.run(
                """
                MATCH (m:CompatibilityMapping {group_id: $group})
                OPTIONAL MATCH (m)-[:HAS_REVIEW]->(r:CompatibilityReview {group_id: $group})
                RETURN m.mapping_payload AS mapping_payload,
                       m.assessment_payload AS assessment_payload,
                       collect(r.payload) AS reviews, m.mapping_id AS mapping_id
                ORDER BY mapping_id ASC SKIP $offset LIMIT $limit
                """,
                group=group_id,
                offset=offset,
                limit=limit,
            )
            items: list[dict[str, Any]] = []
            async for row in rows:
                mapping = PortMapping.model_validate_json(row["mapping_payload"])
                effective, assessment = self._effective_compatibility(
                    mapping,
                    CompatibilityAssessment.model_validate_json(row["assessment_payload"]),
                    await self._current_compatibility_dependencies(
                        session,
                        group_id=group_id,
                        mapping=mapping,
                    ),
                    row["reviews"],
                )
                items.append(
                    {
                        "mapping": effective.model_dump(mode="json"),
                        "assessment": assessment.model_dump(mode="json"),
                        "reviews": [
                            item.model_dump(mode="json")
                            for item in self._compatibility_reviews(row["reviews"])
                        ],
                    }
                )
            return items, int(count_row["total"]) if count_row else 0

    async def review_compatibility_mapping(
        self,
        *,
        workspace_id: str,
        mapping_id: str,
        reviewer_id: str,
        reviewer_role: str,
        decision: str,
        notes: str = "",
        idempotency_key: str = "",
    ) -> CompatibilityReview:
        if not idempotency_key:
            raise ResearchValidationError(
                "An idempotency key is required for compatibility review."
            )
        if self.driver is None:
            raise ResearchStoreError(
                "Source-backed compatibility requires configured research storage."
            )
        group_id = workspace_group_id(workspace_id)
        review_id = str(
            uuid5(
                NAMESPACE_URL,
                f"{group_id}/compatibility-review/{mapping_id}/{reviewer_id}/{idempotency_key}",
            )
        )
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(
                self._tx_review_compatibility_mapping,
                group_id,
                mapping_id,
                reviewer_id,
                reviewer_role,
                decision,
                notes,
                review_id,
            )

    async def _tx_review_compatibility_mapping(
        self,
        tx,
        group_id: str,
        mapping_id: str,
        reviewer_id: str,
        reviewer_role: str,
        decision: str,
        notes: str,
        review_id: str,
    ) -> CompatibilityReview:
        await lock_research_workspace(tx, group_id)
        mapping_result = await tx.run(
            """
            MATCH (m:CompatibilityMapping {mapping_id: $mapping_id, group_id: $group})
            SET m.review_lock = coalesce(m.review_lock, 0) + 1
            RETURN m.mapping_payload AS mapping_payload, m.assessment_payload AS assessment_payload
            LIMIT 1
            """,
            mapping_id=mapping_id,
            group=group_id,
        )
        mapping_row = await mapping_result.single()
        if mapping_row is None:
            raise ResearchReferenceNotFoundError(
                f"Mapping '{mapping_id}' not found in this workspace."
            )
        existing_result = await tx.run(
            """
            MATCH (r:CompatibilityReview {review_id: $review_id})
            RETURN r.group_id AS group_id, r.payload AS payload
            LIMIT 1
            """,
            review_id=review_id,
        )
        existing = await existing_result.single()
        if existing is not None:
            stored = CompatibilityReview.model_validate_json(existing["payload"])
            if (
                existing["group_id"] != group_id
                or stored.mapping_id != mapping_id
                or stored.reviewer_id != reviewer_id
                or stored.reviewer_role != reviewer_role
                or stored.decision != decision
                or stored.notes != notes
            ):
                raise IdempotencyConflictError(
                    "Compatibility review idempotency key conflicts with prior content."
                )
            return stored
        mapping = PortMapping.model_validate_json(mapping_row["mapping_payload"])
        initial = CompatibilityAssessment.model_validate_json(mapping_row["assessment_payload"])
        if initial.policy_version != COMPATIBILITY_POLICY_VERSION:
            raise ResearchValidationError(
                "Mapping policy is outdated; create a new assessment before review."
            )
        dependencies = await self._current_compatibility_dependencies(
            tx,
            group_id=group_id,
            mapping=mapping,
        )
        if compute_dependency_fingerprint(dependencies) != initial.dependency_fingerprint:
            raise ResearchValidationError(
                "Mapping is stale; create a new assessment before review."
            )
        review = CompatibilityReview(
            review_id=review_id,
            mapping_id=mapping_id,
            reviewer_id=reviewer_id,
            reviewer_role=reviewer_role,
            decision=decision,
            notes=notes,
            reviewed_at=datetime.now(UTC).isoformat(),
            dependency_fingerprint=initial.dependency_fingerprint,
        )
        await tx.run(
            """
            MATCH (m:CompatibilityMapping {mapping_id: $mapping_id, group_id: $group})
            CREATE (r:CompatibilityReview {review_id: $review_id, group_id: $group,
                                            payload: $payload, reviewed_at: $reviewed_at})
            CREATE (m)-[:HAS_REVIEW]->(r)
            """,
            mapping_id=mapping_id,
            group=group_id,
            review_id=review_id,
            payload=canonical_json(review.model_dump(mode="json")),
            reviewed_at=review.reviewed_at,
        )
        return review
