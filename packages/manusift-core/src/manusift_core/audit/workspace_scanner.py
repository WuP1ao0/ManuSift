"""Pure-stdlib reproduction workspace scanner.

Migrated and expanded from legacy ``folder_scanner.py``. Deterministically
discovers and classifies manuscripts (``.pdf``, ``.tex``, ``.tar.gz``),
companion tabular files (``.xlsx``, ``.xlsm``, ``.csv``, ``.tsv``, ``.json``,
``.zip``), scientific data (``.parquet``, ``.h5``, ``.hdf5``, ``.npz``,
``.npy``, ``.rds``, ``.mat``, ``.nc``), code (``.py``, ``.R``, ``.ipynb``,
``.jl``, ``.lean``, ``.do``, ``.sh``), and environment manifests using bounded
BFS, symlink-loop guards, and sub-millisecond magic-byte checks.
"""

from __future__ import annotations

import os
import re
import stat
import time
import zipfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from manusift_primitives.cas import validate_archive_member_path
from manusift_primitives.path_utils import coerce_concrete_path

SUPPORTED_SOURCE_DATA_EXTENSIONS: frozenset[str] = frozenset(
    {".xlsx", ".xlsm", ".csv", ".tsv", ".json"}
)
ARCHIVE_EXTENSIONS: frozenset[str] = frozenset({".zip"})
LEGACY_XLS_EXTENSIONS: frozenset[str] = frozenset({".xls"})
SCIENTIFIC_DATA_EXTENSIONS: frozenset[str] = frozenset(
    {".parquet", ".h5", ".hdf5", ".npz", ".npy", ".rds", ".mat", ".nc"}
)
CODE_EXTENSIONS: frozenset[str] = frozenset({".py", ".r", ".ipynb", ".jl", ".lean", ".do", ".sh"})
ENV_MANIFEST_NAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "environment.yml",
        "environment.yaml",
        "renv.lock",
        "description",
        "dockerfile",
        "containerfile",
        "flake.nix",
        "manifest.toml",
        "project.toml",
        "lean-toolchain",
        "uv.lock",
        "poetry.lock",
        "pipfile.lock",
        "conda-lock.yml",
        "setup.py",
        "setup.cfg",
        "makefile",
    }
)
_REQ_TXT_RE = re.compile(r"^requirements.*\.txt$", re.IGNORECASE)

MAX_ZIP_PEEK_BYTES: int = 200 * 1024 * 1024
MAX_ARCHIVE_MEMBER_BYTES: int = 25 * 1024 * 1024
MAX_ARCHIVE_PREVIEW: int = 6
_MAGIC_READ_BYTES: int = 32

_IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "__macosx",
        "node_modules",
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
    }
)
_IGNORED_FILE_NAMES: frozenset[str] = frozenset({"thumbs.db", "desktop.ini"})
_IGNORED_FILE_EXTENSIONS: frozenset[str] = frozenset({".tmp", ".bak"})

PdfRoleHint = Literal["primary_manuscript", "supplementary_pdf", "admin_pdf"]
SourceDataKind = Literal["spreadsheet", "delimited", "json", "archive"]

_ADMIN_PDF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("reporting_summary", re.compile(r"reporting[_\s-]*summary", re.IGNORECASE)),
    ("peer_review", re.compile(r"peer[_\s-]*review", re.IGNORECASE)),
    ("editorial_policy", re.compile(r"editorial[_\s-]*policy", re.IGNORECASE)),
    ("cover_letter", re.compile(r"cover[_\s-]*letter", re.IGNORECASE)),
    ("author_checklist", re.compile(r"author[_\s-]*checklist", re.IGNORECASE)),
    ("checklist", re.compile(r"checklist", re.IGNORECASE)),
    ("response_to_reviewers", re.compile(r"response[_\s-]*to[_\s-]*reviewers", re.IGNORECASE)),
    ("rebuttal", re.compile(r"rebuttal", re.IGNORECASE)),
    ("decision_letter", re.compile(r"decision[_\s-]*letter", re.IGNORECASE)),
    ("conflict_of_interest", re.compile(r"conflict[_\s-]*of[_\s-]*interest", re.IGNORECASE)),
)

_SUPPLEMENTARY_PDF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("supplement", re.compile(r"supplement", re.IGNORECASE)),
    ("suppl", re.compile(r"suppl", re.IGNORECASE)),
    ("moesm", re.compile(r"moesm", re.IGNORECASE)),
    ("_esm", re.compile(r"_esm", re.IGNORECASE)),
    ("supporting_info", re.compile(r"supporting[_\s-]*info", re.IGNORECASE)),
    ("si", re.compile(r"(?:^|[_\s/.-])si(?:[_\s.-]|\d|$)", re.IGNORECASE)),
    ("appendix", re.compile(r"appendix", re.IGNORECASE)),
    ("extended_data", re.compile(r"extended[_\s-]*data", re.IGNORECASE)),
    ("source_data", re.compile(r"source[_\s-]*data", re.IGNORECASE)),
    ("additional_file", re.compile(r"additional[_\s-]*file", re.IGNORECASE)),
    ("s_file", re.compile(r"(?:^|[_\s/.-])s[1-9][_\s-]*file", re.IGNORECASE)),
    ("s_appendix", re.compile(r"(?:^|[_\s/.-])s[1-9][_\s-]*appendix", re.IGNORECASE)),
    ("s_fig", re.compile(r"(?:^|[_\s/.-])s[1-9][_\s-]*fig", re.IGNORECASE)),
    ("s_table", re.compile(r"(?:^|[_\s/.-])s[1-9][_\s-]*table", re.IGNORECASE)),
)

_PRIMARY_NAME_RE: re.Pattern[str] = re.compile(
    r"(?<![a-z])(?:manuscript|article|paper|main|preprint|submitted|revised)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ScannedFileItem:
    abs_path: str
    relative_path: str
    name: str
    ext: str
    category: str
    size_bytes: int
    depth: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "abs_path": self.abs_path,
            "relative_path": self.relative_path,
            "name": self.name,
            "ext": self.ext,
            "category": self.category,
            "size_bytes": self.size_bytes,
            "depth": self.depth,
        }


@dataclass(frozen=True)
class ScannedPdfCandidate:
    abs_path: str
    relative_path: str
    name: str
    size_bytes: int
    depth: int
    role_hint: PdfRoleHint
    score: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "abs_path": self.abs_path,
            "relative_path": self.relative_path,
            "name": self.name,
            "size_bytes": self.size_bytes,
            "depth": self.depth,
            "role_hint": self.role_hint,
            "score": self.score,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ScannedSourceDataItem:
    abs_path: str
    relative_path: str
    name: str
    ext: str
    kind: SourceDataKind
    size_bytes: int
    depth: int
    archive_member_count: int = 0
    archive_members_preview: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "abs_path": self.abs_path,
            "relative_path": self.relative_path,
            "name": self.name,
            "ext": self.ext,
            "kind": self.kind,
            "size_bytes": self.size_bytes,
            "depth": self.depth,
            "archive_member_count": self.archive_member_count,
            "archive_members_preview": list(self.archive_members_preview),
        }


@dataclass(frozen=True)
class WorkspaceScanResult:
    folder_path: str
    primary_pdf: ScannedPdfCandidate | None
    candidate_pdfs: list[ScannedPdfCandidate] = field(default_factory=list)
    supplementary_pdfs: list[ScannedPdfCandidate] = field(default_factory=list)
    latex_sources: list[ScannedFileItem] = field(default_factory=list)
    companion_tables: list[ScannedSourceDataItem] = field(default_factory=list)
    scientific_data: list[ScannedFileItem] = field(default_factory=list)
    code_files: list[ScannedFileItem] = field(default_factory=list)
    env_manifests: list[ScannedFileItem] = field(default_factory=list)
    total_source_data_count: int = 0
    effective_tabular_file_count: int = 0
    ignored_summary: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False
    scan_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        manuscripts: list[dict[str, Any]] = [c.to_dict() for c in self.candidate_pdfs]
        manuscripts.extend(item.to_dict() for item in self.latex_sources)
        return {
            "folder_path": self.folder_path,
            "primary_pdf": self.primary_pdf.to_dict() if self.primary_pdf is not None else None,
            "manuscripts": manuscripts,
            "candidate_pdfs": [c.to_dict() for c in self.candidate_pdfs],
            "supplementary_pdfs": [c.to_dict() for c in self.supplementary_pdfs],
            "latex_sources": [item.to_dict() for item in self.latex_sources],
            "companion_tables": [s.to_dict() for s in self.companion_tables],
            "source_data_files": [s.to_dict() for s in self.companion_tables],
            "scientific_data": [item.to_dict() for item in self.scientific_data],
            "code_files": [item.to_dict() for item in self.code_files],
            "env_manifests": [item.to_dict() for item in self.env_manifests],
            "total_source_data_count": self.total_source_data_count,
            "effective_tabular_file_count": self.effective_tabular_file_count,
            "ignored_summary": dict(self.ignored_summary),
            "warnings": list(self.warnings),
            "truncated": self.truncated,
            "scan_ms": self.scan_ms,
        }


def _bump(summary: dict[str, int], bucket: str, count: int = 1) -> None:
    summary[bucket] = summary.get(bucket, 0) + count


def _is_junk_dir_name(name: str) -> bool:
    return not name or name.startswith(".") or name.lower() in _IGNORED_DIR_NAMES


def _is_junk_file_name(name: str) -> bool:
    if not name or name.startswith((".", "._", "~$")):
        return True
    lower = name.lower()
    if lower in _IGNORED_FILE_NAMES:
        return True
    _, ext = os.path.splitext(lower)
    return ext in _IGNORED_FILE_EXTENSIONS


def _is_env_manifest_name(name: str) -> bool:
    low = name.lower()
    return low in ENV_MANIFEST_NAMES or bool(_REQ_TXT_RE.match(name))


def _is_latex_archive(name: str) -> bool:
    low = name.lower()
    return low.endswith((".tar.gz", ".tgz"))


def _read_magic_bytes(path: Path, n: int = _MAGIC_READ_BYTES) -> bytes | None:
    try:
        with path.open("rb") as fh:
            return fh.read(n)
    except OSError:
        return None


def _is_valid_pdf_magic(head: bytes | None) -> bool:
    return head is not None and head.startswith(b"%PDF-")


def _is_valid_pk_magic(head: bytes | None) -> bool:
    return head is not None and head.startswith(b"PK")


def _is_valid_delimited_magic(head: bytes | None) -> bool:
    if not head:
        return False
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return bool(stripped) and not stripped.startswith((b"%pdf", b"<!doctype", b"<html"))


def _is_valid_json_magic(head: bytes | None) -> bool:
    if not head:
        return False
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return (
        bool(stripped)
        and not stripped.startswith((b"%pdf", b"<!doctype", b"<html"))
        and stripped[:1] in (b"{", b"[")
    )


def _source_data_kind(ext: str) -> SourceDataKind:
    if ext in (".xlsx", ".xlsm"):
        return "spreadsheet"
    if ext in (".csv", ".tsv"):
        return "delimited"
    if ext == ".json":
        return "json"
    return "archive"


def _peek_zip_tabular_members(zip_path: Path, size_bytes: int) -> tuple[int, tuple[str, ...]]:
    if size_bytes <= 0 or size_bytes > MAX_ZIP_PEEK_BYTES:
        return 0, ()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return 0, ()

    matched_names: list[str] = []
    for info in infos:
        if info.is_dir() or (info.flag_bits & 0x1) or info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
            continue
        try:
            member = validate_archive_member_path(info.filename)
        except (TypeError, ValueError):
            continue
        if any(_is_junk_dir_name(p) for p in member.parts[:-1]) or _is_junk_file_name(member.name):
            continue
        if member.suffix.lower() in SUPPORTED_SOURCE_DATA_EXTENSIONS:
            matched_names.append(member.name)

    if not matched_names:
        return 0, ()
    matched_names.sort(key=str.lower)
    return len(matched_names), tuple(matched_names[:MAX_ARCHIVE_PREVIEW])


def _classify_pdf_role(relative_path: str) -> tuple[PdfRoleHint, str]:
    rel_no_ext = relative_path[:-4] if relative_path.lower().endswith(".pdf") else relative_path
    for label, pattern in _ADMIN_PDF_PATTERNS:
        if pattern.search(rel_no_ext):
            return "admin_pdf", label
    for label, pattern in _SUPPLEMENTARY_PDF_PATTERNS:
        if pattern.search(rel_no_ext):
            return "supplementary_pdf", label
    return "primary_manuscript", ""


@dataclass(frozen=True)
class _RawPdfEntry:
    abs_path: str
    relative_path: str
    name: str
    size_bytes: int
    depth: int
    role_hint: PdfRoleHint
    role_match: str


def _score_pdf_candidates(raw_pdfs: list[_RawPdfEntry]) -> list[ScannedPdfCandidate]:
    max_primary_size = max(
        (p.size_bytes for p in raw_pdfs if p.role_hint == "primary_manuscript"),
        default=0,
    )
    primary_count = sum(1 for p in raw_pdfs if p.role_hint == "primary_manuscript")

    scored: list[ScannedPdfCandidate] = []
    for entry in raw_pdfs:
        reasons: list[str] = []
        depth_adj = 15 if entry.depth == 0 else -10 * entry.depth
        depth_note = (
            "root level (+15)" if entry.depth == 0 else f"depth {entry.depth} ({depth_adj})"
        )
        if entry.role_hint == "admin_pdf":
            score = -80 + depth_adj
            reasons.extend([f"admin pattern '{entry.role_match}' (-80)", depth_note])
        elif entry.role_hint == "supplementary_pdf":
            score = -50 + depth_adj
            reasons.extend([f"supplementary pattern '{entry.role_match}' (-50)", depth_note])
        else:
            score = 40 + depth_adj
            reasons.append("primary candidate (+40)")
            stem = entry.name[:-4] if entry.name.lower().endswith(".pdf") else entry.name
            if _PRIMARY_NAME_RE.search(stem):
                score += 20
                reasons.append("manuscript keyword (+20)")
            reasons.append(depth_note)
            if max_primary_size > 0:
                size_bonus = round(12 * (entry.size_bytes / max_primary_size))
                score += size_bonus
                if primary_count > 1:
                    reasons.append(f"relative size (+{size_bonus})")
        scored.append(
            ScannedPdfCandidate(
                abs_path=entry.abs_path,
                relative_path=entry.relative_path,
                name=entry.name,
                size_bytes=entry.size_bytes,
                depth=entry.depth,
                role_hint=entry.role_hint,
                score=score,
                reason=f"{entry.role_hint}: " + ", ".join(reasons),
            )
        )
    scored.sort(key=lambda c: (-c.score, c.depth, -c.size_bytes, c.relative_path.lower()))
    return scored


def scan_workspace_result(
    folder_path: str | Path,
    *,
    max_depth: int = 4,
    max_entries: int = 2000,
) -> WorkspaceScanResult:
    """Scan a workspace directory using pure-stdlib bounded deterministic BFS."""
    t0 = time.perf_counter()

    root = coerce_concrete_path(folder_path)
    if root is None:
        raise ValueError("folder_path must be a concrete directory path")
    try:
        root_entry_stat = os.stat(root)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Workspace folder does not exist: {folder_path}") from exc
    if not stat.S_ISDIR(root_entry_stat.st_mode):
        raise NotADirectoryError(f"Workspace path is not a directory: {folder_path}")

    resolved_root = root.resolve()
    root_str = str(resolved_root)

    ignored_summary: dict[str, int] = {}
    raw_pdfs: list[_RawPdfEntry] = []
    latex_sources: list[ScannedFileItem] = []
    companion_tables: list[ScannedSourceDataItem] = []
    scientific_data: list[ScannedFileItem] = []
    code_files: list[ScannedFileItem] = []
    env_manifests: list[ScannedFileItem] = []
    legacy_xls_names: list[str] = []
    invalid_pdf_found = False
    truncated = False

    visited_dirs: set[tuple[int, int]] = set()
    visited_realpaths: set[str] = set()
    try:
        root_stat = os.stat(resolved_root)
        if root_stat.st_ino != 0:
            visited_dirs.add((root_stat.st_dev, root_stat.st_ino))
    except OSError:
        pass
    visited_realpaths.add(os.path.realpath(root_str))

    queue: deque[tuple[Path, int]] = deque([(resolved_root, 0)])
    entries_seen = 0
    safe_max_depth = max(0, int(max_depth))
    safe_max_entries = max(1, int(max_entries))

    while queue and not truncated:
        cur_dir, cur_depth = queue.popleft()
        try:
            with os.scandir(cur_dir) as it:
                dir_entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue

        for entry in dir_entries:
            if entries_seen >= safe_max_entries:
                truncated = True
                break
            entries_seen += 1
            name = entry.name

            try:
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                _bump(ignored_summary, "other")
                continue

            if is_dir:
                if _is_junk_dir_name(name):
                    _bump(ignored_summary, "junk")
                    continue
                if cur_depth >= safe_max_depth:
                    continue
                try:
                    st = os.stat(entry.path)
                except OSError:
                    _bump(ignored_summary, "other")
                    continue
                dir_key = (st.st_dev, st.st_ino)
                real_dir = os.path.realpath(entry.path)
                if (st.st_ino != 0 and dir_key in visited_dirs) or real_dir in visited_realpaths:
                    _bump(ignored_summary, "symlink_loop")
                    continue
                if st.st_ino != 0:
                    visited_dirs.add(dir_key)
                visited_realpaths.add(real_dir)
                queue.append((Path(entry.path), cur_depth + 1))
                continue

            if _is_junk_file_name(name):
                _bump(ignored_summary, "junk")
                continue

            try:
                if not entry.is_file(follow_symlinks=True):
                    _bump(ignored_summary, "other")
                    continue
                size_bytes = entry.stat(follow_symlinks=True).st_size
            except OSError:
                _bump(ignored_summary, "other")
                continue

            entry_path = Path(entry.path)
            rel_posix = entry_path.relative_to(resolved_root).as_posix()
            ext = entry_path.suffix.lower()

            if _is_env_manifest_name(name):
                env_manifests.append(
                    ScannedFileItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=ext,
                        category="env_manifest",
                        size_bytes=size_bytes,
                        depth=cur_depth,
                    )
                )
                if ext in CODE_EXTENSIONS:
                    code_files.append(
                        ScannedFileItem(
                            abs_path=str(entry_path),
                            relative_path=rel_posix,
                            name=name,
                            ext=ext,
                            category="code",
                            size_bytes=size_bytes,
                            depth=cur_depth,
                        )
                    )
                continue

            if ext == ".pdf":
                if not _is_valid_pdf_magic(_read_magic_bytes(entry_path)):
                    _bump(ignored_summary, "invalid_pdf")
                    invalid_pdf_found = True
                    continue
                role_hint, role_match = _classify_pdf_role(rel_posix)
                raw_pdfs.append(
                    _RawPdfEntry(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        size_bytes=size_bytes,
                        depth=cur_depth,
                        role_hint=role_hint,
                        role_match=role_match,
                    )
                )
                continue

            if ext == ".tex" or _is_latex_archive(name):
                latex_sources.append(
                    ScannedFileItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=".tar.gz" if name.lower().endswith(".tar.gz") else ext,
                        category="manuscript_latex",
                        size_bytes=size_bytes,
                        depth=cur_depth,
                    )
                )
                continue

            if ext in LEGACY_XLS_EXTENSIONS:
                _bump(ignored_summary, "legacy_xls")
                legacy_xls_names.append(rel_posix)
                continue

            if ext in SUPPORTED_SOURCE_DATA_EXTENSIONS:
                head = _read_magic_bytes(entry_path)
                valid = (
                    _is_valid_pk_magic(head)
                    if ext in (".xlsx", ".xlsm")
                    else (
                        _is_valid_delimited_magic(head)
                        if ext in (".csv", ".tsv")
                        else _is_valid_json_magic(head)
                    )
                )
                if not valid:
                    _bump(ignored_summary, "invalid_tabular")
                    continue
                companion_tables.append(
                    ScannedSourceDataItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=ext,
                        kind=_source_data_kind(ext),
                        size_bytes=size_bytes,
                        depth=cur_depth,
                    )
                )
                continue

            if ext in ARCHIVE_EXTENSIONS:
                if not _is_valid_pk_magic(_read_magic_bytes(entry_path)):
                    _bump(ignored_summary, "other")
                    continue
                member_count, preview = _peek_zip_tabular_members(entry_path, size_bytes)
                if member_count <= 0:
                    _bump(ignored_summary, "other")
                    continue
                companion_tables.append(
                    ScannedSourceDataItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=ext,
                        kind="archive",
                        size_bytes=size_bytes,
                        depth=cur_depth,
                        archive_member_count=member_count,
                        archive_members_preview=preview,
                    )
                )
                continue

            if ext in SCIENTIFIC_DATA_EXTENSIONS:
                scientific_data.append(
                    ScannedFileItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=ext,
                        category="scientific_data",
                        size_bytes=size_bytes,
                        depth=cur_depth,
                    )
                )
                continue

            if ext in CODE_EXTENSIONS:
                code_files.append(
                    ScannedFileItem(
                        abs_path=str(entry_path),
                        relative_path=rel_posix,
                        name=name,
                        ext=ext,
                        category="code",
                        size_bytes=size_bytes,
                        depth=cur_depth,
                    )
                )
                continue

            _bump(ignored_summary, "other")

    candidate_pdfs = _score_pdf_candidates(raw_pdfs)
    primary_pdf = candidate_pdfs[0] if candidate_pdfs else None
    supplementary_pdfs = [c for c in candidate_pdfs if c.role_hint == "supplementary_pdf"]

    for coll in (latex_sources, scientific_data, code_files, env_manifests):
        coll.sort(key=lambda item: (item.depth, item.relative_path.lower()))
    companion_tables.sort(key=lambda item: (item.depth, item.relative_path.lower()))

    total_source_data_count = len(companion_tables)
    effective_tabular_file_count = sum(
        item.archive_member_count if item.kind == "archive" else 1 for item in companion_tables
    )

    warnings: list[str] = []
    if primary_pdf is None and not latex_sources:
        warnings.append("no_manuscript_found")
    elif primary_pdf is not None:
        primary_candidates = [c for c in candidate_pdfs if c.role_hint == "primary_manuscript"]
        if (
            len(primary_candidates) >= 2
            and (primary_candidates[0].score - primary_candidates[1].score) <= 15
        ):
            warnings.append("multiple_pdfs_ambiguous")
        if supplementary_pdfs:
            warnings.append("supplementary_pdfs_detected")
    if invalid_pdf_found:
        warnings.append("invalid_pdf_skipped")
    if legacy_xls_names:
        preview_xls = ", ".join(legacy_xls_names[:5])
        if len(legacy_xls_names) > 5:
            preview_xls += f" (+{len(legacy_xls_names) - 5} more)"
        warnings.append(f"legacy_xls_unsupported: {preview_xls}")
    if truncated:
        warnings.append("scan_entry_limit_reached")

    scan_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return WorkspaceScanResult(
        folder_path=root_str,
        primary_pdf=primary_pdf,
        candidate_pdfs=candidate_pdfs,
        supplementary_pdfs=supplementary_pdfs,
        latex_sources=latex_sources,
        companion_tables=companion_tables,
        scientific_data=scientific_data,
        code_files=code_files,
        env_manifests=env_manifests,
        total_source_data_count=total_source_data_count,
        effective_tabular_file_count=effective_tabular_file_count,
        ignored_summary=ignored_summary,
        warnings=warnings,
        truncated=truncated,
        scan_ms=scan_ms,
    )


def scan_workspace(
    folder_path: str | Path,
    *,
    max_depth: int = 4,
    max_entries: int = 2000,
) -> dict[str, Any]:
    """Scan a workspace folder and return a JSON-serializable inventory dict."""
    return scan_workspace_result(
        folder_path, max_depth=max_depth, max_entries=max_entries
    ).to_dict()


__all__ = [
    "ScannedFileItem",
    "ScannedPdfCandidate",
    "ScannedSourceDataItem",
    "WorkspaceScanResult",
    "scan_workspace",
    "scan_workspace_result",
]
