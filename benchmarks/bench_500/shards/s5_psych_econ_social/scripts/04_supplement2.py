"""Supplement round 2: expanded-source acquisition for gap modalities.

Round 1 (02_supplement.py) retried the engine's ranked URLs (<=7) for all
unused pool candidates in image_reuse/image_tamper/stats_inconsistency:
0 clean (reasons diagnosed in 03_diagnose.py: publisher RETRACTED stamp /
watermark text, red_visual_stamp, EuropePMC 403).

Round 2 tries ALL ranked URLs (repository copies first) plus every
Unpaywall OA location PDF, skipping the uniformly-403 EuropePMC endpoint,
deduplicating downloads by SHA-256 before the expensive visual audit.
Clean hits swap out surplus table_source_data/text_papermill positives
with fresh hard-negative pairing (same rules as round 1).
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

SHARD = "s5_psych_econ_social"
ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SDir = BENCH / "shards" / SHARD
POOL_PATH = BENCH / "shard_pools" / f"{SHARD}_pool.json"
SCRIPTS = BENCH / "scripts"
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location("shard_engine", SCRIPTS / "01_run_shard.py")
eng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eng)

GAP_MODS = ("image_reuse", "image_tamper", "stats_inconsistency")
WORKERS = 6
MAX_URLS = 15


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def expanded_urls(doi: str, oa_work: dict | None, cache_dir: Path) -> list[tuple[str, str]]:
    urls: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag, u):
        if u and u.startswith("http") and u not in seen and "europepmc.org" not in u and "ptpmcrender" not in u:
            seen.add(u)
            urls.append((tag, u))

    for tag, u in sl.ranked_pdf_urls(doi, oa_work):
        add(tag, u)
    with sl.make_client(12.0) as cl:
        upw = sl.cached_get_json(
            cl, f"https://api.unpaywall.org/v2/{doi}?email={sl.UNPAYWALL_EMAIL}", cache_dir, retries=1)
    if upw:
        for loc in upw.get("oa_locations") or []:
            u = loc.get("url_for_pdf")
            if u:
                add("unpaywall_repo" if loc.get("host_type") == "repository" else "unpaywall_pub", u)
    return urls[:MAX_URLS]


def acquire_expanded(cand, oa_work, pos_dir, comp_dir, cache_dir, tmp_root) -> dict:
    doi = cand["doi"]
    tag = sl.short_hash(doi)
    mod, dom = cand["modality"], cand["domain"]
    urls = expanded_urls(doi, oa_work, cache_dir)
    if not urls:
        return {"doi": doi, "modality": mod, "clean": False, "attempts": [{"status": "no_urls"}]}
    tmp_raw = tmp_root / f"raw_{tag}.pdf"
    tmp_strip = tmp_root / f"strip_{tag}.pdf"
    final_pdf = pos_dir / f"{dom}__{mod}__{tag}.pdf"
    attempts: list[dict] = []
    seen_shas: set[str] = set()
    wm_raw_src = None
    wm_path = tmp_root / f"wm_{tag}.pdf"
    with sl.make_client(15.0) as client:
        for src_tag, url in urls:
            ok, msg = sl.download_pdf_url(client, url, tmp_raw)
            if not ok:
                attempts.append({"src": src_tag, "url": url[:160], "status": msg})
                continue
            sha_pre = sl.sha256_file(tmp_raw)
            if sha_pre in seen_shas:
                tmp_raw.unlink(missing_ok=True)
                attempts.append({"src": src_tag, "url": url[:160], "status": "dup_sha_skip"})
                continue
            seen_shas.add(sha_pre)
            audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
            if audit["clean"]:
                if audit.get("title_has_retracted"):
                    sl.sanitize_pdf_metadata_inplace(tmp_raw)
                    audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
                if audit["clean"]:
                    shutil.move(str(tmp_raw), str(final_pdf))
                    wm_path.unlink(missing_ok=True)
                    pmcid = (oa_work.get("ids") or {}).get("pmcid") if oa_work else None
                    comps = eng.fetch_epmc_companions(client, pmcid, comp_dir, tag)
                    return eng._build_pos_record(
                        cand, oa_work, final_pdf, audit, acq_method="open_api",
                        sub_source=f"supp2:{src_tag}", source_url=url,
                        watermark_stripped=False, raw_sha256=audit["sha256"],
                        companions=comps, attempts=attempts)
            attempts.append({"src": src_tag, "url": url[:160], "status": "hygiene_fail",
                             "reasons": audit.get("reject_reasons")})
            if (wm_raw_src is None and audit["page_count"] >= 3 and audit["text_layer"]
                    and audit["pikepdf_ok"] and not audit["encrypted"]):
                shutil.move(str(tmp_raw), str(wm_path))
                wm_raw_src = (src_tag, url)
            else:
                tmp_raw.unlink(missing_ok=True)
        if wm_raw_src and wm_path.exists():
            raw_sha = sl.sha256_file(wm_path)
            saudit = sl.try_lossless_watermark_strip(wm_path, tmp_strip)
            wm_path.unlink(missing_ok=True)
            if saudit and saudit["clean"]:
                shutil.move(str(tmp_strip), str(final_pdf))
                pmcid = (oa_work.get("ids") or {}).get("pmcid") if oa_work else None
                comps = eng.fetch_epmc_companions(client, pmcid, comp_dir, tag)
                return eng._build_pos_record(
                    cand, oa_work, final_pdf, saudit, acq_method="lossless_watermark_strip",
                    sub_source=f"supp2:{wm_raw_src[0]}_stripped", source_url=wm_raw_src[1],
                    watermark_stripped=True, raw_sha256=raw_sha,
                    companions=comps, attempts=attempts)
            attempts.append({"src": "lossless_strip", "status": "still_contaminated"})
            tmp_strip.unlink(missing_ok=True)
        else:
            wm_path.unlink(missing_ok=True)
    tmp_raw.unlink(missing_ok=True)
    tmp_strip.unlink(missing_ok=True)
    return {"doi": doi, "modality": mod, "clean": False, "attempts": attempts}


def main() -> int:
    pool = load_json(POOL_PATH)
    quotas: dict = dict(pool["modality_quotas"])
    pos_obj = load_json(SDir / "shard_positives.json")
    neg_obj = load_json(SDir / "shard_negatives.json")
    fun_obj = load_json(SDir / "shard_funnel.json")
    positives = {r["doi"]: r for r in pos_obj["positives"]}
    negatives = {r["pos_doi"]: r for r in neg_obj["negatives"]}
    pos_dir, neg_dir = SDir / "pos_pdfs", SDir / "neg_pdfs"
    comp_dir, cache_dir = SDir / "companions", SDir / "http_cache"
    tmp_root = SDir / "scripts" / "_supp2_tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)

    counts = Counter(r["modality"] for r in positives.values())
    gaps = {m: max(0, quotas.get(m, 0) - counts.get(m, 0)) for m in GAP_MODS}
    print("gaps:", gaps, flush=True)
    if not any(gaps.values()):
        print("no gaps")
        return 0
    used = {sl.norm_doi(d) for d in positives}
    cands = [c for c in pool.get("candidates", [])
             if c.get("modality") in GAP_MODS and gaps.get(c["modality"], 0) > 0
             and sl.norm_doi(c["doi"]) not in used]
    with sl.make_client(15.0) as client:
        oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in cands], cache_dir)
    to_try = []
    funnel_new: Counter = Counter()
    for c in cands:
        w = oa_map.get(c["doi"]) or oa_map.get(sl.norm_doi(c["doi"]))
        if w and ((w.get("open_access") or {}).get("is_oa")):
            to_try.append((c, w))
        else:
            funnel_new["supp2_not_oa"] += 1
    print(f"expanded try: {len(to_try)}", flush=True)

    def attempt(item):
        cand, w = item
        # per-thread tmp subdir to avoid filename collisions across threads
        sub = tmp_root / sl.short_hash(cand["doi"])
        sub.mkdir(parents=True, exist_ok=True)
        try:
            return acquire_expanded(cand, w, pos_dir, comp_dir, cache_dir, sub)
        except Exception as e:  # noqa: BLE001
            return {"doi": cand["doi"], "modality": cand["modality"], "clean": False,
                    "attempts": [{"status": f"error:{e!r:.200}"}]}

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for fut in concurrent.futures.as_completed([ex.submit(attempt, it) for it in to_try]):
            r = fut.result()
            results.append(r)
            if r.get("clean"):
                funnel_new[f"supp2_clean_{r['modality']}"] += 1
                print(f"CLEAN2 {r['modality']} {r['doi']} via {r.get('sub_source')}", flush=True)
            else:
                funnel_new["supp2_failed"] += 1
    print("clean2:", [r["doi"] for r in results if r.get("clean")], flush=True)

    existing_shas = {r["pdf_sha256"] for r in positives.values()}
    selected: list[dict] = []
    taken = Counter()
    for mod in GAP_MODS:
        for r in sorted([x for x in results if x.get("clean") and x["modality"] == mod],
                        key=lambda x: x["doi"]):
            if taken[mod] >= gaps[mod]:
                break
            if r["pdf_sha256"] in existing_shas or sl.norm_doi(r["doi"]) in used:
                Path(r["pdf_path"]).unlink(missing_ok=True)
                funnel_new["supp2_dup_discarded"] += 1
                continue
            selected.append(r)
            taken[mod] += 1
            existing_shas.add(r["pdf_sha256"])
    sel_dois = {r["doi"] for r in selected}
    for r in results:
        if r.get("clean") and r["doi"] not in sel_dois:
            Path(r["pdf_path"]).unlink(missing_ok=True)
            for cf in r.get("companion_files") or []:
                Path(cf).unlink(missing_ok=True)
            funnel_new["supp2_excess_discarded"] += 1

    attempt_log = [{
        "doi": r["doi"], "modality": r.get("modality"), "clean": bool(r.get("clean")),
        "attempts": (r.get("attempts") or [])[:8],
    } for r in results]
    (SDir / "scripts" / "supplement2_attempts.json").write_text(
        json.dumps({"attempts": attempt_log, "funnel_new": dict(funnel_new)},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    if not selected:
        fd = fun_obj.setdefault("funnel", {})
        for k, v in funnel_new.items():
            fd[k] = int(fd.get(k, 0)) + int(v)
        eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
        print("no new positives round2; funnel updated")
        return 0

    used_dois = used | {sl.norm_doi(r["doi"]) for r in negatives.values()}
    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in negatives.values()}
    paired: list[tuple[dict, dict]] = []
    for r in selected:
        neg = eng.pair_one_negative(r, neg_dir, cache_dir, used_dois, used_shas)
        if neg:
            paired.append((r, neg))
            used_dois.add(sl.norm_doi(neg["doi"]))
            print(f"PAIRED2 {r['doi']} -> {neg['doi']}", flush=True)
        else:
            Path(r["pdf_path"]).unlink(missing_ok=True)
            for cf in r.get("companion_files") or []:
                Path(cf).unlink(missing_ok=True)
            funnel_new["supp2_pair_failed_discarded"] += 1
    if not paired:
        fd = fun_obj.setdefault("funnel", {})
        for k, v in funnel_new.items():
            fd[k] = int(fd.get(k, 0)) + int(v)
        eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
        print("no pairs round2")
        return 0

    cur = Counter(r["modality"] for r in positives.values())
    excess = {m: cur.get(m, 0) - quotas.get(m, 0) for m in cur if cur.get(m, 0) > quotas.get(m, 0)}
    rems = [r for r in positives.values() if excess.get(r["modality"], 0) > 0]
    rems.sort(key=lambda r: (r.get("acquisition_method") == "pilot_50_seed",
                             not r.get("watermark_stripped", False), r["doi"]))
    need = len(paired)
    final_removals, taken_rem = [], Counter()
    for r in rems:
        if taken_rem[r["modality"]] >= excess.get(r["modality"], 0):
            continue
        final_removals.append(r)
        taken_rem[r["modality"]] += 1
        if len(final_removals) >= need:
            break
    assert len(final_removals) == need, f"surplus {len(final_removals)} < need {need}"
    for r in final_removals:
        nr = negatives.pop(r["doi"], None)
        if nr:
            Path(nr["pdf_path"]).unlink(missing_ok=True)
        Path(r["pdf_path"]).unlink(missing_ok=True)
        for cf in r.get("companion_files") or []:
            Path(cf).unlink(missing_ok=True)
        positives.pop(r["doi"], None)
        funnel_new["supp2_swapped_out"] += 1
        print(f"SWAP2 OUT {r['modality']} {r['doi']}", flush=True)
    for r, neg in paired:
        positives[r["doi"]] = r
        negatives[r["doi"]] = neg

    pos_obj["positives"] = sorted(positives.values(), key=lambda r: r["doi"])
    pos_obj["achieved_by_modality"] = dict(Counter(r["modality"] for r in positives.values()))
    neg_obj["negatives"] = sorted(negatives.values(), key=lambda r: r["pos_doi"])
    neg_obj["paired_count"] = len(negatives)
    neg_obj["positive_count"] = len(positives)
    fun_obj["achieved_by_modality"] = pos_obj["achieved_by_modality"]
    fun_obj["achieved_pos"] = len(positives)
    fun_obj["achieved_neg"] = len(negatives)
    fun_obj["achieved_by_method"] = dict(Counter(r.get("acquisition_method", "") for r in positives.values()))
    fun_obj["watermark_stripped_count"] = sum(1 for r in positives.values() if r.get("watermark_stripped"))
    fun_obj["with_companions_count"] = sum(1 for r in positives.values() if r.get("companion_files"))
    fun_obj["top_journals"] = Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12)
    fd = fun_obj.setdefault("funnel", {})
    for k, v in funnel_new.items():
        fd[k] = int(fd.get(k, 0)) + int(v)
    eng.write_json_atomic(SDir / "shard_positives.json", pos_obj)
    eng.write_json_atomic(SDir / "shard_negatives.json", neg_obj)
    eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
    print("DONE2 counts:", dict(Counter(r['modality'] for r in positives.values())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
