"""Vector polyline and plot-axis extraction from PDF drawing streams (lazy PyMuPDF/NumPy).

Extracted from legacy ``pdf_structural_forensics.py::_extract_polylines_from_drawings``
for deterministic curve digitization and axis calibration without forensic duplication checks.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

log = logging.getLogger(__name__)


def _cubic_bezier_points(
    p0: Any,
    p1: Any,
    p2: Any,
    p3: Any,
    *,
    steps: int = 4,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0.x + 3 * (mt**2) * t * p1.x + 3 * mt * (t**2) * p2.x + (t**3) * p3.x
        y = (mt**3) * p0.y + 3 * (mt**2) * t * p1.y + 3 * mt * (t**2) * p2.y + (t**3) * p3.y
        pts.append((float(x), float(y)))
    return pts


def _extract_polylines_from_drawings(
    drawings: list[dict[str, Any]],
    page_w: float,
    page_h: float,
    *,
    min_vertices: int = 8,
    min_arc_len: float = 25.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract stitched non-trivial polylines and axis candidates from PyMuPDF drawings."""
    import numpy as np

    page_w = max(float(page_w), 1.0)
    page_h = max(float(page_h), 1.0)

    styled_runs: list[tuple[tuple[Any, Any], list[tuple[float, float]], bool]] = []
    axis_candidates: list[dict[str, Any]] = []

    for drw in drawings:
        if drw.get("type") == "clip":
            continue
        items = drw.get("items") or []
        if not items:
            continue
        if drw.get("color") is None and drw.get("fill") is not None:
            continue

        raw_color = drw.get("color")
        color_tuple = (
            tuple(round(float(c), 3) for c in raw_color)
            if isinstance(raw_color, (tuple, list))
            else raw_color
        )
        style = (color_tuple, round(float(drw.get("width") or 0.0), 3))
        closed_flag = bool(drw.get("closePath", False))

        # Detect straight horizontal/vertical line segments as plot-axis candidates
        if len(items) <= 4:
            for seg_item in items:
                if seg_item[0] != "l":
                    continue
                p1, p2 = seg_item[1], seg_item[2]
                dx = abs(float(p2.x) - float(p1.x))
                dy = abs(float(p2.y) - float(p1.y))
                if dx >= 60.0 and dy <= 1.5:
                    axis_candidates.append(
                        {
                            "orientation": "horizontal",
                            "bbox": [
                                round(min(float(p1.x), float(p2.x)), 2),
                                round(min(float(p1.y), float(p2.y)), 2),
                                round(max(float(p1.x), float(p2.x)), 2),
                                round(max(float(p1.y), float(p2.y)), 2),
                            ],
                            "length": round(dx, 2),
                        }
                    )
                elif dy >= 60.0 and dx <= 1.5:
                    axis_candidates.append(
                        {
                            "orientation": "vertical",
                            "bbox": [
                                round(min(float(p1.x), float(p2.x)), 2),
                                round(min(float(p1.y), float(p2.y)), 2),
                                round(max(float(p1.x), float(p2.x)), 2),
                                round(max(float(p1.y), float(p2.y)), 2),
                            ],
                            "length": round(dy, 2),
                        }
                    )

        current_run: list[tuple[float, float]] = []
        for item in items:
            op = item[0]
            if op == "l":
                p1, p2 = item[1], item[2]
                a = (float(p1.x), float(p1.y))
                b = (float(p2.x), float(p2.y))
                if not current_run:
                    current_run = [a, b]
                elif math.hypot(current_run[-1][0] - a[0], current_run[-1][1] - a[1]) <= 0.8:
                    current_run.append(b)
                else:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = [a, b]
            elif op == "c":
                p0, p1, p2, p3 = item[1], item[2], item[3], item[4]
                a = (float(p0.x), float(p0.y))
                bez = _cubic_bezier_points(p0, p1, p2, p3, steps=4)
                if not current_run:
                    current_run = [a, *bez]
                elif math.hypot(current_run[-1][0] - a[0], current_run[-1][1] - a[1]) <= 0.8:
                    current_run.extend(bez)
                else:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = [a, *bez]
            else:
                if current_run:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = []
        if current_run:
            styled_runs.append((style, current_run, closed_flag))

    stitched: list[tuple[tuple[Any, Any], list[tuple[float, float]], bool]] = []
    for style, run, closed_flag in styled_runs:
        if (
            stitched
            and style == stitched[-1][0]
            and not stitched[-1][2]
            and not closed_flag
            and math.hypot(
                stitched[-1][1][-1][0] - run[0][0],
                stitched[-1][1][-1][1] - run[0][1],
            )
            <= 0.8
        ):
            stitched[-1][1].extend(run[1:])
        else:
            stitched.append((style, list(run), closed_flag))

    curves: list[dict[str, Any]] = []
    for style, pts, closed_flag in stitched:
        if len(pts) < min_vertices:
            continue
        arr = np.asarray(pts, dtype=np.float64)
        diffs = np.linalg.norm(np.diff(arr, axis=0), axis=1)
        keep = np.concatenate([[True], diffs > 1e-4])
        arr = arr[keep]
        if len(arr) < min_vertices:
            continue
        if closed_flag or float(np.linalg.norm(arr[0] - arr[-1])) < 1.0:
            continue

        x0, y0 = float(arr[:, 0].min()), float(arr[:, 1].min())
        x1, y1 = float(arr[:, 0].max()), float(arr[:, 1].max())
        w, h = x1 - x0, y1 - y0
        arc_len = float(np.linalg.norm(np.diff(arr, axis=0), axis=1).sum())
        if arc_len < min_arc_len or (w < 15.0 and h < 12.0):
            continue
        if w > 0.92 * page_w and h > 0.92 * page_h:
            continue

        dx = np.diff(arr[:, 0])
        is_1d_x = max(float(np.mean(dx >= -1e-3)), float(np.mean(dx <= 1e-3))) >= 0.85

        # Downsample very dense point lists deterministically to <= 256 points
        if len(arr) > 256:
            idx = np.linspace(0, len(arr) - 1, 256).astype(int)
            pts_out = [[round(float(arr[k, 0]), 3), round(float(arr[k, 1]), 3)] for k in idx]
        else:
            pts_out = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in arr]

        stroke_color = list(style[0]) if isinstance(style[0], tuple) else style[0]
        curves.append(
            {
                "vertex_count": len(arr),
                "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                "arc_length": round(arc_len, 2),
                "is_1d_x": is_1d_x,
                "stroke_color": stroke_color,
                "stroke_width": style[1],
                "points": pts_out,
            }
        )

    return curves, axis_candidates


def extract_vector_polylines(
    pdf_path: str | Path,
    page_0idx: int | None = None,
    *,
    max_curves_per_page: int = 64,
) -> dict[str, Any]:
    """Extract structured vector polylines and plot-axis candidates from a PDF."""
    resolved = existing_file_path(pdf_path)
    if resolved is None:
        raise FileNotFoundError(str(pdf_path))
    import pymupdf

    all_curves: list[dict[str, Any]] = []
    all_axes: list[dict[str, Any]] = []
    pages_scanned = 0

    with pymupdf.open(resolved) as doc:
        if page_0idx is not None:
            if page_0idx < 0 or page_0idx >= len(doc):
                raise IndexError(f"page_0idx {page_0idx} out of range [0, {len(doc)})")
            indices = [page_0idx]
        else:
            indices = list(range(len(doc)))

        for p_idx in indices:
            pages_scanned += 1
            page = doc[p_idx]
            try:
                drawings = page.get_drawings() or []
            except Exception as exc:  # noqa: BLE001
                log.debug("get_drawings failed on page %d: %s", p_idx, exc)
                continue
            if not drawings or len(drawings) > 8000:
                continue
            curves, axes = _extract_polylines_from_drawings(
                drawings,
                float(page.rect.width),
                float(page.rect.height),
            )
            curves.sort(key=lambda c: (-int(c["vertex_count"]), c["bbox"]))
            for c_idx, curve in enumerate(curves[:max_curves_per_page]):
                all_curves.append({"page": p_idx, "curve_index": c_idx, **curve})
            for axis in axes[:100]:
                all_axes.append({"page": p_idx, **axis})

    return {
        "pdf_path": str(resolved),
        "pages_scanned": pages_scanned,
        "curve_count": len(all_curves),
        "axis_candidate_count": len(all_axes),
        "curves": all_curves,
        "axis_candidates": all_axes,
    }


__all__ = [
    "_extract_polylines_from_drawings",
    "extract_vector_polylines",
]
