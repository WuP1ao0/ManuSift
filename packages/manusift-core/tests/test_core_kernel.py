"""Unit & regression tests for packages/manusift-core."""
from __future__ import annotations

import ast
import warnings
from pathlib import Path

import numpy as np
import openpyxl
import pymupdf
from PIL import Image, ImageDraw

import manusift_core
from manusift_core import (
    CoreConfig,
    ingest_document,
    normalize_finding,
    run_screening,
    run_single_detector,
)

CORE_SRC = Path(manusift_core.__file__).resolve().parent

FORBIDDEN_IMPORTS = {
    "manusift",
    "fastapi",
    "uvicorn",
    "starlette",
    "openai",
    "anthropic",
    "textual",
    "pydantic",
    "pydantic_settings",
    "structlog",
    "tenacity",
    "docx",
    "pptx",
    "nbformat",
    "weasyprint",
    "yaml",
    "sentry_sdk",
}


def test_ast_boundary_purity() -> None:
    """manusift-core must never import legacy manusift.* or app-shell frameworks."""
    violations: list[str] = []
    py_files = sorted(CORE_SRC.rglob("*.py"))
    assert len(py_files) >= 60
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(CORE_SRC).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in FORBIDDEN_IMPORTS:
                        violations.append(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".", 1)[0]
                    if top in FORBIDDEN_IMPORTS:
                        violations.append(f"{rel}:{node.lineno} from {node.module}")
    assert violations == [], f"Boundary violations found: {violations}"


def _make_sample_manuscript(tmp_path: Path) -> tuple[Path, Path]:
    pdf_path = tmp_path / "sample.pdf"
    xlsx_path = tmp_path / "Source_Data_Fig1.xlsx"

    rng = np.random.default_rng(7)
    base = rng.normal(128, 35, (320, 420, 3)).clip(0, 255).astype(np.uint8)
    img1 = Image.fromarray(base)
    draw = ImageDraw.Draw(img1)
    # Draw crisp horizontal/vertical bar-chart-like lines so HoughLinesP triggers on both OpenCV 4 & 5!
    draw.line([(40, 260), (380, 260)], fill=(15, 15, 15), width=4)
    draw.line([(40, 40), (40, 260)], fill=(15, 15, 15), width=4)
    for bx, bh in [(80, 120), (160, 170), (240, 90), (310, 145)]:
        draw.rectangle([bx, 260 - bh, bx + 42, 260], fill=(40, 90, 180), outline=(10, 10, 10))
    p1 = tmp_path / "fig1.png"
    img1.save(p1)

    p2 = tmp_path / "fig2.png"
    Image.fromarray(np.clip(np.array(img1, dtype=np.int16) + 2, 0, 255).astype(np.uint8)).save(p2)

    doc = pymupdf.open()
    doc.set_metadata({"creator": "Adobe Photoshop 2024", "title": "Core Unit Test Paper"})
    p_a = doc.new_page(width=595, height=842)
    p_a.insert_text(
        (50, 60),
        (
            "Core Unit Test Paper\n"
            "Correspondence: author.test@gmail.com\n"
            "Across n = 10 patients, mean = 5.14, t(18) = 1.12, p = 0.001.\n"
            "We used counterfeit consciousness and as an AI language model we cannot verify.\n"
            "Data availability: available upon reasonable request.\n"
        ),
        fontsize=11,
    )
    p_b = doc.new_page(width=595, height=842)
    p_b.insert_text((50, 60), "Figure 1. Bar chart and blot.\n", fontsize=11)
    p_b.insert_image(pymupdf.Rect(60, 110, 480, 430), filename=str(p1))
    p_c = doc.new_page(width=595, height=842)
    p_c.insert_text((50, 60), "Figure 2. Reused figure.\n", fontsize=11)
    p_c.insert_image(pymupdf.Rect(60, 110, 480, 430), filename=str(p2))
    doc.save(pdf_path)
    doc.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Fig1"
    ws.append(["Sample", "Ctrl", "Treated", "Ctrl_Copy"])
    for i, v in enumerate([12.34, 15.67, 18.91, 21.45, 24.78, 27.12, 30.45, 33.89], 1):
        ws.append([f"S{i}", v, round(v + 10.0, 2), v])
    wb.save(xlsx_path)
    return pdf_path, xlsx_path


def test_ingest_screen_opencv5_and_normalization(tmp_path: Path) -> None:
    """Full end-to-end core test: 0 detector crashes (OpenCV 5 safe), 0 fitz warnings, typed normalization."""
    pdf_path, xlsx_path = _make_sample_manuscript(tmp_path)
    work_dir = tmp_path / "work"
    cfg = CoreConfig(cache_dir=work_dir / "cache", fingerprint_index_path=None)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", FutureWarning)
        doc = ingest_document(
            pdf_path,
            trace_id="unit01",
            work_dir=work_dir,
            companion_paths=[xlsx_path],
            config=cfg,
        )
        outcome = run_screening(doc, tier="full", config=cfg)

    fitz_warns = [w for w in caught if "fitz" in str(w.message).lower()]
    assert fitz_warns == [], f"Unexpected deprecated fitz warnings: {fitz_warns}"
    assert outcome.detector_errors == {}, f"Detectors crashed: {outcome.detector_errors}"
    assert outcome.verdict in ("suspect", "flagged")
    assert len(outcome.findings) > 0
    assert len(outcome.issues) > 0

    # Explicitly confirm OpenCV 5 HoughLinesP detectors ran cleanly
    step_map = {s.detector: s for s in outcome.steps}
    assert step_map["chart_data_extract"].status == "done"
    assert step_map["forest_plot"].status == "done"

    # Confirm cross_paper_image did NOT read ambient global fingerprint index
    assert not any(f.detector == "cross_paper_image" for f in outcome.findings)

    # Confirm normalizer populates structured fields including stat_pvalue
    normalized = [normalize_finding(f) for f in outcome.findings]
    stat_items = [n for n in normalized if n["evidence"]["kind"] == "stat_check"]
    assert stat_items, "Expected at least one stat_check finding"
    p_items = [s for s in stat_items if s["detector"] == "stat_pvalue"]
    assert p_items and p_items[0]["evidence"]["reported_value"] is not None

    # Confirm targeted single detector runs cleanly on already-parsed doc
    single = run_single_detector(doc, "image_dup", config=cfg)
    assert single.ok and len(single.findings) >= 1
