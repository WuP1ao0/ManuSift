"""Image forensics detector (within-image + cross-image local matches).

**Owns:** SIFT copy-move, grid aHash secondary, ELA/JPEG ghost, cross-image
SIFT, gel seam, texture overlap, optional backends.

**Does not own** whole-image near-duplicates (`image_dup`) or
within-figure panel SSIM grids (`panel_duplicate`).
See `docs/DETECTOR_LAYERS.md`.

Default analysis order (scientific paper integrity):

1. **SIFT-CMFD + RANSAC** (primary copy-move) — keypoint self-match,
   translation clustering, affine/homography RANSAC confirmation.
   See :mod:manusift.detectors.sift_copymove.

2. **Cross-image SIFT/ORB local match** — region reuse across different
   extracted figures (scale/rotation tolerant).

3. **Panel-segment-then-match** — contour panel boxes, then SIFT match
   between panels inside the same figure.

4. **JPEG ghost** — multi-quality re-encode residual map for native
   JPEG sources (double-compression / splice candidates).

5. **ELA** (secondary) — classic error-level analysis; useful but
   high FP on PNG-like PDF extractions.

6. **Grid aHash copy-move** (secondary / demoted) — N×N cell pHash;
   kept for coverage when OpenCV/SIFT is unavailable and as a weak
   corroborating signal.

7. **Texture overlap + full-file SHA-1** — exact/near local texture
   reuse and whole-image identity.

8. **Vertical gel seam** (P6.1 heuristic) — column-wise edge energy
   peak with gutter / multi-panel FP guards; severity ≤ medium.

9. **Optional backends** — PhotoHolmes-style hooks via
   `MANUSIFT_IMAGE_BACKEND` (:mod:manusift.detectors.image_backends).

All checks need pixel access via `ExtractedImage.image_path`.
Images without a path are skipped.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ..config import Settings, get_settings
from ..contracts import ExtractedImage, Finding, ParsedDoc
import logging

get_logger = logging.getLogger
from .base import DetectorResult

log = get_logger(__name__)

# Cap pairwise cross-image SIFT comparisons (O(n^2)).
_CROSS_SIFT_MAX_IMAGES = int(
    os.environ.get("MANUSIFT_CROSS_SIFT_MAX_IMAGES", "24")
)
_CROSS_SIFT_MAX_FINDINGS = int(
    os.environ.get("MANUSIFT_CROSS_SIFT_MAX_FINDINGS", "15")
)
# JPEG ghost
_JPEG_GHOST_QUALITIES = tuple(
    int(x)
    for x in os.environ.get(
        "MANUSIFT_JPEG_GHOST_QUALITIES", "50,55,60,65,70,75,80,85,90,95"
    ).split(",")
    if x.strip().isdigit()
) or (50, 55, 60, 65, 70, 75, 80, 85, 90, 95)
_JPEG_GHOST_MAX_SIDE = int(
    os.environ.get("MANUSIFT_JPEG_GHOST_MAX_SIDE", "512")
)
_JPEG_GHOST_GRID = int(os.environ.get("MANUSIFT_JPEG_GHOST_GRID", "8"))
_JPEG_GHOST_STRENGTH_THR = float(
    os.environ.get("MANUSIFT_JPEG_GHOST_THR", "12.0")
)
_JPEG_GHOST_VALLEY_THR = float(
    os.environ.get("MANUSIFT_JPEG_GHOST_VALLEY_THR", "0.22")
)
# Grid aHash is secondary when SIFT is available.
_GRID_COPYMOVE_SECONDARY = os.environ.get(
    "MANUSIFT_GRID_COPYMOVE_SECONDARY", "1"
).strip().lower() not in {"0", "false", "no", "off"}

# P6.1 vertical gel/blot splice seam heuristic.
_SEAM_MAX_SIDE = int(os.environ.get("MANUSIFT_GEL_SEAM_MAX_SIDE", "640"))
_SEAM_MIN_WIDTH = 80
_SEAM_MIN_HEIGHT = 40
# Raised after negative_controls_v1 (2026-07): multi-panel gutters
# routinely exceed the old 2.8/3.2 gates. Require both metrics.
# Prominence ~4.5 on hard mid-width noise-field joins; 5.5 was too
# strict once AND with ratio is required.
_SEAM_PROMINENCE_THR = float(
    os.environ.get("MANUSIFT_GEL_SEAM_PROMINENCE", "4.2")
)
_SEAM_RATIO_THR = float(os.environ.get("MANUSIFT_GEL_SEAM_RATIO", "4.0"))
# Peak or adjacent columns near pure white/black → multi-panel gutter.
_SEAM_GUTTER_HI = 220.0
_SEAM_GUTTER_LO = 18.0
_SEAM_GUTTER_NEIGHBOR = 4  # columns either side of peak
# Left/right field must differ (noise or mean) for a splice-like seam.
_SEAM_MEAN_JUMP_MIN = 22.0
_SEAM_NOISE_RATIO_MIN = 1.35


# R-2026-06-19 (P1-C1):
# the long-side cap
# for ELA analysis.
# A 1024-px long
# side keeps the
# working set under
# ~6 MB per image
# (1024 * 1024 *
# 3 channels * 2
# numpy copies *
# int16 / 1e6 ~=
# 12 MB peak for
# the reencoded
# image + 6 MB for
# the original =
# 18 MB).  Increase
# via
# ``MANUSIFT_ELA_MAX_PIXELS``
# env var if the
# user's papers
# have tiny fonts
# that need more
# detail.
_MAX_ELA_PIXELS = int(
    os.environ.get("MANUSIFT_ELA_MAX_PIXELS", "1024")
)

# Decorative / icon extraction from PDFs (colour swatches, bullets,
# 1KB PNG chrome) produced many false high texture_overlap hits on
# Nature papers. Skip forensics below these floors.
_MIN_FORENSICS_SIDE_PX = int(
    os.environ.get("MANUSIFT_IMG_FORENSICS_MIN_SIDE", "48")
)
_MIN_FORENSICS_AREA_PX = int(
    os.environ.get("MANUSIFT_IMG_FORENSICS_MIN_AREA", "4096")  # 64×64
)
_MIN_FORENSICS_BYTES = int(
    os.environ.get("MANUSIFT_IMG_FORENSICS_MIN_BYTES", "2048")
)
# Copy-move cells below this luminance std are flat backgrounds /
# multi-panel gutters — ignore for cloning signal.
_COPY_MOVE_MIN_CELL_STD = float(
    os.environ.get("MANUSIFT_COPY_MOVE_MIN_CELL_STD", "18.0")
)
_COPY_MOVE_MIN_CELL_ENTROPY = float(
    os.environ.get("MANUSIFT_COPY_MOVE_MIN_CELL_ENTROPY", "4.2")
)
_COPY_MOVE_MIN_GRAD_STD = float(
    os.environ.get("MANUSIFT_COPY_MOVE_MIN_GRAD_STD", "8.0")
)


def _gray_entropy(gray: np.ndarray) -> float:
    """Shannon entropy (bits) of an 8-bit grayscale array."""
    if gray.size == 0:
        return 0.0
    hist = np.bincount(gray.ravel().astype(np.uint8, copy=False), minlength=256)
    probs = hist[hist > 0].astype(np.float64) / float(gray.size)
    return float(-(probs * np.log2(probs)).sum())


def _is_synthetic_chart_or_diagram(gray: np.ndarray) -> bool:
    """True when a grayscale image looks like a clean vector chart / diagram.

    Charts, bar plots, and line diagrams have mostly flat uniform background/fills
    with sparse sharp text/axis edges — which cause systematic false positives in
    ELA, grid aHash copy-move, and gel-seam heuristics.
    """
    if gray.ndim != 2 or gray.shape[0] < 16 or gray.shape[1] < 16:
        return False
    g = gray.astype(np.int16, copy=False)
    dx = np.abs(np.diff(g, axis=1))
    dy = np.abs(np.diff(g, axis=0))
    flat_frac = float(((dx[:-1, :] <= 2) & (dy[:, :-1] <= 2)).mean())
    qhist = np.bincount((gray // 8).ravel().astype(np.uint8, copy=False), minlength=32)
    top4_frac = float(np.sort(qhist)[-4:].sum() / float(gray.size))
    ent = _gray_entropy(gray)
    if ent < 2.8:
        return True
    if flat_frac >= 0.68 and (top4_frac >= 0.65 or ent < 3.8):
        return True
    return False


def _image_geometry(img: ExtractedImage) -> tuple[int, int, int]:
    """Return ``(width, height, bytes_size)`` with filesystem fallback."""
    w = int(getattr(img, "width", 0) or 0)
    h = int(getattr(img, "height", 0) or 0)
    b = int(getattr(img, "bytes_size", 0) or 0)
    path = getattr(img, "image_path", None)
    if path and (w <= 0 or h <= 0 or b <= 0):
        try:
            p = Path(path)
            if b <= 0 and p.exists():
                b = p.stat().st_size
            if (w <= 0 or h <= 0) and p.exists():
                with Image.open(p) as im:
                    w, h = im.size
        except Exception:  # noqa: BLE001
            pass
    return w, h, b


def _is_decorative_or_too_small(img: ExtractedImage) -> bool:
    """True for icons / swatches / separators that inflate forensics FPs.

    Pixel geometry is the primary gate. Byte size alone is *not* used
    when width/height are known — a 256×256 PNG can compress below 2KB
    and is still a real panel. Bytes are only a fallback when geometry
    is missing (or an absolute floor of 64 bytes).
    """
    w, h, b = _image_geometry(img)
    if w > 0 and h > 0:
        if w < _MIN_FORENSICS_SIDE_PX or h < _MIN_FORENSICS_SIDE_PX:
            return True
        if w * h < _MIN_FORENSICS_AREA_PX:
            return True
        return False
    if b > 0 and b < _MIN_FORENSICS_BYTES:
        return True
    if b > 0 and b < 64:
        return True
    return False


def _source_format(path: Path) -> str:
    return path.suffix.lower().lstrip(".") or "unknown"


def _downgrade_severity(sev: str, steps: int = 1) -> str:
    order = ["low", "medium", "high", "critical"]
    try:
        i = order.index(sev)
    except ValueError:
        return "low"
    return order[max(0, i - steps)]


# ---------------------------------------------------------------------------
# ELA
# ---------------------------------------------------------------------------

def _ela_std(path: Path, quality: int) -> tuple[float, float]:
    """Return ``(global_std, max_local_block_std)`` of the per-pixel ELA error.

    A small pasted patch only changes a few percent of the pixels, so
    the *global* std is often tiny even when the patch region itself
    is very different. We also compute the per-block std on an
    eight-by-eight grid of blocks and return the maximum. The maximum
    is the discriminant that catches splices: a uniform re-encoded
    image has small local block std; an image with a high-frequency
    spliced region has at least one block with notably larger std.

    R-2026-06-19 (P1-C1):
    the previous
    implementation held
    two full PIL images
    (original + reencoded)
    and two numpy int16
    arrays in memory
    simultaneously. For a
    50 MB JPEG (e.g.
    8000x6000 px), that's
    4 copies ~= 800 MB per
    image -> 24 GB for 30
    images -> OOM. The
    fix: downscale images
    larger than
    ``_MAX_ELA_PIXELS`` on
    the long side BEFORE
    re-encoding so the
    working set stays
    under 50 MB / image.
    ELA statistics are
    scale-invariant (re-
    encoding at JPEG
    q=N produces a
    similar local/global
    std ratio at any
    resolution) so the
    downscale does not
    change the
    discriminative power.

    Returns ``(nan, nan)`` if the image cannot be opened.
    """
    try:
        with Image.open(path) as original_raw:
            # Downscale *before* ``.convert("RGB")``
            # so the convert pipeline also
            # runs on the smaller image.
            # PIL's ``thumbnail`` is in-place
            # and preserves aspect ratio.
            if max(original_raw.size) > _MAX_ELA_PIXELS:
                original_raw.thumbnail(
                    (_MAX_ELA_PIXELS, _MAX_ELA_PIXELS),
                    Image.Resampling.LANCZOS,
                )
            original = original_raw.convert("RGB")
            # Release the raw PIL image so
            # only one RGB image is in memory.
            del original_raw
            buf = io.BytesIO()
            original.save(buf, format="JPEG", quality=quality)
            buf.seek(0)
            reencoded = Image.open(buf).convert("RGB")
            # The buffer's JPEG is small
            # (~50 KB), so we can close it
            # now to free the bytes.
            buf.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("ELA decode failed", extra={"path": str(path), "err": str(exc)})
        return float("nan"), float("nan")

    a = np.asarray(original, dtype=np.int16)
    # Free the original PIL image; the
    # numpy copy is the only one we need
    # for the diff computation.
    del original
    b = np.asarray(reencoded, dtype=np.int16)
    del reencoded
    diff = a - b
    del a, b
    global_std = float(diff.std())

    # Eight-by-eight block grid max-std.
    h, w = diff.shape[0], diff.shape[1]
    bh, bw = max(1, h // 8), max(1, w // 8)
    max_local = 0.0
    for r in range(8):
        for c in range(8):
            block = diff[
                r * bh : (r + 1) * bh,
                c * bw : (c + 1) * bw,
            ]
            if block.size == 0:
                continue
            s = float(block.std())
            if s > max_local:
                max_local = s
    return global_std, max_local


def _ela_check(
    img: ExtractedImage,
    settings: Settings,
) -> tuple[str, str, str, str, dict] | None:
    """Compute ELA. Returns ``(severity, title, evidence, location, raw)`` or
    ``None`` if the image should be skipped."""
    if img.image_path is None:
        return None
    path = Path(img.image_path)
    if not path.exists():
        return None
    if _is_decorative_or_too_small(img):
        return None

    # Check for synthetic charts / uniform PNG diagrams before ELA:
    # sharp vector edges on solid fills create massive JPEG ringing when
    # re-encoded, producing guaranteed FPs on clean bar charts.
    try:
        with Image.open(path) as im_chk:
            if max(im_chk.size) > 512:
                im_chk = im_chk.copy()
                im_chk.thumbnail((512, 512))
            gray_chk = np.asarray(im_chk.convert("L"), dtype=np.uint8)
        if _is_synthetic_chart_or_diagram(gray_chk):
            return None
    except Exception:  # noqa: BLE001
        pass

    std, max_local = _ela_std(path, settings.ela_quality)
    if np.isnan(std):
        return None

    thr = float(settings.ela_std_threshold)
    fmt = _source_format(path)
    # PNG/TIFF never lived as JPEG: re-encoding at q=N invents large
    # uniform residuals across textured blots/photos. Require strong
    # localization (max_local >> global_std) and higher absolute error.
    png_like = fmt in {"png", "tif", "tiff", "bmp", "gif", "webp"}
    high_mult = 4.5 if png_like else 2.5
    med_mult = 3.0 if png_like else 1.5

    if max_local < thr:
        return None
    contrast_ratio = max_local / max(std, 0.5)
    if png_like and (max_local < thr * 1.8 or contrast_ratio < 2.2):
        return None

    if max_local >= thr * high_mult and contrast_ratio >= 2.5:
        severity = "high"
    elif max_local >= thr * med_mult and (not png_like or contrast_ratio >= 2.8):
        severity = "medium"
    else:
        severity = "low"

    # Even with high residual, pure raster sources are often "format
    # artefact" not splice — cap PNG-only ELA at low unless extremely localized.
    flags: list[str] = []
    if png_like:
        flags.append("png_like_source")
        if severity == "high" and max_local < thr * 5.5:
            severity = "medium"
            flags.append("png_ela_capped")
        if severity == "medium" and contrast_ratio < 3.2:
            severity = "low"
            flags.append("png_ela_low_contrast_capped")

    title = "Image has anomalously high JPEG re-encoding error"
    evidence = (
        f"ELA global std = {std:.2f}; max local block std = {max_local:.2f} "
        f"(threshold {thr:.1f}, format={fmt}). A small pasted or "
        "spliced region usually only moves a few percent of pixels, so the "
        "global std can stay low; the *max local* std is the more reliable "
        "discriminator. Inspect the high-error block manually before drawing "
        "conclusions."
    )
    if png_like:
        evidence += (
            " Source is PNG-like (not a native JPEG); elevated ELA is "
            "common after forced JPEG re-encode and may be a format artefact."
        )
    location = f"Page {img.page + 1} / image {img.index}"
    raw = {
        "kind": "ela",
        "page": img.page,
        "index": img.index,
        "ela_global_std": std,
        "ela_max_local_std": max_local,
        "ela_quality": settings.ela_quality,
        "threshold": thr,
        "source_format": fmt,
        "flags": flags,
        "image_path": str(path),
    }
    return severity, title, evidence, location, raw


# ---------------------------------------------------------------------------
# Copy-move
# ---------------------------------------------------------------------------

def _cell_phash(cell: Image.Image) -> str:
    """Eight-by-eight average-hash on a single cell, 16-hex-char output."""
    g = cell.convert("L").resize((8, 8))
    get_flattened_data = getattr(g, "get_flattened_data", None)
    pixels = tuple(
        get_flattened_data()
        if get_flattened_data is not None
        else g.getdata()
    )
    avg = sum(pixels) / len(pixels)
    bits = "".join("1" if p > avg else "0" for p in pixels)
    return f"{int(bits, 2):016x}"


def _copy_move_pairs(
    img: ExtractedImage,
    settings: Settings,
) -> list[tuple[int, int, int, int, int]]:
    """Return list of ``(row_a, col_a, row_b, col_b, hamming)`` matches."""
    if img.image_path is None:
        return []
    if _is_decorative_or_too_small(img):
        return []
    path = Path(img.image_path)
    if not path.exists():
        return []
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w < 32 or h < 32:
                return []
            full_gray = np.asarray(im.convert("L"), dtype=np.uint8)
            # Clean bar charts / synthetic diagrams produce trivial grid hash collisions.
            if _is_synthetic_chart_or_diagram(full_gray):
                return []
            grid = settings.copy_move_grid
            cell_w = w // grid
            cell_h = h // grid
            if cell_w < 8 or cell_h < 8:
                return []
            # (r, c, phash, cell_std, tiny_vec)
            hashes: list[tuple[int, int, str, float, np.ndarray]] = []
            for r in range(grid):
                for c in range(grid):
                    box = (c * cell_w, r * cell_h, (c + 1) * cell_w, (r + 1) * cell_h)
                    cell = im.crop(box)
                    gray_u8 = np.asarray(cell.convert("L"), dtype=np.uint8)
                    if gray_u8.size < 64:
                        continue
                    gray = gray_u8.astype(np.float32)
                    cell_std = float(gray.std())
                    # Require non-trivial local contrast, texture entropy, and
                    # gradient variance so smooth blot backgrounds / gutters do not FP.
                    if cell_std < _COPY_MOVE_MIN_CELL_STD:
                        continue
                    if _gray_entropy(gray_u8) < _COPY_MOVE_MIN_CELL_ENTROPY:
                        continue
                    gx = np.diff(gray, axis=1)
                    gy = np.diff(gray, axis=0)
                    grad_std = float(
                        np.sqrt(0.5 * (float(gx.var()) + float(gy.var())))
                    )
                    if grad_std < _COPY_MOVE_MIN_GRAD_STD:
                        continue
                    tiny = np.asarray(
                        cell.convert("L").resize((16, 16)), dtype=np.float32
                    ).ravel()
                    tiny_std = float(tiny.std())
                    if tiny_std < 1e-3:
                        continue
                    tiny_norm = (tiny - float(tiny.mean())) / tiny_std
                    hashes.append((r, c, _cell_phash(cell), cell_std, tiny_norm))
    except Exception as exc:  # noqa: BLE001
        log.warning("copy-move decode failed", extra={"path": str(path), "err": str(exc)})
        return []

    matches: list[tuple[int, int, int, int, int]] = []
    max_hamming = min(int(settings.copy_move_hamming_threshold), 3)
    for i in range(len(hashes)):
        for j in range(i + 1, len(hashes)):
            r1, c1, h1, _s1, v1 = hashes[i]
            r2, c2, h2, _s2, v2 = hashes[j]
            # Only flag *spatially separated* cells — adjacent cells match
            # trivially because they share content. We require either
            # different row or a column gap of >= 2.
            if abs(r1 - r2) < 1 and abs(c1 - c2) < 2:
                continue
            ai = int(h1, 16)
            bi = int(h2, 16)
            d = bin(ai ^ bi).count("1")
            if d <= max_hamming:
                # Verify pixel-level normalized cross-correlation so random
                # blot backgrounds sharing a coarse 8x8 sign pattern do not FP.
                corr = float(np.dot(v1, v2) / float(v1.size))
                if corr >= 0.88:
                    matches.append((r1, c1, r2, c2, d))
    return matches


def _copy_move_layout_flags(
    matches: list[tuple[int, int, int, int, int]],
) -> list[str]:
    """Detect multi-panel / strip layout patterns that inflate match counts."""
    if not matches:
        return []
    flags: list[str] = []
    n = len(matches)
    # Same-row pairs that are *actually separated* in column (not
    # synthetic (0,0)↔(0,0) unit-test stubs).
    h_seps = [
        abs(c1 - c2)
        for r1, c1, r2, c2, _d in matches
        if r1 == r2 and abs(c1 - c2) >= 2
    ]
    v_seps = [
        abs(r1 - r2)
        for r1, c1, r2, c2, _d in matches
        if c1 == c2 and abs(r1 - r2) >= 2
    ]
    if n >= 8 and len(h_seps) / n >= 0.6:
        flags.append("multipanel_horizontal")
    if n >= 8 and len(v_seps) / n >= 0.6:
        flags.append("multipanel_vertical")
    # Even column strides on same row (0↔2, 1↔3, …) → panel gutters
    even_stride = 0
    for r1, c1, r2, c2, _d in matches:
        if r1 == r2 and abs(c1 - c2) >= 2 and abs(c1 - c2) % 2 == 0:
            even_stride += 1
    if n >= 8 and even_stride / n >= 0.5:
        flags.append("regular_panel_stride")
    return flags


def _copy_move_check(
    img: ExtractedImage,
    settings: Settings,
    *,
    secondary: bool = False,
    sift_already_flagged: bool = False,
) -> tuple[str, str, str, str, dict] | None:
    """Run grid aHash copy-move (secondary path when SIFT available).

    Returns ``(severity, title, evidence, location, raw)`` or ``None``.
    """
    matches = _copy_move_pairs(img, settings)
    if not matches:
        return None

    matches.sort(key=lambda m: m[4])
    best = matches[0]
    # R-2026-06-15 (Phase 6 + #6):
    #   >= 15 matches => high
    #   >=  5 matches => medium
    #   >=  1 match   => low
    if len(matches) >= 15:
        severity = "high"
    elif len(matches) >= 5:
        severity = "medium"
    else:
        severity = "low"

    layout_flags = _copy_move_layout_flags(matches)
    # Multi-panel scientific figures often yield hundreds of same-row
    # background matches — demote unless hamming is exact (0) AND
    # match cloud is not purely structural.
    if layout_flags:
        if severity == "high":
            severity = _downgrade_severity(severity, 1)
        # Pure structural pattern with no zero-hamming clone: demote again
        if all(m[4] > 0 for m in matches[:10]) and severity != "low":
            severity = _downgrade_severity(severity, 1)

    flags = list(layout_flags)
    # P0: when SIFT is live, grid aHash is strictly a low-severity secondary
    # corroboration cue so primary SIFT findings dominate without FPs.
    if secondary:
        flags.append("secondary_to_sift")
        if severity == "high":
            severity = "medium"
        if sift_already_flagged:
            severity = "low"
            flags.append("corroboration_only")
        elif len(matches) < 5:
            severity = "low"

    title = "Possible copy-move region inside this image"
    if secondary:
        title = "Possible copy-move region (grid hash, secondary)"
    evidence = (
        f"Found {len(matches)} near-duplicate grid-cell pair(s) "
        f"within the same image. The strongest match (hamming="
        f"{best[4]}) is between cell ({best[0]},{best[1]}) and "
        f"cell ({best[2]},{best[3]}). Often indicates a small "
        "region was cloned to cover something up."
    )
    if secondary:
        evidence += (
            " This is the secondary grid-aHash path; prefer SIFT-CMFD "
            "findings (kind=sift_copy_move) when both fire."
        )
    if layout_flags:
        evidence += (
            f" Layout flags={layout_flags}: may be multi-panel figure "
            "structure / shared backgrounds rather than true cloning."
        )
    location = f"Page {img.page + 1} / image {img.index}"
    raw = {
        "kind": "copy_move",
        "page": img.page,
        "index": img.index,
        "grid": settings.copy_move_grid,
        "match_count": len(matches),
        "best": {
            "cell_a": [best[0], best[1]],
            "cell_b": [best[2], best[3]],
            "hamming": best[4],
        },
        "flags": flags,
        "secondary": secondary,
        "image_path": img.image_path,
    }
    return severity, title, evidence, location, raw


# ---------------------------------------------------------------------------
# P0: SIFT-CMFD primary copy-move
# ---------------------------------------------------------------------------

def _sift_copy_move_check(
    img: ExtractedImage,
) -> tuple[str, str, str, str, dict] | None:
    """Primary copy-move via SIFT + RANSAC (see sift_copymove)."""
    if img.image_path is None:
        return None
    if _is_decorative_or_too_small(img):
        return None
    try:
        from .sift_copymove import analyze_copymove_path, available
    except Exception:  # noqa: BLE001
        return None
    if not available():
        return None
    analysis = analyze_copymove_path(img.image_path)
    if not analysis.ok or not analysis.flagged:
        return None
    title = (
        "SIFT copy-move (RANSAC-confirmed) inside this image"
        if analysis.ransac_inliers
        else "SIFT copy-move cluster inside this image"
    )
    evidence = (
        f"SIFT/ORB self-match found a translation cluster of "
        f"{analysis.largest_cluster} pairs "
        f"({analysis.ransac_inliers} RANSAC inliers, "
        f"model={analysis.ransac_model or 'none'}, "
        f"backend={analysis.backend}). "
        f"Keypoints={analysis.keypoint_count}, "
        f"raw matches={analysis.match_count}. "
        "Consistent with a region cloned within the same figure."
    )
    location = f"Page {img.page + 1} / image {img.index}"
    raw = {
        "kind": "sift_copy_move",
        "page": img.page,
        "index": img.index,
        "keypoint_count": analysis.keypoint_count,
        "match_count": analysis.match_count,
        "largest_cluster": analysis.largest_cluster,
        "ransac_inliers": analysis.ransac_inliers,
        "ransac_model": analysis.ransac_model,
        "backend": analysis.backend,
        "width": analysis.width,
        "height": analysis.height,
        "image_path": img.image_path,
        "primary": True,
    }
    for k in ("bbox_a", "bbox_b", "regions"):
        if k in analysis.extra:
            raw[k] = analysis.extra[k]
    return analysis.severity, title, evidence, location, raw


# ---------------------------------------------------------------------------
# P0: JPEG ghost (native JPEG sources)
# ---------------------------------------------------------------------------

def _jpeg_ghost_metrics(path: Path) -> tuple[float, float, dict]:
    """Return ``(valley_score, preferred_q_entropy, detail)``.

    Farid-style JPEG ghost detection:
    For each block ``(r, c)``, compute the normalized residual curve across
    candidate JPEG qualities:
        ``R_norm[q, r, c] = (R[q, r, c] - min_q) / max(max_q - min_q, 1e-6)``
    Then compare each textured block's curve against the image-median curve
    ``med_curve[q]``. A region originally saved at lower quality ``q0 < q_max``
    exhibits a spatially coherent dip (``med_curve[q0] - R_norm[q0, r, c]``
    significantly positive, or a local minimum at ``q0``) relative to the rest
    of the image.
    """
    try:
        with Image.open(path) as im_raw:
            if max(im_raw.size) > _JPEG_GHOST_MAX_SIDE:
                im_raw = im_raw.copy()
                im_raw.thumbnail(
                    (_JPEG_GHOST_MAX_SIDE, _JPEG_GHOST_MAX_SIDE),
                    Image.Resampling.LANCZOS,
                )
            original = im_raw.convert("RGB")
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "jpeg-ghost decode failed",
            extra={"path": str(path), "err": str(exc)},
        )
        return 0.0, 0.0, {"error": str(exc)}

    gray_chk = np.asarray(original.convert("L"), dtype=np.uint8)
    if _is_synthetic_chart_or_diagram(gray_chk):
        return 0.0, 0.0, {"skipped": "synthetic_chart"}

    arr = np.asarray(original, dtype=np.int16)
    h, w = arr.shape[0], arr.shape[1]
    g = _JPEG_GHOST_GRID
    bh, bw = max(1, h // g), max(1, w // g)
    qualities = list(_JPEG_GHOST_QUALITIES)
    # residuals[q_idx, r, c]
    residuals = np.zeros((len(qualities), g, g), dtype=np.float32)
    block_std = np.zeros((g, g), dtype=np.float32)
    for r in range(g):
        for c in range(g):
            gb = gray_chk[r * bh : (r + 1) * bh, c * bw : (c + 1) * bw]
            if gb.size:
                block_std[r, c] = float(gb.std())

    for qi, quality in enumerate(qualities):
        buf = io.BytesIO()
        try:
            original.save(buf, format="JPEG", quality=int(quality))
            buf.seek(0)
            reenc = Image.open(buf).convert("RGB")
            b = np.asarray(reenc, dtype=np.int16)
        except Exception:  # noqa: BLE001
            continue
        finally:
            buf.close()
        diff = np.abs(arr - b).mean(axis=2)
        for r in range(g):
            for c in range(g):
                block = diff[r * bh : (r + 1) * bh, c * bw : (c + 1) * bw]
                if block.size:
                    residuals[qi, r, c] = float(block.mean())

    # Raw swing (kept for telemetry / backward compatibility)
    swing = residuals.max(axis=0) - residuals.min(axis=0)
    ghost_strength = float(swing.max()) if swing.size else 0.0

    # Normalized residual curve per block across qualities:
    # R_norm = (R_q - min_q) / max(max_q - min_q, 1e-6)
    r_min = residuals.min(axis=0, keepdims=True)
    r_max = residuals.max(axis=0, keepdims=True)
    denom = np.maximum(r_max - r_min, 1e-6)
    r_norm = (residuals - r_min) / denom

    # Mask out flat / blank blocks (tiny std or tiny residual swing)
    valid_mask = (block_std >= 6.0) & (swing >= 0.4)
    n_valid = int(valid_mask.sum())
    if n_valid < 6 or len(qualities) < 3:
        return 0.0, 0.0, {
            "qualities": qualities,
            "ghost_strength": ghost_strength,
            "valley_score": 0.0,
            "preferred_q_entropy": 0.0,
            "grid": g,
        }

    # Image-median normalized residual curve over valid textured blocks
    med_curve = np.median(r_norm[:, valid_mask], axis=1)  # shape (Q,)
    # Relative dip below median curve: positive where a block has anomalously
    # low normalized residual at quality q (classic JPEG ghost signature).
    dip = med_curve[:, None, None] - r_norm  # shape (Q, g, g)
    dip[:, ~valid_mask] = 0.0

    # Inspect lower qualities q < max(qualities) (exclude highest quality where
    # all blocks naturally drop to 0) for spatially coherent anomaly clusters.
    best_cluster_score = 0.0
    best_q = qualities[0]
    best_blocks: list[list[int]] = []
    best_z = 0.0
    for qi in range(len(qualities) - 1):
        layer = dip[qi]
        vals = layer[valid_mask]
        layer_med = float(np.median(vals))
        layer_mad = float(np.median(np.abs(vals - layer_med))) * 1.4826
        layer_scale = max(layer_mad, 0.04)
        # Candidate ghost blocks: noticeably below median curve AND statistically outlier
        cand = valid_mask & (layer >= _JPEG_GHOST_VALLEY_THR) & (
            (layer - layer_med) / layer_scale >= 3.0
        )
        if not np.any(cand):
            continue
        # Connected-component check (4-neighborhood) for spatial coherence
        visited = np.zeros((g, g), dtype=bool)
        for rr in range(g):
            for cc in range(g):
                if not cand[rr, cc] or visited[rr, cc]:
                    continue
                comp: list[tuple[int, int]] = []
                stack = [(rr, cc)]
                visited[rr, cc] = True
                while stack:
                    cr, cc2 = stack.pop()
                    comp.append((cr, cc2))
                    for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        nr, nc = cr + dr, cc2 + dc
                        if (
                            0 <= nr < g
                            and 0 <= nc < g
                            and cand[nr, nc]
                            and not visited[nr, nc]
                        ):
                            visited[nr, nc] = True
                            stack.append((nr, nc))
                # Ignore tiny single-block noise unless extraordinarily strong,
                # and ignore >50% of image (background, not spliced patch).
                if len(comp) > max(2, n_valid // 2):
                    continue
                comp_dips = [float(layer[r0, c0]) for r0, c0 in comp]
                mean_dip = float(np.mean(comp_dips))
                max_dip = float(np.max(comp_dips))
                z_val = (mean_dip - layer_med) / layer_scale
                if len(comp) >= 2:
                    score = mean_dip
                elif max_dip >= _JPEG_GHOST_VALLEY_THR * 1.8 and z_val >= 5.0:
                    score = max_dip * 0.85
                else:
                    continue
                if score > best_cluster_score:
                    best_cluster_score = score
                    best_q = qualities[qi]
                    best_blocks = [[int(r0), int(c0)] for r0, c0 in comp]
                    best_z = float(z_val)

    # Also compute preferred-quality entropy using each block's max-dip quality
    # (excluding the trivial monotonic q_max endpoint).
    dip_interior = dip[:-1, :, :]
    pref_idx = np.argmax(dip_interior, axis=0)
    strong_pref = pref_idx[valid_mask & (dip_interior.max(axis=0) >= 0.08)]
    if strong_pref.size >= 4:
        hist = np.bincount(
            strong_pref.ravel(), minlength=max(1, len(qualities) - 1)
        ).astype(np.float64)
        hist = hist / max(1.0, hist.sum())
        nz = hist[hist > 0]
        entropy = float(-(nz * np.log2(nz)).sum()) if nz.size else 0.0
    else:
        entropy = 0.0

    detail = {
        "qualities": qualities,
        "ghost_strength": round(ghost_strength, 4),
        "valley_score": round(best_cluster_score, 4),
        "valley_zscore": round(best_z, 3),
        "anomaly_quality": int(best_q),
        "anomaly_blocks": best_blocks[:16],
        "anomaly_block_count": len(best_blocks),
        "preferred_q_entropy": round(entropy, 4),
        "max_swing_block": [
            int(x) for x in np.unravel_index(int(swing.argmax()), swing.shape)
        ]
        if swing.size
        else [],
        "grid": g,
    }
    return best_cluster_score, entropy, detail


def _jpeg_ghost_check(
    img: ExtractedImage,
) -> tuple[str, str, str, str, dict] | None:
    """JPEG ghost only for native JPEG extractions."""
    if img.image_path is None:
        return None
    if _is_decorative_or_too_small(img):
        return None
    path = Path(img.image_path)
    if not path.exists():
        return None
    fmt = _source_format(path)
    if fmt not in {"jpg", "jpeg", "jpe"}:
        return None

    valley_score, entropy, detail = _jpeg_ghost_metrics(path)
    n_blocks = int(detail.get("anomaly_block_count") or 0)
    if valley_score < _JPEG_GHOST_VALLEY_THR or n_blocks < 1:
        return None

    if valley_score >= 0.45 and n_blocks >= 2:
        severity = "high"
    elif valley_score >= 0.28 and n_blocks >= 2:
        severity = "medium"
    else:
        severity = "low"

    q_anom = detail.get("anomaly_quality")
    title = "JPEG ghost / double-compression residual anomaly"
    evidence = (
        f"Normalized multi-quality JPEG ghost detected a spatially coherent "
        f"residual valley ({n_blocks} block(s)) at Q={q_anom} with normalized "
        f"dip={valley_score:.2f} (z={detail.get('valley_zscore', 0):.1f}; "
        f"raw swing={detail.get('ghost_strength', 0):.2f}). Spatially "
        "inconsistent compression history can indicate a spliced or re-saved "
        "region. Confirm visually."
    )
    location = f"Page {img.page + 1} / image {img.index}"
    raw = {
        "kind": "jpeg_ghost",
        "page": img.page,
        "index": img.index,
        "source_format": fmt,
        "image_path": str(path),
        **detail,
    }
    return severity, title, evidence, location, raw


# ---------------------------------------------------------------------------
# P6.1: Vertical gel/blot splice seam heuristic
# ---------------------------------------------------------------------------

def _vertical_gel_seam_check(
    img: ExtractedImage,
) -> tuple[str, str, str, str, dict] | None:
    """Flag a strong vertical discontinuity (common gel-lane splice cue).

    Uses unsmoothed signed column-step + paired-window discontinuity and
    background noise-variance ratio so realistic noisy Western blot splices
    (exposure shifts or noise-floor jumps) are caught without firing on clean
    blots, bar charts, or multi-panel gutters.
    """
    if not img.image_path:
        return None
    path = Path(img.image_path)
    if not path.exists():
        return None
    try:
        with Image.open(path) as pil:
            gray = pil.convert("L")
            w, h = gray.size
            if w < _SEAM_MIN_WIDTH or h < _SEAM_MIN_HEIGHT:
                return None
            long_side = max(w, h)
            if long_side > _SEAM_MAX_SIDE:
                scale = _SEAM_MAX_SIDE / float(long_side)
                nw = max(32, int(w * scale))
                nh = max(32, int(h * scale))
                gray = gray.resize((nw, nh))
                w, h = gray.size
            arr_u8 = np.asarray(gray, dtype=np.uint8)
            arr = arr_u8.astype(np.float32)
    except Exception:  # noqa: BLE001
        return None

    # Reject synthetic bar charts / line diagrams (sharp bar edges are not gel splices).
    if _is_synthetic_chart_or_diagram(arr_u8):
        return None

    if w < 32 or h < 24:
        return None

    margin = max(8, int(0.12 * w))
    if w - 2 * margin < 16:
        return None

    # 1. Unsmoothed signed column step: mean_rows(arr[:, x+1] - arr[:, x]).
    #    Random zero-mean sensor noise cancels by sqrt(h), while a real full-height
    #    gel splice adds coherently across rows!
    diff_x = arr[:, 1:] - arr[:, :-1]  # shape (h, w-1)
    signed_step = np.abs(diff_x.mean(axis=0))  # shape (w-1,)
    # Also compute median-across-rows step (immune to localized dark blot bands)
    median_step = np.abs(np.median(diff_x, axis=0))

    # 2. Per-column high-pass vertical noise (robust median of |2nd vertical diff|)
    #    so noise-only splices (same mean, different sensor noise) stand out.
    d2y = np.abs(arr[:-2, :] - 2.0 * arr[1:-1, :] + arr[2:, :])
    col_noise = np.median(d2y, axis=0).astype(np.float32)  # shape (w,)

    # Evaluate interior slice [margin : w - 1 - margin]
    end_idx = (w - 1) - margin
    interior_step = signed_step[margin:end_idx]
    if interior_step.size < 8:
        return None

    # Candidate A: strongest sharp signed-step column
    step_med = float(np.median(interior_step))
    step_mad = float(np.median(np.abs(interior_step - step_med))) * 1.4826
    step_scale = max(step_mad, 0.35)
    peak_step_idx = int(np.argmax(interior_step)) + margin
    peak_step = float(signed_step[peak_step_idx])
    peak_med_step = float(median_step[peak_step_idx])
    step_z = (peak_step - step_med) / step_scale

    # Candidate B: strongest noise-variance transition column (paired 8-col window)
    win = max(6, min(12, w // 24))
    best_noise_idx = margin
    best_noise_ratio = 1.0
    best_noise_z = 0.0
    noise_steps = np.zeros(w - 1, dtype=np.float32)
    for x in range(max(margin, win), min(end_idx, w - win)):
        ln = float(np.median(col_noise[x - win : x]))
        rn = float(np.median(col_noise[x : x + win]))
        noise_steps[x] = abs(rn - ln)
    n_interior = noise_steps[margin:end_idx]
    if n_interior.size >= 8:
        n_peak_rel = int(np.argmax(n_interior))
        best_noise_idx = n_peak_rel + margin
        ln = float(np.median(col_noise[max(0, best_noise_idx - win) : best_noise_idx]))
        rn = float(np.median(col_noise[best_noise_idx : min(w, best_noise_idx + win)]))
        if min(ln, rn) >= 1.2:
            best_noise_ratio = max(ln, rn) / max(min(ln, rn), 0.5)
            n_med = float(np.median(n_interior))
            n_mad = float(np.median(np.abs(n_interior - n_med))) * 1.4826
            best_noise_z = (float(noise_steps[best_noise_idx]) - n_med) / max(n_mad, 0.25)

    def _is_gutter(col_i: int) -> bool:
        for dc in range(-_SEAM_GUTTER_NEIGHBOR, _SEAM_GUTTER_NEIGHBOR + 1):
            c = col_i + dc
            if 0 <= c < w:
                col_vals = arr[:, c]
                m = float(col_vals.mean())
                if m >= _SEAM_GUTTER_HI or m <= _SEAM_GUTTER_LO:
                    return True
                if float(col_vals.std()) < 1.5:
                    return True
        return False

    def _window_stats(col_i: int) -> tuple[float, float, float, float]:
        lo = max(0, col_i - win)
        hi = min(w, col_i + 1 + win)
        l_band = arr[:, lo : col_i + 1]
        r_band = arr[:, col_i + 1 : hi]
        l_mean = float(l_band.mean())
        r_mean = float(r_band.mean())
        l_noise = float(np.median(col_noise[lo : col_i + 1])) + 1e-6
        r_noise = float(np.median(col_noise[col_i + 1 : hi])) + 1e-6
        mean_jump = abs(l_mean - r_mean)
        noise_ratio = max(l_noise, r_noise) / max(min(l_noise, r_noise), 0.5)
        # Paired-window t-like statistic using row-wise window means
        row_diff = r_band.mean(axis=1) - l_band.mean(axis=1)
        pooled_sd = float(row_diff.std()) + 1e-6
        t_stat = abs(float(row_diff.mean())) / (pooled_sd / float(np.sqrt(max(1, h))))
        return mean_jump, noise_ratio, t_stat, float(arr[:, col_i].mean())

    # Evaluate Candidate A (sharp intensity step splice)
    chosen_col: int | None = None
    cue_mode = ""
    prominence = 0.0
    ratio_med = 0.0
    mean_jump = 0.0
    noise_ratio = 1.0
    peak_col_mean = 0.0
    n_strong = 0

    if not _is_gutter(peak_step_idx):
        # Local baseline excluding ±2 around peak
        l_nb = signed_step[max(margin, peak_step_idx - 12) : max(margin, peak_step_idx - 2)]
        r_nb = signed_step[
            min(end_idx, peak_step_idx + 3) : min(end_idx, peak_step_idx + 13)
        ]
        nb = np.concatenate([l_nb, r_nb]) if (l_nb.size + r_nb.size) > 0 else interior_step
        base = float(np.median(nb)) + 1e-6
        prom_a = peak_step / base
        rmed_a = peak_step / (step_med + 1e-6)
        # Sharpness: immediate ±2 neighbors must drop sharply (not a smooth blot band!)
        nb_far = max(
            float(signed_step[peak_step_idx - 2]) if peak_step_idx >= 2 else 0.0,
            float(signed_step[peak_step_idx + 2]) if peak_step_idx + 2 < signed_step.size else 0.0,
        )
        sharp = nb_far < peak_step * 0.55
        # Multi-peak guard (exclude >=3 separated strong peaks like grids/charts)
        thr_multi = max(peak_step * 0.6, step_med * 4.0)
        strong_cols = np.where(interior_step >= thr_multi)[0]
        # Count distinct peak clusters separated by >= 4 px
        n_clusters = 0
        last_c = -10
        for sc in strong_cols:
            if int(sc) - last_c >= 4:
                n_clusters += 1
            last_c = int(sc)
        mj, nr, t_stat, pcm = _window_stats(peak_step_idx)
        # Check row consistency: top and bottom halves should agree in sign
        top_step = float(diff_x[: h // 2, peak_step_idx].mean())
        bot_step = float(diff_x[h // 2 :, peak_step_idx].mean())
        full_height_consistent = (top_step * bot_step) > 0 and min(
            abs(top_step), abs(bot_step)
        ) >= peak_step * 0.35
        if (
            sharp
            and full_height_consistent
            and n_clusters <= 2
            and step_z >= 6.0
            and prom_a >= 4.0
            and peak_step >= 6.0
            and peak_med_step >= 4.0
            and mj >= 8.0
            and t_stat >= 6.0
        ):
            chosen_col = peak_step_idx
            cue_mode = "signed_column_step"
            prominence = prom_a
            ratio_med = rmed_a
            mean_jump = mj
            noise_ratio = nr
            peak_col_mean = pcm
            n_strong = n_clusters

    # Evaluate Candidate B (background noise-variance splice with matched mean)
    if (
        chosen_col is None
        and best_noise_ratio >= 1.85
        and best_noise_z >= 4.5
        and not _is_gutter(best_noise_idx)
    ):
        mj, nr, _t_stat, pcm = _window_stats(best_noise_idx)
        # Verify noise difference is sustained across top & bottom halves (full-height cut)
        half = d2y.shape[0] // 2
        ln_top = float(np.median(d2y[:half, max(0, best_noise_idx - win) : best_noise_idx]))
        rn_top = float(np.median(d2y[:half, best_noise_idx : min(w, best_noise_idx + win)]))
        ln_bot = float(np.median(d2y[half:, max(0, best_noise_idx - win) : best_noise_idx]))
        rn_bot = float(np.median(d2y[half:, best_noise_idx : min(w, best_noise_idx + win)]))
        same_dir = (rn_top - ln_top) * (rn_bot - ln_bot) > 0
        ratio_top = max(ln_top, rn_top) / max(min(ln_top, rn_top), 0.5)
        ratio_bot = max(ln_bot, rn_bot) / max(min(ln_bot, rn_bot), 0.5)
        if same_dir and min(ratio_top, ratio_bot) >= 1.55 and nr >= 1.8:
            chosen_col = best_noise_idx
            cue_mode = "noise_variance_step"
            prominence = best_noise_z
            ratio_med = nr
            mean_jump = mj
            noise_ratio = nr
            peak_col_mean = pcm
            n_strong = 1

    if chosen_col is None:
        return None

    severity = "medium"
    if cue_mode == "signed_column_step" and prominence < 5.5 and mean_jump < 15.0:
        severity = "low"
    elif cue_mode == "noise_variance_step" and noise_ratio < 2.2:
        severity = "low"

    frac = (chosen_col + 0.5) / float(w - 1)
    title = "Possible vertical splice seam (gel/blot heuristic)"
    evidence = (
        f"Unsmoothed vertical discontinuity ({cue_mode}) at relative x={frac:.2f} "
        f"(prominence={prominence:.2f}, left/right mean jump={mean_jump:.1f}, "
        f"background noise ratio={noise_ratio:.2f}). Sharp full-height vertical "
        f"discontinuities are a common gel-lane splice cue on PubPeer; "
        f"confirm against uncropped original gels."
    )
    location = f"Page {img.page + 1} / image {img.index}"
    raw = {
        "kind": "vertical_gel_seam",
        "check": "vertical_gel_seam",
        "cue_mode": cue_mode,
        "page": img.page,
        "index": img.index,
        "seam_x": int(chosen_col),
        "prominence": round(prominence, 4),
        "ratio_to_median": round(ratio_med, 4),
        "seam_x_fraction": round(frac, 4),
        "peak_col_mean": round(peak_col_mean, 2),
        "mean_jump": round(mean_jump, 2),
        "noise_ratio": round(noise_ratio, 3),
        "n_strong_peaks": n_strong,
        "image_path": str(path),
        "pubpeer_pattern": "image_splice_or_clone",
    }
    return severity, title, evidence, location, raw


# ---------------------------------------------------------------------------
# P0: Cross-image SIFT/ORB local match
# ---------------------------------------------------------------------------

def _cross_image_sift_findings(doc: ParsedDoc) -> list[Finding]:
    """Keypoint match across different extracted images (including hflip)."""
    try:
        from .sift_copymove import (
            _load_cv2,
            _read_image,
            available,
            match_two_arrays,
        )
    except Exception:  # noqa: BLE001
        return []
    if not available():
        return []
    cv2 = _load_cv2()

    candidates: list[ExtractedImage] = []
    for img in doc.images or []:
        if _is_decorative_or_too_small(img):
            continue
        if not img.image_path or not Path(img.image_path).exists():
            continue
        candidates.append(img)
        if len(candidates) >= _CROSS_SIFT_MAX_IMAGES:
            break

    # Precompute file sizes, SHA1 hashes, and decoded arrays once per image.
    _sizes: dict[str, int] = {}
    _sha1s: dict[str, str | None] = {}
    _arrays: dict[str, Any] = {}
    _flipped: dict[str, Any] = {}
    for img in candidates:
        p = Path(img.image_path)
        try:
            _sizes[img.image_path] = p.stat().st_size
        except OSError:
            _sizes[img.image_path] = -1
        _sha1s[img.image_path] = _file_sha1(p)
        arr = _read_image(img.image_path)
        _arrays[img.image_path] = arr
        if arr is not None and cv2 is not None:
            _flipped[img.image_path] = cv2.flip(arr, 1)

    findings: list[Finding] = []
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            a, b = candidates[i], candidates[j]
            if (a.page, a.index) == (b.page, b.index):
                continue
            # Skip obvious same-byte pairs (handled by full_image_duplicate)
            if _sizes.get(a.image_path, -1) == _sizes.get(b.image_path, -2):
                ha = _sha1s.get(a.image_path)
                hb = _sha1s.get(b.image_path)
                if ha and hb and ha == hb:
                    continue

            arr_a = _arrays.get(a.image_path)
            arr_b = _arrays.get(b.image_path)
            if arr_a is None or arr_b is None:
                continue

            transform = "identity"
            result = match_two_arrays(arr_a, arr_b)
            id_inliers = result.inlier_count if (result.ok and result.flagged) else 0
            if id_inliers < 25:
                arr_b_flip = _flipped.get(b.image_path)
                if arr_b_flip is not None:
                    flip_res = match_two_arrays(arr_a, arr_b_flip)
                    if flip_res.ok and flip_res.flagged and flip_res.inlier_count > id_inliers:
                        result = flip_res
                        transform = "hflip"
            if not result.ok or not result.flagged:
                continue

            t_note = " after horizontal flip" if transform == "hflip" else ""
            raw_cross: dict[str, Any] = {
                "kind": "cross_image_sift",
                "image_a": {
                    "page": a.page,
                    "index": a.index,
                    "image_path": a.image_path,
                },
                "image_b": {
                    "page": b.page,
                    "index": b.index,
                    "image_path": b.image_path,
                },
                "match_count": result.match_count,
                "inlier_count": result.inlier_count,
                "ransac_model": result.ransac_model,
                "backend": result.backend,
                "transform": transform,
            }
            if "bbox_a" in result.extra:
                raw_cross["bbox_a"] = result.extra["bbox_a"]
            if "bbox_b" in result.extra:
                raw_cross["bbox_b"] = result.extra["bbox_b"]
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=ImageForensicsDetector.name,
                    severity=result.severity,
                    title=(
                        f"Cross-image local feature match{t_note} "
                        f"({result.inlier_count} RANSAC inliers)"
                    ),
                    evidence=(
                        f"SIFT/ORB matched two different extractions{t_note} with "
                        f"{result.match_count} Lowe-filtered matches and "
                        f"{result.inlier_count} RANSAC inliers "
                        f"(model={result.ransac_model or 'none'}, "
                        f"backend={result.backend}, transform={transform}). "
                        "Consistent with reused panels/regions across figures "
                        "after scale, rotation, or horizontal flip."
                    ),
                    location=(
                        f"Page {a.page + 1} / image {a.index} -> "
                        f"Page {b.page + 1} / image {b.index}"
                    ),
                    raw=raw_cross,
                )
            )
            if len(findings) >= _CROSS_SIFT_MAX_FINDINGS:
                return findings
    return findings


# ---------------------------------------------------------------------------
# P1: Panel-segment-then-match (SIFT on panel crops)
# ---------------------------------------------------------------------------

def _panel_then_match_findings(doc: ParsedDoc) -> list[Finding]:
    """Segment multipanel figures, then SIFT-match panel pairs."""
    try:
        from .panel_segmentation import _segment_panels
        from .sift_copymove import (
            _load_cv2,
            _read_image,
            available,
            match_two_arrays,
        )
    except Exception:  # noqa: BLE001
        return []
    if not available():
        return []
    cv2 = _load_cv2()
    if cv2 is None:
        return []

    findings: list[Finding] = []
    for img in doc.images or []:
        if _is_decorative_or_too_small(img):
            continue
        if not img.image_path:
            continue
        arr = _read_image(img.image_path)
        if arr is None:
            continue
        h, w = arr.shape[:2]
        if h < 128 or w < 128:
            continue
        gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
        boxes = _segment_panels(gray)
        if len(boxes) < 2:
            continue
        # Limit pairs: at most 8 panels
        boxes = boxes[:8]
        crops = []
        for x, y, bw, bh in boxes:
            if bw < 40 or bh < 40:
                crops.append(None)
                continue
            crops.append(arr[y : y + bh, x : x + bw])

        for i in range(len(crops)):
            for j in range(i + 1, len(crops)):
                if crops[i] is None or crops[j] is None:
                    continue
                # Skip heavily overlapping boxes (same panel split)
                xa, ya, wa, ha = boxes[i]
                xb, yb, wb, hb = boxes[j]
                inter_x = max(
                    0, min(xa + wa, xb + wb) - max(xa, xb)
                )
                inter_y = max(
                    0, min(ya + ha, yb + hb) - max(ya, yb)
                )
                inter = inter_x * inter_y
                union = wa * ha + wb * hb - inter
                if union > 0 and inter / union > 0.4:
                    continue
                transform = "identity"
                m = match_two_arrays(crops[i], crops[j])
                id_inliers = m.inlier_count if (m.ok and m.flagged) else 0
                if id_inliers < 25:
                    m_flip = match_two_arrays(crops[i], cv2.flip(crops[j], 1))
                    if m_flip.ok and m_flip.flagged and m_flip.inlier_count > id_inliers:
                        m = m_flip
                        transform = "hflip"
                if not m.ok or not m.flagged:
                    continue
                t_note = " (hflip)" if transform == "hflip" else ""
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=ImageForensicsDetector.name,
                        severity=m.severity,
                        title=(
                            f"Panel-to-panel SIFT match{t_note} "
                            f"({m.inlier_count} inliers)"
                        ),
                        evidence=(
                            f"After panel segmentation, panels "
                            f"{i + 1} and {j + 1} share "
                            f"{m.inlier_count} RANSAC-confirmed "
                            f"local features (matches={m.match_count}, "
                            f"backend={m.backend}, transform={transform}). "
                            "Suggests reused panel content inside a multipanel figure."
                        ),
                        location=(
                            f"Page {img.page + 1} / image {img.index} "
                            f"panels {boxes[i]} vs {boxes[j]}"
                        ),
                        raw={
                            "kind": "panel_sift_match",
                            "page": img.page,
                            "index": img.index,
                            "panel_a": list(boxes[i]),
                            "panel_b": list(boxes[j]),
                            "match_count": m.match_count,
                            "inlier_count": m.inlier_count,
                            "ransac_model": m.ransac_model,
                            "backend": m.backend,
                            "transform": transform,
                            "image_path": img.image_path,
                        },
                    )
                )
                if len(findings) >= 12:
                    return findings
    return findings


# ---------------------------------------------------------------------------
# P1: Optional PhotoHolmes-style backends
# ---------------------------------------------------------------------------

def _optional_backend_findings(doc: ParsedDoc) -> list[Finding]:
    try:
        from .image_backends import run_backends_on_path
    except Exception:  # noqa: BLE001
        return []
    findings: list[Finding] = []
    for img in doc.images or []:
        if _is_decorative_or_too_small(img):
            continue
        if not img.image_path or not Path(img.image_path).exists():
            continue
        hits = run_backends_on_path(
            img.image_path,
            context={
                "page": img.page,
                "index": img.index,
                "trace_id": doc.trace_id,
            },
        )
        for hit in hits:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=ImageForensicsDetector.name,
                    severity=hit.severity,
                    title=hit.title,
                    evidence=hit.evidence
                    or f"Optional backend {hit.backend} signal",
                    location=f"Page {img.page + 1} / image {img.index}",
                    raw={
                        "kind": "optional_backend",
                        "backend": hit.backend,
                        "backend_kind": hit.kind,
                        "page": img.page,
                        "index": img.index,
                        "image_path": img.image_path,
                        **hit.raw,
                    },
                )
            )
            if len(findings) >= 20:
                return findings
    return findings


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

_TEXTURE_GRID = 4
_TEXTURE_CELL_SIDE = 32
_TEXTURE_MIN_STD = 12.0
_TEXTURE_MAX_FINDINGS = 20
_TEXTURE_NEAR_HASH_DISTANCE = 4


def _rotated_cell_hashes(cell: Image.Image) -> dict[int, str]:
    """Average-hash variants for right-angle rotations of a texture cell."""
    # ponytail: right-angle rotations cover common copied-panel rotation
    # mistakes; upgrade path is keypoint matching for arbitrary angles/scale.
    return {
        degrees: _cell_phash(cell.rotate(degrees))
        for degrees in (90, 180, 270)
    }


def _texture_cells(
    img: ExtractedImage,
) -> list[tuple[int, int, bytes, str, dict[int, str], float]]:
    """Return high-information grid-cell fingerprints for one image."""
    if img.image_path is None:
        return []
    if _is_decorative_or_too_small(img):
        return []
    path = Path(img.image_path)
    if not path.exists():
        return []
    try:
        with Image.open(path) as im:
            im = im.convert("L").resize((256, 256))
            w, h = im.size
            cell_w = w // _TEXTURE_GRID
            cell_h = h // _TEXTURE_GRID
            cells: list[tuple[int, int, bytes, str, dict[int, str], float]] = []
            for r in range(_TEXTURE_GRID):
                for c in range(_TEXTURE_GRID):
                    cell = im.crop(
                        (
                            c * cell_w,
                            r * cell_h,
                            (c + 1) * cell_w,
                            (r + 1) * cell_h,
                        )
                    ).resize(
                        (
                            _TEXTURE_CELL_SIDE,
                            _TEXTURE_CELL_SIDE,
                        )
                    )
                    arr = np.asarray(cell, dtype=np.uint8)
                    std = float(arr.std())
                    if std < _TEXTURE_MIN_STD:
                        continue
                    cells.append(
                        (
                            r,
                            c,
                            arr.tobytes(),
                            _cell_phash(cell),
                            _rotated_cell_hashes(cell),
                            std,
                        )
                    )
            return cells
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "texture-overlap decode failed",
            extra={"path": str(path), "err": str(exc)},
        )
        return []


def _file_sha1(path: Path, max_bytes: int = 8_000_000) -> str | None:
    """SHA-1 of file contents (capped) for full-image identity."""
    import hashlib

    try:
        h = hashlib.sha1()
        with path.open("rb") as f:
            remaining = max_bytes
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return None


def _full_image_duplicate_findings(doc: ParsedDoc) -> list[Finding]:
    """Exact whole-image reuse across extractions (non-decorative only)."""
    by_hash: dict[str, list[ExtractedImage]] = {}
    for img in doc.images:
        if _is_decorative_or_too_small(img):
            continue
        path = img.image_path
        if not path:
            continue
        p = Path(path)
        if not p.exists():
            continue
        digest = _file_sha1(p)
        if not digest:
            continue
        by_hash.setdefault(digest, []).append(img)

    findings: list[Finding] = []
    for digest, imgs in by_hash.items():
        if len(imgs) < 2:
            continue
        # Distinct page/index pairs
        keys = {(im.page, im.index) for im in imgs}
        if len(keys) < 2:
            continue
        a, b = imgs[0], imgs[1]
        wa, ha, ba = _image_geometry(a)
        findings.append(
            Finding.make(
                trace_id=doc.trace_id,
                detector=ImageForensicsDetector.name,
                severity="high",
                title=(
                    f"Identical image file reused {len(imgs)} times "
                    f"across extractions"
                ),
                evidence=(
                    "Two or more extracted images share the same file "
                    "bytes (SHA-1). For scientific figures this can mean "
                    "the same panel was embedded multiple times or a "
                    "panel was substituted. Tiny decorative icons are "
                    "excluded by size gates."
                ),
                location=(
                    f"Page {a.page + 1} / image {a.index} -> "
                    f"Page {b.page + 1} / image {b.index}"
                    + (f" (+{len(imgs) - 2} more)" if len(imgs) > 2 else "")
                ),
                raw={
                    "kind": "full_image_duplicate",
                    "sha1": digest,
                    "count": len(imgs),
                    "images": [
                        {
                            "page": im.page,
                            "index": im.index,
                            "image_path": im.image_path,
                            "width": getattr(im, "width", 0),
                            "height": getattr(im, "height", 0),
                            "bytes_size": getattr(im, "bytes_size", 0),
                        }
                        for im in imgs[:12]
                    ],
                    "geometry_a": {"w": wa, "h": ha, "bytes": ba},
                },
            )
        )
        if len(findings) >= 10:
            break
    return findings


def _cell_bbox_px(img: ExtractedImage, row: int, col: int) -> list[int]:
    """Compute [x, y, w, h] pixel bbox for a grid cell in an ExtractedImage."""
    w, h, _b = _image_geometry(img)
    cw = max(1, w // _TEXTURE_GRID) if w > 0 else _TEXTURE_CELL_SIDE
    ch = max(1, h // _TEXTURE_GRID) if h > 0 else _TEXTURE_CELL_SIDE
    return [int(col * cw), int(row * ch), int(cw), int(ch)]


def _texture_overlap_findings(
    doc: ParsedDoc,
) -> list[Finding]:
    """Find exact, rotated, or near high-texture cell reuse across images.

    Deduplicates findings to emit at most 1 consolidated finding per image pair
    (per signal kind, suppressing redundant near_texture_overlap when an exact
    texture_overlap already matched the same pair) with region counts & top
    bboxes in ``raw``.
    """
    seen: dict[bytes, tuple[ExtractedImage, int, int, str, dict[int, str], float]] = {}
    near_seen: list[tuple[ExtractedImage, int, int, str, dict[int, str], float]] = []

    # Group cell hits by canonical (pair_key, kind)
    # entry: {"img_a": ExtractedImage, "img_b": ExtractedImage, "regions": list[dict]}
    grouped: dict[tuple[tuple[int, int], tuple[int, int], str], dict] = {}

    def _record(
        kind: str,
        img_a: ExtractedImage,
        r_a: int,
        c_a: int,
        std_a: float,
        img_b: ExtractedImage,
        r_b: int,
        c_b: int,
        std_b: float,
        *,
        distance: int = 0,
        rotation_degrees: int | None = None,
    ) -> None:
        ka = (img_a.page, img_a.index)
        kb = (img_b.page, img_b.index)
        if ka <= kb:
            pair_k = (ka, kb, kind)
            a_im, b_im = img_a, img_b
            ra, ca, rb, cb = r_a, c_a, r_b, c_b
            sa, sb = std_a, std_b
        else:
            pair_k = (kb, ka, kind)
            a_im, b_im = img_b, img_a
            ra, ca, rb, cb = r_b, c_b, r_a, c_a
            sa, sb = std_b, std_a
        bucket = grouped.setdefault(
            pair_k,
            {"img_a": a_im, "img_b": b_im, "regions": []},
        )
        reg: dict = {
            "cell_a": [ra, ca],
            "cell_b": [rb, cb],
            "bbox_a": _cell_bbox_px(a_im, ra, ca),
            "bbox_b": _cell_bbox_px(b_im, rb, cb),
            "hash_distance": int(distance),
            "std_a": round(float(sa), 2),
            "std_b": round(float(sb), 2),
        }
        if rotation_degrees is not None:
            reg["rotation_degrees"] = int(rotation_degrees)
        bucket["regions"].append(reg)

    for img in doc.images:
        if _is_decorative_or_too_small(img):
            continue
        for row, col, fp, ahash, rotated_hashes, std in _texture_cells(img):
            prev = seen.get(fp)
            if prev is None:
                seen[fp] = (img, row, col, ahash, rotated_hashes, std)
            else:
                other, other_row, other_col, _other_hash, _other_rotated_hashes, other_std = prev
                if (other.page, other.index) == (img.page, img.index):
                    continue
                _record(
                    "texture_overlap",
                    other,
                    other_row,
                    other_col,
                    other_std,
                    img,
                    row,
                    col,
                    std,
                    distance=0,
                )
                continue
            for (
                other,
                other_row,
                other_col,
                other_hash,
                other_rotated_hashes,
                other_std,
            ) in near_seen:
                if (other.page, other.index) == (img.page, img.index):
                    continue
                rotation_match = next(
                    (
                        degrees
                        for degrees, rotated_hash in other_rotated_hashes.items()
                        if rotated_hash == ahash
                    ),
                    None,
                )
                if rotation_match is None:
                    rotation_match = next(
                        (
                            degrees
                            for degrees, rotated_hash in rotated_hashes.items()
                            if rotated_hash == other_hash
                        ),
                        None,
                    )
                if rotation_match is not None:
                    _record(
                        "rotated_texture_overlap",
                        other,
                        other_row,
                        other_col,
                        other_std,
                        img,
                        row,
                        col,
                        std,
                        distance=0,
                        rotation_degrees=rotation_match,
                    )
                    break
                distance = bin(int(ahash, 16) ^ int(other_hash, 16)).count("1")
                if distance > _TEXTURE_NEAR_HASH_DISTANCE:
                    continue
                _record(
                    "near_texture_overlap",
                    other,
                    other_row,
                    other_col,
                    other_std,
                    img,
                    row,
                    col,
                    std,
                    distance=distance,
                )
                break
            near_seen.append((img, row, col, ahash, rotated_hashes, std))

    # Build at most 1 consolidated finding per (image_pair, kind), skipping
    # near_texture_overlap when exact texture_overlap already covers that pair.
    exact_pairs = {
        (ka, kb) for (ka, kb, kind) in grouped if kind == "texture_overlap"
    }
    findings: list[Finding] = []
    kind_order = {
        "texture_overlap": 0,
        "rotated_texture_overlap": 1,
        "near_texture_overlap": 2,
    }
    sorted_keys = sorted(
        grouped.keys(), key=lambda k: (kind_order.get(k[2], 9), k[0], k[1])
    )
    for pair_k in sorted_keys:
        ka, kb, kind = pair_k
        if kind == "near_texture_overlap" and (ka, kb) in exact_pairs:
            continue
        bucket = grouped[pair_k]
        a_im: ExtractedImage = bucket["img_a"]
        b_im: ExtractedImage = bucket["img_b"]
        regions: list[dict] = sorted(
            bucket["regions"],
            key=lambda r: (r["hash_distance"], -(r["std_a"] + r["std_b"])),
        )
        best = regions[0]
        n_reg = len(regions)
        top_regions = regions[:8]

        if kind == "texture_overlap":
            sev = "high"
            title = (
                f"Near-identical local image texture reused across images "
                f"({n_reg} region{'s' if n_reg != 1 else ''})"
            )
            evidence = (
                f"Two different extracted images share {n_reg} identical "
                "high-variance local texture block(s). Consistent with reused "
                "gel/band, shadow, or defect texture and warrants manual "
                "inspection of the source panels."
            )
        elif kind == "rotated_texture_overlap":
            sev = "medium"
            rot_deg = best.get("rotation_degrees")
            title = (
                f"Rotated local image texture reused across images "
                f"({n_reg} region{'s' if n_reg != 1 else ''}, {rot_deg}°)"
            )
            evidence = (
                f"Two different extracted images share {n_reg} matching "
                f"high-variance local texture block(s) after a right-angle "
                f"rotation ({rot_deg}°). Warrants manual inspection."
            )
        else:
            sev = "medium"
            title = (
                f"Similar local image texture reused across images "
                f"({n_reg} region{'s' if n_reg != 1 else ''})"
            )
            evidence = (
                f"Two different extracted images share {n_reg} highly similar "
                f"high-variance local texture region(s) (best hash distance "
                f"{best['hash_distance']}). Warrants manual inspection."
            )

        raw_tex: dict = {
            "kind": kind,
            "image_a": {
                "page": a_im.page,
                "index": a_im.index,
                "image_path": a_im.image_path,
            },
            "image_b": {
                "page": b_im.page,
                "index": b_im.index,
                "image_path": b_im.image_path,
            },
            "cell_a": best["cell_a"],
            "cell_b": best["cell_b"],
            "bbox_a": best["bbox_a"],
            "bbox_b": best["bbox_b"],
            "grid": _TEXTURE_GRID,
            "cell_side": _TEXTURE_CELL_SIDE,
            "region_count": n_reg,
            "top_regions": top_regions,
            "hash_distance": best["hash_distance"],
            "std_a": best["std_a"],
            "std_b": best["std_b"],
            "flags": [],
        }
        if "rotation_degrees" in best:
            raw_tex["rotation_degrees"] = best["rotation_degrees"]

        findings.append(
            Finding.make(
                trace_id=doc.trace_id,
                detector=ImageForensicsDetector.name,
                severity=sev,
                title=title,
                evidence=evidence,
                location=(
                    f"Page {a_im.page + 1} / image {a_im.index} "
                    f"cell ({best['cell_a'][0]},{best['cell_a'][1]}) -> "
                    f"Page {b_im.page + 1} / image {b_im.index} "
                    f"cell ({best['cell_b'][0]},{best['cell_b'][1]})"
                    + (f" (+{n_reg - 1} more)" if n_reg > 1 else "")
                ),
                raw=raw_tex,
            )
        )
        if len(findings) >= _TEXTURE_MAX_FINDINGS:
            break
    return findings

class ImageForensicsDetector:
    """Unified image forensics (P0/P1).

    Primary path: SIFT-CMFD + RANSAC, cross-image local match,
    panel-then-match, JPEG ghost. Secondary: ELA + grid aHash
    copy-move (demoted when SIFT is available). Plus texture
    overlap, full-file identity, optional PhotoHolmes backends.

    FP controls: decorative size gates, PNG ELA caps, multipanel
    grid demotion, summary risk score.
    """

    name = "image_forensics"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        settings = get_settings()
        findings: list[Finding] = []
        n_images = len(doc.images or [])
        n_skipped = 0

        # Detect whether SIFT path is live — demotes grid aHash.
        sift_live = False
        try:
            from .sift_copymove import available as _sift_available

            sift_live = bool(_sift_available())
        except Exception:  # noqa: BLE001
            sift_live = False
        grid_secondary = bool(_GRID_COPYMOVE_SECONDARY and sift_live)

        for img in doc.images:
            if _is_decorative_or_too_small(img):
                n_skipped += 1
                continue

            # P0 primary: SIFT-CMFD
            sift_cm = _sift_copy_move_check(img)
            sift_flagged = False
            if sift_cm is not None:
                sift_flagged = True
                sev, title, ev, loc, raw = sift_cm
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=title,
                        evidence=ev,
                        location=loc,
                        raw=raw,
                    )
                )

            # P0: JPEG ghost (JPEG only)
            ghost = _jpeg_ghost_check(img)
            if ghost is not None:
                sev, title, ev, loc, raw = ghost
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=title,
                        evidence=ev,
                        location=loc,
                        raw=raw,
                    )
                )

            # Secondary: ELA
            ela = _ela_check(img, settings)
            if ela is not None:
                sev, title, ev, loc, raw = ela
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=title,
                        evidence=ev,
                        location=loc,
                        raw=raw,
                    )
                )

            # Secondary: grid aHash (label secondary; demote if SIFT already hit)
            cm = _copy_move_check(
                img,
                settings,
                secondary=grid_secondary,
                sift_already_flagged=sift_flagged,
            )
            if cm is not None:
                sev, title, ev, loc, raw = cm
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=title,
                        evidence=ev,
                        location=loc,
                        raw=raw,
                    )
                )

            # P6.1: vertical gel/blot splice seam (screening-level)
            seam = _vertical_gel_seam_check(img)
            if seam is not None:
                sev, title, ev, loc, raw = seam
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=title,
                        evidence=ev,
                        location=loc,
                        raw=raw,
                    )
                )

        findings.extend(_full_image_duplicate_findings(doc))
        findings.extend(_texture_overlap_findings(doc))
        # P0 cross-image SIFT
        findings.extend(_cross_image_sift_findings(doc))
        # P1 panel-then-match
        findings.extend(_panel_then_match_findings(doc))
        # P1 optional backends
        findings.extend(_optional_backend_findings(doc))

        # Summary only when something was actually analyzable or we
        # already have component findings. Empty docs / path-less
        # stubs stay empty (legacy tests).
        # Count path-present non-decorative that we attempted.
        attempted = 0
        for img in doc.images or []:
            if _is_decorative_or_too_small(img):
                continue
            p = img.image_path
            if p and Path(p).exists():
                attempted += 1
        if n_images == 0 or (attempted == 0 and not findings):
            return DetectorResult(
                detector=self.name, ok=True, findings=findings
            )

        # Aggregate risk summary (similar spirit to table_forensics).
        by_kind: dict[str, int] = {}
        by_sev: dict[str, int] = {}
        score = 0.0
        for f in findings:
            kind = str((f.raw or {}).get("kind") or "other")
            by_kind[kind] = by_kind.get(kind, 0) + 1
            sev = str(f.severity)
            by_sev[sev] = by_sev.get(sev, 0) + 1
            # Weight primary local-feature signals slightly higher
            weight = 0.03
            if sev == "high":
                weight = 0.24 if kind in {
                    "sift_copy_move",
                    "cross_image_sift",
                    "panel_sift_match",
                    "full_image_duplicate",
                    "jpeg_ghost",
                } else 0.20
            elif sev == "medium":
                weight = 0.12 if kind in {
                    "sift_copy_move",
                    "cross_image_sift",
                    "panel_sift_match",
                    "jpeg_ghost",
                } else 0.09
            score += weight
        score = min(1.0, score)
        if score >= 0.55 or by_sev.get("high", 0) >= 2:
            sum_sev = "high"
        elif score >= 0.25 or by_sev.get("medium", 0) >= 2:
            sum_sev = "medium"
        else:
            sum_sev = "low"
        summary = Finding.make(
            trace_id=doc.trace_id,
            detector=self.name,
            severity=sum_sev,
            title=(
                f"image forensics: {len(findings)} signal(s) across "
                f"{n_images - n_skipped}/{n_images} images; "
                f"risk={score:.2f}"
            ),
            evidence=(
                "Aggregate of SIFT-CMFD (primary), cross-image local "
                "match, panel-then-match, JPEG ghost, ELA, secondary "
                "grid copy-move, vertical gel seam, full-image "
                "identity, and texture overlap. Decorative/tiny "
                "extractions excluded. "
                f"SIFT path={'on' if sift_live else 'off'}."
            ),
            location="image_forensics",
            raw={
                "kind": "image_forensics_summary",
                "risk_score": round(score, 3),
                "n_images": n_images,
                "n_skipped_decorative": n_skipped,
                "n_signals": len(findings),
                "by_kind": by_kind,
                "by_severity": by_sev,
                "sift_primary": sift_live,
                "grid_secondary": grid_secondary,
            },
        )
        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=[summary, *findings],
        )
