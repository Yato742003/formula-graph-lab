"""SymPy-backed domain obligation discharge with explicit reviewed assumptions."""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Literal

from app.formula_ast import AstNode, compound_subscript_name
from app.scalar_constraints import _MAX_DOMAIN_INTEGER_EXPONENT as _MAX_DOMAIN_INTEGER_EXPONENT
from app.scalar_constraints import _build_reparam_views as _build_reparam_views
from app.scalar_constraints import _evaluate_domain_expression as _evaluate_domain_expression
from app.scalar_constraints import _InvalidPredicateInput as _InvalidPredicateInput
from app.scalar_constraints import _parse_constraint_flags as _parse_constraint_flags
from app.scalar_constraints import _parse_structured_constraints as _parse_structured_constraints
from app.scalar_constraints import _RelationConstraint as _RelationConstraint
from app.scalar_constraints import _relations_are_contradictory as _relations_are_contradictory
from app.scalar_constraints import _ScalarBound as _ScalarBound
from app.scalar_constraints import _sympy_expr_to_fraction as _sympy_expr_to_fraction
from app.scalar_constraints import _UnknownPredicateInput as _UnknownPredicateInput
from app.scalar_constraints import _UnsupportedPredicateInput as _UnsupportedPredicateInput
from app.scalar_constraints import build_symbol_assumptions as build_symbol_assumptions
from app.scalar_constraints import latest_contract_reviews as latest_contract_reviews
from app.symbol_contracts.models import (
    ContractReview,
    DomainAssumption,
    DomainObligation,
    DomainPredicateKind,
    _ast_node_from_dict,
)
from app.symbol_contracts.obligations import (
    _all_symbol_names,
    domain_assumption,
)

_BUILTIN_MATH_FUNCTIONS = frozenset(
    {
        "sqrt",
        "log",
        "ln",
        "exp",
        "sin",
        "cos",
        "tan",
        "sec",
        "csc",
        "cot",
        "sinh",
        "cosh",
        "tanh",
        "abs",
        "floor",
        "ceil",
        "round",
        "tr",
        "Tr",
    }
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
