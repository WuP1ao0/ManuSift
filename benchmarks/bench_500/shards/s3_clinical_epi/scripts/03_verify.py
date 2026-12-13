"""Full integrity verification for s3_clinical_epi (230 PDFs).

Checks: file existence + %PDF header, manifest SHA-256 recompute match,
clean==True (and re-audit via shard_lib.audit_pdf), zero DOI / SHA-256
duplicates across positives+negatives, 1:1 pairing (every positive has
exactly one paired negative and vice versa), modality quotas,
_tmp_* residue. Writes shard_report.md (funnel) and prints JSON summary.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import shard_lib as sl  # noqa: E402

SHARD_DIR = Path(__file__).resolve().parents[1]
QUOTAS = {
    "image_reuse": 28, "image_tamper": 20, "table_source_data": 20,
    "stats_inconsistency": 20, "text_papermill": 15, "citation_metadata": 12,
}
TARGET = 115


def check_records(records, kind, problems):
    seen_doi, seen_sha = {}, {}
    for r in records:
        doi = sl.norm_doi(r.get("doi"))
        p = Path(r.get("pdf_path") or "")
        if not doi:
            problems.append(f"{kind}: record without doi: {r.get('pdf_path')}")
        if doi in seen_doi:
            problems.append(f"{kind}: duplicate DOI {doi}")
        seen_doi[doi] = r
        if not r.get("clean"):
            problems.append(f"{kind}: clean!=True for {doi}")
        if not p.exists():
            problems.append(f"{kind}: missing PDF for {doi}: {p}")
            continue
        if p.stat().st_size < 1000:
            problems.append(f"{kind}: suspiciously small PDF for {doi}: {p.stat().st_size}B")
        with p.open("rb") as fh:
            if fh.read(5) != b"%PDF-":
                problems.append(f"{kind}: bad %PDF header for {doi}: {p}")
        sha = sl.sha256_file(p)
        if r.get("pdf_sha256") and sha != r["pdf_sha256"]:
            problems.append(f"{kind}: SHA mismatch for {doi} manifest={r['pdf_sha256'][:12]} actual={sha[:12]}")
        if sha in seen_sha:
            problems.append(f"{kind}: duplicate SHA-256 {sha[:12]} ({doi} vs {seen_sha[sha]})")
        seen_sha[sha] = doi
        audit = sl.audit_pdf(p, check_visual_red=(kind == "pos"))
        if not audit.get("clean"):
            problems.append(f"{kind}: re-audit not clean for {doi}: {audit.get('reject_reasons')}")
    return seen_doi, seen_sha


def main() -> int:
    pos_data = json.loads((SHARD_DIR / "shard_positives.json").read_text(encoding="utf-8"))
    neg_data = json.loads((SHARD_DIR / "shard_negatives.json").read_text(encoding="utf-8"))
    funnel = {}
    fp = SHARD_DIR / "shard_funnel.json"
    if fp.exists():
        funnel = json.loads(fp.read_text(encoding="utf-8"))
    positives, negatives = pos_data.get("positives", []), neg_data.get("negatives", [])

    problems: list[str] = []
    pos_dois, pos_shas = check_records(positives, "pos", problems)
    neg_dois, neg_shas = check_records(negatives, "neg", problems)

    overlap_doi = set(pos_dois) & set(neg_dois)
    if overlap_doi:
        problems.append(f"DOI overlap pos/neg: {sorted(overlap_doi)[:5]} ({len(overlap_doi)})")
    overlap_sha = set(pos_shas) & set(neg_shas)
    if overlap_sha:
        problems.append(f"SHA overlap pos/neg: {len(overlap_sha)}")

    pos_doi_set = set(pos_dois)
    paired_pos = [sl.norm_doi(r.get("pos_doi")) for r in negatives]
    unpaired = sorted(pos_doi_set - set(paired_pos))
    orphan_neg = sorted(set(paired_pos) - pos_doi_set)
    dup_pairing = [d for d, c in Counter(paired_pos).items() if c > 1]
    if unpaired:
        problems.append(f"Unpaired positives ({len(unpaired)}): {unpaired[:5]}")
    if orphan_neg:
        problems.append(f"Orphan negatives ({len(orphan_neg)}): {orphan_neg[:5]}")
    if dup_pairing:
        problems.append(f"Positives paired >1x ({len(dup_pairing)}): {dup_pairing[:5]}")

    tmp_residue = [str(p) for p in SHARD_DIR.rglob("*") if p.is_file() and p.name.startswith("_tmp_")]
    if tmp_residue:
        problems.append(f"_tmp_* residue ({len(tmp_residue)}): {tmp_residue[:5]}")

    # Orphan PDFs on disk not referenced by manifests (e.g. stale pilot-seed copies)
    for subdir, records in (("pos_pdfs", positives), ("neg_pdfs", negatives)):
        referenced = {Path(r.get("pdf_path") or "").name for r in records}
        on_disk = {p.name for p in (SHARD_DIR / subdir).glob("*.pdf")}
        orphans = sorted(on_disk - referenced)
        missing_ref = sorted(referenced - on_disk)
        if orphans:
            problems.append(f"{subdir}: orphan PDFs not in manifest ({len(orphans)}): {orphans[:5]}")
        if missing_ref:
            problems.append(f"{subdir}: manifest PDFs missing on disk ({len(missing_ref)}): {missing_ref[:5]}")

    by_mod = Counter(r.get("modality") for r in positives)
    quota_short = {m: QUOTAS[m] - by_mod.get(m, 0) for m in QUOTAS if by_mod.get(m, 0) < QUOTAS[m]}
    if len(positives) != TARGET:
        problems.append(f"Positive count {len(positives)} != target {TARGET}")
    if len(negatives) != len(positives):
        problems.append(f"Negative count {len(negatives)} != positives {len(positives)}")

    summary = {
        "positives": len(positives), "negatives": len(negatives),
        "achieved_by_modality": dict(by_mod), "quota_shortfalls": quota_short,
        "by_method": dict(Counter(r.get("acquisition_method") for r in positives)),
        "watermark_stripped": sum(1 for r in positives if r.get("watermark_stripped")),
        "with_companions": sum(1 for r in positives if r.get("companion_files")),
        "unpaired_positives": len(unpaired), "orphan_negatives": len(orphan_neg),
        "tmp_residue": len(tmp_residue),
        "unique_pos_dois": len(pos_dois), "unique_neg_dois": len(neg_dois),
        "unique_pos_shas": len(pos_shas), "unique_neg_shas": len(neg_shas),
        "problems_count": len(problems), "problems": problems,
        "funnel_file_achieved_pos": funnel.get("achieved_pos"),
        "funnel_file_achieved_neg": funnel.get("achieved_neg"),
    }
    (SHARD_DIR / "verify_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
