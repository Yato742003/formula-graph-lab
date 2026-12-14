"""Scientific parsing, contract, derivation, and Lean 4 tool registrations for fgl-mcp."""
from __future__ import annotations

import json
from contextlib import suppress
from functools import partial
from typing import Annotated, Literal  # noqa: F401 - needed by FastMCP runtime annotation eval

from mcp.server.fastmcp import FastMCP
from pydantic import Field, ValidationError

from app.context_disambiguator import disambiguate_equation_context, synthesize_exploratory_reviews
from app.formula_ast import FormulaFormat, FormulaParseError, ast_node_count, parse_formula
from app.inequality_checker import is_order_relation
from app.lean_formalizer import audit_lean4_declaration, generate_lean4_export
from app.lean_kernel import verify_lean4_proof
from app.mcp_tools.config import (
    _READ_ONLY_LOCAL,
    MAX_CHAIN_STEPS,
    LeanAssumptionEntry,
    ResponseFormat,
    _allow_counterexample_sampling,
    _build_caller_reviews,
    _combined_domain_status,
    _error_payload,
    _extract_symbol_constraints,
    _format_output,
    _normalize_assumption_mapping,
    _resolve_symbolic_executor,
)
from app.sandbox import validate_worker_result
from app.slt_opt import annotate_w3c_intent, build_slt
from app.symbol_contracts import (
    assess_domain_obligations,
    build_symbol_assumptions,
    check_shape_compatibility,
    contract_review_state_hash,
    discharge_domain_obligations_from_reviews,
    format_reviewed_assumptions,
    infer_contracts,
    infer_domain_obligations,
    infer_expression_shape,
    resolve_contracts_with_reviews,
    summarize_domain_obligations,
)
from app.tex_extractor import extract_tex
from app.verification import MAX_CHECK_AST_NODES, _run_worker_payload, run_symbolic_check


def register_math_tools(
    server: FastMCP,
    *,
    allow_local_subprocess: bool,
    allow_local_lean: bool,
) -> None:
    """Register formula parsing, symbolic/Z3 verification, and Lean 4 MCP tools."""
    @server.tool(
        name="fgl_extract_tex",
        title="Extract Equations and Provenance from LaTeX Source",
        description=(
            "Statically extract sections and display equations from a .tex document with "
            "bounded, cycle-safe \\newcommand/\\DeclareMathOperator macro expansion while "
            "preserving immutable raw source_sha256, line anchors (L*), and raw source_fragments."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_extract_tex(
        tex_source: Annotated[
            str,
            Field(
                min_length=1,
                max_length=524_288,
                description="Full or partial .tex source containing at least one display equation.",
            ),
        ],
        title: Annotated[
            str | None,
            Field(default=None, max_length=2000, description="Optional fallback document title."),
        ] = None,
        filename: Annotated[
            str | None,
            Field(default=None, max_length=255, description="Optional source filename label."),
        ] = None,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' (default) or 'markdown'."),
        ] = "json",
    ) -> str:
        try:
            paper = extract_tex(tex_source, title=title, filename=filename)
        except ValueError as exc:
            return _error_payload(
                "fgl_extract_tex",
                "TEX_EXTRACTION_ERROR",
                str(exc),
                hint=(
                    "Ensure tex_source is UTF-8 without NUL bytes, <= 512 KiB, has balanced "
                    "display math delimiters (\\[...\\], $$...$$, or equation/align environments), "
                    "and contains at least one non-empty display equation."
                ),
                response_format=response_format,
            )
        payload: dict[str, object] = {
            "tool": "fgl_extract_tex",
            "status": "ok",
            "paper_id": paper.paper_id,
            "source_kind": paper.source_kind,
            "source_sha256": paper.source_sha256,
            "source_url": paper.source_url,
            "title": paper.title,
            "authors": list(paper.authors),
            "metadata_warnings": list(paper.metadata_warnings),
            "section_count": len(paper.sections),
            "equation_count": len(paper.equations),
            "sections": [sec.model_dump(mode="json") for sec in paper.sections],
            "equations": [eq.model_dump(mode="json") for eq in paper.equations],
        }
        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_analyze_formula",
        title="Parse Formula AST, Syntax Hash, Inferred Contracts, and Domain Obligations",
        description=(
            "Parse a LaTeX or MathML formula without eval(), compute its alpha-canonical "
            "syntax_hash, infer draft symbol contracts (category/shape/domain), check static "
            "shape compatibility, and list all domain definedness obligations (denominators, "
            "log arguments/bases, sqrt arguments)."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_analyze_formula(
        formula: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="LaTeX or MathML expression."),
        ],
        source_format: Annotated[
            FormulaFormat,
            Field(default="latex", description="Input syntax: 'latex' (default) or 'mathml'."),
        ] = "latex",
        include_ast: Annotated[
            bool,
            Field(default=False, description="Include full recursive AST node dictionary."),
        ] = False,
        preceding_text: Annotated[
            str | None,
            Field(
                default=None,
                max_length=4_000,
                description="Optional prose before equation for LaCASt disambiguation.",
            ),
        ] = None,
        following_text: Annotated[
            str | None,
            Field(
                default=None,
                max_length=4_000,
                description="Optional prose after equation for LaCASt disambiguation.",
            ),
        ] = None,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        slt = build_slt(
            formula,
            presentation_mathml=formula if source_format == "mathml" else None,
        )
        try:
            parsed = parse_formula(formula, source_format=source_format)
        except FormulaParseError as exc:
            err_payload: dict[str, object] = {
                "tool": "fgl_analyze_formula",
                "status": "error",
                "error_code": exc.code,
                "message": str(exc),
                "hint": "Check LaTeX syntax, balanced braces, and supported operators.",
                "slt": slt.to_dict(),
            }
            return _format_output(err_payload, response_format)
        contracts = infer_contracts(parsed)
        context_disambiguation = disambiguate_equation_context(
            parsed,
            preceding_text=preceding_text,
            following_text=following_text,
            equation_latex=formula if source_format == "latex" else "",
        )
        w3c_intents = annotate_w3c_intent(parsed, contracts, context_disambiguation.hints)
        result_shape, shape_errors = infer_expression_shape(contracts, parsed)
        obligations = infer_domain_obligations(contracts, parsed)
        assessment = assess_domain_obligations(obligations)
        payload: dict[str, object] = {
            "tool": "fgl_analyze_formula",
            "status": "ok",
            "source_format": parsed.source_format,
            "syntax_hash": parsed.syntax_hash,
            "syntax_hash_version": parsed.syntax_hash_version,
            "canonicalizer_version": parsed.canonicalizer_version,
            "slt": slt.to_dict(),
            "w3c_intents": w3c_intents,
            "context_disambiguation": context_disambiguation.to_dict(),
            "ast_node_count": ast_node_count(parsed.root),
            "free_variables": list(parsed.free_variables),
            "bound_variables": list(parsed.bound_variables),
            "symbols": [sym.to_dict() for sym in parsed.symbols],
            "inferred_contracts": [
                {**c.model_dump(mode="json"), "status": "inferred_draft"} for c in contracts
            ],
            "result_shape": list(result_shape) if result_shape is not None else None,
            "shape_errors": [
                {
                    "message": err.message,
                    "location": err.node_path,
                    "symbols": list(err.symbols),
                }
                for err in shape_errors
            ],
            "domain_status": assessment.status,
            "domain_obligations": summarize_domain_obligations(assessment),
            "requires_review": any(c.review_required for c in contracts),
        }
        if include_ast:
            payload["ast"] = parsed.root.to_dict()
        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_check_compatibility",
        title="Check Shape Compatibility and Discharge Domain Obligations",
        description=(
            "Evaluate shape/dimensional compatibility (no implicit broadcasting) and attempt "
            "exact SymPy domain-obligation discharge (denominators, log, sqrt) for a formula "
            "under caller-supplied symbol contracts. Fails closed when symbols lack contracts "
            "or domain premises are insufficient or contradictory."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_check_compatibility(
        formula: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="LaTeX or MathML formula to check."),
        ],
        contracts: Annotated[
            list[dict[str, object]] | None,
            Field(
                default=None,
                description=(
                    "List of symbol contracts: "
                    "{name, category, shape, domain, constraints}. "
                    "See resource fgl://schema/contract-presets."
                ),
            ),
        ] = None,
        source_format: Annotated[
            FormulaFormat,
            Field(default="latex", description="Input syntax: 'latex' or 'mathml'."),
        ] = "latex",
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        scope = "mcp:compatibility"
        try:
            parsed = parse_formula(formula, source_format=source_format)
        except FormulaParseError as exc:
            return _error_payload(
                "fgl_check_compatibility",
                exc.code,
                str(exc),
                response_format=response_format,
            )
        try:
            reviews = _build_caller_reviews(contracts, scope=scope)
        except (ValidationError, ValueError) as exc:
            return _error_payload(
                "fgl_check_compatibility",
                "INVALID_CONTRACT_SPEC",
                str(exc),
                hint="Read resource fgl://schema/contract-presets for valid contract fields.",
                response_format=response_format,
            )
        resolved = resolve_contracts_with_reviews(parsed, reviews, scope=scope)
        result_shape, shape_errors = infer_expression_shape(resolved, parsed)
        explicit_errors = check_shape_compatibility(resolved, parsed)
        obligations = infer_domain_obligations(resolved, parsed)
        discharged = discharge_domain_obligations_from_reviews(obligations, reviews, scope=scope)
        assessment = assess_domain_obligations(obligations, discharged)
        applied_assumptions = format_reviewed_assumptions(reviews, scope=scope)
        symbol_assumptions = build_symbol_assumptions(reviews, scope=scope)

        compatible = len(explicit_errors) == 0 and assessment.status == "discharged"
        payload: dict[str, object] = {
            "tool": "fgl_check_compatibility",
            "status": "ok",
            "compatible": compatible,
            "contract_provenance": "mcp_caller_supplied_assumptions",
            "contract_review_hash": contract_review_state_hash(reviews) if reviews else None,
            "syntax_hash": parsed.syntax_hash,
            "result_shape": list(result_shape) if result_shape is not None else None,
            "shape_status": "well_typed" if not shape_errors else "ill_typed",
            "shape_errors": [
                {
                    "message": err.message,
                    "location": err.node_path,
                    "symbols": list(err.symbols),
                }
                for err in shape_errors
            ],
            "domain_status": assessment.status,
            "domain_obligations": summarize_domain_obligations(
                assessment, symbol_assumptions=symbol_assumptions,
            ),
            "applied_assumptions": applied_assumptions,
            "sympy_assumptions": symbol_assumptions,
        }
        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_verify_derivation",
        title="Verify Single Symbolic Rewrite or Multi-Step Derivation Chain",
        description=(
            "Verify algebraic equivalence for a single rewrite (source_latex -> target_latex) "
            "or a multi-step derivation chain (source_latex -> steps[0] -> ... -> steps[k-1], "
            "up to 8 steps) with shape checking, SymPy domain discharge, non-commutative "
            "matrix preservation, and optional audited Lean 4 DRAFT_SORRY export. Runs fail-closed "
            "in Docker sandbox when FGL_SANDBOX_IMAGE is set, local bounded subprocess only if "
            "explicitly opted in, or preflight_only otherwise."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_verify_derivation(
        source_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Starting formula E_0 in LaTeX."),
        ],
        target_latex: Annotated[
            str | None,
            Field(
                default=None,
                max_length=20_000,
                description="Target formula E_1 for a single-step check (omit if passing steps).",
            ),
        ] = None,
        steps: Annotated[
            list[str] | None,
            Field(
                default=None,
                max_length=MAX_CHAIN_STEPS,
                description=(
                    "Ordered derivation steps [E_1, E_2, ..., E_k] (1 to 8 steps). "
                    "Each adjacent pair (E_{i-1}, E_i) is checked independently."
                ),
            ),
        ] = None,
        contracts: Annotated[
            list[dict[str, object]] | None,
            Field(
                default=None,
                description="Caller-supplied symbol contracts with domain/shape/constraints.",
            ),
        ] = None,
        timeout_ms: Annotated[
            int,
            Field(
                default=3_000,
                ge=100,
                le=10_000,
                description="Per-step execution deadline in milliseconds (100..10000).",
            ),
        ] = 3_000,
        include_lean_export: Annotated[
            bool,
            Field(
                default=False,
                description="Also emit an audited Lean 4 DRAFT_SORRY skeleton for the derivation.",
            ),
        ] = False,
        allow_auto_inferred: Annotated[
            bool,
            Field(
                default=False,
                description=(
                    "Enable Dual-Track Track 1 exploratory verification using LaCASt prose context "
                    "draft contracts when caller contracts are omitted. Disables Lean 4 export."
                ),
            ),
        ] = False,
        preceding_text: Annotated[
            str | None,
            Field(
                default=None,
                max_length=4_000,
                description="Optional preceding prose for context inference.",
            ),
        ] = None,
        following_text: Annotated[
            str | None,
            Field(
                default=None,
                max_length=4_000,
                description="Optional following prose for context inference.",
            ),
        ] = None,
        find_counterexample: Annotated[
            bool,
            Field(
                default=True,
                description=(
                    "When True (default) and symbolic comparison is inconclusive, probe bounded "
                    "constraint-admissible scalar/matrix assignments inside the worker to surface "
                    "concrete counterexamples."
                ),
            ),
        ] = True,
        relation: Annotated[
            Literal["=", "<", "<=", ">", ">="],
            Field(
                default="=",
                description=(
                    "Comparison relation between source_latex and target_latex/steps: "
                    "'=' (default equivalence), '<', '<=', '>', or '>='."
                ),
            ),
        ] = "=",
        relational_assumptions: Annotated[
            list[str] | None,
            Field(
                default=None,
                max_length=16,
                description=(
                    "Optional multi-symbol scalar inequalities/assumptions, e.g. ['L * beta < 2', "
                    "'T * gamma < t']."
                ),
            ),
        ] = None,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        standalone_ineq = False
        if steps is None and not target_latex:
            try:
                parsed_src = parse_formula(source_latex.strip())
            except FormulaParseError:
                parsed_src = None
            if parsed_src is not None and is_order_relation(parsed_src.root) and relation == "=":
                standalone_ineq = True
            else:
                return _error_payload(
                    "fgl_verify_derivation",
                    "MISSING_TARGET_OR_STEPS",
                    "Provide either target_latex (single step), steps (1..8 steps), "
                    "or a standalone inequality in source_latex.",
                    response_format=response_format,
                )
        if allow_auto_inferred and include_lean_export:
            return _error_payload(
                "fgl_verify_derivation",
                "LEAN_REQUIRES_CERTIFIED_CONTRACTS",
                "Lean 4 statement export is disabled when allow_auto_inferred=True.",
                hint="Provide reviewed contracts with allow_auto_inferred=False to export Lean 4.",
                response_format=response_format,
            )
        if include_lean_export and (relation != "=" or standalone_ineq):
            return _error_payload(
                "fgl_verify_derivation",
                "LEAN_UNSUPPORTED_INEQUALITY",
                "Lean 4 statement export currently supports equality derivation chains only.",
                response_format=response_format,
            )
        if standalone_ineq:
            chain_targets = [""]
        elif steps is not None:
            cleaned_steps = [s.strip() for s in steps if isinstance(s, str) and s.strip()]
            if not 1 <= len(cleaned_steps) <= MAX_CHAIN_STEPS:
                return _error_payload(
                    "fgl_verify_derivation",
                    "INVALID_STEPS",
                    f"steps must contain between 1 and {MAX_CHAIN_STEPS} non-empty formulas.",
                    response_format=response_format,
                )
            if target_latex and target_latex.strip() != cleaned_steps[-1]:
                return _error_payload(
                    "fgl_verify_derivation",
                    "TARGET_STEPS_MISMATCH",
                    "When both target_latex and steps are set, target_latex must equal steps[-1].",
                    response_format=response_format,
                )
            chain_targets = cleaned_steps
        else:
            assert target_latex is not None
            chain_targets = [target_latex.strip()]

        scope = "mcp:derivation"
        try:
            reviews = _build_caller_reviews(contracts, scope=scope)
        except (ValidationError, ValueError) as exc:
            return _error_payload(
                "fgl_verify_derivation",
                "INVALID_CONTRACT_SPEC",
                str(exc),
                hint="Read resource fgl://schema/contract-presets for valid contract fields.",
                response_format=response_format,
            )

        chain_all = [source_latex.strip(), *chain_targets]
        inferred_meta: list[dict[str, object]] = []
        epistemic_track = "caller_supplied_contracts"
        if allow_auto_inferred:
            parsed_all = []
            for expr in chain_all:
                if not expr:
                    continue
                with suppress(FormulaParseError):
                    parsed_all.append(parse_formula(expr))
            reviews, inferred_meta = synthesize_exploratory_reviews(
                parsed_all,
                preceding_text=preceding_text,
                following_text=following_text,
                existing_accepted=reviews,
                scope=scope,
            )
            epistemic_track = "auto_inferred_exploratory"

        exec_mode, sandbox_image = _resolve_symbolic_executor(
            allow_local_subprocess=allow_local_subprocess,
        )
        if exec_mode == "docker_sandbox":
            assert sandbox_image is not None
            import app.mcp_server as _mcp_server

            worker_runner = partial(_mcp_server.run_sandbox, image=sandbox_image)
        elif exec_mode == "local_bounded_subprocess":
            worker_runner = _run_worker_payload
        else:
            def worker_runner(payload, *, timeout_ms):  # type: ignore[misc]
                _ = (payload, timeout_ms)
                return {
                    "outcome": "unknown",
                    "error_code": "SANDBOX_NOT_CONFIGURED",
                }

        step_results: list[dict[str, object]] = []
        failed_step_index: int | None = None
        all_domain_statuses: list[str] = []
        merged_obligations: dict[str, dict[str, object]] = {}
        collected_domain_models = []

        enable_ce = _allow_counterexample_sampling(reviews, find_counterexample)
        sym_constraints = _extract_symbol_constraints(reviews)
        if relational_assumptions:
            cleaned_rel = [
                item.strip()
                for item in relational_assumptions
                if isinstance(item, str) and item.strip()
            ]
            if any(len(item) > 160 for item in cleaned_rel):
                return _error_payload(
                    "fgl_verify_derivation",
                    "INVALID_RELATIONAL_ASSUMPTION",
                    "Each relational_assumptions entry must be at most 160 characters.",
                    response_format=response_format,
                )
            if cleaned_rel:
                sym_constraints = {**(sym_constraints or {}), "_global": cleaned_rel}
        pairs = [(idx, chain_all[idx], chain_all[idx + 1]) for idx in range(len(chain_all) - 1)]
        step_checks: list = []

        if len(pairs) > 1 and exec_mode != "preflight_only":
            batch_queue: list[tuple[int, dict[str, object]]] = []

            def _capture_runner(
                idx_ref: int,
                payload: dict[str, object],
                *,
                timeout_ms: int,
            ) -> dict[str, object]:
                _ = timeout_ms
                batch_queue.append((idx_ref, payload))
                return {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}

            for idx, lhs, rhs in pairs:
                preflight_check = run_symbolic_check(
                    lhs,
                    rhs,
                    source_format="latex",
                    timeout_ms=timeout_ms,
                    worker_runner=partial(_capture_runner, idx),
                    contract_reviews=reviews,
                    contract_review_scope=scope if reviews else None,
                    relation=relation,
                    sample_counterexamples=enable_ce,
                    symbol_constraints=sym_constraints,
                )
                step_checks.append(preflight_check)

            if batch_queue:
                first_payload = batch_queue[0][1]
                batch_payload: dict[str, object] = {
                    "steps": [
                        {"formula_a": p["formula_a"], "formula_b": p["formula_b"]}
                        for _, p in batch_queue
                    ],
                    "format": "latex",
                }
                if relation != "=":
                    batch_payload["relation"] = relation
                if "symbol_assumptions" in first_payload:
                    batch_payload["symbol_assumptions"] = first_payload["symbol_assumptions"]
                if enable_ce and "symbol_assumptions" in first_payload:
                    batch_payload["sample_counterexamples"] = True
                if sym_constraints:
                    batch_payload["symbol_constraints"] = sym_constraints
                batch_timeout_ms = min(30_000, max(timeout_ms, timeout_ms * len(batch_queue)))
                raw_batch = worker_runner(batch_payload, timeout_ms=batch_timeout_ms)
                if exec_mode == "local_bounded_subprocess":
                    raw_batch = validate_worker_result(
                        json.dumps(raw_batch, allow_nan=False).encode("utf-8")
                    )
                batch_results = raw_batch.get("results") if isinstance(raw_batch, dict) else None
                if isinstance(batch_results, list) and len(batch_results) == len(batch_queue):
                    for (step_idx, _), item in zip(batch_queue, batch_results, strict=True):
                        pre = step_checks[step_idx]
                        out = item.get("outcome") if isinstance(item, dict) else "error"
                        if out not in {
                            "supported", "refuted", "unknown", "unsupported", "timeout", "error",
                        }:
                            item = {"outcome": "error", "error_code": "INVALID_WORKER_RESPONSE"}
                            out = "error"
                        step_checks[step_idx] = pre.model_copy(
                            update={
                                "outcome": out,
                                "witness": (
                                    item.get("witness")
                                    if isinstance(item.get("witness"), dict)
                                    else None
                                ),
                                "counterexample": (
                                    item.get("counterexample")
                                    if isinstance(item.get("counterexample"), dict)
                                    else None
                                ),
                                "error_code": (
                                    item.get("error_code")
                                    if isinstance(item.get("error_code"), str)
                                    else None
                                ),
                            }
                        )
                else:
                    fallback_err = (
                        raw_batch.get("error_code")
                        if isinstance(raw_batch, dict)
                        and isinstance(raw_batch.get("error_code"), str)
                        else "INVALID_WORKER_RESPONSE"
                    )
                    fallback_out = (
                        raw_batch.get("outcome")
                        if isinstance(raw_batch, dict)
                        and raw_batch.get("outcome") in {"timeout", "error"}
                        else "error"
                    )
                    for step_idx, _ in batch_queue:
                        step_checks[step_idx] = step_checks[step_idx].model_copy(
                            update={
                                "outcome": fallback_out,
                                "witness": None,
                                "counterexample": None,
                                "error_code": fallback_err,
                            }
                        )
        else:
            for _, lhs, rhs in pairs:
                step_checks.append(
                    run_symbolic_check(
                        lhs,
                        rhs,
                        source_format="latex",
                        timeout_ms=timeout_ms,
                        worker_runner=worker_runner,
                        contract_reviews=reviews,
                        contract_review_scope=scope if reviews else None,
                        relation=relation,
                        sample_counterexamples=enable_ce,
                        symbol_constraints=sym_constraints,
                    )
                )

        for idx, lhs, rhs in pairs:
            check = step_checks[idx]
            step_domain_status = check.vector.domain
            all_domain_statuses.append(step_domain_status)

            step_obligations_summary: list[dict[str, object]] = []
            try:
                from app.formula_ast import ParsedFormula as _ParsedFormula

                p_lhs = parse_formula(lhs)
                if rhs == "" and is_order_relation(p_lhs.root):
                    o_a = _ParsedFormula(
                        root=p_lhs.root.children[0],
                        free_variables=p_lhs.free_variables,
                        bound_variables=p_lhs.bound_variables,
                        symbols=p_lhs.symbols,
                        source_format=p_lhs.source_format,
                        syntax_hash=p_lhs.syntax_hash,
                        canonical_hash=p_lhs.canonical_hash,
                    )
                    o_b = _ParsedFormula(
                        root=p_lhs.root.children[1],
                        free_variables=p_lhs.free_variables,
                        bound_variables=p_lhs.bound_variables,
                        symbols=p_lhs.symbols,
                        source_format=p_lhs.source_format,
                        syntax_hash=p_lhs.syntax_hash,
                        canonical_hash=p_lhs.canonical_hash,
                    )
                else:
                    o_a = p_lhs
                    o_b = parse_formula(rhs)
                if (
                    ast_node_count(o_a.root) <= MAX_CHECK_AST_NODES
                    and ast_node_count(o_b.root) <= MAX_CHECK_AST_NODES
                ):
                    c_lhs = resolve_contracts_with_reviews(o_a, reviews, scope=scope)
                    c_rhs = resolve_contracts_with_reviews(o_b, reviews, scope=scope)
                    o_lhs = infer_domain_obligations(c_lhs, o_a)
                    o_rhs = infer_domain_obligations(c_rhs, o_b)
                    d_lhs = discharge_domain_obligations_from_reviews(o_lhs, reviews, scope=scope)
                    d_rhs = discharge_domain_obligations_from_reviews(o_rhs, reviews, scope=scope)
                    a_lhs = assess_domain_obligations(o_lhs, d_lhs)
                    a_rhs = assess_domain_obligations(o_rhs, d_rhs)
                    step_assumptions = (
                        build_symbol_assumptions(reviews, scope=scope) if reviews else None
                    )
                    for item in (
                        *summarize_domain_obligations(a_lhs, symbol_assumptions=step_assumptions),
                        *summarize_domain_obligations(a_rhs, symbol_assumptions=step_assumptions),
                    ):
                        oid = str(item["obligation_id"])
                        if oid not in merged_obligations:
                            merged_obligations[oid] = item
                        step_obligations_summary.append(item)
                    collected_domain_models.extend(a_lhs.obligations)
                    collected_domain_models.extend(a_rhs.obligations)
            except FormulaParseError:
                pass

            if check.outcome != "supported" and failed_step_index is None:
                failed_step_index = idx

            step_results.append(
                {
                    "step_index": idx,
                    "from_latex": lhs,
                    "to_latex": rhs,
                    "outcome": check.outcome,
                    "error_code": check.error_code,
                    "vector": check.vector.model_dump(mode="json"),
                    "witness": check.witness,
                    "counterexample": check.counterexample,
                    "duration_ms": check.duration_ms,
                    "domain_obligations": step_obligations_summary,
                }
            )

        outcomes = [str(s["outcome"]) for s in step_results]
        if all(o == "supported" for o in outcomes):
            overall_outcome = "supported"
        elif "refuted" in outcomes:
            overall_outcome = "refuted"
        else:
            overall_outcome = next(o for o in outcomes if o != "supported")

        first_error = next(
            (s["error_code"] for s in step_results if s["error_code"] is not None),
            None,
        )
        applied_assumptions = format_reviewed_assumptions(reviews, scope=scope) if reviews else []
        review_hash = contract_review_state_hash(reviews) if reviews else None

        payload: dict[str, object] = {
            "tool": "fgl_verify_derivation",
            "status": "ok",
            "scope": "ad_hoc_check_not_frozen_campaign",
            "epistemic_track": epistemic_track,
            "contract_provenance": (
                "lacast_auto_inferred_exploratory"
                if allow_auto_inferred
                else "mcp_caller_supplied_assumptions"
            ),
            "inferred_assumptions": inferred_meta,
            "contract_review_hash": review_hash,
            "execution_mode": exec_mode,
            "execution_image": sandbox_image,
            "mode": "chain" if len(chain_targets) > 1 else "single",
            "step_count": len(step_results),
            "outcome": overall_outcome,
            "failed_step_index": failed_step_index,
            "error_code": first_error,
            "domain_status": _combined_domain_status(all_domain_statuses),
            "domain_obligations": list(merged_obligations.values()),
            "applied_assumptions": applied_assumptions,
            "steps": step_results,
        }
        if exec_mode == "preflight_only" and first_error == "SANDBOX_NOT_CONFIGURED":
            payload["hint"] = (
                "Preflight (AST, shape, and SymPy domain discharge) passed, but symbolic worker "
                "execution is fail-closed because FGL_SANDBOX_IMAGE is not set. Set "
                "FGL_SANDBOX_IMAGE=sha256:... for Docker isolation or start fgl-mcp with "
                "--allow-local-subprocess (or FGL_MCP_ALLOW_LOCAL_SUBPROCESS=true) for local runs."
            )
        if include_lean_export:
            lean_exp = generate_lean4_export(
                source_formula=source_latex.strip(),
                target_formula=chain_targets[-1],
                derivation_steps=chain_targets if len(chain_targets) > 1 else None,
                contract_reviews=reviews,
                domain_obligations=collected_domain_models,
                source_equation_uuid="mcp-ad-hoc",
                contract_review_hash=review_hash,
                scope=scope if reviews else None,
            )
            payload["lean_export"] = lean_exp.model_dump(mode="json")

        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_export_lean4_draft",
        title="Generate and Five-Bin Audit a Lean 4 / Mathlib DRAFT_SORRY Theorem",
        description=(
            "Translate a pinned source/target equation (or multi-step derivation chain into a "
            "Lean `calc` block) plus accepted scalar/index contracts into a Mathlib-idiomatic "
            "Lean 4 `DRAFT_SORRY` theorem, then immediately run the independent fail-closed "
            "five-bin binder audit (SOURCE/STANDING/TYPING/RULED/EXCESS). Always reports "
            "PROOF_STATUS: FROZEN_UNPROVED."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_export_lean4_draft(
        source_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Source formula E_0 in LaTeX."),
        ],
        target_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Target formula E_k in LaTeX."),
        ],
        contracts: Annotated[
            list[dict[str, object]],
            Field(
                min_length=1,
                description="Accepted scalar/index symbol contracts for every free symbol.",
            ),
        ],
        derivation_steps: Annotated[
            list[str] | None,
            Field(
                default=None,
                max_length=MAX_CHAIN_STEPS,
                description="Optional ordered intermediate+final steps for a Lean `calc` skeleton.",
            ),
        ] = None,
        source_equation_uuid: Annotated[
            str,
            Field(default="mcp-ad-hoc", max_length=200, description="Optional provenance UUID."),
        ] = "mcp-ad-hoc",
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        scope = "mcp:lean4"
        try:
            reviews = _build_caller_reviews(contracts, scope=scope)
        except (ValidationError, ValueError) as exc:
            return _error_payload(
                "fgl_export_lean4_draft",
                "INVALID_CONTRACT_SPEC",
                str(exc),
                response_format=response_format,
            )
        review_hash = contract_review_state_hash(reviews) if reviews else None
        export = generate_lean4_export(
            source_formula=source_latex,
            target_formula=target_latex,
            derivation_steps=derivation_steps,
            contract_reviews=reviews,
            source_equation_uuid=source_equation_uuid,
            contract_review_hash=review_hash,
            scope=scope,
        )
        payload: dict[str, object] = {
            "tool": "fgl_export_lean4_draft",
            "contract_provenance": "mcp_caller_supplied_assumptions",
            "contract_review_hash": review_hash,
            **export.model_dump(mode="json"),
        }
        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_audit_lean4_statement",
        title="Audit Any Lean 4 Theorem Against Pinned Source LaTeX (Five-Bin Protocol)",
        description=(
            "Independently audit a Lean 4 theorem/lemma declaration (e.g., authored by an AI "
            "or proved via lean-lsp-mcp) against its pinned source/target LaTeX and contracts. "
            "Fails closed on EXCESS binders, carrier mismatches, conclusion drift, forbidden "
            "tokens (admit/axiom/native_decide/unsafe/sorryAx/header sorry), or non-standard "
            "axioms."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_audit_lean4_statement(
        lean_code: Annotated[
            str,
            Field(min_length=1, max_length=65_536, description="Lean 4 theorem source code."),
        ],
        source_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Pinned source LaTeX expression."),
        ],
        target_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Pinned target LaTeX expression."),
        ],
        contracts: Annotated[
            list[dict[str, object]],
            Field(
                min_length=1,
                description="Accepted scalar/index symbol contracts for every free symbol.",
            ),
        ],
        standing_assumptions: Annotated[
            list[LeanAssumptionEntry] | dict[str, str] | None,
            Field(
                default=None,
                description=(
                    "Optional standing assumptions; prefer list format "
                    "[{\"prop\": \"0 < a + b + 1\", \"citation\": \"Sec 2\"}] "
                    "(or {prop: citation} mapping)."
                ),
            ),
        ] = None,
        author_rulings: Annotated[
            list[LeanAssumptionEntry] | dict[str, str] | None,
            Field(
                default=None,
                description=(
                    "Optional author rulings; prefer list format "
                    "[{\"prop\": \"a ≠ 0\", \"citation\": \"Author ruling\"}] "
                    "(or {prop: citation} mapping)."
                ),
            ),
        ] = None,
        kernel_checked: Annotated[
            bool,
            Field(
                default=False,
                description=(
                    "Set True ONLY when an external Lean 4 kernel verified this exact code "
                    "with zero sorry."
                ),
            ),
        ] = False,
        kernel_axioms: Annotated[
            list[str] | None,
            Field(
                default=None,
                description="Axioms reported by `#print axioms` after kernel verification.",
            ),
        ] = None,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        scope = "mcp:lean4-audit"
        try:
            reviews = _build_caller_reviews(contracts, scope=scope)
        except (ValidationError, ValueError) as exc:
            return _error_payload(
                "fgl_audit_lean4_statement",
                "INVALID_CONTRACT_SPEC",
                str(exc),
                response_format=response_format,
            )
        try:
            standing_map = _normalize_assumption_mapping(standing_assumptions)
            rulings_map = _normalize_assumption_mapping(author_rulings)
            report = audit_lean4_declaration(
                lean_code=lean_code,
                source_formula=source_latex,
                target_formula=target_latex,
                contract_reviews=reviews,
                standing_assumptions=standing_map,
                author_rulings=rulings_map,
                scope=scope,
                kernel_checked=kernel_checked,
                kernel_axioms=kernel_axioms,
            )
        except Exception as exc:
            return _error_payload(
                "fgl_audit_lean4_statement",
                "LEAN_AUDIT_ERROR",
                str(exc),
                response_format=response_format,
            )
        payload: dict[str, object] = {
            "tool": "fgl_audit_lean4_statement",
            "status": "ok",
            **report.model_dump(mode="json"),
        }
        return _format_output(payload, response_format)

    @server.tool(
        name="fgl_verify_lean4_proof",
        title="Verify a Lean 4 Theorem Proof in an Isolated or Opted-In Kernel",
        description=(
            "Audit statement fidelity first, then verify a complete proof or standalone Mathlib "
            "tactics (ring, field_simp; ring, linarith, nlinarith, norm_num) inside an isolated "
            "Lean 4 Docker sandbox (FGL_LEAN_SANDBOX_IMAGE) or explicitly opted-in local Lean 4 "
            "binary (FGL_ALLOW_LOCAL_LEAN=true). Never reports PROVED without real exit-0 kernel "
            "verification, zero sorryAx, and standard Lean axioms only."
        ),
        annotations=_READ_ONLY_LOCAL,
    )
    def fgl_verify_lean4_proof(
        source_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Pinned source LaTeX expression."),
        ],
        target_latex: Annotated[
            str,
            Field(min_length=1, max_length=20_000, description="Pinned target LaTeX expression."),
        ],
        contracts: Annotated[
            list[dict[str, object]],
            Field(
                min_length=1,
                description="Accepted scalar/index symbol contracts for every free symbol.",
            ),
        ],
        lean_code: Annotated[
            str | None,
            Field(
                default=None,
                max_length=65_536,
                description=(
                    "Optional Lean 4 declaration (if omitted, generates audited draft first)."
                ),
            ),
        ] = None,
        theorem_name: Annotated[
            str,
            Field(default="fgl_lemma", max_length=120, description="Lean theorem identifier."),
        ] = "fgl_lemma",
        standing_assumptions: Annotated[
            list[LeanAssumptionEntry] | dict[str, str] | None,
            Field(
                default=None,
                description="Optional standing assumptions in list or mapping format.",
            ),
        ] = None,
        author_rulings: Annotated[
            list[LeanAssumptionEntry] | dict[str, str] | None,
            Field(
                default=None,
                description="Optional author rulings in list or mapping format.",
            ),
        ] = None,
        candidate_tactics: Annotated[
            list[str] | None,
            Field(
                default=None,
                max_length=8,
                description="Allowlisted tactics to test when proof contains a single sorry.",
            ),
        ] = None,
        timeout_ms: Annotated[
            int,
            Field(default=15_000, ge=10, le=120_000, description="Kernel deadline in ms."),
        ] = 15_000,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        scope = "mcp:lean4"
        try:
            reviews = _build_caller_reviews(contracts, scope=scope)
            standing_map = _normalize_assumption_mapping(standing_assumptions)
            rulings_map = _normalize_assumption_mapping(author_rulings)
        except (ValidationError, ValueError) as exc:
            return _error_payload(
                "fgl_verify_lean4_proof",
                "INVALID_INPUT",
                str(exc),
                response_format=response_format,
            )

        tactics_tuple = (
            tuple(candidate_tactics)
            if candidate_tactics is not None
            else ("ring", "field_simp; ring", "linarith", "nlinarith", "norm_num")
        )
        res = verify_lean4_proof(
            lean_code=lean_code,
            source_latex=source_latex,
            target_latex=target_latex,
            contract_reviews=reviews,
            theorem_name=theorem_name,
            standing_assumptions=standing_map,
            author_rulings=rulings_map,
            scope=scope,
            candidate_tactics=tactics_tuple,
            timeout_ms=timeout_ms,
            allow_local_lean=allow_local_lean,
        )
        return _format_output(
            {"tool": "fgl_verify_lean4_proof", **res.model_dump(mode="json")},
            response_format,
        )
