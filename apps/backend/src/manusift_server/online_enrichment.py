"""Optional Control-Plane Online & Cross-Paper Forensics Enrichment Layer (P2.3).

Strictly adheres to control-plane boundary purity (ZERO heavy imports: stdlib +
httpx + Pydantic only). Keeps ``manusift-core`` 100% pure offline deterministic
while providing opt-in backend enrichment:

1. ``CrossPaperPhashIndex``: persistent SQLite index with exact 5-slice pigeonhole
   bucketing on 64-bit DCT pHashes (Hamming <= 6 across distinct ``doc_hash``
   submissions, catching cross-paper paper-mill figure reuse in <10ms).
2. ``CitationIntegrityService``: extracts cited DOIs from cached ``text_blocks.json``
   and checks them against a local Retraction Watch CSV/SQLite index plus optional
   Crossref ``update-to`` retraction lookup (strictly opt-in ``allow_network=True``).
"""
from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx

from .cas import CasStore
from .contracts import (
    CitationCheckRequest,
    CitationCheckResponse,
    CitedRetractionHit,
    CrossPaperCheckRequest,
    CrossPaperCheckResponse,
    CrossPaperMatch,
)
from .worker_manager import WorkerManager

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
_SLICE_SPECS: tuple[tuple[int, int], ...] = (
    (0, 0x1FFF),
    (13, 0x1FFF),
    (26, 0x1FFF),
    (39, 0x1FFF),
    (52, 0xFFF),
)


def _norm_doi(raw: str) -> str:
    s = (raw or "").strip().lower()
    for pfx in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if s.startswith(pfx):
            s = s[len(pfx) :]
    return s.rstrip(".,;:)]}>\"'")


def _http_proxy() -> str | None:
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        v = (os.environ.get(k) or "").strip()
        if v and v.lower().startswith(("http://", "https://")):
            return v
    return None


class CrossPaperPhashIndex:
    """SQLite-backed cross-paper image pHash index with 5-slice pigeonhole search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS image_hashes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_hash TEXT NOT NULL,
                source_label TEXT NOT NULL,
                page INTEGER NOT NULL,
                image_index INTEGER NOT NULL,
                phash_hex TEXT NOT NULL,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                indexed_at REAL NOT NULL,
                UNIQUE(doc_hash, page, image_index)
            );
            CREATE TABLE IF NOT EXISTS phash_buckets (
                slot INTEGER NOT NULL,
                bucket_key INTEGER NOT NULL,
                hash_id INTEGER NOT NULL,
                FOREIGN KEY(hash_id) REFERENCES image_hashes(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_pb_slot_key ON phash_buckets(slot, bucket_key);
            CREATE INDEX IF NOT EXISTS idx_ih_doc ON image_hashes(doc_hash);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def index_document(
        self,
        *,
        doc_hash: str,
        source_label: str,
        entries: list[dict[str, Any]],
    ) -> int:
        now = time.time()
        inserted = 0
        with self._conn:
            for e in entries:
                ph = str(e.get("phash") or "").strip().lower()
                if len(ph) != 16:
                    continue
                try:
                    ival = int(ph, 16)
                except ValueError:
                    continue
                page = int(e.get("page", 0))
                idx = int(e.get("index", 0))
                w = int(e.get("width", 0) or 0)
                h = int(e.get("height", 0) or 0)
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO image_hashes
                    (doc_hash, source_label, page, image_index, phash_hex, width, height, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_hash, source_label, page, idx, ph, w, h, now),
                )
                if cur.rowcount > 0:
                    hid = cur.lastrowid
                    inserted += 1
                    self._conn.executemany(
                        "INSERT INTO phash_buckets (slot, bucket_key, hash_id) VALUES (?, ?, ?)",
                        [
                            (slot, (ival >> shift) & mask, hid)
                            for slot, (shift, mask) in enumerate(_SLICE_SPECS)
                        ],
                    )
        return inserted

    def query_matches(
        self,
        *,
        doc_hash: str,
        entries: list[dict[str, Any]],
        max_hamming: int = 6,
        limit: int = 50,
    ) -> list[CrossPaperMatch]:
        max_h = max(0, min(int(max_hamming), 12))
        matches: list[CrossPaperMatch] = []
        seen_pairs: set[tuple[int, int, str, int, int]] = set()

        for e in entries:
            ph = str(e.get("phash") or "").strip().lower()
            if len(ph) != 16:
                continue
            try:
                ival = int(ph, 16)
            except ValueError:
                continue
            q_page = int(e.get("page", 0))
            q_idx = int(e.get("index", 0))

            cand_ids: set[int] = set()
            if max_h <= 4:
                # Exact 5-slice pigeonhole lookup
                for slot, (shift, mask) in enumerate(_SLICE_SPECS):
                    bkey = (ival >> shift) & mask
                    rows = self._conn.execute(
                        "SELECT hash_id FROM phash_buckets WHERE slot = ? AND bucket_key = ?",
                        (slot, bkey),
                    ).fetchall()
                    cand_ids.update(int(r[0]) for r in rows)
                if not cand_ids:
                    continue
                q_marks = ",".join("?" for _ in cand_ids)
                cand_rows = self._conn.execute(
                    f"""
                    SELECT doc_hash, source_label, page, image_index, phash_hex, width, height
                    FROM image_hashes
                    WHERE id IN ({q_marks}) AND doc_hash != ?
                    """,
                    (*cand_ids, doc_hash),
                ).fetchall()
            else:
                # For max_hamming 5..12, scan indexed hashes from other documents (fast up to ~50k rows)
                cand_rows = self._conn.execute(
                    """
                    SELECT doc_hash, source_label, page, image_index, phash_hex, width, height
                    FROM image_hashes
                    WHERE doc_hash != ?
                    """,
                    (doc_hash,),
                ).fetchall()

            for m_doc, m_label, m_page, m_idx, m_ph, m_w, m_h in cand_rows:
                try:
                    mval = int(m_ph, 16)
                except ValueError:
                    continue
                dist = (ival ^ mval).bit_count()
                if dist <= max_h:
                    pkey = (q_page, q_idx, str(m_doc), int(m_page), int(m_idx))
                    if pkey in seen_pairs:
                        continue
                    seen_pairs.add(pkey)
                    matches.append(
                        CrossPaperMatch(
                            query_page=q_page,
                            query_image_index=q_idx,
                            query_phash=ph,
                            matched_doc_hash=str(m_doc),
                            matched_source=str(m_label),
                            matched_page=int(m_page),
                            matched_image_index=int(m_idx),
                            matched_phash=str(m_ph),
                            hamming_distance=dist,
                        )
                    )
        matches.sort(key=lambda m: (m.hamming_distance, m.query_page, m.query_image_index))
        return matches[:limit]


class OnlineEnrichmentService:
    """Orchestrates opt-in cross-paper pHash and retracted-citation checks."""

    def __init__(
        self,
        *,
        cas: CasStore,
        workers: WorkerManager,
        phash_index: CrossPaperPhashIndex,
        rw_csv_path: Path | None = None,
    ) -> None:
        self.cas = cas
        self.workers = workers
        self.phash_index = phash_index
        self._rw_csv_path = rw_csv_path
        self._rw_map: dict[str, dict[str, str]] | None = None

    def _load_local_rw_index(self) -> dict[str, dict[str, str]]:
        if self._rw_map is not None:
            return self._rw_map
        out: dict[str, dict[str, str]] = {}
        env_p = (os.environ.get("MANUSIFT_RW_CSV") or "").strip()
        candidates: list[Path] = []
        if self._rw_csv_path is not None:
            candidates.append(self._rw_csv_path)
        if env_p:
            candidates.append(Path(env_p))
        for p in candidates:
            if not p.is_file():
                continue
            try:
                with p.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                    reader = csv.DictReader(fh)
                    for row in reader:
                        doi = _norm_doi(row.get("OriginalPaperDOI") or row.get("doi") or "")
                        if not doi:
                            continue
                        out[doi] = {
                            "title": str(row.get("Title") or row.get("title") or "")[:200],
                            "reason": str(row.get("Reason") or row.get("reason") or "")[:240],
                            "retraction_date": str(row.get("RetractionDate") or row.get("retraction_date") or "")[:40],
                            "notice_doi": _norm_doi(row.get("RetractionDOI") or row.get("notice_doi") or ""),
                        }
                break
            except Exception:
                continue
        self._rw_map = out
        return out

    async def check_cross_paper(
        self, doc_hash: str, req: CrossPaperCheckRequest
    ) -> CrossPaperCheckResponse:
        mf = self.cas.read_manifest(doc_hash)
        if mf is None:
            raise FileNotFoundError(f"document_not_cached:{doc_hash}")
        entries = await self.workers.extract_phashes(doc_hash)
        matches = self.phash_index.query_matches(
            doc_hash=doc_hash,
            entries=entries,
            max_hamming=req.max_hamming,
        )
        indexed = 0
        if req.index_document:
            indexed = self.phash_index.index_document(
                doc_hash=doc_hash,
                source_label=str(mf.get("source_filename") or doc_hash),
                entries=entries,
            )
        return CrossPaperCheckResponse(
            doc_hash=doc_hash,
            query_image_count=len(entries),
            newly_indexed_count=indexed,
            match_count=len(matches),
            matches=matches,
        )

    async def check_citations(
        self, doc_hash: str, req: CitationCheckRequest
    ) -> CitationCheckResponse:
        tb_path = self.cas.doc_dir(doc_hash) / "text_blocks.json"
        if not tb_path.is_file():
            raise FileNotFoundError(f"document_text_not_cached:{doc_hash}")
        blocks = json.loads(tb_path.read_text(encoding="utf-8"))

        # Extract unique cited DOIs (skip page 0 header DOI when it is the paper's own DOI)
        own_dois: set[str] = set()
        cited_order: list[tuple[str, int]] = []
        seen_cited: set[str] = set()
        for blk in blocks:
            page = int(blk.get("page", 0))
            txt = str(blk.get("text") or "")
            for m in _DOI_RE.finditer(txt):
                d = _norm_doi(m.group(1))
                if not d or len(d) < 8:
                    continue
                if page == 0 and not own_dois:
                    own_dois.add(d)
                    continue
                if d in own_dois or d in seen_cited:
                    continue
                seen_cited.add(d)
                cited_order.append((d, page))

        to_check = cited_order[: req.max_dois]
        rw_index = self._load_local_rw_index()
        hits: list[CitedRetractionHit] = []
        unchecked_for_net: list[tuple[str, int]] = []
        sources_used: list[str] = []
        if rw_index:
            sources_used.append("local_rw_index")

        for doi, page in to_check:
            info = rw_index.get(doi)
            if info is not None:
                hits.append(
                    CitedRetractionHit(
                        cited_doi=doi,
                        page=page,
                        source="local_rw_index",
                        title=info.get("title", ""),
                        reason=info.get("reason", ""),
                        retraction_date=info.get("retraction_date", ""),
                        notice_doi=info.get("notice_doi", ""),
                    )
                )
            else:
                unchecked_for_net.append((doi, page))

        if req.allow_network and unchecked_for_net:
            sources_used.append("crossref_api")
            cr_base = (os.environ.get("MANUSIFT_CROSSREF_BASE_URL") or "https://api.crossref.org").rstrip("/")
            is_local = any(h in cr_base for h in ("127.0.0.1", "localhost"))
            proxy = None if is_local else _http_proxy()
            async with httpx.AsyncClient(
                proxy=proxy,
                trust_env=False,
                timeout=8.0,
                headers={"User-Agent": "ManuSift/2.1 (mailto:integrity@manusift.example)"},
            ) as client:
                for doi, page in unchecked_for_net[: min(len(unchecked_for_net), 25)]:
                    try:
                        r = await client.get(f"{cr_base}/works/{doi}")
                        if r.status_code != 200:
                            continue
                        msg = (r.json().get("message") or {})
                        updates = msg.get("updated-by") or []
                        retract_upd = next(
                            (
                                u
                                for u in updates
                                if "retract" in str(u.get("type") or "").lower()
                                or "retract" in str(u.get("label") or "").lower()
                            ),
                            None,
                        )
                        if retract_upd is not None:
                            titles = msg.get("title") or []
                            hits.append(
                                CitedRetractionHit(
                                    cited_doi=doi,
                                    page=page,
                                    source="crossref_api",
                                    title=str(titles[0])[:200] if titles else "",
                                    reason=str(retract_upd.get("label") or retract_upd.get("type") or "retraction"),
                                    retraction_date=str(
                                        (retract_upd.get("updated") or {}).get("date-time") or ""
                                    )[:40],
                                    notice_doi=_norm_doi(str(retract_upd.get("DOI") or "")),
                                )
                            )
                    except Exception:
                        continue

        return CitationCheckResponse(
            doc_hash=doc_hash,
            cited_dois_found=len(cited_order),
            cited_dois_checked=len(to_check),
            retracted_citation_count=len(hits),
            sources_used=sources_used,
            hits=hits,
        )
