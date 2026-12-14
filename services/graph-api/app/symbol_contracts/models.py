"""Symbol contract models, type aliases, review payloads, and stable hash helpers."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

from app.formula_ast import AstNode
from app.scalar_constraints import latest_contract_reviews as latest_contract_reviews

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

def validate_feature_map_contract(contract: object) -> None:
    """Enforce input/output contract invariants for ranked feature-map vectors/functions."""
    category = getattr(contract, "category", None)
    feature_rank = getattr(contract, "feature_rank", None)
    feature_output_domain = getattr(contract, "feature_output_domain", None)
    domain = getattr(contract, "domain", None)
    shape = getattr(contract, "shape", None)
    if category == "function" and feature_rank is not None:
        if (
            feature_output_domain is None
            or domain != "real"
            or not shape
            or len(shape) != 1
            or type(shape[0]) is not int
            or shape[0] <= 0
        ):
            raise ValueError("A feature-map function needs a real input and positive output.")
    elif feature_output_domain is not None:
        raise ValueError("An output codomain requires a ranked feature-map function.")
    elif feature_rank is not None and category != "vector":
        raise ValueError("Feature rank requires a reviewed vector or feature-map function.")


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
        validate_feature_map_contract(self)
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

def _expression_dict_hash(expression: dict[str, object]) -> str:
    serialized = json.dumps(expression, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()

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
