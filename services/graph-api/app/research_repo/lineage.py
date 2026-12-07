"""Paper coverage, source listing, and lineage assertion methods."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.analysis_versions import canonical_json, source_hash
from app.episodes import workspace_group_id
from app.lineage import (
    CYCLE_PROHIBITED_RELATIONS,
    MAX_TRAVERSAL_DEPTH,
    MAX_TRAVERSAL_NODES,
    LineageAssertionCreateRequest,
    LineageAssertionRecord,
    LineageCoverageResponse,
    LineageCycleError,
    LineageEndpoint,
    LineageRelationType,
    LineageReview,
    MetadataPaperCreateRequest,
    PaperCoverageRecord,
    check_cycle,
    generate_assertion_id,
)
from app.proposals import (
    make_source_span_id,
)
from app.research_lock import lock_research_workspace
from app.research_repo.errors import (
    IdempotencyConflictError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)

logger = logging.getLogger(__name__)


class LineageMixin:
    async def register_paper_coverage(
        self,
        *,
        workspace_id: str,
        paper: PaperCoverageRecord,
    ) -> None:
        group_id = workspace_group_id(workspace_id)
        self._mem_papers[f"{group_id}:{paper.paper_id}:{paper.version}"] = {
            "group_id": group_id,
            "record": paper,
        }
        if self.driver is None:
            return
        coverage_id = self._stable_hash(
            [
                group_id,
                paper.paper_id,
                paper.version,
                paper.ingested_at,
            ]
        )
        async with self.driver.session(database=self.database) as session:
            await session.execute_write(
                self._tx_register_paper_coverage,
                group_id,
                coverage_id,
                canonical_json(paper.model_dump(mode="json")),
            )

    async def register_metadata_paper(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        request: MetadataPaperCreateRequest,
    ) -> PaperCoverageRecord:
        if self.driver is None:
            raise ResearchStoreError("Metadata registration requires durable research storage.")
        group = workspace_group_id(workspace_id)
        key = f"{group}:metadata:{idempotency_key}"
        intent_hash = self._stable_hash(request.model_dump(mode="json"))
        record = PaperCoverageRecord(
            **request.model_dump(mode="json"),
            has_html=False,
            equation_count=0,
            registered_by=actor_id,
            ingested_at=datetime.now(UTC).isoformat(),
            warnings=("html_missing", "user_supplied_metadata"),
        )

        async def persist(tx):
            result = await tx.run(
                """
                MERGE (r:ResearchIdempotency {key: $key})
                ON CREATE SET r.group_id = $group, r.intent_hash = $intent_hash,
                              r.payload = $payload
                RETURN r.group_id AS group_id, r.intent_hash AS intent_hash, r.payload AS payload
                """,
                key=key,
                group=group,
                intent_hash=intent_hash,
                payload=canonical_json(record.model_dump(mode="json")),
            )
            receipt = await result.single(strict=True)
            if receipt["group_id"] != group or receipt["intent_hash"] != intent_hash:
                raise IdempotencyConflictError("Metadata retry key conflicts with prior content.")
            saved = PaperCoverageRecord.model_validate_json(receipt["payload"])
            await self._tx_register_paper_coverage(
                tx,
                group,
                self._stable_hash([group, "metadata", key]),
                receipt["payload"],
            )
            return saved

        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(persist)

    async def list_research_sources(
        self,
        *,
        workspace_id: str,
        limit: int = 100,
        offset: int = 0,
        kind: str = "equation",
        source_id: str | None = None,
        paper_id: str | None = None,
        paper_version: int | None = None,
    ) -> dict[str, Any]:
        if self.driver is None:
            raise ResearchStoreError("Research sources require configured evidence storage.")
        limit = max(1, min(limit, 100))
        offset = max(offset, 0)
        if kind not in {"equation", "paper", "section"}:
            raise ResearchValidationError("Unknown research source kind.")
        if source_id is not None and (not source_id or len(source_id) > 200):
            raise ResearchValidationError("Invalid research source ID.")
        if paper_id is not None and (not paper_id.strip() or len(paper_id) > 200):
            raise ResearchValidationError("Invalid research paper ID.")
        if paper_version is not None and (
            type(paper_version) is not int or not (1 <= paper_version <= 999999)
        ):
            raise ResearchValidationError("Invalid research paper version.")
        group = workspace_group_id(workspace_id)
        async with self.driver.session(database=self.database) as session:
            result = await session.run(
                """
                MATCH (e:Evidence {group_id: $group})
                WHERE (($source_id IS NOT NULL AND e.uuid = $source_id
                       AND e.kind IN ['Section', 'Equation'])
                   OR ($source_id IS NULL AND e.kind = $evidence_kind))
                  AND ($paper_id IS NULL OR e.paper_id = $paper_id)
                  AND ($paper_version IS NULL OR e.paper_version = $paper_version)
                WITH e ORDER BY e.uuid SKIP $offset LIMIT $limit
                OPTIONAL MATCH (e)-[:EVIDENCE_RELATION {group_id: $group}]->
                               (s:Evidence {group_id: $group, kind: 'Symbol'})
                RETURN e.uuid AS uuid, e.kind AS stored_kind,
                       e.paper_id AS paper_id, e.paper_version AS version,
                       e.payload AS payload, e.source_sha256 AS source_sha256,
                collect({id:s.uuid,payload:s.payload}) AS symbols
                ORDER BY uuid
                """,
                group=group,
                evidence_kind={
                    "equation": "Equation",
                    "paper": "PaperVersion",
                    "section": "Section",
                }[kind],
                source_id=source_id,
                paper_id=paper_id,
                paper_version=paper_version,
                offset=offset,
                limit=limit + 1,
            )
            rows = [row async for row in result]
            items = []
            for row in rows[:limit]:
                payload = self._payload_object(row["payload"], label="equation")
                anchor = (
                    payload.get("anchor") if payload.get("anchor_is_source") is not False else None
                )
                symbol_refs = {
                    str(raw["id"]): symbol["notation"]
                    for raw in row["symbols"]
                    if isinstance(raw, dict)
                    and isinstance(raw.get("id"), str)
                    and isinstance(
                        (symbol := self._payload_object(raw.get("payload"), label="symbol")).get(
                            "notation"
                        ),
                        str,
                    )
                }
                symbols = sorted(set(symbol_refs.values()))
                items.append(
                    {
                        "id": row["uuid"],
                        "kind": {
                            "Equation": "equation",
                            "PaperVersion": "paper",
                            "Section": "section",
                        }.get(row["stored_kind"], str(row["stored_kind"]).lower()),
                        "paper_id": row["paper_id"],
                        "version": row["version"],
                        "latex": payload.get("latex", ""),
                        "text": payload.get("text") or payload.get("title") or "",
                        "anchor": anchor,
                        "source_span_id": (
                            make_source_span_id(str(row["uuid"]), anchor)
                            if isinstance(anchor, str) and anchor
                            else None
                        ),
                        "symbols": symbols,
                        "symbol_refs": [
                            {"id": symbol_id, "notation": notation}
                            for symbol_id, notation in sorted(symbol_refs.items())
                        ],
                        "source_hash": row["source_sha256"] or source_hash(row["payload"]),
                    }
                )
            return {"items": items, "offset": offset, "limit": limit, "has_more": len(rows) > limit}

    @staticmethod
    async def _tx_register_paper_coverage(
        tx, group_id: str, coverage_id: str, payload: str
    ) -> None:
        result = await tx.run(
            """
            MERGE (p:ResearchPaperCoverage {coverage_id: $coverage_id})
            ON CREATE SET p.group_id = $group, p.payload = $payload
            RETURN p.group_id AS group_id, p.payload AS payload
            """,
            coverage_id=coverage_id,
            group=group_id,
            payload=payload,
        )
        row = await result.single(strict=True)
        if row["group_id"] != group_id or row["payload"] != payload:
            raise IdempotencyConflictError(
                "Paper coverage identity conflicts with immutable content."
            )

    async def create_lineage_assertion(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        actor_role: str,
        request: LineageAssertionCreateRequest,
        idempotency_key: str | None = None,
    ) -> LineageAssertionRecord:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            raise ResearchStoreError("Source-backed lineage requires configured research storage.")
        receipt_key = f"{group_id}:lineage-create:{idempotency_key}" if idempotency_key else None
        intent_hash = self._stable_hash(request.model_dump(mode="json"))

        async def create(tx):
            await lock_research_workspace(tx, group_id)
            if receipt_key:
                receipt = await self._read_create_receipt(tx, receipt_key, group_id, intent_hash)
                if receipt is not None:
                    return LineageAssertionRecord.model_validate_json(receipt)
            source = await self._resolve_lineage_endpoint(
                tx,
                group_id=group_id,
                endpoint=request.source,
            )
            target = await self._resolve_lineage_endpoint(
                tx,
                group_id=group_id,
                endpoint=request.target,
            )
            if request.relation_type in {"citation", "revision"}:
                relation_result = await tx.run(
                    "MATCH (s:Evidence {uuid: $source_id, group_id: $group, kind: 'PaperVersion'}) "
                    "MATCH (t:Evidence {uuid: $target_id, group_id: $group, kind: 'PaperVersion'}) "
                    "RETURN s.paper_id AS source_paper, t.paper_id AS target_paper",
                    source_id=source.id,
                    target_id=target.id,
                    group=group_id,
                )
                pair = await relation_result.single(strict=True)
                same_paper = pair["source_paper"] == pair["target_paper"]
                if request.relation_type == "revision" and not same_paper:
                    raise ResearchValidationError("Revision must stay within one paper lineage.")
                if request.relation_type == "citation" and same_paper:
                    raise ResearchValidationError("Citation must connect different papers.")
            endpoint_ids = {source.id, target.id}
            evidence = tuple(
                [
                    await self._resolve_lineage_evidence(
                        tx,
                        group_id=group_id,
                        evidence=item,
                        endpoint_ids=endpoint_ids,
                    )
                    for item in request.evidence
                ]
            )
            resolved_request = request.model_copy(
                update={
                    "source": source,
                    "target": target,
                    "evidence": evidence,
                }
            )
            source_key = f"{source.kind}:{source.id}:{source.version}"
            target_key = f"{target.kind}:{target.id}:{target.version}"
            record = await self._tx_create_lineage_assertion(
                tx,
                group_id,
                workspace_id,
                actor_id,
                resolved_request,
                source_key,
                target_key,
            )
            if receipt_key:
                await self._save_create_receipt(
                    tx,
                    receipt_key,
                    group_id,
                    intent_hash,
                    canonical_json(record.model_dump(mode="json")),
                )
            return record

        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(create)

    @staticmethod
    async def _tx_create_lineage_assertion(
        tx,
        group_id: str,
        workspace_id: str,
        actor_id: str,
        request: LineageAssertionCreateRequest,
        source_key: str,
        target_key: str,
    ) -> LineageAssertionRecord:
        await lock_research_workspace(tx, group_id)
        if request.relation_type in CYCLE_PROHIBITED_RELATIONS:
            cycle_check = await tx.run(
                """
                MATCH (a:LineageAssertion {group_id: $group})
                WHERE a.relation_type IN ['revision', 'mathematical_derivation']
                RETURN a.source_key AS source, a.target_key AS target,
                       a.relation_type AS relation
                LIMIT 10001
                """,
                group=group_id,
            )
            edges = [(row["source"], row["target"], row["relation"]) async for row in cycle_check]
            if len(edges) > 10000:
                raise ResearchValidationError("Lineage cycle-check edge budget exceeded.")
            # Include rejected historical dependencies conservatively: a later
            # review must not be able to reactivate a cyclic dependency graph.
            if check_cycle(edges, source_key, target_key, request.relation_type):
                raise LineageCycleError(
                    f"Adding this {request.relation_type} assertion creates an illegal cycle."
                )

        identity_content = {
            "evidence": [item.model_dump(mode="json") for item in request.evidence],
            "description": request.description,
        }
        assertion_id = generate_assertion_id(
            workspace_id,
            request.relation_type,
            source_key,
            target_key,
            identity_content,
        )
        now_iso = datetime.now(UTC).isoformat()
        record = LineageAssertionRecord(
            assertion_id=assertion_id,
            workspace_id=workspace_id,
            relation_type=request.relation_type,
            source=request.source,
            target=request.target,
            evidence=request.evidence,
            description=request.description,
            created_by=actor_id,
            created_at=now_iso,
            status="asserted",
        )
        raw_payload = canonical_json(record.model_dump(mode="json"))

        existing_result = await tx.run(
            """
            MATCH (a:LineageAssertion {assertion_id: $assertion_id})
            RETURN a.group_id AS group_id, a.payload AS payload
            LIMIT 1
            """,
            assertion_id=assertion_id,
        )
        existing = await existing_result.single()
        if existing is not None:
            persisted = LineageAssertionRecord.model_validate_json(existing["payload"])
            scientific_fields = {"created_at", "created_by", "status", "review"}
            if existing["group_id"] != group_id or persisted.model_dump(
                exclude=scientific_fields
            ) != record.model_dump(exclude=scientific_fields):
                raise IdempotencyConflictError(
                    "Lineage assertion identity conflicts with immutable content."
                )
            return persisted

        await tx.run(
            """
            MERGE (s_ep:LineageEndpoint {key: $source_key, group_id: $group})
            MERGE (t_ep:LineageEndpoint {key: $target_key, group_id: $group})
            MERGE (a:LineageAssertion {assertion_id: $assertion_id})
            ON CREATE SET a.group_id = $group,
                          a.workspace_id = $workspace_id,
                          a.relation_type = $rel,
                          a.source_key = $source_key,
                          a.target_key = $target_key,
                          a.payload = $payload,
                          a.status = 'asserted',
                          a.created_by = $created_by,
                          a.created_at = $created_at
            MERGE (s_ep)-[:LINEAGE_EDGE {relation_type: $rel, assertion_id: $assertion_id}]->(t_ep)
            MERGE (a)-[:LINEAGE_SOURCE]->(s_ep)
            MERGE (a)-[:LINEAGE_TARGET]->(t_ep)
            """,
            source_key=source_key,
            target_key=target_key,
            group=group_id,
            assertion_id=assertion_id,
            workspace_id=workspace_id,
            rel=request.relation_type,
            payload=raw_payload,
            created_by=actor_id,
            created_at=now_iso,
        )
        return record

    async def get_lineage_assertion(
        self,
        *,
        workspace_id: str,
        assertion_id: str,
    ) -> LineageAssertionRecord | None:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            rec = self._mem_assertions.get(assertion_id)
            if rec is None or rec["group_id"] != group_id:
                return None
            return self._lineage_record_with_reviews(
                rec["payload"],
                self._mem_lineage_reviews.get(assertion_id, []),
            )

        async with self.driver.session(database=self.database) as session:
            res = await session.run(
                """
                MATCH (a:LineageAssertion {assertion_id: $assertion_id, group_id: $group})
                OPTIONAL MATCH (a)-[:HAS_REVIEW]->(r:LineageReview {group_id: $group})
                RETURN a.payload AS payload, collect(r.payload) AS reviews
                LIMIT 1
                """,
                assertion_id=assertion_id,
                group=group_id,
            )
            rec = await res.single()
            if rec is None:
                return None
            return self._lineage_record_with_reviews(rec["payload"], rec["reviews"])

    @staticmethod
    def _lineage_record_with_reviews(
        payload: str,
        review_payloads: list[str] | list[dict[str, Any]],
    ) -> LineageAssertionRecord:
        initial = LineageAssertionRecord.model_validate_json(payload)
        legacy_review = initial.review
        base = initial.model_copy(update={"status": "asserted", "review": None})
        reviews = [
            item
            if isinstance(item, LineageReview)
            else LineageReview.model_validate_json(item)
            if isinstance(item, str)
            else LineageReview.model_validate(item)
            for item in review_payloads
            if item is not None
        ]
        if legacy_review is not None and all(
            item.review_id != legacy_review.review_id for item in reviews
        ):
            reviews.append(legacy_review)
        if not reviews:
            return base
        latest = max(reviews, key=lambda item: (item.reviewed_at, item.review_id))
        return base.model_copy(update={"status": latest.decision, "review": latest})

    async def list_lineage_assertions(
        self,
        *,
        workspace_id: str,
        relation_type: LineageRelationType | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[LineageAssertionRecord], int]:
        group_id = workspace_group_id(workspace_id)
        if self.driver is None:
            matching = [
                a
                for a in self._mem_assertions.values()
                if a["group_id"] == group_id
                and (relation_type is None or a["relation_type"] == relation_type)
            ]
            matching.sort(key=lambda r: r["created_at"], reverse=True)
            total = len(matching)
            items = [
                self._lineage_record_with_reviews(
                    item["payload"],
                    self._mem_lineage_reviews.get(item["assertion_id"], []),
                )
                for item in matching[offset : offset + limit]
            ]
            return items, total

        async with self.driver.session(database=self.database) as session:
            count_res = await session.run(
                """
                MATCH (a:LineageAssertion {group_id: $group})
                WHERE $rel IS NULL OR a.relation_type = $rel
                RETURN count(a) AS total
                """,
                group=group_id,
                rel=relation_type,
            )
            count_rec = await count_res.single()
            total = int(count_rec["total"]) if count_rec else 0

            items_res = await session.run(
                """
                MATCH (a:LineageAssertion {group_id: $group})
                WHERE $rel IS NULL OR a.relation_type = $rel
                OPTIONAL MATCH (a)-[:HAS_REVIEW]->(r:LineageReview {group_id: $group})
                RETURN a.payload AS payload, collect(r.payload) AS reviews,
                       a.created_at AS created_at, a.assertion_id AS assertion_id
                ORDER BY created_at DESC, assertion_id ASC
                SKIP $offset LIMIT $limit
                """,
                group=group_id,
                rel=relation_type,
                offset=offset,
                limit=limit,
            )
            items = [
                self._lineage_record_with_reviews(row["payload"], row["reviews"])
                async for row in items_res
            ]
            return items, total

    async def review_lineage_assertion(
        self,
        *,
        workspace_id: str,
        assertion_id: str,
        reviewer_id: str,
        reviewer_role: str,
        decision: str,
        notes: str = "",
        idempotency_key: str = "",
    ) -> LineageAssertionRecord:
        group_id = workspace_group_id(workspace_id)
        if not idempotency_key:
            raise ResearchValidationError("An idempotency key is required for lineage review.")
        if self.driver is None:
            raise ResearchStoreError("Source-backed lineage requires configured research storage.")
        review_id = str(
            uuid5(
                NAMESPACE_URL,
                f"{group_id}/lineage-review/{assertion_id}/{reviewer_id}/{idempotency_key}",
            )
        )
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(
                self._tx_review_lineage_assertion,
                group_id,
                assertion_id,
                reviewer_id,
                reviewer_role,
                decision,
                notes,
                review_id,
            )

    @staticmethod
    async def _tx_review_lineage_assertion(
        tx,
        group_id: str,
        assertion_id: str,
        reviewer_id: str,
        reviewer_role: str,
        decision: str,
        notes: str,
        review_id: str,
    ) -> LineageAssertionRecord:
        await lock_research_workspace(tx, group_id)
        res = await tx.run(
            """
            MATCH (a:LineageAssertion {assertion_id: $assertion_id, group_id: $group})
            RETURN a.payload AS payload
            LIMIT 1
            """,
            assertion_id=assertion_id,
            group=group_id,
        )
        assertion = await res.single()
        if assertion is None:
            raise ResearchReferenceNotFoundError(
                f"Assertion '{assertion_id}' not found in this workspace."
            )

        existing_res = await tx.run(
            """
            MATCH (r:LineageReview {review_id: $review_id})
            RETURN r.group_id AS group_id, r.payload AS payload
            LIMIT 1
            """,
            review_id=review_id,
        )
        existing = await existing_res.single()
        if existing is not None:
            stored = LineageReview.model_validate_json(existing["payload"])
            if (
                existing["group_id"] != group_id
                or stored.assertion_id != assertion_id
                or stored.reviewer_id != reviewer_id
                or stored.reviewer_role != reviewer_role
                or stored.decision != decision
                or stored.notes != notes
            ):
                raise IdempotencyConflictError(
                    "Lineage review idempotency key conflicts with prior content."
                )
            return LineageMixin._lineage_record_with_reviews(
                assertion["payload"],
                [stored.model_dump(mode="json")],
            )

        review = LineageReview(
            review_id=review_id,
            assertion_id=assertion_id,
            reviewer_id=reviewer_id,
            reviewer_role=reviewer_role,
            decision=decision,
            notes=notes,
            reviewed_at=datetime.now(UTC).isoformat(),
        )
        raw_review = canonical_json(review.model_dump(mode="json"))

        await tx.run(
            """
            MATCH (a:LineageAssertion {assertion_id: $assertion_id, group_id: $group})
            CREATE (r:LineageReview {review_id: $review_id, group_id: $group,
                                    decision: $decision,
                                    payload: $payload, reviewed_at: $reviewed_at})
            CREATE (a)-[:HAS_REVIEW]->(r)
            """,
            assertion_id=assertion_id,
            group=group_id,
            payload=raw_review,
            review_id=review_id,
            reviewed_at=review.reviewed_at,
            decision=review.decision,
        )
        return LineageMixin._lineage_record_with_reviews(
            assertion["payload"],
            [review.model_dump(mode="json")],
        )

    async def get_lineage_coverage(self, *, workspace_id: str) -> LineageCoverageResponse:
        group_id = workspace_group_id(workspace_id)
        now_iso = datetime.now(UTC).isoformat()

        if self.driver is None:
            records = [p["record"] for p in self._mem_papers.values() if p["group_id"] == group_id]
            gaps = tuple(sorted([p.paper_id for p in records if not p.has_html]))
            return LineageCoverageResponse(
                workspace_id=workspace_id,
                indexed_papers=tuple(records),
                coverage_gaps=gaps,
                timestamp=now_iso,
            )

        async with self.driver.session(database=self.database) as session:
            source_rows = await session.run(
                """
                MATCH (p:Evidence {group_id: $group, kind: 'PaperVersion'})
                OPTIONAL MATCH (e:Evidence {group_id: $group, kind: 'Equation'})
                WHERE e.paper_id = p.paper_id AND e.paper_version = p.paper_version
                RETURN p.paper_id AS paper_id, p.paper_version AS version,
                       p.payload AS payload, p.created_at AS ingested_at,
                       count(DISTINCT e) AS eq_count
                """,
                group=group_id,
            )
            by_identity: dict[tuple[str, int | None], PaperCoverageRecord] = {}
            async for row in source_rows:
                payload = self._payload_object(str(row["payload"]), label="paper")
                paper_id = str(row["paper_id"] or payload.get("paper_id") or "")
                if not paper_id:
                    continue
                version = int(row["version"]) if row["version"] is not None else None
                by_identity[(paper_id, version)] = PaperCoverageRecord(
                    paper_id=paper_id,
                    version=version,
                    title=str(payload.get("title") or paper_id),
                    has_html=True,
                    first_publication_at=payload.get("first_publication_at"),
                    version_published_at=payload.get("version_published_at"),
                    venue_published_at=payload.get("venue_published_at"),
                    ingested_at=str(row["ingested_at"] or now_iso),
                    equation_count=int(row["eq_count"] or 0),
                    warnings=tuple(payload.get("metadata_warnings", [])),
                )
            coverage_rows = await session.run(
                """
                MATCH (p:ResearchPaperCoverage {group_id: $group})
                RETURN p.payload AS payload ORDER BY p.coverage_id ASC
                """,
                group=group_id,
            )
            async for row in coverage_rows:
                record = PaperCoverageRecord.model_validate_json(row["payload"])
                identity = (record.paper_id, record.version)
                existing = by_identity.get(identity)
                # Imported immutable evidence takes precedence over metadata-only notes.
                if existing is None or (
                    not existing.has_html and record.ingested_at > existing.ingested_at
                ):
                    by_identity[identity] = record
            records = sorted(
                by_identity.values(),
                key=lambda item: (item.paper_id, item.version or 0),
            )
            gaps = tuple(sorted([p.paper_id for p in records if not p.has_html]))
            return LineageCoverageResponse(
                workspace_id=workspace_id,
                indexed_papers=tuple(records),
                coverage_gaps=gaps,
                timestamp=now_iso,
            )

    async def traverse_lineage(
        self,
        *,
        workspace_id: str,
        endpoint_kind: str,
        endpoint_id: str,
        endpoint_version: int | None = None,
        direction: str = "descendants",
        relation_type: LineageRelationType | None = None,
        max_depth: int = 8,
        max_nodes: int = 500,
    ) -> dict[str, Any]:
        if (
            direction not in {"descendants", "ancestors"}
            or type(max_depth) is not int
            or not 0 <= max_depth <= MAX_TRAVERSAL_DEPTH
            or type(max_nodes) is not int
            or not 1 <= max_nodes <= MAX_TRAVERSAL_NODES
        ):
            raise ResearchValidationError("Invalid traversal direction or resource limits.")
        endpoint = LineageEndpoint(kind=endpoint_kind, id=endpoint_id, version=endpoint_version)
        if self.driver is None:
            raise ResearchStoreError(
                "Source-backed traversal requires configured research storage."
            )
        group_id = workspace_group_id(workspace_id)
        limits_reached: set[str] = set()
        collected_edges: list[LineageAssertionRecord] = []
        # Edge budget bounds dense graphs independently of node/depth ceilings.
        max_edges = 1000
        scanned_edges = 0
        async with self.driver.session(database=self.database) as session:
            endpoint = await self._resolve_lineage_endpoint(
                session,
                group_id=group_id,
                endpoint=endpoint,
            )
            start_key = f"{endpoint.kind}:{endpoint.id}:{endpoint.version}"
            visited_nodes = {start_key}
            frontier = [start_key]
            for depth in range(max_depth + 1):
                if not frontier:
                    break
                result = await session.run(
                    """
                    MATCH (a:LineageAssertion {group_id: $group})
                    WHERE ($rel IS NULL OR a.relation_type = $rel)
                      AND CASE WHEN $direction = 'descendants'
                          THEN a.source_key IN $frontier ELSE a.target_key IN $frontier END
                    OPTIONAL MATCH (a)-[:HAS_REVIEW]->(r:LineageReview {group_id: $group})
                    WITH a, r ORDER BY r.reviewed_at DESC, r.review_id DESC
                    WITH a, head(collect(r)) AS latest
                    WHERE coalesce(latest.decision, a.status) <> 'rejected'
                    RETURN a.payload AS payload, latest.payload AS review
                    ORDER BY a.assertion_id ASC LIMIT $limit
                    """,
                    group=group_id,
                    rel=relation_type,
                    direction=direction,
                    frontier=frontier,
                    limit=max_edges - scanned_edges + 1,
                )
                rows = [row async for row in result]
                if depth == max_depth:
                    if rows:
                        limits_reached.add("max_depth")
                    break
                frontier = []
                for row in rows:
                    if scanned_edges == max_edges:
                        limits_reached.add("max_edges")
                        break
                    scanned_edges += 1
                    edge = self._lineage_record_with_reviews(
                        row["payload"],
                        [row["review"]] if row["review"] else [],
                    )
                    if edge.status == "rejected":
                        continue
                    next_endpoint = edge.target if direction == "descendants" else edge.source
                    next_node = f"{next_endpoint.kind}:{next_endpoint.id}:{next_endpoint.version}"
                    if next_node not in visited_nodes:
                        if len(visited_nodes) == max_nodes:
                            limits_reached.add("max_nodes")
                            continue
                        visited_nodes.add(next_node)
                        frontier.append(next_node)
                    collected_edges.append(edge)
                if "max_edges" in limits_reached:
                    break

        return {
            "root": start_key,
            "direction": direction,
            "nodes": sorted(visited_nodes),
            "edges": [e.model_dump(mode="json") for e in collected_edges],
            "truncated": bool(limits_reached),
            "limits_reached": sorted(limits_reached),
            "limits": {"max_depth": max_depth, "max_nodes": max_nodes, "max_edges": max_edges},
        }
