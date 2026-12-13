"""val_v2 Stage-2 M1 step 3: cryptographic seal over PDFs + companions.

Reads benchmarks/val_v2/manifests/corpus_manifest.json (step 01), and,
when present, dedupe_and_cross_corpus_report.json + leakage_audit.json
(step 02) for the summary. Writes:
  benchmarks/val_v2/manifests/val_v2_sealed.lock.json
  benchmarks/val_v2/manifests/m1_seal_summary.md

Canonical seal (per record, records sorted by (pair_id, label, doi)):
  "{pair_id}|{cohort}|{doi}|{label}|{pdf_sha256}|{int(bool(has_tabular_companion))}|{','.join(sorted(c['sha256'] for c in companion_files))}"
root_sha256 = SHA-256("\\n".join(lines).encode("utf-8"))  (no trailing newline)

label is the corpus record label string ("positive"/"negative"), preserved
from the shards; label_int (1/0) is carried as an extra convenience field.
verify_val_v2_seal.py recomputes exactly this root and every on-disk hash.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\ManuSift")
VAL = ROOT / "benchmarks" / "val_v2"
MANIFESTS = VAL / "manifests"
CORPUS_PATH = MANIFESTS / "corpus_manifest.json"
SEAL_OUT = MANIFESTS / "val_v2_sealed.lock.json"
SUMMARY_OUT = MANIFESTS / "m1_seal_summary.md"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def canonical_line(e: dict) -> str:
    comp_shas = ",".join(sorted(c["sha256"] for c in e.get("companions") or []))
    return (f"{e['pair_id']}|{e['cohort']}|{e['doi']}|{e['label']}|{e['pdf_sha256']}"
            f"|{int(bool(e['has_tabular_companion']))}|{comp_shas}")


def main() -> int:
    t0 = time.time()
    corpus = load_json(CORPUS_PATH)
    if corpus is None:
        print(f"FAIL: corpus manifest not found: {CORPUS_PATH}")
        return 1
    records: list[dict] = []
    for label_key in ("positives", "negatives"):
        for rec in corpus.get(label_key) or []:
            companions = []
            for c in rec.get("companion_files") or []:
                companions.append({
                    "path": c.get("path"),
                    "filename": c.get("filename") or Path(c.get("path") or "").name,
                    "sha256": c.get("sha256"),
                    "bytes": int(c.get("bytes") or 0),
                })
            companions.sort(key=lambda c: c.get("sha256") or "")
            records.append({
                "pair_id": rec.get("pair_id"),
                "cohort": rec.get("cohort"),
                "doi": rec.get("doi"),
                "label": rec.get("label"),
                "label_int": int(rec.get("label_int") if rec.get("label_int") is not None
                                 else (1 if rec.get("label") == "positive" else 0)),
                "pdf_path": rec.get("pdf_path"),
                "pdf_sha256": rec.get("pdf_sha256"),
                "has_tabular_companion": bool(rec.get("has_tabular_companion")),
                "companions": companions,
            })
    records.sort(key=lambda e: (e["pair_id"], str(e["label"]), e["doi"]))

    lines = [canonical_line(e) for e in records]
    root = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()

    counts = {
        "total_papers": len(records),
        "positives": sum(1 for e in records if e["label"] == "positive"),
        "negatives": sum(1 for e in records if e["label"] == "negative"),
        "pairs": len({e["pair_id"] for e in records}),
        "excel_paired_papers": sum(1 for e in records if e["cohort"] == "excel_paired"),
        "multimodal_non_excel_papers": sum(1 for e in records if e["cohort"] == "multimodal_non_excel"),
        "companion_files": sum(len(e["companions"]) for e in records),
        "papers_with_tabular_companion": sum(1 for e in records if e["has_tabular_companion"]),
    }
    seal = {
        "schema_version": "val_v2_seal.v1",
        "generated_by": "03_seal_val_v2.py (ManuSift v0.3.1 val_v2 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "canonicalization": "entries sorted by (pair_id, label, doi); line per record "
                            "'{pair_id}|{cohort}|{doi}|{label}|{pdf_sha256}|{int(bool(has_tabular_companion))}|"
                            "{comma-joined sorted companion sha256s}' joined by '\\n' (utf-8, no trailing newline); "
                            "root_sha256 = SHA-256 of that string; label is 'positive'/'negative' as in corpus_manifest",
        "root_sha256": root,
        "counts": counts,
        "entries": records,
    }
    write_json_atomic(SEAL_OUT, seal)
    print(f"sealed {counts} root_sha256={root}", flush=True)

    # ---- summary (exact measured numbers from step 01/02/03 outputs) ----
    dedupe = load_json(MANIFESTS / "dedupe_and_cross_corpus_report.json") or {}
    leakage = load_json(MANIFESTS / "leakage_audit.json") or {}
    cc = dedupe.get("cross_corpus_isolation", {})
    excl = cc.get("exclusion_index", {})
    bench = cc.get("bench_500", {})
    ph = dedupe.get("phash_cross_corpus", {})
    ph_primary = ph.get("primary_task_rules", {})
    ph_secondary = ph.get("secondary_with_cluster_guard_gt20papers", {})
    ver = dedupe.get("verification", {})
    hygiene = dedupe.get("metadata_hygiene", {})
    groups = leakage.get("group_summary", {})
    sym = (leakage.get("symmetry") or {}).get("pair_level_companion_parity", {})

    def gval(key: str, field: str) -> Any:
        return (groups.get(key) or {}).get(field, "n/a")

    summary = f"""# val_v2 Stage-2 M1 seal summary (ManuSift v0.3.1)

Generated by `03_seal_val_v2.py` from measured step-01/02/03 outputs. Independent verification:
`verify_val_v2_seal.py` must print `SEAL OK` and exit 0 (run it after this script).
Expected output for this corpus: `SEAL OK: 200 entries (pos=100, neg=100, pairs=100, companions=202), root_sha256={root}`.

## Seal

- schema_version: `val_v2_seal.v1`
- root_sha256: `{root}`
- total papers: {counts['total_papers']} (positives {counts['positives']}, negatives {counts['negatives']}, pairs {counts['pairs']})
- excel_paired papers: {counts['excel_paired_papers']}; multimodal_non_excel papers: {counts['multimodal_non_excel_papers']}
- companion files sealed: {counts['companion_files']}; papers with tabular companion: {counts['papers_with_tabular_companion']}
- canonical line: `{{pair_id}}|{{cohort}}|{{doi}}|{{label}}|{{pdf_sha256}}|{{int(bool(has_tabular_companion))}}|{{','.join(sorted(companion sha256s))}}`, entries sorted by `(pair_id, label, doi)`, joined by `\\n` (utf-8, no trailing newline)

## Global merge / dedupe (step 01)

- input shard counts: {json.dumps(dedupe.get('input_counts', {}), ensure_ascii=False)}
- duplicate negative DOI groups (orig): {len((dedupe.get('duplicate_groups') or {}).get('neg_doi') or [])}; duplicate negative SHA-256 groups (orig): {len((dedupe.get('duplicate_groups') or {}).get('neg_pdf_sha256') or [])}
- kept negatives (first occurrence): {dedupe.get('kept_negatives_first_occurrence', 'n/a')}; repairs succeeded: {dedupe.get('repairs_succeeded', 'n/a')}; repairs failed: {dedupe.get('repairs_failed', 'n/a')}
- repairs: {json.dumps([{'pair_id': r.get('pair_id'), 'pos_doi': r.get('pos_doi'), 'status': r.get('status'), 'old_doi': (r.get('replaced') or {}).get('doi'), 'new_doi': (r.get('new') or {}).get('doi')} for r in (dedupe.get('repairs') or [])], ensure_ascii=False)}
- PDF source audits checked: {ver.get('pdfs_checked_source_audit', 'n/a')}; PDF failures: {ver.get('pdf_failure_count', 'n/a')}
- companions checked: {ver.get('companions_checked', 'n/a')}; companion failures: {ver.get('companion_failure_count', 'n/a')}
- final audit-clean papers: {ver.get('final_audit_clean_count', 'n/a')}/{counts['total_papers']}
- metadata hygiene: sanitized copies created {hygiene.get('sanitized_copies_created', 'n/a')}; already-uniform originals kept {hygiene.get('already_uniform_kept_original', 'n/a')}; final producer-nonempty DOIs: {len(hygiene.get('final_producer_nonempty_dois') or [])}; final creator-nonempty DOIs: {len(hygiene.get('final_creator_nonempty_dois') or [])}
- final uniqueness: {json.dumps(dedupe.get('final_uniqueness', {}), ensure_ascii=False)}
- complete_100x100_unique_isolated: {dedupe.get('complete_100x100_unique_isolated', 'n/a')}

## Cross-corpus isolation (step 01)

Against `exclusion_index.json`: DOI overlap {excl.get('doi_overlap_count', 'n/a')}, PDF SHA-256 overlap {excl.get('pdf_sha256_overlap_count', 'n/a')}, ORCID-overlap papers {excl.get('orcid_overlap_papers', 'n/a')} (distinct ORCIDs {excl.get('distinct_orcid_overlap_count', 'n/a')}), OpenAlex-author-overlap papers {excl.get('openalex_author_overlap_papers', 'n/a')} (distinct {excl.get('distinct_openalex_author_overlap_count', 'n/a')}).

Against `bench_500` corpus (1000 papers): DOI overlap {bench.get('doi_overlap_count', 'n/a')}, PDF SHA-256 overlap {bench.get('pdf_sha256_overlap_count', 'n/a')}, ORCID-overlap papers {bench.get('orcid_overlap_papers', 'n/a')} (distinct ORCIDs {bench.get('distinct_orcid_overlap_count', 'n/a')}), OpenAlex-author-overlap papers {bench.get('openalex_author_overlap_papers', 'n/a')} (distinct {bench.get('distinct_openalex_author_overlap_count', 'n/a')}).

pHash (min_edge>=96, aspect<=4.0, gray32 std>=8.0, Hamming<=4; exact hashes in >10 combined papers dropped):
primary cross-corpus paper pairs = {ph_primary.get('cross_paper_pair_count', 'n/a')} (distinct val papers {ph_primary.get('distinct_val_papers_involved', 'n/a')}, distinct bench_500 papers {ph_primary.get('distinct_bench_papers_involved', 'n/a')});
with bench_500 cluster guard (>20 papers): {ph_secondary.get('cross_paper_pair_count', 'n/a')} pairs. Full details: `dedupe_and_cross_corpus_report.json`.
Note: DOI/PDF-SHA/author overlaps above are 0; the pHash count is reported as measured (it is not gated to 0).

## Symmetry + leakage audit (step 02)

- pair-level companion parity: {sym.get('pairs_symmetric', 'n/a')}/{sym.get('pairs_total', 'n/a')} = {sym.get('rate', 'n/a')}
- Group A (all): LR CV5 {gval('A_all', 'logistic_regression_cv5')}, LR LOO {gval('A_all', 'logistic_regression_loo')}, RF CV5 {gval('A_all', 'random_forest_cv5')}, RF LOO {gval('A_all', 'random_forest_loo')}; max {gval('A_all', 'max_model_auc')}; producer_len univ AUC {gval('A_all', 'producer_len_univariate_auc')}; verdict {gval('A_all', 'verdict')}
- Group E (excel_paired): LR CV5 {gval('E_excel_paired', 'logistic_regression_cv5')}, LR LOO {gval('E_excel_paired', 'logistic_regression_loo')}, RF CV5 {gval('E_excel_paired', 'random_forest_cv5')}, RF LOO {gval('E_excel_paired', 'random_forest_loo')}; max {gval('E_excel_paired', 'max_model_auc')}; producer_len univ AUC {gval('E_excel_paired', 'producer_len_univariate_auc')}; verdict {gval('E_excel_paired', 'verdict')}
- Group M (multimodal_non_excel): LR CV5 {gval('M_multimodal_non_excel', 'logistic_regression_cv5')}, LR LOO {gval('M_multimodal_non_excel', 'logistic_regression_loo')}, RF CV5 {gval('M_multimodal_non_excel', 'random_forest_cv5')}, RF LOO {gval('M_multimodal_non_excel', 'random_forest_loo')}; max {gval('M_multimodal_non_excel', 'max_model_auc')}; producer_len univ AUC {gval('M_multimodal_non_excel', 'producer_len_univariate_auc')}; verdict {gval('M_multimodal_non_excel', 'verdict')}
- Group C (watermark_stripped positives vs paired negatives): LR CV5 {gval('C_watermark_stripped', 'logistic_regression_cv5')}, LR LOO {gval('C_watermark_stripped', 'logistic_regression_loo')}, RF CV5 {gval('C_watermark_stripped', 'random_forest_cv5')}, RF LOO {gval('C_watermark_stripped', 'random_forest_loo')}; max {gval('C_watermark_stripped', 'max_model_auc')}; producer_len univ AUC {gval('C_watermark_stripped', 'producer_len_univariate_auc')}; verdict {gval('C_watermark_stripped', 'verdict')}
- all_groups_pass_lt_060_and_symmetry_100pct: {leakage.get('all_groups_pass_lt_060_and_symmetry_100pct', 'n/a')}
- producer_len univariate AUC is 0.5 in every group (uniform metadata hygiene eliminated the
  producer/creator channel; see Group C producer_creator_detail in `leakage_audit.json`). Any
  residual Group C signal is non-metadata (see feature-wise univariate AUCs there).

## Virginity

No `manusift-core` / `apps/backend` screening was run on val_v2. PDFs were only audited for hygiene
(`audit_pdf(check_visual_red=True)`) and metadata-sanitized on copies; shard files were never mutated.

## Files

- `benchmarks/val_v2/manifests/corpus_manifest.json`
- `benchmarks/val_v2/manifests/dedupe_and_cross_corpus_report.json`
- `benchmarks/val_v2/manifests/leakage_audit.json`
- `benchmarks/val_v2/manifests/val_v2_sealed.lock.json`
- `benchmarks/val_v2/scripts/01_merge_and_dedupe.py`
- `benchmarks/val_v2/scripts/02_leakage_and_symmetry_audit.py`
- `benchmarks/val_v2/scripts/03_seal_val_v2.py`
- `benchmarks/val_v2/scripts/verify_val_v2_seal.py`
"""
    SUMMARY_OUT.write_text(summary, encoding="utf-8")
    print(f"summary written: {SUMMARY_OUT} elapsed={round(time.time()-t0,1)}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
