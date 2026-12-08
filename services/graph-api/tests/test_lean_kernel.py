"""Unit and fail-closed adversarial tests for FEAT-04 Lean 4 kernel verification worker."""

from __future__ import annotations

import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.lean_formalizer import audit_lean4_declaration, generate_lean4_export
from app.lean_kernel import (
    LeanKernelVerificationResult,
    _parse_lean_axioms,
    _prepare_candidate_proof,
    _run_docker_lean,
    lean_docker_command,
    verify_lean4_proof,
)
from app.security import LeanLimits, lean_execution_limits
from app.symbol_contracts import ContractReview, ReviewedContractValue

_PINNED_LEAN_IMAGE = "sha256:" + "b" * 64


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
        scope="lean-kernel-test",
        reviewed_contract=ReviewedContractValue(
            name=name,
            category=category,  # type: ignore[arg-type]
            shape=() if category in {"scalar", "index"} else None,
            domain=domain,  # type: ignore[arg-type]
            constraints=constraints or [],
            scope="lean-kernel-test",
        ),
        reviewed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _clear_lean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "FGL_LEAN_SANDBOX_IMAGE",
        "FGL_LEAN_BIN",
        "FGL_LEAN_PROJECT_DIR",
        "FGL_ALLOW_LOCAL_LEAN",
        "FGL_LEAN_RAM_LIMIT_MB",
        "FGL_LEAN_TIMEOUT_MS",
        "FGL_LEAN_CPU_CORES",
    ):
        monkeypatch.delenv(var, raising=False)


def _extract_print_axiom_target(code: str) -> str:
    match = re.search(r"#print axioms ([A-Za-z0-9_'.α-ωΑ-Ω]+)\s*$", code)
    assert match is not None
    return match.group(1)


# ── 1. Fail-closed unconfigured & opt-in gates ────────────────────────────


def test_unconfigured_kernel_fails_closed_with_actionable_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_lean_env(monkeypatch)
    reviews = [_accepted("a"), _accepted("b")]

    result = verify_lean4_proof(
        source_latex="(a + b)^2",
        target_latex="a^2 + 2 a b + b^2",
        contract_reviews=reviews,
        scope="lean-kernel-test",
    )

    assert result.status == "error"
    assert result.execution_mode == "not_configured"
    assert result.kernel_status == "not_configured"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.tactic_used is None
    assert result.error_code == "LEAN_KERNEL_NOT_CONFIGURED"
    assert result.audit is not None
    assert result.audit.declaration_fidelity == "PASS"
    assert result.hint is not None
    assert "FGL_LEAN_SANDBOX_IMAGE" in result.hint
    assert "FGL_ALLOW_LOCAL_LEAN" in result.hint


def test_local_lean_bin_without_opt_in_remains_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_lean_env(monkeypatch)
    monkeypatch.setenv("FGL_LEAN_BIN", "/opt/lean/bin/lean")
    reviews = [_accepted("x")]

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
    )

    assert result.kernel_status == "not_configured"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.error_code == "LEAN_KERNEL_NOT_CONFIGURED"
    assert result.hint is not None and "FGL_ALLOW_LOCAL_LEAN" in result.hint


def test_unpinned_lean_sandbox_image_is_rejected_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_lean_env(monkeypatch)
    monkeypatch.setenv("FGL_LEAN_SANDBOX_IMAGE", "leanprover/lean4:latest")
    reviews = [_accepted("x")]

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
    )

    assert result.kernel_status == "not_configured"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.error_code == "LEAN_KERNEL_NOT_CONFIGURED"
    assert result.hint is not None and "sha256" in result.hint


# ── 2. Pre-audit blocking before kernel invocation ────────────────────────


def test_pre_audit_blocks_forged_excess_binder_before_invoking_kernel() -> None:
    reviews = [_accepted("x", domain="positive", constraints=["x > 0"])]
    forged_lean = (
        "import Mathlib.Data.Real.Basic\n"
        "import Mathlib.Data.Real.Sqrt\n"
        "theorem fgl_lemma (x : ℝ) (h_x_pos : 0 < x) (h_cheat : x = 1) :\n"
        "    Real.sqrt (x ^ 2) = x := by\n"
        "  sorry\n"
    )
    calls = 0

    def fail_if_called(_code: str, _timeout_ms: int) -> tuple[int, str, str]:
        nonlocal calls
        calls += 1
        return 0, "'fgl_lemma' does not depend on any axioms", ""

    result = verify_lean4_proof(
        lean_code=forged_lean,
        source_latex=r"\sqrt{x^2}",
        target_latex="x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=fail_if_called,
    )

    assert calls == 0
    assert result.status == "error"
    assert result.kernel_status == "rejected"
    assert result.proof_status == "AUDIT_FAILED"
    assert result.kernel_checked is False
    assert result.audit is not None
    assert result.audit.declaration_fidelity == "FAIL"
    assert result.audit.bin_counts["EXCESS"] == 1


@pytest.mark.parametrize(
    "bad_lean",
    [
        "theorem fgl_lemma (x : ℤ) : x + x = 2 * x := by\n  sorry\n",
        "theorem fgl_lemma (x : ℝ) : True := by\n  trivial\n",
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n  admit\n",
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n  native_decide\n",
        (
            "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n  ring\n"
            "theorem fgl_cheat : False := by\n  sorry\n"
        ),
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n  ring\n#eval 1\n",
    ],
)
def test_pre_audit_and_declaration_guards_block_bad_lean_before_kernel(bad_lean: str) -> None:
    reviews = [_accepted("x")]
    calls = 0

    def fail_if_called(_code: str, _timeout_ms: int) -> tuple[int, str, str]:
        nonlocal calls
        calls += 1
        return 0, "'fgl_lemma' does not depend on any axioms", ""

    result = verify_lean4_proof(
        lean_code=bad_lean,
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=fail_if_called,
    )

    assert calls == 0
    assert result.kernel_status == "rejected"
    assert result.proof_status == "AUDIT_FAILED"
    assert result.kernel_checked is False


def test_forbidden_candidate_tactic_blocked_before_kernel_invocation() -> None:
    reviews = [_accepted("x")]
    calls = 0

    def fail_if_called(_code: str, _timeout_ms: int) -> tuple[int, str, str]:
        nonlocal calls
        calls += 1
        return 0, "'fgl_lemma' does not depend on any axioms", ""

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        candidate_tactics=("ring", "admit"),
        runner=fail_if_called,
    )

    assert calls == 0
    assert result.kernel_status == "rejected"
    assert result.proof_status == "AUDIT_FAILED"
    assert result.error_code == "LEAN_FORBIDDEN_TACTIC"


# ── 3. Deterministic #print axioms parser & candidate preparation ─────────


@pytest.mark.parametrize(
    ("stdout", "thm", "expected"),
    [
        (
            "<stdin>:12:0: info: 'fgl_lemma' depends on axioms: "
            "[propext, Classical.choice, Quot.sound]\n",
            "fgl_lemma",
            (["propext", "Classical.choice", "Quot.sound"], True),
        ),
        (
            "'fgl_lemma' does not depend on any axioms\n",
            "fgl_lemma",
            ([], True),
        ),
        (
            "'fgl_equiv_1234' depends on axioms: [propext,\n  Classical.choice,\n  Quot.sound]",
            "fgl_equiv_1234",
            (["propext", "Classical.choice", "Quot.sound"], True),
        ),
        (
            "'fgl_lemma' depends on axioms: [propext, sorryAx]",
            "fgl_lemma",
            (["propext", "sorryAx"], True),
        ),
        ("", "fgl_lemma", ([], False)),
        ("'other_thm' does not depend on any axioms", "fgl_lemma", ([], False)),
        ("foo'fgl_lemma' does not depend on any axioms", "fgl_lemma", ([], False)),
        ("'fgl_lemma' depends on axioms: []", "fgl_lemma", ([], False)),
        ("'fgl_lemma' depends on axioms: [propext, ]", "fgl_lemma", ([], False)),
        (
            "'fgl_lemma' does not depend on any axioms\n"
            "'fgl_lemma' depends on axioms: [propext, sorryAx]",
            "fgl_lemma",
            ([], False),
        ),
    ],
)
def test_parse_lean_axioms_strict_and_fail_closed(
    stdout: str,
    thm: str,
    expected: tuple[list[str], bool],
) -> None:
    assert _parse_lean_axioms(stdout, thm) == expected


def test_prepare_candidate_proof_replaces_single_sorry_and_blocks_escapes() -> None:
    draft = (
        "import Mathlib.Data.Real.Basic\n"
        "/-- Comment mentioning sorry and DRAFT_SORRY stays untouched. -/\n"
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n"
        "  sorry\n"
    )
    prepared = _prepare_candidate_proof(draft, "fgl_lemma", "field_simp; ring")
    assert "field_simp; ring" in prepared
    assert "Comment mentioning sorry and DRAFT_SORRY" in prepared
    assert prepared.rstrip().endswith("#print axioms fgl_lemma")

    for bad_tac in ("sorry", "admit", "aesop", "ring\n#eval 1", "ring; admit"):
        with pytest.raises(ValueError):
            _prepare_candidate_proof(draft, "fgl_lemma", bad_tac)

    multi_sorry = (
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n"
        "  calc x + x = 2 * x := by sorry\n"
        "    _ = 2 * x := by sorry\n"
    )
    with pytest.raises(ValueError, match="single-sorry"):
        _prepare_candidate_proof(multi_sorry, "fgl_lemma", "ring")

    sorry_free = "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n  ring\n"
    prepared_user = _prepare_candidate_proof(sorry_free, "fgl_lemma", "")
    assert prepared_user.rstrip().endswith("#print axioms fgl_lemma")


# ── 4. Axiom rejection, tactic progression, timeout, and diagnostics ──────


@pytest.mark.parametrize(
    ("axioms_line", "expected_error_code", "expected_unauth"),
    [
        ("'{thm}' depends on axioms: [propext, sorryAx]", "LEAN_SORRY_AXIOM_DETECTED", ["sorryAx"]),
        (
            "'{thm}' depends on axioms: [propext, my_custom_axiom]",
            "LEAN_UNAUTHORIZED_AXIOMS",
            ["my_custom_axiom"],
        ),
        (
            "'{thm}' depends on axioms: [propext, Lean.ofReduceBool]",
            "LEAN_UNAUTHORIZED_AXIOMS",
            ["Lean.ofReduceBool"],
        ),
    ],
)
def test_sorry_ax_and_custom_axioms_rejected_fail_closed(
    axioms_line: str,
    expected_error_code: str,
    expected_unauth: list[str],
) -> None:
    reviews = [_accepted("x")]

    def spoofed_runner(code: str, _timeout_ms: int) -> tuple[int, str, str]:
        thm = _extract_print_axiom_target(code)
        return 0, f"<stdin>:10:0: info: {axioms_line.format(thm=thm)}\n", ""

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=spoofed_runner,
    )

    assert result.status == "error"
    assert result.kernel_status == "rejected"
    assert result.proof_status == "AUDIT_FAILED"
    assert result.kernel_checked is False
    assert result.error_code == expected_error_code
    assert result.audit is not None
    assert result.audit.unauthorized_axioms == expected_unauth


def test_missing_print_axioms_output_never_proves() -> None:
    reviews = [_accepted("x")]

    def silent_runner(_code: str, _timeout_ms: int) -> tuple[int, str, str]:
        return 0, "", ""

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=silent_runner,
    )

    assert result.status == "error"
    assert result.kernel_status == "failed"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.error_code == "LEAN_AXIOMS_UNVERIFIED"


def test_auto_tactic_progression_ring_fail_to_field_simp_ring_proved() -> None:
    reviews = [
        _accepted("c", domain="positive", constraints=["c > 0"]),
        _accepted("L", domain="positive", constraints=["L > 0"]),
    ]
    tried: list[str] = []

    def progressing_runner(code: str, _timeout_ms: int) -> tuple[int, str, str]:
        thm = _extract_print_axiom_target(code)
        if "\n  ring\n" in code:
            tried.append("ring")
            return 1, "<stdin>:14:2: error: tactic 'ring' failed, goals remain\n", ""
        if "\n  field_simp; ring\n" in code:
            tried.append("field_simp; ring")
            return (
                0,
                f"<stdin>:16:0: info: '{thm}' depends on axioms: "
                "[propext, Classical.choice, Quot.sound]\n",
                "",
            )
        tried.append("other")
        return 1, "unexpected tactic attempt", ""

    result = verify_lean4_proof(
        source_latex=r"\frac{4 c^2}{L (1 + c)}",
        target_latex=r"\frac{4}{L} \cdot (c - 1 + \frac{1}{1 + c})",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=progressing_runner,
    )

    assert tried == ["ring", "field_simp; ring"]
    assert result.status == "ok"
    assert result.kernel_status == "proved"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True
    assert result.tactic_used == "field_simp; ring"
    assert result.axioms == ["propext", "Classical.choice", "Quot.sound"]
    assert "field_simp; ring" in result.lean_code
    assert "#print axioms" not in result.lean_code
    assert result.audit is not None
    assert result.audit.proof_status == "PROVED"
    assert result.audit.kernel_checked is True
    assert result.audit.sorry_count == 0


def test_sorry_free_user_proof_verifies_without_tactic_substitution() -> None:
    reviews = [_accepted("a"), _accepted("b")]
    user_lean = (
        "import Mathlib.Data.Real.Basic\n"
        "theorem fgl_lemma (a : ℝ) (b : ℝ) : a + b = b + a := by\n"
        "  linarith\n"
    )
    seen_codes: list[str] = []

    def user_runner(code: str, _timeout_ms: int) -> tuple[int, str, str]:
        seen_codes.append(code)
        thm = _extract_print_axiom_target(code)
        return 0, f"'{thm}' does not depend on any axioms\n", ""

    result = verify_lean4_proof(
        lean_code=user_lean,
        source_latex="a + b",
        target_latex="b + a",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=user_runner,
    )

    assert len(seen_codes) == 1
    assert result.status == "ok"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True
    assert result.tactic_used is None
    assert result.axioms == []


def test_all_tactics_failed_returns_bounded_diagnostics_and_frozen_unproved() -> None:
    reviews = [_accepted("x")]
    huge_line = "error: tactic failed " + ("z" * 1000)

    def failing_runner(_code: str, _timeout_ms: int) -> tuple[int, str, str]:
        return 1, "\n".join(f"{huge_line} line-{idx}" for idx in range(30)), ""

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        runner=failing_runner,
    )

    assert result.status == "error"
    assert result.kernel_status == "failed"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.tactic_used is None
    assert 1 <= len(result.diagnostics) <= 20
    assert all(len(item) <= 500 for item in result.diagnostics)


def test_timeout_stops_tactic_loop_and_fails_closed() -> None:
    reviews = [_accepted("x")]
    calls = 0

    def timeout_runner(_code: str, timeout_ms: int) -> tuple[int, str, str]:
        nonlocal calls
        calls += 1
        raise subprocess.TimeoutExpired("lean", timeout_ms / 1000.0)

    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        timeout_ms=250,
        runner=timeout_runner,
    )

    assert calls == 1
    assert result.status == "error"
    assert result.kernel_status == "timeout"
    assert result.proof_status == "FROZEN_UNPROVED"
    assert result.kernel_checked is False
    assert result.error_code == "LEAN_KERNEL_TIMEOUT"


# ── 5. Docker command hardening & local Lean subprocess wiring ───────────


def test_docker_command_hardening_flags_and_end_to_end_invocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_lean_env(monkeypatch)
    command = lean_docker_command(_PINNED_LEAN_IMAGE, "fgl-lean-" + "a" * 32, 15_000)
    for flag in (
        "--pull=never",
        "-i",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65534:65534",
        "--log-driver=none",
        "--ipc=private",
        "--entrypoint=/usr/bin/timeout",
        "--signal=KILL",
        "15.000s",
    ):
        assert flag in command
    assert command[-2:] == ["lean", "--stdin"]
    assert not any(v in command for v in ("--privileged", "--volume", "--mount", "--env", "-v"))

    with pytest.raises(ValueError):
        lean_docker_command("lean:latest", "fgl-lean-" + "a" * 32, 15_000)

    monkeypatch.setenv("FGL_LEAN_SANDBOX_IMAGE", _PINNED_LEAN_IMAGE)
    seen_commands: list[list[str]] = []

    def fake_bounded_process(
        cmd: list[str], payload: bytes, _timeout: float
    ) -> tuple[int, bytes, bool]:
        seen_commands.append(cmd)
        thm = _extract_print_axiom_target(payload.decode("utf-8"))
        return 0, f"'{thm}' depends on axioms: [propext]\n".encode(), False

    monkeypatch.setattr("app.lean_kernel.bounded_process", fake_bounded_process)
    reviews = [_accepted("x")]
    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
    )

    assert len(seen_commands) == 1
    assert "--network=none" in seen_commands[0]
    assert "--read-only" in seen_commands[0]
    assert result.execution_mode == "docker_sandbox"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True


def test_local_lean_subprocess_with_opt_in_and_project_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_lean_env(monkeypatch)
    lean_bin = tmp_path / "lean"
    lean_bin.write_text("", encoding="utf-8")
    proj_dir = tmp_path / "mathlib-proj"
    proj_dir.mkdir()

    monkeypatch.setenv("FGL_LEAN_BIN", str(lean_bin))
    monkeypatch.setenv("FGL_LEAN_PROJECT_DIR", str(proj_dir))
    monkeypatch.setenv("FGL_ALLOW_LOCAL_LEAN", "true")

    seen_cmds: list[list[str]] = []

    def fake_bounded_process(
        cmd: list[str], payload: bytes, _timeout: float
    ) -> tuple[int, bytes, bool]:
        seen_cmds.append(cmd)
        thm = _extract_print_axiom_target(payload.decode("utf-8"))
        return 0, f"'{thm}' does not depend on any axioms\n".encode(), False

    monkeypatch.setattr("app.lean_kernel.bounded_process", fake_bounded_process)
    reviews = [_accepted("x")]
    result = verify_lean4_proof(
        source_latex="x + x",
        target_latex="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
    )

    assert len(seen_cmds) == 1
    assert seen_cmds[0] == [str(lean_bin), "--stdin"]
    assert result.execution_mode == "local_lean_subprocess"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True


def test_result_model_rejects_forged_proved_state() -> None:
    reviews = [_accepted("x")]
    export = generate_lean4_export(
        source_formula="x + x",
        target_formula="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
    )
    assert export.lean_code is not None
    unproved_audit = audit_lean4_declaration(
        lean_code=export.lean_code,
        source_formula="x + x",
        target_formula="2 * x",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        kernel_checked=False,
    )
    with pytest.raises(ValidationError):
        LeanKernelVerificationResult(
            status="ok",
            execution_mode="not_configured",
            kernel_status="proved",
            proof_status="PROVED",
            kernel_checked=True,
            tactic_used="ring",
            lean_code=export.lean_code,
            axioms=["sorryAx"],
            audit=unproved_audit,
        )
    with pytest.raises(ValidationError):
        LeanKernelVerificationResult(
            status="error",
            execution_mode="not_configured",
            kernel_status="not_configured",
            proof_status="FROZEN_UNPROVED",
            kernel_checked=False,
            lean_code=export.lean_code,
            extra_field="forbid",  # type: ignore[call-arg]
        )


def test_kernel_sorry_warning_and_standing_rulings_and_docker_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    reviews = [
        _accepted("a", domain="positive", constraints=["a > 0"]),
        _accepted("b"),
    ]
    lean_standing = (
        "theorem custom_five_bin\n"
        "    (a : ℝ) (h_a_pos : 0 < a) (b : ℝ)\n"
        "    (h_stand : 0 < a + b + 1) (h_rule : a ≠ 0)\n"
        "    : (a + b) ^ 2 = a ^ 2 + 2 * a * b + b ^ 2 := by\n"
        "  sorry\n"
    )
    warning_result = verify_lean4_proof(
        lean_code=lean_standing,
        source_latex="(a + b)^2",
        target_latex="a^2 + 2 a b + b^2",
        contract_reviews=reviews,
        standing_assumptions={"0 < a + b + 1": "Section 2"},
        author_rulings={"h_rule : a ≠ 0": "Author ruling"},
        scope="lean-kernel-test",
        runner=lambda code, _ms: (
            0,
            f"warning: declaration uses 'sorry'\n'{_extract_print_axiom_target(code)}' "
            "depends on axioms: [propext]\n",
            "",
        ),
    )
    assert warning_result.kernel_status == "rejected"
    assert warning_result.proof_status == "AUDIT_FAILED"
    assert warning_result.kernel_checked is False
    assert warning_result.error_code == "LEAN_SORRY_AXIOM_DETECTED"

    proved_standing = verify_lean4_proof(
        lean_code=lean_standing,
        source_latex="(a + b)^2",
        target_latex="a^2 + 2 a b + b^2",
        contract_reviews=reviews,
        standing_assumptions={"0 < a + b + 1": "Section 2"},
        author_rulings={"h_rule : a ≠ 0": "Author ruling"},
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
        runner=lambda code, _ms: (
            0,
            f"'{_extract_print_axiom_target(code)}' depends on axioms: [propext]\n",
            "",
        ),
    )
    assert proved_standing.proof_status == "PROVED"
    assert proved_standing.kernel_checked is True
    assert proved_standing.audit is not None
    assert proved_standing.audit.bin_counts["STANDING"] == 1
    assert proved_standing.audit.bin_counts["RULED"] == 1

    # Docker timeout (124) & output overflow fail closed.
    _clear_lean_env(monkeypatch)
    monkeypatch.setenv("FGL_LEAN_SANDBOX_IMAGE", _PINNED_LEAN_IMAGE)
    monkeypatch.setattr(
        "app.lean_kernel.bounded_process",
        lambda _cmd, _payload, _t: (124, b"", False),
    )
    docker_timeout = verify_lean4_proof(
        source_latex="a + b",
        target_latex="b + a",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
    )
    assert docker_timeout.kernel_status == "timeout"
    assert docker_timeout.kernel_checked is False
    assert docker_timeout.error_code == "LEAN_KERNEL_TIMEOUT"

    monkeypatch.setattr(
        "app.lean_kernel.bounded_process",
        lambda _cmd, _payload, _t: (0, b"x" * 100, True),
    )
    docker_overflow = verify_lean4_proof(
        source_latex="a + b",
        target_latex="b + a",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
    )
    assert docker_overflow.kernel_status == "failed"
    assert docker_overflow.kernel_checked is False
    assert docker_overflow.error_code == "LEAN_KERNEL_OUTPUT_LIMIT"

    # allow_local_lean=True param + missing project dir fails closed without invoking lean.
    import app.lean_kernel as lk

    _clear_lean_env(monkeypatch)
    monkeypatch.setattr(lk, "bounded_process", lk._ORIG_BOUNDED_PROCESS)
    lean_bin = tmp_path / "lean"
    lean_bin.write_text("", encoding="utf-8")
    monkeypatch.setenv("FGL_LEAN_BIN", str(lean_bin))
    monkeypatch.setenv("FGL_LEAN_PROJECT_DIR", str(tmp_path / "missing-dir"))
    missing_proj = verify_lean4_proof(
        source_latex="a + b",
        target_latex="b + a",
        contract_reviews=reviews,
        scope="lean-kernel-test",
        allow_local_lean=True,
        candidate_tactics=("ring",),
    )
    assert missing_proj.kernel_status == "failed"
    assert missing_proj.kernel_checked is False
    assert missing_proj.error_code == "LEAN_PROJECT_DIR_NOT_FOUND"


# ── 6. Lean execution limits & tactic import injection ───────────────────


def test_lean_execution_limits_defaults_and_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_lean_env(monkeypatch)
    defaults = lean_execution_limits()
    assert isinstance(defaults, LeanLimits)
    assert defaults == LeanLimits(
        ram_bytes=2048 * 1024 * 1024,
        timeout_ms=30_000,
        cpu_cores=2,
        pids_limit=64,
        nofile_limit=4096,
    )

    monkeypatch.setenv("FGL_LEAN_RAM_LIMIT_MB", "16384")
    monkeypatch.setenv("FGL_LEAN_TIMEOUT_MS", "120000")
    monkeypatch.setenv("FGL_LEAN_CPU_CORES", "16")
    assert lean_execution_limits() == LeanLimits(
        ram_bytes=4096 * 1024 * 1024,
        timeout_ms=60_000,
        cpu_cores=4,
        pids_limit=64,
        nofile_limit=4096,
    )

    monkeypatch.setenv("FGL_LEAN_RAM_LIMIT_MB", "64")
    monkeypatch.setenv("FGL_LEAN_TIMEOUT_MS", "200")
    monkeypatch.setenv("FGL_LEAN_CPU_CORES", "0")
    assert lean_execution_limits() == LeanLimits(
        ram_bytes=512 * 1024 * 1024,
        timeout_ms=1_000,
        cpu_cores=1,
        pids_limit=64,
        nofile_limit=4096,
    )

    monkeypatch.setenv("FGL_LEAN_RAM_LIMIT_MB", "bad")
    monkeypatch.setenv("FGL_LEAN_TIMEOUT_MS", "")
    monkeypatch.setenv("FGL_LEAN_CPU_CORES", "nan")
    assert lean_execution_limits() == defaults


def test_lean_docker_command_emits_lean_limits_and_dynamic_cpu_ulimit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_lean_env(monkeypatch)
    default_cmd = lean_docker_command(_PINNED_LEAN_IMAGE, "fgl-lean-" + "c" * 32, 15_000)
    for flag in (
        "--memory=2048m",
        "--memory-swap=2048m",
        "--cpus=2",
        "--pids-limit=64",
        "--ulimit=nofile=4096:4096",
        "--ulimit=core=0:0",
        "--ulimit=cpu=35:35",
        "15.000s",
    ):
        assert flag in default_cmd

    monkeypatch.setenv("FGL_LEAN_RAM_LIMIT_MB", "4096")
    monkeypatch.setenv("FGL_LEAN_TIMEOUT_MS", "60000")
    monkeypatch.setenv("FGL_LEAN_CPU_CORES", "4")
    high_cmd = lean_docker_command(_PINNED_LEAN_IMAGE, "fgl-lean-" + "d" * 32, 45_000)
    for flag in (
        "--memory=4096m",
        "--memory-swap=4096m",
        "--cpus=4",
        "--pids-limit=64",
        "--ulimit=nofile=4096:4096",
        "--ulimit=cpu=185:185",
        "45.000s",
    ):
        assert flag in high_cmd

    monkeypatch.setenv("FGL_LEAN_TIMEOUT_MS", "20000")
    monkeypatch.setenv("FGL_LEAN_CPU_CORES", "2")
    clamped_cmd = lean_docker_command(_PINNED_LEAN_IMAGE, "fgl-lean-" + "e" * 32, 90_000)
    assert "20.000s" in clamped_cmd
    assert "--ulimit=cpu=45:45" in clamped_cmd


def test_prepare_candidate_proof_injects_minimal_tactic_imports() -> None:
    draft = (
        "import Mathlib.Data.Real.Basic\n"
        "/-- Comment mentioning ring and linarith stays untouched. -/\n"
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n"
        "  sorry\n"
    )

    ring_prep = _prepare_candidate_proof(draft, "fgl_lemma", "ring")
    assert (
        "import Mathlib.Data.Real.Basic\nimport Mathlib.Tactic.Ring\n/-- Comment"
        in ring_prep
    )
    assert "Mathlib.Tactic.Linarith" not in ring_prep

    fs_ring_prep = _prepare_candidate_proof(draft, "fgl_lemma", "field_simp; ring")
    assert "import Mathlib.Tactic.FieldSimp\n" in fs_ring_prep
    assert "import Mathlib.Tactic.Positivity\n" in fs_ring_prep
    assert "import Mathlib.Tactic.Ring\n" in fs_ring_prep
    assert fs_ring_prep.index("import Mathlib.Tactic.Ring") < fs_ring_prep.index("/-- Comment")

    lin_prep = _prepare_candidate_proof(draft, "fgl_lemma", "linarith")
    assert "import Mathlib.Tactic.Linarith\n" in lin_prep

    norm_prep = _prepare_candidate_proof(draft, "fgl_lemma", "norm_num")
    assert "import Mathlib.Tactic.NormNum\n" in norm_prep

    rfl_prep = _prepare_candidate_proof(draft, "fgl_lemma", "rfl")
    assert "Mathlib.Tactic." not in rfl_prep

    already_imported = (
        "import Mathlib.Data.Real.Basic\n"
        "import Mathlib.Tactic.Ring\n"
        "theorem fgl_lemma (x : ℝ) : x + x = 2 * x := by\n"
        "  sorry\n"
    )
    deduped = _prepare_candidate_proof(already_imported, "fgl_lemma", "ring")
    assert deduped.count("import Mathlib.Tactic.Ring") == 1

    user_linarith = (
        "import Mathlib.Data.Real.Basic\n"
        "theorem fgl_lemma (a : ℝ) (b : ℝ) : a + b = b + a := by\n"
        "  linarith\n"
    )
    user_prep = _prepare_candidate_proof(user_linarith, "fgl_lemma", "")
    assert "import Mathlib.Tactic.Linarith\n" in user_prep

    seen_payloads: list[str] = []

    def capturing_runner(code: str, _timeout_ms: int) -> tuple[int, str, str]:
        seen_payloads.append(code)
        thm = _extract_print_axiom_target(code)
        return 0, f"'{thm}' depends on axioms: [propext, Classical.choice, Quot.sound]\n", ""

    res = verify_lean4_proof(
        lean_code=user_linarith,
        source_latex="a + b",
        target_latex="b + a",
        contract_reviews=[_accepted("a"), _accepted("b")],
        scope="lean-kernel-test",
        runner=capturing_runner,
    )
    assert res.proof_status == "PROVED"
    assert res.kernel_checked is True
    assert "import Mathlib.Tactic.Linarith" in seen_payloads[0]
    assert "import Mathlib.Tactic.Linarith" in res.lean_code


# ── 7. Real-container Lean 4 sandbox smoke tests ─────────────────────────


def _require_lean_sandbox_image(monkeypatch: pytest.MonkeyPatch) -> str:
    image = os.getenv("FGL_LEAN_SANDBOX_IMAGE", "").strip()
    if not image:
        pytest.skip("FGL_LEAN_SANDBOX_IMAGE is not set")
    monkeypatch.setenv("FGL_LEAN_SANDBOX_IMAGE", image)
    return image


@pytest.mark.sandbox
def test_real_container_proves_polynomial_identity_with_ring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_lean_sandbox_image(monkeypatch)
    result = verify_lean4_proof(
        source_latex="(a + b)^2",
        target_latex="a^2 + 2 a b + b^2",
        contract_reviews=[_accepted("a"), _accepted("b")],
        scope="lean-kernel-test",
        candidate_tactics=("ring",),
    )
    assert result.status == "ok", f"{result.error_code}: {result.diagnostics}"
    assert result.execution_mode == "docker_sandbox"
    assert result.kernel_status == "proved"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True
    assert result.tactic_used == "ring"
    assert "sorryAx" not in result.axioms


@pytest.mark.sandbox
def test_real_container_proves_rational_identity_with_field_simp_ring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_lean_sandbox_image(monkeypatch)
    result = verify_lean4_proof(
        source_latex=r"\frac{(a + b)^2 c}{c}",
        target_latex=r"a^2 + 2 a b + b^2",
        contract_reviews=[
            _accepted("a"),
            _accepted("b"),
            _accepted("c", domain="positive", constraints=["c > 0"]),
        ],
        scope="lean-kernel-test",
        candidate_tactics=("ring", "field_simp; ring"),
    )
    assert result.status == "ok", (
        f"{result.error_code}: {result.diagnostics} (tactic={result.tactic_used})"
    )
    assert result.execution_mode == "docker_sandbox"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True
    assert result.tactic_used == "field_simp; ring"
    assert "sorryAx" not in result.axioms


@pytest.mark.sandbox
def test_real_container_proves_bernoulli_via_caller_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_lean_sandbox_image(monkeypatch)
    bernoulli_lean = (
        "import Mathlib.Algebra.Order.Ring.Pow\n"
        "import Mathlib.Analysis.SpecialFunctions.Pow.Real\n"
        "import Mathlib.Data.Int.Basic\n"
        "import Mathlib.Data.Real.Basic\n"
        "import Mathlib.Tactic.Lift\n"
        "theorem fgl_bernoulli\n"
        "    (γ : ℝ) (h_γ_nonneg : 0 ≤ γ) (n : ℤ) (h_n_nonneg : 0 ≤ n)\n"
        "    : |(1 + γ) ^ (n) - (1 + n * γ)| = (1 + γ) ^ (n) - (1 + n * γ) := by\n"
        "  apply abs_of_nonneg\n"
        "  apply sub_nonneg.mpr\n"
        "  lift n to ℕ using h_n_nonneg\n"
        "  simp only [zpow_natCast, Int.cast_natCast]\n"
        "  exact one_add_mul_le_pow (by linarith) n\n"
    )
    result = verify_lean4_proof(
        lean_code=bernoulli_lean,
        source_latex=r"|(1 + \gamma)^n - (1 + n \cdot \gamma)|",
        target_latex=r"(1 + \gamma)^n - (1 + n \cdot \gamma)",
        contract_reviews=[
            _accepted("gamma", domain="non_negative", constraints=["gamma >= 0"]),
            _accepted("n", domain="integer"),
        ],
        standing_assumptions={"0 ≤ n": "Bernoulli integer exponent"},
        scope="lean-kernel-test",
    )
    assert result.status == "ok", f"{result.error_code}: {result.diagnostics}"
    assert result.execution_mode == "docker_sandbox"
    assert result.proof_status == "PROVED"
    assert result.kernel_checked is True
    assert "sorryAx" not in result.axioms


@pytest.mark.sandbox
def test_real_container_refutes_false_and_sorry_proofs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = _require_lean_sandbox_image(monkeypatch)
    false_res = verify_lean4_proof(
        source_latex="(a + b)^2",
        target_latex="a^2 + b^2",
        contract_reviews=[_accepted("a"), _accepted("b")],
        scope="lean-kernel-test",
        candidate_tactics=("ring", "linarith"),
    )
    assert false_res.status == "error"
    assert false_res.execution_mode == "docker_sandbox"
    assert false_res.kernel_status == "failed"
    assert false_res.proof_status == "FROZEN_UNPROVED"
    assert false_res.kernel_checked is False

    sorry_res = verify_lean4_proof(
        source_latex="(a + b)^2",
        target_latex="a^2 + 2 a b + b^2",
        contract_reviews=[_accepted("a"), _accepted("b")],
        scope="lean-kernel-test",
        candidate_tactics=(),
    )
    assert sorry_res.status == "error"
    assert sorry_res.proof_status == "FROZEN_UNPROVED"
    assert sorry_res.kernel_checked is False

    raw_sorry = _run_docker_lean(
        "import Mathlib.Data.Real.Basic\n"
        "theorem fgl_raw_sorry (x : ℝ) : x = x := by sorry\n"
        "#print axioms fgl_raw_sorry\n",
        image=image,
        timeout_ms=15_000,
    )
    assert raw_sorry.returncode == 0
    assert "sorry" in raw_sorry.stdout.lower()
    axioms, parsed_ok = _parse_lean_axioms(raw_sorry.stdout, "fgl_raw_sorry")
    assert parsed_ok is True
    assert "sorryAx" in axioms
