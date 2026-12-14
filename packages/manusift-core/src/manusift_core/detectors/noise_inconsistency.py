"""Noise-level inconsistency detector for image splicing (T9).

A spliced image is composed of
two or more regions that
came from different sources.
A natural camera captures an
image with a roughly uniform
sensor-noise pattern; a
spliced image combines two
patterns, so different
regions have visibly
different noise levels. The
Yao 2016 algorithm in
``Multimedia Tools and
Applications`` exploits this:

  1. Tile the image into small
     blocks (default 64x64).
  2. For each block, estimate
     the noise level by running
     a high-pass filter
     (Laplacian) and computing
     the variance of the
     filtered image. The
     variance is a robust proxy
     for noise energy because
     natural textures contribute
     a slowly varying signal
     while sensor noise
     contributes the high-
     frequency energy.
  3. Build the per-block noise
     map.
  4. Report any block whose
     noise level differs from
     the median by more than
     3 standard deviations.
     Spliced regions look like
     isolated outliers in the
     noise map.

The detector is fast (single
pass per image, no
external dependencies
beyond numpy and Pillow) and
is a useful complement to the
existing ``image_forensics``
ELA detector. ELA catches
JPEG-compression
inconsistencies; noise
inconsistency catches sensor
fingerprint inconsistencies
even on uncompressed images.

The detector does not require
the paper to be from a known
camera. It flags *any*
region whose noise level is
suspiciously different from
its neighbours.

Borrowed from Yao 2016,
"Detecting Image Splicing
Based on Noise Level
Inconsistency", Multimedia
Tools and Applications.
"""
from __future__ import annotations

import json

import numpy as np
from PIL import Image

from ..contracts import Finding, ParsedDoc
from ..runtime_cache import is_synthetic_chart_cached, read_scaled_gray_cached
from .base import DetectorResult


# Tunable constants. The
# 64x64 block size matches the
# value used in the original
# Yao paper. The 3-sigma
# threshold is conservative;
# raise to 4-sigma to reduce
# false positives, lower to
# 2-sigma to catch subtler
# splices.
BLOCK_SIZE: int = 64
SIGMA_THRESHOLD: float = 3.0


try:
    import cv2 as _cv2  # type: ignore
except Exception:  # noqa: BLE001
    _cv2 = None


def _read_image(path: str | None) -> np.ndarray | None:
    """Read an image as a ``uint8`` grayscale numpy array."""
    from ..path_utils import existing_file_path

    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    if _cv2 is not None:
        try:
            arr = _cv2.imread(path_str, _cv2.IMREAD_GRAYSCALE)
            if arr is not None and arr.ndim == 2:
                return arr
        except Exception:  # noqa: BLE001
            pass
    try:
        with Image.open(p) as img:
            return np.asarray(img.convert("L"), dtype=np.uint8)
    except Exception:  # noqa: BLE001
        return None


def _is_chart_or_flat(img: np.ndarray) -> bool:
    """True for synthetic bar charts / line diagrams with mostly flat pixels."""
    if img.ndim != 2 or img.shape[0] < 16 or img.shape[1] < 16:
        return True
    sample = img[::2, ::2] if img.size > 80_000 else img
    g = sample.astype(np.int16, copy=False)
    dx = np.abs(np.diff(g, axis=1))
    dy = np.abs(np.diff(g, axis=0))
    flat_frac = float(((dx[:-1, :] <= 2) & (dy[:, :-1] <= 2)).mean())
    hist = np.bincount(sample.ravel(), minlength=256)
    probs = hist[hist > 0].astype(np.float64) / float(sample.size)
    entropy = float(-(probs * np.log2(probs)).sum())
    if entropy < 2.8:
        return True
    qhist = np.bincount((sample >> 3).ravel(), minlength=32)
    top4_frac = float(np.sort(qhist)[-4:].sum() / float(sample.size))
    if flat_frac >= 0.68 and (top4_frac >= 0.65 or entropy < 3.8):
        return True
    return False


_IMMERKAER_SCALE: float = 1.2533141373155001  # sqrt(pi / 2)


def _laplacian_variance(block: np.ndarray) -> float:
    """Vectorized Immerkaer 3x3 high-pass noise variance with edge masking."""
    h, w = block.shape
    if h < 3 or w < 3:
        return 0.0
    f = block.astype(np.float32, copy=False)
    resp = (
        f[:-2, :-2]
        - 2.0 * f[:-2, 1:-1]
        + f[:-2, 2:]
        - 2.0 * f[1:-1, :-2]
        + 4.0 * f[1:-1, 1:-1]
        - 2.0 * f[1:-1, 2:]
        + f[2:, :-2]
        - 2.0 * f[2:, 1:-1]
        + f[2:, 2:]
    ) * (1.0 / 6.0)
    gx = np.abs(f[1:-1, 2:] - f[1:-1, :-2])
    gy = np.abs(f[2:, 1:-1] - f[:-2, 1:-1])
    grad = gx + gy
    edge_thr = max(35.0, float(np.percentile(grad[::2, ::2], 85)))
    mask = grad <= edge_thr
    n_valid = int(mask.sum())
    if n_valid >= max(16, int(0.15 * resp.size)):
        mean_abs = float(np.abs(resp[mask]).mean())
    else:
        mean_abs = float(np.abs(resp).mean())
    sigma = _IMMERKAER_SCALE * mean_abs
    return float(sigma * sigma)


def _noise_map(
    img: np.ndarray,
    block: int = BLOCK_SIZE,
) -> tuple[np.ndarray, int, int]:
    """Tile the image into ``block x block`` squares and return a 2-D noise map.

    Fully vectorized whole-image Immerkaer 3x3 filter + edge mask + block
    reduction in NumPy (~300x faster than the previous nested Python loop).
    """
    h, w = img.shape
    rows = h // block
    cols = w // block
    if rows < 2 or cols < 2:
        return np.empty((0, 0), dtype=np.float32), 0, 0

    ch = rows * block
    cw = cols * block
    f = img[:ch, :cw].astype(np.float32, copy=False)

    # Vectorized Immerkaer 3x3 noise filter + edge gradient over whole image
    resp = np.abs(
        f[:-2, :-2]
        - 2.0 * f[:-2, 1:-1]
        + f[:-2, 2:]
        - 2.0 * f[1:-1, :-2]
        + 4.0 * f[1:-1, 1:-1]
        - 2.0 * f[1:-1, 2:]
        + f[2:, :-2]
        - 2.0 * f[2:, 1:-1]
        + f[2:, 2:]
    ) * (1.0 / 6.0)
    grad = np.abs(f[1:-1, 2:] - f[1:-1, :-2]) + np.abs(f[2:, 1:-1] - f[:-2, 1:-1])

    # Strided 85th percentile suppresses strong text/axis/border edges fast
    global_edge_thr = max(40.0, float(np.percentile(grad[::2, ::2], 85)))
    non_edge = grad <= global_edge_thr

    # Pad 1px border to align cleanly onto (rows, block, cols, block)
    resp_full = np.pad(resp, ((1, 1), (1, 1)), mode="edge")
    mask_full = np.pad(non_edge, ((1, 1), (1, 1)), mode="edge")

    # Reshape into (rows, block, cols, block) and reduce all tiles in C/NumPy
    r_blocks = resp_full.reshape(rows, block, cols, block)
    m_blocks = mask_full.reshape(rows, block, cols, block)
    valid_counts = m_blocks.sum(axis=(1, 3)).astype(np.float32)
    masked_sum = (r_blocks * m_blocks).sum(axis=(1, 3))
    unmasked_mean = r_blocks.mean(axis=(1, 3))

    min_valid = float(max(16, int(0.15 * block * block)))
    mean_abs = np.where(
        valid_counts >= min_valid,
        masked_sum / np.maximum(valid_counts, 1.0),
        unmasked_mean,
    )
    sigma = _IMMERKAER_SCALE * mean_abs
    return (sigma * sigma).astype(np.float32), rows, cols


def _detect_bimodal_split(
    noise: np.ndarray,
) -> dict[str, float | int | str] | None:
    """Detect half-image / vertical or horizontal bimodal noise-level splices.

    A 50/50 split splice inflates the global MAD so standard MAD outlier
    detection misses both halves. This checks every interior vertical/horizontal
    split for two internally consistent regions with a large noise variance ratio.
    """
    if noise.size == 0:
        return None
    rows, cols = noise.shape
    if rows < 2 or cols < 2:
        return None

    # Work in noise-sigma space (sqrt of variance) for linear interpretability
    sig = np.sqrt(np.maximum(noise, 0.0))
    best: dict[str, float | int | str] | None = None
    best_score = 0.0

    # Vertical splits (left vs right)
    if cols >= 4:
        for c in range(1, cols):
            if min(c, cols - c) < 1:
                continue
            left = sig[:, :c].ravel()
            right = sig[:, c:].ravel()
            ml = float(np.median(left))
            mr = float(np.median(right))
            if min(ml, mr) < 0.75:
                continue
            ratio = max(ml, mr) / max(min(ml, mr), 0.25)
            if ratio < 1.85:
                continue
            il = float(np.percentile(left, 75) - np.percentile(left, 25))
            ir = float(np.percentile(right, 75) - np.percentile(right, 25))
            sep = abs(ml - mr) / max(il + ir, 0.5)
            if sep >= 2.5 and ratio > best_score:
                best_score = ratio
                best = {
                    "axis": "vertical",
                    "split_index": int(c),
                    "split_fraction": round(c / float(cols), 4),
                    "sigma_a": round(ml, 3),
                    "sigma_b": round(mr, 3),
                    "sigma_ratio": round(ratio, 3),
                    "variance_ratio": round(ratio * ratio, 3),
                    "separation_iqr": round(sep, 3),
                }

    # Horizontal splits (top vs bottom)
    if rows >= 4:
        for r in range(1, rows):
            if min(r, rows - r) < 1:
                continue
            top = sig[:r, :].ravel()
            bot = sig[r:, :].ravel()
            mt = float(np.median(top))
            mb = float(np.median(bot))
            if min(mt, mb) < 0.75:
                continue
            ratio = max(mt, mb) / max(min(mt, mb), 0.25)
            if ratio < 1.85:
                continue
            it = float(np.percentile(top, 75) - np.percentile(top, 25))
            ib = float(np.percentile(bot, 75) - np.percentile(bot, 25))
            sep = abs(mt - mb) / max(it + ib, 0.5)
            if sep >= 2.5 and ratio > best_score:
                best_score = ratio
                best = {
                    "axis": "horizontal",
                    "split_index": int(r),
                    "split_fraction": round(r / float(rows), 4),
                    "sigma_a": round(mt, 3),
                    "sigma_b": round(mb, 3),
                    "sigma_ratio": round(ratio, 3),
                    "variance_ratio": round(ratio * ratio, 3),
                    "separation_iqr": round(sep, 3),
                }
    return best


def _find_outliers(
    noise: np.ndarray,
    sigma: float = SIGMA_THRESHOLD,
) -> list[tuple[int, int, float, float]]:
    """Find blocks whose noise level deviates from the median by > ``sigma`` MADs."""
    if noise.size == 0:
        return []
    median = float(np.median(noise))
    mad = float(np.median(np.abs(noise - median)))
    if mad <= 0.15:
        return []
    outliers: list[tuple[int, int, float, float]] = []
    rows, cols = noise.shape
    for r in range(rows):
        for c in range(cols):
            val = float(noise[r, c])
            deviation = abs(val - median) / mad
            # Require both MAD deviation AND meaningful relative noise change (>= 45%)
            rel_diff = abs(val - median) / max(median, 1.0)
            if deviation > sigma and rel_diff >= 0.45:
                outliers.append((r, c, val, float(deviation)))
    return outliers


class NoiseInconsistencyDetector:
    """Run the noise-level
    inconsistency algorithm on
    every image. One finding per
    image that contains at
    least one outlier block.
    Severity is "high" for
    >= 3 outlier blocks,
    "medium" for 1-2."""

    name = "image_noise_inconsistency"

    def run(self, doc: ParsedDoc) -> DetectorResult:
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
            arr = scaled[0]
            h, w = arr.shape
            if h < BLOCK_SIZE * 2 or w < BLOCK_SIZE * 2:
                continue
            if _is_chart_or_flat(arr):
                continue
            noise, rows, cols = _noise_map(arr)
            if noise.size == 0:
                continue
            outliers = _find_outliers(noise)
            bimodal = _detect_bimodal_split(noise)
            if not outliers and bimodal is None:
                continue
            # If bimodal split fired without MAD outliers, populate outlier
            # coordinates for the higher-noise half so heatmaps & regions work.
            if not outliers and bimodal is not None:
                split_idx = int(bimodal["split_index"])
                axis = str(bimodal["axis"])
                high_on_b = float(bimodal["sigma_b"]) >= float(bimodal["sigma_a"])
                ratio = float(bimodal["sigma_ratio"])
                for r in range(rows):
                    for c in range(cols):
                        in_b = (c >= split_idx) if axis == "vertical" else (r >= split_idx)
                        if in_b == high_on_b:
                            outliers.append((r, c, float(noise[r, c]), ratio))
            if bimodal is not None and float(bimodal["sigma_ratio"]) >= 2.0:
                severity = "medium"
            else:
                severity = (
                    "high"
                    if len(outliers) >= 200
                    else "medium"
                    if len(outliers) >= 50
                    else "low"
                )
            heatmap = _ascii_heatmap(noise, outliers)
            outlier_dicts = [
                {
                    "row": int(r),
                    "col": int(c),
                    "value": float(v),
                    "deviation_mad": float(d),
                }
                for r, c, v, d in outliers
            ]
            raw_payload = {
                "kind": "noise_inconsistency",
                "page": img.page,
                "index": img.index,
                "image_index": img.index,
                "block_size": BLOCK_SIZE,
                "grid_rows": rows,
                "grid_cols": cols,
                "outlier_count": len(outliers),
                "outliers": outlier_dicts[:32],
                "heatmap": heatmap,
            }
            if bimodal is not None:
                raw_payload["bimodal_split"] = bimodal
                raw_payload["split_ratio"] = float(bimodal["sigma_ratio"])
            title = (
                f"Image {img.index} on page {img.page + 1} has "
                f"bimodal noise split ({bimodal['axis']} ratio="
                f"{bimodal['sigma_ratio']:.2f}x)"
                if bimodal is not None
                else f"Image {img.index} on page {img.page + 1} has "
                f"{len(outliers)} block(s) with anomalous noise level"
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=severity,
                    title=title,
                    location=(
                        f"Page {img.page + 1} / image {img.index}, blocks: "
                        f"{', '.join(f'({r},{c})' for r, c, _, _ in outliers[:5])}"
                    ),
                    evidence=json.dumps(raw_payload),
                    raw=raw_payload,
                )
            )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


def _ascii_heatmap(
    noise: np.ndarray,
    outliers: list[tuple[int, int, float, float]],
) -> str:
    """Render a small ASCII
    heatmap of the noise level
    so the user can see the
    outliers in context. Each
    cell is one of:

      * ``.`` -- below median
      * ``:`` -- near median
      * ``#`` -- above median
      * ``*`` -- flagged outlier

    The grid is rendered with
    one row per text line; the
    block-coordinates are
    aligned to the right so the
    user can locate the
    outliers in the original
    image."""
    if noise.size == 0:
        return ""
    median = float(np.median(noise))
    mad = float(np.median(np.abs(noise - median))) or 1.0
    rows, cols = noise.shape
    out: list[str] = []
    for r in range(rows):
        line = []
        for c in range(cols):
            deviation = abs(noise[r, c] - median) / mad
            if (r, c) in {(o[0], o[1]) for o in outliers}:
                line.append("*")
            elif deviation > 1.0:
                line.append("#")
            elif deviation > 0.5:
                line.append(":")
            else:
                line.append(".")
        out.append("".join(line))
    return "\n".join(out)
