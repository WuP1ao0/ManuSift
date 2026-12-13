"""Retraction-notice enrichment for s3_clinical_epi positives.

For each positive in shard_positives.json, best-effort fetch the retraction
notice text/evidence from Crossref, EuropePMC (search + PMC full-text XML),
and preserve RW metadata (notice_doi, PubPeer URLs in rw_notes/rw_urls,
retraction date/reasons). Writes ../shard_notices.json.

Reads only: ../shard_positives.json, shared shard_lib (read-only import).
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import shard_lib as sl  # noqa: E402

SHARD_DIR = Path(__file__).resolve().parents[1]
POS_PATH = SHARD_DIR / "shard_positives.json"
OUT_PATH = SHARD_DIR / "shard_notices.json"
CACHE_DIR = SHARD_DIR / "http_cache"


def strip_jats(text: str) -> str:
    if not text:
        return ""
    t = re.sub(r"</?(jats|italic|bold|sup|sub|xref)[^>]*>", " ", text, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def pubpeer_url(pos: dict) -> str | None:
    for field in ("rw_notes", "rw_urls"):
        v = pos.get(field) or ""
        m = re.search(r"https://pubpeer\.com/\S+", v)
        if m:
            return m.group(0).rstrip(").,;")
        m = re.search(r"https?://\S*pubpeer\S*", v)
        if m:
            return m.group(0).rstrip(").,;")
    return None


def epmc_search(client, query: str):
    url = (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query="
        + quote(query)
        + "&format=json&pageSize=5&resultType=core"
    )
    data = sl.cached_get_json(client, url, CACHE_DIR, retries=1) or {}
    return ((data.get("resultList") or {}).get("result") or [])


def fetch_pmc_text(client, pmcid: str | None) -> str:
    if not pmcid:
        return ""
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/fullTextXML"
    try:
        r = client.get(url, timeout=20.0)
        if r.status_code != 200 or len(r.content) < 300:
            return ""
        text = strip_jats(r.content.decode("utf-8", "ignore"))
        return text[:6000]
    except Exception:
        return ""


def enrich_one(pos: dict) -> dict:
    doi = pos["doi"]
    notice_doi = sl.norm_doi(pos.get("notice_doi")) or doi
    rec: dict = {
        "doi": doi,
        "notice_doi": notice_doi,
        "notice_doi_same_as_article": notice_doi == doi,
        "title": pos.get("title") or "",
        "journal": pos.get("journal") or "",
        "pmcid": pos.get("pmcid"),
        "rw_retraction_date": pos.get("rw_retraction_date"),
        "rw_reason_all": pos.get("rw_reason_all"),
        "rw_notes": pos.get("rw_notes"),
        "rw_urls": pos.get("rw_urls"),
        "pubpeer_url": pubpeer_url(pos),
        "crossref": None,
        "europepmc_hits": [],
        "notice_text": "",
        "notice_text_source": None,
        "evidence_urls": [],
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    with sl.make_client(20.0) as client:
        # 1) Crossref record for the notice DOI (or the article DOI itself)
        try:
            cr_url = f"https://api.crossref.org/works/{quote(notice_doi, safe='')}"
            cr = sl.cached_get_json(client, cr_url, CACHE_DIR, retries=1) or {}
            msg = cr.get("message") or {}
            if msg:
                rec["crossref"] = {
                    "title": (msg.get("title") or [""])[0],
                    "abstract": strip_jats(msg.get("abstract") or "")[:4000],
                    "url": msg.get("URL"),
                    "relation": msg.get("relation") or {},
                    "publisher": msg.get("publisher"),
                    "published": ((msg.get("published") or {}).get("date-parts") or [[None]])[0],
                    "links": [l.get("URL") for l in (msg.get("link") or []) if l.get("URL")],
                }
        except Exception:
            pass

        # 2) EuropePMC: exact notice DOI, then retraction notices mentioning the DOI
        hits: list[dict] = []
        seen_ids: set[str] = set()
        queries = [f'DOI:"{notice_doi}"']
        if notice_doi != doi:
            queries.append(f'EXT_ID:"{notice_doi}"')
        queries.append(f'"Retraction" AND "{doi}"')
        for q in queries:
            if len(hits) >= 5:
                break
            for h in epmc_search(client, q):
                key = h.get("id") or h.get("doi") or ""
                if not key or key in seen_ids:
                    continue
                seen_ids.add(key)
                hits.append({
                    "id": h.get("id"),
                    "pmcid": h.get("pmcid"),
                    "doi": h.get("doi"),
                    "title": h.get("title"),
                    "abstractText": strip_jats(h.get("abstractText") or "")[:4000],
                    "authorString": h.get("authorString"),
                    "journalTitle": ((h.get("journalInfo") or {}).get("journal") or {}).get("title"),
                    "pubYear": h.get("pubYear"),
                    "url": f"https://europepmc.org/article/{h.get('source') or 'MED'}/{h.get('id')}" if h.get("id") else None,
                })
        rec["europepmc_hits"] = hits

        # 3) Notice full text: prefer an EuropePMC hit that looks like a notice
        #    (different pmcid/doi from the article, or title mentions retraction)
        notice_pmcid = None
        for h in hits:
            t = (h.get("title") or "").lower()
            if ("retract" in t or "withdraw" in t or "expression of concern" in t) and h.get("pmcid"):
                notice_pmcid = h["pmcid"]
                if h.get("abstractText") and not rec["notice_text"]:
                    rec["notice_text"] = h["abstractText"]
                    rec["notice_text_source"] = "europepmc_abstract"
                break
        if notice_pmcid and notice_pmcid != pos.get("pmcid"):
            txt = fetch_pmc_text(client, notice_pmcid)
            if txt:
                rec["notice_text"] = txt
                rec["notice_text_source"] = f"europepmc_pmc_xml:{notice_pmcid}"
        if not rec["notice_text"] and rec["crossref"] and rec["crossref"].get("abstract"):
            rec["notice_text"] = rec["crossref"]["abstract"]
            rec["notice_text_source"] = "crossref_abstract"
        if not rec["notice_text"]:
            for h in hits:
                if h.get("abstractText"):
                    rec["notice_text"] = h["abstractText"]
                    rec["notice_text_source"] = "europepmc_abstract"
                    break

    urls: list[str] = []
    if rec.get("pubpeer_url"):
        urls.append(rec["pubpeer_url"])
    if rec["crossref"] and rec["crossref"].get("url"):
        urls.append(rec["crossref"]["url"])
    urls += rec["crossref"]["links"] if rec["crossref"] else []
    urls += [h["url"] for h in hits if h.get("url")]
    rec["evidence_urls"] = sorted(set(urls))
    rec["has_notice_text"] = bool(rec["notice_text"])
    return rec


def main() -> int:
    data = json.loads(POS_PATH.read_text(encoding="utf-8"))
    positives = data.get("positives", [])
    print(f"Enriching notices for {len(positives)} positives...", flush=True)
    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(enrich_one, p): p["doi"] for p in positives}
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            try:
                results.append(fut.result())
            except Exception as e:  # keep alignment even on failure
                results.append({"doi": futs[fut], "error": str(e), "has_notice_text": False})
            if done % 20 == 0 or done == len(positives):
                print(f"  notices {done}/{len(positives)} "
                      f"with_text={sum(1 for r in results if r.get('has_notice_text'))}", flush=True)
    order = {p["doi"]: i for i, p in enumerate(positives)}
    results.sort(key=lambda r: order.get(r.get("doi", ""), 9999))
    OUT_PATH.write_text(json.dumps({
        "shard": "s3_clinical_epi",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "positive_count": len(positives),
        "with_notice_text": sum(1 for r in results if r.get("has_notice_text")),
        "with_pubpeer_url": sum(1 for r in results if r.get("pubpeer_url")),
        "with_europepmc_hit": sum(1 for r in results if r.get("europepmc_hits")),
        "notices": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {OUT_PATH}: {len(results)} records, "
          f"{sum(1 for r in results if r.get('has_notice_text'))} with notice text.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
