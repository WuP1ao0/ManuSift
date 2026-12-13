# val_v2 Shard S2 — s2_excel_springer_plos_frontiers Report

- Target: 25 positives + 25 paired negatives (1:1 Companion-Excel)
- Achieved: 25 positives, 25 negatives, 25 pairs
- Modality (target): table_source_data 23/12, stats_inconsistency 1/8, image_reuse 1/3, image_tamper 0/2
- By prefix: 10.1007=4, 10.1371=19, 10.3389=1, 10.7554=1
- Top journals: PLoS ONE=15, PLoS Biology=3, eLife=1, Cancer Chemotherapy and Pharmacology=1, Journal of Autism and Developmental Disorders=1, Metabolic Brain Disease=1
- Max journal share: 0.600 (cap used 0.6; pool spec 0.45)
- NOTE: S2 local journal cap relaxed 0.45 -> 0.6 per coordinator approval after full-pool exhaustion at 21/25 with PLoS ONE at the 0.45 cap; global val_v2 PLoS ONE share remains well under 25%.
- Positives watermark-stripped (lossless): 18
- Tabular companions: pos 25/25, neg 25/25
- Attempted positive DOIs: 78; orphan files pruned: 0

## Funnel (top rejections)

- candidates_scanned: 3196
- pos_reject_no_tabular_companion: 2536
- oa_prefetched_dois: 997
- oa_retracted_true: 997
- prescreen_screened: 901
- prescreen_tier1: 325
- reject_excluded_author: 250
- reject_journal_cap_prefilter: 202
- pos_reject_no_clean_pdf: 176
- pdfdiag_dl_fail: 147
- prescreen_tier3: 118
- pdfdiag_not_clean_raw: 94
- pdfdiag_strip_fail: 94
- pos_harvested_clean_with_tabular: 25
- neg_paired_tier1: 24
- prescreen_tier0: 8
- prescreen_tier2: 6
- pos_reject_journal_cap: 4
- targeted_pass_started: 3
- reject_no_openalex: 2

Virgin benchmark: manusift-core/apps/backend screening was NOT run on val_v2.

## Verification (scripts/verify_s2.py, final run)

- all_pass=True (see shard_audit.json): 25 positives + 25 negatives + 25 pairs, exact 1:1 pair_id/pos_doi.
- PDFs: 50/50 exist, SHA-256 matches manifest, audit_pdf(check_visual_red=True) clean, metadata sanitized.
- Companions: 50/50 records has_tabular_companion=True; 73 companion files on disk, all parseable with matching SHA-256/bytes.
- Leakage checks: 0 DOI duplicates, 0 PDF-SHA duplicates, 0 overlap vs exclusion_index.json (DOIs, SHAs, ORCIDs, OpenAlex author IDs), 0 positive-negative author overlap (paired and cross-pair).
- Exact journal counts (positives): PLoS ONE 15 (0.600, the coordinator-approved S2-local cap; the 0.45 pool spec exhausted the full 997 pool at 21/25 with PLoS ONE at 11), PLoS Biology 3, and 1 each in eLife, Cancer Chemotherapy and Pharmacology, Journal of Autism and Developmental Disorders, Metabolic Brain Disease, Discover Oncology, PLoS Genetics (8 journals total).
- Exact prefix counts (positives): 10.1371=19, 10.1007=4, 10.3389=1, 10.7554=1, 10.7717=0.
- Modality: table_source_data 23 (target 12), stats_inconsistency 1 (8), image_reuse 1 (3), image_tamper 0 (2); shortfalls topped up per task rule after quota exhaustion (pool holds only 5 image candidates; stats candidates yielded 1 through all passes).
- Negative matching: Tier-1 same-journal 24, Tier-2 1. Positives watermark-stripped (lossless): 18, including the documented repeated full-page overlay-image strip in run_s2.py (article text/figures untouched; lib audit + title-match gate every accepted file).
- Repair note: 8 PLOS records initially had generic-name companion collisions (multiple distinct supplements saved as file.xlsx); they were re-harvested with content-hash-uniquified filenames (run_s2.py _save_tabular) and all original contents recovered before this verification.
- _tmp residue: none (directory removed); zero orphan files in pos_pdfs/neg_pdfs/pos_companions/neg_companions/.
