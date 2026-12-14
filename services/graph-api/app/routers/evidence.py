from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
)
from neo4j.exceptions import Neo4jError, ServiceUnavailable

import app.main as _main_mod
from app.auth import (
    ServiceActor,
    require_service_token,
)
from app.context_disambiguator import disambiguate_equation_context
from app.enrichment import EnrichmentNeedsReconciliation
from app.evidence import build_evidence_graph
from app.evidence_store import EvidenceSnapshotDataError, Neo4jEvidenceStore
from app.formula_ast import FormulaParseError, parse_formula
from app.models import (
    BatchContractReviewCreateRequest,
    ContractReviewCreateRequest,
    ContractReviewResponse,
    EvidenceGraphSnapshotRequest,
    EvidenceGraphSnapshotResponse,
    EvidenceImportReceipt,
    EvidenceImportRequest,
    EvidenceImportResponse,
    EvidenceSearchRequest,
    EvidenceSearchResponse,
    ExtractedPaper,
    PaperImportRequest,
    ReviewedFormulaContract,
    TexEvidenceImportRequest,
)
from app.observability import (
    emit_event,
)
from app.search import (
    EvidenceSearchService,
    InvalidSearchCursor,
    SearchDataError,
)
from app.slt_opt import annotate_w3c_intent
from app.symbol_contracts import (
    ContractReview,
    ReviewedContractValue,
    infer_contracts,
)

router = APIRouter()


@router.post("/v1/extractions/preview", response_model=ExtractedPaper)
async def preview_extraction(
    request: PaperImportRequest,
    _: None = Depends(require_service_token),
) -> ExtractedPaper:
    return await _main_mod.extract_request(request.url)


@router.post("/v1/evidence/import-tex", response_model=EvidenceImportResponse)
async def import_tex(
    body: TexEvidenceImportRequest,
    http_request: Request,
    _: None = Depends(require_service_token),
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
) -> EvidenceImportResponse:
    from app.tex_extractor import extract_tex

    if len(body.tex_source.encode("utf-8")) > 512 * 1024:
        raise HTTPException(status_code=413, detail="LaTeX source exceeds 512 KiB.")
    try:
        paper = extract_tex(body.tex_source, body.title, body.filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await persist_import(paper, body.workspace_id, store, http_request, time.perf_counter())


@router.post("/v1/evidence/import", response_model=EvidenceImportResponse)
@router.post("/v1/imports", response_model=EvidenceImportResponse)
async def import_evidence(
    body: EvidenceImportRequest,
    http_request: Request,
    _: None = Depends(require_service_token),
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
) -> EvidenceImportResponse:
    started = time.perf_counter()
    paper = await _main_mod.extract_request(body.url)
    return await persist_import(paper, body.workspace_id, store, http_request, started)


async def persist_import(paper, workspace_id, store, http_request, started):
    emit_event(
        "paper_extracted",
        paper_id=paper.paper_id,
        source_hash=paper.source_sha256,
        equation_count=len(paper.equations),
        section_count=len(paper.sections),
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
    )
    try:
        graph = build_evidence_graph(paper, workspace_id=workspace_id)
        receipt = await store.ingest(graph)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        emit_event(
            "db_unavailable_alert",
            level=logging.ERROR,
            code="NEO4J_UNAVAILABLE",
            operation="import_evidence",
            workspace_id=workspace_id,
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=503, detail="Exact evidence storage failed.") from exc
    emit_event(
        "exact_graph_written",
        import_uuid=receipt.import_uuid,
        node_count=receipt.node_count,
        edge_count=receipt.edge_count,
        replayed=receipt.replayed,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
    )
    semantic_store = getattr(http_request.app.state, "semantic_store", None)
    if semantic_store is not None:
        try:
            await semantic_store.ingest_paper_version(
                workspace_id=workspace_id,
                paper=paper,
                receipts=store,
            )
            emit_event("semantic_enrichment_completed", import_uuid=receipt.import_uuid)
        except EnrichmentNeedsReconciliation as exc:
            emit_event("semantic_enrichment_uncertain", import_uuid=receipt.import_uuid)
            raise HTTPException(
                status_code=409,
                detail="Semantic enrichment requires operator reconciliation.",
            ) from exc
        except Exception as exc:
            emit_event(
                "semantic_enrichment_failed",
                import_uuid=receipt.import_uuid,
                error_type=type(exc).__name__,
            )
            raise HTTPException(status_code=503, detail="Semantic enrichment failed.") from exc
    return EvidenceImportResponse(
        paper=paper,
        receipt=EvidenceImportReceipt.model_validate(receipt.__dict__),
    )


@router.post("/v1/search", response_model=EvidenceSearchResponse)
async def search_evidence(
    body: EvidenceSearchRequest,
    _: None = Depends(require_service_token),
    service: EvidenceSearchService = Depends(_main_mod.require_search_service),  # noqa: B008
) -> EvidenceSearchResponse:
    try:
        return await service.search(body)
    except InvalidSearchCursor as exc:
        raise HTTPException(status_code=400, detail="Invalid search cursor.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (SearchDataError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evidence search failed.") from exc


@router.post("/v1/graphs/snapshot", response_model=EvidenceGraphSnapshotResponse)
async def graph_snapshot(
    body: EvidenceGraphSnapshotRequest,
    _: None = Depends(require_service_token),
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
) -> EvidenceGraphSnapshotResponse:
    try:
        return await store.graph_snapshot(body)
    except (EvidenceSnapshotDataError, Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Evidence graph failed.") from exc


def make_contract_review(body: ContractReviewCreateRequest, actor: ServiceActor) -> ContractReview:
    reviewed_value = None
    if body.reviewed_contract is not None:
        reviewed_value = ReviewedContractValue(
            name=body.reviewed_contract.name,
            category=body.reviewed_contract.category,
            shape=(
                tuple(body.reviewed_contract.shape)
                if body.reviewed_contract.shape is not None
                else None
            ),
            feature_rank=body.reviewed_contract.feature_rank,
            feature_output_domain=body.reviewed_contract.feature_output_domain,
            domain=body.reviewed_contract.domain,
            constraints=body.reviewed_contract.constraints,
            scope=body.reviewed_contract.scope,
            normalization=body.reviewed_contract.normalization,
            mask=body.reviewed_contract.mask,
            causal=body.reviewed_contract.causal,
            resource_class=body.reviewed_contract.resource_class,
        )
    return ContractReview(
        review_id="pending-server-identity",
        symbol_name=body.symbol_name,
        reviewer_id=actor.actor_id,
        reviewer_role=actor.role,
        decision=body.decision,
        scope=body.equation_uuid,
        reviewed_contract=reviewed_value,
        evidence=body.evidence,
        reviewed_at=datetime.now(UTC),
    )


@router.post("/v1/contract-reviews", response_model=ContractReviewResponse)
async def append_contract_review(
    body: ContractReviewCreateRequest,
    idempotency_key: str = Header(  # noqa: B008
        min_length=16,
        max_length=200,
        alias="Idempotency-Key",
    ),
    actor: ServiceActor = Depends(_main_mod.require_human_service_actor),  # noqa: B008
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
) -> ContractReviewResponse:
    if not idempotency_key.isascii() or not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="Invalid idempotency key.")
    review = make_contract_review(body, actor)
    try:
        receipt = await store.append_contract_review(
            workspace_id=body.workspace_id,
            equation_uuid=body.equation_uuid,
            idempotency_key=idempotency_key,
            review=review,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Contract review storage failed.") from exc
    persisted = receipt.review
    return ContractReviewResponse(
        review_id=persisted.review_id,
        workspace_id=body.workspace_id,
        equation_uuid=body.equation_uuid,
        symbol_name=persisted.symbol_name,
        reviewer_id=persisted.reviewer_id,
        reviewer_role=persisted.reviewer_role,
        decision=persisted.decision,
        reviewed_contract=(
            ReviewedFormulaContract.model_validate(
                persisted.reviewed_contract.model_dump(mode="json")
            )
            if persisted.reviewed_contract is not None
            else None
        ),
        evidence=persisted.evidence,
        schema_version=persisted.schema_version,
        reviewed_at=persisted.reviewed_at,
        replayed=receipt.replayed,
    )


@router.get("/v1/research/equations/{equation_uuid}/contracts")
async def read_equation_contracts(
    equation_uuid: UUID,
    context=Depends(_main_mod.require_research_service_actor),  # noqa: B008
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
):
    _, workspace_id = context
    target = str(equation_uuid)
    try:
        source = await store.equation_source(workspace_id=workspace_id, equation_uuid=target)
        parsed = parse_formula(source["latex"])
        drafts = infer_contracts(
            parsed,
            section_id=source.get("section_id"),
            extraction_confidence=source.get("confidence", 1),
        )
        reviews = await store.equation_contract_reviews(
            workspace_id=workspace_id, equation_uuid=target
        )
    except FormulaParseError as exc:
        raise HTTPException(422, detail="Source equation could not be parsed.") from exc
    except ValueError as exc:
        raise HTTPException(404, detail="Equation not found.") from exc
    except (Neo4jError, OSError) as exc:
        raise HTTPException(503, detail="Contract storage unavailable.") from exc
    ctx = disambiguate_equation_context(
        parsed,
        preceding_text=source.get("preceding_text"),
        following_text=source.get("following_text"),
        equation_latex=source["latex"],
    )
    intents = annotate_w3c_intent(parsed, drafts, ctx.hints)
    symbol_intents = intents.get("symbol_intents", {}) if isinstance(intents, dict) else {}
    latest = {review.symbol_name: review.model_dump(mode="json") for review in reviews}
    return {
        "items": [
            {
                "symbol": item.name,
                "inferred": {**item.model_dump(), "status": "inferred_draft"},
                "latest_review": latest.get(item.name),
                "context_hint": ctx.hints[item.name].to_dict() if item.name in ctx.hints else None,
                "w3c_intent": symbol_intents.get(item.name),
            }
            for item in drafts
        ]
    }


@router.post("/v1/research/contract-reviews/batch")
async def batch_contract_reviews(
    body: BatchContractReviewCreateRequest,
    idempotency_key: str = Header(min_length=16, max_length=200, alias="Idempotency-Key"),
    actor: ServiceActor = Depends(_main_mod.require_human_service_actor),  # noqa: B008
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
):
    if not idempotency_key.isascii() or not idempotency_key.strip():
        raise HTTPException(422, detail="Invalid idempotency key.")
    target = str(body.equation_uuid)
    try:
        reviews = []
        for item in body.items:
            individual = ContractReviewCreateRequest(
                workspace_id=body.workspace_id,
                equation_uuid=target,
                symbol_name=item.symbol,
                decision="accepted",
                reviewed_contract=item.reviewed_contract,
                evidence=[body.rationale],
            )
            reviews.append(
                (f"{idempotency_key}:{item.symbol}", make_contract_review(individual, actor))
            )
        receipts = await store.append_contract_reviews(body.workspace_id, target, reviews)
    except ValueError as exc:
        raise HTTPException(422, detail="Invalid or conflicting contract review.") from exc
    except (Neo4jError, OSError) as exc:
        raise HTTPException(503, detail="Contract storage unavailable.") from exc
    return {
        "items": [{**r.review.model_dump(mode="json"), "replayed": r.replayed} for r in receipts]
    }
