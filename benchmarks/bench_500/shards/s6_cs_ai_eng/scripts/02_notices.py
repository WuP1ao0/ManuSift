"""Retraction-notice enrichment for s6_cs_ai_eng positives.

Writes ONLY: shards/s6_cs_ai_eng/shard_notices.json (+ http_cache/notices_cache/)
Sources per positive (merged, longest retract-semantic text wins):
  - Crossref works/{notice_doi} (title/abstract/URL/relations)
  - EuropePMC search core (abstract/PMCID) + fullTextXML for notice PMCID
  - Publisher landing page via doi.org (only if other texts are short)
  - RW fields carried on the positive record + pool candidate lookup
Resumable: existing entries with notice_text >= 600 chars are kept unless --force.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SHARD = "s6_cs_ai_eng"
SDir = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng")
CACHE = SDir / "http_cache" / "notices_cache"
OUT = SDir / "shard_notices.json"
POOL = Path(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s6_cs_ai_eng_pool.json")

RETRACT_RE = re.compile(r"retract|withdraw", re.I)
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
PUBPEER_RE = re.compile(r"https?://pubpeer\.com/[^\s\"'<>)\]]+")
FIG_RE = re.compile(r"((?:Figure|Fig\.|Table|Panel)\s*[0-9A-Za-z\-\.]{0,24}[^.;\n]{0,120})", re.I)


def clean_text(t: str | None) -> str:
    if not t:
        return ""
    t = html.unescape(t)
    t = TAG_RE.sub(" ", t)
    return WS_RE.sub(" ", t).strip()


def cache_key(url: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def get_json(client, url: str, retries: int = 1):
    cpath = cache_key(url)
    if cpath.exists():
        try:
            return json.loads(cpath.read_text(encoding="utf-8"))
        except Exception:
            pass
    for attempt in range(retries + 1):
        try:
            r = client.get(url, timeout=25.0)
            if r.status_code == 200:
                data = r.json()
                cpath.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                return data
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.0 * (attempt + 1))
                continue
            return None
        except Exception:
            time.sleep(0.8 * (attempt + 1))
    return None


def get_text(client, url: str, timeout: float = 25.0) -> str:
    cpath = cache_key(url + "#html")
    if cpath.exists():
        try:
            return json.loads(cpath.read_text(encoding="utf-8")).get("body", "")
        except Exception:
            pass
    try:
        r = client.get(url, timeout=timeout)
        if r.status_code == 200:
            body = r.text
            cpath.write_text(json.dumps({"body": body}, ensure_ascii=False), encoding="utf-8")
            return body
    except Exception:
        pass
    return ""


def crossref_notice(client, ndoi: str):
    data = get_json(client, f"https://api.crossref.org/works/{quote(ndoi, safe='')}")
    if not data:
        return {}
    m = data.get("message") or {}
    title = (m.get("title") or [""])[0]
    abstract = clean_text(m.get("abstract") or "")
    return {
        "notice_title": title,
        "notice_text": abstract,
        "notice_url": m.get("URL") or f"https://doi.org/{ndoi}",
        "relation": m.get("relation") or {},
    }


def epmc_search(client, doi: str):
    url = (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
        f"query=DOI:{quote(chr(34) + doi + chr(34))}&format=json&resultType=core&pageSize=3"
    )
    data = get_json(client, url)
    if not data:
        return {}
    results = (((data.get("resultList") or {}).get("result")) or [])
    if not results:
        return {}
    r = results[0]
    return {
        "title": r.get("title") or "",
        "abstract": clean_text(r.get("abstractText") or ""),
        "pmcid": r.get("pmcid"),
        "doi": r.get("doi"),
    }


def epmc_fulltext(client, pmcid: str | None) -> str:
    if not pmcid:
        return ""
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    body = get_text(client, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/fullTextXML", timeout=35.0)
    return clean_text(body)


def crossref_title_search(client, title: str, doi: str):
    """Find retraction-notice record by original title (fallback when notice_doi unknown)."""
    if not title:
        return {}
    url = (
        "https://api.crossref.org/works?rows=6&select=DOI,title,abstract,relation,URL"
        f"&query.title={quote(title)}"
    )
    data = get_json(client, url)
    results = (((data or {}).get("message") or {}).get("items")) or []
    for it in results:
        it_doi = sl.norm_doi(it.get("DOI"))
        t = (it.get("title") or [""])[0]
        rel_ids = []
        for _k, items in (it.get("relation") or {}).items():
            for x in items or []:
                if x.get("id"):
                    rel_ids.append(sl.norm_doi(x["id"]))
        if sl.norm_doi(doi) in rel_ids or (RETRACT_RE.search(t) and it_doi != sl.norm_doi(doi)):
            return {
                "notice_doi": it_doi,
                "notice_title": t,
                "notice_text": clean_text(it.get("abstract") or ""),
                "notice_url": it.get("URL") or f"https://doi.org/{it_doi}",
            }
    return {}


def publisher_window(client, ndoi: str, doi: str) -> str:
    body = get_text(client, f"https://doi.org/{quote(ndoi, safe='/')}", timeout=25.0)
    if len(body) < 500:
        # Hindawi/Wiley titles often 403 on hindawi.com but resolve via Wiley Online Library
        body = get_text(client, f"https://onlinelibrary.wiley.com/doi/{quote(ndoi, safe='/')}", timeout=25.0)
    if not body:
        return ""
    text = clean_text(body)
    m = RETRACT_RE.search(text)
    if not m:
        return text[:6000] if doi in text or ndoi in text else ""
    start = max(0, m.start() - 500)
    return text[start : start + 9000]


def retract_window(text: str) -> str:
    m = RETRACT_RE.search(text)
    if not m:
        return text
    start = max(0, m.start() - 400)
    return text[start : start + 14000]


def enrich_one(pos: dict, pool_by_doi: dict) -> dict:
    doi = pos["doi"]
    cand = pool_by_doi.get(doi) or {}
    ndoi = pos.get("notice_doi") or cand.get("notice_doi")
    if isinstance(ndoi, list):
        ndoi = ndoi[0] if ndoi else None
    sources: list[str] = []
    texts: list[str] = []
    notice_title = ""
    notice_url = f"https://doi.org/{ndoi}" if ndoi else ""
    notice_pmcid = None

    with sl.make_client(25.0) as client:
        if not ndoi:
            # Pilot seeds carry no notice_doi: look for Crossref update relations on the original DOI
            data = get_json(client, f"https://api.crossref.org/works/{quote(doi, safe='')}")
            rel = ((data or {}).get("message") or {}).get("relation") or {}
            for _rel, items in rel.items():
                for it in items or []:
                    if it.get("id"):
                        ndoi = sl.norm_doi(it["id"])
                        break
                if ndoi:
                    break
            if ndoi:
                sources.append("crossref_original_relation")
        if ndoi:
            cr = crossref_notice(client, ndoi)
            if cr.get("notice_text") or cr.get("notice_title"):
                sources.append("crossref_notice")
                notice_title = cr.get("notice_title") or notice_title
                notice_url = cr.get("notice_url") or notice_url
                if cr.get("notice_text"):
                    texts.append(cr["notice_text"])
            ep = epmc_search(client, ndoi)
            if ep:
                sources.append("europepmc_notice_search")
                notice_pmcid = ep.get("pmcid") or notice_pmcid
                notice_title = notice_title or ep.get("title") or ""
                if ep.get("abstract"):
                    texts.append(ep["abstract"])
                if ep.get("pmcid"):
                    ft = epmc_fulltext(client, ep["pmcid"])
                    if ft:
                        sources.append("europepmc_notice_fulltext")
                        texts.append(retract_window(ft))
        # Original-DOI EuropePMC (abstract often carries retraction statement)
        ep0 = epmc_search(client, doi)
        if ep0 and ep0.get("abstract") and RETRACT_RE.search(ep0["abstract"]):
            sources.append("europepmc_original_abstract")
            texts.append(ep0["abstract"])
        if ep0 and ep0.get("pmcid") and (not ndoi or not texts):
            ft = epmc_fulltext(client, ep0["pmcid"])
            if ft and RETRACT_RE.search(ft):
                sources.append("europepmc_original_fulltext_window")
                texts.append(retract_window(ft))
        # Publisher page only when we still lack a substantive text
        best_len = max((len(t) for t in texts), default=0)
        if ndoi and best_len < 2000:
            pw = publisher_window(client, ndoi, doi)
            if pw:
                sources.append("publisher_landing_window")
                texts.append(pw)
        # Title-search fallback when still short (e.g. Elsevier/Hindawi notices w/o Crossref abstract)
        if max((len(t) for t in texts), default=0) < 600:
            crs = crossref_title_search(client, pos.get("title") or "", doi)
            if crs:
                sources.append("crossref_title_search")
                if crs.get("notice_text"):
                    texts.append(crs["notice_text"])
                if crs.get("notice_title"):
                    notice_title = notice_title or crs["notice_title"]
                if crs.get("notice_doi") and not ndoi:
                    ndoi = crs["notice_doi"]
                    notice_url = crs.get("notice_url") or notice_url
                    pw = publisher_window(client, ndoi, doi)
                    if pw:
                        sources.append("publisher_landing_window_titlesearch")
                        texts.append(pw)

    # Longest text that carries retract/withdraw semantics, else longest overall
    retract_texts = [t for t in texts if RETRACT_RE.search(t)]
    pool_texts = retract_texts or texts
    notice_text = max(pool_texts, key=len)[:15000] if pool_texts else ""

    rw_urls = pos.get("rw_urls") or cand.get("rw_urls") or ""
    rw_notes = pos.get("rw_notes") or cand.get("rw_notes") or ""
    blob = f"{rw_urls}\n{rw_notes}\n{notice_text}"
    pubpeer = sorted({u.rstrip(".,)") for u in PUBPEER_RE.findall(blob)})
    figs: list[str] = []
    for m in FIG_RE.findall(notice_text):
        s = WS_RE.sub(" ", m).strip()
        if s and s not in figs:
            figs.append(s)
        if len(figs) >= 10:
            break

    return {
        "doi": doi,
        "modality": pos.get("modality"),
        "domain": pos.get("domain"),
        "title": pos.get("title") or "",
        "journal": pos.get("journal") or "",
        "year": pos.get("year"),
        "pmcid": pos.get("pmcid"),
        "notice_doi": ndoi,
        "self_notice_doi": bool(ndoi and sl.norm_doi(ndoi) == sl.norm_doi(doi)),
        "notice_title": notice_title,
        "notice_url": notice_url,
        "notice_pmcid": notice_pmcid,
        "notice_text": notice_text,
        "notice_sources": sources,
        "rw_primary_token": pos.get("rw_primary_token") or cand.get("rw_primary_token"),
        "rw_reason_all": pos.get("rw_reason_all") or cand.get("rw_reason_all"),
        "rw_notes": rw_notes or None,
        "rw_urls": rw_urls or None,
        "rw_retraction_date": pos.get("rw_retraction_date") or cand.get("rw_retraction_date"),
        "pubpeer_urls": pubpeer,
        "figure_mentions": figs,
        "source_url": pos.get("source_url") or "",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    pos_doc = json.loads((SDir / "shard_positives.json").read_text(encoding="utf-8"))
    positives = pos_doc.get("positives") or []
    pool = json.loads(POOL.read_text(encoding="utf-8"))
    pool_by_doi = {c["doi"]: c for c in pool.get("candidates") or []}
    for s in pool.get("pilot_seeds") or []:
        pool_by_doi.setdefault(s["doi"], s)

    existing: dict[str, dict] = {}
    if OUT.exists() and not args.force:
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
            recs = old.get("notices") if isinstance(old, dict) else old
            for r in recs or []:
                if len(r.get("notice_text") or "") >= 600:
                    existing[r["doi"]] = r
        except Exception:
            existing = {}

    todo = [p for p in positives if p["doi"] not in existing]
    print(f"positives={len(positives)} cached_good={len(existing)} todo={len(todo)}", flush=True)
    done: dict[str, dict] = dict(existing)
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(enrich_one, p, pool_by_doi): p["doi"] for p in todo}
            n = 0
            for fut in concurrent.futures.as_completed(futs):
                n += 1
                try:
                    rec = fut.result()
                    done[rec["doi"]] = rec
                except Exception as exc:
                    print(f"FAIL {futs[fut]}: {exc}", flush=True)
                if n % 5 == 0 or n == len(todo):
                    print(f"notices {n}/{len(todo)} total={len(done)}", flush=True)

    ordered = [done[p["doi"]] for p in positives if p["doi"] in done]
    out_doc = {
        "shard": SHARD,
        "domain": "cs_ai_eng",
        "count": len(ordered),
        "with_notice_doi": sum(1 for r in ordered if r.get("notice_doi")),
        "with_notice_text": sum(1 for r in ordered if r.get("notice_text")),
        "with_notice_text_ge600": sum(1 for r in ordered if len(r.get("notice_text") or "") >= 600),
        "with_pubpeer": sum(1 for r in ordered if r.get("pubpeer_urls")),
        "with_figure_mentions": sum(1 for r in ordered if r.get("figure_mentions")),
        "short_notice_text_lt600": [r["doi"] for r in ordered if len(r.get("notice_text") or "") < 600],
        "notices": ordered,
    }
    OUT.write_text(json.dumps(out_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"WROTE {OUT} count={out_doc['count']} with_doi={out_doc['with_notice_doi']} "
        f"text={out_doc['with_notice_text']} ge600={out_doc['with_notice_text_ge600']} "
        f"pubpeer={out_doc['with_pubpeer']} figs={out_doc['with_figure_mentions']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
