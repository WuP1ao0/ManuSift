# Shard s1_bio_visual_text — acquisition report

- Domain: `biomedical_life`; target: **83 clean positives + 83 paired hard negatives = 166 PDFs**.
- Achieved: **83 positives / 83 negatives** (funnel: scanned 360 pool candidates).

## Positives by modality

| modality | quota | achieved |
|---|---|---|
| image_reuse | 35 | 35 |
| image_tamper | 28 | 28 |
| text_papermill | 20 | 20 |

## Acquisition method / watermark handling

- Lossless watermark-strip (`lossless_watermark_strip`, strict re-audit clean): **63 (75.9%)**
- Naturally clean copies (open API / preprint / publisher / PLOS / PMC): **20 (24.1%)** — includes 4 Pilot-50 seeds and 16 open-API acquisitions.
- Method breakdown: {'pilot_50_seed': 4, 'lossless_watermark_strip': 63, 'open_api': 16}
- Funnel: pos_download_attempted=306, pos_failed=189, not_oa=54, stripped_clean=63, open_api_clean=16.

## Journal diversity

- Distinct positive journals: **38**; max single-journal share: **10.8%** (cap 35%).
- Top journals: Journal of Experimental & Clinical Cancer Research (9); Cell Death and Disease (6); Scientific Reports (5); Frontiers in Oncology (4); Experimental and Therapeutic Medicine (4); Oncology Letters (4); Molecular Medicine Reports (4); Frontiers in Immunology (3); Cancer Cell International (3); BMC Cancer (3).

## Hard-negative pairing

- Paired: **83/83 positives (100%)**, unpaired=0.
- Tier-1 same journal: **82 (98.8%)** (incl. 4 Pilot-50 seeds labelled `tier1_same_journal`); Tier-2 same-topic/same-publisher: **1 (1.2%)**.
- Zero DOI overlap and zero SHA-256 overlap within positives, within negatives, and across pos/neg (verified).

## Companions (EuropePMC supplementary files)

- Positives with linked companion files: **20/83**; linked files on disk: **36** (all exist, none unlinked).
- Note: the engine's extension filter (xlsx/xls/csv/tsv/pdf/docx) excludes figure images in most PMC supplementary zips; the EuropePMC `supplementaryFiles` endpoint also returned intermittent 503s during re-fetch, so companion yield is a lower bound. 5 unlinked orphan companion files from engine-excluded candidates were removed from `companions/`.

## Retraction notices (`shard_notices.json`, script `02_notices_enrich.py`)

- Records: **83/83** (DOI set exactly matches positives).
- With `notice_doi`: **83/83 (100.0%)**; with notice text ≥200 chars: **83/83 (100.0%)**.
- With PubPeer URLs: **64/83 (77.1%)**; with figure mentions extracted from notice text: **65/83 (78.3%)**.
- Notice-text sources: {'publisher_page': 3, 'europepmc_fulltext': 75, 'europepmc_abstract': 3, 'semantic_scholar_abstract': 1, 'crossref_abstract': 1} (EuropePMC full-text XML dominant; Crossref/EuropePMC abstracts, publisher pages and one Semantic Scholar abstract for an Elsevier-blocked corrigendum as fallbacks; Pilot-50 seed notice DOIs discovered via Crossref title query).

## Integrity self-check (`scripts/04_audit_verify.py` → `shard_audit.json`)

- `pos83`: PASS
- `neg83`: PASS
- `modality_quotas`: PASS
- `pairing_1to1`: PASS
- `zero_dup_doi`: PASS
- `zero_dup_sha`: PASS
- `all_clean`: PASS
- `all_pdfs_exist`: PASS
- `sha_match_recorded`: PASS
- `no_tmp_residue`: PASS
- `companions_all_exist_and_linked`: PASS
- `notices_83`: PASS
- All PDF paths exist (83 pos + 83 neg files on disk); recorded SHA-256 matches on-disk bytes for all 166 PDFs; `clean == True` for all; no `_tmp_*` residue.

## Scripts in this shard

- `scripts/01_run_shard.py` is the shared engine (read-only, in `benchmarks/bench_500/scripts/`); supplementary local scripts: `02_notices_enrich.py` (+ `02b/02c/02d` targeted retries), `03_companions_suppl.py`, `04_audit_verify.py`, `05_make_report.py`. Probe scripts omitted from delivery list but present on disk.
- Outputs: `shard_positives.json`, `shard_negatives.json`, `shard_funnel.json`, `shard_notices.json`, `shard_audit.json`, `shard_report.md`, `pos_pdfs/`, `neg_pdfs/`, `companions/`, `http_cache/`.
