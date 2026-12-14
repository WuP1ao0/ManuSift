"""Pure-stdlib control-plane paper folder auto-scanner for ManuSift.

Discovers candidate manuscript PDFs and companion Source Data files inside a
paper directory using bounded BFS, symlink-loop protection, junk filtering,
sub-millisecond magic-byte pre-checks, and read-only ZIP header inspection.

STRICT CONTROL-PLANE INVARIANT:
This module MUST ONLY import Python standard-library modules. Never import
manusift_core, pymupdf/fitz, cv2, openpyxl, numpy, scipy, or PIL here.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time
from typing import Any, Literal
import zipfile

from .path_utils import coerce_concrete_path

# Must stay 100% aligned with manusift_core.ingest.xlsx.{SUPPORTED_EXTENSIONS,ARCHIVE_EXTENSIONS}.
SUPPORTED_SOURCE_DATA_EXTENSIONS: frozenset[str] = frozenset(
    {".xlsx", ".xlsm", ".csv", ".tsv", ".json"}
)
ARCHIVE_EXTENSIONS: frozenset[str] = frozenset({".zip"})
LEGACY_XLS_EXTENSIONS: frozenset[str] = frozenset({".xls"})

MAX_ZIP_PEEK_BYTES: int = 200 * 1024 * 1024
MAX_ARCHIVE_MEMBER_BYTES: int = 25 * 1024 * 1024
MAX_ARCHIVE_PREVIEW: int = 6
_MAGIC_READ_BYTES: int = 32

_IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {"__macosx", "node_modules", "__pycache__", ".git"}
)
_IGNORED_FILE_NAMES: frozenset[str] = frozenset(
    {"thumbs.db", "desktop.ini"}
)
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
class FolderScanResult:
    folder_path: str
    primary_pdf: ScannedPdfCandidate | None
    candidate_pdfs: list[ScannedPdfCandidate] = field(default_factory=list)
    source_data_files: list[ScannedSourceDataItem] = field(default_factory=list)
    supplementary_pdfs: list[ScannedPdfCandidate] = field(default_factory=list)
    total_source_data_count: int = 0
    effective_tabular_file_count: int = 0
    ignored_summary: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False
    scan_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder_path": self.folder_path,
            "primary_pdf": self.primary_pdf.to_dict() if self.primary_pdf is not None else None,
            "candidate_pdfs": [c.to_dict() for c in self.candidate_pdfs],
            "source_data_files": [s.to_dict() for s in self.source_data_files],
            "supplementary_pdfs": [s.to_dict() for s in self.supplementary_pdfs],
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
    if not name:
        return True
    if name.startswith("."):
        return True
    return name.lower() in _IGNORED_DIR_NAMES


def _is_junk_file_name(name: str) -> bool:
    if not name:
        return True
    if name.startswith(".") or name.startswith("._") or name.startswith("~$"):
        return True
    lower = name.lower()
    if lower in _IGNORED_FILE_NAMES:
        return True
    _, ext = os.path.splitext(lower)
    return ext in _IGNORED_FILE_EXTENSIONS


def _is_junk_archive_member(member: PurePosixPath) -> bool:
    if member.is_absolute() or ".." in member.parts or not member.parts:
        return True
    for part in member.parts[:-1]:
        if _is_junk_dir_name(part):
            return True
    return _is_junk_file_name(member.name)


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
    if head is None or not head:
        return False
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if not stripped:
        return False
    if stripped.startswith((b"%pdf", b"<!doctype", b"<html")):
        return False
    return True


def _is_valid_json_magic(head: bytes | None) -> bool:
    if head is None or not head:
        return False
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if not stripped:
        return False
    if stripped.startswith((b"%pdf", b"<!doctype", b"<html")):
        return False
    return stripped[:1] in (b"{", b"[")


def _source_data_kind(ext: str) -> SourceDataKind:
    if ext in (".xlsx", ".xlsm"):
        return "spreadsheet"
    if ext in (".csv", ".tsv"):
        return "delimited"
    if ext == ".json":
        return "json"
    return "archive"


def _peek_zip_tabular_members(zip_path: Path, size_bytes: int) -> tuple[int, tuple[str, ...]]:
    """Inspect ZIP central directory without extracting any file contents."""
    if size_bytes <= 0 or size_bytes > MAX_ZIP_PEEK_BYTES:
        return 0, ()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return 0, ()

    matched_names: list[str] = []
    for info in infos:
        if info.is_dir():
            continue
        # Skip encrypted members (bit 0 of general purpose bit flag).
        if info.flag_bits & 0x1:
            continue
        if info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
            continue
        member = PurePosixPath(info.filename.replace("\\", "/"))
        if _is_junk_archive_member(member):
            continue
        if member.suffix.lower() not in SUPPORTED_SOURCE_DATA_EXTENSIONS:
            continue
        matched_names.append(member.name)

    if not matched_names:
        return 0, ()
    matched_names.sort(key=str.lower)
    return len(matched_names), tuple(matched_names[:MAX_ARCHIVE_PREVIEW])


def _classify_pdf_role(name: str, relative_path: str) -> tuple[PdfRoleHint, str]:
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
        depth_note = "root level (+15)" if entry.depth == 0 else f"depth {entry.depth} ({depth_adj})"

        if entry.role_hint == "admin_pdf":
            score = -80 + depth_adj
            reasons.append(f"admin pattern '{entry.role_match}' (-80)")
            reasons.append(depth_note)
        elif entry.role_hint == "supplementary_pdf":
            score = -50 + depth_adj
            reasons.append(f"supplementary pattern '{entry.role_match}' (-50)")
            reasons.append(depth_note)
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


def scan_paper_folder(
    folder_path: str | Path,
    *,
    max_depth: int = 3,
    max_entries: int = 500,
) -> FolderScanResult:
    """Scan a paper folder using pure stdlib bounded BFS and deterministic heuristics."""
    t0 = time.perf_counter()

    root = coerce_concrete_path(folder_path)
    if root is None:
        raise ValueError("folder_path must be a concrete directory path")
    try:
        root_entry_stat = os.stat(root)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Paper folder does not exist: {folder_path}") from exc
    if not stat.S_ISDIR(root_entry_stat.st_mode):
        raise NotADirectoryError(f"Paper folder path is not a directory: {folder_path}")

    resolved_root = root.resolve()
    root_str = str(resolved_root)

    ignored_summary: dict[str, int] = {}
    raw_pdfs: list[_RawPdfEntry] = []
    source_data_files: list[ScannedSourceDataItem] = []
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
                dir_entries = list(it)
        except OSError:
            continue

        dir_entries.sort(key=lambda e: e.name.lower())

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
                is_file = entry.is_file(follow_symlinks=True)
            except OSError:
                _bump(ignored_summary, "other")
                continue
            if not is_file:
                _bump(ignored_summary, "other")
                continue

            entry_path = Path(entry.path)
            ext = entry_path.suffix.lower()

            if ext == ".pdf":
                head = _read_magic_bytes(entry_path)
                if not _is_valid_pdf_magic(head):
                    _bump(ignored_summary, "invalid_pdf")
                    invalid_pdf_found = True
                    continue
                try:
                    size_bytes = entry.stat(follow_symlinks=True).st_size
                except OSError:
                    _bump(ignored_summary, "invalid_pdf")
                    invalid_pdf_found = True
                    continue
                rel_posix = entry_path.relative_to(resolved_root).as_posix()
                role_hint, role_match = _classify_pdf_role(name, rel_posix)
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

            if ext in LEGACY_XLS_EXTENSIONS:
                _bump(ignored_summary, "legacy_xls")
                rel_posix = entry_path.relative_to(resolved_root).as_posix()
                legacy_xls_names.append(rel_posix)
                continue

            if ext in SUPPORTED_SOURCE_DATA_EXTENSIONS:
                head = _read_magic_bytes(entry_path)
                valid = False
                if ext in (".xlsx", ".xlsm"):
                    valid = _is_valid_pk_magic(head)
                elif ext in (".csv", ".tsv"):
                    valid = _is_valid_delimited_magic(head)
                elif ext == ".json":
                    valid = _is_valid_json_magic(head)
                if not valid:
                    _bump(ignored_summary, "invalid_tabular")
                    continue
                try:
                    size_bytes = entry.stat(follow_symlinks=True).st_size
                except OSError:
                    _bump(ignored_summary, "invalid_tabular")
                    continue
                rel_posix = entry_path.relative_to(resolved_root).as_posix()
                source_data_files.append(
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
                head = _read_magic_bytes(entry_path)
                if not _is_valid_pk_magic(head):
                    _bump(ignored_summary, "other")
                    continue
                try:
                    size_bytes = entry.stat(follow_symlinks=True).st_size
                except OSError:
                    _bump(ignored_summary, "other")
                    continue
                member_count, preview = _peek_zip_tabular_members(entry_path, size_bytes)
                if member_count <= 0:
                    _bump(ignored_summary, "other")
                    continue
                rel_posix = entry_path.relative_to(resolved_root).as_posix()
                source_data_files.append(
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

            _bump(ignored_summary, "other")

    candidate_pdfs = _score_pdf_candidates(raw_pdfs)
    primary_pdf = candidate_pdfs[0] if candidate_pdfs else None
    supplementary_pdfs = [c for c in candidate_pdfs if c.role_hint == "supplementary_pdf"]

    source_data_files.sort(key=lambda item: (item.depth, item.relative_path.lower()))
    total_source_data_count = len(source_data_files)
    effective_tabular_file_count = sum(
        item.archive_member_count if item.kind == "archive" else 1
        for item in source_data_files
    )

    warnings: list[str] = []
    if primary_pdf is None:
        warnings.append("no_pdf_found")
    else:
        primary_candidates = [c for c in candidate_pdfs if c.role_hint == "primary_manuscript"]
        if len(primary_candidates) >= 2 and (primary_candidates[0].score - primary_candidates[1].score) <= 15:
            warnings.append("multiple_pdfs_ambiguous")
        if supplementary_pdfs:
            warnings.append("supplementary_pdfs_detected")

    if total_source_data_count == 0:
        warnings.append("no_source_data_found")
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

    return FolderScanResult(
        folder_path=root_str,
        primary_pdf=primary_pdf,
        candidate_pdfs=candidate_pdfs,
        source_data_files=source_data_files,
        supplementary_pdfs=supplementary_pdfs,
        total_source_data_count=total_source_data_count,
        effective_tabular_file_count=effective_tabular_file_count,
        ignored_summary=ignored_summary,
        warnings=warnings,
        truncated=truncated,
        scan_ms=scan_ms,
    )
