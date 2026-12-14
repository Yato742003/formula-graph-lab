"""Atomic job lease claim, result verification, and persistence completion."""
from __future__ import annotations

import hmac
import json
import time

from app.numerical_verification import NumericalFixtureReceipt, NumericalFixtureReceiptResponse
from app.observability import emit_event
from app.research_case import (
    ImplementationBindingReceipt,
    ResearchCaseReceipt,
    ResearchCaseReceiptResponse,
)
from app.research_jobs.envelopes import (
    DeadLetterPriorState,
    JobEnvelope,
    JobRejected,
    JobTicket,
    digest,
    research_case_job_payload,
    signature,
    verify_envelope,
)
from app.worker_auth import WorkerPrincipal


class QueueExecutionMixin:
    async def claim(self, ticket: JobTicket, actor: WorkerPrincipal, payload, image):
        envelope = verify_envelope(ticket.envelope.model_dump_json(), ticket.mac, self.key,
                                   actor, payload, image)
        if envelope.operation == "checks:run":
            source = await self.store.equation_source(
                workspace_id=envelope.workspace_id, equation_uuid=envelope.target_uuid,
            )
            if digest(source.get("latex")) != envelope.source_hash:
                raise JobRejected("JOB_SOURCE_MISMATCH", 422)
        elif envelope.operation == "numerical_fixture:run":
            await self._resolve_numerical_fixture_source(envelope, payload)
        else:
            binding = await self._research_case_binding(
                envelope.workspace_id, payload, image, envelope.execution_profile,
            )
            await self._validate_research_case_source(
                workspace_id=envelope.workspace_id,
                candidate_id=envelope.target_uuid,
                binding=binding,
                reserved_ms=envelope.reserved_ms,
                evaluation_role=str(payload.get("evaluation_role", "legacy_full")),
                evolution_id=payload.get("evolution_id"),
            )
        async with self.store.driver.session(database=self.store.database) as session:
            await session.execute_write(self._claim, ticket)
        self._emit_job_transition(
            envelope,
            from_state="queued",
            to_state="running",
            replayed=False,
        )

    async def _claim(self, tx, ticket):
        await self._lock(tx)
        row = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, state:'queued', envelope:$envelope, mac:$mac}) "
            "WHERE j.expires_at>$now SET j.state='running' RETURN j.id AS id",
            id=ticket.envelope.job_id, envelope=ticket.envelope.model_dump_json(),
            mac=ticket.mac, now=int(time.time()),
        )).single()
        if row is None:
            raise JobRejected("JOB_NOT_CLAIMABLE")

    async def _inspect_finish_row(self, tx, envelope: JobEnvelope, mac: str):
        return await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, envelope:$envelope, mac:$mac}) "
            "RETURN j.state AS state, j.expires_at AS expires_at, "
            "j.result AS result, j.result_mac AS result_mac, "
            "j.prior_state AS prior_state",
            id=envelope.job_id,
            envelope=envelope.model_dump_json(),
            mac=mac,
        )).single()

    @staticmethod
    async def _quarantine_late_job(
        tx, envelope: JobEnvelope, mac: str, now: int,
    ) -> DeadLetterPriorState:
        q_row = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, envelope:$envelope, mac:$mac}) "
            "WHERE j.state <> 'finished' "
            "SET j.prior_state = CASE WHEN j.state IN ['queued', 'running'] "
            "THEN j.state ELSE coalesce(j.prior_state, 'running') END, "
            "j.state = 'failed', "
            "j.dead_letter = true, "
            "j.failure_reason = coalesce(j.failure_reason, 'LATE_OR_EXPIRED_RESULT_DELIVERY'), "
            "j.reconciliation_status = CASE "
            "WHEN j.reconciliation_status IN ['reconciled_receipt', 'retry_authorized'] "
            "THEN j.reconciliation_status ELSE 'quarantined' END, "
            "j.quarantined_at = coalesce(j.quarantined_at, $now) "
            "RETURN j.prior_state AS prior_state",
            id=envelope.job_id,
            envelope=envelope.model_dump_json(),
            mac=mac,
            now=now,
        )).single()
        prior = q_row["prior_state"] if q_row else "unknown"
        return prior if prior in ("queued", "running") else "unknown"

    def _verify_finished_result_mac(self, job_id: str, row) -> str:
        stored_raw = row["result"]
        if stored_raw is None or not hmac.compare_digest(
            self._result_mac(job_id, str(stored_raw)), str(row["result_mac"] or ""),
        ):
            raise JobRejected("INVALID_RESULT_SIGNATURE", 403)
        return str(stored_raw)

    async def finish(self, ticket: JobTicket, result: str):
        if not hmac.compare_digest(signature(ticket.envelope, self.key), ticket.mac):
            raise JobRejected("INVALID_JOB_SIGNATURE", 403)
        async with self.store.driver.session(database=self.store.database) as session:
            status_tag, prior_state = await session.execute_write(self._finish, ticket, result)
        if status_tag in ("finished", "replayed"):
            self._emit_job_transition(
                ticket.envelope,
                from_state="running",
                to_state="finished",
                replayed=(status_tag == "replayed"),
            )
            return
        if status_tag == "quarantined":
            self._emit_dead_letter_alert(
                code="JOB_RESULT_REQUIRES_RECONCILIATION",
                workspace_id=ticket.envelope.workspace_id,
                job_id=ticket.envelope.job_id,
                operation=ticket.envelope.operation,
                target_uuid=ticket.envelope.target_uuid,
                prior_state=prior_state,
                reconciliation_status="quarantined",
            )
        raise JobRejected("JOB_RESULT_REQUIRES_RECONCILIATION")

    async def finish_numerical_fixture(
        self,
        ticket: JobTicket,
        *,
        research_store,
        idempotency_key: str,
        result: NumericalFixtureReceipt,
    ) -> NumericalFixtureReceiptResponse:
        envelope = ticket.envelope
        result = NumericalFixtureReceipt.model_validate(result.model_dump(mode="python"))
        if (
            envelope.operation != "numerical_fixture:run"
            or envelope.schema_version != "research-job.v2"
            or envelope.execution_profile is None
            or result.schema_version != "numerical-fixture-result.v2"
            or result.execution_image != envelope.image_id
            or result.execution_profile != envelope.execution_profile
            or result.run_id != envelope.job_id
            or result.workspace_id != envelope.workspace_id
            or result.candidate_id != envelope.target_uuid
            or result.actor_id != envelope.actor_id
            or not hmac.compare_digest(signature(envelope, self.key), ticket.mac)
        ):
            raise JobRejected("JOB_RESULT_MISMATCH", 422)
        async with self.store.driver.session(database=self.store.database) as session:
            status_tag, persisted, prior_state = await session.execute_write(
                self._finish_numerical_fixture,
                ticket,
                research_store,
                idempotency_key,
                result,
            )
        if status_tag in ("finished", "replayed") and persisted is not None:
            self._emit_job_transition(
                envelope,
                from_state="running",
                to_state="finished",
                replayed=persisted.replayed,
            )
            emit_event(
                "numerical_fixture_receipt",
                workspace_id=envelope.workspace_id,
                candidate_id=envelope.target_uuid,
                spec_id=persisted.result.problem_spec_id,
                result_id=persisted.result.result_id,
                run_id=persisted.result.run_id,
                seed=persisted.result.seed,
                outcome=persisted.result.outcome,
                replayed=persisted.replayed,
            )
            return persisted
        if status_tag == "quarantined":
            self._emit_dead_letter_alert(
                code="JOB_RESULT_REQUIRES_RECONCILIATION",
                workspace_id=envelope.workspace_id,
                job_id=envelope.job_id,
                operation=envelope.operation,
                target_uuid=envelope.target_uuid,
                prior_state=prior_state,
                reconciliation_status="quarantined",
            )
        raise JobRejected("JOB_RESULT_REQUIRES_RECONCILIATION")

    async def _finish_numerical_fixture(
        self,
        tx,
        ticket: JobTicket,
        research_store,
        idempotency_key: str,
        result: NumericalFixtureReceipt,
    ) -> tuple[str, NumericalFixtureReceiptResponse | None, DeadLetterPriorState]:
        await self._lock(tx)
        envelope = ticket.envelope
        now = int(time.time())
        row = await self._inspect_finish_row(tx, envelope, ticket.mac)
        if row is None:
            return ("missing", None, "unknown")
        if row["state"] == "finished":
            stored = NumericalFixtureReceipt.model_validate_json(
                self._verify_finished_result_mac(envelope.job_id, row)
            )
            if stored != result:
                raise JobRejected("JOB_RESULT_CONFLICT", 409)
            return (
                "replayed",
                NumericalFixtureReceiptResponse(result=stored, replayed=True),
                "running",
            )
        if row["state"] != "running" or int(row["expires_at"] or 0) <= now:
            prior = await self._quarantine_late_job(tx, envelope, ticket.mac, now)
            return ("quarantined", None, prior)

        group_id, receipt_key, intent_hash = research_store.numerical_fixture_receipt_identity(
            workspace_id=envelope.workspace_id,
            candidate_id=envelope.target_uuid,
            actor_id=envelope.actor_id,
            idempotency_key=idempotency_key,
            result=result,
        )
        appended = await research_store._tx_append_candidate_numerical_fixture(
            tx,
            group_id,
            envelope.workspace_id,
            envelope.target_uuid,
            envelope.actor_id,
            receipt_key,
            intent_hash,
            result,
        )
        result_json = result.model_dump_json()
        updated = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, state:'running', envelope:$envelope, mac:$mac}) "
            "WHERE j.expires_at>$now SET j.state='finished', j.result=$result, "
            "j.result_mac=$result_mac, j.finished_at=$now RETURN j.id AS id",
            id=envelope.job_id,
            envelope=envelope.model_dump_json(),
            mac=ticket.mac,
            now=now,
            result=result_json,
            result_mac=self._result_mac(envelope.job_id, result_json),
        )).single()
        if updated is None:
            prior = await self._quarantine_late_job(tx, envelope, ticket.mac, now)
            return ("quarantined", None, prior)
        return ("finished", appended, "running")

    async def finish_research_case(
        self,
        ticket: JobTicket,
        *,
        research_store,
        idempotency_key: str,
        binding: ImplementationBindingReceipt,
        result: ResearchCaseReceipt,
    ) -> ResearchCaseReceiptResponse:
        envelope = ticket.envelope
        binding = ImplementationBindingReceipt.model_validate(binding.model_dump(mode="python"))
        result = ResearchCaseReceipt.model_validate(result.model_dump(mode="python"))
        payload = research_case_job_payload(binding, result.evaluation_role, result.evolution_id)
        if (
            envelope.operation != "research_case:run"
            or envelope.schema_version != "research-job.v2"
            or envelope.execution_profile is None
            or binding.schema_version != "implementation-binding.v2"
            or binding.execution_profile != envelope.execution_profile
            or result.schema_version != "research-case-result.v3"
            or result.execution_profile != envelope.execution_profile
            or result.run_id != envelope.job_id
            or result.workspace_id != envelope.workspace_id
            or result.candidate_id != envelope.target_uuid
            or result.actor_id != envelope.actor_id
            or result.binding_id != binding.binding_id
            or result.binding_hash != binding.binding_hash
            or result.candidate_hash != binding.candidate_hash
            or result.protocol_hash != binding.protocol_hash
            or envelope.image_id != binding.execution_image
            or envelope.payload_hash != digest(payload)
            or envelope.source_hash != digest([
                binding.candidate_id, binding.candidate_hash, binding.binding_hash
            ])
            or not hmac.compare_digest(signature(envelope, self.key), ticket.mac)
        ):
            raise JobRejected("JOB_RESULT_MISMATCH", 422)
        async with self.store.driver.session(database=self.store.database) as session:
            status_tag, persisted, prior_state = await session.execute_write(
                self._finish_research_case,
                ticket,
                research_store,
                idempotency_key,
                binding,
                result,
            )
        if status_tag in ("finished", "replayed") and persisted is not None:
            self._emit_job_transition(
                envelope,
                from_state="running",
                to_state="finished",
                replayed=persisted.replayed,
            )
            emit_event(
                "research_case_receipt",
                workspace_id=envelope.workspace_id,
                candidate_id=envelope.target_uuid,
                spec_id=persisted.result.problem_spec_id,
                binding_id=persisted.binding.binding_id,
                result_id=persisted.result.result_id,
                run_id=persisted.result.run_id,
                evaluation_role=persisted.result.evaluation_role,
                evolution_id=persisted.result.evolution_id,
                outcome=persisted.result.outcome,
                replayed=persisted.replayed,
            )
            return persisted
        if status_tag == "quarantined":
            self._emit_dead_letter_alert(
                code="JOB_RESULT_REQUIRES_RECONCILIATION",
                workspace_id=envelope.workspace_id,
                job_id=envelope.job_id,
                operation=envelope.operation,
                target_uuid=envelope.target_uuid,
                prior_state=prior_state,
                reconciliation_status="quarantined",
            )
        raise JobRejected("JOB_RESULT_REQUIRES_RECONCILIATION")

    async def _finish_research_case(
        self,
        tx,
        ticket: JobTicket,
        research_store,
        idempotency_key: str,
        binding: ImplementationBindingReceipt,
        result: ResearchCaseReceipt,
    ) -> tuple[str, ResearchCaseReceiptResponse | None, DeadLetterPriorState]:
        await self._lock(tx)
        envelope = ticket.envelope
        now = int(time.time())
        row = await self._inspect_finish_row(tx, envelope, ticket.mac)
        if row is None:
            return ("missing", None, "unknown")
        if row["state"] == "finished":
            stored = ResearchCaseReceiptResponse.model_validate_json(
                self._verify_finished_result_mac(envelope.job_id, row)
            )
            incoming = ResearchCaseReceiptResponse(binding=binding, result=result, replayed=False)
            if stored.model_copy(update={"replayed": False}) != incoming:
                raise JobRejected("JOB_RESULT_CONFLICT", 409)
            return ("replayed", stored.model_copy(update={"replayed": True}), "running")
        if row["state"] != "running" or int(row["expires_at"] or 0) <= now:
            prior = await self._quarantine_late_job(tx, envelope, ticket.mac, now)
            return ("quarantined", None, prior)

        group_id, receipt_key, intent_hash = research_store.research_case_receipt_identity(
            workspace_id=envelope.workspace_id,
            candidate_id=envelope.target_uuid,
            actor_id=envelope.actor_id,
            idempotency_key=idempotency_key,
            binding=binding,
            result=result,
        )
        appended = await research_store._tx_append_registered_research_case(
            tx,
            group_id,
            envelope.workspace_id,
            envelope.target_uuid,
            envelope.actor_id,
            receipt_key,
            intent_hash,
            binding,
            result,
        )
        result_json = ResearchCaseReceiptResponse(
            binding=binding, result=result, replayed=False
        ).model_dump_json()
        updated = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, state:'running', envelope:$envelope, mac:$mac}) "
            "WHERE j.expires_at>$now SET j.state='finished', j.result=$result, "
            "j.result_mac=$result_mac, j.finished_at=$now RETURN j.id AS id",
            id=envelope.job_id,
            envelope=envelope.model_dump_json(),
            mac=ticket.mac,
            now=now,
            result=result_json,
            result_mac=self._result_mac(envelope.job_id, result_json),
        )).single()
        if updated is None:
            prior = await self._quarantine_late_job(tx, envelope, ticket.mac, now)
            return ("quarantined", None, prior)
        return ("finished", appended, "running")

    async def _finish(self, tx, ticket: JobTicket, result: str) -> tuple[str, DeadLetterPriorState]:
        await self._lock(tx)
        now = int(time.time())
        row = await self._inspect_finish_row(tx, ticket.envelope, ticket.mac)
        if row is None:
            return ("missing", "unknown")
        if row["state"] == "finished":
            stored_raw = self._verify_finished_result_mac(ticket.envelope.job_id, row)
            try:
                equal = json.loads(stored_raw) == json.loads(result)
            except (ValueError, TypeError):
                equal = stored_raw == result
            if not equal:
                raise JobRejected("JOB_RESULT_CONFLICT", 409)
            return ("replayed", "running")
        if row["state"] != "running" or int(row["expires_at"] or 0) <= now:
            prior = await self._quarantine_late_job(tx, ticket.envelope, ticket.mac, now)
            return ("quarantined", prior)
        updated = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id, state:'running', envelope:$envelope, mac:$mac}) "
            "WHERE j.expires_at>$now SET j.state='finished', j.result=$result, "
            "j.result_mac=$result_mac, j.finished_at=$now RETURN j.id AS id",
            id=ticket.envelope.job_id, envelope=ticket.envelope.model_dump_json(),
            mac=ticket.mac, now=now, result=result,
            result_mac=self._result_mac(ticket.envelope.job_id, result),
        )).single()
        if updated is None:
            prior = await self._quarantine_late_job(tx, ticket.envelope, ticket.mac, now)
            return ("quarantined", prior)
        return ("finished", "running")
