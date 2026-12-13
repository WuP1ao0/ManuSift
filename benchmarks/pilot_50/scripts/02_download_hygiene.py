"""Download candidate PDFs (positives) + PDF hygiene audit (Experiment 1/2).

URL priority per DOI:
  1. Europe PMC full-text PDF (PMCID)  2. Unpaywall url_for_pdf
  3. OpenAlex location pdf_urls       4. bioRxiv/medRxiv/arXiv preprint via Crossref relation
Companions: Europe PMC supplementaryFiles zip (xlsx/SI) when PMCID present.

Hygiene audit (pymupdf + pikepdf): retraction notice pages, RETRACTED/WITHDRAWN
watermarks, text-layer absence (scanned), duplicate SHA-256.
Raw downloads are always kept; contaminated copies go to data/quarantine/,
clean copies to data/clean_pdfs/.

Outputs: manifests/download_hygiene.json (funnel by domain x modality)
"""
from __future__ import annotations

import io
import re
import sys
import tarfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, RESULTS, http_get, load_cache_json, read_json, sha256_file, slug, write_json  # noqa: E402

RAW = DATA / "raw_pdfs"
CLEAN = DATA / "clean_pdfs"
QUAR = DATA / "quarantine"
COMP = DATA / "companions"

RETRACT_RE = re.compile(r"retract|withdrawn", re.I)
WATERMARK_RE = re.compile(r"\bRETRACTED\b|\bWITHDRAWN\b", re.I)


def audit_pdf(path: Path) -> dict:
    import pymupdf
    import pikepdf
    out = {"path": str(path), "exists": path.exists(), "bytes": path.stat().st_size if path.exists() else 0}
    if not path.exists() or out["bytes"] < 5000:
        out.update(ok=False, reason="too_small_or_missing")
        return out
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001
        out.update(ok=False, reason=f"pymupdf_open_failed:{exc}")
        return out
    out["page_count"] = doc.page_count
    out["metadata"] = {k: (v or "") for k, v in (doc.metadata or {}).items()}
    texts, first_pages_text = [], ""
    watermark_hits, retract_keyword_pages = [], []
    chars_total = 0
    for i, page in enumerate(doc):
        t = page.get_text() or ""
        texts.append(t)
        chars_total += len(t.strip())
        if i < 2:
            first_pages_text += "\n" + t
        if WATERMARK_RE.search(t):
            watermark_hits.append(i + 1)
        if RETRACT_RE.search(t) and i < 2:
            retract_keyword_pages.append(i + 1)
    out["chars_total"] = chars_total
    out["avg_chars_per_page"] = chars_total / max(1, doc.page_count)
    out["first_pages_retraction_keyword"] = bool(RETRACT_RE.search(first_pages_text))
    out["watermark_pages"] = watermark_hits
    out["retract_keyword_pages_first2"] = retract_keyword_pages
    out["text_layer"] = out["avg_chars_per_page"] >= 150
    out["sha256"] = sha256_file(path)
    # pikepdf structural sanity (encrypted/corrupt detection)
    try:
        with pikepdf.open(path) as pdf:
            out["pikepdf_pages"] = len(pdf.pages)
            out["encrypted"] = bool(pdf.is_encrypted)
        out["pikepdf_ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["pikepdf_ok"] = False
        out["pikepdf_error"] = f"{type(exc).__name__}: {exc}"
    contaminated = bool(watermark_hits or out["first_pages_retraction_keyword"]
                         or "retraction" in first_pages_text.lower())
    out["contaminated"] = contaminated
    out["clean"] = bool(out["text_layer"] and not contaminated and out["pikepdf_ok"]
                        and doc.page_count >= 3)
    out["reject_reasons"] = [r for r, cond in (
        ("watermark_or_retraction_text", contaminated),
        ("no_text_layer_scanned", not out["text_layer"]),
        ("pikepdf_failed", not out["pikepdf_ok"]),
        ("too_few_pages", doc.page_count < 3),
    ) if cond]
    doc.close()
    return out


def try_download(url: str, dest: Path, timeout: float = 45.0, retries: int = 2) -> tuple[bool, str]:
    """Streaming download with a hard wall-clock deadline (slow-drip safe).

    `timeout` is the TOTAL seconds budget for the transfer (not per-read).
    """
    import time as _time
    import httpx as _httpx
    from common import HEADERS as _H
    if dest.exists() and dest.stat().st_size > 5000:
        return True, "cached"
    last = "unknown"
    for attempt in range(max(1, retries)):
        try:
            with _httpx.Client(headers=_H, timeout=_httpx.Timeout(10.0, connect=10.0),
                               trust_env=False, follow_redirects=True) as c:
                with c.stream("GET", url) as r:
                    if r.status_code != 200:
                        return False, f"HTTP {r.status_code}"
                    ctype = r.headers.get("content-type", "")[:60]
                    start = _time.time()
                    chunks, total = [], 0
                    for chunk in r.iter_bytes(65536):
                        if not chunk:
                            continue
                        chunks.append(chunk)
                        total += len(chunk)
                        if _time.time() - start > timeout:
                            return False, f"deadline_exceeded>{timeout}s bytes={total}"
                        if total > 80_000_000:
                            return False, f"too_large>{total}"
            body = b"".join(chunks)
            if not body[:5].startswith(b"%PDF"):
                return False, f"not_pdf_content_type={ctype} bytes={len(body)}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"[:200]
            _time.sleep(0.5)
    return False, last


PREPRINT_HOSTS = ("arxiv.org", "biorxiv.org", "medrxiv.org", "researchsquare.com",
                  "osf.io", "zenodo.org", "mpra.ub.uni-muenchen.de", "chemrxiv.org",
                  "psyarxiv.com", "socarxiv.org", "eartharxiv.org")
CLEAN_PUBLISHER_HOSTS = ("journals.plos.org", "mdpi.com", "europepmc.org/backend")
REPO_TOKENS = ("repository", "scholarworks", "dspace", "eprints", "ora.ox.ac.uk", "uni-muenchen", "researchgate.net/publication")
STAMPED_HOSTS = ("link.springer.com", "nature.com", "frontiersin.org", "onlinelibrary.wiley.com")


def url_priority(u: str) -> int:
    lu = u.lower()
    if any(h in lu for h in PREPRINT_HOSTS):
        return 0
    if any(h in lu for h in CLEAN_PUBLISHER_HOSTS) or any(t in lu for t in REPO_TOKENS):
        return 1
    if "europepmc" in lu or "pmc.ncbi.nlm.nih.gov" in lu:
        return 2
    if any(h in lu for h in STAMPED_HOSTS):
        return 4
    return 3


def clean_tier(rec: dict) -> int:
    try:
        urls = candidate_urls(rec)
    except Exception:
        return 9
    if not urls:
        return 9
    return min(url_priority(u) for u in urls)


def candidate_urls(rec: dict, fetch_crossref: bool = True) -> list[str]:
    urls: list[str] = []
    pmcid_raw = str(rec.get("pmcid") or "")
    m_pmc = re.search(r"(PMC\d+)", pmcid_raw, re.I)
    pmcid = m_pmc.group(1) if m_pmc else ""
    if pmcid:
        urls.append(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf")
    doi = rec["doi"]
    # Unpaywall (cached)
    try:
        up = load_cache_json(f"https://api.unpaywall.org/v2/{doi}?email=benchmark@manusift.example")
        if up is None:
            r = http_get(f"https://api.unpaywall.org/v2/{doi}?email=benchmark@manusift.example", cache_json=True)
            if r.status_code == 200:
                up = r.json()
        if up:
            for loc in up.get("oa_locations") or []:
                if loc.get("url_for_pdf"):
                    urls.append(loc["url_for_pdf"])
            best = up.get("best_oa_location") or {}
            if best.get("url_for_pdf"):
                urls.append(best["url_for_pdf"])
    except Exception:
        pass
    for u in rec.get("oa_urls") or []:
        if u.startswith("http"):
            urls.append(u)
    # Crossref preprint relations (fetch + cache on miss)
    cached = load_cache_json(f"https://api.crossref.org/works/{doi}")
    if cached is None and fetch_crossref:
        try:
            r = http_get(f"https://api.crossref.org/works/{doi}", cache_json=True)
            if r.status_code == 200:
                cached = r.json()
        except Exception:
            cached = None
    if cached:
        rel = cached.get("message", {}).get("relation") or {}
        for lst in rel.values():
            for e in lst:
                pdoi = (e.get("id") or "").lower()
                if pdoi.startswith("10.1101/"):
                    urls.append(f"https://www.biorxiv.org/content/{pdoi}v1.full.pdf")
                    urls.append(f"https://www.medrxiv.org/content/{pdoi}v1.full.pdf")
                if pdoi.startswith("10.48550/arxiv."):
                    urls.append(f"https://arxiv.org/pdf/{pdoi.removeprefix('10.48550/arxiv.')}")
                if e.get("id-type", "").lower() == "arxiv":
                    urls.append(f"https://arxiv.org/pdf/{e.get('id')}")
    seen, out = set(), []
    for u in sorted(urls, key=url_priority):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def fetch_companions(rec: dict, dest_dir: Path) -> list[str]:
    """Europe PMC supplementaryFiles zip -> extract xlsx/csv/pdf/docx companions."""
    pmcid = rec.get("pmcid") or ""
    m_pmc = re.search(r"(PMC\d+)", str(pmcid), re.I)
    pmcid = m_pmc.group(1) if m_pmc else ""
    got: list[str] = []
    if not pmcid:
        return got
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/supplementaryFiles"
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        r = http_get(url, timeout=35, retries=1)
        if r.status_code != 200 or len(r.content) < 1000:
            return got
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        for name in zf.namelist():
            if name.lower().endswith((".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx", ".zip")) and not name.endswith("/"):
                target = dest_dir / Path(name).name
                if not target.exists():
                    target.write_bytes(zf.read(name))
                got.append(target.name)
    except Exception as exc:  # noqa: BLE001
        print(f"[companion] {rec['doi']} failed: {exc}", flush=True)
    return got


def process_record(rec: dict, prev_by_doi: dict) -> dict:
    dom, mod = rec["pilot_domain"], rec.get("provisional_modality") or "unclassified"
    prev = prev_by_doi.get(rec["doi"])
    if prev and prev.get("clean"):
        return prev
    s = slug(rec["doi"])
    dest = RAW / f"{dom}__{mod}__{s}.pdf"
    # retry of a previous non-clean attempt: re-audit existing raw; preserve it in
    # quarantine if still contaminated, then try the (re-prioritised) URL list.
    if prev is not None and dest.exists() and dest.stat().st_size > 5000:
        pre = audit_pdf(dest)
        if pre.get("clean"):
            pre["doi"] = rec["doi"]
            pre["raw_path"] = str(dest)
            pre["companion_files"] = prev.get("companion_files") or fetch_companions(rec, COMP / s)
            pre["domain"], pre["modality"] = dom, mod
            pre["pdf_promise"] = rec.get("pdf_promise")
            pre["source_url"] = (prev.get("source_url") or "")[:300]
            return pre
        q = QUAR / dest.name
        if not q.exists():
            q.write_bytes(dest.read_bytes())
        dest.unlink()
    ok, how, used_url = False, "", ""
    for url in candidate_urls(rec)[:5]:
        ok, how = try_download(url, dest)
        used_url = url
        if ok:
            break
    if not ok:
        return {**{k: rec.get(k) for k in ("doi", "pilot_domain", "provisional_modality")},
                "status": "download_failed", "last_error": how, "url_tried": used_url[:200],
                "domain": dom, "modality": mod, "clean": False,
                "previous_attempt": "retry_failed" if prev is not None else "first"}
    audit = audit_pdf(dest)
    audit["doi"] = rec["doi"]
    audit["raw_path"] = str(dest)
    audit["companion_files"] = fetch_companions(rec, COMP / s) if audit.get("clean") else []
    audit["domain"] = dom
    audit["modality"] = mod
    audit["pdf_promise"] = rec.get("pdf_promise")
    audit["source_url"] = used_url[:300]
    audit["download_attempts_failed_before_success"] = how != "ok"
    return audit


def main() -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed
    cands = read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]
    prev = read_json(MANIFESTS / "download_hygiene.json", {"records": []}).get("records") or []
    prev_by_doi = {r["doi"]: r for r in prev if r.get("doi")}
    # selection: round-robin over (domain x modality) cells, highest pdf_promise first
    from collections import defaultdict as _dd
    cells: dict = _dd(list)
    for c in cands:
        if c.get("provisional_modality") in (None, "unclassified"):
            continue
        if (c.get("pdf_promise") or 0) < 2:
            continue
        cells[(c.get("pilot_domain"), c.get("provisional_modality"))].append(c)
    # Tier prefetch: resolve Crossref/Unpaywall URLs (cached) and rank by clean-source tier.
    # Tier 4 = only stamped-publisher URLs seen -> deferred unless everything else exhausted.
    include_stamped = "--include-stamped" in sys.argv
    all_cands = [c for lst in cells.values() for c in lst]
    tier_of: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(clean_tier, c): c for c in all_cands}
        done_n = 0
        for fut in as_completed(futs):
            c = futs[fut]
            tier_of[c["doi"]] = fut.result()
            done_n += 1
            if done_n % 50 == 0:
                print(f"[tier] {done_n}/{len(all_cands)} tier0={sum(1 for v in tier_of.values() if v==0)} tier1={sum(1 for v in tier_of.values() if v==1)}", flush=True)
    from collections import Counter as _C
    print(f"[tier] distribution {dict(_C(tier_of.values()))} include_stamped={include_stamped}", flush=True)
    for lst in cells.values():
        lst.sort(key=lambda c: (tier_of.get(c["doi"], 9), -(c.get("pdf_promise") or 0), c["doi"]))
    _nums = [a for a in sys.argv[1:] if a.lstrip("-").isdigit()]
    target = int(_nums[0]) if _nums else 110
    selected, cell_keys = [], sorted(cells)
    while len(selected) < target and any(cells[k] for k in cell_keys):
        for k in cell_keys:
            if cells[k] and len(selected) < target:
                c = cells[k].pop(0)
                if tier_of.get(c["doi"], 9) >= 4 and not include_stamped and c["doi"] not in prev_by_doi:
                    continue
                selected.append(c)
    reserve = [c for lst in cells.values() for c in lst
               if include_stamped or tier_of.get(c["doi"], 9) < 4][:80]
    todo = selected + reserve
    results_by_doi: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(process_record, rec, prev_by_doi): rec for rec in todo}
        done_n = 0
        for fut in as_completed(futs):
            rec = futs[fut]
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001
                res = {"doi": rec["doi"], "status": "error", "error": f"{type(exc).__name__}: {exc}",
                       "domain": rec.get("pilot_domain"), "modality": rec.get("provisional_modality"), "clean": False}
            results_by_doi[res["doi"]] = res
            done_n += 1
            if done_n % 10 == 0:
                write_json(MANIFESTS / "download_hygiene_partial.json", {"records": list(results_by_doi.values())})
                nclean = sum(1 for r in results_by_doi.values() if r.get("clean"))
                print(f"[download] {done_n}/{len(todo)} clean={nclean}", flush=True)
    # sequential post-pass: duplicate-sha handling + clean/quarantine materialization + funnel
    funnel: Counter = Counter()
    stage: dict[str, Counter] = defaultdict(Counter)
    seen_sha: dict[str, str] = {}
    results = []
    for rec in todo:
        r = results_by_doi.get(rec["doi"])
        if r is None:
            continue
        dom, mod = r.get("domain") or rec.get("pilot_domain"), r.get("modality") or rec.get("provisional_modality")
        key = f"{dom}|{mod}"
        stage[key]["candidates"] += 1
        funnel["candidates_considered"] += 1
        if r.get("status") == "download_failed" or r.get("status") == "error":
            funnel["download_failed"] += 1
            stage[key]["download_failed"] += 1
            results.append(r)
            continue
        funnel["download_success"] += 1
        stage[key]["download_success"] += 1
        dup = bool(r.get("sha256")) and r["sha256"] in seen_sha
        if r.get("sha256"):
            seen_sha.setdefault(r["sha256"], r["doi"])
        r["duplicate_sha256"] = dup
        if dup:
            r["clean"] = False
            r.setdefault("reject_reasons", []).append("duplicate_sha256")
        raw_path = Path(r["raw_path"]) if r.get("raw_path") else None
        if r.get("clean") and raw_path and raw_path.exists():
            clean_dest = CLEAN / raw_path.name
            if not clean_dest.exists():
                clean_dest.write_bytes(raw_path.read_bytes())
            r["clean_path"] = str(clean_dest)
            funnel["hygiene_pass"] += 1
            stage[key]["hygiene_pass"] += 1
            if r.get("companion_files"):
                funnel["with_companions"] += 1
                stage[key]["with_companions"] += 1
        elif raw_path and raw_path.exists():
            qdest = QUAR / raw_path.name
            if not qdest.exists():
                qdest.write_bytes(raw_path.read_bytes())
            r["clean"] = False
            r["quarantine_path"] = str(qdest)
            funnel["hygiene_fail"] += 1
            stage[key]["hygiene_fail"] += 1
        results.append(r)
    out = {"funnel_total": dict(funnel),
           "funnel_by_domain_modality": {k: dict(v) for k, v in sorted(stage.items())},
           "records": results}
    write_json(MANIFESTS / "download_hygiene.json", out)
    print(str(dict(funnel))[:2000])
    clean_by_cell = Counter((r.get("domain"), r.get("modality")) for r in results if r.get("clean"))
    for k, v in sorted(clean_by_cell.items()):
        print(f"[clean] {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
