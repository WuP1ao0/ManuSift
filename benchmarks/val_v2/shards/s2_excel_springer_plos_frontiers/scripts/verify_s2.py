"""Standalone verifier for val_v2 Shard S2 (s2_excel_springer_plos_frontiers).

Usage (from D:\\ManuSift):
  .venv\\Scripts\\python.exe -X utf8 benchmarks\\val_v2\\shards\\s2_excel_springer_plos_frontiers\\scripts\\verify_s2.py

Checks (all must pass):
  - 25 positives + 25 negatives, exact 1:1 pair_id / pos_doi match
  - 50/50 PDFs exist, SHA-256 matches manifest, audit_pdf(check_visual_red=True) clean,
    metadata sanitized (no RETRACTED/WITHDRAWN token in any metadata value)
  - 25/25 pos AND 25/25 neg have >=1 verified parseable tabular companion on disk,
    SHA-256 + bytes match manifest, has_tabular_companion == True for all 50
  - 0 DOI duplicates (within/across pos+neg), 0 PDF SHA duplicates,
    0 overlap vs exclusion_index.json (DOIs, PDF SHAs, ORCIDs, OpenAlex author IDs),
    0 author overlap between any positive and any negative (paired and cross-pair)
  - max single-journal share <= 0.60 among positives (coordinator-approved S2-local
    relaxation from the 0.45 pool spec after full-pool exhaustion at 21/25 with
    PLoS ONE at the 0.45 cap; see shard_report.md for exact counts)
  - zero orphan files in pos_pdfs/ neg_pdfs/ pos_companions/ neg_companions/, no _tmp residue

Writes shard_audit.json; exit 0 only if every check passes.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
SHARD_ID = "s2_excel_springer_plos_frontiers"
SHARD_DIR = ROOT / "benchmarks" / "val_v2" / "shards" / SHARD_ID
sys.path.insert(0, str(ROOT / "benchmarks" / "val_v2" / "scripts"))

import val_v2_lib as lib  # noqa: E402

WM_RE = re.compile(r"\b(retracted|withdrawn)\b", re.I)
TARGET = 25
# Pool spec is 0.45; coordinator approved S2-local relaxation to 0.60 (max 15
# PLoS ONE in S2) after the 997 pool exhausted at 21/25 under the 0.45 cap.
# This verifier enforces the approved 0.60 bound; shard_report.md documents
# the exact achieved counts and the relaxation.
MAX_JOURNAL_SHARE = 0.60


def load_records(path: Path, key: str) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    return raw.get(key) or []


def main() -> int:
    checks: dict[str, bool] = {}
    details: dict[str, object] = {}
    failures: list[str] = []

    def check(name: str, ok: bool, detail: object = "") -> None:
        checks[name] = bool(ok)
        details[name] = detail
        print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)
        if not ok:
            failures.append(f"{name}: {detail}")

    try:
        positives = load_records(SHARD_DIR / "shard_positives.json", "positives")
        negatives = load_records(SHARD_DIR / "shard_negatives.json", "negatives")
        pairs = load_records(SHARD_DIR / "shard_pairs.json", "pairs")
    except Exception as exc:
        print(f"[FAIL] manifests_loadable :: {type(exc).__name__}: {exc}", flush=True)
        audit = {"shard": SHARD_ID, "all_pass": False, "checks": {"manifests_loadable": False},
                 "details": {"error": str(exc)}, "failures": [str(exc)], "generated_at_unix": int(time.time())}
        (SHARD_DIR / "shard_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
        return 1

    excl = lib.load_exclusion_sets()

    # Counts + 1:1 pairing
    check("pos_count_25", len(positives) == TARGET, len(positives))
    check("neg_count_25", len(negatives) == TARGET, len(negatives))
    check("pairs_count_25", len(pairs) == TARGET, len(pairs))
    pos_pair_ids = [r.get("pair_id") for r in positives]
    neg_pair_ids = [r.get("pair_id") for r in negatives]
    check("pair_id_1to1", len(set(pos_pair_ids)) == TARGET and set(pos_pair_ids) == set(neg_pair_ids)
          and all(pos_pair_ids), f"pos_unique={len(set(pos_pair_ids))} neg_unique={len(set(neg_pair_ids))}")
    neg_by_posdoi = {lib.norm_doi(r.get("pos_doi")): r for r in negatives}
    pos_doi_set = {lib.norm_doi(p.get("doi")) for p in positives}
    pair_links_ok = all(
        lib.norm_doi(r.get("doi")) in neg_by_posdoi
        and neg_by_posdoi[lib.norm_doi(r.get("doi"))].get("pair_id") == r.get("pair_id")
        for r in positives
    ) and all(
        lib.norm_doi(r.get("pos_doi")) in pos_doi_set
        for r in negatives
    )
    check("posdoi_link_1to1", pair_links_ok and len(neg_by_posdoi) == TARGET, f"neg_by_posdoi={len(neg_by_posdoi)}")
    pair_file_ok = (
        {lib.norm_doi(p.get("pos_doi")) for p in pairs} == {lib.norm_doi(r.get("doi")) for r in positives}
        and {p.get("pair_id") for p in pairs} == set(pos_pair_ids)
        and all(p.get("pos_has_tabular_companion") and p.get("neg_has_tabular_companion") for p in pairs)
    )
    check("shard_pairs_matches_manifests", pair_file_ok, f"pairs={len(pairs)}")

    # DOI / SHA uniqueness
    all_dois = [lib.norm_doi(r.get("doi")) for r in positives + negatives]
    all_shas = [r.get("pdf_sha256") for r in positives + negatives]
    check("doi_unique_all50", len(all_dois) == 50 and len(set(all_dois)) == 50, f"unique={len(set(all_dois))}/50")
    check("pdf_sha_unique_all50", len(set(all_shas)) == 50 and all(all_shas), f"unique={len(set(all_shas))}/50")
    check("pos_neg_doi_disjoint",
          not ({lib.norm_doi(r.get('doi')) for r in positives} & {lib.norm_doi(r.get('doi')) for r in negatives}), "")
    check("pos_neg_sha_disjoint",
          not ({r.get('pdf_sha256') for r in positives} & {r.get('pdf_sha256') for r in negatives}), "")

    # Exclusion overlap
    check("no_excluded_dois", not (set(all_dois) & excl["dois"]), sorted(set(all_dois) & excl["dois"])[:5])
    check("no_excluded_pdf_shas", not (set(all_shas) & excl["shas"]), sorted(set(all_shas) & excl["shas"])[:5])
    excl_author_hits = []
    for r in positives + negatives:
        if lib.overlaps_excluded_authors(r.get("authors") or [], excl):
            excl_author_hits.append(r.get("doi"))
    check("no_excluded_authors", not excl_author_hits, excl_author_hits[:5])

    # Paired + global author overlap
    pair_author_overlaps = []
    for p in positives:
        n = neg_by_posdoi.get(lib.norm_doi(p.get("doi")))
        if n and lib.overlaps_author_list(p.get("authors") or [], n.get("authors") or []):
            pair_author_overlaps.append(p.get("doi"))
    check("no_paired_author_overlap", not pair_author_overlaps, pair_author_overlaps[:5])
    global_overlaps = []
    for p in positives:
        for n in negatives:
            if lib.overlaps_author_list(p.get("authors") or [], n.get("authors") or []):
                global_overlaps.append(f"{p.get('doi')} x {n.get('doi')}")
    check("no_any_pos_neg_author_overlap", not global_overlaps, global_overlaps[:5])

    # Journal diversity cap
    journal_counts = Counter((r.get("journal") or "").strip().lower() for r in positives)
    max_share = (max(journal_counts.values()) / len(positives)) if positives else 0.0
    check("max_journal_share_le_0.60", max_share <= MAX_JOURNAL_SHARE + 1e-9,
          f"max_share={max_share:.3f} top={journal_counts.most_common(3)}")

    # PDFs on disk: exist, SHA, clean audit, sanitized metadata
    pdf_bad = []
    for r in positives + negatives:
        p = Path(r.get("pdf_path") or "")
        if not p.exists():
            pdf_bad.append(f"{r.get('doi')}:missing")
            continue
        if lib.sha256_file(p) != r.get("pdf_sha256"):
            pdf_bad.append(f"{r.get('doi')}:sha_mismatch")
            continue
        aud = lib.audit_pdf(p, check_visual_red=True)
        if not aud.get("clean"):
            pdf_bad.append(f"{r.get('doi')}:not_clean:{aud.get('reject_reasons')}")
            continue
        meta_vals = " ".join(str(v) for v in (aud.get("metadata") or {}).values())
        if WM_RE.search(meta_vals):
            pdf_bad.append(f"{r.get('doi')}:metadata_not_sanitized")
    check("pdfs_exist_sha_clean_sanitized_50of50", not pdf_bad, pdf_bad[:8] if pdf_bad else "50/50")

    # Companions: >=1 each, parseable, SHA+bytes match
    comp_bad = []
    comp_total = 0
    for r in positives + negatives:
        if r.get("has_tabular_companion") is not True:
            comp_bad.append(f"{r.get('doi')}:has_tabular_companion_not_true")
            continue
        files = r.get("companion_files") or []
        if not files:
            comp_bad.append(f"{r.get('doi')}:no_companion_files")
            continue
        verified = 0
        for cf in files:
            comp_total += 1
            cp = Path(cf.get("path") or "")
            if not cp.exists():
                comp_bad.append(f"{r.get('doi')}:comp_missing:{cp.name}")
                continue
            data = cp.read_bytes()
            ext = cf.get("ext") or cp.suffix
            ok, why = lib.validate_tabular_bytes(data, ext)
            if not ok:
                comp_bad.append(f"{r.get('doi')}:comp_unparseable:{cp.name}:{why}")
                continue
            if hashlib.sha256(data).hexdigest() != cf.get("sha256"):
                comp_bad.append(f"{r.get('doi')}:comp_sha_mismatch:{cp.name}")
                continue
            if len(data) != cf.get("bytes"):
                comp_bad.append(f"{r.get('doi')}:comp_bytes_mismatch:{cp.name}")
                continue
            verified += 1
        if verified < 1:
            comp_bad.append(f"{r.get('doi')}:zero_verified_companions")
    check("companions_verified_parseable_sha_50of50", not comp_bad, comp_bad[:8] if comp_bad else f"50/50 records, {comp_total} files")
    details["companion_files_total"] = comp_total

    # Orphans + _tmp residue
    referenced = set()
    for r in positives + negatives:
        if r.get("pdf_path"):
            referenced.add(str(Path(r["pdf_path"]).resolve()))
        for cf in r.get("companion_files") or []:
            if cf.get("path"):
                referenced.add(str(Path(cf["path"]).resolve()))
    orphans = []
    for sub in ("pos_pdfs", "neg_pdfs", "pos_companions", "neg_companions"):
        d = SHARD_DIR / sub
        if d.exists():
            for f in d.iterdir():
                if f.is_file() and str(f.resolve()) not in referenced:
                    orphans.append(str(f))
    check("zero_orphan_files", not orphans, orphans[:8])
    tmp_path = SHARD_DIR / "_tmp"
    tmp_residue = list(tmp_path.rglob("*")) if tmp_path.exists() else []
    check("zero_tmp_residue", not tmp_residue, [str(p) for p in tmp_residue[:5]])
    details["_tmp_exists"] = tmp_path.exists()

    details["by_modality_pos"] = dict(Counter(r.get("modality") for r in positives))
    details["by_prefix_pos"] = dict(Counter(lib.norm_doi(r.get("doi")).split("/")[0] for r in positives))
    details["by_journal_pos_top"] = journal_counts.most_common(8)
    details["neg_match_tiers"] = dict(Counter(str(r.get("match_tier")) for r in negatives))
    details["pos_watermark_stripped"] = sum(1 for r in positives if r.get("watermark_stripped"))

    all_pass = all(checks.values())
    audit = {
        "shard": SHARD_ID, "all_pass": all_pass, "checks": checks,
        "details": details, "failures": failures,
        "counts": {"positives": len(positives), "negatives": len(negatives), "pairs": len(pairs)},
        "generated_at_unix": int(time.time()),
    }
    (SHARD_DIR / "shard_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[{'PASS' if all_pass else 'FAIL'}] OVERALL all_pass={all_pass} -> shard_audit.json", flush=True)
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
