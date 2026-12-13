"""Shard s5 supplement: retry unused pool candidates in gap modalities.

Gap modalities vs quota: image_reuse (1/8), image_tamper (4/8),
stats_inconsistency (14/18). Surplus: table_source_data 26/18,
text_papermill 16/9. New clean positives in gap modalities (with a
freshly paired hard negative each) swap out surplus-modality positives
(non-pilot first), keeping totals at 70 pos / 70 neg.

Only reads: own pool + other shards' pools/manifests (conflict check).
Only writes: this shard dir. Reuses shared engine functions read-only.
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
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


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def other_shard_dois() -> set[str]:
    dois: set[str] = set()
    for pp in sorted((BENCH / "shard_pools").glob("*_pool.json")):
        if pp.name.startswith(SHARD):
            continue
        try:
            d = load_json(pp)
        except Exception:
            continue
        for c in d.get("candidates", []) or []:
            if c.get("doi"):
                dois.add(sl.norm_doi(c["doi"]))
        for s in d.get("pilot_seeds", []) or []:
            if s.get("doi"):
                dois.add(sl.norm_doi(s["doi"]))
    for mp in sorted((BENCH / "shards").glob("*/shard_positives.json")):
        if SHARD in str(mp):
            continue
        try:
            d = load_json(mp)
        except Exception:
            continue
        for r in d.get("positives", []) or []:
            if r.get("doi"):
                dois.add(sl.norm_doi(r["doi"]))
    for mp in sorted((BENCH / "shards").glob("*/shard_negatives.json")):
        if SHARD in str(mp):
            continue
        try:
            d = load_json(mp)
        except Exception:
            continue
        for r in d.get("negatives", []) or []:
            if r.get("doi"):
                dois.add(sl.norm_doi(r["doi"]))
    return dois


def main() -> int:
    pool = load_json(POOL_PATH)
    quotas: dict = dict(pool["modality_quotas"])
    pos_obj = load_json(SDir / "shard_positives.json")
    neg_obj = load_json(SDir / "shard_negatives.json")
    fun_obj = load_json(SDir / "shard_funnel.json")
    positives: dict[str, dict] = {r["doi"]: r for r in pos_obj["positives"]}
    negatives: dict[str, dict] = {r["pos_doi"]: r for r in neg_obj["negatives"]}
    pos_dir, neg_dir = SDir / "pos_pdfs", SDir / "neg_pdfs"
    comp_dir, cache_dir = SDir / "companions", SDir / "http_cache"
    for d in (pos_dir, neg_dir, comp_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)

    counts = Counter(r["modality"] for r in positives.values())
    gaps = {m: max(0, quotas.get(m, 0) - counts.get(m, 0)) for m in GAP_MODS}
    print("counts:", dict(counts))
    print("gaps:", gaps, flush=True)
    if not any(gaps.values()):
        print("no gaps; nothing to do")
        return 0

    foreign = other_shard_dois()
    used_pos_dois = {sl.norm_doi(d) for d in positives}
    cands = []
    for c in pool.get("candidates", []):
        if c.get("modality") not in GAP_MODS:
            continue
        if gaps.get(c["modality"], 0) <= 0:
            continue
        nd = sl.norm_doi(c["doi"])
        if nd in used_pos_dois or nd in foreign:
            continue
        cands.append(c)
    print(f"unused gap candidates (foreign-filtered): {len(cands)} "
          f"{dict(Counter(c['modality'] for c in cands))}", flush=True)

    # OpenAlex OA pre-filter
    oa_map: dict[str, dict] = {}
    if cands:
        with sl.make_client(15.0) as client:
            oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in cands], cache_dir)
    to_try = []
    funnel_new: Counter = Counter()
    for c in cands:
        w = oa_map.get(c["doi"]) or oa_map.get(sl.norm_doi(c["doi"]))
        oa = (w or {}).get("open_access") or {}
        if not w or not oa.get("is_oa"):
            funnel_new["supp_not_oa"] += 1
            continue
        to_try.append((c, w))
    # also try image candidates without OA flag via Unpaywall inside acquire (small N)
    print(f"OA-filtered to try: {len(to_try)}", flush=True)

    def attempt(item):
        cand, w = item
        try:
            return eng.acquire_one_positive(cand, w, pos_dir, comp_dir, cache_dir, True)
        except Exception as e:  # noqa: BLE001
            return {"doi": cand["doi"], "modality": cand["modality"], "clean": False,
                    "error": repr(e)[:300]}

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for fut in concurrent.futures.as_completed([ex.submit(attempt, it) for it in to_try]):
            r = fut.result()
            results.append(r)
            if r.get("clean"):
                funnel_new[f"supp_clean_{r['modality']}"] += 1
                print(f"CLEAN {r['modality']} {r['doi']}", flush=True)
            else:
                funnel_new["supp_failed"] += 1
    print("acquire done; clean:", [r["doi"] for r in results if r.get("clean")], flush=True)

    existing_shas = {r["pdf_sha256"] for r in positives.values()}
    # deterministic order per modality, capped at gap size
    selected: list[dict] = []
    taken = Counter()
    for mod in GAP_MODS:
        pool_clean = sorted([r for r in results if r.get("clean") and r["modality"] == mod],
                            key=lambda r: r["doi"])
        for r in pool_clean:
            if taken[mod] >= gaps[mod]:
                break
            if r["pdf_sha256"] in existing_shas or sl.norm_doi(r["doi"]) in used_pos_dois:
                Path(r["pdf_path"]).unlink(missing_ok=True)
                funnel_new["supp_dup_discarded"] += 1
                continue
            selected.append(r)
            taken[mod] += 1
            existing_shas.add(r["pdf_sha256"])
    # discard non-selected clean downloads (delete pdf + companions)
    sel_dois = {r["doi"] for r in selected}
    for r in results:
        if r.get("clean") and r["doi"] not in sel_dois:
            Path(r["pdf_path"]).unlink(missing_ok=True)
            for cf in r.get("companion_files") or []:
                Path(cf).unlink(missing_ok=True)
            funnel_new["supp_excess_discarded"] += 1
    print(f"selected new positives: {[(r['modality'], r['doi']) for r in selected]}", flush=True)
    if not selected:
        fun_obj.setdefault("funnel", {}).update({k: int(v) for k, v in funnel_new.items()})
        eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
        print("no new positives; funnel updated only")
        return 0

    # Pair negatives for selected (used sets include soon-to-be-removed surplus pairs)
    used_dois = {sl.norm_doi(d) for d in positives} | {sl.norm_doi(r["doi"]) for r in negatives.values()}
    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in negatives.values()}
    paired: list[tuple[dict, dict]] = []
    for r in selected:
        neg = eng.pair_one_negative(r, neg_dir, cache_dir, used_dois, used_shas)
        if neg:
            paired.append((r, neg))
            used_dois.add(sl.norm_doi(neg["doi"]))
            print(f"PAIRED {r['doi']} -> neg {neg['doi']} ({neg['match_tier']})", flush=True)
        else:
            Path(r["pdf_path"]).unlink(missing_ok=True)
            for cf in r.get("companion_files") or []:
                Path(cf).unlink(missing_ok=True)
            funnel_new["supp_pair_failed_discarded"] += 1
            print(f"PAIR FAILED, discarded {r['doi']}", flush=True)
    if not paired:
        fun_obj.setdefault("funnel", {}).update({k: int(v) for k, v in funnel_new.items()})
        eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
        print("no pairs; funnel updated only")
        return 0

    # Choose surplus removals: modality above quota; non-pilot first, stripped first
    def surplus_candidates():
        cur = Counter(r["modality"] for r in positives.values())
        excess = {m: cur.get(m, 0) - quotas.get(m, 0) for m in cur if cur.get(m, 0) > quotas.get(m, 0)}
        cands_r = [r for r in positives.values() if excess.get(r["modality"], 0) > 0]
        cands_r.sort(key=lambda r: (r.get("acquisition_method") == "pilot_50_seed",
                                    not r.get("watermark_stripped", False),
                                    r["doi"]))
        return cands_r, excess

    removals, excess = surplus_candidates()
    need = len(paired)
    print(f"surplus excess: {excess}; removing {need} surplus positives", flush=True)
    assert len(removals) >= need, f"not enough surplus to swap: {len(removals)} < {need}"
    removed = removals[:need]
    # removals must respect per-modality excess when taking in order
    taken_rem = Counter()
    final_removals = []
    for r in removals:
        if taken_rem[r["modality"]] >= excess.get(r["modality"], 0):
            continue
        final_removals.append(r)
        taken_rem[r["modality"]] += 1
        if len(final_removals) >= need:
            break
    assert len(final_removals) == need
    for r in final_removals:
        neg_r = negatives.pop(r["doi"], None)
        if neg_r:
            Path(neg_r["pdf_path"]).unlink(missing_ok=True)
        Path(r["pdf_path"]).unlink(missing_ok=True)
        for cf in r.get("companion_files") or []:
            Path(cf).unlink(missing_ok=True)
        positives.pop(r["doi"], None)
        funnel_new["supp_swapped_out"] += 1
        print(f"SWAP OUT {r['modality']} {r['doi']}", flush=True)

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
    fdict = fun_obj.setdefault("funnel", {})
    for k, v in funnel_new.items():
        fdict[k] = int(fdict.get(k, 0)) + int(v)

    eng.write_json_atomic(SDir / "shard_positives.json", pos_obj)
    eng.write_json_atomic(SDir / "shard_negatives.json", neg_obj)
    eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
    print("DONE counts:", dict(Counter(r['modality'] for r in positives.values())))
    print("funnel_new:", dict(funnel_new))
    # persist attempt log for report
    logp = SDir / "scripts" / "supplement_attempts.json"
    logp.write_text(json.dumps({
        "new_results": [{k: r.get(k) for k in ("doi", "modality", "clean", "error")} for r in results],
        "selected": [r["doi"] for r, _ in paired],
        "swapped_out": [r["doi"] for r in final_removals],
        "funnel_new": dict(funnel_new),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
