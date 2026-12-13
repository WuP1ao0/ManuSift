# val_v2 Shard S1 — s1_excel_nature_bmc Report

- Target: 35 retracted positives + 35 paired un-retracted hard negatives (1:1 Companion-Excel)
- Achieved: **35 positives, 35 negatives, 35 pairs** — verifier `all_pass=True` (see `shard_audit.json`)
- Symmetry: 35/35 positives and 35/35 negatives have ≥1 verified parseable `.xlsx/.xls/.csv`
  companion on disk (62 pos + 67 neg files, SHA-256/bytes in manifests); 70/70 PDFs clean
  (`audit_pdf(check_visual_red=True)`), metadata-sanitized, page-1 title verified.

## Modality achieved vs target (pool `modality_targets`)

| modality | achieved/target | note |
|---|---|---|
| table_source_data | 17/12 | top-up source |
| stats_inconsistency | 2/8 | pool exhausted (80 candidates) |
| image_reuse | 9/7 | |
| image_tamper | 0/5 | pool exhausted (9 candidates; none had companion + clean PDF) |
| text_papermill | 3/2 | |
| citation_metadata | 4/1 | top-up source |

Shortfalls topped up from remaining valid Excel-paired Nature/BMC modalities, per spec allowance.

- Journals (positives): Nature Communications 6, Cell Death and Disease 6, Scientific Reports 3,
  Stem Cell Research & Therapy 3, Nature 3, BMC Genomics 2, BMC Plant Biology 2,
  J. Exp. Clin. Cancer Res. 2, 8 journals ×1. Max journal share 6/35 = 0.171 (cap 0.40).
- Pairing tiers: Tier-1 (same journal ±1/±2 yr) 33, Tier-2 (same topic + publisher prefix) 2.
  Negatives: all naturally clean (`allow_strip=False`, acquisition `open_api` 35/35).

## Positive PDF acquisition methods (35)

- `open_api` (naturally clean preprint/repo/publisher copy): 10
- `lossless_strip` (lib `try_lossless_watermark_strip`): 13
- `lossless_strip_bt` (Phase-4 BT-block rescue, see Deviations): 12

## Funnel (unique candidates, main pool phases)

Pool 1,200 candidates scanned → 152 rejected for authors overlapping
`exclusion_index.json` → 978 with no publisher tabular companion → 46 with companions
but no clean PDF → 24 harvested clean+tabular → 23 paired (1 pairing failure discarded).
Phase-4 rescue re-probed 756 non-accepted candidates and added the final 12 pairs → 35/35.
(`shard_funnel.json` counters are cumulative across resumable restarts incl. the Phase-4
re-probe, e.g. `candidates_scanned=1956`; `neg_paired_tier1=33`, `neg_paired_tier2=2`.)

## Measured deviations from the shared-lib defaults (all in `scripts/run_s1.py`, with rationale)

1. **Companion harvest uses the lib's publisher-page path (`pmcid=None`).** The EuropePMC
   `supplementaryFiles` ZIP endpoint read-times-out (~22 s/candidate) or HTTP-500s on this
   host (measured: 0/6 tabular files in successful ZIPs on publisher-failed candidates, ~65 s
   each), while Springer/Nature pages expose static-content `.xlsx` links directly.
   Same `harvest_tabular_companions` + `validate_tabular_bytes` verification.
2. **Negative pairing probes candidates in parallel sub-batches of 6**, mirroring
   `find_paired_hard_negative` tiers/filters exactly (the lib's sequential probing measured
   219 s for a single pair on this host, dominated by the EPMC-ZIP timeouts above).
   All quality gates identical: un-retracted OA articles, zero author overlap vs positive
   and vs `exclusion_index.json`, tabular companion required, `allow_strip=False`.
3. **Phase-4 BT-block rescue stripper** (`bt_watermark_strip`): Nature's diagonal
   "[RETRACTED ARTICLE]" stamp is a glyph-encoded, -45°-rotated 60 pt content-stream text
   block with no literal bytes, so the lib's literal-match stripper misses it (measured).
   The rescue drops only watermark-shaped BT blocks (Tf ≥28 pt, or rotated Tf ≥18 pt, or
   literal RETRACTED/WITHDRAWN), then requires the same `audit_pdf(clean)` +
   `title_matches_pdf` + metadata sanitization before acceptance. Records disclose it via
   `acquisition_method=lossless_strip_bt` (12 positives).
4. **Yield-ordered queues within each modality** (fully-OA source-data journals first,
   newest years first): the pool's early Scientific Reports slice measured ~0/13 companion
   hits. Modality quotas and the ≤40% journal cap are unchanged.

## Verification

`scripts/verify_s1.py` → `shard_audit.json` (`all_pass=True`): 35+35 counts, exact 1:1
`pair_id`/`pos_doi` linkage, 70/70 PDFs exist + SHA match + clean + sanitized, 70/70 records
with verified parseable companions (129 files re-parsed, SHA/bytes match), 0 DOI/PDF-SHA
duplicates, 0 overlap vs `exclusion_index.json` (DOIs, SHAs, ORCIDs, OpenAlex author IDs),
0 paired author overlaps, 0 orphan files, 0 `_tmp` residue (directory removed).

Virgin benchmark: `manusift-core` / `apps/backend` screening was NOT run on val_v2.
Writes were confined to `benchmarks/val_v2/shards/s1_excel_nature_bmc/`.
