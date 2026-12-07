from __future__ import annotations

import logging
import os
from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Request,
    Response,
)
from fastapi.responses import JSONResponse
from neo4j.exceptions import Neo4jError, ServiceUnavailable

import app.main as _main_mod
from app.auth import (
    ServiceActor,
)
from app.fetcher import MAX_HTML_BYTES
from app.observability import (
    emit_event,
    workspace_telemetry,
)
from app.research_jobs import (
    DeadLetterReconcileRequest,
    JobRejected,
)
from app.security import (
    ALLOWED_PAPER_HOSTS,
    MAX_PAPER_IMPORT_BYTES,
    MAX_REQUEST_BODY_BYTES,
    worker_execution_limits,
)

router = APIRouter()


def _resolve_ops_queue(request: Request) -> _main_mod.ResearchQueue | None:
    queue = getattr(request.app.state, "research_queue", None)
    if queue is not None:
        return queue
    try:
        store = getattr(request.app.state, "evidence_store", None)
        key = _main_mod.configured_queue_key()
        if store is not None:
            return _main_mod.ResearchQueue(store, key)
    except Exception:
        return None
    return None


@router.get("/v1/research/ops/dashboard")
async def ops_dashboard(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    request: Request,
    response: Response,
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    queue = _resolve_ops_queue(request)
    _, workspace_id = auth_ctx
    job_metrics = None
    dead_letters: list[dict[str, object]] = []
    if queue is not None:
        # Missing telemetry stays unavailable, never a healthy zero.
        with suppress(JobRejected, Neo4jError, ServiceUnavailable, OSError):
            job_metrics = await queue.job_health_metrics(workspace_id)
        list_dlq = getattr(queue, "list_dead_letter_jobs", None)
        if callable(list_dlq):
            with suppress(JobRejected, Neo4jError, ServiceUnavailable, OSError):
                dead_letters = await list_dlq(workspace_id)

    limits = worker_execution_limits()
    image = os.getenv("FGL_SANDBOX_IMAGE", "")
    queue_degraded = bool(
        job_metrics is None
        or job_metrics.get("stuck", 0) > 0
        or job_metrics.get("dead_letter_pending", 0) > 0
    )
    status = "degraded" if queue_degraded else "ok"
    quotas_info = {
        "status": "ok",
        "request_body_cap_bytes": MAX_REQUEST_BODY_BYTES,
        "max_request_bytes": MAX_REQUEST_BODY_BYTES,
        "workspace_rate_limit_rpm": 120,
        "rate_limit_per_minute": 120,
    }

    return {
        "status": status,
        "workspace_id": workspace_id,
        "checked_at": datetime.now(UTC).isoformat(),
        "dead_letters": dead_letters,
        "http_telemetry": workspace_telemetry.snapshot(workspace_id),
        "subsystems": {
            "import": {
                "status": "configured",
                "max_body_bytes": MAX_PAPER_IMPORT_BYTES,
                "max_html_bytes": MAX_HTML_BYTES,
                "allowed_hosts": list(ALLOWED_PAPER_HOSTS),
            },
            "checker": {
                "status": "configured",
                "max_ram_bytes": limits.ram_bytes,
                "ram_limit_mb": limits.ram_bytes // (1024 * 1024),
                "max_timeout_ms": limits.timeout_ms,
                "timeout_ms": limits.timeout_ms,
                "cpu_cores": limits.cpu_cores,
                "sandbox_available": bool(image),
            },
            "worker": {
                "status": "unavailable"
                if job_metrics is None
                else ("degraded" if queue_degraded else "configured"),
                "sandbox_image": image or "none",
                "sandbox_available": bool(image),
                "metrics": job_metrics,
                "active_queued": job_metrics.get("active_queued") if job_metrics else None,
                "active_running": job_metrics.get("active_running") if job_metrics else None,
                "finished_jobs": job_metrics.get("finished") if job_metrics else None,
                "failed_jobs": job_metrics.get("failed") if job_metrics else None,
                "stuck_jobs": job_metrics.get("stuck") if job_metrics else None,
            },
            "quotas": quotas_info,
        },
        "quotas": quotas_info,
    }


@router.post("/v1/research/ops/jobs/recover")
async def ops_recover_jobs(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    request: Request,
    response: Response,
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    queue = _resolve_ops_queue(request)
    if queue is None:
        raise HTTPException(503, "Research queue unavailable.")

    try:
        return await queue.recover_stuck_jobs(auth_ctx[1])
    except JobRejected as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        emit_event(
            "db_unavailable_alert",
            level=logging.ERROR,
            code="NEO4J_UNAVAILABLE",
            operation="ops_recover_jobs",
            workspace_id=auth_ctx[1],
            error_type=type(exc).__name__,
        )
        raise HTTPException(503, "Research queue unavailable.") from exc


@router.post("/v1/research/ops/jobs/{job_id}/reconcile")
async def ops_reconcile_job(
    job_id: Annotated[str, Path(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]{1,120}$")],
    body: DeadLetterReconcileRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    request: Request,
    x_idempotency_key: Annotated[str | None, Header()] = None,
):
    actor, workspace_id = auth_ctx
    queue = _resolve_ops_queue(request)
    if queue is None:
        raise HTTPException(503, "Research queue unavailable.")

    try:
        receipt = await queue.reconcile_dead_letter_job(
            workspace_id=workspace_id,
            job_id=job_id,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            decision=body.decision,
            notes=body.notes,
            idempotency_key=x_idempotency_key or "",
        )
    except JobRejected as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        emit_event(
            "db_unavailable_alert",
            level=logging.ERROR,
            code="NEO4J_UNAVAILABLE",
            operation="ops_reconcile_job",
            workspace_id=workspace_id,
            job_id=job_id,
            error_type=type(exc).__name__,
        )
        raise HTTPException(503, "Research queue unavailable.") from exc

    return JSONResponse(
        content=receipt.model_dump(mode="json"),
        status_code=200,
        headers={"Cache-Control": "no-store"},
    )
