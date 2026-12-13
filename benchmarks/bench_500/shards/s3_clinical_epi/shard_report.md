# ManuSift v2 bench_500 — Shard 3 Report (`s3_clinical_epi`)

- **Shard**: `s3_clinical_epi` (domain `clinical_epi`)
- **Result**: **115 clean positives + 115 paired hard negatives = 230 PDFs** ✅
- **Pool**: `benchmarks/bench_500/shard_pools/s3_clinical_epi_pool.json`
  (14 Pilot-50 seeds + 2,565 disjoint RW candidates)
- **Engine**: `benchmarks/bench_500/scripts/01_run_shard.py --shard s3_clinical_epi
  --workers 10 --allow-strip 1 --max-journal-share 0.35`
  (shared engine/`shard_lib.py` used read-only; first attempt resumed after the
  `trust_env=False` HTTP-proxy fix — `shard_positives.json` + `http_cache/`
  checkpoint made the restart lossless)

## Modality quotas

| modality | quota | achieved |
|---|---:|---:|
| image_reuse | 28 | 28 |
| image_tamper | 20 | 20 |
| table_source_data | 20 | 20 |
| stats_inconsistency | 20 | 20 |
| text_papermill | 15 | 15 |
| citation_metadata | 12 | 12 |
| **total positives** | **115** | **115** |
| **paired negatives (1:1)** | **115** | **115** |

## Acquisition funnel (final engine run, `shard_funnel.json`)

- Pilot-50 seeds carried over: 9 positives (all 115 unpaired at pairing stage
  on resume, so every negative was (re)paired by the engine)
- Candidates scanned: 360 (53 not OA); downloads attempted: 307; failures: 226
- Clean positives by method: `open_api` 21, `lossless_watermark_strip` 47 in the
  final run (cumulative manifest: pilot_seed 9 / open_api 36 / stripped 70)
- **Watermark-stripped: 70/115** — all passed `shard_lib.audit_pdf` hygiene
  (no red RETRACTED stamp/stripe in text layer or rendered pages) after the
  audited lossless layer-strip fallback
- Negatives: tier-1 (same journal, ±1 yr) 114, tier-2 (same topic) 1
- With EuropePMC supplementary companions: 3 positives (3 files in `companions/`)
- Top journals: Scientific Reports 12, European Review for Medical and
  Pharmacological Sciences 8, Cell Death and Disease 6, Molecular Medicine
  Reports 5, Cancer Cell International 4, PLoS ONE 4 (journal-share cap 0.35
  enforced in pass 1)

No supplement was required: the engine reached every modality quota and 115/115
pairing, so `scripts/04_supplement.py` was written but **not run**.

## Retraction-notice enrichment (`shard_notices.json`)

For all 115 positives (Crossref + EuropePMC search/core + PMC fullTextXML +
publisher landing pages + RW `rw_notes`/`rw_urls`/retraction-date fields):

- **115/115 with notice text** (7 stragglers patched by
  `scripts/02b_patch_notices.py`: 60 s PMC-XML retries / publisher HTML)
- 114/115 with ≥1 EuropePMC hit; 74/115 with a PubPeer URL from RW notes
- `notice_text_source` recorded per record (`crossref_abstract`,
  `europepmc_abstract`, `europepmc_pmc_xml:PMC…`, `publisher_html:<doi>`)

## Integrity verification (`scripts/03_verify.py` → `verify_summary.json`)

**0 problems.** Re-audited every PDF (`shard_lib.audit_pdf`, visual-red check
for positives), recomputed SHA-256 against manifests:

- 115 pos + 115 neg files on disk, all referenced by manifests (8 stale
  pilot-seed negative copies from the interrupted first run were unreferenced
  orphans and were deleted; disk now exactly matches both manifests)
- `clean == True` for all 230; zero `_tmp_*` residue
- Zero DOI duplicates within/across pos+neg; zero SHA-256 duplicates
- Pairing is a perfect bijection: 0 unpaired positives, 0 orphan negatives
- On disk: `pos_pdfs/` 115 PDFs (362,510,003 B), `neg_pdfs/` 115 PDFs
  (288,900,584 B), `companions/` 3 files

## Files in this shard

- `shard_positives.json`, `shard_negatives.json`, `shard_funnel.json`
- `shard_notices.json`, `verify_summary.json`, `shard_report.md` (this file)
- `pos_pdfs/`, `neg_pdfs/`, `companions/`, `http_cache/`
- `scripts/02_fetch_notices.py`, `02b_patch_notices.py`, `03_verify.py`,
  `04_supplement.py` (unused — quota met by engine)
