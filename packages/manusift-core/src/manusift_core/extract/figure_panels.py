"""Multi-panel figure segmentation and on-demand PDF page/panel rendering (lazy OpenCV/PyMuPDF).

Extracts sub-panel bounding boxes and optional cropped PNG bytes/base64 from
scientific figures or rendered PDF pages without any forensic duplicate checks.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

MIN_PANEL_AREA_FRACTION: float = 0.008
MIN_PANEL_COUNT: int = 2
MAX_PANELS: int = 16


def _gray_entropy(np: Any, gray: Any) -> float:
    if gray.size == 0:
        return 0.0
    hist = np.bincount(gray.ravel().astype(np.uint8, copy=False), minlength=256)
    probs = hist[hist > 0].astype(np.float64) / float(gray.size)
    return float(-(probs * np.log2(probs)).sum())


def _filter_panel_boxes(
    np: Any,
    gray: Any,
    boxes: list[tuple[int, int, int, int]],
    *,
    min_std: float = 4.0,
    min_entropy: float = 0.6,
    max_panels: int = MAX_PANELS,
) -> list[tuple[int, int, int, int]]:
    h, w = gray.shape[:2]
    total = float(max(1, h * w))
    min_area = total * MIN_PANEL_AREA_FRACTION
    max_area = total * 0.92
    valid: list[tuple[int, int, int, int]] = []
    for x, y, bw, bh in boxes:
        if bw < 32 or bh < 32:
            continue
        area = float(bw * bh)
        if area < min_area or area > max_area:
            continue
        aspect = max(bw / float(bh), bh / float(bw))
        if aspect > 5.0:
            continue
        mx = max(2, min(bw // 10, 6))
        my = max(2, min(bh // 10, 6))
        interior = gray[y + my : y + bh - my, x + mx : x + bw - mx]
        if interior.size < 64:
            continue
        if float(np.std(interior)) < min_std and _gray_entropy(np, interior) < min_entropy:
            continue
        valid.append((int(x), int(y), int(bw), int(bh)))
    # Reading order: top-to-bottom bands, then left-to-right
    valid.sort(key=lambda b: (b[1] // 40, b[0], -(b[2] * b[3])))
    return valid[:max_panels]


def _longest_gutter_run(profile: Any, threshold: float) -> tuple[int, int]:
    is_gap = profile < threshold
    best_start = 0
    best_len = 0
    cur_start = -1
    for i, val in enumerate(is_gap):
        if val:
            if cur_start < 0:
                cur_start = i
        elif cur_start >= 0:
            run_len = i - cur_start
            if run_len > best_len:
                best_len = run_len
                best_start = cur_start
            cur_start = -1
    if cur_start >= 0:
        run_len = len(is_gap) - cur_start
        if run_len > best_len:
            best_len = run_len
            best_start = cur_start
    return best_start, best_len


def _trim_box(
    np: Any,
    fg_mask: Any,
    x: int,
    y: int,
    bw: int,
    bh: int,
) -> tuple[int, int, int, int]:
    sub = fg_mask[y : y + bh, x : x + bw]
    ys = np.where(sub.any(axis=1))[0]
    xs = np.where(sub.any(axis=0))[0]
    if ys.size == 0 or xs.size == 0:
        return (x, y, bw, bh)
    x0 = x + int(xs[0])
    x1 = x + int(xs[-1]) + 1
    y0 = y + int(ys[0])
    y1 = y + int(ys[-1]) + 1
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _gutter_projection_split(
    np: Any,
    fg_mask: Any,
    box: tuple[int, int, int, int],
    *,
    depth: int = 0,
    max_depth: int = 4,
) -> list[tuple[int, int, int, int]]:
    x, y, bw, bh = _trim_box(np, fg_mask, *box)
    if depth >= max_depth or (bw < 72 and bh < 72):
        return [(x, y, bw, bh)]
    sub = fg_mask[y : y + bh, x : x + bw]
    if float(sub.mean()) < 0.015:
        return [(x, y, bw, bh)]
    row_prof = sub.mean(axis=1)
    col_prof = sub.mean(axis=0)
    hb = max(4, int(bh * 0.08))
    wb = max(4, int(bw * 0.08))
    min_gap_h = max(4, int(bh * 0.015))
    min_gap_w = max(4, int(bw * 0.015))

    cands: list[tuple[str, int, int]] = []
    if bh > 2 * hb + min_gap_h:
        rs, rl = _longest_gutter_run(row_prof[hb : bh - hb], 0.04)
        if rl >= min_gap_h:
            cands.append(("row", rs + hb, rl))
    if bw > 2 * wb + min_gap_w:
        cs, cl = _longest_gutter_run(col_prof[wb : bw - wb], 0.04)
        if cl >= min_gap_w:
            cands.append(("col", cs + wb, cl))
    if not cands:
        return [(x, y, bw, bh)]
    cands.sort(key=lambda t: t[2], reverse=True)
    axis, start, length = cands[0]
    if axis == "row":
        y0, y1 = start, start + length
        if y0 < 32 or (bh - y1) < 32:
            return [(x, y, bw, bh)]
        return _gutter_projection_split(
            np, fg_mask, (x, y, bw, y0), depth=depth + 1, max_depth=max_depth
        ) + _gutter_projection_split(
            np, fg_mask, (x, y + y1, bw, bh - y1), depth=depth + 1, max_depth=max_depth
        )
    x0, x1 = start, start + length
    if x0 < 32 or (bw - x1) < 32:
        return [(x, y, bw, bh)]
    return _gutter_projection_split(
        np, fg_mask, (x, y, x0, bh), depth=depth + 1, max_depth=max_depth
    ) + _gutter_projection_split(
        np, fg_mask, (x + x1, y, bw - x1, bh), depth=depth + 1, max_depth=max_depth
    )


def _border_connected_panels(
    cv2: Any,
    np: Any,
    bg_cand: Any,
) -> list[tuple[int, int, int, int]]:
    num_labels, labels = cv2.connectedComponents(bg_cand.astype(np.uint8), connectivity=4)
    if num_labels <= 1:
        return []
    border_labels = set(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[-1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, -1]).tolist())
    border_labels.discard(0)
    if not border_labels:
        return []
    border_bg = np.isin(labels, list(border_labels))
    fg = (~border_bg).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    return [tuple(int(v) for v in cv2.boundingRect(c)) for c in contours]


def _segment_panels(
    gray: Any,
    *,
    max_panels: int = MAX_PANELS,
) -> list[tuple[int, int, int, int]]:
    """Segment a multi-panel figure into ``(x, y, w, h)`` bounding boxes."""
    if gray is None or gray.ndim != 2:
        return []
    h, w = gray.shape[:2]
    if h < 64 or w < 64:
        return []

    import cv2
    import numpy as np

    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    bg_med = float(np.median(border))

    attempts: list[Any] = []
    if bg_med >= 180.0:
        attempts.append(gray >= max(185, int(bg_med) - 25))
        attempts.append(gray <= 22)
    elif bg_med <= 60.0:
        attempts.append(gray <= min(55, int(bg_med) + 25))
        attempts.append(gray >= 235)
    else:
        attempts.append(gray >= 235)
        attempts.append(gray <= 22)

    for bg_cand in attempts:
        raw_boxes = _border_connected_panels(cv2, np, bg_cand)
        filtered = _filter_panel_boxes(np, gray, raw_boxes, max_panels=max_panels)
        if len(filtered) >= MIN_PANEL_COUNT:
            return filtered

        fg_mask = (~bg_cand).astype(np.float32)
        proj_boxes = _gutter_projection_split(np, fg_mask, (0, 0, w, h))
        filtered = _filter_panel_boxes(np, gray, proj_boxes, max_panels=max_panels)
        if len(filtered) >= MIN_PANEL_COUNT:
            return filtered

    return []


def _encode_crop_png(cv2: Any, img_bgr: Any, box: tuple[int, int, int, int]) -> bytes:
    x, y, bw, bh = box
    crop = img_bgr[y : y + bh, x : x + bw]
    ok, buf = cv2.imencode(".png", crop)
    if not ok:
        return b""
    return buf.tobytes()


def segment_image_panels(
    image_or_path: str | Path | Any,
    *,
    include_png_b64: bool = True,
    include_png_bytes: bool = False,
    max_panels: int = MAX_PANELS,
) -> list[dict[str, Any]]:
    """Segment an image file or BGR/grayscale ndarray into structured panel dictionaries."""
    import cv2
    import numpy as np

    if isinstance(image_or_path, (str, Path)):
        p = existing_file_path(image_or_path)
        if p is None:
            raise FileNotFoundError(str(image_or_path))
        bgr = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if bgr is None:
            buf = np.frombuffer(p.read_bytes(), dtype=np.uint8)
            bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if bgr is None:
            return []
    else:
        arr = np.asarray(image_or_path)
        if arr.ndim == 2:
            bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
        elif arr.ndim == 3 and arr.shape[2] == 3:
            bgr = arr
        else:
            return []

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    boxes = _segment_panels(gray, max_panels=max_panels)
    panels: list[dict[str, Any]] = []
    for idx, (x, y, bw, bh) in enumerate(boxes):
        item: dict[str, Any] = {
            "panel_index": idx,
            "bbox": [int(x), int(y), int(bw), int(bh)],
            "bbox_xyxy": [int(x), int(y), int(x + bw), int(y + bh)],
            "width": int(bw),
            "height": int(bh),
        }
        if include_png_b64 or include_png_bytes:
            png_bytes = _encode_crop_png(cv2, bgr, (x, y, bw, bh))
            if include_png_b64:
                item["png_b64"] = base64.b64encode(png_bytes).decode("ascii")
            if include_png_bytes:
                item["png_bytes"] = png_bytes
        panels.append(item)
    return panels


def render_pdf_page_png(
    pdf_path: str | Path,
    page_0idx: int,
    *,
    dpi: int = 150,
    bbox: list[float] | tuple[float, float, float, float] | None = None,
) -> bytes:
    """Render one PDF page (or clipped bbox in PDF points) to lossless PNG bytes."""
    resolved = existing_file_path(pdf_path)
    if resolved is None:
        raise FileNotFoundError(str(pdf_path))
    import pymupdf

    with pymupdf.open(resolved) as doc:
        if page_0idx < 0 or page_0idx >= len(doc):
            raise IndexError(f"page_0idx {page_0idx} out of range [0, {len(doc)})")
        page = doc[page_0idx]
        clip = None
        if bbox is not None:
            if len(bbox) != 4:
                raise ValueError(f"bbox must have 4 coordinates, got {bbox!r}")
            clip = pymupdf.Rect(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        pix = page.get_pixmap(dpi=max(36, int(dpi)), clip=clip, alpha=False)
        return bytes(pix.tobytes("png"))


def segment_pdf_page_panels(
    pdf_path: str | Path,
    page_0idx: int,
    *,
    dpi: int = 150,
    include_png_b64: bool = True,
    max_panels: int = MAX_PANELS,
) -> list[dict[str, Any]]:
    """Render a PDF page at ``dpi`` and segment multi-panel figures into cropped PNG panels."""
    png_bytes = render_pdf_page_png(pdf_path, page_0idx, dpi=dpi)
    import cv2
    import numpy as np

    buf = np.frombuffer(png_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if bgr is None:
        return []
    panels = segment_image_panels(
        bgr,
        include_png_b64=include_png_b64,
        include_png_bytes=False,
        max_panels=max_panels,
    )
    for panel in panels:
        panel["page"] = int(page_0idx)
        panel["dpi"] = int(dpi)
    return panels


__all__ = [
    "_segment_panels",
    "render_pdf_page_png",
    "segment_image_panels",
    "segment_pdf_page_panels",
]
