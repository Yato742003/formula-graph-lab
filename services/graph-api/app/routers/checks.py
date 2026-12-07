from __future__ import annotations

import hashlib
import json
from functools import partial

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
)
from neo4j.exceptions import Neo4jError, ServiceUnavailable
from starlette.concurrency import run_in_threadpool

import app.main as _main_mod
from app.auth import (
    require_service_token,
)
from app.context_disambiguator import synthesize_exploratory_reviews
from app.evidence_store import Neo4jEvidenceStore
from app.formula_ast import FormulaParseError, parse_formula
from app.lean_formalizer import generate_lean4_export
from app.models import (
    FormulaCompareRequest,
    FormulaCompareResponse,
    FormulaContractResponse,
    FormulaDomainAssessmentResponse,
    FormulaExtractionAssessmentResponse,
    FormulaParseRequest,
    FormulaParseResponse,
    FormulaSymbolResponse,
    FormulaValidationIssue,
    QuickSymbolicRequest,
    SymbolicCheckCreateRequest,
)
from app.research_jobs import (
    JobRejected,
)
from app.symbol_contracts import (
    ContractReview,
    assess_domain_obligations,
    build_symbol_assumptions,
    contract_review_state_hash,
    discharge_domain_obligations_from_reviews,
    format_reviewed_assumptions,
    infer_contracts,
    infer_domain_obligations,
    infer_expression_shape,
    resolve_contracts_with_reviews,
    summarize_domain_obligations,
)
from app.verification import (
    CheckResult,
    CheckResultResponse,
    symbolic_request_hash,
)
from app.worker_auth import (
    WorkerPrincipal,
)

router = APIRouter()


@router.post("/v1/formulas/parse", response_model=FormulaParseResponse)
async def formula_parse(
    body: FormulaParseRequest,
    _: None = Depends(require_service_token),
) -> FormulaParseResponse:
    try:
        parsed = parse_formula(body.latex, source_format=body.format)
    except FormulaParseError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "position": exc.position},
        ) from exc

    contracts = infer_contracts(
        parsed,
        section_id=body.section_id,
        extraction_confidence=body.extraction_confidence,
    )
    result_shape, shape_errors = infer_expression_shape(contracts, parsed)
    domain_assessment = assess_domain_obligations(infer_domain_obligations(contracts, parsed))
    return FormulaParseResponse(
        ast=parsed.root.to_dict(),
        symbols=[
            FormulaSymbolResponse(
                name=s.name,
                category=s.category,
                indices=list(s.indices),
                style=s.style,
            )
            for s in parsed.symbols
        ],
        free_variables=list(parsed.free_variables),
        bound_variables=list(parsed.bound_variables),
        syntax_hash=parsed.syntax_hash,
        syntax_hash_version=parsed.syntax_hash_version,
        canonicalizer_version=parsed.canonicalizer_version,
        canonical_hash=parsed.canonical_hash,
        extraction_assessment=FormulaExtractionAssessmentResponse(
            confidence=body.extraction_confidence,
            source="request",
        ),
        contracts=[
            FormulaContractResponse(
                name=c.name,
                category=c.category,
                shape=list(c.shape) if c.shape is not None else None,
                domain=c.domain,
                constraints=c.constraints,
                scope=c.scope,
                inference_confidence=c.inference_confidence,
                review_required=c.review_required,
            )
            for c in contracts
        ],
        result_shape=list(result_shape) if result_shape is not None else None,
        shape_errors=[
            FormulaValidationIssue(
                message=error.message,
                location=error.node_path,
                symbols=list(error.symbols),
            )
            for error in shape_errors
        ],
        domain_assessment=FormulaDomainAssessmentResponse.model_validate(
            domain_assessment.model_dump(mode="json")
        ),
        requires_review=any(contract.review_required for contract in contracts),
    )


@router.post("/v1/formulas/compare", response_model=FormulaCompareResponse)
async def formula_compare(
    body: FormulaCompareRequest,
    _: None = Depends(require_service_token),
) -> FormulaCompareResponse:
    try:
        parsed_a = parse_formula(body.formula_a, source_format=body.format)
        parsed_b = parse_formula(body.formula_b, source_format=body.format)
    except FormulaParseError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "position": exc.position},
        ) from exc

    structurally_equal = parsed_a.canonical_hash == parsed_b.canonical_hash
    check = await run_in_threadpool(
        _main_mod.run_symbolic_check,
        body.formula_a,
        body.formula_b,
        source_format=body.format,
        worker_runner=lambda *args, **kwargs: {
            "outcome": "unknown",
            "error_code": "AUTHENTICATED_RESEARCH_JOB_REQUIRED",
        },
    )
    equiv = True if check.outcome == "supported" else False if check.outcome == "refuted" else None

    return FormulaCompareResponse(
        structurally_equal=structurally_equal,
        sympy_equivalent=equiv,
        verification=check.vector,
        hash_a=parsed_a.canonical_hash,
        hash_b=parsed_b.canonical_hash,
        syntax_hash_version=parsed_a.syntax_hash_version,
        canonicalizer_version=parsed_a.canonicalizer_version,
    )


@router.post(
    "/v1/checks/symbolic",
    response_model=CheckResultResponse,
    dependencies=[Depends(_main_mod.require_research_checks_enabled)],
)
async def create_symbolic_check(
    body: SymbolicCheckCreateRequest,
    idempotency_key: str = Header(  # noqa: B008
        min_length=16,
        max_length=200,
        alias="Idempotency-Key",
    ),
    actor: WorkerPrincipal = Depends(_main_mod.require_worker),  # noqa: B008
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
) -> CheckResultResponse:
    if not idempotency_key.isascii() or not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="Invalid idempotency key.")
    return await execute_symbolic(body, idempotency_key, actor, store)


def _assess_pair_domains(
    formula_a: str,
    formula_b: str,
    accepted_reviews: list[ContractReview],
    target_uuid: str,
) -> tuple[str, list[dict[str, object]], list]:
    try:
        parsed_a = parse_formula(formula_a)
        parsed_b = parse_formula(formula_b)
    except FormulaParseError:
        return "unsupported", [], []
    contracts_a = resolve_contracts_with_reviews(parsed_a, accepted_reviews, scope=target_uuid)
    contracts_b = resolve_contracts_with_reviews(parsed_b, accepted_reviews, scope=target_uuid)
    obs_a = infer_domain_obligations(contracts_a, parsed_a)
    obs_b = infer_domain_obligations(contracts_b, parsed_b)
    discharged_a = discharge_domain_obligations_from_reviews(
        obs_a,
        accepted_reviews,
        scope=target_uuid,
    )
    discharged_b = discharge_domain_obligations_from_reviews(
        obs_b,
        accepted_reviews,
        scope=target_uuid,
    )
    dom_a = assess_domain_obligations(obs_a, discharged_a)
    dom_b = assess_domain_obligations(obs_b, discharged_b)
    priority = ["contradictory", "unsupported", "unresolved", "conditional", "discharged"]
    status = min((dom_a.status, dom_b.status), key=priority.index)
    combined_obs = list(
        {o.obligation_id: o for o in (*dom_a.obligations, *dom_b.obligations)}.values()
    )
    seen_a = {o.obligation_id for o in dom_a.obligations}
    pair_assumptions = (
        build_symbol_assumptions(accepted_reviews, scope=target_uuid) if accepted_reviews else None
    )
    summaries = summarize_domain_obligations(dom_a, symbol_assumptions=pair_assumptions) + [
        item
        for item in summarize_domain_obligations(dom_b, symbol_assumptions=pair_assumptions)
        if item["obligation_id"] not in seen_a
    ]
    return status, summaries, combined_obs


async def _execute_exploratory_symbolic(
    body: QuickSymbolicRequest,
    actor,
    store: Neo4jEvidenceStore,
) -> dict[str, object]:
    """Dual-Track Track 1: bounded sandbox check using LaCASt context-inferred drafts.

    Never writes CheckResult authority receipts to Neo4j and never enables Lean 4 export.
    """
    actor.require("checks:run", body.workspace_id)
    try:
        image = _main_mod.configured_image()
        profile = _main_mod.capture_execution_profile(image, "symbolic", body.timeout_ms)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Research sandbox is not configured.") from exc

    target_str = str(body.target_uuid)
    try:
        source = await store.equation_source(
            workspace_id=body.workspace_id,
            equation_uuid=target_str,
        )
        contract_reviews = await store.equation_contract_reviews(
            workspace_id=body.workspace_id,
            equation_uuid=target_str,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Check source lookup failed.") from exc

    analysis_scope = source.get("section_id") or source.get("equation_id")
    accepted_reviews = [
        review
        for review in contract_reviews
        if review.decision == "accepted" and review.reviewed_contract is not None
    ]
    if any(
        review.reviewed_contract.scope not in (None, analysis_scope) for review in accepted_reviews
    ):
        raise HTTPException(
            status_code=422,
            detail="Accepted contract scope does not match source.",
        )

    source_latex = source["latex"]
    chain_targets = body.resolved_steps
    all_formulas = [source_latex, *chain_targets]
    parsed_list = []
    for idx, expr in enumerate(all_formulas):
        try:
            parsed_list.append(parse_formula(expr))
        except FormulaParseError as exc:
            base_err: dict[str, object] = {
                "outcome": "unsupported",
                "reason_code": exc.code,
                "error_code": exc.code,
                "duration_ms": 0,
                "scope": "ad_hoc_check_not_frozen_campaign",
                "epistemic_track": "auto_inferred_exploratory",
                "inferred_assumptions": [],
                "persisted": False,
            }
            if body.steps is not None:
                base_err["failed_step_index"] = idx
                base_err["source_formula"] = source_latex
                base_err["steps"] = []
            return base_err

    # Re-scope preserved human reviews so apply_contract_reviews matches target_str consistently.
    scoped_accepted = [
        review.model_copy(
            update={
                "scope": target_str,
                "reviewed_contract": review.reviewed_contract.model_copy(
                    update={"scope": target_str}
                ),
            }
        )
        for review in accepted_reviews
        if review.reviewed_contract is not None
    ]
    merged_reviews, inferred_meta = synthesize_exploratory_reviews(
        parsed_list,
        preceding_text=source.get("preceding_text"),
        following_text=source.get("following_text"),
        existing_accepted=scoped_accepted,
        scope=target_str,
    )

    if body.steps is None:
        target_formula = chain_targets[0]
        check_res = await run_in_threadpool(
            _main_mod.run_symbolic_check,
            source_latex,
            target_formula,
            source_format="latex",
            timeout_ms=body.timeout_ms,
            worker_runner=partial(
                _main_mod.run_sandbox,
                image=image,
                execution_profile=profile,
            ),
            contract_reviews=merged_reviews,
            contract_review_scope=target_str,
        )
        dom_status, dom_summary, _ = _assess_pair_domains(
            source_latex,
            target_formula,
            merged_reviews,
            target_str,
        )
        return {
            "outcome": check_res.outcome,
            "reason_code": check_res.error_code,
            "error_code": check_res.error_code,
            "duration_ms": check_res.duration_ms,
            "witness": check_res.witness,
            "counterexample": check_res.counterexample,
            "domain_status": dom_status,
            "domain_obligations": dom_summary,
            "applied_assumptions": format_reviewed_assumptions(merged_reviews, scope=target_str),
            "scope": "ad_hoc_check_not_frozen_campaign",
            "epistemic_track": "auto_inferred_exploratory",
            "inferred_assumptions": inferred_meta,
            "persisted": False,
        }

    step_results: list[dict[str, object]] = []
    all_domain_summaries: list[dict[str, object]] = []
    seen_obligation_ids: set[str] = set()
    domain_statuses: list[str] = []
    total_duration_ms = 0
    final_outcome = "supported"
    final_reason: str | None = None
    failed_step_index: int | None = None

    for step_idx in range(1, len(all_formulas)):
        from_expr = all_formulas[step_idx - 1]
        to_expr = all_formulas[step_idx]
        check_res = await run_in_threadpool(
            _main_mod.run_symbolic_check,
            from_expr,
            to_expr,
            source_format="latex",
            timeout_ms=body.timeout_ms,
            worker_runner=partial(
                _main_mod.run_sandbox,
                image=image,
                execution_profile=profile,
            ),
            contract_reviews=merged_reviews,
            contract_review_scope=target_str,
        )
        dom_status, dom_summary, _ = _assess_pair_domains(
            from_expr,
            to_expr,
            merged_reviews,
            target_str,
        )
        domain_statuses.append(dom_status)
        for item in dom_summary:
            oid = str(item["obligation_id"])
            if oid not in seen_obligation_ids:
                seen_obligation_ids.add(oid)
                all_domain_summaries.append(item)
        total_duration_ms += check_res.duration_ms
        step_results.append(
            {
                "step_index": step_idx,
                "from_formula": from_expr,
                "to_formula": to_expr,
                "outcome": check_res.outcome,
                "error_code": check_res.error_code,
                "domain_status": dom_status,
                "domain_obligations": dom_summary,
                "duration_ms": check_res.duration_ms,
                "witness": check_res.witness,
                "counterexample": check_res.counterexample,
            }
        )
        if check_res.outcome != "supported":
            final_outcome = check_res.outcome
            final_reason = check_res.error_code
            failed_step_index = step_idx
            break

    priority = ["contradictory", "unsupported", "unresolved", "conditional", "discharged"]
    overall_dom = min(domain_statuses, key=priority.index) if domain_statuses else "discharged"
    return {
        "outcome": final_outcome,
        "reason_code": final_reason,
        "failed_step_index": failed_step_index,
        "source_formula": source_latex,
        "steps": step_results,
        "duration_ms": total_duration_ms,
        "applied_assumptions": format_reviewed_assumptions(merged_reviews, scope=target_str),
        "domain_status": overall_dom,
        "domain_obligations": all_domain_summaries,
        "scope": "ad_hoc_check_not_frozen_campaign",
        "epistemic_track": "auto_inferred_exploratory",
        "inferred_assumptions": inferred_meta,
        "persisted": False,
    }


@router.post(
    "/v1/checks/symbolic/quick", dependencies=[Depends(_main_mod.require_research_checks_enabled)]
)
async def quick_symbolic(
    body: QuickSymbolicRequest,
    context=Depends(_main_mod.require_research_service_actor),  # noqa: B008
    idempotency_key: str = Header(min_length=16, max_length=200, alias="Idempotency-Key"),
    store: Neo4jEvidenceStore = Depends(_main_mod.require_evidence_store),  # noqa: B008
):
    if not idempotency_key.isascii() or not idempotency_key.strip():
        raise HTTPException(422, detail="Invalid idempotency key.")
    _, workspace = context
    worker = _main_mod.configured_worker_principal("verifier", workspace)
    if body.allow_auto_inferred:
        return await _execute_exploratory_symbolic(body, worker, store)
    if body.steps is not None:
        return await execute_symbolic_chain(body, idempotency_key, worker, store)
    result = await execute_symbolic(body, idempotency_key, worker, store)
    payload = result.model_dump(mode="json") if isinstance(result, CheckResultResponse) else result
    reason = payload.get("reason_code") or payload.get("error_code")
    enriched: dict[str, object] = {
        **payload,
        "reason_code": reason,
        "scope": "ad_hoc_check_not_frozen_campaign",
        "epistemic_track": "human_certified",
    }
    if isinstance(result, CheckResultResponse):
        try:
            source = await store.equation_source(
                workspace_id=body.workspace_id,
                equation_uuid=str(body.target_uuid),
            )
            reviews = await store.equation_contract_reviews(
                workspace_id=body.workspace_id,
                equation_uuid=str(body.target_uuid),
            )
            accepted = [
                r for r in reviews if r.decision == "accepted" and r.reviewed_contract is not None
            ]
            assert body.formula_b is not None
            dom_status, dom_summary, dom_obs = _assess_pair_domains(
                source["latex"],
                body.formula_b,
                accepted,
                str(body.target_uuid),
            )
            enriched["domain_status"] = dom_status
            enriched["domain_obligations"] = dom_summary
            enriched["applied_assumptions"] = format_reviewed_assumptions(
                accepted,
                scope=str(body.target_uuid),
            )
            if body.include_lean_export:
                lean_exp = generate_lean4_export(
                    source_formula=source["latex"],
                    target_formula=body.formula_b,
                    contract_reviews=accepted,
                    domain_obligations=dom_obs,
                    source_equation_uuid=str(body.target_uuid),
                    contract_review_hash=result.contract_review_hash,
                    scope=str(body.target_uuid),
                )
                enriched["lean_export"] = lean_exp.model_dump(mode="json")
        except Exception:
            pass
    return enriched


async def execute_symbolic_chain(
    body: QuickSymbolicRequest,
    idempotency_key: str,
    actor,
    store: Neo4jEvidenceStore,
) -> dict[str, object]:
    actor.require("checks:run", body.workspace_id)
    try:
        image = _main_mod.configured_image()
        queue = _main_mod.ResearchQueue(store, _main_mod.configured_queue_key())
        profile = _main_mod.capture_execution_profile(image, "symbolic", body.timeout_ms)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Research sandbox is not configured.") from exc
    try:
        source = await store.equation_source(
            workspace_id=body.workspace_id,
            equation_uuid=str(body.target_uuid),
        )
        contract_reviews = await store.equation_contract_reviews(
            workspace_id=body.workspace_id,
            equation_uuid=str(body.target_uuid),
        )
        analysis_scope = source.get("section_id") or source.get("equation_id")
        accepted_reviews = [
            review
            for review in contract_reviews
            if review.decision == "accepted" and review.reviewed_contract is not None
        ]
        if any(
            review.reviewed_contract.scope not in (None, analysis_scope)
            for review in accepted_reviews
        ):
            raise ValueError("Accepted contract scope does not match the source equation.")
        source_latex = source["latex"]
        chain_targets = body.resolved_steps
        all_formulas = [source_latex, *chain_targets]
        required: set[str] = set()
        for idx, expr in enumerate(all_formulas):
            try:
                parsed = parse_formula(expr)
            except FormulaParseError as exc:
                return {
                    "outcome": "unsupported",
                    "reason_code": exc.code,
                    "failed_step_index": idx,
                    "source_formula": source_latex,
                    "steps": [],
                    "duration_ms": 0,
                    "scope": "ad_hoc_check_not_frozen_campaign",
                }
            builtins = {
                "sqrt",
                "log",
                "ln",
                "exp",
                "sin",
                "cos",
                "tan",
                "abs",
                "floor",
                "ceil",
                "round",
            }
            required.update(
                c.name
                for c in infer_contracts(parsed)
                if not (c.category == "function" and c.name in builtins)
            )
        missing = sorted(required - {review.symbol_name for review in accepted_reviews})
        if missing:
            return {
                "outcome": "unknown",
                "reason_code": "UNRESOLVED_SHAPE",
                "missing_symbols": missing,
                "source_formula": source_latex,
                "steps": [],
                "duration_ms": 0,
                "scope": "ad_hoc_check_not_frozen_campaign",
                "epistemic_track": "human_certified",
            }

        review_ids = tuple(review.review_id for review in contract_reviews)
        review_hash = contract_review_state_hash(contract_reviews)
        target_str = str(body.target_uuid)
        chain_request_hash = hashlib.sha256(
            json.dumps(
                [
                    "symbolic-chain.v1",
                    source_latex,
                    chain_targets,
                    body.include_lean_export,
                    body.timeout_ms,
                    image,
                    review_hash if contract_reviews else None,
                    profile.model_dump(mode="json"),
                ],
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        queue_payload: dict[str, object] = {
            "formula_a": source_latex,
            "formula_b": chain_targets[-1],
            "format": "latex",
            "timeout_ms": body.timeout_ms,
            "contract_review_ids": review_ids,
            "contract_review_hash": review_hash,
        }
        ticket = await queue.admit(
            actor,
            workspace_id=body.workspace_id,
            target_uuid=target_str,
            idempotency_key=idempotency_key,
            request_hash=chain_request_hash,
            payload=queue_payload,
            image=image,
            execution_profile=profile,
        )
        if ticket.result is not None:
            replayed = json.loads(ticket.result)
            if isinstance(replayed, dict):
                return {**replayed, "replayed": True}
            raise JobRejected("JOB_RESULT_MISMATCH")

        await queue.claim(ticket, actor, queue_payload, image)
        step_results: list[dict[str, object]] = []
        all_domain_summaries: list[dict[str, object]] = []
        seen_obligation_ids: set[str] = set()
        all_domain_obs: list = []
        total_duration_ms = 0
        final_outcome = "supported"
        final_reason: str | None = None
        failed_step_index: int | None = None

        for step_idx in range(1, len(all_formulas)):
            from_expr = all_formulas[step_idx - 1]
            to_expr = all_formulas[step_idx]
            check_res = await run_in_threadpool(
                _main_mod.run_symbolic_check,
                from_expr,
                to_expr,
                source_format="latex",
                timeout_ms=body.timeout_ms,
                worker_runner=partial(
                    _main_mod.run_sandbox,
                    image=image,
                    execution_profile=ticket.envelope.execution_profile,
                ),
                contract_reviews=accepted_reviews,
                contract_review_scope=target_str,
            )
            dom_status, dom_summary, dom_obs = _assess_pair_domains(
                from_expr,
                to_expr,
                accepted_reviews,
                target_str,
            )
            for item in dom_summary:
                oid = str(item["obligation_id"])
                if oid not in seen_obligation_ids:
                    seen_obligation_ids.add(oid)
                    all_domain_summaries.append(item)
            all_domain_obs.extend(dom_obs)
            total_duration_ms += check_res.duration_ms
            step_results.append(
                {
                    "step_index": step_idx,
                    "from_formula": from_expr,
                    "to_formula": to_expr,
                    "outcome": check_res.outcome,
                    "error_code": check_res.error_code,
                    "domain_status": dom_status,
                    "domain_obligations": dom_summary,
                    "duration_ms": check_res.duration_ms,
                    "witness": check_res.witness,
                    "counterexample": check_res.counterexample,
                }
            )
            if check_res.outcome != "supported":
                final_outcome = check_res.outcome
                final_reason = check_res.error_code
                failed_step_index = step_idx
                break

        response: dict[str, object] = {
            "outcome": final_outcome,
            "reason_code": final_reason,
            "failed_step_index": failed_step_index,
            "source_formula": source_latex,
            "steps": step_results,
            "duration_ms": total_duration_ms,
            "applied_assumptions": format_reviewed_assumptions(accepted_reviews, scope=target_str),
            "domain_obligations": all_domain_summaries,
            "scope": "ad_hoc_check_not_frozen_campaign",
            "epistemic_track": "human_certified",
        }
        if body.include_lean_export:
            lean_exp = generate_lean4_export(
                source_formula=source_latex,
                target_formula=chain_targets[-1],
                derivation_steps=chain_targets,
                contract_reviews=accepted_reviews,
                domain_obligations=all_domain_obs,
                source_equation_uuid=target_str,
                contract_review_hash=review_hash,
                scope=target_str,
            )
            response["lean_export"] = lean_exp.model_dump(mode="json")
        await queue.finish(
            ticket,
            json.dumps(response, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
        )
        return response
    except JobRejected as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Check result storage failed.") from exc


async def execute_symbolic(body, idempotency_key, actor, store):
    actor.require("checks:run", body.workspace_id)
    try:
        image = _main_mod.configured_image()
        queue = _main_mod.ResearchQueue(store, _main_mod.configured_queue_key())
        profile = _main_mod.capture_execution_profile(image, "symbolic", body.timeout_ms)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Research sandbox is not configured.") from exc
    try:
        source = await store.equation_source(
            workspace_id=body.workspace_id,
            equation_uuid=str(body.target_uuid),
        )
        quick = isinstance(body, QuickSymbolicRequest)
        if quick:
            body = SymbolicCheckCreateRequest(
                workspace_id=body.workspace_id,
                target_uuid=str(body.target_uuid),
                formula_a=source["latex"],
                formula_b=body.formula_b,
                timeout_ms=body.timeout_ms,
            )
        if body.format != "latex" or source.get("latex") != body.formula_a:
            raise ValueError("Check input does not match the target equation source.")
        contract_reviews = await store.equation_contract_reviews(
            workspace_id=body.workspace_id,
            equation_uuid=body.target_uuid,
        )
        analysis_scope = source.get("section_id") or source.get("equation_id")
        accepted_reviews = [
            review
            for review in contract_reviews
            if review.decision == "accepted" and review.reviewed_contract is not None
        ]
        if any(
            review.reviewed_contract.scope not in (None, analysis_scope)
            for review in accepted_reviews
        ):
            raise ValueError("Accepted contract scope does not match the source equation.")
        if quick:
            builtins = {
                "sqrt",
                "log",
                "ln",
                "exp",
                "sin",
                "cos",
                "tan",
                "abs",
                "floor",
                "ceil",
                "round",
            }
            required = {
                c.name
                for formula in (body.formula_a, body.formula_b)
                for c in infer_contracts(parse_formula(formula))
                if not (c.category == "function" and c.name in builtins)
            }
            missing = sorted(required - {review.symbol_name for review in accepted_reviews})
            if missing:
                return {
                    "outcome": "unknown",
                    "reason_code": "UNRESOLVED_SHAPE",
                    "missing_symbols": missing,
                }
        review_ids = tuple(review.review_id for review in contract_reviews)
        review_hash = contract_review_state_hash(contract_reviews)
        request_hash = symbolic_request_hash(
            body.formula_a,
            body.formula_b,
            source_format=body.format,
            timeout_ms=body.timeout_ms,
            execution_image=image,
            contract_review_hash=review_hash if contract_reviews else None,
            execution_profile=profile,
        )
        existing = await store.lookup_check_result(
            workspace_id=body.workspace_id,
            target_uuid=body.target_uuid,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            return CheckResultResponse(**existing.result.model_dump(), replayed=True)
        payload = {
            "formula_a": body.formula_a,
            "formula_b": body.formula_b,
            "format": body.format,
            "timeout_ms": body.timeout_ms,
            "contract_review_ids": review_ids,
            "contract_review_hash": review_hash,
        }
        ticket = await queue.admit(
            actor,
            workspace_id=body.workspace_id,
            target_uuid=body.target_uuid,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            payload=payload,
            image=image,
            execution_profile=profile,
        )
        if ticket.result is not None:
            result = CheckResult.model_validate_json(ticket.result)
            if (
                result.schema_version != "check-result.v3"
                or result.request_hash != request_hash
                or result.job_id != ticket.envelope.job_id
                or result.execution_image != image
                or result.execution_profile != ticket.envelope.execution_profile
                or result.contract_review_ids != review_ids
                or result.contract_review_hash != review_hash
            ):
                raise JobRejected("JOB_RESULT_MISMATCH")
        else:
            await queue.claim(ticket, actor, payload, image)
            result = await run_in_threadpool(
                _main_mod.run_symbolic_check,
                body.formula_a,
                body.formula_b,
                source_format=body.format,
                timeout_ms=body.timeout_ms,
                worker_runner=partial(
                    _main_mod.run_sandbox,
                    image=image,
                    execution_profile=ticket.envelope.execution_profile,
                ),
                contract_reviews=accepted_reviews,
                contract_review_scope=body.target_uuid,
            )
            result = result.model_copy(
                update={
                    "schema_version": "check-result.v3",
                    "contract_review_ids": review_ids,
                    "contract_review_hash": review_hash,
                    "request_hash": request_hash,
                    "job_id": ticket.envelope.job_id,
                    "execution_image": image,
                    "execution_profile": ticket.envelope.execution_profile,
                }
            )
            await queue.finish(ticket, result.model_dump_json())
        receipt = await store.append_check_result(
            workspace_id=body.workspace_id,
            target_uuid=body.target_uuid,
            idempotency_key=idempotency_key,
            result=result,
        )
    except JobRejected as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (Neo4jError, ServiceUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="Check result storage failed.") from exc
    return CheckResultResponse(
        **receipt.result.model_dump(mode="python"),
        replayed=receipt.replayed,
    )
