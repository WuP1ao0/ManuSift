# Detector Catalogue

Generated from the live `manusift_core.detectors` registry (`_DETECTOR_SPECS`).

Each detector exposes a `Finding` with a deterministic `detector` id. Findings roll up to calibrated issues and per-detector report sections.

## Index

- [`ai_generated_figure`](#ai-generated-figure)
- [`author_emails`](#author-emails)
- [`bio_misidentified_cell_lines`](#bio-misidentified-cell-lines)
- [`bio_nucleotide_reagent_screen`](#bio-nucleotide-reagent-screen)
- [`chart_data_extract`](#chart-data-extract)
- [`citation_network`](#citation-network)
- [`cited_retraction`](#cited-retraction)
- [`compliance`](#compliance)
- [`cross_paper_image`](#cross-paper-image)
- [`data_availability_concern`](#data-availability-concern)
- [`figure_grim`](#figure-grim)
- [`figure_stat_text`](#figure-stat-text)
- [`figure_table_consistency`](#figure-table-consistency)
- [`figure_table_ocr`](#figure-table-ocr)
- [`forest_plot`](#forest-plot)
- [`image_dup`](#image-dup)
- [`image_forensics`](#image-forensics)
- [`image_noise_inconsistency`](#image-noise-inconsistency)
- [`image_sift_copymove`](#image-sift-copymove)
- [`image_ssim`](#image-ssim)
- [`image_statistics`](#image-statistics)
- [`imagehash_ahash`](#imagehash-ahash)
- [`imagehash_dhash`](#imagehash-dhash)
- [`imagehash_phash`](#imagehash-phash)
- [`imagehash_whash`](#imagehash-whash)
- [`metadata`](#metadata)
- [`page_raster_dup`](#page-raster-dup)
- [`panel_dup`](#panel-dup)
- [`panel_duplicate`](#panel-duplicate)
- [`paper_mill_authorship`](#paper-mill-authorship)
- [`paper_mill_template`](#paper-mill-template)
- [`pdf_hidden_prompt_injection`](#pdf-hidden-prompt-injection)
- [`pdf_metadata`](#pdf-metadata)
- [`pdf_occlusion_and_clipped_images`](#pdf-occlusion-and-clipped-images)
- [`pdf_vector_curve_duplication`](#pdf-vector-curve-duplication)
- [`ref_duplicate`](#ref-duplicate)
- [`ref_format_anomaly`](#ref-format-anomaly)
- [`source_data_consistency`](#source-data-consistency)
- [`stat_clinical_integrity`](#stat-clinical-integrity)
- [`stat_corr_psd`](#stat-corr-psd)
- [`stat_grim`](#stat-grim)
- [`stat_percent`](#stat-percent)
- [`stat_pvalue`](#stat-pvalue)
- [`stat_pvalue_pileup`](#stat-pvalue-pileup)
- [`stat_sprite`](#stat-sprite)
- [`supplementary`](#supplementary)
- [`table_benford`](#table-benford)
- [`table_cross_copy`](#table-cross-copy)
- [`table_duplicate_row`](#table-duplicate-row)
- [`table_file_metadata`](#table-file-metadata)
- [`table_forensics`](#table-forensics)
- [`table_highlight_focus`](#table-highlight-focus)
- [`table_near_duplicate_row`](#table-near-duplicate-row)
- [`table_outlier`](#table-outlier)
- [`table_relationships`](#table-relationships)
- [`table_round_bias`](#table-round-bias)
- [`text_patterns`](#text-patterns)
- [`text_tortured_phrases`](#text-tortured-phrases)
- [`xlsx_xml_formula_forensics`](#xlsx-xml-formula-forensics)

## Detectors

### `ai_generated_figure`

> Multi-probe AI-figure provenance & metadata detector.


### `author_emails`

> Inspect front and back matter author emails for free-mail / disposable domain patterns without penalizing institutional domains or repeated corresponding-author email listings.


### `bio_misidentified_cell_lines`

> Screen manuscript prose and tables against offline ICLAC register of misidentified and cross-contaminated cell lines.

- **requires**: `text_blocks`

### `bio_nucleotide_reagent_screen`

> Screen PCR primers and siRNA/shRNA sequences for cross-target reuse, identical F/R primers, non-IUPAC typos, and extreme homopolymer/GC anomalies.

- **requires**: `text_blocks`

### `chart_data_extract`

> For every image in the document, attempt to extract the bar-chart data. A finding is emitted per image that yields one or more bars.


### `citation_network`

> P2-D1 detector. The ``name`` attribute matches the module-level ``NAME`` constant so ``__init__`` can import the class without knowing it is ``CitationNetworkDetector``.


### `cited_retraction`

> Flags references whose DOI resolves to a retracted work via local Retraction Watch index and/or OpenAlex batch queries.


### `compliance`

> Scan document text for applicable compliance statements and validate any clinical trial registration IDs.


### `cross_paper_image`

> Flag figures whose pHash matches another paper in the local index.


### `data_availability_concern`

> Scan the data-availability section for red-flag phrases.


### `figure_grim`

> Run EasyOCR over each figure region, then GRIM-check every recognised percentage against plausible sample sizes.


### `figure_stat_text`

> Run EasyOCR over each figure region and emit a finding for every recognised text fragment that looks like a statistical descriptor.


### `figure_table_consistency`

> Check that the distribution of percentages in the prose matches the distribution in the tables.


### `figure_table_ocr`

> Recover table-like numeric grids from figure OCR (P4a).


### `forest_plot`

> Detect forest plots and cross-check their printed numeric column against basic invariants (CI brackets the estimate, CI is symmetric on the plot's axis, and the drawn whiskers agree with the printed numbers about crossing the null line). See the module docstring for the exact checks and recognition signals.


### `image_dup`

> Detect near-duplicate images inside the PDF.


### `image_forensics`

> Unified image forensics (P0/P1).


### `image_noise_inconsistency`

> Run the noise-level inconsistency algorithm on every image. One finding per image that contains at least one outlier block. Severity is "high" for >= 3 outlier blocks, "medium" for 1-2.


### `image_sift_copymove`

> Run SIFT-CMFD + RANSAC on every image in the document.


### `image_ssim`

> Per-pair SSIM check on the images in the document.


### `image_statistics`

> Per-image statistics check.


### `imagehash_ahash`

> Average hash. Fastest of the four, robust to scaling, weaker on rotation. Useful as a fast first pass when the document has hundreds of small thumbnail-style images.


### `imagehash_dhash`

> Difference hash. Strong on line drawings, screenshots, and high-contrast figures (the kind of figure most common in CS / statistics papers).


### `imagehash_phash`

> Classic DCT-based perceptual hash. The most common starting point for image duplicate detection. Good for natural photographs.


### `imagehash_whash`

> Wavelet hash. Slowest but most accurate on JPEG photographs that have been re-encoded multiple times. Use when the paper has figures that look like stock photos (the typical case for biomedical papers).


### `metadata`

> Inspect PDF metadata (producer, creator, dates) and flag entries that suggest the document was generated by a non-academic image/print tool or has backdated timestamps.


### `page_raster_dup`

> Detect duplicate figure regions across PDF pages by rendering every page to a bitmap and hashing the figure regions.


### `panel_dup`

> Detect duplicate panels within PDF figures.


### `panel_duplicate`

> For every image in the document, segment panels and compare pairs via SSIM + pHash (contour or grid).


### `paper_mill_authorship`

> Multi-probe paper-mill / peer-review authorship detector.


### `paper_mill_template`

> Scan the document for genuinely tortured / paper-mill section headings.


### `pdf_hidden_prompt_injection`

> Detect stealth PDF text (white-on-white, microscopic font, off-page, invisible 3 Tr) and adversarial AI-reviewer prompt injections.

- **requires**: `source_path`

### `pdf_metadata`

> Run metadata, XMP, structure, and peer-review timeline forensics.


### `pdf_occlusion_and_clipped_images`

> Detect opaque white cover-up rectangles occluding underlying image/text and severely clipped embedded raster XObjects.

- **requires**: `source_path`

### `pdf_vector_curve_duplication`

> Detect duplicated vector polylines and experimental spectra across PDF figures and pages.

- **requires**: `source_path`

### `ref_duplicate`

> Emit findings for duplicate references: - Same DOI / PMID / arXiv ID with conflicting metadata (high/low). - Exact duplicate references (shared ID or normalized title/text) (medium).


### `ref_format_anomaly`

> Check the reference list for mixed styles, malformed DOIs, impossible years/page ranges, and extreme self-citation ratios.


### `source_data_consistency`

> Cross-check PDF table numbers against companion Source Data / SI.


### `stat_clinical_integrity`

> Run Carlisle-Stouffer-Fisher RCT Table 1 balance test, OR/HR/RR 95% CI consistency, k/N percentage arithmetic, and CONSORT participant-flow checks.

- **requires**: `text_blocks`, `tables`

### `stat_corr_psd`

> Flag square/triangular correlation-like tables that are not PSD.


### `stat_grim`

> The GRIM test on every numerical column of every table attached to the document.


### `stat_percent`

> For every column whose header mentions "percent" or "%", check that ``value * n / 100`` is an integer for the reported sample size.


### `stat_pvalue`

> Recompute the p-value for every (r, n) pair reported in the text and compare to the reported p-value.


### `stat_pvalue_pileup`

> Flag over-representation of p in (0.04, 0.05] among exact p=.


### `stat_sprite`

> Summary feasibility for mean±SD (n) on an explicitly declared discrete scale.


### `supplementary`

> Inspect the PDF for embedded attachments and flag executable/script payloads at high severity without false-positiving on external journal SI.


### `table_benford`

> Apply the Benford goodness- of-fit test to every numeric column. A p-value below ``0.01`` triggers a ``medium`` finding; below ``0.001`` triggers ``high``.


### `table_cross_copy`

> Detect identical data rows shared across different tables/sheets.


### `table_duplicate_row`

> Find rows that are byte-identical or numerically identical to another row in the same table. Also scans the PDF text layer for repeated multi-number lines (table-like dups when formal extraction failed).


### `table_file_metadata`

> Inspect companion spreadsheet file metadata, hidden sheets, and hidden rows/cols.


### `table_forensics`

> Agent-only orchestrator for the table-forgery suite.


### `table_highlight_focus`

> Prioritize author-highlighted spreadsheet cells for deep table checks.


### `table_near_duplicate_row`

> Flag rows that differ by only 1–2 cells (copy-paste + tweak).


### `table_outlier`

> Detect "too clean" numeric columns (fabrication / over-smoothing).


### `table_relationships`

> Flag exact arithmetic relationships across manuscript data tables.


### `table_round_bias`

> Last-digit forensic bias (0/5 over-representation).


### `text_patterns`

> Dispatcher that runs every enabled text-pattern check against the document's text blocks.


### `text_tortured_phrases`

> Scan the document text for the curated set of tortured phrases.


### `xlsx_xml_formula_forensics`

> Screen companion Excel workbooks for hardcoded formula overrides, fudge-factor constants, cached-vs-eval mismatches, calcChain.xml disorder, hidden sheets/rows/cols, and raw-vs-PDF Mean±SD discrepancies.

- **requires**: `xlsx_companion`
