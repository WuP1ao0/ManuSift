"""Path-safety hardening, CAS recovery, AST guardrails, and control-plane isolation tests."""
from __future__ import annotations

import argparse
import ast
import asyncio
import io
import json
import os
import pickle
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import openpyxl
import pytest

from manusift_server.app import create_app
from manusift_server.cas import CasStore
from manusift_server.contracts import ScreenRequest, ScreenResult
from manusift_server.folder_scanner import scan_paper_folder
from manusift_server.jobs_db import JobStore
from manusift_server.path_utils import (
    existing_dir_path,
    existing_file_path,
    format_worker_stderr_tail,
)
from manusift_server.worker_manager import WorkerManager

SERVER_SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "manusift_server"

HEAVY_FORBIDDEN_ALL: tuple[str, ...] = (
    "manusift_core",
    "cv2",
    "scipy",
    "skimage",
    "pymupdf",
    "fitz",
    "torch",
    "easyocr",
    "openpyxl",
    "pdfplumber",
    "pikepdf",
    "PIL",
    "numpy",
)


# ---------------------------------------------------------------------------
# Helpers for synthetic PDF / PNG / XLSX fixtures
# ---------------------------------------------------------------------------
def _make_png_bytes(width: int, height: int, *, gradient: bool = True) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (width, height), (20, 40, 60))
    if gradient:
        px = im.load()
        assert px is not None
        for y in range(height):
            for x in range(width):
                px[x, y] = ((x * 3 + y * 5) % 256, (x * 7) % 256, (y * 11) % 256)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _build_pdf_with_tiny_and_normal_images(pdf_path: Path) -> Path:
    import pymupdf

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (50, 72),
        "Synthetic Manuscript Title\n"
        "Abstract: Sample cohort n = 12, mean = 4.25, t(22) = 2.15, p = 0.043.\n"
        "Data availability: Source data are provided with this paper.",
        fontsize=11,
    )
    # 1. Tiny 8x8 decorative icon (<16px) -> ingest/pdf.py emits image_path=None
    tiny_png = _make_png_bytes(8, 8, gradient=False)
    page.insert_image(pymupdf.Rect(50, 140, 66, 156), stream=tiny_png)

    # 2. Normal 80x80 textured figure (>=64px) -> ingest/pdf.py extracts PNG file
    normal_png = _make_png_bytes(80, 80, gradient=True)
    page.insert_image(pymupdf.Rect(50, 180, 210, 340), stream=normal_png)

    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _write_xlsx(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Fig1"
    ws.append(["Sample", "Control", "Treated"])
    ws.append(["S1", 1.1, 2.3])
    ws.append(["S2", 1.4, 2.7])
    wb.save(path)
    wb.close()
    return path


# ---------------------------------------------------------------------------
# 1. Unit tests for path_utils + CasStore + JobStore defensive helpers
# ---------------------------------------------------------------------------
def test_existing_file_path_rejects_invalid_and_accepts_regular_files(tmp_path: Path) -> None:
    real_file = tmp_path / "sample.png"
    real_file.write_bytes(b"\x89PNG\r\n\x1a\n")
    sub_dir = tmp_path / "subdir"
    sub_dir.mkdir()
    missing = tmp_path / "missing.png"

    # Invalid / empty / dot / directory / missing / null-byte inputs -> None
    for bad in (
        None,
        "",
        "   ",
        "\t\n",
        ".",
        " . ",
        "..",
        " .. ",
        "./",
        "../",
        "C:",
        "C:.",
        "D:..",
        "C:relative.txt",
        Path(""),
        Path("."),
        Path(".."),
        Path("   "),
        Path("C:"),
        Path("C:."),
        sub_dir,
        str(sub_dir),
        missing,
        str(missing),
        "bad\x00path.png",
        str(real_file) + "\x00",
    ):
        assert existing_file_path(bad) is None, f"Expected None for {bad!r}"

    # Valid regular file (Path, str, padded str) -> Path
    assert existing_file_path(real_file) == real_file
    assert existing_file_path(str(real_file)) == real_file
    assert existing_file_path(f"  {real_file}  ") == real_file

    # Symlink to file and broken symlink (skip symlink portion if OS forbids creating symlinks)
    file_link = tmp_path / "link_to_file.png"
    broken_link = tmp_path / "broken_link.png"
    try:
        os.symlink(real_file, file_link)
        os.symlink(missing, broken_link)
    except OSError:
        pass
    else:
        assert existing_file_path(file_link) == file_link
        assert existing_file_path(broken_link) is None


def test_existing_dir_path_rejects_invalid_and_accepts_directories(tmp_path: Path) -> None:
    real_file = tmp_path / "not_a_dir.txt"
    real_file.write_text("hi", encoding="utf-8")
    sub_dir = tmp_path / "real_dir"
    sub_dir.mkdir()
    missing_dir = tmp_path / "missing_dir"

    for bad in (
        None,
        "",
        "   ",
        ".",
        " . ",
        "..",
        " .. ",
        "./",
        "../",
        "C:",
        "C:.",
        "D:..",
        "C:relative_dir",
        Path(""),
        Path("."),
        Path(".."),
        Path("C:"),
        Path("C:."),
        real_file,
        str(real_file),
        missing_dir,
        str(missing_dir),
        "bad\x00dir",
    ):
        assert existing_dir_path(bad) is None, f"Expected None for {bad!r}"

    assert existing_dir_path(sub_dir) == sub_dir
    assert existing_dir_path(str(sub_dir)) == sub_dir
    assert existing_dir_path(f"  {sub_dir}  ") == sub_dir

    dir_link = tmp_path / "link_to_dir"
    try:
        os.symlink(sub_dir, dir_link, target_is_directory=True)
    except OSError:
        pass
    else:
        assert existing_dir_path(dir_link) == dir_link


def test_format_worker_stderr_tail_line_boundaries_and_edge_cases() -> None:
    assert format_worker_stderr_tail(b"") == ""
    assert format_worker_stderr_tail(b"   \r\n\t  ") == ""
    assert format_worker_stderr_tail(b"hello\r\nworld\r\n") == "hello\nworld"
    assert format_worker_stderr_tail(b"a\rb\rc\r") == "a\nb\nc"

    # Multi-line Python traceback: must slice on a clean line boundary (never mid-word)
    tb = (
        "Traceback (most recent call last):\r\n"
        '  File "C:\\Users\\tester\\very_long_prefix_path_01\\module.py", line 10, in outer\r\n'
        "    inner()\r\n"
        '  File "C:\\Users\\tester\\apps\\backend\\src\\manusift_server\\worker_entry.py", line 172, in _ingest\r\n'
        "    ip.read_bytes(),\r\n"
        "PermissionError: [Errno 13] Permission denied: '.'\r\n"
    ).encode("utf-8")

    sliced = format_worker_stderr_tail(tb, max_chars=180)
    assert len(sliced) <= 180
    assert "\r" not in sliced
    assert sliced.endswith("PermissionError: [Errno 13] Permission denied: '.'")
    first_line = sliced.split("\n")[0]
    expected_lines = tb.decode("utf-8").replace("\r\n", "\n").rstrip().split("\n")
    assert first_line in expected_lines, f"Sliced mid-line: {first_line!r}"

    # Single giant final line exceeding max_chars -> head-sliced with "..." preserving ExcType prefix
    mega = ("PermissionError: [Errno 13] " + ("X" * 500) + "_END_MARKER").encode("utf-8")
    tail_mega = format_worker_stderr_tail(mega, max_chars=50)
    assert len(tail_mega) == 50
    assert tail_mega.startswith("PermissionError: [Errno 13] ")
    assert tail_mega.endswith("...")

    # Tiny max_chars <= 3 still obeys max_chars cleanly
    assert len(format_worker_stderr_tail(mega, max_chars=3)) == 3

    # Trailing non-traceback chatter pushing exception line out of tail window ->
    # anchor kept window to traceback ending at that exception line + omitted trailing note
    chatter = "\n".join(f"MuPDF cleanup warning #{i}: ignoring xref stream" for i in range(40))
    tb_with_chatter = (
        "Traceback (most recent call last):\n"
        '  File "worker_entry.py", line 172, in _ingest_or_load_cas\n'
        "    ip.read_bytes(),\n"
        "PermissionError: [Errno 13] Permission denied: '.'\n"
        + chatter
        + "\n"
    ).encode("utf-8")
    anchored = format_worker_stderr_tail(tb_with_chatter, max_chars=240)
    assert len(anchored) <= 240
    assert "PermissionError: [Errno 13] Permission denied: '.'" in anchored
    assert "40 trailing lines omitted" in anchored


def test_folder_scanner_rejects_non_concrete_paths_and_api_returns_400(tmp_path: Path) -> None:
    for bad in ("", "   ", ".", "..", "./", ".\\", "C:", "C:.", "D:..", Path(""), Path("."), Path("..")):
        with pytest.raises(ValueError, match="folder_path must be a concrete directory path"):
            scan_paper_folder(bad)

    # Existing FileNotFoundError and NotADirectoryError contracts remain intact
    with pytest.raises(FileNotFoundError):
        scan_paper_folder(tmp_path / "does_not_exist")
    single_file = tmp_path / "a.pdf"
    single_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    with pytest.raises(NotADirectoryError):
        scan_paper_folder(single_file)

    # HTTP 400 at POST /api/v1/folders/scan for "." and "C:"
    app = create_app(workspace_root=tmp_path / "ws", auth_token="")
    try:
        with TestClient(app) as client:
            for raw in (".", "..", "C:", "C:."):
                resp = client.post("/api/v1/folders/scan", json={"folder_path": raw})
                assert resp.status_code == 400, f"Expected HTTP 400 for {raw!r}, got {resp.status_code}: {resp.text}"
    finally:
        app.state.phash_index.close()
        app.state.jobs_db.close()


def test_path_utils_fresh_subprocess_parity_with_core(tmp_path: Path) -> None:
    real_file = tmp_path / "sample.pdf"
    real_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    real_dir = tmp_path / "folder"
    real_dir.mkdir()
    missing = tmp_path / "missing.pdf"

    probe_code = (
        "import json\n"
        "from pathlib import Path\n"
        "import manusift_server.path_utils as srv\n"
        "import manusift_core.path_utils as core\n"
        f"rf = Path({str(real_file)!r})\n"
        f"rd = Path({str(real_dir)!r})\n"
        f"ms = Path({str(missing)!r})\n"
        "cases = [None, '', '   ', '.', '..', './', '../', 'C:', 'C:.', 'D:..', "
        "Path(''), Path('.'), Path('..'), Path('C:'), Path('C:.'), "
        "rf, str(rf), f'  {rf}  ', rd, str(rd), f'  {rd}  ', ms, str(ms), 'bad\\x00name']\n"
        "diffs = []\n"
        "for c in cases:\n"
        "    sf, cf = srv.existing_file_path(c), core.existing_file_path(c)\n"
        "    sd, cd = srv.existing_dir_path(c), core.existing_dir_path(c)\n"
        "    if sf != cf:\n"
        "        diffs.append(('file', repr(c), repr(sf), repr(cf)))\n"
        "    if sd != cd:\n"
        "        diffs.append(('dir', repr(c), repr(sd), repr(cd)))\n"
        "print(json.dumps({'diffs': diffs}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    out = json.loads(proc.stdout.strip())
    assert out["diffs"] == [], f"Parity mismatch between server and core path_utils: {out['diffs']}"


def test_jobs_db_get_result_path_and_cas_compute_doc_hash_guardrails(tmp_path: Path) -> None:
    db = JobStore(tmp_path / "jobs.db")
    try:
        db.create(
            job_id="job_blank_path",
            doc_hash="abc12345",
            pdf_path=str(tmp_path / "p.pdf"),
            companion_paths=[],
            tier="fast",
            result_path=tmp_path / "placeholder.json",
        )
        # Force blank / whitespace / dot values into SQLite to simulate legacy/corrupt rows
        with sqlite3.connect(str(tmp_path / "jobs.db")) as conn:
            for bad_val in ("", "   ", ".", ".."):
                conn.execute("UPDATE jobs SET result_path = ? WHERE job_id = ?", (bad_val, "job_blank_path"))
                conn.commit()
                assert db.get_result_path("job_blank_path") is None
    finally:
        db.close()

    cas = CasStore(tmp_path / "cas")
    with pytest.raises(FileNotFoundError):
        cas.compute_doc_hash(Path(""), [])
    with pytest.raises(FileNotFoundError):
        cas.compute_doc_hash(tmp_path, [])


# ---------------------------------------------------------------------------
# 2. Regression test for worker_entry._ingest_or_load_cas()
# ---------------------------------------------------------------------------
def test_ingest_or_load_cas_handles_none_blank_dot_dir_missing_and_valid_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from manusift_core import CoreConfig
    from manusift_core.contracts import ExtractedImage, ParsedDoc, TextBlock
    from manusift_server import worker_entry

    pdf_file = tmp_path / "paper.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")

    valid_png = tmp_path / "valid_fig.png"
    valid_png.write_bytes(_make_png_bytes(64, 64, gradient=True))

    images = [
        ExtractedImage(page=0, index=0, xref=1, phash=None, width=8, height=8, bytes_size=0, image_path=None),
        ExtractedImage(page=0, index=1, xref=2, phash=None, width=8, height=8, bytes_size=0, image_path=""),
        ExtractedImage(page=0, index=2, xref=3, phash=None, width=8, height=8, bytes_size=0, image_path="   "),
        ExtractedImage(page=0, index=3, xref=4, phash=None, width=8, height=8, bytes_size=0, image_path="."),
        ExtractedImage(page=0, index=4, xref=5, phash=None, width=8, height=8, bytes_size=0, image_path=str(tmp_path)),
        ExtractedImage(
            page=0,
            index=5,
            xref=6,
            phash=None,
            width=64,
            height=64,
            bytes_size=0,
            image_path=str(tmp_path / "missing.png"),
        ),
        ExtractedImage(
            page=0,
            index=6,
            xref=7,
            phash="0123456789abcdef",
            width=64,
            height=64,
            bytes_size=valid_png.stat().st_size,
            image_path=str(valid_png),
        ),
    ]
    fake_doc = ParsedDoc(
        trace_id="test_trace_img_safety",
        source_path=str(pdf_file),
        text_blocks=[TextBlock(page=0, text="Sample body text", bbox=(0.0, 0.0, 100.0, 20.0))],
        images=images,
        metadata={},
        tables=[],
    )

    monkeypatch.setattr(worker_entry, "ingest_document", lambda *a, **kw: fake_doc)

    cas = CasStore(tmp_path / "cas")
    doc_hash = "deadbeef00001111"
    cfg = CoreConfig(cache_dir=cas.root / "_net_cache", fingerprint_index_path=None)

    doc, art_map, cache_hit, _ms = worker_entry._ingest_or_load_cas(
        cas,
        pdf_path=pdf_file,
        companion_paths=[Path(""), tmp_path],
        doc_hash=doc_hash,
        config=cfg,
    )

    assert cache_hit is False
    assert len(doc.images) == 7
    assert set(art_map.keys()) == {(0, 6)}

    manifest = cas.read_manifest(doc_hash)
    assert manifest is not None
    assert manifest["companion_files"] == []
    assert len(manifest["images"]) == 7
    for idx in range(6):
        assert manifest["images"][idx]["artifact"] is None
    valid_art = manifest["images"][6]["artifact"]
    assert valid_art is not None
    stored_blob = cas.resolve_safe_artifact(valid_art["rel_path"])
    assert stored_blob.is_file()
    assert stored_blob.read_bytes() == valid_png.read_bytes()


# ---------------------------------------------------------------------------
# 3. End-to-end worker_entry.cmd_screen on synthetic PDF with <16px + >=64px images
# ---------------------------------------------------------------------------
def test_cmd_screen_end_to_end_with_tiny_and_normal_images(tmp_path: Path) -> None:
    from manusift_server import worker_entry

    pdf_path = _build_pdf_with_tiny_and_normal_images(tmp_path / "tiny_and_normal.pdf")
    cas_root = tmp_path / "cas"
    out_path = tmp_path / "screen_result.json"

    args = argparse.Namespace(
        job_id="job_tiny_img_e2e",
        pdf=str(pdf_path),
        companion=["", "   ", str(tmp_path)],
        cas_root=str(cas_root),
        doc_hash="",
        tier="fast",
        event_port=0,
        result_out=str(out_path),
        inject_stdout_noise=False,
        inject_crash_detector=None,
        inject_delay_ms=0,
    )
    worker_entry.cmd_screen(args)

    assert out_path.is_file()
    result = ScreenResult.model_validate_json(out_path.read_text(encoding="utf-8"))
    assert result.status == "done"
    assert result.job_id == "job_tiny_img_e2e"
    assert result.verdict in ("clean", "suspect", "flagged")

    cas = CasStore(cas_root)
    mf = cas.read_manifest(result.doc_hash)
    assert mf is not None
    assert mf["image_count"] >= 2
    tiny_imgs = [im for im in mf["images"] if (im.get("width") or 0) < 16]
    normal_imgs = [im for im in mf["images"] if (im.get("width") or 0) >= 64]
    assert len(tiny_imgs) >= 1 and all(im["artifact"] is None for im in tiny_imgs)
    assert len(normal_imgs) >= 1 and all(im["artifact"] is not None for im in normal_imgs)


# ---------------------------------------------------------------------------
# 4. Corrupt CAS cache recovery test
# ---------------------------------------------------------------------------
def test_corrupt_cas_cache_falls_back_to_fresh_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from manusift_core import CoreConfig
    from manusift_core.contracts import ParsedDoc, TextBlock
    from manusift_server import worker_entry

    pdf_file = tmp_path / "paper.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cas = CasStore(tmp_path / "cas")
    doc_hash = "cafebabe12345678"
    cfg = CoreConfig(cache_dir=cas.root / "_net_cache", fingerprint_index_path=None)

    calls = {"count": 0}

    def _fake_ingest(*args: Any, **kwargs: Any) -> ParsedDoc:
        calls["count"] += 1
        return ParsedDoc(
            trace_id=doc_hash,
            source_path=str(pdf_file),
            text_blocks=[TextBlock(page=0, text="Recovered body", bbox=(0.0, 0.0, 100.0, 20.0))],
            images=[],
            metadata={},
            tables=[],
        )

    monkeypatch.setattr(worker_entry, "ingest_document", _fake_ingest)

    # First run populates valid cache
    _, _, hit1, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    assert hit1 is False
    assert calls["count"] == 1

    # Second run hits valid cache
    _, _, hit2, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    assert hit2 is True
    assert calls["count"] == 1

    # Corrupt parsed_doc.pkl on disk -> must recover cleanly via fresh ingest + log to stderr
    cas.ir_path(doc_hash).write_bytes(b"\x80\x05CORRUPTED_TRUNCATED_PICKLE")
    doc3, _, hit3, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    err3 = capsys.readouterr().err
    assert hit3 is False
    assert calls["count"] == 2
    assert doc3.trace_id == doc_hash
    assert f"cas_cache_corrupt doc_hash={doc_hash}" in err3

    # Wrong-type pickle (valid pickle, NOT ParsedDoc) -> must trigger TypeError fallback + log to stderr
    cas.ir_path(doc_hash).write_bytes(pickle.dumps({"not": "a ParsedDoc"}))
    doc4, _, hit4, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    err4 = capsys.readouterr().err
    assert hit4 is False
    assert calls["count"] == 3
    assert isinstance(doc4, ParsedDoc)
    assert f"cas_cache_corrupt doc_hash={doc_hash}" in err4
    assert "TypeError" in err4

    # Pickle referencing a non-existent module (ModuleNotFoundError / ImportError) -> clean fallback + log
    missing_mod_pickle = b"\x80\x04\x95\x26\x00\x00\x00\x00\x00\x00\x00\x8c\x18nonexistent_manusift_mod\x94\x8c\x05Ghost\x94\x93\x94."
    cas.ir_path(doc_hash).write_bytes(missing_mod_pickle)
    doc5, _, hit5, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    err5 = capsys.readouterr().err
    assert hit5 is False
    assert calls["count"] == 4
    assert isinstance(doc5, ParsedDoc)
    assert f"cas_cache_corrupt doc_hash={doc_hash}" in err5
    assert "ModuleNotFoundError" in err5

    # After recovery, subsequent load hits the repaired cache cleanly
    _, _, hit6, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_file, companion_paths=[], doc_hash=doc_hash, config=cfg
    )
    assert hit6 is True
    assert calls["count"] == 4


# ---------------------------------------------------------------------------
# 5. WorkerManager.submit_screen() companion filtering guardrail
# ---------------------------------------------------------------------------
def test_worker_manager_submit_screen_filters_invalid_companions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_file = tmp_path / "manuscript.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    valid_xlsx = _write_xlsx(tmp_path / "Source_Data.xlsx")

    cas = CasStore(tmp_path / "cas")
    jobs_db = JobStore(tmp_path / "jobs.db")
    captured_reqs: list[ScreenRequest] = []

    async def _run() -> None:
        mgr = WorkerManager(cas=cas, jobs_db=jobs_db, max_workers=1)

        async def _noop_worker(active: Any, req: ScreenRequest, result_path: Path) -> None:
            captured_reqs.append(req)
            active.close_streams()

        monkeypatch.setattr(mgr, "_run_screen_worker", _noop_worker)
        req = ScreenRequest(
            pdf_path=str(pdf_file),
            companion_paths=["", "   ", str(tmp_path), str(valid_xlsx)],
            tier="fast",
        )
        created = mgr.submit_screen(req)
        await asyncio.gather(*list(mgr._tasks))

        summary = jobs_db.get(created.job_id)
        assert summary is not None
        assert summary.companion_count == 1
        assert len(captured_reqs) == 1
        assert captured_reqs[0].companion_paths == [str(valid_xlsx.resolve())]

    try:
        asyncio.run(_run())
    finally:
        jobs_db.close()


# ---------------------------------------------------------------------------
# 6. Static AST Guardrail scanning EVERY .py under manusift_server/
# ---------------------------------------------------------------------------
_PATH_CTORS = frozenset({
    "Path",
    "PurePath",
    "PurePosixPath",
    "PureWindowsPath",
    "PosixPath",
    "WindowsPath",
})
_PATH_WRAPPER_NAMES = _PATH_CTORS | frozenset({"str", "fspath"})
_READ_METHODS = frozenset({"read_bytes", "read_text", "open"})
_READ_CALL_NAMES = frozenset({"open", "load_workbook", "ZipFile", "imread"})
_READ_ATTR_CALLS = frozenset({
    ("Image", "open"),
    ("fitz", "open"),
    ("pymupdf", "open"),
    ("pikepdf", "open"),
    ("openpyxl", "load_workbook"),
    ("zipfile", "ZipFile"),
    ("cv2", "imread"),
})
_EXISTS_ALLOWLIST: frozenset[str] = frozenset()


def _is_forbidden_str_value(val: str) -> bool:
    s = val.strip()
    if s in ("", ".", "..", "./", ".\\", "../", "..\\"):
        return True
    if len(s) >= 2 and s[0].isalpha() and s[1] == ":" and (len(s) == 2 or s[2] not in ("/", "\\")):
        return True
    return False


def _call_name(fn: ast.AST) -> str | None:
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return None


def _contains_forbidden_path_expr(node: ast.AST) -> bool:
    """Recursively detect blank/dot/drive-relative literals inside Path(...) args."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _is_forbidden_str_value(node.value)
    if isinstance(node, ast.JoinedStr):
        if all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.values):
            joined = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            return _is_forbidden_str_value(joined)
        return False
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return any(_contains_forbidden_path_expr(v) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _contains_forbidden_path_expr(node.body) or _contains_forbidden_path_expr(node.orelse)
    if isinstance(node, ast.NamedExpr):
        return _contains_forbidden_path_expr(node.value)
    if isinstance(node, ast.Call):
        cname = _call_name(node.func)
        if cname in _PATH_WRAPPER_NAMES:
            if not node.args and not node.keywords:
                return True
            return any(_contains_forbidden_path_expr(a) for a in node.args)
    return False


def _normalize_target_expr(node: ast.AST) -> str:
    """Normalize a path target expression (unwrapping str(...)/os.fspath(...)) into a canonical key."""
    cur = node
    while isinstance(cur, ast.Call):
        cname = _call_name(cur.func)
        if cname in ("str", "fspath") and len(cur.args) == 1:
            cur = cur.args[0]
            continue
        break
    return ast.unparse(cur)


def _extract_reader_target(call: ast.Call) -> ast.AST | None:
    """Return the path expression being read if `call` is a known file-reading call."""
    fn = call.func
    if isinstance(fn, ast.Attribute):
        if fn.attr in _READ_METHODS:
            # Skip module-level `Image.open(p)` / `pymupdf.open(p)` handled below
            if isinstance(fn.value, ast.Name) and (fn.value.id, fn.attr) in _READ_ATTR_CALLS:
                return call.args[0] if call.args else None
            return fn.value
        if isinstance(fn.value, ast.Name) and (fn.value.id, fn.attr) in _READ_ATTR_CALLS:
            return call.args[0] if call.args else None
    elif isinstance(fn, ast.Name) and fn.id in _READ_CALL_NAMES:
        if call.args:
            return call.args[0]
        for kw in call.keywords:
            if kw.arg in ("file", "filename", "path"):
                return kw.value
    return None


def _collect_exists_aliases(tree: ast.AST) -> set[str]:
    aliases: set[str] = {"exists"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("os.path", "posixpath", "ntpath"):
            for alias in node.names:
                if alias.name == "exists":
                    aliases.add(alias.asname or alias.name)
    return aliases


def _extract_exists_target(call: ast.Call, exists_aliases: set[str]) -> ast.AST | None:
    fn = call.func
    if isinstance(fn, ast.Attribute) and fn.attr == "exists":
        # os.path.exists(target) / posixpath.exists(target) / ntpath.exists(target)
        if call.args and ast.unparse(fn.value) in ("os.path", "posixpath", "ntpath", "path"):
            return call.args[0]
        # p.exists() / self.p.exists() / Path(x).exists()
        if not call.args:
            return fn.value
        return call.args[0]
    if isinstance(fn, ast.Name) and fn.id in exists_aliases and call.args:
        return call.args[0]
    return None


def _find_path_safety_ast_violations(
    source: str,
    filename: str,
    *,
    ban_all_exists: bool = True,
) -> list[str]:
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    exists_aliases = _collect_exists_aliases(tree)

    # Rule A: forbid Path(""), Path(" "), Path("."), Path(".."), Path(x or ""), Path("C:"),
    # recursively unwrapping str(...), PurePath(...), Path(...), os.fspath(...).
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        cname = _call_name(node.func)
        if cname in _PATH_CTORS:
            if not node.args and not node.keywords:
                violations.append(f"{filename}:{node.lineno}: Rule A: bare {cname}() without arguments")
            else:
                for arg in node.args:
                    if _contains_forbidden_path_expr(arg):
                        violations.append(
                            f"{filename}:{node.lineno}: Rule A: forbidden blank/dot/drive-relative expression "
                            f"in {cname}({ast.unparse(arg)})"
                        )

        # Rule B: ban ALL `.exists()` and `os.path.exists(...)` calls across manusift_server/
        if ban_all_exists and filename not in _EXISTS_ALLOWLIST:
            if _extract_exists_target(node, exists_aliases) is not None:
                violations.append(
                    f"{filename}:{node.lineno}: Rule B: forbidden `.exists()` / `os.path.exists()` call "
                    f"({ast.unparse(node)}); use `.is_file()`, `.is_dir()`, `existing_file_path()`, or `os.stat()`"
                )

    # Rule C: per-expression `.exists()` / `os.path.exists()` -> file readers without matching `.is_file()`
    scopes: list[tuple[str, ast.AST]] = [("<module>", tree)]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append((node.name, node))

    for scope_name, scope_node in scopes:
        exists_targets: dict[str, int] = {}
        isfile_targets: set[str] = set()
        safe_helper_targets: set[str] = set()
        read_targets: dict[str, int] = {}

        # Walk only nodes directly belonging to this scope (avoid double-counting nested functions into <module>)
        stack: list[ast.AST] = list(ast.iter_child_nodes(scope_node))
        while stack:
            sub = stack.pop()
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            stack.extend(ast.iter_child_nodes(sub))

            if isinstance(sub, ast.Assign):
                if isinstance(sub.value, ast.Call) and _call_name(sub.value.func) == "existing_file_path":
                    for tgt in sub.targets:
                        safe_helper_targets.add(_normalize_target_expr(tgt))
            elif isinstance(sub, ast.NamedExpr):
                if isinstance(sub.value, ast.Call) and _call_name(sub.value.func) == "existing_file_path":
                    safe_helper_targets.add(_normalize_target_expr(sub.target))
            elif isinstance(sub, ast.Call):
                ex_tgt = _extract_exists_target(sub, exists_aliases)
                if ex_tgt is not None:
                    exists_targets.setdefault(_normalize_target_expr(ex_tgt), sub.lineno)
                if isinstance(sub.func, ast.Attribute) and sub.func.attr == "is_file":
                    isfile_targets.add(_normalize_target_expr(sub.func.value))
                elif (
                    isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "isfile"
                    and sub.args
                    and ast.unparse(sub.func.value) in ("os.path", "posixpath", "ntpath")
                ):
                    isfile_targets.add(_normalize_target_expr(sub.args[0]))
                rd_tgt = _extract_reader_target(sub)
                if rd_tgt is not None:
                    read_targets.setdefault(_normalize_target_expr(rd_tgt), sub.lineno)

        for key, read_line in read_targets.items():
            if key in exists_targets and key not in isfile_targets and key not in safe_helper_targets:
                violations.append(
                    f"{filename}:{read_line} ({scope_name}): Rule C: `{key}` read after exists-check "
                    f"(line {exists_targets[key]}) without matching `.is_file()` or `existing_file_path()`"
                )

    return violations


def test_ast_guardrail_catches_all_bypass_patterns() -> None:
    """Self-test proving Rules A, B, and C catch all 12+ synthetic bypass patterns."""
    # Rule A bypasses (8 distinct patterns)
    rule_a_cases = [
        ("blank_literal", "from pathlib import Path\np = Path('')\n"),
        ("whitespace_literal", "from pathlib import Path\np = Path('   ')\n"),
        ("dot_literal", "from pathlib import Path\np = Path('.')\n"),
        ("dotdot_literal", "from pathlib import Path\np = Path('..')\n"),
        ("or_blank", "from pathlib import Path\np = Path(x or '')\n"),
        ("or_dot", "from pathlib import Path\np = Path(x or '.')\n"),
        ("nested_str_wrapper", "from pathlib import Path\np = Path(str(x or ''))\n"),
        ("nested_fspath_purepath", "import os\nfrom pathlib import Path, PurePath\np = Path(os.fspath(PurePath('')))\n"),
        ("ifexp_blank", "from pathlib import Path\np = Path(x if cond else '')\n"),
        ("drive_relative", "from pathlib import Path\np = Path('C:')\n"),
    ]
    for name, snippet in rule_a_cases:
        errs = _find_path_safety_ast_violations(snippet, f"<{name}>", ban_all_exists=False)
        assert any("Rule A:" in e for e in errs), f"Rule A missed bypass {name}: {errs}"

    # Rule B standalone exists ban
    for name, snippet in [
        ("dot_exists", "def f(p):\n    return p.exists()\n"),
        ("os_path_exists", "import os\ndef f(p):\n    return os.path.exists(p)\n"),
        ("imported_exists_alias", "from os.path import exists as ex\ndef f(p):\n    return ex(p)\n"),
    ]:
        errs = _find_path_safety_ast_violations(snippet, f"<{name}>", ban_all_exists=True)
        assert any("Rule B:" in e for e in errs), f"Rule B missed bypass {name}: {errs}"

    # Rule C per-target exists -> reader bypasses (tested with ban_all_exists=False to prove Rule C independently)
    rule_c_cases = [
        ("read_bytes", "def f(p):\n    if p.exists():\n        return p.read_bytes()\n"),
        ("read_text", "def f(p):\n    if p.exists():\n        return p.read_text()\n"),
        ("builtin_open", "def f(p):\n    if p.exists():\n        return open(p, 'rb')\n"),
        ("path_open", "def f(p):\n    if p.exists():\n        return p.open('rb')\n"),
        ("pil_image_open", "from PIL import Image\ndef f(p):\n    if p.exists():\n        return Image.open(p)\n"),
        ("fitz_open", "import fitz\ndef f(p):\n    if p.exists():\n        return fitz.open(p)\n"),
        ("pymupdf_open", "import pymupdf\ndef f(p):\n    if p.exists():\n        return pymupdf.open(p)\n"),
        ("pikepdf_open", "import pikepdf\ndef f(p):\n    if p.exists():\n        return pikepdf.open(p)\n"),
        ("load_workbook", "from openpyxl import load_workbook\ndef f(p):\n    if p.exists():\n        return load_workbook(p)\n"),
        ("zipfile", "from zipfile import ZipFile\ndef f(p):\n    if p.exists():\n        return ZipFile(p)\n"),
        ("cv2_imread_os_exists", "import cv2, os\ndef f(p):\n    if os.path.exists(str(p)):\n        return cv2.imread(str(p))\n"),
        ("chained_path_exists_read", "from pathlib import Path\ndef f(x):\n    if Path(x).exists():\n        return Path(x).read_bytes()\n"),
        ("attribute_owner", "class C:\n    def f(self):\n        if self.p.exists():\n            return self.p.read_bytes()\n"),
        (
            "unrelated_isfile_cannot_whitelist",
            "def f(p, other):\n    if other.is_file() and p.exists():\n        return p.read_bytes()\n",
        ),
    ]
    for name, snippet in rule_c_cases:
        errs = _find_path_safety_ast_violations(snippet, f"<{name}>", ban_all_exists=False)
        assert any("Rule C:" in e for e in errs), f"Rule C missed bypass {name}: {errs}"

    # Verify clean code using .is_file() / existing_file_path() produces ZERO violations
    clean_sample = (
        "from manusift_server.path_utils import existing_file_path\n"
        "def ok(raw, p):\n"
        "    fp = existing_file_path(raw)\n"
        "    if fp is not None:\n"
        "        fp.read_bytes()\n"
        "    if p.is_file():\n"
        "        p.read_text()\n"
    )
    assert _find_path_safety_ast_violations(clean_sample, "<clean>", ban_all_exists=True) == []


def test_static_ast_guardrail_across_all_manusift_server_modules() -> None:
    py_files = sorted(SERVER_SRC_DIR.rglob("*.py"))
    assert len(py_files) >= 10, f"Unexpectedly few server modules under {SERVER_SRC_DIR}"

    all_violations: list[str] = []
    for py_file in py_files:
        src = py_file.read_text(encoding="utf-8")
        all_violations.extend(_find_path_safety_ast_violations(src, py_file.name, ban_all_exists=True))

    assert all_violations == [], "Path-safety AST guardrail violations:\n" + "\n".join(all_violations)


# ---------------------------------------------------------------------------
# 7. Fresh-subprocess control-plane isolation test
# ---------------------------------------------------------------------------
def test_fresh_subprocess_control_plane_isolation() -> None:
    probe_code = (
        "import json, sys\n"
        "import manusift_server.path_utils\n"
        "import manusift_server.app as app_mod\n"
        f"forbidden = {list(HEAVY_FORBIDDEN_ALL)!r}\n"
        "loaded = [m for m in forbidden if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "schema = app_mod.export_openapi_schema()\n"
        "print(json.dumps({\n"
        "    'heavy_modules_loaded': loaded,\n"
        "    'version': schema['info']['version'],\n"
        "    'openapi_paths': len(schema['paths']),\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    out = json.loads(proc.stdout.strip())
    assert out["heavy_modules_loaded"] == [], f"Heavy modules leaked: {out['heavy_modules_loaded']}"
    assert out["version"] == "0.3.2"
    assert out["openapi_paths"] == 22
