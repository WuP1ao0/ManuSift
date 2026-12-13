"""Step 4: final integrity self-check for shard s1_bio_visual_text.

Verifies: counts by modality, 1:1 pairing, all PDF paths exist, no _tmp_*
residue, clean==True, zero DOI/SHA-256 duplicates (internal + cross),
on-disk SHA-256 matches recorded sha, journal diversity, methods/stripped
share, companions linked+exist, notices coverage. Writes audit summary
to stdout and ../shard_audit.json.
"""
import sys, json, hashlib, collections
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")

def sha(p):
    return sl.sha256_file(Path(p))

def main():
    pos_data = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))
    neg_data = json.loads((BASE / "shard_negatives.json").read_text(encoding="utf-8"))
    funnel = json.loads((BASE / "shard_funnel.json").read_text(encoding="utf-8"))
    notices = json.loads((BASE / "shard_notices.json").read_text(encoding="utf-8")) if (BASE / "shard_notices.json").exists() else []
    pos, neg = pos_data["positives"], neg_data["negatives"]
    out = {}
    out["pos_count"] = len(pos); out["neg_count"] = len(neg)
    out["pos_by_modality"] = dict(collections.Counter(p["modality"] for p in pos))
    out["neg_by_tier"] = dict(collections.Counter(n.get("match_tier") for n in neg))
    out["pos_by_method"] = dict(collections.Counter(p.get("acquisition_method") for p in pos))
    out["pos_watermark_stripped"] = sum(1 for p in pos if p.get("watermark_stripped"))
    out["pos_natural_clean"] = sum(1 for p in pos if not p.get("watermark_stripped"))
    out["distinct_pos_journals"] = len(set(p.get("journal") for p in pos))
    out["top_pos_journals"] = collections.Counter(p.get("journal") for p in pos).most_common(10)
    out["max_journal_share"] = max(collections.Counter(p.get("journal") for p in pos).values()) / len(pos)
    out["funnel"] = funnel
    # pairing
    pos_dois = [p["doi"].lower() for p in pos]
    neg_dois = [n["doi"].lower() for n in neg]
    pairs = [(n.get("pos_doi") or "").lower() for n in neg]
    out["paired_pos_count"] = len(set(pairs) & set(pos_dois))
    out["unpaired_pos"] = sorted(set(pos_dois) - set(pairs))
    out["orphan_neg_pos_refs"] = sorted(set(pairs) - set(pos_dois))
    out["dup_pos_doi"] = len(pos_dois) - len(set(pos_dois))
    out["dup_neg_doi"] = len(neg_dois) - len(set(neg_dois))
    out["cross_doi_overlap"] = len(set(pos_dois) & set(neg_dois))
    pos_shas = [p.get("pdf_sha256") for p in pos]; neg_shas = [n.get("pdf_sha256") for n in neg]
    out["dup_pos_sha"] = len(pos_shas) - len(set(pos_shas))
    out["dup_neg_sha"] = len(neg_shas) - len(set(neg_shas))
    out["cross_sha_overlap"] = len(set(pos_shas) & set(neg_shas))
    out["pos_clean_false"] = sum(1 for p in pos if not p.get("clean"))
    out["neg_clean_false"] = sum(1 for n in neg if not n.get("clean"))
    out["pos_missing_pdf"] = [p["doi"] for p in pos if not Path(p.get("pdf_path") or "").exists()]
    out["neg_missing_pdf"] = [n["doi"] for n in neg if not Path(n.get("pdf_path") or "").exists()]
    mismatch = []
    for x in pos + neg:
        pp = Path(x.get("pdf_path") or "")
        if pp.exists() and sha(pp) != x.get("pdf_sha256"):
            mismatch.append(x.get("doi"))
    out["sha_mismatch"] = mismatch
    out["tmp_residue"] = [str(p) for p in BASE.rglob("*_tmp_*")]
    out["pos_pdfs_on_disk"] = sum(1 for _ in (BASE / "pos_pdfs").glob("*") if _.is_file())
    out["neg_pdfs_on_disk"] = sum(1 for _ in (BASE / "neg_pdfs").glob("*") if _.is_file())
    # companions
    comp_files = [f for p in pos for f in (p.get("companion_files") or [])]
    out["companions_linked_files"] = len(comp_files)
    out["companions_positives"] = sum(1 for p in pos if p.get("companion_files"))
    out["companions_missing"] = [f for f in comp_files if not Path(f).exists()]
    on_disk = [str(p) for p in (BASE / "companions").glob("*") if p.is_file()] if (BASE / "companions").exists() else []
    out["companions_on_disk"] = len(on_disk)
    out["companions_unlinked_on_disk"] = sorted(set(on_disk) - set(comp_files))
    # notices
    out["notices_count"] = len(notices)
    out["notices_with_doi"] = sum(1 for r in notices if r.get("notice_doi"))
    out["notices_with_text200"] = sum(1 for r in notices if len(r.get("notice_text") or "") >= 200)
    out["notices_with_pubpeer"] = sum(1 for r in notices if r.get("pubpeer_urls"))
    out["notices_with_fig_mentions"] = sum(1 for r in notices if r.get("figure_mentions"))
    out["notices_by_source"] = dict(collections.Counter(r.get("notice_source") for r in notices))
    out["notices_doi_set_matches_pos"] = set(r["doi"].lower() for r in notices) == set(pos_dois)
    checks = {
        "pos83": out["pos_count"] == 83,
        "neg83": out["neg_count"] == 83,
        "modality_quotas": out["pos_by_modality"] == {"image_reuse": 35, "image_tamper": 28, "text_papermill": 20},
        "pairing_1to1": out["paired_pos_count"] == 83 and not out["unpaired_pos"] and not out["orphan_neg_pos_refs"],
        "zero_dup_doi": out["dup_pos_doi"] == 0 and out["dup_neg_doi"] == 0 and out["cross_doi_overlap"] == 0,
        "zero_dup_sha": out["dup_pos_sha"] == 0 and out["dup_neg_sha"] == 0 and out["cross_sha_overlap"] == 0,
        "all_clean": out["pos_clean_false"] == 0 and out["neg_clean_false"] == 0,
        "all_pdfs_exist": not out["pos_missing_pdf"] and not out["neg_missing_pdf"],
        "sha_match_recorded": not out["sha_mismatch"],
        "no_tmp_residue": not out["tmp_residue"],
        "companions_all_exist_and_linked": not out["companions_missing"] and not out["companions_unlinked_on_disk"],
        "notices_83": out["notices_count"] == 83 and out["notices_doi_set_matches_pos"],
    }
    out["checks"] = checks
    out["all_checks_pass"] = all(checks.values())
    (BASE / "shard_audit.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("ALL_CHECKS_PASS", out["all_checks_pass"])

if __name__ == "__main__":
    main()
