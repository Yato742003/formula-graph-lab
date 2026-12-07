"""Unit and adversarial tests for FEAT-02 quantum matrix/operator properties."""

from __future__ import annotations

import pytest

from app.formula_ast import parse_formula
from app.quantum_operators import (
    check_quantum_equivalence,
    extract_matrix_properties,
    find_quantum_counterexample,
)
from app.sandbox import _validate_single_worker_result
from app.symbol_contracts import SymbolContract, infer_expression_shape


def _assert_valid_witness(res: dict[str, object] | None) -> dict[str, object]:
    assert res is not None
    assert res["outcome"] == "supported"
    assert _validate_single_worker_result(res) == res
    return res


def _assert_valid_counterexample(res: dict[str, object] | None) -> dict[str, object]:
    assert res is not None
    assert res["outcome"] == "refuted"
    assert _validate_single_worker_result(res) == res
    ce = res["counterexample"]
    assert isinstance(ce, dict)
    assert ce["method"] == "matrix_counterexample"
    return ce


# ── 1. Matrix Property Extraction (Fail-Closed) ──────────────────────


class TestExtractMatrixProperties:
    def test_recognizes_all_canonical_properties_and_normalizes_separators(self) -> None:
        assert extract_matrix_properties(["Hermitian"]) == frozenset({"hermitian"})
        assert extract_matrix_properties(["PSD", "positive-semidefinite"]) == frozenset({"psd"})
        assert extract_matrix_properties(["PD", "positive_definite"]) == frozenset({"pd"})
        assert extract_matrix_properties(["Unitary"]) == frozenset({"unitary"})
        assert extract_matrix_properties(["orthogonal"]) == frozenset({"orthogonal"})
        assert extract_matrix_properties(["SYMMETRIC"]) == frozenset({"symmetric"})
        assert extract_matrix_properties(["Density-Matrix"]) == frozenset(
            {"density_matrix", "hermitian", "psd", "tr_one"}
        )
        assert extract_matrix_properties(["density matrix"]) == frozenset(
            {"density_matrix", "hermitian", "psd", "tr_one"}
        )

    def test_fail_closed_ignores_negated_or_unknown_constraints(self) -> None:
        assert extract_matrix_properties([]) == frozenset()
        assert (
            extract_matrix_properties(
                ["non-hermitian", "not unitary", "invertible", "x > 0", "", "hermitian?"]
            )
            == frozenset()
        )
        # Never over-infer unstated properties
        assert extract_matrix_properties(["orthogonal"]) == frozenset({"orthogonal"})
        assert extract_matrix_properties(["symmetric"]) == frozenset({"symmetric"})
        assert extract_matrix_properties(["psd"]) == frozenset({"psd"})


# ── 2. Adjoint & Transpose Algebra ───────────────────────────────────


class TestAdjointAndOperatorRules:
    def test_structural_adjoint_identities_without_assumptions(self) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(A^\dagger)^\dagger").root,
                parse_formula("A").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(A B)^\dagger").root,
                parse_formula(r"B^\dagger A^\dagger").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(A + B)^\dagger").root,
                parse_formula(r"A^\dagger + B^\dagger").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(2 A)^\dagger").root,
                parse_formula(r"2 A^\dagger").root,
            )
        )

    def test_adjoint_order_reversal_fails_closed(self) -> None:
        assert (
            check_quantum_equivalence(
                parse_formula(r"(A B)^\dagger").root,
                parse_formula(r"A^\dagger B^\dagger").root,
            )
            is None
        )

    def test_scalar_factoring_in_adjoint_requires_real_scalar(self) -> None:
        real_c = {
            "c": {"category": "scalar", "domain": "real"},
            "A": {"category": "matrix", "domain": "complex"},
        }
        complex_c = {
            "c": {"category": "scalar", "domain": "complex"},
            "A": {"category": "matrix", "domain": "complex"},
        }
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(c A)^\dagger").root,
                parse_formula(r"c A^\dagger").root,
                symbol_assumptions=real_c,
            )
        )
        # Fail-closed when scalar is complex or undeclared
        assert (
            check_quantum_equivalence(
                parse_formula(r"(c A)^\dagger").root,
                parse_formula(r"c A^\dagger").root,
                symbol_assumptions=complex_c,
            )
            is None
        )
        assert (
            check_quantum_equivalence(
                parse_formula(r"(c A)^\dagger").root,
                parse_formula(r"c A^\dagger").root,
            )
            is None
        )
        # Complex scalar conjugates cleanly: (c A)^\dagger = c^* A^\dagger
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(c A)^\dagger").root,
                parse_formula(r"c^* A^\dagger").root,
                symbol_assumptions=complex_c,
            )
        )

    @pytest.mark.parametrize("prop", ["hermitian", "psd", "density_matrix"])
    def test_hermitian_psd_density_adjoint_self_equivalence(self, prop: str) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"H^\dagger").root,
                parse_formula("H").root,
                matrix_properties={"H": frozenset({prop})},
            )
        )

    def test_hermitian_and_symmetric_fail_closed_distinction(self) -> None:
        complex_assump = {"M": {"category": "matrix", "domain": "complex"}}
        real_assump = {"M": {"category": "matrix", "domain": "real"}}

        # Complex symmetric: M^T = M holds, M^\dagger = M fails
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula("M^T").root,
                parse_formula("M").root,
                symbol_assumptions=complex_assump,
                matrix_properties={"M": frozenset({"symmetric"})},
            )
        )
        assert (
            check_quantum_equivalence(
                parse_formula(r"M^\dagger").root,
                parse_formula("M").root,
                symbol_assumptions=complex_assump,
                matrix_properties={"M": frozenset({"symmetric"})},
            )
            is None
        )

        # Complex hermitian: M^T = M fails; Real hermitian: M^T = M holds
        assert (
            check_quantum_equivalence(
                parse_formula("M^T").root,
                parse_formula("M").root,
                symbol_assumptions=complex_assump,
                matrix_properties={"M": frozenset({"hermitian"})},
            )
            is None
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula("M^T").root,
                parse_formula("M").root,
                symbol_assumptions=real_assump,
                matrix_properties={"M": frozenset({"hermitian"})},
            )
        )
        # Omitted hermitian fails closed
        assert (
            check_quantum_equivalence(
                parse_formula(r"M^\dagger").root,
                parse_formula("M").root,
                symbol_assumptions=complex_assump,
            )
            is None
        )

    def test_unitary_and_orthogonal_identities_and_fail_closed_guards(self) -> None:
        for lhs, rhs in ((r"U^\dagger U", "I"), (r"U U^\dagger", "I"), (r"U^{-1}", r"U^\dagger")):
            _assert_valid_witness(
                check_quantum_equivalence(
                    parse_formula(lhs).root,
                    parse_formula(rhs).root,
                    matrix_properties={"U": frozenset({"unitary"})},
                )
            )
            assert (
                check_quantum_equivalence(
                    parse_formula(lhs).root,
                    parse_formula(rhs).root,
                )
                is None
            )

        for lhs, rhs in (("Q^T Q", "I"), ("Q Q^T", "I"), ("Q^{-1}", "Q^T")):
            _assert_valid_witness(
                check_quantum_equivalence(
                    parse_formula(lhs).root,
                    parse_formula(rhs).root,
                    matrix_properties={"Q": frozenset({"orthogonal"})},
                )
            )
            assert (
                check_quantum_equivalence(
                    parse_formula(lhs).root,
                    parse_formula(rhs).root,
                )
                is None
            )

        # Complex orthogonal does NOT imply unitary; real orthogonal DOES imply unitary
        assert (
            check_quantum_equivalence(
                parse_formula(r"Q^\dagger Q").root,
                parse_formula("I").root,
                symbol_assumptions={"Q": {"category": "matrix", "domain": "complex"}},
                matrix_properties={"Q": frozenset({"orthogonal"})},
            )
            is None
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"Q^\dagger Q").root,
                parse_formula("I").root,
                symbol_assumptions={"Q": {"category": "matrix", "domain": "real"}},
                matrix_properties={"Q": frozenset({"orthogonal"})},
            )
        )


# ── 3. Trace Rules & Quantum Mixture (eq:mixture) ───────────────────


class TestTraceRulesAndEquations:
    def test_trace_linearity_scalar_factoring_and_variants(self) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A + B)").root,
                parse_formula(r"\mathrm{Tr}(A) + \operatorname{tr}(B)").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}[A + B]").root,
                parse_formula(r"Tr(A) + Tr(B)").root,
            )
        )
        assumptions = {
            "c": {"category": "scalar", "domain": "real"},
            "A": {"category": "matrix", "domain": "complex"},
        }
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(c A)").root,
                parse_formula(r"c \operatorname{Tr}(A)").root,
                symbol_assumptions=assumptions,
            )
        )
        # Fail-closed: cannot factor an undeclared or matrix symbol out of Tr(A B)
        assert (
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A B)").root,
                parse_formula(r"A \operatorname{Tr}(B)").root,
            )
            is None
        )

    def test_trace_cyclic_invariance_and_non_cyclic_rejection(self) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A B C)").root,
                parse_formula(r"\operatorname{Tr}(C A B)").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A B C)").root,
                parse_formula(r"\operatorname{Tr}(B C A)").root,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A B C D)").root,
                parse_formula(r"\operatorname{Tr}(C D A B)").root,
            )
        )
        # Non-cyclic permutation MUST stay rejected
        assert (
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A B C)").root,
                parse_formula(r"\operatorname{Tr}(B A C)").root,
            )
            is None
        )

    def test_unitary_trace_invariance_and_eq_mixture(self) -> None:
        assumptions = {
            "U": {"category": "matrix", "domain": "complex", "constraints": ["unitary"]},
            "rho": {"category": "matrix", "domain": "complex", "constraints": ["density_matrix"]},
        }
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)").root,
                parse_formula(r"\mathrm{Tr}(\rho)").root,
                symbol_assumptions=assumptions,
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)").root,
                parse_formula("1").root,
                symbol_assumptions=assumptions,
            )
        )
        # Nested unitary layers and purity invariance Tr((U rho U^\dagger)^2) = Tr(rho^2)
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(U_1 U_2 \rho U_2^\dagger U_1^\dagger)").root,
                parse_formula(r"\mathrm{Tr}(\rho)").root,
                matrix_properties={
                    "U_1": frozenset({"unitary"}),
                    "U_2": frozenset({"unitary"}),
                },
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}((U \rho U^\dagger)^2)").root,
                parse_formula(r"\mathrm{Tr}(\rho^2)").root,
                matrix_properties={"U": frozenset({"unitary"})},
            )
        )
        # Convex mixture eq:mixture: Tr(U (p rho_1 + (1-p) rho_2) U^\dagger) = 1
        mix_assumptions = {
            "U": {"category": "matrix", "domain": "complex"},
            "p": {"category": "scalar", "domain": "real"},
            "rho_1": {"category": "matrix", "domain": "complex"},
            "rho_2": {"category": "matrix", "domain": "complex"},
        }
        mix_props = {
            "U": frozenset({"unitary"}),
            "rho_1": extract_matrix_properties(["density_matrix"]),
            "rho_2": extract_matrix_properties(["density_matrix"]),
        }
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(U (p \rho_1 + (1 - p) \rho_2) U^\dagger) = 1").root,
                parse_formula(r"\mathrm{Tr}(p \rho_1 + (1 - p) \rho_2) = 1").root,
                symbol_assumptions=mix_assumptions,
                matrix_properties=mix_props,
            )
        )
        # Fail-closed when unitary is omitted on U
        assert (
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)").root,
                parse_formula(r"\mathrm{Tr}(\rho)").root,
                matrix_properties={"rho": extract_matrix_properties(["density_matrix"])},
            )
            is None
        )

    def test_adjoint_invariance_of_trace_on_hermitian_and_real_expressions(self) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(\operatorname{Tr}(H))^\dagger").root,
                parse_formula(r"\operatorname{Tr}(H)").root,
                matrix_properties={"H": frozenset({"hermitian"})},
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(\operatorname{Tr}(A B))^\dagger").root,
                parse_formula(r"\operatorname{Tr}(A B)").root,
                matrix_properties={
                    "A": frozenset({"hermitian"}),
                    "B": frozenset({"hermitian"}),
                },
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"(\operatorname{Tr}(A))^\dagger").root,
                parse_formula(r"\operatorname{Tr}(A)").root,
                symbol_assumptions={"A": {"category": "matrix", "domain": "real"}},
            )
        )
        # Real matrices: Tr(A^\dagger B) = Tr(B^\dagger A) via transpose invariance
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A^\dagger B)").root,
                parse_formula(r"\operatorname{Tr}(B^\dagger A)").root,
                symbol_assumptions={
                    "A": {"category": "matrix", "domain": "real"},
                    "B": {"category": "matrix", "domain": "real"},
                },
            )
        )
        # Complex non-Hermitian matrices: Tr(A^\dagger B) != Tr(B^\dagger A)
        assert (
            check_quantum_equivalence(
                parse_formula(r"\operatorname{Tr}(A^\dagger B)").root,
                parse_formula(r"\operatorname{Tr}(B^\dagger A)").root,
                symbol_assumptions={
                    "A": {"category": "matrix", "domain": "complex"},
                    "B": {"category": "matrix", "domain": "complex"},
                },
            )
            is None
        )
        # Fail-closed for general complex non-Hermitian matrix A
        assert (
            check_quantum_equivalence(
                parse_formula(r"(\operatorname{Tr}(A))^\dagger").root,
                parse_formula(r"\operatorname{Tr}(A)").root,
                symbol_assumptions={"A": {"category": "matrix", "domain": "complex"}},
            )
            is None
        )

    def test_equation_equivalence_and_unitary_conjugation(self) -> None:
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula(r"U \rho U^\dagger = \sigma").root,
                parse_formula(r"\rho = U^\dagger \sigma U").root,
                symbol_assumptions={
                    "U": {"category": "matrix", "domain": "complex"},
                    "rho": {"category": "matrix", "domain": "complex"},
                    "sigma": {"category": "matrix", "domain": "complex"},
                },
                matrix_properties={"U": frozenset({"unitary"})},
            )
        )
        _assert_valid_witness(
            check_quantum_equivalence(
                parse_formula("A B = C").root,
                parse_formula(r"B^\dagger A^\dagger = C^\dagger").root,
            )
        )
        # Expression vs equation mismatch fails closed
        assert (
            check_quantum_equivalence(
                parse_formula(r"\mathrm{Tr}(\rho) = 1").root,
                parse_formula("1").root,
                matrix_properties={"rho": extract_matrix_properties(["density_matrix"])},
            )
            is None
        )


# ── 4. Quantum Shape Rules (Adjoint & Square Trace) ──────────────────


class TestQuantumShapeRules:
    def test_adjoint_swaps_dimensions_and_square_trace_returns_scalar(self) -> None:
        contracts = [
            SymbolContract(name="A", category="matrix", shape=("m", "n"), domain="complex"),
            SymbolContract(name="B", category="matrix", shape=("m", "n"), domain="complex"),
            SymbolContract(name="U", category="matrix", shape=("m", "n"), domain="complex"),
            SymbolContract(name="rho", category="matrix", shape=("n", "n"), domain="complex"),
        ]
        adj_shape, adj_err = infer_expression_shape(contracts, parse_formula(r"A^\dagger"))
        assert adj_err == []
        assert adj_shape == ("n", "m")

        tr_shape, tr_err = infer_expression_shape(
            contracts, parse_formula(r"\operatorname{Tr}(A^\dagger B)")
        )
        assert tr_err == []
        assert tr_shape == ()

        mix_shape, mix_err = infer_expression_shape(
            contracts, parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)")
        )
        assert mix_err == []
        assert mix_shape == ()

    def test_non_square_non_matrix_and_incompatible_trace_fail_with_shape_error(self) -> None:
        contracts = [
            SymbolContract(name="A", category="matrix", shape=(2, 3), domain="complex"),
            SymbolContract(name="B", category="matrix", shape=(3, 4), domain="complex"),
            SymbolContract(name="C", category="matrix", shape=(4, 2), domain="complex"),
            SymbolContract(name="v", category="vector", shape=(3,), domain="complex"),
        ]
        s1, e1 = infer_expression_shape(contracts, parse_formula(r"\operatorname{Tr}(A)"))
        assert s1 is None
        assert len(e1) == 1
        assert "square" in e1[0].message.lower()

        s2, e2 = infer_expression_shape(contracts, parse_formula(r"\operatorname{Tr}(A B)"))
        assert s2 is None
        assert len(e2) == 1
        assert "non-square" in e2[0].message.lower()

        s3, e3 = infer_expression_shape(contracts, parse_formula(r"\operatorname{Tr}(A C)"))
        assert s3 is None
        assert len(e3) >= 1

        s4, e4 = infer_expression_shape(contracts, parse_formula(r"\operatorname{Tr}(v)"))
        assert s4 is None
        assert len(e4) == 1
        assert "2d square matrix" in e4[0].message.lower()

        s5, e5 = infer_expression_shape(
            [SymbolContract(name="M", category="matrix", shape=(2, 2), domain="complex")],
            parse_formula(r"\operatorname{Tr}(M) + M"),
        )
        assert s5 is None
        assert len(e5) == 1
        assert "broadcast" in e5[0].message.lower()


# ── 5. Quantum 2x2 Exact Counterexamples ─────────────────────────────


class TestQuantumCounterexamples:
    def test_refutes_trace_of_product_equals_product_of_traces(self) -> None:
        assumptions = {
            "A": {"category": "matrix", "domain": "complex"},
            "B": {"category": "matrix", "domain": "complex"},
        }
        ce = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"\operatorname{Tr}(A B)"),
                parse_formula(r"\operatorname{Tr}(A)\operatorname{Tr}(B)"),
                assumptions,
                None,
            )
        )
        assert set(ce["assignments"]) == {"A", "B"}

        # Single-equation invocation and PSD-without-density_matrix Tr(rho)=1 refutation
        _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"\operatorname{Tr}(A B) = \operatorname{Tr}(A)\operatorname{Tr}(B)"),
                None,
                assumptions,
                None,
            )
        )
        _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"\operatorname{Tr}(\rho)"),
                parse_formula("1"),
                {"rho": {"category": "matrix", "domain": "complex"}},
                {"rho": extract_matrix_properties(["hermitian", "psd"])},
            )
        )

    def test_refutes_undeclared_hermitian_and_undeclared_unitary(self) -> None:
        # H^\dagger != H when hermitian omitted (both unconstrained and complex symmetric)
        ce_h = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"H^\dagger"),
                parse_formula("H"),
                {"H": {"category": "matrix", "domain": "complex"}},
                None,
            )
        )
        assert "H" in ce_h["assignments"]

        ce_sym = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"H^\dagger"),
                parse_formula("H"),
                {"H": {"category": "matrix", "domain": "complex"}},
                {"H": frozenset({"symmetric"})},
            )
        )
        assert "H" in ce_sym["assignments"]

        # U \rho U^\dagger != \rho when U is not unitary (and Tr(U \rho U^\dagger) != Tr(\rho))
        ce_u = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"U \rho U^\dagger"),
                parse_formula(r"\rho"),
                {
                    "U": {"category": "matrix", "domain": "complex"},
                    "rho": {"category": "matrix", "domain": "complex"},
                },
                {"rho": extract_matrix_properties(["density_matrix"])},
            )
        )
        assert set(ce_u["assignments"]) == {"U", "rho"}

        ce_tr_u = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)"),
                parse_formula(r"\mathrm{Tr}(\rho)"),
                {
                    "U": {"category": "matrix", "domain": "complex"},
                    "rho": {"category": "matrix", "domain": "complex"},
                },
                {"rho": extract_matrix_properties(["density_matrix"])},
            )
        )
        assert set(ce_tr_u["assignments"]) == {"U", "rho"}

    def test_refutes_complex_orthogonal_as_unitary_and_complex_scalar_adjoint(self) -> None:
        ce_q = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"Q^\dagger Q"),
                parse_formula("I"),
                {"Q": {"category": "matrix", "domain": "complex"}},
                {"Q": frozenset({"orthogonal"})},
            )
        )
        assert "Q" in ce_q["assignments"]

        ce_sc = _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"(c A)^\dagger"),
                parse_formula(r"c A^\dagger"),
                {
                    "c": {"category": "scalar", "domain": "complex"},
                    "A": {"category": "matrix", "domain": "complex"},
                },
                None,
            )
        )
        assert set(ce_sc["assignments"]) == {"A", "c"}

    def test_refutes_non_cyclic_trace_and_never_fabricates_for_valid_identities(self) -> None:
        assumptions = {
            "A": {"category": "matrix", "domain": "real"},
            "B": {"category": "matrix", "domain": "real"},
            "C": {"category": "matrix", "domain": "real"},
        }
        _assert_valid_counterexample(
            find_quantum_counterexample(
                parse_formula(r"\operatorname{Tr}(A B C)"),
                parse_formula(r"\operatorname{Tr}(B A C)"),
                assumptions,
                None,
            )
        )

        # True identities MUST return None
        assert (
            find_quantum_counterexample(
                parse_formula(r"\mathrm{Tr}(U \rho U^\dagger)"),
                parse_formula(r"\mathrm{Tr}(\rho)"),
                {
                    "U": {"category": "matrix", "domain": "complex"},
                    "rho": {"category": "matrix", "domain": "complex"},
                },
                {
                    "U": frozenset({"unitary"}),
                    "rho": extract_matrix_properties(["density_matrix"]),
                },
            )
            is None
        )
        assert (
            find_quantum_counterexample(
                parse_formula(r"H^\dagger"),
                parse_formula("H"),
                {"H": {"category": "matrix", "domain": "complex"}},
                {"H": frozenset({"hermitian"})},
            )
            is None
        )
        # 1x1 matrix guard
        assert (
            find_quantum_counterexample(
                parse_formula("A B"),
                parse_formula("B A"),
                {
                    "A": {"category": "matrix", "domain": "real", "shape": (1, 1)},
                    "B": {"category": "matrix", "domain": "real", "shape": (1, 1)},
                },
                None,
            )
            is None
        )
