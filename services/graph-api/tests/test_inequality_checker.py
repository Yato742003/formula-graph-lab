"""Comprehensive & adversarial tests for FEAT-01 inequality and finite-sum verification."""

from __future__ import annotations

import json
import re
import time
import tomllib
from fractions import Fraction
from pathlib import Path

import pytest
import sympy

from app.formula_ast import parse_formula
from app.inequality_checker import (
    _try_z3_prove,
    evaluate_finite_sums_and_products,
    is_order_relation,
    verify_inequality_pair,
)
from app.sandbox import validate_worker_result
from app.scalar_constraints import _RelationConstraint, _ScalarBound


def _assert_sandbox_valid(result: dict[str, object]) -> None:
    encoded = json.dumps(result, allow_nan=False).encode("utf-8")
    assert validate_worker_result(encoded) == result


# ═══════════════════════════════════════════════════════════════════════
# 1. is_order_relation
# ═══════════════════════════════════════════════════════════════════════


class TestIsOrderRelation:
    @pytest.mark.parametrize(
        "latex",
        [
            "a < b",
            r"a \leq b",
            r"a \le b",
            r"a \leqslant b",
            "a > b",
            r"a \geq b",
            r"a \ge b",
            r"a \geqslant b",
        ],
    )
    def test_accepts_order_relations(self, latex: str) -> None:
        parsed = parse_formula(latex)
        assert is_order_relation(parsed.root) is True

    @pytest.mark.parametrize(
        "latex",
        [
            "a = b",
            r"a \neq b",
            r"a \approx b",
            r"a \equiv b",
            r"A \otimes B",
            r"x \in \mathbb{R}",
            "x + 1",
            r"\sum_{k=1}^{n} k",
        ],
    )
    def test_rejects_non_order_nodes(self, latex: str) -> None:
        parsed = parse_formula(latex)
        assert is_order_relation(parsed.root) is False


# ═══════════════════════════════════════════════════════════════════════
# 2. Finite Sums, Products & Trig Support
# ═══════════════════════════════════════════════════════════════════════


class TestFiniteSumsAndProducts:
    def test_benchmark_odd_sum_equals_n_squared(self) -> None:
        res = verify_inequality_pair(r"\sum_{k=1}^{n} (2k - 1)", "n^2")
        assert res == {
            "outcome": "supported",
            "witness": {"method": "sympy_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res)

    def test_benchmark_sum_of_sec_squared_equals_L_sec_squared(self) -> None:
        res = verify_inequality_pair(r"\sum_{k=1}^{L} \sec^2(x)", r"L \sec^2(x)")
        assert res == {
            "outcome": "supported",
            "witness": {"method": "sympy_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res)

        res_cos = verify_inequality_pair(r"\sum_{k=1}^{L} \sec^2(x)", r"\frac{L}{\cos^2(x)}")
        assert res_cos == {
            "outcome": "supported",
            "witness": {"method": "sympy_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res_cos)

        res_assump = verify_inequality_pair(
            r"\sum_{k=1}^{L} \sec^2(x)",
            r"L \sec^2(x)",
            symbol_assumptions={
                "L": {"category": "scalar", "domain": "integer"},
                "x": {"category": "scalar", "domain": "real"},
            },
        )
        assert res_assump == {
            "outcome": "supported",
            "witness": {"method": "sympy_assumptions_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res_assump)

        res_sum_ineq = verify_inequality_pair(
            r"\sum_{k=1}^{L} (2k - 1) \geq L",
            symbol_assumptions={"L": {"category": "scalar", "domain": "integer"}},
            symbol_constraints={"L": ["L >= 1"]},
        )
        assert res_sum_ineq["outcome"] == "supported"
        _assert_sandbox_valid(res_sum_ineq)

    def test_evaluate_finite_sums_and_products_direct_sympy_trig_and_bounds(self) -> None:
        k, n, L, x = sympy.symbols("k n L x", real=True)

        sum_odd = evaluate_finite_sums_and_products(sympy.Sum(2 * k - 1, (k, 1, n)))
        assert sympy.simplify(sum_odd - n**2) == 0

        sum_sec = evaluate_finite_sums_and_products(sympy.Sum(sympy.sec(x) ** 2, (k, 1, L)))
        assert sympy.simplify(sum_sec - L / sympy.cos(x) ** 2) == 0

        sum_undef_sec = evaluate_finite_sums_and_products(
            sympy.Sum(sympy.Function("sec")(x) ** 2, (k, 1, L))
        )
        assert sympy.simplify(sum_undef_sec - L / sympy.cos(x) ** 2) == 0

        sum_csc = evaluate_finite_sums_and_products(sympy.Sum(sympy.csc(x), (k, 1, L)))
        assert sympy.simplify(sum_csc - L / sympy.sin(x)) == 0

        sum_cot = evaluate_finite_sums_and_products(sympy.Sum(sympy.cot(x), (k, 1, L)))
        assert sympy.simplify(sum_cot - L * sympy.cos(x) / sympy.sin(x)) == 0

        prod_const = evaluate_finite_sums_and_products(sympy.Product(2, (k, 1, n)))
        assert sympy.simplify(prod_const - 2**n) == 0

        prod_fact = evaluate_finite_sums_and_products(sympy.Product(k, (k, 1, 5)))
        assert prod_fact == 120

        # Nested finite sum
        i, j = sympy.symbols("i j", integer=True)
        nested = evaluate_finite_sums_and_products(
            sympy.Sum(sympy.Sum(1, (j, 1, i)), (i, 1, n))
        )
        assert sympy.simplify(nested - n * (n + 1) / 2) == 0

    def test_sum_product_safety_guards_infinite_empty_reversed_and_huge(self) -> None:
        k = sympy.Symbol("k", integer=True)
        f = sympy.Function("f")

        # Empty range k=1..0 -> 0 for Sum, 1 for Product
        assert evaluate_finite_sums_and_products(sympy.Sum(f(k), (k, 1, 0))) == 0
        assert evaluate_finite_sums_and_products(sympy.Product(f(k), (k, 1, 0))) == 1

        # Reversed concrete range k=5..1 must stay unevaluated (never Karr -15)
        rev = evaluate_finite_sums_and_products(sympy.Sum(2 * k - 1, (k, 5, 1)))
        assert isinstance(rev, sympy.Sum)

        # Infinite upper bound must stay unevaluated
        inf_sum = evaluate_finite_sums_and_products(sympy.Sum(1 / k**2, (k, 1, sympy.oo)))
        assert isinstance(inf_sum, sympy.Sum)

        # Huge concrete opaque sum must NOT hang expanding 10^7 terms
        huge = evaluate_finite_sums_and_products(sympy.Sum(f(k), (k, 1, 10**7)))
        assert isinstance(huge, sympy.Sum)

    def test_false_sum_equality_is_refuted(self) -> None:
        res = verify_inequality_pair(r"\sum_{k=1}^{n} k", "n^2")
        assert res["outcome"] == "refuted"
        _assert_sandbox_valid(res)


# ═══════════════════════════════════════════════════════════════════════
# 3. Benchmark Inequalities 1, 2, 3
# ═══════════════════════════════════════════════════════════════════════


class TestBenchmarkInequalities:
    def test_benchmark1_rational_beta_L_proved_with_L_beta_lt_2(self) -> None:
        assumptions = {
            "beta": {"category": "scalar", "domain": "real"},
            "L": {"category": "scalar", "domain": "real"},
        }
        constraints = {
            "beta": ["0 < beta < 1"],
            "L": ["L > 2", "L * beta < 2"],
        }
        res = verify_inequality_pair(
            r"\frac{\beta^2 (L - 2)}{1 - \beta} < \beta^2 L",
            symbol_assumptions=assumptions,
            symbol_constraints=constraints,
        )
        assert res == {
            "outcome": "supported",
            "witness": {"method": "sympy_assumptions_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res)

        # Also via Mode B (formula_b + relation_op) and LaTeX \beta / \in syntax
        res_mode_b = verify_inequality_pair(
            r"\frac{\beta^2 (L - 2)}{1 - \beta}",
            r"\beta^2 L",
            relation_op="<",
            symbol_assumptions=assumptions,
            symbol_constraints={"beta": [r"\beta \in (0, 1)"], "L": ["L > 2", r"L \beta < 2"]},
        )
        assert res_mode_b["outcome"] == "supported"
        _assert_sandbox_valid(res_mode_b)

        # Also via constraints-only (symbol_assumptions=None)
        res_con_only = verify_inequality_pair(
            r"\frac{\beta^2 (L - 2)}{1 - \beta} < \beta^2 L",
            symbol_constraints={"beta": ["0 < beta < 1"], "L": ["L > 2", "L * beta < 2"]},
        )
        assert res_con_only == {
            "outcome": "supported",
            "witness": {"method": "sympy_assumptions_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res_con_only)

    def test_benchmark1_rational_beta_L_refuted_without_L_beta_lt_2(self) -> None:
        assumptions = {
            "beta": {"category": "scalar", "domain": "real"},
            "L": {"category": "scalar", "domain": "real"},
        }
        constraints = {
            "beta": ["0 < beta < 1"],
            "L": ["L > 2"],
        }
        res = verify_inequality_pair(
            r"\frac{\beta^2 (L - 2)}{1 - \beta} < \beta^2 L",
            symbol_assumptions=assumptions,
            symbol_constraints=constraints,
        )
        assert res["outcome"] == "refuted"
        _assert_sandbox_valid(res)
        ce = res["counterexample"]
        assert isinstance(ce, dict)
        assert ce["method"] == "numeric_substitution"
        assigns = ce["assignments"]
        assert isinstance(assigns, dict)
        beta_val = sympy.Rational(assigns["beta"])
        L_val = sympy.Rational(assigns["L"])
        assert 0 < beta_val < 1
        assert L_val > 2
        assert L_val * beta_val > 2

    def test_benchmark1_fails_closed_when_beta_can_equal_one(self) -> None:
        res = verify_inequality_pair(
            r"\frac{\beta^2 (L - 2)}{1 - \beta} < \beta^2 L",
            symbol_assumptions={
                "beta": {"category": "scalar", "domain": "real"},
                "L": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"beta": ["0 < beta <= 1"], "L": ["L > 2", "L * beta < 2"]},
        )
        assert res["outcome"] != "supported"

    def test_benchmark2_exponential_proved_and_refuted_at_t_eq_1(self) -> None:
        assumptions = {"t": {"category": "scalar", "domain": "positive"}}

        proved = verify_inequality_pair(
            r"2^{-3t} < e^{-2t}",
            symbol_assumptions=assumptions,
        )
        assert proved == {
            "outcome": "supported",
            "witness": {"method": "sympy_assumptions_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(proved)

        refuted = verify_inequality_pair(
            r"2^{-3t} < e^{-4t}",
            symbol_assumptions=assumptions,
        )
        assert refuted["outcome"] == "refuted"
        _assert_sandbox_valid(refuted)
        ce = refuted["counterexample"]
        assert isinstance(ce, dict)
        assert ce["method"] == "numeric_substitution"
        assert ce["assignments"] == {"t": "1"}

        # Without t > 0, 2^{-3t} < e^{-2t} is false for t < 0
        unconstrained = verify_inequality_pair(r"2^{-3t} < e^{-2t}")
        assert unconstrained["outcome"] == "refuted"
        _assert_sandbox_valid(unconstrained)

    def test_benchmark3_exponential_growth_proved_concrete_and_symbolic(self) -> None:
        # Symbolic integer T >= 1, gamma > 0, T*gamma < t
        res_int = verify_inequality_pair(
            r"(1 + \gamma)^T - 1 < e^t",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "T": {"category": "scalar", "domain": "integer"},
                "t": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"T": ["T >= 1", r"T * \gamma < t"]},
        )
        assert res_int == {
            "outcome": "supported",
            "witness": {"method": "sympy_assumptions_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(res_int)

        # Real T >= 1, gamma > 0, T*gamma < t
        res_real = verify_inequality_pair(
            r"(1 + \gamma)^T - 1 < e^t",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "T": {"category": "scalar", "domain": "real"},
                "t": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"T": ["T >= 1", r"T * \gamma < t"]},
        )
        assert res_real["outcome"] == "supported"
        _assert_sandbox_valid(res_real)

        # Concrete T = 1 and T = 3
        res_t1 = verify_inequality_pair(
            r"(1 + \gamma)^1 - 1 < e^t",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "t": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"gamma": [r"\gamma < t"]},
        )
        assert res_t1["outcome"] == "supported"

        res_t3 = verify_inequality_pair(
            r"(1 + \gamma)^3 - 1 < e^t",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "t": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"gamma": [r"3 * \gamma < t"]},
        )
        assert res_t3["outcome"] == "supported"

    def test_benchmark3_refuted_when_unconstrained_or_missing_t_bound(self) -> None:
        unconstrained = verify_inequality_pair(r"(1 + \gamma)^T - 1 < e^t")
        assert unconstrained["outcome"] == "refuted"
        _assert_sandbox_valid(unconstrained)

        missing_bound = verify_inequality_pair(
            r"(1 + \gamma)^T - 1 < e^t",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "T": {"category": "scalar", "domain": "integer"},
                "t": {"category": "scalar", "domain": "positive"},
            },
            symbol_constraints={"T": ["T >= 1"]},
        )
        assert missing_bound["outcome"] == "refuted"
        _assert_sandbox_valid(missing_bound)


# ═══════════════════════════════════════════════════════════════════════
# 4. Bernoulli, Tangent Bounds, Constants, & Modes
# ═══════════════════════════════════════════════════════════════════════


class TestAnalyticAndAlgebraicInequalities:
    def test_bernoulli_inequality(self) -> None:
        res_geq = verify_inequality_pair(
            r"(1 + \gamma)^T \geq 1 + T \gamma",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "non_negative"},
                "T": {"category": "scalar", "domain": "integer"},
            },
            symbol_constraints={"T": ["T >= 1"]},
        )
        assert res_geq["outcome"] in {"unknown", "supported"}

        res_gt = verify_inequality_pair(
            r"(1 + \gamma)^T > 1 + T \gamma",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "positive"},
                "T": {"category": "scalar", "domain": "integer"},
            },
            symbol_constraints={"T": ["T > 1"]},
        )
        assert res_gt["outcome"] in {"unknown", "supported"}

    def test_tangent_bounds_and_quadratics(self) -> None:
        assert (
            verify_inequality_pair(
                "1 + x <= e^x",
                symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )["outcome"]
            == "supported"
        )
        assert (
            verify_inequality_pair(
                "t < e^t",
                symbol_assumptions={"t": {"category": "scalar", "domain": "real"}},
            )["outcome"]
            == "supported"
        )
        assert (
            verify_inequality_pair(
                "x^2 + 1 > 0",
                symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )["outcome"]
            == "supported"
        )
        assert (
            verify_inequality_pair(
                r"x^2 \geq 0",
                symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )["outcome"]
            == "supported"
        )
        # x = 0 violates x^2 > 0 -> must NEVER return supported
        assert (
            verify_inequality_pair(
                "x^2 > 0",
                symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )["outcome"]
            != "supported"
        )

    def test_exact_constant_comparisons_and_mode_b(self) -> None:
        ok = verify_inequality_pair("2^{-3} < e^{-2}")
        assert ok == {
            "outcome": "supported",
            "witness": {"method": "sympy_simplify", "difference": "0"},
        }
        _assert_sandbox_valid(ok)

        bad_rat = verify_inequality_pair("3 < 2")
        assert bad_rat == {
            "outcome": "refuted",
            "counterexample": {"method": "exact_constant_difference", "difference": "1"},
        }
        _assert_sandbox_valid(bad_rat)

        bad_exp = verify_inequality_pair("2^{-3} < e^{-4}")
        assert bad_exp["outcome"] == "refuted"
        _assert_sandbox_valid(bad_exp)

        mode_b = verify_inequality_pair("x + 1", "x", relation_op=">")
        assert mode_b["outcome"] == "supported"
        _assert_sandbox_valid(mode_b)

        chained = verify_inequality_pair(
            "0 < x < x + 1",
            symbol_assumptions={"x": {"category": "scalar", "domain": "positive"}},
        )
        assert chained["outcome"] == "supported"


# ═══════════════════════════════════════════════════════════════════════
# 5. Euler's e Variable Preservation & Adversarial Fail-Closed Traps
# ═══════════════════════════════════════════════════════════════════════


class TestEulerEAndFailClosedAdversarial:
    def test_explicitly_declared_e_is_not_treated_as_euler_constant(self) -> None:
        # e declared positive real (can be e = 1 -> e^2 = 1 < 4) -> MUST refute, not prove!
        res = verify_inequality_pair(
            "e^2 > 4",
            symbol_assumptions={"e": {"category": "scalar", "domain": "positive"}},
        )
        assert res["outcome"] == "refuted"
        _assert_sandbox_valid(res)

        # e declared real (can be negative) * t > 0 -> MUST refute!
        res_prod = verify_inequality_pair(
            "e * t > 0",
            symbol_assumptions={
                "e": {"category": "scalar", "domain": "real"},
                "t": {"category": "scalar", "domain": "positive"},
            },
        )
        assert res_prod["outcome"] == "refuted"
        _assert_sandbox_valid(res_prod)

        # Subscripted e_1 is not Euler's e
        res_sub = verify_inequality_pair(
            "e_1 < e_2",
            symbol_assumptions={
                "e_1": {"category": "scalar", "domain": "real"},
                "e_2": {"category": "scalar", "domain": "real"},
            },
        )
        assert res_sub["outcome"] == "refuted"
        _assert_sandbox_valid(res_sub)

        # Sum binder named e stays bound integer variable
        res_sum = verify_inequality_pair(r"\sum_{e=1}^{n} e", r"\frac{n(n + 1)}{2}")
        assert res_sum["outcome"] == "supported"

    def test_non_scalar_and_complex_order_inequalities_fail_closed(self) -> None:
        mat = verify_inequality_pair(
            "A < B",
            symbol_assumptions={
                "A": {"category": "matrix", "domain": "real"},
                "B": {"category": "matrix", "domain": "real"},
            },
        )
        assert mat["outcome"] == "unsupported"

        cpx = verify_inequality_pair(
            "z > 1",
            symbol_assumptions={"z": {"category": "scalar", "domain": "complex"}},
        )
        assert cpx["outcome"] == "unsupported"

        styled = verify_inequality_pair(r"\mathbf{A} > 0")
        assert styled["outcome"] == "unsupported"

    def test_contradictory_constraints_never_vacuously_prove(self) -> None:
        contra = verify_inequality_pair(
            "x > 100",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
            symbol_constraints={"x": ["x > 2", "x < 1"]},
        )
        assert contra == {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
        _assert_sandbox_valid(contra)

        opposing = verify_inequality_pair(
            "x < y",
            symbol_assumptions={
                "x": {"category": "scalar", "domain": "real"},
                "y": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"x": ["x > y"], "y": ["y >= x"]},
        )
        assert opposing["outcome"] == "unknown"

    def test_unparseable_constraint_cannot_prove_or_fabricate_counterexample(self) -> None:
        res = verify_inequality_pair(
            "a < 0",
            symbol_assumptions={"a": {"category": "scalar", "domain": "positive"}},
            symbol_constraints={"a": ["a is prime and unparseable"]},
        )
        assert res == {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
        _assert_sandbox_valid(res)

    def test_division_by_zero_hole_cannot_be_proved(self) -> None:
        hole = verify_inequality_pair(
            r"\frac{1}{x} < \frac{1}{x} + 1",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
        )
        assert hole["outcome"] != "supported"

        inv_sq = verify_inequality_pair(
            r"\frac{1}{x^2} > 0",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
        )
        assert inv_sq["outcome"] != "supported"

        inv_sq_nz = verify_inequality_pair(
            r"\frac{1}{x^2} > 0",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real", "nonzero": True}},
        )
        assert inv_sq_nz["outcome"] == "supported"

    def test_sample_counterexamples_false_and_invalid_inputs(self) -> None:
        no_ce = verify_inequality_pair(
            "t < 0",
            symbol_assumptions={"t": {"category": "scalar", "domain": "positive"}},
            sample_counterexamples=False,
        )
        assert no_ce == {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
        _assert_sandbox_valid(no_ce)

        bad_op = verify_inequality_pair("a", "b", relation_op="approx")
        assert bad_op["outcome"] == "unsupported"

        no_rel = verify_inequality_pair("x + 1")
        assert no_rel["outcome"] == "unsupported"

        bad_assump = verify_inequality_pair(
            "x > 0",
            symbol_assumptions={"x": {"category": "invalid", "domain": "real"}},  # type: ignore[dict-item]
        )
        assert bad_assump["outcome"] == "error"

    def test_timeout_note_reports_timeout_when_deadline_exceeded(self, monkeypatch) -> None:
        ticks = iter([0.0, 100.0, 100.0, 100.0])
        monkeypatch.setattr("app.inequality_checker.time.monotonic", lambda: next(ticks))
        res = verify_inequality_pair("x < x + 1", timeout_note=True)
        assert res == {"outcome": "timeout", "error_code": "INEQUALITY_TIMEOUT"}


# ═══════════════════════════════════════════════════════════════════════
# 6. Z3 SMT Prover Soundness, Rational Division, Provenance & Pin Sync
# ═══════════════════════════════════════════════════════════════════════


def test_dockerfile_sandbox_z3_pin_matches_pyproject_and_uv_lock() -> None:
    graph_api_dir = Path(__file__).resolve().parents[1]
    dockerfile = (graph_api_dir / "Dockerfile.sandbox").read_text(encoding="utf-8")
    docker_match = re.search(r"z3-solver==([0-9A-Za-z._-]+)", dockerfile)
    assert docker_match is not None, "Dockerfile.sandbox must pin z3-solver==<version>"
    docker_ver = docker_match.group(1)

    pyproject = tomllib.loads((graph_api_dir / "pyproject.toml").read_text(encoding="utf-8"))
    z3_deps = pyproject["project"]["optional-dependencies"]["z3"]
    assert z3_deps == [f"z3-solver=={docker_ver}"]

    uv_lock = tomllib.loads((graph_api_dir / "uv.lock").read_text(encoding="utf-8"))
    lock_versions = [
        pkg["version"] for pkg in uv_lock["package"] if pkg.get("name") == "z3-solver"
    ]
    assert lock_versions == [docker_ver]


class TestZ3InequalityProver:
    @pytest.fixture(autouse=True)
    def _require_z3(self) -> None:
        pytest.importorskip("z3")

    def test_z3_proves_amgm_and_rational_inequalities_with_z3_unsat_witness(self) -> None:
        amgm = verify_inequality_pair(
            r"a^2 + b^2 + c^2 \ge a b + b c + c a",
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "real"},
                "b": {"category": "scalar", "domain": "real"},
                "c": {"category": "scalar", "domain": "real"},
            },
        )
        assert amgm == {
            "outcome": "supported",
            "witness": {"method": "z3_unsat", "difference": "0"},
        }
        _assert_sandbox_valid(amgm)

        nesbitt = verify_inequality_pair(
            r"\frac{a}{b + c} + \frac{b}{c + a} + \frac{c}{a + b} \ge \frac{3}{2}",
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "positive"},
                "b": {"category": "scalar", "domain": "positive"},
                "c": {"category": "scalar", "domain": "positive"},
            },
        )
        assert nesbitt == {
            "outcome": "supported",
            "witness": {"method": "z3_unsat", "difference": "0"},
        }
        _assert_sandbox_valid(nesbitt)

        amgm_ratio = verify_inequality_pair(
            r"\frac{a^2 + b^2 + c^2}{a b + b c + c a} \ge 1",
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "positive"},
                "b": {"category": "scalar", "domain": "positive"},
                "c": {"category": "scalar", "domain": "positive"},
            },
        )
        assert amgm_ratio == {
            "outcome": "supported",
            "witness": {"method": "z3_unsat", "difference": "0"},
        }
        _assert_sandbox_valid(amgm_ratio)

    def test_z3_handles_bernoulli_cauchy_schwarz_and_reciprocal_rational_directly(self) -> None:
        for formula, assump in (
            (
                r"(1 + \gamma)^3 \ge 1 + 3\gamma",
                {"gamma": {"category": "scalar", "domain": "non_negative"}},
            ),
            (
                r"(1 + \gamma)^4 \ge 1 + 4\gamma",
                {"gamma": {"category": "scalar", "domain": "non_negative"}},
            ),
            (
                r"(a^2 + b^2)(c^2 + d^2) \ge (a c + b d)^2",
                {
                    "a": {"category": "scalar", "domain": "real"},
                    "b": {"category": "scalar", "domain": "real"},
                    "c": {"category": "scalar", "domain": "real"},
                    "d": {"category": "scalar", "domain": "real"},
                },
            ),
            (
                r"(a + b)(\frac{1}{a} + \frac{1}{b}) \ge 4",
                {
                    "a": {"category": "scalar", "domain": "positive"},
                    "b": {"category": "scalar", "domain": "positive"},
                },
            ),
        ):
            res = verify_inequality_pair(formula, symbol_assumptions=assump)
            assert res["outcome"] == "supported"
            _assert_sandbox_valid(res)

        g = sympy.Symbol("gamma", real=True, nonnegative=True)
        assert (
            _try_z3_prove(
                1 + 3 * g,
                (1 + g) ** 3,
                strict=False,
                bounds={"gamma": _ScalarBound(lower=Fraction(0))},
                relations=[],
                eval_assumptions={"gamma": {"category": "scalar", "domain": "non_negative"}},
            )
            is True
        )
        assert (
            _try_z3_prove(
                1 + 4 * g,
                (1 + g) ** 4,
                strict=False,
                bounds={"gamma": _ScalarBound(lower=Fraction(0))},
                relations=[],
                eval_assumptions={"gamma": {"category": "scalar", "domain": "non_negative"}},
            )
            is True
        )
        a, b, c, d = sympy.symbols("a b c d", real=True)
        assert (
            _try_z3_prove(
                (a * c + b * d) ** 2,
                (a**2 + b**2) * (c**2 + d**2),
                strict=False,
                bounds={},
                relations=[],
                eval_assumptions={
                    n: {"category": "scalar", "domain": "real"} for n in ("a", "b", "c", "d")
                },
            )
            is True
        )
        ap, bp = sympy.symbols("a b", positive=True)
        assert (
            _try_z3_prove(
                sympy.Integer(4),
                (ap + bp) * (1 / ap + 1 / bp),
                strict=False,
                bounds={
                    "a": _ScalarBound(lower=Fraction(0), lower_strict=True),
                    "b": _ScalarBound(lower=Fraction(0), lower_strict=True),
                },
                relations=[],
                eval_assumptions={
                    "a": {"category": "scalar", "domain": "positive"},
                    "b": {"category": "scalar", "domain": "positive"},
                },
            )
            is True
        )

    def test_z3_chained_inequality_attributes_z3_unsat_when_any_step_uses_z3(self) -> None:
        chained = verify_inequality_pair(
            r"a b + b c + c a \le a^2 + b^2 + c^2 \le (a + b + c)^2",
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "non_negative"},
                "b": {"category": "scalar", "domain": "non_negative"},
                "c": {"category": "scalar", "domain": "non_negative"},
            },
        )
        assert chained == {
            "outcome": "supported",
            "witness": {"method": "z3_unsat", "difference": "0"},
        }
        _assert_sandbox_valid(chained)

    def test_z3_prevents_vacuous_truth_on_nonlinear_contradictory_premises(self) -> None:
        res = verify_inequality_pair(
            "x < 0",
            symbol_assumptions={
                "x": {"category": "scalar", "domain": "real"},
                "y": {"category": "scalar", "domain": "real"},
            },
            symbol_constraints={"x": ["x > 2", "x * y < 3"], "y": ["y > 2"]},
        )
        assert res == {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
        _assert_sandbox_valid(res)

        x, y = sympy.symbols("x y", real=True)
        assert (
            _try_z3_prove(
                x,
                sympy.Integer(0),
                strict=True,
                bounds={
                    "x": _ScalarBound(lower=Fraction(2), lower_strict=True),
                    "y": _ScalarBound(lower=Fraction(2), lower_strict=True),
                },
                relations=[_RelationConstraint(lhs=x * y, op="<", rhs=sympy.Integer(3))],
                eval_assumptions={
                    "x": {"category": "scalar", "domain": "real"},
                    "y": {"category": "scalar", "domain": "real"},
                },
            )
            is None
        )

    def test_z3_integer_real_mix_and_symbolic_exponent_remain_sound(self) -> None:
        # Symbolic integer exponent cannot be encoded by Z3 and must stay unknown, never refuted.
        bernoulli_sym = verify_inequality_pair(
            r"(1 + \gamma)^T \ge 1 + T \gamma",
            symbol_assumptions={
                "gamma": {"category": "scalar", "domain": "non_negative"},
                "T": {"category": "scalar", "domain": "integer"},
            },
            symbol_constraints={"T": ["T >= 1"]},
        )
        assert bernoulli_sym == {"outcome": "unknown", "witness": {"method": "sympy_inconclusive"}}
        _assert_sandbox_valid(bernoulli_sym)

        # Nonlinear integer polynomial uses pure Real QF_NRA (sound over-approx, no QF_NIRA).
        int_amgm = verify_inequality_pair(
            r"a^2 + b^2 + c^2 \ge a b + b c + c a",
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "integer"},
                "b": {"category": "scalar", "domain": "integer"},
                "c": {"category": "scalar", "domain": "integer"},
            },
        )
        assert int_amgm == {
            "outcome": "supported",
            "witness": {"method": "z3_unsat", "difference": "0"},
        }

        # Linear integer goal x > 0 => x >= 1 uses pure QF_LIA cleanly.
        x_int = sympy.Symbol("x", integer=True)
        assert (
            _try_z3_prove(
                sympy.Integer(1),
                x_int,
                strict=False,
                bounds={},
                relations=[_RelationConstraint(lhs=x_int, op=">", rhs=sympy.Integer(0))],
                eval_assumptions={"x": {"category": "scalar", "domain": "integer"}},
            )
            is True
        )

        # Integer-only truth n^2 >= n fails over R at 1/2: Z3 returns None and NEVER emits refuted.
        int_only = verify_inequality_pair(
            "n^2 >= n",
            symbol_assumptions={"n": {"category": "scalar", "domain": "integer"}},
        )
        assert int_only["outcome"] == "unknown"

    def test_z3_blocks_zero_denominator_holes_even_on_direct_calls(self) -> None:
        hole_sq = verify_inequality_pair(
            r"\frac{1}{x^2} > 0",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
        )
        assert hole_sq["outcome"] != "supported"

        hole_cancel = verify_inequality_pair(
            r"\frac{1}{x} < \frac{1}{x} + 1",
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
        )
        assert hole_cancel["outcome"] != "supported"

        x = sympy.Symbol("x", real=True)
        assert (
            _try_z3_prove(
                sympy.Integer(0),
                1 / x**2,
                strict=True,
                bounds={},
                relations=[],
                eval_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )
            is None
        )
        assert (
            _try_z3_prove(
                1 / x,
                1 / x + 1,
                strict=True,
                bounds={},
                relations=[],
                eval_assumptions={"x": {"category": "scalar", "domain": "real"}},
            )
            is None
        )

    def test_z3_rejects_transcendentals_high_degree_var_cap_and_expired_deadline(self) -> None:
        x = sympy.Symbol("x", real=True)
        real_one = {"x": {"category": "scalar", "domain": "real"}}
        assert (
            _try_z3_prove(
                sympy.Integer(0),
                sympy.exp(x),
                strict=True,
                bounds={},
                relations=[],
                eval_assumptions=real_one,
            )
            is None
        )
        assert (
            _try_z3_prove(
                sympy.Integer(0),
                x**10,
                strict=False,
                bounds={},
                relations=[],
                eval_assumptions=real_one,
            )
            is None
        )
        many = sympy.symbols("x0 x1 x2 x3 x4 x5 x6 x7 x8", real=True)
        assert (
            _try_z3_prove(
                sympy.Integer(0),
                sum(v**2 for v in many),
                strict=False,
                bounds={},
                relations=[],
                eval_assumptions={v.name: {"category": "scalar", "domain": "real"} for v in many},
            )
            is None
        )
        assert (
            _try_z3_prove(
                sympy.Integer(0),
                x**2,
                strict=False,
                bounds={},
                relations=[],
                eval_assumptions=real_one,
                deadline=time.monotonic() - 1.0,
            )
            is None
        )
