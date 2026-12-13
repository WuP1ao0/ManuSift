"""Pair each selected clean positive with a same-journal hard negative (OpenAlex).

Match: same journal source id, publication_year in [y-1, y+1], is_retracted:false,
open_access.is_oa:true, type:article. Rank by PDF promise, then prefer clean
download with page-count morphology closest to the positive (log-ratio < 0.35
preferred). Positives are processed in parallel (6 workers); negative DOIs are
deduplicated afterwards (first/best pair wins, morphology log-ratio tiebreak).

Companion (SI/Source Data) fetching for negatives is intentionally deferred
(recorded as []) to keep pairing within time budget — see PILOT_REPORT.

Output: manifests/pairs.json (+ manifests/selected_positives.json)
"""
from __future__ import annotations

import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import httpx  # noqa: E402
from common import DATA, MANIFESTS, get_json, load_cache_json, read_json, slug, write_json  # noqa: E402
from importlib import import_module
m02 = import_module("02_download_hygiene")

RAW = DATA / "raw_pdfs"
CLEAN = DATA / "clean_pdfs"
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def lock_for(doi: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(doi, threading.Lock())


def oa_search(source_id: str, year: int, per_page: int = 25) -> list[dict]:
    sid = source_id.rstrip("/").split("/")[-1]
    filt = (f"is_retracted:false,open_access.is_oa:true,type:article,"
            f"publication_year:{year-1}-{year+1},primary_location.source.id:{sid}")
    params = {"filter": filt, "per-page": per_page, "page": 1,
              "select": "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,primary_location",
              "mailto": "benchmark@manusift.example"}
    url = str(httpx.URL("https://api.openalex.org/works", params=params))
    page = load_cache_json(url) or None
    if page is None:
        try:
            page = get_json(url)
        except Exception:
            return []
    return page.get("results") or []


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


def try_negative(w: dict) -> tuple[dict | None, str | None]:
    """Download+audit one candidate negative; return (audit, doi) if clean."""
    doi = clean_doi(w)
    if not doi:
        return None, None
    with lock_for(doi):
        dest = RAW / f"NEG__{slug(doi)}.pdf"
        # Direct OA pdf_urls only (fast path); Europe PMC backend if PMCID.
        urls: list[str] = []
        pmcid = (w.get("ids") or {}).get("pmcid") or ""
        import re as _re
        _m = _re.search(r"(PMC\d+)", str(pmcid), _re.I)
        if _m:
            urls.append(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={_m.group(1)}&blobtype=pdf")
        for loc in w.get("locations") or []:
            u = loc.get("pdf_url") or ""
            if u and u not in urls:
                urls.append(u)
        ok = False
        for url in urls[:2]:
            ok, _ = m02.try_download(url, dest, timeout=25.0, retries=1)
            if ok:
                break
        if not ok:
            return None, doi
        audit = m02.audit_pdf(dest)
        audit["doi"] = doi
        audit["raw_path"] = str(dest)
        if not audit.get("clean"):
            return None, doi
        return audit, doi


def process_positive(idx: int, pos: dict, cand: dict, used_dois: set) -> dict:
    src = cand.get("journal_source_id") or ""
    year = cand.get("publication_year") or 2020
    pos_pages = pos.get("page_count") or 0
    results = oa_search(src, int(year)) if src else []
    results = [w for w in results if clean_doi(w) and clean_doi(w) not in used_dois]
    results.sort(key=lambda w: -promise(w))
    strong = [w for w in results if promise(w) >= 4]
    results = strong[:2]
    best_ratio, best_audit, chosen = 1e9, None, None
    tried = 0
    for w in results:
        tried += 1
        audit, doi = try_negative(w)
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
            "domain": cand["pilot_domain"], "modality": pos.get("modality"),
            "candidates_tried": tried}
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
        best_audit["companion_files"] = []  # deferred by design (see docstring)
        audit_out = best_audit
    else:
        pair["note"] = "no clean same-journal negative found"
    return {"pair": pair, "audit": audit_out}


def main() -> int:
    dl = read_json(MANIFESTS / "download_hygiene.json", {"records": []})
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    positives_all = [r for r in dl["records"] if r.get("clean") and r.get("doi") in cands]
    target_n = int(sys.argv[1]) if len(sys.argv) > 1 else 56
    cells: dict = {}
    for r in positives_all:
        cells.setdefault((r.get("domain"), r.get("modality")), []).append(r)
    for lst in cells.values():
        lst.sort(key=lambda r: (-(r.get("pdf_promise") or 0), r["doi"]))
    positives, keys = [], sorted(cells)
    while len(positives) < target_n and any(cells[k] for k in keys):
        for k in keys:
            if cells[k] and len(positives) < target_n:
                positives.append(cells[k].pop(0))
    write_json(MANIFESTS / "selected_positives.json",
               {"target": target_n, "n_selected": len(positives),
                "dois": [p["doi"] for p in positives],
                "by_cell": {f"{k[0]}|{k[1]}": sum(1 for p in positives if (p.get("domain"), p.get("modality")) == k) for k in keys}})
    used = {p["doi"] for p in positives}
    print(f"[pair] clean={len(positives_all)} selected={len(positives)}", flush=True)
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
            if done % 10 == 0:
                print(f"[pair] {done}/{len(positives)}", flush=True)
    # dedupe negative DOIs: keep smallest page_log_ratio per negative doi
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
            pair = {**pair, "negative_doi": None, "note": "negative_doi_deduped_to_better_pair",
                    "deduped_negative_doi": nd}
            audit = None
        pairs.append(pair)
        if audit and nd:
            audits[nd] = audit
    write_json(MANIFESTS / "pairs.json", {"pairs": pairs, "negative_audits": audits})
    paired = sum(1 for p in pairs if p.get("negative_doi"))
    print(f"[pair] paired {paired}/{len(pairs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
