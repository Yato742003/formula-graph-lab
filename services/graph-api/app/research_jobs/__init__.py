"""H6: authenticated durable admission on the existing evidence database."""
from __future__ import annotations

import hashlib
import hmac

from app.research_jobs.admission import QueueAdmissionMixin
from app.research_jobs.envelopes import (
    OPERATION_WORKER_KIND,
    DeadLetterDecision,
    DeadLetterPriorState,
    DeadLetterReconcileRequest,
    DeadLetterReconcileResponse,
    DeadLetterReconcileStatus,
    JobEnvelope,
    JobRejected,
    JobTicket,
    _envelope_meta,
    configured_queue_key,
    digest,
    research_case_job_payload,
    signature,
    validate_numerical_fixture_payload,
    validate_research_case_payload,
    validate_symbolic_check_payload,
    verify_envelope,
)
from app.research_jobs.execution import QueueExecutionMixin
from app.research_jobs.recovery import QueueRecoveryMixin


class ResearchQueue(QueueAdmissionMixin, QueueExecutionMixin, QueueRecoveryMixin):
    # ponytail: one Neo4j admission lock, ceiling: 4 simultaneous jobs,
    # upgrade: partitioned broker when measured admission throughput requires it.
    MAX_WORKSPACE_RUNNING = 2
    MAX_GLOBAL_RUNNING = 4
    MAX_HOURLY_RESERVED_MS = 120_000

    def __init__(self, store, key: bytes):
        self.store = store
        self.key = key

    def _result_mac(self, job_id: str, result: str) -> str:
        return hmac.new(self.key, (job_id + "\n" + result).encode(), hashlib.sha256).hexdigest()


__all__ = [
    "OPERATION_WORKER_KIND",
    "DeadLetterDecision",
    "DeadLetterPriorState",
    "DeadLetterReconcileRequest",
    "DeadLetterReconcileResponse",
    "DeadLetterReconcileStatus",
    "JobEnvelope",
    "JobRejected",
    "JobTicket",
    "ResearchQueue",
    "_envelope_meta",
    "configured_queue_key",
    "digest",
    "research_case_job_payload",
    "signature",
    "validate_numerical_fixture_payload",
    "validate_research_case_payload",
    "validate_symbolic_check_payload",
    "verify_envelope",
]
