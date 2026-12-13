# val_v2 Shard S3 — `s3_multimodal_visual_chem` report

- Cohort: **`multimodal_non_excel`** (strict non-Excel pair symmetry: neither side attaches companion Excel files)
- Result: **22 clean retracted positives + 22 paired hard negatives = 44 papers**, all Tier-1 pairings
- Verification: `scripts/verify_s3.py` → **all 18 hard checks PASS** (`shard_audit.json`, `overall_pass: true`)

## 1. Quota achievement

| modality | target | achieved |
|---|---:|---:|
| `image_reuse` | 11 | **11** |
| `image_tamper` | 9 | **9** |
| `table_source_data` (chem/materials spectra & visual tables) | 2 | **2** |
| **Total pairs** | **22** | **22** |

- Domain: `chem_materials` **14/22 pairs** (minimum target ≥5 ✓); other domains: clinical_epi 4, cs_ai_eng 3, psych_econ_social 1.
- Embedded images: **22/22 positives and 22/22 negatives have `embedded_images >= 2`** (positives range 3–110, negatives 2–52), so Stage-2 VLM / bbox visual evaluation has rich figures on both sides of every pair.
- Journals: 19 distinct positive journals; largest share Frontiers in Oncology 3/22 = **13.6%** (cap 35% ✓). Positive years 2012–2024.
- Sizes: positives ≈ 92 MB, negatives ≈ 82 MB.

## 2. Pairing & non-Excel symmetry

Every record (44/44) has `cohort = "multimodal_non_excel"`, `has_tabular_companion = False`, `companion_files = []`.
Negatives were searched with `require_tabular = False`, so no spreadsheet harvesting was attempted on either side,
preserving exact pair-level companion-Excel parity.

All 22 negatives are **Tier-1** (same OpenAlex journal source, ±1 yr first then ±2 yr), un-retracted, OA, naturally
clean (`allow_strip=False` for negatives), metadata-sanitized, with zero author overlap against their paired
positive, against **all** positives, and against `exclusion_index.json`.

| pair_id | modality | domain | positive DOI | negative DOI |
|---|---|---|---|---|
| s3_pair_01 | image_tamper | clinical_epi | 10.1371/journal.pgen.1003791 | 10.1371/journal.pgen.1003777 |
| s3_pair_02 | image_tamper | chem_materials | 10.3390/cancers13112780 | 10.3390/cancers14092230 |
| s3_pair_03 | image_tamper | chem_materials | 10.3389/fncel.2017.00258 | 10.3389/fncel.2017.00235 |
| s3_pair_04 | image_tamper | psych_econ_social | 10.3390/su16031135 | 10.3390/su151612451 |
| s3_pair_05 | image_tamper | cs_ai_eng | 10.3390/nano6040072 | 10.3390/nano5020826 |
| s3_pair_06 | image_tamper | clinical_epi | 10.3390/nu8080507 | 10.3390/nu7064966 |
| s3_pair_07 | image_tamper | clinical_epi | 10.3389/fonc.2020.01529 | 10.3389/fonc.2019.01440 |
| s3_pair_08 | image_tamper | clinical_epi | 10.3389/fpls.2012.00149 | 10.3389/fpls.2013.00273 |
| s3_pair_09 | image_tamper | cs_ai_eng | 10.3389/fonc.2020.577280 | 10.3389/fonc.2019.00332 |
| s3_pair_10 | image_reuse | cs_ai_eng | 10.3390/jpm12030390 | 10.3390/jpm11020061 |
| s3_pair_11 | image_reuse | chem_materials | 10.3389/fonc.2021.622263 | 10.3389/fonc.2021.655861 |
| s3_pair_12 | image_reuse | chem_materials | 10.1007/s00210-023-02431-7 | 10.1007/s00210-023-02382-z |
| s3_pair_13 | image_reuse | chem_materials | 10.1007/s00289-023-04801-w | 10.1007/s00289-024-05323-9 |
| s3_pair_14 | image_reuse | chem_materials | 10.1007/s00280-021-04380-5 | 10.1007/s00280-021-04349-4 |
| s3_pair_15 | image_reuse | chem_materials | 10.1007/s00394-022-02945-5 | 10.1007/s00394-021-02733-7 |
| s3_pair_16 | image_reuse | chem_materials | 10.1007/s10753-022-01663-8 | 10.1007/s10753-023-01825-2 |
| s3_pair_17 | image_reuse | chem_materials | 10.1007/s11356-022-18861-4 | 10.1007/s11356-022-21723-8 |
| s3_pair_18 | image_reuse | chem_materials | 10.1007/s12011-022-03286-4 | 10.1007/s12011-020-02546-5 |
| s3_pair_19 | image_reuse | chem_materials | 10.1007/s11255-021-02836-4 | 10.1007/s11255-021-02791-0 |
| s3_pair_20 | image_reuse | chem_materials | 10.1007/s13402-021-00651-8 | 10.1007/s13402-020-00500-0 |
| s3_pair_21 | table_source_data | chem_materials | 10.1371/journal.pone.0094213 | 10.1371/journal.pone.0068910 |
| s3_pair_22 | table_source_data | chem_materials | 10.1371/journal.pone.0102536 | 10.1371/journal.pone.0146021 |

## 3. Acquisition funnel (`shard_funnel.json`)

Commands (Python: `D:\ManuSift\.venv\Scripts\python.exe -X utf8`, proxy-safe `val_v2_lib.make_client()` only):

```powershell
D:\ManuSift\.venv\Scripts\python.exe -X utf8 scripts\run_s3.py            # main harvest (stock val_v2_lib path)
D:\ManuSift\.venv\Scripts\python.exe -X utf8 scripts\run_s3.py --repair   # image_tamper repair pass (enhanced, see §4)
D:\ManuSift\.venv\Scripts\python.exe -X utf8 scripts\verify_s3.py         # self-verification -> shard_audit.json
```

Main pass: batch OpenAlex enrichment resolved 1500/1500 pool DOIs (30 cached calls). Prefilters removed
142 candidates whose authors intersect the exclusion index (ORCIDs / OpenAlex author IDs), leaving
image_tamper 22, image_reuse 616, table_source_data 720 candidates. Modalities were processed
tamper-first (scarcest pool slice: only 25 candidates), then reuse, then table, in parallel waves of 8
(`ThreadPoolExecutor(max_workers=8)`), checkpointing state after every pair and rewriting shard JSON every 5 pairs.
Main pass reached 16 pairs (tamper 1, reuse 13, table 2); the remaining tamper candidates failed because
current Frontiers/MDPI publisher PDFs carry red diagonal watermarks / "RETRACTED:" title prefixes that the
stock lossless stripper cannot remove, PLOS printable PDFs carry the stamp baked into a full-page raster
image, EuropePMC rendering returned 403, and the PMC OA subset returns nothing for retracted items
(upstream removal, verified). The repair pass (§4) recovered the tamper quota exactly.

Acquisition methods (positives): naturally clean OA copies 6, stock lossless watermark-strip 8,
repair `strip_v3` 8. Negatives: naturally clean OA copies 22/22. 163 positive candidates were attempted
in total across both passes; 24 were clean (2 later trimmed as reuse overshoot, see §4).

## 4. Repair pass (`--repair`, strip_v3)

`run_s3.py --repair` retries the 21 previously failed `image_tamper` candidates through an enhanced
acquisition route (`acquire_enhanced`): stock ranked URLs first (PLOS printable / preprint & repository
copies / EuropePMC / publisher OA), then PMC OA S3 bucket listing, PMC article-page PDF links, Unpaywall
`url_for_pdf` locations, and Semantic Scholar `openAccessPdf`. Clean-audit or stock-strip success is kept;
otherwise a new character-stream stripper (**strip_v3**, embedded in `run_s3.py`) is applied:

- processes page content streams, all Form XObjects (including nested and subtype-less ones), annotation
  appearance streams, and unreachable content-like streams found by a guarded whole-document inventory
  (ToUnicode/metadata/font-file streams blacklisted and never rewritten);
- detects `retracted`/`withdrawn` at the **character-stream level** across a run of text operations —
  required because Frontiers emits one Tj per character — decoding glyph codes through each font's
  ToUnicode CMap when present and re-encoding cleaned elements back into the font's glyph codes;
- drops display-size (≥36 pt) watermark text operations and retraction-notice operations, and removes
  `RETRACTED:` title/citation prefixes while preserving the surrounding text;
- never modifies `/Image` XObjects, and re-runs the full strict hygiene audit
  (`audit_pdf(check_visual_red=True)`) plus page-1 title verification before accepting.

strip_v3 recovered 8 tamper positives (MDPI cancers/nano/nutrients/sustainability ×4, Frontiers
fonc×2/fncel/fpls ×4). Two excess `image_reuse` pairs were then trimmed (files deleted) and all pair_ids
renumbered in modality order, landing exactly on 9/11/2. Unrecovered tamper candidates are documented
failures of legitimate OA routes only: PLOS raster-baked stamps (4), Hindawi downloads returning 403 (2),
non-OA Springer records whose publisher PDF is a 1-page stub (4), and 3 candidates pre-filtered for
excluded authors. No paywall/CAPTCHA bypass was used at any point.

## 5. Hygiene, leakage & verification

- Every PDF (pos and neg): downloaded via `val_v2_lib` ranked OA sources → `audit_pdf(check_visual_red=True)`
  clean required → page-1 title-token check (positives/negatives, ≥30% overlap in the shared lib) →
  `sanitize_pdf_metadata_inplace` on **both** sides → final audit clean + SHA-256 recorded.
- Positives allow audited lossless stripping (`allow_strip=True`); negatives must be naturally clean.
- Zero overlaps verified by recomputation in `verify_s3.py`: DOIs and SHA-256s unique across all 44;
  0 DOI/SHA hits and 0 author (ORCID + OpenAlex ID) hits against `exclusion_index.json`;
  0 positive↔negative author overlaps (checked across all cross pairs, not only within a pair).
- `verify_s3.py` re-audits all 44 PDFs from disk (existence, SHA, visual-red/text watermark audit,
  metadata-token scan), checks 1:1 `pair_id`/`pos_doi` mapping, non-Excel symmetry, chem ≥5,
  journal cap, orphan PDFs and absence of `_tmp/` — **18/18 PASS** (`shard_audit.json`).

## 6. Files

- `scripts/run_s3.py` — harvest engine (main + `--repair` enhanced pass), `scripts/verify_s3.py` — verifier.
- `shard_positives.json` (22), `shard_negatives.json` (22), `shard_pairs.json` (22),
  `shard_funnel.json`, `shard_audit.json`, this report.
- `pos_pdfs/` (22 PDFs, `<domain>__<modality>__<doi-hash>.pdf`), `neg_pdfs/` (22 PDFs, `<doi-hash>.pdf`);
  no orphan files, no `_tmp/` retained. `cache/` holds the HTTP cache, resumable `checkpoint.json`, and run logs.

No files outside `benchmarks/val_v2/shards/s3_multimodal_visual_chem/` were written; `manusift-core` was not run on `val_v2`.
