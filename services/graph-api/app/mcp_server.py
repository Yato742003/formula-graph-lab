"""FormulaGraph Lab MCP Server (``fgl-mcp``).

Exposes FormulaGraph Lab's deterministic scientific verification engines over
Model Context Protocol (MCP) using ``FastMCP`` over ``stdio`` (default) or
``streamable-http``.

Epistemic & security invariants enforced across every tool:
- ``exact_evidence`` bytes and SHA-256 provenance are immutable.
- Symbolic verification runs fail-closed: Docker air-gapped sandbox
  (``FGL_SANDBOX_IMAGE=sha256:...``) by default; otherwise stops at AST,
  contract, and SymPy domain-obligation preflight (``preflight_only``) unless
  the caller explicitly opts into ``--allow-local-subprocess`` or
  ``FGL_MCP_ALLOW_LOCAL_SUBPROCESS=true``.
- Caller-supplied symbol contracts are clearly labeled
  ``mcp_caller_supplied_assumptions`` and never impersonate persisted human
  Neo4j reviews.
- Lean 4 exports always emit ``PROOF_STATUS: FROZEN_UNPROVED`` until checked
  by a real Lean 4 kernel with zero ``sorry`` and standard axioms only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.context_disambiguator import disambiguate_equation_context, synthesize_exploratory_reviews
from app.evidence_store import Neo4jEvidenceStore
from app.formula_ast import (
    FormulaFormat,
    FormulaParseError,
    ast_node_count,
    parse_formula,
)
from app.inequality_checker import is_order_relation
from app.lean_formalizer import audit_lean4_declaration, generate_lean4_export
from app.lean_kernel import verify_lean4_proof
from app.mcp_evidence_bridge import (
    HybridSemanticSearchMux,
    ingest_tex_for_mcp,
    resolve_neo4j_mcp_config,
)
from app.mcp_oauth import (
    FormulaGraphOAuthProvider,
    build_transport_security,
    is_loopback_host,
)
from app.models import EvidenceSearchRequest
from app.quantum_operators import extract_matrix_properties
from app.sandbox import configured_image, run_sandbox, validate_worker_result
from app.search import EvidenceSearchService, SearchCursorCodec
from app.slt_opt import annotate_w3c_intent, build_slt
from app.symbol_contracts import (
    ContractReview,
    ReviewedContractValue,
    SymbolCategory,
    SymbolDomain,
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

SERVER_NAME = "formula_graph_mcp"
SERVER_INSTRUCTIONS = (
    "FormulaGraph Lab deterministic scientific verification server. "
    "Use these tools to extract LaTeX equations with SHA-256 provenance, "
    "parse no-eval formula ASTs, verify shape/domain compatibility, check "
    "symbolic rewrites and multi-step derivation chains under explicit SymPy "
    "assumptions, generate/audit Lean 4 DRAFT_SORRY theorem statements, and "
    "query read-only Neo4j exact-evidence workspaces."
)

ResponseFormat = Literal["json", "markdown"]
MAX_CHAIN_STEPS = 8
_ALLOWLISTED_ENV_FILE_KEYS = frozenset(
    {
        "NEO4J_URI",
        "NEO4J_USER",
        "NEO4J_PASSWORD",
        "NEO4J_DATABASE",
        "SEARCH_CURSOR_SECRET",
        "FGL_SANDBOX_IMAGE",
        "FGL_MCP_WORKSPACE_ID",
        "FGL_MCP_ALLOW_LOCAL_SUBPROCESS",
        "FGL_MCP_ALLOWED_HOSTS",
        "FGL_MCP_ALLOWED_ORIGINS",
        "FGL_MCP_OAUTH_ENABLED",
        "FGL_MCP_OAUTH_ISSUER_URL",
        "FGL_MCP_OAUTH_OWNER_SECRET",
        "FGL_MCP_OAUTH_SIGNING_SECRET",
        "FGL_MCP_OAUTH_STATE_FILE",
        "FGL_MCP_ENABLE_EVIDENCE_WRITE",
        "FGL_MCP_ENABLE_SEMANTIC_SEARCH",
        "FGL_ENABLE_SEMANTIC_ENRICHMENT",
        "FGL_LEAN_SANDBOX_IMAGE",
        "FGL_LEAN_BIN",
        "FGL_LEAN_PROJECT_DIR",
        "FGL_ALLOW_LOCAL_LEAN",
        "FGL_LEAN_CPU_CORES",
        "FGL_LEAN_RAM_LIMIT_MB",
        "FGL_LEAN_TIMEOUT_MS",
    }
)
_DETERMINISTIC_REVIEW_TIME = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
_READ_ONLY_LOCAL = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_READ_ONLY_DB = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


class SymbolContractInput(BaseModel):
    """Caller-supplied symbol type, shape, domain, and constraints."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    category: SymbolCategory = "scalar"
    shape: list[int | str] | None = Field(default=None, max_length=16)
    domain: SymbolDomain = "real"
    constraints: list[str] = Field(default_factory=list, max_length=16)
    matrix_properties: list[str] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Optional matrix/operator properties for category='matrix': "
            "hermitian, psd, pd, unitary, orthogonal, symmetric, density_matrix, tr_one."
        ),
    )


class LeanAssumptionEntry(BaseModel):
    """Structured Lean 4 assumption binder type paired with its source/author citation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    prop: str = Field(
        min_length=1,
        max_length=500,
        description="Lean proposition type, e.g. '0 < a + b + 1'.",
    )
    citation: str = Field(
        min_length=1,
        max_length=500,
        description="Citation or author ruling note.",
    )


def _normalize_assumption_mapping(
    entries: list[LeanAssumptionEntry] | dict[str, str] | None,
) -> dict[str, str] | None:
    if not entries:
        return None
    if isinstance(entries, dict):
        return dict(entries)
    normalized: dict[str, str] = {}
    for entry in entries:
        item = (
            entry
            if isinstance(entry, LeanAssumptionEntry)
            else LeanAssumptionEntry.model_validate(entry)
        )
        normalized[item.prop] = item.citation
    return normalized or None


def _allow_counterexample_sampling(reviews: list[ContractReview], requested: bool) -> bool:
    if not requested:
        return False
    for review in reviews:
        contract = review.reviewed_contract
        if (
            review.decision == "accepted"
            and contract is not None
            and contract.category == "matrix"
            and contract.shape is not None
            and tuple(contract.shape) == (1, 1)
        ):
            # 1x1 matrices commute; 2x2 counterexamples must not refute 1x1 matrix expressions.
            return False
    return True


def _extract_symbol_constraints(reviews: list[ContractReview]) -> dict[str, list[str]] | None:
    constraints: dict[str, list[str]] = {}
    for review in reviews:
        contract = review.reviewed_contract
        if review.decision == "accepted" and contract is not None and contract.constraints:
            constraints[review.symbol_name] = list(contract.constraints)
    return constraints or None


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _load_allowlisted_env_file(env_file: str | Path) -> list[str]:
    """Load strictly allowlisted keys from a local ``.env`` file without overwriting existing env.

    Never imports unrelated application secrets such as ``SERVICE_TOKEN``,
    ``FGL_RESEARCH_QUEUE_SECRET``, or ``OPENAI_API_KEY``.
    """
    path = Path(env_file)
    if not path.is_file():
        return []
    loaded: list[str] = []
    for raw_line in path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in _ALLOWLISTED_ENV_FILE_KEYS:
            continue
        cleaned = value.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
            cleaned = cleaned[1:-1]
        if cleaned and key not in os.environ:
            os.environ[key] = cleaned
            loaded.append(key)
    return loaded


def _build_caller_reviews(
    contracts: list[dict[str, object]] | None,
    *,
    scope: str,
) -> list[ContractReview]:
    """Validate caller contract specs and lift them into deterministic ContractReview objects."""
    if not contracts:
        return []
    reviews: list[ContractReview] = []
    seen: set[str] = set()
    for raw in contracts:
        spec = SymbolContractInput.model_validate(raw)
        if spec.name in seen:
            raise ValueError(f"Duplicate symbol contract provided for '{spec.name}'.")
        seen.add(spec.name)
        shape_tuple = tuple(spec.shape) if spec.shape is not None else None
        if shape_tuple is None and spec.category in {"scalar", "index"}:
            shape_tuple = ()
        merged_constraints = list(spec.constraints)
        if spec.matrix_properties:
            if spec.category != "matrix":
                raise ValueError(
                    f"matrix_properties is only valid for category='matrix' ('{spec.name}')."
                )
            for raw_prop in spec.matrix_properties:
                extracted = extract_matrix_properties([raw_prop])
                if not extracted:
                    raise ValueError(
                        f"Unsupported matrix property {raw_prop!r} for '{spec.name}'."
                    )
                if raw_prop not in merged_constraints:
                    merged_constraints.append(raw_prop)
        value = ReviewedContractValue(
            name=spec.name,
            category=spec.category,
            shape=shape_tuple,
            domain=spec.domain,
            constraints=merged_constraints,
            scope=scope,
        )
        canonical = json.dumps(
            value.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(f"{scope}:{canonical}".encode()).hexdigest()
        reviews.append(
            ContractReview(
                review_id=f"mcp_rev_{digest[:16]}",
                symbol_name=spec.name,
                reviewer_id="mcp-caller",
                reviewer_role="researcher",
                decision="accepted",
                scope=scope,
                reviewed_contract=value,
                evidence=["mcp:caller_supplied_assumption"],
                reviewed_at=_DETERMINISTIC_REVIEW_TIME,
            )
        )
    return reviews


def _combined_domain_status(statuses: list[str]) -> str:
    priority = ["contradictory", "unsupported", "unresolved", "conditional", "discharged"]
    if not statuses:
        return "discharged"
    return min(statuses, key=lambda item: priority.index(item) if item in priority else 1)


def _format_output(payload: dict[str, object], response_format: ResponseFormat) -> str:
    if response_format == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)
    lines: list[str] = []
    title = str(payload.get("tool") or "FormulaGraph Lab Result")
    lines.append(f"## {title}")
    for key, value in payload.items():
        if key == "tool":
            continue
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, indent=2)
            lines.append(f"\n### {key}\n```json\n{rendered}\n```")
        else:
            lines.append(f"- **{key}**: `{value}`")
    return "\n".join(lines)


def _error_payload(
    tool_name: str,
    code: str,
    message: str,
    *,
    hint: str | None = None,
    response_format: ResponseFormat = "json",
) -> str:
    payload: dict[str, object] = {
        "tool": tool_name,
        "status": "error",
        "error_code": code,
        "message": message,
    }
    if hint:
        payload["hint"] = hint
    return _format_output(payload, response_format)


def _resolve_symbolic_executor(
    *,
    allow_local_subprocess: bool,
) -> tuple[Literal["docker_sandbox", "local_bounded_subprocess", "preflight_only"], str | None]:
    """Select the symbolic execution backend fail-closed."""
    try:
        image = configured_image()
        return "docker_sandbox", image
    except ValueError:
        pass
    if allow_local_subprocess or _truthy_env("FGL_MCP_ALLOW_LOCAL_SUBPROCESS"):
        return "local_bounded_subprocess", None
    return "preflight_only", None


def _epistemic_boundaries_policy() -> dict[str, object]:
    return {
        "policy_version": "fgl-mcp-epistemic.v1",
        "invariants": {
            "exact_evidence_immutability": (
                "Raw uploaded .tex bytes and source_sha256 anchors are immutable. "
                "Macro expansion only transforms display math copies and never overwrites "
                "source_fragments or source_sha256."
            ),
            "ad_hoc_scope_boundary": (
                "All fgl_verify_derivation results carry scope='ad_hoc_check_not_frozen_campaign' "
                "and never represent a frozen holdout benchmark or promotion claim."
            ),
            "fail_closed_sandbox_execution": (
                "Without FGL_SANDBOX_IMAGE=sha256:..., symbolic verification runs AST, shape, "
                "and SymPy domain-obligation preflight only ('preflight_only') unless the caller "
                "opts in via --allow-local-subprocess or FGL_MCP_ALLOW_LOCAL_SUBPROCESS=true."
            ),
            "caller_supplied_contracts": (
                "Contracts passed to MCP tools are tagged 'mcp_caller_supplied_assumptions' "
                "and are distinct from persisted human Neo4j ContractReview records."
            ),
            "lean4_proof_status": (
                "Generated Lean 4 skeletons contain 'sorry' and always report "
                "proof_status='FROZEN_UNPROVED' until checked by a real Lean 4 kernel "
                "with sorry_count == 0 and standard axioms only."
            ),
        },
        "five_bin_audit_bins": {
            "SOURCE": "Hypothesis explicitly implied by accepted source ContractReview premises.",
            "STANDING": "Explicit standing mathematical assumptions registered by the caller.",
            "TYPING": "Carrier type binder matching the reviewed symbol domain (R, Z, C).",
            "RULED": "Explicit author ruling registered by the caller.",
            "EXCESS": "Unjustified extra binder/premise or carrier mismatch — ALWAYS FAILS AUDIT.",
        },
    }


def _contract_presets_catalog() -> dict[str, object]:
    return {
        "schema_version": "fgl-mcp-contracts.v1",
        "categories": [
            "scalar",
            "vector",
            "matrix",
            "tensor",
            "function",
            "distribution",
            "index",
        ],
        "domains": ["real", "positive", "non_negative", "complex", "integer"],
        "recognized_constraint_patterns": [
            "x > 0, x >= 0, x < 0, x != 0, x != 1",
            "x > c, x >= c, x < c, x <= c (arbitrary rational thresholds, e.g. a > 1)",
            "c1 < x < c2, c1 < x <= c2, x \\in (c1, c2] (bounded intervals, e.g. 0 < p < 1)",
            "x > y, x >= y, x != y (two-variable linear relational constraints)",
        ],
        "presets": [
            {
                "label": "Positive real scalar (e.g. variance, dimension, denominator)",
                "contract": {
                    "name": "x",
                    "category": "scalar",
                    "shape": [],
                    "domain": "positive",
                    "constraints": ["x > 0"],
                },
            },
            {
                "label": "Non-negative real scalar (e.g. sqrt argument)",
                "contract": {
                    "name": "y",
                    "category": "scalar",
                    "shape": [],
                    "domain": "non_negative",
                    "constraints": ["y >= 0"],
                },
            },
            {
                "label": "Non-zero real scalar (e.g. denominator)",
                "contract": {
                    "name": "d",
                    "category": "scalar",
                    "shape": [],
                    "domain": "real",
                    "constraints": ["d != 0"],
                },
            },
            {
                "label": "Non-commutative matrix (shape [N, d])",
                "contract": {
                    "name": "A",
                    "category": "matrix",
                    "shape": ["N", "d"],
                    "domain": "real",
                    "constraints": [],
                },
            },
        ],
    }


def _split_csv_env(name: str) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def create_mcp_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_local_subprocess: bool = False,
    allow_evidence_write: bool = False,
    enable_local_semantic_search: bool = False,
    allow_local_lean: bool = False,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    oauth_enabled: bool = False,
    oauth_issuer_url: str | None = None,
    oauth_owner_secret: str | None = None,
    oauth_signing_secret: str | None = None,
    oauth_state_file: str | Path | None = None,
    allow_unauthenticated_http: bool = False,
) -> FastMCP:
    """Construct a configured FormulaGraph Lab ``FastMCP`` instance."""
    if not is_loopback_host(host) and not oauth_enabled and not allow_unauthenticated_http:
        raise ValueError(
            "Binding streamable-http to a non-loopback host requires OAuth 2.1 "
            "(--oauth / FGL_MCP_OAUTH_ENABLED=true). Pass --allow-unauthenticated-http "
            "only inside an isolated private network."
        )

    oauth_provider: FormulaGraphOAuthProvider | None = None
    if oauth_enabled:
        if not oauth_issuer_url:
            raise ValueError(
                "OAuth 2.1 requires --issuer-url or FGL_MCP_OAUTH_ISSUER_URL."
            )
        if not oauth_owner_secret:
            raise ValueError(
                "OAuth 2.1 requires FGL_MCP_OAUTH_OWNER_SECRET (>= 32 UTF-8 bytes)."
            )
        if not oauth_signing_secret:
            raise ValueError(
                "OAuth 2.1 requires FGL_MCP_OAUTH_SIGNING_SECRET (>= 32 UTF-8 bytes)."
            )
        oauth_provider = FormulaGraphOAuthProvider(
            issuer_url=oauth_issuer_url,
            owner_secret=oauth_owner_secret,
            signing_secret=oauth_signing_secret,
            state_file=oauth_state_file,
        )

    transport_security = build_transport_security(
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        issuer_url=oauth_provider.issuer_url if oauth_provider else oauth_issuer_url,
    )

    server = FastMCP(
        name=SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
        auth_server_provider=oauth_provider,
        auth=oauth_provider.build_auth_settings() if oauth_provider else None,
    )

    @server.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> Response:
        return JSONResponse(
            {
                "status": "ok",
                "service": SERVER_NAME,
                "oauth_enabled": oauth_provider is not None,
            }
        )

    if oauth_provider is not None:

        @server.custom_route("/oauth/consent", methods=["GET"], include_in_schema=False)
        async def oauth_consent_get(request: Request) -> Response:
            return await oauth_provider.handle_consent_get(request)

        @server.custom_route("/oauth/consent", methods=["POST"], include_in_schema=False)
        async def oauth_consent_post(request: Request) -> Response:
            return await oauth_provider.handle_consent_post(request)

    @server.resource(
        "fgl://policy/epistemic-boundaries",
        name="epistemic_boundaries",
        title="FormulaGraph Lab Epistemic Boundaries Policy",
        description=(
            "Immutable evidence rules, fail-closed execution policy, and Lean 4 five-bin "
            "audit guarantees enforced by fgl-mcp."
        ),
        mime_type="application/json",
    )
    def read_epistemic_policy() -> str:
        return json.dumps(_epistemic_boundaries_policy(), indent=2, ensure_ascii=False)

    @server.resource(
        "fgl://schema/contract-presets",
        name="contract_presets",
        title="Symbol Contract Schema & Presets",
        description=(
            "Supported categories, domains, constraint syntax, and ready-to-use contract "
            "presets for fgl_check_compatibility, fgl_verify_derivation, and Lean 4 tools."
        ),
        mime_type="application/json",
    )
    def read_contract_presets() -> str:
        return json.dumps(_contract_presets_catalog(), indent=2, ensure_ascii=False)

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
            worker_runner = partial(run_sandbox, image=sandbox_image)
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

    @server.tool(
        name="fgl_ingest_tex",
        title="Controlled Workspace-Scoped .tex Ingestion into Neo4j",
        description=(
            "Ingest extracted sections and equations from a LaTeX source into Neo4j scoped "
            "strictly to FGL_MCP_WORKSPACE_ID, preserving immutable source_sha256 provenance. "
            "Fail-closed unless FGL_MCP_ENABLE_EVIDENCE_WRITE=true (or --allow-evidence-write) "
            "and Neo4j connection environment variables are configured."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def fgl_ingest_tex(
        tex_source: Annotated[
            str,
            Field(min_length=1, max_length=524_288, description="Raw LaTeX source (max 512 KiB)."),
        ],
        title: Annotated[
            str | None,
            Field(default=None, max_length=300, description="Optional paper title override."),
        ] = None,
        filename: Annotated[
            str | None,
            Field(default=None, max_length=200, description="Optional source .tex filename."),
        ] = None,
        run_semantic_enrichment: Annotated[
            bool,
            Field(
                default=False,
                description=(
                    "When True and FGL_ENABLE_SEMANTIC_ENRICHMENT=true + development + "
                    "OPENAI_API_KEY, also populate Graphiti semantic episodes."
                ),
            ),
        ] = False,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        result = await ingest_tex_for_mcp(
            tex_source,
            title=title,
            filename=filename,
            allow_write=(True if allow_evidence_write else None),
            run_semantic_enrichment=run_semantic_enrichment,
        )
        return _format_output({"tool": "fgl_ingest_tex", **result}, response_format)

    @server.tool(
        name="fgl_search_evidence",
        title="Read-Only Workspace-Scoped Neo4j Exact & Semantic Evidence Search",
        description=(
            "Search persisted exact evidence (equations, sections, papers) in Neo4j scoped "
            "strictly to the configured workspace (FGL_MCP_WORKSPACE_ID), with optional parallel "
            "local/Graphiti semantic ranking when enabled. Fails closed when Neo4j environment "
            "variables are not set."
        ),
        annotations=_READ_ONLY_DB,
    )
    async def fgl_search_evidence(
        query: Annotated[
            str,
            Field(min_length=1, max_length=500, description="Lexical/equation search query."),
        ],
        paper_id: Annotated[
            str | None,
            Field(default=None, max_length=64, description="Optional paper_id filter."),
        ] = None,
        limit: Annotated[
            int,
            Field(default=10, ge=1, le=50, description="Maximum hits to return (1..50)."),
        ] = 10,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        config, missing = resolve_neo4j_mcp_config()
        if config is None:
            missing_list = ", ".join(missing)
            return _error_payload(
                "fgl_search_evidence",
                "EVIDENCE_STORE_NOT_CONFIGURED",
                f"Read-only Neo4j search is unavailable; missing env: {missing_list}.",
                hint=(
                    "Set NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, and FGL_MCP_WORKSPACE_ID "
                    "(workspace tenant boundary) to enable read-only workspace evidence search."
                ),
                response_format=response_format,
            )

        workspace_id = config["workspace_id"]
        raw_secret = os.getenv("SEARCH_CURSOR_SECRET", "").strip()
        cursor_secret = (
            raw_secret
            if len(raw_secret.encode("utf-8")) >= 32
            else hashlib.sha256(f"fgl-mcp-cursor:{workspace_id}".encode()).hexdigest()
        )
        store = Neo4jEvidenceStore.connect(
            config["uri"],
            config["user"],
            config["password"],
            database=config["database"],
        )
        mux = HybridSemanticSearchMux(
            driver_or_store=store,
            enable_local=(True if enable_local_semantic_search else None),
            database=config["database"],
        )
        try:
            service = EvidenceSearchService(
                repository=store,
                cursor_codec=SearchCursorCodec(cursor_secret),
                semantic_provider=mux.as_provider(),
            )
            req = EvidenceSearchRequest(
                workspace_id=workspace_id,
                query=query,
                paper_id=paper_id,
                limit=limit,
            )
            res = await service.search(req)
        except Exception as exc:
            return _error_payload(
                "fgl_search_evidence",
                "EVIDENCE_SEARCH_FAILED",
                f"Neo4j search failed ({type(exc).__name__}): {exc}",
                hint="Verify Neo4j is reachable and FGL_MCP_WORKSPACE_ID is valid.",
                response_format=response_format,
            )
        finally:
            await mux.close()
            await store.close()

        payload: dict[str, object] = {
            "tool": "fgl_search_evidence",
            "status": "ok",
            "workspace_id": workspace_id,
            "query": query,
            "hit_count": len(res.hits),
            "semantic_available": res.semantic_available,
            "next_cursor": res.next_cursor,
            "hits": [hit.model_dump(mode="json") for hit in res.hits],
        }
        return _format_output(payload, response_format)

    return server


mcp = create_mcp_server()


def _default_port() -> int:
    raw = os.getenv("PORT", "").strip()
    if raw:
        try:
            port = int(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid PORT environment variable: {raw!r}") from exc
        if 1 <= port <= 65535:
            return port
        raise ValueError(f"PORT environment variable out of range 1..65535: {port}")
    return 8765


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fgl-mcp",
        description="FormulaGraph Lab Model Context Protocol (MCP) server.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http transport (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port for streamable-http transport (default: $PORT or 8765).",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        dest="allowed_hosts",
        default=[],
        help=(
            "Explicit public Host header to allow under DNS rebinding protection "
            "(repeatable; also reads comma-separated FGL_MCP_ALLOWED_HOSTS)."
        ),
    )
    parser.add_argument(
        "--allowed-origin",
        action="append",
        dest="allowed_origins",
        default=[],
        help=(
            "Explicit Origin header (https://...) to allow under DNS rebinding protection "
            "(repeatable; also reads comma-separated FGL_MCP_ALLOWED_ORIGINS)."
        ),
    )
    parser.add_argument(
        "--oauth",
        action="store_true",
        help=(
            "Enable built-in OAuth 2.1 (PKCE + DCR + owner consent) for streamable-http "
            "(also enabled by FGL_MCP_OAUTH_ENABLED=true)."
        ),
    )
    parser.add_argument(
        "--issuer-url",
        default=None,
        help=(
            "Public HTTPS issuer URL for OAuth 2.1 metadata (e.g. https://mcp.example.com; "
            "also reads FGL_MCP_OAUTH_ISSUER_URL)."
        ),
    )
    parser.add_argument(
        "--oauth-state-file",
        default=None,
        help=(
            "JSON file persisting DCR clients and revoked token IDs across restarts "
            "(also reads FGL_MCP_OAUTH_STATE_FILE; defaults to .logs/fgl-mcp-oauth-state.json "
            "on loopback hosts)."
        ),
    )
    parser.add_argument(
        "--allow-unauthenticated-http",
        action="store_true",
        help=(
            "Explicitly allow unauthenticated streamable-http on a non-loopback host "
            "(use only behind a private IAM/VPN gateway)."
        ),
    )
    parser.add_argument(
        "--allow-local-subprocess",
        action="store_true",
        help=(
            "Explicitly allow bounded local no-eval SymPy subprocess execution when "
            "FGL_SANDBOX_IMAGE is unset (otherwise fails closed at preflight_only)."
        ),
    )
    parser.add_argument(
        "--allow-evidence-write",
        action="store_true",
        help=(
            "Explicitly enable controlled Neo4j .tex ingestion via fgl_ingest_tex "
            "(also reads FGL_MCP_ENABLE_EVIDENCE_WRITE=true)."
        ),
    )
    parser.add_argument(
        "--enable-local-semantic-search",
        action="store_true",
        help=(
            "Explicitly enable zero-LLM local mathematical TF-IDF semantic search alongside "
            "lexical search in fgl_search_evidence "
            "(also reads FGL_MCP_ENABLE_SEMANTIC_SEARCH=true)."
        ),
    )
    parser.add_argument(
        "--allow-local-lean",
        action="store_true",
        help=(
            "Explicitly allow opted-in local Lean 4 kernel subprocess execution when "
            "FGL_LEAN_BIN is configured (also reads FGL_ALLOW_LOCAL_LEAN=true)."
        ),
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help=(
            "Optional path to a local .env file; loads ONLY allowlisted Neo4j/MCP keys "
            "without overwriting explicit environment variables or exposing API secrets."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.env_file:
        _load_allowlisted_env_file(args.env_file)
    port = args.port if args.port is not None else _default_port()
    allowed_hosts = [*_split_csv_env("FGL_MCP_ALLOWED_HOSTS"), *args.allowed_hosts]
    allowed_origins = [*_split_csv_env("FGL_MCP_ALLOWED_ORIGINS"), *args.allowed_origins]
    oauth_enabled = bool(args.oauth or _truthy_env("FGL_MCP_OAUTH_ENABLED"))
    issuer_url = args.issuer_url or os.getenv("FGL_MCP_OAUTH_ISSUER_URL", "").strip() or None
    oauth_state_file = (
        args.oauth_state_file
        or os.getenv("FGL_MCP_OAUTH_STATE_FILE", "").strip()
        or None
    )
    if oauth_enabled and oauth_state_file is None and is_loopback_host(args.host):
        oauth_state_file = str(Path(".logs") / "fgl-mcp-oauth-state.json")
    server = create_mcp_server(
        host=args.host,
        port=port,
        allow_local_subprocess=args.allow_local_subprocess,
        allow_evidence_write=bool(
            args.allow_evidence_write or _truthy_env("FGL_MCP_ENABLE_EVIDENCE_WRITE")
        ),
        enable_local_semantic_search=bool(
            args.enable_local_semantic_search or _truthy_env("FGL_MCP_ENABLE_SEMANTIC_SEARCH")
        ),
        allow_local_lean=bool(args.allow_local_lean or _truthy_env("FGL_ALLOW_LOCAL_LEAN")),
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        oauth_enabled=oauth_enabled,
        oauth_issuer_url=issuer_url,
        oauth_owner_secret=os.getenv("FGL_MCP_OAUTH_OWNER_SECRET", "").strip() or None,
        oauth_signing_secret=os.getenv("FGL_MCP_OAUTH_SIGNING_SECRET", "").strip() or None,
        oauth_state_file=oauth_state_file,
        allow_unauthenticated_http=args.allow_unauthenticated_http,
    )
    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    sys.exit(main())
