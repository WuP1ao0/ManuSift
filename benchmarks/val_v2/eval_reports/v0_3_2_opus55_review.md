# ManuSift v0.3.2 backend hotfix: Principal Code Review R1

- **Reviewer:** Principal Code Reviewer (agy + Claude Opus 5.5, high)
- **Scope:** C1 (Excel and correlation-matrix FP hardening), C2 (detector crash fixes and giant-workbook budgets), C3 (EvidenceCoverage abstention and companion table to PDF anchoring), on `release/v0.3.1` @ `e351222` plus the uncommitted working tree as of 2026-12-13 07:20 local.
- **Method:** I read the `git diff` of every C1/C2/C3 file and all three new test files. I also wrote read-only reproduction probes that use synthetic inputs only, ran the full non-val test suite, the control-plane isolation probe, and both seal checks. No screening was run on `val_v2` or `val_20`. No file under `packages/`, `apps/`, `benchmarks/bench_500/` or `benchmarks/val_v2/manifests/` was modified, and `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider` were set throughout.

## Top-line verdict: **`CHANGES_REQUESTED`**

The crash fixes, the Weyl-bounded correlation check, the calcChain and raw-vs-PDF caps, and the latency work are sound and principled. Recall on genuine interior overrides, single rogue fudge factors, diverse non-zero highlight offsets and impossible correlation matrices is preserved in the cases the tests cover. I found no hardcoded DOIs, titles, journals, sheet names or `val_v2` hacks.

However, two defects I reproduced block release:

1. **C2:** the new streaming ingest path silently drops every data column of large workbooks that open with a title banner, and it drops all highlights.
2. **C3 × C1:** every `xlsx_xml_formula_forensics` finding is still anchored to PDF page 1, because the detector emits a hardcoded `raw["page"] = 0` that enrichment treats as a valid anchor. The unit test hides this by omitting the key.

There are also four code-level MAJOR findings (fudge-factor recall holes, silent truncation not reported to coverage, wrong-locus file fallback, abstention semantics) and one MAJOR process finding (val_v2 is no longer held-out for the families C1 tuned).

## Verification results (non-val)

| Gate | Result |
|---|---|
| `pytest packages/manusift-core/tests/ apps/backend/tests/ -q` | **75 passed** in 21.2 s (exit 0) |
| Control plane: heavy modules after import / OpenAPI export / inside and after TestClient | `[]` / `[]` / `[]` / `[]`; `/health` `heavy_modules_loaded == []` |
| `/api/v1/agent/tools` | 200, **9 tools** |
| OpenAPI | **21 paths**, the 3 required routes are present. `info.version` is still `0.3.1` (NIT N3) |
| `verify_val_v2_seal.py` | exit 0, `SEAL OK: 200 entries (pos=100, neg=100, pairs=100, companions=202), root_sha256=bc0e43f9…8dfd` |
| `bench_500/scripts/verify_seal.py` | exit 0, `SEAL OK: 200 val entries (pos=100, neg=100), root_sha256=ea9b8cd1…16d5ce` |
| E2E latency, synthetic 20 sheets × 5,000 × 20 workbook, full tier | ingest 0.40 s + screening 4.38 s, 0 failed detectors (slowest: `xlsx_xml_formula_forensics` 1.94 s) |
| E2E latency, synthetic 4 × 3,000 × 60 workbook | ingest 0.39 s + screening 2.44 s |

Probe scripts (scratch, outside the repo): `repro_review.py`, `control_plane_probe.py`, `latency_probe.py` in `C:\Users\22509\.gemini\antigravity-cli\brain\c2d48aab-e808-4966-a2c4-3941014cae4e\scratch\`.

---

## BLOCKER

### B1. C2: the streaming xlsx ingest truncates every row to the width of the first non-empty row, losing all data columns behind a title banner. It also drops highlights.

- **Where:** `packages/manusift-core/src/manusift_core/ingest/xlsx.py:518-531` (header = first non-empty row, trailing blanks trimmed; then `cells = cells[: len(headers)]`) and `:551` (`highlighted_cells=[]`). The path is chosen by `_should_use_read_only_xlsx` (`:189-241`) for any workbook over 2.5 MB compressed, over 4 MB of sheet XML, over 50k estimated cells, or with more than 16 sheets. That is exactly the large Source Data population.
- **Repro** (`repro_review.py` R1): the same layout, with `A1 = "Source data for Fig. 2a"`, row 2 headers and 19 numeric columns, parsed at two sizes:
  ```
  small/full-DOM : n_headers=20 n_rows=41   row_widths=[20] highlights=1
  large/streaming: n_headers=1  n_rows=2000 row_widths=[1]  highlights=0
  ```
  19 of 20 columns vanish silently. Every downstream table detector sees a one-column table and emits nothing, so the paper can come out `clean`. The full-DOM path (`_append_sheet_as_one_table`, `:777-799`) keeps full-width rows, so this is a regression in the new path. The title-banner layout is standard in Nature-family `Source_Data_Fig*.xlsx`.
- **Fix:**
  1. In `_parse_xlsx_sheet_streaming`, do not trim headers to the last non-empty header cell, and do not truncate data rows to `len(headers)`. Size both to `effective_max_col` (or the max non-empty width seen), padding headers with `""` as the full-DOM path does.
  2. Better still, detect a single-cell banner row (one non-empty cell and the next row wider) and promote the next row to the header, recording the banner as `fig_name`/title. Apply the same rule in both paths.
  3. Record `highlights_unavailable=True` on streamed tables, or extract fills in a bounded way (see M2), so the loss of highlight coverage is visible.
  4. Add a regression test: a workbook over 50k cells with a title row asserts `len(headers) == n_cols` and full-width rows.

### B2. C3 × C1: `xlsx_xml_formula_forensics` hardcodes `raw["page"] = 0`, enrichment accepts it as a valid PDF anchor, and every formula/XML finding lands on page 1.

- **Where:** `detectors/xlsx_formula_forensics.py:1034, 1109, 1230, 1282, 1347, 1482, 1522, 1564, 1595, 1624, 1663` (`"page": 0`) and `postprocess/location_enrichment.py:698-709` (`has_page = _is_valid_pdf_page(raw.get("page"))`, which is True for 0, so resolution is skipped; bbox is only set when the resolved page equals 0).
- **Repro** (`repro_review.py` R6): a real `XlsxFormulaAndXmlDetector` run on `Source_Data.xlsx` with sheet `ED Fig 1`, where `anchor_tables_to_pdf` correctly anchors the table to page 3 (caption "Extended Data Fig. 1." on page 3):
  ```
  table pdf_page: [3]
  override E6 page: 0 bbox: None          <- production path (detector emits page=0)
  override(no page key) page: 3           <- what the unit test exercises
  ```
  `test_coverage_and_anchoring.py:498-507` builds this finding without a `page` key, so the test passes while the production path keeps the wrong locus. This is the companion-channel wrong-locus inflation the sign-off named as a gating gap (table_source_data 4/16, wrong-locus 40.5%), unresolved for the highest-volume companion detector.
- **Fix** (either option; doing both is safest):
  1. In `xlsx_formula_forensics.py`, stop emitting `"page": 0` for workbook-local findings. Omit the key, or set it to `None`. Keep the real PDF page only for `raw_replicate_vs_pdf_summary` (`page_0idx`, `:1802`). Check that `normalize_finding` / `TableRelationEvidence` accept a missing page; it is already Optional in the C3 test path.
  2. In `enrich_findings_with_locations`, for companion detectors, treat `page == 0` as unanchored when the finding carries `file`/`sheet` and no `pdf_tables`/`pdf{N}-t` id.
  3. Change the test fixture at `test_coverage_and_anchoring.py:506` to include `"page": 0`, or better, run the real detector on a generated workbook as R6 does.

---

## MAJOR

### M1. C1: the fudge-factor sibling logic has three reproducible recall holes, including non-monotonic severity.

- **Where:** `detectors/xlsx_formula_forensics.py:1241` (only `info["suspicious"][0]` is evaluated), `:1249-1252` (uniform skip on the column **or** row axis short-circuits a rogue verdict on the other axis), and `:1254-1263` (rogue means `same_col <= 2` in absolute terms).
- **Repro** (`repro_review.py` R2–R4):
  ```
  R2  10-row column "=B*2.54", one cell "=B6*2.54*1.137"   -> findings: []            (control without 2.54: C6 HIGH)
  R3  sample row 6 fudged "*1.137" in 3 sibling columns     -> findings: []
  R4  k tampered cells of 10:  k=1,2 HIGH | k=3,4 LOW | k>=5 suppressed entirely
  ```
  - **R2:** the rogue 1.137 hides behind the column's uniform conversion constant. `suspicious[0]` is 2.54, which is uniform, so the whole cell is skipped.
  - **R3:** one sample tampered across all of its measurement columns is uniform along its row, so it is skipped, even though each column has 9 clean siblings.
  - **R4:** more tampering yields lower severity. This is the "make it significant" pattern: a handful of rows in one group.
- **Fix:**
  - Evaluate every suspicious constant in a cell independently and take the maximum severity.
  - Count siblings per constant as the formulas in that column/row that do **not** contain that constant, rather than the globally "clean" formulas.
  - Decide rogue status with a minority-fraction test, e.g. `same/(same+siblings) <= 1/3` with `siblings >= 4`, instead of `same <= 2`.
  - Apply the uniform-conversion skip only when the constant is uniform along the axis **and** the orthogonal axis does not show it as a minority deviation. If it does, emit MEDIUM (triage) rather than skip. Row-uniform constants are ambiguous because per-sample dilution factors are legitimate.
  - Add tests R2–R4. These are synthetic, so there is no val leakage.

### M2. C2 × C3: caps and budgets truncate inspected data silently, so EvidenceCoverage can endorse uninspected data.

- **Where:**
  - Ingest caps: `ingest/xlsx.py:100-104` (16 sheets, 2,000 rows, 64 cols, 150k cells, 3 s), applied at `:407-418, :536, :801`. They only `log.info`.
  - `xlsx_formula_forensics` `sheets_truncated`/`cells_truncated`/`budget_exceeded` exist only in `DetectorResult.stats`.
  - `source_data_consistency` `budget_capped` (`:668`) is diagnostic only.
  - Near-dup is capped at 600 rows and a 1.5 s per-document budget (`table_forensics.py:317-319, 361`).
  - `evidence_coverage.py:105-192` reads none of these. A grep for `truncat|capped|budget` in `evidence_coverage.py`/`engine.py` returns nothing.
- **Evidence:** `latency_probe.py` on a 20-sheet workbook yields only **4 tables**, so 16 of 20 sheets were never inspected and nothing records it. Rows beyond 2,000 and columns beyond 64 are dropped the same way.
- **Fix:**
  - Stamp truncation metadata on `ExtractedTable` (e.g. `truncated_rows`, `truncated_cols`, `streamed_no_highlights`) and on `doc.metadata["ingest_caps"]` (sheets skipped, cells skipped, deadline hit).
  - Have `compute_evidence_coverage` downgrade `sufficient_for_screening` to `partial_coverage` and add reason `companion_data_truncated:<details>` whenever any cap fired.
  - Surface detector-level `budget_exceeded` through the step outcome (`DetectorStepOutcome.reason`).
  - In `source_data_consistency`, suppress (or demote to info) `pdf_missing_in_source` (`:518`) when `src_capped`, because a truncated SI inflates the missing fraction (FP).

### M3. C3: the file-level fallback and generic setdefault keys produce wrong-locus anchors instead of abstaining.

- **Where:** `postprocess/location_enrichment.py:630-642` (file-name fallback to the first anchored table of that file), `:525-527` (`file_anchor_map.setdefault`), and `:507-516` (bare `sheet_name` and `Table #{t_index+1}` keys shared across workbooks, first one wins).
- **Repro** (`repro_review.py` R8): workbook `MOESM3.xlsx` with sheets `Fig 1` (anchored to page 2) and `Raw counts` (unanchorable). A finding on `Raw counts` is anchored to **page 2**. Bare sheet names like `Sheet1`/`Data` recur across companion files, and `Table #N` uses `doc.tables` indices while detectors label with `_safe_tables` indices, so these keys can mis-resolve too.
- **Fix:**
  - Use the file-level fallback only when every anchored table from that file resolves to the same page. Otherwise return `(None, None)`, which is explicit abstention, as the sign-off required.
  - Drop the bare `sheet_name` / `Table #N` keys unless they are unique across `doc.tables`.
  - Add `raw["anchor_method"] ∈ {pdf_table_id, file_sheet, caption, mention, file_fallback}` so the UI and locus metrics can separate exact anchors from guesses.

### M4. C3: abstention ignores attached-but-unextracted companions and detector failures, and `partial_coverage` never abstains.

- **Where:** `postprocess/evidence_coverage.py:168-192`. `companion_tables_unextracted` and `detector_failures_present` only go into `unverifiable_reasons`, and `abstention_recommended = status == "insufficient_evidence"`.
- **Impact:** the sign-off listed 12 val_v2 excel papers with companions passed but 0 tables extracted. With text and images present they stay `partial_coverage` and `abstention_recommended=False`, so a `clean` verdict is presented without the Source Data channel ever being inspected. B1 (column loss) and m3 (non-UTF8 CSV drop) feed this same state. The multimodal slice is also unchanged: still 80/80 `partial_coverage` with abstention false, which was the exact gap in the sign-off.
- **Fix:**
  - At minimum, set `abstention_recommended=True` (reason `companion_tables_unextracted`) when `companions_attached and companion_tables == 0`.
  - Do the same when `failed > 0` hits a detector whose modality is the only evidence channel.
  - Add a separate `clearance_withheld: bool` (verdict `clean` and status != `sufficient_for_screening`) so `clean` is never rendered as "cleared" on partial coverage.
  - Add it to the `EvidenceCoverageSummary` Pydantic model as an optional field, so it stays backward-compatible.

### M5. Process: val_v2 is no longer a held-out set for the check families C1 recalibrated.

- C1's new caps in `postprocess/finding_calibration.py` (`highlight_fixed_offset_cap_medium` `:513`, `xlsx_forensics_triage_cap_medium` `:518`, cross-table offset / zero-SD caps, trivial-repeat demotion in `table_highlight.py`) map one-to-one onto the FP families enumerated in `VAL_V2_FINAL_SIGNOFF_REPORT.md` Appendix A. The rules are principled and contain no paper-specific constants. But they were chosen after looking at val_v2 failures, so any v0.3.2 FPR or recall reported on val_v2 is a dev-set number.
- The inline justification "Companion-Excel stress audit (25 clean Nature/BMC Source Data files)" (`finding_calibration.py`, `companion_excel_triage_cap_medium` block) does not document provenance or disjointness from val_v2.
- **Required:** label any val_v2 re-run as non-held-out, and evaluate v0.3.2 on a fresh sealed companion-bearing split, as the sign-off itself states ("Any new threshold needs a fresh sealed split"). Record the 25-file audit list and its disjointness proof.

---

## MINOR

- **m1 (C1, recall tradeoff):** `table_highlight.py:375-392`. Zero-offset highlighted columns with ≥3 distinct values (diverse duplicated columns, a classic copy-a-group fabrication) went from HIGH to MEDIUM. That is defensible as triage, but it should be stated in release notes. Separately, `:362` pairs values by sorted position (`left[:n], right[:n]`) rather than by shared row index. When two columns highlight different row sets, misaligned rows are differenced, which can cause both FPs and FNs. Pair on the intersection of row indices instead.
- **m2 (C1, unreachable rule):** the `low_diversity_fixed_offset_cap_medium` branch (`finding_calibration.py:318`) requires `raw["distinct_values"]`, which `table_relationships` never emits (`table_relationships.py:1308-1315`). The C1 test exercises synthetic raw only. R5 confirms the detector-level filter already suppresses the low-diversity case, so this is dead code. Either emit `distinct_values` from `table_relationships` or remove the branch.
- **m3 (C2, edge case, pre-existing):** a non-UTF8 CSV raises `UnicodeDecodeError` (R7: latin-1 and GBK both fail) and is silently dropped by `ingest/pdf.py:557-567`. Add an encoding fallback (`utf-8-sig` → `cp1252` → `gb18030`, or `charset_normalizer` if available). `.xls` returns `[]` silently. That is acceptable, but it should feed M4's `companion_tables_unextracted`.
- **m4 (C2 test realism):** `test_near_duplicate_row_true_positive_preserved_on_100_rows` asserts HIGH at detector level, but `finding_calibration.py:534/547` demotes `table_near_duplicate_row` to **info** in the pipeline. The "TP preserved" claim does not hold end to end. Either document that or test through `calibrate_findings`.
- **m5 (C2, latency):** the budgets are per workbook (`WORKBOOK_BUDGET_SECONDS=2.5`, ingest 3 s) with no per-paper aggregate and no per-detector timeout in `engine.run_screening`. N companion files cost about N × (3 + 2.5) s. Add a per-paper companion budget.
- **m6 (C2, streaming semantics):** the streaming path skips `detect_xlsx_figs`, so large multi-panel sheets are flattened into one table. Cross-panel column relationships (fixed offset / ratio) then become possible FPs on big workbooks only. Record `fig_split_skipped=True`, or run a bounded header-row fig scan.
- **m7 (C3, bbox semantics):** a companion finding's `bbox` is the caption text-block bbox (`location_enrichment.py:498-499, 628`) but is labelled `coord_space: pdf_pt` like a true table region. Add `bbox_kind: "caption"` so the UI does not imply cell-level localisation.
- **m8 (C3):** enumerations lose later keys: `"Tables 1 and 2"` → `["table:1"]` only (asserted by the test). That is acceptable for anchoring, but it should be documented.
- **m9 (pre-existing):** RNG formulas (`RAND`/`RANDBETWEEN`) are always HIGH (`xlsx_formula_forensics.py:1218-1239`), even though they are routinely used for legitimate randomisation and allocation sheets. Consider MEDIUM unless the RNG output feeds a reported column.

## NIT

- **N1:** `stat_extra.py:647`: `label_blob` is now computed but unused, and `_is_corr_like_header` (`:479`) is dead after the C1 change.
- **N2:** `stat_extra.py` Weyl block: when `rounding_bound > 0.5`, `tol` is capped at 0.5 while `noise_floor` exceeds it. The reported `weyl_tolerance` is then below the effective gate. Also report `noise_floor` in raw. The bound itself (‖E‖₂ ≤ ‖E‖_F < ½·n·10⁻ᵈ) is rigorous.
- **N3:** OpenAPI `info.version` and package versions are still `0.3.1`. Bump them in the release step.
- **N4:** `table_stats.py:930-934`: after the early `continue`, `extreme_ratio` is always 0 in the evidence payload.
- **N5:** `stats_algo.py` `_reg_inc_beta`: on exception it now returns 0.0 (previously 1.0). Both are silent extremes, so log or return None.
- **N6:** C1/C2/C3 edits are interleaved with roughly 12k lines of uncommitted v0.3.1 changes in the same files (78 modified files vs `e351222`). No per-worker diff can be reviewed in isolation. Commit the v0.3.1 baseline first, then land C1/C2/C3 as separate commits.

---

## Checklist answers

| Question | Answer |
|---|---|
| Hardcoded DOIs/titles/journals/sheet names/val hacks in `manusift-core` | **None found** in C1/C2/C3 code. The only DOI-prefix table is the pre-existing publisher-baseline map (`finding_calibration.py:872-897`), which is publisher-level, not per paper. |
| Thresholds principled? | Mostly yes. Weyl rounding bound (correct worst case), unit-diagonal guard, highlight n≥6 and distinct≥3, calcChain capped at medium, raw-vs-PDF at medium. The exception is fudge-factor rogue status (absolute `≤2`, M1). |
| Genuine interior override still HIGH? | Yes (contiguous run ≥5, test passes). Boundary or last-row tampering is skipped by design. |
| Rogue fudge on 1 of N siblings still HIGH? | Yes in the simple case. **No** behind a conversion constant, across a row, or when 3 or more cells are tampered (M1). |
| Diverse non-zero `fixed_offset` still HIGH? | Yes (table_relationships R5 "diverse" → HIGH after calibration; highlight test → HIGH). |
| Impossible correlation matrix still HIGH? | Yes (λ_min = −0.8 → HIGH). A rounded valid PSD matrix is not flagged. |
| C2 caps break normal workbooks / highlights / near-dup? | Normal-sized (full-DOM) workbooks are fine and keep highlights. **Large workbooks lose columns and highlights (B1)** and are truncated silently (M2). Near-dup pigeonhole indexing is exact for Hamming ≤2 (recall preserved within the 600-row cap). |
| C3 cross-type collisions (Fig 1 ↔ Table 1 ↔ Supp Fig 1)? | **None.** Ordered pattern masking keeps `ed_fig`/`supp_fig`/`supp_table`/`supp_data`/`fig`/`table` disjoint, which I confirmed by reading the patterns and running the test. Wrong-locus comes from the page-0 placeholder (B2) and the file fallback (M3), not from key collisions. |
| Backend Pydantic compatibility | `EvidenceCoverage.to_dict()` validates against `EvidenceCoverageSummary`. OpenAPI 21 paths, 9 agent tools. |
| Crash safety (NaN/inf/−inf/>1e18/None/empty/0-row/1-col/.xls/non-UTF8/giant) | NaN/inf/huge-float crashes are fixed (`_safe_mean_pstdev`, `_coerce_number`, guarded tails). Empty, header-only, `.xls` and 1e308 replicates do not crash. A non-UTF8 CSV raises and is dropped silently (m3). |

## Required to flip to APPROVE

1. Fix B1 and B2, each with a regression test that runs the real ingest/detector path.
2. Fix M1–M4, or explicitly accept each one in writing with owner sign-off. M2 and M4 can share one change: truncation and unextracted flags feeding coverage.
3. Agree on M5's evaluation protocol: fresh sealed split, with val_v2 numbers labelled non-held-out.
4. Re-run this verification suite.


---

## Round-2 Re-Review (2026-12-13, 07:40–07:55 local)

- **Reviewer:** Principal Code Reviewer (agy + Claude Opus 5.5, high).
- **Scope:** the Round-2 edits (mtime ≥ 07:24) to:
  - `contracts.py` (core and backend)
  - `ingest/xlsx.py`, `ingest/table_extractor.py`
  - `xlsx_formula_forensics.py`, `table_highlight.py`, `stat_extra.py`, `table_stats.py`, `source_data_consistency.py`
  - `finding_calibration.py`, `evidence_coverage.py`, `location_enrichment.py`
  - the three hotfix test files
- **Read-only:** I did not modify any code, and I ran no screening on val_v2 or val_20.

### Round-2 verdict: **`CHANGES_REQUESTED`** (0 BLOCKER, 3 MAJOR, 4 MINOR)

Both R1 blockers are fixed and verified on the real production path. Most R1 findings are closed. Three issues prevent APPROVE:

- **R2-M1:** the M2 fix only half-reaches production.
- **R2-M2:** a new truncation false negative.
- **R2-M3:** the M1 fix introduced a new medium false-positive flood.

Each fix is small and surgical (a few lines plus one test each).

### Verification re-run

| Gate | R1 | Round-2 |
|---|---|---|
| `pytest packages/manusift-core/tests/ apps/backend/tests/ -q` | 75 passed | **87 passed** (24.1 s, exit 0) |
| Control plane: heavy modules (import / OpenAPI / TestClient / `/health`) | `[]` | **`[]` / `[]` / `[]` / `[]`** |
| `/api/v1/agent/tools` | 9 | **9** (200) |
| OpenAPI paths | 21 | **21**, required routes present (`info.version` still `0.3.1`, N3 open) |
| `verify_val_v2_seal.py` | exit 0 | **exit 0**, `SEAL OK … root_sha256=bc0e43f9…8dfd` |
| `bench_500/scripts/verify_seal.py` | exit 0 | **exit 0**, `SEAL OK … root_sha256=ea9b8cd1…16d5ce` |
| E2E latency, 20 × 5,000 × 20 workbook | 0.40 + 4.38 s | **0.40 + 4.53 s**, 0 failed |
| E2E latency, 4 × 3,000 × 60 workbook | 0.39 + 2.44 s | **0.42 + 2.80 s**, 0 failed |

### R1 probe re-run (`repro_review.py`)

| Probe | R1 result | Round-2 result | Status |
|---|---|---|---|
| R1 streaming title banner | headers=1, row_widths=[1], highlights=0 | **headers=['Sample','Rep1',…] ×20, row_widths=[20]**; highlights=0 but `streamed_no_highlights` is flagged | ✅ B1 fixed |
| R2 rogue behind `×2.54` | `[]` | **C6 HIGH** | ✅ |
| R3 row-wide fudge | `[]` | **C6/D6/E6 MEDIUM** (triage) | ✅ |
| R4 k of 10 tampered | 1–2 H, 3–4 L, ≥5 none | **1–3 HIGH, 4–6 MEDIUM** (monotone, never suppressed) | ✅ |
| R5 low-diversity offset | no finding | no finding (dead branch removed, m2) | ✅ |
| R6 real detector page | page **0**, bbox None | **page 3**, caption bbox (pdf_pt) | ✅ B2 fixed |
| R8 file-fallback wrong locus | page **2** | **page None** (abstained) | ✅ M3 fixed |
| R7 latin-1 / GBK CSV | UnicodeDecodeError | **decoded** (`Gruppe/Wert`, `组别/值`) | ✅ m3 fixed |
| R7 other edges (empty, `.xls`, header-only, 1e308) | OK | OK | ✅ |

Other closed items:
- An abstained companion finding normalizes cleanly with `page=None` (`round2_probes.py` P5).
- M4 is resolved at code level: abstention now covers attached-but-unextracted companions and sole-modality failures; `clearance_withheld` is added; the backend `EvidenceCoverageSummary` gains optional fields.
- m1 (row-index pairing), N1, N2 and N4 are confirmed in the diffs.
- M5 is accepted by the protocol owner: val_v2 is retired as a held-out set, and any v0.3.2 sign-off requires a fresh sealed split.

### Round-2 MAJOR

#### R2-M1. M2 is incomplete: detector-level truncation never reaches EvidenceCoverage in production, and the test passes only with a fake step object.

- **Where:** `postprocess/evidence_coverage.py:124-142` reads `step.stats` and `step.reason` on done steps. But `engine.DetectorStepOutcome` (`engine.py:96-104`) has **no `stats` field**, and the done branch (`engine.py:281-291`) never sets `reason`. So this whole block is dead code in production.
- **Why the test passes:** `test_coverage_and_anchoring.py:259-264` builds the step as a `SimpleNamespace(..., stats={"budget_exceeded": True})`. This is the same test-vs-production divergence pattern as B2.
- **Repro** (`round2_probes.py` P4): a 14-sheet companion workbook. That is under the ingest cap of 16, so `truncation_info` stays empty, but over the `xlsx_formula_forensics` cap of 12.
  ```
  xlsx forensics stats: sheets_truncated_workbooks=1
  coverage: status=sufficient_for_screening truncation_reasons=[]
  ```
  Sheets 13–14 never receive formula/XML forensics, yet coverage reports full sufficiency. The same silence applies to the forensics per-sheet cap (40k cells) and its 2.5 s budget, the near-dup 600-row cap and 1.5 s budget, and the SDC `budget_capped` when ingest was not truncated.
- **Fix** (about 5 lines):
  - Add `stats: dict[str, Any] = field(default_factory=dict)` to `DetectorStepOutcome`.
  - Pass `stats=dict(res.stats or {})` in the done branch at `engine.py:283`.
  - Have `xlsx_formula_forensics` and `NearDuplicateRowDetector` expose their truncation and budget counters in `stats`.
  - Replace the `SimpleNamespace` in the test with a real `run_screening` call (as in P4), asserting `partial_coverage` plus a `companion_data_truncated:*` reason.

#### R2-M2. M2 is incomplete: row-cap truncation is not flagged when the sheet has blank separator rows.

- **Where:** `ingest/xlsx.py:598-643` (streaming) and `:909-956` (full DOM). Both scan only `MAX_ROWS_PER_SHEET + 12` rows. `truncated_rows` is set only when a 2001st data row is actually read. If more than 12 blank rows fall in that window (block-separated Source Data layouts), the scan ends with fewer than 2,000 rows, and everything below row 2,012 is dropped with **no flag**.
- **Repro** (`round2_probes.py` P2): 60 blocks of 50 rows, each block followed by a blank row (3,000 data rows).
  ```
  rows=1972 of 3000 data rows; truncation_info={'streamed_no_highlights': True, 'fig_split_skipped': True, ...}  (no truncated_rows)
  ```
- **Fix:** after the loop, set `truncated_rows=True` whenever `ws.max_row` is known and greater than the last scanned row index. Otherwise, set it when the iterator was exhausted by `max_row` rather than by the sheet ending. Add P2 as a regression test.

#### R2-M3. The M1 fix introduces a new medium false-positive flood: a uniform unit-conversion column next to a homogeneous formula block flags every cell.

- **Where:** `detectors/xlsx_formula_forensics.py:1270-1282`, the `col_is_uniform` branch. It emits MEDIUM when the row view shows the constant as a minority among ≥4 structurally identical siblings. A standard "raw → normalized block → converted column" layout matches this on **every row**.
- **Repro** (`round2_probes.py` P3):
  - Raw values are in columns B–F.
  - The normalized block G–K is `=B{r}/B$2` …, so every row has 5 identical relative patterns.
  - Column L is a 100% uniform `=G{r}*2.54` (`col_other == 0`).
  ```
  fudge findings on uniform '=G*2.54' column: 12 -> [('L2','medium'), ('L3','medium'), ...]
  ```
  This is a clean-negative layout that R1 did not flag and Round 2 now does, 12 times. In a hotfix whose goal is FP suppression on companion Excel, medium floods can push clean papers to `suspect`.
- **Fix:**
  - Never flag through the orthogonal-row path when the constant is **100% uniform in its column** (`col_other == 0`). A whole-column constant is a conversion by construction; a transposed layout would show the deviation in the row's own column instead.
  - Otherwise, require the homogeneous row siblings to share the target cell's pattern **with the constant removed**.
  - Also emit at most one finding per (sheet, column, constant), carrying a `cells` list.
  - Add P3 as a negative regression test next to the existing R3 positive test.

### Round-2 MINOR

- **R2-m1, banner promotion over header-less numeric data:** `ingest/xlsx.py:628-637` and `:943-953` (full DOM). This is a new data-row loss and mislabel. When a single-cell title sits directly above numeric data with no header row, the first **data** row is promoted to `headers`. In P1 the headers became `['3.71','4.02','4.33']` and the data row was lost (11 of 12 rows). Fix: promote only when the candidate row is label-like (most non-empty cells pass `self_str_is_label`/non-numeric). Otherwise keep the banner as `fig_name` and use `col_N` headers.
- **R2-m2, stale contract artifacts:** `apps/backend/src/manusift_server/contracts.py:218-219` adds `clearance_withheld` and `abstention_reasons`. But `contracts/openapi.json`, `contracts/generated/ts/api.d.ts`, `contracts/generated/rust/contracts.rs` and `apps/desktop/src/generated/api.d.ts` were not regenerated, so desktop/Rust clients cannot see the new abstention fields. Run `scripts/codegen_contracts.py`. The path count stays 21.
- **R2-m3, misleading reason label:** `evidence_coverage.py:314-315` labels every truncation as `companion_data_truncated:*`, including flags from `pdf_text_stat` tables (the `table_extractor` caps). Prefix by source (`pdf_text_truncated` vs `companion_data_truncated`) so triage is not misled.
- **R2-m4, broad file-fallback key:** `location_enrichment.py:866-876` uses the whole location host as a file key when `eff_file` is empty (`file_candidates.append(loc_host)`). With the single-page restriction this is now safe, but the key can match an unrelated `Table …` host string. Prefer requiring an explicit file or `::` host.

### Required to flip to APPROVE

1. **R2-M1:** propagate `res.stats` to the step outcome, and test with a real `run_screening`.
2. **R2-M2:** flag row-cap truncation from `ws.max_row` versus the last scanned row, and add P2 as a test.
3. **R2-M3:** suppress the orthogonal-row MEDIUM for 100% column-uniform constants (or dedupe per column), and add P3 as a negative test.
4. Re-run this suite.

R2-m1 and R2-m2 are recommended in the same pass. Round-2 probe script: `C:\Users\22509\.gemini\antigravity-cli\brain\c2d48aab-e808-4966-a2c4-3941014cae4e\scratch\round2_probes.py`.


---

## Round-3 Final Verification (2026-12-13, 07:47–07:52 local)

**Verdict: APPROVE.** R2-M1, R2-M2 and R2-M3 are fixed, and each fix was checked through the real production path (`run_screening` and real ingest), not only through unit tests. R2-m1, R2-m3 and R2-m4 are also fixed. Nothing regressed. There is one new MINOR (R3-m1). It errs in the safe direction: it withholds clearance, it does not miss findings. It does not block the release and can be fixed in a follow-up.

Round-3 edits reviewed (mtime ≥ 07:45): `engine.py` (`DetectorStepOutcome.stats`), `ingest/xlsx.py`, `detectors/xlsx_formula_forensics.py`, `detectors/table_forensics.py`, `postprocess/evidence_coverage.py`, `postprocess/location_enrichment.py`, plus 3 test files.

### Verification

| Check | Result |
|---|---|
| `pytest packages/manusift-core/tests apps/backend/tests` | **92 passed** (Round 2: 87), 23.5 s |
| Control plane | heavy modules `[]` at every stage; 9 agent tools; 21 OpenAPI paths; `info.version` still `0.3.1` (N3 still open) |
| val_v2 seal | `SEAL OK root_sha256=bc0e43f9…608dfd`, exit 0 |
| bench_500 seal | `SEAL OK root_sha256=ea9b8cd1…16d5ce`, exit 0 |
| Latency 20×5000×20 | ingest 0.40 s + screening 4.45 s, no failed detectors |
| Latency 4×3000×60 | ingest 0.42 s + screening 2.83 s, no failed detectors |
| Screening on val_v2 / val_20 | not run |

### Probes

| Probe | Round-2 result | Round-3 result | Status |
|---|---|---|---|
| P1 single-cell banner over numeric data | headers `['3.71',…]`, 11/12 rows | headers `col_1..col_N`, 12/12 rows, `fig_name` kept (full-DOM and streaming) | fixed |
| P2 blank separators + more than 2000 rows | no `truncated_rows` | `truncated_rows: True` | fixed |
| P3 uniform `=G*2.54` column beside a normalized block | 12 MEDIUM FPs | 0 findings | fixed |
| P4 14-sheet workbook → coverage | `sufficient_for_screening` | `partial_coverage`, with reasons `…xlsx_xml_formula_forensics:sheets_truncated(_workbooks)` | fixed |
| P5 normalize with page `None` | `None` | `None` | ok |
| R1 streaming title row | ok | headers ×20, row widths `[20]` | ok |
| R2 rogue fudge behind a conversion constant | C6 HIGH | C6 HIGH | ok |
| R3 rogue row across 3 columns | C6/D6/E6 MEDIUM | unchanged (row-uniform branch, unaffected by the R2-M3 change) | ok |
| R4 severity vs k | k=1–3 HIGH, k=4–6 MEDIUM | unchanged | ok |
| R5–R8, edge CSV/xlsx cases | ok | unchanged | ok |

### Diff review notes

- **R2-M1:** `engine.py:105,292,305` adds a `stats` field and passes it through on both the done and failed branches. `evidence_coverage.py:147-184` reads the stats keys, and the old `reason`-text heuristic is now only a fallback. The test now uses a real `run_screening` instead of `SimpleNamespace`, which closes the test-vs-production gap. The backend's `worker_entry.py` copies only named step attributes, so the new field cannot leak into the API contract.
- **R2-M2:** both ingest paths now track `scanned_rows`. Streaming also reads one row past the window (`xlsx.py:621-682`), and full-DOM checks `ws.max_row` (`:953-1030`). The logic is correct, but see R3-m1.
- **R2-M3:** `xlsx_formula_forensics.py:1316-1338` adds three guards: `col_other == 0` means skip, the orthogonal-row MEDIUM needs at least 4 row siblings whose pattern matches the constant-stripped formula, and `:1415-1455` emits one finding per `(column, constant)` with a `cells` list. The positive control (R2, C6 HIGH) still fires.
- **R2-m3 / R2-m4:** the PDF vs companion prefixes are split for table `truncation_info` (`evidence_coverage.py:129-139,186-190`). The file fallback now needs an explicit file field or a `file :: sheet` host (`location_enrichment.py:863-870`). R8 still abstains.

### New findings

**R3-m1 (MINOR, safe direction): false `truncated_rows` when cells that are only formatted extend `max_row`.**
- Location: `ingest/xlsx.py:630-632,676-682` (streaming) and `:971-973,1024-1030` (full-DOM).
- Probe Q1 (`scratch/round3_probes.py`): a sheet with 1500 data rows, all captured, plus one empty cell with only a fill at row 5000. Both paths report `rows=1500` with `truncated_rows: True`. That gives `partial_coverage` and then `clearance_withheld=True` (`evidence_coverage.py:376,410`) even though no data was dropped.
- Cause: the "row past the window" check and the `ws.max_row > scanned_rows` check treat formatted but blank rows as data. This pattern is common in publisher Source Data templates.
- Fix: flag truncation only when a non-empty value exists past the window. In streaming, keep iterating `values_only` past `max_scan_rows` up to a bounded limit and stop at the first non-empty row. Alternatively, emit a softer flag such as `rows_beyond_window_unverified` that does not set `partial_coverage`.

**R3-n1 (NIT):** one truncation event produces two reasons (`…:sheets_truncated` and `…:sheets_truncated_workbooks`) because both the boolean and the counter match `_truncated`/`_workbooks`. Suggestion: drop the `*_workbooks` counters at `evidence_coverage.py:156-163`.

**R3-n2 (NIT):** step-stats reasons always use the `companion_data_truncated:` prefix (`evidence_coverage.py:165,181`). So a detector such as `table_forensics` that is capped on PDF-extracted tables gets labeled as companion. The R2-m3 split only covers table `truncation_info`.

### Carry-overs (not blocking)

- **R2-m2:** contract and TS/Rust codegen is not regenerated. This is deliberately deferred to the frontend session. Before the frontend uses `clearance_withheld`/`abstention_reasons`, run `scripts/codegen_contracts.py`.
- **N3:** `info.version` is still `0.3.1`. Bump it to `0.3.2` at release tagging.

Round-3 probe script: `C:\Users\22509\.gemini\antigravity-cli\brain\c2d48aab-e808-4966-a2c4-3941014cae4e\scratch\round3_probes.py`.
