"""Retraction-notice enrichment for all 110 s4 positives -> shard_notices.json.
Sources (legal public APIs, cached in shard http_cache): Crossref works
(notice DOI + paper DOI relation), EuropePMC search, OpenAlex singleton,
plus pool RetractionWatch metadata (notice_doi, rw_urls, PubPeer link).
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

SHARD = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
SCRIPTS = Path(r"D:\ManuSift\benchmarks\bench_500\scripts")
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

CACHE_DIR = SHARD / "http_cache"


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def first_title(msg: dict | None) -> str:
    if not msg:
        return ""
    t = msg.get("title") or []
    return t[0] if t else ""


def cr_date(msg: dict | None) -> str:
    if not msg:
        return ""
    for key in ("published", "published-print", "published-online", "created"):
        dp = ((msg.get(key) or {}).get("date-parts") or [[None]])[0]
        parts = [str(x) for x in dp if x is not None]
        if parts:
            return "-".join(parts)
    return ""


def fetch_one(rec: dict, pool_by_doi: dict) -> dict:
    doi = rec["doi"]
    cand = pool_by_doi.get(doi) or {}
    notice_doi = rec.get("notice_doi") or cand.get("notice_doi") or ""
    rw_urls_raw = rec.get("rw_urls") or cand.get("rw_urls") or ""
    rw_urls = [u.strip() for u in re.split(r"[;\s]+", rw_urls_raw) if u.startswith("http")]
    rw_notes = rec.get("rw_notes") or cand.get("rw_notes") or ""
    m = re.search(r"https://pubpeer\.com/[^\s;]+", rw_notes)
    pubpeer = m.group(0) if m else ""

    out_sources: dict = {}
    notice_title = ""
    notice_url = ""
    notice_date = ""
    evidence: list[str] = []

    def add_ev(u):
        if u and u.startswith("http") and u not in evidence:
            evidence.append(u)

    with sl.make_client(15.0) as client:
        # Crossref: the paper itself (relation may point to retraction notice)
        cr_pos = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(doi, safe='')}", CACHE_DIR, retries=1)
        cr_pos_msg = (cr_pos or {}).get("message") if isinstance(cr_pos, dict) else None
        relation = {}
        if cr_pos_msg:
            rel = cr_pos_msg.get("relation") or {}
            relation = {k: [ (x.get("id") or "") + "|" + (x.get("id-type") or "") for x in v if isinstance(x, dict)] for k, v in rel.items()}
            add_ev(cr_pos_msg.get("URL"))
        out_sources["crossref_work"] = {"url": (cr_pos_msg or {}).get("URL") or "", "relation": relation, "title": first_title(cr_pos_msg)}
        # Crossref: notice DOI
        if notice_doi:
            cr_n = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(notice_doi, safe='')}", CACHE_DIR, retries=1)
            cr_n_msg = (cr_n or {}).get("message") if isinstance(cr_n, dict) else None
            if cr_n_msg:
                notice_title = first_title(cr_n_msg)
                notice_url = cr_n_msg.get("URL") or ""
                notice_date = cr_date(cr_n_msg)
                add_ev(notice_url)
            out_sources["crossref_notice"] = {"found": bool(cr_n_msg), "title": notice_title, "url": notice_url, "date": notice_date}
            # OpenAlex singleton for notice
            oa_n = sl.cached_get_json(client, f"https://api.openalex.org/works/doi:{notice_doi}", CACHE_DIR, retries=1)
            if oa_n and oa_n.get("id"):
                out_sources["openalex_notice"] = {"id": oa_n.get("id"), "title": oa_n.get("title") or "", "doi": oa_n.get("doi") or ""}
                if not notice_title:
                    notice_title = oa_n.get("title") or ""
            else:
                out_sources["openalex_notice"] = {"found": False}
        else:
            out_sources["crossref_notice"] = {"found": False}
            out_sources["openalex_notice"] = {"found": False}
        # EuropePMC search by notice DOI else paper DOI
        qdoi = notice_doi or doi
        ep = sl.cached_get_json(client, f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={quote('DOI:' + chr(34) + qdoi + chr(34), safe='')}&format=json&resultType=core&pageSize=1", CACHE_DIR, retries=1)
        results = (((ep or {}).get("resultList") or {}).get("result") or []) if isinstance(ep, dict) else []
        if results:
            r0 = results[0]
            ft_urls = [ft.get("url") for ft in ((r0.get("fullTextUrlList") or {}).get("fullTextUrl") or []) if ft.get("url")]
            ep_entry = {
                "id": r0.get("id") or "", "source": r0.get("source") or "",
                "pmid": r0.get("pmid") or "", "pmcid": r0.get("pmcid") or "",
                "title": r0.get("title") or "", "doi": r0.get("doi") or "",
                "fulltext_urls": ft_urls,
            }
            out_sources["europepmc"] = ep_entry
            if r0.get("source") and r0.get("id"):
                ep_url = f"https://europepmc.org/article/{r0['source']}/{r0['id']}"
                add_ev(ep_url)
                if not notice_url:
                    notice_url = ep_url
            if not notice_title:
                notice_title = r0.get("title") or ""
            for u in ft_urls:
                add_ev(u)
        else:
            out_sources["europepmc"] = {"found": False}
    for u in rw_urls:
        add_ev(u)
    if pubpeer:
        add_ev(pubpeer)
    return {
        "doi": doi,
        "modality": rec.get("modality") or "",
        "title": rec.get("title") or "",
        "journal": rec.get("journal") or "",
        "year": rec.get("year"),
        "notice_doi": notice_doi or None,
        "notice_title": notice_title,
        "notice_url": notice_url,
        "notice_date": notice_date,
        "notice_sources": out_sources,
        "rw": {
            "retraction_date": rec.get("rw_retraction_date") or cand.get("rw_retraction_date") or "",
            "urls": rw_urls,
            "notes": rw_notes,
            "pubpeer_url": pubpeer,
        },
        "evidence_links": evidence,
    }


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    pool_by_doi = {c["doi"]: c for c in pool["candidates"]}
    positives = load_json(SHARD / "shard_positives.json")["positives"]
    print(f"enriching notices for {len(positives)} positives", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_one, r, pool_by_doi): r["doi"] for r in positives}
        notices = []
        for fut in concurrent.futures.as_completed(futs):
            notices.append(fut.result())
    order = {r["doi"]: i for i, r in enumerate(positives)}
    notices.sort(key=lambda x: order.get(x["doi"], 9999))
    stats = {
        "count": len(notices),
        "with_notice_doi": sum(1 for n in notices if n["notice_doi"]),
        "with_crossref_notice": sum(1 for n in notices if (n["notice_sources"].get("crossref_notice") or {}).get("found")),
        "with_europepmc": sum(1 for n in notices if (n["notice_sources"].get("europepmc") or {}).get("id")),
        "with_rw_urls": sum(1 for n in notices if n["rw"]["urls"]),
        "with_pubpeer": sum(1 for n in notices if n["rw"]["pubpeer_url"]),
        "with_evidence_links": sum(1 for n in notices if n["evidence_links"]),
    }
    doc = {
        "shard": "s4_chem_materials",
        "domain": "chem_materials",
        "count": len(notices),
        "sources": "Crossref works (notice DOI + paper relation), EuropePMC search API, OpenAlex singleton, RetractionWatch pool metadata incl. PubPeer links; HTTP cached in http_cache/",
        "stats": stats,
        "notices": notices,
    }
    out = SHARD / "shard_notices.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    print("NOTICES DONE", json.dumps(stats, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
