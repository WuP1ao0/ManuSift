"""Tests for anchors, panel segmentation, vector curves, chart targets, and artifact links."""

from __future__ import annotations

import base64
import math
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from manusift_core import api
from manusift_core.contracts import ExtractedTable, ParsedDoc, TextBlock
from manusift_core.extract.anchors import anchor_tables_to_pdf, extract_anchor_keys
from manusift_core.extract.artifact_links import extract_artifact_links
from manusift_core.extract.chart_targets import (
    extract_bar_chart_targets,
    extract_forest_plot_targets,
)


def test_anchor_keys_disjoint_and_table_anchoring() -> None:
    assert extract_anchor_keys("Extended Data Fig. 2a-b") == ["ed_fig:2a", "ed_fig:2b", "ed_fig:2"]
    assert extract_anchor_keys("Supplementary Table S3") == ["supp_table:3"]
    assert extract_anchor_keys("Fig. 4") == ["fig:4"]

    blocks = [
        TextBlock(page=0, bbox=(0.0, 0.0, 100.0, 20.0), text="See Fig. 2 for details."),
        TextBlock(page=2, bbox=(0.0, 50.0, 400.0, 80.0), text="Figure 2. Main experimental curve."),
    ]
    tbl = ExtractedTable(
        table_id="t_fig2",
        source_kind="xlsx",
        source_path="Source_Data_Fig2.xlsx",
        sheet_name="Sheet1",
        source_index=0,
        headers=["x", "y"],
        rows=[["1", "2"]],
        fig_name="Fig.2",
    )
    anchored = anchor_tables_to_pdf([tbl], blocks)
    assert anchored[0].pdf_page == 2


def test_render_page_png_and_segment_page_panels(tmp_path: Path) -> None:
    pdf_path = tmp_path / "panels.pdf"
    # Create two textured panels separated by a clean white gutter on a white PDF page
    rng = np.random.default_rng(42)
    p1 = rng.integers(30, 180, size=(180, 180, 3), dtype=np.uint8)
    p2 = rng.integers(50, 210, size=(180, 180, 3), dtype=np.uint8)
    ok1, buf1 = cv2.imencode(".png", p1)
    ok2, buf2 = cv2.imencode(".png", p2)
    assert ok1 and ok2

    doc = pymupdf.open()
    page = doc.new_page(width=500, height=300)
    page.insert_image(pymupdf.Rect(30, 40, 220, 230), stream=buf1.tobytes())
    page.insert_image(pymupdf.Rect(280, 40, 470, 230), stream=buf2.tobytes())
    doc.save(pdf_path)
    doc.close()

    full_png = api.render_page_png(str(pdf_path), 0, dpi=100)
    assert full_png.startswith(b"\x89PNG\r\n\x1a\n")
    clip_png = api.render_page_png(str(pdf_path), 0, dpi=100, bbox=[30.0, 40.0, 220.0, 230.0])
    assert clip_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(clip_png) < len(full_png)

    panels = api.segment_page_panels(str(pdf_path), 0, dpi=120)
    assert len(panels) >= 2
    assert panels[0]["panel_index"] == 0
    assert len(panels[0]["bbox"]) == 4
    decoded = base64.b64decode(panels[0]["png_b64"])
    assert decoded.startswith(b"\x89PNG\r\n\x1a\n")


def test_extract_vector_curves_and_axes(tmp_path: Path) -> None:
    pdf_path = tmp_path / "curves.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=400)
    shape = page.new_shape()
    # Horizontal & vertical axes
    shape.draw_line(pymupdf.Point(60, 320), pymupdf.Point(440, 320))
    shape.draw_line(pymupdf.Point(60, 60), pymupdf.Point(60, 320))
    shape.finish(color=(0, 0, 0), width=1.0, closePath=False)
    # Noisy vector curve with 40 vertices
    pts = [
        pymupdf.Point(80 + i * 8, 220 - 60 * math.sin(i * 0.45) - 10 * math.cos(i * 1.1))
        for i in range(40)
    ]
    shape.draw_polyline(pts)
    shape.finish(color=(0.1, 0.2, 0.8), width=1.5, closePath=False)
    shape.commit()
    doc.save(pdf_path)
    doc.close()

    res = api.extract_vector_curves(str(pdf_path), page_0idx=0)
    assert res["pages_scanned"] == 1
    assert res["curve_count"] >= 1
    assert res["axis_candidate_count"] >= 2
    c0 = res["curves"][0]
    assert c0["vertex_count"] >= 30
    assert c0["is_1d_x"] is True


def test_chart_targets_bar_and_forest_plots(tmp_path: Path) -> None:
    img = np.full((300, 400), 255, dtype=np.uint8)
    # Draw crisp baseline and 3 bars of distinct heights (60, 120, 180 px)
    cv2.line(img, (30, 250), (370, 250), 0, 3)
    cv2.rectangle(img, (60, 190), (105, 248), 40, -1)
    cv2.rectangle(img, (160, 130), (205, 248), 40, -1)
    cv2.rectangle(img, (260, 70), (305, 248), 40, -1)
    chart_path = tmp_path / "bars.png"
    cv2.imwrite(str(chart_path), img)

    bar_res = extract_bar_chart_targets(chart_path)
    assert bar_res["bar_count"] == 3
    assert bar_res["bars"][0] < bar_res["bars"][1] < bar_res["bars"][2]

    forest_doc = ParsedDoc(
        trace_id="t_forest",
        source_path="",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0.0, 0.0, 500.0, 700.0),
                text=(
                    "Forest plot of odds ratio (95% CI), Heterogeneity I2 = 12%.\n"
                    "Study A 1.50 [1.10, 2.05]\n"
                    "Study B 2.40 [1.20, 1.80]\n"
                    "Study C 0.80 [0.64, 1.00]\n"
                ),
            )
        ],
        images=[],
        metadata={},
    )
    plots = extract_forest_plot_targets(forest_doc)
    assert len(plots) == 1
    assert plots[0]["axis_scale"] == "log"
    assert len(plots[0]["rows"]) == 3
    assert plots[0]["rows"][0]["bracket_valid"] is True
    assert plots[0]["rows"][1]["bracket_valid"] is False


def test_artifact_links_extraction_and_upon_request_flag() -> None:
    doc = ParsedDoc(
        trace_id="t_links",
        source_path="",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0.0, 0.0, 500.0, 700.0),
                text=(
                    "Code: https://github.com/lab/model-repro and swh:1:dir:0123456789abcdef0123456789abcdef01234567.\n"
                    "Weights: https://huggingface.co/lab/weights and Zenodo 10.5281/zenodo.7654321.\n"
                    "RNA-seq deposited under GSE123456 and PRJNA654321; antibody RRID:AB_123456; "
                    "material mp-149; trial NCT00000000.\n"
                ),
            )
        ],
        images=[],
        metadata={},
    )
    rep = extract_artifact_links(doc)
    targets = {lk["url_or_path"] for lk in rep["links"]}
    assert "https://github.com/lab/model-repro" in targets
    assert "https://huggingface.co/lab/weights" in targets
    assert "GSE123456" in targets
    assert "PRJNA654321" in targets
    assert "RRID:AB_123456" in targets
    assert "mp-149" in targets
    assert any(t.startswith("swh:1:dir:") for t in targets)
    assert rep["availability"]["has_public_repo_link"] is True
    assert len(rep["trial_id_issues"]) == 1
    assert rep["trial_id_issues"][0]["id"] == "NCT00000000"

    blocked_doc = ParsedDoc(
        trace_id="t_blocked",
        source_path="",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0.0, 0.0, 500.0, 700.0),
                text="Data Availability Statement: Data are available from the corresponding author upon reasonable request.",
            )
        ],
        images=[],
        metadata={},
    )
    blocked_rep = extract_artifact_links(blocked_doc)
    assert blocked_rep["availability"]["available_upon_request"] is True
    assert blocked_rep["availability"]["fast_fail_data_blocked"] is True
