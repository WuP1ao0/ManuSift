"""Content-Addressed Artifact Store (CAS) and ParsedDoc IR cache management.

Pure stdlib — safe to import in the lightweight control plane with zero heavy deps.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class CasStore:
    """Manages content-addressed blobs, ParsedDoc IR caches, and job results."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.blobs_dir = self.root / "blobs"
        self.docs_dir = self.root / "docs"
        self.jobs_dir = self.root / "jobs"
        self.probes_dir = self.root / "probes"
        for d in (self.blobs_dir, self.docs_dir, self.jobs_dir, self.probes_dir):
            d.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def compute_doc_hash(pdf_path: Path, companion_paths: list[Path]) -> str:
        if not pdf_path.is_file():
            raise FileNotFoundError(f"PDF not found or not a file: {pdf_path}")
        h = hashlib.sha256()
        with pdf_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        for cp in sorted(companion_paths, key=lambda p: (p.name, str(p.resolve()))):
            if cp.is_file():
                h.update(b"\x00" + cp.name.encode("utf-8") + b"\x00")
                with cp.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 16), b""):
                        h.update(chunk)
        return h.hexdigest()[:16]

    def doc_dir(self, doc_hash: str) -> Path:
        self._assert_safe_token(doc_hash)
        return self.docs_dir / doc_hash

    def ir_path(self, doc_hash: str) -> Path:
        return self.doc_dir(doc_hash) / "parsed_doc.pkl"

    def manifest_path(self, doc_hash: str) -> Path:
        return self.doc_dir(doc_hash) / "manifest.json"

    def artifacts_index_path(self, doc_hash: str) -> Path:
        return self.doc_dir(doc_hash) / "artifacts.json"

    def job_result_path(self, job_id: str) -> Path:
        self._assert_safe_token(job_id)
        return self.jobs_dir / f"{job_id}.json"

    def read_manifest(self, doc_hash: str) -> dict[str, Any] | None:
        mp = self.manifest_path(doc_hash)
        if not mp.is_file():
            return None
        return json.loads(mp.read_text(encoding="utf-8"))

    def resolve_safe_artifact(self, rel_path: str) -> Path:
        """Resolve a relative CAS path strictly inside `self.root` (blocks traversal)."""
        cleaned = rel_path.replace("\\", "/").lstrip("/")
        candidate = (self.root / cleaned).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"Path traversal blocked: {rel_path}") from exc
        if not candidate.is_file():
            raise FileNotFoundError(f"Artifact not found: {rel_path}")
        return candidate

    @staticmethod
    def _assert_safe_token(tok: str) -> None:
        if not tok or not all(c.isalnum() or c in ("_", "-") for c in tok) or len(tok) > 80:
            raise ValueError(f"Invalid identifier token: {tok!r}")
