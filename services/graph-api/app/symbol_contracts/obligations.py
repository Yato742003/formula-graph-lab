"""Domain obligation inference, rational predicate evaluation, and assessment."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from fractions import Fraction
from typing import Literal

from app.formula_ast import AstNode, ParsedFormula
from app.scalar_constraints import _MAX_DOMAIN_LITERAL_CHARS as _MAX_DOMAIN_LITERAL_CHARS
from app.scalar_constraints import _check_fraction as _check_fraction
from app.scalar_constraints import _evaluate_domain_expression as _evaluate_domain_expression
from app.scalar_constraints import _fraction_text as _fraction_text
from app.scalar_constraints import _fraction_within_limits as _fraction_within_limits
from app.scalar_constraints import _InvalidPredicateInput as _InvalidPredicateInput
from app.scalar_constraints import _UnknownPredicateInput as _UnknownPredicateInput
from app.scalar_constraints import _UnsupportedPredicateInput as _UnsupportedPredicateInput
from app.symbol_contracts.models import (
    DOMAIN_PREDICATE_EVALUATOR_VERSION,
    DomainAssessment,
    DomainAssumption,
    DomainObligation,
    DomainPredicateEvaluation,
    DomainPredicateEvaluatorVersion,
    DomainPredicateKind,
    DomainStatus,
    SymbolContract,
    SymbolDomain,
    _ast_node_from_dict,
    _expression_dict_hash,
    _predicate_input_hash,
)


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
