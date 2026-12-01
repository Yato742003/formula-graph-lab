"""Adversarial hard-case & property-based test suite for L3/L4 mathematical engines.

Covers the 4 real research gaps surfaced during independent Codex research runs
plus proactive edge cases, adversarial injection/soundness traps, and Hypothesis
soundness oracles:

1. Compound subscripted scalar parameters (``d_k``, ``d_v``, ``T_d``, ``d_{\\mathrm{model}}``)
   with fail-closed partial-coverage protection.
2. Contract-aware implicit multiplication (``a(a-1)``, ``A(B+C)``, ``T_d(x-y)``)
   while keeping genuine functions, unreviewed calls, builtins, and multi-arg calls fail-closed.
3. General linear, interval, relational, integer-tight, and contradictory constraint
   discharge (``a > 1``, ``0 < p < 1``, ``1 < \\alpha \\le 2``, ``x > y``, ``a != 1``)
   plus safe handling of malformed/malicious constraint strings.
4. Exact irrational, radical, and transcendental constant domain discharge &
   disguised-zero contradiction detection (``\\sqrt{3}``, ``1 - 1/\\sqrt{3}``,
   ``1 + \\exp(1) + \\exp(2)``, ``\\sqrt{4} - 2``) while preserving ``0^0`` and ``2^{65}``
   fail-closed guards and preventing false refutations on nested radicals.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.formula_ast import ast_to_sympy, parse_formula
from app.mcp_server import create_mcp_server
from app.symbol_contracts import (
    ContractReview,
    ReviewedContractValue,
    assess_domain_obligations,
    build_symbol_assumptions,
    discharge_domain_obligations_from_reviews,
    infer_contracts,
    infer_domain_obligations,
)
from app.verification import run_symbolic_check

_SCOPE = "eq-hard-suite"
_REVIEW_TIME = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _review(
    name: str,
    *,
    category: str = "scalar",
    domain: str = "real",
    shape: tuple[int | str, ...] | None = None,
    constraints: list[str] | None = None,
    scope: str = _SCOPE,
) -> ContractReview:
    resolved_shape = () if shape is None and category in {"scalar", "index"} else shape
    return ContractReview(
        review_id=f"rev_{name}_{category}_{domain}",
        symbol_name=name,
        reviewer_id="hard-test-reviewer",
        reviewer_role="researcher",
        decision="accepted",
        scope=scope,
        reviewed_contract=ReviewedContractValue(
            name=name,
            category=category,  # type: ignore[arg-type]
            domain=domain,  # type: ignore[arg-type]
            shape=resolved_shape,
            constraints=constraints or [],
            scope=scope,
        ),
        evidence=[f"hard-test:{name}"],
        reviewed_at=_REVIEW_TIME,
    )


def _mcp_check_compat(formula: str, contracts: list[dict[str, object]]) -> dict[str, object]:
    server = create_mcp_server(allow_local_subprocess=True)
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "fgl_check_compatibility")
    raw = tool.fn(formula=formula, contracts=contracts, response_format="json")
    return json.loads(raw)


def _mcp_verify(
    source_latex: str,
    target_latex: str,
    contracts: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    server = create_mcp_server(allow_local_subprocess=True)
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "fgl_verify_derivation")
    raw = tool.fn(
        source_latex=source_latex,
        target_latex=target_latex,
        contracts=contracts,
        response_format="json",
    )
    return json.loads(raw)


# ═══════════════════════════════════════════════════════════════════════
# 1. Compound Subscripted Scalar Parameters (d_k, d_v, T_d, d_{\mathrm{model}})
# ═══════════════════════════════════════════════════════════════════════


class TestCompoundSubscriptContracts:
    def test_attention_scaled_dot_product_with_dk_scalar_review_passes_compatibility(self) -> None:
        result = _mcp_check_compat(
            r"\frac{Q K^T}{\sqrt{d_k}}",
            [
                {"name": "Q", "category": "matrix", "shape": [2, 3], "domain": "real"},
                {"name": "K", "category": "matrix", "shape": [4, 3], "domain": "real"},
                {"name": "d_k", "category": "scalar", "shape": [], "domain": "positive"},
            ],
        )
        assert result["status"] == "ok"
        assert result["shape_status"] == "well_typed"
        assert result["result_shape"] == [2, 4]
        assert result["domain_status"] == "discharged"
        assert result["compatible"] is True

    def test_attention_scaled_dot_product_with_dk_verifies_symbolically(self) -> None:
        reviews = [
            _review("Q", category="matrix", shape=(2, 3), domain="real"),
            _review("K", category="matrix", shape=(4, 3), domain="real"),
            _review("d_k", category="scalar", shape=(), domain="positive"),
        ]
        result = run_symbolic_check(
            r"\frac{Q K^T}{\sqrt{d_k}}",
            r"\frac{1}{\sqrt{d_k}} Q K^T",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.vector.type == "well_typed"
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_styled_multichar_subscript_d_model_discharges_and_types(self) -> None:
        result = _mcp_check_compat(
            r"\frac{Q K^T}{\sqrt{d_{\mathrm{model}}}}",
            [
                {"name": "Q", "category": "matrix", "shape": [2, 3], "domain": "real"},
                {"name": "K", "category": "matrix", "shape": [4, 3], "domain": "real"},
                {"name": "d_model", "category": "scalar", "shape": [], "domain": "positive"},
            ],
        )
        assert result["shape_status"] == "well_typed"
        assert result["result_shape"] == [2, 4]
        assert result["domain_status"] == "discharged"
        assert result["compatible"] is True

    def test_multiple_sibling_subscripts_dk_and_dv_both_resolved(self) -> None:
        reviews = [
            _review("d_k", category="scalar", domain="positive"),
            _review("d_v", category="scalar", domain="positive"),
        ]
        result = run_symbolic_check(
            r"\frac{1}{\sqrt{d_k}} + \frac{1}{\sqrt{d_v}}",
            r"\frac{\sqrt{d_v} + \sqrt{d_k}}{\sqrt{d_k}\sqrt{d_v}}",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.vector.type == "well_typed"
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_partial_subscript_review_does_not_bypass_unreviewed_bare_base(self) -> None:
        """Fail-closed: reviewing d_k MUST NOT silently approve unreviewed bare d."""
        reviews = [_review("d_k", category="scalar", domain="positive")]
        result = run_symbolic_check(
            r"d + \frac{1}{\sqrt{d_k}}",
            r"\frac{1}{\sqrt{d_k}} + d",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.outcome == "unknown"
        assert result.error_code == "UNRESOLVED_SHAPE"

    def test_partial_subscript_review_does_not_bypass_unreviewed_sibling(self) -> None:
        """Fail-closed: reviewing d_k MUST NOT discharge unreviewed d_v."""
        result = _mcp_check_compat(
            r"\frac{1}{\sqrt{d_k}} + \frac{1}{\sqrt{d_v}}",
            [{"name": "d_k", "category": "scalar", "shape": [], "domain": "positive"}],
        )
        assert result["compatible"] is False
        assert result["domain_status"] in {"unresolved", "unsupported"}

    def test_scalar_base_review_on_subscript_still_works(self) -> None:
        result = _mcp_check_compat(
            r"\frac{Q K^T}{\sqrt{d_k}}",
            [
                {"name": "Q", "category": "matrix", "shape": [2, 3], "domain": "real"},
                {"name": "K", "category": "matrix", "shape": [4, 3], "domain": "real"},
                {"name": "d", "category": "scalar", "shape": [], "domain": "positive"},
                {"name": "k", "category": "index", "shape": [], "domain": "integer"},
            ],
        )
        assert result["shape_status"] == "well_typed"
        assert result["result_shape"] == [2, 4]
        assert result["domain_status"] == "discharged"
        assert result["compatible"] is True


# ═══════════════════════════════════════════════════════════════════════
# 2. Contract-Aware Implicit Multiplication vs Genuine Function Calls
# ═══════════════════════════════════════════════════════════════════════


class TestContractAwareImplicitMultiplication:
    def test_codex_tsallis_implicit_multiplication_discharges_and_types(self) -> None:
        result = _mcp_check_compat(
            r"\frac{1 - M}{a(a - 1)}",
            [
                {"name": "M", "category": "scalar", "shape": [], "domain": "positive"},
                {
                    "name": "a",
                    "category": "scalar",
                    "shape": [],
                    "domain": "positive",
                    "constraints": ["a > 1"],
                },
            ],
        )
        assert result["shape_status"] == "well_typed"
        assert result["result_shape"] == []
        assert result["domain_status"] == "discharged"
        assert result["compatible"] is True
        # Obligation expression text must not render as non-commutative function call fgl_nc_a.
        for ob in result["domain_obligations"]:
            assert "fgl_nc_a" not in str(ob["expression"])

    def test_scalar_juxtaposition_verifies_algebraic_expansion(self) -> None:
        reviews = [_review("a", category="scalar", domain="real")]
        result = run_symbolic_check(
            "a(a - 1)",
            "a^2 - a",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.vector.type == "well_typed"
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_tsallis_fraction_implicit_vs_expanded_denominator_supported(self) -> None:
        reviews = [
            _review("M", category="scalar", domain="real"),
            _review("a", category="scalar", domain="positive", constraints=["a > 1"]),
        ]
        result = run_symbolic_check(
            r"\frac{1 - M}{a(a - 1)}",
            r"\frac{1 - M}{a^2 - a}",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_matrix_juxtaposition_distributes_but_preserves_noncommutativity(self) -> None:
        reviews = [
            _review("A", category="matrix", shape=(2, 3), domain="real"),
            _review("B", category="matrix", shape=(3, 4), domain="real"),
            _review("C", category="matrix", shape=(3, 4), domain="real"),
        ]
        compat = _mcp_check_compat(
            "A(B + C)",
            [
                {"name": "A", "category": "matrix", "shape": [2, 3], "domain": "real"},
                {"name": "B", "category": "matrix", "shape": [3, 4], "domain": "real"},
                {"name": "C", "category": "matrix", "shape": [3, 4], "domain": "real"},
            ],
        )
        assert compat["shape_status"] == "well_typed"
        assert compat["result_shape"] == [2, 4]

        right = run_symbolic_check(
            "A(B + C)",
            "AB + AC",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert right.outcome == "supported"

        wrong_order = run_symbolic_check(
            "A(B + C)",
            "BA + CA",
            contract_reviews=[
                _review("A", category="matrix", shape=(3, 3), domain="real"),
                _review("B", category="matrix", shape=(3, 3), domain="real"),
                _review("C", category="matrix", shape=(3, 3), domain="real"),
            ],
            contract_review_scope=_SCOPE,
        )
        assert wrong_order.outcome != "supported"

    def test_subscripted_scalar_juxtaposition_verifies(self) -> None:
        reviews = [
            _review("T_d", category="scalar", domain="positive"),
            _review("x", category="scalar", domain="real"),
            _review("y", category="scalar", domain="real"),
        ]
        result = run_symbolic_check(
            r"T_d(x - y)",
            r"T_d x - T_d y",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.outcome == "supported"

    def test_genuine_function_contract_never_becomes_multiplication(self) -> None:
        """Fail-closed: f declared as function MUST remain f(x - 1), never f*(x - 1)."""
        reviews = [
            _review("f", category="function", shape=None, domain="real"),
            _review("x", category="scalar", domain="real"),
        ]
        result = run_symbolic_check(
            "f(x - 1)",
            "f x - f",
            contract_reviews=reviews,
            contract_review_scope=_SCOPE,
        )
        assert result.outcome != "supported"

    def test_unreviewed_call_never_silently_becomes_multiplication(self) -> None:
        parsed = parse_formula("g(x - 1)")
        sym = ast_to_sympy(
            parsed.root,
            symbol_assumptions={"x": {"category": "scalar", "domain": "real"}},
        )
        assert sym.is_Function

    def test_multi_argument_call_never_becomes_multiplication_even_if_scalar(self) -> None:
        parsed = parse_formula("a(x, y)")
        sym = ast_to_sympy(
            parsed.root,
            symbol_assumptions={
                "a": {"category": "scalar", "domain": "real"},
                "x": {"category": "scalar", "domain": "real"},
                "y": {"category": "scalar", "domain": "real"},
            },
        )
        assert sym.is_Function


# ═══════════════════════════════════════════════════════════════════════
# 3. General Linear, Interval, Relational & Contradictory Constraints
# ═══════════════════════════════════════════════════════════════════════


class TestGeneralConstraintDischarge:
    def _assess(self, latex: str, reviews: list[ContractReview]):
        parsed = parse_formula(latex)
        inferred = infer_contracts(parsed)
        obligations = infer_domain_obligations(inferred, parsed)
        assumptions = discharge_domain_obligations_from_reviews(
            obligations, reviews, scope=_SCOPE,
        )
        return assess_domain_obligations(obligations, assumptions)

    def test_strict_lower_bound_discharges_denominator_log_and_sqrt(self) -> None:
        reviews = [
            _review("M", category="scalar", domain="positive"),
            _review("a", category="scalar", domain="positive", constraints=["a > 1"]),
        ]
        assert self._assess(r"\frac{1 - M}{a \cdot (a - 1)}", reviews).status == "discharged"
        assert self._assess(r"\log(a - 1)", reviews).status == "discharged"
        assert self._assess(r"\sqrt{a - 1}", reviews).status == "discharged"

    def test_strict_lower_bound_fails_closed_when_zero_is_inside_domain(self) -> None:
        reviews = [_review("a", category="scalar", domain="positive", constraints=["a > 1"])]
        # a = 2 is allowed by a > 1 and zeroes out (a - 2)
        assert self._assess(r"\frac{1}{a - 2}", reviews).status == "unresolved"

    def test_nonstrict_lower_bound_discharges_sqrt_but_fails_closed_on_denominator(self) -> None:
        reviews = [_review("a", category="scalar", domain="real", constraints=["a >= 1"])]
        assert self._assess(r"\sqrt{a - 1}", reviews).status == "discharged"
        assert self._assess(r"\frac{1}{a}", reviews).status == "discharged"
        # a = 1 is allowed by a >= 1 and zeroes out (a - 1)
        assert self._assess(r"\frac{1}{a - 1}", reviews).status == "unresolved"
        assert self._assess(r"\log(a - 1)", reviews).status == "unresolved"

    def test_open_interval_0_lt_p_lt_1_discharges_product_and_log(self) -> None:
        reviews = [_review("p", category="scalar", domain="real", constraints=["0 < p < 1"])]
        assert self._assess(r"\frac{1}{p(1 - p)}", reviews).status == "discharged"
        assert self._assess(r"\log(1 - p)", reviews).status == "discharged"
        assert self._assess(r"\log(p)", reviews).status == "discharged"
        # p = 1/2 lies inside (0, 1) -> MUST fail closed
        assert self._assess(r"\frac{1}{p - \frac{1}{2}}", reviews).status == "unresolved"

    @pytest.mark.parametrize(
        "constraint_expr",
        [r"1 < \alpha <= 2", r"1 < \alpha \le 2", r"\alpha \in (1, 2]"],
    )
    def test_half_open_entmax_interval_discharges_lower_and_fails_closed_upper(
        self, constraint_expr: str
    ) -> None:
        reviews = [
            _review("alpha", category="scalar", domain="real", constraints=[constraint_expr])
        ]
        assert self._assess(r"\frac{1}{\alpha(\alpha - 1)}", reviews).status == "discharged"
        assert self._assess(r"\sqrt{2 - \alpha}", reviews).status == "discharged"
        # alpha = 2 is allowed by (1, 2] -> denominator (2 - alpha) MUST stay unresolved
        assert self._assess(r"\frac{1}{2 - \alpha}", reviews).status == "unresolved"

    def test_open_upper_bound_discharges_2_minus_alpha(self) -> None:
        reviews = [
            _review("alpha", category="scalar", domain="real", constraints=[r"1 < \alpha < 2"])
        ]
        assert self._assess(r"\frac{1}{(2 - \alpha)(\alpha - 1)}", reviews).status == "discharged"

    def test_multivariable_relational_constraints_x_gt_y_and_x_neq_y(self) -> None:
        gt_reviews = [
            _review("x", category="scalar", domain="real", constraints=["x > y"]),
            _review("y", category="scalar", domain="real"),
        ]
        assert self._assess(r"\frac{1}{x - y}", gt_reviews).status == "discharged"
        assert self._assess(r"\log(x - y)", gt_reviews).status == "discharged"
        assert self._assess(r"\frac{1}{y - x}", gt_reviews).status == "discharged"
        # x + y sign is unknown even when x > y
        assert self._assess(r"\frac{1}{x + y}", gt_reviews).status == "unresolved"

        neq_pos_reviews = [
            _review("x", category="scalar", domain="positive", constraints=["x != y"]),
            _review("y", category="scalar", domain="positive"),
        ]
        # x^2 - y^2 = (x - y)(x + y); x != y and x + y > 0 -> nonzero
        assert self._assess(r"\frac{1}{x^2 - y^2}", neq_pos_reviews).status == "discharged"

        # Without positivity, x = -y makes x^2 - y^2 = 0 -> MUST fail closed!
        neq_real_reviews = [
            _review("x", category="scalar", domain="real", constraints=["x != y"]),
            _review("y", category="scalar", domain="real"),
        ]
        assert self._assess(r"\frac{1}{x^2 - y^2}", neq_real_reviews).status == "unresolved"

    def test_factored_not_one_constraint_discharges_polynomial_denominators(self) -> None:
        pos_not_one = [_review("a", category="scalar", domain="positive", constraints=["a != 1"])]
        assert self._assess(r"\frac{1}{a(a - 1)}", pos_not_one).status == "discharged"
        assert self._assess(r"\frac{1}{a^2 - 1}", pos_not_one).status == "discharged"

        # Real a != 1 still allows a = -1 -> a^2 - 1 = 0 -> MUST fail closed
        real_not_one = [_review("a", category="scalar", domain="real", constraints=["a != 1"])]
        assert self._assess(r"\frac{1}{a^2 - 1}", real_not_one).status == "unresolved"

    def test_upper_bound_and_negative_constraints(self) -> None:
        reviews = [_review("a", category="scalar", domain="real", constraints=["a < -1"])]
        assert self._assess(r"\frac{1}{a + 1}", reviews).status == "discharged"
        assert self._assess(r"\log(-a)", reviews).status == "discharged"

    def test_integer_discrete_tightness(self) -> None:
        pos_int = [_review("n", category="scalar", domain="integer", constraints=["n > 0"])]
        assert self._assess(r"\sqrt{n - 1}", pos_int).status == "discharged"
        # n = 1 is a positive integer -> 1/(n - 1) MUST stay unresolved!
        assert self._assess(r"\frac{1}{n - 1}", pos_int).status == "unresolved"

        gt_one_int = [_review("n", category="scalar", domain="integer", constraints=["n > 1"])]
        assert self._assess(r"\frac{1}{n - 1}", gt_one_int).status == "discharged"
        assert self._assess(r"\sqrt{n - 2}", gt_one_int).status == "discharged"

    def test_contradictory_obligations_and_inconsistent_constraints_never_vacuously_pass(
        self,
    ) -> None:
        # a < 1 implies a - 2 < -1 < 0 -> sqrt(a - 2) is contradictory
        lt_one = [_review("a", category="scalar", domain="real", constraints=["a < 1"])]
        assert self._assess(r"\sqrt{a - 2}", lt_one).status == "contradictory"

        # Impossible interval a > 2 AND a < 1 MUST be flagged contradictory, never discharged
        impossible = [
            _review("a", category="scalar", domain="real", constraints=["a > 2", "a < 1"])
        ]
        assert self._assess(r"\frac{1}{a - 1}", impossible).status == "contradictory"

        # domain="negative" + constraint "a > 1" is contradictory
        dom_conflict = [
            _review("a", category="scalar", domain="real", constraints=["a < 0", "a > 1"])
        ]
        assert self._assess(r"\frac{1}{a}", dom_conflict).status == "contradictory"

    def test_malformed_or_malicious_constraint_strings_fail_closed_safely(self) -> None:
        evil = [
            _review(
                "a",
                category="scalar",
                domain="real",
                constraints=[
                    "__import__('os').system('echo pwned')",
                    "a > 1; drop table",
                    "a > " + "1+" * 200 + "1",
                    "??? === !!!",
                ],
            )
        ]
        # Must never raise or discharge
        assessment = self._assess(r"\frac{1}{a - 1}", evil)
        assert assessment.status == "unresolved"

    def test_decimal_and_descending_chained_bounds_are_exact(self) -> None:
        # Codex Tsallis alpha > 1.5 and descending 2 >= alpha > 1
        dec = [_review("a", category="scalar", domain="real", constraints=["a > 1.5"])]
        assert self._assess(r"\frac{1}{a - \frac{3}{2}}", dec).status == "discharged"
        assert self._assess(r"\frac{1}{a - 2}", dec).status == "unresolved"

        desc = [
            _review("alpha", category="scalar", domain="real", constraints=[r"2 >= \alpha > 1"])
        ]
        assert self._assess(r"\frac{1}{\alpha(\alpha - 1)}", desc).status == "discharged"
        assert self._assess(r"\sqrt{2 - \alpha}", desc).status == "discharged"
        assert self._assess(r"\frac{1}{2 - \alpha}", desc).status == "unresolved"

    def test_complex_domain_ignores_order_inequalities_but_allows_neq(self) -> None:
        """Order inequalities like z > 1 are undefined in C and MUST NOT discharge."""
        complex_order = [_review("z", category="scalar", domain="complex", constraints=["z > 1"])]
        assert self._assess(r"\frac{1}{z - 1}", complex_order).status == "unresolved"

        complex_neq = [_review("z", category="scalar", domain="complex", constraints=["z != 1"])]
        assert self._assess(r"\frac{1}{z - 1}", complex_neq).status == "discharged"

    def test_opposing_multivariable_relations_report_contradictory(self) -> None:
        opposing = [
            _review("x", category="scalar", domain="real", constraints=["x > y"]),
            _review("y", category="scalar", domain="real", constraints=["y >= x"]),
        ]
        assert self._assess(r"\frac{1}{x - y}", opposing).status == "contradictory"


# ═══════════════════════════════════════════════════════════════════════
# 4. Irrational, Radical & Transcendental Constant Discharge + Traps
# ═══════════════════════════════════════════════════════════════════════


class TestConstantRadicalAndTranscendentalDischarge:
    def test_codex_renyi2_fixed_point_without_manual_rationalization(self) -> None:
        result = run_symbolic_check(
            r"\frac{(1 - \frac{1}{\sqrt{3}})^2}{2} + \frac{1}{3}",
            r"1 - \frac{1}{\sqrt{3}}",
        )
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_codex_renyi2_effective_temperature_without_manual_rationalization(self) -> None:
        result = run_symbolic_check(
            r"\frac{2}{1 - \frac{1}{\sqrt{3}}}",
            r"3 + \sqrt{3}",
        )
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    def test_codex_exp_softmax_denominator_discharges_and_refutes_false_equality(self) -> None:
        refuted = run_symbolic_check(
            r"\frac{\exp(2)}{\exp(2) + \exp(1) + 1}",
            "1",
        )
        assert refuted.vector.domain == "discharged"
        assert refuted.outcome == "refuted"

        supported = run_symbolic_check(
            r"\frac{\exp(2)}{\exp(2) + \exp(1) + 1} + \frac{\exp(1) + 1}{\exp(2) + \exp(1) + 1}",
            "1",
        )
        assert supported.vector.domain == "discharged"
        assert supported.outcome == "supported"

    @pytest.mark.parametrize(
        ("lhs", "rhs"),
        [
            (r"\frac{1}{\sqrt{3} - \sqrt{2}}", r"\sqrt{3} + \sqrt{2}"),
            (r"\sqrt{3 + 2\sqrt{2}}", r"1 + \sqrt{2}"),
            (r"\frac{1}{\ln(2)} - \frac{1}{\ln(2)}", "0"),
            (r"\frac{\sqrt{1 - \frac{1}{\sqrt{3}}}}{\sqrt{1 - \frac{1}{\sqrt{3}}}}", "1"),
        ],
    )
    def test_irrational_and_transcendental_identities_discharge_and_verify(
        self, lhs: str, rhs: str
    ) -> None:
        result = run_symbolic_check(lhs, rhs)
        assert result.vector.domain == "discharged"
        assert result.outcome == "supported"

    @pytest.mark.parametrize(
        "bad_latex",
        [
            r"\frac{1}{\sqrt{4} - 2}",
            r"\frac{1}{(\sqrt{3})^2 - 3}",
            r"\frac{1}{\ln(1)}",
            r"\sqrt{1 - \sqrt{2}}",
            r"\log(1 - \sqrt{2})",
        ],
    )
    def test_disguised_constant_zero_and_invalid_domain_are_contradictory(
        self, bad_latex: str
    ) -> None:
        result = run_symbolic_check(bad_latex, bad_latex)
        assert result.vector.domain == "contradictory"
        assert result.outcome != "supported"

    def test_zero_to_zero_and_oversized_power_remain_fail_closed_unsupported(self) -> None:
        """SymPy evaluates 0**0 == 1; we MUST keep 1/0^0 and 1/2^{65} unsupported."""
        for expr in (r"\frac{1}{0^0}", r"\frac{1}{2^{65}}"):
            parsed = parse_formula(expr)
            obligations = infer_domain_obligations(infer_contracts(parsed), parsed)
            discharged = discharge_domain_obligations_from_reviews(obligations, [])
            assessment = assess_domain_obligations(obligations, discharged)
            assert assessment.status == "unsupported"
            check = run_symbolic_check(expr, expr)
            assert check.vector.domain == "unsupported"
            assert check.outcome == "unsupported"

    def test_mcp_verify_end_to_end_renyi2_and_tsallis(self) -> None:
        renyi = _mcp_verify(r"\frac{2}{1 - \frac{1}{\sqrt{3}}}", r"3 + \sqrt{3}")
        assert renyi["outcome"] == "supported"
        assert renyi["domain_status"] == "discharged"

        tsallis = _mcp_verify(
            r"\frac{1 - M}{a(a - 1)}",
            r"\frac{1 - M}{a^2 - a}",
            contracts=[
                {"name": "M", "category": "scalar", "shape": [], "domain": "positive"},
                {
                    "name": "a",
                    "category": "scalar",
                    "shape": [],
                    "domain": "positive",
                    "constraints": ["a > 1"],
                },
            ],
        )
        assert tsallis["outcome"] == "supported"
        assert tsallis["domain_status"] == "discharged"


# ═══════════════════════════════════════════════════════════════════════
# 5. Hypothesis Property-Based Soundness Oracles
# ═══════════════════════════════════════════════════════════════════════


@settings(max_examples=25, deadline=None)
@given(
    low=st.integers(min_value=-10, max_value=10),
    shift=st.integers(min_value=-5, max_value=5),
)
def test_pbt_lower_bound_discharge_soundness_oracle(low: int, shift: int) -> None:
    """Soundness oracle: if ``1 / (a - shift)`` is discharged under ``a > low``,
    then ``shift`` MUST NOT lie strictly above ``low`` (no feasible root exists).
    Conversely, whenever ``shift <= low``, ``a > low`` MUST discharge ``1 / (a - shift)``.
    """
    latex = rf"\frac{{1}}{{a - ({shift})}}" if shift < 0 else rf"\frac{{1}}{{a - {shift}}}"
    parsed = parse_formula(latex)
    reviews = [_review("a", category="scalar", domain="real", constraints=[f"a > {low}"])]
    obligations = infer_domain_obligations(infer_contracts(parsed), parsed)
    assumptions = discharge_domain_obligations_from_reviews(obligations, reviews, scope=_SCOPE)
    assessment = assess_domain_obligations(obligations, assumptions)

    if assessment.status == "discharged":
        # Soundness: no rational test point a > low can ever zero out (a - shift)
        assert shift <= low, f"UNSOUND discharge: a > {low} allows root a = {shift}!"
        for delta in (Fraction(1, 100), Fraction(1, 2), Fraction(1), Fraction(5)):
            assert (Fraction(low) + delta) - Fraction(shift) != 0
    if shift <= low:
        assert assessment.status == "discharged"
    else:
        assert assessment.status == "unresolved"


@settings(max_examples=20, deadline=None)
@given(
    p=st.integers(min_value=2, max_value=25),
    q=st.integers(min_value=2, max_value=25),
)
def test_pbt_radical_difference_denominator_oracle(p: int, q: int) -> None:
    """Oracle: ``1 / (sqrt(p) - sqrt(q))`` is discharged iff p != q, contradictory iff p == q."""
    parsed = parse_formula(rf"\frac{{1}}{{\sqrt{{{p}}} - \sqrt{{{q}}}}}")
    obligations = infer_domain_obligations(infer_contracts(parsed), parsed)
    assumptions = discharge_domain_obligations_from_reviews(obligations, [])
    assessment = assess_domain_obligations(obligations, assumptions)
    if p == q:
        assert assessment.status == "contradictory"
    else:
        assert assessment.status == "discharged"


@settings(max_examples=15, deadline=None)
@given(
    c1=st.integers(min_value=1, max_value=9),
    c2=st.integers(min_value=1, max_value=9),
)
def test_pbt_scalar_juxtaposition_expansion_and_hash_invariance(c1: int, c2: int) -> None:
    """Scalar implicit multiplication expands identically without mutating AST syntax hash."""
    lhs = f"a({c1} a + {c2})"
    rhs = f"{c1} a^2 + {c2} a"
    hash_before = parse_formula(lhs).syntax_hash
    reviews = [_review("a", category="scalar", domain="real")]
    result = run_symbolic_check(lhs, rhs, contract_reviews=reviews, contract_review_scope=_SCOPE)
    assert result.outcome == "supported"
    assert result.vector.domain == "discharged"
    assert parse_formula(lhs).syntax_hash == hash_before
    # Sanity check build_symbol_assumptions preserves scalar category
    assert build_symbol_assumptions(reviews, scope=_SCOPE)["a"]["category"] == "scalar"
