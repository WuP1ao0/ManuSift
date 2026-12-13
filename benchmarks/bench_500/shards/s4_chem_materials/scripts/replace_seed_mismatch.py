"""Replace one Pilot-50 seed mismatch (10.1063/5.0086638: PDF is an unrelated
MPRA paper) with a title-verified stats_inconsistency pool candidate."""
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


run_shard = _load(SCRIPTS / "01_run_shard.py", "run_shard_repl")
supp1 = _load(SHARD / "scripts" / "supplement_image.py", "supp1_repl")
supp3 = _load(SHARD / "scripts" / "supplement3.py", "supp3_repl")
BAD = "10.1063/5.0086638"
MOD = "stats_inconsistency"


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    positives = {r["doi"]: r for r in load_json(SHARD / "shard_positives.json")["positives"]}
    negatives = {r["pos_doi"]: r for r in load_json(SHARD / "shard_negatives.json")["negatives"]}
    bad = positives.pop(BAD)
    print(f"removing {BAD} mod={bad['modality']} src={bad.get('sub_source')}", flush=True)
    Path(bad["pdf_path"]).unlink(missing_ok=True)
    n = negatives.pop(BAD, None)
    if n:
        print(f"removing paired neg {n['doi']}", flush=True)
        Path(n["pdf_path"]).unlink(missing_ok=True)

    cands = [c for c in pool["candidates"] if c["modality"] == MOD and c["doi"] not in positives and c["doi"] != BAD]
    oa_map: dict[str, dict] = {}
    with sl.make_client(15.0) as client:
        oa_map.update(sl.openalex_batch_by_dois(client, [c["doi"] for c in cands[:400]], SHARD / "http_cache"))
    cands.sort(key=lambda c: (0 if (((oa_map.get(c["doi"]) or {}).get("open_access") or {}).get("is_oa")) else 1, supp1.priority(c)))
    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in negatives.values()}
    used_dois = set(positives.keys()) | {r["doi"] for r in negatives.values()}
    replacement = None
    idx = 0
    while replacement is None and idx < len(cands):
        chunk = cands[idx:idx + 12]
        idx += 12
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(run_shard.acquire_one_positive, c, oa_map.get(c["doi"]), SHARD / "pos_pdfs", SHARD / "companions", SHARD / "http_cache", True): c for c in chunk}
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                if not res.get("clean") or res["pdf_sha256"] in used_shas:
                    if res.get("clean"):
                        Path(res["pdf_path"]).unlink(missing_ok=True)
                    continue
                if not supp3.verify_pdf_matches(Path(res["pdf_path"]), res.get("title") or "", res["doi"]):
                    print(f"reject mismatch {res['doi']}", flush=True)
                    Path(res["pdf_path"]).unlink(missing_ok=True)
                    continue
                res["sub_source"] = f"replace_seed_mismatch:{res.get('sub_source')}"
                replacement = res
                print(f"REPLACEMENT {res['doi']} via {res['sub_source']}", flush=True)
                break
        print(f"tried={idx}", flush=True)
    if replacement is None:
        print("ERROR no replacement found", flush=True)
        return 5
    positives[replacement["doi"]] = replacement
    nrec = run_shard.pair_one_negative(replacement, SHARD / "neg_pdfs", SHARD / "http_cache", used_dois | {replacement["doi"]}, used_shas | {replacement["pdf_sha256"]})
    if not nrec:
        print("ERROR pairing replacement failed", flush=True)
        return 6
    negatives[nrec["pos_doi"]] = nrec
    print(f"paired -> {nrec['doi']}", flush=True)
    counts = Counter(r["modality"] for r in positives.values())
    quotas = load_json(SHARD / "shard_positives.json")["modality_quotas"]
    write_json(SHARD / "shard_positives.json", {
        "shard": "s4_chem_materials", "domain": "chem_materials", "target_pos": 110,
        "modality_quotas": quotas, "achieved_by_modality": dict(counts),
        "positives": list(positives.values()),
    })
    write_json(SHARD / "shard_negatives.json", {
        "shard": "s4_chem_materials", "paired_count": len(negatives),
        "positive_count": len(positives), "negatives": list(negatives.values()),
    })
    assert len(positives) == 110 and len(negatives) == 110 and set(positives) == set(negatives)
    funnel = load_json(SHARD / "shard_funnel.json")
    funnel["achieved_pos"] = len(positives)
    funnel["achieved_neg"] = len(negatives)
    funnel["achieved_by_modality"] = dict(counts)
    funnel["achieved_by_method"] = dict(Counter(r["acquisition_method"] for r in positives.values()))
    funnel["watermark_stripped_count"] = sum(1 for r in positives.values() if r.get("watermark_stripped"))
    funnel["top_journals"] = Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12)
    funnel.setdefault("funnel", {})["seed_mismatch_removed_10_1063_5_0086638"] = 1
    write_json(SHARD / "shard_funnel.json", funnel)
    print("DONE replacement finalized", dict(counts), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
