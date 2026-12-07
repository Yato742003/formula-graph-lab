"""FEAT-02: Quantum matrix/operator properties, adjoint/trace algebra, and 2x2 counterexamples.

Provides fail-closed support for Hermitian, PSD, PD, unitary, orthogonal, symmetric,
and density-matrix operator properties, ``^\\dagger`` adjoint and ``Tr(...)`` trace
algebra via the E-Graph saturation engine, and exact 2x2 Gaussian-rational counterexamples.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from fractions import Fraction
from functools import lru_cache

from app.egraph_engine import (
    MAX_EGRAPH_NODES,
    EClassData,
    EGraph,
    EGraphUnsupported,
    ENode,
    _apply_rewrites_once,
    _CapacityReached,
    _collect_nonzero_denominators,
    _index_names,
    _lower_ast_to_sink,
    _matrix_tag,
    _witness,
)
from app.formula_ast import AstNode, ParsedFormula, _analyze_symbols

MAX_QUANTUM_ITERATIONS = 16

_HERMITIAN_PROPS = frozenset({"hermitian", "psd", "pd", "density_matrix"})
_UNITARY_PROPS = frozenset({"unitary"})
_ORTHOGONAL_PROPS = frozenset({"orthogonal"})
_SYMMETRIC_PROPS = frozenset({"symmetric"})
_TRACE_ONE_PROPS = frozenset({"density_matrix", "tr_one"})
_REAL_DOMAINS = frozenset({"real", "positive", "non_negative", "integer"})
_TRACE_NAMES = frozenset({"Tr", "tr"})
_IDENTITY_NAMES = frozenset({"I"})

_PROPERTY_ALIASES: dict[str, tuple[str, ...]] = {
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


def extract_matrix_properties(constraints: Iterable[str]) -> frozenset[str]:
    """Extract normalized quantum/matrix properties from constraint strings (fail-closed)."""
    if not constraints:
        return frozenset()
    items = (constraints,) if isinstance(constraints, str) else constraints
    found: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        norm = re.sub(r"[\s_-]+", "", raw.strip().lower())
        if norm in _PROPERTY_ALIASES:
            found.update(_PROPERTY_ALIASES[norm])
    return frozenset(found)


def _resolve_matrix_properties(
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None,
    matrix_properties: Mapping[str, Iterable[str]] | None,
) -> dict[str, frozenset[str]]:
    merged: dict[str, set[str]] = {}
    if matrix_properties:
        for name, props in matrix_properties.items():
            extracted = extract_matrix_properties(props)
            if extracted:
                merged.setdefault(name, set()).update(extracted)
    if symbol_assumptions:
        for name, spec in symbol_assumptions.items():
            for key in ("constraints", "matrix_properties", "properties"):
                raw = spec.get(key)
                if isinstance(raw, (list, tuple, set, frozenset)):
                    extracted = extract_matrix_properties(raw)
                    if extracted:
                        merged.setdefault(name, set()).update(extracted)
    return {name: frozenset(vals) for name, vals in merged.items() if vals}


def _unwrap_style(node: AstNode) -> AstNode:
    while node.kind == "style" and len(node.children) == 1:
        node = node.children[0]
    return node


def _extract_trace_arg(
    node: AstNode,
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None = None,
) -> AstNode | None:
    """Return the inner matrix argument if ``node`` represents a ``Tr(...)`` call."""
    if node.kind == "call" and len(node.children) == 2:
        fn = _unwrap_style(node.children[0])
        if fn.kind == "symbol" and fn.value in _TRACE_NAMES:
            spec = symbol_assumptions.get(fn.value) if symbol_assumptions else None
            if (
                fn.attribute("role") != "function"
                and spec is not None
                and spec.get("category") in {"scalar", "index", "vector", "matrix", "tensor"}
            ):
                return None
            return node.children[1]
    # Support `\operatorname{Tr}[A B]` parsed as implicit multiply of `Tr` and bracketed group.
    if node.kind == "multiply" and len(node.children) >= 2:
        fn = _unwrap_style(node.children[0])
        if fn.kind == "symbol" and fn.value in _TRACE_NAMES and fn.attribute("role") == "function":
            return (
                node.children[1]
                if len(node.children) == 2
                else AstNode("multiply", children=node.children[1:])
            )
    return None


def _is_identity_symbol(
    node: AstNode,
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None = None,
) -> bool:
    unwrapped = _unwrap_style(node)
    if unwrapped.kind != "symbol" or unwrapped.value not in _IDENTITY_NAMES:
        return False
    if symbol_assumptions and unwrapped.value in symbol_assumptions:
        return symbol_assumptions[unwrapped.value].get("category") == "matrix"
    return True


def _quantum_assumption_data(
    name: str,
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None,
    props_map: Mapping[str, frozenset[str]],
) -> EClassData:
    if symbol_assumptions and name in symbol_assumptions:
        spec = symbol_assumptions[name]
        cat = spec.get("category")
        domain = spec.get("domain")
        is_real = domain in _REAL_DOMAINS
        if cat in {"vector", "matrix", "tensor"}:
            return EClassData(is_commutative=False, is_real=is_real)
        if cat not in {"scalar", "index"}:
            return EClassData()
        nonzero = bool(spec.get("nonzero", False))
        is_pos = domain == "positive" or bool(spec.get("positive", False))
        is_nonneg = domain == "non_negative" or is_pos or bool(spec.get("nonnegative", False))
        is_nz = nonzero or bool(spec.get("negative", False)) or is_pos or (is_nonneg and nonzero)
        return EClassData(
            is_commutative=True,
            is_nonzero=is_nz,
            is_positive=is_pos,
            is_nonnegative=is_nonneg,
            is_real=is_real,
        )
    if name in props_map:
        return EClassData(is_commutative=False, is_real=False)
    return EClassData()


def _add_unary_op(eg: EGraph, op: str, eid: int, *, commutative: bool | None = None) -> int:
    d = eg.data(eid)
    return eg.add(
        ENode(op, (eid,)),
        seed_data=EClassData(
            is_commutative=d.is_commutative if commutative is None else commutative,
            is_real=d.is_real,
        ),
    )


def _lower_quantum_ast(
    eg: EGraph,
    node: AstNode,
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None,
    props_map: dict[str, frozenset[str]],
) -> int:
    """Lower a Formula AST into ``eg``, handling quantum ops and delegating standard AST nodes."""

    def custom_lower(n: AstNode, lower) -> int | None:  # noqa: ANN001
        trace_arg = _extract_trace_arg(n, symbol_assumptions)
        if trace_arg is not None:
            return _add_unary_op(eg, "trace", lower(trace_arg), commutative=True)

        if _is_identity_symbol(n, symbol_assumptions):
            return eg.add(
                ENode("ident"),
                seed_data=EClassData(is_commutative=False, is_real=True),
            )

        if n.kind == "symbol" and n.value:
            if n.value == "pi" or n.value in {"infty", "infinity", "ellipsis"}:
                return None
            return eg.add(
                ENode("sym", value=n.value),
                seed_data=_quantum_assumption_data(n.value, symbol_assumptions, props_map),
            )

        if n.kind == "accent" and n.value and len(n.children) == 1:
            inner = _unwrap_style(n.children[0])
            inner_name = inner.value if inner.kind == "symbol" and inner.value else None
            if inner_name is None and inner.kind == "subscript" and inner.children:
                sub_base = _unwrap_style(inner.children[0])
                if sub_base.kind == "symbol" and sub_base.value:
                    idx_parts: list[str] = []
                    if len(inner.children) >= 2:
                        _index_names(inner.children[1], idx_parts)
                    inner_name = (
                        f"{sub_base.value}_{'_'.join(idx_parts)}" if idx_parts else sub_base.value
                    )
            if not inner_name:
                raise EGraphUnsupported
            accent_key = f"{n.value}({inner_name})"
            sym_val = f"__accent_{n.value}__{inner_name}"
            if accent_key in props_map and sym_val not in props_map:
                props_map[sym_val] = props_map[accent_key]
            return eg.add(
                ENode("sym", value=sym_val),
                seed_data=_quantum_assumption_data(accent_key, symbol_assumptions, props_map),
            )

        if n.kind == "power" and len(n.children) == 2:
            op = n.attribute("operation")
            if op in {"adjoint", "transpose"}:
                return _add_unary_op(eg, op, lower(n.children[0]))

        if n.kind == "subscript" and n.children:
            base = _unwrap_style(n.children[0])
            idx_parts: list[str] = []
            if len(n.children) >= 2:
                _index_names(n.children[1], idx_parts)
            if base.kind == "power" and len(base.children) == 2:
                op = base.attribute("operation")
                if op in {"adjoint", "transpose"} and base.children[0].kind == "symbol":
                    sub_id = lower(AstNode("subscript", children=(base.children[0], n.children[1])))
                    return _add_unary_op(eg, op, sub_id)
                if _matrix_tag(base.children[0], base.children[1], symbol_assumptions) is None:
                    raise EGraphUnsupported
                return None
            if base.kind != "symbol" or not base.value:
                raise EGraphUnsupported
            bname = base.value
            joined = f"{bname}_{'_'.join(idx_parts)}" if idx_parts else bname
            seed = _quantum_assumption_data(joined, symbol_assumptions, props_map)
            if joined not in props_map and joined not in (symbol_assumptions or {}):
                if symbol_assumptions and bname in symbol_assumptions:
                    seed = _quantum_assumption_data(bname, symbol_assumptions, props_map)
                if bname in props_map:
                    props_map[joined] = props_map[bname]
            return eg.add(ENode("sym", value=joined), seed_data=seed)

        return None

    return _lower_ast_to_sink(
        eg,
        node,
        symbol_assumptions=symbol_assumptions,
        custom_lower=custom_lower,
    )


def _eclass_has_prop(
    eg: EGraph,
    eid: int,
    props_map: Mapping[str, frozenset[str]],
    wanted: frozenset[str],
) -> bool:
    return any(
        node.op == "sym" and node.value and (props_map.get(node.value, frozenset()) & wanted)
        for node in eg.classes[eg.find(eid)].nodes
    )


def _eclass_has_op_child(eg: EGraph, container_eid: int, op: str, target_child: int) -> bool:
    root_t = eg.find(target_child)
    return any(
        node.op == op and len(node.children) == 1 and eg.find(node.children[0]) == root_t
        for node in eg.classes[eg.find(container_eid)].nodes
    )


def _flatten_mul_factors(
    eg: EGraph,
    eid: int,
    ident_root: int,
    visited: frozenset[int],
    *,
    max_len: int = 12,
) -> tuple[int, ...]:
    root = eg.find(eid)
    if root == ident_root:
        return ()
    if root in visited:
        return (root,)
    cls = eg.classes[root]
    if any(n.op != "mul" for n in cls.nodes):
        return (root,)

    next_visited = visited | {root}
    best: tuple[int, ...] | None = None
    best_key: tuple[int, tuple[int, ...]] | None = None
    for node in cls.nodes:
        if node.op != "mul" or len(node.children) != 2:
            continue
        combined = (
            *_flatten_mul_factors(eg, node.children[0], ident_root, next_visited, max_len=max_len),
            *_flatten_mul_factors(eg, node.children[1], ident_root, next_visited, max_len=max_len),
        )
        if len(combined) <= max_len:
            key = (len(combined), combined)
            if best_key is None or key < best_key:
                best, best_key = combined, key
    return best if best is not None else (root,)


def _build_left_mul(eg: EGraph, factors: tuple[int, ...]) -> int:
    acc = factors[0]
    for nxt in factors[1:]:
        acc = eg.add(ENode("mul", (acc, nxt)))
    return acc


def _can_pair_cancel(
    eg: EGraph,
    left: int,
    right: int,
    props_map: Mapping[str, frozenset[str]],
) -> bool:
    for wanted, inv_op in ((_UNITARY_PROPS, "adjoint"), (_ORTHOGONAL_PROPS, "transpose")):
        if (
            _eclass_has_prop(eg, right, props_map, wanted)
            and _eclass_has_op_child(eg, left, inv_op, right)
        ) or (
            _eclass_has_prop(eg, left, props_map, wanted)
            and _eclass_has_op_child(eg, right, inv_op, left)
        ):
            return True
    return False


# ponytail: linear-algebraic core only (adjoint/transpose/trace/unitary/hermitian);
# domain-specific operator algebras belong in declarative rule packs or Lean 4 Mathlib.
def _apply_quantum_rewrites_once(
    eg: EGraph,
    tracker: set[str],
    props_map: Mapping[str, frozenset[str]],
) -> int:
    merges: list[tuple[int, int, str]] = []
    snapshot_classes = list(eg.classes.items())
    zero_num = eg.add(ENode("num", value="0"))
    zero_elem = eg.add(ENode("zero_elem"))
    one_num = eg.add(ENode("num", value="1"))
    ident = eg.add(ENode("ident"), seed_data=EClassData(is_commutative=False, is_real=True))
    ident_root = eg.find(ident)

    def queue(lhs: int, rhs: int, rule: str) -> None:
        if eg.find(lhs) != eg.find(rhs):
            merges.append((lhs, rhs, rule))

    for cid, cls in snapshot_classes:
        for node in list(cls.nodes):
            if eg.total_nodes + len(merges) >= eg.max_nodes:
                break
            op, ch = node.op, node.children

            if op == "mul" and len(ch) == 2:
                a, b = ch
                da, db = eg.data(a), eg.data(b)
                if (da.is_commutative is True and db.is_commutative is None) or (
                    db.is_commutative is True and da.is_commutative is None
                ):
                    queue(cid, eg.add(ENode("mul", (b, a))), "mul_scalar_comm")
                if eg.find(a) == ident_root and db.is_commutative is not True:
                    queue(cid, b, "ident_mul_l")
                if eg.find(b) == ident_root and da.is_commutative is not True:
                    queue(cid, a, "ident_mul_r")
                for wanted, inv_op, prefix in (
                    (_UNITARY_PROPS, "adjoint", "unitary"),
                    (_ORTHOGONAL_PROPS, "transpose", "orthogonal"),
                ):
                    if _eclass_has_prop(eg, b, props_map, wanted) and _eclass_has_op_child(
                        eg, a, inv_op, b
                    ):
                        queue(cid, ident, f"{prefix}_left_inv")
                    if _eclass_has_prop(eg, a, props_map, wanted) and _eclass_has_op_child(
                        eg, b, inv_op, a
                    ):
                        queue(cid, ident, f"{prefix}_right_inv")

            elif op == "pow" and len(ch) == 2:
                base, exp_id = ch
                exp_c = eg.data(exp_id).constant
                if eg.find(base) == ident_root and exp_c is not None and exp_c.denominator == 1:
                    queue(cid, ident, "ident_pow")
                if exp_c == Fraction(-1):
                    for wanted, inv_op, prefix in (
                        (_UNITARY_PROPS, "adjoint", "unitary"),
                        (_ORTHOGONAL_PROPS, "transpose", "orthogonal"),
                    ):
                        if _eclass_has_prop(eg, base, props_map, wanted):
                            queue(cid, _add_unary_op(eg, inv_op, base), f"{prefix}_inv")
                        for sub in list(eg.classes[eg.find(base)].nodes):
                            if (
                                sub.op == inv_op
                                and len(sub.children) == 1
                                and _eclass_has_prop(eg, sub.children[0], props_map, wanted)
                            ):
                                queue(cid, sub.children[0], f"{prefix}_inv")

            elif op in {"transpose", "adjoint"} and len(ch) == 1:
                r_in = eg.find(ch[0])
                d_in = eg.data(r_in)
                if op == "adjoint":
                    eg.set_data(
                        cid, EClassData(is_commutative=d_in.is_commutative, is_real=d_in.is_real)
                    )
                    if d_in.is_commutative is True and d_in.is_real:
                        queue(cid, r_in, "adjoint_real_scalar")
                other_op = "adjoint" if op == "transpose" else "transpose"
                self_props = _SYMMETRIC_PROPS if op == "transpose" else _HERMITIAN_PROPS
                self_rule = "transpose_symmetric" if op == "transpose" else "adjoint_hermitian"
                real_rule = (
                    "transpose_real_eq_adjoint"
                    if op == "transpose"
                    else "adjoint_real_eq_transpose"
                )
                if r_in == ident_root:
                    queue(cid, ident, f"ident_{op}")
                elif r_in in {eg.find(zero_num), eg.find(zero_elem)}:
                    queue(cid, r_in, f"{op}_zero")
                if _eclass_has_prop(eg, r_in, props_map, self_props):
                    queue(cid, r_in, self_rule)
                if d_in.is_real and d_in.is_commutative is not True:
                    queue(cid, _add_unary_op(eg, other_op, r_in), real_rule)
                for sub in list(eg.classes[r_in].nodes):
                    if (
                        sub.op == "div"
                        and len(sub.children) == 2
                        and eg.data(sub.children[1]).is_commutative is True
                    ):
                        t_num = _add_unary_op(eg, op, sub.children[0])
                        t_den = (
                            sub.children[1]
                            if op == "transpose"
                            else _add_unary_op(eg, "adjoint", sub.children[1])
                        )
                        queue(cid, eg.add(ENode("div", (t_num, t_den))), f"{op}_div")
                    if op != "adjoint":
                        continue
                    if sub.op == "adjoint" and len(sub.children) == 1:
                        queue(cid, sub.children[0], "adjoint_involutive")
                    elif sub.op == "transpose" and len(sub.children) == 1:
                        adj_child = _add_unary_op(eg, "adjoint", sub.children[0])
                        queue(
                            cid,
                            _add_unary_op(eg, "transpose", adj_child),
                            "adjoint_transpose_commute",
                        )
                    elif sub.op == "mul" and len(sub.children) == 2:
                        ab = _add_unary_op(eg, "adjoint", sub.children[1])
                        aa = _add_unary_op(eg, "adjoint", sub.children[0])
                        queue(cid, eg.add(ENode("mul", (ab, aa))), "adjoint_mul")
                    elif sub.op == "add" and len(sub.children) == 2:
                        aa = _add_unary_op(eg, "adjoint", sub.children[0])
                        ab = _add_unary_op(eg, "adjoint", sub.children[1])
                        queue(cid, eg.add(ENode("add", (aa, ab))), "adjoint_add")
                    elif sub.op in {"neg", "trace"} and len(sub.children) == 1:
                        ain = _add_unary_op(eg, "adjoint", sub.children[0])
                        queue(
                            cid,
                            eg.add(ENode("neg", (ain,)))
                            if sub.op == "neg"
                            else _add_unary_op(eg, "trace", ain, commutative=True),
                            f"adjoint_{sub.op}",
                        )
                    elif sub.op == "pow" and len(sub.children) == 2:
                        exp_c = eg.data(sub.children[1]).constant
                        if (
                            exp_c is not None
                            and exp_c.denominator == 1
                            and 0 <= exp_c.numerator <= 12
                        ):
                            abase = _add_unary_op(eg, "adjoint", sub.children[0])
                            queue(
                                cid,
                                eg.add(ENode("pow", (abase, sub.children[1]))),
                                "adjoint_pow",
                            )

            elif op == "trace" and len(ch) == 1:
                r_in = eg.find(ch[0])
                is_real = eg.data(r_in).is_real or _eclass_has_op_child(eg, r_in, "adjoint", r_in)
                eg.set_data(cid, EClassData(is_commutative=True, is_real=is_real))
                if r_in in {eg.find(zero_num), eg.find(zero_elem)}:
                    queue(cid, zero_num, "trace_zero")
                if _eclass_has_prop(eg, r_in, props_map, _TRACE_ONE_PROPS):
                    queue(cid, one_num, "trace_density_one")
                for sub in list(eg.classes[r_in].nodes):
                    if sub.op == "add" and len(sub.children) == 2:
                        ta = _add_unary_op(eg, "trace", sub.children[0], commutative=True)
                        tb = _add_unary_op(eg, "trace", sub.children[1], commutative=True)
                        queue(cid, eg.add(ENode("add", (ta, tb))), "trace_add")
                    elif sub.op == "neg" and len(sub.children) == 1:
                        ta = _add_unary_op(eg, "trace", sub.children[0], commutative=True)
                        queue(cid, eg.add(ENode("neg", (ta,))), "trace_neg")
                    elif sub.op == "transpose" and len(sub.children) == 1:
                        queue(
                            cid,
                            _add_unary_op(eg, "trace", sub.children[0], commutative=True),
                            "trace_transpose",
                        )
                    elif (
                        sub.op == "div"
                        and len(sub.children) == 2
                        and eg.data(sub.children[1]).is_commutative is True
                    ):
                        tn = _add_unary_op(eg, "trace", sub.children[0], commutative=True)
                        queue(cid, eg.add(ENode("div", (tn, sub.children[1]))), "trace_div_scalar")
                    elif sub.op == "mul" and len(sub.children) == 2:
                        a, b = sub.children
                        if eg.data(a).is_commutative is True:
                            tb = _add_unary_op(eg, "trace", b, commutative=True)
                            queue(cid, eg.add(ENode("mul", (a, tb))), "trace_scalar_l")
                        elif eg.data(b).is_commutative is True:
                            ta = _add_unary_op(eg, "trace", a, commutative=True)
                            queue(cid, eg.add(ENode("mul", (b, ta))), "trace_scalar_r")
                        else:
                            queue(
                                cid,
                                _add_unary_op(
                                    eg, "trace", eg.add(ENode("mul", (b, a))), commutative=True
                                ),
                                "trace_cyclic",
                            )
                            if any(
                                n.op == "transpose"
                                for side in (a, b)
                                for n in eg.classes[eg.find(side)].nodes
                            ):
                                queue(
                                    cid,
                                    _add_unary_op(
                                        eg,
                                        "trace",
                                        _add_unary_op(eg, "transpose", r_in),
                                        commutative=True,
                                    ),
                                    "trace_transpose",
                                )
                factors = _flatten_mul_factors(eg, r_in, ident_root, frozenset())
                if len(factors) >= 2:
                    rotations = [factors[i:] + factors[:i] for i in range(len(factors))]
                    canon = min(rotations, key=lambda r: tuple(eg.find(x) for x in r))
                    canon_tr = _add_unary_op(
                        eg, "trace", _build_left_mul(eg, canon), commutative=True
                    )
                    queue(cid, canon_tr, "trace_cyclic_canon")
                    for idx_r, rot in enumerate(rotations):
                        if idx_r > 0 and _can_pair_cancel(eg, rot[0], rot[1], props_map):
                            rot_tr = _add_unary_op(
                                eg, "trace", _build_left_mul(eg, rot), commutative=True
                            )
                            queue(cid, rot_tr, "trace_cyclic")
                            break

    applied = 0
    for lhs, rhs, rule_name in merges:
        if eg.find(lhs) != eg.find(rhs):
            eg.union(lhs, rhs)
            applied += 1
            tracker.add(rule_name)
    eg.rebuild()
    return applied


def _saturate_quantum(
    eg: EGraph,
    target_pairs: Iterable[tuple[int, int]],
    props_map: Mapping[str, frozenset[str]],
    *,
    max_iterations: int = MAX_QUANTUM_ITERATIONS,
) -> tuple[int, list[str]]:
    tracker: set[str] = set()
    pairs = list(target_pairs)
    iterations = 0
    for iteration in range(1, max_iterations + 1):
        if any(eg.find(a) == eg.find(b) for a, b in pairs):
            break
        iterations = iteration
        try:
            changed_base = _apply_rewrites_once(eg, tracker)
            changed_q = _apply_quantum_rewrites_once(eg, tracker, props_map)
        except _CapacityReached:
            eg.rebuild()
            break
        if changed_base == 0 and changed_q == 0:
            break
    rules = sorted(rule for rule in tracker if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", rule))[:64]
    return iterations, rules


def _collect_unitary_orthogonal_eids(
    eg: EGraph,
    props_map: Mapping[str, frozenset[str]],
) -> list[tuple[int, str]]:
    found: dict[int, str] = {}
    for cid, cls in eg.classes.items():
        for node in cls.nodes:
            if node.op == "sym" and node.value:
                props = props_map.get(node.value, frozenset())
                if props & _UNITARY_PROPS:
                    found.setdefault(eg.find(cid), "adjoint")
                elif props & _ORTHOGONAL_PROPS:
                    found.setdefault(eg.find(cid), "transpose")
    return list(found.items())[:3]


def check_quantum_equivalence(
    ast_a: AstNode,
    ast_b: AstNode,
    *,
    symbol_assumptions: Mapping[str, Mapping[str, object]] | None = None,
    matrix_properties: Mapping[str, Iterable[str]] | None = None,
    max_iterations: int = MAX_QUANTUM_ITERATIONS,
    max_nodes: int = MAX_EGRAPH_NODES,
) -> dict[str, object] | None:
    """Prove equivalence of quantum/matrix expressions or equations via E-Graph saturation."""
    if max_nodes <= 0 or max_iterations < 0:
        return None
    props_map = dict(_resolve_matrix_properties(symbol_assumptions, matrix_properties))
    eg = EGraph(max_nodes=max_nodes)
    try:
        zero_num = eg.add(ENode("num", value="0"))
        zero_elem = eg.add(ENode("zero_elem"))

        if ast_a.kind == "equals" and ast_b.kind == "equals":
            if len(ast_a.children) != 2 or len(ast_b.children) != 2:
                return None
            l1 = _lower_quantum_ast(eg, ast_a.children[0], symbol_assumptions, props_map)
            r1 = _lower_quantum_ast(eg, ast_a.children[1], symbol_assumptions, props_map)
            l2 = _lower_quantum_ast(eg, ast_b.children[0], symbol_assumptions, props_map)
            r2 = _lower_quantum_ast(eg, ast_b.children[1], symbol_assumptions, props_map)

            res1 = eg.add(ENode("add", (l1, eg.add(ENode("neg", (r1,))))))
            res2 = eg.add(ENode("add", (l2, eg.add(ENode("neg", (r2,))))))
            neg_res1 = eg.add(ENode("neg", (res1,)))
            neg_res2 = eg.add(ENode("neg", (res2,)))

            targets = [(res1, res2), (res1, neg_res2)]
            adj_res1 = _add_unary_op(eg, "adjoint", res1)
            adjoint_pairs = [(adj_res1, res2), (adj_res1, neg_res2)]
            transpose_pairs: list[tuple[int, int]] = []
            if eg.data(res1).is_commutative is not True or eg.data(res2).is_commutative is not True:
                t_res1 = _add_unary_op(eg, "transpose", res1)
                transpose_pairs = [(t_res1, res2), (t_res1, neg_res2)]

            denoms = _collect_nonzero_denominators(eg, (l1, r1, l2, r2))
            scaled_pairs: list[tuple[int, int]] = []
            for den in denoms:
                s2, s1 = eg.add(ENode("mul", (den, res2))), eg.add(ENode("mul", (den, res1)))
                scaled_pairs.extend([(s2, res1), (s2, neg_res1), (s1, res2), (s1, neg_res2)])

            unitary_pairs: list[tuple[int, int]] = []
            if (
                eg.data(res1).is_commutative is not True
                and eg.data(res2).is_commutative is not True
            ):
                for u_eid, inv_op in _collect_unitary_orthogonal_eids(eg, props_map):
                    u_inv = _add_unary_op(eg, inv_op, u_eid)
                    for left_u, right_u in ((u_eid, u_inv), (u_inv, u_eid)):
                        ul = eg.add(ENode("mul", (left_u, res1)))
                        ur = eg.add(ENode("mul", (res1, right_u)))
                        uconj = eg.add(ENode("mul", (ul, right_u)))
                        for cand in (ul, ur, uconj):
                            unitary_pairs.extend([(cand, res2), (cand, neg_res2)])

            iterations, rules = _saturate_quantum(
                eg,
                [*targets, *adjoint_pairs, *transpose_pairs, *scaled_pairs, *unitary_pairs],
                props_map,
                max_iterations=max_iterations,
            )
            if any(eg.find(a) == eg.find(b) for a, b in targets) or (
                {eg.find(res1), eg.find(res2)} == {eg.find(zero_num), eg.find(zero_elem)}
            ):
                return _witness(eg, iterations, rules)
            for pair_list, tag in (
                (adjoint_pairs, "eq_adjoint_both_sides"),
                (transpose_pairs, "eq_transpose_both_sides"),
                (scaled_pairs, "nonzero_factor_rescale"),
                (unitary_pairs, "eq_unitary_conjugation"),
            ):
                if any(eg.find(a) == eg.find(b) for a, b in pair_list):
                    return _witness(eg, iterations, sorted({*rules, tag})[:64])
            return None

        if ast_a.kind == "equals" or ast_b.kind == "equals":
            return None

        id_a = _lower_quantum_ast(eg, ast_a, symbol_assumptions, props_map)
        id_b = _lower_quantum_ast(eg, ast_b, symbol_assumptions, props_map)
        iterations, rules = _saturate_quantum(
            eg, [(id_a, id_b)], props_map, max_iterations=max_iterations
        )
        r_a, r_b = eg.find(id_a), eg.find(id_b)
        if r_a == r_b or {r_a, r_b} == {eg.find(zero_num), eg.find(zero_elem)}:
            return _witness(eg, iterations, rules)
        return None
    except (EGraphUnsupported, _CapacityReached):
        return None


# ── Quantum 2x2 Exact Counterexamples (SymPy Matrix) ──────────────────


@lru_cache(maxsize=1)
def _candidate_matrices():  # noqa: ANN202
    import sympy as sp

    im, rat = sp.I, sp.Rational
    specs = (
        [[1 + im, 2], [0, 1]],
        [[0, 2 * im], [1, 1]],
        [[1, 2], [0, 1]],
        [[2, 1], [1, 3]],
        [[1, -1], [2, 1]],
        [[1 + im, 2], [2, 1]],
        [[im, 1], [1, 2]],
        [[rat(3, 5), rat(4, 5) * im], [rat(4, 5) * im, rat(3, 5)]],
        [[0, im], [1, 0]],
        [[rat(5, 3), rat(4, 3) * im], [rat(4, 3) * im, rat(-5, 3)]],
        [[rat(5, 3), rat(4, 3) * im], [rat(-4, 3) * im, rat(5, 3)]],
        [[rat(3, 5), rat(-4, 5)], [rat(4, 5), rat(3, 5)]],
        [[0, 1], [-1, 0]],
        [[0, 1], [1, 0]],
        [[rat(3, 5), rat(4, 5)], [rat(4, 5), rat(-3, 5)]],
        [[0, -im], [im, 0]],
        [[2, im], [-im, 2]],
        [[3, 1 + im], [1 - im, 2]],
        [[2, 1], [1, 2]],
        [[1, 1], [1, 1]],
        [[rat(3, 4), rat(1, 4)], [rat(1, 4), rat(1, 4)]],
        [[rat(2, 3), rat(1, 3) * im], [rat(-1, 3) * im, rat(1, 3)]],
        [[rat(1, 2), rat(1, 2)], [rat(1, 2), rat(1, 2)]],
        [[rat(1, 2), 0], [0, rat(1, 2)]],
        [[rat(2, 3), 1], [0, rat(1, 3)]],
        [[1, 0], [0, 1]],
    )
    return tuple(sp.ImmutableDenseMatrix(s) for s in specs)


def _fmt_scalar(val) -> str:  # noqa: ANN001
    import sympy as sp

    re_p, im_p = sp.expand(val).as_real_imag()
    if im_p == 0:
        return str(re_p)
    if re_p == 0:
        return "i" if im_p == 1 else "-i" if im_p == -1 else f"{im_p}*i"
    if im_p == 1:
        return f"{re_p}+i"
    if im_p == -1:
        return f"{re_p}-i"
    return f"{re_p}{'+' if im_p > 0 else ''}{im_p}*i"


def _fmt_qval(val) -> str:  # noqa: ANN001
    import sympy as sp

    if isinstance(val, sp.MatrixBase):
        rows = [
            f"[{','.join(_fmt_scalar(val[r, c]) for c in range(val.cols))}]"
            for r in range(val.rows)
        ]
        return f"[{','.join(rows)}]"
    return _fmt_scalar(val)


def _satisfies_matrix_props(mat, props: frozenset[str], is_real: bool) -> bool:  # noqa: ANN001
    import sympy as sp

    eye2 = sp.eye(2)
    if is_real and any(sp.im(x) != 0 for x in mat):
        return False
    if (props & _HERMITIAN_PROPS) and mat != mat.H:
        return False
    if (props & _SYMMETRIC_PROPS) and mat != mat.T:
        return False
    if (props & _UNITARY_PROPS) and mat.H * mat != eye2:
        return False
    if (props & _ORTHOGONAL_PROPS) and mat.T * mat != eye2:
        return False
    if (props & _TRACE_ONE_PROPS) and mat.trace() != 1:
        return False
    if "psd" in props or "pd" in props:
        if mat != mat.H:
            return False
        tr, det = mat.trace(), mat.det()
        if sp.im(tr) != 0 or sp.im(det) != 0:
            return False
        tr_r, det_r = sp.re(tr), sp.re(det)
        if "pd" in props and not (tr_r > 0 and det_r > 0):
            return False
        if "psd" in props and not (tr_r >= 0 and det_r >= 0):
            return False
    return True


def _matrix_pool_for(props: frozenset[str], is_real: bool) -> list[object]:
    eye = _candidate_matrices()[-1]
    matches = [m for m in _candidate_matrices() if _satisfies_matrix_props(m, props, is_real)]
    non_id = [m for m in matches if m != eye]
    return non_id if non_id else matches


def _is_zero_val(val) -> bool:  # noqa: ANN001
    import sympy as sp

    if isinstance(val, sp.MatrixBase):
        return bool(val.applyfunc(sp.expand).is_zero_matrix)
    return sp.expand(val) == 0


def _qdiff(lhs, rhs):  # noqa: ANN001, ANN202
    import sympy as sp

    l_mat, r_mat = isinstance(lhs, sp.MatrixBase), isinstance(rhs, sp.MatrixBase)
    if l_mat and r_mat:
        return (lhs - rhs).applyfunc(sp.expand)
    if l_mat and rhs == 0:
        return lhs.applyfunc(sp.expand)
    if r_mat and lhs == 0:
        return (-rhs).applyfunc(sp.expand)
    if not l_mat and not r_mat:
        return sp.expand(lhs - rhs)
    return None


def _eval_quantum_matrix_ast(
    node: AstNode,
    env: Mapping[str, object],
    assumptions: Mapping[str, Mapping[str, object]] | None,
) -> object | None:
    import sympy as sp

    is_mat = lambda v: isinstance(v, sp.MatrixBase)  # noqa: E731
    trace_arg = _extract_trace_arg(node, assumptions)
    if trace_arg is not None:
        inner = _eval_quantum_matrix_ast(trace_arg, env, assumptions)
        return inner.trace() if is_mat(inner) else None

    k = node.kind
    if k == "style" and len(node.children) == 1:
        return _eval_quantum_matrix_ast(node.children[0], env, assumptions)
    if k == "number" and node.value is not None:
        f = Fraction(node.value)
        return sp.Rational(f.numerator, f.denominator)
    if k == "symbol" and node.value:
        if node.value in env:
            return env[node.value]
        return _candidate_matrices()[-1] if _is_identity_symbol(node, assumptions) else None
    if k == "subscript" and len(node.children) == 2:
        base = _unwrap_style(node.children[0])
        if base.kind == "power" and base.attribute("operation") in {"adjoint", "transpose"}:
            val = _eval_quantum_matrix_ast(
                AstNode("subscript", children=(base.children[0], node.children[1])),
                env,
                assumptions,
            )
            if val is None:
                return None
            if base.attribute("operation") == "adjoint":
                return val.H if is_mat(val) else sp.conjugate(val)
            return val.T if is_mat(val) else val
        if base.kind == "symbol" and base.value:
            idx_parts: list[str] = []
            _index_names(node.children[1], idx_parts)
            joined = f"{base.value}_{'_'.join(idx_parts)}" if idx_parts else base.value
            return env.get(joined, env.get(base.value))
        return None
    if k == "negate" and len(node.children) == 1:
        val = _eval_quantum_matrix_ast(node.children[0], env, assumptions)
        return -val if val is not None else None  # type: ignore[operator]
    if k == "add" and len(node.children) >= 2:
        vals = [_eval_quantum_matrix_ast(ch, env, assumptions) for ch in node.children]
        if any(v is None for v in vals):
            return None
        acc = vals[0]
        for nxt in vals[1:]:
            if is_mat(acc) == is_mat(nxt):
                acc = acc + nxt  # type: ignore[operator]
            elif is_mat(acc) and nxt == 0:
                continue
            elif acc == 0 and is_mat(nxt):
                acc = nxt
            else:
                return None
        return acc
    if k in {"multiply", "call"} and len(node.children) >= 2:
        vals = [_eval_quantum_matrix_ast(ch, env, assumptions) for ch in node.children]
        if any(v is None for v in vals):
            return None
        acc = vals[0]
        for nxt in vals[1:]:
            acc = (nxt * acc) if (not is_mat(acc) and is_mat(nxt)) else (acc * nxt)  # type: ignore[operator]
        return acc
    if k == "divide" and len(node.children) == 2:
        lhs = _eval_quantum_matrix_ast(node.children[0], env, assumptions)
        rhs = _eval_quantum_matrix_ast(node.children[1], env, assumptions)
        if lhs is None or rhs is None or is_mat(rhs) or rhs == 0:
            return None
        return lhs / rhs  # type: ignore[operator]
    if k == "power" and len(node.children) == 2:
        base = _eval_quantum_matrix_ast(node.children[0], env, assumptions)
        if base is None:
            return None
        op = node.attribute("operation")
        if op == "adjoint":
            return base.H if is_mat(base) else sp.conjugate(base)
        if op == "transpose":
            return base.T if is_mat(base) else base
        exp_val = _eval_quantum_matrix_ast(node.children[1], env, assumptions)
        if not isinstance(exp_val, sp.Integer) or abs(int(exp_val)) > 6:
            return None
        exp = int(exp_val)
        if is_mat(base):
            if exp < 0 and base.det() == 0:
                return None
            return _candidate_matrices()[-1] if exp == 0 else base**exp  # type: ignore[operator]
        if base == 0 and exp <= 0:
            return None
        return base**exp  # type: ignore[operator]
    return None


def find_quantum_counterexample(
    parsed_a: ParsedFormula | AstNode,
    parsed_b: ParsedFormula | AstNode | None = None,
    assumptions: Mapping[str, Mapping[str, object]] | None = None,
    matrix_properties: Mapping[str, Iterable[str]] | None = None,
    *,
    symbol_constraints: Mapping[str, list[str]] | None = None,
) -> dict[str, object] | None:
    """Find an exact 2x2 matrix counterexample respecting declared quantum properties."""
    import sympy as sp

    from app.symbolic_worker import (
        _lookup_spec,
        _point_satisfies_constraints,
        _scalar_candidate_pool,
    )

    root_a = parsed_a.root if isinstance(parsed_a, ParsedFormula) else parsed_a
    if parsed_b is None:
        if root_a.kind != "equals" or len(root_a.children) != 2:
            return None
        lhs_node, rhs_node, is_eq_pair = root_a.children[0], root_a.children[1], False
    else:
        root_b = parsed_b.root if isinstance(parsed_b, ParsedFormula) else parsed_b
        if root_a.kind == "equals" and root_b.kind == "equals":
            if len(root_a.children) != 2 or len(root_b.children) != 2:
                return None
            lhs_node, rhs_node, is_eq_pair = root_a, root_b, True
        elif root_a.kind == "equals" or root_b.kind == "equals":
            return None
        else:
            lhs_node, rhs_node, is_eq_pair = root_a, root_b, False

    if assumptions:
        for spec in assumptions.values():
            shape = spec.get("shape")
            if spec.get("category") in {"vector", "tensor", "function", "distribution"} or (
                isinstance(shape, (list, tuple)) and tuple(shape) == (1, 1)
            ):
                return None

    props_map = _resolve_matrix_properties(assumptions, matrix_properties)
    if symbol_constraints:
        for owner, clist in symbol_constraints.items():
            spec = _lookup_spec(owner, dict(assumptions)) if assumptions else None
            if spec is not None and spec.get("category") == "matrix" and not (
                extract_matrix_properties(clist)
            ):
                return None

    vars_a = (
        parsed_a.free_variables
        if isinstance(parsed_a, ParsedFormula)
        else tuple(sorted(_analyze_symbols(root_a)[0]))
    )
    vars_b = (
        parsed_b.free_variables
        if isinstance(parsed_b, ParsedFormula)
        else tuple(sorted(_analyze_symbols(parsed_b)[0]))
        if parsed_b is not None
        else ()
    )
    symbols_seen = sorted({*vars_a, *vars_b})
    if not symbols_seen or len(symbols_seen) > 10:
        return None

    sym_categories: dict[str, str] = {}
    for pf in (parsed_a, parsed_b):
        if isinstance(pf, ParsedFormula):
            for sym in pf.symbols:
                sym_categories.setdefault(sym.name, sym.category)

    matrix_pools: dict[str, list[object]] = {}
    scalar_pools: dict[str, list[object]] = {}
    scalar_assumptions = dict(assumptions or {})

    for name in symbols_seen:
        spec = _lookup_spec(name, scalar_assumptions) if scalar_assumptions else None
        if spec is None and assumptions:
            if name in _IDENTITY_NAMES and name not in props_map:
                continue
            if name not in props_map:
                return None
        if (
            name in _IDENTITY_NAMES
            and name not in props_map
            and (spec is None or spec.get("category") == "matrix")
        ):
            continue
        cat = spec.get("category") if spec is not None else None
        if cat is None:
            if name in props_map or sym_categories.get(name) == "matrix" or assumptions is None:
                cat = "matrix"
            else:
                return None
        if cat == "matrix":
            props = props_map.get(name, frozenset())
            is_real = (spec.get("domain") in _REAL_DOMAINS) if spec is not None else False
            pool = _matrix_pool_for(props, is_real)
            if not pool:
                return None
            matrix_pools[name] = pool
        elif cat in {"scalar", "index"}:
            assert spec is not None
            c_map = dict(symbol_constraints) if symbol_constraints else None
            base_vals = [
                sp.Rational(v) if isinstance(v, int) else v
                for v in _scalar_candidate_pool(name, spec, c_map)
            ]
            s_pool = (
                [sp.I, 1 + sp.I, 2 - sp.I, *base_vals]
                if spec.get("domain") == "complex"
                else base_vals
            )
            if not s_pool:
                return None
            scalar_pools[name] = s_pool
        else:
            return None

    mat_names, scalar_names = list(matrix_pools), list(scalar_pools)
    assign_names = [n for n in symbols_seen if n in matrix_pools or n in scalar_pools] or list(
        symbols_seen
    )
    eye = _candidate_matrices()[-1]

    for trial in range(24):
        env: dict[str, object] = {}
        scalar_pt: dict[str, object] = {}
        for idx, name in enumerate(mat_names):
            env[name] = matrix_pools[name][(trial + idx) % len(matrix_pools[name])]
        for idx, name in enumerate(scalar_names):
            val = scalar_pools[name][(trial + idx) % len(scalar_pools[name])]
            env[name] = val
            if sp.im(val) == 0:
                scalar_pt[name] = sp.re(val)

        if scalar_pt and symbol_constraints and not _point_satisfies_constraints(
            scalar_pt, dict(symbol_constraints), scalar_assumptions
        ):
            continue

        if is_eq_pair:
            l1 = _eval_quantum_matrix_ast(lhs_node.children[0], env, assumptions)
            r1 = _eval_quantum_matrix_ast(lhs_node.children[1], env, assumptions)
            l2 = _eval_quantum_matrix_ast(rhs_node.children[0], env, assumptions)
            r2 = _eval_quantum_matrix_ast(rhs_node.children[1], env, assumptions)
            if None in (l1, r1, l2, r2):
                continue
            res1, res2 = _qdiff(l1, r1), _qdiff(l2, r2)
            if res1 is None or res2 is None:
                continue
            z1, z2 = _is_zero_val(res1), _is_zero_val(res2)
            if z1 == z2:
                continue
            lhs_val, rhs_val = res1, res2
            diff = _qdiff(res1, res2) or (res1 if not z1 else res2)
        else:
            lhs_val = _eval_quantum_matrix_ast(lhs_node, env, assumptions)
            rhs_val = _eval_quantum_matrix_ast(rhs_node, env, assumptions)
            if lhs_val is None or rhs_val is None:
                continue
            diff = _qdiff(lhs_val, rhs_val)
            if diff is None or _is_zero_val(diff):
                continue

        assignments = {name: _fmt_qval(env.get(name, eye)) for name in assign_names}
        lhs_s, rhs_s, diff_s = _fmt_qval(lhs_val), _fmt_qval(rhs_val), _fmt_qval(diff)
        if max(len(lhs_s), len(rhs_s), len(diff_s)) > 128 or any(
            len(v) > 128 for v in assignments.values()
        ):
            continue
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
    return None


__all__ = [
    "check_quantum_equivalence",
    "extract_matrix_properties",
    "find_quantum_counterexample",
]
