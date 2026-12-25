"""Bar-chart and forest-plot structured target extractors (lazy OpenCV/NumPy, no 6-image cap)."""

from __future__ import annotations

import itertools
import math
import re
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

from ..contracts import ParsedDoc

MIN_BAR_HEIGHT_FRACTION: float = 0.05
MAX_BAR_WIDTH_FRACTION: float = 0.30
MIN_BAR_PIXELS: int = 30
MIN_BAR_WIDTH_PX: int = 5

NULL_LINE_MIN_COVERAGE: float = 0.35
NULL_LINE_EDGE_MARGIN: float = 0.10
CI_MIN_LENGTH_PX: int = 20
CI_MAX_LENGTH_FRACTION: float = 0.70
CI_MAX_GAP_RATIO: float = 2.0
MIN_CI_SEGMENTS: int = 3
LOG_ASYM_TOLERANCE: float = 0.20
LIN_ASYM_TOLERANCE: float = 0.10

_NUM_SIGNED = r"[-−]?\d+(?:\.\d+)?"
_TRIPLE_RE = re.compile(
    rf"({_NUM_SIGNED})\s*[\[\(]\s*({_NUM_SIGNED})\s*(?:[,;–—]|\bto\b|-)\s*({_NUM_SIGNED})\s*[\]\)]"
)
_KEYWORDS_CI = re.compile(
    r"\b(odds ratio|hazard ratio|risk ratio|relative risk|rate ratio|mean difference|"
    r"forest plot|favou?rs|weight|95%\s*ci|confidence interval)\b",
    re.IGNORECASE,
)
_KEYWORDS_CS = re.compile(r"\b(OR|aOR|HR|aHR|RR|RRR|MD|SMD|WMD|ES)\b")
_LOG_RATIO_KW_CI = re.compile(
    r"\b(odds ratio|hazard ratio|risk ratio|relative risk|rate ratio|incidence rate ratio)\b",
    re.IGNORECASE,
)
_LOG_RATIO_KW_CS = re.compile(r"\b(OR|aOR|HR|aHR|RR|RRR|IRR)\b")
_LINEAR_KW_CI = re.compile(
    r"\b(mean difference|weighted mean difference|standardized mean difference|"
    r"standardised mean difference|beta(?:\s+coefficient)?|regression coefficient|"
    r"difference in means)\b",
    re.IGNORECASE,
)
_LINEAR_KW_CS = re.compile(r"\b(MD|SMD|WMD)\b")
_MEDIAN_IQR_RE = re.compile(
    r"\b(median|iqr|interquartile\s+range|q1\s*[-–—]\s*q3)\b", re.IGNORECASE
)
_STRONG_FOREST_TEXT_RE = re.compile(
    r"\b(forest\s+plot|favou?rs|weight\s*\(%\)|heterogeneity|pooled\s+(?:or|hr|rr|md|smd|estimate))\b"
    r"|I[²2]\s*=",
    re.IGNORECASE,
)


def _find_baseline(cv2: Any, np: Any, binary: Any) -> int | None:
    h, w = binary.shape
    edges = cv2.Canny(binary, 50, 150)
    mask = np.zeros_like(edges)
    mask[h // 3 :, :] = 255
    lines = cv2.HoughLinesP(
        cv2.bitwise_and(edges, mask),
        rho=1,
        theta=np.pi / 180,
        threshold=20,
        minLineLength=max(40, w // 8),
        maxLineGap=20,
    )
    best_y: int | None = None
    best_length = 0
    if lines is not None:
        for line in lines:
            x1, y1, x2, y2 = (int(v) for v in np.asarray(line).reshape(-1)[:4])
            if abs(y1 - y2) > 5:
                continue
            y = (y1 + y2) // 2
            length = abs(x2 - x1)
            if best_y is None or length > best_length or (length == best_length and y > best_y):
                best_y = y
                best_length = length

    min_horiz_len = max(40, w // 4)
    lower = binary[h // 3 :, :]
    if lower.size > 0 and w >= min_horiz_len:
        h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (min_horiz_len, 1))
        h_mask = cv2.morphologyEx(lower, cv2.MORPH_OPEN, h_kernel)
        h_contours, _ = cv2.findContours(h_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in h_contours:
            _cx, cy, cw, ch = cv2.boundingRect(c)
            if cw < min_horiz_len or ch > 12:
                continue
            y_abs = int(h // 3 + cy + ch // 2)
            if y_abs >= h - 2:
                continue
            if best_y is None or cw > best_length or (cw == best_length and y_abs > best_y):
                best_y = y_abs
                best_length = int(cw)
    return best_y


def _find_bars(cv2: Any, binary: Any, baseline_y: int) -> list[tuple[int, int, int, int]]:
    h, w = binary.shape
    cut_y = max(0, min(h, baseline_y - 2))
    if cut_y < MIN_BAR_PIXELS:
        return []
    above = binary[:cut_y, :].copy()
    horiz_w = max(int(w * MAX_BAR_WIDTH_FRACTION) + 5, 20)
    horiz_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_w, 1))
    above = cv2.subtract(above, cv2.morphologyEx(above, cv2.MORPH_OPEN, horiz_kernel))
    eroded = cv2.erode(above, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)
    contours, _ = cv2.findContours(eroded, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates: list[tuple[int, int, int, int]] = []
    min_h = h * MIN_BAR_HEIGHT_FRACTION
    max_w = w * MAX_BAR_WIDTH_FRACTION
    for c in contours:
        x, y, bw, bh = cv2.boundingRect(c)
        if bh < min_h or bw < MIN_BAR_WIDTH_PX or bw > max_w or bh < MIN_BAR_PIXELS:
            continue
        if abs((y + bh) - cut_y) > 12:
            continue
        candidates.append((int(x), int(y), int(bw), int(bh)))
    candidates.sort(key=lambda item: item[0])
    return candidates


def extract_bar_chart_targets(image_path: str | Path) -> dict[str, Any]:
    """Extract left-to-right bar heights and normalized ratios from a bar-chart image."""
    resolved = existing_file_path(image_path)
    if resolved is None:
        return {"image_path": str(image_path), "baseline": None, "bars": [], "bar_count": 0}
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"image_path": str(resolved), "baseline": None, "bars": [], "bar_count": 0}

    gray = cv2.imread(str(resolved), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        buf = np.frombuffer(resolved.read_bytes(), dtype=np.uint8)
        gray = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.size == 0:
        return {"image_path": str(resolved), "baseline": None, "bars": [], "bar_count": 0}

    h, w = gray.shape[:2]
    if max(h, w) > 512:
        sc = 512.0 / float(max(h, w))
        gray = cv2.resize(
            gray, (max(1, round(w * sc)), max(1, round(h * sc))), interpolation=cv2.INTER_AREA
        )
        h, w = gray.shape[:2]

    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    baseline_y = _find_baseline(cv2, np, binary)
    if baseline_y is None:
        return {
            "image_path": str(resolved),
            "baseline": None,
            "image_height": int(h),
            "bars": [],
            "bar_count": 0,
        }

    raw_bars = _find_bars(cv2, binary, baseline_y)
    heights = [float(bh) for _x, _y, _bw, bh in raw_bars]
    max_bar = max(heights) if heights else 1.0
    img_h = max(1, int(h))
    return {
        "image_path": str(resolved),
        "baseline": int(baseline_y),
        "image_height": img_h,
        "bar_count": len(heights),
        "bars": heights,
        "bars_pct": [round(val / img_h, 4) for val in heights],
        "bars_pct_normalized": [round(val / max(1.0, max_bar), 4) for val in heights],
        "bar_bboxes": [[x, y, bw, bh] for x, y, bw, bh in raw_bars],
    }


def _parse_triples(text: str) -> list[tuple[float, float, float]]:
    out: list[tuple[float, float, float]] = []
    for line in (text or "").splitlines():
        if _MEDIAN_IQR_RE.search(line) and not re.search(
            r"\b(?:95%\s*ci|or|hr|rr|odds ratio|hazard ratio|risk ratio|mean difference)\b",
            line,
            re.IGNORECASE,
        ):
            continue
        for m in _TRIPLE_RE.finditer(line):
            try:
                est = float(m.group(1).replace("−", "-"))
                lo = float(m.group(2).replace("−", "-"))
                hi = float(m.group(3).replace("−", "-"))
            except ValueError:
                continue
            if 1900 <= lo <= 2100 and 1900 <= hi <= 2100 and lo < hi and est < 100:
                continue
            out.append((est, lo, hi))
    return out


def _is_log_axis(page_text: str, triples: list[tuple[float, float, float]]) -> bool:
    if triples and any(v <= 0 for t in triples for v in t):
        return False
    has_log = bool(_LOG_RATIO_KW_CI.search(page_text) or _LOG_RATIO_KW_CS.search(page_text))
    has_linear = bool(
        _LINEAR_KW_CI.search(page_text) or _LINEAR_KW_CS.search(page_text) or "β" in page_text
    )
    if has_linear and not has_log:
        return False
    if has_log and not has_linear:
        return True
    if has_log and has_linear:
        n_log = len(_LOG_RATIO_KW_CI.findall(page_text)) + len(_LOG_RATIO_KW_CS.findall(page_text))
        n_lin = len(_LINEAR_KW_CI.findall(page_text)) + len(_LINEAR_KW_CS.findall(page_text))
        return n_log >= n_lin
    return bool(triples and all(v > 0 for t in triples for v in t))


def _analyze_forest_geometry(
    image_path: str | Path,
) -> tuple[int | None, list[tuple[int, int, int]]]:
    resolved = existing_file_path(image_path)
    if resolved is None:
        return None, []
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None, []

    gray = cv2.imread(str(resolved), cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.size == 0:
        return None, []
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = binary.shape[:2]

    null_x: int | None = None
    col_dark = (binary > 0).sum(axis=0)
    margin = int(w * NULL_LINE_EDGE_MARGIN)
    if w - 2 * margin > 0:
        interior = col_dark[margin : w - margin]
        if interior.size > 0:
            best_x = int(int(np.argmax(interior)) + margin)
            if int(col_dark[best_x]) >= h * NULL_LINE_MIN_COVERAGE:
                null_x = best_x

    edges = cv2.Canny(binary, 50, 150)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180,
        threshold=15,
        minLineLength=CI_MIN_LENGTH_PX,
        maxLineGap=12,
    )
    segs: list[tuple[int, int, int]] = []
    if lines is not None:
        max_len = w * CI_MAX_LENGTH_FRACTION
        for line in lines:
            x1, y1, x2, y2 = (int(v) for v in np.asarray(line).reshape(-1)[:4])
            if abs(y1 - y2) > 2:
                continue
            length = abs(x2 - x1)
            y = (y1 + y2) // 2
            if CI_MIN_LENGTH_PX <= length <= max_len and y <= h * 0.95:
                segs.append((min(x1, x2), max(x1, x2), y))
    segs.sort(key=lambda s: (s[2], -(s[1] - s[0])))
    deduped: list[tuple[int, int, int]] = []
    for seg in segs:
        if not deduped or abs(seg[2] - deduped[-1][2]) > 4:
            deduped.append(seg)
    return null_x, deduped


def _evenly_spaced(segments: list[tuple[int, int, int]]) -> bool:
    if len(segments) < MIN_CI_SEGMENTS:
        return False
    ys = [s[2] for s in segments]
    gaps = [b - a for a, b in itertools.pairwise(ys) if b - a > 0]
    return len(gaps) >= MIN_CI_SEGMENTS - 1 and max(gaps) <= CI_MAX_GAP_RATIO * min(gaps)


def extract_forest_plot_targets(doc: ParsedDoc) -> list[dict[str, Any]]:
    """Extract structured forest-plot effect-size rows and geometry metadata across all pages."""
    text_by_page: dict[int, str] = {}
    for blk in doc.text_blocks or []:
        text_by_page[blk.page] = (text_by_page.get(blk.page, "") + "\n" + blk.text).strip()

    images_by_page: dict[int, list[Any]] = {}
    for img in doc.images or []:
        if img.image_path:
            images_by_page.setdefault(img.page, []).append(img)

    plots: list[dict[str, Any]] = []
    for page in sorted(set(text_by_page) | set(images_by_page)):
        page_text = text_by_page.get(page, "")
        triples = _parse_triples(page_text)
        has_kw = bool(_KEYWORDS_CI.search(page_text) or _KEYWORDS_CS.search(page_text))
        has_num = len(triples) >= 2
        if not (has_kw or has_num):
            continue

        null_x: int | None = None
        segments: list[tuple[int, int, int]] = []
        best_vis = (-1, -1)
        for img in images_by_page.get(page, ()):
            cand_null, cand_segs = _analyze_forest_geometry(img.image_path)
            vis_score = (
                int(cand_null is not None) + int(_evenly_spaced(cand_segs)),
                len(cand_segs),
            )
            if vis_score > best_vis:
                best_vis = vis_score
                null_x = cand_null
                segments = cand_segs

        signals = {
            "null_line": null_x is not None,
            "ci_segments": _evenly_spaced(segments),
            "keywords": has_kw,
            "numeric_column": has_num,
        }
        has_visual = signals["null_line"] or signals["ci_segments"]
        if sum(1 for v in signals.values() if v) < 2:
            continue
        if not has_visual and (not _STRONG_FOREST_TEXT_RE.search(page_text) or len(triples) < 3):
            continue

        log_axis = _is_log_axis(page_text, triples)
        rows_out: list[dict[str, Any]] = []
        for idx, (est, lo, hi) in enumerate(triples):
            bracket_valid = bool(lo <= est <= hi and lo <= hi)
            asymmetry: float | None = None
            asymmetric = False
            if bracket_valid and hi > lo:
                if log_axis and lo > 0 and est > 0 and hi > 0:
                    asymmetry = round(abs(math.log(est) - 0.5 * (math.log(lo) + math.log(hi))), 4)
                    asymmetric = asymmetry > LOG_ASYM_TOLERANCE
                elif not log_axis:
                    asymmetry = round(abs(est - 0.5 * (lo + hi)) / (hi - lo), 4)
                    asymmetric = asymmetry > LIN_ASYM_TOLERANCE
            rows_out.append(
                {
                    "row_index": idx,
                    "estimate": est,
                    "ci_low": lo,
                    "ci_high": hi,
                    "bracket_valid": bracket_valid,
                    "asymmetry": asymmetry,
                    "asymmetric": asymmetric,
                }
            )

        plots.append(
            {
                "page": page,
                "axis_scale": "log" if log_axis else "linear",
                "null_value": 1.0 if log_axis else 0.0,
                "null_line_x": null_x,
                "ci_segment_count": len(segments),
                "signals": signals,
                "rows": rows_out,
            }
        )
    return plots


def extract_document_chart_targets(doc: ParsedDoc) -> dict[str, Any]:
    """Extract all bar-chart and forest-plot targets from ``doc`` without a 6-image hard cap."""
    bar_charts: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for img_idx, img in enumerate(doc.images or []):
        path = img.image_path
        if not path or path in seen_paths:
            continue
        seen_paths.add(path)
        res = extract_bar_chart_targets(path)
        if res.get("bar_count", 0) > 0:
            bar_charts.append(
                {
                    "image_index": img_idx,
                    "page": int(img.page),
                    "bbox": list(img.bbox) if img.bbox is not None else None,
                    **res,
                }
            )
    forest_plots = extract_forest_plot_targets(doc)
    return {
        "bar_charts": bar_charts,
        "forest_plots": forest_plots,
    }


__all__ = [
    "extract_bar_chart_targets",
    "extract_document_chart_targets",
    "extract_forest_plot_targets",
]
