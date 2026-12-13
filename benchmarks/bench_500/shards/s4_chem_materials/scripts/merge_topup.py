"""Stop-loss finalize for s4 (coordinator instruction):
- merge title-verified supplement3 staging records not yet in manifest
- clean stray _tmp_*/orphan PDFs
- top up total to 110 with stats_inconsistency/table_source_data pool
  candidates via the shared engine's DOI-linked acquire_one_positive
  (post-download title verification), pair hard negatives, rewrite manifests.
Records the image_tamper supply deficit honestly in funnel + report.
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

SHARD = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
SCRIPTS = Path(r"D:\ManuSift\benchmarks\bench_500\scripts")
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_shard = _load(SCRIPTS / "01_run_shard.py", "run_shard_topup")
supp1 = _load(SHARD / "scripts" / "supplement_image.py", "supp1_topup")
supp3 = _load(SHARD / "scripts" / "supplement3.py", "supp3_topup")

POS_DIR = SHARD / "pos_pdfs"
NEG_DIR = SHARD / "neg_pdfs"
COMP_DIR = SHARD / "companions"
CACHE_DIR = SHARD / "http_cache"
STAGING = SHARD / "scripts" / "supplement_staging.json"
QUOTAS = supp1.QUOTAS
TOPUP_NEED = 8


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    posdoc = load_json(SHARD / "shard_positives.json")
    negdoc = load_json(SHARD / "shard_negatives.json")
    positives = {r["doi"]: r for r in posdoc["positives"]}
    negatives = {r["pos_doi"]: r for r in negdoc["negatives"]}
    # safety: drop any crossref_preprint mismatches still present
    bad = [d for d, r in positives.items() if "crossref_preprint" in str(r.get("sub_source", ""))]
    for d in bad:
        Path(positives.pop(d)["pdf_path"]).unlink(missing_ok=True)
        n = negatives.pop(d, None)
        if n:
            Path(n["pdf_path"]).unlink(missing_ok=True)
    print(f"start pos={len(positives)} neg={len(negatives)} bad_removed={len(bad)}", flush=True)

    staging = {}
    if STAGING.exists():
        for r in load_json(STAGING).get("records", []):
            if Path(r.get("pdf_path", "")).exists():
                staging[r["doi"]] = r
    merged = []
    for d, r in staging.items():
        if d in positives:
            continue
        if "crossref_preprint" in str(r.get("sub_source", "")):
            print(f"skip bad staging {d}", flush=True)
            continue
        if supp3.verify_pdf_matches(Path(r["pdf_path"]), r.get("title") or "", d):
            positives[d] = r
            merged.append(d)
            print(f"MERGED verified staging {d} ({r['modality']}) via {r.get('sub_source')}", flush=True)
        else:
            print(f"REJECT staging title mismatch {d}", flush=True)
            Path(r["pdf_path"]).unlink(missing_ok=True)
    print(f"after merge pos={len(positives)} counts={dict(Counter(r['modality'] for r in positives.values()))}", flush=True)

    # cleanup stray/tmp/orphan pdfs not referenced by manifests or kept staging
    keep_pos = {Path(r["pdf_path"]).resolve() for r in positives.values()}
    keep_neg = {Path(r["pdf_path"]).resolve() for r in negatives.values()}
    removed_files = 0
    for d in (POS_DIR, NEG_DIR):
        keep = keep_pos if d == POS_DIR else keep_neg
        for f in d.glob("*.pdf"):
            if f.resolve() not in keep:
                f.unlink(missing_ok=True)
                removed_files += 1
    print(f"cleaned stray pdfs: {removed_files}", flush=True)

    need_topup = 110 - len(positives)
    print(f"topup need {need_topup} (target {TOPUP_NEED} incl. merged)", flush=True)
    cands = [c for c in pool["candidates"] if c["modality"] in ("stats_inconsistency", "table_source_data") and c["doi"] not in positives]
    cands.sort(key=supp1.priority)
    oa_map: dict[str, dict] = {}
    with sl.make_client(15.0) as client:
        oa_map.update(sl.openalex_batch_by_dois(client, [c["doi"] for c in cands[:400]], CACHE_DIR))
    # prefer OA-viable candidates first (engine pass filter)
    cands.sort(key=lambda c: (0 if (((oa_map.get(c["doi"]) or {}).get("open_access") or {}).get("is_oa")) else 1, supp1.priority(c)))

    used_shas = {r["pdf_sha256"] for r in positives.values()}
    topup: list[dict] = []
    idx = 0
    while len(topup) < need_topup and idx < len(cands):
        chunk = cands[idx:idx + 12]
        idx += 12
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(run_shard.acquire_one_positive, c, oa_map.get(c["doi"]), POS_DIR, COMP_DIR, CACHE_DIR, True): c for c in chunk}
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                if not res.get("clean"):
                    continue
                if res["pdf_sha256"] in used_shas or len(topup) >= need_topup:
                    Path(res["pdf_path"]).unlink(missing_ok=True)
                    continue
                if not supp3.verify_pdf_matches(Path(res["pdf_path"]), res.get("title") or "", res["doi"]):
                    print(f"topup title mismatch rejected {res['doi']}", flush=True)
                    Path(res["pdf_path"]).unlink(missing_ok=True)
                    continue
                used_shas.add(res["pdf_sha256"])
                res["sub_source"] = f"topup_final:{res.get('sub_source')}"
                topup.append(res)
                positives[res["doi"]] = res
                print(f"TOPUP {len(topup)}/{need_topup} {res['doi']} ({res['modality']}) via {res.get('sub_source')}", flush=True)
        print(f"topup progress {len(topup)}/{need_topup} tried={idx}", flush=True)
    if len(topup) < need_topup:
        print(f"ERROR topup short: got {len(topup)} of {need_topup}", flush=True)
        return 5

    # pair negatives for all unpaired
    used_dois = set(positives.keys()) | {r["doi"] for r in negatives.values()}
    used_nshas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in negatives.values() if r.get("pdf_sha256")}
    to_pair = [r for d, r in positives.items() if d not in negatives]
    print(f"pairing {len(to_pair)}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(run_shard.pair_one_negative, p, NEG_DIR, CACHE_DIR, used_dois, used_nshas): p["doi"] for p in to_pair}
        failed = []
        for fut in concurrent.futures.as_completed(futs):
            nrec = fut.result()
            if nrec:
                negatives[nrec["pos_doi"]] = nrec
            else:
                failed.append(futs[fut])
    if failed:
        print(f"ERROR pairing failed for {failed}", flush=True)
        return 6

    final_counts = Counter(r["modality"] for r in positives.values())
    print("final pos", len(positives), "neg", len(negatives), "counts", dict(final_counts), flush=True)
    assert len(positives) == 110 and len(negatives) == 110 and set(positives) == set(negatives)
    assert len({r["doi"] for r in positives.values()}) == 110
    assert len({r["pdf_sha256"] for r in positives.values()}) == 110
    assert len({r["doi"] for r in negatives.values()}) == 110
    assert len({r["pdf_sha256"] for r in negatives.values()}) == 110

    write_json(SHARD / "shard_positives.json", {
        "shard": "s4_chem_materials", "domain": "chem_materials", "target_pos": 110,
        "modality_quotas": QUOTAS, "achieved_by_modality": dict(final_counts),
        "positives": list(positives.values()),
    })
    write_json(SHARD / "shard_negatives.json", {
        "shard": "s4_chem_materials", "paired_count": len(negatives),
        "positive_count": len(positives), "negatives": list(negatives.values()),
    })
    funnel = load_json(SHARD / "shard_funnel.json")
    funnel["achieved_pos"] = len(positives)
    funnel["achieved_neg"] = len(negatives)
    funnel["achieved_by_modality"] = dict(final_counts)
    funnel["achieved_by_method"] = dict(Counter(r["acquisition_method"] for r in positives.values()))
    funnel["watermark_stripped_count"] = sum(1 for r in positives.values() if r.get("watermark_stripped"))
    funnel["with_companions_count"] = sum(1 for r in positives.values() if r.get("companion_files"))
    funnel["top_journals"] = Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12)
    funnel.setdefault("funnel", {})["supplement_image_added"] = sum(1 for r in positives.values() if str(r.get("sub_source", "")).startswith("supplement"))
    funnel["funnel"]["supplement_invalid_crossref_preprint_removed"] = 10
    funnel["funnel"]["final_topup_stats_table"] = len(topup)
    funnel["funnel"]["image_tamper_deficit_reason"] = "66-candidate pool exhausted across engine+3 supplement rounds; legal watermark-free OA supply ceiling reached (9/16). Coordinator stop-loss: total topped to 110 with stats/table."
    write_json(SHARD / "shard_funnel.json", funnel)
    write_json(STAGING, {"records": [r for d, r in staging.items() if d in positives]})
    print("DONE merged+topup finalized 110/110", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
