"""Full integrity self-check for s4 final manifests -> scripts/selfcheck.json."""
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


supp3 = _load(SHARD / "scripts" / "supplement3.py", "supp3_verify")
QUOTAS = {"image_reuse": 20, "image_tamper": 16, "table_source_data": 20,
          "stats_inconsistency": 30, "text_papermill": 12, "citation_metadata": 12}


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def audit_task(args):
    kind, rec = args
    p = Path(rec["pdf_path"])
    # manifest-setting replication: pos visual-red on, neg off (engine pairing rule)
    a = sl.audit_pdf(p, check_visual_red=(kind == "pos"))
    a_true = sl.audit_pdf(p, check_visual_red=True) if kind == "neg" else None
    return kind, rec["doi"], a["clean"], (a_true["clean"] if a_true else a["clean"]), a["sha256"], a["reject_reasons"]


def main() -> int:
    pos = load_json(SHARD / "shard_positives.json")["positives"]
    neg = load_json(SHARD / "shard_negatives.json")["negatives"]
    funnel = load_json(SHARD / "shard_funnel.json")
    notices = load_json(SHARD / "shard_notices.json") if (SHARD / "shard_notices.json").exists() else {"notices": []}

    pos_dois = [r["doi"].lower() for r in pos]
    neg_dois = [r["doi"].lower() for r in neg]
    pos_shas = [r["pdf_sha256"] for r in pos]
    neg_shas = [r["pdf_sha256"] for r in neg]
    counts = Counter(r["modality"] for r in pos)
    neg_counts = Counter(r["modality"] for r in neg)

    tasks = [("pos", r) for r in pos] + [("neg", r) for r in neg]
    audit_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(audit_task, tasks):
            audit_results.append({
                "kind": res[0], "doi": res[1], "clean_manifest_setting": res[2],
                "clean_visual_true": res[3], "sha256": res[4], "reject_reasons": res[5],
            })

    title_mismatch = []
    for r in pos:
        if not supp3.verify_pdf_matches(Path(r["pdf_path"]), r.get("title") or "", r["doi"]):
            title_mismatch.append(r["doi"])

    tmp_files = [str(p) for d in ("pos_pdfs", "neg_pdfs") for p in (SHARD / d).glob("_tmp_*")]
    manifest_paths = {str(Path(r["pdf_path"]).resolve()) for r in pos + neg}
    orphans = []
    for d in ("pos_pdfs", "neg_pdfs"):
        for p in (SHARD / d).glob("*.pdf"):
            if str(p.resolve()) not in manifest_paths:
                orphans.append(str(p))
    missing = [r["pdf_path"] for r in pos + neg if not Path(r["pdf_path"]).exists()]
    missing_companions = [f for r in pos for f in (r.get("companion_files") or []) if not Path(f).exists()]

    summary = {
        "pos_count": len(pos), "neg_count": len(neg),
        "by_modality_pos": dict(counts), "by_modality_neg": dict(neg_counts),
        "quota_deviation_pos": {m: counts[m] - QUOTAS[m] for m in QUOTAS},
        "dup_pos_doi": [d for d, c in Counter(pos_dois).items() if c > 1],
        "dup_neg_doi": [d for d, c in Counter(neg_dois).items() if c > 1],
        "pos_neg_doi_overlap": sorted(set(pos_dois) & set(neg_dois)),
        "dup_pos_sha": [d for d, c in Counter(pos_shas).items() if c > 1],
        "dup_neg_sha": [d for d, c in Counter(neg_shas).items() if c > 1],
        "pos_neg_sha_overlap": sorted(set(pos_shas) & set(neg_shas)),
        "missing_pdfs": missing,
        "tmp_files": tmp_files,
        "orphan_pdfs": orphans,
        "missing_companions": missing_companions,
        "audit_clean_manifest_setting": sum(1 for a in audit_results if a["clean_manifest_setting"]),
        "audit_clean_visual_true": sum(1 for a in audit_results if a["clean_visual_true"]),
        "audit_failures": [a for a in audit_results if not a["clean_manifest_setting"]],
        "audit_sha_match_manifest": all(
            next(a["sha256"] for a in audit_results if a["doi"] == r["doi"] and a["kind"] == k) == r["pdf_sha256"]
            for k, lst in (("pos", pos), ("neg", neg)) for r in lst
        ),
        "title_mismatch_suspects": title_mismatch,
        "crossref_preprint_residue": [r["doi"] for r in pos if "crossref_preprint" in str(r.get("sub_source", ""))],
        "paired_1to1": set(r["doi"] for r in pos) == {r["pos_doi"] for r in neg},
        "notices_count": len(notices.get("notices", [])),
        "notices_stats": notices.get("stats", {}),
        "funnel_achieved": {"pos": funnel.get("achieved_pos"), "neg": funnel.get("achieved_neg"), "by_modality": funnel.get("achieved_by_modality")},
        "companions_referenced": sum(1 for r in pos if r.get("companion_files")),
    }
    out = {"summary": summary, "audits": audit_results}
    p = SHARD / "scripts" / "selfcheck.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1)[:5000], flush=True)
    ok = (
        summary["pos_count"] == 110 and summary["neg_count"] == 110
        and not summary["dup_pos_doi"] and not summary["dup_neg_doi"] and not summary["pos_neg_doi_overlap"]
        and not summary["dup_pos_sha"] and not summary["dup_neg_sha"] and not summary["pos_neg_sha_overlap"]
        and not missing and not tmp_files and not orphans
        and summary["audit_clean_manifest_setting"] == 220 and summary["paired_1to1"]
        and not summary["crossref_preprint_residue"] and summary["notices_count"] == 110
    )
    print("SELFCHECK_OK" if ok else "SELFCHECK_HAS_ISSUES", flush=True)
    return 0 if ok else 4


if __name__ == "__main__":
    raise SystemExit(main())
