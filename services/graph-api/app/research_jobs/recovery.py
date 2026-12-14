"""Telemetry alerts, stuck-job sweeps, and dead-letter reconciliation."""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Literal

from app.auth import HUMAN_ROLES
from app.episodes import workspace_group_id
from app.numerical_verification import NumericalFixtureReceipt
from app.observability import emit_event
from app.research_case import ResearchCaseReceipt
from app.research_jobs.envelopes import (
    DeadLetterDecision,
    DeadLetterPriorState,
    DeadLetterReconcileResponse,
    JobEnvelope,
    JobRejected,
    _envelope_meta,
    digest,
)
from app.security import log_audit_event
from app.verification import CheckResult


class QueueRecoveryMixin:
    @staticmethod
    def _emit_job_transition(
        envelope: JobEnvelope,
        *,
        to_state: str,
        replayed: bool,
        from_state: str | None = None,
    ) -> None:
        emit_event(
            "research_job_transition",
            job_id=envelope.job_id,
            workspace_id=envelope.workspace_id,
            operation=envelope.operation,
            target_uuid=envelope.target_uuid,
            from_state=from_state,
            to_state=to_state,
            reserved_ms=envelope.reserved_ms,
            replayed=replayed,
        )

    @staticmethod
    def _emit_dead_letter_alert(
        *,
        code: str,
        workspace_id: str,
        job_id: str,
        operation: str,
        target_uuid: str,
        prior_state: str,
        reconciliation_status: str,
    ) -> None:
        emit_event(
            "dead_letter_alert",
            level=logging.WARNING,
            code=code,
            workspace_id=workspace_id,
            job_id=job_id,
            operation=operation,
            target_uuid=target_uuid,
            prior_state=prior_state,
            reconciliation_status=reconciliation_status,
            reservation_retained=True,
        )

    async def recover_stuck_jobs(
        self, workspace_id: str, now: int | None = None,
    ) -> dict[str, object]:
        """Recovers jobs that crashed or timed out while queued or running."""
        # ponytail: stuck-job recovery runs on-demand during ops health sweep,
        # ceiling: scans active jobs in single transaction,
        # upgrade: separate background sweeper cron in Phase 7.
        current_now = int(time.time()) if now is None else now
        if not workspace_id:
            raise JobRejected("WORKSPACE_REQUIRED", 403)
        if not getattr(self, "store", None) or not getattr(self.store, "driver", None):
            raise JobRejected("RESEARCH_QUEUE_UNAVAILABLE", 503)
        async with self.store.driver.session(database=self.store.database) as session:
            report, alerts = await session.execute_write(
                self._recover_stuck_jobs_with_details, workspace_id, current_now,
            )
        # Managed transactions can retry: emit only after the write has committed.
        for item in alerts:
            log_audit_event(
                "job_recovered",
                workspace_id=workspace_id,
                details={
                    "job_id": item["job_id"],
                    "reason": "JOB_EXPIRED_OR_CRASHED",
                    "prior_state": item["prior_state"],
                    "reservation_retained": True,
                },
            )
            self._emit_dead_letter_alert(
                code="JOB_EXPIRED_OR_CRASHED",
                workspace_id=workspace_id,
                job_id=str(item["job_id"]),
                operation=str(item["operation"]),
                target_uuid=str(item["target_uuid"]),
                prior_state=str(item["prior_state"]),
                reconciliation_status="pending",
            )
        return report

    async def _recover_stuck_jobs(self, tx, workspace_id: str, now: int) -> dict[str, object]:
        report, _alerts = await self._recover_stuck_jobs_with_details(tx, workspace_id, now)
        return report

    async def _recover_stuck_jobs_with_details(
        self, tx, workspace_id: str, now: int,
    ) -> tuple[dict[str, object], list[dict[str, object]]]:
        await self._lock(tx)
        cursor = await tx.run(
            "MATCH (j:ResearchJob {workspace:$workspace}) "
            "WHERE j.state IN ['queued', 'running'] AND j.expires_at <= $now "
            "WITH j, j.state AS prior_state "
            "SET j.prior_state = coalesce(j.prior_state, prior_state), "
            "j.state = 'failed', j.dead_letter = true, "
            "j.failure_reason = 'JOB_EXPIRED_OR_CRASHED', "
            "j.reconciliation_status = coalesce(j.reconciliation_status, 'pending'), "
            "j.recovered_at = $now "
            "RETURN j.id AS id, j.workspace AS workspace, j.state AS state, "
            "j.prior_state AS prior_state, j.envelope AS envelope, j.reserved_ms AS reserved_ms",
            now=now, workspace=workspace_id,
        )
        records = [record async for record in cursor]
        recovered_ids = [r["id"] for r in records]
        alerts: list[dict[str, object]] = []
        for record in records:
            operation, target_uuid = _envelope_meta(record.get("envelope"))
            prior = record.get("prior_state") or record.get("state") or "unknown"
            alerts.append({
                "job_id": record["id"],
                "prior_state": prior if prior in ("queued", "running") else "unknown",
                "operation": operation,
                "target_uuid": target_uuid,
            })
        return {
            "recovered_count": len(recovered_ids),
            "recovered_job_ids": recovered_ids,
            "recovered_at": datetime.now(UTC).isoformat(),
        }, alerts

    async def job_health_metrics(
        self, workspace_id: str, now: int | None = None,
    ) -> dict[str, object]:
        """Provides job metrics for operations and health monitoring."""
        current_now = int(time.time()) if now is None else now
        if not workspace_id:
            raise JobRejected("WORKSPACE_REQUIRED", 403)
        if not getattr(self, "store", None) or not getattr(self.store, "driver", None):
            raise JobRejected("RESEARCH_QUEUE_UNAVAILABLE", 503)
        async with self.store.driver.session(database=self.store.database) as session:
            cursor = await session.run(
                "MATCH (j:ResearchJob {workspace:$workspace}) "
                "RETURN count(j) AS total, "
                "sum(CASE WHEN j.state = 'queued' AND j.expires_at > $now "
                "THEN 1 ELSE 0 END) AS active_queued, "
                "sum(CASE WHEN j.state = 'running' AND j.expires_at > $now "
                "THEN 1 ELSE 0 END) AS active_running, "
                "sum(CASE WHEN j.state = 'finished' THEN 1 ELSE 0 END) AS finished, "
                "sum(CASE WHEN j.state = 'failed' THEN 1 ELSE 0 END) AS failed, "
                "sum(CASE WHEN j.state IN ['queued', 'running'] AND j.expires_at <= $now "
                "THEN 1 ELSE 0 END) AS stuck, "
                "sum(CASE WHEN j.state = 'failed' AND coalesce(j.dead_letter, false) = true "
                "AND coalesce(j.reconciliation_status, 'pending') = 'pending' "
                "THEN 1 ELSE 0 END) AS dead_letter_pending, "
                "sum(CASE WHEN j.state = 'failed' AND coalesce(j.dead_letter, false) = true "
                "AND j.reconciliation_status = 'quarantined' "
                "THEN 1 ELSE 0 END) AS dead_letter_quarantined",
                now=current_now, workspace=workspace_id,
            )
            record = await cursor.single()
            if not record:
                return {
                    "total": 0,
                    "active_queued": 0,
                    "active_running": 0,
                    "finished": 0,
                    "failed": 0,
                    "stuck": 0,
                    "dead_letter_pending": 0,
                    "dead_letter_quarantined": 0,
                }
            return {
                "total": int(record["total"] or 0),
                "active_queued": int(record["active_queued"] or 0),
                "active_running": int(record["active_running"] or 0),
                "finished": int(record["finished"] or 0),
                "failed": int(record["failed"] or 0),
                "stuck": int(record["stuck"] or 0),
                "dead_letter_pending": int(record["dead_letter_pending"] or 0),
                "dead_letter_quarantined": int(record["dead_letter_quarantined"] or 0),
            }

    async def list_dead_letter_jobs(
        self, workspace_id: str, limit: int = 25,
    ) -> list[dict[str, object]]:
        """Lists bounded dead-letter jobs for the authenticated workspace without secrets/notes."""
        if not workspace_id:
            raise JobRejected("WORKSPACE_REQUIRED", 403)
        if not getattr(self, "store", None) or not getattr(self.store, "driver", None):
            raise JobRejected("RESEARCH_QUEUE_UNAVAILABLE", 503)
        bounded_limit = max(1, min(limit, 50))
        async with self.store.driver.session(database=self.store.database) as session:
            cursor = await session.run(
                "MATCH (j:ResearchJob {workspace:$workspace}) "
                "WHERE j.state = 'failed' AND (coalesce(j.dead_letter, false) = true "
                "OR j.failure_reason IS NOT NULL) "
                "RETURN j.id AS id, j.envelope AS envelope, j.prior_state AS prior_state, "
                "j.failure_reason AS failure_reason, "
                "coalesce(j.reconciliation_status, 'pending') AS reconciliation_status, "
                "coalesce(j.reserved_ms, 0) AS reserved_ms, "
                "j.authorized_retry_key AS authorized_retry_key, "
                "j.reconciled_receipt_id AS reconciled_receipt_id, "
                "coalesce(j.recovered_at, j.quarantined_at) AS recovered_at, "
                "j.reconciled_at AS reconciled_at, j.reconciled_by AS reconciled_by "
                "ORDER BY coalesce(j.recovered_at, j.quarantined_at, j.expires_at, 0) DESC "
                "LIMIT $limit",
                workspace=workspace_id,
                limit=bounded_limit,
            )
            rows = [row async for row in cursor]
        items: list[dict[str, object]] = []
        for row in rows:
            operation, target_uuid = _envelope_meta(row.get("envelope"))
            raw_prior = row.get("prior_state")
            prior_state = raw_prior if raw_prior in ("queued", "running") else "unknown"
            status = row.get("reconciliation_status")
            if status not in ("pending", "quarantined", "retry_authorized", "reconciled_receipt"):
                status = "pending"
            items.append({
                "job_id": str(row["id"]),
                "operation": operation,
                "target_uuid": target_uuid,
                "prior_state": prior_state,
                "failure_reason": str(row["failure_reason"]) if row.get("failure_reason") else None,
                "reconciliation_status": status,
                "reserved_ms": max(0, int(row.get("reserved_ms") or 0)),
                "reservation_retained": True,
                "retry_eligible": prior_state == "queued" and status in ("pending", "quarantined"),
                "authorized_retry_key": row.get("authorized_retry_key"),
                "reconciled_receipt_id": row.get("reconciled_receipt_id"),
                "recovered_at": (
                    int(row["recovered_at"]) if row.get("recovered_at") is not None else None
                ),
                "reconciled_at": row.get("reconciled_at"),
                "reconciled_by": row.get("reconciled_by"),
            })
        return items

    async def reconcile_dead_letter_job(
        self,
        *,
        workspace_id: str,
        job_id: str,
        actor_id: str,
        actor_role: str,
        decision: DeadLetterDecision,
        notes: str,
        idempotency_key: str,
    ) -> DeadLetterReconcileResponse:
        """Human-authorized dead-letter recovery; never reruns running jobs or refunds."""
        if not workspace_id:
            raise JobRejected("WORKSPACE_REQUIRED", 403)
        if actor_role not in HUMAN_ROLES:
            raise JobRejected("RECONCILIATION_FORBIDDEN", 403)
        cleaned_notes = notes.strip()
        if not 3 <= len(cleaned_notes) <= 1000:
            raise JobRejected("INVALID_RECONCILIATION_NOTES", 422)
        cleaned_key = idempotency_key.strip()
        if not cleaned_key or len(cleaned_key) > 200 or not cleaned_key.isascii():
            raise JobRejected("IDEMPOTENCY_KEY_REQUIRED", 400)
        if not getattr(self, "store", None) or not getattr(self.store, "driver", None):
            raise JobRejected("RESEARCH_QUEUE_UNAVAILABLE", 503)

        async with self.store.driver.session(database=self.store.database) as session:
            response = await session.execute_write(
                self._tx_reconcile_dead_letter_job,
                workspace_id=workspace_id,
                job_id=job_id,
                actor_id=actor_id,
                actor_role=actor_role,
                decision=decision,
                cleaned_notes=cleaned_notes,
                idempotency_key=cleaned_key,
            )

        log_audit_event(
            "dead_letter_reconciled",
            actor_id=actor_id,
            workspace_id=workspace_id,
            details={
                "reconciliation_id": response.reconciliation_id,
                "job_id": response.job_id,
                "decision": response.decision,
                "prior_state": response.prior_state,
                "reconciliation_status": response.reconciliation_status,
                "receipt_found": response.receipt_found,
                "reservation_retained": True,
                "replayed": response.replayed,
            },
        )
        emit_event(
            "dead_letter_reconciled",
            workspace_id=workspace_id,
            job_id=response.job_id,
            operation=response.operation,
            target_uuid=response.target_uuid,
            prior_state=response.prior_state,
            decision=response.decision,
            reconciliation_status=response.reconciliation_status,
            reconciliation_id=response.reconciliation_id,
            receipt_found=response.receipt_found,
            reconciled_receipt_id=response.reconciled_receipt_id,
            reservation_retained=True,
            replayed=response.replayed,
        )
        return response

    async def _tx_reconcile_dead_letter_job(
        self,
        tx,
        *,
        workspace_id: str,
        job_id: str,
        actor_id: str,
        actor_role: str,
        decision: DeadLetterDecision,
        cleaned_notes: str,
        idempotency_key: str,
    ) -> DeadLetterReconcileResponse:
        await self._lock(tx)
        row = await (await tx.run(
            "MATCH (j:ResearchJob {id:$job_id, workspace:$workspace}) "
            "RETURN j.state AS state, j.envelope AS envelope, j.prior_state AS prior_state, "
            "j.reserved_ms AS reserved_ms, j.reconciliation_status AS reconciliation_status, "
            "j.reconciliation_key AS reconciliation_key, "
            "j.reconciliation_intent_hash AS reconciliation_intent_hash, "
            "j.reconciliation_payload AS reconciliation_payload",
            job_id=job_id,
            workspace=workspace_id,
        )).single()
        if row is None:
            raise JobRejected("DEAD_LETTER_JOB_NOT_FOUND", 404)
        if row["state"] != "failed":
            raise JobRejected("JOB_NOT_IN_DEAD_LETTER", 409)

        intent_hash = digest([workspace_id, job_id, actor_id, actor_role, decision, cleaned_notes])
        if row.get("reconciliation_key") == idempotency_key:
            if row.get("reconciliation_intent_hash") != intent_hash:
                raise JobRejected("RECONCILIATION_IDEMPOTENCY_CONFLICT", 409)
            saved = DeadLetterReconcileResponse.model_validate_json(
                str(row["reconciliation_payload"])
            )
            return saved.model_copy(update={"replayed": True})
        if row.get("reconciliation_status") in ("retry_authorized", "reconciled_receipt"):
            raise JobRejected("JOB_ALREADY_RECONCILED", 409)

        operation, target_uuid = _envelope_meta(row.get("envelope"))
        raw_prior = row.get("prior_state")
        prior_state: DeadLetterPriorState = (
            raw_prior if raw_prior in ("queued", "running") else "unknown"
        )
        reserved_ms = max(0, int(row.get("reserved_ms") or 0))
        authorized_retry_key: str | None = None
        reconciled_receipt_id: str | None = None
        receipt_found = False

        if decision == "authorize_retry":
            if prior_state != "queued":
                raise JobRejected("UNCERTAIN_JOB_CANNOT_AUTO_RETRY", 409)
            new_status: Literal["quarantined", "retry_authorized", "reconciled_receipt"] = (
                "retry_authorized"
            )
            authorized_retry_key = f"dlq-retry:{job_id}:{digest([idempotency_key, job_id])[:16]}"
        elif decision == "reconcile_receipt":
            reconciled_receipt_id = await self._find_existing_receipt_id(
                tx, workspace_id=workspace_id, job_id=job_id,
                operation=operation, target_uuid=target_uuid,
            )
            receipt_found = reconciled_receipt_id is not None
            new_status = "reconciled_receipt" if receipt_found else "quarantined"
        else:
            new_status = "quarantined"

        reconciled_at = datetime.now(UTC).isoformat()
        response = DeadLetterReconcileResponse(
            reconciliation_id="dlq_" + digest([workspace_id, job_id, idempotency_key])[:32],
            job_id=job_id,
            workspace_id=workspace_id,
            operation=operation,
            target_uuid=target_uuid,
            prior_state=prior_state,
            decision=decision,
            reconciliation_status=new_status,
            reserved_ms=reserved_ms,
            reservation_retained=True,
            receipt_found=receipt_found,
            reconciled_receipt_id=reconciled_receipt_id,
            authorized_retry_key=authorized_retry_key,
            reconciled_by=actor_id,
            reconciled_at=reconciled_at,
            replayed=False,
        )
        await (await tx.run(
            "MATCH (j:ResearchJob {id:$job_id, workspace:$workspace}) "
            "SET j.dead_letter = true, "
            "j.reconciliation_status = $status, "
            "j.reconciliation_id = $reconciliation_id, "
            "j.reconciliation_key = $reconciliation_key, "
            "j.reconciliation_intent_hash = $intent_hash, "
            "j.reconciliation_notes_sha256 = $notes_sha256, "
            "j.reconciled_by = $reconciled_by, "
            "j.reconciled_at = $reconciled_at, "
            "j.authorized_retry_key = $authorized_retry_key, "
            "j.reconciled_receipt_id = $reconciled_receipt_id, "
            "j.reconciliation_payload = $payload "
            "RETURN j.id AS id",
            job_id=job_id,
            workspace=workspace_id,
            status=new_status,
            reconciliation_id=response.reconciliation_id,
            reconciliation_key=idempotency_key,
            intent_hash=intent_hash,
            notes_sha256=digest(cleaned_notes),
            reconciled_by=actor_id,
            reconciled_at=reconciled_at,
            authorized_retry_key=authorized_retry_key,
            reconciled_receipt_id=reconciled_receipt_id,
            payload=response.model_dump_json(),
        )).single(strict=True)
        return response

    @staticmethod
    async def _find_existing_receipt_id(
        tx, *, workspace_id: str, job_id: str, operation: str, target_uuid: str,
    ) -> str | None:
        group_id = workspace_group_id(workspace_id)
        specs = (
            (
                "checks:run",
                "MATCH (c:CheckResult {group_id:$group}) WHERE c.payload CONTAINS $job_id "
                "RETURN c.uuid AS receipt_id, c.payload AS payload",
                CheckResult,
                "job_id",
                "target_uuid",
            ),
            (
                "numerical_fixture:run",
                "MATCH (r:ResearchNumericalFixtureResult {group_id:$group, "
                "workspace_id:$workspace}) WHERE r.payload CONTAINS $job_id "
                "RETURN r.result_id AS receipt_id, r.payload AS payload",
                NumericalFixtureReceipt,
                "run_id",
                "candidate_id",
            ),
            (
                "research_case:run",
                "MATCH (r:ResearchExperimentResult {group_id:$group, "
                "workspace_id:$workspace}) WHERE r.payload CONTAINS $job_id "
                "RETURN r.result_id AS receipt_id, r.payload AS payload",
                ResearchCaseReceipt,
                "run_id",
                "candidate_id",
            ),
        )
        for op_name, query, model_cls, run_attr, target_attr in specs:
            if operation not in (op_name, "unknown"):
                continue
            cursor = await tx.run(query, group=group_id, workspace=workspace_id, job_id=job_id)
            async for rec in cursor:
                try:
                    parsed = model_cls.model_validate_json(str(rec["payload"]))
                    if getattr(parsed, run_attr) == job_id and (
                        target_uuid == "unknown" or getattr(parsed, target_attr) == target_uuid
                    ):
                        return str(rec["receipt_id"])
                except ValueError:
                    continue
        return None
