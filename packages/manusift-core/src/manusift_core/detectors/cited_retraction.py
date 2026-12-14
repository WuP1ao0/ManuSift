"""Cited-retraction detector (Step P2.2).

Checks whether DOIs cited in the paper's References section belong to retracted
works via:
  1. Optional offline Retraction Watch local index lookup
     (``MANUSIFT_RETRACTION_WATCH_DB`` env var or
     ``<workspace>/retraction_watch.{json,csv,sqlite}``), with post-retraction
     temporal gap and meta-science context calibration.
  2. Optional online OpenAlex batch lookup (``filter=doi:a|b|c``, up to 40
     DOIs per call) when ``settings.openalex_enabled`` is True.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

from ..config import Settings, get_settings
from ..contracts import Finding, ParsedDoc
from ..remote_retry import RemoteServiceError, classify_status, remote_call
from .base import DetectorResult
from .references import (
    _DOI_RE,
    _extract_own_dois,
    _extract_references,
    _normalize_doi,
    _slice_references_section,
)

NAME = "cited_retraction"

_MAX_DOIS_PER_DOC = 120
_OPENALEX_BATCH_SIZE = 40

DEFAULT_OPENALEX_CACHE_TTL_SECONDS = 30 * 24 * 60 * 60

_META_SCIENCE_RE = re.compile(
    r"\b(?:retraction\s+watch|retracted\s+(?:papers?|articles?|publications?|literature|studies)|"
    r"study\s+of\s+retractions?|citation[s]?\s+of\s+retracted|"
    r"bibliometric\s+analysis\s+of\s+retracted|retraction\s+rate|"
    r"paper\s+mills?|research\s+integrity\s+audit|scientific\s+misconduct\s+survey)\b",
    re.IGNORECASE,
)


def _get_cache_ttl_seconds() -> int:
    raw = os.environ.get("MANUSIFT_OPENALEX_CACHE_TTL", "")
    if not raw:
        return DEFAULT_OPENALEX_CACHE_TTL_SECONDS
    try:
        v = int(raw)
    except ValueError:
        return DEFAULT_OPENALEX_CACHE_TTL_SECONDS
    if v < 0:
        return 0
    return v


def _is_cache_entry_stale(
    entry: dict, *, now: float | None = None
) -> bool:
    if now is None:
        now = time.time()
    ts = entry.get("ts")
    if ts is None:
        return True
    ttl = _get_cache_ttl_seconds()
    if ttl == 0:
        return True
    return (now - ts) > ttl


def _extract_dois(
    text: str,
    *,
    own_dois: set[str] | None = None,
    require_references_section: bool = False,
) -> list[str]:
    """Return deduped, normalized DOIs from the References section only,
    excluding the paper's own DOI(s)."""
    section, found_heading = _slice_references_section(text)
    if require_references_section and not found_heading:
        return []
    exclude = own_dois or set()
    out: list[str] = []
    seen: set[str] = set()
    for ref in _extract_references(section, slice_section=False):
        for m in _DOI_RE.finditer(ref):
            doi = _normalize_doi(m.group(0))
            if not doi or doi in seen or doi in exclude:
                continue
            seen.add(doi)
            out.append(doi)
            if len(out) >= _MAX_DOIS_PER_DOC:
                return out
    return out


def _cache_path(settings: Settings) -> Path:
    from ..config import resolve_cache_dir as cache_dir

    return cache_dir(settings) / "openalex_cache.json"


def _load_cache(settings: Settings) -> dict[str, dict]:
    path = _cache_path(settings)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(
    settings: Settings, cache: dict[str, dict]
) -> None:
    path = _cache_path(settings)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _parse_year(val: Any) -> int | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    m_pdf = re.match(r"^(?:D:)?((?:19|20)\d{2})(?:\d{2,10})?", s)
    if m_pdf:
        return int(m_pdf.group(1))
    m = re.search(r"\b((?:19|20)\d{2})\b", s)
    if m:
        return int(m.group(1))
    return None


def _parse_iso_or_us_date(val: Any) -> datetime | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    # Strip time portion if present.
    s_date = s.split("T", 1)[0].split(" ", 1)[0]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%d/%m/%Y", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(s_date, fmt)
        except ValueError:
            continue
    return None


def _extract_citing_paper_year(doc: ParsedDoc) -> int | None:
    """Best-effort publication/creation year of the citing manuscript."""
    meta = doc.metadata or {}
    for key in ("creationDate", "creationdate", "CreationDate", "modDate", "moddate", "ModDate"):
        yr = _parse_year(meta.get(key))
        if yr and 1950 <= yr <= datetime.now().year + 1:
            return yr
    page0 = "\n".join(
        getattr(b, "text", "") for b in doc.text_blocks if getattr(b, "page", 0) == 0
    )
    m = re.search(
        r"(?:published|accepted|©|copyright)\s*[:\s]*(?:[A-Za-z]+\s+\d{1,2},?\s*)?((?:19|20)\d{2})",
        page0,
        re.IGNORECASE,
    )
    if m:
        return int(m.group(1))
    return None


def _is_meta_science_paper(doc: ParsedDoc) -> bool:
    """Detect whether the citing paper itself studies retractions/paper mills."""
    head = "\n".join(
        getattr(b, "text", "") for b in doc.text_blocks if getattr(b, "page", 0) <= 1
    )[:4000]
    title = str((doc.metadata or {}).get("title") or (doc.metadata or {}).get("Title") or "")
    return bool(_META_SCIENCE_RE.search(title + "\n" + head))


def _resolve_rw_db_path(settings: Settings) -> Path | None:
    """Locate an optional offline Retraction Watch index file."""
    env_path = os.environ.get("MANUSIFT_RETRACTION_WATCH_DB", "").strip()
    if env_path:
        from ..path_utils import existing_file_path

        p = existing_file_path(env_path)
        if p is not None:
            return p
    search_dirs: list[Path] = []
    if settings.cache_dir is not None:
        search_dirs.append(settings.cache_dir)
        search_dirs.append(settings.cache_dir.parent)
    ws = settings.workspace_dir
    if ws not in search_dirs:
        search_dirs.append(ws)
    for d in search_dirs:
        for fname in (
            "retraction_watch.json",
            "retraction_watch.csv",
            "retraction_watch.sqlite",
            "retraction_watch.db",
        ):
            cand = d / fname
            if cand.is_file():
                return cand
    return None


def _lookup_retraction_watch(
    db_path: Path, dois: list[str]
) -> dict[str, dict[str, Any]]:
    """Query a local Retraction Watch JSON, CSV, or SQLite database for ``dois``."""
    target = {d.lower() for d in dois if d}
    if not target:
        return {}
    ext = db_path.suffix.lower()
    hits: dict[str, dict[str, Any]] = {}

    def _norm_record(rec: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        low_map = {str(k).lower(): v for k, v in rec.items()}
        raw_doi = (
            low_map.get("originalpaperdoi")
            or low_map.get("original_paper_doi")
            or low_map.get("doi")
            or ""
        )
        doi = _normalize_doi(str(raw_doi))
        return doi, {
            "doi": doi,
            "title": str(low_map.get("title") or "").strip(),
            "retraction_date": str(
                low_map.get("retractiondate") or low_map.get("retraction_date") or ""
            ).strip(),
            "reason": str(low_map.get("reason") or "").strip(),
            "retraction_nature": str(
                low_map.get("retractionnature") or low_map.get("retraction_nature") or "Retraction"
            ).strip(),
            "source": "retraction_watch_local",
        }

    try:
        if ext == ".json":
            data = json.loads(db_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    norm_k = _normalize_doi(str(k))
                    if norm_k in target:
                        if isinstance(v, dict):
                            _, rec = _norm_record({**v, "doi": norm_k})
                        else:
                            rec = {"doi": norm_k, "title": str(v or ""), "retraction_date": "", "reason": "", "retraction_nature": "Retraction", "source": "retraction_watch_local"}
                        hits[norm_k] = rec
            elif isinstance(data, list):
                for row in data:
                    if not isinstance(row, dict):
                        continue
                    doi, rec = _norm_record(row)
                    if doi and doi in target:
                        hits[doi] = rec
        elif ext == ".csv":
            with db_path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    doi, rec = _norm_record(row)
                    if doi and doi in target:
                        hits[doi] = rec
        elif ext in (".sqlite", ".db"):
            conn = sqlite3.connect(str(db_path))
            try:
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                tables = [
                    r[0]
                    for r in cur.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                ]
                for tbl in tables:
                    cols = [
                        r[1]
                        for r in cur.execute(f'PRAGMA table_info("{tbl}")').fetchall()
                    ]
                    doi_col = next(
                        (
                            c
                            for c in cols
                            if c.lower() in ("originalpaperdoi", "original_paper_doi", "doi")
                        ),
                        None,
                    )
                    if not doi_col:
                        continue
                    placeholders = ",".join("?" for _ in target)
                    rows = cur.execute(
                        f'SELECT * FROM "{tbl}" WHERE LOWER("{doi_col}") IN ({placeholders})',
                        tuple(target),
                    ).fetchall()
                    for row in rows:
                        doi, rec = _norm_record(dict(row))
                        if doi and doi in target:
                            hits[doi] = rec
                    if hits:
                        break
            finally:
                conn.close()
    except Exception:  # noqa: BLE001
        return {}
    return hits


@remote_call("openalex", max_attempts=2, multiplier=1.0)
def _query_openalex(
    doi: str,
    settings: Settings,
    client: httpx.Client | None = None,
) -> dict | None:
    """Hit ``api.openalex.org/works/doi:<doi>``.

    Returns the work dict on 200, ``{"not_found": True}`` on 404.
    Propagates ``httpx.TransportError`` and ``RemoteServiceError`` so
    ``@remote_call`` can retry transient failures.
    """
    headers = {"User-Agent": "ManuSift/0.1 (cited retraction check)"}
    import httpx

    params: dict[str, Any] = {}
    if settings.crossref_email:
        params["mailto"] = settings.crossref_email
    own = False
    try:
        if client is None:
            try:
                client = httpx.Client(timeout=5.0)
            except ImportError:
                client = httpx.Client(timeout=5.0, trust_env=False)
            own = True
        resp = client.get(
            f"https://api.openalex.org/works/doi:{doi}",
            params=params,
            headers=headers,
        )
        if resp.status_code == 404:
            return {"not_found": True}
        if resp.status_code != 200:
            raise classify_status(resp.status_code)(
                f"OpenAlex {resp.status_code} for doi:{doi}"
            )
        return resp.json()
    except httpx.TransportError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise RemoteServiceError(f"OpenAlex error for doi:{doi}: {exc}") from exc
    finally:
        if own and client is not None:
            client.close()


@remote_call("openalex", max_attempts=2, multiplier=1.0)
def _query_openalex_batch(
    dois: list[str],
    settings: Settings,
    client: httpx.Client | None = None,
) -> dict[str, dict]:
    """Batch-query up to 40 DOIs in one OpenAlex call via ``filter=doi:a|b|c``.

    Returns a mapping ``{normalized_doi: work_dict_or_not_found}``.
    """
    import httpx

    if not dois:
        return {}
    headers = {"User-Agent": "ManuSift/0.1 (cited retraction check)"}
    params: dict[str, Any] = {
        "filter": "doi:" + "|".join(dois),
        "per-page": len(dois),
        "select": "id,doi,title,is_retracted,publication_year",
    }
    if settings.crossref_email:
        params["mailto"] = settings.crossref_email
    own = False
    try:
        if client is None:
            try:
                client = httpx.Client(timeout=8.0)
            except ImportError:
                client = httpx.Client(timeout=8.0, trust_env=False)
            own = True
        resp = client.get(
            "https://api.openalex.org/works",
            params=params,
            headers=headers,
        )
        if resp.status_code != 200:
            raise classify_status(resp.status_code)(
                f"OpenAlex batch {resp.status_code} ({len(dois)} DOIs)"
            )
        body = resp.json()
        results = body.get("results") or []
        out: dict[str, dict] = {}
        for work in results:
            if not isinstance(work, dict):
                continue
            w_doi = _normalize_doi(str(work.get("doi") or ""))
            if w_doi:
                out[w_doi] = work
        for doi in dois:
            if doi not in out:
                out[doi] = {"not_found": True}
        return out
    except httpx.TransportError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise RemoteServiceError(f"OpenAlex batch error: {exc}") from exc
    finally:
        if own and client is not None:
            client.close()


class CitedRetractionDetector:
    """Flags references whose DOI resolves to a retracted work via local
    Retraction Watch index and/or OpenAlex batch queries."""

    name = NAME

    def run(
        self, doc: ParsedDoc, settings: Settings | None = None
    ) -> DetectorResult:
        t0 = time.time()
        settings = settings or get_settings()

        rw_db = _resolve_rw_db_path(settings)
        if not settings.openalex_enabled and rw_db is None:
            return DetectorResult(
                detector=self.name,
                ok=True,
                findings=[],
                duration_ms=int((time.time() - t0) * 1000),
            )

        text = "\n".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        own_dois = _extract_own_dois(doc)
        dois = _extract_dois(text, own_dois=own_dois)
        if not dois:
            return DetectorResult(
                detector=self.name,
                ok=True,
                findings=[],
                duration_ms=int((time.time() - t0) * 1000),
            )

        citing_year = _extract_citing_paper_year(doc)
        meta_science = _is_meta_science_paper(doc)
        findings: list[Finding] = []
        resolved_by_rw: set[str] = set()

        # 1. Optional offline Retraction Watch local index lookup.
        if rw_db is not None:
            rw_hits = _lookup_retraction_watch(rw_db, dois)
            for doi, rec in rw_hits.items():
                resolved_by_rw.add(doi)
                retr_date = _parse_iso_or_us_date(rec.get("retraction_date"))
                retr_year = retr_date.year if retr_date else _parse_year(rec.get("retraction_date"))
                gap_years = (
                    (citing_year - retr_year)
                    if (citing_year is not None and retr_year is not None)
                    else None
                )
                if meta_science:
                    severity = "info"
                elif gap_years is not None and gap_years < 0:
                    # Cited before the work was retracted.
                    severity = "info"
                elif gap_years is not None and gap_years == 0:
                    severity = "medium"
                else:
                    severity = "high"

                title = rec.get("title", "")
                reason = rec.get("reason", "")
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=severity,
                        title=f"Reference cites a retracted work (DOI {doi})",
                        evidence=(
                            f"Local Retraction Watch index matches doi:{doi}"
                            + (f" ('{title[:80]}')" if title else "")
                            + (f", retracted {rec['retraction_date']}" if rec.get("retraction_date") else "")
                            + (f", reason: {reason[:120]}" if reason else "")
                            + (
                                " [downgraded: meta-science / retraction-analysis context]"
                                if meta_science
                                else (
                                    f" [downgraded: cited {abs(gap_years)} year(s) before retraction]"
                                    if gap_years is not None and gap_years < 0
                                    else ""
                                )
                            )
                            + "."
                        ),
                        location="references",
                        raw={
                            "doi": doi,
                            "source": "retraction_watch_local",
                            "retraction_date": rec.get("retraction_date", ""),
                            "reason": reason,
                            "citing_year": citing_year,
                            "retraction_year": retr_year,
                            "post_retraction_gap_years": gap_years,
                            "meta_science_context": meta_science,
                        },
                    )
                )

        # 2. Optional online OpenAlex batch lookup for remaining DOIs.
        remaining_dois = [d for d in dois if d not in resolved_by_rw]
        if settings.openalex_enabled and remaining_dois:
            cache = _load_cache(settings)
            cache_dirty = False
            to_fetch: list[str] = []
            resolved_items: dict[str, tuple[dict, bool]] = {}

            for doi in remaining_dois:
                entry = cache.get(doi)
                if (
                    isinstance(entry, dict)
                    and entry.get("item") is not None
                    and not _is_cache_entry_stale(entry)
                ):
                    resolved_items[doi] = (entry["item"], True)
                else:
                    to_fetch.append(doi)

            network_errors: list[str] = []
            for start in range(0, len(to_fetch), _OPENALEX_BATCH_SIZE):
                batch = to_fetch[start : start + _OPENALEX_BATCH_SIZE]
                try:
                    batch_res = _query_openalex_batch(batch, settings)
                except Exception as exc:  # noqa: BLE001 — catches RemoteServiceError, httpx.HTTPError
                    # Do NOT crash and do NOT cache transient errors or None.
                    network_errors.append(str(exc))
                    continue
                now_ts = time.time()
                for doi in batch:
                    item = batch_res.get(doi)
                    if item is not None:
                        cache[doi] = {"item": item, "ts": now_ts}
                        cache_dirty = True
                        resolved_items[doi] = (item, False)

            if cache_dirty:
                _save_cache(settings, cache)

            for doi in remaining_dois:
                if doi not in resolved_items:
                    continue
                item, cache_hit = resolved_items[doi]
                if not item or item.get("not_found") or not item.get("is_retracted"):
                    continue
                title = (item.get("title") or "").strip()
                severity = "info" if meta_science else "high"
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=severity,
                        title=f"Reference cites a retracted work (DOI {doi})",
                        evidence=(
                            f"OpenAlex reports is_retracted=true for doi:{doi}"
                            + (f" ('{title[:80]}')." if title else ".")
                            + (
                                " [downgraded: meta-science / retraction-analysis context]"
                                if meta_science
                                else " The paper builds on work that has been formally retracted; verify whether the citation is load-bearing."
                            )
                        ),
                        location="references",
                        raw={
                            "doi": doi,
                            "openalex_title": title,
                            "openalex_id": item.get("id", ""),
                            "cache_hit": cache_hit,
                            "meta_science_context": meta_science,
                        },
                    )
                )

            if network_errors:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title="Some cited DOIs could not be checked against OpenAlex",
                        evidence=(
                            f"OpenAlex lookup failed for {len(network_errors)} batch(es): "
                            f"{network_errors[0][:200]}. Transient network errors are not "
                            "cached and do not indicate misconduct."
                        ),
                        location="references",
                        raw={
                            "kind": "network_error",
                            "failed_batches": len(network_errors),
                            "error": network_errors[0][:300],
                        },
                    )
                )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            duration_ms=int((time.time() - t0) * 1000),
        )
