"""Independent self-verification for val_v2 Shard S4. Writes shard_audit.json."""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

SHARD_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(r"D:\ManuSift")
VAL_V2 = ROOT / "benchmarks" / "val_v2"
sys.path.insert(0, str(VAL_V2 / "scripts"))
import val_v2_lib as lib  # noqa: E402

EXPECTED_POS = 18
EXPECTED_NEG = 18


def load_list(name: str) -> list:
    data = json.loads((SHARD_DIR / name).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    for k in ("positives", "negatives", "pairs", "records", "items"):
        if isinstance(data.get(k), list):
            return data[k]
    raise ValueError(f"{name}: unexpected top-level type {type(data)}")


def author_sets(authors: list) -> tuple[set[str], set[str]]:
    """Normalize both run format ({id,orcid,display_name}, short ids) and full-url format."""
    orcids, aids = set(), set()
    for a in authors or []:
        if not isinstance(a, dict):
            continue
        oc = re.sub(r"^https?://orcid\.org/", "", str(a.get("orcid") or "").strip().lower()).strip()
        if oc:
            orcids.add(oc)
        aid = str(a.get("id") or "").strip().rstrip("/").split("/")[-1].lower()
        if aid:
            aids.add(aid)
    return orcids, aids


def main() -> int:
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  {detail}" if detail else ""))
        return bool(ok)

    positives = load_list("shard_positives.json")
    negatives = load_list("shard_negatives.json")
    pairs = load_list("shard_pairs.json")
    excl = lib.load_exclusion_sets()

    check("count_positives_18", len(positives) == EXPECTED_POS, f"got {len(positives)}")
    check("count_negatives_18", len(negatives) == EXPECTED_NEG, f"got {len(negatives)}")
    check("count_pairs_18", len(pairs) == EXPECTED_POS, f"got {len(pairs)}")

    pos_ids = [p.get("pair_id") for p in positives]
    neg_ids = [n.get("pair_id") for n in negatives]
    pair_ids = [p.get("pair_id") for p in pairs]
    check("pair_id_1to1", sorted(x for x in pos_ids if x) == sorted(x for x in neg_ids if x) == sorted(x for x in pair_ids if x)
          and len(set(pair_ids)) == EXPECTED_POS, f"pos={len(set(pos_ids))} neg={len(set(neg_ids))} pairs={len(set(pair_ids))}")

    pos_by_pair = {p.get("pair_id"): p for p in positives}
    neg_by_pair = {n.get("pair_id"): n for n in negatives}
    mismatch = []
    for pr in pairs:
        pid = pr.get("pair_id")
        pos = pos_by_pair.get(pid); neg = neg_by_pair.get(pid)
        if not pos or not neg:
            mismatch.append(f"{pid}:missing")
            continue
        if lib.norm_doi(pr.get("pos_doi")) != lib.norm_doi(pos.get("doi")):
            mismatch.append(f"{pid}:pair_pos_doi")
        if lib.norm_doi(pr.get("neg_doi")) != lib.norm_doi(neg.get("doi")):
            mismatch.append(f"{pid}:pair_neg_doi")
        if lib.norm_doi(neg.get("pos_doi") or pos.get("doi")) != lib.norm_doi(pos.get("doi")):
            mismatch.append(f"{pid}:neg_pos_doi")
    check("pair_doi_match", not mismatch, ";".join(mismatch[:8]))

    all_records = positives + negatives
    check("non_excel_all36",
          all(r.get("has_tabular_companion") is False and r.get("companion_files") == [] for r in all_records),
          f"records={len(all_records)}")
    check("cohort_all", all(r.get("cohort") == "multimodal_non_excel" for r in all_records),
          str(collections.Counter(str(r.get("cohort")) for r in all_records)))

    dois = [lib.norm_doi(r.get("doi")) for r in all_records]
    shas = [str(r.get("pdf_sha256") or "").lower() for r in all_records]
    check("doi_unique_no_dup", len(set(dois)) == len(dois) == 36, f"unique={len(set(dois))}")
    check("sha_unique_no_dup", len(set(shas)) == len(shas) == 36 and all(shas), f"unique={len(set(shas))}")
    check("no_excluded_doi", not (set(dois) & excl["dois"]))
    check("no_excluded_sha", not (set(shas) & excl["shas"]))

    excl_orcid_hit, excl_aid_hit = 0, 0
    for r in all_records:
        o, a = author_sets(r.get("authors") or [])
        excl_orcid_hit += len(o & excl["orcids"])
        excl_aid_hit += len(a & excl["oa_authors"])
    check("no_excluded_orcid", excl_orcid_hit == 0, f"hits={excl_orcid_hit}")
    check("no_excluded_oa_author", excl_aid_hit == 0, f"hits={excl_aid_hit}")

    # Global pos-neg author overlap (strictest reading) + per-pair
    pos_orc, pos_aid = author_sets([a for p in positives for a in (p.get("authors") or [])])
    neg_orc, neg_aid = author_sets([a for n in negatives for a in (n.get("authors") or [])])
    check("no_pos_neg_author_overlap_global",
          not (pos_orc & neg_orc) and not (pos_aid & neg_aid),
          f"orcid_overlap={len(pos_orc & neg_orc)} aid_overlap={len(pos_aid & neg_aid)}")

    modality = dict(collections.Counter(p.get("modality") for p in positives))
    domain = dict(collections.Counter(p.get("domain") for p in positives))
    journals = dict(collections.Counter(p.get("journal") for p in positives))
    check("modality_targets", modality == {"stats_inconsistency": 8, "text_papermill": 6, "citation_metadata": 4},
          str(modality))
    check("domain_mins", int(domain.get("psych_econ_social", 0)) >= 5 and int(domain.get("cs_ai_eng", 0)) >= 4,
          str(domain))
    max_journal = max(journals.values()) if journals else 0
    check("journal_cap_35pct", max_journal <= 6, f"max={max_journal} {journals}")

    # PDF existence / sha / clean audit / metadata sanitized / title-on-page1
    pdf_problems: list[str] = []
    expected_dirs = {}
    for p in positives:
        expected_dirs[lib.norm_doi(p.get("doi"))] = "pos_pdfs"
    for n in negatives:
        expected_dirs[lib.norm_doi(n.get("doi"))] = "neg_pdfs"
    for r in all_records:
        doi = lib.norm_doi(r.get("doi"))
        pdf_path = Path(r.get("pdf_path") or "")
        if not pdf_path.exists():
            pdf_problems.append(f"{doi}:missing_pdf")
            continue
        if pdf_path.parent.name != expected_dirs.get(doi):
            pdf_problems.append(f"{doi}:wrong_dir:{pdf_path.parent.name}")
        actual_sha = lib.sha256_file(pdf_path)
        if actual_sha.lower() != str(r.get("pdf_sha256") or "").lower():
            pdf_problems.append(f"{doi}:sha_mismatch")
        aud = lib.audit_pdf(pdf_path, check_visual_red=True)
        if not aud.get("clean"):
            pdf_problems.append(f"{doi}:not_clean:{aud.get('reject_reasons')}")
        meta_vals = " ".join(str(v) for v in (aud.get("metadata") or {}).values())
        if re.search(r"\b(RETRACTED|WITHDRAWN)\b", meta_vals, flags=re.I):
            pdf_problems.append(f"{doi}:metadata_not_sanitized")
        if not lib.title_matches_pdf(r.get("title") or "", pdf_path):
            pdf_problems.append(f"{doi}:title_mismatch_page1")
    check("pdfs_exist_sha_clean_sanitized_titled_36", not pdf_problems, ";".join(pdf_problems[:10]))

    # No orphans in pdf dirs
    pos_files = sorted(p.name for p in (SHARD_DIR / "pos_pdfs").glob("*")) if (SHARD_DIR / "pos_pdfs").exists() else []
    neg_files = sorted(p.name for p in (SHARD_DIR / "neg_pdfs").glob("*")) if (SHARD_DIR / "neg_pdfs").exists() else []
    expected_pos_files = sorted(Path(p["pdf_path"]).name for p in positives)
    expected_neg_files = sorted(Path(n["pdf_path"]).name for n in negatives)
    check("no_orphan_files", pos_files == expected_pos_files and neg_files == expected_neg_files,
          f"pos {len(pos_files)}v{len(expected_pos_files)} neg {len(neg_files)}v{len(expected_neg_files)}")
    tmp_exists = (SHARD_DIR / "_tmp").exists()
    check("no_tmp_dir", not tmp_exists)

    all_pass = all(c["pass"] for c in checks)
    audit = {
        "shard": "s4_multimodal_stats_text_cs",
        "cohort": "multimodal_non_excel",
        "pass": all_pass,
        "checks": checks,
        "counts": {"positives": len(positives), "negatives": len(negatives), "pairs": len(pairs)},
        "modality_achieved": modality,
        "domain_achieved": domain,
        "journal_achieved": journals,
        "match_tiers": dict(collections.Counter(str(n.get("match_tier")) for n in negatives)),
    }
    (SHARD_DIR / "shard_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[audit] {'ALL PASS' if all_pass else 'FAILURES PRESENT'} -> shard_audit.json")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
