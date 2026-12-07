"""Regression tests for Lean 4 implicit-mul translation (BUG-02) and 5-bin audit (BUG-03)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.formula_ast import parse_formula
from app.lean_formalizer import (
    LeanFormalizationError,
    ast_to_lean4,
    audit_lean4_declaration,
    generate_lean4_export,
)
from app.symbol_contracts import ContractReview, ReviewedContractValue


def _accepted(
    name: str,
    *,
    category: str = "scalar",
    domain: str = "real",
    constraints: list[str] | None = None,
) -> ContractReview:
    return ContractReview(
        review_id=f"rev-{name}",
        symbol_name=name,
        reviewer_id="researcher",
        reviewer_role="reviewer",
        decision="accepted",
        scope="lean-test",
        reviewed_contract=ReviewedContractValue(
            name=name,
            category=category,  # type: ignore[arg-type]
            shape=() if category in {"scalar", "index"} else None,
            domain=domain,  # type: ignore[arg-type]
            constraints=constraints or [],
            scope="lean-test",
        ),
        reviewed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("latex_lhs", "latex_rhs", "sym_names", "expected_snippet"),
    [
        ("1 - (1 - d)^2", "d (2 - d)", ("d",), "d * (2 - d)"),
        (
            r"\frac{4 c^2}{L (1 + c)}",
            r"\frac{4}{L} \cdot (c - 1 + \frac{1}{1 + c})",
            ("c", "L"),
            "L * (1 + c)",
        ),
        ("a (b + c)", "a b + a c", ("a", "b", "c"), "a * (b + c)"),
    ],
)
def test_scalar_implicit_multiplication_translates_cleanly_in_lean4(
    latex_lhs: str,
    latex_rhs: str,
    sym_names: tuple[str, ...],
    expected_snippet: str,
) -> None:
    reviews = [
        _accepted(name, category="scalar", domain="positive", constraints=[f"{name} > 0"])
        for name in sym_names
    ]
    export = generate_lean4_export(
        source_formula=latex_lhs,
        target_formula=latex_rhs,
        contract_reviews=reviews,
        scope="lean-test",
    )
    assert export.status == "audited_draft", export.error_message
    assert export.audit is not None
    assert export.audit.declaration_fidelity == "PASS"
    assert expected_snippet in export.lean_code


def test_function_category_call_still_fails_closed_in_lean4() -> None:
    reviews = {
        "f": _accepted("f", category="function", domain="real"),
        "x": _accepted("x", category="scalar", domain="real"),
    }
    parsed = parse_formula("f(x)")
    with pytest.raises(LeanFormalizationError, match="Function call 'f'"):
        ast_to_lean4(parsed.root, accepted_contracts=reviews)


def test_five_bin_audit_matches_standing_and_rulings_with_operator_canonicalization() -> None:
    reviews = [
        _accepted("a", category="scalar", domain="positive", constraints=["a > 0"]),
        _accepted("b", category="scalar", domain="real"),
    ]
    lean_code = """
theorem sample_five_bin
    (a : ℝ)
    (h_a_pos : 0 < a)
    (b : ℝ)
    (h_stand : 0<a+b+1)
    (h_rule : a != 0)
    : (a + b) ^ 2 = a ^ 2 + 2 * a * b + b ^ 2 := by
  ring
"""
    report = audit_lean4_declaration(
        lean_code=lean_code,
        source_formula="(a + b)^2",
        target_formula="a^2 + 2 a b + b^2",
        contract_reviews=reviews,
        standing_assumptions={"0 < a + b + 1": "Section 2: standing bound"},
        author_rulings={"h_rule : a ≠ 0": "Author note: nonzero parameter"},
        scope="lean-test",
    )
    assert report.declaration_fidelity == "PASS", report.failure_reasons
    assert report.bin_counts == {
        "SOURCE": 1,
        "STANDING": 1,
        "TYPING": 2,
        "RULED": 1,
        "EXCESS": 0,
    }
