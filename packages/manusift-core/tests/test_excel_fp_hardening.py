"""Unit tests for v0.3.2 Hotfix C1: first-principles Excel & stat FP hardening.

Covers both false-positive rejection and true-positive recall preservation across:
1. ``table_highlight_focus`` (``highlight_fixed_offset``)
2. ``xlsx_xml_formula_forensics`` (``calc_chain_disorder``, ``formula_hardcoded_override``,
   ``fudge_factor_formula``, ``raw_replicate_vs_pdf_summary``, XML latency guardrail)
3. ``stat_corr_psd`` (Weyl eigenvalue perturbation bound for rounded correlation matrices)
4. ``finding_calibration`` (defense-in-depth severity caps)
"""
from __future__ import annotations

import math
import time
import zipfile
from pathlib import Path

import numpy as np
import openpyxl

from manusift_core import normalize_finding
from manusift_core.contracts import ExtractedTable, Finding, ParsedDoc, TextBlock
from manusift_core.detectors.stat_extra import CorrelationMatrixPSDDetector
from manusift_core.detectors.table_highlight import (
    MAX_HIGHLIGHT_OFFSET_PER_TABLE,
    TableHighlightFocusDetector,
)
from manusift_core.detectors.xlsx_formula_forensics import (
    WORKBOOK_BUDGET_SECONDS,
    XlsxFormulaAndXmlDetector,
)
from manusift_core.postprocess import (
    anchor_tables_to_pdf,
    calibrate_findings,
    enrich_findings_with_locations,
)


def _doc(
    *,
    tables: list[ExtractedTable] | None = None,
    metadata: dict | None = None,
    source_path: str = "",
) -> ParsedDoc:
    return ParsedDoc(
        trace_id="fp-hardening",
        source_path=source_path,
        text_blocks=[],
        images=[],
        metadata=metadata or {},
        tables=tables or [],
    )


# ---------------------------------------------------------------------------
# 1. table_highlight_focus (highlight_fixed_offset)
# ---------------------------------------------------------------------------


def test_highlight_fixed_offset_rejects_zero_offset_small_n_and_caps_flood() -> None:
    # A. Identical highlighted zeros/flags (offset == 0, trivial values) -> skipped
    hl_zeros = [
        {"row": r, "col": c, "value": 0 if r % 2 == 0 else 1, "fill": "FFFF00"}
        for r in range(8)
        for c in (0, 1)
    ]
    tbl_zeros = ExtractedTable(
        table_id="t_zeros",
        source_kind="xlsx",
        source_path="s.xlsx",
        sheet_name="Flags",
        source_index=0,
        headers=["FlagA", "FlagB"],
        rows=[["0", "0"] if r % 2 == 0 else ["1", "1"] for r in range(8)],
        highlighted_cells=hl_zeros,
    )
    res_z = TableHighlightFocusDetector().run(_doc(tables=[tbl_zeros]))
    assert res_z.ok
    off_z = [f for f in res_z.findings if f.raw.get("kind") == "highlight_fixed_offset"]
    assert len(off_z) == 0

    # B. Small sample size n=3 with non-zero offset -> never HIGH
    hl_small = [
        {"row": 0, "col": 0, "value": 10.2, "fill": "FFFF00"},
        {"row": 1, "col": 0, "value": 14.5, "fill": "FFFF00"},
        {"row": 2, "col": 0, "value": 19.1, "fill": "FFFF00"},
        {"row": 0, "col": 1, "value": 13.9, "fill": "FFFF00"},
        {"row": 1, "col": 1, "value": 18.2, "fill": "FFFF00"},
        {"row": 2, "col": 1, "value": 22.8, "fill": "FFFF00"},
    ]
    tbl_small = ExtractedTable(
        table_id="t_small",
        source_kind="xlsx",
        source_path="s.xlsx",
        sheet_name="Small",
        source_index=0,
        headers=["Ctrl", "Treat"],
        rows=[["10.2", "13.9"], ["14.5", "18.2"], ["19.1", "22.8"]],
        highlighted_cells=hl_small,
    )
    res_s = TableHighlightFocusDetector().run(_doc(tables=[tbl_small]))
    off_s = [f for f in res_s.findings if f.raw.get("kind") == "highlight_fixed_offset"]
    assert all(f.severity != "high" for f in off_s)

    # C. Many highlighted diverse columns with zero offset -> never HIGH & capped at top-10
    base_vals = [1.2, 2.7, 4.1, 5.8, 7.3, 9.4, 11.6, 13.9]
    n_cols = 8  # C(8, 2) = 28 pairs > 10
    hl_many = [
        {"row": r, "col": c, "value": base_vals[r], "fill": "FFFF00"}
        for r in range(len(base_vals))
        for c in range(n_cols)
    ]
    tbl_many = ExtractedTable(
        table_id="t_many",
        source_kind="xlsx",
        source_path="s.xlsx",
        sheet_name="Many",
        source_index=0,
        headers=[f"C{c}" for c in range(n_cols)],
        rows=[[str(base_vals[r])] * n_cols for r in range(len(base_vals))],
        highlighted_cells=hl_many,
    )
    res_m = TableHighlightFocusDetector().run(_doc(tables=[tbl_many]))
    off_m = [f for f in res_m.findings if f.raw.get("kind") == "highlight_fixed_offset"]
    assert len(off_m) <= MAX_HIGHLIGHT_OFFSET_PER_TABLE
    assert all(f.severity != "high" for f in off_m)


def test_highlight_fixed_offset_preserves_high_for_genuine_nonzero_diverse_shift() -> None:
    base = [11.2, 14.8, 17.5, 22.1, 26.4, 31.0, 35.9, 40.3]
    shifted = [round(v + 3.7, 4) for v in base]
    hl = [
        {"row": r, "col": 0, "value": base[r], "fill": "FFFF00"}
        for r in range(len(base))
    ] + [
        {"row": r, "col": 1, "value": shifted[r], "fill": "FFFF00"}
        for r in range(len(shifted))
    ]
    tbl = ExtractedTable(
        table_id="t_tp",
        source_kind="xlsx",
        source_path="s.xlsx",
        sheet_name="Shift",
        source_index=0,
        headers=["GroupA", "GroupB"],
        rows=[[str(base[r]), str(shifted[r])] for r in range(len(base))],
        highlighted_cells=hl,
    )
    res = TableHighlightFocusDetector().run(_doc(tables=[tbl]))
    off = [f for f in res.findings if f.raw.get("kind") == "highlight_fixed_offset"]
    assert len(off) == 1
    assert off[0].severity == "high"
    assert off[0].raw.get("distinct_values") == 8
    cal = calibrate_findings(off)
    assert cal[0].severity == "high"


def test_highlight_fixed_offset_pairs_by_shared_row_index_not_position() -> None:
    # Disjoint highlight rows across two columns must NOT be spuriously differenced by position.
    base = [10.1, 14.3, 18.7, 22.9, 27.4, 31.8]
    shifted = [round(v + 3.7, 4) for v in base]
    hl_disjoint = [
        {"row": r, "col": 0, "value": base[r], "fill": "FFFF00"} for r in range(6)
    ] + [
        {"row": r + 6, "col": 1, "value": shifted[r], "fill": "FFFF00"} for r in range(6)
    ]
    rows = [[str(base[r]), "0"] for r in range(6)] + [["0", str(shifted[r])] for r in range(6)]
    tbl = ExtractedTable(
        table_id="t_misaligned",
        source_kind="xlsx",
        source_path="s.xlsx",
        sheet_name="Misaligned",
        source_index=0,
        headers=["ColA", "ColB"],
        rows=rows,
        highlighted_cells=hl_disjoint,
    )
    res = TableHighlightFocusDetector().run(_doc(tables=[tbl]))
    assert res.ok
    off = [f for f in res.findings if f.raw.get("kind") == "highlight_fixed_offset"]
    assert len(off) == 0, f"Misaligned rows should not emit fixed offset: {off}"


# ---------------------------------------------------------------------------
# 2. xlsx_xml_formula_forensics
# ---------------------------------------------------------------------------


def test_xlsx_calc_chain_disorder_capped_at_medium(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "calcchain_only.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Sample", "Raw", "Out"])
    for r in range(2, 14):
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r * 2))
        ws.cell(r, 3, f"=B{r}*2")
    wb.save(xlsx_path)

    disordered_cc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f'<c r="C{r}" i="1"/>' for r in [2, 3, 4, 13, 5, 6, 7, 8, 9, 10, 11, 12])
        + "</calcChain>"
    )
    with zipfile.ZipFile(xlsx_path, "a") as zf:
        zf.writestr("xl/calcChain.xml", disordered_cc)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    cc = [f for f in res.findings if f.raw.get("check") == "calc_chain_disorder"]
    assert len(cc) == 1
    assert cc[0].severity in ("medium", "low")
    assert cc[0].severity != "high"


def test_xlsx_uniform_unit_conversion_and_benign_constants_not_flagged(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "unit_conversions.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Units"
    ws.append(["Sample", "Base", "ToMilli", "ToSec", "ToDeg", "LogConv", "Pseudocount", "InchesToCm"])
    for r in range(2, 10):
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r * 1.5))
        ws.cell(r, 3, f"=B{r}*1000")
        ws.cell(r, 4, f"=B{r}*3600")
        ws.cell(r, 5, f"=B{r}*180/3.14159")
        ws.cell(r, 6, f"=B{r}*2.303")
        ws.cell(r, 7, f"=B{r}+1")
        ws.cell(r, 8, f"=B{r}*2.54")  # uniform non-round unit conversion across entire column
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 0, f"Unexpected fudge findings on unit conversions: {fudges}"


def test_xlsx_rogue_sibling_fudge_factor_stays_high(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "rogue_fudge.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Assay"
    ws.append(["Sample", "Raw", "Normalized"])
    for r in range(2, 8):  # 6 sibling rows: 5 clean + 1 rogue
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r * 4.0))
        if r == 5:
            ws.cell(r, 3, f"=B{r}*2*1.137")  # rogue arbitrary fudge constant
        else:
            ws.cell(r, 3, f"=B{r}*2")
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 1
    assert fudges[0].severity == "high"
    assert fudges[0].raw.get("cell") == "C5"


def test_xlsx_fudge_factor_r2_rogue_behind_uniform_conversion_stays_high(tmp_path: Path) -> None:
    # R2: 10-row column uniformly converts with *2.54, while row 6 hides a rogue *1.137.
    xlsx_path = tmp_path / "r2_hidden_behind_conversion.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "R2"
    ws.append(["Sample", "Raw", "Converted"])
    for r in range(2, 12):  # 10 rows
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r * 3.0))
        if r == 6:
            ws.cell(r, 3, f"=B{r}*2.54*1.137")
        else:
            ws.cell(r, 3, f"=B{r}*2.54")
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 1
    assert fudges[0].raw.get("cell") == "C6"
    assert fudges[0].severity == "high"
    assert abs(float(fudges[0].raw.get("constant", 0.0)) - 1.137) < 1e-6


def test_xlsx_fudge_factor_r3_row_uniform_fudge_across_columns_triages_medium(tmp_path: Path) -> None:
    # R3: 10-row x 3-col sheet where sample row 6 is fudged *1.137 across all 3 columns.
    xlsx_path = tmp_path / "r3_row_fudge.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "R3"
    ws.append(["Sample", "Raw1", "Raw2", "Raw3", "Out1", "Out2", "Out3"])
    for r in range(2, 12):  # 10 rows
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r * 2.0))
        ws.cell(r, 3, float(r * 3.0))
        ws.cell(r, 4, float(r * 4.0))
        suffix = "*1.137" if r == 6 else ""
        ws.cell(r, 5, f"=B{r}*2{suffix}")
        ws.cell(r, 6, f"=C{r}*2{suffix}")
        ws.cell(r, 7, f"=D{r}*2{suffix}")
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 3
    assert {f.raw.get("cell") for f in fudges} == {"E6", "F6", "G6"}
    assert all(f.severity == "medium" for f in fudges)


def test_xlsx_fudge_factor_p3_uniform_conversion_next_to_normalized_block_zero_fp(
    tmp_path: Path,
) -> None:
    # P3 (R2-M3 negative regression): columns B-F raw, G-K normalized (=B{r}/B$2),
    # column L 100% uniform unit conversion (=G{r}*2.54) across 12 rows -> 0 fudge findings.
    xlsx_path = tmp_path / "p3_uniform_conversion_next_to_norm.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "P3"
    ws.append(
        [
            "Sample",
            "Raw1", "Raw2", "Raw3", "Raw4", "Raw5",
            "Norm1", "Norm2", "Norm3", "Norm4", "Norm5",
            "ConvertedCm",
        ]
    )
    raw_cols = ("B", "C", "D", "E", "F")
    for r in range(2, 14):  # 12 rows
        ws.cell(r, 1, f"S{r - 1}")
        for idx, col_let in enumerate(raw_cols):
            ws.cell(r, 2 + idx, float((r + idx) * 2.5))
            ws.cell(r, 7 + idx, f"={col_let}{r}/{col_let}$2")
        ws.cell(r, 12, f"=G{r}*2.54")  # 100% uniform in column L (col_other == 0)
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 0, f"100% uniform conversion col next to normalized block must emit 0 fudge findings: {fudges}"


def test_xlsx_fudge_factor_ortho_row_triage_deduped_for_non_uniform_col(tmp_path: Path) -> None:
    # Non-uniform column (4 of 5 rows = 80% with *1.137, col_other == 1) next to 5 homogeneous
    # row siblings matching the stripped pattern (=B{r}*2) -> single deduped medium finding with cells list.
    xlsx_path = tmp_path / "ortho_dedup.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ortho"
    ws.append(["Sample", "R1", "R2", "R3", "R4", "R5", "R6", "O1", "O2", "O3", "O4", "O5", "O6"])
    raw_cols = ("B", "C", "D", "E", "F", "G")
    for r in range(2, 7):  # 5 rows
        ws.cell(r, 1, f"S{r - 1}")
        for idx, col_let in enumerate(raw_cols):
            ws.cell(r, 2 + idx, float((r + idx) * 3.0))
            if idx == 5 and r <= 5:  # 4/5 = 80% in col M (col_other == 1)
                ws.cell(r, 8 + idx, f"={col_let}{r}*2*1.137")
            else:
                ws.cell(r, 8 + idx, f"={col_let}{r}*2")
    wb.save(xlsx_path)

    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
    assert res.ok
    fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
    assert len(fudges) == 1
    assert fudges[0].severity == "medium"
    assert fudges[0].raw.get("cells") == ["M2", "M3", "M4", "M5"]


def test_xlsx_fudge_factor_r4_minority_fraction_monotonic_for_k3_of_10(tmp_path: Path) -> None:
    # R4: k=3 of 10 cells tampered with *1.137 (3/10 <= 1/3, 7 >= 4 siblings) -> HIGH,
    # and k=4 of 10 cells (4/10 > 1/3, not uniform) -> MEDIUM (not LOW, not suppressed).
    for k, expected_sev in ((3, "high"), (4, "medium")):
        xlsx_path = tmp_path / f"r4_k{k}.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "R4"
        ws.append(["Sample", "Raw", "Out"])
        tampered_rows = set(range(2, 2 + k))
        for r in range(2, 12):  # 10 rows
            ws.cell(r, 1, f"S{r - 1}")
            ws.cell(r, 2, float(r * 5.0))
            if r in tampered_rows:
                ws.cell(r, 3, f"=B{r}*2*1.137")
            else:
                ws.cell(r, 3, f"=B{r}*2")
        wb.save(xlsx_path)

        res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(xlsx_path)]}))
        assert res.ok
        fudges = [f for f in res.findings if f.raw.get("check") == "fudge_factor_formula"]
        assert len(fudges) == k
        assert all(f.severity == expected_sev for f in fudges), (
            f"k={k}: expected {expected_sev}, got {[f.severity for f in fudges]}"
        )


def test_xlsx_workbook_findings_omit_hardcoded_page_and_anchor_to_real_pdf_page(tmp_path: Path) -> None:
    # B2 / R6: workbook-local findings must NOT emit hardcoded raw["page"] = 0 so
    # location_enrichment anchors them to the real PDF page (page 3 for ED Fig 1),
    # and normalize_finding handles both anchored and unanchored (page=None) findings cleanly.
    xlsx_path = tmp_path / "Source_Data.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ED Fig 1"
    ws.append(["Sample", "V1", "V2", "V3", "TotalExpr"])
    for r in range(2, 11):
        ws.cell(r, 1, f"S{r - 1}")
        ws.cell(r, 2, float(r + 1.1))
        ws.cell(r, 3, float(r + 2.2))
        ws.cell(r, 4, float(r + 3.3))
        ws.cell(r, 5, 42.75 if r == 6 else f"=SUM(B{r}:D{r})")
    wb.save(xlsx_path)

    text_blocks = [
        TextBlock(page=0, bbox=(50.0, 50.0, 500.0, 80.0), text="Title and abstract."),
        TextBlock(page=3, bbox=(60.0, 420.0, 520.0, 460.0), text="Extended Data Fig. 1. Source measurements."),
    ]
    comp_tbl = ExtractedTable(
        table_id="xl_ed1",
        source_kind="xlsx",
        source_path=str(xlsx_path),
        sheet_name="ED Fig 1",
        source_index=0,
        headers=["Sample", "V1", "V2", "V3", "TotalExpr"],
        rows=[["S1", "2.1", "3.2", "4.3", "9.6"]],
    )
    anchored = anchor_tables_to_pdf([comp_tbl], text_blocks)
    assert anchored[0].pdf_page == 3

    doc = ParsedDoc(
        trace_id="b2-anchor",
        source_path="",
        text_blocks=text_blocks,
        images=[],
        metadata={"companion_paths": [str(xlsx_path)]},
        tables=anchored,
    )
    res = XlsxFormulaAndXmlDetector().run(doc)
    assert res.ok
    ov = [f for f in res.findings if f.raw.get("check") == "formula_hardcoded_override"]
    assert len(ov) == 1
    assert "page" not in ov[0].raw

    # Unanchored normalize_finding must accept missing page cleanly -> page is None
    nf_unanchored = normalize_finding(ov[0])
    assert nf_unanchored["evidence"]["page"] is None

    # Enriched finding must anchor to real PDF page 3 with caption bbox
    enriched = enrich_findings_with_locations(ov, doc)
    assert enriched[0].raw.get("page") == 3
    assert enriched[0].raw.get("bbox") is not None
    nf_anchored = normalize_finding(enriched[0])
    assert nf_anchored["evidence"]["page"] == 3
    assert nf_anchored["evidence"]["bbox"] is not None


def test_xlsx_boundary_total_row_rejected_and_interior_override_stays_high(tmp_path: Path) -> None:
    # A. Boundary total/summary row + trivial constant -> rejected (no HIGH, no boundary FP)
    fp_xlsx = tmp_path / "boundary_total.xlsx"
    wb_fp = openpyxl.Workbook()
    ws_fp = wb_fp.active
    ws_fp.title = "Summary"
    ws_fp.append(["Sample", "A", "B", "Sum"])
    for r in range(2, 10):
        ws_fp.cell(r, 1, f"S{r - 1}")
        ws_fp.cell(r, 2, float(r))
        ws_fp.cell(r, 3, float(r * 2))
        ws_fp.cell(r, 4, f"=SUM(B{r}:C{r})")
    # Boundary Total row with hardcoded number
    ws_fp.cell(10, 1, "Total")
    ws_fp.cell(10, 2, 44.0)
    ws_fp.cell(10, 3, 88.0)
    ws_fp.cell(10, 4, 132.5)
    # Also test a sheet with trivial interior 0
    ws_triv = wb_fp.create_sheet("Trivial")
    ws_triv.append(["Sample", "A", "Out"])
    for r in range(2, 11):
        ws_triv.cell(r, 1, f"S{r - 1}")
        ws_triv.cell(r, 2, float(r))
        ws_triv.cell(r, 3, 0.0 if r == 6 else f"=B{r}*2")
    wb_fp.save(fp_xlsx)

    res_fp = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(fp_xlsx)]}))
    assert res_fp.ok
    ov_fp = [f for f in res_fp.findings if f.raw.get("check") == "formula_hardcoded_override"]
    assert len(ov_fp) == 0, f"Unexpected override findings on boundary total / trivial 0: {ov_fp}"

    # B. Genuine interior tampered cell inside 8 identical formula rows -> HIGH
    tp_xlsx = tmp_path / "interior_override.xlsx"
    wb_tp = openpyxl.Workbook()
    ws_tp = wb_tp.active
    ws_tp.title = "Fig1"
    ws_tp.append(["Sample", "V1", "V2", "V3", "TotalExpr"])
    for r in range(2, 11):  # 9 rows: 8 identical formulas + 1 interior forged literal at row 6
        ws_tp.cell(r, 1, f"S{r - 1}")
        ws_tp.cell(r, 2, float(r + 1.1))
        ws_tp.cell(r, 3, float(r + 2.2))
        ws_tp.cell(r, 4, float(r + 3.3))
        if r == 6:
            ws_tp.cell(r, 5, 42.75)
        else:
            ws_tp.cell(r, 5, f"=SUM(B{r}:D{r})")
    wb_tp.save(tp_xlsx)

    res_tp = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(tp_xlsx)]}))
    assert res_tp.ok
    ov_tp = [f for f in res_tp.findings if f.raw.get("check") == "formula_hardcoded_override"]
    assert len(ov_tp) == 1
    assert ov_tp[0].severity == "high"
    assert ov_tp[0].raw.get("cell") == "E6"
    assert ov_tp[0].raw.get("contiguous_pattern_run", 0) >= 8


def test_xlsx_raw_replicate_vs_pdf_summary_capped_at_medium(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "replicates.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Raw"
    ws.append(["Replicate", "Control"])
    for idx, val in enumerate([10.0, 11.0, 12.0, 13.0], start=2):
        ws.cell(idx, 1, f"R{idx - 1}")
        ws.cell(idx, 2, val)
    wb.save(xlsx_path)

    pdf_tbl = ExtractedTable(
        table_id="Table1",
        source_kind="pdf_native",
        source_path="",
        sheet_name="page_1",
        source_index=0,
        headers=["Group", "Control"],
        rows=[["Day 1", "25.0 ± 1.2"]],
    )
    res = XlsxFormulaAndXmlDetector().run(
        _doc(tables=[pdf_tbl], metadata={"companion_paths": [str(xlsx_path)]})
    )
    assert res.ok
    raw_vs_pdf = [f for f in res.findings if f.raw.get("check") == "raw_replicate_vs_pdf_summary"]
    assert len(raw_vs_pdf) == 1
    assert raw_vs_pdf[0].severity == "medium"


def test_xlsx_giant_workbook_respects_sheet_cell_and_time_guardrails(tmp_path: Path) -> None:
    # Build a synthetic multi-sheet workbook with 15 sheets (> 12 cap) and a dense 50k-cell sheet (> 40k cap)
    giant_xlsx = tmp_path / "giant_omics.xlsx"
    with zipfile.ZipFile(giant_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_xml_entries = []
        rel_entries = []
        for s_idx in range(1, 16):
            sheet_xml_entries.append(
                f'<sheet name="S{s_idx}" sheetId="{s_idx}" r:id="rId{s_idx}"/>'
            )
            rel_entries.append(
                f'<Relationship Id="rId{s_idx}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{s_idx}.xml"/>'
            )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>" + "".join(sheet_xml_entries) + "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(rel_entries)
            + "</Relationships>",
        )
        # Sheet 1: 45,000 cells (2,250 rows x 20 cols) to trigger MAX_CELLS_PER_WORKSHEET=40,000
        rows_xml = [
            f'<row r="{r}">'
            + "".join(
                f'<c r="{openpyxl.utils.get_column_letter(c)}{r}"><v>{r + c}</v></c>'
                for c in range(1, 21)
            )
            + "</row>"
            for r in range(1, 2251)
        ]
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>" + "".join(rows_xml) + "</sheetData></worksheet>",
        )
        small_sheet = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData></worksheet>'
        )
        for s_idx in range(2, 16):
            zf.writestr(f"xl/worksheets/sheet{s_idx}.xml", small_sheet)

    t0 = time.perf_counter()
    res = XlsxFormulaAndXmlDetector().run(_doc(metadata={"companion_paths": [str(giant_xlsx)]}))
    elapsed = time.perf_counter() - t0
    assert res.ok
    assert elapsed < WORKBOOK_BUDGET_SECONDS + 0.5, f"Exceeded latency budget: {elapsed:.2f}s"
    assert res.stats.get("sheets_truncated_workbooks") == 1
    assert res.stats.get("cells_truncated_workbooks") == 1
    assert res.stats.get("sheets_truncated") is True
    assert res.stats.get("cells_truncated") is True
    assert "budget_exceeded" in res.stats


# ---------------------------------------------------------------------------
# 3. stat_corr_psd (Weyl rounding perturbation bound)
# ---------------------------------------------------------------------------


def test_stat_corr_psd_rejects_2dec_rounded_valid_psd_matrix() -> None:
    # Construct a genuine PSD rank-2 correlation matrix from unit vectors at 0°, 30°, 60°, 90°, 120°, 150°,
    # then round off-diagonals to 2 decimal places -> tiny negative rounding eigenvalue (≈ -0.01).
    angles = [math.radians(a) for a in (0, 30, 60, 90, 120, 150)]
    vecs = np.array([[math.cos(t), math.sin(t)] for t in angles])
    exact_corr = vecs @ vecs.T
    rounded = np.round(exact_corr, 2)
    np.fill_diagonal(rounded, 1.0)
    min_ev = float(np.linalg.eigvalsh(rounded).min())
    assert -0.03 < min_ev < -0.001, f"Expected tiny negative rounding eigenvalue, got {min_ev}"

    vars_ = [f"V{i + 1}" for i in range(len(angles))]
    tbl = ExtractedTable(
        table_id="corr_valid_rounded",
        source_kind="pdf_native",
        source_path="",
        sheet_name="",
        source_index=0,
        headers=["Variable", *vars_],
        rows=[
            [vars_[i], *[f"{rounded[i, j]:.2f}" for j in range(len(angles))]]
            for i in range(len(angles))
        ],
    )
    res = CorrelationMatrixPSDDetector().run(_doc(tables=[tbl]))
    assert res.ok
    assert all(f.severity != "high" for f in res.findings)
    assert len(res.findings) == 0


def test_stat_corr_psd_preserves_high_for_impossible_correlation_matrix() -> None:
    # Mathematically impossible correlation matrix: r(A,B)=0.9, r(B,C)=0.9, r(A,C)=-0.9 -> lambda_min = -0.8
    tbl = ExtractedTable(
        table_id="corr_impossible",
        source_kind="pdf_native",
        source_path="",
        sheet_name="",
        source_index=0,
        headers=["Var", "A", "B", "C"],
        rows=[
            ["A", "1.00", "0.90", "-0.90"],
            ["B", "0.90", "1.00", "0.90"],
            ["C", "-0.90", "0.90", "1.00"],
        ],
    )
    res = CorrelationMatrixPSDDetector().run(_doc(tables=[tbl]))
    assert res.ok
    assert len(res.findings) == 1
    assert res.findings[0].severity == "high"
    assert res.findings[0].raw["min_eigenvalue"] < -0.5
    assert "noise_floor" in res.findings[0].raw
    assert res.findings[0].raw["weyl_tolerance"] >= res.findings[0].raw["noise_floor"]


def test_stat_corr_psd_ignores_non_unit_diagonal_matrix() -> None:
    tbl = ExtractedTable(
        table_id="not_corr",
        source_kind="pdf_native",
        source_path="",
        sheet_name="Correlation Matrix",
        source_index=0,
        headers=["Var", "A", "B", "C"],
        rows=[
            ["A", "1.12", "0.90", "-0.90"],
            ["B", "0.90", "0.88", "0.90"],
            ["C", "-0.90", "0.90", "1.00"],
        ],
    )
    res = CorrelationMatrixPSDDetector().run(_doc(tables=[tbl]))
    assert res.ok
    assert len(res.findings) == 0


# ---------------------------------------------------------------------------
# 4. finding_calibration defense-in-depth severity caps
# ---------------------------------------------------------------------------


def test_finding_calibration_caps_fp_checks_and_preserves_true_highs() -> None:
    raw_findings = [
        # --- Must be capped to <= medium ---
        Finding.make(
            "t", "table_relationships", "high", "cross_table_off", "ev", "Tab1 to Tab2",
            raw={"check": "cross_table_fixed_offset", "n": 10, "offset": 5.0, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "zero_sd", "ev", "Tab1, column 2",
            raw={"check": "zero_standard_deviation_entries", "n": 10, "column": "SD", "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "zero_off", "ev", "Tab1, columns 1 and 2",
            raw={"check": "fixed_offset", "n": 10, "offset": 0.0, "distinct_values": 10, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "small_n_off", "ev", "Tab1, columns 1 and 2",
            raw={"check": "fixed_offset", "n": 5, "offset": 3.7, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_highlight_focus", "high", "hl_zero_off", "ev", "Tab1, highlighted cols 1 & 2",
            raw={"check": "highlight_fixed_offset", "n": 10, "offset": "0", "distinct_values": 10},
        ),
        Finding.make(
            "t", "table_highlight_focus", "high", "hl_low_div", "ev", "Tab1, highlighted cols 1 & 2",
            raw={"check": "highlight_fixed_offset", "n": 10, "offset": "3.7", "distinct_values": 2},
        ),
        Finding.make(
            "t", "table_highlight_focus", "high", "hl_small_n", "ev", "Tab1, highlighted cols 1 & 2",
            raw={"check": "highlight_fixed_offset", "n": 4, "offset": "3.7", "distinct_values": 4},
        ),
        Finding.make(
            "t", "xlsx_xml_formula_forensics", "high", "cc_disorder", "ev", "S.xlsx :: Fig1!C13",
            raw={"check": "calc_chain_disorder", "max_jump": 10},
        ),
        Finding.make(
            "t", "xlsx_xml_formula_forensics", "high", "raw_vs_pdf", "ev", "Page 1 (Table T1)",
            raw={"check": "raw_replicate_vs_pdf_summary", "n": 6},
        ),
        # --- Must stay HIGH ---
        Finding.make(
            "t", "table_relationships", "high", "tp_fixed_offset", "ev", "Fig1, columns 2 and 3",
            raw={"check": "fixed_offset", "n": 8, "offset": 3.7, "distinct_values": 8, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "tp_int_shift_tail", "ev", "Fig1, columns 4 and 5",
            raw={"check": "integer_shift_decimal_tail_reuse", "n": 8, "match_fraction": 1.0, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "tp_three_col_add", "ev", "Fig1, columns 1, 2, 3",
            raw={"check": "three_column_additive_relationship", "n": 8, "source_kind": "xlsx"},
        ),
        Finding.make(
            "t", "table_relationships", "high", "tp_three_col_sub", "ev", "Fig1, columns 1, 2, 4",
            raw={"check": "three_column_subtractive_relationship", "n": 8, "source_kind": "xlsx"},
        ),
    ]

    cal = calibrate_findings(raw_findings)
    by_title = {f.title: f.severity for f in cal}

    for title in (
        "cross_table_off",
        "zero_sd",
        "zero_off",
        "small_n_off",
        "hl_zero_off",
        "hl_low_div",
        "hl_small_n",
        "cc_disorder",
        "raw_vs_pdf",
    ):
        assert by_title[title] in ("medium", "low"), f"{title} should be capped <= medium, got {by_title[title]}"

    for title in (
        "tp_fixed_offset",
        "tp_int_shift_tail",
        "tp_three_col_add",
        "tp_three_col_sub",
    ):
        assert by_title[title] == "high", f"{title} should remain high, got {by_title[title]}"
