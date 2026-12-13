"""Stability, crash-fix, and giant-workbook latency-budget tests for Excel/table pipelines."""
from __future__ import annotations

import csv
import random
import time
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.styles import PatternFill

from manusift_core.contracts import ExtractedTable, ParsedDoc, TextBlock
from manusift_core.detectors.source_data_consistency import (
    MAX_SRC_NUMBERS_PER_WORKBOOK,
    SourceDataConsistencyDetector,
)
from manusift_core.detectors.table_forensics import (
    NearDuplicateRowDetector,
    TableFileMetadataDetector,
)
from manusift_core.detectors.table_stats import (
    BenfordDetector,
    DuplicateRowDetector,
    OutlierDetector,
    RoundBiasDetector,
)
from manusift_core.ingest.table_extractor import MAX_ROWS_PER_TABLE, extract_tables_from_text
from manusift_core.ingest.xlsx import (
    MAX_COLS_PER_SHEET,
    MAX_ROWS_PER_SHEET,
    MAX_SHEETS_PER_WORKBOOK,
    MAX_TOTAL_CELLS_PER_FILE,
    parse_csv,
    parse_xlsx,
)


def _make_doc(
    trace_id: str,
    *,
    tables: list[ExtractedTable] | None = None,
    text_blocks: list[TextBlock] | None = None,
) -> ParsedDoc:
    return ParsedDoc(
        trace_id=trace_id,
        source_path="",
        text_blocks=text_blocks or [],
        images=[],
        metadata={},
        tables=tables or [],
    )


def _col_letter(n: int) -> str:
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _build_giant_xlsx_zip(
    path: Path,
    *,
    n_sheets: int = 20,
    n_rows: int = 5_000,
    n_cols: int = 20,
) -> None:
    """Create a valid multi-million-cell OOXML .xlsx quickly via streaming ZIP."""
    content_types_sheets = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, n_sheets + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        f"{content_types_sheets}"
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
        'Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties '
        'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:creator>BenchmarkAuthor</dc:creator>"
        "<cp:lastModifiedBy>BenchmarkAuthor</cp:lastModifiedBy>"
        '<dcterms:created xsi:type="dcterms:W3CDTF">2025-01-10T08:00:00Z</dcterms:created>'
        '<dcterms:modified xsi:type="dcterms:W3CDTF">2025-01-10T09:00:00Z</dcterms:modified>'
        "</cp:coreProperties>"
    )
    wb_sheets = "".join(
        f'<sheet name="Fig{i}_Data" sheetId="{i}" r:id="rId{i}"/>'
        for i in range(1, n_sheets + 1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{wb_sheets}</sheets>"
        "</workbook>"
    )
    wb_rels_items = "".join(
        f'<Relationship Id="rId{i}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, n_sheets + 1)
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{wb_rels_items}"
        "</Relationships>"
    )

    last_col = _col_letter(n_cols)
    col_letters = [_col_letter(c) for c in range(1, n_cols + 1)]
    header_cells = "".join(
        f'<c r="{col_letters[c]}1" t="inlineStr"><is><t>Col_{c + 1}</t></is></c>'
        for c in range(n_cols)
    )
    header_row = f'<row r="1">{header_cells}</row>'

    # Build one reusable 5,000-row worksheet payload (20 cols -> 100,000 cells per sheet)
    row_chunks: list[str] = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_col}{n_rows + 1}"/>'
        "<sheetData>",
        header_row,
    ]
    for r in range(2, n_rows + 2):
        # Distinct numeric values per row/col so rows are unique
        cells = "".join(
            f'<c r="{col_letters[c]}{r}"><v>{r * 1.13 + c * 7.37:.3f}</v></c>'
            for c in range(n_cols)
        )
        row_chunks.append(f'<row r="{r}">{cells}</row>')
    row_chunks.append("</sheetData></worksheet>")
    sheet_xml_bytes = "".join(row_chunks).encode("utf-8")

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("docProps/core.xml", core_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        for i in range(1, n_sheets + 1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", sheet_xml_bytes)


def test_table_outlier_crash_fix_nan_inf_decimal_mixed() -> None:
    """OutlierDetector must never crash with float .numerator AttributeError on NaN/inf/Decimal/mixed."""
    rng = random.Random(7)
    rows: list[list[object]] = []
    # Mix floats, NaN, inf, -inf, Decimal, extreme scientific floats, and text strings
    for i in range(450):
        val_a: object
        val_b: object
        val_c: object
        if i % 37 == 0:
            val_a = float("nan")
            val_b = "NaN"
            val_c = Decimal("NaN")
        elif i % 41 == 0:
            val_a = float("inf")
            val_b = "-Infinity"
            val_c = Decimal("Infinity")
        elif i % 43 == 0:
            val_a = 1e200
            val_b = "1e400"
            val_c = -1e200
        elif i % 19 == 0:
            val_a = "not_a_number"
            val_b = None
            val_c = True
        else:
            val_a = rng.gauss(50.0, 10.0)
            val_b = Decimal(f"{rng.uniform(1.0, 100.0):.4f}")
            val_c = f"{rng.uniform(-50.0, 50.0):.3f}"
        rows.append([f"S{i}", val_a, val_b, val_c])

    tbl = ExtractedTable(
        table_id="outlier_edge",
        source_kind="xlsx",
        source_path="edge.xlsx",
        sheet_name="S1",
        source_index=0,
        headers=["Sample", "RawFloat", "DecimalCol", "MixedStr"],
        rows=rows,  # type: ignore[arg-type]
    )
    doc = _make_doc("outlier_crash_guard", tables=[tbl])
    res = OutlierDetector().run(doc)
    assert res.ok
    # Also verify sibling detectors in table_stats stay crash-free on the same table
    assert BenfordDetector().run(doc).ok
    assert DuplicateRowDetector().run(doc).ok


def test_table_round_bias_crash_fix_nan_inf_huge_floats() -> None:
    """RoundBiasDetector must never raise ValueError/OverflowError on NaN, inf, -inf, or 1e30."""
    # 1. Legacy small-n branch (10 <= n < 30)
    small_rows: list[list[object]] = [
        ["R0", float("nan"), "NaN"],
        ["R1", float("inf"), "Infinity"],
        ["R2", float("-inf"), "-inf"],
        ["R3", 1e30, "1e30"],
        ["R4", -1e308, "1e308"],
        ["R5", Decimal("NaN"), Decimal("12.35")],
    ] + [[f"R{i}", float(i * 1.25), f"{i * 2.15:.2f}"] for i in range(6, 22)]

    # 2. Statistical BH branch (n >= 30)
    large_rows: list[list[object]] = [
        ["L0", float("nan"), "NaN"],
        ["L1", float("inf"), "-inf"],
        ["L2", 1e30, "1e30"],
        ["L3", 1e308, "-1e308"],
    ] + [[f"L{i}", f"{10.0 + (i * 0.37):.2f}", float(100.0 + i * 0.73)] for i in range(4, 65)]

    tbl_small = ExtractedTable(
        table_id="rb_small",
        source_kind="xlsx",
        source_path="rb.xlsx",
        sheet_name="Small",
        source_index=0,
        headers=["ID", "MeasureA", "MeasureB"],
        rows=small_rows,  # type: ignore[arg-type]
    )
    tbl_large = ExtractedTable(
        table_id="rb_large",
        source_kind="xlsx",
        source_path="rb.xlsx",
        sheet_name="Large",
        source_index=1,
        headers=["ID", "MeasureA", "MeasureB"],
        rows=large_rows,  # type: ignore[arg-type]
    )
    doc = _make_doc("round_bias_crash_guard", tables=[tbl_small, tbl_large])
    res = RoundBiasDetector().run(doc)
    assert res.ok


def test_giant_workbook_ingest_and_detectors_under_budget(tmp_path: Path) -> None:
    """20 sheets x 5,000 rows x 20 cols (2,000,000 cells): ingest + 3 detectors < 4.0s total."""
    giant_xlsx = tmp_path / "Giant_Omics_Source_Data_Fig1.xlsx"
    _build_giant_xlsx_zip(giant_xlsx, n_sheets=20, n_rows=5_000, n_cols=20)

    t0 = time.perf_counter()
    tables = parse_xlsx(giant_xlsx)
    t_ingest = time.perf_counter() - t0

    assert len(tables) >= 1
    assert len(tables) <= MAX_SHEETS_PER_WORKBOOK
    total_cells = 0
    for tbl in tables:
        assert len(tbl.headers) == 20
        assert len(tbl.headers) <= MAX_COLS_PER_SHEET
        assert len(tbl.rows) <= MAX_ROWS_PER_SHEET
        assert tbl.truncation_info.get("streamed_no_highlights") is True
        assert tbl.truncation_info.get("fig_split_skipped") is True
        assert tbl.truncation_info.get("truncated_sheets") is True
        assert tbl.truncation_info.get("sheets_total") == 20
        assert tbl.truncation_info.get("sheets_parsed", 20) < 20
        total_cells += len(tbl.headers) + sum(len(r) for r in tbl.rows)
    assert total_cells <= MAX_TOTAL_CELLS_PER_FILE + MAX_COLS_PER_SHEET

    # Add a PDF table so SourceDataConsistencyDetector executes full cross-matching
    pdf_tbl = ExtractedTable(
        table_id="pdf_fig1",
        source_kind="pdf_native",
        source_path="paper.pdf",
        sheet_name="page_1",
        source_index=0,
        headers=["Metric", "Value1", "Value2", "Value3"],
        rows=[[f"M{i}", f"{(i + 2) * 1.13:.3f}", f"{(i + 2) * 1.13 + 7.37:.3f}", "999.123"] for i in range(40)],
        fig_name="Fig.1",
    )
    doc = _make_doc(
        "giant_wb_budget",
        tables=[pdf_tbl, *tables],
        text_blocks=[
            TextBlock(page=1, bbox=(0.0, 0.0, 500.0, 700.0), text="Figure 1 and Fig 2 show omics measurements.")
        ],
    )

    t1 = time.perf_counter()
    res_nd = NearDuplicateRowDetector().run(doc)
    t_nd = time.perf_counter() - t1

    t2 = time.perf_counter()
    res_meta = TableFileMetadataDetector().run(doc)
    t_meta = time.perf_counter() - t2

    t3 = time.perf_counter()
    res_sdc = SourceDataConsistencyDetector().run(doc)
    t_sdc = time.perf_counter() - t3

    total_elapsed = time.perf_counter() - t0

    assert res_nd.ok
    assert res_meta.ok
    assert res_sdc.ok
    assert (res_sdc.stats or {}).get("n_src", 0) <= MAX_SRC_NUMBERS_PER_WORKBOOK
    assert (res_sdc.stats or {}).get("source_truncated") is True
    # Any pdf_missing_in_source finding on truncated Source Data must be demoted to info (M2)
    for f in res_sdc.findings:
        if (f.raw or {}).get("kind") == "pdf_missing_in_source":
            assert f.severity == "info"
    assert total_elapsed < 4.0, (
        f"Giant workbook pipeline exceeded 4.0s budget: total={total_elapsed:.3f}s "
        f"(ingest={t_ingest:.3f}s, near_dup={t_nd:.3f}s, file_meta={t_meta:.3f}s, sdc={t_sdc:.3f}s)"
    )


def test_near_duplicate_row_true_positive_preserved_on_100_rows() -> None:
    """Raw detector-level recall check: 100-row table with 2 near-duplicate rows (1 cell diff).

    Note (m4): This verifies raw ``NearDuplicateRowDetector`` recall after the O(R)
    pigeonhole-indexing rewrite. In the full screening pipeline, ``finding_calibration``
    intentionally demotes standalone ``table_near_duplicate_row`` findings to ``info``.
    """
    rng = random.Random(2026)
    rows: list[list[str]] = []
    for i in range(99):
        rows.append(
            [
                f"Sample_{i:03d}",
                f"{rng.uniform(10.0, 90.0):.3f}",
                f"{rng.uniform(10.0, 90.0):.3f}",
                f"{rng.uniform(10.0, 90.0):.3f}",
                f"{rng.uniform(10.0, 90.0):.3f}",
                f"{rng.uniform(10.0, 90.0):.3f}",
            ]
        )
    # Copy row 42 and tweak only 1 cell (exact copy-paste + 1 cell tweak)
    tweaked = list(rows[42])
    tweaked[3] = f"{float(tweaked[3]) + 0.421:.3f}"
    rows.append(tweaked)

    tbl = ExtractedTable(
        table_id="near_dup_tp",
        source_kind="xlsx",
        source_path="tp.xlsx",
        sheet_name="Data",
        source_index=0,
        headers=["Sample", "M1", "M2", "M3", "M4", "M5"],
        rows=rows,
    )
    doc = _make_doc("near_dup_tp_test", tables=[tbl])
    res = NearDuplicateRowDetector().run(doc)
    assert res.ok
    assert len(res.findings) == 1
    assert res.findings[0].severity == "high"
    assert (res.findings[0].raw or {}).get("min_diff_cells") == 1


def test_small_workbook_preserves_highlights_metadata_and_csv_text_caps(tmp_path: Path) -> None:
    """Small workbooks preserve highlights & metadata findings; CSV & text extractors enforce caps."""
    small_xlsx = tmp_path / "Small_Highlighted.xlsx"
    wb = openpyxl.Workbook()
    wb.properties.creator = "TestAuthor"
    wb.properties.created = datetime(2035, 5, 10, 12, 0, 0)  # > save-time modified (inverted)

    ws = wb.active
    ws.title = "Visible"
    ws.append(["Sample", "ValA", "ValB"])
    ws.append(["S1", 10.25, 20.50])
    ws.append(["S2", 15.75, 30.00])
    ws["B2"].fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
    ws.row_dimensions[3].hidden = True
    ws.column_dimensions["C"].hidden = True

    hidden_ws = wb.create_sheet("SecretRaw")
    hidden_ws.sheet_state = "veryHidden"
    hidden_ws.append(["HiddenX", "HiddenY"])
    hidden_ws.append([1.23, 4.56])
    wb.save(small_xlsx)
    wb.close()

    tables = parse_xlsx(small_xlsx)
    assert len(tables) >= 1
    vis_tbl = next(t for t in tables if t.sheet_name == "Visible")
    assert len(vis_tbl.headers) == 3
    assert len(vis_tbl.highlighted_cells) >= 1
    assert vis_tbl.highlighted_cells[0]["fill"] == "FFFF00"
    assert vis_tbl.truncation_info == {}

    meta_res = TableFileMetadataDetector().run(_make_doc("small_meta", tables=tables))
    assert meta_res.ok
    checks = {(f.raw or {}).get("check") for f in meta_res.findings}
    assert "timestamp_inversion" in checks
    assert "hidden_worksheet" in checks
    assert "hidden_rows_or_columns" in checks

    # Large CSV cap check
    big_csv = tmp_path / "big.csv"
    with big_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([f"C{c}" for c in range(80)])
        for r in range(3_000):
            writer.writerow([f"{r}.{c}" for c in range(80)])
    t_csv0 = time.perf_counter()
    csv_tables = parse_csv(big_csv)
    assert time.perf_counter() - t_csv0 < 1.5
    assert len(csv_tables) == 1
    assert len(csv_tables[0].headers) == MAX_COLS_PER_SHEET
    assert len(csv_tables[0].rows) <= MAX_ROWS_PER_SHEET
    assert csv_tables[0].truncation_info.get("truncated_rows") is True
    assert csv_tables[0].truncation_info.get("truncated_cols") is True
    assert (
        len(csv_tables[0].headers) + sum(len(r) for r in csv_tables[0].rows)
        <= MAX_TOTAL_CELLS_PER_FILE + MAX_COLS_PER_SHEET
    )

    # table_extractor cap check
    huge_blocks = [
        TextBlock(page=1, bbox=(0.0, 0.0, 500.0, 700.0), text="Group A had n = 12, mean = 4.25, p = 0.03. " * 2_500)
    ]
    extracted = extract_tables_from_text(huge_blocks, source_path="huge.pdf")
    assert len(extracted) == 1
    assert len(extracted[0].rows) <= MAX_ROWS_PER_TABLE
    assert extracted[0].truncation_info.get("truncated_rows") is True


def test_b1_streaming_and_fulldom_preserve_columns_behind_title_banner(tmp_path: Path) -> None:
    """R1/B1 regression: >50k-cell streaming xlsx with single-cell A1 banner keeps all 20 columns."""
    banner = "Source data for Fig. 2a"
    n_cols = 20

    # 1. Large workbook (>50k cells -> streaming mode) with A1 title banner + row 2 headers
    large_xlsx = tmp_path / "Large_Banner_Data.xlsx"
    n_rows = 3_000  # 3,002 x 20 = 60,040 cells > MAX_FULL_DOM_CELLS (50,000)
    last_col = _col_letter(n_cols)
    col_letters = [_col_letter(c) for c in range(1, n_cols + 1)]
    header_cells = "".join(
        f'<c r="{col_letters[c]}2" t="inlineStr"><is><t>H_{c + 1}</t></is></c>'
        for c in range(n_cols)
    )
    row_chunks = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_col}{n_rows + 2}"/>'
        "<sheetData>",
        f'<row r="1"><c r="A1" t="inlineStr"><is><t>{banner}</t></is></c></row>',
        f'<row r="2">{header_cells}</row>',
    ]
    for r in range(3, n_rows + 3):
        cells = f'<c r="A{r}" t="inlineStr"><is><t>S{r - 2}</t></is></c>' + "".join(
            f'<c r="{col_letters[c]}{r}"><v>{r * 0.5 + c:.2f}</v></c>'
            for c in range(1, n_cols)
        )
        row_chunks.append(f'<row r="{r}">{cells}</row>')
    row_chunks.append("</sheetData></worksheet>")

    with zipfile.ZipFile(large_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Panel2a" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", "".join(row_chunks).encode("utf-8"))

    streamed_tables = parse_xlsx(large_xlsx)
    assert len(streamed_tables) == 1
    st = streamed_tables[0]
    assert len(st.headers) == 20
    assert st.headers[0] == "H_1" and st.headers[-1] == "H_20"
    assert sorted({len(r) for r in st.rows}) == [20]
    assert len(st.rows) == MAX_ROWS_PER_SHEET
    assert st.fig_name == banner
    assert st.truncation_info.get("streamed_no_highlights") is True
    assert st.truncation_info.get("fig_split_skipped") is True
    assert st.truncation_info.get("truncated_rows") is True

    # 2. Small workbook (full-DOM mode) with identical banner layout behaves consistently
    small_xlsx = tmp_path / "Small_Banner_Data.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Panel2a"
    ws.cell(1, 1, banner)
    for c in range(1, n_cols + 1):
        ws.cell(2, c, f"H_{c}")
    for r in range(3, 43):
        ws.cell(r, 1, f"S{r - 2}")
        for c in range(2, n_cols + 1):
            ws.cell(r, c, round(r * 0.5 + c, 2))
    ws.cell(3, 2).fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
    wb.save(small_xlsx)
    wb.close()

    small_tables = parse_xlsx(small_xlsx)
    assert len(small_tables) == 1
    sm = small_tables[0]
    assert len(sm.headers) == 20
    assert sorted({len(r) for r in sm.rows}) == [20]
    assert len(sm.rows) == 40
    assert sm.fig_name == banner
    assert len(sm.highlighted_cells) == 1
    assert sm.truncation_info == {}


def test_m2_source_data_consistency_demotes_missing_when_truncated() -> None:
    """M2 regression: truncated companion Source Data demotes pdf_missing_in_source to info."""
    pdf_tbl = ExtractedTable(
        table_id="pdf_t1",
        source_kind="pdf_native",
        source_path="paper.pdf",
        sheet_name="page_1",
        source_index=0,
        headers=["Item", "V1", "V2"],
        rows=[[f"I{i}", f"{100.0 + i:.2f}", f"{200.0 + i:.2f}"] for i in range(15)],
    )
    src_untruncated = ExtractedTable(
        table_id="src_full",
        source_kind="xlsx",
        source_path="full.xlsx",
        sheet_name="S1",
        source_index=0,
        headers=["Item", "V1", "V2"],
        rows=[[f"X{i}", f"{500.0 + i:.2f}", f"{600.0 + i:.2f}"] for i in range(15)],
        truncation_info={},
    )
    src_truncated = ExtractedTable(
        table_id="src_trunc",
        source_kind="xlsx",
        source_path="trunc.xlsx",
        sheet_name="S1",
        source_index=0,
        headers=["Item", "V1", "V2"],
        rows=[[f"X{i}", f"{500.0 + i:.2f}", f"{600.0 + i:.2f}"] for i in range(15)],
        truncation_info={"truncated_rows": True, "streamed_no_highlights": True},
    )

    res_full = SourceDataConsistencyDetector().run(_make_doc("m2_full", tables=[pdf_tbl, src_untruncated]))
    miss_full = [f for f in res_full.findings if (f.raw or {}).get("kind") == "pdf_missing_in_source"]
    assert len(miss_full) == 1
    assert miss_full[0].severity == "medium"
    assert (miss_full[0].raw or {}).get("source_truncated") is False

    res_trunc = SourceDataConsistencyDetector().run(_make_doc("m2_trunc", tables=[pdf_tbl, src_truncated]))
    miss_trunc = [f for f in res_trunc.findings if (f.raw or {}).get("kind") == "pdf_missing_in_source"]
    assert len(miss_trunc) == 1
    assert miss_trunc[0].severity == "info"
    assert (miss_trunc[0].raw or {}).get("source_truncated") is True


def test_m3_csv_encoding_fallback_latin1_and_gbk(tmp_path: Path) -> None:
    """m3 regression: Latin-1/cp1252 and GBK CSV files parse cleanly without UnicodeDecodeError."""
    latin1_csv = tmp_path / "latin1_data.csv"
    latin1_csv.write_bytes(
        "Sample,Concentration (µg/mL),Mean ± SD\nCafé,12.5,0.4\nNaïve,14.2,0.5\n".encode("latin-1")
    )
    t_lat = parse_csv(latin1_csv)
    assert len(t_lat) == 1
    assert t_lat[0].headers == ["Sample", "Concentration (µg/mL)", "Mean ± SD"]
    assert t_lat[0].rows[0][0] == "Café"
    assert t_lat[0].rows[1][0] == "Naïve"

    gbk_csv = tmp_path / "gbk_data.csv"
    gbk_csv.write_bytes(
        "样本,均值,标准差\n对照组,12.34,1.56\n实验组,15.67,2.01\n".encode("gbk")
    )
    t_gbk = parse_csv(gbk_csv)
    assert len(t_gbk) == 1
    assert t_gbk[0].headers == ["样本", "均值", "标准差"]
    assert t_gbk[0].rows[0] == ["对照组", "12.34", "1.56"]
    assert t_gbk[0].rows[1] == ["实验组", "15.67", "2.01"]


def test_r2_m2_blank_separator_rows_still_flag_truncated_rows(tmp_path: Path) -> None:
    """R2-M2/P2 regression: 60 blocks x 50 rows with blank separators must set truncated_rows=True."""
    # 1. Full-DOM path (~9,180 cells < 50k): 60 blocks x (50 data rows + 1 blank row) = 3,061 raw rows
    fd_xlsx = tmp_path / "BlankBlocks_FullDOM.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Blocks"
    ws.append(["Sample", "ValA", "ValB"])
    r_idx = 2
    for blk in range(60):
        for k in range(50):
            ws.cell(r_idx, 1, f"B{blk}_S{k}")
            ws.cell(r_idx, 2, float(blk * 100 + k))
            ws.cell(r_idx, 3, float(k) * 0.5)
            r_idx += 1
        # Blank separator row between blocks (>12 blanks inside the 2,012-row scan window)
        r_idx += 1
    wb.save(fd_xlsx)
    wb.close()

    fd_tables = parse_xlsx(fd_xlsx)
    assert len(fd_tables) == 1
    assert len(fd_tables[0].rows) < MAX_ROWS_PER_SHEET
    assert fd_tables[0].truncation_info.get("truncated_rows") is True

    # 2. Streaming path (>50k cells): 60 blocks x 50 rows x 20 cols with blank separator rows
    st_xlsx = tmp_path / "BlankBlocks_Streaming.xlsx"
    n_cols = 20
    col_letters = [_col_letter(c) for c in range(1, n_cols + 1)]
    last_col = col_letters[-1]
    total_raw_rows = 1 + 60 * 51
    row_chunks = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_col}{total_raw_rows}"/>'
        "<sheetData>",
        "<row r=\"1\">"
        + "".join(f'<c r="{col_letters[c]}1" t="inlineStr"><is><t>C{c + 1}</t></is></c>' for c in range(n_cols))
        + "</row>",
    ]
    cur_r = 2
    for blk in range(60):
        for k in range(50):
            cells = "".join(
                f'<c r="{col_letters[c]}{cur_r}"><v>{blk + k + c * 0.1:.2f}</v></c>'
                for c in range(n_cols)
            )
            row_chunks.append(f'<row r="{cur_r}">{cells}</row>')
            cur_r += 1
        # Explicit blank separator row
        row_chunks.append(f'<row r="{cur_r}"/>')
        cur_r += 1
    row_chunks.append("</sheetData></worksheet>")

    with zipfile.ZipFile(st_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Blocks" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", "".join(row_chunks).encode("utf-8"))

    st_tables = parse_xlsx(st_xlsx)
    assert len(st_tables) == 1
    assert len(st_tables[0].rows) < MAX_ROWS_PER_SHEET
    assert st_tables[0].truncation_info.get("streamed_no_highlights") is True
    assert st_tables[0].truncation_info.get("truncated_rows") is True


def test_r2_m1_banner_above_headerless_numeric_data_preserves_all_rows(tmp_path: Path) -> None:
    """R2-m1/P1 regression: single-cell banner directly above numeric rows must keep all 12 data rows."""
    # 1. Full-DOM path
    p_small = tmp_path / "Headerless_Numeric_Small.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.cell(1, 1, "Fig 1")
    for idx in range(12):
        ws.cell(idx + 2, 1, round(3.71 + idx * 0.1, 2))
        ws.cell(idx + 2, 2, round(4.02 + idx * 0.1, 2))
        ws.cell(idx + 2, 3, round(4.33 + idx * 0.1, 2))
    wb.save(p_small)
    wb.close()

    t_small = parse_xlsx(p_small)
    assert len(t_small) == 1
    assert t_small[0].fig_name == "Fig 1"
    assert t_small[0].headers == ["col_1", "col_2", "col_3"]
    assert len(t_small[0].rows) == 12
    assert t_small[0].rows[0] == ["3.71", "4.02", "4.33"]

    # 2. Streaming path (sheet 1 has banner + 12 numeric rows; sheet 2 pushes workbook >50k cells)
    p_stream = tmp_path / "Headerless_Numeric_Stream.xlsx"
    sheet1_rows = ['<row r="1"><c r="A1" t="inlineStr"><is><t>Fig 1</t></is></c></row>']
    for idx in range(12):
        r = idx + 2
        sheet1_rows.append(
            f'<row r="{r}">'
            f'<c r="A{r}"><v>{3.71 + idx * 0.1:.2f}</v></c>'
            f'<c r="B{r}"><v>{4.02 + idx * 0.1:.2f}</v></c>'
            f'<c r="C{r}"><v>{4.33 + idx * 0.1:.2f}</v></c>'
            "</row>"
        )
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="A1:C13"/><sheetData>'
        + "".join(sheet1_rows)
        + "</sheetData></worksheet>"
    )
    # Sheet 2 declares >50k cells so _should_use_read_only_xlsx triggers streaming mode
    sheet2_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="A1:Z2500"/><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>X</t></is></c><c r="B1" t="inlineStr"><is><t>Y</t></is></c></row>'
        '<row r="2"><c r="A2"><v>1.0</v></c><c r="B2"><v>2.0</v></c></row>'
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(p_stream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="NumPanel" sheetId="1" r:id="rId1"/>'
            '<sheet name="BigSheet" sheetId="2" r:id="rId2"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet2.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet2.xml", sheet2_xml.encode("utf-8"))

    t_stream = parse_xlsx(p_stream)
    num_tbl = next(t for t in t_stream if t.sheet_name == "NumPanel")
    assert num_tbl.truncation_info.get("streamed_no_highlights") is True
    assert num_tbl.fig_name == "Fig 1"
    assert num_tbl.headers == ["col_1", "col_2", "col_3"]
    assert len(num_tbl.rows) == 12
    assert num_tbl.rows[0] == ["3.71", "4.02", "4.33"]


def test_r2_m1_near_duplicate_row_exposes_truncation_stats() -> None:
    """R2-M1 regression: NearDuplicateRowDetector exposes rows_capped when >600 unique rows."""
    rows_800 = [
        [f"S{i}", f"{i * 1.1:.2f}", f"{i * 2.2:.2f}", f"{i * 3.3:.2f}", f"{i * 4.4:.2f}", f"{i * 5.5:.2f}"]
        for i in range(800)
    ]
    tbl_big = ExtractedTable(
        table_id="nd_800",
        source_kind="xlsx",
        source_path="big.xlsx",
        sheet_name="S1",
        source_index=0,
        headers=["Sample", "M1", "M2", "M3", "M4", "M5"],
        rows=rows_800,
    )
    res_big = NearDuplicateRowDetector().run(_make_doc("nd_stats_big", tables=[tbl_big]))
    assert res_big.ok
    assert (res_big.stats or {}).get("rows_capped") == 200
    assert (res_big.stats or {}).get("tables_row_capped") == 1

    tbl_small = ExtractedTable(
        table_id="nd_50",
        source_kind="xlsx",
        source_path="small.xlsx",
        sheet_name="S1",
        source_index=0,
        headers=["Sample", "M1", "M2", "M3", "M4", "M5"],
        rows=rows_800[:50],
    )
    res_small = NearDuplicateRowDetector().run(_make_doc("nd_stats_small", tables=[tbl_small]))
    assert res_small.ok
    assert not (res_small.stats or {}).get("rows_capped")
    assert not (res_small.stats or {}).get("budget_exceeded")


def test_r3_m1_empty_formatted_cell_at_row_5000_not_truncated(tmp_path: Path) -> None:
    """R3-m1/Q1 regression: empty formatted cell at row 5,000 must not falsely flag truncated_rows."""
    from manusift_core.contracts import ExtractedImage
    from manusift_core.postprocess import compute_evidence_coverage

    # 1. Full-DOM path (5,000 x 3 = 15,000 <= 50,000): 1,500 data rows + empty fill cell at A5000
    fd_xlsx = tmp_path / "FormattedTail_FullDOM.xlsx"
    wb_fd = openpyxl.Workbook()
    ws_fd = wb_fd.active
    assert ws_fd is not None
    ws_fd.title = "Data"
    ws_fd.append(["Sample", "ValA", "ValB"])
    for i in range(1_500):
        ws_fd.append([f"S{i}", float(i) * 1.1, float(i) * 2.2])
    ws_fd["A5000"].fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
    wb_fd.save(fd_xlsx)
    wb_fd.close()

    fd_tables = parse_xlsx(fd_xlsx)
    assert len(fd_tables) == 1
    assert len(fd_tables[0].rows) == 1_500
    assert not fd_tables[0].truncation_info.get("streamed_no_highlights")
    assert not fd_tables[0].truncation_info.get("truncated_rows")
    assert not fd_tables[0].truncation_info.get("rows_beyond_window_unverified")

    # 2. Streaming path (5,000 x 12 = 60,000 > 50,000): 1,500 data rows + empty fill cell at A5000
    st_xlsx = tmp_path / "FormattedTail_Streaming.xlsx"
    wb_st = openpyxl.Workbook()
    ws_st = wb_st.active
    assert ws_st is not None
    ws_st.title = "Data"
    ws_st.append([f"C{c}" for c in range(12)])
    for i in range(1_500):
        ws_st.append([f"S{i}"] + [round(i * 0.5 + c, 2) for c in range(1, 12)])
    ws_st["A5000"].fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
    wb_st.save(st_xlsx)
    wb_st.close()

    st_tables = parse_xlsx(st_xlsx)
    assert len(st_tables) == 1
    assert len(st_tables[0].rows) == 1_500
    assert st_tables[0].truncation_info.get("streamed_no_highlights") is True
    assert not st_tables[0].truncation_info.get("truncated_rows")
    assert not st_tables[0].truncation_info.get("rows_beyond_window_unverified")

    # 3. Empty formatted cell beyond lookahead cap (row 10,000 > 2,012 + 5,000):
    #    records diagnostic rows_beyond_window_unverified without falsely setting truncated_rows
    #    and without downgrading sufficient_for_screening.
    far_xlsx = tmp_path / "FormattedTail_BeyondLookahead.xlsx"
    wb_far = openpyxl.Workbook()
    ws_far = wb_far.active
    assert ws_far is not None
    ws_far.title = "Data"
    ws_far.append(["Sample", "ValA", "ValB"])
    for i in range(1_500):
        ws_far.append([f"S{i}", float(i), float(i) * 0.5])
    ws_far["A10000"].fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
    wb_far.save(far_xlsx)
    wb_far.close()

    far_tables = parse_xlsx(far_xlsx)
    assert len(far_tables) == 1
    assert len(far_tables[0].rows) == 1_500
    assert not far_tables[0].truncation_info.get("truncated_rows")
    assert far_tables[0].truncation_info.get("rows_beyond_window_unverified") is True

    doc_far = ParsedDoc(
        trace_id="q1_far_tail",
        source_path="",
        text_blocks=[TextBlock(page=0, bbox=(0.0, 0.0, 500.0, 700.0), text="Quantitative experimental results. " * 40)],
        images=[ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=180, height=180, bytes_size=4096)],
        metadata={},
        tables=far_tables,
    )
    cov_far = compute_evidence_coverage(doc_far, [], verdict="clean", offline_mode=True)
    assert cov_far.sufficiency_status == "sufficient_for_screening"
    assert cov_far.clearance_withheld is False
