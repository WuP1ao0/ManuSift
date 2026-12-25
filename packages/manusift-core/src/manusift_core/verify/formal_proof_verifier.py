"""Deterministic formal-proof static integrity & kernel verifier (Lean 4 / Coq / Isabelle).

Implements Phase 2 verifier ``formal_proof_check``:
1. Auto-detects prover from project layout (``lakefile.lean``/``lakefile.toml``/``*.lean``,
   ``_CoqProject``/``dune-project``/``*.v``, ``ROOT``/``*.thy``).
2. Always executes a pure-stdlib static proof-integrity audit (zero external binary
   needed), stripping nested comments cleanly while preserving exact 1-based line
   numbers to detect:
   - Incomplete proofs: ``sorry``/``sorryAx``/``admit`` (Lean 4), ``Admitted``/``admit``
     (Coq), ``sorry``/``oops`` (Isabelle) with exact ``file:line`` anchors.
   - Non-standard axioms: ``axiom <name>`` (Lean 4, filtering standard
     ``{propext, Classical.choice, Quot.sound}``), ``Axiom``/``Parameter``/``Conjecture``
     (Coq), ``axiomatization`` (Isabelle).
   - Missing claimed ``target_theorems``.
3. Optionally runs the formal kernel (``run_kernel=True``): ``lake build``, ``coqc``,
   or ``isabelle build -o quick_and_dirty=false``. If the binary is absent from PATH,
   returns honest ``status="unverifiable_missing_toolchain"`` with a Layer 0
   :class:`BlockerCertificate` (``owner="environment"``) instead of a false pass.
4. Emits ``E_VERIFY_PROOF_SORRY_OR_AXIOM`` whenever any incomplete proof or
   non-standard axiom is detected.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.path_utils import existing_dir_path, existing_file_path

STANDARD_LEAN_AXIOMS: frozenset[str] = frozenset(
    {
        "propext",
        "Classical.choice",
        "Quot.sound",
    }
)

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".lake",
        "_build",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
    }
)

_PROVER_EXTS: dict[str, str] = {
    "lean4": ".lean",
    "coq": ".v",
    "isabelle": ".thy",
}

_INCOMPLETE_PATTERNS: dict[str, re.Pattern[str]] = {
    "lean4": re.compile(r"\b(sorryAx|sorry|admit)\b"),
    "coq": re.compile(r"\b(Admitted|admit)\b"),
    "isabelle": re.compile(r"\b(sorry|oops)\b"),
}

_AXIOM_PATTERNS: dict[str, re.Pattern[str]] = {
    "lean4": re.compile(
        r"(?m)^[ \t]*(?:private[ \t]+|protected[ \t]+)?axiom[ \t]+([A-Za-z0-9_.']+)"
    ),
    "coq": re.compile(
        r"(?m)^[ \t]*(?:Local[ \t]+|Global[ \t]+)?(?:Axioms?|Parameters?|Conjectures?)[ \t]+([A-Za-z0-9_']+)"
    ),
    "isabelle": re.compile(r"(?m)^[ \t]*axiomatization\b(?:[ \t]+([A-Za-z0-9_']+))?"),
}

_THEOREM_PATTERNS: dict[str, re.Pattern[str]] = {
    "lean4": re.compile(
        r"(?m)^[ \t]*(?:@\[[^\]]*\][ \t]*)*(?:private[ \t]+|protected[ \t]+)?"
        r"(?:theorem|lemma|proposition|corollary)[ \t]+([A-Za-z0-9_.']+)"
    ),
    "coq": re.compile(
        r"(?m)^[ \t]*(?:Local[ \t]+|Global[ \t]+)?(?:Theorem|Lemma|Proposition|Corollary|Fact|Remark)"
        r"[ \t]+([A-Za-z0-9_']+)"
    ),
    "isabelle": re.compile(
        r"(?m)^[ \t]*(?:theorem|lemma|proposition|corollary)[ \t]+"
        r"(?:\([^)]*\)[ \t]*)?([A-Za-z0-9_']+)[ \t]*(?::|\[)"
    ),
}


def _strip_lean_comments_and_strings(source: str) -> str:
    """Strip Lean 4 ``--`` line comments, nested ``/- ... -/`` blocks, and string literals."""
    out: list[str] = []
    i = 0
    n = len(source)
    block_depth = 0
    in_line_comment = False
    in_string = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                out.append("  ")
                i += 2
                continue
            if ch == "-" and nxt == "/":
                block_depth -= 1
                out.append("  ")
                i += 2
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
                out.append(" ")
                i += 1
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue
        if ch == "/" and nxt == "-":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if ch == '"':
            in_string = True
            out.append(" ")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _strip_coq_comments_and_strings(source: str) -> str:
    """Strip Coq nested ``(* ... *)`` comments and ``"..."`` strings preserving line numbers."""
    out: list[str] = []
    i = 0
    n = len(source)
    block_depth = 0
    in_string = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if block_depth > 0:
            if ch == "(" and nxt == "*":
                block_depth += 1
                out.append("  ")
                i += 2
                continue
            if ch == "*" and nxt == ")":
                block_depth -= 1
                out.append("  ")
                i += 2
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if in_string:
            if ch == '"' and nxt == '"':
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
                out.append(" ")
                i += 1
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if ch == "(" and nxt == "*":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if ch == '"':
            in_string = True
            out.append(" ")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _strip_isabelle_comments_and_strings(source: str) -> str:
    """Strip Isabelle nested ``(* ... *)``, ``--`` cartouches/quotes, and strings."""
    out: list[str] = []
    i = 0
    n = len(source)
    block_depth = 0
    cartouche_depth = 0
    in_string = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if block_depth > 0:
            if ch == "(" and nxt == "*":
                block_depth += 1
                out.append("  ")
                i += 2
                continue
            if ch == "*" and nxt == ")":
                block_depth -= 1
                out.append("  ")
                i += 2
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if cartouche_depth > 0:
            if source.startswith(r"\<open>", i):
                cartouche_depth += 1
                out.append(" " * 7)
                i += 7
                continue
            if source.startswith(r"\<close>", i):
                cartouche_depth -= 1
                out.append(" " * 8)
                i += 8
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
                out.append(" ")
                i += 1
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue

        if ch == "(" and nxt == "*":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if source.startswith(r"\<open>", i):
            cartouche_depth = 1
            out.append(" " * 7)
            i += 7
            continue
        if ch == '"':
            in_string = True
            out.append(" ")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _strip_comments(prover: str, source: str) -> str:
    if prover == "lean4":
        return _strip_lean_comments_and_strings(source)
    if prover == "coq":
        return _strip_coq_comments_and_strings(source)
    return _strip_isabelle_comments_and_strings(source)


def _is_skipped_path(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        rel_parts = path.parts
    return any(p in _SKIP_DIRS for p in rel_parts)


def _detect_prover(target: Path, *, is_file: bool) -> str | None:
    if is_file:
        sfx = target.suffix.lower()
        for prover_name, ext in _PROVER_EXTS.items():
            if sfx == ext:
                return prover_name
        return None

    # Check marker files in root directory deterministically
    top_names = {p.name for p in sorted(target.iterdir())}
    if (
        "lakefile.lean" in top_names
        or "lakefile.toml" in top_names
        or "lean-toolchain" in top_names
    ):
        return "lean4"
    if "_CoqProject" in top_names or "dune-project" in top_names:
        if any(not _is_skipped_path(p, target) for p in sorted(target.rglob("*.v"))):
            return "coq"
        if "_CoqProject" in top_names:
            return "coq"
    if "ROOT" in top_names and any(
        not _is_skipped_path(p, target) for p in sorted(target.rglob("*.thy"))
    ):
        return "isabelle"

    # Fallback: count source extensions
    counts = {
        "lean4": sum(1 for p in sorted(target.rglob("*.lean")) if not _is_skipped_path(p, target)),
        "coq": sum(1 for p in sorted(target.rglob("*.v")) if not _is_skipped_path(p, target)),
        "isabelle": sum(
            1 for p in sorted(target.rglob("*.thy")) if not _is_skipped_path(p, target)
        ),
    }
    best_prover, best_count = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    return best_prover if best_count > 0 else None


def _collect_source_files(target: Path, prover: str, *, is_file: bool) -> list[Path]:
    if is_file:
        return [target]
    ext = _PROVER_EXTS[prover]
    files = [
        p
        for p in sorted(target.rglob(f"*{ext}"))
        if not _is_skipped_path(p, target)
        and existing_file_path(p) is not None
        and p.name not in ("lakefile.lean",)
    ]
    return files


def _line_at(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def _line_excerpt(raw_lines: list[str], line_1idx: int) -> str:
    if 1 <= line_1idx <= len(raw_lines):
        return raw_lines[line_1idx - 1].strip()[:200]
    return ""


def _run_prover_kernel(
    prover: str,
    root_dir: Path,
    source_files: list[Path],
    *,
    timeout_s: int,
) -> dict[str, Any]:
    if prover == "lean4":
        has_lakefile = (
            existing_file_path(root_dir / "lakefile.lean") is not None
            or existing_file_path(root_dir / "lakefile.toml") is not None
        )
        if has_lakefile:
            exe = shutil.which("lake")
            tool_name = "lake"
            cmd = [exe, "build"] if exe else []
        else:
            exe = shutil.which("lean")
            tool_name = "lean"
            cmd = [exe, str(source_files[0])] if (exe and source_files) else []
    elif prover == "coq":
        exe = shutil.which("coqc")
        tool_name = "coqc"
        cmd = [exe, *[str(f) for f in source_files]] if (exe and source_files) else []
    else:
        exe = shutil.which("isabelle")
        tool_name = "isabelle"
        cmd = [exe, "build", "-o", "quick_and_dirty=false", "-D", str(root_dir)] if exe else []

    if not exe:
        blocker = BlockerCertificate(
            blocker_code="MISSING_FORMAL_TOOLCHAIN",
            owner="environment",
            ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
            detail=f"Formal prover binary {tool_name!r} for {prover} is not available on PATH.",
            remediation=f"Install the {prover} toolchain ({tool_name}) or run inside a prebuilt formal-proof container.",
        )
        return {
            "executed": False,
            "status": "unverifiable_missing_toolchain",
            "tool": tool_name,
            "blocker": blocker.to_dict(),
        }

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, int(timeout_s)),
            check=False,
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "executed": True,
            "status": "passed" if proc.returncode == 0 else "failed",
            "tool": tool_name,
            "command": cmd,
            "exit_code": proc.returncode,
            "wall_ms": wall_ms,
            "stdout_tail": proc.stdout[-2000:],
            "stderr_tail": proc.stderr[-2000:],
        }
    except subprocess.TimeoutExpired:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "executed": True,
            "status": "timed_out",
            "tool": tool_name,
            "command": cmd,
            "exit_code": None,
            "wall_ms": wall_ms,
            "stderr_tail": f"Kernel build timed out after {timeout_s}s.",
        }


def verify_formal_proof(
    project_path: str | Path,
    *,
    prover: str = "auto",
    target_theorems: list[str] | None = None,
    run_kernel: bool = False,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Audit formal proof integrity statically and optionally execute the proof kernel."""
    dir_resolved = existing_dir_path(project_path)
    file_resolved = existing_file_path(project_path) if dir_resolved is None else None
    if dir_resolved is None and file_resolved is None:
        raise FileNotFoundError(str(project_path))

    is_file = file_resolved is not None
    target_path = file_resolved if file_resolved is not None else dir_resolved
    assert target_path is not None
    root_dir = target_path.parent if is_file else target_path

    norm_prover = prover.strip().lower()
    if norm_prover == "auto":
        detected = _detect_prover(target_path, is_file=is_file)
        if detected is None:
            return {
                "adapter": "formal_proof_check",
                "status": "unverifiable_missing_artifact",
                "prover": None,
                "project_path": str(target_path),
                "error_code": None,
                "files_scanned": 0,
                "incomplete_proofs": [],
                "non_standard_axioms": [],
                "declared_theorems": [],
                "matched_theorems": [],
                "missing_theorems": list(target_theorems or ()),
                "kernel": {"executed": False, "status": "skipped"},
                "blockers": [],
            }
        eff_prover = detected
    else:
        aliases = {
            "lean": "lean4",
            "lean4": "lean4",
            "coq": "coq",
            "rocq": "coq",
            "isabelle": "isabelle",
        }
        if norm_prover not in aliases:
            raise ValueError(
                f"Unsupported prover {prover!r}; expected auto, lean4, coq, or isabelle"
            )
        eff_prover = aliases[norm_prover]

    source_files = _collect_source_files(target_path, eff_prover, is_file=is_file)

    inc_pat = _INCOMPLETE_PATTERNS[eff_prover]
    ax_pat = _AXIOM_PATTERNS[eff_prover]
    thm_pat = _THEOREM_PATTERNS[eff_prover]

    incomplete_proofs: list[dict[str, Any]] = []
    non_standard_axioms: list[dict[str, Any]] = []
    declared_theorems: list[dict[str, Any]] = []

    for src_path in source_files:
        rel_posix = src_path.name if is_file else src_path.relative_to(root_dir).as_posix()
        raw = src_path.read_text(encoding="utf-8", errors="replace")
        raw_lines = raw.splitlines()
        cleaned = _strip_comments(eff_prover, raw)

        for m in inc_pat.finditer(cleaned):
            ln = _line_at(cleaned, m.start())
            incomplete_proofs.append(
                {
                    "file": rel_posix,
                    "line": ln,
                    "anchor": f"{rel_posix}:{ln}",
                    "token": m.group(1),
                    "excerpt": _line_excerpt(raw_lines, ln),
                }
            )

        for m in ax_pat.finditer(cleaned):
            pos = m.start(1) if m.group(1) is not None else m.start()
            ln = _line_at(cleaned, pos)
            ax_name = (m.group(1) or "<anonymous_axiomatization>").strip()
            if eff_prover == "lean4" and ax_name in STANDARD_LEAN_AXIOMS:
                continue
            non_standard_axioms.append(
                {
                    "file": rel_posix,
                    "line": ln,
                    "anchor": f"{rel_posix}:{ln}",
                    "axiom": ax_name,
                    "excerpt": _line_excerpt(raw_lines, ln),
                }
            )

        for m in thm_pat.finditer(cleaned):
            ln = _line_at(cleaned, m.start(1))
            declared_theorems.append(
                {
                    "name": m.group(1).strip(),
                    "file": rel_posix,
                    "line": ln,
                    "anchor": f"{rel_posix}:{ln}",
                }
            )

    declared_names = {t["name"] for t in declared_theorems}
    declared_suffixes = {t["name"].rsplit(".", 1)[-1] for t in declared_theorems}

    matched_theorems: list[str] = []
    missing_theorems: list[str] = []
    for req in target_theorems or ():
        if req in declared_names or req in declared_suffixes:
            matched_theorems.append(req)
        else:
            missing_theorems.append(req)

    has_sorry_or_axiom = bool(incomplete_proofs or non_standard_axioms)
    error_code = "E_VERIFY_PROOF_SORRY_OR_AXIOM" if has_sorry_or_axiom else None
    blockers: list[dict[str, Any]] = []

    if run_kernel:
        kernel_res = _run_prover_kernel(eff_prover, root_dir, source_files, timeout_s=timeout_s)
        if kernel_res.get("blocker"):
            blockers.append(kernel_res["blocker"])
    else:
        kernel_res = {"executed": False, "status": "not_requested"}

    # Determine final deterministic status (fail-closed: never false pass!)
    if has_sorry_or_axiom:
        status = "discrepant"
    elif run_kernel and kernel_res.get("status") == "unverifiable_missing_toolchain":
        status = "unverifiable_missing_toolchain"
    elif run_kernel and kernel_res.get("status") in ("failed", "timed_out"):
        status = "failed_to_execute"
    elif missing_theorems:
        status = "discrepant"
    elif run_kernel and kernel_res.get("status") == "passed":
        status = "reproduced_exact"
    else:
        status = "static_audit_clean"

    return {
        "adapter": "formal_proof_check",
        "status": status,
        "prover": eff_prover,
        "project_path": str(target_path),
        "error_code": error_code,
        "files_scanned": len(source_files),
        "incomplete_proofs": incomplete_proofs,
        "non_standard_axioms": non_standard_axioms,
        "declared_theorems": declared_theorems,
        "matched_theorems": matched_theorems,
        "missing_theorems": missing_theorems,
        "kernel": kernel_res,
        "blockers": blockers,
    }


__all__ = [
    "STANDARD_LEAN_AXIOMS",
    "verify_formal_proof",
]
