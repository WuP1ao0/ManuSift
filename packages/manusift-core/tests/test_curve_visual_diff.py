"""Tests for P2-05 curve_visual_diff: series metrics, PDF axis calibration, and image SSIM/pHash."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from manusift_core import api
from manusift_core.verify.curve_diff import (
    calibrate_vector_curves,
    compare_curve_series,
    compare_figure_images,
)
from PIL import Image, ImageDraw


def test_compare_curve_series_exact_noisy_directional_and_discrepant() -> None:
    xs = np.linspace(0.0, 10.0, 40)
    target = [[float(x), float(np.sin(x / 3.0) + 0.2 * x)] for x in xs]

    # Exact match
    exact = api.diff_curves_or_figures(
        mode="series",
        target_points=target,
        reproduced_points=target,
    )
    assert exact["status"] == "reproduced_exact"
    assert exact["metrics"]["rmse"] == pytest.approx(0.0, abs=1e-9)
    assert exact["metrics"]["dtw_distance"] == pytest.approx(0.0, abs=1e-9)
    assert exact["metrics"]["frechet_distance"] == pytest.approx(0.0, abs=1e-9)
    assert exact["metrics"]["r2"] == pytest.approx(1.0, abs=1e-9)
    assert exact["metrics"]["monotonicity_match"] is True
    assert exact["metrics"]["peak_shift"]["dx"] == pytest.approx(0.0, abs=1e-6)

    # Small bounded noise within tolerances
    rng = np.random.default_rng(123)
    noisy = [[x, y + float(rng.normal(0.0, 0.015))] for x, y in target]
    within = compare_curve_series(target, noisy, rmse_max=0.05, dtw_max=0.1, r2_min=0.95)
    assert within["status"] == "reproduced_within_tol"
    assert within["metrics"]["rmse"] < 0.05
    assert within["metrics"]["dtw_distance"] < 0.1
    assert within["metrics"]["r2"] > 0.95

    # Larger vertical offset but same monotonic trend -> directionally_consistent
    shifted = [[x, y + 0.6] for x, y in target]
    directional = compare_curve_series(target, shifted, rmse_max=0.05, dtw_max=0.1, r2_min=0.95)
    assert directional["status"] == "directionally_consistent"
    assert directional["metrics"]["monotonicity_match"] is True
    assert directional["metrics"]["peak_shift"]["dy"] == pytest.approx(0.6, abs=1e-3)

    # Inverted curve -> discrepant
    inverted = [[x, -y] for x, y in target]
    bad = compare_curve_series(target, inverted, rmse_max=0.05, dtw_max=0.1, r2_min=0.95)
    assert bad["status"] == "discrepant"
    assert bad["metrics"]["r2"] < 0.0


def test_calibrate_vector_curves_from_synthetic_pdf_plot(tmp_path: Path) -> None:
    pdf_path = tmp_path / "vector_plot.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=500)

    # Plot box: x_data in [0, 10] -> pdf_x in [100, 400]; y_data in [0, 100] -> pdf_y in [400, 100]
    def to_pdf(xd: float, yd: float) -> tuple[float, float]:
        return (100.0 + xd * 30.0, 400.0 - yd * 3.0)

    shape = page.new_shape()
    # Draw x-axis and y-axis lines
    shape.draw_line(pymupdf.Point(100, 400), pymupdf.Point(400, 400))
    shape.draw_line(pymupdf.Point(100, 100), pymupdf.Point(100, 400))
    shape.finish(color=(0, 0, 0), width=1.2)

    # Draw a 15-vertex vector curve y = x^2
    xs_true = np.linspace(0.0, 10.0, 15)
    ys_true = xs_true**2
    pts = [
        pymupdf.Point(*to_pdf(float(x), float(y))) for x, y in zip(xs_true, ys_true, strict=True)
    ]
    shape.draw_polyline(pts)
    shape.finish(color=(0.1, 0.2, 0.9), width=1.5, closePath=False)
    shape.commit()

    # Place numeric tick labels centered on tick positions
    for xt in (0, 2, 4, 6, 8, 10):
        px, _ = to_pdf(float(xt), 0.0)
        label = str(xt)
        page.insert_text((px - 3.0 * len(label), 416.0), label, fontsize=10)
    for yt in (0, 25, 50, 75, 100):
        _, py = to_pdf(0.0, float(yt))
        label = str(yt)
        page.insert_text((68.0, py + 3.0), label, fontsize=10)

    doc.save(pdf_path)
    doc.close()

    cal = calibrate_vector_curves(pdf_path, 0)
    assert cal["status"] == "ok"
    assert cal["calibration"]["x_calibrated"] is True
    assert cal["calibration"]["y_calibrated"] is True
    assert cal["calibration"]["x_r2"] > 0.995
    assert cal["calibration"]["y_r2"] > 0.995
    assert cal["calibration"]["confidence"] > 0.995
    assert cal["curve_count"] >= 1

    # End-to-end calibrated PDF vector comparison via facade
    repro = [[float(x), float(x**2)] for x in xs_true]
    cmp_res = api.diff_curves_or_figures(
        mode="pdf_vector",
        pdf_path=str(pdf_path),
        page_0idx=0,
        reproduced_points=repro,
        rmse_max=3.0,
        dtw_max=3.0,
        r2_min=0.98,
    )
    assert cmp_res["status"] in ("reproduced_exact", "reproduced_within_tol")
    assert cmp_res["comparison"]["metrics"]["r2"] > 0.99


def _make_chart_image(path: Path, *, shift_y: int = 0, invert: bool = False) -> None:
    bg = (20, 20, 30) if invert else (255, 255, 255)
    fg = (240, 120, 40) if invert else (25, 80, 200)
    img = Image.new("RGB", (160, 120), color=bg)
    draw = ImageDraw.Draw(img)
    # Axes
    axis_col = (220, 220, 220) if invert else (30, 30, 30)
    draw.line([(20, 100), (145, 100)], fill=axis_col, width=2)
    draw.line([(20, 15), (20, 100)], fill=axis_col, width=2)
    # Curve
    pts = [(20 + i * 10, max(10, min(110, 95 - int(0.6 * i * i) + shift_y))) for i in range(12)]
    draw.line(pts, fill=fg, width=3)
    img.save(path, format="PNG")


def test_compare_figure_images_ssim_phash_and_residual_heatmap_png(tmp_path: Path) -> None:
    target_png = tmp_path / "target.png"
    exact_png = tmp_path / "exact.png"
    slight_png = tmp_path / "slight.png"
    diff_png = tmp_path / "diff.png"

    _make_chart_image(target_png, shift_y=0, invert=False)
    _make_chart_image(exact_png, shift_y=0, invert=False)
    _make_chart_image(slight_png, shift_y=1, invert=False)
    _make_chart_image(diff_png, shift_y=12, invert=True)

    res_exact = api.diff_curves_or_figures(
        mode="image",
        target_img_path=str(target_png),
        reproduced_img_path=str(exact_png),
    )
    assert res_exact["status"] == "reproduced_exact"
    assert res_exact["metrics"]["ssim"] >= 0.9999
    assert res_exact["metrics"]["phash_hamming"] == 0
    assert res_exact["metrics"]["pixel_mae"] == pytest.approx(0.0, abs=1e-6)
    png_bytes = res_exact["overlay_png_bytes"]
    assert isinstance(png_bytes, bytes) and png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png_bytes)) as overlay:
        # 3 panels (160 each) + two 4px separators = 488 x 120
        assert overlay.size == (488, 120)

    res_slight = compare_figure_images(target_png, slight_png, ssim_min=0.85)
    assert res_slight["status"] == "reproduced_within_tol"
    assert res_slight["metrics"]["ssim"] >= 0.85
    assert res_slight["metrics"]["phash_hamming"] <= 10
    assert res_slight["overlay_png_bytes"].startswith(b"\x89PNG\r\n\x1a\n")

    res_diff = compare_figure_images(target_png, diff_png, ssim_min=0.85)
    assert res_diff["status"] == "discrepant"
    assert res_diff["metrics"]["ssim"] < 0.5
    assert res_diff["metrics"]["pixel_mae"] > 0.5
