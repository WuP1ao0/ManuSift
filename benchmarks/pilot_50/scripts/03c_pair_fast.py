"""Fast pairing pass: cached OA searches (1 attempt, 15s), bounded downloads
(streaming 20s deadline), promise>=3 candidates only, max 3 tries/positive.
Writes manifests/pairs.json. (03_pair_negatives.py remains the reference
implementation; this is the time-bounded operational variant.)
"""
from __future__ import annotations

import math
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import httpx  # noqa: E402
from common import DATA, MANIFESTS, http_get, load_cache_json, read_json, slug, write_json  # noqa: E402
from importlib import import_module
m02 = import_module("02_download_hygiene")

RAW = DATA / "raw_pdfs"
CLEAN = DATA / "clean_pdfs"
_LOCKS: dict[str, threading.Lock] = {}
_G = threading.Lock()


def lock_for(doi: str) -> threading.Lock:
    with _G:
        return _LOCKS.setdefault(doi, threading.Lock())


def oa_search_fast(source_id: str, year: int, per_page: int = 25) -> list[dict]:
    sid = source_id.rstrip("/").split("/")[-1]
    filt = (f"is_retracted:false,open_access.is_oa:true,type:article,"
            f"publication_year:{year-1}-{year+1},primary_location.source.id:{sid}")
    params = {"filter": filt, "per-page": per_page, "page": 1,
              "select": "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,primary_location",
              "mailto": "benchmark@manusift.example"}
    url = str(httpx.URL("https://api.openalex.org/works", params=params))
    page = load_cache_json(url)
    if page is None:
        try:
            r = http_get(url, timeout=15.0, retries=1, cache_json=True)
            if r.status_code == 200:
                page = r.json()
        except Exception:
            page = None
    return (page or {}).get("results") or []


def promise(work: dict) -> int:
    score = 0
    for loc in work.get("locations") or []:
        u = (loc.get("pdf_url") or "").lower()
        for pat, s in [("europepmc", 5), ("pmc.ncbi", 5), ("arxiv", 5), ("biorxiv", 4), ("mdpi", 4), ("plos", 4), (".pdf", 3)]:
            if pat in u:
                score = max(score, s)
    if (work.get("ids") or {}).get("pmcid"):
        score = max(score, 5)
    return score


def clean_doi(w: dict) -> str:
    return (w.get("doi") or "").removeprefix("https://doi.org/").lower()


def try_negative(w: dict):
    doi = clean_doi(w)
    if not doi:
        return None, None
    with lock_for(doi):
        dest = RAW / f"NEG__{slug(doi)}.pdf"
        urls: list[str] = []
        pmcid = (w.get("ids") or {}).get("pmcid") or ""
        m = re.search(r"(PMC\d+)", str(pmcid), re.I)
        if m:
            urls.append(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={m.group(1)}&blobtype=pdf")
        for loc in w.get("locations") or []:
            u = loc.get("pdf_url") or ""
            if u and u not in urls:
                urls.append(u)
        ok = dest.exists() and dest.stat().st_size > 5000
        if not ok:
            for url in urls[:2]:
                ok, _ = m02.try_download(url, dest, timeout=20.0, retries=1)
                if ok:
                    break
        if not ok:
            return None, doi
        audit = m02.audit_pdf(dest)
        audit["doi"] = doi
        audit["raw_path"] = str(dest)
        return (audit if audit.get("clean") else None), doi


def process_positive(idx: int, pos: dict, cand: dict, used: set) -> dict:
    src = cand.get("journal_source_id") or ""
    year = cand.get("publication_year") or 2020
    pos_pages = pos.get("page_count") or 0
    results = oa_search_fast(src, int(year)) if src else []
    results = [w for w in results if clean_doi(w) and clean_doi(w) not in used]
    results.sort(key=lambda w: -promise(w))
    results = [w for w in results if promise(w) >= 3][:3]
    best_ratio, best_audit, chosen, tried = 1e9, None, None, 0
    for w in results:
        tried += 1
        audit, _ = try_negative(w)
        if not audit:
            continue
        ratio = abs(math.log(max(1, audit.get("page_count") or 1) / max(1, pos_pages))) if pos_pages else 0.0
        if ratio < best_ratio:
            best_ratio, best_audit, chosen = ratio, audit, w
        if ratio < 0.35:
            break
    pair = {"pair_id": idx, "positive_doi": pos["doi"],
            "negative_doi": clean_doi(chosen) if chosen else None,
            "journal": cand.get("journal"), "journal_source_id": src,
            "positive_year": year, "negative_year": chosen.get("publication_year") if chosen else None,
            "positive_pages": pos_pages, "negative_pages": best_audit.get("page_count") if best_audit else None,
            "page_log_ratio": round(best_ratio, 3) if best_audit else None,
            "domain": cand["pilot_domain"], "modality": pos.get("modality"), "candidates_tried": tried}
    audit_out = None
    if chosen and best_audit:
        doi = clean_doi(chosen)
        clean_dest = CLEAN / f"NEG__{slug(doi)}.pdf"
        raw = RAW / f"NEG__{slug(doi)}.pdf"
        if raw.exists() and not clean_dest.exists():
            clean_dest.write_bytes(raw.read_bytes())
        best_audit["clean_path"] = str(clean_dest)
        best_audit["domain"] = cand["pilot_domain"]
        best_audit["title"] = chosen.get("title") or ""
        best_audit["journal"] = cand.get("journal")
        best_audit["year"] = chosen.get("publication_year")
        best_audit["authors"] = [{"id": (a.get("author") or {}).get("id"),
                                  "orcid": (a.get("author") or {}).get("orcid"),
                                  "name": (a.get("author") or {}).get("display_name")}
                                 for a in (chosen.get("authorships") or [])][:25]
        best_audit["institutions"] = sorted({(inst or {}).get("id") for a in (chosen.get("authorships") or [])
                                             for inst in (a.get("institutions") or []) if inst.get("id")})
        best_audit["companion_files"] = []
        audit_out = best_audit
    else:
        pair["note"] = "no clean same-journal negative found (fast pass)"
    return {"pair": pair, "audit": audit_out}


def main() -> int:
    dl = read_json(MANIFESTS / "download_hygiene.json", {"records": []})
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    sel = read_json(MANIFESTS / "selected_positives.json", None)
    positives_all = [r for r in dl["records"] if r.get("clean") and r.get("doi") in cands]
    if sel and sel.get("dois"):
        by_doi = {p["doi"]: p for p in positives_all}
        positives = [by_doi[d] for d in sel["dois"] if d in by_doi]
    else:
        positives = positives_all
    print(f"[pair-fast] selected={len(positives)}", flush=True)
    used = {p["doi"] for p in positives}
    results: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(process_positive, i, p, cands[p["doi"]], used): i for i, p in enumerate(positives)}
        done = 0
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                results[i] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results[i] = {"pair": {"pair_id": i, "positive_doi": positives[i]["doi"], "negative_doi": None,
                                       "error": f"{type(exc).__name__}: {exc}"}, "audit": None}
            done += 1
            print(f"[pair-fast] {done}/{len(positives)} pos={positives[i]['doi'][:40]} neg={results[i]['pair'].get('negative_doi')}", flush=True)
    best_for_neg: dict[str, int] = {}
    for i in sorted(results):
        nd = results[i]["pair"].get("negative_doi")
        if not nd:
            continue
        cur = best_for_neg.get(nd)
        if cur is None or (results[i]["pair"].get("page_log_ratio") or 9) < (results[cur]["pair"].get("page_log_ratio") or 9):
            best_for_neg[nd] = i
    pairs, audits = [], {}
    for i in sorted(results):
        pair, audit = results[i]["pair"], results[i]["audit"]
        nd = pair.get("negative_doi")
        if nd and best_for_neg.get(nd) != i:
            pair = {**pair, "negative_doi": None, "note": "negative_doi_deduped_to_better_pair", "deduped_negative_doi": nd}
            audit = None
        pairs.append(pair)
        if audit and nd:
            audits[nd] = audit
    write_json(MANIFESTS / "pairs.json", {"pairs": pairs, "negative_audits": audits})
    print(f"[pair-fast] paired {sum(1 for p in pairs if p.get('negative_doi'))}/{len(pairs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
