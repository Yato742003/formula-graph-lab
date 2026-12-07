"""Fixed-input subprocess worker for bounded symbolic comparisons and counterexamples."""

from __future__ import annotations

import json
import math
import re
import sys
from fractions import Fraction

from app.egraph_engine import egraph_check_equivalence
from app.formula_ast import AstNode, FormulaParseError, ParsedFormula, ast_to_sympy, parse_formula

_ALLOWED_CATEGORIES = {
    "scalar",
    "vector",
    "matrix",
    "tensor",
    "function",
    "distribution",
    "index",
}
_ALLOWED_DOMAINS = {"real", "positive", "non_negative", "complex", "integer"}
_ALLOWED_MATRIX_PROPERTIES = frozenset(
    {"hermitian", "psd", "pd", "unitary", "orthogonal", "symmetric", "density_matrix", "tr_one"}
)
_ALLOWED_RELATIONS = frozenset({"=", "<", "<=", ">", ">="})
_MAX_BATCH_STEPS = 8
_REL_SPLIT_RE = re.compile(
    r"(\\leqslant|\\geqslant|\\leq|\\geq|\\le\b|\\ge\b|\\neq|\\ne\b|<=|>=|!=|==|<|>|=)"
)
_NUM_LIT_RE = re.compile(r"-?\d+")

_MAT2 = tuple[tuple[Fraction, Fraction], tuple[Fraction, Fraction]]
_MATRIX_POOL: tuple[_MAT2, ...] = (
    ((Fraction(1), Fraction(2)), (Fraction(0), Fraction(1))),
    ((Fraction(0), Fraction(1)), (Fraction(1), Fraction(0))),
    ((Fraction(2), Fraction(1)), (Fraction(1), Fraction(3))),
    ((Fraction(1), Fraction(-1)), (Fraction(2), Fraction(1))),
    ((Fraction(3), Fraction(2)), (Fraction(-1), Fraction(1))),
    ((Fraction(0), Fraction(-1)), (Fraction(2), Fraction(1))),
)


def _validate_assumptions(raw: object) -> dict[str, dict[str, object]] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ValueError("invalid symbol_assumptions")
    validated: dict[str, dict[str, object]] = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not name or len(name) > 64 or not isinstance(spec, dict):
            raise ValueError("invalid assumption entry")
        if not set(spec).issubset(
            {
                "category",
                "domain",
                "nonzero",
                "negative",
                "positive",
                "nonnegative",
                "matrix_properties",
            }
        ):
            raise ValueError("unexpected assumption keys")
        category = spec.get("category")
        domain = spec.get("domain")
        if category not in _ALLOWED_CATEGORIES or domain not in _ALLOWED_DOMAINS:
            raise ValueError("invalid assumption category or domain")
        entry: dict[str, object] = {"category": category, "domain": domain}
        for flag in ("nonzero", "negative", "positive", "nonnegative"):
            if flag in spec:
                if type(spec[flag]) is not bool:
                    raise ValueError("invalid assumption boolean")
                entry[flag] = spec[flag]
        if "matrix_properties" in spec:
            raw_props = spec["matrix_properties"]
            if (
                not isinstance(raw_props, list)
                or len(raw_props) > 16
                or not all(
                    isinstance(p, str) and p in _ALLOWED_MATRIX_PROPERTIES
                    for p in raw_props
                )
            ):
                raise ValueError("invalid assumption matrix_properties")
            entry["matrix_properties"] = list(raw_props)
        validated[name] = entry
    return validated


def _validate_constraints(raw: object) -> dict[str, list[str]] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ValueError("invalid symbol_constraints")
    cleaned: dict[str, list[str]] = {}
    for name, items in raw.items():
        if not isinstance(name, str) or not name or len(name) > 64 or not isinstance(items, list):
            raise ValueError("invalid constraint entry")
        if len(items) > 16:
            raise ValueError("too many symbol constraints")
        entries: list[str] = []
        for item in items:
            if not isinstance(item, str) or len(item) > 160:
                raise ValueError("invalid constraint item")
            stripped = item.strip()
            if stripped:
                entries.append(stripped)
        if entries:
            cleaned[name] = entries
    return cleaned or None


def _has_matrix_or_transpose(
    node: AstNode,
    assumptions: dict[str, dict[str, object]] | None,
) -> bool:
    if assumptions and any(
        spec.get("category") in {"matrix", "vector", "tensor"} for spec in assumptions.values()
    ):
        return True
    if node.kind == "power":
        op = node.attribute("operation")
        if op == "adjoint":
            return True
        if op == "transpose":
            exp_node = node.children[1] if len(node.children) == 2 else None
            if (
                exp_node is not None
                and exp_node.kind == "symbol"
                and exp_node.value == "T"
                and assumptions
                and assumptions.get("T", {}).get("category") in {"scalar", "index"}
            ):
                return _has_matrix_or_transpose(node.children[0], assumptions)
            return True
    return any(_has_matrix_or_transpose(child, assumptions) for child in node.children)


def _uses_quantum_features(
    node: AstNode,
    assumptions: dict[str, dict[str, object]] | None,
) -> bool:
    if assumptions and any(spec.get("matrix_properties") for spec in assumptions.values()):
        return True
    if node.kind == "power" and node.attribute("operation") == "adjoint":
        return True
    if node.kind == "call" and node.children:
        fn = node.children[0]
        while fn.kind == "style" and len(fn.children) == 1:
            fn = fn.children[0]
        if fn.kind == "symbol" and fn.value in {"Tr", "tr"}:
            return True
    if node.kind == "multiply" and node.children:
        fn = node.children[0]
        while fn.kind == "style" and len(fn.children) == 1:
            fn = fn.children[0]
        if fn.kind == "symbol" and fn.value in {"Tr", "tr"} and fn.attribute("role") == "function":
            return True
    return any(_uses_quantum_features(child, None) for child in node.children)


def _simplify_difference(expr, *, use_domain_rules: bool):  # noqa: ANN001, ANN202
    """Simplify symbolically without force=True so branch cuts remain sound."""
    import sympy

    if expr.has(sympy.Sum, sympy.Product) or any(
        getattr(getattr(fn, "func", None), "__name__", "") in {"sec", "csc", "cot"}
        for fn in expr.atoms(sympy.Function)
    ):
        from app.inequality_checker import evaluate_finite_sums_and_products

        expr = evaluate_finite_sums_and_products(expr)

    if expr.has(sympy.Piecewise):
        expr = sympy.piecewise_fold(expr)
    diff = sympy.simplify(expr)
    if diff == 0:
        return diff
    if bool(diff.is_number) and diff.has(sympy.Pow):
        for constant_transform in (
            lambda e: sympy.simplify(sympy.radsimp(e)),
            lambda e: sympy.simplify(sympy.sqrtdenest(e)),
            lambda e: sympy.cancel(sympy.together(e)),
        ):
            try:
                candidate = constant_transform(diff)
                if candidate == 0:
                    return candidate
            except Exception:
                continue
    if not use_domain_rules:
        return diff
    transforms = []
    if diff.has(sympy.log):
        transforms.append(lambda e: sympy.simplify(sympy.expand_log(e, force=False)))
    if diff.has(sympy.Pow):
        transforms.append(lambda e: sympy.simplify(sympy.powdenest(e, force=False)))
    if diff.has(sympy.sin, sympy.cos, sympy.tan):
        transforms.append(lambda e: sympy.simplify(sympy.trigsimp(e)))
    if diff.has(sympy.Add) or diff.has(sympy.Mul):
        transforms.append(lambda e: sympy.cancel(sympy.together(e)))
    for transform in transforms:
        try:
            candidate = transform(diff)
            if candidate == 0:
                return candidate
        except Exception:
            continue
    return diff


def _compare_expressions(left, right, *, use_domain_rules: bool) -> dict[str, object]:  # noqa: ANN001
    import sympy

    method = "sympy_assumptions_simplify" if use_domain_rules else "sympy_simplify"
    if isinstance(left, sympy.Eq) and isinstance(right, sympy.Eq):
        lhs_diff = sympy.simplify(left.lhs - right.lhs)
        rhs_diff = sympy.simplify(left.rhs - right.rhs)
        if lhs_diff == 0 and rhs_diff == 0:
            return {"outcome": "supported", "witness": {"method": method, "difference": "0"}}
        if (
            lhs_diff == 0
            and bool(rhs_diff.is_number)
            and bool(rhs_diff.is_finite)
            and rhs_diff.is_zero is False
        ):
            return {
                "outcome": "refuted",
                "counterexample": {
                    "method": "exact_constant_difference",
                    "difference": str(rhs_diff),
                },
            }
        left_res = left.lhs - left.rhs
        right_res = right.lhs - right.rhs
        for combined in (left_res - right_res, left_res + right_res):
            rearranged = _simplify_difference(combined, use_domain_rules=use_domain_rules)
            if rearranged == 0:
                return {"outcome": "supported", "witness": {"method": method, "difference": "0"}}
        return {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}

    if isinstance(left, sympy.Eq) or isinstance(right, sympy.Eq):
        return {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}

    difference = _simplify_difference(left - right, use_domain_rules=use_domain_rules)
    if difference == 0:
        return {
            "outcome": "supported",
            "witness": {"method": method, "difference": "0"},
        }
    if (
        bool(difference.is_number)
        and bool(difference.is_finite)
        and difference.is_zero is False
    ):
        return {
            "outcome": "refuted",
            "counterexample": {
                "method": "exact_constant_difference",
                "difference": str(difference),
            },
        }
    return {
        "outcome": "unknown",
        "witness": {"method": "sympy_inconclusive"},
    }


def _should_prefer_egraph(
    left: AstNode,
    right: AstNode,
    assumptions: dict[str, dict[str, object]] | None,
) -> bool:
    """Use E-Graph equality saturation first on equations and non-commutative matrix/transpose ASTs.

    Plain algebraic expressions defer to SymPy first (preserving exact ``sympy_simplify``
    witnesses) and escalate to E-Graph when SymPy returns ``unknown`` or ``SYMPY_UNSUPPORTED``.
    """
    if left.kind == "equals" and right.kind == "equals":
        return True
    return _has_matrix_or_transpose(left, assumptions) or _has_matrix_or_transpose(
        right, assumptions
    )


def _lookup_spec(
    name: str,
    assumptions: dict[str, dict[str, object]],
) -> dict[str, object] | None:
    spec = assumptions.get(name)
    if spec is None and "_" in name:
        spec = assumptions.get(name.split("_", 1)[0])
    return spec


def _symbol_satisfies_domain(val: object, spec: dict[str, object]) -> bool:
    import sympy

    r = sympy.nsimplify(val, rational=True)
    if spec.get("positive") or spec.get("domain") == "positive":
        return bool(r > 0)
    if spec.get("negative"):
        return bool(r < 0)
    if spec.get("nonnegative") or spec.get("domain") == "non_negative":
        if spec.get("nonzero") and r == 0:
            return False
        return bool(r >= 0)
    if spec.get("nonzero") and r == 0:
        return False
    if spec.get("domain") == "integer":
        return bool(getattr(r, "is_integer", False))
    return True


def _compare_rel(lhs_num, op: str, rhs_num) -> bool:  # noqa: ANN001
    if op in {"<", r"\lt"}:
        return bool(lhs_num < rhs_num)
    if op in {"<=", r"\le", r"\leq", r"\leqslant"}:
        return bool(lhs_num <= rhs_num)
    if op in {">", r"\gt"}:
        return bool(lhs_num > rhs_num)
    if op in {">=", r"\ge", r"\geq", r"\geqslant"}:
        return bool(lhs_num >= rhs_num)
    if op in {"=", "=="}:
        return bool(lhs_num == rhs_num)
    if op in {"!=", r"\ne", r"\neq"}:
        return bool(lhs_num != rhs_num)
    return False


def _point_satisfies_constraints(
    point: dict[str, object],
    constraints: dict[str, list[str]] | None,
    assumptions: dict[str, dict[str, object]],
) -> bool:
    import sympy

    for name, val in point.items():
        spec = _lookup_spec(name, assumptions)
        if spec is None or not _symbol_satisfies_domain(val, spec):
            return False

    if not constraints:
        return True

    scalar_assumptions = {
        k: v
        for k, v in assumptions.items()
        if v.get("category") in {"scalar", "index"}
    }
    for owner, raw_list in constraints.items():
        owner_spec = _lookup_spec(owner, assumptions)
        if owner_spec is not None and owner_spec.get("category") not in {"scalar", "index"}:
            return False
        for raw in raw_list:
            parts = _REL_SPLIT_RE.split(raw)
            if len(parts) < 3 or len(parts) % 2 == 0:
                return False
            parsed_vals = []
            for expr_str in parts[0::2]:
                clean = expr_str.strip()
                if not clean:
                    return False
                try:
                    parsed = parse_formula(clean, "latex")
                    expr = ast_to_sympy(parsed.root, symbol_assumptions=scalar_assumptions)
                except FormulaParseError:
                    return False
                if any(s.name not in point for s in expr.free_symbols):
                    return False
                subs = {s: point[s.name] for s in expr.free_symbols}
                try:
                    val = expr.subs(subs)
                    if val.has(sympy.zoo, sympy.oo, -sympy.oo, sympy.nan):
                        return False
                    cval = complex(val.evalf(30))
                    if abs(cval.imag) > 1e-18 or not math.isfinite(cval.real):
                        return False
                    parsed_vals.append(val)
                except Exception:
                    return False
            ops = parts[1::2]
            for idx, op in enumerate(ops):
                if not _compare_rel(parsed_vals[idx], op, parsed_vals[idx + 1]):
                    return False
    return True


def _scalar_candidate_pool(
    name: str,
    spec: dict[str, object],
    constraints: dict[str, list[str]] | None,
) -> list[object]:
    import sympy

    domain = spec.get("domain")
    is_int = domain == "integer"
    if spec.get("positive") or domain == "positive":
        base = [2, 3, 5, 7, 11, 13, 17, 19]
        if not is_int:
            base.extend([sympy.Rational(1, 2), sympy.Rational(2, 3), sympy.Rational(3, 2)])
    elif spec.get("negative"):
        base = [-2, -3, -5, -7, -11, -13]
        if not is_int:
            base.extend([sympy.Rational(-1, 2), sympy.Rational(-3, 2)])
    elif spec.get("nonnegative") or domain == "non_negative":
        base = [2, 3, 5, 7, 11] if spec.get("nonzero") else [2, 3, 5, 0, 7]
        if not is_int:
            base.extend([sympy.Rational(1, 2), sympy.Rational(3, 2)])
    elif spec.get("nonzero"):
        base = [2, -3, 5, -7, 11, -13]
        if not is_int:
            base.extend([sympy.Rational(1, 2), sympy.Rational(-2, 3)])
    else:
        base = [2, -3, 5, 7, -11, 1]

    extra: list[object] = []
    if constraints and name in constraints:
        for raw in constraints[name]:
            for num_s in _NUM_LIT_RE.findall(raw):
                n = int(num_s)
                if abs(n) <= 10_000:
                    extra.extend([n + 1, n - 1, n + 2, n - 2])
                    if not is_int:
                        extra.extend([sympy.Rational(n) + sympy.Rational(1, 2)])
    seen: set[object] = set()
    ordered: list[object] = []
    for raw_v in (*base, *extra):
        r = sympy.Rational(raw_v) if not isinstance(raw_v, sympy.Basic) else raw_v
        if r not in seen and _symbol_satisfies_domain(r, spec):
            seen.add(r)
            ordered.append(r)
    return ordered[:14]


def _format_sympy_scalar(val: object) -> str | None:
    import sympy

    try:
        r = sympy.nsimplify(val, rational=True)
        if isinstance(r, sympy.Rational) and len(str(r)) <= 64:
            return str(r)
    except Exception:
        pass
    try:
        cval = complex(val.evalf(16))  # type: ignore[attr-defined]
        if abs(cval.imag) <= 1e-18 and math.isfinite(cval.real):
            s = f"{cval.real:.8g}"
            if len(s) <= 64 and re.fullmatch(r"^[0-9A-Za-z_.,\[\]\s/+*-]+$", s):
                return s
    except Exception:
        pass
    return None


def _find_scalar_counterexample(
    parsed_a: ParsedFormula,
    parsed_b: ParsedFormula,
    assumptions: dict[str, dict[str, object]],
    symbol_constraints: dict[str, list[str]] | None,
) -> dict[str, object] | None:
    import sympy

    try:
        lhs_expr = ast_to_sympy(parsed_a.root, symbol_assumptions=assumptions)
        rhs_expr = ast_to_sympy(parsed_b.root, symbol_assumptions=assumptions)
    except FormulaParseError:
        return None
    if isinstance(lhs_expr, sympy.Eq) or isinstance(rhs_expr, sympy.Eq):
        return None

    allowed_funcs = {
        sympy.log,
        sympy.exp,
        sympy.sqrt,
        sympy.sin,
        sympy.cos,
        sympy.tan,
        sympy.sinh,
        sympy.cosh,
        sympy.tanh,
        sympy.Abs,
        sympy.floor,
        sympy.ceiling,
    }
    for root in (lhs_expr, rhs_expr):
        for fn_node in root.atoms(sympy.Function):
            if fn_node.func not in allowed_funcs:
                return None

    syms = sorted(
        {s.name for s in (lhs_expr.free_symbols | rhs_expr.free_symbols)},
    )
    if not syms or len(syms) > 12:
        return None

    pools: dict[str, list[object]] = {}
    for name in syms:
        spec = _lookup_spec(name, assumptions)
        if spec is None or spec.get("category") not in {"scalar", "index"}:
            return None
        pool = _scalar_candidate_pool(name, spec, symbol_constraints)
        if not pool:
            return None
        pools[name] = pool

    candidate_points: list[dict[str, object]] = []
    max_len = max(len(p) for p in pools.values())
    for step in range(max_len):
        candidate_points.append(
            {
                name: pools[name][(step + i) % len(pools[name])]
                for i, name in enumerate(syms)
            }
        )
    for k in range(len(syms)):
        candidate_points.append(
            {
                name: pools[name][(k + i * 2) % len(pools[name])]
                for i, name in enumerate(syms)
            }
        )

    for pt in candidate_points[:24]:
        if not _point_satisfies_constraints(pt, symbol_constraints, assumptions):
            continue
        subs_lhs = {s: pt[s.name] for s in lhs_expr.free_symbols}
        subs_rhs = {s: pt[s.name] for s in rhs_expr.free_symbols}
        try:
            lval = lhs_expr.subs(subs_lhs)
            rval = rhs_expr.subs(subs_rhs)
            if lval.free_symbols or rval.free_symbols:
                continue
            if lval.has(sympy.zoo, sympy.oo, -sympy.oo, sympy.nan) or rval.has(
                sympy.zoo, sympy.oo, -sympy.oo, sympy.nan
            ):
                continue
            lc = complex(lval.evalf(30))
            rc = complex(rval.evalf(30))
            dc = complex((lval - rval).evalf(30))
            if not (math.isfinite(lc.real) and math.isfinite(rc.real) and math.isfinite(dc.real)):
                continue
            if any(
                (_lookup_spec(n, assumptions) or {}).get("domain") != "complex" for n in syms
            ) and (abs(lc.imag) > 1e-18 or abs(rc.imag) > 1e-18):
                continue
            scale = max(1.0, abs(lc.real), abs(rc.real))
            if abs(dc.real) <= 1e-6 * scale and abs(dc.imag) <= 1e-6 * scale:
                continue
            if sympy.simplify(lval - rval) == 0:
                continue
        except Exception:
            continue

        assign_fmt = {n: _format_sympy_scalar(pt[n]) for n in syms}
        l_str = _format_sympy_scalar(lval)
        r_str = _format_sympy_scalar(rval)
        d_str = _format_sympy_scalar(lval - rval)
        if (
            all(v is not None for v in assign_fmt.values())
            and l_str is not None
            and r_str is not None
            and d_str is not None
            and d_str not in {"0", "0.0", "-0"}
        ):
            return {
                "outcome": "refuted",
                "counterexample": {
                    "method": "numeric_substitution",
                    "assignments": {k: str(v) for k, v in assign_fmt.items()},
                    "lhs_value": l_str,
                    "rhs_value": r_str,
                    "difference": d_str,
                },
            }
    return None


def _mat_add(a: _MAT2, b: _MAT2, sign: int = 1) -> _MAT2:
    return (
        (a[0][0] + sign * b[0][0], a[0][1] + sign * b[0][1]),
        (a[1][0] + sign * b[1][0], a[1][1] + sign * b[1][1]),
    )


def _mat_mul(a: _MAT2, b: _MAT2) -> _MAT2:
    return (
        (a[0][0] * b[0][0] + a[0][1] * b[1][0], a[0][0] * b[0][1] + a[0][1] * b[1][1]),
        (a[1][0] * b[0][0] + a[1][1] * b[1][0], a[1][0] * b[0][1] + a[1][1] * b[1][1]),
    )


def _mat_scale(a: _MAT2, s: Fraction) -> _MAT2:
    return ((a[0][0] * s, a[0][1] * s), (a[1][0] * s, a[1][1] * s))


def _mat_transpose(a: _MAT2) -> _MAT2:
    return ((a[0][0], a[1][0]), (a[0][1], a[1][1]))


def _mat_inv(a: _MAT2) -> _MAT2 | None:
    det = a[0][0] * a[1][1] - a[0][1] * a[1][0]
    if det == 0:
        return None
    return (
        (a[1][1] / det, -a[0][1] / det),
        (-a[1][0] / det, a[0][0] / det),
    )


def _mat_identity() -> _MAT2:
    return ((Fraction(1), Fraction(0)), (Fraction(0), Fraction(1)))


def _mat_zero() -> _MAT2:
    return ((Fraction(0), Fraction(0)), (Fraction(0), Fraction(0)))


def _is_mat(val: object) -> bool:
    return isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], tuple)


def _eval_matrix_ast(
    node: AstNode,
    env: dict[str, object],
) -> object | None:
    k = node.kind
    if k == "style" and len(node.children) == 1:
        return _eval_matrix_ast(node.children[0], env)
    if k == "number" and node.value is not None:
        return Fraction(node.value)
    if k == "symbol" and node.value:
        return env.get(node.value)
    if k == "subscript" and len(node.children) == 2 and node.children[0].kind == "symbol":
        base = node.children[0].value
        idx = node.children[1]
        if base and idx.kind in {"symbol", "number"} and idx.value:
            joined = f"{base}_{idx.value}"
            if joined in env:
                return env[joined]
            if base in env:
                return env[base]
        return None
    if k == "negate" and len(node.children) == 1:
        val = _eval_matrix_ast(node.children[0], env)
        if val is None:
            return None
        return _mat_scale(val, Fraction(-1)) if _is_mat(val) else -val  # type: ignore[operator]
    if k == "add" and len(node.children) >= 2:
        vals = [_eval_matrix_ast(ch, env) for ch in node.children]
        if any(v is None for v in vals):
            return None
        acc = vals[0]
        for nxt in vals[1:]:
            if _is_mat(acc) and _is_mat(nxt):
                acc = _mat_add(acc, nxt)  # type: ignore[arg-type]
            elif not _is_mat(acc) and not _is_mat(nxt):
                acc = acc + nxt  # type: ignore[operator]
            elif _is_mat(acc) and nxt == 0:
                continue
            elif acc == 0 and _is_mat(nxt):
                acc = nxt
            else:
                return None
        return acc
    if k == "multiply" and len(node.children) >= 2:
        vals = [_eval_matrix_ast(ch, env) for ch in node.children]
        if any(v is None for v in vals):
            return None
        acc = vals[0]
        for nxt in vals[1:]:
            if _is_mat(acc) and _is_mat(nxt):
                acc = _mat_mul(acc, nxt)  # type: ignore[arg-type]
            elif _is_mat(acc) and not _is_mat(nxt):
                acc = _mat_scale(acc, nxt)  # type: ignore[arg-type]
            elif not _is_mat(acc) and _is_mat(nxt):
                acc = _mat_scale(nxt, acc)  # type: ignore[arg-type]
            elif not _is_mat(acc) and not _is_mat(nxt):
                acc = acc * nxt  # type: ignore[operator]
            else:
                return None
        return acc
    if k == "divide" and len(node.children) == 2:
        lhs = _eval_matrix_ast(node.children[0], env)
        rhs = _eval_matrix_ast(node.children[1], env)
        if lhs is None or rhs is None or _is_mat(rhs) or rhs == 0:
            return None
        if _is_mat(lhs):
            return _mat_scale(lhs, Fraction(1) / rhs)  # type: ignore[arg-type]
        return lhs / rhs  # type: ignore[operator]
    if k == "power" and len(node.children) == 2:
        base = _eval_matrix_ast(node.children[0], env)
        if base is None:
            return None
        if node.attribute("operation") == "transpose":
            return _mat_transpose(base) if _is_mat(base) else base  # type: ignore[arg-type]
        exp_val = _eval_matrix_ast(node.children[1], env)
        if (
            not isinstance(exp_val, Fraction)
            or exp_val.denominator != 1
            or abs(exp_val.numerator) > 6
        ):
            return None
        exp = exp_val.numerator
        if _is_mat(base):
            if exp == 0:
                return _mat_identity()
            if exp < 0:
                inv = _mat_inv(base)  # type: ignore[arg-type]
                if inv is None:
                    return None
                base = inv
                exp = -exp
            res = _mat_identity()
            for _ in range(exp):
                res = _mat_mul(res, base)  # type: ignore[arg-type]
            return res
        if base == 0 and exp <= 0:
            return None
        return base**exp  # type: ignore[operator]
    if k == "call" and len(node.children) == 2:
        callee = _eval_matrix_ast(node.children[0], env)
        arg = _eval_matrix_ast(node.children[1], env)
        if callee is None or arg is None:
            return None
        if _is_mat(callee) and _is_mat(arg):
            return _mat_mul(callee, arg)  # type: ignore[arg-type]
        if _is_mat(callee) and not _is_mat(arg):
            return _mat_scale(callee, arg)  # type: ignore[arg-type]
        if not _is_mat(callee) and _is_mat(arg):
            return _mat_scale(arg, callee)  # type: ignore[arg-type]
        return callee * arg  # type: ignore[operator]
    return None


def _fmt_mat_or_scalar(val: object) -> str:
    if isinstance(val, Fraction):
        return str(val)
    assert isinstance(val, tuple)
    return f"[[{val[0][0]},{val[0][1]}],[{val[1][0]},{val[1][1]}]]"


def _find_matrix_counterexample(
    parsed_a: ParsedFormula,
    parsed_b: ParsedFormula,
    assumptions: dict[str, dict[str, object]],
    symbol_constraints: dict[str, list[str]] | None,
) -> dict[str, object] | None:
    import sympy

    if parsed_a.root.kind == "equals" or parsed_b.root.kind == "equals":
        return None
    if any(
        spec.get("category") in {"vector", "tensor", "function", "distribution"}
        for spec in assumptions.values()
    ):
        return None
    if symbol_constraints:
        for owner in symbol_constraints:
            spec = _lookup_spec(owner, assumptions)
            if spec is not None and spec.get("category") == "matrix":
                return None

    symbols_seen: list[str] = sorted(
        {
            *(v for v in parsed_a.free_variables),
            *(v for v in parsed_b.free_variables),
        }
    )
    if not symbols_seen or len(symbols_seen) > 10:
        return None

    env: dict[str, object] = {}
    scalar_pt: dict[str, object] = {}
    mat_idx = 0
    for s_idx, name in enumerate(symbols_seen):
        spec = _lookup_spec(name, assumptions)
        if spec is None:
            return None
        if spec.get("category") == "matrix":
            env[name] = _MATRIX_POOL[mat_idx % len(_MATRIX_POOL)]
            mat_idx += 1
        elif spec.get("category") in {"scalar", "index"}:
            pool = _scalar_candidate_pool(name, spec, symbol_constraints)
            if not pool:
                return None
            val = pool[s_idx % len(pool)]
            scalar_pt[name] = val
            env[name] = Fraction(int(val.p), int(val.q))  # type: ignore[attr-defined]
        else:
            return None

    if scalar_pt and not _point_satisfies_constraints(scalar_pt, symbol_constraints, assumptions):
        # Try finding a satisfying scalar point with matrix fixtures.
        scalar_names = list(scalar_pt)
        matched = False
        for offset in range(12):
            trial = {
                n: _scalar_candidate_pool(
                    n, _lookup_spec(n, assumptions) or {}, symbol_constraints
                )[
                    offset
                    % len(
                        _scalar_candidate_pool(
                            n, _lookup_spec(n, assumptions) or {}, symbol_constraints
                        )
                    )
                ]
                for n in scalar_names
            }
            if _point_satisfies_constraints(trial, symbol_constraints, assumptions):
                for n, v in trial.items():
                    env[n] = Fraction(int(v.p), int(v.q))  # type: ignore[attr-defined]
                matched = True
                break
        if not matched:
            return None

    lhs = _eval_matrix_ast(parsed_a.root, env)
    rhs = _eval_matrix_ast(parsed_b.root, env)
    if lhs is None or rhs is None:
        return None
    if _is_mat(lhs) != _is_mat(rhs):
        return None
    if lhs == rhs:
        return None

    diff = (
        _mat_add(lhs, rhs, sign=-1)
        if _is_mat(lhs)
        else (lhs - rhs)  # type: ignore[arg-type, operator]
    )
    if diff == _mat_zero() or diff == 0:
        return None

    assignments = {
        name: _fmt_mat_or_scalar(env[name])
        for name in symbols_seen
    }
    lhs_s = _fmt_mat_or_scalar(lhs)
    rhs_s = _fmt_mat_or_scalar(rhs)
    diff_s = _fmt_mat_or_scalar(diff)
    if max(len(lhs_s), len(rhs_s), len(diff_s)) > 128 or any(
        len(v) > 128 for v in assignments.values()
    ):
        return None
    _ = sympy  # imported only when needed earlier
    return {
        "outcome": "refuted",
        "counterexample": {
            "method": "matrix_counterexample",
            "assignments": assignments,
            "lhs_value": lhs_s,
            "rhs_value": rhs_s,
            "difference": diff_s,
        },
    }


def _evaluate_pair(
    formula_a: str,
    formula_b: str,
    fmt: str,
    assumptions: dict[str, dict[str, object]] | None,
    *,
    relation: str | None = None,
    sample_counterexamples: bool = False,
    symbol_constraints: dict[str, list[str]] | None = None,
) -> dict[str, object]:
    try:
        parsed_a = parse_formula(formula_a, fmt)  # type: ignore[arg-type]
        if (relation is not None and relation != "=") or not formula_b:
            from app.inequality_checker import is_order_relation, verify_inequality_pair

            if (relation is not None and relation != "=") or (
                not formula_b and is_order_relation(parsed_a.root)
            ):
                return verify_inequality_pair(
                    formula_a,
                    formula_b if formula_b else None,
                    relation_op=relation if formula_b else None,
                    symbol_assumptions=assumptions,
                    symbol_constraints=symbol_constraints,
                    sample_counterexamples=sample_counterexamples,
                )
        parsed_b = parse_formula(formula_b, fmt)  # type: ignore[arg-type]

        is_quantum = _uses_quantum_features(parsed_a.root, assumptions) or _uses_quantum_features(
            parsed_b.root, assumptions
        )
        result: dict[str, object] | None = None
        if is_quantum:
            from app.quantum_operators import check_quantum_equivalence

            q_result = check_quantum_equivalence(
                parsed_a.root,
                parsed_b.root,
                symbol_assumptions=assumptions,
            )
            if q_result is not None and q_result.get("outcome") == "supported":
                return q_result

        if _should_prefer_egraph(parsed_a.root, parsed_b.root, assumptions):
            eg_result = egraph_check_equivalence(
                parsed_a.root,
                parsed_b.root,
                symbol_assumptions=assumptions,
            )
            if eg_result is not None and eg_result.get("outcome") == "supported":
                result = eg_result

        if result is None:
            sympy_error: FormulaParseError | None = None
            try:
                left = ast_to_sympy(parsed_a.root, symbol_assumptions=assumptions)
                right = ast_to_sympy(parsed_b.root, symbol_assumptions=assumptions)
                result = _compare_expressions(left, right, use_domain_rules=bool(assumptions))
            except FormulaParseError as exc:
                sympy_error = exc
                result = {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}

            if result.get("outcome") not in {"supported", "refuted"}:
                eg_result = egraph_check_equivalence(
                    parsed_a.root,
                    parsed_b.root,
                    symbol_assumptions=assumptions,
                )
                if eg_result is not None and eg_result.get("outcome") == "supported":
                    result = eg_result
                elif sympy_error is not None and not (
                    sample_counterexamples and assumptions
                ):
                    raise sympy_error

        if (
            sample_counterexamples
            and assumptions
            and result.get("outcome") == "unknown"
            and parsed_a.root.kind != "equals"
            and parsed_b.root.kind != "equals"
        ):
            if is_quantum:
                from app.quantum_operators import find_quantum_counterexample

                q_ce = find_quantum_counterexample(
                    parsed_a,
                    parsed_b,
                    assumptions,
                    symbol_constraints=symbol_constraints,
                )
                if q_ce is not None:
                    return q_ce
            ce = (
                _find_matrix_counterexample(parsed_a, parsed_b, assumptions, symbol_constraints)
                if _has_matrix_or_transpose(parsed_a.root, assumptions)
                or _has_matrix_or_transpose(parsed_b.root, assumptions)
                else _find_scalar_counterexample(
                    parsed_a, parsed_b, assumptions, symbol_constraints
                )
            )
            if ce is not None:
                return ce
        return result
    except FormulaParseError as exc:
        return {"outcome": "unsupported", "error_code": exc.code}
    except Exception:
        return {"outcome": "error", "error_code": "WORKER_EXCEPTION"}


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(192 * 1024 + 1)
        if len(raw) > 192 * 1024:
            raise ValueError("oversized payload")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        keys = set(payload)
        allowed_opt = {
            "symbol_assumptions",
            "sample_counterexamples",
            "symbol_constraints",
            "relation",
        }
        if payload.get("format") not in {"latex", "mathml"}:
            raise ValueError("invalid format")
        fmt = str(payload["format"])
        assumptions = _validate_assumptions(payload.get("symbol_assumptions"))
        sample_ce = payload.get("sample_counterexamples", False)
        if type(sample_ce) is not bool:
            raise ValueError("invalid sample_counterexamples")
        constraints = _validate_constraints(payload.get("symbol_constraints"))
        top_relation = payload.get("relation")
        if top_relation is not None and top_relation not in _ALLOWED_RELATIONS:
            raise ValueError("invalid relation")

        if "steps" in keys:
            if not {"steps", "format"}.issubset(keys) or not keys.issubset(
                {"steps", "format", *allowed_opt}
            ):
                raise ValueError("invalid batch payload")
            steps = payload.get("steps")
            if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_BATCH_STEPS:
                raise ValueError("invalid batch steps")
            validated_steps: list[tuple[str, str, str | None]] = []
            for step in steps:
                if (
                    not isinstance(step, dict)
                    or not {"formula_a", "formula_b"}.issubset(step)
                    or not set(step).issubset({"formula_a", "formula_b", "relation"})
                    or not isinstance(step.get("formula_a"), str)
                    or not isinstance(step.get("formula_b"), str)
                ):
                    raise ValueError("invalid batch step item")
                step_rel = step.get("relation", top_relation)
                if step_rel is not None and step_rel not in _ALLOWED_RELATIONS:
                    raise ValueError("invalid step relation")
                validated_steps.append((step["formula_a"], step["formula_b"], step_rel))
            output: dict[str, object] = {
                "results": [
                    _evaluate_pair(
                        fa,
                        fb,
                        fmt,
                        assumptions,
                        relation=s_rel,
                        sample_counterexamples=sample_ce,
                        symbol_constraints=constraints,
                    )
                    for fa, fb, s_rel in validated_steps
                ]
            }
        else:
            if not {"formula_a", "formula_b", "format"}.issubset(keys) or not keys.issubset(
                {"formula_a", "formula_b", "format", *allowed_opt}
            ):
                raise ValueError("invalid payload")
            if not isinstance(payload["formula_a"], str) or not isinstance(
                payload["formula_b"], str
            ):
                raise ValueError("invalid formula")
            output = _evaluate_pair(
                payload["formula_a"],
                payload["formula_b"],
                fmt,
                assumptions,
                relation=top_relation,
                sample_counterexamples=sample_ce,
                symbol_constraints=constraints,
            )
    except Exception:
        output = {"outcome": "error", "error_code": "WORKER_EXCEPTION"}
    sys.stdout.write(json.dumps(output, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
