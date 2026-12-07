"""Pure-Python + SymPy scalar bound, relational constraint, and assumption helpers.

Kept free of Pydantic imports so minimal sandbox workers (``Dockerfile.sandbox``)
and ``app.symbol_contracts`` share one implementation without duplicate logic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Literal

from app.formula_ast import AstNode, compound_subscript_name

_MAX_DOMAIN_LITERAL_CHARS = 128
_MAX_DOMAIN_INTEGER_BITS = 4096
_MAX_DOMAIN_INTEGER_EXPONENT = 64

_MAX_CONSTRAINTS_PER_SYMBOL = 32
_MAX_CONSTRAINT_CHARS = 128
_MAX_CONSTRAINT_AST_NODES = 24
_FORBIDDEN_CONSTRAINT_RE = re.compile(r"__|[\n\r;`\"'$]")
_INTERVAL_CONSTRAINT_RE = re.compile(
    r"^\s*(.+?)\s*(?:\\in(?![A-Za-z])|∈)\s*([(\[])\s*([^,\]]+?)\s*,\s*([^)\]]+?)\s*([)\]])\s*$"
)
_RELATION_SPLIT_RE = re.compile(r"(<=|>=|!=|<|>)")


class _UnknownPredicateInput(Exception):
    pass


class _UnsupportedPredicateInput(Exception):
    pass


class _InvalidPredicateInput(Exception):
    pass


def _fraction_within_limits(value: Fraction) -> bool:
    return (
        value.numerator.bit_length() <= _MAX_DOMAIN_INTEGER_BITS
        and value.denominator.bit_length() <= _MAX_DOMAIN_INTEGER_BITS
    )


def _check_fraction(value: Fraction) -> None:
    if not _fraction_within_limits(value):
        raise _UnsupportedPredicateInput


def _fraction_text(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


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
        value = base**exponent.numerator
        _check_fraction(value)
        return value
    raise _UnsupportedPredicateInput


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


def latest_contract_reviews(reviews: Sequence[Any]) -> list[Any]:
    """Resolve the current append-only decision for each symbol deterministically."""
    latest: dict[str, Any] = {}
    for review in reviews:
        current = latest.get(review.symbol_name)
        if current is None or (review.reviewed_at, review.review_id) > (
            current.reviewed_at,
            current.review_id,
        ):
            latest[review.symbol_name] = review
    return [latest[name] for name in sorted(latest)]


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
        try:
            text = str(expr).rstrip("0").rstrip(".") if "." in str(expr) else str(expr)
            if len(text) <= 24:
                frac = Fraction(text)
                return frac if _fraction_within_limits(frac) else None
        except (ValueError, ZeroDivisionError):
            return None
    return None


def _parse_constraint_flags(symbol_name: str, constraints: Iterable[str]) -> set[str]:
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


def _parse_structured_constraints(
    reviews: Sequence[Any],
    *,
    scope: str | None = None,
) -> tuple[dict[str, _ScalarBound], list[_RelationConstraint]]:
    """Safely parse allowlisted scalar inequality, interval, and relational constraints."""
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
        lhs_free = lhs_sym.free_symbols
        rhs_free = rhs_sym.free_symbols
        all_free = lhs_free | rhs_free
        all_names = {str(s) for s in all_free}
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

            normalized = _normalize_relation_ops(stripped)
            tokens = _RELATION_SPLIT_RE.split(normalized)
            if len(tokens) not in {3, 5}:
                continue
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


def _to_sympy_rational(value: Fraction):  # noqa: ANN202
    import sympy

    return sympy.Rational(value.numerator, value.denominator)


def _build_reparam_views(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> list[dict]:
    """Build exact, sound SymPy reparameterization substitutions for constrained scalars."""
    import sympy

    free_by_name = {str(s): s for s in getattr(expr, "free_symbols", set())}
    if not free_by_name:
        return []

    views: list[dict] = []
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

    for r_idx, rel in enumerate(relations):
        if rel.op not in {">", ">=", "<", "<="}:
            continue
        diff = sympy.expand(rel.lhs - rel.rhs)
        rel_free = {str(s) for s in diff.free_symbols}
        if not rel_free.issubset(free_by_name) or len(rel_free) != 2:
            continue
        strict = rel.op in {">", "<"}
        pos_expr = diff if rel.op in {">", ">="} else -diff
        names = sorted(rel_free)
        for target_name in names:
            target_plain = next(s for s in pos_expr.free_symbols if str(s) == target_name)
            coeff = pos_expr.coeff(target_plain)
            if coeff in (sympy.Integer(1), sympy.Integer(-1)):
                other_part = sympy.simplify(pos_expr - coeff * target_plain)
                delta = (
                    sympy.Symbol(f"_fgl_rel_{r_idx}", real=True, positive=True)
                    if strict
                    else sympy.Symbol(f"_fgl_rel_{r_idx}", real=True, nonnegative=True)
                )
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


def _relations_are_contradictory(
    relations: list[_RelationConstraint],
    relevant_names: set[str],
) -> bool:
    """Detect direct opposing relational constraints (e.g. ``x > y`` and ``y >= x``)."""
    import sympy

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


_MATRIX_PROPERTY_ALIASES: dict[str, tuple[str, ...]] = {
    "hermitian": ("hermitian",),
    "psd": ("psd",),
    "positivesemidefinite": ("psd",),
    "pd": ("pd",),
    "positivedefinite": ("pd",),
    "unitary": ("unitary",),
    "orthogonal": ("orthogonal",),
    "symmetric": ("symmetric",),
    "densitymatrix": ("density_matrix", "hermitian", "psd", "tr_one"),
    "trone": ("tr_one",),
    "traceone": ("tr_one",),
    "tr=1": ("tr_one",),
    "trace=1": ("tr_one",),
}


def _extract_matrix_properties(constraints: Iterable[str]) -> list[str]:
    if not constraints:
        return []
    items = (constraints,) if isinstance(constraints, str) else constraints
    found: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        norm = re.sub(r"[\s_-]+", "", raw.strip().lower())
        if norm in _MATRIX_PROPERTY_ALIASES:
            found.update(_MATRIX_PROPERTY_ALIASES[norm])
    return sorted(found)


def build_symbol_assumptions(
    reviews: Sequence[Any],
    *,
    scope: str | None = None,
) -> dict[str, dict[str, object]]:
    """Build allowlisted SymPy & quantum symbol assumptions strictly from accepted reviews."""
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
        if contract.category == "matrix" and contract.constraints:
            m_props = _extract_matrix_properties(contract.constraints)
            if m_props:
                entry["matrix_properties"] = m_props
        assumptions[review.symbol_name] = entry
    return assumptions
