"""Shared Pydantic schemas, allowlisted env loader, and policy catalogs for fgl-mcp."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from app.quantum_operators import extract_matrix_properties
from app.sandbox import configured_image
from app.symbol_contracts import ContractReview, ReviewedContractValue, SymbolCategory, SymbolDomain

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

