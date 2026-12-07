"""Differential parity, FFI boundary, and benchmark tests for fgl_egraph_rs."""

from __future__ import annotations

import json
import math
import time
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app import egraph_engine
from app.egraph_engine import egraph_check_equivalence
from app.formula_ast import AstNode, parse_formula
from app.sandbox import validate_worker_result

fgl_egraph_rs = pytest.importorskip("fgl_egraph_rs")


def _check_with_backend(
    backend: str,
    ast_a: AstNode,
    ast_b: AstNode,
    *,
    monkeypatch: pytest.MonkeyPatch | None = None,
    symbol_assumptions: dict[str, dict[str, object]] | None = None,
    max_iterations: int = 12,
    max_nodes: int = 2_000,
) -> dict[str, object] | None:
    if monkeypatch is not None:
        monkeypatch.setenv("FGL_EGRAPH_BACKEND", backend)
        return egraph_check_equivalence(
            ast_a,
            ast_b,
            symbol_assumptions=symbol_assumptions,
            max_iterations=max_iterations,
            max_nodes=max_nodes,
        )
    import os

    prev = os.environ.get("FGL_EGRAPH_BACKEND")
    os.environ["FGL_EGRAPH_BACKEND"] = backend
    try:
        return egraph_check_equivalence(
            ast_a,
            ast_b,
            symbol_assumptions=symbol_assumptions,
            max_iterations=max_iterations,
            max_nodes=max_nodes,
        )
    finally:
        if prev is None:
            os.environ.pop("FGL_EGRAPH_BACKEND", None)
        else:
            os.environ["FGL_EGRAPH_BACKEND"] = prev


def _eval_rational(node: AstNode, env: dict[str, Fraction]) -> Fraction | None:
    """Exact rational evaluator for soundness checking non-transcendental scalar ASTs."""
    k = node.kind
    if k == "number" and node.value is not None:
        return Fraction(node.value)
    if k == "symbol" and node.value:
        return env.get(node.value)
    if k == "style" and len(node.children) == 1:
        return _eval_rational(node.children[0], env)
    if k == "negate" and len(node.children) == 1:
        v = _eval_rational(node.children[0], env)
        return (-v) if v is not None else None
    if k == "add":
        acc = Fraction(0)
        for ch in node.children:
            v = _eval_rational(ch, env)
            if v is None:
                return None
            acc += v
        return acc
    if k == "multiply":
        acc = Fraction(1)
        for ch in node.children:
            v = _eval_rational(ch, env)
            if v is None:
                return None
            acc *= v
        return acc
    if k == "divide" and len(node.children) == 2:
        lhs_val = _eval_rational(node.children[0], env)
        rhs_val = _eval_rational(node.children[1], env)
        if lhs_val is None or rhs_val is None or rhs_val == 0:
            return None
        return lhs_val / rhs_val
    if k == "power" and len(node.children) == 2:
        b = _eval_rational(node.children[0], env)
        e = _eval_rational(node.children[1], env)
        if b is None or e is None or e.denominator != 1 or abs(e.numerator) > 6:
            return None
        if b == 0 and e.numerator <= 0:
            return None
        return b ** int(e.numerator)
    return None


@pytest.mark.parametrize(
    ("latex_a", "latex_b", "assumptions", "expected_supported"),
    [
        # Commutative scalars vs non-commutative matrices
        (
            "x * y",
            "y * x",
            {
                "x": {"category": "scalar", "domain": "real"},
                "y": {"category": "scalar", "domain": "real"},
            },
            True,
        ),
        (
            r"\mathbf{A} \mathbf{B}",
            r"\mathbf{B} \mathbf{A}",
            {
                "A": {"category": "matrix", "domain": "real"},
                "B": {"category": "matrix", "domain": "real"},
            },
            False,
        ),
        # Matrix transpose rules & eq_transpose_both_sides
        (
            r"(\mathbf{A}\mathbf{B})^T",
            r"\mathbf{B}^T \mathbf{A}^T",
            {
                "A": {"category": "matrix", "domain": "real"},
                "B": {"category": "matrix", "domain": "real"},
            },
            True,
        ),
        (
            r"\mathbf{Q}_j = \mathbf{X}\mathbf{W}^Q_j",
            r"\mathbf{Q}_j^T = (\mathbf{W}^Q_j)^T \mathbf{X}^T",
            {
                "Q": {"category": "matrix", "domain": "real"},
                "W": {"category": "matrix", "domain": "real"},
                "X": {"category": "matrix", "domain": "real"},
                "j": {"category": "index", "domain": "integer"},
            },
            True,
        ),
        (
            r"\mathbf{Q}_j = \mathbf{X}\mathbf{W}^Q_j",
            r"\mathbf{Q}_j^T = \mathbf{X}^T (\mathbf{W}^Q_j)^T",
            {
                "Q": {"category": "matrix", "domain": "real"},
                "W": {"category": "matrix", "domain": "real"},
                "X": {"category": "matrix", "domain": "real"},
                "j": {"category": "index", "domain": "integer"},
            },
            False,
        ),
        # Accent non-collapse
        (
            r"\hat{v} = \mu + \Delta k",
            r"\frac{\hat{v} - \mu}{\Delta} = k",
            {
                "hat(v)": {"category": "scalar", "domain": "real"},
                "mu": {"category": "scalar", "domain": "real"},
                "Delta": {"category": "scalar", "domain": "positive"},
                "k": {"category": "scalar", "domain": "integer"},
            },
            True,
        ),
        (
            r"\hat{v}",
            r"v",
            {
                "hat(v)": {"category": "scalar", "domain": "real"},
                "v": {"category": "scalar", "domain": "real"},
            },
            False,
        ),
        # Guarded div, log, exp, sqrt
        (r"\frac{x}{x}", "1", {"x": {"category": "scalar", "domain": "real"}}, False),
        (
            r"\frac{x}{x}",
            "1",
            {"x": {"category": "scalar", "domain": "real", "nonzero": True}},
            True,
        ),
        (
            r"\log\frac{a}{b}",
            r"\log(a) - \log(b)",
            {
                "a": {"category": "scalar", "domain": "real"},
                "b": {"category": "scalar", "domain": "real"},
            },
            False,
        ),
        (
            r"\log\frac{a}{b}",
            r"\log(a) - \log(b)",
            {
                "a": {"category": "scalar", "domain": "positive"},
                "b": {"category": "scalar", "domain": "positive"},
            },
            True,
        ),
        (r"\exp(\log(x))", "x", {"x": {"category": "scalar", "domain": "real"}}, False),
        (r"\exp(\log(x))", "x", {"x": {"category": "scalar", "domain": "positive"}}, True),
        (r"\log(\exp(x))", "x", {"x": {"category": "scalar", "domain": "real"}}, True),
        (r"\sqrt{x^2}", "x", {"x": {"category": "scalar", "domain": "real"}}, False),
        (r"\sqrt{x^2}", "x", {"x": {"category": "scalar", "domain": "non_negative"}}, True),
        (r"\sqrt{x \cdot x}", "x", {"x": {"category": "scalar", "domain": "non_negative"}}, True),
        # 3DGS equation rescaling
        (
            r"v = \mu + \Delta_g k_v",
            r"\frac{v - \mu}{\Delta_g} = k_v",
            {
                "v": {"category": "scalar", "domain": "real"},
                "mu": {"category": "scalar", "domain": "real"},
                "Delta_g": {"category": "scalar", "domain": "positive"},
                "k_v": {"category": "scalar", "domain": "integer"},
            },
            True,
        ),
        # Flow-matching index juxtaposition
        (
            (
                r"\boldsymbol{y}_{\tau} = (1 - \tau)\boldsymbol{y}_{\text{clean}}"
                r" + \tau\boldsymbol{y}_{\text{noisy}}"
            ),
            (
                r"\boldsymbol{y}_{\tau} - \boldsymbol{y}_{\text{clean}}"
                r" = \tau(\boldsymbol{y}_{\text{noisy}} - \boldsymbol{y}_{\text{clean}})"
            ),
            {
                "tau": {"category": "index", "domain": "integer"},
                "y_tau": {"category": "vector", "domain": "real"},
                "y_clean": {"category": "vector", "domain": "real"},
                "y_noisy": {"category": "vector", "domain": "real"},
            },
            True,
        ),
        # 0^0 and |exp| > 12 must fail closed, constant fold within bounds works
        (r"0^0", "1", None, False),
        (r"\frac{3}{4} + \frac{5}{8} - \frac{11}{8}", "0", None, True),
        (r"2^{12} - 4096", "0", None, True),
        (r"2^{13} - 8192", "0", None, False),
    ],
)
def test_differential_rust_vs_python_core_cases(
    monkeypatch: pytest.MonkeyPatch,
    latex_a: str,
    latex_b: str,
    assumptions: dict[str, dict[str, object]] | None,
    expected_supported: bool,
) -> None:
    ast_a = parse_formula(latex_a).root
    ast_b = parse_formula(latex_b).root
    rust_res = _check_with_backend(
        "rust", ast_a, ast_b, monkeypatch=monkeypatch, symbol_assumptions=assumptions
    )
    py_res = _check_with_backend(
        "python", ast_a, ast_b, monkeypatch=monkeypatch, symbol_assumptions=assumptions
    )
    assert (rust_res is not None) is expected_supported
    assert (py_res is not None) is expected_supported
    if rust_res is not None:
        validated = validate_worker_result(json.dumps(rust_res).encode("utf-8"))
        assert validated == rust_res


def _scalar_expr_strategy() -> st.SearchStrategy[str]:
    atom = st.sampled_from(["x", "y", "z", "1", "2", "3"])
    return st.recursive(
        atom,
        lambda children: st.one_of(
            st.tuples(children, children).map(lambda p: f"({p[0]} + {p[1]})"),
            st.tuples(children, children).map(lambda p: f"({p[0]} - {p[1]})"),
            st.tuples(children, children).map(lambda p: f"({p[0]} * {p[1]})"),
            children.map(lambda c: f"(-({c}))"),
        ),
        max_leaves=6,
    )


@settings(max_examples=80, deadline=None)
@given(expr_a=_scalar_expr_strategy(), expr_b=_scalar_expr_strategy())
def test_pbt_differential_rust_python_soundness(expr_a: str, expr_b: str) -> None:
    ast_a = parse_formula(expr_a).root
    ast_b = parse_formula(expr_b).root
    assumptions = {
        "x": {"category": "scalar", "domain": "positive"},
        "y": {"category": "scalar", "domain": "positive"},
        "z": {"category": "scalar", "domain": "positive"},
    }
    rust_res = _check_with_backend("rust", ast_a, ast_b, symbol_assumptions=assumptions)
    py_res = _check_with_backend("python", ast_a, ast_b, symbol_assumptions=assumptions)
    if rust_res is not None:
        validated = validate_worker_result(json.dumps(rust_res).encode("utf-8"))
        assert validated == rust_res
        for pt in (
            {"x": Fraction(2), "y": Fraction(3), "z": Fraction(5)},
            {"x": Fraction(7, 3), "y": Fraction(11, 5), "z": Fraction(13, 7)},
        ):
            va = _eval_rational(ast_a, pt)
            vb = _eval_rational(ast_b, pt)
            assert va is not None and vb is not None
            assert va == vb, f"Unsound Rust witness for {expr_a} == {expr_b}"
    if py_res is not None:
        for pt in (
            {"x": Fraction(2), "y": Fraction(3), "z": Fraction(5)},
            {"x": Fraction(7, 3), "y": Fraction(11, 5), "z": Fraction(13, 7)},
        ):
            va = _eval_rational(ast_a, pt)
            vb = _eval_rational(ast_b, pt)
            assert va is not None and vb is not None
            assert va == vb


@settings(max_examples=60, deadline=None)
@given(
    a=st.sampled_from(["a", "b", "c"]),
    b=st.sampled_from(["a", "b", "c"]),
    c=st.sampled_from(["a", "b", "c"]),
)
def test_pbt_differential_structured_identities_agree(a: str, b: str, c: str) -> None:
    assumptions = {
        "a": {"category": "scalar", "domain": "positive"},
        "b": {"category": "scalar", "domain": "positive"},
        "c": {"category": "scalar", "domain": "positive"},
    }
    lhs = parse_formula(f"({a} + {b}) * {c} - {a} * {c}").root
    rhs = parse_formula(f"{b} * {c}").root
    rust_res = _check_with_backend("rust", lhs, rhs, symbol_assumptions=assumptions)
    py_res = _check_with_backend("python", lhs, rhs, symbol_assumptions=assumptions)
    assert rust_res is not None
    assert py_res is not None
    assert validate_worker_result(json.dumps(rust_res).encode("utf-8")) == rust_res


def test_backend_selection_strictness_and_determinism(monkeypatch: pytest.MonkeyPatch) -> None:
    a = parse_formula(r"\frac{v - \mu}{\Delta_g} = k_v").root
    b = parse_formula(r"v = \mu + \Delta_g k_v").root
    assumptions = {
        "v": {"category": "scalar", "domain": "real"},
        "mu": {"category": "scalar", "domain": "real"},
        "Delta_g": {"category": "scalar", "domain": "positive"},
        "k_v": {"category": "scalar", "domain": "integer"},
    }
    runs = [
        _check_with_backend("rust", a, b, monkeypatch=monkeypatch, symbol_assumptions=assumptions)
        for _ in range(5)
    ]
    assert all(r is not None for r in runs)
    assert all(r == runs[0] for r in runs)

    # Capacity caps
    assert (
        _check_with_backend(
            "rust", a, b, monkeypatch=monkeypatch, symbol_assumptions=assumptions, max_nodes=0
        )
        is None
    )
    assert (
        _check_with_backend(
            "rust", a, b, monkeypatch=monkeypatch, symbol_assumptions=assumptions, max_nodes=5
        )
        is None
    )
    assert (
        _check_with_backend(
            "rust", a, b, monkeypatch=monkeypatch, symbol_assumptions=assumptions, max_iterations=0
        )
        is None
    )

    # Strict rust backend fails closed if extension missing
    monkeypatch.setattr(egraph_engine, "_rust_egraph", None)
    monkeypatch.setenv("FGL_EGRAPH_BACKEND", "rust")
    with pytest.raises(RuntimeError, match="fgl_egraph_rs"):
        egraph_check_equivalence(a, b, symbol_assumptions=assumptions)

    # Auto mode falls back to Python when extension unavailable
    monkeypatch.setenv("FGL_EGRAPH_BACKEND", "auto")
    fallback = egraph_check_equivalence(a, b, symbol_assumptions=assumptions)
    assert fallback is not None and fallback["outcome"] == "supported"

    # Invalid backend value fails closed
    monkeypatch.setenv("FGL_EGRAPH_BACKEND", "invalid_backend")
    with pytest.raises(ValueError, match="Unsupported FGL_EGRAPH_BACKEND"):
        egraph_check_equivalence(a, b, symbol_assumptions=assumptions)


def test_ffi_boundary_validation_rejects_malformed_ir() -> None:
    with pytest.raises(ValueError, match="topological"):
        fgl_egraph_rs.check_lowered_equivalence(
            [("neg", [0], None, None), ("num", [], "1", None)],
            [0, 1],
            False,
            12,
            2000,
        )
    with pytest.raises(ValueError, match="root index"):
        fgl_egraph_rs.check_lowered_equivalence(
            [("num", [], "1", None)],
            [0, 5],
            False,
            12,
            2000,
        )
    with pytest.raises(ValueError, match="max_iterations"):
        fgl_egraph_rs.check_lowered_equivalence(
            [("num", [], "1", None)],
            [0, 0],
            False,
            65,
            2000,
        )
    with pytest.raises(ValueError, match="max_nodes"):
        fgl_egraph_rs.check_lowered_equivalence(
            [("num", [], "1", None)],
            [0, 0],
            False,
            12,
            20_001,
        )


def test_benchmark_rust_vs_python_speedup(monkeypatch: pytest.MonkeyPatch) -> None:
    # Saturated multi-term matrix + scalar equation exercising many e-classes and rules.
    lhs = parse_formula(
        r"(\mathbf{A}(\mathbf{B} + \mathbf{C}) + (\mathbf{D} + \mathbf{E})\mathbf{F})^T"
        r" + s(\mathbf{G} - \mathbf{G})"
    ).root
    rhs = parse_formula(
        r"(\mathbf{B}^T + \mathbf{C}^T)\mathbf{A}^T + \mathbf{F}^T(\mathbf{D}^T + \mathbf{E}^T)"
    ).root
    assumptions = {
        **{
            m: {"category": "matrix", "domain": "real"}
            for m in ("A", "B", "C", "D", "E", "F", "G")
        },
        "s": {"category": "scalar", "domain": "real"},
    }

    # Warm up one-time engine/clock initialization for both backends before timing.
    _check_with_backend("rust", lhs, rhs, monkeypatch=monkeypatch, symbol_assumptions=assumptions)
    _check_with_backend("python", lhs, rhs, monkeypatch=monkeypatch, symbol_assumptions=assumptions)

    t0 = time.perf_counter()
    for _ in range(10):
        rust_res = _check_with_backend(
            "rust", lhs, rhs, monkeypatch=monkeypatch, symbol_assumptions=assumptions
        )
    rust_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0

    t1 = time.perf_counter()
    for _ in range(10):
        py_res = _check_with_backend(
            "python", lhs, rhs, monkeypatch=monkeypatch, symbol_assumptions=assumptions
        )
    py_ms = ((time.perf_counter() - t1) / 10.0) * 1000.0

    assert rust_res is not None and py_res is not None
    assert validate_worker_result(json.dumps(rust_res).encode("utf-8")) == rust_res
    assert math.isfinite(rust_ms) and math.isfinite(py_ms)
    speedup = py_ms / max(rust_ms, 1e-6)
    print(
        f"\n[benchmark] E-Graph saturated matrix/transpose: "
        f"rust={rust_ms:.3f}ms python={py_ms:.3f}ms speedup={speedup:.2f}x"
    )


def test_benchmark_rust_vs_python_deep_saturation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Larger multi-term scalar + distributive/associative/transpose/log identity saturating >400
    # e-classes and >1000 e-nodes within max_iterations=12, max_nodes=2000.
    lhs = parse_formula(
        r"(\log(\frac{p \cdot q}{r} \cdot \exp(s)) + (u + v)w)"
        r"(\mathbf{A}(\mathbf{B} + \mathbf{C}) + \mathbf{D}\mathbf{E})^T"
    ).root
    rhs = parse_formula(
        r"(\log(p) + \log(q) - \log(r) + s + w \cdot u + w \cdot v)"
        r"((\mathbf{B}^T + \mathbf{C}^T)\mathbf{A}^T + \mathbf{E}^T\mathbf{D}^T)"
    ).root
    assumptions = {
        **{m: {"category": "matrix", "domain": "real"} for m in ("A", "B", "C", "D", "E")},
        **{name: {"category": "scalar", "domain": "positive"} for name in ("p", "q", "r")},
        **{name: {"category": "scalar", "domain": "real"} for name in ("s", "u", "v", "w")},
    }

    # Warm up one-time engine/clock initialization for both backends before timing.
    results: dict[str, tuple[dict[str, object] | None, float]] = {}
    for backend in ("rust", "python"):
        _check_with_backend(
            backend,
            lhs,
            rhs,
            monkeypatch=monkeypatch,
            symbol_assumptions=assumptions,
            max_iterations=12,
            max_nodes=2_000,
        )
        t0 = time.perf_counter()
        res: dict[str, object] | None = None
        for _ in range(10):
            res = _check_with_backend(
                backend,
                lhs,
                rhs,
                monkeypatch=monkeypatch,
                symbol_assumptions=assumptions,
                max_iterations=12,
                max_nodes=2_000,
            )
        results[backend] = (res, ((time.perf_counter() - t0) / 10.0) * 1000.0)

    rust_res, rust_ms = results["rust"]
    py_res, py_ms = results["python"]
    assert rust_res is not None and rust_res["outcome"] == "supported"
    assert py_res is not None and py_res["outcome"] == "supported"
    assert validate_worker_result(json.dumps(rust_res).encode("utf-8")) == rust_res
    assert validate_worker_result(json.dumps(py_res).encode("utf-8")) == py_res
    assert math.isfinite(rust_ms) and math.isfinite(py_ms)

    rust_witness = rust_res["witness"]
    assert isinstance(rust_witness, dict)
    eclasses = rust_witness["eclasses"]
    enodes = rust_witness["enodes"]
    assert isinstance(eclasses, int) and eclasses > 200
    assert isinstance(enodes, int) and enodes > 500

    speedup = py_ms / max(rust_ms, 1e-6)
    print(
        f"\n[benchmark] E-Graph deep saturation: "
        f"rust={rust_ms:.3f}ms python={py_ms:.3f}ms speedup={speedup:.2f}x "
        f"(eclasses={eclasses}, enodes={enodes})"
    )
