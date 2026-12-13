"""Re-pair s5 negatives whose DOI collides with another shard's negative.

All 15 conflicts found by 08_conflicts.py are negative-vs-negative overlaps
(same-journal highly-cited papers chosen independently by every shard's
tier-1 pairing). Re-pair each affected positive with pair_one_negative(),
excluding ALL foreign DOIs (other pools + manifests) and foreign SHA-256s
from candidates. Falls back to keeping the old negative if re-pairing fails.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

SHARD = "s5_psych_econ_social"
ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SDir = BENCH / "shards" / SHARD
SCRIPTS = BENCH / "scripts"
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location("shard_engine", SCRIPTS / "01_run_shard.py")
eng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eng)


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> int:
    pos_obj = load(SDir / "shard_positives.json")
    neg_obj = load(SDir / "shard_negatives.json")
    fun_obj = load(SDir / "shard_funnel.json")
    positives = {r["doi"]: r for r in pos_obj["positives"]}
    negatives = {r["pos_doi"]: r for r in neg_obj["negatives"]}

    foreign_dois: set[str] = set()
    foreign_shas: set[str] = set()
    for pp in sorted((BENCH / "shard_pools").glob("*_pool.json")):
        if pp.name.startswith(SHARD):
            continue
        d = load(pp)
        for c in (d.get("candidates") or []) + (d.get("pilot_seeds") or []):
            if c.get("doi"):
                foreign_dois.add(sl.norm_doi(c["doi"]))
    for mp in sorted((BENCH / "shards").glob("*/shard_*.json")):
        if SHARD in str(mp) or mp.name not in ("shard_positives.json", "shard_negatives.json"):
            continue
        d = load(mp)
        if not isinstance(d, dict):
            continue
        for r in (d.get("positives") or d.get("negatives") or []):
            if r.get("doi"):
                foreign_dois.add(sl.norm_doi(r["doi"]))
            if r.get("pdf_sha256"):
                foreign_shas.add(r["pdf_sha256"])

    conflicting = [r for r in negatives.values() if sl.norm_doi(r["doi"]) in foreign_dois]
    print(f"conflicting negatives: {len(conflicting)}", flush=True)
    used_dois = ({sl.norm_doi(d) for d in positives}
                 | {sl.norm_doi(r["doi"]) for r in negatives.values()} | foreign_dois)
    used_shas = ({r["pdf_sha256"] for r in positives.values()}
                 | {r["pdf_sha256"] for r in negatives.values()} | foreign_shas)

    repaired, kept = [], []
    for old in sorted(conflicting, key=lambda r: r["pos_doi"]):
        pos = positives[old["pos_doi"]]
        new = eng.pair_one_negative(pos, SDir / "neg_pdfs", SDir / "http_cache", used_dois, used_shas)
        if new:
            Path(old["pdf_path"]).unlink(missing_ok=True)
            negatives[old["pos_doi"]] = new
            used_dois.add(sl.norm_doi(new["doi"]))
            used_shas.add(new["pdf_sha256"])
            repaired.append((old["pos_doi"], old["doi"], new["doi"]))
            print(f"REPAIRED {old['pos_doi']}: {old['doi']} -> {new['doi']} ({new['match_tier']})", flush=True)
        else:
            kept.append(old["doi"])
            print(f"REPAIR FAILED (kept old) {old['pos_doi']}: {old['doi']}", flush=True)

    neg_obj["negatives"] = sorted(negatives.values(), key=lambda r: r["pos_doi"])
    neg_obj["paired_count"] = len(negatives)
    neg_obj["positive_count"] = len(positives)
    fd = fun_obj.setdefault("funnel", {})
    fd["neg_repaired_cross_shard"] = int(fd.get("neg_repaired_cross_shard", 0)) + len(repaired)
    fd["neg_repair_failed_kept"] = int(fd.get("neg_repair_failed_kept", 0)) + len(kept)
    eng.write_json_atomic(SDir / "shard_negatives.json", neg_obj)
    eng.write_json_atomic(SDir / "shard_funnel.json", fun_obj)
    (SDir / "scripts" / "repair_log.json").write_text(json.dumps(
        {"repaired": repaired, "kept_conflicting": kept}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("repaired:", len(repaired), "kept:", len(kept))
    print("counts:", Counter(r["modality"] for r in positives.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
