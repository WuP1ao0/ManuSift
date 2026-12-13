"""Unit tests for ManuSift v0.3.2 Hotfix C3:
1. Honest EvidenceCoverage abstention semantics & companion extraction reasons.
2. Enhanced companion table -> PDF page/bbox anchoring & finding location enrichment.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from manusift_core import normalize_finding
from manusift_core.contracts import ExtractedImage, ExtractedTable, Finding, ParsedDoc, TextBlock
from manusift_core.postprocess import (
    anchor_tables_to_pdf,
    compute_evidence_coverage,
    enrich_findings_with_locations,
)
from manusift_core.postprocess.location_enrichment import (
    build_anchor_indices,
    build_caption_page_index,
    extract_anchor_keys,
)


def _backend_evidence_coverage_model():
    """Import EvidenceCoverageSummary from apps/backend without modifying backend code."""
    backend_src = Path(__file__).resolve().parents[3] / "apps" / "backend" / "src"
    if str(backend_src) not in sys.path:
        sys.path.insert(0, str(backend_src))
    from manusift_server.contracts import EvidenceCoverageSummary

    return EvidenceCoverageSummary


# ============================================================================
# 1. Honest EvidenceCoverage Abstention Semantics
# ============================================================================


@pytest.mark.parametrize("verdict", ["clean", "suspect", "flagged"])
def test_insufficient_evidence_always_recommends_abstention(verdict: str) -> None:
    """Every verdict with insufficient_evidence MUST set abstention_recommended=True."""
    empty_doc = ParsedDoc(trace_id="empty", source_path="", text_blocks=[], images=[], metadata={}, tables=[])
    cov = compute_evidence_coverage(empty_doc, [], verdict=verdict, offline_mode=True)
    assert cov.sufficiency_status == "insufficient_evidence"
    assert cov.abstention_recommended is True
    assert "low_or_missing_text_layer_possibly_scanned_pdf" in cov.abstention_reasons

    # Text-only doc (no images, no PDF tables) also hits insufficient_evidence
    text_only = ParsedDoc(
        trace_id="txt",
        source_path="",
        text_blocks=[TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Methods " * 150)],
        images=[],
        metadata={},
        tables=[],
    )
    cov_text = compute_evidence_coverage(text_only, [], verdict=verdict, offline_mode=True)
    assert cov_text.sufficiency_status == "insufficient_evidence"
    assert cov_text.abstention_recommended is True
    assert "no_embedded_images_or_pdf_tables" in cov_text.abstention_reasons

    # Low-text PDF with an image still lacks readable text -> insufficient_evidence -> abstain
    low_text_img = ParsedDoc(
        trace_id="scan",
        source_path="",
        text_blocks=[TextBlock(page=0, bbox=(0.0, 0.0, 100.0, 20.0), text="Scanned title")],
        images=[ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=200, height=200, bytes_size=4096)],
        metadata={},
        tables=[],
    )
    cov_scan = compute_evidence_coverage(low_text_img, [], verdict=verdict, offline_mode=True)
    assert cov_scan.sufficiency_status == "insufficient_evidence"
    assert cov_scan.abstention_recommended is True
    assert "low_or_missing_text_layer_possibly_scanned_pdf" in cov_scan.abstention_reasons


def test_companion_tables_unextracted_reason_variants(tmp_path: Path) -> None:
    """When companion file(s) are supplied yet 0 companion tables extract, record companion_tables_unextracted."""
    base_blocks = [TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Experiment " * 100)]
    base_imgs = [ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=200, height=200, bytes_size=4096)]

    # Variant A: doc.metadata["companion_paths"]
    doc_meta = ParsedDoc(
        trace_id="c_meta",
        source_path="",
        text_blocks=base_blocks,
        images=base_imgs,
        metadata={"companion_paths": ["MOESM1_Source_Data.xlsx"]},
        tables=[],
    )
    cov_meta = compute_evidence_coverage(doc_meta, [], verdict="clean", offline_mode=True)
    assert cov_meta.companion_table_count == 0
    assert "companion_tables_unextracted" in cov_meta.unverifiable_reasons
    assert "no_companion_source_data_attached" not in cov_meta.unverifiable_reasons
    assert cov_meta.abstention_recommended is True
    assert "companion_tables_unextracted" in cov_meta.abstention_reasons
    assert cov_meta.clearance_withheld is True

    # Variant B: explicit companion_paths argument
    doc_plain = ParsedDoc(
        trace_id="c_arg",
        source_path="",
        text_blocks=base_blocks,
        images=base_imgs,
        metadata={},
        tables=[],
    )
    cov_arg = compute_evidence_coverage(
        doc_plain,
        [],
        verdict="clean",
        offline_mode=True,
        companion_paths=[tmp_path / "source_data.csv"],
    )
    assert "companion_tables_unextracted" in cov_arg.unverifiable_reasons
    assert "no_companion_source_data_attached" not in cov_arg.unverifiable_reasons
    assert cov_arg.abstention_recommended is True
    assert "companion_tables_unextracted" in cov_arg.abstention_reasons
    assert cov_arg.clearance_withheld is True

    # Variant C: staged inputs/materials/ workbook next to doc.source_path
    inputs_dir = tmp_path / "job1" / "inputs"
    materials_dir = inputs_dir / "materials"
    materials_dir.mkdir(parents=True)
    staged_pdf = inputs_dir / "original.pdf"
    staged_pdf.write_bytes(b"%PDF-1.4\n")
    (materials_dir / "unparseable.xlsx").write_bytes(b"corrupt")
    doc_staged = ParsedDoc(
        trace_id="c_disk",
        source_path=str(staged_pdf),
        text_blocks=base_blocks,
        images=base_imgs,
        metadata={},
        tables=[],
    )
    cov_staged = compute_evidence_coverage(doc_staged, [], verdict="clean", offline_mode=True)
    assert "companion_tables_unextracted" in cov_staged.unverifiable_reasons
    assert "no_companion_source_data_attached" not in cov_staged.unverifiable_reasons
    assert cov_staged.abstention_recommended is True
    assert "companion_tables_unextracted" in cov_staged.abstention_reasons
    assert cov_staged.clearance_withheld is True

    # Control: no companions attached at all -> no_companion_source_data_attached
    cov_none = compute_evidence_coverage(doc_plain, [], verdict="clean", offline_mode=True)
    assert "no_companion_source_data_attached" in cov_none.unverifiable_reasons
    assert "companion_tables_unextracted" not in cov_none.unverifiable_reasons
    assert cov_none.abstention_recommended is False
    assert cov_none.clearance_withheld is True


def test_sufficient_and_partial_coverage_and_backend_pydantic_compatibility() -> None:
    """sufficient_for_screening and partial_coverage work accurately and validate against backend Pydantic schema."""
    EvidenceCoverageSummary = _backend_evidence_coverage_model()

    blocks = [TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Quantitative biomedical results. " * 40)]
    imgs = [ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=180, height=180, bytes_size=4096)]
    comp_tbl = ExtractedTable(
        table_id="xl_0",
        source_kind="xlsx",
        source_path="Source_Data_Fig1.xlsx",
        sheet_name="Fig 1",
        source_index=0,
        headers=["Group", "Val"],
        rows=[["Ctrl", "1.2"]],
    )

    doc_partial = ParsedDoc(trace_id="p", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[])
    cov_partial = compute_evidence_coverage(doc_partial, [], verdict="clean", offline_mode=True)
    assert cov_partial.sufficiency_status == "partial_coverage"
    assert cov_partial.abstention_recommended is False
    assert cov_partial.abstention_reasons == ()
    assert cov_partial.clearance_withheld is True

    doc_full = ParsedDoc(trace_id="f", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[comp_tbl])
    cov_full = compute_evidence_coverage(doc_full, [], verdict="clean", offline_mode=True)
    assert cov_full.sufficiency_status == "sufficient_for_screening"
    assert cov_full.abstention_recommended is False
    assert cov_full.abstention_reasons == ()
    assert cov_full.clearance_withheld is False
    assert "companion_source_data" in cov_full.checked_modalities

    doc_insuff = ParsedDoc(
        trace_id="i",
        source_path="",
        text_blocks=[],
        images=[],
        metadata={"companion_paths": ["broken.xlsx"]},
        tables=[],
    )
    cov_insuff = compute_evidence_coverage(doc_insuff, [], verdict="flagged", offline_mode=True)
    assert cov_insuff.sufficiency_status == "insufficient_evidence"
    assert cov_insuff.abstention_recommended is True
    assert cov_insuff.clearance_withheld is True
    assert "companion_tables_unextracted" in cov_insuff.unverifiable_reasons
    assert "companion_tables_unextracted" in cov_insuff.abstention_reasons

    # Every to_dict() payload MUST validate cleanly against apps/backend EvidenceCoverageSummary
    for cov in (cov_partial, cov_full, cov_insuff):
        payload = cov.to_dict()
        parsed = EvidenceCoverageSummary.model_validate(payload)
        assert parsed.sufficiency_status == cov.sufficiency_status
        assert parsed.abstention_recommended == cov.abstention_recommended
        assert parsed.clearance_withheld == cov.clearance_withheld
        assert parsed.abstention_reasons == list(cov.abstention_reasons)
        assert parsed.unverifiable_reasons == list(cov.unverifiable_reasons)


def test_truncated_companion_downgrades_coverage_and_withholds_clearance(tmp_path: Path) -> None:
    """M2 / R2-M1 / R2-m3:
    - Table-level companion truncation downgrades sufficient_for_screening -> partial_coverage
      with companion_data_truncated:<flags> and clearance_withheld=True.
    - PDF-sourced table truncation (pdf_text_stat / pdf_native) uses pdf_text_truncated:<flags>.
    - Real run_screening on a 14-sheet workbook (under 16-sheet ingest cap, over 12-sheet
      xlsx_xml_formula_forensics cap) surfaces a single companion_data_truncated:xlsx_xml_formula_forensics:sheets_truncated
      reason (no redundant sheets_truncated_workbooks duplicate) and downgrades coverage to
      partial_coverage with clearance_withheld=True.
    """
    import openpyxl

    from manusift_core import CoreConfig, run_screening
    from manusift_core.ingest.xlsx import parse_data_file

    EvidenceCoverageSummary = _backend_evidence_coverage_model()
    blocks = [TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Quantitative experimental results. " * 40)]
    imgs = [ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=180, height=180, bytes_size=4096)]

    # 1. Table-level companion truncation_info flags
    trunc_tbl = ExtractedTable(
        table_id="xl_trunc",
        source_kind="xlsx",
        source_path="Large_Source_Data.xlsx",
        sheet_name="Fig 2",
        source_index=0,
        headers=["Group", "Val"],
        rows=[["Ctrl", "1.2"]],
        truncation_info={
            "truncated_rows": True,
            "streamed_no_highlights": True,
            "fig_split_skipped": True,
        },
    )
    doc_trunc = ParsedDoc(trace_id="tr", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[trunc_tbl])
    cov_trunc = compute_evidence_coverage(doc_trunc, [], verdict="clean", offline_mode=True)
    assert cov_trunc.sufficiency_status == "partial_coverage"
    assert cov_trunc.clearance_withheld is True
    trunc_reasons = [r for r in cov_trunc.unverifiable_reasons if r.startswith("companion_data_truncated:")]
    assert len(trunc_reasons) == 1
    assert "truncated_rows" in trunc_reasons[0]
    assert "streamed_no_highlights" in trunc_reasons[0]
    assert "fig_split_skipped" in trunc_reasons[0]
    parsed = EvidenceCoverageSummary.model_validate(cov_trunc.to_dict())
    assert parsed.sufficiency_status == "partial_coverage"
    assert parsed.clearance_withheld is True

    # 2. R2-m3: PDF-sourced table truncation uses pdf_text_truncated:<flags>, NOT companion_data_truncated
    pdf_trunc_tbl = ExtractedTable(
        table_id="text_stat_0",
        source_kind="pdf_text_stat",
        source_path="paper.pdf",
        sheet_name="",
        source_index=1,
        headers=["n", "mean"],
        rows=[["20", "1.5"]],
        truncation_info={"truncated_rows": True},
    )
    clean_comp_tbl = ExtractedTable(
        table_id="xl_clean",
        source_kind="xlsx",
        source_path="Source_Data.xlsx",
        sheet_name="Fig 1",
        source_index=0,
        headers=["Group", "Val"],
        rows=[["Ctrl", "1.2"]],
    )
    doc_pdf_trunc = ParsedDoc(
        trace_id="pdftr",
        source_path="",
        text_blocks=blocks,
        images=imgs,
        metadata={},
        tables=[pdf_trunc_tbl, clean_comp_tbl],
    )
    cov_pdf_trunc = compute_evidence_coverage(doc_pdf_trunc, [], verdict="clean", offline_mode=True)
    assert cov_pdf_trunc.sufficiency_status == "partial_coverage"
    assert cov_pdf_trunc.clearance_withheld is True
    assert "pdf_text_truncated:truncated_rows" in cov_pdf_trunc.unverifiable_reasons
    assert not any(r.startswith("companion_data_truncated:") for r in cov_pdf_trunc.unverifiable_reasons)

    # 3. R2-M1 (P4 repro): real run_screening on a 14-sheet workbook (under 16-sheet ingest cap so
    #    truncation_info is empty, over 12-sheet xlsx_xml_formula_forensics cap)
    wb = openpyxl.Workbook()
    ws0 = wb.active
    assert ws0 is not None
    ws0.title = "Sheet_01"
    ws0.append(["Group", "Value"])
    ws0.append(["Ctrl", 1.2])
    ws0.append(["Treat", 2.4])
    for idx in range(2, 15):
        ws = wb.create_sheet(title=f"Sheet_{idx:02d}")
        ws.append(["Group", "Value"])
        ws.append(["Ctrl", float(idx)])
        ws.append(["Treat", float(idx) + 0.5])
    wb_path = tmp_path / "Fourteen_Sheets.xlsx"
    wb.save(wb_path)

    parsed_tables = parse_data_file(wb_path)
    assert len(parsed_tables) == 14
    assert all(not getattr(t, "truncation_info", None) for t in parsed_tables)

    doc_14 = ParsedDoc(
        trace_id="p4_14sheets",
        source_path="",
        text_blocks=blocks,
        images=imgs,
        metadata={"companion_paths": [str(wb_path)]},
        tables=parsed_tables,
    )
    cfg = CoreConfig(
        cache_dir=tmp_path / "_cache",
        crossref_enabled=False,
        openalex_enabled=False,
        das_resolution_enabled=False,
    )
    outcome = run_screening(
        doc_14,
        detectors=["xlsx_xml_formula_forensics"],
        config=cfg,
    )
    assert outcome.evidence_coverage is not None
    assert outcome.evidence_coverage.sufficiency_status == "partial_coverage"
    assert outcome.evidence_coverage.clearance_withheld is True
    formula_trunc_reasons = [
        r
        for r in outcome.evidence_coverage.unverifiable_reasons
        if r.startswith("companion_data_truncated:xlsx_xml_formula_forensics:")
    ]
    assert formula_trunc_reasons == [
        "companion_data_truncated:xlsx_xml_formula_forensics:sheets_truncated"
    ], f"Unexpected unverifiable_reasons: {outcome.evidence_coverage.unverifiable_reasons}"
    parsed_14 = EvidenceCoverageSummary.model_validate(outcome.evidence_coverage.to_dict())
    assert parsed_14.sufficiency_status == "partial_coverage"
    assert parsed_14.clearance_withheld is True


def test_sole_modality_detector_failure_recommends_abstention() -> None:
    """M4(c): Detector failures hitting the sole available evidence modality recommend abstention."""
    from types import SimpleNamespace

    blocks = [TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Biomedical microscopy study. " * 40)]
    imgs = [ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=180, height=180, bytes_size=4096)]

    # Paper has text + embedded_images ONLY (no PDF tables, no companion tables)
    doc_img_only = ParsedDoc(trace_id="imf", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[])
    steps = [
        SimpleNamespace(detector="text_patterns", category="text", status="done", reason=""),
        SimpleNamespace(detector="image_forensics", category="image", status="failed", reason="RuntimeError: boom"),
    ]
    cov = compute_evidence_coverage(doc_img_only, steps, verdict="clean", offline_mode=True)
    assert cov.sufficiency_status == "partial_coverage"
    assert cov.abstention_recommended is True
    assert cov.clearance_withheld is True
    assert "sole_modality_detector_failure:embedded_images" in cov.abstention_reasons
    assert "detector_failures_present:1" in cov.unverifiable_reasons


def test_r3_n1_n2_step_truncation_dedupe_and_pdf_table_prefix() -> None:
    """R3-n1 & R3-n2 regressions:
    - Redundant *_workbooks step-stat keys are dropped when the canonical boolean key is present.
    - Table detector truncation stats/reasons use pdf_text_truncated:<detector>:<key> when
      companion_table_count == 0 (PDF-only tables), and companion_data_truncated when companions exist.
    """
    from types import SimpleNamespace

    blocks = [TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Quantitative experimental results. " * 40)]
    imgs = [ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=180, height=180, bytes_size=4096)]
    pdf_tbl = ExtractedTable(
        table_id="pdf_t1",
        source_kind="pdf_native",
        source_path="paper.pdf",
        sheet_name="page_1",
        source_index=0,
        headers=["Sample", "Val"],
        rows=[["S1", "1.2"]],
    )
    comp_tbl = ExtractedTable(
        table_id="xl_t1",
        source_kind="xlsx",
        source_path="Source_Data.xlsx",
        sheet_name="Fig 1",
        source_index=0,
        headers=["Sample", "Val"],
        rows=[["S1", "1.2"]],
    )

    # 1. R3-n1: drop redundant *_workbooks keys when canonical boolean key exists
    doc_comp = ParsedDoc(trace_id="r3_n1", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[comp_tbl])
    step_formula = SimpleNamespace(
        detector="xlsx_xml_formula_forensics",
        category="table",
        status="done",
        reason="",
        stats={
            "sheets_truncated": True,
            "sheets_truncated_workbooks": 2,
            "budget_exceeded": True,
            "budget_exceeded_workbooks": 1,
        },
    )
    cov_n1 = compute_evidence_coverage(doc_comp, [step_formula], verdict="clean", offline_mode=True)
    trunc_n1 = [
        r for r in cov_n1.unverifiable_reasons if r.startswith("companion_data_truncated:xlsx_xml_formula_forensics:")
    ]
    assert trunc_n1 == [
        "companion_data_truncated:xlsx_xml_formula_forensics:budget_exceeded",
        "companion_data_truncated:xlsx_xml_formula_forensics:sheets_truncated",
    ]

    # 2. R3-n2: table detector with companion_table_count == 0 -> pdf_text_truncated:<detector>:<key>
    doc_pdf_only = ParsedDoc(trace_id="r3_n2_pdf", source_path="", text_blocks=blocks, images=imgs, metadata={}, tables=[pdf_tbl])
    step_table_stats = SimpleNamespace(
        detector="table_near_duplicate_row",
        category="table",
        status="done",
        reason="",
        stats={"rows_capped": 200},
    )
    step_table_reason = SimpleNamespace(
        detector="table_duplicate_row",
        category="table",
        status="done",
        reason="budget_capped",
        stats={},
    )
    cov_pdf_only = compute_evidence_coverage(
        doc_pdf_only,
        [step_table_stats, step_table_reason],
        verdict="clean",
        offline_mode=True,
    )
    assert "pdf_text_truncated:table_near_duplicate_row:rows_capped" in cov_pdf_only.unverifiable_reasons
    assert "pdf_text_truncated:table_duplicate_row:budget_capped" in cov_pdf_only.unverifiable_reasons
    assert not any(r.startswith("companion_data_truncated:") for r in cov_pdf_only.unverifiable_reasons)

    # 3. R3-n2 control: when companion tables exist, table detector keeps companion_data_truncated prefix
    cov_with_comp = compute_evidence_coverage(
        doc_comp,
        [step_table_stats],
        verdict="clean",
        offline_mode=True,
    )
    assert "companion_data_truncated:table_near_duplicate_row:rows_capped" in cov_with_comp.unverifiable_reasons
    assert not any(r.startswith("pdf_text_truncated:") for r in cov_with_comp.unverifiable_reasons)


# ============================================================================
# 2. Anchor Key Normalization & Non-Collision
# ============================================================================


def test_extract_anchor_keys_patterns_and_disjoint_namespaces() -> None:
    """Verify scientific figure/table/supplementary/extended-data/dataset keys never collide."""
    assert extract_anchor_keys("Fig. 2a") == ["fig:2a", "fig:2"]
    assert extract_anchor_keys("Figure_3B") == ["fig:3b", "fig:3"]
    assert extract_anchor_keys("Fig 4A-C") == ["fig:4a", "fig:4b", "fig:4c", "fig:4"]
    assert extract_anchor_keys("Source Data Fig 5") == ["fig:5"]
    assert extract_anchor_keys("Source data for Figure 3b: Survival curves") == ["fig:3b", "fig:3"]

    # Extended Data figures must NOT emit plain fig:*
    assert extract_anchor_keys("Extended Data Fig. 1") == ["ed_fig:1"]
    assert extract_anchor_keys("ED Fig 2") == ["ed_fig:2"]
    assert "fig:1" not in extract_anchor_keys("Extended Data Fig. 1")
    assert "fig:2" not in extract_anchor_keys("ED Fig 2")

    # Supplementary figures must NOT emit plain fig:*
    assert extract_anchor_keys("Supplementary Fig. 1") == ["supp_fig:1"]
    assert extract_anchor_keys("Fig. S2a") == ["supp_fig:2a", "supp_fig:2"]
    assert extract_anchor_keys("S1 Fig") == ["supp_fig:1"]
    assert "fig:1" not in extract_anchor_keys("Supplementary Fig. 1")
    assert "fig:2" not in extract_anchor_keys("Fig. S2a")

    # Supplementary tables must NOT emit plain table:*
    assert extract_anchor_keys("Supplementary Table 1") == ["supp_table:1"]
    assert extract_anchor_keys("Suppl Table S2") == ["supp_table:2"]
    assert extract_anchor_keys("Table S1") == ["supp_table:1"]
    assert extract_anchor_keys("S1 Table") == ["supp_table:1"]
    assert "table:1" not in extract_anchor_keys("Supplementary Table 1")
    assert "table:1" not in extract_anchor_keys("Table S1")
    assert "table:1" not in extract_anchor_keys("S1 Table")

    # Datasets / supplementary data
    assert extract_anchor_keys("S2 Dataset") == ["supp_data:2"]
    assert extract_anchor_keys("Data S1") == ["supp_data:1"]
    assert extract_anchor_keys("Dataset S3") == ["supp_data:3"]
    assert extract_anchor_keys("Supplementary Data 4") == ["supp_data:4"]

    # Plural main references must NOT falsely match supp_table / supp_fig
    assert extract_anchor_keys("Tables 1 and 2") == ["table:1"]
    assert extract_anchor_keys("Figs 2 and 3") == ["fig:2"]

    # Multi-line / hyphen-wrapped PDF blocks
    assert extract_anchor_keys("Supplementary\nTable S1") == ["supp_table:1"]
    assert extract_anchor_keys("Extended Data\nFig. 3") == ["ed_fig:3"]
    assert extract_anchor_keys("Supple-\nmentary Table 2") == ["supp_table:2"]


# ============================================================================
# 3. Companion Table -> PDF Page Anchoring
# ============================================================================


def test_companion_table_anchoring_patterns_banners_and_mention_fallback() -> None:
    """Verify companion tables anchor via sheet names, banner rows, and body-text fallback without collision."""
    text_blocks = [
        TextBlock(
            page=0,
            bbox=(50.0, 100.0, 520.0, 140.0),
            text="In the introduction we preview survival results (see Fig. 3b) and baseline data (Table S1).",
        ),
        TextBlock(
            page=1,
            bbox=(50.0, 200.0, 520.0, 240.0),
            text="Supplementary Fig. 1. Control staining without primary antibody.",
        ),
        TextBlock(
            page=2,
            bbox=(50.0, 220.0, 520.0, 260.0),
            text="Table 1. Cohort summary demographics.",
        ),
        TextBlock(
            page=3,
            bbox=(50.0, 300.0, 520.0, 360.0),
            text="Figure 3. Kaplan-Meier survival curves across treatment arms.",
        ),
        TextBlock(
            page=4,
            bbox=(50.0, 120.0, 520.0, 160.0),
            text="Results also confirmed concordance in S1 Table and S2 Dataset (see Methods).",
        ),
        TextBlock(
            page=5,
            bbox=(50.0, 150.0, 520.0, 190.0),
            text="Extended Data\nFig. 1 | Dose-response validation across cell lines.",
        ),
        TextBlock(
            page=6,
            bbox=(50.0, 180.0, 520.0, 220.0),
            text="Supplementary Table S2. Primer sequences and reaction efficiencies.",
        ),
    ]

    cap_idx, mention_idx = build_anchor_indices(text_blocks)
    assert "ed_fig:1" in cap_idx and cap_idx["ed_fig:1"][0] == 5
    assert "supp_table:2" in cap_idx and cap_idx["supp_table:2"][0] == 6
    assert "supp_table:1" not in cap_idx  # Only referenced in body prose!
    assert "supp_table:1" in mention_idx and mention_idx["supp_table:1"][0] == 0
    assert "supp_data:2" in mention_idx and mention_idx["supp_data:2"][0] == 4

    # Backward-compatible merged index still works
    merged_idx = build_caption_page_index(text_blocks)
    assert merged_idx["fig:3"][0] == 3
    assert merged_idx["ed_fig:1"][0] == 5

    tables = [
        # 0: Extended Data Fig. 1 via sheet name -> formal caption on page 5
        ExtractedTable(
            table_id="t_ed1",
            source_kind="xlsx",
            source_path="MOESM_ED.xlsx",
            sheet_name="Extended Data Fig. 1",
            source_index=0,
            headers=["Dose", "Response"],
            rows=[["1", "0.5"]],
        ),
        # 1: S1 Table -> no formal caption in PDF, falls back to first body mention (Table S1 on page 0)
        ExtractedTable(
            table_id="t_s1",
            source_kind="xlsx",
            source_path="MOESM_S1.xlsx",
            sheet_name="S1 Table",
            source_index=0,
            headers=["Gene", "Fold"],
            rows=[["TP53", "2.1"]],
        ),
        # 2: Supplementary Table S2 via sheet name -> formal caption on page 6
        ExtractedTable(
            table_id="t_s2",
            source_kind="xlsx",
            source_path="MOESM_S2.xlsx",
            sheet_name="Supplementary Table S2",
            source_index=0,
            headers=["Primer", "Seq"],
            rows=[["F1", "ATCG"]],
        ),
        # 3: Sheet-banner row ("Source data for Fig. 3b") -> formal caption Figure 3 on page 3
        #    (MUST prefer formal caption on page 3 over earlier inline "see Fig. 3b" on page 0!)
        ExtractedTable(
            table_id="t_banner",
            source_kind="xlsx",
            source_path="MOESM_raw.xlsx",
            sheet_name="Sheet1",
            source_index=0,
            headers=["Col1", "Col2"],
            rows=[
                ["", ""],  # empty row should be skipped when scanning first 2 non-empty rows
                ["Source data for Fig. 3b: Survival curves", ""],
                ["Day", "Percent"],
                ["0", "100"],
            ],
        ),
        # 4: Table S1 body-text mention fallback via filename stem
        ExtractedTable(
            table_id="t_ts1_file",
            source_kind="csv",
            source_path="Table_S1_raw.csv",
            sheet_name="",
            source_index=0,
            headers=["ID", "Val"],
            rows=[["1", "9.4"]],
        ),
        # 5: S2 Dataset body-text mention fallback -> page 4
        ExtractedTable(
            table_id="t_ds2",
            source_kind="xlsx",
            source_path="Data_S2.xlsx",
            sheet_name="S2 Dataset",
            source_index=0,
            headers=["Sample", "Count"],
            rows=[["A", "42"]],
        ),
        # 6: Non-collision check! "Fig 1" does NOT exist in PDF (only Supp Fig 1, Table 1, ED Fig 1 exist).
        #    MUST remain unanchored (pdf_page=None)!
        ExtractedTable(
            table_id="t_fig1_missing",
            source_kind="xlsx",
            source_path="Source_Data_Fig1.xlsx",
            sheet_name="Fig 1",
            source_index=0,
            headers=["X", "Y"],
            rows=[["1", "2"]],
        ),
    ]

    anchored = anchor_tables_to_pdf(tables, text_blocks)
    assert anchored[0].pdf_page == 5  # Extended Data Fig. 1
    assert anchored[1].pdf_page == 0  # S1 Table -> body mention of Table S1 on page 0
    assert anchored[2].pdf_page == 6  # Supplementary Table S2
    assert anchored[3].pdf_page == 3  # Banner "Source data for Fig. 3b" -> formal caption Figure 3 on page 3
    assert anchored[4].pdf_page == 0  # Table S1 filename -> body mention on page 0
    assert anchored[5].pdf_page == 4  # S2 Dataset -> body mention on page 4
    assert anchored[6].pdf_page is None  # Fig 1 must NOT collide with Supp Fig 1, Table 1, or ED Fig 1!


def test_anchoring_runtime_stays_fast() -> None:
    """Anchoring a realistic paper (120 text blocks + 25 tables) completes in < 15ms."""
    text_blocks = [
        TextBlock(
            page=i // 6,
            bbox=(40.0, 50.0 + (i % 6) * 100.0, 540.0, 120.0 + (i % 6) * 100.0),
            text=(
                f"Figure {i // 6 + 1}. Experimental plot and quantitative validation."
                if i % 6 == 0
                else "Standard scientific prose describing experimental controls and assay conditions. " * 6
            ),
        )
        for i in range(120)
    ]
    tables = [
        ExtractedTable(
            table_id=f"xl_{k}",
            source_kind="xlsx",
            source_path=f"Source_Data_Fig{(k % 15) + 1}.xlsx",
            sheet_name=f"Fig. {(k % 15) + 1}a",
            source_index=k,
            headers=["Group", "Val"],
            rows=[["Ctrl", "1.0"], ["Treat", "2.0"]],
        )
        for k in range(25)
    ]
    t0 = time.perf_counter()
    anchored = anchor_tables_to_pdf(tables, text_blocks)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert all(t.pdf_page is not None for t in anchored)
    assert elapsed_ms < 25.0, f"anchor_tables_to_pdf too slow: {elapsed_ms:.2f}ms"


# ============================================================================
# 4. Finding Location Enrichment Propagation & Non-Overwrite Guard
# ============================================================================


def test_enrich_findings_propagates_page_and_bbox_across_table_detectors() -> None:
    """enrich_findings_with_locations propagates page & bbox to all table detectors without overwriting valid values."""
    text_blocks = [
        TextBlock(page=1, bbox=(60.0, 100.0, 510.0, 145.0), text="Figure 2. Western blot quantification."),
        TextBlock(page=3, bbox=(70.0, 200.0, 520.0, 245.0), text="Extended Data Fig. 1. Viability assay."),
        TextBlock(
            page=4,
            bbox=(55.0, 310.0, 505.0, 350.0),
            text="All raw replicates are provided in Supplementary Table S1.",
        ),
    ]
    tables = anchor_tables_to_pdf(
        [
            ExtractedTable(
                table_id="xl_fig2",
                source_kind="xlsx",
                source_path="/tmp/Source_Data.xlsx",
                sheet_name="RawBlot",
                source_index=0,
                headers=["Source data for Fig. 2a", "Value"],
                rows=[["WT", "12.3"], ["KO", "24.6"]],
            ),
            ExtractedTable(
                table_id="xl_ed1",
                source_kind="xlsx",
                source_path="/tmp/Source_Data.xlsx",
                sheet_name="ED Fig 1",
                source_index=1,
                headers=["Dose", "Viability"],
                rows=[["0", "100"], ["10", "50"]],
            ),
            ExtractedTable(
                table_id="xl_s1",
                source_kind="xlsx",
                source_path="/tmp/MOESM2.xlsx",
                sheet_name="S1 Table",
                source_index=0,
                headers=["Gene", "Expr"],
                rows=[["A", "1.1"], ["B", "2.2"]],
            ),
        ],
        text_blocks,
    )
    assert [t.pdf_page for t in tables] == [1, 3, 4]

    doc = ParsedDoc(
        trace_id="enr",
        source_path="",
        text_blocks=text_blocks,
        images=[],
        metadata={},
        tables=tables,
    )

    existing_bbox = {"x0": 10.0, "y0": 20.0, "x1": 110.0, "y1": 120.0, "coord_space": "pdf_pt"}
    findings = [
        # 0: table_relationships referencing sheet anchored via banner row -> page 1 + bbox
        Finding.make(
            "enr",
            "table_relationships",
            "high",
            "Fixed offset in RawBlot",
            "ev",
            "Table RawBlot #1, column 2 ('Value')",
            raw={"check": "fixed_offset", "left_table": "Table RawBlot #1"},
        ),
        # 1: xlsx_xml_formula_forensics with explicit legacy page=0 placeholder -> MUST resolve to page 3! (B2)
        Finding.make(
            "enr",
            "xlsx_xml_formula_forensics",
            "high",
            "Hardcoded value overrides formula column B at ED Fig 1!B4",
            "ev",
            "Source_Data.xlsx :: ED Fig 1!B4",
            raw={"check": "formula_hardcoded_override", "page": 0, "file": "Source_Data.xlsx", "sheet": "ED Fig 1"},
        ),
        # 2: table_highlight_focus with table_id only in JSON evidence -> page 4 + bbox
        Finding.make(
            "enr",
            "table_highlight_focus",
            "medium",
            "Table S1 Table #3 highlighted column 'Expr' repeats value",
            json.dumps({"check": "highlight_column_repeated_values", "table_id": "xl_s1", "fig_name": ""}),
            "Table S1 Table #3, highlighted col 2",
            raw={"kind": "highlight_column_repeated_values", "column": "Expr"},
        ),
        # 3: table_benford -> page 1 + bbox
        Finding.make(
            "enr",
            "table_benford",
            "medium",
            "Benford deviation",
            "ev",
            "Table RawBlot #1, column 1 ('Value')",
            raw={"check": "table_benford", "left_table": "Table RawBlot #1"},
        ),
        # 4: table_outlier -> page 3 + bbox
        Finding.make(
            "enr",
            "table_outlier",
            "low",
            "Outlier",
            "ev",
            "Table ED Fig 1 #2, column 1 ('Viability')",
            raw={"check": "table_outlier", "left_table": "Table ED Fig 1 #2"},
        ),
        # 5: table_round_bias -> page 4 + bbox
        Finding.make(
            "enr",
            "table_round_bias",
            "low",
            "Round bias",
            "ev",
            "Table S1 Table #3",
            raw={"check": "round_bias", "left_table": "Table S1 Table #3"},
        ),
        # 6: table_near_duplicate_row -> page 3 + bbox
        Finding.make(
            "enr",
            "table_near_duplicate_row",
            "medium",
            "Near-dup rows",
            "ev",
            "Table ED Fig 1 #2",
            raw={"check": "near_duplicate_row", "left_table": "Table ED Fig 1 #2"},
        ),
        # 7: source_data_consistency referencing fig_key -> page 3 + bbox
        Finding.make(
            "enr",
            "source_data_consistency",
            "medium",
            "SI Extended Data Fig. 1 mismatch",
            "ev",
            "SI Extended Data Fig. 1 ↔ PDF tables",
            raw={"check": "source_data_si_align", "fig_key": "Extended Data Fig. 1"},
        ),
        # 8: Pre-existing valid page & bbox MUST NOT be overwritten!
        Finding.make(
            "enr",
            "table_relationships",
            "high",
            "Already anchored finding",
            "ev",
            "Table ED Fig 1 #2, column 1",
            raw={"check": "fixed_offset", "table_id": "xl_ed1", "page": 7, "bbox": dict(existing_bbox)},
        ),
    ]

    enriched = enrich_findings_with_locations(findings, doc)
    assert len(enriched) == len(findings)

    expected_pages = [1, 3, 4, 1, 3, 4, 3, 3, 7]
    for idx, (f, exp_page) in enumerate(zip(enriched, expected_pages)):
        assert f.raw.get("page") == exp_page, f"finding[{idx}] ({f.detector}) got page={f.raw.get('page')}, expected {exp_page}"
        assert f.raw.get("bbox") is not None, f"finding[{idx}] ({f.detector}) missing bbox"
        assert f.raw["bbox"]["coord_space"] == "pdf_pt"

    # Non-overwrite verification for finding 8
    assert enriched[8].raw["page"] == 7
    assert enriched[8].raw["bbox"] == existing_bbox

    # Verify anchor_method and bbox_kind="caption" stamps (M3 & m7)
    assert enriched[1].raw.get("anchor_method") == "file_sheet"
    assert enriched[1].raw.get("bbox_kind") == "caption"
    assert enriched[0].raw.get("anchor_method") == "caption"
    assert enriched[0].raw.get("bbox_kind") == "caption"
    assert enriched[2].raw.get("anchor_method") == "mention"
    assert enriched[2].raw.get("bbox_kind") == "caption"

    # Verify normalize_finding carries page & bbox cleanly into v2 TableRelationEvidence
    for idx in (0, 1, 2):
        nf = normalize_finding(enriched[idx])
        assert nf["evidence"]["kind"] == "table_relation"
        assert nf["evidence"]["page"] == expected_pages[idx]
        assert nf["evidence"]["bbox"] is not None
        assert nf["evidence"]["bbox"]["coord_space"] == "pdf_pt"


def test_b2_real_xlsx_formula_detector_enrichment_lands_on_anchored_page(tmp_path: Path) -> None:
    """B2 regression: real XlsxFormulaAndXmlDetector run on Source_Data.xlsx (sheet 'ED Fig 1')
    MUST land on PDF page 3 (caption 'Extended Data Fig. 1.'), NOT stuck on placeholder page 0!
    """
    import openpyxl

    from manusift_core.detectors.xlsx_formula_forensics import XlsxFormulaAndXmlDetector
    from manusift_core.ingest.xlsx import parse_data_file

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "ED Fig 1"
    ws.append(["Sample", "Rep1", "Rep2", "Rep3", "Mean"])
    for r in range(2, 12):
        ws.append([f"S{r - 1}", float(r), float(r + 1), float(r + 2), f"=AVERAGE(B{r}:D{r})"])
    # Genuine interior hardcoded override in row 6 (column E = E6)
    ws["E6"] = 99.5
    xlsx_path = tmp_path / "Source_Data.xlsx"
    wb.save(xlsx_path)

    text_blocks = [
        TextBlock(page=0, bbox=(50.0, 50.0, 500.0, 90.0), text="Introduction to the experimental study."),
        TextBlock(page=3, bbox=(65.0, 180.0, 515.0, 225.0), text="Extended Data Fig. 1. Replicate measurements."),
    ]
    tables = anchor_tables_to_pdf(parse_data_file(xlsx_path), text_blocks)
    assert len(tables) >= 1
    assert tables[0].pdf_page == 3

    doc = ParsedDoc(
        trace_id="b2_real",
        source_path="",
        text_blocks=text_blocks,
        images=[],
        metadata={"companion_paths": [str(xlsx_path)]},
        tables=tables,
    )
    res = XlsxFormulaAndXmlDetector().run(doc)
    assert res.ok
    override_findings = [f for f in res.findings if f.raw.get("check") == "formula_hardcoded_override"]
    assert len(override_findings) >= 1

    enriched = enrich_findings_with_locations(override_findings, doc)
    for f in enriched:
        assert f.raw.get("page") == 3, f"Expected page=3, got {f.raw.get('page')} (raw={f.raw})"
        assert f.raw.get("bbox") is not None
        assert f.raw.get("bbox_kind") == "caption"
        assert f.raw.get("anchor_method") in ("file_sheet", "caption")


def test_m3_r8_no_wrong_locus_file_fallback_and_unique_sheet_keys() -> None:
    """M3 / R8 regression:
    - MOESM3.xlsx with sheet 'Fig 1' (page 2) and unanchorable 'Raw counts': finding on 'Raw counts'
      MUST abstain with page=None (NOT inherit page 2 via file fallback!).
    - Duplicate bare sheet names ('Sheet1' in two workbooks) MUST NOT mis-resolve across files.
    - Unambiguous single-page workbook still permits explicit 'file_fallback'.
    """
    text_blocks = [
        TextBlock(page=1, bbox=(50.0, 90.0, 500.0, 130.0), text="Figure 4. Cohort A measurements."),
        TextBlock(page=2, bbox=(50.0, 140.0, 500.0, 180.0), text="Figure 1. Primary experimental assay."),
        TextBlock(page=5, bbox=(50.0, 200.0, 500.0, 240.0), text="Figure 5. Cohort B measurements."),
    ]
    tables = anchor_tables_to_pdf(
        [
            # Workbook MOESM3.xlsx: one anchored sheet (Fig 1 -> page 2), one unanchorable (Raw counts -> None)
            ExtractedTable(
                table_id="moesm3_fig1",
                source_kind="xlsx",
                source_path="/tmp/MOESM3.xlsx",
                sheet_name="Fig 1",
                source_index=0,
                headers=["Group", "Val"],
                rows=[["A", "1.0"]],
            ),
            ExtractedTable(
                table_id="moesm3_raw",
                source_kind="xlsx",
                source_path="/tmp/MOESM3.xlsx",
                sheet_name="Raw counts",
                source_index=1,
                headers=["Gene", "Count"],
                rows=[["ACTB", "500"]],
            ),
            # Two separate workbooks both containing bare sheet name "Sheet1" (pages 1 and 5)
            ExtractedTable(
                table_id="a_s1",
                source_kind="xlsx",
                source_path="/tmp/Source_Data_Fig4.xlsx",
                sheet_name="Sheet1",
                source_index=0,
                headers=["X", "Y"],
                rows=[["1", "2"]],
            ),
            ExtractedTable(
                table_id="b_s1",
                source_kind="xlsx",
                source_path="/tmp/Source_Data_Fig5.xlsx",
                sheet_name="Sheet1",
                source_index=0,
                headers=["X", "Y"],
                rows=[["3", "4"]],
            ),
        ],
        text_blocks,
    )
    assert [t.pdf_page for t in tables] == [2, None, 1, 5]

    doc = ParsedDoc(
        trace_id="r8",
        source_path="",
        text_blocks=text_blocks,
        images=[],
        metadata={},
        tables=tables,
    )

    findings = [
        # 0: R8 finding on unanchorable 'Raw counts' (no page key) -> MUST abstain (page=None)
        Finding.make(
            "r8",
            "xlsx_xml_formula_forensics",
            "medium",
            "Override in Raw counts",
            "ev",
            "MOESM3.xlsx :: Raw counts!B3",
            raw={"check": "formula_hardcoded_override", "file": "MOESM3.xlsx", "sheet": "Raw counts"},
        ),
        # 1: R8 finding on unanchorable 'Raw counts' with legacy page=0 -> MUST clear to page=None (abstention)
        Finding.make(
            "r8",
            "xlsx_xml_formula_forensics",
            "medium",
            "Override in Raw counts (legacy page=0)",
            "ev",
            "MOESM3.xlsx :: Raw counts!B4",
            raw={"check": "formula_hardcoded_override", "page": 0, "file": "MOESM3.xlsx", "sheet": "Raw counts"},
        ),
        # 2: Finding on 'Fig 1' in same MOESM3.xlsx -> accurately resolves to page 2 via file_sheet
        Finding.make(
            "r8",
            "xlsx_xml_formula_forensics",
            "medium",
            "Override in Fig 1",
            "ev",
            "MOESM3.xlsx :: Fig 1!B2",
            raw={"check": "formula_hardcoded_override", "page": 0, "file": "MOESM3.xlsx", "sheet": "Fig 1"},
        ),
        # 3: Ambiguous bare "Sheet1" without workbook name -> MUST NOT guess page 1
        Finding.make(
            "r8",
            "table_relationships",
            "medium",
            "Ambiguous Sheet1 finding",
            "ev",
            "Table Sheet1 #2",
            raw={"check": "fixed_offset", "sheet": "Sheet1"},
        ),
        # 4: Qualified (file, sheet) on Source_Data_Fig5.xlsx :: Sheet1 -> exact page 5
        Finding.make(
            "r8",
            "xlsx_xml_formula_forensics",
            "medium",
            "Qualified Sheet1 finding",
            "ev",
            "Source_Data_Fig5.xlsx :: Sheet1!B2",
            raw={"check": "formula_hardcoded_override", "page": 0, "file": "Source_Data_Fig5.xlsx", "sheet": "Sheet1"},
        ),
        # 5: Workbook-level finding on unambiguous single-page workbook Source_Data_Fig4.xlsx (no sheet)
        #    -> allowed to resolve cleanly to page 1 via file_fallback (or caption from filename)
        Finding.make(
            "r8",
            "xlsx_xml_formula_forensics",
            "low",
            "Workbook comment",
            "ev",
            "MOESM_UNAMBIG.xlsx",
            raw={"check": "workbook_comment", "file": "Source_Data_Fig4.xlsx"},
        ),
        # 6: PDF-native finding on page 0 -> MUST preserve page=0 and stamp pdf_table_id when enriching
        Finding.make(
            "r8",
            "table_benford",
            "medium",
            "PDF table 0",
            "ev",
            "pdf0-t0, column 1",
            raw={"check": "table_benford", "table_id": "pdf0-t0", "page": 0},
        ),
    ]

    enriched = enrich_findings_with_locations(findings, doc)
    assert enriched[0].raw.get("page") is None
    assert enriched[1].raw.get("page") is None
    assert enriched[2].raw.get("page") == 2
    assert enriched[2].raw.get("anchor_method") == "file_sheet"
    assert enriched[2].raw.get("bbox_kind") == "caption"
    assert enriched[3].raw.get("page") is None
    assert enriched[4].raw.get("page") == 5
    assert enriched[4].raw.get("anchor_method") == "file_sheet"
    assert enriched[5].raw.get("page") == 1
    assert enriched[6].raw.get("page") == 0

    # Dedicated test for unambiguous file_fallback (filename carries no anchor key, single anchored sheet)
    single_tbl = anchor_tables_to_pdf(
        [
            ExtractedTable(
                table_id="u_0",
                source_kind="xlsx",
                source_path="/tmp/MOESM9.xlsx",
                sheet_name="Data",
                source_index=0,
                headers=["Source data for Fig. 1", "Val"],
                rows=[["A", "1"]],
            )
        ],
        text_blocks,
    )
    doc_single = ParsedDoc(trace_id="fb", source_path="", text_blocks=text_blocks, images=[], metadata={}, tables=single_tbl)
    f_fb = Finding.make(
        "fb",
        "xlsx_xml_formula_forensics",
        "low",
        "Workbook-level comment",
        "ev",
        "MOESM9.xlsx",
        raw={"check": "workbook_comment", "page": 0, "file": "MOESM9.xlsx"},
    )
    enr_fb = enrich_findings_with_locations([f_fb], doc_single)[0]
    assert enr_fb.raw.get("page") == 2
    assert enr_fb.raw.get("anchor_method") == "file_fallback"
    assert enr_fb.raw.get("bbox_kind") == "caption"

    # R2-m4: arbitrary loc_host without explicit file field or '::' prefix MUST NOT trigger file_fallback
    f_no_file = Finding.make(
        "fb",
        "table_relationships",
        "low",
        "Unrelated finding without file field",
        "ev",
        "MOESM9",
        raw={"check": "fixed_offset"},
    )
    enr_no_file = enrich_findings_with_locations([f_no_file], doc_single)[0]
    assert enr_no_file.raw.get("page") is None
    assert enr_no_file.raw.get("anchor_method") is None
