"""Within-figure panel segmentation + reuse (``panel_duplicate``).

Registry name: ``panel_duplicate`` (class ``PanelSegmentationDetector``).

**Not the same as** ``panel_dup``:

| | this module (``panel_duplicate``) | ``panel_dup`` |
|--|----------------------------------|---------------|
| Scope | Panels **inside one** extracted figure | Across pages / figure regions |
| Split | Otsu / layout segmentation | Whitespace-gap on raster regions |
| Compare | SSIM + pHash between panels | Panel pHash across splits |

See ``docs/DETECTOR_LAYERS.md``.

---

P3.1: Scientific figures often contain multiple *panels* (a, b, c, d).
A common fraud signal is that two panels in the **same** figure are
near-duplicates. Detecting that requires *first* identifying panels,
*then* comparing them. Other panels provide a negative control.

This module layers a panel
*segmenter* and a
panel-vs-panel comparator
on top of the existing
SSIM tool. The segmenter:

  1. Reads the image as
     grayscale.
  2. Thresholds it with
     Otsu's method to
     separate "white"
     panels from a "black"
     background (or vice
     versa, depending on
     the figure).
  3. Calls
     ``cv2.findContours``
     on the binary mask to
     find the panel
     boundaries.
  4. Picks the top-N
     largest contours and
     uses
     ``cv2.boundingRect``
     to recover the
     axis-aligned bounding
     boxes of the panels.

The comparator then runs
the SSIM metric (or the
cheaper pHash Hamming
distance) on every pair of
panels and emits a finding
when two panels are
visually near-duplicates.

The detector is read-only.
It does not save the panel
images to disk; it only
reports the bounding boxes
and the SSIM scores.

Borrowed from the
``findContours`` recipe
in the OpenCV docs and
the panel-segmentation
step in the
``ImageTwin`` service
(Springer 2026).
"""
from __future__ import annotations

import json
from importlib.util import find_spec
from typing import Any

_HAS_NUMPY = find_spec("numpy") is not None
_HAS_CV2 = find_spec("cv2") is not None

from ..contracts import Finding, ParsedDoc
from ..runtime_cache import (
    fast_phash_hex,
    fast_ssim_gray,
    is_synthetic_chart_cached,
    is_synthetic_chart_fast,
    read_scaled_gray_cached,
)
from .base import DetectorResult


# Tunable constants.
MIN_PANEL_AREA_FRACTION: float = 0.01
# The minimum number of
# panels required to flag
# a duplicate. A figure
# with one panel cannot
# contain a duplicate.
MIN_PANEL_COUNT: int = 2
# SSIM threshold below
# which two panels are
# considered different.
# Higher = more
# conservative; we use
# the same 0.85 as the
# image-level SSIM
# detector.
# Slightly below whole-image SSIM (0.85) so panel crops that
# share a gel/blot with mild brightness shift still fire.
SSIM_THRESHOLD: float = 0.78
# pHash Hamming gate as a second metric when SSIM under-scores
# re-encoded SEM / gel crops.
PANEL_PHASH_HAMMING: int = 10
# Maximum number of
# panels to consider per
# image. A figure with
# more than this is
# either a poster or
# anomalously busy.
MAX_PANELS: int = 16


def _load_numpy() -> Any | None:
    if not _HAS_NUMPY:
        return None
    import numpy as np

    return np


def _load_cv2() -> Any | None:
    if not _HAS_CV2:
        return None
    import cv2  # type: ignore

    return cv2


def _gray_entropy(np: Any, gray: Any) -> float:
    if gray.size == 0:
        return 0.0
    hist = np.bincount(gray.ravel().astype(np.uint8, copy=False), minlength=256)
    probs = hist[hist > 0].astype(np.float64) / float(gray.size)
    return float(-(probs * np.log2(probs)).sum())


def _is_chart_or_diagram(np: Any, gray: Any) -> bool:
    """Detect clean bar charts / synthetic diagrams so chart bars aren't treated as panels."""
    if gray.ndim != 2 or gray.shape[0] < 32 or gray.shape[1] < 32:
        return False
    g = gray.astype(np.int16, copy=False)
    dx = np.abs(np.diff(g, axis=1))
    dy = np.abs(np.diff(g, axis=0))
    flat_frac = float(((dx[:-1, :] <= 2) & (dy[:, :-1] <= 2)).mean())
    ent = _gray_entropy(np, gray)
    qhist = np.bincount((gray // 8).ravel().astype(np.uint8, copy=False), minlength=32)
    top4_frac = float(np.sort(qhist)[-4:].sum() / float(gray.size))
    if ent < 2.6:
        return True
    if flat_frac >= 0.72 and (top4_frac >= 0.70 or ent < 3.6):
        return True
    return False


def _filter_panel_boxes(
    np: Any,
    gray: Any,
    boxes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """Reject tiny fragments, skinny chart bars, solid fills, and full-frame boxes."""
    h, w = gray.shape[:2]
    total = float(max(1, h * w))
    min_area = total * MIN_PANEL_AREA_FRACTION
    max_area = total * 0.90
    valid: list[tuple[int, int, int, int]] = []
    for x, y, bw, bh in boxes:
        if bw < 36 or bh < 36:
            continue
        area = float(bw * bh)
        if area < min_area or area > max_area:
            continue
        # Reject skinny bar-chart bars / axis strips / thin dividers
        aspect = max(bw / float(bh), bh / float(bw))
        if aspect > 4.5:
            continue
        # Inspect inset interior to exclude outlines / JPEG edge ringing:
        # solid-fill chart bars have near-zero interior std & entropy.
        mx = max(2, min(bw // 8, 8))
        my = max(2, min(bh // 8, 8))
        interior = gray[y + my : y + bh - my, x + mx : x + bw - mx]
        if interior.size < 64:
            continue
        if float(np.std(interior)) < 8.0:
            continue
        if _gray_entropy(np, interior) < 2.3:
            continue
        valid.append((int(x), int(y), int(bw), int(bh)))
    # Sort largest first, cap at MAX_PANELS
    valid.sort(key=lambda b: -(b[2] * b[3]))
    return valid[:MAX_PANELS]


def _longest_gutter_run(
    profile: Any,
    threshold: float,
) -> tuple[int, int]:
    """Return ``(start, length)`` of longest contiguous run where ``profile < threshold``."""
    is_gap = profile < threshold
    best_start = 0
    best_len = 0
    cur_start = -1
    for i, val in enumerate(is_gap):
        if val:
            if cur_start < 0:
                cur_start = i
        else:
            if cur_start >= 0:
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
    """Recursively split ``box`` along interior low-foreground gutters."""
    x, y, bw, bh = _trim_box(np, fg_mask, *box)
    if depth >= max_depth or (bw < 80 and bh < 80):
        return [(x, y, bw, bh)]
    sub = fg_mask[y : y + bh, x : x + bw]
    if float(sub.mean()) < 0.02:
        return [(x, y, bw, bh)]
    row_prof = sub.mean(axis=1)
    col_prof = sub.mean(axis=0)
    hb = max(4, int(bh * 0.10))
    wb = max(4, int(bw * 0.10))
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
        y0 = start
        y1 = start + length
        if y0 < 36 or (bh - y1) < 36:
            return [(x, y, bw, bh)]
        return _gutter_projection_split(
            np, fg_mask, (x, y, bw, y0), depth=depth + 1, max_depth=max_depth
        ) + _gutter_projection_split(
            np,
            fg_mask,
            (x, y + y1, bw, bh - y1),
            depth=depth + 1,
            max_depth=max_depth,
        )
    else:
        x0 = start
        x1 = start + length
        if x0 < 36 or (bw - x1) < 36:
            return [(x, y, bw, bh)]
        return _gutter_projection_split(
            np, fg_mask, (x, y, x0, bh), depth=depth + 1, max_depth=max_depth
        ) + _gutter_projection_split(
            np,
            fg_mask,
            (x + x1, y, bw - x1, bh),
            depth=depth + 1,
            max_depth=max_depth,
        )


def _border_connected_panels(
    cv2: Any,
    np: Any,
    bg_cand: Any,
) -> list[tuple[int, int, int, int]]:
    """Find panel bounding boxes as foreground islands surrounded by border-connected background."""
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
) -> list[tuple[int, int, int, int]]:
    """Segment multi-panel figure using border-connected background + gutter projection.

    Replaces the fragile Otsu ``mean(binary) > 200`` heuristic (which failed on
    dark microscopy panels on white canvases and segmented clean bar charts into
    individual bars). Supports both light-gutter (white/gray canvas) and
    dark-gutter (black fluorescence canvas) layouts, with solid-fill/chart-bar
    rejection.
    """
    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None:
        return []
    if gray is None or gray.ndim != 2:
        return []
    h, w = gray.shape[:2]
    if h < 64 or w < 64:
        return []
    if _is_chart_or_diagram(np, gray):
        return []

    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    bg_med = float(np.median(border))

    # Build ordered (mode, bg_mask) attempts: match actual border tone first,
    # then try dark-gutter fallback.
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
        # Strategy 1: border-connected background flood-fill
        raw_boxes = _border_connected_panels(cv2, np, bg_cand)
        filtered = _filter_panel_boxes(np, gray, raw_boxes)
        if len(filtered) >= MIN_PANEL_COUNT:
            return filtered

        # Strategy 2: recursive gutter projection (works even when panels touch edges)
        fg_mask = (~bg_cand).astype(np.float32)
        proj_boxes = _gutter_projection_split(np, fg_mask, (0, 0, w, h))
        filtered = _filter_panel_boxes(np, gray, proj_boxes)
        if len(filtered) >= MIN_PANEL_COUNT:
            return filtered

    return []


def _has_split_divider(np: Any, gray: Any, axis: str) -> bool:
    """True when there is an actual gutter or divider line near the midpoint.

    Prevents ``_grid_panel_boxes`` from arbitrarily slicing a single continuous
    Western blot or gel in half when no panel separator exists.
    """
    h, w = gray.shape[:2]
    if axis == "v":
        c0 = max(1, int(w * 0.45))
        c1 = min(w - 1, int(w * 0.55))
        if c1 <= c0:
            return False
        strip = gray[:, c0:c1]
        col_means = strip.mean(axis=0)
        col_stds = strip.std(axis=0)
        # Uniform white/black gutter or low-variance divider column
        if bool(np.any((col_means >= 235.0) & (col_stds <= 15.0))):
            return True
        if bool(np.any((col_means <= 20.0) & (col_stds <= 15.0))):
            return True
        if bool(np.any(col_stds <= 4.0)):
            return True
        return False
    else:
        r0 = max(1, int(h * 0.45))
        r1 = min(h - 1, int(h * 0.55))
        if r1 <= r0:
            return False
        strip = gray[r0:r1, :]
        row_means = strip.mean(axis=1)
        row_stds = strip.std(axis=1)
        if bool(np.any((row_means >= 235.0) & (row_stds <= 15.0))):
            return True
        if bool(np.any((row_means <= 20.0) & (row_stds <= 15.0))):
            return True
        if bool(np.any(row_stds <= 4.0)):
            return True
        return False


def _grid_panel_boxes(
    gray: Any,
) -> list[tuple[int, int, int, int]]:
    """Fallback: fixed 1×2 / 2×1 / 2×2 grids when contour/gutter split fails.

    Only activates on axes where a real visual divider / gutter exists near
    the midpoint so single continuous blots/gels are not arbitrarily sliced.
    """
    h, w = gray.shape[:2]
    if h < 64 or w < 64:
        return []
    np = _load_numpy()
    if np is None:
        return []
    if _is_chart_or_diagram(np, gray):
        return []

    has_v = _has_split_divider(np, gray, "v")
    has_h = _has_split_divider(np, gray, "h")
    candidates: list[list[tuple[int, int, int, int]]] = []
    if has_v and has_h:
        candidates.append(
            [
                (0, 0, w // 2, h // 2),
                (w // 2, 0, w - w // 2, h // 2),
                (0, h // 2, w // 2, h - h // 2),
                (w // 2, h // 2, w - w // 2, h - h // 2),
            ]
        )
    if has_v:
        candidates.append(
            [(0, 0, w // 2, h), (w // 2, 0, w - w // 2, h)]
        )
    if has_h:
        candidates.append(
            [(0, 0, w, h // 2), (0, h // 2, w, h - h // 2)]
        )
    if not candidates:
        return []

    best: list[tuple[int, int, int, int]] = []
    best_score = -1.0
    for boxes in candidates:
        filtered = _filter_panel_boxes(np, gray, boxes)
        if len(filtered) != len(boxes):
            continue
        vars_: list[float] = []
        ok = True
        for x, y, bw, bh in boxes:
            if bw < 32 or bh < 32:
                ok = False
                break
            cell = gray[y : y + bh, x : x + bw]
            vars_.append(float(np.std(cell)))
        if not ok or not vars_:
            continue
        if min(vars_) < 8.0:
            continue
        # Prefer 2x2 when both dividers are present and all 4 cells are textured
        bonus = 1.25 if len(boxes) == 4 else 1.0
        score = float(min(vars_) * (sum(vars_) / len(vars_)) * bonus)
        if score > best_score:
            best_score = score
            best = boxes
    return best


_D4_TRANSFORMS: tuple[str, ...] = (
    "identity",
    "hflip",
    "vflip",
    "rot90",
    "rot180",
    "rot270",
    "hflip_rot90",
    "hflip_rot180",
)


def _apply_d4(np: Any, arr: Any, transform: str) -> Any:
    if transform == "identity":
        return arr
    if transform == "hflip":
        return np.fliplr(arr)
    if transform == "vflip":
        return np.flipud(arr)
    if transform == "rot90":
        return np.rot90(arr, 1)
    if transform == "rot180":
        return np.rot90(arr, 2)
    if transform == "rot270":
        return np.rot90(arr, 3)
    if transform == "hflip_rot90":
        return np.rot90(np.fliplr(arr), 1)
    if transform == "hflip_rot180":
        return np.rot90(np.fliplr(arr), 2)
    return arr


def _panel_d4_phashes(np: Any, arr: Any) -> dict[str, str]:
    """Compute D4 symmetry-group pHashes via fast OpenCV DCT."""
    out: dict[str, str] = {}
    if arr is None or arr.size == 0:
        return out
    a2 = np.asarray(arr, dtype=np.uint8)
    for tname in _D4_TRANSFORMS:
        h = fast_phash_hex(_apply_d4(np, a2, tname), min_side=16)
        if h:
            out[tname] = h
    return out


def _hamming_hex(ha: str, hb: str) -> int | None:
    if not ha or not hb or len(ha) != len(hb):
        return None
    return bin(int(ha, 16) ^ int(hb, 16)).count("1")


def _best_d4_phash(
    hashes_a: dict[str, str],
    hashes_b: dict[str, str],
) -> tuple[int | None, str]:
    """Return ``(min_hamming, transform_name)`` across D4 transforms of B vs identity A."""
    id_a = hashes_a.get("identity")
    if not id_a:
        return None, "identity"
    best_d: int | None = None
    best_t = "identity"
    for tname in _D4_TRANSFORMS:
        hb = hashes_b.get(tname)
        if not hb:
            continue
        d = _hamming_hex(id_a, hb)
        if d is None:
            continue
        if best_d is None or d < best_d:
            best_d = d
            best_t = tname
    return best_d, best_t


def _panel_phash_distance(a: Any, b: Any) -> int | None:
    """Hamming distance between pHashes of two grayscale crops."""
    try:
        import imagehash
        from PIL import Image
        import numpy as np

        def _to_pil(arr: Any) -> Image.Image:
            if hasattr(arr, "dtype"):
                a2 = np.asarray(arr)
                if a2.ndim == 2:
                    return Image.fromarray(a2.astype("uint8"), mode="L")
                return Image.fromarray(a2.astype("uint8"))
            return Image.fromarray(arr)

        ha = str(imagehash.phash(_to_pil(a)))
        hb = str(imagehash.phash(_to_pil(b)))
        if len(ha) != len(hb):
            return None
        return bin(int(ha, 16) ^ int(hb, 16)).count("1")
    except Exception:  # noqa: BLE001
        return None


class PanelSegmentationDetector:
    """For every image in the document, segment panels and
    compare pairs via SSIM + pHash (contour or grid)."""

    name = "panel_duplicate"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _HAS_NUMPY:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )
        np = _load_numpy()
        if np is None:
            return DetectorResult(detector=self.name, findings=[], ok=True)

        findings: list[Finding] = []
        seen_paths: set[str] = set()
        for i, img in enumerate(doc.images):
            path = img.image_path
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            if is_synthetic_chart_cached(path, doc=doc):
                continue
            scaled = read_scaled_gray_cached(path, max_side=512, doc=doc)
            if scaled is None:
                continue
            gray, scale = scaled
            boxes = _segment_panels(gray)
            method = "gutter_contour"
            if len(boxes) < MIN_PANEL_COUNT:
                boxes = _grid_panel_boxes(gray)
                method = "grid"
            if len(boxes) < MIN_PANEL_COUNT:
                continue
            boxes = boxes[:8]
            panels: list[Any] = []
            panel_hashes: list[dict[str, str]] = []
            valid_boxes: list[tuple[int, int, int, int]] = []
            for x, y, w, h in boxes:
                crop = gray[y : y + h, x : x + w]
                if crop.size == 0 or is_synthetic_chart_fast(crop):
                    continue
                panels.append(crop)
                panel_hashes.append(_panel_d4_phashes(np, crop))
                valid_boxes.append((x, y, w, h))

            inv = (1.0 / scale) if scale > 0 else 1.0
            for a in range(len(panels)):
                for b in range(a + 1, len(panels)):
                    ph_d, best_transform = _best_d4_phash(
                        panel_hashes[a], panel_hashes[b]
                    )
                    if ph_d is not None and ph_d > 16:
                        continue
                    id_ssim = float(fast_ssim_gray(panels[a], panels[b]))
                    score = id_ssim
                    transform = "identity"
                    if best_transform != "identity":
                        transformed_b = _apply_d4(np, panels[b], best_transform)
                        t_ssim = float(fast_ssim_gray(panels[a], transformed_b))
                        id_ph = _hamming_hex(
                            panel_hashes[a].get("identity", ""),
                            panel_hashes[b].get("identity", ""),
                        )
                        if (
                            t_ssim > id_ssim + 0.03
                            or (
                                ph_d is not None
                                and (id_ph is None or ph_d < id_ph - 4)
                            )
                        ):
                            score = t_ssim
                            transform = best_transform
                        elif id_ph is not None:
                            ph_d = id_ph

                    ph_gate = (
                        PANEL_PHASH_HAMMING
                        if transform == "identity"
                        else min(PANEL_PHASH_HAMMING, 8)
                    )
                    ssim_hit = score >= SSIM_THRESHOLD
                    phash_hit = ph_d is not None and ph_d <= ph_gate
                    if not ssim_hit and not phash_hit:
                        continue
                    if ssim_hit and score >= 0.96 and (ph_d is None or ph_d <= 6):
                        severity = "high"
                    else:
                        severity = "medium"

                    t_note = f" [{transform}]" if transform != "identity" else ""
                    box_a_orig = [int(round(v * inv)) for v in valid_boxes[a]]
                    box_b_orig = [int(round(v * inv)) for v in valid_boxes[b]]
                    raw_payload: dict[str, Any] = {
                        "kind": "panel_duplicate",
                        "page": img.page,
                        "index": img.index,
                        "image_index": img.index,
                        "panel_a": box_a_orig,
                        "panel_b": box_b_orig,
                        "ssim": round(float(score), 4),
                        "ssim_score": round(float(score), 4),
                        "phash": ph_d,
                        "phash_hamming": ph_d,
                        "transform": transform,
                        "segment_method": method,
                    }
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=severity,
                            title=(
                                f"Panels {a + 1} and {b + 1} in image {img.index} "
                                f"on page {img.page + 1} are near-duplicates{t_note} "
                                f"(SSIM={score:.3f}"
                                f"{'' if ph_d is None else f', pHash={ph_d}'})"
                            ),
                            location=(
                                f"Page {img.page + 1} / image {img.index}, "
                                f"panels ({tuple(box_a_orig)}, {tuple(box_b_orig)})"
                            ),
                            evidence=json.dumps(raw_payload),
                            raw=raw_payload,
                        )
                    )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )
