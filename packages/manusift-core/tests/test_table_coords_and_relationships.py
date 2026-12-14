"""Focused verification tests for table_coords, Excel/CSV row coordinates, and table_relationships proofs."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path

import openpyxl
import pytest

from manusift_core.contracts import ExtractedTable, ParsedDoc
from manusift_core.detectors.table_relationships import TableRelationshipDetector
from manusift_core.ingest.xlsx import _parse_xlsx_sheet_streaming, parse_csv, parse_xlsx
from manusift_core.table_coords import (
    MAX_ALIGNED_PAIRS,
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    cell_a1_ref,
    cell_text,
    col_index_to_excel_letter,
    excel_row_for,
    make_aligned_pair,
    make_cell_highlight,
    parse_a1_cell_ref,
    resolve_a1_to_table_coord,
)


# ---------------------------------------------------------------------------
# 1. Pure-stdlib table_coords unit tests
# ---------------------------------------------------------------------------


def test_col_index_to_excel_letter_and_parse_a1() -> None:
    assert MAX_ANNOTATED_ROWS == 50
    assert MAX_ALIGNED_PAIRS == 25
    assert MAX_CELL_HIGHLIGHTS == 30

    assert col_index_to_excel_letter(0) == "A"
    assert col_index_to_excel_letter(2) == "C"
    assert col_index_to_excel_letter(25) == "Z"
    assert col_index_to_excel_letter(26) == "AA"
    assert col_index_to_excel_letter(27) == "AB"
    assert col_index_to_excel_letter(701) == "ZZ"
    assert col_index_to_excel_letter(702) == "AAA"

    with pytest.raises(ValueError):
        col_index_to_excel_letter(-1)
    with pytest.raises(ValueError):
        col_index_to_excel_letter(True)  # type: ignore[arg-type]

    assert parse_a1_cell_ref("C14") == (14, 2)
    assert parse_a1_cell_ref("$C$14") == (14, 2)
    assert parse_a1_cell_ref("  $aa$105 ") == (105, 26)
    assert parse_a1_cell_ref("b2") == (2, 1)
    assert parse_a1_cell_ref("") is None
    assert parse_a1_cell_ref("A0") is None
    assert parse_a1_cell_ref("14C") is None
    assert parse_a1_cell_ref("C-1") is None
    assert parse_a1_cell_ref("ABCDE1") is None


def test_cell_a1_ref_and_resolve_with_multifig_offset_and_blank_rows() -> None:
    t_left = ExtractedTable(
        table_id="tbl_fig1a",
        source_kind="xlsx",
        source_path=r"D:\data\Source_Data_Fig1.xlsx",
        sheet_name="Fig1",
        source_index=0,
        headers=["Control", "Control"],
        rows=[["10.1", "12.1"], ["11.2", "13.2"]],
        fig_name="Fig.1a",
        bbox={"top": 2, "bottom": 6, "left": 0, "right": 1},
        row_source_numbers=[4, 7],
        col_source_offset=0,
    )
    t_right = ExtractedTable(
        table_id="tbl_fig1b",
        source_kind="xlsx",
        source_path=r"D:\data\Source_Data_Fig1.xlsx",
        sheet_name="Fig1",
        source_index=0,
        headers=["Control", "Control", "Treated"],
        rows=[["5.0", "10.0", "15.0"], ["6.0", "12.0", "18.0"]],
        fig_name="Fig.1b",
        bbox={"top": 2, "bottom": 6, "left": 4, "right": 6},
        row_source_numbers=[5, 9],
        col_source_offset=4,
    )

    assert excel_row_for(t_left, 0) == 4
    assert excel_row_for(t_left, 1) == 7
    assert cell_a1_ref(t_left, 1, 1) == "B7"
    assert cell_text(t_left, 1, 1) == "13.2"

    # col_source_offset=4 -> col 0 is E, col 1 is F, col 2 is G
    assert cell_a1_ref(t_right, 0, 0) == "E5"
    assert cell_a1_ref(t_right, 1, 2) == "G9"
    assert cell_text(t_right, 1, 2) == "18.0"
    assert cell_text(t_right, 99, 0) is None

    tables = [t_left, t_right]
    # Exact basename + case-insensitive sheet
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1.xlsx", sheet_name="fig1", cell_ref="$G$9"
    ) == ("tbl_fig1b", 1, 2)
    # Stem fallback
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1", sheet_name="FIG1", cell_ref="B7"
    ) == ("tbl_fig1a", 1, 1)
    # Row that was blank (row 6 is not in row_source_numbers) -> None
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1.xlsx", sheet_name="Fig1", cell_ref="A6"
    ) is None
    # Column between multi-fig tables (col C = 2, out of bounds for both) -> None
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1.xlsx", sheet_name="Fig1", cell_ref="C5"
    ) is None

    # Highlight & aligned pair auto-fill
    hl = make_cell_highlight(table=t_right, row_idx=1, col_idx=2, role="right", note="test")
    assert hl["table_id"] == "tbl_fig1b"
    assert hl["cell_ref"] == "G9"
    assert hl["excel_row"] == 9
    assert hl["value"] == "18.0"
    assert hl["role"] == "right"

    pair = make_aligned_pair(
        left_table=t_right,
        left_row_idx=0,
        left_col_idx=0,
        right_col_idx=1,
        third_col_idx=2,
        relation_note="5.0 + 10.0 = 15.0",
    )
    assert pair["left_cell_ref"] == "E5"
    assert pair["left_value"] == "5.0"
    assert pair["right_cell_ref"] == "F5"
    assert pair["right_value"] == "10.0"
    assert pair["third_cell_ref"] == "G5"
    assert pair["third_value"] == "15.0"

    # B2 + m1: excel_row_for must NOT guess from bbox["top"] when row_source_numbers is missing/short
    legacy_tbl = ExtractedTable(
        table_id="tbl_legacy",
        source_kind="xlsx",
        source_path=r"D:\data\legacy.xlsx",
        sheet_name="Sheet1",
        source_index=0,
        headers=["A", "B"],
        rows=[["1", "2"], ["3", "4"]],
        bbox={"top": 2, "bottom": 4, "left": 0, "right": 1},
        row_source_numbers=[],
        col_source_offset=0,
    )
    assert excel_row_for(legacy_tbl, 0) is None
    assert cell_a1_ref(legacy_tbl, 0, 0) is None
    assert excel_row_for(t_left, 99) is None


# ---------------------------------------------------------------------------
# 2. Excel (full-DOM, streaming, multi-fig) & CSV ingest coordinate tests
# ---------------------------------------------------------------------------


def test_ingest_multifig_streaming_and_csv_source_coordinates(tmp_path: Path) -> None:
    # Multi-fig side-by-side sheet
    mf_path = tmp_path / "Source_Data_MultiFig.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "SFig1"
    # Fig.1a at col A (offset 0), Fig.1b at col E (offset 4)
    ws.cell(1, 1, "Fig.1a")
    ws.cell(2, 1, "Control")
    ws.cell(2, 2, "Control")
    ws.cell(3, 1, 1.25)
    ws.cell(3, 2, 3.25)
    ws.cell(4, 1, 2.50)
    ws.cell(4, 2, 4.50)

    ws.cell(1, 5, "Fig.1b")
    ws.cell(2, 5, "Control")
    ws.cell(2, 6, "Treated")
    ws.cell(3, 5, 10.0)
    ws.cell(3, 6, 20.0)
    ws.cell(4, 5, 15.0)
    ws.cell(4, 6, 30.0)
    wb.save(mf_path)

    mf_tables = parse_xlsx(mf_path)
    assert len(mf_tables) == 2
    by_fig = {t.fig_name: t for t in mf_tables}
    assert by_fig["Fig.1a"].col_source_offset == 0
    assert by_fig["Fig.1b"].col_source_offset == 4
    for t in mf_tables:
        assert len(t.row_source_numbers) == len(t.rows)
        assert t.row_source_numbers == [2, 3, 4] or t.row_source_numbers == [3, 4]

    # Verify A1 round-trip on Fig.1b
    t_b = by_fig["Fig.1b"]
    last_row_idx = len(t_b.rows) - 1
    ref_b = cell_a1_ref(t_b, last_row_idx, 1)
    assert ref_b == f"F{t_b.row_source_numbers[last_row_idx]}"
    assert resolve_a1_to_table_coord(
        mf_tables, file_name=mf_path.name, sheet_name="SFig1", cell_ref=ref_b
    ) == (t_b.table_id, last_row_idx, 1)

    # Streaming path with banner + blank rows
    st_path = tmp_path / "Stream_Test.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Data"
    ws2.cell(1, 1, "Fig.2")
    # Rows 2, 3 blank
    ws2.cell(4, 1, "Control")
    ws2.cell(4, 2, "Control")
    ws2.cell(5, 1, 10.1)
    ws2.cell(5, 2, 12.1)
    # Row 6 blank
    ws2.cell(7, 1, 20.2)
    ws2.cell(7, 2, 22.2)
    wb2.save(st_path)

    wb_ro = openpyxl.load_workbook(st_path, read_only=True, data_only=True)
    try:
        streamed, _ = _parse_xlsx_sheet_streaming(wb_ro["Data"], str(st_path), "Data", 0)
    finally:
        wb_ro.close()
    assert len(streamed) == 1
    assert streamed[0].col_source_offset == 0
    assert streamed[0].row_source_numbers == [5, 7]
    assert len(streamed[0].row_source_numbers) == len(streamed[0].rows)

    # CSV path with banner + blank row + header + interior blank row
    csv_path = tmp_path / "data.csv"
    csv_path.write_text(
        "Fig.3\n\nControl,Control\n1.5,3.5\n\n2.5,4.5\n",
        encoding="utf-8",
    )
    csv_tables = parse_csv(csv_path)
    assert len(csv_tables) == 1
    assert csv_tables[0].col_source_offset == 0
    assert csv_tables[0].row_source_numbers == [4, 6]
    assert len(csv_tables[0].row_source_numbers) == len(csv_tables[0].rows)

    # m2: CSV with quoted multi-line field records exact physical line numbers via reader.line_num
    ml_csv_path = tmp_path / "multiline.csv"
    ml_csv_path.write_text(
        'Label,Control\n"row1 line1\nrow1 line2\nrow1 line3",10.5\nplain,20.5\n\nafter_blank,30.5\n',
        encoding="utf-8",
    )
    ml_tables = parse_csv(ml_csv_path)
    assert len(ml_tables) == 1
    assert len(ml_tables[0].rows) == 3
    # Line 1: header; Lines 2-4: quoted 3-line record (starts at 2); Line 5: plain; Line 6: blank; Line 7: after_blank
    assert ml_tables[0].row_source_numbers == [2, 5, 7]


# ---------------------------------------------------------------------------
# 3. Real openpyxl .xlsx with banner + blank rows + duplicate headers + row 120 anomaly
# ---------------------------------------------------------------------------


def test_real_xlsx_duplicate_headers_row120_anomaly_round_trip(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "Source_Data_Fig4.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Fig4a"

    # Row 1: Banner row
    ws.cell(1, 1, "Source Data Fig.4a")
    # Rows 2-3: 2 blank rows
    # Row 4: Duplicate "Control" headers across 4 columns (plus sample ID col 0)
    ws.cell(4, 1, "Sample")
    ws.cell(4, 2, "Control")
    ws.cell(4, 3, "Control")
    ws.cell(4, 4, "Control")
    ws.cell(4, 5, "Control")

    # Data rows 0..119 (Excel rows 5..124): non-numeric placeholders in Control cols
    # so numeric data in the 4 duplicate "Control" columns starts at data row_idx=120!
    for idx in range(120):
        excel_r = 5 + idx
        ws.cell(excel_r, 1, f"S{idx + 1}")
        ws.cell(excel_r, 2, "n.d.")
        ws.cell(excel_r, 3, "n.d.")
        ws.cell(excel_r, 4, "n.d.")
        ws.cell(excel_r, 5, "n.d.")

    # Insert an extra blank Excel row (row 125) right before the anomaly block!
    # Anomaly block: 12 rows starting at data row_idx = 120 -> Excel rows 126..137
    base_vals = [
        Decimal("10.17"), Decimal("14.83"), Decimal("11.42"), Decimal("19.65"),
        Decimal("13.29"), Decimal("16.54"), Decimal("12.91"), Decimal("18.08"),
        Decimal("15.36"), Decimal("21.74"), Decimal("17.12"), Decimal("20.49"),
    ]
    offset = Decimal("3.5")
    ratio = Decimal("2.5")
    for k, val in enumerate(base_vals):
        excel_r = 126 + k
        ws.cell(excel_r, 1, f"Anom_{k + 1}")
        # col_idx=1 (B): base values
        ws.cell(excel_r, 2, float(val))
        # col_idx=2 (C): exact fixed offset +3.5 from col 1
        ws.cell(excel_r, 3, float(val + offset))
        # col_idx=3 (D): exact fixed ratio x2.5 from col 1
        ws.cell(excel_r, 4, float(val * ratio))
        # col_idx=4 (E): 10/12 identical to col 1 (high_duplicate_rate, 2 rows differ)
        dup_val = val if k < 10 else (val + Decimal("7.13"))
        ws.cell(excel_r, 5, float(dup_val))

    wb.save(xlsx_path)

    tables = parse_xlsx(xlsx_path)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == ["Sample", "Control", "Control", "Control", "Control"]
    assert len(table.rows) == 132
    assert len(table.row_source_numbers) == 132
    assert table.col_source_offset == 0
    # First 120 data rows came from Excel rows 5..124; row 125 was blank;
    # data row_idx=120..131 came from Excel rows 126..137!
    assert table.row_source_numbers[0] == 5
    assert table.row_source_numbers[119] == 124
    assert table.row_source_numbers[120] == 126
    assert table.row_source_numbers[131] == 137

    doc = ParsedDoc(
        trace_id="test-row120",
        source_path=str(xlsx_path),
        text_blocks=[],
        images=[],
        metadata={},
        tables=tables,
    )
    res = TableRelationshipDetector().run(doc)
    assert res.ok

    # 1) Verify fixed_offset between col_idx=1 and col_idx=2
    fo_hits = [
        f for f in res.findings
        if f.raw.get("check") == "fixed_offset"
        and f.raw.get("left_col_idx") == 1
        and f.raw.get("right_col_idx") == 2
    ]
    assert len(fo_hits) == 1
    fo = fo_hits[0].raw
    # B1: within-table pair must NOT emit left_table/right_table (uses annotation_left_table + ids)
    assert "left_table" not in fo
    assert "right_table" not in fo
    assert fo["annotation_left_table"]
    assert fo["left_table_id"] == table.table_id
    assert fo["right_table_id"] == table.table_id
    assert fo["first_row_idx"] == 120
    assert fo["row_indices"] == list(range(120, 132))
    assert fo["total_matched_rows"] == 12
    assert len(fo["aligned_pairs"]) == 12
    # M1: findings with aligned_pairs must not duplicate cell_highlights
    assert fo["cell_highlights"] == []
    # M1: Finding.evidence JSON must remain clean (no coordinate/annotation keys leaked)
    fo_ev = json.loads(fo_hits[0].evidence)
    for forbidden in (
        "left_table_id",
        "right_table_id",
        "annotation_left_table",
        "annotation_right_table",
        "left_col_idx",
        "right_col_idx",
        "third_col_idx",
        "row_indices",
        "right_row_indices",
        "first_row_idx",
        "total_matched_rows",
        "cell_highlights",
        "aligned_pairs",
        "formula_detail",
    ):
        assert forbidden not in fo_ev
    for p in fo["aligned_pairs"]:
        lv = Decimal(table.rows[p["left_row_idx"]][p["left_col_idx"]])
        rv = Decimal(table.rows[p["right_row_idx"]][p["right_col_idx"]])
        assert rv - lv == offset
        assert p["left_excel_row"] == table.row_source_numbers[p["left_row_idx"]]
        assert p["left_cell_ref"] == f"B{table.row_source_numbers[p['left_row_idx']]}"
        assert p["right_cell_ref"] == f"C{table.row_source_numbers[p['right_row_idx']]}"
        assert resolve_a1_to_table_coord(
            tables, file_name=xlsx_path.name, sheet_name="Fig4a", cell_ref=p["left_cell_ref"]
        ) == (table.table_id, p["left_row_idx"], p["left_col_idx"])

    # 2) Verify fixed_ratio between col_idx=1 and col_idx=3
    fr_hits = [
        f for f in res.findings
        if f.raw.get("check") == "fixed_ratio"
        and f.raw.get("left_col_idx") == 1
        and f.raw.get("right_col_idx") == 3
    ]
    assert len(fr_hits) == 1
    fr = fr_hits[0].raw
    assert fr["left_table_id"] == table.table_id
    assert fr["first_row_idx"] == 120
    assert len(fr["aligned_pairs"]) == 12
    for p in fr["aligned_pairs"]:
        lv = Decimal(table.rows[p["left_row_idx"]][p["left_col_idx"]])
        rv = Decimal(table.rows[p["right_row_idx"]][p["right_col_idx"]])
        assert abs(rv / lv - ratio) < Decimal("0.001")

    # 3) Verify high_duplicate_rate between col_idx=1 and col_idx=4 records ONLY the 10 matching rows
    dup_hits = [
        f for f in res.findings
        if f.raw.get("check") == "high_duplicate_rate"
        and f.raw.get("left_col_idx") == 1
        and f.raw.get("right_col_idx") == 4
    ]
    assert len(dup_hits) == 1
    dup = dup_hits[0].raw
    assert dup["left_table_id"] == table.table_id
    assert dup["first_row_idx"] == 120
    assert dup["total_matched_rows"] == 10
    assert dup["row_indices"] == list(range(120, 130))
    assert len(dup["aligned_pairs"]) == 10
    for p in dup["aligned_pairs"]:
        lv = Decimal(table.rows[p["left_row_idx"]][p["left_col_idx"]])
        rv = Decimal(table.rows[p["right_row_idx"]][p["right_col_idx"]])
        assert lv == rv


# ---------------------------------------------------------------------------
# 4. Single-column, three-column additive, cross-table, and cap invariants
# ---------------------------------------------------------------------------


def test_single_triple_cross_table_coords_and_caps() -> None:
    # Build two large tables (80 rows) to verify caps (50 rows, 50 pairs, 60 highlights)
    # plus single-column, three-column additive, and cross-table coordinates.
    rows_a: list[list[str]] = [["note", "note", "note", "note", "note"]]  # row 0 is text!
    row_nums_a = [2]
    for i in range(70):
        a = Decimal("10.11") + Decimal((i * 11) % 23) * Decimal("0.37")
        b = Decimal("5.22") + Decimal((i * 7) % 13) * Decimal("0.19")
        c = a + b
        # Ones digit mirrors first decimal: e.g. 12.23, 13.34, ...
        d_dig = (i % 8) + 1
        mirror_txt = f"1{d_dig}.{d_dig}7"
        # Cross-table source column with fixed offset in table B
        rows_a.append([str(a), str(b), str(c), mirror_txt, str(a)])
        row_nums_a.append(3 + i)

    rows_b: list[list[str]] = [["skip", "skip"], ["skip", "skip"]]  # rows 0..1 are text!
    row_nums_b = [2, 3]
    for i in range(70):
        a = Decimal("10.11") + Decimal((i * 11) % 23) * Decimal("0.37")
        rows_b.append([str(a + Decimal("4")), str(a)])
        row_nums_b.append(5 + i)

    tbl_a = ExtractedTable(
        table_id="tbl_A",
        source_kind="xlsx",
        source_path=r"D:\paper\Source_Data_Fig1.xlsx",
        sheet_name="SheetA",
        source_index=0,
        headers=["Alpha", "Beta", "Gamma", "MirrorCol", "Shared"],
        rows=rows_a,
        row_source_numbers=row_nums_a,
        col_source_offset=0,
    )
    tbl_b = ExtractedTable(
        table_id="tbl_B",
        source_kind="xlsx",
        source_path=r"D:\paper\Source_Data_Fig2.xlsx",
        sheet_name="SheetB",
        source_index=0,
        headers=["Shifted", "Copied"],
        rows=rows_b,
        row_source_numbers=row_nums_b,
        col_source_offset=2,
    )

    doc = ParsedDoc(
        trace_id="test-all-shapes",
        source_path=r"D:\paper\manuscript.pdf",
        text_blocks=[],
        images=[],
        metadata={},
        tables=[tbl_a, tbl_b],
    )
    res = TableRelationshipDetector().run(doc)
    assert res.ok
    assert res.findings

    # Global cap & payload-hygiene invariants across EVERY finding
    forbidden_in_evidence = {
        "left_table_id",
        "right_table_id",
        "annotation_left_table",
        "annotation_right_table",
        "left_col_idx",
        "right_col_idx",
        "third_col_idx",
        "row_indices",
        "right_row_indices",
        "first_row_idx",
        "total_matched_rows",
        "cell_highlights",
        "aligned_pairs",
        "formula_detail",
    }
    for f in res.findings:
        raw = f.raw
        if "row_indices" in raw:
            assert len(raw["row_indices"]) <= MAX_ANNOTATED_ROWS
        if "right_row_indices" in raw:
            assert len(raw["right_row_indices"]) <= MAX_ANNOTATED_ROWS
        if "aligned_pairs" in raw:
            assert len(raw["aligned_pairs"]) <= MAX_ALIGNED_PAIRS
            if raw["aligned_pairs"]:
                assert raw.get("cell_highlights") == []
        if "cell_highlights" in raw:
            assert len(raw["cell_highlights"]) <= MAX_CELL_HIGHLIGHTS
        ev_obj = json.loads(f.evidence)
        assert forbidden_in_evidence.isdisjoint(ev_obj.keys())

    # Single-column ones_decimal_mirror on MirrorCol (row 0 skipped, matches start at row_idx=1)
    mirror_hits = [f for f in res.findings if f.raw.get("check") == "ones_decimal_mirror"]
    assert len(mirror_hits) == 1
    m_raw = mirror_hits[0].raw
    assert "left_table" not in m_raw
    assert "right_table" not in m_raw
    assert m_raw["annotation_left_table"]
    assert m_raw["left_table_id"] == "tbl_A"
    assert m_raw["left_col_idx"] == 3
    assert m_raw["first_row_idx"] == 1
    assert len(m_raw["row_indices"]) == MAX_ANNOTATED_ROWS
    assert m_raw["total_matched_rows"] == 70
    assert len(m_raw["cell_highlights"]) == MAX_CELL_HIGHLIGHTS == 30
    assert m_raw["cell_highlights"][0]["cell_ref"] == "D3"

    # Three-column additive check Alpha + Beta = Gamma
    add_hits = [
        f for f in res.findings
        if f.raw.get("check") == "three_column_additive_relationship"
    ]
    assert len(add_hits) >= 1
    a_raw = add_hits[0].raw
    assert "left_table" not in a_raw
    assert "right_table" not in a_raw
    assert a_raw["annotation_left_table"]
    assert a_raw["left_table_id"] == "tbl_A"
    assert a_raw["third_col_idx"] == 2
    assert a_raw["first_row_idx"] == 1
    assert len(a_raw["aligned_pairs"]) == MAX_ALIGNED_PAIRS == 25
    assert a_raw["cell_highlights"] == []
    p0 = a_raw["aligned_pairs"][0]
    assert Decimal(p0["left_value"]) + Decimal(p0["right_value"]) == Decimal(p0["third_value"])
    assert p0["third_cell_ref"] == "C3"

    # Cross-table fixed offset between tbl_A col 4 ("Shared", row 1..) and tbl_B col 0 ("Shifted", row 2..)
    ct_hits = [
        f for f in res.findings
        if f.raw.get("check") == "cross_table_fixed_offset"
        and f.raw.get("left_col_idx") == 4
        and f.raw.get("right_col_idx") == 0
    ]
    assert len(ct_hits) == 1
    ct_raw = ct_hits[0].raw
    # Cross-table checks ALREADY emitted left_table & right_table in HEAD -> preserve them!
    assert ct_raw["left_table"]
    assert ct_raw["right_table"]
    assert ct_raw["left_table_id"] == "tbl_A"
    assert ct_raw["right_table_id"] == "tbl_B"
    assert ct_raw["first_row_idx"] == 1
    assert ct_raw["right_row_indices"][0] == 2
    assert ct_raw["total_matched_rows"] == 70
    assert len(ct_raw["aligned_pairs"]) == MAX_ALIGNED_PAIRS == 25
    assert ct_raw["cell_highlights"] == []
    # Verify exact A1 refs on aligned_pairs (col_source_offset=2 on tbl_B -> col C)
    assert ct_raw["aligned_pairs"][0]["left_cell_ref"] == "E3"
    assert ct_raw["aligned_pairs"][0]["right_cell_ref"] == "C5"

    # m5: Pooled duplicate_excess highlights must prefix note with "illustrative: "
    pooled_rows: list[list[str]] = []
    pooled_nums: list[int] = []
    # Two 2-decimal columns spanning [1.00, 99.99] with many repeated interior values across columns
    base_pool = [
        "1.00", "12.34", "12.34", "23.45", "23.45", "34.56", "34.56",
        "45.67", "45.67", "56.78", "56.78", "99.99",
    ]
    for idx, v in enumerate(base_pool):
        # Slightly shuffle col 2 so it isn't a column-copy, still colliding heavily across columns
        v2 = base_pool[(idx + 1) % len(base_pool)]
        pooled_rows.append([v, v2])
        pooled_nums.append(2 + idx)
    pooled_tbl = ExtractedTable(
        table_id="tbl_pool",
        source_kind="xlsx",
        source_path=r"D:\paper\pool.xlsx",
        sheet_name="Pool",
        source_index=0,
        headers=["GroupA", "GroupB"],
        rows=pooled_rows,
        row_source_numbers=pooled_nums,
        col_source_offset=0,
    )
    pool_doc = ParsedDoc(
        trace_id="test-pooled-dup",
        source_path=r"D:\paper\manuscript.pdf",
        text_blocks=[],
        images=[],
        metadata={},
        tables=[pooled_tbl],
    )
    pool_res = TableRelationshipDetector().run(pool_doc)
    pooled_dup = [
        f for f in pool_res.findings
        if f.raw.get("check") == "duplicate_excess" and "column" not in f.raw
    ]
    assert len(pooled_dup) == 1
    assert "left_table" not in pooled_dup[0].raw
    assert pooled_dup[0].raw["annotation_left_table"]
    assert pooled_dup[0].raw["cell_highlights"]
    assert all(
        str(h.get("note") or "").startswith("illustrative: ")
        for h in pooled_dup[0].raw["cell_highlights"]
    )
