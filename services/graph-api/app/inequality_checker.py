"""FEAT-01: Sound, fail-closed inequality and finite-sum/product verifier via SymPy & Z3."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping
from fractions import Fraction
from itertools import product
from types import SimpleNamespace
from typing import Literal

from app.formula_ast import (
    _CONSTANTS,
    AstNode,
    FormulaParseError,
    ParsedFormula,
    ast_node_count,
    ast_to_sympy,
    compound_subscript_name,
    parse_formula,
)
from app.scalar_constraints import (
    _build_reparam_views,
    _parse_structured_constraints,
    _RelationConstraint,
    _relations_are_contradictory,
    _ScalarBound,
    _sympy_expr_to_fraction,
    build_symbol_assumptions,
)
from app.symbolic_worker import (
    _ALLOWED_CATEGORIES,
    _ALLOWED_DOMAINS,
    _REL_SPLIT_RE,
    _format_sympy_scalar,
    _lookup_spec,
    _point_satisfies_constraints,
    _scalar_candidate_pool,
    _simplify_difference,
    _symbol_satisfies_domain,
    _validate_constraints,
)

OrderOp = Literal["lt", "leq", "gt", "geq"]
SignKind = Literal["positive", "negative", "nonnegative", "nonpositive", "zero", "unknown"]

_ORDER_RELATION_OPS = frozenset({"lt", "leq", "gt", "geq"})
_RELATION_OP_ALIASES: dict[str, Literal["lt", "leq", "gt", "geq", "eq"]] = {
    "<": "lt",
    "lt": "lt",
    r"\lt": "lt",
    "<=": "leq",
    "leq": "leq",
    r"\le": "leq",
    r"\leq": "leq",
    r"\leqslant": "leq",
    "≤": "leq",
    ">": "gt",
    "gt": "gt",
    r"\gt": "gt",
    ">=": "geq",
    "geq": "geq",
    r"\ge": "geq",
    r"\geq": "geq",
    r"\geqslant": "geq",
    "≥": "geq",
    "=": "eq",
    "==": "eq",
    "eq": "eq",
    "equals": "eq",
}
_FLIP_SIGN: dict[str, SignKind] = {
    "negative": "positive",
    "nonpositive": "nonnegative",
    "positive": "negative",
    "nonnegative": "nonpositive",
}
_REL_SIGN_MAP: dict[str, Literal["negative", "nonpositive", "positive", "nonnegative"]] = {
    "<": "negative",
    "<=": "nonpositive",
    ">": "positive",
    ">=": "nonnegative",
}
_NON_SCALAR_CATEGORIES = frozenset({"vector", "matrix", "tensor", "function", "distribution"})
_NON_SCALAR_STYLES = frozenset({"bold", "vector", "calligraphy", "blackboard"})

_MAX_CHECK_AST_NODES = 256
_MAX_EXPLICIT_RANGE = 256
_MAX_SUM_CLOSED_SPAN = 10_000
_MAX_PRODUCT_CLOSED_SPAN = 256
_MAX_SAMPLE_EVALS = 160
_DEFAULT_DEADLINE_SECONDS = 5.0

_EXACT_RATIONAL_RE = re.compile(r"-?[1-9][0-9]{0,63}(?:/[1-9][0-9]{0,63})?")
_COUNTEREXAMPLE_VAL_RE = re.compile(r"^[0-9A-Za-z_.,\[\]\s/+*-]{1,128}$")
_COUNTEREXAMPLE_KEY_RE = re.compile(r"^[A-Za-z0-9_()^']{1,64}$")
_ZERO_COUNTEREXAMPLE_RE = re.compile(r"^-?(?:0+(?:\.0+)?|0+/[1-9][0-9]*)$")

_SYNTHETIC_REVIEW_ORDER = 0
_SYNTHETIC_SCOPE = "ineq-checker"


def is_order_relation(node: AstNode) -> bool:
    """Return True when ``node`` is an order relation (``lt``, ``leq``, ``gt``, ``geq``)."""
    return node.kind == "relation" and node.value in _ORDER_RELATION_OPS


def _replace_reciprocal_trig(expr):  # noqa: ANN001, ANN202
    import sympy

    def _convert(node):  # noqa: ANN001, ANN202
        if not isinstance(node, sympy.Basic):
            return node
        args = tuple(_convert(a) for a in node.args)
        if node.args and args != node.args:
            node = node.func(*args)
        if isinstance(node, sympy.sec):
            return 1 / sympy.cos(node.args[0])
        if isinstance(node, sympy.csc):
            return 1 / sympy.sin(node.args[0])
        if isinstance(node, sympy.cot):
            return sympy.cos(node.args[0]) / sympy.sin(node.args[0])
        if getattr(node, "is_Function", False) and len(node.args) == 1:
            fname = getattr(node.func, "__name__", "")
            arg = node.args[0]
            if fname == "sec":
                return 1 / sympy.cos(arg)
            if fname == "csc":
                return 1 / sympy.sin(arg)
            if fname == "cot":
                return sympy.cos(arg) / sympy.sin(arg)
            if fname in {"sinh", "cosh", "tanh"}:
                return getattr(sympy, fname)(arg)
        return node

    return _convert(expr)


def _eval_bounded_binder(node):  # noqa: ANN001, ANN202
    import sympy

    if isinstance(node, sympy.Sum):
        cls = sympy.Sum
    elif isinstance(node, sympy.Product):
        cls = sympy.Product
    else:
        if isinstance(node, sympy.Basic) and node.args:
            new_args = tuple(_eval_bounded_binder(a) for a in node.args)
            if new_args != node.args:
                return node.func(*new_args)
        return node

    body = _eval_bounded_binder(node.function)
    limits = list(node.limits)
    if not limits:
        return node

    current = body
    while limits:
        limit = limits.pop(0)
        if not isinstance(limit, (tuple, sympy.Tuple)) or len(limit) != 3:
            return cls(current, limit, *limits)
        var, raw_lower, raw_upper = limit
        lower, upper = _eval_bounded_binder(raw_lower), _eval_bounded_binder(raw_upper)

        if lower.has(sympy.oo, -sympy.oo, sympy.zoo, sympy.nan) or upper.has(
            sympy.oo, -sympy.oo, sympy.zoo, sympy.nan
        ):
            return cls(current, (var, lower, upper), *limits)

        rebind = {s: var for s in current.free_symbols if s.name == var.name and s != var}
        if rebind:
            current = current.xreplace(rebind)

        span = sympy.simplify(upper - lower)
        if span.has(sympy.oo, -sympy.oo, sympy.zoo, sympy.nan):
            return cls(current, (var, lower, upper), *limits)

        if span.is_number and span.is_real:
            if span < -1 or not span.is_integer:
                return cls(current, (var, lower, upper), *limits)
            if span == -1:
                current = sympy.Integer(0) if cls is sympy.Sum else sympy.Integer(1)
                continue
            n_span = int(span)
            if n_span <= _MAX_EXPLICIT_RANGE:
                current = cls(current, (var, lower, upper)).doit()
                continue
            dummy_upper = sympy.Dummy("fgl_N", integer=True, positive=True)
            sym_res = cls(current, (var, lower, dummy_upper)).doit()
            max_closed = _MAX_SUM_CLOSED_SPAN if cls is sympy.Sum else _MAX_PRODUCT_CLOSED_SPAN
            if not sym_res.has(sympy.Sum, sympy.Product) and n_span <= max_closed:
                current = sym_res.xreplace({dummy_upper: upper})
                continue
            return cls(current, (var, lower, upper), *limits)

        current = cls(current, (var, lower, upper)).doit()
        if current.has(sympy.Sum, sympy.Product) and limits:
            return cls(current, *limits)

    return current


def evaluate_finite_sums_and_products(expr):  # noqa: ANN001, ANN201
    """Evaluate bounded finite ``sympy.Sum`` / ``sympy.Product`` nodes safely with trig support."""
    return _eval_bounded_binder(_replace_reciprocal_trig(expr))


def _parse_formula_safe(source: str) -> ParsedFormula:
    try:
        parsed = parse_formula(source, "latex")
    except FormulaParseError:
        text = re.sub(r"\\lt(?![A-Za-z])", "<", source)
        text = re.sub(r"\\gt(?![A-Za-z])", ">", text)
        for src_op, dst_op in (
            ("<=", r" \leq "),
            (">=", r" \geq "),
            ("!=", r" \neq "),
            ("≤", r" \leq "),
            ("≥", r" \geq "),
            ("≠", r" \neq "),
        ):
            text = text.replace(src_op, dst_op)
        if text == source:
            raise
        parsed = parse_formula(text, "latex")
    if ast_node_count(parsed.root) > _MAX_CHECK_AST_NODES:
        raise FormulaParseError("AST_RESOURCE_LIMIT", "Formula AST exceeds verification limit.")
    return parsed


def _has_non_scalar_ast_symbol(node: AstNode, non_scalar_names: set[str]) -> bool:
    if node.kind == "symbol" and node.value:
        return node.attribute("style") in _NON_SCALAR_STYLES or node.value in non_scalar_names
    return any(_has_non_scalar_ast_symbol(c, non_scalar_names) for c in node.children)


def _prepare_ast_for_scalar_sympy(
    node: AstNode,
    *,
    non_scalar_names: set[str],
    scalar_names: set[str],
    treat_transpose_as_power: bool,
) -> tuple[AstNode, set[str]]:
    """Strip spurious matrix transpose tags on scalar ``^T`` powers before ``ast_to_sympy``."""
    extra_scalars: set[str] = set()
    prepared_children: list[AstNode] = []
    changed = False
    for child in node.children:
        c_norm, c_extra = _prepare_ast_for_scalar_sympy(
            child,
            non_scalar_names=non_scalar_names,
            scalar_names=scalar_names,
            treat_transpose_as_power=treat_transpose_as_power,
        )
        if c_norm is not child:
            changed = True
        prepared_children.append(c_norm)
        extra_scalars.update(c_extra)

    norm_children = tuple(prepared_children) if changed else node.children
    if (
        node.kind == "power"
        and len(norm_children) == 2
        and node.attribute("operation") == "transpose"
    ):
        base_node, exp_node = norm_children
        if (
            exp_node.kind == "symbol"
            and exp_node.value == "T"
            and not _has_non_scalar_ast_symbol(base_node, non_scalar_names)
            and (
                treat_transpose_as_power
                or "T" in scalar_names
                or base_node.kind != "symbol"
            )
        ):
            extra_scalars.add("T")
            attrs = tuple((k, v) for k, v in node.attributes if k != "operation")
            return (
                AstNode("power", value=node.value, children=norm_children, attributes=attrs),
                extra_scalars,
            )

    if changed:
        return (
            AstNode(
                node.kind,
                value=node.value,
                children=norm_children,
                attributes=node.attributes,
            ),
            extra_scalars,
        )
    return node, extra_scalars


def _collect_ast_symbol_names(node: AstNode, *, bound: frozenset[str] = frozenset()) -> set[str]:
    names: set[str] = set()
    if node.kind == "symbol" and node.value and node.value not in _CONSTANTS:
        if node.value not in bound and node.attribute("role") not in {
            "condition",
            "marker",
            "function",
        }:
            names.add(node.value)
        return names
    if node.kind == "subscript":
        joined = compound_subscript_name(node)
        if joined and joined not in bound:
            names.add(joined)
        return names
    if node.kind in {"sum", "product", "integral"} and len(node.children) >= 3:
        binder = node.attribute("binder")
        local_bound = bound | ({binder} if binder else set())
        lower = node.children[0]
        if lower.kind == "equals" and len(lower.children) == 2 and binder:
            names.update(_collect_ast_symbol_names(lower.children[1], bound=bound))
        else:
            names.update(_collect_ast_symbol_names(lower, bound=local_bound))
        names.update(_collect_ast_symbol_names(node.children[1], bound=bound))
        names.update(_collect_ast_symbol_names(node.children[2], bound=local_bound))
        return names
    for child in node.children:
        names.update(_collect_ast_symbol_names(child, bound=bound))
    return names


def _to_sympy_with_euler(
    node: AstNode,
    *,
    symbol_assumptions: dict[str, dict[str, object]] | None,
    replace_euler_e: bool,
):  # noqa: ANN202
    import sympy

    expr = ast_to_sympy(node, symbol_assumptions=symbol_assumptions)
    if replace_euler_e and getattr(expr, "free_symbols", None):
        e_syms = {s: sympy.E for s in expr.free_symbols if s.name == "e"}
        if e_syms:
            expr = expr.xreplace(e_syms)
    return expr


def _normalize_assumptions_dict(
    raw: Mapping[str, Mapping[str, object]] | None,
) -> dict[str, dict[str, object]] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or len(raw) > 64:
        raise ValueError("invalid symbol_assumptions")
    validated: dict[str, dict[str, object]] = {}
    allowed_keys = {"category", "domain", "nonzero", "negative", "positive", "nonnegative"}
    for raw_name, spec in raw.items():
        if not isinstance(raw_name, str) or not raw_name or len(raw_name) > 64:
            raise ValueError("invalid assumption name")
        if not isinstance(spec, Mapping) or not set(spec).issubset(allowed_keys):
            raise ValueError("invalid assumption entry")
        name = raw_name[1:] if raw_name.startswith("\\") and len(raw_name) > 1 else raw_name
        category = spec.get("category", "scalar")
        domain = spec.get("domain", "real")
        if category not in _ALLOWED_CATEGORIES or domain not in _ALLOWED_DOMAINS:
            raise ValueError("invalid assumption category or domain")
        entry: dict[str, object] = {"category": category, "domain": domain}
        for flag in ("nonzero", "negative", "positive", "nonnegative"):
            if flag in spec:
                if type(spec[flag]) is not bool:
                    raise ValueError("invalid assumption boolean")
                entry[flag] = spec[flag]
        validated[name] = entry
    return validated


def _normalize_constraints_dict(
    raw: Mapping[str, list[str]] | None,
) -> dict[str, list[str]] | None:
    if raw is None:
        return None
    cleaned = _validate_constraints(dict(raw))
    if not cleaned:
        return None
    normalized: dict[str, list[str]] = {}
    for raw_name, items in cleaned.items():
        name = raw_name[1:] if raw_name.startswith("\\") and len(raw_name) > 1 else raw_name
        normalized.setdefault(name, []).extend(items)
    return normalized


def _extract_order_chain(
    root: AstNode,
) -> tuple[Literal["order", "equals", "other"], list[tuple[AstNode, str, AstNode]]]:
    if is_order_relation(root) and len(root.children) == 2:
        chain: list[tuple[AstNode, str, AstNode]] = []
        cur = root
        while is_order_relation(cur) and len(cur.children) == 2:
            left, right = cur.children
            assert cur.value is not None
            chain.append((left, cur.value, right))
            if is_order_relation(left):
                cur = left
            else:
                break
        if len(chain) > 1:
            rev = list(reversed(chain))
            return "order", [
                (rev[idx - 1][2] if idx > 0 else l_node, op, r_node)
                for idx, (l_node, op, r_node) in enumerate(rev)
            ]
        return "order", chain
    if root.kind == "equals" and len(root.children) == 2:
        return "equals", [(root.children[0], "eq", root.children[1])]
    return "other", []


def _collect_constraint_symbol_names(constraints: dict[str, list[str]] | None) -> set[str]:
    names: set[str] = set()
    if not constraints:
        return names
    for items in constraints.values():
        for raw in items:
            for seg in _REL_SPLIT_RE.split(raw)[0::2]:
                clean = seg.strip()
                if not clean:
                    continue
                try:
                    names.update(_parse_formula_safe(clean).free_variables)
                except FormulaParseError:
                    continue
    return names


def _build_bounds_and_relations(
    assumptions: dict[str, dict[str, object]] | None,
    constraints: dict[str, list[str]] | None,
    scalar_names: set[str],
    *,
    replace_euler_e: bool,
) -> tuple[dict[str, _ScalarBound], list[_RelationConstraint], dict[str, dict[str, object]], bool]:
    import sympy

    base_assumptions = dict(assumptions or {})
    c_names = _collect_constraint_symbol_names(constraints)
    if replace_euler_e:
        c_names.discard("e")
    all_scalar_names = set(scalar_names) | c_names | set(base_assumptions)

    reviews: list[SimpleNamespace] = []
    for name in sorted(all_scalar_names):
        spec = base_assumptions.get(name, {"category": "scalar", "domain": "real"})
        pos = bool(spec.get("positive") or spec.get("domain") == "positive")
        neg = bool(spec.get("negative"))
        nonneg = bool(spec.get("nonnegative") or spec.get("domain") == "non_negative")
        if (pos and neg) or (neg and nonneg) or (
            pos and bool(spec.get("nonzero")) and spec.get("positive") is False
        ):
            return {}, [], base_assumptions, True
        cat = str(spec.get("category", "scalar"))
        if cat not in {"scalar", "index"}:
            continue
        dom = str(spec.get("domain", "real"))
        sym_cons = list((constraints or {}).get(name, []))
        for flag, tag in (
            (spec.get("positive") and dom != "positive", "positive"),
            (spec.get("nonnegative") and dom not in {"positive", "non_negative"}, "non_negative"),
            (spec.get("negative"), "negative"),
            (spec.get("nonzero"), "nonzero"),
        ):
            if flag:
                sym_cons.append(tag)
        reviews.append(
            SimpleNamespace(
                review_id=f"ineq_rev_{name}",
                symbol_name=name,
                decision="accepted",
                scope=_SYNTHETIC_SCOPE,
                reviewed_contract=SimpleNamespace(
                    name=name,
                    category=cat,
                    domain=dom,
                    shape=(),
                    constraints=sym_cons,
                    scope=_SYNTHETIC_SCOPE,
                ),
                reviewed_at=_SYNTHETIC_REVIEW_ORDER,
            )
        )

    extra_items = [
        item
        for owner, items in (constraints or {}).items()
        if owner not in all_scalar_names
        for item in items
    ]
    if extra_items:
        anchor = sorted(all_scalar_names)[0] if all_scalar_names else "_ctx"
        existing = next((r for r in reviews if r.symbol_name == anchor), None)
        if existing is not None:
            existing.reviewed_contract.constraints = [
                *existing.reviewed_contract.constraints,
                *extra_items,
            ]
        else:
            reviews.append(
                SimpleNamespace(
                    review_id=f"ineq_rev_{anchor}",
                    symbol_name=anchor,
                    decision="accepted",
                    scope=_SYNTHETIC_SCOPE,
                    reviewed_contract=SimpleNamespace(
                        name=anchor,
                        category="scalar",
                        domain="real",
                        shape=(),
                        constraints=extra_items,
                        scope=_SYNTHETIC_SCOPE,
                    ),
                    reviewed_at=_SYNTHETIC_REVIEW_ORDER,
                )
            )

    bounds, relations = _parse_structured_constraints(reviews, scope=_SYNTHETIC_SCOPE)
    built = build_symbol_assumptions(reviews, scope=_SYNTHETIC_SCOPE)
    merged = {**built, **base_assumptions}
    for name, b_spec in built.items():
        if name in base_assumptions:
            merged[name] = {**base_assumptions[name], **b_spec}

    if replace_euler_e:
        e_map = {sympy.Symbol("e", real=True): sympy.E, sympy.Symbol("e"): sympy.E}
        relations = [
            _RelationConstraint(
                lhs=rel.lhs.xreplace(e_map), op=rel.op, rhs=rel.rhs.xreplace(e_map)
            )
            for rel in relations
        ]

    contradictory = any(b.is_empty() for b in bounds.values()) or _relations_are_contradictory(
        relations, set(all_scalar_names)
    )
    return bounds, relations, merged, contradictory


def _sign_from_fast_assumptions(expr) -> SignKind:  # noqa: ANN001
    if expr == 0 or expr.is_zero is True:
        return "zero"
    for attr, sign in (
        ("is_positive", "positive"),
        ("is_negative", "negative"),
        ("is_nonnegative", "nonnegative"),
        ("is_nonpositive", "nonpositive"),
    ):
        if getattr(expr, attr, None) is True:
            return sign  # type: ignore[return-value]
    return "unknown"


def _const_sign_certified(expr) -> Literal["positive", "negative", "zero", "unknown"]:  # noqa: ANN001
    import sympy

    if getattr(expr, "free_symbols", None) or expr.has(sympy.zoo, sympy.oo, -sympy.oo, sympy.nan):
        return "unknown"
    fast = _sign_from_fast_assumptions(expr)
    if fast in {"positive", "negative", "zero"}:
        return fast
    simp = _simplify_difference(expr, use_domain_rules=True)
    fast_s = _sign_from_fast_assumptions(simp)
    return fast_s if fast_s in {"positive", "negative", "zero"} else "unknown"


def _sign_from_relation_match(
    expr,  # noqa: ANN001
    relations: list[_RelationConstraint],
) -> SignKind:
    import sympy

    if not getattr(expr, "free_symbols", None):
        return "unknown"
    plain_map = {s: sympy.Symbol(s.name, real=True) for s in expr.free_symbols}
    norm_expr = sympy.together(expr.xreplace(plain_map))
    for rel in relations:
        rel_sign = _REL_SIGN_MAP.get(rel.op)
        if rel_sign is None:
            continue
        rel_diff = sympy.expand(rel.lhs - rel.rhs)
        if rel_diff == 0:
            continue
        try:
            ratio = sympy.cancel(norm_expr / rel_diff)
            if not ratio.free_symbols and not ratio.has(sympy.oo, -sympy.oo, sympy.zoo, sympy.nan):
                r_sign = _const_sign_certified(ratio)
                if r_sign == "positive":
                    return rel_sign
                if r_sign == "negative":
                    return _FLIP_SIGN[rel_sign]
        except Exception:
            pass

        for mult, base_sign in ((1, rel_sign), (-1, _FLIP_SIGN[rel_sign])):
            shift = sympy.simplify(norm_expr - mult * rel_diff)
            if not getattr(shift, "free_symbols", None):
                s_sign = _const_sign_certified(shift)
                if (base_sign == "negative" and s_sign in {"zero", "negative"}) or (
                    base_sign == "nonpositive" and s_sign == "negative"
                ):
                    return "negative"
                if base_sign == "nonpositive" and s_sign == "zero":
                    return "nonpositive"
                if (base_sign == "positive" and s_sign in {"zero", "positive"}) or (
                    base_sign == "nonnegative" and s_sign == "positive"
                ):
                    return "positive"
                if base_sign == "nonnegative" and s_sign == "zero":
                    return "nonnegative"
    return "unknown"


def _combine_mul_signs(signs: list[SignKind]) -> SignKind:
    if any(s == "unknown" for s in signs):
        return "unknown"
    if any(s == "zero" for s in signs):
        return "zero"
    strict = all(s in {"positive", "negative"} for s in signs)
    is_neg = sum(1 for s in signs if s in {"negative", "nonpositive"}) % 2 == 1
    return ("negative" if strict else "nonpositive") if is_neg else (
        "positive" if strict else "nonnegative"
    )


def _combine_add_signs(signs: list[SignKind]) -> SignKind:
    if any(s == "unknown" for s in signs):
        return "unknown"
    if all(s == "zero" for s in signs):
        return "zero"
    if all(s in {"positive", "nonnegative", "zero"} for s in signs):
        return "positive" if any(s == "positive" for s in signs) else "nonnegative"
    if all(s in {"negative", "nonpositive", "zero"} for s in signs):
        return "negative" if any(s == "negative" for s in signs) else "nonpositive"
    return "unknown"


def _infer_sign(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    *,
    depth: int = 0,
) -> SignKind:
    import sympy

    if expr.has(sympy.zoo, sympy.oo, -sympy.oo, sympy.nan):
        return "unknown"
    if not getattr(expr, "free_symbols", None):
        return _const_sign_certified(expr)

    fast = _sign_from_fast_assumptions(expr)
    if fast in {"positive", "negative", "zero"}:
        return fast
    rel_sign = _sign_from_relation_match(expr, relations)
    if rel_sign in {"positive", "negative", "zero"}:
        return rel_sign

    if depth < 4:
        try:
            factored = sympy.factor(sympy.together(expr))
            num, den = sympy.fraction(factored)
            if den != 1:
                den_sign = _infer_sign(den, bounds, relations, depth=depth + 1)
                if den_sign not in {"positive", "negative"}:
                    return "unknown"
                num_sign = _infer_sign(num, bounds, relations, depth=depth + 1)
                mul_sign = _combine_mul_signs([num_sign, den_sign])
                if mul_sign != "unknown":
                    return mul_sign
            elif isinstance(factored, sympy.Mul):
                mul_sign = _combine_mul_signs(
                    [_infer_sign(a, bounds, relations, depth=depth + 1) for a in factored.args]
                )
                if mul_sign != "unknown":
                    return mul_sign
            elif factored != expr:
                fac_fast = _sign_from_fast_assumptions(factored)
                if fac_fast in {"positive", "negative", "zero"}:
                    return fac_fast
        except Exception:
            pass

        if isinstance(expr, sympy.Pow):
            base_sign = _infer_sign(expr.base, bounds, relations, depth=depth + 1)
            if base_sign == "positive" and expr.exp.is_real is True:
                return "positive"
            if isinstance(expr.exp, sympy.Integer):
                exp_i = int(expr.exp)
                if exp_i < 0 and base_sign not in {"positive", "negative"}:
                    return "unknown"
                if exp_i % 2 == 0 and expr.base.is_real is True:
                    if base_sign in {"positive", "negative"}:
                        return "positive"
                    return "zero" if base_sign == "zero" else "nonnegative"
                if exp_i % 2 == 1 and base_sign != "unknown":
                    return base_sign

        if isinstance(expr, sympy.exp) and expr.args[0].is_real is True:
            return "positive"
        if isinstance(expr, sympy.Add):
            combined = _combine_add_signs(
                [_infer_sign(a, bounds, relations, depth=depth + 1) for a in expr.args]
            )
            if combined != "unknown":
                return combined

    if depth < 3 and not expr.has(sympy.Sum, sympy.Product):
        for subs in _build_reparam_views(expr, bounds, relations):
            try:
                transformed = sympy.factor(sympy.together(sympy.expand(expr.subs(subs))))
            except Exception:
                continue
            t_sign = _sign_from_fast_assumptions(transformed)
            if t_sign != "unknown":
                return t_sign

    return rel_sign if rel_sign != "unknown" else fast


def _analytic_upper_bound_sign(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    *,
    strict: bool,
) -> bool:
    """Apply universal convexity upper bounds: ``log(u) <= u - 1`` and ``-exp(v) <= -(1 + v)``."""
    import sympy

    bounded_terms: list[object] = []
    strict_gap = False
    changed = False

    for term in sympy.Add.make_args(sympy.expand(expr)):
        factors = list(sympy.Mul.make_args(term))
        logs = [f for f in factors if isinstance(f, sympy.log) and len(f.args) == 1]
        exps = [f for f in factors if isinstance(f, sympy.exp) and len(f.args) == 1]
        replaced = False
        if len(logs) == 1:
            lf = logs[0]
            rest = sympy.Mul(*(f for f in factors if f is not lf))
            if not rest.has(sympy.log) and all(s.is_real is True for s in lf.args[0].free_symbols):
                rs = _infer_sign(rest, bounds, relations)
                if (
                    rs in {"positive", "nonnegative"}
                    and _infer_sign(lf.args[0], bounds, relations) == "positive"
                ):
                    changed = replaced = True
                    if rs == "positive" and _infer_sign(lf.args[0] - 1, bounds, relations) in {
                        "positive",
                        "negative",
                    }:
                        strict_gap = True
                    bounded_terms.append(rest * (lf.args[0] - 1))
        elif len(exps) == 1:
            ef = exps[0]
            rest = sympy.Mul(*(f for f in factors if f is not ef))
            if not rest.has(sympy.exp) and ef.args[0].is_real is True:
                rs = _infer_sign(rest, bounds, relations)
                if rs in {"negative", "nonpositive"}:
                    changed = replaced = True
                    if rs == "negative" and _infer_sign(ef.args[0], bounds, relations) in {
                        "positive",
                        "negative",
                    }:
                        strict_gap = True
                    bounded_terms.append(rest * (1 + ef.args[0]))
        if not replaced:
            bounded_terms.append(term)

    if not changed:
        return False
    upper_sign = _infer_sign(sympy.Add(*bounded_terms), bounds, relations)
    return upper_sign == "negative" or (
        upper_sign in {"nonpositive", "zero"} and (not strict or strict_gap)
    )


def _z3_expr_degree(expr) -> int | None:  # noqa: ANN001
    import sympy

    if isinstance(expr, (sympy.Integer, sympy.Rational)):
        return 0
    if isinstance(expr, sympy.Float):
        return 0 if _sympy_expr_to_fraction(expr) is not None else None
    if isinstance(expr, sympy.Symbol):
        return 1
    if isinstance(expr, sympy.Add):
        degs = [_z3_expr_degree(a) for a in expr.args]
        return max(degs) if all(d is not None for d in degs) else None  # type: ignore[type-var]
    if isinstance(expr, sympy.Mul):
        degs = [_z3_expr_degree(a) for a in expr.args]
        return sum(degs) if all(d is not None for d in degs) else None  # type: ignore[arg-type]
    if isinstance(expr, sympy.Pow) and isinstance(expr.exp, sympy.Integer):
        exp_i = int(expr.exp)
        if abs(exp_i) > 8:
            return None
        base_deg = _z3_expr_degree(expr.base)
        return None if base_deg is None else base_deg * abs(exp_i)
    return None


def _is_linear_int_poly(expr) -> bool:  # noqa: ANN001
    import sympy

    if isinstance(expr, (sympy.Integer, sympy.Symbol)):
        return True
    if isinstance(expr, sympy.Add):
        return all(_is_linear_int_poly(a) for a in expr.args)
    if isinstance(expr, sympy.Mul):
        return (
            all(_is_linear_int_poly(a) for a in expr.args)
            and sum(1 for a in expr.args if getattr(a, "free_symbols", None)) <= 1
        )
    if isinstance(expr, sympy.Pow):
        return (
            isinstance(expr.exp, sympy.Integer)
            and int(expr.exp) == 1
            and _is_linear_int_poly(expr.base)
        )
    return False


def _has_neg_or_zero_pow(expr) -> bool:  # noqa: ANN001
    import sympy

    return any(
        isinstance(node, sympy.Pow)
        and isinstance(node.exp, sympy.Integer)
        and int(node.exp) <= 0
        for node in sympy.preorder_traversal(expr)
    )


def _try_z3_prove(
    lhs,  # noqa: ANN001
    rhs,  # noqa: ANN001
    *,
    strict: bool,
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    eval_assumptions: Mapping[str, dict[str, object]],
    deadline: float | None = None,
) -> bool | None:
    now = time.monotonic()
    effective_deadline = (now + 2.0) if deadline is None else deadline
    if now >= effective_deadline or any(b.is_empty() for b in bounds.values()):
        return None
    z3_deadline = min(effective_deadline, now + 2.0)

    try:
        import z3  # type: ignore[import-not-found]
    except ImportError:
        return None
    import sympy

    all_syms = sorted(
        {s.name for s in (lhs.free_symbols | rhs.free_symbols)}
        | {s.name for rel in relations for s in (rel.lhs.free_symbols | rel.rhs.free_symbols)}
    )
    if len(all_syms) > 8 or any(
        eval_assumptions.get(n, {}).get("domain") == "complex" for n in all_syms
    ):
        return None

    all_exprs = [lhs, rhs, *(rel.lhs for rel in relations), *(rel.rhs for rel in relations)]
    for expr in all_exprs:
        deg = _z3_expr_degree(expr)
        if deg is None or deg > 8:
            return None

    def _bound_is_int(b: _ScalarBound | None) -> bool:
        if b is None:
            return True
        if b.lower is not None and b.lower.denominator != 1:
            return False
        if b.upper is not None and b.upper.denominator != 1:
            return False
        return all(ex.denominator == 1 for ex in b.excluded)

    # Pure QF_LIA when all vars/bounds are integers and expressions are linear integer polys;
    # otherwise pure QF_NRA (Real/Q) to avoid QF_NIRA sort mixing (sound: ∀x∈ℝ P => ∀x∈ℤ P).
    use_int = (
        all(eval_assumptions.get(n, {}).get("domain") == "integer" for n in all_syms)
        and all(_bound_is_int(bounds.get(n)) for n in all_syms)
        and all(_is_linear_int_poly(expr) for expr in all_exprs)
    )

    solver = z3.Solver()
    solver.set("threads", 1)

    def _check_with_budget() -> object:
        cur = time.monotonic()
        if cur >= z3_deadline:
            raise TimeoutError("z3 deadline exceeded")
        rem_total_ms = int((z3_deadline - cur) * 1000)
        if rem_total_ms <= 0:
            raise TimeoutError("z3 deadline exceeded")
        per_check_ms = min(rem_total_ms, max(200, int((effective_deadline - cur) * 500)))
        solver.set("timeout", per_check_ms)
        return solver.check()

    def to_z3(expr):  # noqa: ANN001, ANN202
        if isinstance(expr, sympy.Integer):
            return z3.IntVal(int(expr)) if use_int else z3.RealVal(int(expr))
        if isinstance(expr, sympy.Rational):
            if use_int:
                raise ValueError("rational in integer mode")
            return z3.Q(int(expr.p), int(expr.q))
        if isinstance(expr, sympy.Float):
            if use_int:
                raise ValueError("float in integer mode")
            frac = _sympy_expr_to_fraction(expr)
            if frac is None:
                raise ValueError("unbounded float in z3")
            return z3.Q(frac.numerator, frac.denominator)
        if isinstance(expr, sympy.Symbol):
            return env[expr.name]
        if isinstance(expr, sympy.Add):
            acc = to_z3(expr.args[0])
            for a in expr.args[1:]:
                acc = acc + to_z3(a)
            return acc
        if isinstance(expr, sympy.Mul):
            acc = to_z3(expr.args[0])
            for a in expr.args[1:]:
                acc = acc * to_z3(a)
            return acc
        if isinstance(expr, sympy.Pow) and isinstance(expr.exp, sympy.Integer):
            exp_i = int(expr.exp)
            if abs(exp_i) > 8:
                raise ValueError("exponent degree limit exceeded")
            if use_int and exp_i != 1:
                raise ValueError("non-linear power in integer mode")
            base_z = to_z3(expr.base)
            if exp_i <= 0:
                if use_int:
                    raise ValueError("division unsupported in integer mode")
                # Never let Z3's total div0 silently prove a zero-denominator hole.
                solver.push()
                try:
                    solver.add(base_z == z3.RealVal(0))
                    den_res = _check_with_budget()
                finally:
                    solver.pop()
                if den_res != z3.unsat:
                    raise ValueError("denominator not proved nonzero")
                if exp_i == 0:
                    return z3.RealVal(1)
            res = base_z
            for _ in range(abs(exp_i) - 1):
                res = res * base_z
            return res if exp_i > 0 else (z3.RealVal(1) / res)
        raise ValueError("unsupported z3 expr")

    env = {n: z3.Int(n) if use_int else z3.Real(n) for n in all_syms}
    zero_val = z3.IntVal(0) if use_int else z3.RealVal(0)
    for name in all_syms:
        b = bounds.get(name)
        if b is not None:
            if b.lower is not None:
                lo_z = (
                    z3.IntVal(b.lower.numerator)
                    if use_int
                    else z3.Q(b.lower.numerator, b.lower.denominator)
                )
                solver.add(env[name] > lo_z if b.lower_strict else env[name] >= lo_z)
            if b.upper is not None:
                hi_z = (
                    z3.IntVal(b.upper.numerator)
                    if use_int
                    else z3.Q(b.upper.numerator, b.upper.denominator)
                )
                solver.add(env[name] < hi_z if b.upper_strict else env[name] <= hi_z)
            for ex in b.excluded:
                ex_z = (
                    z3.IntVal(ex.numerator)
                    if use_int
                    else z3.Q(ex.numerator, ex.denominator)
                )
                solver.add(env[name] != ex_z)
        spec = eval_assumptions.get(name, {})
        if spec.get("positive") or spec.get("domain") == "positive":
            solver.add(env[name] > zero_val)
        elif spec.get("negative"):
            solver.add(env[name] < zero_val)
        elif spec.get("nonnegative") or spec.get("domain") == "non_negative":
            solver.add(env[name] >= zero_val)
        if spec.get("nonzero"):
            solver.add(env[name] != zero_val)

    def _add_relation(rel: _RelationConstraint) -> None:
        rl, rr = to_z3(rel.lhs), to_z3(rel.rhs)
        ops = {
            "<": rl < rr,
            "<=": rl <= rr,
            ">": rl > rr,
            ">=": rl >= rr,
            "!=": rl != rr,
            "==": rl == rr,
            "=": rl == rr,
        }
        if rel.op not in ops:
            raise ValueError("unsupported z3 relation")
        solver.add(ops[rel.op])

    try:
        div_relations: list[_RelationConstraint] = []
        for rel in relations:
            if _has_neg_or_zero_pow(rel.lhs) or _has_neg_or_zero_pow(rel.rhs):
                div_relations.append(rel)
            else:
                _add_relation(rel)
        for rel in div_relations:
            _add_relation(rel)

        # Prevent Vacuous Truth: premises themselves must be strictly satisfiable.
        if _check_with_budget() != z3.sat:
            return None

        zl, zr = to_z3(lhs), to_z3(rhs)
        solver.push()
        try:
            solver.add(zl >= zr if strict else zl > zr)
            return True if _check_with_budget() == z3.unsat else None
        finally:
            solver.pop()
    except Exception:
        return None


def _is_proved_nonzero(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> bool:
    import sympy

    if _infer_sign(expr, bounds, relations) in {"positive", "negative"}:
        return True
    if isinstance(expr, sympy.Symbol):
        b = bounds.get(expr.name)
        return bool(expr.is_nonzero is True or (b is not None and Fraction(0) in b.excluded))
    return False


def _has_unsafe_denominator_or_nonreal(
    expr,  # noqa: ANN001
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
) -> bool:
    import sympy

    if expr.has(sympy.I, sympy.zoo, sympy.oo, -sympy.oo, sympy.nan):
        return True
    for node in sympy.preorder_traversal(expr):
        if isinstance(node, sympy.Pow):
            if _infer_sign(node.exp, bounds, relations) in {
                "negative",
                "nonpositive",
                "unknown",
            } and not _is_proved_nonzero(node.base, bounds, relations):
                return True
            if not isinstance(node.exp, sympy.Integer) and _infer_sign(
                node.base, bounds, relations
            ) not in {"positive", "nonnegative"}:
                return True
        elif isinstance(node, sympy.log) and (
            len(node.args) != 1 or _infer_sign(node.args[0], bounds, relations) != "positive"
        ):
            return True
    return False


# ponytail: compact algebraic/reparam/exp-log convexity core + optional Z3 hook;
# named/nonlinear textbook inequalities delegate to Z3 or Lean 4 Mathlib rather than Python rules.
def _prove_leq_or_lt(
    lhs,  # noqa: ANN001
    rhs,  # noqa: ANN001
    *,
    strict: bool,
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    eval_assumptions: Mapping[str, dict[str, object]],
    deadline: float,
    depth: int = 0,
) -> Literal["sympy", "z3_unsat"] | None:
    """Attempt sound proof of ``lhs < rhs`` (if ``strict``) or ``lhs <= rhs``."""
    import sympy

    if time.monotonic() > deadline or depth > 2:
        return None

    diff = lhs - rhs
    sign = _infer_sign(diff, bounds, relations)
    if sign == "negative" or (not strict and sign in {"nonpositive", "zero"}):
        return "sympy"
    if _analytic_upper_bound_sign(diff, bounds, relations, strict=strict):
        return "sympy"

    if depth == 0 and isinstance(lhs, sympy.Add):
        for term in lhs.args:
            neg_sign = _infer_sign(-term, bounds, relations)
            if neg_sign in {"positive", "nonnegative"}:
                rest_lhs = sympy.Add(*(t for t in lhs.args if t is not term))
                sub_method = _prove_leq_or_lt(
                    rest_lhs,
                    rhs,
                    strict=strict and neg_sign != "positive",
                    bounds=bounds,
                    relations=relations,
                    eval_assumptions=eval_assumptions,
                    deadline=deadline,
                    depth=depth + 1,
                )
                if sub_method is not None:
                    return sub_method

    if (lhs.has(sympy.exp, sympy.Pow) or rhs.has(sympy.exp, sympy.Pow)) and (
        _infer_sign(lhs, bounds, relations) == "positive"
        and _infer_sign(rhs, bounds, relations) == "positive"
    ):
        log_diff = sympy.expand_log(sympy.log(lhs), force=False) - sympy.expand_log(
            sympy.log(rhs), force=False
        )
        log_sign = _infer_sign(log_diff, bounds, relations)
        if log_sign == "negative" or (not strict and log_sign in {"nonpositive", "zero"}):
            return "sympy"
        if _analytic_upper_bound_sign(log_diff, bounds, relations, strict=strict):
            return "sympy"

    if depth == 0 and (
        _try_z3_prove(
            lhs,
            rhs,
            strict=strict,
            bounds=bounds,
            relations=relations,
            eval_assumptions=eval_assumptions,
            deadline=deadline,
        )
        is True
    ):
        return "z3_unsat"
    return None


def _satisfies_bound(val, bound: _ScalarBound | None) -> bool:  # noqa: ANN001
    if bound is None:
        return True
    frac = _sympy_expr_to_fraction(val)
    if frac is None:
        return False
    if bound.lower is not None and (
        frac < bound.lower or (bound.lower_strict and frac == bound.lower)
    ):
        return False
    if bound.upper is not None and (
        frac > bound.upper or (bound.upper_strict and frac == bound.upper)
    ):
        return False
    return frac not in bound.excluded


def _filtered_candidate_pool(
    name: str,
    spec: dict[str, object],
    bound: _ScalarBound | None,
    constraints: dict[str, list[str]] | None,
) -> list[object]:
    import sympy

    extras: list[object] = [1, 0, -1, sympy.Rational(1, 3), sympy.Rational(1, 4)]
    if bound is not None:
        lo, hi = bound.lower, bound.upper
        if lo is not None and hi is not None and lo < hi:
            extras.extend([(lo + hi) / 2, (lo + 2 * hi) / 3, (2 * lo + hi) / 3])
        elif lo is not None:
            extras.extend([lo, lo + 1, lo + 2])
        elif hi is not None:
            extras.extend([hi, hi - 1, hi - 2])

    base_pool = _scalar_candidate_pool(name, spec, constraints)
    seen: set[object] = set()
    ordered: list[object] = []
    for raw_v in (*extras, *base_pool):
        r = (
            sympy.Rational(raw_v.numerator, raw_v.denominator)
            if isinstance(raw_v, Fraction)
            else raw_v
            if isinstance(raw_v, sympy.Basic)
            else sympy.Rational(raw_v)
        )
        if r not in seen and _symbol_satisfies_domain(r, spec) and _satisfies_bound(r, bound):
            seen.add(r)
            ordered.append(r)
    return ordered[:14]


def _relations_hold(point: dict[str, object], relations: list[_RelationConstraint]) -> bool:
    for rel in relations:
        if any(s.name not in point for s in rel.lhs.free_symbols | rel.rhs.free_symbols):
            return False
        try:
            lval = rel.lhs.subs({s: point[s.name] for s in rel.lhs.free_symbols})
            rval = rel.rhs.subs({s: point[s.name] for s in rel.rhs.free_symbols})
            ds = _const_sign_certified(lval - rval)
            allowed = {
                "<": {"negative"},
                "<=": {"negative", "zero"},
                ">": {"positive"},
                ">=": {"positive", "zero"},
                "!=": {"positive", "negative"},
            }.get(rel.op)
            if allowed is not None and ds not in allowed:
                return False
        except Exception:
            return False
    return True


def _point_satisfies_all(
    point: dict[str, object],
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    constraints: dict[str, list[str]] | None,
    assumptions: dict[str, dict[str, object]],
    *,
    replace_euler_e: bool,
) -> bool:
    for name, val in point.items():
        spec = _lookup_spec(name, assumptions)
        if spec is None or not _symbol_satisfies_domain(val, spec) or not _satisfies_bound(
            val, bounds.get(name)
        ):
            return False
    if not _relations_hold(point, relations):
        return False
    if constraints:
        remaining: dict[str, list[str]] = {}
        for owner, items in constraints.items():
            for raw in items:
                if re.search(r"\\in(?![A-Za-z])|∈", raw):
                    continue
                if replace_euler_e and re.search(r"\be\b", raw):
                    # Order relations referencing Euler's ``e`` are checked via ``relations`` above.
                    if not _REL_SPLIT_RE.search(raw):
                        return False
                    continue
                remaining.setdefault(owner, []).append(raw)
        if remaining and not _point_satisfies_constraints(point, remaining, assumptions):
            return False
    return True


def _format_counterexample(
    assignments: dict[str, str],
    lval,  # noqa: ANN001
    rval,  # noqa: ANN001
) -> dict[str, object] | None:
    l_str, r_str, d_str = (
        _format_sympy_scalar(lval),
        _format_sympy_scalar(rval),
        _format_sympy_scalar(lval - rval),
    )
    if (
        not assignments
        or len(assignments) > 16
        or None in (l_str, r_str, d_str)
        or not all(
            _COUNTEREXAMPLE_KEY_RE.fullmatch(k) and _COUNTEREXAMPLE_VAL_RE.fullmatch(v)
            for k, v in assignments.items()
        )
        or any(not _COUNTEREXAMPLE_VAL_RE.fullmatch(s) for s in (l_str, r_str, d_str))  # type: ignore[arg-type]
        or _ZERO_COUNTEREXAMPLE_RE.fullmatch(str(d_str).strip()) is not None
    ):
        return None
    return {
        "outcome": "refuted",
        "counterexample": {
            "method": "numeric_substitution",
            "assignments": assignments,
            "lhs_value": l_str,
            "rhs_value": r_str,
            "difference": d_str,
        },
    }


def _check_constant_refutation(lhs, rhs, op: str) -> dict[str, object] | None:  # noqa: ANN001
    import sympy

    diff = lhs - rhs
    diff_sign = _const_sign_certified(diff)
    violated = (
        (op in {"lt", "leq"} and diff_sign == "positive")
        or (op in {"gt", "geq"} and diff_sign == "negative")
        or (op == "eq" and diff_sign in {"positive", "negative"})
    )
    if not violated:
        return None
    simp = _simplify_difference(diff, use_domain_rules=True)
    if isinstance(simp, sympy.Rational) and _EXACT_RATIONAL_RE.fullmatch(str(simp)):
        return {
            "outcome": "refuted",
            "counterexample": {"method": "exact_constant_difference", "difference": str(simp)},
        }
    marker = (
        {"e": "2.7182818"}
        if lhs.has(sympy.E) or rhs.has(sympy.E)
        else {"pi": "3.1415927"}
        if lhs.has(sympy.pi) or rhs.has(sympy.pi)
        else {"constant": "1"}
    )
    return _format_counterexample(marker, lhs, rhs)


def _sample_inequality_counterexample(
    lhs,  # noqa: ANN001
    rhs,  # noqa: ANN001
    op: str,
    bounds: Mapping[str, _ScalarBound],
    relations: list[_RelationConstraint],
    constraints: dict[str, list[str]] | None,
    assumptions: dict[str, dict[str, object]],
    *,
    replace_euler_e: bool,
    deadline: float,
) -> dict[str, object] | None:
    import sympy

    syms = sorted({s.name for s in (lhs.free_symbols | rhs.free_symbols)})
    if not syms or len(syms) > 12:
        return None
    pools: dict[str, list[object]] = {}
    for name in syms:
        spec = _lookup_spec(name, assumptions)
        if spec is None or spec.get("category") not in {"scalar", "index"}:
            return None
        pool = _filtered_candidate_pool(name, spec, bounds.get(name), constraints)
        if not pool:
            return None
        pools[name] = pool

    candidate_points: list[dict[str, object]] = (
        [{syms[0]: v} for v in pools[syms[0]]]
        if len(syms) == 1
        else [
            {name: pools[name][(step + i) % len(pools[name])] for i, name in enumerate(syms)}
            for step in range(max(len(p) for p in pools.values()))
        ]
    )
    if len(syms) > 1:
        top_k = 4 if len(syms) <= 4 else 3 if len(syms) <= 6 else 2
        for combo in product(*(pools[n][:top_k] for n in syms)):
            candidate_points.append(dict(zip(syms, combo, strict=True)))
            if len(candidate_points) >= _MAX_SAMPLE_EVALS * 2:
                break

    seen_pts: set[tuple[object, ...]] = set()
    evals = 0
    for pt in candidate_points:
        if evals >= _MAX_SAMPLE_EVALS or time.monotonic() > deadline:
            break
        key = tuple(pt[n] for n in syms)
        if key in seen_pts:
            continue
        seen_pts.add(key)
        if not _point_satisfies_all(
            pt, bounds, relations, constraints, assumptions, replace_euler_e=replace_euler_e
        ):
            continue
        evals += 1
        try:
            lval = lhs.subs({s: pt[s.name] for s in lhs.free_symbols})
            rval = rhs.subs({s: pt[s.name] for s in rhs.free_symbols})
            if lval.free_symbols or rval.free_symbols or lval.has(
                sympy.zoo, sympy.oo, -sympy.oo, sympy.nan
            ) or rval.has(sympy.zoo, sympy.oo, -sympy.oo, sympy.nan):
                continue
            lc, rc = complex(lval.evalf(30)), complex(rval.evalf(30))
            if (
                not (math.isfinite(lc.real) and math.isfinite(rc.real))
                or abs(lc.imag) > 1e-18
                or abs(rc.imag) > 1e-18
            ):
                continue
            ds = _const_sign_certified(lval - rval)
            if not (
                (op in {"lt", "leq"} and ds == "positive")
                or (op in {"gt", "geq"} and ds == "negative")
                or (op == "eq" and ds in {"positive", "negative"})
            ):
                continue
            assign_fmt = {n: _format_sympy_scalar(pt[n]) for n in syms}
            if any(v is None for v in assign_fmt.values()):
                continue
            formatted = _format_counterexample(
                {n: str(v) for n, v in assign_fmt.items()}, lval, rval
            )
            if formatted is not None:
                return formatted
        except Exception:
            continue
    return None


def verify_inequality_pair(
    formula_a: str,
    formula_b: str | None = None,
    *,
    relation_op: str | None = None,
    symbol_assumptions: dict[str, dict[str, object]] | None = None,
    symbol_constraints: dict[str, list[str]] | None = None,
    sample_counterexamples: bool = True,
    timeout_note: bool = False,
) -> dict[str, object]:
    """Verify an inequality or finite-sum relation/pair soundly and fail-closed."""
    deadline = time.monotonic() + _DEFAULT_DEADLINE_SECONDS
    try:
        norm_assumptions = _normalize_assumptions_dict(symbol_assumptions)
        norm_constraints = _normalize_constraints_dict(symbol_constraints)
    except ValueError:
        return {"outcome": "error", "error_code": "INVALID_ASSUMPTIONS"}

    if not isinstance(formula_a, str) or (formula_b is not None and not isinstance(formula_b, str)):
        return {"outcome": "unsupported", "error_code": "INVALID_FORMULA"}

    try:
        parsed_a = _parse_formula_safe(formula_a)
        parsed_b = _parse_formula_safe(formula_b) if formula_b is not None else None
    except FormulaParseError as exc:
        return {"outcome": "unsupported", "error_code": exc.code}

    pairs: list[tuple[AstNode, Literal["lt", "leq", "gt", "geq", "eq"], AstNode]] = []
    if parsed_b is None:
        if relation_op is not None:
            return {"outcome": "unsupported", "error_code": "INVALID_INEQUALITY_INPUT"}
        kind, chain = _extract_order_chain(parsed_a.root)
        if kind == "other" or not chain:
            return {"outcome": "unsupported", "error_code": "EXPECTED_ORDER_RELATION"}
        pairs = [(lhs, op, rhs) for lhs, op, rhs in chain]  # type: ignore[misc]
    elif relation_op is not None:
        canon_op = _RELATION_OP_ALIASES.get(relation_op.strip())
        if canon_op is None:
            return {"outcome": "unsupported", "error_code": "UNSUPPORTED_RELATION"}
        if is_order_relation(parsed_a.root) or is_order_relation(parsed_b.root):
            return {"outcome": "unsupported", "error_code": "NESTED_RELATION_UNSUPPORTED"}
        pairs = [(parsed_a.root, canon_op, parsed_b.root)]
    else:
        kind_a, chain_a = _extract_order_chain(parsed_a.root)
        kind_b, chain_b = _extract_order_chain(parsed_b.root)
        if kind_a == "other" and kind_b == "other":
            pairs = [(parsed_a.root, "eq", parsed_b.root)]
        elif kind_a == "equals" and kind_b == "equals" and len(chain_a) == len(chain_b) == 1:
            pairs = [
                (
                    AstNode(
                        "add",
                        children=(chain_a[0][0], AstNode("negate", children=(chain_a[0][2],))),
                    ),
                    "eq",
                    AstNode(
                        "add",
                        children=(chain_b[0][0], AstNode("negate", children=(chain_b[0][2],))),
                    ),
                )
            ]
        else:
            return {"outcome": "unsupported", "error_code": "UNSUPPORTED_RELATION"}

    is_order_check = any(op != "eq" for _, op, _ in pairs)
    support_method = (
        "sympy_assumptions_simplify"
        if (norm_assumptions or norm_constraints)
        else "sympy_simplify"
    )
    replace_euler_e = not bool(norm_assumptions and "e" in norm_assumptions)

    all_parsed = [parsed_a] + ([parsed_b] if parsed_b is not None else [])
    non_scalar_names: set[str] = set()
    declared_scalars: set[str] = set()
    for s_name, spec in (norm_assumptions or {}).items():
        if spec.get("category") in _NON_SCALAR_CATEGORIES:
            non_scalar_names.add(s_name)
        elif spec.get("category") in {"scalar", "index"}:
            declared_scalars.add(s_name)
            if is_order_check and spec.get("domain") == "complex":
                return {"outcome": "unsupported", "error_code": "COMPLEX_ORDER_UNDEFINED"}
    for pf in all_parsed:
        for psym in pf.symbols:
            if (psym.name in non_scalar_names or psym.style in _NON_SCALAR_STYLES) and (
                psym.name not in declared_scalars
            ):
                non_scalar_names.add(psym.name)

    if is_order_check and non_scalar_names and any(
        v in non_scalar_names for pf in all_parsed for v in pf.free_variables
    ):
        return {"outcome": "unsupported", "error_code": "UNSUPPORTED_NON_SCALAR_INEQUALITY"}

    scalar_names: set[str] = {
        v
        for pf in all_parsed
        for v in _collect_ast_symbol_names(pf.root)
        if v not in non_scalar_names
    }
    norm_pairs: list[tuple[AstNode, Literal["lt", "leq", "gt", "geq", "eq"], AstNode]] = []
    for lhs_ast, op, rhs_ast in pairs:
        lhs_norm, l_extra = _prepare_ast_for_scalar_sympy(
            lhs_ast,
            non_scalar_names=non_scalar_names,
            scalar_names=declared_scalars,
            treat_transpose_as_power=is_order_check,
        )
        rhs_norm, r_extra = _prepare_ast_for_scalar_sympy(
            rhs_ast,
            non_scalar_names=non_scalar_names,
            scalar_names=declared_scalars,
            treat_transpose_as_power=is_order_check,
        )
        scalar_names.update(l_extra | r_extra)
        norm_pairs.append((lhs_norm, op, rhs_norm))
    if replace_euler_e:
        scalar_names.discard("e")

    bounds, relations, eval_assumptions, contradictory = _build_bounds_and_relations(
        norm_assumptions,
        norm_constraints,
        scalar_names | declared_scalars,
        replace_euler_e=replace_euler_e,
    )
    if contradictory:
        return {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}

    sym_pairs: list[tuple[object, Literal["lt", "leq", "gt", "geq", "eq"], object]] = []
    try:
        for lhs_norm, op, rhs_norm in norm_pairs:
            lhs_sym = evaluate_finite_sums_and_products(
                _to_sympy_with_euler(
                    lhs_norm,
                    symbol_assumptions=eval_assumptions or None,
                    replace_euler_e=replace_euler_e,
                )
            )
            rhs_sym = evaluate_finite_sums_and_products(
                _to_sympy_with_euler(
                    rhs_norm,
                    symbol_assumptions=eval_assumptions or None,
                    replace_euler_e=replace_euler_e,
                )
            )
            sym_pairs.append((lhs_sym, op, rhs_sym))
    except FormulaParseError as exc:
        return {"outcome": "unsupported", "error_code": exc.code}
    except Exception:
        return {"outcome": "error", "error_code": "INEQUALITY_CONVERSION_ERROR"}

    all_supported = True
    used_z3 = False
    for lhs_sym, op, rhs_sym in sym_pairs:
        if time.monotonic() > deadline:
            return (
                {"outcome": "timeout", "error_code": "INEQUALITY_TIMEOUT"}
                if timeout_note
                else {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
            )

        if op == "eq":
            if _simplify_difference(lhs_sym - rhs_sym, use_domain_rules=True) == 0:
                continue
            all_supported = False
            ce = _check_constant_refutation(lhs_sym, rhs_sym, "eq")
            if ce is not None:
                return ce
            if sample_counterexamples:
                free_all = lhs_sym.free_symbols | rhs_sym.free_symbols  # type: ignore[attr-defined]
                sample_assump = {
                    s.name: eval_assumptions.get(s.name, {"category": "scalar", "domain": "real"})
                    for s in free_all
                    if s.name not in non_scalar_names
                }
                if len(sample_assump) == len(free_all):
                    ce = _sample_inequality_counterexample(
                        lhs_sym,
                        rhs_sym,
                        "eq",
                        bounds,
                        relations,
                        norm_constraints,
                        sample_assump,
                        replace_euler_e=replace_euler_e,
                        deadline=deadline,
                    )
                    if ce is not None:
                        return ce
            continue

        unsafe = _has_unsafe_denominator_or_nonreal(
            lhs_sym, bounds, relations
        ) or _has_unsafe_denominator_or_nonreal(rhs_sym, bounds, relations)
        if not unsafe:
            chk_lhs, chk_rhs = (lhs_sym, rhs_sym) if op in {"lt", "leq"} else (rhs_sym, lhs_sym)
            proved_by = _prove_leq_or_lt(
                chk_lhs,
                chk_rhs,
                strict=op in {"lt", "gt"},
                bounds=bounds,
                relations=relations,
                eval_assumptions=eval_assumptions,
                deadline=deadline,
            )
            if proved_by is not None:
                if proved_by == "z3_unsat":
                    used_z3 = True
                continue

        all_supported = False
        ce = _check_constant_refutation(lhs_sym, rhs_sym, op)
        if ce is not None:
            return ce
        if sample_counterexamples:
            ce = _sample_inequality_counterexample(
                lhs_sym,
                rhs_sym,
                op,
                bounds,
                relations,
                norm_constraints,
                eval_assumptions,
                replace_euler_e=replace_euler_e,
                deadline=deadline,
            )
            if ce is not None:
                return ce

    if all_supported:
        method = "z3_unsat" if used_z3 else support_method
        return {"outcome": "supported", "witness": {"method": method, "difference": "0"}}
    if timeout_note and time.monotonic() > deadline:
        return {"outcome": "timeout", "error_code": "INEQUALITY_TIMEOUT"}
    return {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}


__all__ = [
    "evaluate_finite_sums_and_products",
    "is_order_relation",
    "verify_inequality_pair",
]
