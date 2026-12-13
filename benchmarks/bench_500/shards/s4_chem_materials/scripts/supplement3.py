"""Phase-3 repair for s4: remove 10 mismatched crossref_preprint supplement
records (wrong papers found by title verification), then re-fill image quotas
using only DOI-linked routes (PMC S3, Fatcat, OpenAIRE, CORE, arXiv/S2 title
with post-download title verification >=0.85 token overlap or DOI in text).
Dynamic trim (no hardcoded excess) + negative pairing + manifest rewrite.
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlparse

import pymupdf

SHARD = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
SCRIPTS = Path(r"D:\ManuSift\benchmarks\bench_500\scripts")
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_shard = _load(SCRIPTS / "01_run_shard.py", "run_shard3")
supp1 = _load(SHARD / "scripts" / "supplement_image.py", "supplement_image3")
supp2 = _load(SHARD / "scripts" / "supplement2.py", "supplement2_3")

POS_DIR = SHARD / "pos_pdfs"
NEG_DIR = SHARD / "neg_pdfs"
CACHE_DIR = SHARD / "http_cache"
STAGING = SHARD / "scripts" / "supplement_staging.json"
LOG_PATH = SHARD / "scripts" / "supplement3_log.json"
QUOTAS = supp1.QUOTAS
NEED_MODS = supp1.NEED_MODS
STOP = {"retracted", "article", " retraction"}


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def title_tokens(s: str) -> set[str]:
    toks = set(re.findall(r"[a-z0-9]{4,}", (s or "").lower()))
    return toks - STOP


def verify_pdf_matches(pdf_path: Path, expected_title: str, doi: str) -> bool:
    try:
        doc = pymupdf.open(pdf_path)
        txt = " ".join(doc[i].get_text() for i in range(min(2, len(doc))))
        meta_title = (doc.metadata or {}).get("title") or ""
        doc.close()
    except Exception:
        return False
    if doi.lower() in txt.lower():
        return True
    tt = title_tokens(expected_title)
    if not tt:
        return True
    pt = title_tokens(txt) | title_tokens(meta_title)
    jac = len(tt & pt) / len(tt)
    return jac >= 0.85


def gather3_urls(cand: dict, oa_work: dict | None, client) -> list[tuple[str, str]]:
    doi = cand["doi"]
    title = cand.get("rw_title") or (oa_work or {}).get("title") or ""
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag, u):
        if u and u.startswith("http") and u not in seen:
            host = urlparse(u).netloc
            if host in ("europepmc.org", "pubs.rsc.org"):
                return
            seen.add(u)
            picked.append((tag, u))

    pmcid = supp2.norm_pmcid(((oa_work or {}).get("ids") or {}).get("pmcid"))
    for u in supp2.s3_pmc_pdf_urls_raw(client, pmcid):
        add("pmc_s3_pdf", u)
    fc = sl.cached_get_json(client, f"https://api.fatcat.wiki/v0/release/lookup?doi={quote(doi, safe='')}&expand=files,webcaptures&hide=abstracts,refs", CACHE_DIR, retries=1)
    if fc:
        urls: list[str] = []
        supp2.recursive_urls(fc, urls)
        for u in urls:
            if ".pdf" in u.lower() or "archive.org/download" in u or "web.archive.org" in u:
                add("fatcat", u)
    oa_data = sl.cached_get_json(client, f"https://api.openaire.eu/search/publications?doi={quote(doi, safe='')}&format=json", CACHE_DIR, retries=1)
    if oa_data:
        urls2: list[str] = []
        supp2.recursive_urls(oa_data, urls2)
        for u in urls2:
            if ".pdf" in u.lower():
                add("openaire", u)
    core = sl.cached_get_json(client, f"https://api.core.ac.uk/v3/search/works?q={quote('doi:' + chr(34) + doi + chr(34), safe='')}&limit=2", CACHE_DIR, retries=1)
    if core:
        urls3: list[str] = []
        supp2.recursive_urls(core, urls3)
        for u in urls3:
            if ".pdf" in u.lower():
                add("core", u)
    au = supp1.arxiv_title_pdf(client, title)
    if au:
        add("arxiv_title", au)
    s2s = sl.cached_get_json(client, f"https://api.semanticscholar.org/graph/v1/paper/search?query={quote(title, safe='')}&limit=2&fields=title,openAccessPdf", CACHE_DIR, retries=1)
    if s2s:
        for item in s2s.get("data") or []:
            it = item.get("title") or ""
            if it and title and (title.lower()[:40] in it.lower() or it.lower()[:40] in title.lower()):
                add("s2_title", (item.get("openAccessPdf") or {}).get("url"))
    if doi.startswith("10.3390/"):
        cr_data = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(doi, safe='')}", CACHE_DIR, retries=1)
        cr_url = ((cr_data or {}).get("message") or {}).get("URL") or ""
        if "mdpi.com" in cr_url:
            try:
                r = client.get(cr_url, timeout=15.0)
                if r.status_code == 200:
                    for pu in re.findall(r'https://mdpi-res\.com/[^\s"\']*', r.text):
                        add("mdpi_scrape", pu)
                    for pu in re.findall(r'href="([^"]*/pdf\?version=[^"]*)"', r.text):
                        add("mdpi_scrape", pu if pu.startswith("http") else "https://www.mdpi.com" + pu)
            except Exception:
                pass
    for tag, u in supp1.gather_urls(cand, oa_work, client):
        add(f"p1:{tag}", u)
    return picked[:20]


def acquire3(cand: dict, oa_work: dict | None) -> dict:
    doi, mod, dom = cand["doi"], cand["modality"], cand["domain"]
    expected = (oa_work or {}).get("title") or cand.get("rw_title") or ""
    tag = sl.short_hash(doi)
    tmp_raw = POS_DIR / f"_tmp_raw_{tag}.pdf"
    tmp_strip = POS_DIR / f"_tmp_strip_{tag}.pdf"
    final_pdf = POS_DIR / f"{dom}__{mod}__{tag}.pdf"
    attempts: list[dict] = []
    wm_files: list[tuple[Path, str, str]] = []
    with sl.make_client(15.0) as client:
        urls = gather3_urls(cand, oa_work, client)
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
                if audit["clean"] and verify_pdf_matches(tmp_raw, expected, doi):
                    shutil.move(str(tmp_raw), str(final_pdf))
                    for wf, _, _ in wm_files:
                        wf.unlink(missing_ok=True)
                    return run_shard._build_pos_record(
                        cand, oa_work, final_pdf, audit, acq_method="open_api",
                        sub_source=f"supplement3:{src_tag}", source_url=url,
                        watermark_stripped=False, raw_sha256=audit["sha256"],
                        companions=[], attempts=attempts)
                if audit["clean"]:
                    attempts.append({"src": src_tag, "url": url[:160], "status": "title_mismatch_rejected"})
                    tmp_raw.unlink(missing_ok=True)
                    continue
            attempts.append({"src": src_tag, "url": url[:160], "status": "hygiene_fail", "reasons": audit["reject_reasons"]})
            if len(wm_files) < 3 and audit["page_count"] >= 3 and audit["text_layer"] and audit["pikepdf_ok"] and not audit["encrypted"]:
                keep = POS_DIR / f"_tmp_wm{len(wm_files)}_{tag}.pdf"
                shutil.move(str(tmp_raw), str(keep))
                wm_files.append((keep, src_tag, url))
            else:
                tmp_raw.unlink(missing_ok=True)
        for wf, src_tag, url in wm_files:
            raw_sha = sl.sha256_file(wf)
            saudit = sl.try_lossless_watermark_strip(wf, tmp_strip)
            if not (saudit and saudit["clean"]):
                saudit = supp2.strip_v2(wf, tmp_strip)
            if saudit and saudit["clean"] and verify_pdf_matches(tmp_strip, expected, doi):
                wf.unlink(missing_ok=True)
                shutil.move(str(tmp_strip), str(final_pdf))
                return run_shard._build_pos_record(
                    cand, oa_work, final_pdf, saudit, acq_method="lossless_watermark_strip",
                    sub_source=f"supplement3:{src_tag}_stripped", source_url=url,
                    watermark_stripped=True, raw_sha256=raw_sha, companions=[], attempts=attempts)
            attempts.append({"src": f"{src_tag}:strip", "url": url[:160], "status": "strip_fail_or_mismatch"})
            tmp_strip.unlink(missing_ok=True)
    for wf, _, _ in wm_files:
        wf.unlink(missing_ok=True)
    tmp_raw.unlink(missing_ok=True)
    return {"doi": doi, "modality": mod, "clean": False, "attempts": attempts}


def remove_invalid(positives: dict, negatives: dict, staging: dict) -> list[str]:
    invalid = [d for d, r in positives.items() if "crossref_preprint" in str(r.get("sub_source", ""))]
    for d in invalid:
        r = positives.pop(d)
        Path(r["pdf_path"]).unlink(missing_ok=True)
        n = negatives.pop(d, None)
        if n:
            Path(n["pdf_path"]).unlink(missing_ok=True)
        staging.pop(d, None)
        print(f"REMOVED invalid {d} ({r['modality']}) via {r.get('sub_source')}", flush=True)
    return invalid


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    posdoc = load_json(SHARD / "shard_positives.json")
    negdoc = load_json(SHARD / "shard_negatives.json")
    positives = {r["doi"]: r for r in posdoc["positives"]}
    negatives = {r["pos_doi"]: r for r in negdoc["negatives"]}
    staging: dict[str, dict] = {}
    if STAGING.exists():
        for r in load_json(STAGING).get("records", []):
            if Path(r.get("pdf_path", "")).exists():
                staging[r["doi"]] = r

    invalid = remove_invalid(positives, negatives, staging)
    print(f"removed {len(invalid)} invalid; pos now {len(positives)} neg {len(negatives)} staging {len(staging)}", flush=True)
    write_json(STAGING, {"records": list(staging.values())})

    counts = Counter(r["modality"] for r in positives.values())
    need = {m: max(0, QUOTAS[m] - counts[m]) for m in NEED_MODS}
    print("counts after removal:", dict(counts), "need:", need, flush=True)

    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in staging.values()}
    have = Counter(r["modality"] for r in staging.values() if r["doi"] not in positives)

    def remaining(mod):
        # staging-valid records are already inside positives after prior trim; new staging from this run is tracked via have_new
        return need[mod] - have_new[mod]

    have_new = Counter()
    log: list[dict] = []
    cand_by_mod: dict[str, list[dict]] = {}
    for mod in NEED_MODS:
        lst = [c for c in pool["candidates"] if c["modality"] == mod and c["doi"] not in positives]
        cand_by_mod[mod] = lst
    oa_map: dict[str, dict] = {}
    with sl.make_client(15.0) as client:
        for mod in NEED_MODS:
            oa_map.update(sl.openalex_batch_by_dois(client, [c["doi"] for c in cand_by_mod[mod]], CACHE_DIR))

    for mod in NEED_MODS:
        def sort_key(c, mod=mod):
            has_pmc = 0 if (((oa_map.get(c["doi"]) or {}).get("ids") or {}).get("pmcid")) else 1
            return (has_pmc, supp1.priority(c))

        queue = sorted(cand_by_mod[mod], key=sort_key)
        idx = 0
        while remaining(mod) > 0 and idx < len(queue):
            chunk = queue[idx:idx + 12]
            idx += 12
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(acquire3, c, oa_map.get(c["doi"])): c for c in chunk}
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean"):
                        if res["pdf_sha256"] in used_shas or remaining(mod) <= 0:
                            Path(res["pdf_path"]).unlink(missing_ok=True)
                            log.append({"doi": res["doi"], "modality": mod, "status": "surplus_dup_dropped"})
                            continue
                        used_shas.add(res["pdf_sha256"])
                        staging[res["doi"]] = res
                        have_new[mod] += 1
                        log.append({"doi": res["doi"], "modality": mod, "status": "accepted", "src": res.get("sub_source"), "url": res.get("source_url", "")[:200]})
                        print(f"ACCEPT {mod} {have_new[mod]}/{need[mod]} {res['doi']} via {res.get('sub_source')}", flush=True)
                    else:
                        log.append({"doi": res["doi"], "modality": mod, "status": "fail", "attempts": res.get("attempts", [])[-12:]})
            write_json(STAGING, {"records": list(staging.values())})
            write_json(LOG_PATH, {"log": log})
            print(f"{mod} progress new={have_new[mod]}/{need[mod]} tried={idx}/{len(queue)}", flush=True)
        if remaining(mod) > 0:
            print(f"WARNING {mod} still short {remaining(mod)}; manifests left at {len(positives)} pos (invalid removed)", flush=True)
            # persist removal so wrong papers never return
            write_json(SHARD / "shard_positives.json", {
                "shard": "s4_chem_materials", "domain": "chem_materials", "target_pos": 110,
                "modality_quotas": QUOTAS, "achieved_by_modality": dict(counts),
                "positives": list(positives.values()),
            })
            write_json(SHARD / "shard_negatives.json", {
                "shard": "s4_chem_materials", "paired_count": len(negatives),
                "positive_count": len(positives), "negatives": list(negatives.values()),
            })
            return 3

    # Finalize: merge new staging not yet in positives, dynamic trim, pair new
    new_records = [r for d, r in staging.items() if d not in positives]
    for r in new_records:
        positives[r["doi"]] = r
    allpos = positives
    jcounts = Counter((r.get("journal") or "").lower() for r in allpos.values() if r.get("journal"))
    dropped: list[dict] = []
    for mod in QUOTAS:
        excess = Counter(x["modality"] for x in allpos.values())[mod] - QUOTAS[mod]
        if excess <= 0:
            continue
        cands = sorted(
            [r for r in allpos.values() if r["modality"] == mod],
            key=lambda r: (
                0 if r.get("acquisition_method") == "pilot_50_seed" else 1,
                1 if r.get("watermark_stripped") else 0,
                jcounts[(r.get("journal") or "").lower()],
            ),
            reverse=True,
        )
        for r in cands[:excess]:
            dropped.append(r)
            del allpos[r["doi"]]
            staging.pop(r["doi"], None)
        print(f"trim {mod}: dropping {excess}", flush=True)
    for r in dropped:
        Path(r["pdf_path"]).unlink(missing_ok=True)
        n = negatives.pop(r["doi"], None)
        if n:
            Path(n["pdf_path"]).unlink(missing_ok=True)

    used_dois = set(allpos.keys()) | {r["doi"] for r in negatives.values()}
    used_nshas = {r["pdf_sha256"] for r in allpos.values()} | {r["pdf_sha256"] for r in negatives.values() if r.get("pdf_sha256")}
    to_pair = [r for d, r in allpos.items() if d not in negatives]
    print(f"pairing {len(to_pair)} positives", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(run_shard.pair_one_negative, p, NEG_DIR, CACHE_DIR, used_dois, used_nshas): p["doi"] for p in to_pair}
        for fut in concurrent.futures.as_completed(futs):
            nrec = fut.result()
            if nrec:
                negatives[nrec["pos_doi"]] = nrec
                print(f"paired {nrec['pos_doi']} -> {nrec['doi']}", flush=True)
            else:
                print(f"PAIR FAILED {futs[fut]}", flush=True)

    final_counts = Counter(r["modality"] for r in allpos.values())
    unpaired = set(allpos) - set(negatives)
    print("final counts", dict(final_counts), "pos", len(allpos), "neg", len(negatives), "unpaired", unpaired, flush=True)
    if unpaired or final_counts != Counter(QUOTAS):
        print("ABORT finalize: quotas/unpaired not satisfied; manifests not rewritten (staging kept)", flush=True)
        return 4
    write_json(STAGING, {"records": [r for d, r in staging.items() if d in allpos]})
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
    funnel.setdefault("funnel", {})["supplement_image_added"] = sum(1 for r in allpos.values() if str(r.get("sub_source", "")).startswith("supplement"))
    funnel["funnel"]["supplement_invalid_crossref_preprint_removed"] = len(invalid)
    write_json(SHARD / "shard_funnel.json", funnel)
    print("DONE final", dict(final_counts), len(allpos), len(negatives), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
