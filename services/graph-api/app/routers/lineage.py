from __future__ import annotations

from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
)
from fastapi.responses import JSONResponse
from neo4j.exceptions import Neo4jError, ServiceUnavailable

import app.main as _main_mod
from app.auth import (
    ServiceActor,
)
from app.compatibility import (
    CompatibilityReviewCreateRequest,
    PortMappingCreateRequest,
)
from app.lineage import (
    LineageAssertionCreateRequest,
    LineageAssertionRecord,
    LineageCoverageResponse,
    LineageCycleError,
    LineageRelationType,
    LineageReviewCreateRequest,
    MetadataPaperCreateRequest,
    PaperCoverageRecord,
)
from app.problem_spec import (
    FrozenInput,
)
from app.research_store import (
    IdempotencyConflictError,
    Neo4jResearchStore,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)

router = APIRouter()


@router.post(
    "/v1/research/lineage",
    response_model=LineageAssertionRecord,
    status_code=201,
)
async def create_lineage_assertion(
    body: LineageAssertionCreateRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    actor, workspace_id = auth_ctx
    key = (x_idempotency_key or "").strip()
    if not key or len(key) > 200 or not key.isascii():
        raise HTTPException(status_code=400, detail="A bounded ASCII idempotency key is required.")
    try:
        record = await r_store.create_lineage_assertion(
            workspace_id=workspace_id,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            request=body,
            idempotency_key=key,
        )
    except LineageCycleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content=record.model_dump(mode="json"),
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/lineage")
async def list_lineage_assertions(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    relation_type: LineageRelationType | None = None,
    limit: int = 50,
    offset: int = 0,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    try:
        items, total = await r_store.list_lineage_assertions(
            workspace_id=workspace_id,
            relation_type=relation_type,
            limit=limit,
            offset=offset,
        )
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content={
            "items": [item.model_dump(mode="json") for item in items],
            "total": total,
            "limit": limit,
            "offset": offset,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/lineage/sources")
async def list_research_sources(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    kind: Literal["equation", "paper", "section"] = "equation",
    source_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    paper_id: Annotated[str | None, Query(min_length=1, max_length=200, pattern=r".*\S.*")] = None,
    paper_version: Annotated[int | None, Query(ge=1, le=999999)] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    _, workspace_id = auth_ctx
    try:
        result = await r_store.list_research_sources(
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
            kind=kind,
            source_id=source_id,
            paper_id=paper_id,
            paper_version=paper_version,
        )
    except ResearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Research sources are unavailable.") from exc
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


@router.post("/v1/research/lineage/coverage", response_model=PaperCoverageRecord)
async def register_metadata_paper(
    body: MetadataPaperCreateRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,
):
    actor, workspace_id = auth_ctx
    key = (x_idempotency_key or "").strip()
    if not key or len(key) > 200 or not key.isascii():
        raise HTTPException(status_code=400, detail="A bounded ASCII idempotency key is required.")
    try:
        return await r_store.register_metadata_paper(
            workspace_id=workspace_id,
            actor_id=actor.actor_id,
            idempotency_key=key,
            request=body,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ResearchStoreError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Metadata storage is unavailable.") from exc


@router.get("/v1/research/lineage/coverage", response_model=LineageCoverageResponse)
async def get_lineage_coverage(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    try:
        coverage = await r_store.get_lineage_coverage(workspace_id=workspace_id)
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content=coverage.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/lineage/traverse")
async def traverse_lineage(
    endpoint_kind: Literal["paper", "equation"],
    endpoint_id: Annotated[str, Query(min_length=1, max_length=200)],
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    direction: Literal["descendants", "ancestors"] = "descendants",
    relation_type: LineageRelationType | None = None,
    max_depth: Annotated[int, Query(ge=0, le=8)] = 8,
    max_nodes: Annotated[int, Query(ge=1, le=500)] = 500,
    endpoint_version: Annotated[int | None, Query(ge=1)] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    try:
        res = await r_store.traverse_lineage(
            workspace_id=workspace_id,
            endpoint_kind=endpoint_kind,
            endpoint_id=endpoint_id,
            endpoint_version=endpoint_version,
            direction=direction,
            relation_type=relation_type,
            max_depth=max_depth,
            max_nodes=max_nodes,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ResearchValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(content=res, headers={"Cache-Control": "no-store"})


@router.get("/v1/research/lineage/{assertion_id}")
async def get_lineage_assertion(
    assertion_id: str,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    try:
        record = await r_store.get_lineage_assertion(
            workspace_id=workspace_id,
            assertion_id=assertion_id,
        )
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Lineage assertion not found.")

    return JSONResponse(
        content=record.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/v1/research/lineage/{assertion_id}/reviews")
async def review_lineage_assertion(
    assertion_id: str,
    body: LineageReviewCreateRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    actor, workspace_id = auth_ctx
    idempotency_key = (x_idempotency_key or "").strip()
    if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
        raise HTTPException(status_code=400, detail="An ASCII idempotency key is required.")
    try:
        record = await r_store.review_lineage_assertion(
            workspace_id=workspace_id,
            assertion_id=assertion_id,
            reviewer_id=actor.actor_id,
            reviewer_role=actor.role,
            decision=body.decision,
            notes=body.notes,
            idempotency_key=idempotency_key,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content=record.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


class CompatibilityMappingCreatePayload(FrozenInput):
    mapping: PortMappingCreateRequest


@router.post("/v1/research/compatibility", status_code=201)
async def create_compatibility_mapping(
    body: CompatibilityMappingCreatePayload,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    actor, workspace_id = auth_ctx
    key = (x_idempotency_key or "").strip()
    if not key or len(key) > 200 or not key.isascii():
        raise HTTPException(status_code=400, detail="A bounded ASCII idempotency key is required.")
    try:
        mapping, assessment = await r_store.create_compatibility_mapping(
            workspace_id=workspace_id,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            request=body.mapping,
            idempotency_key=key,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content={
            "mapping": mapping.model_dump(mode="json"),
            "assessment": assessment.model_dump(mode="json"),
        },
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/compatibility")
async def list_compatibility_mappings(
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    limit: int = 50,
    offset: int = 0,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    try:
        items, total = await r_store.list_compatibility_mappings(
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
        )
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc

    return JSONResponse(
        content={"items": items, "total": total, "limit": limit, "offset": offset},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/research/compatibility/{mapping_id}")
async def get_compatibility_mapping(
    mapping_id: str,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    _, workspace_id = auth_ctx
    try:
        res = await r_store.get_compatibility_mapping(
            workspace_id=workspace_id,
            mapping_id=mapping_id,
        )
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc

    if res is None:
        raise HTTPException(status_code=404, detail="Compatibility mapping not found.")

    mapping, assessment = res
    return JSONResponse(
        content={
            "mapping": mapping.model_dump(mode="json"),
            "assessment": assessment.model_dump(mode="json"),
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/v1/research/compatibility/{mapping_id}/reviews")
async def review_compatibility_mapping(
    mapping_id: str,
    body: CompatibilityReviewCreateRequest,
    auth_ctx: Annotated[
        tuple[ServiceActor, str], Depends(_main_mod.require_research_service_actor)
    ],
    x_idempotency_key: Annotated[str | None, Header()] = None,
    r_store: Annotated[Neo4jResearchStore, Depends(_main_mod.get_research_store)] = None,  # type: ignore[assignment]
):
    actor, workspace_id = auth_ctx
    idempotency_key = (x_idempotency_key or "").strip()
    if not idempotency_key or len(idempotency_key) > 200 or not idempotency_key.isascii():
        raise HTTPException(status_code=400, detail="An ASCII idempotency key is required.")
    try:
        review = await r_store.review_compatibility_mapping(
            workspace_id=workspace_id,
            mapping_id=mapping_id,
            reviewer_id=actor.actor_id,
            reviewer_role=actor.role,
            decision=body.decision,
            notes=body.notes,
            idempotency_key=idempotency_key,
        )
    except ResearchReferenceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ResearchStoreError as exc:
        raise HTTPException(status_code=503, detail="Research storage is unavailable.") from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Database operation failed.") from exc

    return JSONResponse(
        content=review.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )
