"""Step 4 integrity self-check for shard s5 (own dir only; reads other pools/manifests).

Deletes unreferenced orphan PDFs and _tmp_* leftovers inside pos_pdfs/neg_pdfs
and the diagnostic tmp dirs under scripts/, then asserts:
70 pos / 70 neg, 1:1 pairing, all files exist, clean==True, zero DOI/SHA-256
duplicates (within and across pos/neg), recorded SHA matches recomputed SHA,
companions exist, no DOI conflict with other shards' pools/manifests,
notices cover all 70 positives. Writes scripts/verify_result.json.
"""
from __future__ import annotations

import json
import shutil
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(r"D:\ManuSift\benchmarks\bench_500\scripts")))
import shard_lib as sl  # noqa: E402

SHARD = "s5_psych_econ_social"
BENCH = Path(r"D:\ManuSift\benchmarks\bench_500")
SDir = BENCH / "shards" / SHARD


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> int:
    pos_obj = load(SDir / "shard_positives.json")
    neg_obj = load(SDir / "shard_negatives.json")
    fun = load(SDir / "shard_funnel.json")
    pool = load(BENCH / "shard_pools" / f"{SHARD}_pool.json")
    quotas = pool["modality_quotas"]
    positives = pos_obj["positives"]
    negatives = neg_obj["negatives"]
    fails: list[str] = []
    warns: list[str] = []
    cleaned: list[str] = []

    def check(cond, msg):
        if not cond:
            fails.append(msg)
        print(("PASS " if cond else "FAIL ") + msg, flush=True)

    # cleanup: diag tmp dirs + orphans + _tmp_* in pdf dirs
    for dname in ("_diag_tmp", "_supp2_tmp"):
        d = SDir / "scripts" / dname
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            cleaned.append(f"removed scripts/{dname}")
    for sub, records in (("pos_pdfs", positives), ("neg_pdfs", negatives)):
        d = SDir / sub
        referenced = {Path(r["pdf_path"]).name.lower() for r in records}
        for f in sorted(d.iterdir()):
            if f.name.lower().startswith("_tmp_") or f.name.lower() not in referenced:
                f.unlink(missing_ok=True)
                cleaned.append(f"removed orphan/tmp {sub}/{f.name}")

    check(len(positives) == 70, f"positives == 70 (got {len(positives)})")
    check(len(negatives) == 70, f"negatives == 70 (got {len(negatives)})")
    check(fun.get("achieved_pos") == 70 and fun.get("achieved_neg") == 70,
          f"funnel achieved 70/70 (got {fun.get('achieved_pos')}/{fun.get('achieved_neg')})")

    pos_dois = [sl.norm_doi(r["doi"]) for r in positives]
    neg_dois = [sl.norm_doi(r["doi"]) for r in negatives]
    check(len(set(pos_dois)) == len(pos_dois), "positive DOIs unique")
    check(len(set(neg_dois)) == len(neg_dois), "negative DOIs unique")
    check(not (set(pos_dois) & set(neg_dois)), "no positive/negative DOI overlap")
    pos_shas = [r["pdf_sha256"] for r in positives]
    neg_shas = [r["pdf_sha256"] for r in negatives]
    check(len(set(pos_shas)) == len(pos_shas), "positive SHA-256 unique")
    check(len(set(neg_shas)) == len(neg_shas), "negative SHA-256 unique")
    check(not (set(pos_shas) & set(neg_shas)), "no positive/negative SHA-256 overlap")

    paired_pos = [sl.norm_doi(r["pos_doi"]) for r in negatives]
    check(sorted(paired_pos) == sorted(pos_dois), "1:1 pairing: every positive has exactly one negative")
    check(all(r.get("clean") is True for r in positives), "all positives clean==True")
    check(all(r.get("clean") is True for r in negatives), "all negatives clean==True")

    sha_mismatch = []
    missing = []
    for r in positives + negatives:
        p = Path(r["pdf_path"])
        if not p.exists():
            missing.append(str(p))
            continue
        if sl.sha256_file(p) != r["pdf_sha256"]:
            sha_mismatch.append(r["doi"])
    check(not missing, f"all 140 referenced PDFs exist (missing={len(missing)})")
    check(not sha_mismatch, f"recomputed SHA-256 matches manifest for all PDFs (mismatch={sha_mismatch})")

    for sub in ("pos_pdfs", "neg_pdfs"):
        files = sorted(f.name for f in (SDir / sub).iterdir() if f.is_file())
        n_good = 70
        check(len(files) == n_good and not any(f.lower().startswith("_tmp_") for f in files),
              f"{sub}: exactly {n_good} PDFs, no _tmp_* (got {len(files)})")

    comp_missing = [cf for r in positives for cf in (r.get("companion_files") or []) if not Path(cf).exists()]
    check(not comp_missing, f"all companion files exist (missing={len(comp_missing)})")

    # cross-shard DOI conflict (read-only)
    foreign: set[str] = set()
    for pp in (BENCH / "shard_pools").glob("*_pool.json"):
        if pp.name.startswith(SHARD):
            continue
        d = load(pp)
        for c in (d.get("candidates") or []) + (d.get("pilot_seeds") or []):
            if c.get("doi"):
                foreign.add(sl.norm_doi(c["doi"]))
    for mp in list((BENCH / "shards").glob("*/shard_positives.json")) + list((BENCH / "shards").glob("*/shard_negatives.json")):
        if SHARD in str(mp):
            continue
        d = load(mp)
        for r in d.get("positives") or d.get("negatives") or []:
            if r.get("doi"):
                foreign.add(sl.norm_doi(r["doi"]))
    conflicts = (set(pos_dois) | set(neg_dois)) & foreign
    check(not conflicts, f"zero DOI conflicts with other 5 shards (conflicts={sorted(conflicts)[:5]})")

    counts = Counter(r["modality"] for r in positives)
    quotas_table = {m: {"quota": quotas.get(m), "achieved": counts.get(m, 0)} for m in sorted(set(quotas) | set(counts))}
    journals = Counter(r.get("journal") or "(unknown)" for r in positives)
    max_share = max(journals.values()) / max(1, len(positives))

    notices_path = SDir / "shard_notices.json"
    notices = load(notices_path) if notices_path.exists() else []
    n_dois = {sl.norm_doi(x["doi"]) for x in notices}
    check(len(notices) == 70 and n_dois == set(pos_dois), "notices cover exactly the 70 positives")
    notice_stats = {
        "with_notice_doi": sum(1 for x in notices if x.get("notice_doi")),
        "crossref_verified": sum(1 for x in notices if x.get("crossref_verified")),
        "with_notice_text": sum(1 for x in notices if x.get("notice_text")),
        "with_notice_pmcid": sum(1 for x in notices if x.get("notice_pmcid")),
        "with_rw_reason": sum(1 for x in notices if x.get("rw_reason_all")),
        "notice_sources": dict(Counter(x.get("notice_source") or "(none)" for x in notices)),
    }

    result = {
        "shard": SHARD,
        "positives": len(positives),
        "negatives": len(negatives),
        "quotas": quotas_table,
        "methods": dict(Counter(r.get("acquisition_method") for r in positives)),
        "watermark_stripped": sum(1 for r in positives if r.get("watermark_stripped")),
        "with_companions": sum(1 for r in positives if r.get("companion_files")),
        "companion_files_total": sum(len(r.get("companion_files") or []) for r in positives),
        "top_journal": journals.most_common(1),
        "max_journal_share": round(max_share, 4),
        "notice_stats": notice_stats,
        "cleaned": cleaned,
        "fails": fails,
        "ok": not fails,
    }
    (SDir / "scripts" / "verify_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1)[:4000])
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
