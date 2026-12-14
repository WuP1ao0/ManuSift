"""Unit and mathematical round-trip ground-truth tests for table/stat/text normalization."""
from __future__ import annotations

import copy
import dataclasses
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pymupdf

from manusift_core import CoreConfig, ingest_document, normalize_finding, run_screening
from manusift_core.contracts import Finding
from manusift_core.detectors.table_relationships import TableRelationshipDetector
from manusift_core.postprocess import (
    aggregate_findings,
    calibrate_findings,
    compute_calibrated_verdict,
)
from manusift_core.postprocess.location_enrichment import enrich_findings_with_locations
from manusift_core.table_coords import (
    MAX_ALIGNED_PAIRS,
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    cell_a1_ref,
)

_VALID_ROLES = {"left", "right", "third", "anomaly", "diff", "formula", "highlight"}


def _make_minimal_pdf(pdf_path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (50, 72),
        "Synthetic Manuscript for Table Annotation Ground-Truth Round-Trip\n"
        "Source data are provided in Fig1a workbooks.\n",
        fontsize=11,
    )
    doc.save(pdf_path)
    doc.close()
    return pdf_path


# ---------------------------------------------------------------------------
# 1. Unit tests for normalize_finding (table_relation, stat_check, text_span)
# ---------------------------------------------------------------------------


def test_normalize_table_relation_caps_sanitization_and_derivations() -> None:
    # Oversized + dirty payloads with duplicates, negatives, booleans, bad roles, long strings
    raw_rows: list[Any] = [-3, True, "bad", 1.5, 4, 4, 2] + list(range(10, 95))
    raw_right_rows: list[Any] = [None, -1, 7, 7] + list(range(20, 100))

    raw_highlights: list[Any] = [
        "not-a-dict",
        {"row_idx": -1, "col_idx": 0, "role": "left"},
        {"row_idx": 0, "col_idx": -2, "role": "right"},
        {"row_idx": True, "col_idx": 1, "role": "left"},
        {"row_idx": 1.25, "col_idx": 1, "role": "left"},
        {
            "table_id": "tbl_1",
            "row_idx": 5,
            "col_idx": 2,
            "excel_row": 9,
            "cell_ref": "C9",
            "role": "invalid_role_xyz",
            "value": "V" * 160,
            "note": "N" * 260,
        },
    ] + [
        {
            "table_id": "tbl_1",
            "row_idx": i,
            "col_idx": 1,
            "excel_row": i + 4,
            "cell_ref": f"B{i + 4}",
            "role": "left",
            "value": str(i),
            "note": "ok",
        }
        for i in range(80)
    ]

    raw_pairs: list[Any] = [
        "bad-entry",
        {"left_row_idx": -5},
        {"left_row_idx": False},
        {"left_row_idx": 2.7},
        {
            "left_row_idx": 5,
            "left_col_idx": 1,
            "left_excel_row": 9,
            "left_cell_ref": "B9",
            "left_value": "L" * 150,
            "right_row_idx": 5,
            "right_col_idx": 3,
            "right_excel_row": 9,
            "right_cell_ref": "D9",
            "right_value": "R" * 150,
            "third_row_idx": 5,
            "third_col_idx": 4,
            "third_excel_row": 9,
            "third_cell_ref": "E9",
            "third_value": "T" * 150,
            "relation_note": "X" * 250,
        },
    ] + [
        {
            "left_row_idx": i,
            "left_col_idx": 1,
            "right_row_idx": i,
            "right_col_idx": 3,
        }
        for i in range(70)
    ]

    finding = Finding(
        trace_id="test_caps",
        finding_id="f_tbl_caps",
        detector="table_relationships",
        severity="high",
        title="Test caps",
        evidence="offset test",
        location="Sheet1",
        raw={
            "check": "three_column_additive_relationship",
            "table_id": "tbl_fallback_id",
            "right_table_id": "tbl_right_id",
            "left_column": "A",
            "right_column": "B",
            "result_column": "C_sum",
            "left_col_idx": 1,
            "right_col_idx": 3,
            "third_col_idx": 4,
            "formula": "C_sum = A + B",
            "row_indices": raw_rows,
            "right_row_indices": raw_right_rows,
            "cell_highlights": raw_highlights,
            "aligned_pairs": raw_pairs,
        },
    )

    norm = normalize_finding(finding)
    ev = norm["evidence"]
    assert ev["kind"] == "table_relation"
    assert ev["left_table_id"] == "tbl_fallback_id"
    assert ev["right_table_id"] == "tbl_right_id"
    assert ev["left_col_idx"] == 1
    assert ev["right_col_idx"] == 3
    assert ev["third_col_idx"] == 4
    assert ev["third_column"] == "C_sum"
    assert ev["formula_detail"] == "C_sum = A + B"

    # Caps + deduplication + order preservation
    assert len(ev["row_indices"]) == MAX_ANNOTATED_ROWS
    assert ev["row_indices"][:4] == [4, 2, 10, 11]
    assert len(ev["right_row_indices"]) == MAX_ANNOTATED_ROWS
    assert ev["right_row_indices"][:3] == [7, 20, 21]
    assert ev["first_row_idx"] == 4
    # 2 unique valid before range(10, 95) (4 and 2) + 85 = 87
    assert ev["total_matched_rows"] == 87

    assert len(ev["cell_highlights"]) == MAX_CELL_HIGHLIGHTS
    hl0 = ev["cell_highlights"][0]
    assert hl0["row_idx"] == 5 and hl0["col_idx"] == 2
    assert hl0["role"] == "anomaly"  # invalid role coerced
    assert len(hl0["value"]) == 120
    assert len(hl0["note"]) == 200

    assert len(ev["aligned_pairs"]) == MAX_ALIGNED_PAIRS
    p0 = ev["aligned_pairs"][0]
    assert p0["left_row_idx"] == 5
    assert p0["third_col_idx"] == 4
    assert len(p0["left_value"]) == 120
    assert len(p0["right_value"]) == 120
    assert len(p0["third_value"]) == 120
    assert len(p0["relation_note"]) == 200


def test_normalize_first_row_idx_fallback_chain_and_xlsx_formula_compat() -> None:
    # Fallback to aligned_pairs[0].left_row_idx when row_indices is absent
    f_pairs = Finding(
        trace_id="test_pairs",
        finding_id="f_pairs",
        detector="table_relationships",
        severity="medium",
        title="Pair fallback",
        evidence="",
        location="Sheet1",
        raw={
            "check": "fixed_offset",
            "aligned_pairs": [{"left_row_idx": 42, "left_col_idx": 1}],
        },
    )
    assert normalize_finding(f_pairs)["evidence"]["first_row_idx"] == 42

    # Fallback to cell_highlights[0].row_idx when both row_indices and aligned_pairs absent
    f_hl = Finding(
        trace_id="test_hl",
        finding_id="f_hl",
        detector="table_relationships",
        severity="medium",
        title="Highlight fallback",
        evidence="",
        location="Sheet1",
        raw={
            "check": "ones_decimal_mirror",
            "cell_highlights": [{"row_idx": 19, "col_idx": 3, "role": "highlight"}],
        },
    )
    assert normalize_finding(f_hl)["evidence"]["first_row_idx"] == 19

    # xlsx_xml_formula_forensics: legacy fallback (cell="C14", no left_column header)
    f_xlsx_legacy = Finding(
        trace_id="test_xlsx_1",
        finding_id="f_xlsx_1",
        detector="xlsx_xml_formula_forensics",
        severity="high",
        title="Formula fudge",
        evidence="",
        location="Sheet1!C14",
        raw={
            "check": "formula_fudge_factor",
            "sheet": "Sheet1",
            "cell": "C14",
            "formula": "=B14+1.5",
        },
    )
    ev_legacy = normalize_finding(f_xlsx_legacy)["evidence"]
    assert ev_legacy["left_column"] == "C14"
    assert ev_legacy["formula_detail"] == "C14: =B14+1.5"

    # xlsx_xml_formula_forensics: enriched with real header + cell highlight
    f_xlsx_rich = Finding(
        trace_id="test_xlsx_2",
        finding_id="f_xlsx_2",
        detector="xlsx_xml_formula_forensics",
        severity="high",
        title="Hardcoded override",
        evidence="",
        location="Sheet1!C14",
        raw={
            "check": "formula_hardcoded_override",
            "sheet": "Sheet1",
            "left_column": "Treated",
            "left_col_idx": 2,
            "cell": "C14",
            "literal_value": 12.5,
            "cell_highlights": [
                {"table_id": "t1", "row_idx": 10, "col_idx": 2, "role": "formula"}
            ],
        },
    )
    ev_rich = normalize_finding(f_xlsx_rich)["evidence"]
    assert ev_rich["left_column"] == "Treated"
    assert ev_rich["left_col_idx"] == 2
    assert "C14" in (ev_rich["formula_detail"] or "")
    assert ev_rich["cell_highlights"][0]["cell_ref"] == "C14"
    assert ev_rich["cell_highlights"][0]["role"] == "formula"


def test_normalize_legacy_empty_raw_and_stat_text_passthrough() -> None:
    # Legacy empty raw={} for table, stat, and text detectors
    f_tbl_empty = Finding(
        trace_id="test_legacy_tbl",
        finding_id="f_legacy_tbl",
        detector="table_relationships",
        severity="low",
        title="Legacy table",
        evidence="some summary",
        location="Page 2",
        raw={},
    )
    ev_tbl = normalize_finding(f_tbl_empty)["evidence"]
    assert ev_tbl["kind"] == "table_relation"
    assert ev_tbl["row_indices"] == []
    assert ev_tbl["right_row_indices"] == []
    assert ev_tbl["cell_highlights"] == []
    assert ev_tbl["aligned_pairs"] == []
    assert ev_tbl["first_row_idx"] is None
    assert ev_tbl["total_matched_rows"] is None
    assert ev_tbl["left_table_id"] is None
    assert ev_tbl["formula_detail"] is None

    # Stat check passthrough (explicit + formatted fallbacks)
    f_stat_1 = Finding(
        trace_id="test_stat_1",
        finding_id="f_stat_1",
        detector="stat_pvalue",
        severity="high",
        title="P-value mismatch",
        evidence="F(2, 45) = 4.12, p = 0.001 (recomputed p = 0.023)",
        location="Page 3",
        raw={
            "stat_type": "F",
            "stat_value": 4.12,
            "df1": 2,
            "df2": 45,
            "decision_error_at_0_05": True,
            "text": "ANOVA yielded F(2, 45) = 4.12, p = 0.001.",
            "bbox": [10.0, 20.0, 200.0, 40.0],
        },
    )
    ev_s1 = normalize_finding(f_stat_1)["evidence"]
    assert ev_s1["kind"] == "stat_check"
    assert ev_s1["test_statistic"] == "F = 4.12"
    assert ev_s1["df"] == "2, 45"
    assert ev_s1["decision_error"] is True
    assert ev_s1["context_snippet"] == "ANOVA yielded F(2, 45) = 4.12, p = 0.001."
    assert ev_s1["bbox"] == {
        "x0": 10.0,
        "y0": 20.0,
        "x1": 200.0,
        "y1": 40.0,
        "coord_space": "pdf_pt",
    }

    # Stat check legacy empty raw={}
    f_stat_empty = Finding(
        trace_id="test_stat_empty",
        finding_id="f_stat_empty",
        detector="stat_grim",
        severity="medium",
        title="GRIM fail",
        evidence="reported mean = 4.13 with n = 10",
        location="Page 4",
        raw={},
    )
    ev_s2 = normalize_finding(f_stat_empty)["evidence"]
    assert ev_s2["kind"] == "stat_check"
    assert ev_s2["test_statistic"] is None
    assert ev_s2["df"] is None
    assert ev_s2["decision_error"] is None
    assert ev_s2["context_snippet"] == "reported mean = 4.13 with n = 10"
    assert ev_s2["bbox"] is None

    # Text span passthrough: capping matched_items <= 20 and each item <= 200 chars
    f_txt_cap = Finding(
        trace_id="test_txt_cap",
        finding_id="f_txt_cap",
        detector="text_tortured_phrases",
        severity="medium",
        title="Tortured phrases",
        evidence="fallback snippet",
        location="Page 2",
        raw={
            "context_snippet": "Context around tortured phrase",
            "matched_items": [f"item_{i}_" + ("Z" * 250) for i in range(30)],
        },
    )
    ev_t1 = normalize_finding(f_txt_cap)["evidence"]
    assert ev_t1["kind"] == "text_span"
    assert ev_t1["context_snippet"] == "Context around tortured phrase"
    assert len(ev_t1["matched_items"]) == 20
    assert all(len(x) <= 200 for x in ev_t1["matched_items"])

    # Text span fallbacks: emails_found (list vs int 0), [ref_a, ref_b], span_tokens, cell_line, phrase
    f_emails_int = Finding(
        trace_id="test_em0",
        finding_id="f_em0",
        detector="author_emails",
        severity="low",
        title="No emails",
        evidence='{"emails_found": 0}',
        location="Page 1",
        raw={},
    )
    ev_em0 = normalize_finding(f_emails_int)["evidence"]
    assert ev_em0["matched_items"] == []
    # m4: JSON-encoded evidence must NEVER leak raw JSON into context_snippet
    assert ev_em0["context_snippet"] is None

    f_stat_json = Finding(
        trace_id="test_stat_json",
        finding_id="f_stat_json",
        detector="stat_pvalue",
        severity="medium",
        title="JSON stat evidence",
        evidence='  {"reported_p": 0.01, "computed_p": 0.09}',
        location="Page 2",
        raw={},
    )
    ev_sj = normalize_finding(f_stat_json)["evidence"]
    assert ev_sj["context_snippet"] is None

    # B1: annotation_left_table / annotation_right_table populate UI labels without raw left_table/right_table
    f_b1 = Finding(
        trace_id="test_b1",
        finding_id="f_b1",
        detector="table_relationships",
        severity="high",
        title="Within-table offset",
        evidence='{"check": "fixed_offset", "offset": 2.5}',
        location="Source_Data_Fig1.xlsx::Fig1a",
        raw={
            "check": "fixed_offset",
            "left_table_id": "tbl_fig1a",
            "right_table_id": "tbl_fig1a",
            "annotation_left_table": "Source_Data_Fig1.xlsx::Fig1a",
            "annotation_right_table": "Source_Data_Fig1.xlsx::Fig1a",
            "left_col_idx": 1,
            "right_col_idx": 3,
        },
    )
    ev_b1 = normalize_finding(f_b1)["evidence"]
    assert ev_b1["left_table"] == "Source_Data_Fig1.xlsx::Fig1a"
    assert ev_b1["right_table"] == "Source_Data_Fig1.xlsx::Fig1a"
    assert ev_b1["left_table_id"] == "tbl_fig1a"

    f_emails_list = Finding(
        trace_id="test_em1",
        finding_id="f_em1",
        detector="author_emails",
        severity="low",
        title="Suspicious emails",
        evidence="found emails",
        location="Page 1",
        raw={"emails_found": ["a@example.com", "b@example.com"]},
    )
    assert normalize_finding(f_emails_list)["evidence"]["matched_items"] == [
        "a@example.com",
        "b@example.com",
    ]

    f_refs = Finding(
        trace_id="test_ref",
        finding_id="f_ref",
        detector="ref_duplicate",
        severity="medium",
        title="Duplicate ref",
        evidence="refs match",
        location="Page 8",
        raw={"ref_a": "Smith 2021", "ref_b": "Smith 2021b"},
    )
    assert normalize_finding(f_refs)["evidence"]["matched_items"] == [
        "Smith 2021",
        "Smith 2021b",
    ]

    f_cell = Finding(
        trace_id="test_cell",
        finding_id="f_cell",
        detector="bio_misidentified_cell_lines",
        severity="high",
        title="Cell line",
        evidence="HEp-2 mentioned",
        location="Page 5",
        raw={"cell_line": "HEp-2"},
    )
    assert normalize_finding(f_cell)["evidence"]["matched_items"] == ["HEp-2"]

    f_span = Finding(
        trace_id="test_span",
        finding_id="f_span",
        detector="text_patterns",
        severity="medium",
        title="Repeated span",
        evidence="duplicate tokens",
        location="Page 2",
        raw={"span_tokens": ["alpha", "beta", "gamma"]},
    )
    assert normalize_finding(f_span)["evidence"]["matched_items"] == [
        "alpha",
        "beta",
        "gamma",
    ]

    f_phrase = Finding(
        trace_id="test_phrase",
        finding_id="f_phrase",
        detector="text_tortured_phrases",
        severity="low",
        title="Tortured phrase",
        evidence="fallback phrase",
        location="Page 1",
        raw={"phrase": "bosom peril"},
    )
    assert normalize_finding(f_phrase)["evidence"]["matched_items"] == ["bosom peril"]


# ---------------------------------------------------------------------------
# 2. Round-Trip Coordinate Ground-Truth Invariant Test
# ---------------------------------------------------------------------------


def test_roundtrip_coordinate_ground_truth_invariants(tmp_path: Path) -> None:
    pdf_path = _make_minimal_pdf(tmp_path / "manuscript.pdf")

    # Workbook 1: Sheet "Fig1a" with banner + 2 blank rows + 4 duplicate "Control" headers
    # + col 1 & col 3 exact fixed offset +2.5 from data row 0
    # + LateBase & LateRatio exact fixed ratio x2.5 starting at data row 120
    # + MetricA + MetricB = MetricC 3-column additive triple
    wb1_path = tmp_path / "Source_Data_WB1.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    assert ws1 is not None
    ws1.title = "Fig1a"

    # Row 1: Banner row; Rows 2-3: 2 blank rows; Row 4: Header row
    ws1.cell(1, 1, "Source Data Fig. 1a")
    headers1 = [
        "Sample",
        "Control",      # col 1: base for +2.5 fixed_offset & cross-table match
        "Control",      # col 2: independent decoy (must NOT be highlighted in col1-col3 finding)
        "Control",      # col 3: col 1 + 2.5 exact fixed offset from data row 0
        "Control",      # col 4: independent decoy (must NOT be highlighted in col1-col3 finding)
        "LateBase",     # col 5: numeric only from data row 120..131
        "LateRatio",    # col 6: LateBase * 2.5 from data row 120..131
        "LatePartOff",  # col 7: LateBase + 4.0 on 11/12 rows from data row 120..131
        "MetricA",      # col 8: A
        "MetricB",      # col 9: B
        "MetricC",      # col 10: A + B
    ]
    for c_idx, h in enumerate(headers1, start=1):
        ws1.cell(4, c_idx, h)

    # First 12 rows (data row_idx 0..11 -> Excel rows 5..16)
    ctrl_base = [
        Decimal("10.17"), Decimal("14.83"), Decimal("11.42"), Decimal("19.65"),
        Decimal("13.29"), Decimal("16.54"), Decimal("12.91"), Decimal("18.08"),
        Decimal("15.36"), Decimal("21.74"), Decimal("17.12"), Decimal("20.49"),
    ]
    decoy_a = [
        Decimal("41.03"), Decimal("28.76"), Decimal("63.41"), Decimal("17.88"),
        Decimal("52.19"), Decimal("34.62"), Decimal("79.05"), Decimal("23.47"),
        Decimal("68.92"), Decimal("45.14"), Decimal("31.83"), Decimal("57.26"),
    ]
    decoy_b = [
        Decimal("88.51"), Decimal("12.09"), Decimal("49.73"), Decimal("94.28"),
        Decimal("36.64"), Decimal("71.15"), Decimal("15.82"), Decimal("83.39"),
        Decimal("27.46"), Decimal("62.91"), Decimal("44.07"), Decimal("90.58"),
    ]
    trip_a = [
        Decimal("3.14"), Decimal("7.28"), Decimal("4.51"), Decimal("9.06"),
        Decimal("6.33"), Decimal("2.87"), Decimal("8.19"), Decimal("5.42"),
        Decimal("1.95"), Decimal("10.64"), Decimal("4.78"), Decimal("7.11"),
    ]
    trip_b = [
        Decimal("11.23"), Decimal("5.61"), Decimal("14.08"), Decimal("8.37"),
        Decimal("12.94"), Decimal("9.52"), Decimal("6.15"), Decimal("15.29"),
        Decimal("13.41"), Decimal("7.86"), Decimal("10.33"), Decimal("6.49"),
    ]

    for r_i in range(120):
        excel_r = 5 + r_i
        ws1.cell(excel_r, 1, f"S{r_i + 1}")
        if r_i < 12:
            ws1.cell(excel_r, 2, float(ctrl_base[r_i]))
            ws1.cell(excel_r, 3, float(decoy_a[r_i]))
            ws1.cell(excel_r, 4, float(ctrl_base[r_i] + Decimal("2.5")))
            ws1.cell(excel_r, 5, float(decoy_b[r_i]))
            ws1.cell(excel_r, 9, float(trip_a[r_i]))
            ws1.cell(excel_r, 10, float(trip_b[r_i]))
            ws1.cell(excel_r, 11, float(trip_a[r_i] + trip_b[r_i]))
        else:
            for c_idx in (2, 3, 4, 5, 9, 10, 11):
                ws1.cell(excel_r, c_idx, "n.d.")
        # Late columns are non-numeric until data row_idx = 120
        for c_idx in (6, 7, 8):
            ws1.cell(excel_r, c_idx, "n.d.")

    # Extra blank Excel row at row 125 so Excel row numbers jump cleanly!
    late_vals = [
        Decimal("12.40"), Decimal("18.60"), Decimal("15.20"), Decimal("22.80"),
        Decimal("14.00"), Decimal("26.40"), Decimal("19.80"), Decimal("11.60"),
        Decimal("24.20"), Decimal("16.80"), Decimal("20.40"), Decimal("28.00"),
    ]
    for k, lv in enumerate(late_vals):
        excel_r = 126 + k  # data row_idx = 120 + k
        ws1.cell(excel_r, 1, f"Late_{k + 1}")
        for c_idx in (2, 3, 4, 5, 9, 10, 11):
            ws1.cell(excel_r, c_idx, "n.d.")
        ws1.cell(excel_r, 6, float(lv))
        ws1.cell(excel_r, 7, float(lv * Decimal("2.5")))
        # Partial fixed offset (+4.0 on 11/12 rows, outlier on last row)
        part_val = (lv + Decimal("4.0")) if k < 11 else (lv + Decimal("19.73"))
        ws1.cell(excel_r, 8, float(part_val))

    wb1.save(wb1_path)
    wb1.close()

    # Workbook 2: Sheet "Fig1a" with cross-table fixed offset (+10.0) matching WB1 col 1 ("Control")
    wb2_path = tmp_path / "Source_Data_WB2.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    assert ws2 is not None
    ws2.title = "Fig1a"
    ws2.cell(1, 1, "Source Data Fig. 1a Repeat")
    # Row 2 blank
    ws2.cell(3, 1, "Sample")
    ws2.cell(3, 2, "CrossShifted")
    for k, cv in enumerate(ctrl_base):
        ws2.cell(4 + k, 1, f"R{k + 1}")
        ws2.cell(4 + k, 2, float(cv + Decimal("10.0")))
    wb2.save(wb2_path)
    wb2.close()

    cfg = CoreConfig(cache_dir=tmp_path / "_cache", fingerprint_index_path=None)
    doc = ingest_document(
        pdf_path,
        trace_id="roundtrip-ground-truth",
        work_dir=tmp_path / "work",
        companion_paths=[wb1_path, wb2_path],
        config=cfg,
    )
    tables_by_id = {t.table_id: t for t in doc.tables}
    assert len(tables_by_id) == 2

    det_res = TableRelationshipDetector().run(doc)
    assert det_res.ok
    assert det_res.findings

    normalized = [normalize_finding(f) for f in det_res.findings]

    # Universal structural + coordinate + value ground-truth invariants across EVERY finding
    expected_top_keys = {
        "finding_id",
        "detector",
        "severity",
        "original_severity",
        "title",
        "evidence_summary",
        "location",
        "evidence",
    }
    expected_ev_keys = {
        "kind",
        "check",
        "page",
        "bbox",
        "left_table",
        "left_column",
        "right_table",
        "right_column",
        "sample_size",
        "match_fraction",
        "offset",
        "ratio",
        "p_value",
        "q_bh",
        "pubpeer_pattern",
        "left_table_id",
        "right_table_id",
        "left_col_idx",
        "right_col_idx",
        "third_col_idx",
        "third_column",
        "row_indices",
        "right_row_indices",
        "first_row_idx",
        "total_matched_rows",
        "cell_highlights",
        "aligned_pairs",
        "formula_detail",
    }
    for nf in normalized:
        assert set(nf.keys()) == expected_top_keys
        ev = nf["evidence"]
        assert set(ev.keys()) == expected_ev_keys
        assert ev["kind"] == "table_relation"
        assert len(ev["row_indices"]) <= MAX_ANNOTATED_ROWS
        assert len(ev["right_row_indices"]) <= MAX_ANNOTATED_ROWS
        assert len(ev["aligned_pairs"]) <= MAX_ALIGNED_PAIRS
        assert len(ev["cell_highlights"]) <= MAX_CELL_HIGHLIGHTS

        left_tid = ev["left_table_id"]
        right_tid = ev["right_table_id"] or left_tid
        check = ev["check"]

        # Verify EVERY cell_highlight maps to an exact in-bounds cell with matching text & A1 ref
        for hl in ev["cell_highlights"]:
            assert hl["role"] in _VALID_ROLES
            tid = hl["table_id"] or left_tid
            assert tid in tables_by_id
            tbl = tables_by_id[tid]
            r_idx = hl["row_idx"]
            c_idx = hl["col_idx"]
            assert 0 <= r_idx < len(tbl.rows)
            assert 0 <= c_idx < len(tbl.rows[r_idx])
            assert tbl.rows[r_idx][c_idx] == hl["value"]
            assert hl["excel_row"] == tbl.row_source_numbers[r_idx]
            assert hl["cell_ref"] == cell_a1_ref(tbl, r_idx, c_idx)

        # Verify EVERY aligned_pair maps to exact in-bounds cells + mathematical ground truth
        for pair in ev["aligned_pairs"]:
            assert left_tid in tables_by_id
            ltbl = tables_by_id[left_tid]
            lr = pair["left_row_idx"]
            lc = pair["left_col_idx"]
            assert lc is not None
            assert 0 <= lr < len(ltbl.rows)
            assert 0 <= lc < len(ltbl.rows[lr])
            assert ltbl.rows[lr][lc] == pair["left_value"]
            assert pair["left_excel_row"] == ltbl.row_source_numbers[lr]
            assert pair["left_cell_ref"] == cell_a1_ref(ltbl, lr, lc)

            if pair["right_row_idx"] is not None and pair["right_col_idx"] is not None:
                assert right_tid in tables_by_id
                rtbl = tables_by_id[right_tid]
                rr = pair["right_row_idx"]
                rc = pair["right_col_idx"]
                assert 0 <= rr < len(rtbl.rows)
                assert 0 <= rc < len(rtbl.rows[rr])
                assert rtbl.rows[rr][rc] == pair["right_value"]
                assert pair["right_excel_row"] == rtbl.row_source_numbers[rr]
                assert pair["right_cell_ref"] == cell_a1_ref(rtbl, rr, rc)

                if check in (
                    "fixed_offset",
                    "partial_fixed_offset",
                    "cross_table_fixed_offset",
                    "cross_table_partial_fixed_offset",
                ):
                    lv = Decimal(pair["left_value"])
                    rv = Decimal(pair["right_value"])
                    assert ev["offset"] is not None
                    assert abs((rv - lv) - Decimal(str(ev["offset"]))) < Decimal("1e-6")
                elif check == "fixed_ratio":
                    lv = Decimal(pair["left_value"])
                    rv = Decimal(pair["right_value"])
                    assert ev["ratio"] is not None
                    assert abs((rv / lv) - Decimal(str(ev["ratio"]))) < Decimal("0.01")
                elif check == "three_column_additive_relationship":
                    lv = Decimal(pair["left_value"])
                    rv = Decimal(pair["right_value"])
                    tr = pair["third_row_idx"]
                    tc = pair["third_col_idx"]
                    assert tr is not None and tc is not None
                    assert 0 <= tr < len(ltbl.rows)
                    assert 0 <= tc < len(ltbl.rows[tr])
                    assert ltbl.rows[tr][tc] == pair["third_value"]
                    tv = Decimal(pair["third_value"])
                    assert abs((lv + rv) - tv) < Decimal("1e-6")

    # Verify duplicate "Control" headers disambiguation: ONLY col 1 and col 3 are highlighted!
    dup_ctrl_fo = [
        nf["evidence"]
        for nf in normalized
        if nf["evidence"]["check"] == "fixed_offset"
        and nf["evidence"]["left_column"] == "Control"
        and nf["evidence"]["right_column"] == "Control"
    ]
    assert len(dup_ctrl_fo) == 1
    ev_ctrl = dup_ctrl_fo[0]
    assert ev_ctrl["left_col_idx"] == 1
    assert ev_ctrl["right_col_idx"] == 3
    assert ev_ctrl["left_col_idx"] != ev_ctrl["right_col_idx"]
    assert ev_ctrl["first_row_idx"] == 0
    assert abs(float(ev_ctrl["offset"]) - 2.5) < 1e-6
    assert len(ev_ctrl["aligned_pairs"]) == 12
    annotated_cols = {
        c
        for p in ev_ctrl["aligned_pairs"]
        for c in (p["left_col_idx"], p["right_col_idx"])
        if c is not None
    } | {hl["col_idx"] for hl in ev_ctrl["cell_highlights"]}
    assert annotated_cols == {1, 3}
    assert 2 not in annotated_cols and 4 not in annotated_cols

    # Verify row-120 late-start fixed_ratio & partial_fixed_offset findings
    late_ratio = [
        nf["evidence"]
        for nf in normalized
        if nf["evidence"]["check"] == "fixed_ratio"
        and nf["evidence"]["left_col_idx"] == 5
        and nf["evidence"]["right_col_idx"] == 6
    ]
    assert len(late_ratio) == 1
    assert late_ratio[0]["first_row_idx"] == 120
    assert late_ratio[0]["aligned_pairs"][0]["left_excel_row"] == 126

    late_part = [
        nf["evidence"]
        for nf in normalized
        if nf["evidence"]["check"] == "partial_fixed_offset"
        and nf["evidence"]["left_col_idx"] == 5
        and nf["evidence"]["right_col_idx"] == 7
    ]
    assert len(late_part) == 1
    assert late_part[0]["first_row_idx"] == 120
    assert late_part[0]["total_matched_rows"] == 11

    # Verify 3-column additive triple (MetricA + MetricB = MetricC)
    triples = [
        nf["evidence"]
        for nf in normalized
        if nf["evidence"]["check"] == "three_column_additive_relationship"
        and nf["evidence"]["third_col_idx"] == 10
    ]
    assert len(triples) >= 1
    assert triples[0]["third_column"] == "MetricC"
    assert len(triples[0]["aligned_pairs"]) == 12
    for tp in triples[0]["aligned_pairs"]:
        assert tp["left_col_idx"] is not None
        assert tp["right_col_idx"] is not None
        assert tp["third_col_idx"] == 10
        assert (
            Decimal(tp["left_value"]) + Decimal(tp["right_value"])
            == Decimal(tp["third_value"])
        )

    # Verify cross-table fixed offset between WB1 Fig1a (col 1) and WB2 Fig1a (col 1)
    cross_hits = [
        nf["evidence"]
        for nf in normalized
        if nf["evidence"]["check"] == "cross_table_fixed_offset"
        and nf["evidence"]["left_table_id"] != nf["evidence"]["right_table_id"]
    ]
    assert len(cross_hits) >= 1
    assert abs(abs(float(cross_hits[0]["offset"])) - 10.0) < 1e-6


# ---------------------------------------------------------------------------
# 3. Golden Forensic-Neutrality Regression Test (B1 + M1)
# ---------------------------------------------------------------------------

_FORBIDDEN_EVIDENCE_ANNOTATION_KEYS = frozenset(
    {
        "aligned_pairs",
        "cell_highlights",
        "row_indices",
        "right_row_indices",
        "left_table_id",
        "right_table_id",
        "annotation_left_table",
        "annotation_right_table",
        "annotation_left_column",
        "annotation_right_column",
        "first_row_idx",
        "total_matched_rows",
    }
)

_ALL_ANNOTATION_RAW_KEYS = frozenset(
    {
        "left_table_id",
        "right_table_id",
        "annotation_left_table",
        "annotation_right_table",
        "annotation_left_column",
        "annotation_right_column",
        "left_col_idx",
        "right_col_idx",
        "third_col_idx",
        "third_column",
        "row_indices",
        "right_row_indices",
        "first_row_idx",
        "total_matched_rows",
        "cell_highlights",
        "aligned_pairs",
        "formula_detail",
        "context_snippet",
        "matched_items",
        "test_statistic",
        "df",
        "decision_error",
    }
)


def test_golden_forensic_neutrality_no_drift_across_calibration_aggregation_and_anchoring(
    tmp_path: Path,
) -> None:
    """Verify annotation keys cause zero drift in calibration, aggregation, verdict, and anchoring."""
    pdf_path = tmp_path / "manuscript_golden.pdf"
    pdoc = pymupdf.open()
    page = pdoc.new_page(width=595, height=842)
    page.insert_text(
        (50, 72),
        "Golden Forensic Neutrality Manuscript\n"
        "Figure 1a shows control and shifted replicate groups (Source Data Fig1a).\n"
        "Figure 1b shows cross-workbook replication (Source Data Fig1b).\n"
        "Data availability: Source data are provided with this paper.\n",
        fontsize=11,
    )
    pdoc.save(pdf_path)
    pdoc.close()

    # Workbook 1: single-col mirror + within-table fixed offset + Excel formula fudge factor
    wb1_path = tmp_path / "Source_Data_Fig1a.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    assert ws1 is not None
    ws1.title = "Fig1a"
    ws1.cell(1, 1, "Source Data Fig. 1a")
    ws1.cell(3, 1, "Sample")
    ws1.cell(3, 2, "Control")
    ws1.cell(3, 3, "Shifted")
    ws1.cell(3, 4, "MirrorCol")
    ws1.cell(3, 5, "FormulaCol")

    base_vals = [
        Decimal("10.17"), Decimal("14.83"), Decimal("11.42"), Decimal("19.65"),
        Decimal("13.29"), Decimal("16.54"), Decimal("12.91"), Decimal("18.08"),
        Decimal("15.36"), Decimal("21.74"), Decimal("17.12"), Decimal("20.49"),
    ]
    for k, bv in enumerate(base_vals):
        r = 4 + k
        d = (k % 8) + 1
        ws1.cell(r, 1, f"S{k + 1}")
        ws1.cell(r, 2, float(bv))
        ws1.cell(r, 3, float(bv + Decimal("2.5")))
        ws1.cell(r, 4, float(Decimal(f"1{d}.{d}7")))
        # Formula column with a hardcoded interior override to trigger xlsx_xml_formula_forensics
        if k == 5:
            ws1.cell(r, 5, 99.99)
        else:
            ws1.cell(r, 5, f"=B{r}*2")
    wb1.save(wb1_path)
    wb1.close()

    # Workbook 2: cross-table fixed offset matching WB1 Control
    wb2_path = tmp_path / "Source_Data_Fig1b.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    assert ws2 is not None
    ws2.title = "Fig1b"
    ws2.cell(1, 1, "Source Data Fig. 1b")
    ws2.cell(3, 1, "Sample")
    ws2.cell(3, 2, "CrossShifted")
    for k, bv in enumerate(base_vals):
        r = 4 + k
        ws2.cell(r, 1, f"R{k + 1}")
        ws2.cell(r, 2, float(bv + Decimal("10.0")))
    wb2.save(wb2_path)
    wb2.close()

    cfg = CoreConfig(
        cache_dir=tmp_path / "_cache",
        fingerprint_index_path=None,
        crossref_enabled=False,
        openalex_enabled=False,
        das_resolution_enabled=False,
        finding_calibrate=True,
    )
    doc = ingest_document(
        pdf_path,
        trace_id="golden-neutrality",
        work_dir=tmp_path / "work",
        companion_paths=[wb1_path, wb2_path],
        config=cfg,
    )

    # 1. Inspect raw TableRelationshipDetector findings for B1 neutrality & clean evidence JSON
    tr_res = TableRelationshipDetector().run(doc)
    assert tr_res.ok and tr_res.findings
    single_or_within = [
        f
        for f in tr_res.findings
        if not str(f.raw.get("check", "")).startswith("cross_table_")
        and f.raw.get("check") != "excel_fabrication_span"
    ]
    assert single_or_within, "Expected single-column and within-table findings"
    for f in single_or_within:
        assert "left_table" not in f.raw, (
            f"Within-table/single-col finding {f.raw.get('check')} must not inject raw['left_table']"
        )
        assert "right_table" not in f.raw, (
            f"Within-table/single-col finding {f.raw.get('check')} must not inject raw['right_table']"
        )
        assert f.raw.get("left_table_id") is not None
        assert f.raw.get("annotation_left_table") is not None
        norm = normalize_finding(f)
        assert norm["evidence"]["left_table"] == f.raw["annotation_left_table"]

    for f in tr_res.findings:
        ev_str = str(f.evidence or "").strip()
        if ev_str.startswith("{"):
            ev_obj = json.loads(ev_str)
            leaked = _FORBIDDEN_EVIDENCE_ANNOTATION_KEYS.intersection(ev_obj.keys())
            assert not leaked, f"Annotation keys leaked into Finding.evidence JSON: {leaked}"

    # 2. Full run_screening must be deterministic and 100% invariant to stripping annotation keys
    outcome = run_screening(doc, tier="fast", config=cfg)
    assert outcome.detector_errors == {}
    assert any(f.detector == "table_relationships" for f in outcome.findings)

    # Re-run full postprocess pipeline on (a) raw findings with annotation keys vs (b) stripped copies
    front_text = "\n".join(b.text for b in doc.text_blocks[:40])
    # Collect fresh uncalibrated findings by cloning outcome.findings without calibration metadata
    with_ann: list[Finding] = []
    without_ann: list[Finding] = []
    for f in outcome.findings:
        raw_clean = {k: v for k, v in (f.raw or {}).items() if k not in ("calibration", "page", "bbox")}
        sev = (
            f.raw.get("calibration", {}).get("prior_severity", f.severity)
            if isinstance(f.raw, dict) and isinstance(f.raw.get("calibration"), dict)
            else f.severity
        )
        with_ann.append(dataclasses.replace(f, severity=sev, raw=copy.deepcopy(raw_clean)))
        stripped_raw = {k: v for k, v in raw_clean.items() if k not in _ALL_ANNOTATION_RAW_KEYS}
        without_ann.append(dataclasses.replace(f, severity=sev, raw=stripped_raw))

    enriched_with = enrich_findings_with_locations(with_ann, doc)
    enriched_without = enrich_findings_with_locations(without_ann, doc)

    cal_with = calibrate_findings(enriched_with, metadata=doc.metadata, text=front_text)
    cal_without = calibrate_findings(enriched_without, metadata=doc.metadata, text=front_text)

    iss_with = aggregate_findings(cal_with)
    iss_without = aggregate_findings(cal_without)

    verdict_with, score_with = compute_calibrated_verdict(iss_with, findings=cal_with)
    verdict_without, score_without = compute_calibrated_verdict(iss_without, findings=cal_without)

    assert verdict_with == verdict_without
    assert score_with == score_without
    assert [
        (f.finding_id, f.detector, f.severity, f.raw.get("page"), f.raw.get("bbox"))
        for f in cal_with
    ] == [
        (f.finding_id, f.detector, f.severity, f.raw.get("page"), f.raw.get("bbox"))
        for f in cal_without
    ]
    assert [
        (i.issue_id, i.kind, i.severity, list(i.finding_ids))
        for i in iss_with
    ] == [
        (i.issue_id, i.kind, i.severity, list(i.finding_ids))
        for i in iss_without
    ]
