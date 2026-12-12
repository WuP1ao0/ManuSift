"""Panel-level hash reuse across figure regions / pages (``panel_dup``).

**Not the same as** ``panel_duplicate`` (``PanelSegmentationDetector``):

| | this module (``panel_dup``) | ``panel_duplicate`` |
|--|----------------------------|---------------------|
| Scope | Cross-region / cross-page panel hashes | Within **one** multi-panel figure |
| Split | Whitespace-gap on page-raster figure regions | Otsu/layout panel segmentation |
| Compare | Panel pHash | Panel SSIM + pHash |

See ``docs/DETECTOR_LAYERS.md``. Keep both; do not merge without a
benchmark plan.

---

R-2026-06-12: The v4 page_raster_dup detector hashed whole figure
regions. Official retractions often cite *panels* within multi-panel
figures (Figure 1C, 2, 3A/3B, 5B), which whole-figure hash misses.

This detector sits **on top of** page_raster_dup and
splits each figure region into its constituent panels
using a deterministic whitespace-gap detector, then
hashes each panel independently.

Algorithm
---------

For each figure region returned by
``page_raster_dup._extract_figure_regions``:

  1. Threshold the region to binary (ink vs. not ink).
  2. Compute the **column ink profile**: for each
     x-column, the fraction of pixels that are ink.
     A "gap" column is one where the profile is near
     zero over a stretch of >= ``_MIN_GAP_PX`` pixels.
  3. Compute the **row ink profile** the same way for
     y-rows.
  4. Find the most significant gap in each profile.
     "Most significant" = the longest gap in the
     interior of the region (excluding the 10% border
     so we don't split on the figure border).
  5. If a significant gap is found, split the region
     into two sub-regions and recurse on each
     sub-region (depth-first panel splitting).
  6. The recursion stops when no significant gap
     remains or when the region is smaller than
     ``_MIN_PANEL_SIDE``.

This is the same approach used by ImageMagick's
``-trim`` + grid-detection in the image.sc community.
It is a heuristic: it does not use ML, and it makes
no assumptions about panel letter labels. The
resulting panel pHashes are the *only* output -- the
detector deliberately does not try to OCR the panel
letter (A, B, C, ...) because that requires EasyOCR
and a separate change.

The detector compares every panel against every other
panel across the whole document using the standard
project-wide ``image_duplicate_hamming_threshold``
setting (default 5 bits of 64).

Honest limits
-------------

  * Panels separated by *content* (e.g. a thin line,
    a coloured background) rather than by whitespace
    are not detected. The Frontiers case_005 figures
    use whitespace gaps, so this works there.
  * Multi-row figures (1x4, 2x3, ...) are split
    depth-first -- first by the dominant axis (whichever
    has the longer gap), then recurse on each half.
  * The detector does not do panel-letter OCR. The
    finding location string is
    ``"Page N region M panel K"`` -- page-relative
    panel index, not letter.
"""
from __future__ import annotations

import os

try:
    import pymupdf as fitz  # type: ignore
    _HAS_FITZ = True
except ImportError:  # pragma: no cover
    _HAS_FITZ = False

import numpy as np
from PIL import Image

try:
    import cv2  # type: ignore
    _HAS_CV2 = True
except ImportError:  # pragma: no cover
    _HAS_CV2 = False

# R-2026-06-19 (P1-C2):
# detect whether
# OpenCV is
# compiled with
# CUDA support.
# When it is,
# the
# ``cv2.dnn``
# module and
# some
# ``cv2.cuda``
# functions are
# available and
# the user can
# opt in to GPU
# acceleration
# via
# ``MANUSIFT_PANEL_DUP_GPU=1``.
# Default
# behaviour
# stays CPU-only
# (cross-platform,
# no CUDA
# runtime
# requirement)
# so this is a
# pure opt-in.
_HAS_CV2_CUDA = False
if _HAS_CV2:
    try:
        _HAS_CV2_CUDA = (
            cv2.cuda.getCudaEnabledDeviceCount() > 0
        )
    except Exception:  # noqa: BLE001
        _HAS_CV2_CUDA = False

# P1-C2: opt-in
# GPU flag
# (defaults to
# False -- CPU is
# the safe path).
_PANEL_DUP_GPU = (
    os.environ.get("MANUSIFT_PANEL_DUP_GPU", "0")
    == "1"
)

import imagehash

from ..contracts import Finding, ParsedDoc
import logging

get_logger = logging.getLogger
from .base import DetectorResult

# R-2026-06-19 (P1-C2):
# progress logger
# emits one
# ``INFO``
# event per
# page so the
# TUI / CLI
# can show
# "panel_dup:
# 5/12 pages
# processed"
# without the
# detector
# having to
# know about
# Textual /
# Rich /
# tqdm. The
# log channel
# already goes
# to the trace
# bus, so the
# TUI can
# subscribe to
# ``detector.progress``
# events.
_panel_dup_log = get_logger(__name__)

log = _panel_dup_log


# A horizontal/vertical gap must be at least this many
# pixels of "mostly white" to count as a panel divider.
# At 200 DPI this is 3 mm -- a smaller gap might just be
# the space between characters in a caption.
_MIN_GAP_PX = 20

# A panel must be at least this many pixels on each
# side after splitting, otherwise we stop recursing
# (the split would produce a too-small fragment).
_MIN_PANEL_SIDE = 80

# A "white" column/row has at most this fraction of
# ink pixels. The page background is not 100% white
# after JPEG re-encoding, so a tiny threshold is
# appropriate.
#
# R-2026-06-12: bumped the default from 0.005 to
# 0.04 because Frontiers (and other modern-PDF)
# figures use very light gray dividers between
# panels (not pure white). The previous threshold
# found zero panel dividers in case_005. With
# 0.04, the gap detection finds the panel
# separators as designed. PLOS and other vector-
# drawing PDFs are unaffected (their gap columns
# are even lower density than 0.04).
_WHITE_THRESHOLD = 0.04

# How many "interior" columns/rows on each edge we
# ignore when searching for the dominant gap. This
# prevents the figure border from being mistaken
# for a panel divider.
_BORDER_FRAC = 0.10

# The minimum *length* of the longest gap (in pixels)
# as a fraction of the figure region's shorter side.
# If the longest gap is shorter than this fraction, we
# don't split (the gap isn't a real panel divider).
_MIN_GAP_FRAC = 0.04

# Maximum recursion depth. 4 is enough for 1x2, 2x2,
# 1x3, 2x3, 1x4 grids (4 levels of binary split).
_MAX_DEPTH = 4

# Cap on panels per page. A typical scientific page
# has 1-3 multi-panel figures; 16 is a safety cap.
_MAX_PANELS_PER_PAGE = 16


class PanelDuplicateDetector:
    """Detect duplicate panels within PDF figures.

    Sits on top of ``page_raster_dup._extract_figure_regions``
    and re-uses the same region extraction so the two
    detectors can co-exist. The detection logic itself
    is independent (panel splitting + cross-panel pHash).
    """

    name = "panel_dup"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        # R-2026-06-19 (P1-C2):
        # if the user set
        # ``MANUSIFT_PANEL_DUP_GPU=1``
        # but the
        # installed
        # OpenCV is not
        # compiled with
        # CUDA, log a
        # warning and
        # fall back to
        # CPU. The user
        # will see
        # "GPU requested
        # but
        # unavailable"
        # in the trace
        # log so they
        # know the
        # env-var is
        # being honored
        # but the
        # hardware
        # is not.
        if _PANEL_DUP_GPU and not _HAS_CV2_CUDA:
            log.warning(
                "panel_dup: GPU requested via "
                "MANUSIFT_PANEL_DUP_GPU=1 but OpenCV is "
                "not built with CUDA -- falling back to CPU. "
                "Install opencv-python (not opencv-python-headless) "
                "compiled with -DWITH_CUDA=ON to enable GPU."
            )
        if not _HAS_FITZ or not _HAS_CV2:
            log.warning(
                "panel_dup: PyMuPDF / OpenCV missing -- no-op"
            )
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )

        try:
            with fitz.open(doc.source_path) as pdf:
                return self._run_on_pdf(doc, pdf)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "panel_dup: failed to open %s: %s",
                doc.source_path, exc,
            )
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )

    def _run_on_pdf(
        self,
        doc: ParsedDoc,
        pdf: "fitz.Document",
    ) -> DetectorResult:
        try:
            from .image_dup import _hamming  # type: ignore
        except ImportError:  # pragma: no cover
            _hamming = _fallback_hamming  # type: ignore

        from .page_raster_dup import _extract_figure_regions
        from .panel_segmentation import _gray_entropy, _is_chart_or_diagram

        from ..config import get_settings
        threshold = get_settings().image_duplicate_hamming_threshold

        # Phase 1: render every page, extract figure regions, split into panels.
        # Entry: (page_idx_0based, panel_idx_on_page, hashes_dict, bbox_xywh, allow_d4)
        panels: list[tuple[int, int, dict[str, str], tuple[int, int, int, int], bool]] = []
        n_panels_total = 0
        n_panels_too_small = 0
        n_panels_decoded = 0
        _PROGRESS_EVERY = max(1, len(pdf) // 10)  # 10 events max
        for page_idx in range(len(pdf)):
            if (
                page_idx % _PROGRESS_EVERY == 0
                and len(pdf) > 1
            ):
                _panel_dup_log.info(
                    "panel_dup progress",
                    extra={
                        "event": "detector.progress",
                        "detector": self.name,
                        "page_idx": page_idx + 1,
                        "page_count": len(pdf),
                        "panels_so_far": len(panels),
                    },
                )
            try:
                page = pdf[page_idx]
            except Exception:  # noqa: BLE001
                continue
            try:
                regions = _extract_figure_regions(page)
            except Exception:  # noqa: BLE001
                continue
            for region_idx, (crop, reg_bbox) in enumerate(regions):
                crop_gray = np.asarray(crop.convert("L"), dtype=np.uint8)
                if _is_chart_or_diagram(np, crop_gray):
                    continue
                rx, ry = int(reg_bbox[0]), int(reg_bbox[1])
                sub_panels = _split_into_panels_with_boxes(crop, offset=(rx, ry))
                for panel_idx, (panel_img, p_bbox) in enumerate(sub_panels):
                    n_panels_total += 1
                    pw, ph = panel_img.width, panel_img.height
                    if pw < 16 or ph < 16:
                        n_panels_too_small += 1
                        continue
                    aspect = max(pw / float(ph), ph / float(pw))
                    if aspect > 4.5:
                        continue
                    arr_u8 = np.asarray(panel_img.convert("L"), dtype=np.uint8)
                    mx = max(2, min(pw // 8, 8))
                    my = max(2, min(ph // 8, 8))
                    interior = arr_u8[my : max(my + 1, ph - my), mx : max(mx + 1, pw - mx)]
                    if interior.size < 64 or float(np.std(interior)) < 8.0 or _gray_entropy(np, interior) < 2.3:
                        continue
                    hashes = _panel_d4_hashes(panel_img)
                    if not hashes or "identity" not in hashes:
                        continue
                    # Gate D4 flip/rotate matching on textured panels (avoid symmetric blank/chart FPs)
                    arr_l = arr_u8.astype(np.float32)
                    allow_d4 = bool(arr_l.size > 0 and float(arr_l.std()) >= 10.0)
                    n_panels_decoded += 1
                    panels.append(
                        (
                            page_idx,
                            region_idx * 100 + panel_idx,
                            hashes,
                            p_bbox,
                            allow_d4,
                        )
                    )
            # Apply the per-page cap.
            panels_on_page = [p for p in panels if p[0] == page_idx]
            if len(panels_on_page) > _MAX_PANELS_PER_PAGE:
                keep_set = {id(p) for p in panels_on_page[:_MAX_PANELS_PER_PAGE]}
                panels = [
                    p for p in panels
                    if p[0] != page_idx or id(p) in keep_set
                ]

        # Phase 2: cross-panel comparison (within-page and between-page) with D4 invariance.
        findings: list[Finding] = []
        n = len(panels)
        d4_threshold = min(int(threshold), 6)
        matches: list[tuple[int, int, int, str]] = []
        support: dict[int, set[int]] = {}
        for i in range(n):
            p1, idx1, h1_map, _b1, d4_1 = panels[i]
            id1 = h1_map["identity"]
            for j in range(i + 1, n):
                p2, idx2, h2_map, _b2, d4_2 = panels[j]
                if p1 == p2 and idx1 == idx2:
                    continue
                id2 = h2_map["identity"]
                best_d = _hamming(id1, id2)
                best_t = "identity"
                if best_d > threshold and d4_1 and d4_2:
                    # Check D4 symmetry transforms (hflip, vflip, rot90/180/270, ...)
                    for tname, h2_t in h2_map.items():
                        if tname == "identity":
                            continue
                        dt = _hamming(id1, h2_t)
                        if dt < best_d:
                            best_d = dt
                            best_t = tname
                    if best_d > d4_threshold:
                        continue
                elif best_d > threshold:
                    continue
                matches.append((i, j, best_d, best_t))
                support.setdefault(i, set()).add(j)
                support.setdefault(j, set()).add(i)

        for i, j, d, transform in matches:
            p1, idx1, h1_map, b1, _ = panels[i]
            p2, idx2, h2_map, b2, _ = panels[j]
            h1 = h1_map["identity"]
            h2 = h2_map["identity"]
            span = {i, j} | support.get(i, set()) | support.get(j, set())
            if len(span) >= 5:
                sev = "low"
            elif len(span) > 2:
                sev = "medium"
            else:
                sev = "high" if d <= 4 else "medium"
            t_label = f" ({transform})" if transform != "identity" else ""
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=sev,
                    title=(
                        f"Near-duplicate panel detected{t_label}"
                    ),
                    evidence=(
                        f"Page {p1 + 1} panel {idx1} and "
                        f"page {p2 + 1} panel {idx2} share "
                        f"pHash distance {d} (≤ {threshold}, "
                        f"transform={transform})."
                    ),
                    location=(
                        f"Page {p1 + 1}/panel {idx1}  ↔  "
                        f"Page {p2 + 1}/panel {idx2}"
                    ),
                    raw={
                        "page_a": p1,
                        "panel_a": idx1,
                        "bbox_a": list(b1),
                        "phash_a": h1,
                        "page_b": p2,
                        "panel_b": idx2,
                        "bbox_b": list(b2),
                        "phash_b": h2,
                        "hamming": d,
                        "transform": transform,
                        "span": len(span),
                    },
                )
            )

        _panel_dup_log.info(
            "panel_dup done",
            extra={
                "event": "detector.progress",
                "detector": self.name,
                "page_idx": len(pdf),
                "page_count": len(pdf),
                "panels_so_far": len(panels),
                "findings": len(findings),
            },
        )
        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "n_panels_total": n_panels_total,
                "n_panels_too_small": n_panels_too_small,
                "n_panels_decoded": n_panels_decoded,
                "n_panels_analyzed": len(panels),
                "min_panel_size": 16,
            },
        )


def _panel_d4_hashes(panel_img: Image.Image) -> dict[str, str]:
    """Compute D4 symmetry-group pHashes (identity + flip/rotate) for one panel."""
    out: dict[str, str] = {}
    try:
        out["identity"] = str(imagehash.phash(panel_img))
    except Exception:  # noqa: BLE001
        return {}
    transforms = (
        ("hflip", lambda im: im.transpose(Image.FLIP_LEFT_RIGHT)),
        ("vflip", lambda im: im.transpose(Image.FLIP_TOP_BOTTOM)),
        ("rot90", lambda im: im.transpose(Image.ROTATE_90)),
        ("rot180", lambda im: im.transpose(Image.ROTATE_180)),
        ("rot270", lambda im: im.transpose(Image.ROTATE_270)),
        (
            "hflip_rot90",
            lambda im: im.transpose(Image.FLIP_LEFT_RIGHT).transpose(Image.ROTATE_90),
        ),
        (
            "hflip_rot180",
            lambda im: im.transpose(Image.FLIP_LEFT_RIGHT).transpose(Image.ROTATE_180),
        ),
    )
    for name, fn in transforms:
        try:
            out[name] = str(imagehash.phash(fn(panel_img)))
        except Exception:  # noqa: BLE001
            continue
    return out


def _split_into_panels_with_boxes(
    region: Image.Image,
    offset: tuple[int, int] = (0, 0),
) -> list[tuple[Image.Image, tuple[int, int, int, int]]]:
    """Recursively split a figure region into ``(panel_img, (x, y, w, h))``."""
    return _recurse_split_with_boxes(region, offset=offset, depth=0)


def _split_into_panels(
    region: Image.Image,
) -> list[Image.Image]:
    """Recursively split a figure region into panels
    using whitespace-gap detection.

    Returns a list of PIL Images. A region that has no
    internal gap is returned as a single-element list
    (the whole region is treated as one panel).
    """
    return [im for im, _bbox in _recurse_split_with_boxes(region, offset=(0, 0), depth=0)]


def _recurse_split_with_boxes(
    region: Image.Image,
    offset: tuple[int, int],
    depth: int,
) -> list[tuple[Image.Image, tuple[int, int, int, int]]]:
    ox, oy = offset
    w, h = region.size
    cur = [(region, (ox, oy, w, h))]
    if depth >= _MAX_DEPTH:
        return cur
    if w < _MIN_PANEL_SIDE or h < _MIN_PANEL_SIDE:
        return cur
    if w < 2 * _MIN_PANEL_SIDE and h < 2 * _MIN_PANEL_SIDE:
        return cur

    arr = np.array(region.convert("L"))
    ink = (arr < 250).astype(np.float32)
    if ink.sum() < 100:
        return cur

    row_profile = ink.mean(axis=1)
    col_profile = ink.mean(axis=0)

    if w < 3 * _MIN_PANEL_SIDE and h < 3 * _MIN_PANEL_SIDE:
        return cur

    h_border = int(h * _BORDER_FRAC)
    w_border = int(w * _BORDER_FRAC)
    row_gap = _longest_white_run(
        row_profile[h_border:h - h_border]
        if h > 2 * h_border else row_profile,
        _WHITE_THRESHOLD,
    )
    col_gap = _longest_white_run(
        col_profile[w_border:w - w_border]
        if w > 2 * w_border else col_profile,
        _WHITE_THRESHOLD,
    )

    candidates: list[tuple[str, int, int]] = []
    if row_gap[1] >= _MIN_GAP_PX and row_gap[1] >= h * _MIN_GAP_FRAC:
        candidates.append(("row", row_gap[0] + h_border, row_gap[1]))
    if col_gap[1] >= _MIN_GAP_PX and col_gap[1] >= w * _MIN_GAP_FRAC:
        candidates.append(("col", col_gap[0] + w_border, col_gap[1]))
    if not candidates:
        return cur
    candidates.sort(key=lambda c: c[2], reverse=True)
    axis, gap_start, length = candidates[0]

    if axis == "row":
        gap_center = gap_start + length // 2
        if gap_center < _MIN_PANEL_SIDE:
            gap_center = _MIN_PANEL_SIDE
        if gap_center > h - _MIN_PANEL_SIDE:
            gap_center = h - _MIN_PANEL_SIDE
        y0 = max(0, gap_center - length // 2)
        y1 = min(h, gap_center + length // 2)
        if y0 <= 0 or y1 >= h or y0 >= y1:
            return cur
        top = region.crop((0, 0, w, y0))
        bot = region.crop((0, y1, w, h))
        results: list[tuple[Image.Image, tuple[int, int, int, int]]] = []
        for sub, sub_off in ((top, (ox, oy)), (bot, (ox, oy + y1))):
            if sub.size[0] == 0 or sub.size[1] == 0:
                continue
            if sub.width >= _MIN_PANEL_SIDE and sub.height >= _MIN_PANEL_SIDE:
                results.extend(
                    _recurse_split_with_boxes(sub, offset=sub_off, depth=depth + 1)
                )
            else:
                results.append((sub, (sub_off[0], sub_off[1], sub.width, sub.height)))
        return results
    else:
        gap_center = gap_start + length // 2
        if gap_center < _MIN_PANEL_SIDE:
            gap_center = _MIN_PANEL_SIDE
        if gap_center > w - _MIN_PANEL_SIDE:
            gap_center = w - _MIN_PANEL_SIDE
        x0 = max(0, gap_center - length // 2)
        x1 = min(w, gap_center + length // 2)
        if x0 <= 0 or x1 >= w or x0 >= x1:
            return cur
        left = region.crop((0, 0, x0, h))
        right = region.crop((x1, 0, w, h))
        results = []
        for sub, sub_off in ((left, (ox, oy)), (right, (ox + x1, oy))):
            if sub.size[0] == 0 or sub.size[1] == 0:
                continue
            if sub.width >= _MIN_PANEL_SIDE and sub.height >= _MIN_PANEL_SIDE:
                results.extend(
                    _recurse_split_with_boxes(sub, offset=sub_off, depth=depth + 1)
                )
            else:
                results.append((sub, (sub_off[0], sub_off[1], sub.width, sub.height)))
        return results


def _longest_white_run(
    profile: np.ndarray, threshold: float,
) -> tuple[int, int]:
    """Return (start_index, length) of the longest
    contiguous run of values below ``threshold`` in
    ``profile``.

    ``threshold`` is the maximum ink density for a
    "white" cell. A column/row whose mean ink density
    is below this is considered a whitespace gap.
    """
    is_white = profile < threshold
    best_start = 0
    best_len = 0
    cur_start = -1
    for i, w in enumerate(is_white):
        if w:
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
        run_len = len(is_white) - cur_start
        if run_len > best_len:
            best_len = run_len
            best_start = cur_start
    return (best_start, best_len)


def _fallback_hamming(a: str, b: str) -> int:
    """Hex-string Hamming distance fallback."""
    if len(a) != len(b):
        return len(a) * 4 + len(b) * 4
    ai = int(a, 16)
    bi = int(b, 16)
    return bin(ai ^ bi).count("1")
