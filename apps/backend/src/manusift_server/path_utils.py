"""Pure-stdlib defensive path validation and worker stderr formatting helpers.

Safe to import from the lightweight control plane (ZERO heavy forensic dependencies).
Prevents Python's `Path("") == Path(".")` / `Path(".").exists() == True` footgun
from ever turning missing/empty paths into `PermissionError` / `IsADirectoryError`.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_EXC_LINE_RE = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\b")


def _is_drive_relative(text: str, candidate: Path) -> bool:
    """Detect Windows drive-relative CWD paths like 'C:', 'C:.', 'D:..'."""
    if candidate.drive and not candidate.root:
        return True
    return (
        len(text) >= 2
        and text[0].isalpha()
        and text[1] == ":"
        and (len(text) == 2 or text[2] not in ("/", "\\"))
    )


def _coerce_non_empty_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Convert `raw` into a concrete non-empty `Path`, rejecting blank, dot, drive-relative, or invalid values."""
    if raw is None:
        return None
    try:
        fs_val = os.fspath(raw)
    except TypeError:
        return None
    if not isinstance(fs_val, str):
        return None
    if not fs_val or not fs_val.strip() or "\x00" in fs_val:
        return None
    cleaned = fs_val.strip() if isinstance(raw, str) else fs_val
    if cleaned in (".", ".."):
        return None
    try:
        candidate = Path(cleaned)
    except (OSError, ValueError):
        return None
    if _is_drive_relative(cleaned, candidate):
        return None
    if not candidate.parts or candidate.parts == ("..",):
        return None
    return candidate


def coerce_concrete_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Return a concrete `Path` or `None` for empty, dot, drive-relative, or invalid paths."""
    return _coerce_non_empty_path(raw)


def existing_file_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Return a `Path` iff `raw` is a non-empty path to an existing regular file."""
    candidate = _coerce_non_empty_path(raw)
    if candidate is None:
        return None
    try:
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def existing_dir_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Return a `Path` iff `raw` is a non-empty path to an existing directory."""
    candidate = _coerce_non_empty_path(raw)
    if candidate is None:
        return None
    try:
        return candidate if candidate.is_dir() else None
    except (OSError, ValueError):
        return None


def _head_slice_line(line: str, limit: int) -> str:
    if len(line) <= limit:
        return line
    if limit <= 3:
        return line[:limit]
    return line[: limit - 3] + "..."


def _tail_lines_with_start(lines: list[str], budget: int) -> tuple[str, int]:
    if budget <= 0 or not lines:
        return "", len(lines)
    last_line = lines[-1]
    if len(last_line) > budget:
        return _head_slice_line(last_line, budget), len(lines) - 1

    kept_rev: list[str] = []
    total = 0
    for line in reversed(lines):
        added = len(line) + (1 if kept_rev else 0)
        if total + added > budget:
            break
        kept_rev.append(line)
        total += added

    start_idx = len(lines) - len(kept_rev)
    kept_rev.reverse()
    while len(kept_rev) > 1 and kept_rev[0] == "":
        kept_rev.pop(0)
        start_idx += 1
    return "\n".join(kept_rev), start_idx


def format_worker_stderr_tail(stderr_bytes: bytes, *, max_chars: int = 1600) -> str:
    """Decode worker stderr and slice cleanly on line boundaries within `max_chars`.

    - Preserves exception-type prefixes when a single final line exceeds `max_chars`.
    - Anchors to the last traceback exception line when trailing non-traceback chatter
      would otherwise push it out of the tail window.
    """
    if max_chars <= 0 or not stderr_bytes:
        return ""
    text = (
        stderr_bytes.decode("utf-8", errors="replace")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .rstrip()
    )
    if not text or len(text) <= max_chars:
        return text

    lines = text.split("\n")
    normal_tail, tail_start_idx = _tail_lines_with_start(lines, max_chars)

    last_exc_idx: int | None = None
    for idx in range(len(lines) - 1, -1, -1):
        if _EXC_LINE_RE.match(lines[idx]):
            last_exc_idx = idx
            break

    if last_exc_idx is not None and last_exc_idx < tail_start_idx:
        omitted = (len(lines) - 1) - last_exc_idx
        note = f"\n... ({omitted} trailing line{'s' if omitted != 1 else ''} omitted)"
        exc_budget = max_chars - len(note)
        if exc_budget > 0:
            anchored, _ = _tail_lines_with_start(lines[: last_exc_idx + 1], exc_budget)
            return anchored + note
        return _head_slice_line(lines[last_exc_idx], max_chars)

    return normal_tail
