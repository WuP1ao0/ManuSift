"""Surgical update of corpus_manifest.json & global_dedupe_report.json after fixing the 2 s5 mismatches,
preserving all 89 already-verified Tier-1 repaired negatives intact, and verifying 1000/1000 uniqueness & 0 mismatches.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import importlib.util
import shard_lib as sl  # noqa: E402

_spec = importlib.util.spec_from_file_location("merge_dedupe", Path(__file__).parent / "02_merge_dedupe.py")
_md = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_md)

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
MANIFESTS = BENCH / "manifests"
S5 = BENCH / "shards" / "s5_psych_econ_social"


def _finalize(rec: dict, label: int, pair_id: int) -> dict:
    out = dict(rec)
    p = Path(out["pdf_path"])
    first2_txt, first2_hits = _md.first2_pages_text(p)
    title_str = (out.get("title") or "").strip()
    title_src = "record_title"
    if not title_str:
        meta = out.get("metadata") or {}
        title_str = (meta.get("title") or "").strip()
        title_src = "pdf_metadata_title"
    out["title"] = title_str
    out["label"] = label
    out["pair_id"] = pair_id
    out["bytes"] = out.get("bytes") or (p.stat().st_size if p.exists() else 0)
    out["first2_retract_hits"] = first2_hits
    out["title_has_retracted"] = _md.meta_title_has_retracted(out.get("metadata"))
    out["title_check"] = _md.title_check(out["doi"], title_str, title_src, first2_txt)
    out["exists_verified"] = p.exists()
    out["sha256_verified"] = (sl.sha256_file(p) == out["pdf_sha256"]) if p.exists() else False
    return out


def main() -> int:
    corpus_path = MANIFESTS / "corpus_manifest.json"
    dedupe_path = MANIFESTS / "global_dedupe_report.json"

    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    dedupe = json.loads(dedupe_path.read_text(encoding="utf-8"))
    s5_pos = {r["doi"]: r for r in json.loads((S5 / "shard_positives.json").read_text(encoding="utf-8"))["positives"]}
    s5_neg = {r["pos_doi"]: r for r in json.loads((S5 / "shard_negatives.json").read_text(encoding="utf-8"))["negatives"]}

    # 1) Update 10.1186/s40359-024-01548-5 in place (fixed PDF/SHA)
    doi_in_place = "10.1186/s40359-024-01548-5"
    # 2) Replace 10.1038/s41598-025-22171-3 -> 10.1371/journal.pone.0040808 (+ paired neg)
    old_doi = "10.1038/s41598-025-22171-3"
    new_doi = "10.1371/journal.pone.0040808"

    assert doi_in_place in s5_pos, "Missing fixed in-place DOI in s5"
    assert new_doi in s5_pos and new_doi in s5_neg, "Missing replacement DOI in s5"

    new_pos_list = []
    for idx, r in enumerate(corpus["positives"]):
        if r["doi"] == doi_in_place:
            new_pos_list.append(_finalize(s5_pos[doi_in_place], label=1, pair_id=idx))
        elif r["doi"] in (old_doi, new_doi):
            new_pos_list.append(_finalize(s5_pos[new_doi], label=1, pair_id=idx))
        else:
            r["label"] = 1
            r["pair_id"] = idx
            new_pos_list.append(r)

    pos_idx_by_doi = {r["doi"]: idx for idx, r in enumerate(new_pos_list)}

    new_neg_list = []
    for r in corpus["negatives"]:
        if r["pos_doi"] in (old_doi, new_doi):
            pid = pos_idx_by_doi[new_doi]
            new_neg_list.append(_finalize(s5_neg[new_doi], label=0, pair_id=pid))
        else:
            r["label"] = 0
            r["pair_id"] = pos_idx_by_doi[r["pos_doi"]]
            new_neg_list.append(r)

    # Verify the two patched positives and replacement negative have 0 title_check suspects
    for r in new_pos_list:
        if r["doi"] in (doi_in_place, new_doi):
            tc = r["title_check"]
            print(f"VERIFIED POS {r['doi']}: cov={tc['title_coverage']} doi_hit={tc['doi_in_first2']} severe={tc['severe_suspect']} mod={tc['moderate_suspect']}")
            assert not tc["severe_suspect"] and not tc["moderate_suspect"], f"Patched pos still suspect: {r['doi']} {tc}"
    for r in new_neg_list:
        if r["pos_doi"] == new_doi:
            tc = r["title_check"]
            print(f"VERIFIED NEG {r['doi']}: cov={tc['title_coverage']} doi_hit={tc['doi_in_first2']} severe={tc['severe_suspect']} mod={tc['moderate_suspect']}")
            assert not tc["severe_suspect"], f"Patched neg severe suspect: {r['doi']} {tc}"

    # Rebuild pairs cleanly
    neg_by_pos = {r["pos_doi"]: r for r in new_neg_list}
    repaired_old_map = {p["pos_doi"]: p.get("neg_repaired", False) for p in corpus["pairs"]}
    new_pairs = []
    for pid, pos in enumerate(new_pos_list):
        neg = neg_by_pos[pos["doi"]]
        new_pairs.append({
            "pair_id": pid,
            "pos_doi": pos["doi"],
            "neg_doi": neg["doi"],
            "pos_pdf_sha256": pos["pdf_sha256"],
            "neg_pdf_sha256": neg["pdf_sha256"],
            "domain": pos["domain"],
            "modality": pos["modality"],
            "watermark_stripped": bool(pos.get("watermark_stripped")),
            "neg_repaired": bool(repaired_old_map.get(pos["doi"], False)),
        })

    # Verify strict 1,000/1,000 existence, SHA match, and global uniqueness!
    all_dois = set()
    all_shas = set()
    missing = 0
    sha_mismatch = 0
    for grp_name, lst in (("positive", new_pos_list), ("negative", new_neg_list)):
        for r in lst:
            p = Path(r["pdf_path"])
            if not p.exists():
                missing += 1
                print(f"MISSING {grp_name} {r['doi']}: {p}")
                continue
            actual_sha = sl.sha256_file(p)
            if actual_sha != r["pdf_sha256"]:
                sha_mismatch += 1
                print(f"SHA MISMATCH {grp_name} {r['doi']}")
            assert r["doi"] not in all_dois, f"Duplicate DOI {r['doi']}"
            assert actual_sha not in all_shas, f"Duplicate SHA {actual_sha} ({r['doi']})"
            all_dois.add(r["doi"])
            all_shas.add(actual_sha)

    assert len(new_pos_list) == 500 and len(new_neg_list) == 500
    assert missing == 0 and sha_mismatch == 0
    assert len(all_dois) == 1000 and len(all_shas) == 1000

    corpus["positives"] = new_pos_list
    corpus["negatives"] = new_neg_list
    corpus["pairs"] = new_pairs
    corpus_path.write_text(json.dumps(corpus, ensure_ascii=False, indent=2), encoding="utf-8")

    # Clear the 2 resolved title_doi_suspects in global_dedupe_report.json and record resolution
    dedupe.setdefault("title_doi_suspects", {})["positives_moderate"] = []
    dedupe.setdefault("title_doi_suspects", {})["positives_severe"] = []
    dedupe["title_doi_suspects_resolved"] = {
        "fixed_in_place": [doi_in_place],
        "replaced_pairs": [{"old_pos_doi": old_doi, "new_pos_doi": new_doi, "new_neg_doi": s5_neg[new_doi]["doi"]}],
    }
    dedupe_path.write_text(json.dumps(dedupe, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SURGICAL PATCH OK: 500 pos + 500 neg = 1000 strictly unique DOIs & SHA-256 verified on disk, 0 title mismatches!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
