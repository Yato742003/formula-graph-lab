"""FGL-403: Symbol contracts — shape, domain, and scope validation.

Each parsed formula can be annotated with inferred contracts describing the
mathematical role of every symbol (shape, domain, constraints).  Validation
functions detect shape-incompatible operations, unsafe denominators, and
cross-section symbol shadowing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

from app.formula_ast import AstNode, ParsedFormula, ParsedSymbol, compound_subscript_name

# The threshold is a review-routing hint only. It never creates a human review
# or proves that a contract is mathematically valid.
CONFIDENCE_THRESHOLD = 0.6

SymbolCategory = Literal[
    "scalar",
    "vector",
    "matrix",
    "tensor",
    "function",
    "distribution",
    "index",
]
InferredCategory = Literal[
    "scalar",
    "vector",
    "matrix",
    "tensor",
    "function",
    "distribution",
    "index",
    "unknown",
]
SymbolDomain = Literal["real", "positive", "non_negative", "complex", "integer"]
DomainPredicateKind = Literal[
    "nonzero",
    "zero",
    "positive",
    "negative",
    "non_negative",
    "non_positive",
    "not_one",
]
DomainPredicateEvaluatorVersion = Literal[
    "domain-predicate-evaluator.v1",
    "domain-predicate-evaluator.v2",
]
DomainStatus = Literal[
    "discharged",
    "conditional",
    "unresolved",
    "contradictory",
    "unsupported",
]
DOMAIN_PREDICATE_EVALUATOR_VERSION = "domain-predicate-evaluator.v2"
_MAX_DOMAIN_LITERAL_CHARS = 128
_MAX_DOMAIN_INTEGER_BITS = 4096
_MAX_DOMAIN_INTEGER_EXPONENT = 64


class DomainPredicateWitness(BaseModel):
    value: str
    bindings: dict[str, str] | None = None

    model_config = {"frozen": True, "extra": "forbid"}


class DomainPredicateEvaluation(BaseModel):
    """A bounded predicate result, separate from the obligation's review state."""

    evaluation_id: str = Field(pattern=r"^dpe_[0-9a-f]{32}$")
    evaluator_version: DomainPredicateEvaluatorVersion = DOMAIN_PREDICATE_EVALUATOR_VERSION
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    outcome: Literal["true", "false", "unknown", "unsupported", "timeout", "error"]
    scope: Literal[
        "exact_constant", "sample_assignment", "unresolved_expression", "unsupported_expression",
    ]
    witness: DomainPredicateWitness | None = None

    model_config = {"frozen": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_evaluation_identity(self) -> DomainPredicateEvaluation:
        identity = {
            "evaluator_version": self.evaluator_version,
            "input_hash": self.input_hash,
            "outcome": self.outcome,
            "scope": self.scope,
            "witness": self.witness.model_dump(mode="json", exclude_none=True)
            if self.witness is not None
            else None,
        }
        digest = hashlib.sha256(
            json.dumps(
                identity,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        if self.evaluation_id != f"dpe_{digest[:32]}":
            raise ValueError("Domain predicate evaluation ID does not match its result.")
        if self.outcome in {"unknown", "unsupported", "timeout", "error"} and self.witness:
            raise ValueError("Incomplete predicate evaluations cannot contain a value witness.")
        if self.outcome in {"true", "false"} and not self.witness:
            raise ValueError("A decided predicate evaluation must contain its exact witness.")
        return self


class SymbolContract(BaseModel):
    """An inferred, immutable mathematical contract.

    Human review is intentionally absent. A review is a separate
    :class:`ContractReview` record so extraction or inference confidence cannot
    impersonate an approval.
    """

    name: str
    category: InferredCategory
    shape: tuple[int | str, ...] | None = None
    domain: SymbolDomain = "real"
    constraints: list[str] = Field(default_factory=list)
    scope: str | None = None  # section_id
    inference_confidence: float = Field(ge=0, le=1, default=1.0)
    review_required: bool = False

    model_config = {"frozen": True, "extra": "forbid"}


class ReviewedContractValue(BaseModel):
    """The mathematical values accepted by a reviewer, without confidence."""

    name: str
    category: SymbolCategory
    shape: tuple[int | str, ...] | None = None
    feature_rank: int | None = Field(default=None, gt=0, le=100_000, strict=True)
    # Function input domain/shape stay distinct from its reviewed output codomain.
    feature_output_domain: Literal["strictly_positive_real"] | None = None
    domain: SymbolDomain = "real"
    constraints: list[str] = Field(default_factory=list)
    scope: str | None = None
    normalization: Literal[
        "none",
        "l1",
        "l2",
        "softmax",
        "layer_norm",
        "rms_norm",
        "batch_norm",
        "unknown",
    ] = "unknown"
    mask: Literal["none", "causal", "padding", "sliding_window", "custom", "missing"] = "missing"
    causal: bool | None = None
    resource_class: Literal["unknown", "not_applicable", "cpu", "gpu"] = "unknown"

    model_config = {"frozen": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_feature_rank(self) -> ReviewedContractValue:
        if self.category == "function" and self.feature_rank is not None:
            if (self.feature_output_domain is None or self.domain != "real"
                    or not self.shape or len(self.shape) != 1
                    or type(self.shape[0]) is not int or self.shape[0] <= 0):
                raise ValueError("A feature-map function needs a real input and positive output.")
        elif self.feature_output_domain is not None:
            raise ValueError("An output codomain requires a ranked feature-map function.")
        elif self.feature_rank is not None and self.category != "vector":
            raise ValueError("Feature rank requires a reviewed vector or feature-map function.")
        return self

    @model_serializer(mode="wrap")
    def serialize_contract(self, handler):
        payload = handler(self)
        if self.feature_output_domain is None:
            payload.pop("feature_output_domain", None)
        return payload


class ContractReview(BaseModel):
    """A human-authored decision stored independently from inference."""

    review_id: str = Field(min_length=1, max_length=200)
    symbol_name: str = Field(min_length=1, max_length=200)
    reviewer_id: str = Field(min_length=1, max_length=200)
    reviewer_role: Literal["researcher", "reviewer", "admin"]
    decision: Literal["accepted", "rejected"]
    scope: str = Field(min_length=1, max_length=500)
    reviewed_contract: ReviewedContractValue | None = None
    evidence: list[str] = Field(default_factory=list, max_length=50)
    schema_version: Literal["contract-review.v1"] = "contract-review.v1"
    reviewed_at: datetime

    model_config = {"frozen": True, "extra": "forbid"}

    @field_validator("reviewed_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Contract review time must be timezone-aware.")
        return value


def latest_contract_reviews(reviews: list[ContractReview]) -> list[ContractReview]:
    """Resolve the current append-only decision for each symbol deterministically."""
    latest: dict[str, ContractReview] = {}
    for review in reviews:
        current = latest.get(review.symbol_name)
        if current is None or (review.reviewed_at, review.review_id) > (
            current.reviewed_at,
            current.review_id,
        ):
            latest[review.symbol_name] = review
    return [latest[name] for name in sorted(latest)]


def contract_review_state_hash(reviews: list[ContractReview]) -> str:
    current = [review.model_dump(mode="json") for review in latest_contract_reviews(reviews)]
    encoded = json.dumps(
        current,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class DomainObligation(BaseModel):
    """A predicate over an expression required for a formula to be defined."""

    obligation_id: str
    predicate: DomainPredicateKind
    expression: dict[str, object]
    expression_hash: str
    location: str
    origin: Literal["inferred"] = "inferred"
    status: DomainStatus = "unresolved"
    discharged_by: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    predicate_evaluation: DomainPredicateEvaluation | None = None

    model_config = {"frozen": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_expression_hash(self):
        if self.expression_hash != _expression_dict_hash(self.expression):
            raise ValueError("Domain obligation expression hash does not match its AST.")
        if (
            self.predicate_evaluation is not None
            and self.predicate_evaluation.scope == "sample_assignment"
        ):
            raise ValueError("Pointwise predicate results cannot be stored as obligation proof.")
        if (
            self.predicate_evaluation is not None
            and self.predicate_evaluation.input_hash
            != _predicate_input_hash(
                self.predicate,
                self.expression,
                {},
                evaluator_version=self.predicate_evaluation.evaluator_version,
            )
        ):
            raise ValueError("Domain predicate evaluation does not match its obligation input.")
        return self


class DomainAssumption(BaseModel):
    """A source, user, model, or checker predicate considered by assessment."""

    assumption_id: str = Field(min_length=1, max_length=200)
    predicate: DomainPredicateKind
    expression: dict[str, object]
    expression_hash: str
    origin: Literal[
        "source_reported",
        "user_accepted",
        "ai_proposed",
        "checker_supported",
    ]
    acceptance: Literal["proposed", "accepted", "rejected"]
    accepted_by: str | None = Field(default=None, min_length=1, max_length=200)
    evidence: list[str] = Field(default_factory=list, max_length=50)

    model_config = {"frozen": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_acceptance(self):
        if self.expression_hash != _expression_dict_hash(self.expression):
            raise ValueError("Domain assumption expression hash does not match its AST.")
        if self.origin == "checker_supported" and self.acceptance != "accepted":
            raise ValueError("Checker-supported assumptions must be accepted.")
        if (
            self.origin == "ai_proposed"
            and self.acceptance == "accepted"
            and self.accepted_by is None
        ):
            raise ValueError("An AI-proposed assumption needs a human acceptance record.")
        return self


class DomainAssessment(BaseModel):
    status: DomainStatus
    obligations: list[DomainObligation]
    contradictions: list[tuple[str, ...]] = Field(default_factory=list)

    model_config = {"frozen": True, "extra": "forbid"}


def apply_contract_reviews(
    inferred: list[SymbolContract],
    reviews: list[ContractReview],
    *,
    scope: str,
) -> list[SymbolContract]:
    """Resolve accepted human reviews for trusted internal computation.

    The review records remain the authority and must be persisted separately.
    This helper never accepts review-shaped client data and is not exposed by
    the formula parse endpoint.
    """
    inferred_names = {contract.name for contract in inferred}
    reviewed_names = [review.symbol_name for review in reviews]
    if len(reviewed_names) != len(set(reviewed_names)):
        raise ValueError("Contract reviews must have unique symbol names.")
    unknown = sorted(set(reviewed_names) - inferred_names)
    if unknown:
        raise ValueError(f"Contract review references unknown symbol: {unknown[0]}")
    if any(review.scope != scope for review in reviews):
        raise ValueError("Contract review scope does not match the formula scope.")
    rejected = next((review for review in reviews if review.decision == "rejected"), None)
    if rejected is not None:
        raise ValueError(f"Contract review rejected symbol: {rejected.symbol_name}")
    by_name = {review.symbol_name: review for review in reviews}
    resolved: list[SymbolContract] = []
    for contract in inferred:
        review = by_name.get(contract.name)
        reviewed = review.reviewed_contract if review else None
        if reviewed is None:
            resolved.append(contract)
            continue
        resolved.append(
            contract.model_copy(
                update={
                    "category": reviewed.category,
                    "shape": reviewed.shape,
                    "domain": reviewed.domain,
                    "constraints": reviewed.constraints,
                    "scope": reviewed.scope or contract.scope,
                    "review_required": False,
                }
            )
        )
    return resolved


def collect_compound_subscript_coverage(
    root: AstNode,
) -> tuple[dict[str, set[str]], set[str]]:
    """Collect compound subscript names per base symbol and bare occurrences outside subscripts.

    Returns ``(subscripts_by_base, bare_bases)`` where:
    - ``subscripts_by_base["d"] == {"d_k", "d_v"}`` for a formula using ``d_k`` and ``d_v``.
    - ``bare_bases`` holds symbols that also appear standalone outside a compound subscript
      (so partial coverage like ``d + 1/sqrt(d_k)`` always stays fail-closed on bare ``d``).
    """
    subscripts_by_base: dict[str, set[str]] = {}
    bare_bases: set[str] = set()

    def walk(node: AstNode, *, in_subscript_index: bool = False) -> None:
        if node.kind == "subscript" and len(node.children) == 2:
            joined = compound_subscript_name(node)
            if joined is not None:
                base = node.children[0]
                while base.kind == "style" and len(base.children) == 1:
                    base = base.children[0]
                if base.kind == "symbol" and base.value:
                    subscripts_by_base.setdefault(base.value, set()).add(joined)
                    walk(node.children[1], in_subscript_index=True)
                    return
        if node.kind == "symbol" and node.value and not in_subscript_index:
            bare_bases.add(node.value)
            return
        if node.kind == "call" and node.children:
            fn = node.children[0]
            if fn.kind == "subscript" and compound_subscript_name(fn) is not None:
                walk(fn, in_subscript_index=False)
            elif fn.kind == "symbol" and fn.value:
                bare_bases.add(fn.value)
            else:
                walk(fn, in_subscript_index=False)
            for arg in node.children[1:]:
                walk(arg, in_subscript_index=False)
            return
        for child in node.children:
            walk(child, in_subscript_index=in_subscript_index)

    walk(root)
    return subscripts_by_base, bare_bases


def resolve_contracts_with_reviews(
    parsed: ParsedFormula,
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
    section_id: str | None = None,
    extraction_confidence: float = 1.0,
) -> list[SymbolContract]:
    """Infer contracts and apply reviews for both base symbols and compound subscripts (``d_k``).

    Fail-closed guarantees:
    - Rejected or out-of-scope reviews still raise ``ValueError`` (matching
      ``apply_contract_reviews``).
    - Base symbol placeholders (e.g. ``d: vector('?')``) are elided ONLY when 100% of occurrences
      of ``d`` in the formula are inside reviewed compound subscripts (e.g. ``d_k``, ``d_v``).
    - If ``d`` ALSO appears bare (``d + 1/sqrt(d_k)``), bare ``d`` is reset to ``unknown`` so it
      cannot bypass review or spuriously trigger vector-broadcast errors.
    """
    inferred = infer_contracts(
        parsed,
        section_id=section_id,
        extraction_confidence=extraction_confidence,
    )
    if not reviews:
        return inferred

    inferred_names = {c.name for c in inferred}
    subscripts_by_base, bare_bases = collect_compound_subscript_coverage(parsed.root)
    all_compound_names = {name for names in subscripts_by_base.values() for name in names}

    direct_applicable = [r for r in reviews if r.symbol_name in inferred_names]
    compound_applicable = [
        r
        for r in reviews
        if r.symbol_name in all_compound_names and r.symbol_name not in inferred_names
    ]

    effective_scope = scope or ""
    if compound_applicable:
        if any(r.scope != effective_scope for r in compound_applicable):
            raise ValueError("Contract review scope does not match the formula scope.")
        rejected_compound = next(
            (r for r in compound_applicable if r.decision == "rejected"), None,
        )
        if rejected_compound is not None:
            raise ValueError(f"Contract review rejected symbol: {rejected_compound.symbol_name}")

    resolved = (
        apply_contract_reviews(inferred, direct_applicable, scope=effective_scope)
        if direct_applicable
        else list(inferred)
    )
    if not compound_applicable:
        return resolved

    accepted_compound: dict[str, ContractReview] = {}
    for review in latest_contract_reviews(compound_applicable):
        if review.decision == "accepted" and review.reviewed_contract is not None:
            accepted_compound[review.symbol_name] = review

    directly_reviewed_names = {r.symbol_name for r in direct_applicable}
    filtered: list[SymbolContract] = []
    for contract in resolved:
        base_subs = subscripts_by_base.get(contract.name)
        if (
            base_subs
            and contract.name not in directly_reviewed_names
            and base_subs.issubset(accepted_compound)
        ):
            if contract.name in bare_bases:
                # Bare symbol still unreviewed: do not inherit vector type from reviewed d_k.
                filtered.append(
                    contract.model_copy(
                        update={"category": "unknown", "shape": None, "review_required": True}
                    )
                )
            # Otherwise every occurrence of base is covered by reviewed compound subscripts.
            continue
        filtered.append(contract)

    for cname in sorted(accepted_compound):
        rev = accepted_compound[cname]
        rc = rev.reviewed_contract
        assert rc is not None
        filtered.append(
            SymbolContract(
                name=cname,
                category=rc.category,
                shape=rc.shape,
                domain=rc.domain,
                constraints=rc.constraints,
                scope=rc.scope or section_id,
                inference_confidence=1.0,
                review_required=False,
            )
        )
    return filtered


# ── Validation result types ──────────────────────────────────────


@dataclass(frozen=True)
class ShapeError:
    """Raised when tensor dimensions are incompatible."""

    message: str
    node_path: str
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class ShadowWarning:
    """Raised when the same symbol name has conflicting contracts."""

    symbol: str
    section_a: str | None
    section_b: str | None
    contract_a: SymbolContract
    contract_b: SymbolContract
    reason: str


# ── Inference ────────────────────────────────────────────────────


def infer_contracts(
    formula: ParsedFormula,
    *,
    section_id: str | None = None,
    extraction_confidence: float = 1.0,
) -> list[SymbolContract]:
    """Convert a formula's ``ParsedSymbol`` list into typed contracts.

    Symbols classified as ``function`` or ``distribution`` are assigned
    ``shape=None`` (not applicable).  Scalars get shape ``()``, vectors get a
    single unknown dimension, matrices two, and tensors three. Explicit
    ``x \\in \\mathbb{R}^{...}`` clauses refine inferred domain and shape hints
    without impersonating a human ``ContractReview``.
    """
    domain_hints = _extract_domain_clause_hints(formula.root)
    contracts: list[SymbolContract] = []
    for sym in formula.symbols:
        hint = domain_hints.get(sym.name)
        category: InferredCategory = hint[0] if hint is not None else sym.category
        shape = hint[1] if hint is not None else _infer_shape(sym)
        domain = hint[2] if hint is not None else _infer_domain(sym)
        confidence = _compute_confidence(sym, extraction_confidence)
        contracts.append(
            SymbolContract(
                name=sym.name,
                category=category,
                shape=shape,
                domain=domain,
                constraints=[],
                scope=section_id,
                inference_confidence=confidence,
                review_required=confidence < CONFIDENCE_THRESHOLD,
            )
        )
    return contracts


_DOMAIN_SPACE_MAP: dict[str, SymbolDomain] = {
    "R": "real",
    "Z": "integer",
    "C": "complex",
    "N": "positive",
}


def _render_dim_expr(node: AstNode) -> int | str:
    if node.kind == "number" and node.value and node.value.isdigit():
        return int(node.value)
    if node.kind == "symbol" and node.value:
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _render_dim_expr(node.children[0])
    if node.kind == "subscript" and len(node.children) == 2:
        return f"{_render_dim_expr(node.children[0])}_{_render_dim_expr(node.children[1])}"
    if node.kind == "power" and len(node.children) == 2:
        return f"{_render_dim_expr(node.children[0])}^{_render_dim_expr(node.children[1])}"
    if node.kind == "add" and node.children:
        return "+".join(str(_render_dim_expr(c)) for c in node.children)
    if node.kind == "multiply" and node.children:
        return "*".join(str(_render_dim_expr(c)) for c in node.children)
    return "?"


def _domain_space_hint(
    rhs: AstNode,
) -> tuple[InferredCategory, tuple[int | str, ...], SymbolDomain] | None:
    if (
        rhs.kind == "symbol"
        and rhs.attribute("style") == "blackboard"
        and rhs.value in _DOMAIN_SPACE_MAP
    ):
        return ("scalar", (), _DOMAIN_SPACE_MAP[rhs.value])
    if rhs.kind == "power" and len(rhs.children) == 2:
        base_hint = _domain_space_hint(rhs.children[0])
        if base_hint is None:
            return None
        exp = rhs.children[1]
        dims = (
            tuple(_render_dim_expr(c) for c in exp.children)
            if exp.kind == "multiply" and exp.value == "times" and exp.children
            else (_render_dim_expr(exp),)
        )
        category: InferredCategory = (
            "vector" if len(dims) == 1 else "matrix" if len(dims) == 2 else "tensor"
        )
        return (category, dims, base_hint[2])
    if rhs.kind == "subscript" and len(rhs.children) == 2:
        base_hint = _domain_space_hint(rhs.children[0])
        if base_hint is not None:
            return (base_hint[0], base_hint[1], "positive")
    return None


def _domain_target_name(lhs: AstNode) -> str | None:
    if lhs.kind == "equals" and lhs.children:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "symbol":
        return lhs.value
    if lhs.kind == "style" and len(lhs.children) == 1:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "subscript" and lhs.children:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "accent" and lhs.value and len(lhs.children) == 1:
        inner = _domain_target_name(lhs.children[0])
        return f"{lhs.value}({inner})" if inner else None
    return None


def _extract_domain_clause_hints(
    root: AstNode,
) -> dict[str, tuple[InferredCategory, tuple[int | str, ...], SymbolDomain]]:
    hints: dict[str, tuple[InferredCategory, tuple[int | str, ...], SymbolDomain]] = {}

    def walk(node: AstNode) -> None:
        if node.kind == "relation" and node.value == "in" and len(node.children) == 2:
            target = _domain_target_name(node.children[0])
            parsed = _domain_space_hint(node.children[1])
            if target and parsed is not None and target not in hints:
                hints[target] = parsed
            return
        if node.kind == "sequence":
            for child in node.children:
                walk(child)

    walk(root)
    return hints


def _infer_shape(sym: ParsedSymbol) -> tuple[int | str, ...] | None:
    if sym.category in {"function", "distribution", "unknown"}:
        return None
    if sym.category in {"scalar", "index"}:
        return ()
    index_count = len(sym.indices)
    inferred_rank = {
        "vector": 1,
        "matrix": 2,
        "tensor": max(3, index_count),
    }[sym.category]
    return tuple("?" for _ in range(max(inferred_rank, index_count)))


def _infer_domain(sym: ParsedSymbol) -> SymbolDomain:
    if sym.category in {"function", "distribution"}:
        return "real"
    return "real"


def _compute_confidence(sym: ParsedSymbol, extraction_confidence: float) -> float:
    base = extraction_confidence
    # Unknown category has no structural evidence — always low confidence.
    if sym.category == "unknown":
        return min(base, CONFIDENCE_THRESHOLD - 0.1)
    # Style annotations increase confidence.
    if sym.style is not None:
        base = min(base + 0.1, 1.0)
    # Index-only symbols are high confidence since they are structurally determined.
    if sym.category == "index":
        return min(base + 0.1, 1.0)
    # Functions detected via \operatorname or known commands are high confidence.
    if sym.category in {"function", "distribution"}:
        return min(base + 0.05, 1.0)
    return base


# ── Shape compatibility ─────────────────────────────────────────


def check_shape_compatibility(
    contracts: list[SymbolContract],
    formula: ParsedFormula,
) -> list[ShapeError]:
    """Return shape errors without permitting implicit broadcasting."""
    _, errors = infer_expression_shape(contracts, formula)
    return errors


def infer_expression_shape(
    contracts: list[SymbolContract],
    formula: ParsedFormula,
) -> tuple[tuple[int | str, ...] | None, list[ShapeError]]:
    """Infer the root shape using ordered tensor contraction for multiplication."""
    contract_map = {c.name: c for c in contracts}
    errors: list[ShapeError] = []
    shape = _infer_node_shape(formula.root, contract_map, errors, path="root")
    return (None if errors else shape), errors


_SHAPE_PRESERVING_FUNCTIONS = frozenset(
    {
        "sqrt",
        "exp",
        "log",
        "ln",
        "sin",
        "cos",
        "tan",
        "sinh",
        "cosh",
        "tanh",
        "abs",
        "floor",
        "ceil",
        "round",
        "softmax",
    }
)


def _is_zero_literal(node: AstNode) -> bool:
    if node.kind == "style" and len(node.children) == 1:
        return _is_zero_literal(node.children[0])
    if node.kind == "negate" and len(node.children) == 1:
        return _is_zero_literal(node.children[0])
    if node.kind == "number" and node.value is not None:
        try:
            return Fraction(node.value) == 0
        except (ValueError, ZeroDivisionError):
            return False
    return False


def _root_symbol_name(node: AstNode) -> str | None:
    if node.kind == "symbol":
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _root_symbol_name(node.children[0])
    if node.kind in {"power", "subscript"} and node.children:
        return _root_symbol_name(node.children[0])
    return None


def _infer_node_shape(
    node: AstNode,
    contracts: dict[str, SymbolContract],
    errors: list[ShapeError],
    path: str,
) -> tuple[int | str, ...] | None:
    if node.kind == "symbol" and node.value:
        c = contracts.get(node.value)
        return c.shape if c else None
    if node.kind == "number":
        return ()
    if node.kind == "subscript" and node.children:
        joined = compound_subscript_name(node)
        if joined and joined in contracts:
            return contracts[joined].shape
        base = node.children[0]
        while base.kind == "style" and len(base.children) == 1:
            base = base.children[0]
        if base.kind == "power":
            base_shape = _infer_node_shape(base, contracts, errors, f"{path}.base")
            base_name = _root_symbol_name(base)
            c = contracts.get(base_name) if base_name else None
        else:
            c = contracts.get(base.value) if base.kind == "symbol" and base.value else None
            base_shape = c.shape if c else None
        if base_shape is None:
            return None
        index_count = _index_count(node.children[1]) if len(node.children) > 1 else 0
        # ponytail: 1-indexed matrix preserves (rows, cols) family/head shape (e.g. Q_j, W_j^Q),
        # ceiling: row-slice notation A_i on 2D matrices needs explicit rank-1 annotation,
        # upgrade: explicit slice-mode annotation in ContractReview.
        if c is not None and c.category == "matrix" and index_count == 1:
            return base_shape
        return (
            base_shape[:-index_count]
            if index_count and len(base_shape) >= index_count
            else base_shape
        )
    if node.kind == "style" and node.children:
        return _infer_node_shape(node.children[0], contracts, errors, f"{path}.style")
    if node.kind == "negate" and node.children:
        return _infer_node_shape(node.children[0], contracts, errors, f"{path}.negate")
    if node.kind == "call" and node.children:
        fn = node.children[0]
        unwrapped_fn = fn
        while unwrapped_fn.kind == "style" and len(unwrapped_fn.children) == 1:
            unwrapped_fn = unwrapped_fn.children[0]
        arg_shapes = [
            _infer_node_shape(arg, contracts, errors, f"{path}.call[{index}]")
            for index, arg in enumerate(node.children[1:], start=1)
        ]
        if (
            unwrapped_fn.kind == "symbol"
            and unwrapped_fn.value in _SHAPE_PRESERVING_FUNCTIONS
            and arg_shapes
        ):
            return arg_shapes[0]
        # Contract-aware implicit multiplication shape inference: a(a - 1), A(B + C), T_d(x - y).
        if len(arg_shapes) == 1:
            fn_name: str | None = None
            if unwrapped_fn.kind == "symbol" and unwrapped_fn.value:
                fn_name = unwrapped_fn.value
            elif unwrapped_fn.kind == "subscript":
                fn_name = compound_subscript_name(unwrapped_fn)
            fn_contract = contracts.get(fn_name) if fn_name else None
            if fn_contract is None and unwrapped_fn.kind == "subscript":
                base_name = _root_symbol_name(unwrapped_fn)
                fn_contract = contracts.get(base_name) if base_name else None
            if fn_contract is not None and fn_contract.category in {"scalar", "index"}:
                return arg_shapes[0]
            if (
                fn_contract is not None
                and fn_contract.category in {"vector", "matrix", "tensor"}
                and fn_contract.shape is not None
            ):
                return _contract_shapes(
                    fn_contract.shape,
                    arg_shapes[0],
                    fn,
                    node.children[1],
                    errors,
                    f"{path}.call_mul",
                )
        return None
    if node.kind == "multiply":
        child_shapes = [
            _infer_node_shape(child, contracts, errors, f"{path}.multiply[{index}]")
            for index, child in enumerate(node.children)
        ]
        if not child_shapes:
            return None
        result = child_shapes[0]
        for index, next_shape in enumerate(child_shapes[1:], start=1):
            result = _contract_shapes(
                result,
                next_shape,
                node.children[index - 1],
                node.children[index],
                errors,
                f"{path}.multiply[{index - 1}:{index}]",
            )
        return result

    if node.kind == "add":
        shapes = [
            _infer_node_shape(child, contracts, errors, f"{path}.add[{index}]")
            for index, child in enumerate(node.children)
        ]
        known = [(i, s) for i, s in enumerate(shapes) if s is not None]
        if known:
            base_index, base_shape = known[0]
            for other_index, other_shape in known[1:]:
                if _shapes_compatible(base_shape, other_shape):
                    continue
                names = _child_symbol_names(node.children[base_index], node.children[other_index])
                errors.append(
                    ShapeError(
                        message=f"No implicit broadcasting: {base_shape} + {other_shape}",
                        node_path=f"{path}.add[{base_index}:{other_index}]",
                        symbols=names,
                    )
                )
            return base_shape
        return None

    if node.kind == "divide" and len(node.children) == 2:
        numerator = _infer_node_shape(node.children[0], contracts, errors, f"{path}.numerator")
        denominator = _infer_node_shape(node.children[1], contracts, errors, f"{path}.denominator")
        if denominator is not None and not _is_scalar(denominator):
            errors.append(
                ShapeError(
                    message="Division denominator must be scalar.",
                    node_path=f"{path}.denominator",
                    symbols=_child_symbol_names(node.children[1]),
                )
            )
        return numerator

    if node.kind == "power" and len(node.children) == 2:
        base = _infer_node_shape(node.children[0], contracts, errors, f"{path}.base")
        if node.attribute("operation") == "transpose" and base is not None and len(base) >= 2:
            return (*base[:-2], base[-1], base[-2])
        return base

    if node.kind == "equals" and len(node.children) == 2:
        left = _infer_node_shape(node.children[0], contracts, errors, f"{path}.left")
        right = _infer_node_shape(node.children[1], contracts, errors, f"{path}.right")
        if left is not None and right is not None and not _shapes_compatible(left, right):
            if _is_zero_literal(node.children[1]):
                return left
            if _is_zero_literal(node.children[0]):
                return right
            errors.append(
                ShapeError(
                    message=f"Equality shape mismatch: {left} vs {right}",
                    node_path=path,
                    symbols=_child_symbol_names(*node.children),
                )
            )
        return left

    if node.kind == "piecewise":
        branch_shapes: list[tuple[int, tuple[int | str, ...]]] = []
        for index, branch in enumerate(node.children):
            if branch.kind != "case" or len(branch.children) != 2:
                continue
            val_shape = _infer_node_shape(
                branch.children[0], contracts, errors, f"{path}.case[{index}].value",
            )
            _infer_node_shape(
                branch.children[1], contracts, errors, f"{path}.case[{index}].condition",
            )
            if val_shape is not None:
                branch_shapes.append((index, val_shape))
        if branch_shapes:
            base_index, base_shape = branch_shapes[0]
            for other_index, other_shape in branch_shapes[1:]:
                if _shapes_compatible(base_shape, other_shape):
                    continue
                errors.append(
                    ShapeError(
                        message=(
                            f"Piecewise branch shape mismatch: {base_shape} vs {other_shape}"
                        ),
                        node_path=f"{path}.case[{base_index}:{other_index}]",
                        symbols=_child_symbol_names(
                            node.children[base_index].children[0],
                            node.children[other_index].children[0],
                        ),
                    )
                )
            return base_shape
        return None

    for index, child in enumerate(node.children):
        _infer_node_shape(child, contracts, errors, f"{path}[{index}]")
    return None


def _contract_shapes(
    left: tuple[int | str, ...] | None,
    right: tuple[int | str, ...] | None,
    left_node: AstNode,
    right_node: AstNode,
    errors: list[ShapeError],
    path: str,
) -> tuple[int | str, ...] | None:
    if left is None or right is None:
        return None
    if _is_scalar(left):
        return right
    if _is_scalar(right):
        return left
    inner_left, inner_right = left[-1], right[0]
    if not _dimensions_compatible(inner_left, inner_right):
        errors.append(
            ShapeError(
                message=f"Inner dimension mismatch: {inner_left} vs {inner_right}",
                node_path=path,
                symbols=_child_symbol_names(left_node, right_node),
            )
        )
        # Propagate outer contracted shape so outer operations (e.g. `A B + c`) still report
        # incompatible broadcasting/addition errors instead of stopping at the first inner error.
        return (*left[:-1], *right[1:])
    return (*left[:-1], *right[1:])


def _dimensions_compatible(left: int | str, right: int | str) -> bool:
    return left == "?" or right == "?" or left == right


def _shapes_compatible(left: tuple[int | str, ...], right: tuple[int | str, ...]) -> bool:
    return len(left) == len(right) and all(
        _dimensions_compatible(left_dim, right_dim)
        for left_dim, right_dim in zip(left, right, strict=True)
    )


def _index_count(node: AstNode) -> int:
    return len(node.children) if node.kind == "sequence" else 1


def _is_scalar(shape: tuple[int | str, ...]) -> bool:
    return len(shape) == 0


def _child_symbol_names(*nodes: AstNode) -> tuple[str, ...]:
    names: list[str] = []
    for n in nodes:
        if n.kind == "symbol" and n.value:
            names.append(n.value)
        elif n.kind == "subscript" and n.children and n.children[0].kind == "symbol":
            names.append(n.children[0].value or "?")
        elif n.kind == "style" and n.children:
            names.extend(_child_symbol_names(n.children[0]))
    return tuple(names)


# ── Domain obligations ───────────────────────────────────────────


def infer_domain_obligations(
    contracts: list[SymbolContract],
    formula: ParsedFormula,
) -> list[DomainObligation]:
    """Infer whole-expression definedness predicates without discharging them."""
    contract_map = {contract.name: contract for contract in contracts}
    obligations: list[DomainObligation] = []

    def walk(node: AstNode, path: str) -> None:
        if node.kind == "divide" and len(node.children) == 2:
            obligations.append(
                _domain_obligation("nonzero", node.children[1], f"{path}.denominator")
            )
        if node.kind == "call" and node.children:
            function = node.children[0]
            function_name = function.value if function.kind == "symbol" else None
            arguments = node.children[1:]
            if function_name == "log" and len(arguments) in {1, 2}:
                argument = arguments[0]
                domain = _expression_domain(argument, contract_map)
                predicate: DomainPredicateKind = "nonzero" if domain == "complex" else "positive"
                obligations.append(_domain_obligation(predicate, argument, f"{path}.log_argument"))
                if len(arguments) == 2:
                    base = arguments[1]
                    base_domain = _expression_domain(base, contract_map)
                    base_predicate: DomainPredicateKind = (
                        "nonzero" if base_domain == "complex" else "positive"
                    )
                    obligations.append(
                        _domain_obligation(
                            base_predicate, base, f"{path}.log_base_positive"
                        )
                    )
                    obligations.append(
                        _domain_obligation("not_one", base, f"{path}.log_base_not_one")
                    )
            elif function_name == "sqrt" and len(arguments) == 1:
                argument = arguments[0]
                domain = _expression_domain(argument, contract_map)
                if domain != "complex":
                    obligations.append(
                        _domain_obligation("non_negative", argument, f"{path}.sqrt_argument")
                    )
        for index, child in enumerate(node.children):
            walk(child, f"{path}.{node.kind}[{index}]")

    walk(formula.root, "root")
    unique = {obligation.obligation_id: obligation for obligation in obligations}
    return [unique[key] for key in sorted(unique)]


def domain_assumption(
    *,
    assumption_id: str,
    predicate: DomainPredicateKind,
    expression: AstNode,
    origin: Literal[
        "source_reported",
        "user_accepted",
        "ai_proposed",
        "checker_supported",
    ],
    acceptance: Literal["proposed", "accepted", "rejected"],
    accepted_by: str | None = None,
    evidence: list[str] | None = None,
) -> DomainAssumption:
    """Build a stable assumption record from an AST expression."""
    expression_dict, expression_hash = _expression_identity(expression)
    return DomainAssumption(
        assumption_id=assumption_id,
        predicate=predicate,
        expression=expression_dict,
        expression_hash=expression_hash,
        origin=origin,
        acceptance=acceptance,
        accepted_by=accepted_by,
        evidence=evidence or [],
    )


def assess_domain_obligations(
    obligations: list[DomainObligation],
    assumptions: list[DomainAssumption] | None = None,
) -> DomainAssessment:
    """Assess obligations while preserving conditional and contradictory states."""
    considered = [
        assumption for assumption in (assumptions or []) if assumption.acceptance == "accepted"
    ]
    contradictions = _domain_contradictions(considered)
    contradiction_ids = {item for pair in contradictions for item in pair}
    assessed: list[DomainObligation] = []
    for obligation in obligations:
        matching = [
            assumption
            for assumption in considered
            if assumption.expression_hash == obligation.expression_hash
            and _predicate_implies(assumption.predicate, obligation.predicate)
        ]
        conflicting = [
            assumption.assumption_id
            for assumption in considered
            if assumption.expression_hash == obligation.expression_hash
            and assumption.assumption_id in contradiction_ids
        ]
        if conflicting:
            assessed.append(
                obligation.model_copy(
                    update={
                        "status": "contradictory",
                        "conditions": sorted(conflicting),
                    }
                )
            )
            continue
        evaluation = obligation.predicate_evaluation
        if (
            evaluation is not None
            and evaluation.outcome == "true"
            and evaluation.scope == "exact_constant"
        ):
            assessed.append(
                obligation.model_copy(
                    update={
                        "status": "discharged",
                        "discharged_by": [evaluation.evaluation_id],
                    }
                )
            )
            continue
        checker_ids = sorted(
            assumption.assumption_id
            for assumption in matching
            if assumption.origin == "checker_supported"
        )
        conditional_ids = sorted(
            assumption.assumption_id
            for assumption in matching
            if assumption.origin != "checker_supported"
        )
        if checker_ids:
            assessed.append(
                obligation.model_copy(
                    update={
                        "status": "discharged",
                        "discharged_by": checker_ids,
                    }
                )
            )
        elif conditional_ids:
            assessed.append(
                obligation.model_copy(
                    update={
                        "status": "conditional",
                        "conditions": conditional_ids,
                    }
                )
            )
        else:
            assessed.append(obligation)

    if contradictions:
        status: DomainStatus = "contradictory"
    elif any(item.status == "unsupported" for item in assessed):
        status = "unsupported"
    elif any(item.status == "unresolved" for item in assessed):
        status = "unresolved"
    elif any(item.status == "conditional" for item in assessed):
        status = "conditional"
    else:
        status = "discharged"
    return DomainAssessment(
        status=status,
        obligations=assessed,
        contradictions=contradictions,
    )


def _domain_obligation(
    predicate: DomainPredicateKind,
    expression: AstNode,
    location: str,
) -> DomainObligation:
    expression_dict, expression_hash = _expression_identity(expression)
    obligation_id = hashlib.sha256(
        f"domain-obligation.v1:{predicate}:{expression_hash}:{location}".encode()
    ).hexdigest()
    evaluation = evaluate_domain_predicate(predicate, expression)
    exact_pass = evaluation.outcome == "true" and evaluation.scope == "exact_constant"
    status: DomainStatus = (
        "discharged"
        if exact_pass
        else "unsupported"
        if evaluation.outcome == "unsupported"
        else "unresolved"
    )
    return DomainObligation(
        obligation_id=obligation_id,
        predicate=predicate,
        expression=expression_dict,
        expression_hash=expression_hash,
        location=location,
        status=status,
        discharged_by=[evaluation.evaluation_id] if exact_pass else [],
        predicate_evaluation=evaluation,
    )


class _UnknownPredicateInput(Exception):
    pass


class _UnsupportedPredicateInput(Exception):
    pass


class _InvalidPredicateInput(Exception):
    pass


def evaluate_domain_predicate(
    predicate: DomainPredicateKind,
    expression: AstNode,
    *,
    bindings: Mapping[str, int | str] | None = None,
) -> DomainPredicateEvaluation:
    """Evaluate exact numeric expressions or find pointwise counterexamples.

    A true result with a sample assignment is diagnostic only and never
    discharges an obligation. Unbound symbols remain unknown.
    """
    normalized_bindings: dict[str, Fraction] = {}
    binding_text: dict[str, str] = {}
    invalid_bindings = False
    if bindings is not None:
        if not isinstance(bindings, Mapping):
            invalid_bindings = True
        else:
            for name, value in bindings.items():
                if (
                    type(name) is not str
                    or not name.strip()
                    or len(name) > 200
                    or type(value) not in (int, str)
                    or len(str(value)) > _MAX_DOMAIN_LITERAL_CHARS
                ):
                    invalid_bindings = True
                    break
                try:
                    number = Fraction(str(value))
                except (ValueError, ZeroDivisionError):
                    invalid_bindings = True
                    break
                if not _fraction_within_limits(number):
                    invalid_bindings = True
                    break
                normalized_bindings[name] = number
                binding_text[name] = _fraction_text(number)
    input_bindings: dict[str, str] = (
        {"invalid_bindings": "true"}
        if invalid_bindings
        else {key: binding_text[key] for key in sorted(binding_text)}
    )
    expression_dict = expression.to_dict()
    input_hash = _predicate_input_hash(predicate, expression_dict, input_bindings)
    sample_scope = bool(binding_text) or invalid_bindings
    scope: Literal[
        "exact_constant", "sample_assignment", "unresolved_expression", "unsupported_expression",
    ] = "sample_assignment" if sample_scope else "exact_constant"

    if invalid_bindings:
        return _make_predicate_evaluation(
            input_hash, outcome="error", scope=scope, witness=None
        )
    try:
        value = _evaluate_domain_expression(expression, normalized_bindings)
        _check_fraction(value)
    except _UnknownPredicateInput:
        return _make_predicate_evaluation(
            input_hash,
            outcome="unknown",
            scope="sample_assignment" if sample_scope else "unresolved_expression",
            witness=None,
        )
    except _UnsupportedPredicateInput:
        return _make_predicate_evaluation(
            input_hash,
            outcome="unsupported",
            scope="unsupported_expression",
            witness=None,
        )
    except (ArithmeticError, _InvalidPredicateInput):
        return _make_predicate_evaluation(
            input_hash, outcome="error", scope=scope, witness=None
        )

    is_true = {
        "nonzero": value != 0,
        "zero": value == 0,
        "positive": value > 0,
        "negative": value < 0,
        "non_negative": value >= 0,
        "non_positive": value <= 0,
        "not_one": value != 1,
    }[predicate]
    witness: dict[str, object] = {"value": _fraction_text(value)}
    if sample_scope:
        witness["bindings"] = binding_text
    return _make_predicate_evaluation(
        input_hash,
        outcome="true" if is_true else "false",
        scope=scope,
        witness=witness,
    )


def _evaluate_domain_expression(
    node: AstNode,
    bindings: Mapping[str, Fraction],
) -> Fraction:
    if node.kind == "number" and node.value is not None:
        if len(node.value) > _MAX_DOMAIN_LITERAL_CHARS:
            raise _UnsupportedPredicateInput
        try:
            value = Fraction(node.value)
        except (ValueError, ZeroDivisionError) as exc:
            raise _UnsupportedPredicateInput from exc
        _check_fraction(value)
        return value
    if node.kind == "symbol" and node.value:
        if node.value not in bindings:
            raise _UnknownPredicateInput
        return bindings[node.value]
    if node.kind == "style" and len(node.children) == 1:
        return _evaluate_domain_expression(node.children[0], bindings)
    if node.kind == "negate" and len(node.children) == 1:
        return -_evaluate_domain_expression(node.children[0], bindings)
    if node.kind in {"add", "multiply"} and len(node.children) >= 2:
        values = [_evaluate_domain_expression(child, bindings) for child in node.children]
        value = Fraction(0 if node.kind == "add" else 1)
        for item in values:
            value = value + item if node.kind == "add" else value * item
            _check_fraction(value)
        return value
    if node.kind == "divide" and len(node.children) == 2:
        numerator = _evaluate_domain_expression(node.children[0], bindings)
        denominator = _evaluate_domain_expression(node.children[1], bindings)
        if denominator == 0:
            raise _InvalidPredicateInput
        value = numerator / denominator
        _check_fraction(value)
        return value
    if node.kind == "power" and len(node.children) == 2:
        base = _evaluate_domain_expression(node.children[0], bindings)
        exponent = _evaluate_domain_expression(node.children[1], bindings)
        if (
            exponent.denominator != 1
            or abs(exponent.numerator) > _MAX_DOMAIN_INTEGER_EXPONENT
            or (base == 0 and exponent < 0)
            or (base == 0 and exponent == 0)
        ):
            raise _UnsupportedPredicateInput
        value = base ** exponent.numerator
        _check_fraction(value)
        return value
    raise _UnsupportedPredicateInput


def _check_fraction(value: Fraction) -> None:
    if not _fraction_within_limits(value):
        raise _UnsupportedPredicateInput


def _fraction_within_limits(value: Fraction) -> bool:
    return (
        value.numerator.bit_length() <= _MAX_DOMAIN_INTEGER_BITS
        and value.denominator.bit_length() <= _MAX_DOMAIN_INTEGER_BITS
    )


def _fraction_text(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def _predicate_input_hash(
    predicate: DomainPredicateKind,
    expression: dict[str, object],
    bindings: dict[str, str],
    *,
    evaluator_version: DomainPredicateEvaluatorVersion = DOMAIN_PREDICATE_EVALUATOR_VERSION,
) -> str:
    payload = {
        "evaluator_version": evaluator_version,
        "predicate": predicate,
        "expression": expression,
        "bindings": bindings,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        .encode("utf-8")
    ).hexdigest()


def _make_predicate_evaluation(
    input_hash: str,
    *,
    outcome: Literal["true", "false", "unknown", "unsupported", "timeout", "error"],
    scope: Literal[
        "exact_constant", "sample_assignment", "unresolved_expression", "unsupported_expression",
    ],
    witness: dict[str, object] | None,
    evaluator_version: DomainPredicateEvaluatorVersion = DOMAIN_PREDICATE_EVALUATOR_VERSION,
) -> DomainPredicateEvaluation:
    identity = {
        "evaluator_version": evaluator_version,
        "input_hash": input_hash,
        "outcome": outcome,
        "scope": scope,
        "witness": witness,
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        .encode("utf-8")
    ).hexdigest()
    return DomainPredicateEvaluation(
        evaluation_id=f"dpe_{digest[:32]}",
        evaluator_version=evaluator_version,
        input_hash=input_hash,
        outcome=outcome,
        scope=scope,
        witness=witness,
    )


def _expression_identity(expression: AstNode) -> tuple[dict[str, object], str]:
    expression_dict = expression.to_dict()
    return expression_dict, _expression_dict_hash(expression_dict)


def _expression_dict_hash(expression: dict[str, object]) -> str:
    serialized = json.dumps(expression, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def _expression_domain(
    expression: AstNode,
    contracts: dict[str, SymbolContract],
) -> SymbolDomain:
    names = _all_symbol_names(expression)
    return (
        "complex"
        if any(contracts[name].domain == "complex" for name in names if name in contracts)
        else "real"
    )


def _all_symbol_names(node: AstNode) -> set[str]:
    names = {node.value} if node.kind == "symbol" and node.value else set()
    for child in node.children:
        names.update(_all_symbol_names(child))
    return names


def _predicate_implies(
    actual: DomainPredicateKind,
    required: DomainPredicateKind,
) -> bool:
    if actual == required:
        return True
    implications = {
        "positive": {"nonzero", "non_negative"},
        "negative": {"nonzero", "non_positive"},
        "zero": {"non_negative", "non_positive"},
    }
    return required in implications.get(actual, set())


def _domain_contradictions(
    assumptions: list[DomainAssumption],
) -> list[tuple[str, ...]]:
    contradictions: list[tuple[str, ...]] = []
    incompatible = {
        frozenset(("positive", "negative")),
        frozenset(("positive", "non_positive")),
        frozenset(("negative", "non_negative")),
        frozenset(("zero", "nonzero")),
        frozenset(("zero", "positive")),
        frozenset(("zero", "negative")),
    }
    for index, left in enumerate(assumptions):
        for right in assumptions[index + 1 :]:
            if left.expression_hash != right.expression_hash:
                continue
            if frozenset((left.predicate, right.predicate)) in incompatible:
                contradictions.append(
                    tuple(
                        sorted(
                            (
                                left.assumption_id,
                                right.assumption_id,
                            )
                        )
                        )
                    )
    by_expression: dict[str, dict[DomainPredicateKind, list[str]]] = {}
    for assumption in assumptions:
        by_expression.setdefault(assumption.expression_hash, {}).setdefault(
            assumption.predicate, []
        ).append(assumption.assumption_id)
    # These three predicates have pairwise intersections but no shared value:
    # non-negative ∩ non-positive is {0}, which conflicts with nonzero.
    for predicates in by_expression.values():
        if all(predicates.get(kind) for kind in ("non_negative", "non_positive", "nonzero")):
            contradictions.append(tuple(sorted(
                min(predicates[kind])
                for kind in ("non_negative", "non_positive", "nonzero")
            )))
    return sorted(set(contradictions))


# ── Symbol shadowing ─────────────────────────────────────────────


def detect_symbol_shadowing(
    contract_groups: dict[str | None, list[SymbolContract]],
) -> list[ShadowWarning]:
    """Compare contracts across sections and flag the same name with different types.

    ``contract_groups`` maps ``section_id`` (or ``None`` for the global scope)
    to the list of contracts inferred from that section.
    """
    by_name: dict[str, list[tuple[str | None, SymbolContract]]] = {}
    for section_id, contracts in contract_groups.items():
        for c in contracts:
            by_name.setdefault(c.name, []).append((section_id, c))

    warnings: list[ShadowWarning] = []
    for name, entries in sorted(by_name.items()):
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                sec_a, c_a = entries[i]
                sec_b, c_b = entries[j]
                reasons: list[str] = []
                if c_a.category != c_b.category:
                    reasons.append(f"category: {c_a.category} vs {c_b.category}")
                if c_a.shape != c_b.shape:
                    reasons.append(f"shape: {c_a.shape} vs {c_b.shape}")
                if c_a.domain != c_b.domain:
                    reasons.append(f"domain: {c_a.domain} vs {c_b.domain}")
                if reasons:
                    warnings.append(
                        ShadowWarning(
                            symbol=name,
                            section_a=sec_a,
                            section_b=sec_b,
                            contract_a=c_a,
                            contract_b=c_b,
                            reason="; ".join(reasons),
                        )
                    )
    return warnings


# ── SymPy assumption mapping & symbolic domain obligation discharge ──


_MAX_CONSTRAINTS_PER_SYMBOL = 32
_MAX_CONSTRAINT_CHARS = 128
_MAX_CONSTRAINT_AST_NODES = 24
_FORBIDDEN_CONSTRAINT_RE = re.compile(r"__|[\n\r;`\"'$]")
_INTERVAL_CONSTRAINT_RE = re.compile(
    r"^\s*(.+?)\s*(?:\\in(?![A-Za-z])|∈)\s*([(\[])\s*([^,\]]+?)\s*,\s*([^)\]]+?)\s*([)\]])\s*$"
)
_RELATION_SPLIT_RE = re.compile(r"(<=|>=|!=|<|>)")


@dataclass
class _ScalarBound:
    """Exact rational interval + excluded-point constraints for one scalar symbol."""

    lower: Fraction | None = None
    lower_strict: bool = False
    upper: Fraction | None = None
    upper_strict: bool = False
    excluded: set[Fraction] = field(default_factory=set)
    is_integer: bool = False

    def tighten_lower(self, value: Fraction, *, strict: bool) -> None:
        if self.lower is None or value > self.lower:
            self.lower = value
            self.lower_strict = strict
        elif value == self.lower and strict:
            self.lower_strict = True

    def tighten_upper(self, value: Fraction, *, strict: bool) -> None:
        if self.upper is None or value < self.upper:
            self.upper = value
            self.upper_strict = strict
        elif value == self.upper and strict:
            self.upper_strict = True

    def finalize(self) -> None:
        if self.lower is not None and not self.lower_strict and self.lower in self.excluded:
            self.lower_strict = True
        if self.upper is not None and not self.upper_strict and self.upper in self.excluded:
            self.upper_strict = True
        if self.is_integer:
            if self.lower is not None:
                if self.lower.denominator == 1:
                    if self.lower_strict:
                        self.lower = Fraction(self.lower.numerator + 1)
                        self.lower_strict = False
                else:
                    # ceil(lower)
                    q, r = divmod(self.lower.numerator, self.lower.denominator)
                    self.lower = Fraction(q + (1 if r else 0))
                    self.lower_strict = False
                while self.lower in self.excluded:
                    self.lower = Fraction(self.lower.numerator + 1)
            if self.upper is not None:
                if self.upper.denominator == 1:
                    if self.upper_strict:
                        self.upper = Fraction(self.upper.numerator - 1)
                        self.upper_strict = False
                else:
                    # floor(upper)
                    q = self.upper.numerator // self.upper.denominator
                    self.upper = Fraction(q)
                    self.upper_strict = False
                while self.upper in self.excluded:
                    self.upper = Fraction(self.upper.numerator - 1)

    def is_empty(self) -> bool:
        if self.lower is None or self.upper is None:
            return False
        if self.lower > self.upper:
            return True
        if self.lower == self.upper:
            return self.lower_strict or self.upper_strict or self.lower in self.excluded
        return False


@dataclass(frozen=True)
class _RelationConstraint:
    lhs: object  # sympy.Expr
    op: Literal[">", ">=", "<", "<=", "!="]
    rhs: object  # sympy.Expr


def _normalize_relation_ops(raw: str) -> str:
    text = re.sub(r"\\leq(?![A-Za-z])|\\le(?![A-Za-z])|≤", " <= ", raw)
    text = re.sub(r"\\geq(?![A-Za-z])|\\ge(?![A-Za-z])|≥", " >= ", text)
    text = re.sub(r"\\neq(?![A-Za-z])|≠", " != ", text)
    return text


def _parse_rational_endpoint(
    text: str,
) -> tuple[Fraction | None, Literal["neg_inf", "pos_inf", "finite", "invalid"]]:
    cleaned = text.strip()
    if cleaned in {"-\\infty", "-inf", "-infinity", "-∞"}:
        return None, "neg_inf"
    if cleaned in {"\\infty", "+\\infty", "inf", "+inf", "infinity", "∞"}:
        return None, "pos_inf"
    from app.formula_ast import FormulaParseError, ast_node_count, parse_formula

    try:
        parsed = parse_formula(cleaned)
    except FormulaParseError:
        return None, "invalid"
    if ast_node_count(parsed.root) > _MAX_CONSTRAINT_AST_NODES:
        return None, "invalid"
    try:
        val = _evaluate_domain_expression(parsed.root, {})
    except (
        _UnknownPredicateInput,
        _UnsupportedPredicateInput,
        _InvalidPredicateInput,
        ArithmeticError,
    ):
        return None, "invalid"
    return val, "finite"


def _extract_single_symbol_name(node: AstNode) -> str | None:
    while node.kind == "style" and len(node.children) == 1:
        node = node.children[0]
    if node.kind == "symbol" and node.value:
        return node.value
    if node.kind == "subscript":
        return compound_subscript_name(node)
    return None


def _sympy_expr_to_fraction(expr) -> Fraction | None:  # noqa: ANN001
    import sympy

    if getattr(expr, "free_symbols", None):
        return None
    if isinstance(expr, sympy.Rational):
        frac = Fraction(int(expr.p), int(expr.q))
        return frac if _fraction_within_limits(frac) else None
    if isinstance(expr, sympy.Float):
        # Convert finite decimal literals cleanly (e.g. 1.5 -> 3/2) without float drift.
        try:
            text = str(expr).rstrip("0").rstrip(".") if "." in str(expr) else str(expr)
            if len(text) <= 24:
                frac = Fraction(text)
                return frac if _fraction_within_limits(frac) else None
        except (ValueError, ZeroDivisionError):
            return None
    return None


def _parse_structured_constraints(
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
) -> tuple[dict[str, _ScalarBound], list[_RelationConstraint]]:
    """Safely parse allowlisted scalar inequality, interval, and relational constraints.

    Uses only ``parse_formula`` + ``ast_to_sympy`` (never ``eval`` or string ``sympify``).
    Malformed or untrusted constraint strings are silently ignored (fail-closed).
    """
    import sympy

    from app.formula_ast import FormulaParseError, ast_node_count, ast_to_sympy, parse_formula

    bounds: dict[str, _ScalarBound] = {}
    relations: list[_RelationConstraint] = []
    accepted = [
        r
        for r in latest_contract_reviews(reviews)
        if r.decision == "accepted"
        and r.reviewed_contract is not None
        and (scope is None or r.scope == scope)
    ]

    complex_symbols: set[str] = set()
    plain_real_assumptions: dict[str, dict[str, object]] = {}
    for review in accepted:
        rc = review.reviewed_contract
        assert rc is not None
        if rc.category in {"scalar", "index"}:
            if rc.domain == "complex":
                complex_symbols.add(review.symbol_name)
                plain_real_assumptions[review.symbol_name] = {
                    "category": rc.category,
                    "domain": "complex",
                }
            else:
                plain_real_assumptions[review.symbol_name] = {
                    "category": rc.category,
                    "domain": "real",
                }
            b = bounds.setdefault(
                review.symbol_name,
                _ScalarBound(is_integer=(rc.domain == "integer")),
            )
            if rc.domain == "positive":
                b.tighten_lower(Fraction(0), strict=True)
            elif rc.domain == "non_negative":
                b.tighten_lower(Fraction(0), strict=False)
            flags = _parse_constraint_flags(review.symbol_name, rc.constraints)
            if rc.domain != "complex":
                if "positive" in flags:
                    b.tighten_lower(Fraction(0), strict=True)
                if "non_negative" in flags:
                    b.tighten_lower(Fraction(0), strict=False)
                if "negative" in flags:
                    b.tighten_upper(Fraction(0), strict=True)
            if "nonzero" in flags:
                b.excluded.add(Fraction(0))
            if "not_one" in flags:
                b.excluded.add(Fraction(1))

    def _record_pair(lhs_sym, op: Literal[">", ">=", "<", "<=", "!="], rhs_sym) -> None:  # noqa: ANN001
        # Check single-symbol bound: s op c  or  c op s
        lhs_free = lhs_sym.free_symbols
        rhs_free = rhs_sym.free_symbols
        all_free = lhs_free | rhs_free
        all_names = {str(s) for s in all_free}
        # Order inequalities (<, <=, >, >=) are undefined on complex scalars: ignore fail-closed.
        if op != "!=" and (all_names & complex_symbols):
            return
        if len(all_free) == 1:
            sym_obj = next(iter(all_free))
            sym_name = str(sym_obj)
            if sym_name in bounds:
                diff = sympy.expand(lhs_sym - rhs_sym)
                if diff.is_polynomial(sym_obj):
                    poly = sympy.Poly(diff, sym_obj)
                    if poly.degree() == 1:
                        a_coeff = _sympy_expr_to_fraction(poly.nth(1))
                        b_coeff = _sympy_expr_to_fraction(poly.nth(0))
                        if a_coeff is not None and b_coeff is not None and a_coeff != 0:
                            # a_coeff * s + b_coeff <op> 0  =>  s <eff_op> -b_coeff / a_coeff
                            threshold = -b_coeff / a_coeff
                            if _fraction_within_limits(threshold):
                                flip = {">": "<", ">=": "<=", "<": ">", "<=": ">=", "!=": "!="}
                                eff_op = flip[op] if a_coeff < 0 else op
                                target_bound = bounds[sym_name]
                                if eff_op == ">":
                                    target_bound.tighten_lower(threshold, strict=True)
                                elif eff_op == ">=":
                                    target_bound.tighten_lower(threshold, strict=False)
                                elif eff_op == "<":
                                    target_bound.tighten_upper(threshold, strict=True)
                                elif eff_op == "<=":
                                    target_bound.tighten_upper(threshold, strict=False)
                                elif eff_op == "!=":
                                    target_bound.excluded.add(threshold)
                                return
        if all_free:
            relations.append(_RelationConstraint(lhs=lhs_sym, op=op, rhs=rhs_sym))

    for review in accepted:
        rc = review.reviewed_contract
        assert rc is not None
        if rc.category not in {"scalar", "index"}:
            continue
        for raw in rc.constraints[:_MAX_CONSTRAINTS_PER_SYMBOL]:
            if not isinstance(raw, str):
                continue
            stripped = raw.strip()
            if not stripped or len(stripped) > _MAX_CONSTRAINT_CHARS:
                continue
            if _FORBIDDEN_CONSTRAINT_RE.search(stripped):
                continue
            # 1) Interval notation: e.g. \alpha \in (1, 2], p \in (0, 1)
            interval_match = _INTERVAL_CONSTRAINT_RE.match(stripped)
            if interval_match:
                lhs_raw, lbr, lo_raw, hi_raw, rbr = interval_match.groups()
                try:
                    lhs_parsed = parse_formula(lhs_raw.strip())
                except FormulaParseError:
                    continue
                sym_name = _extract_single_symbol_name(lhs_parsed.root)
                if not sym_name or sym_name not in bounds or sym_name in complex_symbols:
                    continue
                lo_val, lo_kind = _parse_rational_endpoint(lo_raw)
                hi_val, hi_kind = _parse_rational_endpoint(hi_raw)
                if lo_kind == "invalid" or hi_kind == "invalid":
                    continue
                if lo_kind == "pos_inf" or hi_kind == "neg_inf":
                    continue
                if lo_kind == "finite" and lo_val is not None:
                    bounds[sym_name].tighten_lower(lo_val, strict=(lbr == "("))
                if hi_kind == "finite" and hi_val is not None:
                    bounds[sym_name].tighten_upper(hi_val, strict=(rbr == ")"))
                continue

            # 2) Simple or chained inequalities: a > 1, 0 < p < 1, 1 < \alpha <= 2, x > y, x != y
            normalized = _normalize_relation_ops(stripped)
            tokens = _RELATION_SPLIT_RE.split(normalized)
            if len(tokens) not in {3, 5}:
                continue
            # Reject if any segment is empty
            segments = [tokens[i].strip() for i in range(0, len(tokens), 2)]
            ops = [tokens[i] for i in range(1, len(tokens), 2)]
            if any(not seg for seg in segments):
                continue
            parsed_exprs = []
            valid_chain = True
            for seg in segments:
                try:
                    p_seg = parse_formula(seg)
                except FormulaParseError:
                    valid_chain = False
                    break
                if ast_node_count(p_seg.root) > _MAX_CONSTRAINT_AST_NODES:
                    valid_chain = False
                    break
                if p_seg.root.kind in {"equals", "relation"}:
                    valid_chain = False
                    break
                try:
                    s_expr = ast_to_sympy(p_seg.root, symbol_assumptions=plain_real_assumptions)
                except FormulaParseError:
                    valid_chain = False
                    break
                parsed_exprs.append(s_expr)
            if not valid_chain:
                continue
            for idx, op_str in enumerate(ops):
                _record_pair(parsed_exprs[idx], op_str, parsed_exprs[idx + 1])  # type: ignore[arg-type]

    for b in bounds.values():
        b.finalize()
    return bounds, relations


def _parse_constraint_flags(symbol_name: str, constraints: list[str]) -> set[str]:
    """Deterministically parse allowlisted scalar domain constraint strings."""
    flags: set[str] = set()
    escaped = symbol_name.strip()
    for raw in constraints:
        norm = " ".join(raw.strip().lower().split())
        if not norm:
            continue
        compact = norm.replace(" ", "")
        if norm in {"nonzero", "non-zero", "non_zero", "!= 0", "\\neq 0"} or compact in {
            f"{escaped.lower()}!=0",
            f"{escaped.lower()}\\neq0",
            f"{escaped.lower()}≠0",
        }:
            flags.add("nonzero")
        elif norm in {"positive", "> 0"} or compact in {
            f"{escaped.lower()}>0",
            f"0<{escaped.lower()}",
        }:
            flags.add("positive")
        elif norm in {"non_negative", "non-negative", "nonnegative", ">= 0"} or compact in {
            f"{escaped.lower()}>=0",
            f"{escaped.lower()}\\ge0",
            f"{escaped.lower()}\\geq0",
            f"0<={escaped.lower()}",
        }:
            flags.add("non_negative")
        elif norm in {"negative", "< 0"} or compact in {
            f"{escaped.lower()}<0",
            f"0>{escaped.lower()}",
        }:
            flags.add("negative")
        elif norm in {"not_one", "!= 1", "\\neq 1"} or compact in {
            f"{escaped.lower()}!=1",
            f"{escaped.lower()}\\neq1",
            f"{escaped.lower()}≠1",
        }:
            flags.add("not_one")
    return flags


def build_symbol_assumptions(
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
) -> dict[str, dict[str, object]]:
    """Build allowlisted SymPy symbol assumptions strictly from accepted human reviews."""
    assumptions: dict[str, dict[str, object]] = {}
    bounds, _ = _parse_structured_constraints(reviews, scope=scope)
    for review in latest_contract_reviews(reviews):
        if review.decision != "accepted" or review.reviewed_contract is None:
            continue
        if scope is not None and review.scope != scope:
            continue
        contract = review.reviewed_contract
        flags = _parse_constraint_flags(review.symbol_name, contract.constraints)
        bound = bounds.get(review.symbol_name)
        consistent_bound = bound if (bound is not None and not bound.is_empty()) else None
        domain = contract.domain
        implied_positive = (
            "positive" in flags
            or (
                consistent_bound is not None
                and consistent_bound.lower is not None
                and (
                    consistent_bound.lower > 0
                    or (consistent_bound.lower == 0 and consistent_bound.lower_strict)
                )
            )
        )
        implied_nonneg = (
            "non_negative" in flags
            or (
                consistent_bound is not None
                and consistent_bound.lower is not None
                and consistent_bound.lower >= 0
            )
        )
        implied_negative = (
            "negative" in flags
            or (
                consistent_bound is not None
                and consistent_bound.upper is not None
                and (
                    consistent_bound.upper < 0
                    or (consistent_bound.upper == 0 and consistent_bound.upper_strict)
                )
            )
        )
        implied_nonzero = (
            "nonzero" in flags
            or implied_positive
            or implied_negative
            or (consistent_bound is not None and Fraction(0) in consistent_bound.excluded)
        )
        # Never attach conflicting sign assumptions to a SymPy Symbol if bounds are contradictory.
        if consistent_bound is None and bound is not None and bound.is_empty():
            implied_positive = False
            implied_nonneg = False
            implied_negative = False
            implied_nonzero = False
        if implied_positive and domain in {"real", "non_negative"}:
            domain = "positive"
        elif implied_nonneg and domain == "real":
            domain = "non_negative"
        entry: dict[str, object] = {
            "category": contract.category,
            "domain": domain,
        }
        if implied_nonzero and not implied_positive:
            entry["nonzero"] = True
        if implied_negative and domain in {"real", "integer"}:
            entry["negative"] = True
        if implied_positive and domain == "integer":
            entry["positive"] = True
        elif implied_nonneg and domain == "integer":
            entry["nonnegative"] = True
        assumptions[review.symbol_name] = entry
    return assumptions


def format_reviewed_assumptions(
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
) -> list[str]:
    """Format accepted human contract assumptions for CheckResult audit trails."""
    formatted: list[str] = []
    for name, spec in sorted(build_symbol_assumptions(reviews, scope=scope).items()):
        parts = [f"{name}:{spec['category']}:{spec['domain']}"]
        if spec.get("positive"):
            parts.append("positive")
        if spec.get("nonnegative"):
            parts.append("non_negative")
        if spec.get("nonzero"):
            parts.append("nonzero")
        if spec.get("negative"):
            parts.append("negative")
        formatted.append(":".join(parts))
    return formatted


def _ast_node_from_dict(data: Mapping[str, object]) -> AstNode:
    raw_children = data.get("children") or []
    children = tuple(
        _ast_node_from_dict(child) for child in raw_children if isinstance(child, Mapping)
    )
    raw_attrs = data.get("attributes") or {}
    attrs = (
        tuple(sorted((str(k), str(v)) for k, v in raw_attrs.items()))
        if isinstance(raw_attrs, Mapping)
        else ()
    )
    value = data.get("value")
    return AstNode(
        kind=str(data["kind"]),
        value=str(value) if value is not None else None,
        children=children,
        attributes=attrs,
    )


_BUILTIN_MATH_FUNCTIONS = frozenset(
    {"sqrt", "log", "ln", "exp", "sin", "cos", "tan", "abs", "floor", "ceil", "round"}
)


def _ast_symbol_names_with_subscripts(node: AstNode) -> set[str]:
    """Collect free symbol identifiers including joined subscript names like ``d_k``."""
    names: set[str] = set()
    if node.kind == "symbol" and node.value:
        names.add(node.value)
        return names
    if node.kind == "call" and node.children:
        fn_node = node.children[0]
        if fn_node.kind == "symbol" and fn_node.value in _BUILTIN_MATH_FUNCTIONS:
            for arg in node.children[1:]:
                names.update(_ast_symbol_names_with_subscripts(arg))
            return names
    if node.kind == "subscript" and len(node.children) == 2 and node.children[0].kind == "symbol":
        base = node.children[0].value
        idx = node.children[1]
        if base and idx.kind in {"symbol", "number"} and idx.value:
            names.add(f"{base}_{idx.value}")
            return names
    for child in node.children:
        names.update(_ast_symbol_names_with_subscripts(child))
    return names


def _resolve_obligation_review_ids(
    node: AstNode,
    reviews_by_symbol: Mapping[str, ContractReview],
    *,
    constants: frozenset[str] | set[str],
    bound: frozenset[str] = frozenset(),
) -> tuple[set[str], bool]:
    """Resolve accepted human review IDs covering every free symbol in an obligation AST.

    Supports both direct subscript reviews (e.g. ``d_k``) and base+index reviews
    (e.g. ``d`` + ``k``), and excludes bound summation/product indices.
    """
    from app.formula_ast import _is_binder_declaration

    if node.kind == "number":
        return set(), True
    if node.kind == "symbol" and node.value:
        if node.value in constants or node.attribute("role") == "condition" or node.value in bound:
            return set(), True
        rev = reviews_by_symbol.get(node.value)
        if rev is None:
            return set(), False
        return {rev.review_id}, True
    if node.kind == "call" and node.children:
        fn_node = node.children[0]
        children = (
            node.children[1:]
            if fn_node.kind == "symbol" and fn_node.value in _BUILTIN_MATH_FUNCTIONS
            else node.children
        )
        ids: set[str] = set()
        for child in children:
            c_ids, ok = _resolve_obligation_review_ids(
                child, reviews_by_symbol, constants=constants, bound=bound,
            )
            if not ok:
                return set(), False
            ids.update(c_ids)
        return ids, True
    if node.kind == "subscript" and len(node.children) == 2:
        joined = compound_subscript_name(node)
        if joined and joined in reviews_by_symbol:
            return {reviews_by_symbol[joined].review_id}, True
        ids = set()
        for child in node.children:
            c_ids, ok = _resolve_obligation_review_ids(
                child, reviews_by_symbol, constants=constants, bound=bound,
            )
            if not ok:
                return set(), False
            ids.update(c_ids)
        return ids, True
    if node.kind in {"sum", "product", "integral"} and node.children:
        binder = node.attribute("binder")
        local_bound = bound | ({binder} if binder else set())
        ids = set()
        for index, child in enumerate(node.children):
            if index == len(node.children) - 1:
                c_ids, ok = _resolve_obligation_review_ids(
                    child, reviews_by_symbol, constants=constants, bound=local_bound,
                )
            elif index == 0 and binder:
                if child.kind == "equals" and len(child.children) == 2:
                    c_ids, ok = _resolve_obligation_review_ids(
                        child.children[1], reviews_by_symbol, constants=constants, bound=bound,
                    )
                elif _is_binder_declaration(child, binder):
                    c_ids, ok = set(), True
                else:
                    c_ids, ok = _resolve_obligation_review_ids(
                        child, reviews_by_symbol, constants=constants, bound=local_bound,
                    )
            else:
                c_ids, ok = _resolve_obligation_review_ids(
                    child, reviews_by_symbol, constants=constants, bound=bound,
                )
            if not ok:
                return set(), False
            ids.update(c_ids)
        return ids, True
    ids = set()
    for child in node.children:
        c_ids, ok = _resolve_obligation_review_ids(
            child, reviews_by_symbol, constants=constants, bound=bound,
        )
        if not ok:
            return set(), False
        ids.update(c_ids)
    return ids, True


def _has_unsafe_constant_power(node: AstNode) -> bool:
    """Block indeterminate ``0^0``, ``0^-k``, and oversized constant powers like ``2^{65}``."""
    if node.kind == "power" and len(node.children) == 2:
        try:
            base_val = _evaluate_domain_expression(node.children[0], {})
        except (
            _UnknownPredicateInput,
            _UnsupportedPredicateInput,
            _InvalidPredicateInput,
            ArithmeticError,
        ):
            base_val = None
        try:
            exp_val = _evaluate_domain_expression(node.children[1], {})
        except (
            _UnknownPredicateInput,
            _UnsupportedPredicateInput,
            _InvalidPredicateInput,
            ArithmeticError,
        ):
            exp_val = None
        if base_val is not None and exp_val is not None:
            if base_val == 0 and exp_val <= 0:
                return True
            if exp_val.denominator == 1 and abs(exp_val.numerator) > _MAX_DOMAIN_INTEGER_EXPONENT:
                return True
    return any(_has_unsafe_constant_power(child) for child in node.children)


def _sympy_check_predicate(
    predicate: DomainPredicateKind,
    expr,  # noqa: ANN001 — sympy.Expr
) -> Literal["proved", "contradicted", "unknown"]:
    """Decide whether a domain predicate is strictly proved or contradicted by SymPy assumptions.

    Never uses ``force=True`` or numerical sampling; ``None`` always returns ``unknown``.
    Evaluates O(1) old-assumptions properties first and skips slow SAT ``ask()`` queries on
    symbolic transcendental subtrees to keep request latency bounded.
    """
    import sympy
    from sympy.assumptions import Q, ask

    is_pure_constant = not getattr(expr, "free_symbols", None)
    allow_sat_ask = is_pure_constant or not expr.has(sympy.exp, sympy.log, sympy.Sum)

    def _check_fast(item) -> Literal["proved", "contradicted", "unknown"]:  # noqa: ANN001
        if predicate == "positive":
            if getattr(item, "is_positive", None) is True:
                return "proved"
            if (
                getattr(item, "is_nonpositive", None) is True
                or getattr(item, "is_negative", None) is True
                or getattr(item, "is_zero", None) is True
            ):
                return "contradicted"
            return "unknown"
        if predicate == "non_negative":
            if (
                getattr(item, "is_nonnegative", None) is True
                or getattr(item, "is_positive", None) is True
                or getattr(item, "is_zero", None) is True
            ):
                return "proved"
            if getattr(item, "is_negative", None) is True:
                return "contradicted"
            return "unknown"
        if predicate == "nonzero":
            if (
                getattr(item, "is_nonzero", None) is True
                or getattr(item, "is_positive", None) is True
                or getattr(item, "is_negative", None) is True
            ):
                return "proved"
            if getattr(item, "is_zero", None) is True:
                return "contradicted"
            return "unknown"
        if predicate == "negative":
            if getattr(item, "is_negative", None) is True:
                return "proved"
            if (
                getattr(item, "is_nonnegative", None) is True
                or getattr(item, "is_positive", None) is True
                or getattr(item, "is_zero", None) is True
            ):
                return "contradicted"
            return "unknown"
        if predicate == "non_positive":
            if (
                getattr(item, "is_nonpositive", None) is True
                or getattr(item, "is_negative", None) is True
                or getattr(item, "is_zero", None) is True
            ):
                return "proved"
            if getattr(item, "is_positive", None) is True:
                return "contradicted"
            return "unknown"
        if predicate == "zero":
            if getattr(item, "is_zero", None) is True:
                return "proved"
            if (
                getattr(item, "is_nonzero", None) is True
                or getattr(item, "is_positive", None) is True
                or getattr(item, "is_negative", None) is True
            ):
                return "contradicted"
            return "unknown"
        if predicate == "not_one":
            shifted = sympy.simplify(item - 1)
            if (
                getattr(shifted, "is_nonzero", None) is True
                or getattr(shifted, "is_positive", None) is True
                or getattr(shifted, "is_negative", None) is True
            ):
                return "proved"
            if getattr(shifted, "is_zero", None) is True:
                return "contradicted"
            return "unknown"
        return "unknown"

    # Sound finite non-empty sum rule: sum_{k=a}^{b} f(k) > 0 when f(k) > 0 and b >= a.
    if isinstance(expr, sympy.Sum) and len(expr.limits) == 1:
        _var, lower, upper = expr.limits[0]
        span = sympy.simplify(upper - lower)
        body_pos = getattr(expr.function, "is_positive", None) is True
        span_nonneg = getattr(span, "is_nonnegative", None) is True
        if body_pos and span_nonneg:
            if predicate in {"positive", "non_negative", "nonzero"}:
                return "proved"
            if predicate in {"negative", "non_positive", "zero"}:
                return "contradicted"

    fast = _check_fast(expr)
    if fast != "unknown":
        return fast

    candidates = [expr]
    if allow_sat_ask:
        try:
            simplified = sympy.simplify(expr)
            if simplified != expr:
                fast_s = _check_fast(simplified)
                if fast_s != "unknown":
                    return fast_s
                candidates.append(simplified)
            if is_pure_constant and expr.has(sympy.Pow):
                for transform in (sympy.radsimp, sympy.sqrtdenest):
                    try:
                        alt = sympy.simplify(transform(expr))
                        fast_alt = _check_fast(alt)
                        if fast_alt != "unknown":
                            return fast_alt
                    except Exception:
                        continue
        except Exception:
            pass
    else:
        return "unknown"

    def ask_true(pred_fn, target=None) -> bool:
        obj_list = [target] if target is not None else candidates
        for item in obj_list:
            try:
                if ask(pred_fn(item)) is True:
                    return True
            except Exception:
                continue
        return False

    if predicate == "positive":
        if ask_true(Q.positive):
            return "proved"
        if ask_true(Q.nonpositive):
            return "contradicted"
        return "unknown"

    if predicate == "non_negative":
        if ask_true(Q.nonnegative) or ask_true(Q.positive):
            return "proved"
        if ask_true(Q.negative):
            return "contradicted"
        return "unknown"

    if predicate == "nonzero":
        if ask_true(Q.nonzero) or ask_true(Q.positive) or ask_true(Q.negative):
            return "proved"
        if ask_true(Q.zero):
            return "contradicted"
        return "unknown"

    if predicate == "negative":
        if ask_true(Q.negative):
            return "proved"
        if ask_true(Q.nonnegative):
            return "contradicted"
        return "unknown"

    if predicate == "non_positive":
        if ask_true(Q.nonpositive):
            return "proved"
        if ask_true(Q.positive):
            return "contradicted"
        return "unknown"

    if predicate == "zero":
        if ask_true(Q.zero):
            return "proved"
        if ask_true(Q.nonzero):
            return "contradicted"
        return "unknown"

    if predicate == "not_one":
        shifted = sympy.simplify(expr - 1)
        if ask_true(Q.nonzero, shifted):
            return "proved"
        if ask_true(Q.zero, shifted):
            return "contradicted"
        return "unknown"

    return "unknown"


def _to_sympy_rational(value: Fraction):  # noqa: ANN202
    import sympy

    return sympy.Rational(value.numerator, value.denominator)


def _build_reparam_views(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> list[dict]:
    """Build exact, sound SymPy reparameterization substitutions for constrained scalars.

    Every substitution maps positive/nonnegative dummy variables onto the constrained domain
    (e.g. ``a > c`` -> ``a = c + p`` with ``p > 0``; ``c1 < a <= c2`` -> ``(c1*v + c2*u)/(u+v)``
    with ``u > 0, v >= 0``; ``x > y`` -> ``x = y + d`` with ``d > 0``).
    """
    import sympy

    free_by_name = {str(s): s for s in getattr(expr, "free_symbols", set())}
    if not free_by_name:
        return []

    views: list[dict] = []
    # Primary interval/bound view
    bound_subs: dict = {}
    alt_upper_subs: dict = {}
    for idx, (name, sym_obj) in enumerate(sorted(free_by_name.items())):
        b = bounds.get(name)
        if b is None:
            continue
        lo, hi = b.lower, b.upper
        if lo is not None and hi is not None and lo < hi:
            lo_r = _to_sympy_rational(lo)
            hi_r = _to_sympy_rational(hi)
            if b.lower_strict and b.upper_strict:
                u = sympy.Symbol(f"_fgl_u_{idx}", real=True, positive=True)
                v = sympy.Symbol(f"_fgl_v_{idx}", real=True, positive=True)
                bound_subs[sym_obj] = (lo_r * v + hi_r * u) / (u + v)
            elif b.lower_strict and not b.upper_strict:
                u = sympy.Symbol(f"_fgl_u_{idx}", real=True, positive=True)
                v = sympy.Symbol(f"_fgl_v_{idx}", real=True, nonnegative=True)
                bound_subs[sym_obj] = (lo_r * v + hi_r * u) / (u + v)
            elif not b.lower_strict and b.upper_strict:
                u = sympy.Symbol(f"_fgl_u_{idx}", real=True, nonnegative=True)
                v = sympy.Symbol(f"_fgl_v_{idx}", real=True, positive=True)
                bound_subs[sym_obj] = (lo_r * v + hi_r * u) / (u + v)
            else:
                # Closed [lo, hi]: evaluate both lower-shift and upper-shift views separately.
                p_lo = sympy.Symbol(f"_fgl_lo_{idx}", real=True, nonnegative=True)
                p_hi = sympy.Symbol(f"_fgl_hi_{idx}", real=True, nonnegative=True)
                bound_subs[sym_obj] = lo_r + p_lo
                alt_upper_subs[sym_obj] = hi_r - p_hi
        elif lo is not None and hi is not None and lo == hi:
            bound_subs[sym_obj] = _to_sympy_rational(lo)
        elif lo is not None:
            lo_r = _to_sympy_rational(lo)
            delta = (
                sympy.Symbol(f"_fgl_lo_{idx}", real=True, positive=True)
                if b.lower_strict
                else sympy.Symbol(f"_fgl_lo_{idx}", real=True, nonnegative=True)
            )
            bound_subs[sym_obj] = lo_r + delta
        elif hi is not None:
            hi_r = _to_sympy_rational(hi)
            delta = (
                sympy.Symbol(f"_fgl_hi_{idx}", real=True, positive=True)
                if b.upper_strict
                else sympy.Symbol(f"_fgl_hi_{idx}", real=True, nonnegative=True)
            )
            bound_subs[sym_obj] = hi_r - delta

    if bound_subs:
        views.append(bound_subs)
    if alt_upper_subs:
        views.append({**bound_subs, **alt_upper_subs})

    # Two-variable acyclic relational substitution view (e.g. x > y -> x = y + d, d > 0).
    for r_idx, rel in enumerate(relations):
        if rel.op not in {">", ">=", "<", "<="}:
            continue
        diff = sympy.expand(rel.lhs - rel.rhs)
        rel_free = {str(s) for s in diff.free_symbols}
        if not rel_free.issubset(free_by_name) or len(rel_free) != 2:
            continue
        strict = rel.op in {">", "<"}
        # Normalize so pos_expr > 0 (or >= 0)
        pos_expr = diff if rel.op in {">", ">="} else -diff
        names = sorted(rel_free)
        # Solve linearly for one of the two symbols if coefficient is +-1
        for target_name in names:
            target_plain = next(s for s in pos_expr.free_symbols if str(s) == target_name)
            coeff = pos_expr.coeff(target_plain)
            if coeff in (sympy.Integer(1), sympy.Integer(-1)):
                other_part = sympy.simplify(pos_expr - coeff * target_plain)
                # coeff * target + other_part > 0
                delta = (
                    sympy.Symbol(f"_fgl_rel_{r_idx}", real=True, positive=True)
                    if strict
                    else sympy.Symbol(f"_fgl_rel_{r_idx}", real=True, nonnegative=True)
                )
                # Map plain symbols in other_part to the expression's actual Symbol objects
                remapped_other = other_part.subs(
                    {
                        s: free_by_name[str(s)]
                        for s in other_part.free_symbols
                        if str(s) in free_by_name
                    }
                )
                replacement = (
                    -remapped_other + delta if coeff == 1 else remapped_other - delta
                )
                views.append({free_by_name[target_name]: replacement})
                break

    return views


def _factor_is_excluded_nonzero(
    factor_expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> bool:
    """Return True iff ``factor_expr`` is strictly proved nonzero by ``!=`` / ``>`` / ``<``."""
    import sympy

    free = getattr(factor_expr, "free_symbols", set())
    if len(free) == 1:
        sym_obj = next(iter(free))
        b = bounds.get(str(sym_obj))
        if b is not None and b.excluded and factor_expr.is_polynomial(sym_obj):
            poly = sympy.Poly(factor_expr, sym_obj)
            if poly.degree() == 1:
                a_c = _sympy_expr_to_fraction(poly.nth(1))
                b_c = _sympy_expr_to_fraction(poly.nth(0))
                if a_c is not None and b_c is not None and a_c != 0:
                    root = -b_c / a_c
                    if root in b.excluded:
                        return True
    # Check proportional match to strict/neq relational constraints (!=, >, <)
    if free:
        plain_map = {s: sympy.Symbol(str(s), real=True) for s in free}
        norm_factor = sympy.expand(factor_expr.subs(plain_map))
        for rel in relations:
            if rel.op not in {"!=", ">", "<"}:
                continue
            rel_diff = sympy.expand(rel.lhs - rel.rhs)
            if rel_diff == 0:
                continue
            try:
                ratio = sympy.cancel(norm_factor / rel_diff)
                if getattr(ratio, "is_number", False) and ratio.is_zero is False:
                    return True
            except Exception:
                continue
    return False


def _relations_are_contradictory(
    relations: list[_RelationConstraint],
    relevant_names: set[str],
) -> bool:
    """Detect direct opposing relational constraints (e.g. ``x > y`` and ``y >= x``)."""
    import sympy

    # Normalize each order relation to (expr, strict) meaning expr > 0 or expr >= 0.
    normalized: list[tuple[object, bool]] = []
    for rel in relations:
        if rel.op not in {">", ">=", "<", "<="}:
            continue
        diff = sympy.expand(rel.lhs - rel.rhs)
        r_names = {str(s) for s in diff.free_symbols}
        if not r_names or not (r_names & relevant_names):
            continue
        if rel.op in {">", ">="}:
            normalized.append((diff, rel.op == ">"))
        else:
            normalized.append((sympy.expand(-diff), rel.op == "<"))
    for i, (e1, s1) in enumerate(normalized):
        for e2, s2 in normalized[i + 1 :]:
            if (s1 or s2) and sympy.simplify(e1 + e2) == 0:
                return True
    return False


def _sympy_check_predicate_with_constraints(
    predicate: DomainPredicateKind,
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> Literal["proved", "contradicted", "unknown"]:
    """Sound, fail-closed predicate check using SymPy + exact constraint reparameterization."""
    import sympy

    # 0) Check for empty/contradictory premise bounds or opposing relations on symbols in expr.
    free_names = {str(s) for s in getattr(expr, "free_symbols", set())}
    for name in free_names:
        b = bounds.get(name)
        if b is not None and b.is_empty():
            return "contradicted"
    if free_names and _relations_are_contradictory(relations, free_names):
        return "contradicted"

    # 1) Direct SymPy check
    direct = _sympy_check_predicate(predicate, expr)
    if direct != "unknown":
        return direct

    # 2) Exact reparameterization views (a > c, c1 < a <= c2, x > y, ...)
    views = _build_reparam_views(expr, bounds, relations)
    for subs in views:
        try:
            transformed = sympy.together(sympy.expand(expr.subs(subs)))
        except Exception:
            continue
        verdict = _sympy_check_predicate(predicate, transformed)
        if verdict != "unknown":
            return verdict
        try:
            factored_t = sympy.factor(transformed)
            if factored_t != transformed:
                verdict_f = _sympy_check_predicate(predicate, factored_t)
                if verdict_f != "unknown":
                    return verdict_f
        except Exception:
            pass

    # 3) Multiplicative factor decomposition for nonzero (e.g. a*(a-1), a^2-1, x^2-y^2).
    if predicate == "nonzero":
        try:
            factored = sympy.factor(sympy.together(expr))
            num, den = sympy.fraction(factored)
            coeff, factors = (
                sympy.factor_list(num)
                if num.is_polynomial()
                else (sympy.Integer(1), [(num, 1)])
            )
            if coeff == 0:
                return "contradicted"
            if factors:
                all_nonzero = True
                for fac, _exp in factors:
                    fac_verdict = _sympy_check_predicate("nonzero", fac)
                    if fac_verdict == "contradicted":
                        return "contradicted"
                    if fac_verdict == "proved":
                        continue
                    if _factor_is_excluded_nonzero(fac, bounds, relations):
                        continue
                    # Also check each factor under reparameterization views
                    fac_proved = False
                    for subs in views:
                        try:
                            fac_sub = sympy.together(sympy.expand(fac.subs(subs)))
                            fv = _sympy_check_predicate("nonzero", fac_sub)
                            if fv == "contradicted":
                                return "contradicted"
                            if fv == "proved":
                                fac_proved = True
                                break
                        except Exception:
                            continue
                    if not fac_proved:
                        all_nonzero = False
                        break
                if all_nonzero and (
                    den == 1 or _sympy_check_predicate("nonzero", den) != "contradicted"
                ):
                    return "proved"
        except Exception:
            pass

    return "unknown"


_CONTRADICTORY_COUNTERPART: dict[DomainPredicateKind, DomainPredicateKind] = {
    "nonzero": "zero",
    "zero": "nonzero",
    "positive": "non_positive",
    "non_negative": "negative",
    "negative": "non_negative",
    "non_positive": "positive",
    "not_one": "zero",
}


def discharge_domain_obligations_from_reviews(
    obligations: list[DomainObligation],
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
) -> list[DomainAssumption]:
    """Attempt symbolic discharge of domain obligations strictly from human-reviewed contracts
    and exact variable-free mathematical constants.

    Returns ``checker_supported`` ``DomainAssumption`` certificates when SymPy proves an
    obligation holds for all values satisfying the reviewed contracts, or contradictory
    assumption pairs when SymPy proves the obligation is impossible under the contracts.
    Unprovable obligations receive no assumption and remain fail-closed (``unresolved``).
    """
    from app.formula_ast import _CONSTANTS, FormulaParseError, ast_to_sympy

    accepted = [
        review
        for review in latest_contract_reviews(reviews)
        if review.decision == "accepted"
        and review.reviewed_contract is not None
        and (scope is None or review.scope == scope)
    ]
    if not obligations:
        return []

    symbol_assumptions = build_symbol_assumptions(accepted, scope=scope)
    bounds, relations = _parse_structured_constraints(accepted, scope=scope)
    reviews_by_symbol = {review.symbol_name: review for review in accepted}
    derived: list[DomainAssumption] = []
    seen_ids: set[str] = set()

    for obligation in obligations:
        if obligation.status == "discharged":
            continue
        try:
            expr_node = _ast_node_from_dict(obligation.expression)
        except (KeyError, TypeError, ValueError):
            continue
        if _has_unsafe_constant_power(expr_node):
            continue
        resolved_ids, all_covered = _resolve_obligation_review_ids(
            expr_node, reviews_by_symbol, constants=_CONSTANTS,
        )
        # Fail closed whenever ANY free symbol lacks an accepted human review.
        # Pure variable-free constants (e.g. sqrt(3), 1 - 1/sqrt(3), 1 + exp(1) + exp(2),
        # pi, ln(2), sqrt(4) - 2) have all_covered=True and resolved_ids=set() and ARE checked.
        if not all_covered:
            continue
        # Preserve exact-rational negative counterexamples from Fraction evaluator (e.g. log(8, 1))
        # when no reviews exist and predicate_evaluation already resolved outcome="false".
        if (
            not resolved_ids
            and obligation.predicate_evaluation is not None
            and obligation.predicate_evaluation.outcome == "false"
            and obligation.predicate_evaluation.scope == "exact_constant"
        ):
            continue
        # Direct constraint check for not_one on single symbol (SymPy assumptions lack != 1).
        if obligation.predicate == "not_one" and expr_node.kind == "symbol" and expr_node.value:
            sym_name = expr_node.value
            rev = reviews_by_symbol.get(sym_name)
            if rev is not None and rev.reviewed_contract and "not_one" in _parse_constraint_flags(
                sym_name, rev.reviewed_contract.constraints,
            ):
                digest = hashlib.sha256(
                    f"sympy-discharge.v1:not_one:{obligation.expression_hash}:{rev.review_id}".encode()
                ).hexdigest()
                aid = f"sympy_discharge_{digest[:16]}"
                if aid not in seen_ids:
                    seen_ids.add(aid)
                    derived.append(
                        domain_assumption(
                            assumption_id=aid,
                            predicate="not_one",
                            expression=expr_node,
                            origin="checker_supported",
                            acceptance="accepted",
                            evidence=[f"review:{rev.review_id}", f"constraint:{sym_name}:not_one"],
                        )
                    )
                continue

        try:
            sym_expr = ast_to_sympy(expr_node, symbol_assumptions=symbol_assumptions)
        except FormulaParseError:
            continue

        verdict = _sympy_check_predicate_with_constraints(
            obligation.predicate, sym_expr, bounds, relations,
        )
        has_pi = bool(_all_symbol_names(expr_node) & {"pi"})
        const_tag = "constant:pi" if has_pi else "constant:exact"
        used_review_ids = sorted(resolved_ids) if resolved_ids else [const_tag]
        evidence_refs = (
            [f"review:{rid}" for rid in used_review_ids] if resolved_ids else [const_tag]
        )
        if verdict == "proved":
            digest = hashlib.sha256(
                (
                    f"sympy-discharge.v1:{obligation.predicate}:{obligation.expression_hash}:"
                    + ",".join(used_review_ids)
                ).encode()
            ).hexdigest()
            aid = f"sympy_discharge_{digest[:16]}"
            if aid not in seen_ids:
                seen_ids.add(aid)
                derived.append(
                    domain_assumption(
                        assumption_id=aid,
                        predicate=obligation.predicate,
                        expression=expr_node,
                        origin="checker_supported",
                        acceptance="accepted",
                        evidence=[
                            f"sympy:{obligation.predicate}:{sym_expr}",
                            *evidence_refs,
                        ],
                    )
                )
        elif verdict == "contradicted":
            counterpart = _CONTRADICTORY_COUNTERPART[obligation.predicate]
            digest = hashlib.sha256(
                (
                    f"sympy-contradict.v1:{obligation.predicate}:{obligation.expression_hash}:"
                    + ",".join(used_review_ids)
                ).encode()
            ).hexdigest()
            pair_a = f"sympy_req_{digest[:14]}"
            pair_b = f"sympy_contra_{digest[:14]}"
            if pair_a not in seen_ids:
                seen_ids.add(pair_a)
                # Register incompatible pair so domain assessment reports contradictory.
                req_pred: DomainPredicateKind = (
                    "nonzero" if obligation.predicate == "not_one" else obligation.predicate
                )
                derived.append(
                    domain_assumption(
                        assumption_id=pair_a,
                        predicate=req_pred,
                        expression=expr_node,
                        origin="checker_supported",
                        acceptance="accepted",
                        evidence=[f"obligation:{obligation.obligation_id}"],
                    )
                )
                derived.append(
                    domain_assumption(
                        assumption_id=pair_b,
                        predicate=counterpart,
                        expression=expr_node,
                        origin="checker_supported",
                        acceptance="accepted",
                        evidence=[
                            f"sympy:contradicted:{obligation.predicate}:{sym_expr}",
                            *evidence_refs,
                        ],
                    )
                )
    return derived


def summarize_domain_obligations(
    assessment: DomainAssessment,
    *,
    symbol_assumptions: dict[str, dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Serialize domain obligations into a compact, auditable summary list."""
    from contextlib import suppress

    from app.formula_ast import FormulaParseError, ast_to_sympy

    summary: list[dict[str, object]] = []
    for item in assessment.obligations:
        expr_text = item.location
        with suppress(FormulaParseError, KeyError, TypeError, ValueError):
            expr_text = str(
                ast_to_sympy(
                    _ast_node_from_dict(item.expression),
                    symbol_assumptions=symbol_assumptions,
                )
            )
        summary.append(
            {
                "obligation_id": item.obligation_id,
                "predicate": item.predicate,
                "expression": expr_text,
                "location": item.location,
                "status": item.status,
                "discharged_by": list(item.discharged_by),
                "conditions": list(item.conditions),
            }
        )
    return summary
