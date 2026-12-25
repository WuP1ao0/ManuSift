"""Pure-stdlib Content-Addressed Store (CAS), atomic writes, and archive path guards.

Layer 0 storage primitive with ZERO third-party dependencies and ZERO unsafe
deserialization (strictly JSON / raw SHA-256 blobs; never ``pickle``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .path_utils import coerce_concrete_path, existing_file_path

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_READ_CHUNK_SIZE = 1 << 16


def atomic_write_bytes(dest: Path, data: bytes) -> Path:
    """Atomically write ``data`` to ``dest`` via a same-directory temp file + ``os.replace``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
        tmp_path = None
        return dest
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_json(
    dest: Path,
    payload: Any,
    *,
    indent: int = 2,
    sort_keys: bool = True,
) -> Path:
    """Atomically serialize ``payload`` as UTF-8 JSON to ``dest``."""
    text = json.dumps(payload, ensure_ascii=False, indent=indent, sort_keys=sort_keys) + "\n"
    return atomic_write_bytes(dest, text.encode("utf-8"))


def validate_archive_member_path(member_path: str) -> PurePosixPath:
    """Validate and normalize a relative archive member path against Zip-Slip attacks.

    Rejects empty/whitespace paths, NUL bytes, absolute paths (leading ``/`` or
    ``\\``), UNC paths, Windows drive prefixes (``C:...`` or ``:``), ``..``
    traversal components, and ``.``-only paths.
    """
    if not isinstance(member_path, str):
        raise TypeError(f"Archive member path must be str, got {type(member_path).__name__}")
    if not member_path or not member_path.strip():
        raise ValueError("Archive member path cannot be empty or whitespace")
    if "\x00" in member_path:
        raise ValueError(f"Archive member path contains NUL byte: {member_path!r}")

    normalized = member_path.replace("\\", "/")
    if normalized.startswith("/"):
        raise ValueError(f"Absolute archive member path rejected: {member_path!r}")
    if _DRIVE_PREFIX_RE.match(normalized):
        raise ValueError(f"Windows drive-letter archive member path rejected: {member_path!r}")

    raw_segments = normalized.split("/")
    clean_parts: list[str] = []
    for seg in raw_segments:
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            raise ValueError(f"Path traversal ('..') in archive member rejected: {member_path!r}")
        if ":" in seg:
            raise ValueError(f"Colon/drive token in archive member rejected: {member_path!r}")
        clean_parts.append(seg)

    if not clean_parts:
        raise ValueError(f"Trivial archive member path rejected: {member_path!r}")

    rel = PurePosixPath(*clean_parts)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Unsafe archive member path rejected: {member_path!r}")
    return rel


def compute_bundle_hash(
    primary_path: str | os.PathLike[str],
    companion_paths: Sequence[str | os.PathLike[str]] = (),
    *,
    digest_len: int = 16,
) -> str:
    """Compute a deterministic SHA-256 bundle identifier from primary + companion files.

    Raises :class:`FileNotFoundError` when ``primary_path`` is missing, blank,
    trivial, or a directory. Companion paths that are not existing regular files
    are ignored deterministically.
    """
    if not (1 <= digest_len <= 64):
        raise ValueError(f"digest_len must be in [1, 64], got {digest_len}")
    primary = existing_file_path(primary_path)
    if primary is None:
        raise FileNotFoundError(f"Primary file not found or not a regular file: {primary_path!r}")

    h = hashlib.sha256()
    with primary.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_READ_CHUNK_SIZE), b""):
            h.update(chunk)

    valid_companions: list[Path] = []
    for raw_cp in companion_paths:
        cp = existing_file_path(raw_cp)
        if cp is not None:
            valid_companions.append(cp)

    for cp in sorted(valid_companions, key=lambda p: (p.name, str(p.resolve()))):
        h.update(b"\x00" + cp.name.encode("utf-8") + b"\x00")
        with cp.open("rb") as fh:
            for chunk in iter(lambda: fh.read(_READ_CHUNK_SIZE), b""):
                h.update(chunk)

    return h.hexdigest()[:digest_len]


class CasStore:
    """Content-addressed SHA-256 blob and JSON bundle artifact store."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        root_path = coerce_concrete_path(root)
        if root_path is None:
            raise ValueError(f"Invalid CAS root: {root!r}")
        self.root = root_path.resolve()
        self.blobs_dir = self.root / "blobs"
        self.sha256_dir = self.blobs_dir / "sha256"
        self.bundles_dir = self.root / "bundles"
        self.jobs_dir = self.root / "jobs"
        for directory in (self.blobs_dir, self.sha256_dir, self.bundles_dir, self.jobs_dir):
            directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _assert_safe_token(tok: str) -> None:
        if (
            not isinstance(tok, str)
            or not tok
            or len(tok) > 80
            or not all(ch.isalnum() or ch in ("_", "-") for ch in tok)
        ):
            raise ValueError(f"Invalid identifier token: {tok!r}")

    @staticmethod
    def _assert_sha256_hex(digest: str) -> str:
        if not isinstance(digest, str):
            raise TypeError(f"SHA-256 digest must be str, got {type(digest).__name__}")
        low = digest.strip().lower()
        if not _SHA256_RE.match(low):
            raise ValueError(f"Invalid SHA-256 hex digest: {digest!r}")
        return low

    @staticmethod
    def compute_bundle_hash(
        primary_path: str | os.PathLike[str],
        companion_paths: Sequence[str | os.PathLike[str]] = (),
        *,
        digest_len: int = 16,
    ) -> str:
        """Compute deterministic bundle hash (delegates to module-level helper)."""
        return compute_bundle_hash(primary_path, companion_paths, digest_len=digest_len)

    def blob_path(self, sha256_hex: str) -> Path:
        """Return ``blobs/sha256/<aa>/<bb>/<hash>`` for a validated 64-hex SHA-256 digest."""
        digest = self._assert_sha256_hex(sha256_hex)
        return self.sha256_dir / digest[:2] / digest[2:4] / digest

    def put_bytes(self, data: bytes) -> tuple[str, Path]:
        """Store raw bytes content-addressed under SHA-256 and return ``(sha256, path)``."""
        digest = hashlib.sha256(data).hexdigest()
        dest = self.blob_path(digest)
        if existing_file_path(dest) is None:
            atomic_write_bytes(dest, data)
        return digest, dest

    def put_file(self, src_path: str | os.PathLike[str]) -> tuple[str, Path]:
        """Store an existing regular file under SHA-256 and return ``(sha256, path)``."""
        src = existing_file_path(src_path)
        if src is None:
            raise FileNotFoundError(f"Source file not found or not a regular file: {src_path!r}")
        h = hashlib.sha256()
        with src.open("rb") as fh:
            for chunk in iter(lambda: fh.read(_READ_CHUNK_SIZE), b""):
                h.update(chunk)
        digest = h.hexdigest()
        dest = self.blob_path(digest)
        if existing_file_path(dest) is None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=dest.parent,
                    prefix=f".{dest.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as out_fh:
                    tmp_path = Path(out_fh.name)
                    with src.open("rb") as in_fh:
                        for chunk in iter(lambda: in_fh.read(_READ_CHUNK_SIZE), b""):
                            out_fh.write(chunk)
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
                os.replace(tmp_path, dest)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        return digest, dest

    def has_blob(self, sha256_hex: str) -> bool:
        """Return ``True`` iff the validated SHA-256 blob exists as a regular file."""
        return existing_file_path(self.blob_path(sha256_hex)) is not None

    def get_bytes(self, sha256_hex: str) -> bytes:
        """Read bytes for a SHA-256 blob or raise :class:`FileNotFoundError`."""
        dest = existing_file_path(self.blob_path(sha256_hex))
        if dest is None:
            raise FileNotFoundError(f"CAS blob not found: {sha256_hex}")
        return dest.read_bytes()

    def bundle_dir(self, bundle_id: str) -> Path:
        """Return ``bundles/<bundle_id>/`` after token validation."""
        self._assert_safe_token(bundle_id)
        return self.bundles_dir / bundle_id

    def manifest_path(self, bundle_id: str) -> Path:
        """Return ``bundles/<bundle_id>/manifest.json``."""
        return self.bundle_dir(bundle_id) / "manifest.json"

    def artifacts_index_path(self, bundle_id: str) -> Path:
        """Return ``bundles/<bundle_id>/artifacts.json``."""
        return self.bundle_dir(bundle_id) / "artifacts.json"

    def ir_json_path(self, bundle_id: str) -> Path:
        """Return ``bundles/<bundle_id>/bundle_ir.json`` (strictly JSON, never pickle)."""
        return self.bundle_dir(bundle_id) / "bundle_ir.json"

    def job_result_path(self, job_id: str) -> Path:
        """Return ``jobs/<job_id>.json`` after token validation."""
        self._assert_safe_token(job_id)
        return self.jobs_dir / f"{job_id}.json"

    def read_manifest(self, bundle_id: str) -> dict[str, Any] | None:
        """Load JSON manifest for ``bundle_id`` if present, else ``None``."""
        mp = existing_file_path(self.manifest_path(bundle_id))
        if mp is None:
            return None
        loaded = json.loads(mp.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise TypeError(f"Manifest must be a JSON object: {mp}")
        return loaded

    def write_manifest(self, bundle_id: str, manifest: dict[str, Any]) -> Path:
        """Atomically write JSON manifest for ``bundle_id``."""
        return atomic_write_json(self.manifest_path(bundle_id), manifest)

    def resolve_safe_artifact(self, rel_path: str) -> Path:
        """Resolve a relative path strictly inside ``self.root`` (blocks traversal/escapes)."""
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError(f"Path traversal blocked (empty path): {rel_path!r}")
        if "\x00" in rel_path:
            raise ValueError(f"Path traversal blocked (NUL byte): {rel_path!r}")
        normalized = rel_path.replace("\\", "/")
        if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
            raise ValueError(f"Path traversal blocked (absolute/drive path): {rel_path!r}")
        if ".." in normalized.split("/"):
            raise ValueError(f"Path traversal blocked ('..'): {rel_path!r}")

        candidate = (self.root / normalized).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"Path traversal blocked: {rel_path!r}") from exc

        verified = existing_file_path(candidate)
        if verified is None:
            raise FileNotFoundError(f"Artifact not found: {rel_path!r}")
        return verified


__all__ = [
    "CasStore",
    "atomic_write_bytes",
    "atomic_write_json",
    "compute_bundle_hash",
    "validate_archive_member_path",
]
