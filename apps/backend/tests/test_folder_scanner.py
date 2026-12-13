"""14-case dirty-folder benchmark, ingestion parity, safety & isolation tests
for manusift_server.folder_scanner and manusift_core.engine companion staging.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import zipfile

import openpyxl
import pytest

from manusift_server.folder_scanner import (
    ARCHIVE_EXTENSIONS,
    SUPPORTED_SOURCE_DATA_EXTENSIONS,
    FolderScanResult,
    scan_paper_folder,
)


def _build_valid_pdf_bytes(text: str = "ManuSift test manuscript", pad_bytes: int = 0) -> bytes:
    """Build a minimal, standards-compliant 1-page PDF 1.4 document parseable by PyMuPDF."""
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream_body = f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET\n"
    if pad_bytes > 0:
        stream_body += "% " + ("P" * pad_bytes) + "\n"
    stream_bytes = stream_body.encode("ascii")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def _write_pdf(path: Path, text: str = "Manuscript body", pad_bytes: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_build_valid_pdf_bytes(text=text, pad_bytes=pad_bytes))
    return path


def _write_xlsx(
    path: Path,
    *,
    sheet_name: str = "Sheet1",
    headers: list[str] | None = None,
    rows: list[list[object]] | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name
    ws.append(headers or ["Sample", "Control", "Treated"])
    for row in rows or [["S1", 10.2, 14.8], ["S2", 11.4, 15.1], ["S3", 9.8, 13.9]]:
        ws.append(row)
    wb.save(path)
    wb.close()
    return path


def _write_csv(path: Path, content: str = "Sample,Control,Treated\nS1,10.2,14.8\nS2,11.4,15.1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_zip(path: Path, members: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


# ---------------------------------------------------------------------------
# Case 1: Clean 1 PDF + 3 .xlsx/.csv files
# ---------------------------------------------------------------------------
def test_case01_clean_folder(tmp_path: Path) -> None:
    folder = tmp_path / "case01_clean"
    _write_pdf(folder / "paper.pdf", pad_bytes=4096)
    _write_xlsx(folder / "Source_Data_Fig1.xlsx")
    _write_xlsx(folder / "Source_Data_Fig2.xlsx")
    _write_csv(folder / "Source_Data_Fig3.csv")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "paper.pdf"
    assert res.primary_pdf.role_hint == "primary_manuscript"
    assert len(res.candidate_pdfs) == 1
    assert res.supplementary_pdfs == []
    assert res.total_source_data_count == 3
    assert res.effective_tabular_file_count == 3
    assert {item.name for item in res.source_data_files} == {
        "Source_Data_Fig1.xlsx",
        "Source_Data_Fig2.xlsx",
        "Source_Data_Fig3.csv",
    }
    assert res.warnings == []
    assert res.truncated is False
    payload = res.to_dict()
    assert payload["primary_pdf"]["name"] == "paper.pdf"
    assert payload["total_source_data_count"] == 3


# ---------------------------------------------------------------------------
# Case 2: Nature-style multi-PDF folder
# ---------------------------------------------------------------------------
def test_case02_nature_multi_pdf(tmp_path: Path) -> None:
    folder = tmp_path / "case02_nature"
    _write_pdf(folder / "41586_2023_Article.pdf", pad_bytes=8192)
    _write_pdf(folder / "41586_2023_MOESM1_ESM.pdf", pad_bytes=12000)
    _write_pdf(folder / "Reporting_Summary.pdf", pad_bytes=2048)
    _write_pdf(folder / "Peer_Review_File.pdf", pad_bytes=3072)
    _write_xlsx(folder / "Source_Data_Fig1.xlsx")
    _write_xlsx(folder / "Source_Data_Fig2.xlsx")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "41586_2023_Article.pdf"
    assert res.primary_pdf.role_hint == "primary_manuscript"

    by_name = {c.name: c for c in res.candidate_pdfs}
    assert by_name["41586_2023_MOESM1_ESM.pdf"].role_hint == "supplementary_pdf"
    assert by_name["Reporting_Summary.pdf"].role_hint == "admin_pdf"
    assert by_name["Peer_Review_File.pdf"].role_hint == "admin_pdf"
    assert [c.name for c in res.supplementary_pdfs] == ["41586_2023_MOESM1_ESM.pdf"]

    assert res.total_source_data_count == 2
    assert "supplementary_pdfs_detected" in res.warnings
    assert "multiple_pdfs_ambiguous" not in res.warnings


# ---------------------------------------------------------------------------
# Case 3: PLOS / general multi-PDF folder
# ---------------------------------------------------------------------------
def test_case03_plos_multi_pdf(tmp_path: Path) -> None:
    folder = tmp_path / "case03_plos"
    _write_pdf(folder / "manuscript_final.pdf", pad_bytes=6000)
    _write_pdf(folder / "S1_Appendix.pdf", pad_bytes=9000)
    _write_xlsx(folder / "S1_Table.xlsx")
    _write_csv(folder / "S2_Data.csv")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "manuscript_final.pdf"
    assert res.primary_pdf.role_hint == "primary_manuscript"
    assert [c.name for c in res.supplementary_pdfs] == ["S1_Appendix.pdf"]
    assert res.total_source_data_count == 2
    assert "supplementary_pdfs_detected" in res.warnings
    assert "multiple_pdfs_ambiguous" not in res.warnings


# ---------------------------------------------------------------------------
# Case 4: Ambiguous 2-manuscript folder
# ---------------------------------------------------------------------------
def test_case04_ambiguous_two_manuscripts(tmp_path: Path) -> None:
    folder = tmp_path / "case04_ambiguous"
    _write_pdf(folder / "paper_v1.pdf", pad_bytes=5000)
    _write_pdf(folder / "paper_v2.pdf", pad_bytes=5100)
    _write_csv(folder / "measurements.csv")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert len(res.candidate_pdfs) == 2
    assert {c.name for c in res.candidate_pdfs} == {"paper_v1.pdf", "paper_v2.pdf"}
    assert all(c.role_hint == "primary_manuscript" for c in res.candidate_pdfs)
    assert "multiple_pdfs_ambiguous" in res.warnings


# ---------------------------------------------------------------------------
# Case 5: Nested colliding basenames + end-to-end ingest_document 1:1 parity
# ---------------------------------------------------------------------------
def test_case05_nested_colliding_basenames_and_ingest_parity(tmp_path: Path) -> None:
    from manusift_core.engine import ingest_document

    folder = tmp_path / "case05_nested_collision"
    _write_pdf(folder / "main_manuscript.pdf", text="Figure 1 and Figure 2 source data", pad_bytes=2048)
    _write_xlsx(
        folder / "Source_Data" / "Fig1" / "data.xlsx",
        sheet_name="Fig1PanelA",
        headers=["Group", "WT", "KO"],
        rows=[["R1", 1.1, 2.2], ["R2", 1.3, 2.5], ["R3", 1.2, 2.4]],
    )
    _write_xlsx(
        folder / "Source_Data" / "Fig2" / "data.xlsx",
        sheet_name="Fig2PanelB",
        headers=["Dose", "Vehicle", "Drug"],
        rows=[["10uM", 50.0, 21.0], ["50uM", 49.5, 11.2], ["100uM", 51.0, 4.3]],
    )

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "main_manuscript.pdf"
    assert res.total_source_data_count == 2
    assert res.effective_tabular_file_count == 2
    assert [item.relative_path for item in res.source_data_files] == [
        "Source_Data/Fig1/data.xlsx",
        "Source_Data/Fig2/data.xlsx",
    ]

    # End-to-end parity with manusift_core.engine.ingest_document
    work_dir = tmp_path / "work"
    trace_id = "trace_collision_parity"
    doc = ingest_document(
        Path(res.primary_pdf.abs_path),
        trace_id=trace_id,
        work_dir=work_dir,
        companion_paths=[Path(item.abs_path) for item in res.source_data_files],
    )

    materials_dir = work_dir / trace_id / "inputs" / "materials"
    staged_names = sorted(p.name for p in materials_dir.iterdir() if p.is_file())
    assert staged_names == ["01__data.xlsx", "data.xlsx"]

    # Confirm 2 distinct companion tables ingested (exact 1:1 count parity)
    companion_tables = [t for t in doc.tables if t.source_kind == "xlsx" and t.source_path.endswith(".xlsx")]
    assert len(companion_tables) == 2
    assert {t.sheet_name for t in companion_tables} == {"Fig1PanelA", "Fig2PanelB"}
    assert len({t.table_id for t in companion_tables}) == 2


# ---------------------------------------------------------------------------
# Case 6: Tabular .zip vs decoy image-only .zip
# ---------------------------------------------------------------------------
def test_case06_zip_tabular_vs_decoy_images(tmp_path: Path) -> None:
    folder = tmp_path / "case06_zips"
    _write_pdf(folder / "article.pdf", pad_bytes=2048)

    sample_xlsx = tmp_path / "_tmp_inner.xlsx"
    _write_xlsx(sample_xlsx)
    xlsx_bytes = sample_xlsx.read_bytes()

    _write_zip(
        folder / "Source_Data_Bundle.zip",
        {
            "Fig1/table1.xlsx": xlsx_bytes,
            "Fig2/table2.csv": b"A,B\n1,2\n3,4\n",
            "__MACOSX/._table1.xlsx": xlsx_bytes,
            "Fig1/plot.png": b"\x89PNG\r\n\x1a\nfake",
        },
    )
    _write_zip(
        folder / "HighRes_Figures_Only.zip",
        {
            "Fig1.png": b"\x89PNG\r\n\x1a\nfake1",
            "Fig2.tif": b"II*\x00fake2",
        },
    )

    res = scan_paper_folder(folder)

    assert res.total_source_data_count == 1
    assert res.effective_tabular_file_count == 2
    item = res.source_data_files[0]
    assert item.name == "Source_Data_Bundle.zip"
    assert item.kind == "archive"
    assert item.archive_member_count == 2
    assert item.archive_members_preview == ("table1.xlsx", "table2.csv")
    assert res.ignored_summary.get("other", 0) >= 1


# ---------------------------------------------------------------------------
# Case 7: OS & Office junk filtering
# ---------------------------------------------------------------------------
def test_case07_os_and_office_junk_filtered(tmp_path: Path) -> None:
    folder = tmp_path / "case07_junk"
    _write_pdf(folder / "manuscript.pdf", pad_bytes=2048)
    _write_xlsx(folder / "Source_Data.xlsx")

    # Office temp lock file, macOS resource forks, Windows Explorer metadata, .git
    _write_xlsx(folder / "~$Source_Data.xlsx")
    _write_xlsx(folder / "__MACOSX" / "._Fig1.xlsx")
    (folder / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (folder / "Thumbs.db").write_bytes(b"thumbs")
    (folder / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (folder / ".git").mkdir(parents=True, exist_ok=True)
    (folder / ".git" / "config.json").write_text('{"core": 1}', encoding="utf-8")
    (folder / "scratch.tmp").write_text("tmp", encoding="utf-8")
    (folder / "old.bak").write_text("bak", encoding="utf-8")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "manuscript.pdf"
    assert res.total_source_data_count == 1
    assert [s.name for s in res.source_data_files] == ["Source_Data.xlsx"]
    assert res.ignored_summary.get("junk", 0) >= 7


# ---------------------------------------------------------------------------
# Case 8: Legacy .xls unsupported warning
# ---------------------------------------------------------------------------
def test_case08_legacy_xls_unsupported(tmp_path: Path) -> None:
    folder = tmp_path / "case08_legacy_xls"
    _write_pdf(folder / "paper.pdf", pad_bytes=2048)
    (folder / "Old_Excel_97_Data.xls").write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1legacy")

    res = scan_paper_folder(folder)

    assert res.total_source_data_count == 0
    assert res.ignored_summary.get("legacy_xls") == 1
    assert any(
        w.startswith("legacy_xls_unsupported") and "Old_Excel_97_Data.xls" in w
        for w in res.warnings
    )
    assert "no_source_data_found" in res.warnings


# ---------------------------------------------------------------------------
# Case 9: Corrupt / HTML fake .pdf & .csv rejected by magic-byte check
# ---------------------------------------------------------------------------
def test_case09_corrupt_html_fake_pdf_and_csv(tmp_path: Path) -> None:
    folder = tmp_path / "case09_corrupt_magic"
    _write_pdf(folder / "real_manuscript.pdf", pad_bytes=2048)
    (folder / "paywall_fake.pdf").write_text("<!DOCTYPE html><html><body>Login</body></html>", encoding="utf-8")
    (folder / "corrupt_zero.pdf").write_bytes(b"NOT_A_PDF_HEADER")
    (folder / "html_fake.csv").write_text("<!DOCTYPE html><html><body>404</body></html>", encoding="utf-8")
    (folder / "pdf_renamed.csv").write_bytes(b"%PDF-1.7\nfake")
    (folder / "corrupt.xlsx").write_bytes(b"NOT_A_ZIP_OR_XLSX")
    _write_csv(folder / "valid_table.csv")

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "real_manuscript.pdf"
    assert len(res.candidate_pdfs) == 1
    assert [s.name for s in res.source_data_files] == ["valid_table.csv"]
    assert res.ignored_summary.get("invalid_pdf") == 2
    assert res.ignored_summary.get("invalid_tabular") == 3
    assert "invalid_pdf_skipped" in res.warnings


# ---------------------------------------------------------------------------
# Case 10: Empty / 0-PDF folder
# ---------------------------------------------------------------------------
def test_case10_empty_zero_pdf_folder(tmp_path: Path) -> None:
    folder = tmp_path / "case10_empty"
    folder.mkdir(parents=True, exist_ok=True)

    res = scan_paper_folder(folder)

    assert res.primary_pdf is None
    assert res.candidate_pdfs == []
    assert res.source_data_files == []
    assert res.total_source_data_count == 0
    assert "no_pdf_found" in res.warnings
    assert "no_source_data_found" in res.warnings


# ---------------------------------------------------------------------------
# Case 11: PDF-only folder (0 Source Data)
# ---------------------------------------------------------------------------
def test_case11_pdf_only_no_source_data(tmp_path: Path) -> None:
    folder = tmp_path / "case11_pdf_only"
    _write_pdf(folder / "preprint_2026.pdf", pad_bytes=4096)

    res = scan_paper_folder(folder)

    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "preprint_2026.pdf"
    assert res.total_source_data_count == 0
    assert res.effective_tabular_file_count == 0
    assert res.warnings == ["no_source_data_found"]


# ---------------------------------------------------------------------------
# Case 12: 500+ file decoy folder — bounded max_entries & <50 ms speed
# ---------------------------------------------------------------------------
def test_case12_large_decoy_folder_speed_and_bounds(tmp_path: Path) -> None:
    # 12a: 450 decoys + 1 PDF + 2 .xlsx = 453 entries (< max_entries=500), fast < 50 ms
    folder_453 = tmp_path / "case12_453"
    folder_453.mkdir(parents=True, exist_ok=True)
    _write_pdf(folder_453 / "000_manuscript.pdf", pad_bytes=2048)
    _write_xlsx(folder_453 / "001_source_a.xlsx")
    _write_xlsx(folder_453 / "002_source_b.xlsx")
    for idx in range(225):
        (folder_453 / f"decoy_{idx:03d}.txt").write_bytes(b"decoy text\n")
        (folder_453 / f"image_{idx:03d}.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    res_453 = scan_paper_folder(folder_453, max_entries=500)
    assert res_453.primary_pdf is not None
    assert res_453.primary_pdf.name == "000_manuscript.pdf"
    assert res_453.total_source_data_count == 2
    assert res_453.truncated is False
    assert res_453.scan_ms < 50.0, f"Expected <50ms scan, got {res_453.scan_ms}ms"

    # 12b: 520 entries exceeds max_entries=500 -> sets truncated + warning + still < 50 ms
    folder_520 = tmp_path / "case12_520"
    folder_520.mkdir(parents=True, exist_ok=True)
    _write_pdf(folder_520 / "000_article.pdf", pad_bytes=2048)
    for idx in range(519):
        (folder_520 / f"decoy_{idx:04d}.txt").write_bytes(b"x")

    res_520 = scan_paper_folder(folder_520, max_entries=500)
    assert res_520.truncated is True
    assert "scan_entry_limit_reached" in res_520.warnings
    assert res_520.scan_ms < 50.0, f"Expected <50ms bounded scan, got {res_520.scan_ms}ms"


# ---------------------------------------------------------------------------
# Case 13: Non-existent path & file-instead-of-directory error handling
# ---------------------------------------------------------------------------
def test_case13_invalid_folder_paths(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        scan_paper_folder(missing)

    regular_file = _write_pdf(tmp_path / "single.pdf")
    with pytest.raises(NotADirectoryError):
        scan_paper_folder(regular_file)


# ---------------------------------------------------------------------------
# Case 14: Strict Control-Plane Isolation Check (fresh Python subprocess)
# ---------------------------------------------------------------------------
def test_case14_control_plane_heavy_module_isolation(tmp_path: Path) -> None:
    folder = tmp_path / "case14_isolation"
    _write_pdf(folder / "paper.pdf", pad_bytes=1024)
    _write_csv(folder / "data.csv")

    forbidden = [
        "pymupdf",
        "fitz",
        "cv2",
        "openpyxl",
        "numpy",
        "scipy",
        "PIL",
        "manusift_core",
    ]
    probe_code = (
        "import json, sys\n"
        "from manusift_server.folder_scanner import scan_paper_folder\n"
        f"res = scan_paper_folder({str(folder)!r})\n"
        f"forbidden = {forbidden!r}\n"
        "loaded = [m for m in forbidden if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps({'loaded': loaded, 'primary': res.primary_pdf.name if res.primary_pdf else None, 'count': res.total_source_data_count}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    out = json.loads(proc.stdout.strip())
    assert out["loaded"] == [], f"Heavy modules leaked into control plane: {out['loaded']}"
    assert out["primary"] == "paper.pdf"
    assert out["count"] == 1


# ---------------------------------------------------------------------------
# Extension Parity + Symlink/Junction Loop Safety + 14-Folder Benchmark Stats
# ---------------------------------------------------------------------------
def test_extension_parity_with_manusift_core() -> None:
    from manusift_core.ingest.xlsx import (
        ARCHIVE_EXTENSIONS as CORE_ARCHIVE_EXTENSIONS,
        SUPPORTED_EXTENSIONS as CORE_SUPPORTED_EXTENSIONS,
    )

    assert SUPPORTED_SOURCE_DATA_EXTENSIONS == CORE_SUPPORTED_EXTENSIONS
    assert ARCHIVE_EXTENSIONS == CORE_ARCHIVE_EXTENSIONS


def test_symlink_loop_protection(tmp_path: Path) -> None:
    folder = tmp_path / "symlink_loop_case"
    sub = folder / "sub"
    sub.mkdir(parents=True, exist_ok=True)
    _write_pdf(folder / "paper.pdf")
    _write_csv(sub / "data.csv")

    loop_link = sub / "loop_back"
    created = False
    try:
        os.symlink(folder, loop_link, target_is_directory=True)
        created = True
    except OSError:
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(loop_link), str(folder)],
                capture_output=True,
            )
            created = proc.returncode == 0

    if not created:
        pytest.skip("Platform does not permit directory symlinks or NTFS junctions")

    res = scan_paper_folder(folder, max_depth=3, max_entries=500)
    assert res.primary_pdf is not None
    assert res.primary_pdf.name == "paper.pdf"
    assert res.total_source_data_count == 1
    assert res.ignored_summary.get("symlink_loop", 0) >= 1


def test_dirty_folder_benchmark_accuracy_and_latency(tmp_path: Path) -> None:
    """Run all 14 dirty-folder archetypes and assert 100% Top-1 accuracy & fast p95 latency."""
    sample_xlsx_path = tmp_path / "_bench_template.xlsx"
    _write_xlsx(sample_xlsx_path)
    sample_xlsx_bytes = sample_xlsx_path.read_bytes()

    # Build 14 representative dirty-folder benchmark fixtures with expected primary PDFs
    cases: list[tuple[str, Path, str | None]] = []

    # 1. Clean folder
    f1 = tmp_path / "b01_clean"
    _write_pdf(f1 / "article.pdf", pad_bytes=4096)
    _write_xlsx(f1 / "Fig1.xlsx")
    _write_csv(f1 / "Fig2.csv")
    cases.append(("b01_clean", f1, "article.pdf"))

    # 2. Nature-style multi-PDF
    f2 = tmp_path / "b02_nature"
    _write_pdf(f2 / "41586_2023_Article.pdf", pad_bytes=8192)
    _write_pdf(f2 / "41586_2023_MOESM1_ESM.pdf", pad_bytes=12000)
    _write_pdf(f2 / "Reporting_Summary.pdf", pad_bytes=2048)
    _write_pdf(f2 / "Peer_Review_File.pdf", pad_bytes=3072)
    _write_xlsx(f2 / "Source_Data_Fig1.xlsx")
    cases.append(("b02_nature", f2, "41586_2023_Article.pdf"))

    # 3. PLOS multi-PDF
    f3 = tmp_path / "b03_plos"
    _write_pdf(f3 / "manuscript_final.pdf", pad_bytes=6000)
    _write_pdf(f3 / "S1_Appendix.pdf", pad_bytes=8000)
    _write_xlsx(f3 / "S1_Table.xlsx")
    cases.append(("b03_plos", f3, "manuscript_final.pdf"))

    # 4. Ambiguous 2-manuscript (larger/lexicographically deterministic top1)
    f4 = tmp_path / "b04_ambiguous"
    _write_pdf(f4 / "paper_v1.pdf", pad_bytes=5000)
    _write_pdf(f4 / "paper_v2.pdf", pad_bytes=5200)
    cases.append(("b04_ambiguous", f4, "paper_v2.pdf"))

    # 5. Nested colliding source data
    f5 = tmp_path / "b05_nested"
    _write_pdf(f5 / "main_text.pdf", pad_bytes=4096)
    _write_xlsx(f5 / "Source_Data" / "Fig1" / "data.xlsx")
    _write_xlsx(f5 / "Source_Data" / "Fig2" / "data.xlsx")
    cases.append(("b05_nested", f5, "main_text.pdf"))

    # 6. Tabular zip + image zip
    f6 = tmp_path / "b06_zips"
    _write_pdf(f6 / "submitted_paper.pdf", pad_bytes=4096)
    _write_zip(f6 / "data.zip", {"a.xlsx": sample_xlsx_bytes, "b.csv": b"x,y\n1,2\n"})
    _write_zip(f6 / "figs.zip", {"f1.png": b"\x89PNG\r\n\x1a\n"})
    cases.append(("b06_zips", f6, "submitted_paper.pdf"))

    # 7. OS/Office junk
    f7 = tmp_path / "b07_junk"
    _write_pdf(f7 / "revised_manuscript.pdf", pad_bytes=4096)
    _write_xlsx(f7 / "~$lock.xlsx")
    (f7 / ".DS_Store").write_bytes(b"junk")
    (f7 / "Thumbs.db").write_bytes(b"junk")
    cases.append(("b07_junk", f7, "revised_manuscript.pdf"))

    # 8. Legacy .xls
    f8 = tmp_path / "b08_legacy_xls"
    _write_pdf(f8 / "study_paper.pdf", pad_bytes=4096)
    (f8 / "legacy.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    cases.append(("b08_legacy_xls", f8, "study_paper.pdf"))

    # 9. Corrupt HTML PDF + valid PDF
    f9 = tmp_path / "b09_corrupt"
    _write_pdf(f9 / "valid_article.pdf", pad_bytes=4096)
    (f9 / "broken.pdf").write_text("<html>not a pdf</html>", encoding="utf-8")
    cases.append(("b09_corrupt", f9, "valid_article.pdf"))

    # 10. Empty folder
    f10 = tmp_path / "b10_empty"
    f10.mkdir(parents=True, exist_ok=True)
    cases.append(("b10_empty", f10, None))

    # 11. PDF-only
    f11 = tmp_path / "b11_pdf_only"
    _write_pdf(f11 / "preprint.pdf", pad_bytes=4096)
    cases.append(("b11_pdf_only", f11, "preprint.pdf"))

    # 12. 453-file decoy folder
    f12 = tmp_path / "b12_decoys"
    _write_pdf(f12 / "00_paper.pdf", pad_bytes=4096)
    _write_xlsx(f12 / "01_data.xlsx")
    _write_xlsx(f12 / "02_data.xlsx")
    for idx in range(450):
        (f12 / f"decoy_{idx:03d}.txt").write_bytes(b"d")
    cases.append(("b12_decoys", f12, "00_paper.pdf"))

    # 13. Full article vs tiny 1-page abstract (size tie-breaker)
    f13 = tmp_path / "b13_size_tiebreak"
    _write_pdf(f13 / "2026_study.pdf", pad_bytes=20000)
    _write_pdf(f13 / "2026_abstract.pdf", pad_bytes=200)
    cases.append(("b13_size_tiebreak", f13, "2026_study.pdf"))

    # 14. Nested primary PDF beats root-level admin & supplementary PDFs
    f14 = tmp_path / "b14_nested_primary_vs_root_admin"
    _write_pdf(f14 / "Cover_Letter.pdf", pad_bytes=3000)
    _write_pdf(f14 / "Supporting_Information.pdf", pad_bytes=15000)
    _write_pdf(f14 / "Manuscript" / "Final_Article.pdf", pad_bytes=8000)
    cases.append(("b14_nested_primary_vs_root_admin", f14, "Final_Article.pdf"))

    latencies_ms: list[float] = []
    hits = 0
    for name, folder, expected_primary in cases:
        res: FolderScanResult = scan_paper_folder(folder)
        latencies_ms.append(res.scan_ms)
        actual_primary = res.primary_pdf.name if res.primary_pdf is not None else None
        assert actual_primary == expected_primary, f"{name}: expected {expected_primary}, got {actual_primary}"
        hits += 1

    assert hits == 14
    median_ms = statistics.median(latencies_ms)
    p95_ms = sorted(latencies_ms)[int(0.95 * (len(latencies_ms) - 1))]
    assert median_ms < 25.0
    assert p95_ms < 50.0
