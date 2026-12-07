from __future__ import annotations

import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
)
from fastapi.responses import JSONResponse
from neo4j.exceptions import Neo4jError, ServiceUnavailable

import app.main as _main_mod
from app.auth import (
    ServiceActor,
)
from app.candidate_verification import CandidateCheckRequest
from app.evolution import (
    EvolutionCampaignResponse,
    EvolutionFinalistsRequest,
    EvolutionGenerationRequest,
    EvolutionStartRequest,
)
from app.observability import (
    emit_event,
)
from app.research_jobs import (
    JobRejected,
)
from app.research_store import (
    IdempotencyConflictError,
    Neo4jResearchStore,
    ResearchAuthorizationError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)
from app.routers.research import execute_research_case

router = APIRouter()


@router.post(
    "/v1/research/evolution",
    response_model=EvolutionCampaignResponse,
    status_code=201,
)
async def create_evolution_campaign(
    body: EvolutionStartRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    actor, workspace_id = auth_ctx
    key = (x_idempotency_key or "").strip()
    try:
        campaign, replayed = await r_store.start_evolution_campaign(
            workspace_id=workspace_id,
            spec_id=body.spec_id,
            actor_id=actor.actor_id,
            idempotency_key=key,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ResearchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution storage is unavailable.") from exc
    response = EvolutionCampaignResponse(campaign=campaign, replayed=replayed)
    return JSONResponse(
        content=response.model_dump(mode="json"),
        status_code=200 if replayed else 201,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/evolution")
async def list_evolution_campaigns(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    limit: int = 20,
    offset: int = 0,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    _, workspace_id = auth_ctx
    limit, offset = min(max(limit, 1), 50), max(offset, 0)
    try:
        items, total = await r_store.list_evolution_campaigns(
            workspace_id=workspace_id, limit=limit, offset=offset
        )
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution history is unavailable.") from exc
    return JSONResponse(
        content={
            "items": [item.model_dump(mode="json") for item in items],
            "total": total,
            "limit": limit,
            "offset": offset,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/evolution/{evolution_id}")
async def get_evolution_campaign(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    _, workspace_id = auth_ctx
    try:
        campaign = await r_store.get_evolution_campaign(
            workspace_id=workspace_id, evolution_id=evolution_id
        )
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution history is unavailable.") from exc
    if campaign is None:
        raise HTTPException(status_code=404, detail="Evolution campaign was not found.")
    return JSONResponse(
        content=campaign.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.get("/v1/research/evolution/{evolution_id}/report")
async def get_evolution_report(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    _, workspace_id = auth_ctx
    try:
        campaign = await r_store.get_evolution_campaign(
            workspace_id=workspace_id, evolution_id=evolution_id
        )
        if campaign is None:
            raise ResearchReferenceNotFoundError("Evolution campaign was not found.")
        report = _main_mod.build_evolution_report(campaign)
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ResearchStoreError, ValueError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution report is unavailable.") from exc
    return JSONResponse(
        content=report.model_dump(mode="json"),
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/v1/research/evolution/{evolution_id}/bundle")
async def export_evolution_replay_bundle(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    _, workspace_id = auth_ctx
    try:
        bundle = await r_store.export_evolution_bundle(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ResearchValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution bundle is unavailable.") from exc
    return JSONResponse(
        content=bundle.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/v1/research/evolution/{evolution_id}/finalists",
    response_model=EvolutionCampaignResponse,
)
async def freeze_research_evolution_finalists(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    body: EvolutionFinalistsRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    actor, workspace_id = auth_ctx
    try:
        campaign, replayed = await r_store.freeze_evolution_finalists(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            finalist_ids=body.finalist_ids,
            actor_id=actor.actor_id,
            idempotency_key=(x_idempotency_key or "").strip(),
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ResearchValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution storage is unavailable.") from exc
    response = EvolutionCampaignResponse(campaign=campaign, replayed=replayed)
    return JSONResponse(
        content=response.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.post(
    "/v1/research/evolution/{evolution_id}/stop",
    response_model=EvolutionCampaignResponse,
)
async def stop_research_evolution_campaign(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    actor, workspace_id = auth_ctx
    try:
        campaign, replayed = await r_store.stop_evolution_campaign(
            workspace_id=workspace_id,
            evolution_id=evolution_id,
            actor_id=actor.actor_id,
            idempotency_key=(x_idempotency_key or "").strip(),
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ResearchValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evolution storage is unavailable.") from exc
    response = EvolutionCampaignResponse(campaign=campaign, replayed=replayed)
    return JSONResponse(
        content=response.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.post(
    "/v1/research/evolution/{evolution_id}/generation",
    dependencies=[
        Depends(_main_mod.require_research_case_enabled),
        Depends(_main_mod.require_research_compiler_enabled),
    ],
)
async def run_evolution_generation(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    body: EvolutionGenerationRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    return await evolution_execution_response(
        _main_mod.run_generation,
        r_store,
        auth_ctx,
        evolution_id,
        x_idempotency_key,
        body,
    )


@router.post(
    "/v1/research/evolution/{evolution_id}/confirm",
    dependencies=[Depends(_main_mod.require_research_case_enabled)],
)
async def confirm_evolution_campaign(
    evolution_id: Annotated[str, Path(pattern=r"^evo_[a-f0-9]{32}$")],
    body: CandidateCheckRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    return await evolution_execution_response(
        _main_mod.confirm_finalists,
        r_store,
        auth_ctx,
        evolution_id,
        x_idempotency_key,
    )


async def evolution_execution_response(function, store, auth_ctx, evolution_id, key, body=None):
    actor, workspace = auth_ctx
    args = (store, workspace, evolution_id, actor.actor_id, key or "")
    try:
        campaign, replayed = await function(
            *args,
            *((body,) if body is not None else ()),
            execute_research_case,
        )
    except JobRejected as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ResearchValidationError, IdempotencyConflictError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        emit_event(
            "db_unavailable_alert",
            level=logging.ERROR,
            code="NEO4J_UNAVAILABLE",
            operation="evolution_execution",
            workspace_id=workspace,
            evolution_id=evolution_id,
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=503, detail="Evolution execution is unavailable.") from exc
    return JSONResponse(
        content=EvolutionCampaignResponse(
            campaign=campaign,
            replayed=replayed,
        ).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )
