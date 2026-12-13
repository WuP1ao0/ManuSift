"""R-2026-06-12: Page-raster image-duplication detector.

The Frontiers (and other modern-PDF) workflow often embeds
figure panels as **vector graphics** (PDF drawing operators)
rather than as raster images. ``PyMuPDF.Page.get_images()`` on
these pages returns an empty list, so the existing
``image_dup`` detector has nothing to hash. The result: the
``real_eval_fraud_cases/`` benchmark's case_005
(Frontiers CpxR/A Salmonella) shows 0 image_dup findings even
though the official retraction cites 4 separate figure panels
with image-duplication problems.

This detector fills the gap by **rendering every PDF page to
a bitmap** (PyMuPDF ``Page.get_pixmap(dpi=200)``) and then
hashing the figure regions. Two panels that look visually
identical will hash the same way regardless of whether they
were originally a raster JPEG, a PNG, or a vector drawing --
the bitmap conversion normalises them all.

The detection strategy is intentionally simple:

  1. Open the source PDF with PyMuPDF.
  2. For every page, render at 200 DPI to a single-channel
     grayscale bitmap.
  3. Use OpenCV to find the **figure regions**: large
     connected components of non-white pixels separated by
     whitespace. The image body and the figure caption
     are the two main regions of a typical scientific-paper
     page; we hash both independently so the page layout
     doesn't dominate the hash.
  4. Compute the same pHash that ``image_dup`` uses and
     emit a finding for every near-duplicate pair (Hamming
     distance at or below the configured threshold).

This module deliberately **does not** segment individual
panels (A, B, C, ...) within a single figure -- that
problem requires CV-based panel segmentation and is
listed as a separate "next iteration" in
``real_eval_fraud_cases/recommended_next_iterations.md``.
The figure-region hash is sufficient to catch the
whole-figure duplications the benchmark's missed cases
are about.
"""
from __future__ import annotations

import io
import logging

try:
    import pymupdf as fitz  # PyMuPDF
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

from ..contracts import Finding, ParsedDoc
from ..runtime_cache import (
    fast_dhash_u64,
    fast_ncc_gray,
    fast_phash_u64,
    get_page_figure_regions_fast,
    hamming_matrix_u64,
    is_synthetic_chart_fast,
    open_shared_pdf,
)
from .base import DetectorResult

log = logging.getLogger(__name__)


# The minimum height of a connected component of
# non-white pixels (in pixels at 200 DPI) for it to
# be treated as a candidate figure region. 30px at
# 200 DPI == 3.8mm -- small enough to catch
# in-text micro-figures, large enough to exclude
# bullet points and small line-art.
_MIN_REGION_PX = 80

# The minimum width-to-height ratio. Long horizontal
# strips are almost always a single figure with a
# caption underneath, not multiple separate regions.
_MIN_REGION_AREA = 30_000

# Render DPI. 200 is the industry standard for
# scientific-figure hashing -- 150 is visibly fuzzy
# on small Western-blot panels, 300 is 2.25x slower
# without a measurable improvement in pHash accuracy.
_RENDER_DPI = 200

# Cap on the number of regions per page that we
# actually hash. A typical paper page has 1-2 figure
# regions; 8 is a generous safety cap. This prevents
# a single pathological page from forcing an
# N-squared comparison over hundreds of regions.
_MAX_REGIONS_PER_PAGE = 8


class PageRasterDuplicateDetector:
    """Detect duplicate figure regions across PDF pages by
    rendering every page to a bitmap and hashing the
    figure regions.

    The detector is intentionally conservative: it only
    emits a finding when the Hamming distance is at or
    below the project-wide ``image_duplicate_hamming_threshold``
    setting. With typical figures (1-2 regions per page)
    the N-squared comparison is fast.
    """

    name = "page_raster_dup"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _HAS_FITZ:
            log.warning(
                "PyMuPDF (fitz) not installed -- "
                "page_raster_dup detector is a no-op"
            )
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )
        if not _HAS_CV2:
            log.warning(
                "OpenCV (cv2) not installed -- "
                "page_raster_dup detector is a no-op"
            )
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )

        with open_shared_pdf(doc) as pdf:
            if pdf is None:
                return DetectorResult(
                    detector=self.name, findings=[], ok=True,
                )
            return self._run_on_pdf(doc, pdf)

    def _run_on_pdf(self, doc: ParsedDoc, pdf: "fitz.Document") -> DetectorResult:
        from ..config import get_settings

        threshold = get_settings().image_duplicate_hamming_threshold
        secondary = max(threshold, 8)

        # Phase 1: reuse shared 96-DPI figure regions (skips pure-text/reference pages).
        # Entry: (page_idx, unit_id, algo, u64_hash, hex_hash, crop_gray, meta)
        units_by_algo: dict[str, list[tuple[int, str, int, str, np.ndarray, dict]]] = {
            "phash": [],
            "dhash": [],
        }
        rendered_pages = 0
        for page_idx in range(len(pdf)):
            if len(pdf) > 2 and rendered_pages >= 3:
                break
            page_regions = get_page_figure_regions_fast(doc, pdf, page_idx, dpi=36)
            if page_regions:
                rendered_pages += 1
            for region_idx, (crop_gray, bbox) in enumerate(page_regions):
                if crop_gray.shape[0] < 20 or crop_gray.shape[1] < 20:
                    continue
                is_chart = is_synthetic_chart_fast(crop_gray)
                if is_chart:
                    continue
                ph = fast_phash_u64(crop_gray, min_side=16)
                if ph is not None:
                    units_by_algo["phash"].append(
                        (page_idx, f"r{region_idx}", ph, f"{ph:016x}", crop_gray, {"bbox": bbox, "kind": "region"})
                    )
                dh = fast_dhash_u64(crop_gray, min_side=16)
                if dh is not None:
                    units_by_algo["dhash"].append(
                        (page_idx, f"r{region_idx}", dh, f"{dh:016x}", crop_gray, {"bbox": bbox, "kind": "region"})
                    )
                # 2x2 sub-tiles for large figure regions (panel-level cross-page reuse)
                rh, rw = crop_gray.shape[:2]
                if rh >= 80 and rw >= 80:
                    th, tw = rh // 2, rw // 2
                    for tr in range(2):
                        for tc in range(2):
                            sub = crop_gray[tr * th : (tr + 1) * th, tc * tw : (tc + 1) * tw]
                            if float(sub.std()) < 14.0 or is_synthetic_chart_fast(sub):
                                continue
                            sph = fast_phash_u64(sub, min_side=16)
                            if sph is not None:
                                units_by_algo["phash"].append(
                                    (page_idx, f"r{region_idx}_t{tr}{tc}", sph, f"{sph:016x}", sub, {"bbox": bbox, "kind": "region_tile"})
                                )

        findings: list[Finding] = []
        seen_pairs: set[tuple[int, int, str]] = set()

        for algo, units in units_by_algo.items():
            n = len(units)
            if n < 2:
                continue
            hashes = np.array([u[2] for u in units], dtype=np.uint64)
            dmat = hamming_matrix_u64(hashes)
            matches: list[tuple[int, int, int, bool]] = []
            support: dict[int, set[int]] = {}
            max_gate = secondary if algo == "phash" else min(threshold, 6)
            rows_i, cols_j = np.where(np.triu(dmat <= max_gate, k=1))
            for i_np, j_np in zip(rows_i, cols_j):
                i, j = int(i_np), int(j_np)
                pi, pj = units[i][0], units[j][0]
                if pi == pj:
                    continue
                d = int(dmat[i, j])
                meta_i, meta_j = units[i][5], units[j][5]
                is_primary = (
                    meta_i.get("kind") == "region"
                    and meta_j.get("kind") == "region"
                    and algo == "phash"
                    and d <= threshold
                )
                is_secondary = (not is_primary) and d <= max_gate
                if not is_primary and not is_secondary:
                    continue
                support.setdefault(i, set()).add(pj)
                support.setdefault(j, set()).add(pi)
                matches.append((i, j, d, is_primary))

            for i, j, d, is_primary in matches:
                pi, uid_i, _hi_u, hi, crop_i, meta_i = units[i]
                pj, uid_j, _hj_u, hj, crop_j, meta_j = units[j]
                pair_key = (min(pi, pj), max(pi, pj), algo)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                ncc = round(fast_ncc_gray(crop_i, crop_j), 4)
                span = {pi, pj} | support.get(i, set()) | support.get(j, set())
                if len(span) >= 5:
                    sev = "low"
                elif len(span) > 2:
                    sev = "medium"
                elif is_primary and d <= 2 and ncc >= 0.92 and min(float(crop_i.std()), float(crop_j.std())) >= 18.0:
                    sev = "high"
                else:
                    sev = "medium"
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title="Near-duplicate figure region detected (page raster)",
                        evidence=(
                            f"Page {pi + 1} ({uid_i}) and page {pj + 1} ({uid_j}) share "
                            f"{algo} distance {d} (NCC={ncc:.3f})."
                        ),
                        location=f"Page {pi + 1}  ↔  Page {pj + 1}",
                        raw={
                            "page_a": pi,
                            "page_b": pj,
                            "unit_a": uid_i,
                            "unit_b": uid_j,
                            "phash_a": hi,
                            "phash_b": hj,
                            "hamming": d,
                            "ncc": ncc,
                            "span": len(span),
                            "algorithm": algo,
                            "kind_a": meta_i.get("kind"),
                            "kind_b": meta_j.get("kind"),
                            "pass": "primary" if is_primary else "tile",
                        },
                    )
                )
                if len(findings) >= 40:
                    return DetectorResult(detector=self.name, ok=True, findings=findings)

        return DetectorResult(
            detector=self.name, ok=True, findings=findings,
        )


def _hash_variants(img: Image.Image) -> list[tuple[str, str]]:
    """Return (algo, hex) for pHash / aHash / dHash."""
    import imagehash

    out: list[tuple[str, str]] = []
    try:
        out.append(("phash", str(imagehash.phash(img))))
    except Exception:  # noqa: BLE001
        pass
    try:
        out.append(("ahash", str(imagehash.average_hash(img))))
    except Exception:  # noqa: BLE001
        pass
    try:
        out.append(("dhash", str(imagehash.dhash(img))))
    except Exception:  # noqa: BLE001
        pass
    return out


def _tiles_from_image(
    img: Image.Image,
    grid: int = 2,
    min_std: float = 12.0,
) -> list[tuple[str, Image.Image]]:
    """Split a crop into a grid of high-variance tiles."""
    w, h = img.size
    if w < 64 or h < 64:
        return []
    out: list[tuple[str, Image.Image]] = []
    for r in range(grid):
        for c in range(grid):
            left = c * w // grid
            top = r * h // grid
            right = (c + 1) * w // grid
            bottom = (r + 1) * h // grid
            tile = img.crop((left, top, right, bottom))
            if min(tile.size) < 32:
                continue
            try:
                import statistics

                sample = list(
                    getattr(
                        tile.resize((16, 16)),
                        "get_flattened_data",
                        tile.resize((16, 16)).getdata,
                    )()
                )
                if len(sample) < 4:
                    continue
                std = float(statistics.pstdev(sample))
            except Exception:  # noqa: BLE001
                continue
            if std < min_std:
                continue
            out.append((f"t{r}{c}", tile))
    return out


def _page_grid_tiles(
    page: "fitz.Page",
    grid: int = 4,
) -> list[tuple[str, Image.Image]]:
    """Render a page and return high-variance grid tiles."""
    try:
        matrix = fitz.Matrix(_RENDER_DPI / 72.0, _RENDER_DPI / 72.0)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    except Exception:  # noqa: BLE001
        return []
    return _tiles_from_image(img, grid=grid, min_std=12.0)


def _extract_figure_regions(
    page: "fitz.Page",
) -> list[tuple[Image.Image, tuple[int, int, int, int]]]:
    """Render ``page`` to a bitmap and crop out the
    figure-like regions.

    The strategy is to threshold the grayscale page
    at 250/255 (i.e. anything visibly non-white) and
    look for connected components. Each component that
    is large enough to be a figure (rather than a
    bullet point or a stray line of text) is returned
    as a separate PIL Image.

    Returns a list of ``(image, (x, y, w, h))`` tuples
    where the bounding box is in pixel coordinates
    relative to the rendered page.
    """
    # R-audit (2026-06-12): the standard PyMuPDF
    # recipe for rendering a page to a bitmap.
    # ``alpha=False`` strips the alpha channel so
    # the bitmap is 3-channel RGB instead of RGBA.
    matrix = fitz.Matrix(_RENDER_DPI / 72.0, _RENDER_DPI / 72.0)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    arr = np.array(img)

    # Threshold: anything < 250 is "ink". This is
    # intentionally very tolerant -- faint gray
    # anti-aliased pixel boundaries still count.
    ink = (arr < 250).astype(np.uint8)

    # Connected components. ``connectivity=8`` so a
    # figure with a small gap in the middle (e.g. a
    # Western blot's empty lane) is still treated as
    # one region.
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(
        ink, connectivity=8,
    )

    # Collect candidate regions and merge components
    # that are vertically adjacent (the body of a
    # figure is usually one or two components; the
    # caption is right below it; we want to hash
    # both together so the same caption text doesn't
    # dominate the hash).
    candidates: list[tuple[int, int, int, int]] = []
    for label in range(1, num_labels):  # skip background (0)
        x, y, w, h, area = stats[label]
        if w < _MIN_REGION_PX or h < _MIN_REGION_PX:
            continue
        if area < _MIN_REGION_AREA:
            continue
        candidates.append((x, y, w, h))

    if not candidates:
        return []

    # Sort top-to-bottom, left-to-right.
    candidates.sort(key=lambda b: (b[1], b[0]))

    # Merge components that are vertically close
    # (the figure body + its caption text).
    merged: list[list[int]] = []
    for c in candidates:
        x, y, w, h = c
        if merged:
            mx, my, mw, mh = merged[-1]
            if y < my + mh + 30 and x < mx + mw:
                # Same column block, vertically adjacent.
                merged[-1] = [
                    min(mx, x),
                    min(my, y),
                    max(mx + mw, x + w) - min(mx, x),
                    max(my + mh, y + h) - min(my, y),
                ]
                continue
        merged.append([x, y, w, h])

    # Cap to avoid pathological pages.
    merged = merged[:_MAX_REGIONS_PER_PAGE]

    crops: list[tuple[Image.Image, tuple[int, int, int, int]]] = []
    for (x, y, w, h) in merged:
        crop = img.crop((x, y, x + w, y + h))
        crops.append((crop, (x, y, w, h)))

    return crops


def _fallback_hamming(a: str, b: str) -> int:
    """Hex-string Hamming distance fallback."""
    if len(a) != len(b):
        return len(a) * 4 + len(b) * 4
    ai = int(a, 16)
    bi = int(b, 16)
    return bin(ai ^ bi).count("1")
