"""Queue rejection errors, HMAC job envelopes, and payload validators."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_serializer, model_validator

from app.execution_profile import ExecutionProfile, WorkerKind, validate_live_profile
from app.research_case import (
    PER_TRIAL_TIMEOUT_MS,
    ImplementationBindingReceipt,
    validate_protocol_profile,
)
from app.worker_auth import WorkerPrincipal, configured_credentials


class JobRejected(ValueError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.status = status

DeadLetterDecision = Literal["quarantine", "authorize_retry", "reconcile_receipt"]

DeadLetterPriorState = Literal["queued", "running", "unknown"]

DeadLetterReconcileStatus = Literal[
    "pending", "quarantined", "retry_authorized", "reconciled_receipt"
]

class DeadLetterReconcileRequest(BaseModel):
    decision: DeadLetterDecision
    notes: str = Field(min_length=3, max_length=1000)
    model_config = {"extra": "forbid", "frozen": True}

class DeadLetterReconcileResponse(BaseModel):
    reconciliation_id: str
    job_id: str
    workspace_id: str
    operation: str
    target_uuid: str
    prior_state: DeadLetterPriorState
    decision: DeadLetterDecision
    reconciliation_status: Literal["quarantined", "retry_authorized", "reconciled_receipt"]
    reserved_ms: int = Field(ge=0)
    reservation_retained: Literal[True] = True
    receipt_found: bool = False
    reconciled_receipt_id: str | None = None
    authorized_retry_key: str | None = None
    reconciled_by: str
    reconciled_at: str
    replayed: bool = False
    model_config = {"extra": "forbid", "frozen": True}

def _envelope_meta(raw_envelope: object) -> tuple[str, str]:
    if isinstance(raw_envelope, str) and raw_envelope:
        try:
            parsed = json.loads(raw_envelope)
            if isinstance(parsed, dict):
                op = parsed.get("operation")
                target = parsed.get("target_uuid")
                return (
                    op if isinstance(op, str) and op else "unknown",
                    target if isinstance(target, str) and target else "unknown",
                )
        except (ValueError, TypeError):
            pass
    return ("unknown", "unknown")

OPERATION_WORKER_KIND: dict[str, WorkerKind] = {
    "checks:run": "symbolic",
    "numerical_fixture:run": "numerical",
    "research_case:run": "research_case",
}

class JobEnvelope(BaseModel):
    schema_version: Literal["research-job.v1", "research-job.v2"] = "research-job.v1"
    job_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    workspace_id: str = Field(min_length=1, max_length=200)
    target_uuid: str = Field(min_length=1, max_length=200)
    actor_id: str = Field(min_length=1, max_length=200)
    operation: Literal[
        "checks:run", "numerical_fixture:run", "research_case:run"
    ] = "checks:run"
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    execution_profile: ExecutionProfile | None = None
    issued_at: int = Field(ge=0)
    expires_at: int = Field(ge=0)
    reserved_ms: int = Field(ge=10, le=30_000)
    model_config = {"extra": "forbid", "frozen": True, "strict": True}

    @model_validator(mode="after")
    def validate_execution_profile(self) -> JobEnvelope:
        if (self.schema_version == "research-job.v2") != (self.execution_profile is not None):
            raise ValueError("Version 2 job envelopes require a captured execution profile.")
        if self.execution_profile is not None and (
            self.execution_profile.image_id != self.image_id
            or self.execution_profile.worker_kind != OPERATION_WORKER_KIND[self.operation]
        ):
            raise ValueError("Job execution profile does not match its operation or image.")
        return self

    @model_serializer(mode="wrap")
    def serialize_envelope(self, handler):
        payload = handler(self)
        if self.schema_version == "research-job.v1":
            payload.pop("execution_profile", None)
        return payload

def digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def configured_queue_key() -> bytes:
    key = os.getenv("FGL_RESEARCH_QUEUE_SECRET", "")
    service_token = os.getenv("SERVICE_TOKEN", "")
    if (
        not re.fullmatch(r"[\x21-\x7e]{32,256}", key)
        or (service_token and hmac.compare_digest(key, service_token))
    ):
        raise ValueError("Independent research queue secret required.")
    if any(hmac.compare_digest(key, c.token.get_secret_value()) for c in configured_credentials()):
        raise ValueError("Queue and worker credentials must differ.")
    return key.encode()

def signature(envelope: JobEnvelope, key: bytes) -> str:
    return hmac.new(key, envelope.model_dump_json().encode(), hashlib.sha256).hexdigest()

def validate_symbolic_check_payload(payload: dict[str, object]) -> None:
    base_keys = {"formula_a", "formula_b", "format", "timeout_ms"}
    review_keys = {"contract_review_ids", "contract_review_hash"}
    if review_keys & payload.keys():
        review_ids = payload.get("contract_review_ids")
        review_hash = payload.get("contract_review_hash")
        if (
            not review_keys <= payload.keys()
            or not isinstance(review_ids, (list, tuple))
            or len(review_ids) > 500
            or any(not isinstance(item, str) or not 1 <= len(item) <= 200 for item in review_ids)
            or not isinstance(review_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", review_hash)
        ):
            raise JobRejected("INVALID_JOB_INPUT", 422)
    if (
        set(payload) - review_keys != base_keys
        or payload.get("format") != "latex"
        or any(
            not isinstance(payload.get(k), str) or not 1 <= len(payload[k]) <= 20_000
            for k in ("formula_a", "formula_b")
        )
        or type(payload.get("timeout_ms")) is not int
        or not 10 <= payload["timeout_ms"] <= 30_000
    ):
        raise JobRejected("INVALID_JOB_INPUT", 422)

def validate_numerical_fixture_payload(payload: dict[str, object]) -> None:
    if (
        set(payload) != {
            "candidate_id", "candidate_hash", "suite_version", "seed", "dtype",
            "lambda", "left_rank", "right_rank",
        }
        or not isinstance(payload.get("candidate_id"), str)
        or len(payload["candidate_id"]) != 37
        or not payload["candidate_id"].startswith("cand_")
        or any(ch not in "0123456789abcdef" for ch in payload["candidate_id"][5:])
        or not isinstance(payload.get("candidate_hash"), str)
        or len(payload["candidate_hash"]) != 64
        or any(ch not in "0123456789abcdef" for ch in payload["candidate_hash"])
        or payload.get("suite_version") != "feature-kernel-fixture.v1"
        or type(payload.get("seed")) is not int
        or not 0 <= payload["seed"] <= 2**31 - 1
        or not isinstance(payload.get("dtype"), str)
        or payload["dtype"] not in {"float32", "float64", "bfloat16"}
        or type(payload.get("lambda")) not in (int, float)
        or not math.isfinite(payload["lambda"])
        or not 0 <= payload["lambda"] <= 1
        or type(payload.get("left_rank")) is not int
        or type(payload.get("right_rank")) is not int
        or not 1 <= payload["left_rank"] <= 256
        or not 1 <= payload["right_rank"] <= 256
    ):
        raise JobRejected("INVALID_NUMERICAL_FIXTURE_INPUT", 422)

def validate_research_case_payload(payload: dict[str, object]) -> None:
    scope_keys = {"evaluation_role", "evolution_id"}
    if scope_keys & payload.keys():
        role, campaign = payload.get("evaluation_role"), payload.get("evolution_id")
        if (not scope_keys <= payload.keys() or role not in {"search", "holdout"}
                or (campaign is not None and (
                    not isinstance(campaign, str) or not re.fullmatch(r"evo_[0-9a-f]{32}", campaign)
                )) or (role == "holdout" and campaign is None)):
            raise JobRejected("INVALID_RESEARCH_CASE_SCOPE", 422)
    if (
        set(payload) - scope_keys != {
            "candidate_id", "candidate_hash", "binding_id", "binding_hash", "protocol_hash",
            "binding_created_at",
        }
        or not isinstance(payload.get("candidate_id"), str)
        or not re.fullmatch(r"cand_[0-9a-f]{32}", payload["candidate_id"])
        or not isinstance(payload.get("candidate_hash"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["candidate_hash"])
        or not isinstance(payload.get("binding_id"), str)
        or not re.fullmatch(r"bind_[0-9a-f]{32}", payload["binding_id"])
        or not isinstance(payload.get("binding_hash"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["binding_hash"])
        or not isinstance(payload.get("protocol_hash"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["protocol_hash"])
        or not isinstance(payload.get("binding_created_at"), str)
        or len(payload["binding_created_at"]) > 100
    ):
        raise JobRejected("INVALID_RESEARCH_CASE_INPUT", 422)
    try:
        created_at = datetime.fromisoformat(payload["binding_created_at"].replace("Z", "+00:00"))
        if created_at.utcoffset() is None:
            raise ValueError("Timezone is required.")
    except ValueError as exc:
        raise JobRejected("INVALID_RESEARCH_CASE_INPUT", 422) from exc

def research_case_job_payload(
    binding: ImplementationBindingReceipt, evaluation_role: str = "legacy_full",
    evolution_id: str | None = None,
) -> dict[str, object]:
    payload = {
        "candidate_id": binding.candidate_id,
        "candidate_hash": binding.candidate_hash,
        "binding_id": binding.binding_id,
        "binding_hash": binding.binding_hash,
        "protocol_hash": binding.protocol_hash,
        "binding_created_at": binding.created_at.isoformat().replace("+00:00", "Z"),
    }
    if evaluation_role != "legacy_full":
        payload.update(evaluation_role=evaluation_role, evolution_id=evolution_id)
    return payload

def verify_envelope(
    raw: str, mac: str, key: bytes, actor: WorkerPrincipal,
    payload: dict[str, object], image: str, *, now: int | None = None,
) -> JobEnvelope:
    if len(raw.encode()) > 8192 or not isinstance(mac, str) or not mac.isascii():
        raise JobRejected("INVALID_JOB_ENVELOPE", 422)
    try:
        envelope = JobEnvelope.model_validate_json(raw)
    except ValueError as exc:
        raise JobRejected("INVALID_JOB_ENVELOPE", 422) from exc
    if not hmac.compare_digest(signature(envelope, key), mac):
        raise JobRejected("INVALID_JOB_SIGNATURE", 403)
    if envelope.schema_version != "research-job.v2" or envelope.execution_profile is None:
        raise JobRejected("LEGACY_JOB_PROFILE_REQUIRED", 422)
    permission = (
        "checks:run"
        if envelope.operation == "numerical_fixture:run"
        else "experiments:run"
        if envelope.operation == "research_case:run"
        else envelope.operation
    )
    actor.require(permission, envelope.workspace_id)
    if envelope.actor_id != actor.identity:
        raise JobRejected("JOB_ACTOR_MISMATCH", 403)
    now = int(time.time()) if now is None else now
    if not envelope.issued_at <= now < envelope.expires_at <= envelope.issued_at + 120:
        raise JobRejected("JOB_EXPIRED")
    reservation_matches = (
        envelope.reserved_ms == payload.get("timeout_ms")
        if envelope.operation == "checks:run"
        else 10 <= envelope.reserved_ms <= 30_000
    )
    if (envelope.payload_hash != digest(payload) or envelope.image_id != image
            or not reservation_matches):
        raise JobRejected("JOB_INPUT_MISMATCH", 422)
    try:
        validate_live_profile(
            envelope.execution_profile, image, OPERATION_WORKER_KIND[envelope.operation],
        )
    except ValueError as exc:
        if str(exc) == "EXECUTION_PROFILE_DRIFT":
            raise JobRejected("EXECUTION_PROFILE_DRIFT", 409) from exc
        raise JobRejected("INVALID_JOB_ENVELOPE", 422) from exc
    expected_invocation_ms = (
        PER_TRIAL_TIMEOUT_MS
        if envelope.operation == "research_case:run"
        else min(envelope.reserved_ms, envelope.execution_profile.timeout_cap_ms)
    )
    if envelope.execution_profile.invocation_limit_ms != expected_invocation_ms:
        raise JobRejected("JOB_INPUT_MISMATCH", 422)
    if envelope.operation == "checks:run":
        validate_symbolic_check_payload(payload)
    elif envelope.operation == "numerical_fixture:run":
        validate_numerical_fixture_payload(payload)
        if (
            envelope.target_uuid != payload["candidate_id"]
            or envelope.source_hash != digest([payload["candidate_id"], payload["candidate_hash"]])
        ):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
    elif envelope.operation == "research_case:run":
        try:
            validate_protocol_profile(envelope.execution_profile, image)
        except ValueError as exc:
            raise JobRejected("JOB_INPUT_MISMATCH", 422) from exc
        validate_research_case_payload(payload)
        if (
            envelope.target_uuid != payload["candidate_id"]
            or envelope.source_hash
            != digest([
                payload["candidate_id"], payload["candidate_hash"], payload["binding_hash"]
            ])
        ):
            raise JobRejected("JOB_SOURCE_MISMATCH", 422)
    return envelope

@dataclass(frozen=True)
class JobTicket:
    envelope: JobEnvelope
    mac: str
    result: str | None = None
