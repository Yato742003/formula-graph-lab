"""ProblemSpec freeze/get/list methods."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from uuid import uuid4

from app.analysis_versions import canonical_json
from app.episodes import workspace_group_id
from app.observability import emit_event
from app.problem_spec import (
    ProblemDefinition,
    ProblemSpecSnapshot,
    definition_hash,
    generate_campaign_id,
    generate_spec_id,
)
from app.research_repo.errors import (
    IdempotencyConflictError,
    ParentSpecNotFoundError,
)

logger = logging.getLogger(__name__)


class ProblemSpecsMixin:
    async def freeze_problem_spec(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        actor_role: str,
        idempotency_key: str,
        definition: ProblemDefinition,
        parent_spec_id: str | None = None,
    ) -> tuple[ProblemSpecSnapshot, bool]:
        group_id = workspace_group_id(workspace_id)
        content_hash = definition_hash(definition)
        intent_payload = canonical_json([content_hash, parent_spec_id])
        intent_hash = hashlib.sha256(intent_payload.encode("utf-8")).hexdigest()
        idemp_key = f"{group_id}:problemspec:{idempotency_key}"

        if self.driver is None:
            # In-memory execution
            existing_rec = self._mem_idemp.get(idemp_key)
            if existing_rec is not None:
                if existing_rec["intent_hash"] == intent_hash:
                    return ProblemSpecSnapshot.model_validate_json(existing_rec["payload"]), True
                raise IdempotencyConflictError(
                    "Idempotency key reused with altered problem spec intent."
                )

            version = 1
            if parent_spec_id is not None:
                parent = self._mem_specs.get(parent_spec_id)
                if parent is None or parent["group_id"] != group_id:
                    raise ParentSpecNotFoundError(
                        f"Parent spec '{parent_spec_id}' not found in this workspace."
                    )
                version = parent["version"] + 1

            spec_id = generate_spec_id(workspace_id, content_hash, parent_spec_id, version)
            campaign_id = generate_campaign_id(workspace_id, spec_id)
            now_iso = datetime.now(UTC).isoformat()

            existing_spec = self._mem_specs.get(spec_id)
            if existing_spec is not None:
                existing = ProblemSpecSnapshot.model_validate_json(existing_spec["payload"])
                self._mem_idemp[idemp_key] = {
                    "key": idemp_key,
                    "spec_id": spec_id,
                    "intent_hash": intent_hash,
                    "payload": existing_spec["payload"],
                }
                return existing, False

            snapshot = ProblemSpecSnapshot(
                schema_version="problem-spec.v1",
                content_hash=content_hash,
                spec_id=spec_id,
                workspace_id=workspace_id,
                parent_spec_id=parent_spec_id,
                version=version,
                campaign_id=campaign_id,
                created_by=actor_id,
                created_at=now_iso,
                definition=definition,
            )
            raw_payload = canonical_json(snapshot.model_dump(mode="json"))

            self._mem_specs[spec_id] = {
                "spec_id": spec_id,
                "group_id": group_id,
                "version": version,
                "payload": raw_payload,
                "created_at": now_iso,
            }
            self._mem_campaigns[campaign_id] = {
                "campaign_id": campaign_id,
                "spec_id": spec_id,
                "group_id": group_id,
            }
            self._mem_idemp[idemp_key] = {
                "key": idemp_key,
                "spec_id": spec_id,
                "intent_hash": intent_hash,
                "payload": raw_payload,
            }
            return snapshot, False

        # Real Neo4j write transaction
        async with self.driver.session(database=self.database) as session:
            snapshot, replayed = await session.execute_write(
                self._tx_freeze_problem_spec,
                group_id,
                workspace_id,
                actor_id,
                idemp_key,
                intent_hash,
                content_hash,
                parent_spec_id,
                definition,
                idempotency_key,
            )
        emit_event(
            "problem_spec_frozen",
            workspace_id=workspace_id,
            spec_id=snapshot.spec_id,
            campaign_id=snapshot.campaign_id,
            version=snapshot.version,
            parent_spec_id=snapshot.parent_spec_id,
            replayed=replayed,
        )
        return snapshot, replayed

    @staticmethod
    async def _tx_freeze_problem_spec(
        tx,
        group_id: str,
        workspace_id: str,
        actor_id: str,
        idemp_key: str,
        intent_hash: str,
        content_hash: str,
        parent_spec_id: str | None,
        definition: ProblemDefinition,
        idempotency_key: str,
    ) -> tuple[ProblemSpecSnapshot, bool]:
        # 1. Check idempotency record
        res = await tx.run(
            """
            MATCH (rec:ResearchIdempotency {key: $key})
            RETURN rec.intent_hash AS intent_hash, rec.payload AS payload
            LIMIT 1
            """,
            key=idemp_key,
        )
        record = await res.single()
        if record is not None:
            if record["intent_hash"] == intent_hash:
                return ProblemSpecSnapshot.model_validate_json(record["payload"]), True
            raise IdempotencyConflictError(
                "Idempotency key reused with altered problem spec intent."
            )

        # 2. Verify parent if specified
        version = 1
        if parent_spec_id is not None:
            p_res = await tx.run(
                """
                MATCH (p:ProblemSpec {spec_id: $parent_spec_id, group_id: $group})
                RETURN p.version AS version
                LIMIT 1
                """,
                parent_spec_id=parent_spec_id,
                group=group_id,
            )
            p_rec = await p_res.single()
            if p_rec is None:
                raise ParentSpecNotFoundError(
                    f"Parent spec '{parent_spec_id}' not found in this workspace."
                )
            version = int(p_rec["version"]) + 1

        # 3. Generate IDs and snapshot
        spec_id = generate_spec_id(workspace_id, content_hash, parent_spec_id, version)
        campaign_id = generate_campaign_id(workspace_id, spec_id)
        now_iso = datetime.now(UTC).isoformat()

        snapshot = ProblemSpecSnapshot(
            schema_version="problem-spec.v1",
            content_hash=content_hash,
            spec_id=spec_id,
            workspace_id=workspace_id,
            parent_spec_id=parent_spec_id,
            version=version,
            campaign_id=campaign_id,
            created_by=actor_id,
            created_at=now_iso,
            definition=definition,
        )
        raw_payload = canonical_json(snapshot.model_dump(mode="json"))

        # 4. Atomically persist snapshot, campaign, and idempotency lock
        spec_result = await tx.run(
            """
            MERGE (spec:ProblemSpec {spec_id: $spec_id})
            ON CREATE SET spec.group_id = $group,
                          spec.workspace_id = $workspace_id,
                          spec.parent_spec_id = $parent_spec_id,
                          spec.version = $version,
                          spec.content_hash = $content_hash,
                          spec.campaign_id = $campaign_id,
                          spec.created_by = $created_by,
                          spec.created_at = $created_at,
                          spec.payload = $payload
            RETURN spec.payload AS payload
            """,
            spec_id=spec_id,
            group=group_id,
            workspace_id=workspace_id,
            parent_spec_id=parent_spec_id,
            version=version,
            content_hash=content_hash,
            campaign_id=campaign_id,
            created_by=actor_id,
            created_at=now_iso,
            payload=raw_payload,
        )
        spec_record = await spec_result.single(strict=True)
        persisted_snapshot = ProblemSpecSnapshot.model_validate_json(spec_record["payload"])

        if parent_spec_id is not None:
            await tx.run(
                """
                MATCH (p:ProblemSpec {spec_id: $parent_spec_id, group_id: $group})
                MATCH (s:ProblemSpec {spec_id: $spec_id, group_id: $group})
                MERGE (p)-[:REVISED_TO]->(s)
                """,
                parent_spec_id=parent_spec_id,
                spec_id=spec_id,
                group=group_id,
            )

        await tx.run(
            """
            MERGE (c:ResearchCampaign {campaign_id: $campaign_id})
            ON CREATE SET c.spec_id = $spec_id,
                          c.group_id = $group,
                          c.created_at = $created_at
            WITH c
            MATCH (s:ProblemSpec {spec_id: $spec_id, group_id: $group})
            MERGE (s)-[:ASSOCIATED_CAMPAIGN]->(c)
            """,
            campaign_id=campaign_id,
            spec_id=spec_id,
            group=group_id,
            created_at=now_iso,
        )

        creation_token = str(uuid4())
        idemp_res = await tx.run(
            """
            MERGE (rec:ResearchIdempotency {key: $key})
            ON CREATE SET rec.spec_id = $spec_id,
                          rec.intent_hash = $intent_hash,
                          rec.payload = $payload,
                          rec.created_at = $created_at,
                          rec.creation_token = $creation_token
            RETURN rec.payload AS payload,
                   rec.intent_hash AS intent_hash,
                   rec.creation_token = $creation_token AS created
            """,
            key=idemp_key,
            spec_id=spec_id,
            intent_hash=intent_hash,
            payload=canonical_json(persisted_snapshot.model_dump(mode="json")),
            created_at=now_iso,
            creation_token=creation_token,
        )
        idemp_rec = await idemp_res.single()
        if idemp_rec is not None and not idemp_rec["created"]:
            if idemp_rec["intent_hash"] == intent_hash:
                return ProblemSpecSnapshot.model_validate_json(idemp_rec["payload"]), True
            raise IdempotencyConflictError(
                "Idempotency key reused with altered problem spec intent."
            )

        return persisted_snapshot, False

    async def get_problem_spec(
        self,
        *,
        workspace_id: str,
        spec_id: str,
    ) -> ProblemSpecSnapshot | None:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            rec = self._mem_specs.get(spec_id)
            if rec is None or rec["group_id"] != group_id:
                return None
            return ProblemSpecSnapshot.model_validate_json(rec["payload"])

        async with self.driver.session(database=self.database) as session:
            result = await session.run(
                """
                MATCH (s:ProblemSpec {spec_id: $spec_id, group_id: $group})
                RETURN s.payload AS payload
                LIMIT 1
                """,
                spec_id=spec_id,
                group=group_id,
            )
            record = await result.single()
            if record is None:
                return None
            return ProblemSpecSnapshot.model_validate_json(record["payload"])

    async def list_problem_specs(
        self,
        *,
        workspace_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ProblemSpecSnapshot], int]:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            matching = [rec for rec in self._mem_specs.values() if rec["group_id"] == group_id]
            matching.sort(key=lambda r: r["created_at"], reverse=True)
            total = len(matching)
            slice_items = matching[offset : offset + limit]
            items = [ProblemSpecSnapshot.model_validate_json(r["payload"]) for r in slice_items]
            return items, total

        async with self.driver.session(database=self.database) as session:
            count_res = await session.run(
                """
                MATCH (s:ProblemSpec {group_id: $group})
                RETURN count(s) AS total
                """,
                group=group_id,
            )
            count_rec = await count_res.single()
            total = int(count_rec["total"]) if count_rec else 0

            items_res = await session.run(
                """
                MATCH (s:ProblemSpec {group_id: $group})
                RETURN s.payload AS payload
                ORDER BY s.created_at DESC
                SKIP $offset LIMIT $limit
                """,
                group=group_id,
                offset=offset,
                limit=limit,
            )
            items = [
                ProblemSpecSnapshot.model_validate_json(row["payload"]) async for row in items_res
            ]
            return items, total
