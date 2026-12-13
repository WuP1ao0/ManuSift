"""Shard-local supplement: fill image_reuse (+8) and image_tamper (+9) quotas for s4.

The shared engine exhausted both pools (298 + 66 scanned) using only OpenAlex
ranked + Unpaywall(<2 urls). This script expands legal OA sources:
EuropePMC (DOI + title search), Semantic Scholar openAccessPdf, Crossref
TDM links, deterministic publisher PDF patterns (Springer/Nature/MDPI/RSC/
Wiley/IOP/T&F/ACS/Elsevier-PII/Frontiers...), arXiv title search.
Clean-copy-first, then audited lossless pikepdf strip (shard_lib), exactly
like the shared engine. On quota completion it trims excess
table_source_data/stats_inconsistency positives (+ paired negs), pairs
hard negatives for the new positives, and rewrites the shard manifests.
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote

SHARD = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
SCRIPTS = Path(r"D:\ManuSift\benchmarks\bench_500\scripts")
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

_spec = importlib.util.spec_from_file_location("run_shard", SCRIPTS / "01_run_shard.py")
run_shard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_shard)

POS_DIR = SHARD / "pos_pdfs"
NEG_DIR = SHARD / "neg_pdfs"
COMP_DIR = SHARD / "companions"
CACHE_DIR = SHARD / "http_cache"
STAGING = SHARD / "scripts" / "supplement_staging.json"
LOG_PATH = SHARD / "scripts" / "supplement_log.json"
QUOTAS = {
    "image_reuse": 20, "image_tamper": 16, "table_source_data": 20,
    "stats_inconsistency": 30, "text_papermill": 12, "citation_metadata": 12,
}
NEED_MODS = ("image_reuse", "image_tamper")
OA_GOLD_JOURNALS = (
    "rsc advances", "heliyon", "scientific reports", "nature communications",
    "acs omega", "chemical physics impact", "plos one", "materials today",
    "results in ", "case studies in", "journal of environmental",
)


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def publisher_patterns(doi: str, cr: dict | None) -> list[str]:
    out: list[str] = []
    if "/" not in doi:
        return out
    prefix, suffix = doi.split("/", 1)
    cr_url = (cr or {}).get("URL") or ""
    if "mdpi.com" in cr_url:
        out.append(cr_url.rstrip("/") + "/pdf")
    if prefix == "10.3390":
        out.append(f"https://www.mdpi.com/{suffix}/pdf")
    if prefix in ("10.1007", "10.1186"):
        out.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    if prefix == "10.1038":
        out.append(f"https://www.nature.com/articles/{suffix}.pdf")
        out.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    if prefix == "10.1002":
        out.append(f"https://onlinelibrary.wiley.com/doi/pdf/{doi}")
    if prefix == "10.1088":
        out.append(f"https://iopscience.iop.org/article/{doi}/pdf")
    if prefix == "10.1080":
        out.append(f"https://www.tandfonline.com/doi/pdf/{doi}?needAccess=true")
    if prefix == "10.1021":
        out.append(f"https://pubs.acs.org/doi/pdf/{doi}")
    if prefix == "10.1039":
        if "pubs.rsc.org" in cr_url and "articlehtml" in cr_url:
            out.append(cr_url.replace("articlehtml", "articlepdf"))
        out.append(f"https://pubs.rsc.org/en/content/articlepdf/{suffix.lower()}")
    if prefix == "10.1016":
        m = re.search(r"pii/(S[0-9A-Za-z]+)", cr_url)
        if m:
            pii = m.group(1).rstrip("/")
            out.append(f"https://www.sciencedirect.com/science/article/pii/{pii}/pdfft?isDTMRedir=true&download=true")
    if prefix == "10.1155" and "onlinelibrary.wiley.com" in cr_url and "/doi/" in cr_url:
        out.append(cr_url.split("/doi/")[0] + f"/doi/pdf/{doi}")
    if prefix == "10.3389" and "frontiersin.org" in cr_url:
        u = cr_url.rstrip("/")
        for tail in ("/full", "/xml", "/abstract"):
            if u.endswith(tail):
                u = u[: -len(tail)]
                break
        out.append(u + "/pdf")
    if prefix == "10.1108":
        out.append(f"https://www.emerald.com/insight/content/doi/{doi}/full/pdf")
    if prefix == "10.1061":
        out.append(f"https://ascelibrary.org/doi/pdf/{doi}")
    if prefix == "10.1103":
        out.append(f"https://journals.aps.org/doi/pdf/{doi}")
    if cr_url and "articlehtml" in cr_url and "pubs.rsc.org" not in cr_url:
        out.append(cr_url.replace("articlehtml", "articlepdf"))
    return out


def europepmc_urls(client, doi: str, title: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def add_results(data) -> None:
        try:
            results = ((data or {}).get("resultList") or {}).get("result") or []
        except Exception:
            return
        for r in results[:1]:
            pmcid = r.get("pmcid")
            if pmcid:
                pid = pmcid.split("/")[-1]
                if not pid.upper().startswith("PMC"):
                    pid = "PMC" + pid
                out.append(("europepmc_pdf", f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pid}&blobtype=pdf"))
            for ft in ((r.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
                u = ft.get("url") or ""
                if u.lower().endswith(".pdf") or "pdf" in (ft.get("documentStyle") or "").lower():
                    out.append(("europepmc_fulltext", u))

    q = quote(f'DOI:"{doi}"', safe="")
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&format=json&resultType=core&pageSize=1"
    add_results(sl.cached_get_json(client, url, CACHE_DIR, retries=1))
    if not out and title:
        tq = quote(f'TITLE:"{title}"', safe="")
        turl = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={tq}&format=json&resultType=core&pageSize=2"
        data = sl.cached_get_json(client, turl, CACHE_DIR, retries=1)
        try:
            results = ((data or {}).get("resultList") or {}).get("result") or []
        except Exception:
            results = []
        for r in results:
            rt = (r.get("title") or "").lower()
            if rt and title.lower()[:40] in rt or (rt and rt[:40] in title.lower()):
                add_results({"resultList": {"result": [r]}})
                break
    return out


def arxiv_title_pdf(client, title: str) -> str | None:
    if not title:
        return None
    q = quote(f'ti:"{title}"', safe="")
    url = f"https://export.arxiv.org/api/query?search_query={q}&max_results=1"
    try:
        r = client.get(url, timeout=15.0)
        if r.status_code != 200:
            return None
        m = re.search(r"<id>https?://arxiv\.org/abs/([^<]+)</id>", r.text)
        if m:
            return f"https://arxiv.org/pdf/{m.group(1).strip()}.pdf"
    except Exception:
        return None
    return None


def gather_urls(cand: dict, oa_work: dict | None, client) -> list[tuple[str, str]]:
    doi = cand["doi"]
    ranked = sl.ranked_pdf_urls(doi, oa_work)
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag, u):
        if u and u.startswith("http") and u not in seen:
            seen.add(u)
            picked.append((tag, u))

    # EuropePMC (incl. PMC render + preprint title hits)
    for tag, u in europepmc_urls(client, doi, cand.get("rw_title") or ""):
        add(tag, u)
    # Preprint/repository copies from OpenAlex first (cleanest)
    for tag, u in ranked:
        if tag == "preprint_repo":
            add(tag, u)
    # Semantic Scholar OA pdf
    s2 = sl.cached_get_json(client, f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}?fields=openAccessPdf", CACHE_DIR, retries=1)
    if s2 and (s2.get("openAccessPdf") or {}).get("url"):
        add("s2_open_access", s2["openAccessPdf"]["url"])
    # Crossref metadata: publisher landing + TDM links
    cr_data = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(doi, safe='')}", CACHE_DIR, retries=1)
    cr = (cr_data or {}).get("message") if isinstance(cr_data, dict) else None
    for u in publisher_patterns(doi, cr):
        add("publisher_pattern", u)
    if cr:
        for link in cr.get("link") or []:
            u = link.get("URL") or ""
            ct = (link.get("content-type") or "").lower()
            if "pdf" in ct or ".pdf" in u.lower():
                add("crossref_tdm", u)
    # Unpaywall: all locations
    upw = sl.cached_get_json(client, f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?email={sl.UNPAYWALL_EMAIL}", CACHE_DIR, retries=1)
    if upw:
        for loc in upw.get("oa_locations") or []:
            kind = "unpaywall_repo" if loc.get("host_type") == "repository" else "unpaywall_pub"
            add(kind, loc.get("url_for_pdf"))
        for loc in upw.get("oa_locations") or []:
            u = loc.get("url_for_pdf") or ""
            if u:
                pass
    # Remaining OpenAlex ranked sources
    for tag, u in ranked:
        add(tag, u)
    # arXiv by title as last resort
    if len(picked) < 3:
        au = arxiv_title_pdf(client, cand.get("rw_title") or "")
        if au:
            add("arxiv_title", au)
    return picked[:16]


def priority(cand: dict) -> tuple:
    j = (cand.get("rw_journal") or "").lower()
    pub = (cand.get("rw_publisher") or "").lower()
    prefix = cand["doi"].split("/")[0]
    score = 0
    if "mdpi" in pub or prefix == "10.3390":
        score += 50
    if any(g in j for g in OA_GOLD_JOURNALS):
        score += 40
    if prefix in ("10.1186", "10.1371", "10.3389"):
        score += 35
    if prefix == "10.1039" and "rsc advances" in j:
        score += 40
    if prefix == "10.1016" and any(g in j for g in ("heliyon", "results in", "chemical physics impact")):
        score += 35
    if prefix == "10.1038":
        score += 20
    yr = cand.get("rw_year") or 0
    if yr >= 2020:
        score += 10
    if yr >= 2023:
        score += 5
    if str(cand.get("rw_paywalled")) == "No":
        score += 3
    return (-score, -(yr or 0), cand["doi"])


def acquire(cand: dict, oa_work: dict | None) -> dict:
    doi, mod, dom = cand["doi"], cand["modality"], cand["domain"]
    tag = sl.short_hash(doi)
    tmp_raw = POS_DIR / f"_tmp_raw_{tag}.pdf"
    tmp_strip = POS_DIR / f"_tmp_strip_{tag}.pdf"
    tmp_wm = POS_DIR / f"_tmp_wm_{tag}.pdf"
    final_pdf = POS_DIR / f"{dom}__{mod}__{tag}.pdf"
    attempts: list[dict] = []
    wm_src: tuple[str, str] | None = None
    with sl.make_client(15.0) as client:
        urls = gather_urls(cand, oa_work, client)
        for src_tag, url in urls:
            ok, msg = sl.download_pdf_url(client, url, tmp_raw)
            if not ok:
                attempts.append({"src": src_tag, "url": url[:160], "status": msg})
                continue
            audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
            if audit["clean"]:
                if audit.get("title_has_retracted"):
                    sl.sanitize_pdf_metadata_inplace(tmp_raw)
                    audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
                if audit["clean"]:
                    final_pdf.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(tmp_raw), str(final_pdf))
                    tmp_wm.unlink(missing_ok=True)
                    return run_shard._build_pos_record(
                        cand, oa_work, final_pdf, audit, acq_method="open_api",
                        sub_source=f"supplement:{src_tag}", source_url=url,
                        watermark_stripped=False, raw_sha256=audit["sha256"],
                        companions=[], attempts=attempts)
            attempts.append({"src": src_tag, "url": url[:160], "status": "hygiene_fail", "reasons": audit["reject_reasons"]})
            if wm_src is None and audit["page_count"] >= 3 and audit["text_layer"] and audit["pikepdf_ok"] and not audit["encrypted"]:
                shutil.move(str(tmp_raw), str(tmp_wm))
                wm_src = (src_tag, url)
            else:
                tmp_raw.unlink(missing_ok=True)
        if wm_src and tmp_wm.exists():
            raw_sha = sl.sha256_file(tmp_wm)
            saudit = sl.try_lossless_watermark_strip(tmp_wm, tmp_strip)
            tmp_wm.unlink(missing_ok=True)
            if saudit and saudit["clean"]:
                shutil.move(str(tmp_strip), str(final_pdf))
                return run_shard._build_pos_record(
                    cand, oa_work, final_pdf, saudit, acq_method="lossless_watermark_strip",
                    sub_source=f"supplement:{wm_src[0]}_stripped", source_url=wm_src[1],
                    watermark_stripped=True, raw_sha256=raw_sha, companions=[], attempts=attempts)
            tmp_strip.unlink(missing_ok=True)
    tmp_raw.unlink(missing_ok=True)
    return {"doi": doi, "modality": mod, "clean": False, "attempts": attempts[-8:]}


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    posdoc = load_json(SHARD / "shard_positives.json")
    negdoc = load_json(SHARD / "shard_negatives.json")
    positives = {r["doi"]: r for r in posdoc["positives"]}
    counts = Counter(r["modality"] for r in positives.values())
    need = {m: max(0, QUOTAS[m] - counts[m]) for m in NEED_MODS}
    print("counts:", dict(counts), "need:", need, flush=True)
    if all(v == 0 for v in need.values()):
        print("image quotas already met", flush=True)
        return 0

    staging: dict[str, dict] = {}
    if STAGING.exists():
        for r in load_json(STAGING).get("records", []):
            if Path(r.get("pdf_path", "")).exists():
                staging[r["doi"]] = r
    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in staging.values()}
    have = Counter(r["modality"] for r in staging.values())
    log: list[dict] = []

    cand_by_mod: dict[str, list[dict]] = {}
    for mod in NEED_MODS:
        lst = [c for c in pool["candidates"] if c["modality"] == mod and c["doi"] not in positives and c["doi"] not in staging]
        lst.sort(key=priority)
        cand_by_mod[mod] = lst
        print(f"{mod}: {len(lst)} unused candidates, need {need[mod] - have[mod]} more", flush=True)

    # Pre-fetch OpenAlex for the top slice of each modality (cache reuse)
    oa_map: dict[str, dict] = {}
    with sl.make_client(15.0) as client:
        for mod in NEED_MODS:
            top = cand_by_mod[mod][:160]
            oa_map.update(sl.openalex_batch_by_dois(client, [c["doi"] for c in top], CACHE_DIR))

    def remaining(mod):
        return need[mod] - have[mod]

    for mod in NEED_MODS:
        queue = cand_by_mod[mod]
        idx = 0
        while remaining(mod) > 0 and idx < len(queue):
            chunk = queue[idx:idx + 12]
            idx += 12
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(acquire, c, oa_map.get(c["doi"])): c for c in chunk}
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean"):
                        if res["pdf_sha256"] in used_shas or remaining(mod) <= 0:
                            Path(res["pdf_path"]).unlink(missing_ok=True)
                            log.append({"doi": res["doi"], "modality": mod, "status": "clean_surplus_or_dup_dropped"})
                            continue
                        used_shas.add(res["pdf_sha256"])
                        staging[res["doi"]] = res
                        have[mod] += 1
                        log.append({"doi": res["doi"], "modality": mod, "status": "accepted", "src": res.get("sub_source"), "url": res.get("source_url", "")[:160]})
                        print(f"ACCEPT {mod} {have[mod]}/{need[mod]} {res['doi']} via {res.get('sub_source')}", flush=True)
                    else:
                        log.append({"doi": res["doi"], "modality": mod, "status": "fail", "attempts": res.get("attempts", [])})
            write_json(STAGING, {"records": list(staging.values())})
            write_json(LOG_PATH, {"log": log})
            print(f"{mod} progress have={have[mod]}/{need[mod]} tried={idx}/{len(queue)}", flush=True)
        if remaining(mod) > 0:
            print(f"WARNING {mod} still short {remaining(mod)} after exhausting prioritized queue", flush=True)

    if any(remaining(m) > 0 for m in NEED_MODS):
        print(" quotas not met; staging kept, manifests untouched", flush=True)
        return 3

    # --- Trim excess table/stats, pair new positives, rewrite manifests ---
    allpos = dict(positives)
    allpos.update(staging)
    jcounts = Counter((r.get("journal") or "").lower() for r in allpos.values() if r.get("journal"))
    dropped: list[dict] = []
    for mod, excess in (("table_source_data", 13), ("stats_inconsistency", 4)):
        cands = [r for r in allpos.values() if r["modality"] == mod]
        def drop_score(r):
            return (
                0 if r.get("acquisition_method") == "pilot_50_seed" else 1,
                1 if r.get("watermark_stripped") else 0,
                jcounts[(r.get("journal") or "").lower()],
            )
        cands_sorted = sorted(cands, key=drop_score, reverse=True)
        keep_dois = {r["doi"] for r in cands_sorted[excess:]}
        # safety: never drop seeds if avoidable (score already deprioritizes)
        for r in cands_sorted[:excess]:
            dropped.append(r)
            del allpos[r["doi"]]
        print(f"trim {mod}: dropping {excess}, keeping {len(keep_dois)}", flush=True)

    negatives = {r["pos_doi"]: r for r in negdoc["negatives"]}
    for r in dropped:
        Path(r["pdf_path"]).unlink(missing_ok=True)
        n = negatives.pop(r["doi"], None)
        if n:
            Path(n["pdf_path"]).unlink(missing_ok=True)

    # Pair negatives for new positives
    used_dois = set(allpos.keys()) | {r["doi"] for r in negatives.values()}
    used_nshas = {r["pdf_sha256"] for r in allpos.values()} | {r["pdf_sha256"] for r in negatives.values() if r.get("pdf_sha256")}
    new_pos = [staging[d] for d in staging if d in allpos]
    print(f"pairing {len(new_pos)} new positives", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(run_shard.pair_one_negative, p, NEG_DIR, CACHE_DIR, used_dois, used_nshas): p["doi"] for p in new_pos}
        for fut in concurrent.futures.as_completed(futs):
            nrec = fut.result()
            if nrec:
                negatives[nrec["pos_doi"]] = nrec
                print(f"paired {nrec['pos_doi']} -> {nrec['doi']}", flush=True)
            else:
                print(f"PAIR FAILED for {futs[fut]}", flush=True)

    final_counts = Counter(r["modality"] for r in allpos.values())
    assert allpos.keys() == negatives.keys() or set(allpos) - set(negatives) == set(), f"unpaired: {set(allpos)-set(negatives)}"
    write_json(SHARD / "shard_positives.json", {
        "shard": "s4_chem_materials", "domain": "chem_materials", "target_pos": 110,
        "modality_quotas": QUOTAS, "achieved_by_modality": dict(final_counts),
        "positives": list(allpos.values()),
    })
    write_json(SHARD / "shard_negatives.json", {
        "shard": "s4_chem_materials", "paired_count": len(negatives),
        "positive_count": len(allpos), "negatives": list(negatives.values()),
    })
    funnel = load_json(SHARD / "shard_funnel.json")
    funnel["achieved_pos"] = len(allpos)
    funnel["achieved_neg"] = len(negatives)
    funnel["achieved_by_modality"] = dict(final_counts)
    funnel["achieved_by_method"] = dict(Counter(r["acquisition_method"] for r in allpos.values()))
    funnel["watermark_stripped_count"] = sum(1 for r in allpos.values() if r.get("watermark_stripped"))
    funnel["with_companions_count"] = sum(1 for r in allpos.values() if r.get("companion_files"))
    funnel["top_journals"] = Counter(r.get("journal") or "(unknown)" for r in allpos.values()).most_common(12)
    funnel.setdefault("funnel", {})["supplement_image_added"] = len(new_pos)
    funnel["funnel"]["supplement_trimmed_table_stats"] = len(dropped)
    write_json(SHARD / "shard_funnel.json", funnel)
    print("DONE final counts", dict(final_counts), "pos", len(allpos), "neg", len(negatives), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
