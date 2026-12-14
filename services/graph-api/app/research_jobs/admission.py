"""Workspace job admission, concurrency locks, and quota reservations."""
from __future__ import annotations

import hmac
import json
import time
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from app.episodes import workspace_group_id
from app.execution_profile import ExecutionProfile, capture_execution_profile, validate_live_profile
from app.numerical_verification import build_numerical_suite_input
from app.problem_spec import ProblemSpecSnapshot, definition_hash
from app.research_case import (
    ImplementationBindingReceipt,
    ResearchCaseReceiptResponse,
    make_implementation_binding,
    phase_budget_ms,
)
from app.research_compiler import CompiledCandidate, _verify_candidate_identity
from app.research_jobs.envelopes import (
    JobEnvelope,
    JobRejected,
    JobTicket,
    digest,
    research_case_job_payload,
    signature,
    validate_numerical_fixture_payload,
    validate_research_case_payload,
    validate_symbolic_check_payload,
)
from app.sandbox import IMAGE_ID
from app.worker_auth import WorkerPrincipal


class QueueAdmissionMixin:
    async def admit(self, actor: WorkerPrincipal, *, workspace_id: str, target_uuid: str,
                    idempotency_key: str, request_hash: str, payload: dict[str, object],
                    image: str, execution_profile: ExecutionProfile | None = None) -> JobTicket:
        actor.require("checks:run", workspace_id)
        validate_symbolic_check_payload(payload)
        if not IMAGE_ID.fullmatch(image):
            raise JobRejected("UNPINNED_SANDBOX_IMAGE", 503)
        try:
            profile = execution_profile or capture_execution_profile(
                image, "symbolic", payload["timeout_ms"],
            )
            validate_live_profile(profile, image, "symbolic")
        except ValueError as exc:
            if str(exc) == "EXECUTION_PROFILE_DRIFT":
                raise JobRejected("EXECUTION_PROFILE_DRIFT", 409) from exc
            raise JobRejected("INVALID_JOB_INPUT", 422) from exc
        if profile.invocation_limit_ms != min(payload["timeout_ms"], profile.timeout_cap_ms):
            raise JobRejected("INVALID_JOB_INPUT", 422)
        source = await self.store.equation_source(
            workspace_id=workspace_id, equation_uuid=target_uuid,
        )
        if source.get("latex") != payload.get("formula_a"):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
        now = int(time.time())
        job_id = str(uuid5(NAMESPACE_URL, json.dumps([workspace_id, target_uuid, idempotency_key])))
        envelope = JobEnvelope(
            schema_version="research-job.v2",
            job_id=job_id,
            workspace_id=workspace_id, target_uuid=target_uuid, actor_id=actor.identity,
            request_hash=request_hash, source_hash=digest(payload["formula_a"]),
            payload_hash=digest(payload), image_id=image, execution_profile=profile,
            issued_at=now, expires_at=now + 120,
            reserved_ms=payload["timeout_ms"],
        )
        async with self.store.driver.session(database=self.store.database) as session:
            raw, mac, result, result_mac = await session.execute_write(self._admit, envelope, now)
        ticket = JobTicket(JobEnvelope.model_validate_json(raw), mac, result)
        if not hmac.compare_digest(signature(ticket.envelope, self.key), mac):
            raise JobRejected("INVALID_JOB_SIGNATURE", 403)
        if result is not None and not hmac.compare_digest(
            self._result_mac(envelope.job_id, result), result_mac or "",
        ):
            raise JobRejected("INVALID_RESULT_SIGNATURE", 403)
        self._emit_job_transition(
            ticket.envelope,
            to_state="finished" if result is not None else "queued",
            replayed=result is not None,
        )
        return ticket

    async def admit_numerical_fixture(
        self,
        actor: WorkerPrincipal,
        *,
        workspace_id: str,
        candidate_id: str,
        idempotency_key: str,
        payload: dict[str, object],
        image: str,
        reserved_ms: int,
        execution_profile: ExecutionProfile | None = None,
    ) -> JobTicket:
        """Reserve bounded quota for the fixed synthetic worker, never candidate code."""
        actor.require("checks:run", workspace_id)
        validate_numerical_fixture_payload(payload)
        if (
            payload["candidate_id"] != candidate_id
            or type(reserved_ms) is not int
            or not 10 <= reserved_ms <= 30_000
            or not IMAGE_ID.fullmatch(image)
        ):
            raise JobRejected("INVALID_NUMERICAL_FIXTURE_INPUT", 422)
        if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
            raise JobRejected("INVALID_IDEMPOTENCY_KEY", 422)
        try:
            profile = execution_profile or capture_execution_profile(
                image, "numerical", reserved_ms,
            )
            validate_live_profile(profile, image, "numerical")
        except ValueError as exc:
            if str(exc) == "EXECUTION_PROFILE_DRIFT":
                raise JobRejected("EXECUTION_PROFILE_DRIFT", 409) from exc
            raise JobRejected("INVALID_NUMERICAL_FIXTURE_INPUT", 422) from exc
        if profile.invocation_limit_ms != min(reserved_ms, profile.timeout_cap_ms):
            raise JobRejected("INVALID_NUMERICAL_FIXTURE_INPUT", 422)

        group_id = workspace_group_id(workspace_id)
        rows, _, _ = await self.store.driver.execute_query(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=candidate_id,
            group=group_id,
            database_=self.store.database,
        )
        if not rows:
            raise JobRejected("JOB_SOURCE_NOT_FOUND", 404)
        candidate = CompiledCandidate.model_validate_json(rows[0]["payload"])
        _verify_candidate_identity(candidate)
        if (
            candidate.workspace_id != workspace_id
            or candidate.content_hash != payload["candidate_hash"]
        ):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
        await self._validate_numerical_fixture_spec(
            group_id=group_id,
            candidate=candidate,
            payload=payload,
            reserved_ms=reserved_ms,
        )

        now = int(time.time())
        job_id = str(uuid5(NAMESPACE_URL, json.dumps(
            [workspace_id, "numerical_fixture:run", candidate_id, idempotency_key],
        )))
        envelope = JobEnvelope(
            schema_version="research-job.v2",
            job_id=job_id,
            workspace_id=workspace_id,
            target_uuid=candidate_id,
            actor_id=actor.identity,
            operation="numerical_fixture:run",
            request_hash=digest([payload, image, reserved_ms, profile.model_dump(mode="json")]),
            source_hash=digest([candidate_id, candidate.content_hash]),
            payload_hash=digest(payload),
            image_id=image,
            execution_profile=profile,
            issued_at=now,
            expires_at=now + 120,
            reserved_ms=reserved_ms,
        )
        async with self.store.driver.session(database=self.store.database) as session:
            raw, mac, result, result_mac = await session.execute_write(
                self._admit, envelope, now
            )
        ticket = JobTicket(JobEnvelope.model_validate_json(raw), mac, result)
        if not hmac.compare_digest(signature(ticket.envelope, self.key), mac):
            raise JobRejected("INVALID_JOB_SIGNATURE", 403)
        if result is not None and not hmac.compare_digest(
            self._result_mac(envelope.job_id, result), result_mac or "",
        ):
            raise JobRejected("INVALID_RESULT_SIGNATURE", 403)
        self._emit_job_transition(
            ticket.envelope,
            to_state="finished" if result is not None else "queued",
            replayed=result is not None,
        )
        return ticket

    async def admit_research_case(
        self,
        actor: WorkerPrincipal,
        *,
        workspace_id: str,
        candidate_id: str,
        idempotency_key: str,
        binding: ImplementationBindingReceipt,
        reserved_ms: int,
        evaluation_role: str = "legacy_full",
        evolution_id: str | None = None,
    ) -> JobTicket:
        actor.require("experiments:run", workspace_id)
        payload = research_case_job_payload(binding, evaluation_role, evolution_id)
        validate_research_case_payload(payload)
        if (
            candidate_id != binding.candidate_id
            or binding.workspace_id != workspace_id
            or type(reserved_ms) is not int
            or not 10 <= reserved_ms <= 30_000
            or not IMAGE_ID.fullmatch(binding.execution_image)
            or not idempotency_key
            or len(idempotency_key) > 200
            or not idempotency_key.isascii()
        ):
            raise JobRejected("INVALID_RESEARCH_CASE_INPUT", 422)
        if (
            binding.schema_version != "implementation-binding.v2"
            or binding.execution_profile is None
        ):
            raise JobRejected("LEGACY_BINDING_PROFILE_REQUIRED", 422)
        try:
            validate_live_profile(
                binding.execution_profile, binding.execution_image, "research_case",
            )
        except ValueError as exc:
            if str(exc) == "EXECUTION_PROFILE_DRIFT":
                raise JobRejected("EXECUTION_PROFILE_DRIFT", 409) from exc
            raise JobRejected("INVALID_RESEARCH_CASE_INPUT", 422) from exc
        await self._validate_research_case_source(
            workspace_id=workspace_id,
            candidate_id=candidate_id,
            binding=binding,
            reserved_ms=reserved_ms,
            evaluation_role=evaluation_role, evolution_id=evolution_id,
        )
        now = int(time.time())
        job_id = str(uuid5(NAMESPACE_URL, json.dumps(
            [workspace_id, "research_case:run", candidate_id, idempotency_key]
        )))
        envelope = JobEnvelope(
            schema_version="research-job.v2",
            job_id=job_id,
            workspace_id=workspace_id,
            target_uuid=candidate_id,
            actor_id=actor.identity,
            operation="research_case:run",
            request_hash=digest([
                payload,
                binding.execution_image,
                reserved_ms,
                binding.execution_profile.model_dump(mode="json"),
            ]),
            source_hash=digest([candidate_id, binding.candidate_hash, binding.binding_hash]),
            payload_hash=digest(payload),
            image_id=binding.execution_image,
            execution_profile=binding.execution_profile,
            issued_at=now,
            expires_at=now + 120,
            reserved_ms=reserved_ms,
        )
        async with self.store.driver.session(database=self.store.database) as session:
            raw, mac, result, result_mac = await session.execute_write(
                self._admit, envelope, now, payload
            )
        ticket = JobTicket(JobEnvelope.model_validate_json(raw), mac, result)
        if not hmac.compare_digest(signature(ticket.envelope, self.key), mac):
            raise JobRejected("INVALID_JOB_SIGNATURE", 403)
        if result is not None and not hmac.compare_digest(
            self._result_mac(envelope.job_id, result), result_mac or ""
        ):
            raise JobRejected("INVALID_RESULT_SIGNATURE", 403)
        self._emit_job_transition(
            ticket.envelope,
            to_state="finished" if result is not None else "queued",
            replayed=result is not None,
        )
        return ticket

    @staticmethod
    async def _lock(tx):
        await (await tx.run("MERGE (q:ResearchQueueLock {id:'admission.v1'}) "
                           "SET q.serial=coalesce(q.serial,0)+1")).consume()

    async def research_case_retry(
        self, actor, workspace_id, candidate_id, key, role, evolution_id,
    ):
        """Recover the original binding timestamp; retries never manufacture a new intent."""
        actor.require("experiments:run", workspace_id)
        job_id = str(uuid5(NAMESPACE_URL, json.dumps(
            [workspace_id, "research_case:run", candidate_id, key]
        )))
        rows, _, _ = await self.store.driver.execute_query(
            "MATCH (j:ResearchJob {id:$id,workspace:$workspace}) "
            "RETURN j.envelope AS envelope,j.mac AS mac,j.input_payload AS input,"
            "j.result AS result,j.result_mac AS result_mac",
            id=job_id, workspace=workspace_id, database_=self.store.database,
        )
        if not rows:
            return None, None
        row = rows[0]
        envelope = JobEnvelope.model_validate_json(row["envelope"])
        if (envelope.actor_id != actor.identity or envelope.target_uuid != candidate_id
                or envelope.workspace_id != workspace_id
                or envelope.operation != "research_case:run"
                or not hmac.compare_digest(signature(envelope, self.key), row["mac"] or "")):
            raise JobRejected("INVALID_JOB_SIGNATURE", 403)
        if not row["input"]:
            raise JobRejected("LEGACY_JOB_REQUIRES_RECONCILIATION")
        payload = json.loads(row["input"])
        validate_research_case_payload(payload)
        if (digest(payload) != envelope.payload_hash
                or payload.get("evaluation_role") != role
                or payload.get("evolution_id") != evolution_id):
            raise JobRejected("JOB_IDEMPOTENCY_CONFLICT")
        if row["result"] is None:
            if envelope.schema_version != "research-job.v2" or envelope.execution_profile is None:
                raise JobRejected("LEGACY_JOB_REQUIRES_RECONCILIATION")
            try:
                validate_live_profile(
                    envelope.execution_profile, envelope.image_id, "research_case",
                )
            except ValueError as exc:
                if str(exc) == "EXECUTION_PROFILE_DRIFT":
                    raise JobRejected("EXECUTION_PROFILE_DRIFT", 409) from exc
                raise JobRejected("INVALID_JOB_ENVELOPE", 422) from exc
            return payload, None
        if not hmac.compare_digest(
            self._result_mac(job_id, row["result"]), row["result_mac"] or "",
        ):
            raise JobRejected("INVALID_RESULT_SIGNATURE", 403)
        saved = ResearchCaseReceiptResponse.model_validate_json(row["result"])
        if (saved.result.run_id != job_id or saved.result.actor_id != actor.identity
                or saved.result.candidate_id != candidate_id
                or saved.result.evaluation_role != role or saved.result.evolution_id != evolution_id
                or saved.binding.execution_profile != envelope.execution_profile
                or saved.result.execution_profile != envelope.execution_profile
                or research_case_job_payload(saved.binding, role, evolution_id) != payload):
            raise JobRejected("JOB_RESULT_MISMATCH", 422)
        return payload, saved.model_copy(update={"replayed": True})

    async def _admit(self, tx, envelope, now, input_payload=None):
        await self._lock(tx)
        old = await (await tx.run(
            "MATCH (j:ResearchJob {id:$id}) RETURN j.envelope AS envelope, "
            "j.mac AS mac, j.result AS result, j.result_mac AS result_mac", id=envelope.job_id,
        )).single()
        if old:
            prior = JobEnvelope.model_validate_json(old["envelope"])
            if prior.model_dump(exclude={"issued_at", "expires_at"}) != envelope.model_dump(
                exclude={"issued_at", "expires_at"},
            ):
                raise JobRejected("JOB_IDEMPOTENCY_CONFLICT")
            return old["envelope"], old["mac"], old["result"], old["result_mac"]
        counts = await (await tx.run(
            "MATCH (j:ResearchJob) WHERE j.expires_at>$now AND j.state IN ['queued','running'] "
            "RETURN count(j) AS total, "
            "sum(CASE WHEN j.workspace=$workspace THEN 1 ELSE 0 END) AS own",
            now=now, workspace=envelope.workspace_id,
        )).single()
        budget = await (await tx.run(
            "MATCH (j:ResearchJob {workspace:$workspace}) WHERE j.issued_at>$since "
            "RETURN coalesce(sum(j.reserved_ms),0) AS reserved",
            workspace=envelope.workspace_id, since=now - 3600,
        )).single()
        if (counts["total"] >= self.MAX_GLOBAL_RUNNING
                or counts["own"] >= self.MAX_WORKSPACE_RUNNING
                or budget["reserved"] + envelope.reserved_ms > self.MAX_HOURLY_RESERVED_MS):
            raise JobRejected("RESEARCH_QUOTA_EXCEEDED", 429)
        raw, mac = envelope.model_dump_json(), signature(envelope, self.key)
        await (await tx.run(
            "CREATE (j:ResearchJob {id:$id, workspace:$workspace, envelope:$envelope, "
            "mac:$mac, state:'queued', issued_at:$issued, expires_at:$expiry, reserved_ms:$ms,"
            "input_payload:$input})",
            id=envelope.job_id, workspace=envelope.workspace_id, envelope=raw, mac=mac,
            issued=envelope.issued_at, expiry=envelope.expires_at, ms=envelope.reserved_ms,
            input=json.dumps(input_payload, sort_keys=True) if input_payload is not None else None,
        )).consume()
        return raw, mac, None, None

    async def _resolve_numerical_fixture_source(
        self,
        envelope: JobEnvelope,
        payload: dict[str, object],
    ) -> None:
        rows, _, _ = await self.store.driver.execute_query(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=envelope.target_uuid,
            group=workspace_group_id(envelope.workspace_id),
            database_=self.store.database,
        )
        if not rows:
            raise JobRejected("JOB_SOURCE_NOT_FOUND", 404)
        candidate = CompiledCandidate.model_validate_json(rows[0]["payload"])
        _verify_candidate_identity(candidate)
        if (
            candidate.workspace_id != envelope.workspace_id
            or candidate.candidate_id != envelope.target_uuid
            or digest([candidate.candidate_id, candidate.content_hash]) != envelope.source_hash
        ):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
        await self._validate_numerical_fixture_spec(
            group_id=workspace_group_id(envelope.workspace_id),
            candidate=candidate,
            payload=payload,
            reserved_ms=envelope.reserved_ms,
        )

    async def _validate_numerical_fixture_spec(
        self,
        *,
        group_id: str,
        candidate: CompiledCandidate,
        payload: dict[str, object],
        reserved_ms: int,
    ) -> None:
        result, _, _ = await self.store.driver.execute_query(
            "MATCH (s:ProblemSpec {spec_id:$spec_id, group_id:$group}) "
            "RETURN s.payload AS payload LIMIT 1",
            spec_id=candidate.problem_spec_id,
            group=group_id,
            database_=self.store.database,
        )
        if not result:
            raise JobRejected("JOB_SPEC_NOT_FOUND", 404)
        spec = ProblemSpecSnapshot.model_validate_json(result[0]["payload"])
        if (
            definition_hash(spec.definition) != spec.content_hash
            or spec.workspace_id != candidate.workspace_id
            or spec.content_hash != candidate.problem_spec_hash
            or payload["dtype"] != spec.definition.dtype
            or payload["seed"] not in spec.definition.seeds
        ):
            raise JobRejected("JOB_SPEC_MISMATCH", 422)

        parent_candidate = None
        if candidate.operator == "lower_mixture_to_concatenation":
            if len(candidate.parents) != 1:
                raise JobRejected("JOB_SOURCE_MISMATCH", 422)
            parent_result, _, _ = await self.store.driver.execute_query(
                "MATCH (p:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
                "RETURN p.payload AS payload LIMIT 1",
                candidate_id=candidate.parents[0].entity_id,
                group=group_id,
                database_=self.store.database,
            )
            if not parent_result:
                raise JobRejected("JOB_SOURCE_NOT_FOUND", 404)
            parent_candidate = CompiledCandidate.model_validate_json(parent_result[0]["payload"])
            _verify_candidate_identity(parent_candidate)
        try:
            expected_payload = build_numerical_suite_input(
                candidate,
                spec,
                seed=payload["seed"],
                parent_candidate=parent_candidate,
            ) | {"candidate_id": candidate.candidate_id}
        except (TypeError, ValueError) as exc:
            raise JobRejected("JOB_SPEC_MISMATCH", 422) from exc
        expected_reservation = min(
            30_000, max(10, spec.definition.budget.wall_time_ms)
        )
        if payload != expected_payload or reserved_ms != expected_reservation:
            raise JobRejected("JOB_INPUT_MISMATCH", 422)

    async def _research_case_binding(
        self,
        workspace_id: str,
        payload: dict[str, object],
        image: str,
        execution_profile: ExecutionProfile | None,
    ) -> ImplementationBindingReceipt:
        if execution_profile is None:
            raise JobRejected("LEGACY_JOB_PROFILE_REQUIRED", 422)
        rows, _, _ = await self.store.driver.execute_query(
            "MATCH (c:ResearchCandidate {candidate_id:$candidate_id, group_id:$group}) "
            "RETURN c.payload AS payload LIMIT 1",
            candidate_id=payload["candidate_id"],
            group=workspace_group_id(workspace_id),
            database_=self.store.database,
        )
        if not rows:
            raise JobRejected("JOB_SOURCE_NOT_FOUND", 404)
        candidate = CompiledCandidate.model_validate_json(rows[0]["payload"])
        candidate, spec, parent = await self.store.prepare_registered_research_case(
            workspace_id=workspace_id, candidate_id=candidate.candidate_id
        )
        try:
            binding = make_implementation_binding(
                candidate,
                spec,
                parent_candidate=parent,
                execution_image=image,
                now=datetime.fromisoformat(
                    str(payload["binding_created_at"]).replace("Z", "+00:00")
                ),
                execution_profile=execution_profile,
            )
        except ValueError as exc:
            raise JobRejected("JOB_SOURCE_MISMATCH", 422) from exc
        if (
            binding.binding_id != payload["binding_id"]
            or binding.binding_hash != payload["binding_hash"]
            or binding.protocol_hash != payload["protocol_hash"]
        ):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
        return binding

    async def _validate_research_case_source(
        self,
        *,
        workspace_id: str,
        candidate_id: str,
        binding: ImplementationBindingReceipt,
        reserved_ms: int,
        evaluation_role: str = "legacy_full",
        evolution_id: str | None = None,
    ) -> None:
        if evaluation_role == "legacy_full":
            raise JobRejected("LEGACY_FULL_PROTOCOL_IS_REPLAY_ONLY", 422)
        await self.store.authorize_protocol_phase(
            workspace_id=workspace_id, candidate_id=candidate_id,
            evaluation_role=evaluation_role, evolution_id=evolution_id,
        )
        if evolution_id is not None:
            await self.store.require_protocol_scope_review(binding)
        candidate, spec, parent = await self.store.prepare_registered_research_case(
            workspace_id=workspace_id, candidate_id=candidate_id
        )
        expected = make_implementation_binding(
            candidate,
            spec,
            parent_candidate=parent,
            execution_image=binding.execution_image,
            now=binding.created_at,
            execution_profile=binding.execution_profile,
        )
        if expected != binding or reserved_ms != phase_budget_ms(evaluation_role):
            raise JobRejected("JOB_INPUT_MISMATCH", 422)
