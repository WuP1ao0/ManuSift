"""Defensive filesystem path helpers (pure stdlib).

Python evaluates ``Path("")`` as ``Path(".")``, for which ``.exists()`` is
``True`` and ``.read_bytes()`` raises ``PermissionError`` on Windows
(``IsADirectoryError`` on POSIX).  Always validate optional or external paths
through :func:`existing_file_path` / :func:`existing_dir_path` before reading.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRIVIAL_PATHS = frozenset({"", ".", ".."})


def _coerce_non_trivial_path(raw: str | os.PathLike[str] | None) -> Path | None:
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
    if cleaned in _TRIVIAL_PATHS:
        return None
    try:
        p = Path(cleaned)
        if str(p) in _TRIVIAL_PATHS or not p.parts or p.parts == ("..",):
            return None
        # Reject Windows drive-relative CWD paths such as "C:", "C:.", "D:..".
        if p.drive and not p.root:
            return None
    except (OSError, ValueError):
        return None
    return p


def existing_file_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Return a :class:`~pathlib.Path` only when ``raw`` is an existing file.

    Returns ``None`` for ``None``, empty/whitespace-only strings, ``Path("")``,
    ``.`` / ``..``, Windows drive-relative paths (``C:``, ``C:.``), directories,
    missing files, and invalid OS paths (including paths containing NUL bytes).
    Leading/trailing whitespace is stripped for ``str`` inputs while preserving
    raw :class:`~pathlib.Path` inputs unmodified.
    """
    p = _coerce_non_trivial_path(raw)
    if p is None:
        return None
    try:
        return p if p.is_file() else None
    except (OSError, ValueError):
        return None


def existing_dir_path(raw: str | os.PathLike[str] | None) -> Path | None:
    """Return a :class:`~pathlib.Path` only when ``raw`` is an existing directory.

    Applies the same defensive rules as :func:`existing_file_path`, returning
    ``Path`` only when ``p.is_dir()`` is ``True`` and rejecting ``None``,
    empty/whitespace-only strings, ``Path("")``, ``.`` / ``..``, Windows
    drive-relative paths (``C:``, ``C:.``), regular files, missing paths, and
    invalid OS paths.
    """
    p = _coerce_non_trivial_path(raw)
    if p is None:
        return None
    try:
        return p if p.is_dir() else None
    except (OSError, ValueError):
        return None


__all__ = ["existing_file_path", "existing_dir_path"]
