"""Explicit-path cross-paper image pHash fingerprint index.

Unlike legacy `manusift.knowledge.fingerprint_index`, this module NEVER falls back
to an ambient `./data/cache/image_fingerprints.jsonl` directory. Callers must pass
an explicit index path (or configure `CoreConfig.fingerprint_index_path`); when
unconfigured, queries cleanly return an empty list.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from .config import get_settings
from .path_utils import existing_file_path


def _resolve_index_path(path: Path | None = None) -> Path | None:
    if path is not None:
        return path
    cfg = get_settings()
    if cfg.fingerprint_index_path is not None:
        return cfg.fingerprint_index_path
    override = (os.environ.get("MANUSIFT_FINGERPRINT_INDEX") or "").strip()
    return Path(override) if override else None


def _hamming_hex(a: str, b: str) -> int:
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except ValueError:
        return 64


def load_records(path: Path | None = None) -> list[dict[str, Any]]:
    p = existing_file_path(_resolve_index_path(path))
    if p is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("phash"):
                    out.append(rec)
            except ValueError:
                continue
    except OSError:
        return []
    return out


def append_records(records: Iterable[dict[str, Any]], *, path: Path | None = None) -> int:
    p = _resolve_index_path(path)
    if p is None:
        return 0
    recs = list(records)
    if not recs:
        return 0
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(recs)


def index_paper_images(
    paper_id: str,
    images: Iterable[Any],
    *,
    source: str = "main",
    path: Path | None = None,
) -> int:
    now = time.time()
    rows: list[dict[str, Any]] = []
    for img in images:
        ph = str(getattr(img, "phash", "") or "").strip()
        if not ph:
            continue
        rows.append({
            "paper_id": paper_id,
            "phash": ph,
            "page": int(getattr(img, "page", 0) or 0),
            "index": int(getattr(img, "index", 0) or 0),
            "source": source,
            "path": str(getattr(img, "image_path", "") or ""),
            "ts": now,
        })
    return append_records(rows, path=path)


def query_matches(
    phash: str,
    *,
    exclude_paper_id: str = "",
    max_hamming: int = 8,
    limit: int = 20,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Nearest index hits for one pHash (excluding same paper)."""
    if not phash:
        return []
    records = load_records(path)
    if not records:
        return []
    hits: list[dict[str, Any]] = []
    for rec in records:
        if exclude_paper_id and str(rec.get("paper_id") or "") == exclude_paper_id:
            continue
        d = _hamming_hex(phash, str(rec.get("phash") or ""))
        if d <= max_hamming:
            hits.append({**rec, "hamming": d})
    hits.sort(key=lambda r: (int(r["hamming"]), str(r.get("paper_id") or "")))
    return hits[:limit]
