from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from app.auth import (
    require_human_service_actor,
    require_research_service_actor,
)
from app.evidence_store import Neo4jEvidenceStore
from app.evolution import (
    build_evolution_report,
)
from app.evolution_runner import confirm_finalists, run_generation
from app.execution_profile import capture_execution_profile
from app.extractor import PaperExtractionError, extract_paper
from app.fetcher import PaperFetchError, fetch_paper_html
from app.graph_store import GraphitiResearchStore
from app.models import (
    ExtractedPaper,
    HealthResponse,
)
from app.numerical_verification import (
    build_numerical_suite_input,
    make_numerical_fixture_receipt,
    run_candidate_numerical_fixture,
)
from app.observability import (
    RequestTelemetryMiddleware,
    configure_telemetry,
    emit_event,
)
from app.openai_proposal_provider import (
    OpenAIProposalConfig,
    request_proposal_draft,
)
from app.research_case import (
    make_implementation_binding,
    run_registered_research_case,
)
from app.research_jobs import (
    ResearchQueue,
    configured_queue_key,
)
from app.research_report import build_compiler_replay_report
from app.research_store import (
    Neo4jResearchStore,
)
from app.sandbox import configured_image, run_sandbox
from app.search import (
    EvidenceSearchService,
    SearchCursorCodec,
)
from app.security import (
    PayloadTooLargeError,
    RequestBodyLimitMiddleware,
    UnsafePaperUrl,
    install_log_sanitizer,
    normalize_arxiv_html_url,
)
from app.verification import (
    run_symbolic_check,
    symbolic_request_hash,
)
from app.worker_auth import (
    configured_worker_principal,
    require_candidate_checks_enabled,
    require_numerical_fixture_enabled,
    require_proposal_generation_enabled,
    require_proposals_enabled,
    require_research_case_enabled,
    require_research_checks_enabled,
    require_research_compiler_enabled,
    require_worker,
)

__all__ = [
    "GraphitiResearchStore",
    "Neo4jEvidenceStore",
    "Neo4jResearchStore",
    "OpenAIProposalConfig",
    "ResearchQueue",
    "app",
    "build_compiler_replay_report",
    "build_evolution_report",
    "build_numerical_suite_input",
    "capture_execution_profile",
    "configured_image",
    "configured_queue_key",
    "configured_worker_principal",
    "confirm_finalists",
    "execute_research_case",
    "extract_paper",
    "extract_request",
    "fetch_paper_html",
    "get_research_store",
    "lifespan",
    "make_implementation_binding",
    "make_numerical_fixture_receipt",
    "normalize_arxiv_html_url",
    "request_proposal_draft",
    "require_candidate_checks_enabled",
    "require_evidence_store",
    "require_human_service_actor",
    "require_numerical_fixture_enabled",
    "require_proposal_generation_enabled",
    "require_proposals_enabled",
    "require_research_case_enabled",
    "require_research_checks_enabled",
    "require_research_compiler_enabled",
    "require_research_service_actor",
    "require_search_service",
    "require_worker",
    "run_candidate_numerical_fixture",
    "run_generation",
    "run_registered_research_case",
    "run_sandbox",
    "run_symbolic_check",
    "symbolic_request_hash",
]


@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_telemetry()
    install_log_sanitizer()
    required = ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD")
    values = {key: os.getenv(key) for key in required}
    store = None
    semantic_store = None
    search_service = None
    uri = (values.get("NEO4J_URI") or "").strip().lower()
    if all(values.values()) and uri not in ("", "none", "offline", "disabled", "false"):
        try:
            store = Neo4jEvidenceStore.connect(
                values["NEO4J_URI"] or "",
                values["NEO4J_USER"] or "",
                values["NEO4J_PASSWORD"] or "",
            )
            await store.initialize()
            # Proposal credentials must not silently activate Graphiti's separate
            # LLM/embedding spend. Production stays closed until that path has
            # its own durable reservations, metering and reconciliation gate.
            if (os.getenv("FGL_ENABLE_SEMANTIC_ENRICHMENT", "false") == "true"
                    and os.getenv("APP_ENV", "production") == "development"
                    and os.getenv("OPENAI_API_KEY", "").strip()):
                semantic_store = GraphitiResearchStore.connect(
                    values["NEO4J_URI"] or "",
                    values["NEO4J_USER"] or "",
                    values["NEO4J_PASSWORD"] or "",
                )
                await semantic_store.initialize()
            elif os.getenv("FGL_ENABLE_SEMANTIC_ENRICHMENT", "false") == "true":
                emit_event("semantic_enrichment_denied", reason="production_budget_gate_open")
            cursor_secret = os.getenv("SEARCH_CURSOR_SECRET") or os.getenv("SERVICE_TOKEN")
            if cursor_secret:
                try:
                    cursor_codec = SearchCursorCodec(cursor_secret)
                except ValueError:
                    cursor_codec = None
                if cursor_codec is not None:
                    search_service = EvidenceSearchService(
                        store,
                        cursor_codec,
                        semantic_store,
                    )
        except (ServiceUnavailable, Neo4jError, OSError):
            store = None
            semantic_store = None
            search_service = None
    research_store = None
    if store is not None:
        research_store = Neo4jResearchStore(store.driver, database=store.database)
        try:
            await research_store.initialize()
        except (ServiceUnavailable, Neo4jError, OSError):
            research_store = None
    application.state.evidence_store = store
    application.state.semantic_store = semantic_store
    application.state.search_service = search_service
    application.state.research_store = research_store
    try:
        yield
    finally:
        if semantic_store is not None:
            await semantic_store.close()
        if store is not None:
            await store.close()


app = FastAPI(
    title="FormulaGraph API",
    version="0.1.0",
    docs_url="/docs" if os.getenv("APP_ENV", "development") != "production" else None,
    lifespan=lifespan,
)
app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(RequestTelemetryMiddleware)


@app.exception_handler(PayloadTooLargeError)
async def payload_too_large_handler(request: Request, exc: PayloadTooLargeError) -> JSONResponse:
    return JSONResponse(status_code=413, content={"detail": str(exc)})


def get_research_store(request: Request) -> Neo4jResearchStore:
    r_store = getattr(request.app.state, "research_store", None)
    if r_store is None:
        raise HTTPException(
            status_code=503,
            detail="Research storage is not configured.",
        )
    return r_store


def require_evidence_store(request: Request) -> Neo4jEvidenceStore:
    store = getattr(request.app.state, "evidence_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="Exact evidence storage is not configured.",
        )
    return store


def require_search_service(request: Request) -> EvidenceSearchService:
    service = getattr(request.app.state, "search_service", None)
    if service is None:
        raise HTTPException(
            status_code=503,
            detail="Evidence search is not configured.",
        )
    return service


async def extract_request(url: str) -> ExtractedPaper:
    try:
        canonical_url = normalize_arxiv_html_url(url)
        html_text, final_url = await fetch_paper_html(canonical_url)
    except UnsafePaperUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PaperFetchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        return extract_paper(html_text, final_url)
    except PaperExtractionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    uri = (os.getenv("NEO4J_URI") or "").strip().lower()
    graph_configured = bool(
        uri
        and uri not in ("", "none", "offline", "disabled", "false")
        and os.getenv("NEO4J_USER")
        and os.getenv("NEO4J_PASSWORD")
    )
    return HealthResponse(
        status="ok",
        graph_backend="configured" if graph_configured else "not_configured",
        checked_at=datetime.now(UTC),
    )



from app.routers import checks, evidence, evolution, lineage, ops, research  # noqa: E402

app.include_router(evidence.router)
app.include_router(checks.router)
app.include_router(ops.router)
app.include_router(research.router)
app.include_router(evolution.router)
app.include_router(lineage.router)

execute_research_case = research.execute_research_case
