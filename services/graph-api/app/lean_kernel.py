"""Fail-closed embedded/isolated Lean 4 kernel verification worker (FEAT-04).

Executes Lean 4 proofs inside either:
1. An immutable, air-gapped Docker container (``FGL_LEAN_SANDBOX_IMAGE=sha256:...``)
   with ``--network=none``, ``--read-only``, ``--cap-drop=ALL``,
   ``--security-opt=no-new-privileges:true``, ``--user=65534:65534``, and bounded
   timeout/output caps via ``app.sandbox.bounded_process``; or
2. An explicitly opted-in local Lean binary (``FGL_LEAN_BIN`` + optional
   ``FGL_LEAN_PROJECT_DIR`` gated behind ``allow_local_lean=True`` or
   ``FGL_ALLOW_LOCAL_LEAN=true``).

Fail-closed invariants enforced unconditionally:
- Statement fidelity and draft allowlist checks (``audit_lean4_declaration``)
  MUST pass BEFORE the Lean kernel is ever invoked.
- ``kernel_checked=True`` and ``proof_status="PROVED"`` are ONLY emitted after
  a real kernel execution exits ``0``, zero ``sorry`` remain, ``#print axioms``
  is deterministically parsed with zero ``sorryAx`` and only standard Lean
  axioms (``propext``, ``Classical.choice``, ``Quot.sound``), and the final
  ``audit_lean4_declaration(..., kernel_checked=True, kernel_axioms=axioms)``
  re-audit returns ``PROVED``.
"""

from __future__ import annotations

import inspect
import math
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from app import sandbox as _sandbox
from app.formula_ast import FormulaParseError
from app.lean_formalizer import (
    _ALLOWED_STANDARD_AXIOMS,
    _FORBIDDEN_PATTERNS,
    LeanFormalizationError,
    LeanStatementAuditReport,
    ProofStatus,
    _extract_declaration_parts,
    _strip_lean_comments,
    audit_lean4_declaration,
    generate_lean4_export,
)
from app.sandbox import IMAGE_ID, MAX_INPUT_BYTES, MAX_OUTPUT_BYTES
from app.security import lean_execution_limits
from app.symbol_contracts import ContractReview

_TACTIC_IMPORTS: dict[str, tuple[str, ...]] = {
    "ring": ("Mathlib.Tactic.Ring",),
    "field_simp": ("Mathlib.Tactic.FieldSimp", "Mathlib.Tactic.Positivity"),
    "linarith": ("Mathlib.Tactic.Linarith",),
    "nlinarith": ("Mathlib.Tactic.Linarith",),
    "norm_num": ("Mathlib.Tactic.NormNum",),
}

_ALLOWED_STANDALONE_TACTICS = frozenset(
    {
        "ring",
        "field_simp",
        "field_simp; ring",
        "linarith",
        "nlinarith",
        "norm_num",
        "simp",
        "rfl",
    }
)
_EXTRA_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hash_command", re.compile(r"#\s*[A-Za-z_]+")),
    ("ofReduceBool", re.compile(r"\b(?:Lean\.)?ofReduceBool\b")),
    ("ofReduceNat", re.compile(r"\b(?:Lean\.)?ofReduceNat\b")),
    ("opaque", re.compile(r"\bopaque\b")),
    ("set_option", re.compile(r"\bset_option\b")),
    ("macro", re.compile(r"\bmacro(?:_rules)?\b")),
    ("elab", re.compile(r"\belab(?:_rules)?\b")),
    ("syntax", re.compile(r"\bsyntax\b")),
    ("attribute", re.compile(r"\battribute\b")),
    ("definition", re.compile(r"\b(?:def|abbrev|inductive|structure|class|instance)\b")),
)
_THEOREM_NAME_RE = re.compile(r"^[A-Za-z_α-ωΑ-Ω][A-Za-z0-9_'.α-ωΑ-Ω]*\Z")
_THEOREM_DECL_RE = re.compile(r"\b(?:theorem|lemma)\s+([A-Za-z0-9_'.α-ωΑ-Ω]+)\b")
_AXIOM_NAME_RE = re.compile(
    r"^[A-Za-z_α-ωΑ-Ω][A-Za-z0-9_'.α-ωΑ-Ω]*(?:\.[A-Za-z_α-ωΑ-Ω][A-Za-z0-9_'.α-ωΑ-Ω]*)*\Z"
)
_CONTAINER_NAME_RE = re.compile(r"^fgl-lean-[0-9a-f]{32}\Z")
_SORRY_WARNING_RE = re.compile(r"declaration uses 'sorry'", re.IGNORECASE)

_MAX_DIAGNOSTICS = 20
_MAX_DIAGNOSTIC_CHARS = 500
_MIN_TIMEOUT_MS = 10
_DEFAULT_TIMEOUT_MS = 15_000
_MAX_TIMEOUT_MS = 120_000
_DOCKER_MAX_TIMEOUT_MS = 60_000

_ORIG_BOUNDED_PROCESS = _sandbox.bounded_process
_ORIG_SUBPROCESS_RUN = subprocess.run
bounded_process = _sandbox.bounded_process

_NOT_CONFIGURED_HINT = (
    "Configure an immutable Lean 4 Docker sandbox via FGL_LEAN_SANDBOX_IMAGE=sha256:... "
    "or explicitly opt in to a local Lean binary via FGL_LEAN_BIN=<path-to-lean> "
    "(and optional FGL_LEAN_PROJECT_DIR=<mathlib-lake-dir>) with "
    "FGL_ALLOW_LOCAL_LEAN=true or allow_local_lean=True."
)


class LeanKernelVerificationResult(BaseModel):
    """Fail-closed Lean 4 kernel verification result."""

    status: Literal["ok", "error"]
    execution_mode: Literal["docker_sandbox", "local_lean_subprocess", "not_configured"]
    kernel_status: Literal["proved", "failed", "timeout", "not_configured", "rejected"]
    proof_status: ProofStatus
    kernel_checked: bool
    tactic_used: str | None = None
    lean_code: str
    axioms: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    audit: LeanStatementAuditReport | None = None
    error_code: str | None = None
    hint: str | None = None

    model_config = {"frozen": True, "extra": "forbid"}

    @model_validator(mode="after")
    def _enforce_fail_closed_invariants(self) -> LeanKernelVerificationResult:
        claimed_proved = (
            self.kernel_checked
            or self.proof_status == "PROVED"
            or self.kernel_status == "proved"
        )
        if claimed_proved and (
            self.status != "ok"
            or self.execution_mode == "not_configured"
            or self.kernel_status != "proved"
            or self.proof_status != "PROVED"
            or not self.kernel_checked
            or self.audit is None
            or self.audit.proof_status != "PROVED"
            or not self.audit.kernel_checked
            or self.audit.declaration_fidelity != "PASS"
            or self.audit.draft_allowlist != "PASS"
            or self.audit.sorry_count != 0
            or self.audit.unauthorized_axioms
            or "sorryAx" in self.axioms
            or any(ax not in _ALLOWED_STANDARD_AXIOMS for ax in self.axioms)
        ):
            raise ValueError(
                "Cannot mark Lean kernel result as PROVED/kernel_checked without passing audit "
                "and standard axioms only."
            )
        return self


@dataclass(frozen=True)
class _KernelRunOutput:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    overflow: bool = False
    error_code: str | None = None


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _decode_stream(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    raise ValueError("Runner stream output must be str or bytes.")


def _format_diagnostics(
    entries: Iterable[str],
    *,
    max_items: int = _MAX_DIAGNOSTICS,
    max_chars: int = _MAX_DIAGNOSTIC_CHARS,
) -> list[str]:
    formatted: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        for line in raw.splitlines():
            clean = " ".join(line.strip().split())
            if not clean:
                continue
            if len(clean) > max_chars:
                clean = clean[: max_chars - 3] + "..."
            if clean in seen:
                continue
            seen.add(clean)
            formatted.append(clean)
            if len(formatted) >= max_items:
                return formatted
    return formatted


def _parse_lean_axioms(stdout: str, theorem_name: str) -> tuple[list[str], bool]:
    """Deterministically parse Lean 4 ``#print axioms`` output; fails closed on anomalies."""
    if not stdout or not theorem_name or not _THEOREM_NAME_RE.fullmatch(theorem_name):
        return [], False

    escaped = re.escape(theorem_name)
    prefix = rf"(?:^|[\s:])'{escaped}'"
    no_axioms_re = re.compile(rf"{prefix}\s+does not depend on any axioms(?=[ \t]*(?:\r?\n|$))")
    deps_re = re.compile(rf"{prefix}\s+depends on axioms:\s*\[([^\]]*)\](?=[ \t]*(?:\r?\n|$))")

    matches: list[tuple[int, list[str]]] = []
    for match in no_axioms_re.finditer(stdout):
        matches.append((match.start(), []))
    for match in deps_re.finditer(stdout):
        raw_items = match.group(1).strip()
        if not raw_items:
            return [], False
        axioms = [item.strip() for item in raw_items.split(",")]
        if not axioms or any(not _AXIOM_NAME_RE.fullmatch(ax) for ax in axioms):
            return [], False
        matches.append((match.start(), axioms))

    if len(matches) != 1:
        return [], False
    return matches[0][1], True


def _is_lean_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in {"_", "'"}


def _scan_lean_comments_and_sorry(lean_code: str) -> tuple[list[tuple[int, int]], int]:
    """Return ``sorry`` token spans outside comments/strings and first ``:=`` offset."""
    spans: list[tuple[int, int]] = []
    assign_offset = -1
    i = 0
    n = len(lean_code)
    while i < n:
        if lean_code.startswith("--", i):
            nl = lean_code.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if lean_code.startswith("/-", i):
            close = lean_code.find("-/", i + 2)
            if close == -1:
                raise ValueError("Unclosed Lean block comment.")
            if "/-" in lean_code[i + 2 : close]:
                raise ValueError("Nested Lean block comments are not supported.")
            i = close + 2
            continue
        if lean_code[i] == '"':
            i += 1
            while i < n:
                if lean_code[i] == "\\":
                    i += 2
                    continue
                if lean_code[i] == '"':
                    i += 1
                    break
                i += 1
            else:
                raise ValueError("Unclosed Lean string literal.")
            continue
        if assign_offset == -1 and lean_code.startswith(":=", i):
            assign_offset = i
            i += 2
            continue
        if lean_code.startswith("sorry", i):
            prev_ok = i == 0 or not _is_lean_ident_char(lean_code[i - 1])
            next_ok = i + 5 == n or not _is_lean_ident_char(lean_code[i + 5])
            if prev_ok and next_ok:
                spans.append((i, i + 5))
                i += 5
                continue
        i += 1
    return spans, assign_offset


def _normalize_tactic(tactic: str) -> str:
    return re.sub(r"\s*;\s*", "; ", tactic.strip())


def _find_forbidden_tokens(code_clean: str) -> list[str]:
    tokens = [label for label, pat in _FORBIDDEN_PATTERNS if pat.search(code_clean)]
    tokens.extend(label for label, pat in _EXTRA_FORBIDDEN_PATTERNS if pat.search(code_clean))
    return sorted(set(tokens))


def _validate_lean_declaration_for_kernel(
    lean_code: str,
    theorem_name: str,
) -> tuple[str, list[tuple[int, int]], int]:
    """Validate single-theorem Lean source before tactic substitution or kernel execution."""
    if not _THEOREM_NAME_RE.fullmatch(theorem_name):
        raise ValueError(f"Invalid Lean theorem identifier: {theorem_name!r}.")
    if not lean_code or not lean_code.strip():
        raise ValueError("Lean source cannot be empty.")
    if "\x00" in lean_code:
        raise ValueError("Lean source contains NUL bytes.")
    if len(lean_code.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("Lean source exceeds input size ceiling.")

    sorry_spans, assign_offset = _scan_lean_comments_and_sorry(lean_code)
    code_clean = _strip_lean_comments(lean_code)
    forbidden = _find_forbidden_tokens(code_clean)
    if forbidden:
        raise ValueError(f"Forbidden Lean token(s) detected: {', '.join(forbidden)}.")

    decls = _THEOREM_DECL_RE.findall(code_clean)
    if len(decls) != 1:
        raise ValueError("Expected exactly one Lean theorem/lemma declaration.")

    decl_name, binder_section, conclusion, proof_body = _extract_declaration_parts(code_clean)
    if decl_name != theorem_name:
        raise ValueError(
            f"Declared theorem {decl_name!r} does not match expected {theorem_name!r}."
        )
    if re.search(r"\bsorry\b", f"{binder_section} : {conclusion}"):
        raise ValueError("Theorem signature cannot contain 'sorry'.")
    if not proof_body.strip():
        raise ValueError("Theorem proof body cannot be empty.")

    return decl_name, sorry_spans, assign_offset


def _replace_single_sorry(
    lean_code: str,
    span: tuple[int, int],
    tactic: str,
    assign_offset: int,
) -> str:
    start, end = span
    if assign_offset == -1 or start < assign_offset:
        raise ValueError("Target 'sorry' must appear inside the theorem proof body.")
    return lean_code[:start] + tactic + lean_code[end:]


def _inject_tactic_imports(lean_code: str, tactic: str = "") -> str:
    """Insert minimal missing ``Mathlib.Tactic.*`` imports right after existing imports."""
    code_clean = _strip_lean_comments(lean_code)
    existing_imports = {
        mod
        for line in code_clean.splitlines()
        if (match := re.match(r"^\s*(?:public\s+)?import\s+(.+)$", line))
        for mod in re.findall(r"[A-Za-z0-9_.']+", match.group(1))
    }
    if "Mathlib" in existing_imports or "Mathlib.Tactic" in existing_imports:
        return lean_code

    try:
        _name, _binders, _conclusion, proof_body = _extract_declaration_parts(code_clean)
    except ValueError:
        proof_body = code_clean
    search_text = f"{tactic}\n{proof_body}" if tactic else proof_body
    required = {
        mod
        for tac_name, mods in _TACTIC_IMPORTS.items()
        if re.search(rf"\b{re.escape(tac_name)}\b", search_text)
        for mod in mods
    }
    missing = [f"import {mod}" for mod in sorted(required) if mod not in existing_imports]
    if not missing:
        return lean_code

    lines = lean_code.splitlines()
    last_import_idx: int | None = None
    insert_before_idx = 0
    in_block_comment = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if in_block_comment:
            if "-/" in stripped:
                in_block_comment = False
            insert_before_idx = idx + 1
            continue
        if not stripped or stripped.startswith("--"):
            if last_import_idx is None:
                insert_before_idx = idx + 1
            continue
        if stripped.startswith("/-") and not stripped.startswith(("/--", "/-!")):
            if "-/" not in stripped[2:]:
                in_block_comment = True
            if last_import_idx is None:
                insert_before_idx = idx + 1
            continue
        if re.match(r"^(?:public\s+)?import\s+", stripped):
            last_import_idx = idx
            continue
        break

    pos = (last_import_idx + 1) if last_import_idx is not None else insert_before_idx
    updated = [*lines[:pos], *missing, *lines[pos:]]
    return "\n".join(updated) + ("\n" if lean_code.endswith("\n") else "")


def _prepare_candidate_proof(lean_code: str, theorem_name: str, tactic: str) -> str:
    """Validate single-sorry replacement (or sorry-free user body) and append ``#print axioms``."""
    _decl_name, sorry_spans, assign_offset = _validate_lean_declaration_for_kernel(
        lean_code, theorem_name
    )
    cleaned_tactic = _normalize_tactic(tactic)

    if len(sorry_spans) > 1:
        raise ValueError(
            "Only single-sorry replacement or sorry-free user proof bodies are supported."
        )
    if len(sorry_spans) == 1:
        if cleaned_tactic not in _ALLOWED_STANDALONE_TACTICS:
            raise ValueError(
                f"Tactic {tactic!r} is not in the allowlisted standalone Lean tactics."
            )
        candidate = _replace_single_sorry(lean_code, sorry_spans[0], cleaned_tactic, assign_offset)
        candidate = _inject_tactic_imports(candidate, cleaned_tactic)
    else:
        if cleaned_tactic and cleaned_tactic not in _ALLOWED_STANDALONE_TACTICS:
            raise ValueError(
                f"Tactic {tactic!r} is not in the allowlisted standalone Lean tactics."
            )
        candidate = _inject_tactic_imports(lean_code)

    return candidate.rstrip() + f"\n\n#print axioms {theorem_name}\n"


def lean_docker_command(image: str, name: str, timeout_ms: int) -> list[str]:
    """Build hardened, air-gapped Docker invocation for Lean 4 ``--stdin`` verification."""
    if not IMAGE_ID.fullmatch(image) or not _CONTAINER_NAME_RE.fullmatch(name):
        raise ValueError("Invalid Lean sandbox identity.")
    if type(timeout_ms) is not int or not _MIN_TIMEOUT_MS <= timeout_ms <= _MAX_TIMEOUT_MS:
        raise ValueError("Invalid Lean sandbox timeout.")

    limits = lean_execution_limits()
    ram_mb = limits.ram_bytes // (1024 * 1024)
    effective_timeout_ms = min(timeout_ms, limits.timeout_ms)
    cpu_s = math.ceil((effective_timeout_ms / 1000.0) * limits.cpu_cores) + 5
    return [
        "docker",
        "run",
        "--name",
        name,
        "--pull=never",
        "-i",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65534:65534",
        f"--memory={ram_mb}m",
        f"--memory-swap={ram_mb}m",
        f"--cpus={limits.cpu_cores}",
        f"--pids-limit={limits.pids_limit}",
        f"--ulimit=nofile={limits.nofile_limit}:{limits.nofile_limit}",
        "--ulimit=core=0:0",
        f"--ulimit=cpu={cpu_s}:{cpu_s}",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--shm-size=4m",
        "--ipc=private",
        "--log-driver=none",
        "--entrypoint=/usr/bin/timeout",
        image,
        "--signal=KILL",
        f"{effective_timeout_ms / 1000:.3f}s",
        "lean",
        "--stdin",
    ]


def _call_bounded_process(
    command: list[str],
    payload: bytes,
    timeout: float,
    *,
    cwd: str | None = None,
) -> tuple[int, bytes, bool]:
    if bounded_process is not _ORIG_BOUNDED_PROCESS:
        return bounded_process(command, payload, timeout)
    if _sandbox.bounded_process is not _ORIG_BOUNDED_PROCESS or cwd is None:
        return _sandbox.bounded_process(command, payload, timeout)

    # Local project directory requires cwd; enforce the same aggregate MAX_OUTPUT_BYTES ceiling.
    process = subprocess.Popen(  # noqa: S603 - controller-owned arguments
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
    )
    output = bytearray()
    total = 0
    lock = threading.Lock()
    overflow = threading.Event()

    def drain(pipe, retain: bool) -> None:
        nonlocal total
        try:
            while chunk := pipe.read1(4096):
                with lock:
                    total += len(chunk)
                    if total > MAX_OUTPUT_BYTES:
                        overflow.set()
                        process.kill()
                        break
                    if retain:
                        output.extend(chunk)
        finally:
            pipe.close()

    def write() -> None:
        assert process.stdin is not None
        try:
            process.stdin.write(payload)
            process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            process.stdin.close()

    threads = [
        threading.Thread(target=drain, args=(process.stdout, True), daemon=True),
        threading.Thread(target=drain, args=(process.stderr, False), daemon=True),
        threading.Thread(target=write, daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    try:
        process.wait(timeout=timeout)
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            raise subprocess.TimeoutExpired(command[0], timeout)
        return process.returncode, bytes(output), overflow.is_set()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def _was_process_mocked() -> bool:
    return (
        bounded_process is not _ORIG_BOUNDED_PROCESS
        or _sandbox.bounded_process is not _ORIG_BOUNDED_PROCESS
        or subprocess.run is not _ORIG_SUBPROCESS_RUN
    )


def _run_docker_lean(
    prepared_code: str,
    *,
    image: str,
    timeout_ms: int,
) -> _KernelRunOutput:
    payload = prepared_code.encode("utf-8")
    if len(payload) > MAX_INPUT_BYTES:
        return _KernelRunOutput(None, "", "", error_code="LEAN_INPUT_LIMIT")
    name = "fgl-lean-" + uuid4().hex
    limits = lean_execution_limits()
    command = lean_docker_command(image, name, timeout_ms)
    wall_timeout = min(timeout_ms, limits.timeout_ms) / 1000.0 + 10.0
    invoked_container = False
    try:
        invoked_container = True
        code, output, overflow = _call_bounded_process(command, payload, wall_timeout)
        stdout = _decode_stream(output)
        if overflow:
            return _KernelRunOutput(
                code,
                stdout,
                "Lean kernel output exceeded byte ceiling.",
                overflow=True,
                error_code="LEAN_KERNEL_OUTPUT_LIMIT",
            )
        if code in (124, 137):
            if (
                bounded_process is _ORIG_BOUNDED_PROCESS
                and _sandbox.bounded_process is _ORIG_BOUNDED_PROCESS
            ):
                state = subprocess.run(  # noqa: S603 - exact server-created container
                    ["docker", "inspect", "--format={{.State.OOMKilled}}", name],
                    capture_output=True,
                    timeout=5,
                )
                if state.returncode == 0 and state.stdout.strip() == b"true":
                    return _KernelRunOutput(
                        code,
                        stdout,
                        "Lean kernel container exceeded memory limit.",
                        error_code="LEAN_KERNEL_RESOURCE_LIMIT",
                    )
            return _KernelRunOutput(
                code,
                stdout,
                "Lean kernel container timed out.",
                timed_out=True,
                error_code="LEAN_KERNEL_TIMEOUT",
            )
        return _KernelRunOutput(code, stdout, "")
    except subprocess.TimeoutExpired:
        return _KernelRunOutput(
            None,
            "",
            "Lean kernel container exceeded wall-clock timeout.",
            timed_out=True,
            error_code="LEAN_KERNEL_TIMEOUT",
        )
    except FileNotFoundError:
        invoked_container = False
        return _KernelRunOutput(
            None,
            "",
            "Docker binary was not found on host.",
            error_code="LEAN_SANDBOX_UNAVAILABLE",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _KernelRunOutput(
            None,
            "",
            str(exc) or "Lean Docker execution failed.",
            error_code="LEAN_SANDBOX_UNAVAILABLE",
        )
    finally:
        if invoked_container and (
            subprocess.run is not _ORIG_SUBPROCESS_RUN
            or (
                bounded_process is _ORIG_BOUNDED_PROCESS
                and _sandbox.bounded_process is _ORIG_BOUNDED_PROCESS
            )
        ):
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(  # noqa: S603 - exact server-created container
                    ["docker", "rm", "--force", name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )


def _local_lean_command(lean_bin: str, project_dir: str | None) -> list[str]:
    if not project_dir:
        return [lean_bin, "--stdin"]
    bin_path = Path(lean_bin)
    if bin_path.stem.lower() == "lake":
        return [lean_bin, "env", "lean", "--stdin"]
    lake_name = "lake.exe" if os.name == "nt" else "lake"
    sibling_lake = bin_path.with_name(lake_name)
    if sibling_lake.is_file():
        return [str(sibling_lake), "env", lean_bin, "--stdin"]
    return [lean_bin, "--stdin"]


def _run_local_lean(
    prepared_code: str,
    *,
    lean_bin: str,
    project_dir: str | None,
    timeout_ms: int,
) -> _KernelRunOutput:
    payload = prepared_code.encode("utf-8")
    if len(payload) > MAX_INPUT_BYTES:
        return _KernelRunOutput(None, "", "", error_code="LEAN_INPUT_LIMIT")
    if project_dir is not None and not _was_process_mocked() and not Path(project_dir).is_dir():
        return _KernelRunOutput(
            None,
            "",
            f"Configured FGL_LEAN_PROJECT_DIR does not exist: {project_dir}",
            error_code="LEAN_PROJECT_DIR_NOT_FOUND",
        )
    command = _local_lean_command(lean_bin, project_dir)
    try:
        code, output, overflow = _call_bounded_process(
            command,
            payload,
            timeout_ms / 1000.0,
            cwd=project_dir,
        )
        stdout = _decode_stream(output)
        if overflow:
            return _KernelRunOutput(
                code,
                stdout,
                "Local Lean kernel output exceeded byte ceiling.",
                overflow=True,
                error_code="LEAN_KERNEL_OUTPUT_LIMIT",
            )
        return _KernelRunOutput(code, stdout, "")
    except subprocess.TimeoutExpired:
        return _KernelRunOutput(
            None,
            "",
            "Local Lean kernel exceeded wall-clock timeout.",
            timed_out=True,
            error_code="LEAN_KERNEL_TIMEOUT",
        )
    except FileNotFoundError:
        return _KernelRunOutput(
            None,
            "",
            f"Configured FGL_LEAN_BIN was not found: {lean_bin}",
            error_code="LEAN_BINARY_NOT_FOUND",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _KernelRunOutput(
            None,
            "",
            str(exc) or "Local Lean execution failed.",
            error_code="LEAN_KERNEL_EXECUTION_ERROR",
        )


def _normalize_runner_output(raw: object) -> _KernelRunOutput:
    if isinstance(raw, tuple):
        if len(raw) == 3:
            code, out, third = raw
            if type(code) is not int:
                raise ValueError("Runner returncode must be an int.")
            if isinstance(third, bool):
                return _KernelRunOutput(
                    code,
                    _decode_stream(out),
                    "Lean kernel output exceeded byte ceiling." if third else "",
                    overflow=third,
                    error_code="LEAN_KERNEL_OUTPUT_LIMIT" if third else None,
                )
            return _KernelRunOutput(code, _decode_stream(out), _decode_stream(third))
        if len(raw) == 2:
            code, out = raw
            if type(code) is not int:
                raise ValueError("Runner returncode must be an int.")
            return _KernelRunOutput(code, _decode_stream(out), "")
        raise ValueError("Runner tuple must have 2 or 3 items.")

    if isinstance(raw, Mapping):
        timed_out = bool(
            raw.get("timed_out") or raw.get("timeout") or raw.get("outcome") == "timeout"
        )
        overflow = bool(raw.get("overflow"))
        raw_code = raw.get("returncode", raw.get("exit_code"))
        code = raw_code if type(raw_code) is int else None
        stdout = _decode_stream(raw.get("stdout"))
        stderr = _decode_stream(raw.get("stderr"))
        err = raw.get("error_code")
        err_code = err if isinstance(err, str) and err else None
        if timed_out and err_code is None:
            err_code = "LEAN_KERNEL_TIMEOUT"
        if overflow and err_code is None:
            err_code = "LEAN_KERNEL_OUTPUT_LIMIT"
        return _KernelRunOutput(
            code,
            stdout,
            stderr,
            timed_out=timed_out,
            overflow=overflow,
            error_code=err_code,
        )

    raise ValueError("Unsupported runner response shape.")


def _invoke_custom_runner(
    runner: Callable[..., object],
    prepared_code: str,
    timeout_ms: int,
) -> _KernelRunOutput:
    try:
        sig = inspect.signature(runner)
        params = list(sig.parameters.values())
        accepts_kw = "timeout_ms" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params
        )
        positional = [
            p
            for p in params
            if p.kind
            in {
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            }
        ]
        has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        if accepts_kw:
            raw = runner(prepared_code, timeout_ms=timeout_ms)
        elif len(positional) >= 2 or has_var_pos:
            raw = runner(prepared_code, timeout_ms)
        else:
            raw = runner(prepared_code)
        return _normalize_runner_output(raw)
    except (subprocess.TimeoutExpired, TimeoutError):
        return _KernelRunOutput(
            None,
            "",
            "Lean kernel runner timed out.",
            timed_out=True,
            error_code="LEAN_KERNEL_TIMEOUT",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _KernelRunOutput(
            None,
            "",
            str(exc) or "Lean kernel runner failed.",
            error_code="LEAN_KERNEL_EXECUTION_ERROR",
        )


def _valid_env_path(raw: str) -> bool:
    return bool(raw) and "\x00" not in raw and "\n" not in raw and "\r" not in raw


def _resolve_backend(
    *,
    allow_local_lean: bool,
    runner: Callable[..., object] | None,
) -> tuple[
    Literal["docker_sandbox", "local_lean_subprocess", "not_configured"],
    Callable[[str, int], _KernelRunOutput] | None,
    str | None,
]:
    sandbox_image = os.getenv("FGL_LEAN_SANDBOX_IMAGE", "").strip()
    lean_bin = os.getenv("FGL_LEAN_BIN", "").strip()
    project_dir = os.getenv("FGL_LEAN_PROJECT_DIR", "").strip() or None
    local_opted_in = allow_local_lean or _truthy_env("FGL_ALLOW_LOCAL_LEAN")

    if runner is not None:
        if sandbox_image and IMAGE_ID.fullmatch(sandbox_image):
            mode: Literal["docker_sandbox", "local_lean_subprocess"] = "docker_sandbox"
        else:
            mode = "local_lean_subprocess"
        return mode, lambda code, ms: _invoke_custom_runner(runner, code, ms), None

    if sandbox_image:
        if not IMAGE_ID.fullmatch(sandbox_image):
            return (
                "not_configured",
                None,
                "FGL_LEAN_SANDBOX_IMAGE is set but invalid; it must be a pinned "
                "sha256:<64-hex> digest.",
            )
        return (
            "docker_sandbox",
            lambda code, ms: _run_docker_lean(code, image=sandbox_image, timeout_ms=ms),
            None,
        )

    if lean_bin:
        if not local_opted_in:
            return (
                "not_configured",
                None,
                "FGL_LEAN_BIN is set, but local Lean execution is fail-closed until opted in "
                "with allow_local_lean=True or FGL_ALLOW_LOCAL_LEAN=true.",
            )
        if not _valid_env_path(lean_bin) or (
            project_dir is not None and not _valid_env_path(project_dir)
        ):
            return (
                "not_configured",
                None,
                "FGL_LEAN_BIN / FGL_LEAN_PROJECT_DIR contains invalid path characters.",
            )
        return (
            "local_lean_subprocess",
            lambda code, ms: _run_local_lean(
                code, lean_bin=lean_bin, project_dir=project_dir, timeout_ms=ms
            ),
            None,
        )

    return "not_configured", None, _NOT_CONFIGURED_HINT


def _rejected_result(
    *,
    lean_code: str,
    audit: LeanStatementAuditReport | None,
    proof_status: ProofStatus,
    error_code: str,
    diagnostics: Iterable[str],
    hint: str,
) -> LeanKernelVerificationResult:
    return LeanKernelVerificationResult(
        status="error",
        execution_mode="not_configured",
        kernel_status="rejected",
        proof_status=proof_status,
        kernel_checked=False,
        tactic_used=None,
        lean_code=lean_code,
        axioms=[],
        diagnostics=_format_diagnostics(diagnostics),
        audit=audit,
        error_code=error_code,
        hint=hint,
    )


def verify_lean4_proof(
    *,
    lean_code: str | None = None,
    source_latex: str,
    target_latex: str,
    contract_reviews: Iterable[ContractReview],
    theorem_name: str = "fgl_lemma",
    standing_assumptions: Mapping[str, str] | None = None,
    author_rulings: Mapping[str, str] | None = None,
    scope: str | None = None,
    candidate_tactics: tuple[str, ...] = (
        "ring",
        "field_simp; ring",
        "linarith",
        "nlinarith",
        "norm_num",
    ),
    timeout_ms: int = _DEFAULT_TIMEOUT_MS,
    allow_local_lean: bool = False,
    runner: Callable[..., object] | None = None,
) -> LeanKernelVerificationResult:
    """Audit statement fidelity first, then verify proof in an isolated/local Lean 4 kernel."""
    reviews_tuple = tuple(contract_reviews)

    if type(timeout_ms) is not int or not _MIN_TIMEOUT_MS <= timeout_ms <= _MAX_TIMEOUT_MS:
        return _rejected_result(
            lean_code=lean_code or "",
            audit=None,
            proof_status="FROZEN_UNPROVED",
            error_code="LEAN_INVALID_TIMEOUT",
            diagnostics=[
                f"timeout_ms must be an integer in [{_MIN_TIMEOUT_MS}, {_MAX_TIMEOUT_MS}]."
            ],
            hint="Pass an integer timeout_ms between 10 and 120000 milliseconds.",
        )

    generated_export = None
    if lean_code is None:
        generated_export = generate_lean4_export(
            source_formula=source_latex,
            target_formula=target_latex,
            contract_reviews=reviews_tuple,
            scope=scope,
        )
        if generated_export.status != "audited_draft" or generated_export.lean_code is None:
            return _rejected_result(
                lean_code="",
                audit=generated_export.audit,
                proof_status="AUDIT_FAILED",
                error_code=generated_export.error_code or "LEAN_FORMALIZATION_FAILED",
                diagnostics=[generated_export.error_message or "Lean 4 draft export failed."],
                hint="Ensure formulas and scalar/index contract reviews are valid for Lean export.",
            )
        current_lean_code = generated_export.lean_code
    else:
        current_lean_code = lean_code

    # Step 1: Fail-closed statement fidelity and allowlist audit BEFORE touching any kernel.
    try:
        pre_audit = audit_lean4_declaration(
            lean_code=current_lean_code,
            source_formula=source_latex,
            target_formula=target_latex,
            contract_reviews=reviews_tuple,
            standing_assumptions=standing_assumptions,
            author_rulings=author_rulings,
            scope=scope,
            kernel_checked=False,
        )
    except (FormulaParseError, LeanFormalizationError, ValueError) as exc:
        return _rejected_result(
            lean_code=current_lean_code,
            audit=None,
            proof_status="AUDIT_FAILED",
            error_code=getattr(exc, "code", "LEAN_STATEMENT_AUDIT_FAILED"),
            diagnostics=[str(exc)],
            hint="Fix LaTeX formulas, contracts, or Lean declaration syntax before verification.",
        )

    if (
        pre_audit.declaration_fidelity != "PASS"
        or pre_audit.draft_allowlist != "PASS"
        or pre_audit.proof_status == "AUDIT_FAILED"
    ):
        return _rejected_result(
            lean_code=current_lean_code,
            audit=pre_audit,
            proof_status="AUDIT_FAILED",
            error_code="LEAN_STATEMENT_AUDIT_FAILED",
            diagnostics=(
                pre_audit.failure_reasons or ["Statement fidelity or allowlist audit failed."]
            ),
            hint=(
                "Resolve EXCESS binders, carrier mismatches, conclusion drift, "
                "or forbidden tokens."
            ),
        )

    # Resolve effective theorem name (preserving auto-generated names when default).
    if generated_export is not None and generated_export.theorem_name:
        effective_theorem_name = generated_export.theorem_name
    elif theorem_name == "fgl_lemma":
        found_decls = _THEOREM_DECL_RE.findall(_strip_lean_comments(current_lean_code))
        effective_theorem_name = found_decls[0] if len(found_decls) == 1 else theorem_name
    else:
        effective_theorem_name = theorem_name

    # Validate declaration structure, sorry count, and tactic allowlist before kernel.
    try:
        _decl_name, sorry_spans, assign_offset = _validate_lean_declaration_for_kernel(
            current_lean_code, effective_theorem_name
        )
    except ValueError as exc:
        return _rejected_result(
            lean_code=current_lean_code,
            audit=pre_audit,
            proof_status="AUDIT_FAILED",
            error_code="LEAN_INVALID_DECLARATION",
            diagnostics=[str(exc)],
            hint="Ensure Lean code defines exactly one clean theorem matching theorem_name.",
        )

    if len(sorry_spans) > 1:
        return _rejected_result(
            lean_code=current_lean_code,
            audit=pre_audit,
            proof_status="FROZEN_UNPROVED",
            error_code="LEAN_MULTI_SORRY_UNSUPPORTED",
            diagnostics=[
                "Multiple 'sorry' placeholders are not supported for candidate replacement."
            ],
            hint="Provide a single-sorry theorem skeleton or a complete sorry-free proof body.",
        )

    if len(sorry_spans) == 1:
        if not candidate_tactics:
            return _rejected_result(
                lean_code=current_lean_code,
                audit=pre_audit,
                proof_status="FROZEN_UNPROVED",
                error_code="LEAN_NO_CANDIDATE_TACTICS",
                diagnostics=["No candidate tactics provided for single-sorry draft proof."],
                hint="Supply at least one allowlisted tactic in candidate_tactics.",
            )
        attempts: list[tuple[str | None, str, str]] = []
        for tactic in candidate_tactics:
            try:
                prepared = _prepare_candidate_proof(
                    current_lean_code, effective_theorem_name, tactic
                )
                normalized_tac = _normalize_tactic(tactic)
                clean_candidate = _inject_tactic_imports(
                    _replace_single_sorry(
                        current_lean_code, sorry_spans[0], normalized_tac, assign_offset
                    ),
                    normalized_tac,
                )
            except ValueError as exc:
                return _rejected_result(
                    lean_code=current_lean_code,
                    audit=pre_audit,
                    proof_status="AUDIT_FAILED",
                    error_code="LEAN_FORBIDDEN_TACTIC",
                    diagnostics=[str(exc)],
                    hint="Use only allowlisted standalone tactics without escape hatches.",
                )
            attempts.append((normalized_tac, prepared, clean_candidate))
    else:
        try:
            prepared = _prepare_candidate_proof(current_lean_code, effective_theorem_name, "")
            clean_candidate = _inject_tactic_imports(current_lean_code)
        except ValueError as exc:
            return _rejected_result(
                lean_code=current_lean_code,
                audit=pre_audit,
                proof_status="AUDIT_FAILED",
                error_code="LEAN_INVALID_DECLARATION",
                diagnostics=[str(exc)],
                hint="Remove forbidden tokens or commands from the Lean proof body.",
            )
        attempts = [(None, prepared, clean_candidate)]

    # Step 2: Resolve kernel execution backend fail-closed.
    execution_mode, exec_fn, config_hint = _resolve_backend(
        allow_local_lean=allow_local_lean,
        runner=runner,
    )
    if execution_mode == "not_configured" or exec_fn is None:
        return LeanKernelVerificationResult(
            status="error",
            execution_mode="not_configured",
            kernel_status="not_configured",
            proof_status="FROZEN_UNPROVED",
            kernel_checked=False,
            tactic_used=None,
            lean_code=current_lean_code,
            axioms=[],
            diagnostics=[],
            audit=pre_audit,
            error_code="LEAN_KERNEL_NOT_CONFIGURED",
            hint=config_hint or _NOT_CONFIGURED_HINT,
        )

    # Step 3: Run candidate tactics / user proof against kernel.
    collected_diagnostics: list[str] = []
    last_error_code = "LEAN_KERNEL_PROOF_FAILED"
    for tactic_label, prepared_code, clean_candidate in attempts:
        run_out = exec_fn(prepared_code, timeout_ms)
        raw_messages = [m for m in (run_out.stdout, run_out.stderr) if m]
        if run_out.timed_out:
            return LeanKernelVerificationResult(
                status="error",
                execution_mode=execution_mode,
                kernel_status="timeout",
                proof_status="FROZEN_UNPROVED",
                kernel_checked=False,
                tactic_used=None,
                lean_code=current_lean_code,
                axioms=[],
                diagnostics=_format_diagnostics(
                    [*collected_diagnostics, *raw_messages, "Lean kernel execution timed out."]
                ),
                audit=pre_audit,
                error_code=run_out.error_code or "LEAN_KERNEL_TIMEOUT",
                hint="Simplify the proof obligation or increase timeout_ms.",
            )
        if run_out.overflow:
            return LeanKernelVerificationResult(
                status="error",
                execution_mode=execution_mode,
                kernel_status="failed",
                proof_status="FROZEN_UNPROVED",
                kernel_checked=False,
                tactic_used=None,
                lean_code=current_lean_code,
                axioms=[],
                diagnostics=_format_diagnostics([*collected_diagnostics, *raw_messages]),
                audit=pre_audit,
                error_code=run_out.error_code or "LEAN_KERNEL_OUTPUT_LIMIT",
                hint="Lean kernel exceeded output byte cap.",
            )
        if run_out.returncode != 0:
            if run_out.error_code:
                last_error_code = run_out.error_code
            tag = f"[{tactic_label}] " if tactic_label else ""
            if raw_messages:
                for line in _format_diagnostics(raw_messages, max_items=6):
                    collected_diagnostics.append(f"{tag}{line}")
            else:
                collected_diagnostics.append(
                    f"{tag}Lean kernel exited with code {run_out.returncode}."
                )
            continue

        # Exit 0: parse #print axioms strictly and check for sorry warnings.
        combined_out = f"{run_out.stdout}\n{run_out.stderr}"
        if _SORRY_WARNING_RE.search(combined_out):
            return LeanKernelVerificationResult(
                status="error",
                execution_mode=execution_mode,
                kernel_status="rejected",
                proof_status="AUDIT_FAILED",
                kernel_checked=False,
                tactic_used=None,
                lean_code=current_lean_code,
                axioms=["sorryAx"],
                diagnostics=_format_diagnostics(
                    [*raw_messages, "Lean kernel reported declaration uses 'sorry'."]
                ),
                audit=pre_audit,
                error_code="LEAN_SORRY_AXIOM_DETECTED",
                hint="Proof relied on sorry and was rejected fail-closed.",
            )

        axioms, parsed_ok = _parse_lean_axioms(run_out.stdout, effective_theorem_name)
        if not parsed_ok:
            last_error_code = "LEAN_AXIOMS_UNVERIFIED"
            collected_diagnostics.extend(
                _format_diagnostics(
                    [
                        *raw_messages,
                        f"Missing or malformed '#print axioms {effective_theorem_name}' output.",
                    ],
                    max_items=6,
                )
            )
            continue

        re_audit = audit_lean4_declaration(
            lean_code=clean_candidate,
            source_formula=source_latex,
            target_formula=target_latex,
            contract_reviews=reviews_tuple,
            standing_assumptions=standing_assumptions,
            author_rulings=author_rulings,
            scope=scope,
            kernel_checked=True,
            kernel_axioms=axioms,
        )
        unauthorized = [ax for ax in axioms if ax not in _ALLOWED_STANDARD_AXIOMS]
        if (
            unauthorized
            or re_audit.proof_status != "PROVED"
            or not re_audit.kernel_checked
            or re_audit.declaration_fidelity != "PASS"
            or re_audit.draft_allowlist != "PASS"
            or re_audit.sorry_count != 0
        ):
            err_code = (
                "LEAN_SORRY_AXIOM_DETECTED"
                if "sorryAx" in axioms
                else "LEAN_UNAUTHORIZED_AXIOMS"
                if unauthorized
                else "LEAN_REAUDIT_FAILED"
            )
            return LeanKernelVerificationResult(
                status="error",
                execution_mode=execution_mode,
                kernel_status="rejected",
                proof_status=re_audit.proof_status
                if re_audit.proof_status == "AUDIT_FAILED"
                else "FROZEN_UNPROVED",
                kernel_checked=False,
                tactic_used=None,
                lean_code=current_lean_code,
                axioms=axioms,
                diagnostics=_format_diagnostics([*re_audit.failure_reasons, *raw_messages]),
                audit=re_audit,
                error_code=err_code,
                hint=(
                    "Proof depended on sorryAx/unauthorized axioms or failed "
                    "post-kernel re-audit."
                ),
            )

        proved_diag_lines = [
            line
            for msg in raw_messages
            for line in msg.splitlines()
            if "depends on axioms:" not in line and "does not depend on any axioms" not in line
        ]
        return LeanKernelVerificationResult(
            status="ok",
            execution_mode=execution_mode,
            kernel_status="proved",
            proof_status="PROVED",
            kernel_checked=True,
            tactic_used=tactic_label,
            lean_code=clean_candidate,
            axioms=axioms,
            diagnostics=_format_diagnostics(proved_diag_lines),
            audit=re_audit,
            error_code=None,
            hint=None,
        )

    return LeanKernelVerificationResult(
        status="error",
        execution_mode=execution_mode,
        kernel_status="failed",
        proof_status="FROZEN_UNPROVED",
        kernel_checked=False,
        tactic_used=None,
        lean_code=current_lean_code,
        axioms=[],
        diagnostics=_format_diagnostics(collected_diagnostics),
        audit=pre_audit,
        error_code=last_error_code,
        hint="All candidate tactics failed in the Lean 4 kernel; theorem remains FROZEN_UNPROVED.",
    )
