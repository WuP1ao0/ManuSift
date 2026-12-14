"""SIFT copy-move core + standalone pipeline detector (``image_sift_copymove``).

**Ownership (P3):** shared algorithm core for ``image_forensics`` (within-
image CMFD, cross-image match helpers) **and** the registered offline
detector ``SiftCopyMoveDetector``. Forensics is the suite owner; this
module owns the reusable SIFT/RANSAC implementation. Both may emit
findings under different detector names — do not remove either from
the pipeline without a double-count audit. See ``docs/DETECTOR_LAYERS.md``.

Primary algorithm (SIFT-CMFD style, literature defaults):

  1. Detect SIFT keypoints + 128-d descriptors (OpenCV SIFT_create).
  2. Self-match with FLANN / BFMatcher + Lowe ratio test.
  3. Drop matches closer than ``MIN_PIXEL_DISTANCE``.
  4. Cluster surviving matches by translation vector.
  5. **P0**: verify the largest cluster with RANSAC affine
     (``cv2.estimateAffinePartial2D``) — keep only clusters with
     enough inliers. Homography is tried as a secondary model.
  6. Emit a finding when ``largest_cluster >= MIN_CLUSTER_SIZE``
     and RANSAC inliers pass ``MIN_RANSAC_INLIERS``.

Also exposes reusable helpers used by ``image_forensics``:

  * ``analyze_copymove_path`` — single-image CMFD summary
  * ``match_two_images`` — cross-image local keypoint match
  * ``match_two_arrays`` — same for in-memory crops (panel-then-match)

The detector works on every image in ``doc.images``. Severity is
"high" for large RANSAC-confirmed clusters, "medium" otherwise.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import Any

from PIL import Image

_HAS_NUMPY = find_spec("numpy") is not None
_HAS_CV2 = find_spec("cv2") is not None

from ..contracts import Finding, ParsedDoc
from ..runtime_cache import (
    fast_ncc_gray,
    get_runtime_cache,
    is_synthetic_chart_fast,
    read_image_bgr_cached,
    read_scaled_gray_cached,
)
from .base import DetectorResult


# ---------------------------------------------------------------------------
# Tunables (literature defaults; env overrides for pilot calibration)
# ---------------------------------------------------------------------------

LOWE_RATIO: float = float(os.environ.get("MANUSIFT_SIFT_LOWE_RATIO", "0.75"))
MIN_PIXEL_DISTANCE: int = int(os.environ.get("MANUSIFT_SIFT_MIN_PX_DIST", "32"))
MIN_CLUSTER_SIZE: int = int(os.environ.get("MANUSIFT_SIFT_MIN_CLUSTER", "8"))
HIGH_SEVERITY_THRESHOLD: int = int(
    os.environ.get("MANUSIFT_SIFT_HIGH_CLUSTER", "20")
)
# 2026-07 (negative_controls_v1): the "high" verdict band for
# confirmed copy-move evidence. Kept separate from the soft-flag
# threshold above (which stays at 20 for recall).
HIGH_INLIERS: int = int(
    os.environ.get("MANUSIFT_SIFT_HIGH_INLIERS", "20")
)
# P0: RANSAC confirmation — a pure translation cluster without a
# coherent affine/homography is demoted or dropped.
MIN_RANSAC_INLIERS: int = int(os.environ.get("MANUSIFT_SIFT_MIN_INLIERS", "6"))
RANSAC_REPROJ_THRESH: float = float(
    os.environ.get("MANUSIFT_SIFT_RANSAC_THRESH", "5.0")
)
# Cross-image pair match
CROSS_MIN_MATCHES: int = int(os.environ.get("MANUSIFT_SIFT_CROSS_MIN", "12"))
CROSS_MIN_INLIERS: int = int(os.environ.get("MANUSIFT_SIFT_CROSS_INLIERS", "8"))
# 2026-07 (negative_controls_v1): cross-image inlier counts on
# legitimate papers and on fraud papers overlap heavily below
# ~25 (same-style axes/templates legitimately share local
# features). "high" is reserved for strong geometrically verified matches.
CROSS_HIGH_INLIERS: int = int(
    os.environ.get("MANUSIFT_SIFT_CROSS_HIGH_INLIERS", "25")
)
# Cap descriptors and working dimension for speed on huge figures
MAX_KEYPOINTS: int = int(os.environ.get("MANUSIFT_SIFT_MAX_KP", "280"))
MAX_WORK_SIDE: int = int(os.environ.get("MANUSIFT_SIFT_MAX_SIDE", "320"))
# Prefer SIFT; fall back to ORB when SIFT unavailable
FEATURE_BACKEND: str = os.environ.get("MANUSIFT_SIFT_BACKEND", "auto")


@dataclass
class CopyMoveAnalysis:
    """Structured single-image CMFD result."""

    ok: bool
    reason: str = ""
    keypoint_count: int = 0
    match_count: int = 0
    largest_cluster: int = 0
    ransac_inliers: int = 0
    ransac_model: str = ""  # "affine" | "homography" | ""
    width: int = 0
    height: int = 0
    backend: str = ""  # "sift" | "orb"
    flagged: bool = False
    severity: str = "low"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CrossMatchAnalysis:
    """Cross-image (or crop-pair) keypoint match result."""

    ok: bool
    reason: str = ""
    match_count: int = 0
    inlier_count: int = 0
    ransac_model: str = ""
    backend: str = ""
    flagged: bool = False
    severity: str = "low"
    extra: dict[str, Any] = field(default_factory=dict)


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


def available() -> bool:
    """True when OpenCV + numpy are importable."""
    return bool(_HAS_CV2 and _HAS_NUMPY)


def _read_image(path: str) -> Any | None:
    """Read an image as a BGR numpy array (using per-doc runtime cache when active)."""
    return read_image_bgr_cached(path)


def _downscale_gray(gray: Any, max_side: int = MAX_WORK_SIDE) -> tuple[Any, float]:
    cv2 = _load_cv2()
    h, w = gray.shape[:2]
    longest = max(h, w)
    if cv2 is not None and max_side > 0 and longest > max_side:
        scale = float(max_side) / float(longest)
        nh = max(16, int(round(h * scale)))
        nw = max(16, int(round(w * scale)))
        return cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA), scale
    return gray, 1.0


def _scale_bbox_up(bbox: list[int] | None, scale: float) -> list[int] | None:
    if bbox is None or scale >= 0.999 or scale <= 0.0:
        return bbox
    inv = 1.0 / scale
    return [int(round(v * inv)) for v in bbox]


_CACHED_DETECTOR: tuple[str, int, Any, str] | None = None


def _create_detector(cv2: Any) -> tuple[Any, str] | None:
    """Create (and cache) SIFT or ORB feature detector."""
    global _CACHED_DETECTOR
    prefer = (FEATURE_BACKEND or "auto").strip().lower()
    if _CACHED_DETECTOR is not None and _CACHED_DETECTOR[0] == prefer and _CACHED_DETECTOR[1] == MAX_KEYPOINTS:
        return _CACHED_DETECTOR[2], _CACHED_DETECTOR[3]
    if prefer in {"auto", "sift"}:
        try:
            det = cv2.SIFT_create(nfeatures=MAX_KEYPOINTS)
            _CACHED_DETECTOR = (prefer, MAX_KEYPOINTS, det, "sift")
            return det, "sift"
        except Exception:  # noqa: BLE001
            if prefer == "sift":
                return None
    if prefer in {"auto", "orb"}:
        try:
            det = cv2.ORB_create(nfeatures=MAX_KEYPOINTS)
            _CACHED_DETECTOR = (prefer, MAX_KEYPOINTS, det, "orb")
            return det, "orb"
        except Exception:  # noqa: BLE001
            return None
    return None


def _detect_features_gray(gray: Any) -> tuple[Any, Any, str] | None:
    """Detect keypoints + descriptors directly on a grayscale array."""
    cv2 = _load_cv2()
    if cv2 is None or gray is None:
        return None
    created = _create_detector(cv2)
    if created is None:
        return None
    det, backend = created
    kp, des = det.detectAndCompute(gray, None)
    if des is None or len(kp) < 2:
        return None
    if len(kp) > MAX_KEYPOINTS:
        order = sorted(
            range(len(kp)),
            key=lambda i: float(getattr(kp[i], "response", 0.0)),
            reverse=True,
        )[:MAX_KEYPOINTS]
        kp = [kp[i] for i in order]
        des = des[order]
    return kp, des, backend


def _detect_features(img_bgr: Any) -> tuple[Any, Any, str] | None:
    """Detect keypoints + descriptors. Returns ``(kp, des, backend)``."""
    cv2 = _load_cv2()
    if cv2 is None:
        return None
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    return _detect_features_gray(gray)


def extract_features_cached(
    path: str | None,
    *,
    doc: ParsedDoc | None = None,
    hflip: bool = False,
) -> tuple[Any, Any, str, Any, float, int, int] | None:
    """Extract & cache SIFT/ORB features ONCE per non-chart image.

    Returns ``(kp, des, backend, gray_scaled, scale, orig_w, orig_h)`` or ``None``.
    """
    from ..path_utils import existing_file_path

    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    cache = get_runtime_cache(doc)
    ckey = (path_str, MAX_WORK_SIDE, bool(hflip))
    if cache is not None and ckey in cache.sift_features:
        return cache.sift_features[ckey]

    scaled = read_scaled_gray_cached(path_str, max_side=MAX_WORK_SIDE, doc=doc)
    if scaled is None:
        if cache is not None:
            cache.sift_features[ckey] = None
        return None
    gray_s, scale = scaled
    sh, sw = gray_s.shape[:2]
    orig_w = int(round(sw / scale)) if scale > 0 else sw
    orig_h = int(round(sh / scale)) if scale > 0 else sh
    if min(orig_h, orig_w) < 64 or min(sh, sw) < 48:
        if cache is not None:
            cache.sift_features[ckey] = None
        return None
    if is_synthetic_chart_fast(gray_s):
        if cache is not None:
            cache.sift_features[ckey] = None
        return None
    cv2 = _load_cv2()
    work_gray = cv2.flip(gray_s, 1) if (hflip and cv2 is not None) else gray_s
    det = _detect_features_gray(work_gray)
    if det is None:
        if cache is not None:
            cache.sift_features[ckey] = None
        return None
    kp, des, backend = det
    result = (kp, des, backend, work_gray, scale, orig_w, orig_h)
    if cache is not None:
        cache.sift_features[ckey] = result
    return result


def _detect_sift(img_bgr: Any) -> tuple[Any, Any] | None:
    """Backward-compatible: SIFT/ORB keypoints + descriptors only."""
    out = _detect_features(img_bgr)
    if out is None:
        return None
    return out[0], out[1]


def _knn_match(
    des1: Any,
    des2: Any,
    backend: str,
    *,
    self_match: bool = False,
    keypoints: Any | None = None,
) -> list[tuple[int, int, float]]:
    """Lowe-ratio knn matches. For self-match, des1 is des2."""
    cv2 = _load_cv2()
    if cv2 is None:
        return []
    if len(des1) < 2 or len(des2) < 2:
        return []

    # For self-match, pair[0] is almost always the keypoint matched to itself
    # (queryIdx == trainIdx, distance == 0). Query k=3 (clamped to len(des2))
    # so we retain two distinct non-self neighbors for the Lowe ratio test.
    k = min(3, len(des2)) if self_match else 2
    if k < 2:
        return []

    # ORB uses Hamming; SIFT uses fast exact SIMD BFMatcher for <=600 descriptors
    if backend == "orb":
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    elif len(des1) <= 600 and len(des2) <= 600:
        matcher = cv2.BFMatcher(cv2.NORM_L2, crossCheck=False)
    else:
        # FLANN for large SIFT descriptor sets
        try:
            flann = cv2.FlannBasedMatcher(
                dict(algorithm=1, trees=4), dict(checks=64)
            )
            pairs = flann.knnMatch(des1, des2, k=k)
        except Exception:  # noqa: BLE001
            matcher = cv2.BFMatcher(cv2.NORM_L2, crossCheck=False)
            try:
                pairs = matcher.knnMatch(des1, des2, k=k)
            except Exception:  # noqa: BLE001
                return []
        else:
            return _filter_lowe(
                pairs, self_match=self_match, keypoints=keypoints
            )

    try:
        pairs = matcher.knnMatch(des1, des2, k=k)
    except Exception:  # noqa: BLE001
        return []
    return _filter_lowe(pairs, self_match=self_match, keypoints=keypoints)


def _spatial_distance(keypoints: Any, i: int, j: int) -> float:
    p1 = keypoints[i].pt
    p2 = keypoints[j].pt
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    return float((dx * dx + dy * dy) ** 0.5)


def _filter_lowe(
    pairs: Any,
    *,
    self_match: bool,
    keypoints: Any | None = None,
) -> list[tuple[int, int, float]]:
    out: list[tuple[int, int, float]] = []
    ratio = LOWE_RATIO
    for pair in pairs:
        if pair is None or len(pair) < 2:
            continue
        if self_match:
            non_self = [d for d in pair if d.queryIdx != d.trainIdx]
            if not non_self:
                continue
            m = non_self[0]
            # Exact byte-clone match (distance == 0.0): allow when spatially
            # separated by at least MIN_PIXEL_DISTANCE (or defer spatial gate
            # to _cluster_by_translation if keypoints were not passed).
            if m.distance == 0.0:
                if (
                    keypoints is None
                    or _spatial_distance(keypoints, m.queryIdx, m.trainIdx)
                    >= MIN_PIXEL_DISTANCE
                ):
                    out.append((m.queryIdx, m.trainIdx, 0.0))
                continue
            if len(non_self) < 2:
                continue
            n = non_self[1]
            if n.distance <= 0:
                continue
            if m.distance >= n.distance * ratio:
                continue
            out.append((m.queryIdx, m.trainIdx, float(m.distance)))
        else:
            m, n = pair[0], pair[1]
            if n.distance <= 0:
                continue
            if m.distance >= n.distance * ratio:
                continue
            out.append((m.queryIdx, m.trainIdx, float(m.distance)))
    out.sort(key=lambda x: x[2])
    return out


def _match_self(
    descriptors: Any,
    backend: str = "sift",
    *,
    keypoints: Any | None = None,
) -> list[tuple[int, int, float]]:
    """Self-match every keypoint against the same set."""
    return _knn_match(
        descriptors,
        descriptors,
        backend,
        self_match=True,
        keypoints=keypoints,
    )


def _cluster_by_translation(
    keypoints: Any,
    matches: list[tuple[int, int, float]],
    img_w: int = 0,
    img_h: int = 0,
) -> tuple[int, list[tuple[int, int]]]:
    """Greedy cluster by translation; return (best_size, best_pairs).

    ``best_pairs`` is list of ``(queryIdx, trainIdx)`` in the largest
    cluster (for RANSAC).
    """
    if not matches:
        return 0, []
    useful: list[tuple[float, float, int, int]] = []
    for i, j, _ in matches:
        p1 = keypoints[i].pt
        p2 = keypoints[j].pt
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        if (dx * dx + dy * dy) ** 0.5 < MIN_PIXEL_DISTANCE:
            continue
        useful.append((dx, dy, i, j))
    if not useful:
        return 0, []

    assigned = [False] * len(useful)
    biggest = 0
    best_pairs: list[tuple[int, int]] = []
    for c_idx, (cx, cy, _, _) in enumerate(useful):
        if assigned[c_idx]:
            continue
        size = 0
        pairs: list[tuple[int, int]] = []
        for j_idx in range(c_idx, len(useful)):
            if assigned[j_idx]:
                continue
            jx, jy, qi, ti = useful[j_idx]
            if ((jx - cx) ** 2 + (jy - cy) ** 2) ** 0.5 < MIN_PIXEL_DISTANCE:
                assigned[j_idx] = True
                size += 1
                pairs.append((qi, ti))
        if size > biggest:
            biggest = size
            best_pairs = pairs
        if biggest >= MIN_CLUSTER_SIZE * 3:
            # early exit — already high signal
            return biggest, best_pairs
    return biggest, best_pairs


def _inlier_geometry_ok(
    np: Any,
    pts: Any,
    *,
    min_unique: int = MIN_RANSAC_INLIERS,
) -> tuple[bool, list[int] | None]:
    """Validate spatial spread & non-collinearity of RANSAC inlier points.

    Returns ``(is_valid, [x, y, w, h])``.
    """
    arr = np.asarray(pts, dtype=np.float32).reshape(-1, 2)
    if arr.shape[0] < min_unique:
        return False, None
    # Count unique rounded pixel positions so stacked keypoints do not inflate inliers.
    uniq = {
        (int(round(float(x))), int(round(float(y))))
        for x, y in arr
    }
    if len(uniq) < min(min_unique, 4):
        return False, None
    x0 = float(arr[:, 0].min())
    y0 = float(arr[:, 1].min())
    x1 = float(arr[:, 0].max())
    y1 = float(arr[:, 1].max())
    bw = x1 - x0
    bh = y1 - y0
    # Reject collapsed bounding boxes (all points on a tiny patch or thin line).
    if bw < 6.0 or bh < 6.0 or (bw * bh) < 80.0:
        return False, None
    # Reject collinear point clouds (e.g., chart axes / panel borders).
    centered = arr - arr.mean(axis=0, keepdims=True)
    try:
        sv = np.linalg.svd(centered, compute_uv=False)
        if sv.size < 2 or sv[0] <= 1e-6:
            return False, None
        if float(sv[1] / sv[0]) < 0.03:
            return False, None
    except Exception:  # noqa: BLE001
        return False, None
    bbox = [
        int(round(x0)),
        int(round(y0)),
        max(1, int(round(bw))),
        max(1, int(round(bh))),
    ]
    return True, bbox


def _affine_matrix_ok(np: Any, M: Any) -> bool:
    """Reject degenerate or extreme-scale affine matrices."""
    if M is None:
        return False
    arr = np.asarray(M, dtype=np.float64)
    if arr.shape != (2, 3) or not np.all(np.isfinite(arr)):
        return False
    A = arr[:, :2]
    det = float(np.linalg.det(A))
    if det <= 1e-6:
        return False
    try:
        sv = np.linalg.svd(A, compute_uv=False)
    except Exception:  # noqa: BLE001
        return False
    if sv.size < 2 or sv[1] < 0.25 or sv[0] > 4.0:
        return False
    if sv[0] / max(sv[1], 1e-6) > 4.0:
        return False
    return True


def _homography_matrix_ok(
    np: Any,
    H: Any,
    src_bbox: list[int],
) -> bool:
    """Reject degenerate, flipped, or extreme-scale/perspective homographies."""
    if H is None:
        return False
    arr = np.asarray(H, dtype=np.float64)
    if arr.shape != (3, 3) or not np.all(np.isfinite(arr)):
        return False
    if abs(arr[2, 2]) < 1e-6:
        return False
    arr = arr / arr[2, 2]
    det_full = float(np.linalg.det(arr))
    if abs(det_full) < 1e-6:
        return False
    # Project the 4 corners of the source inlier bbox to verify convexity,
    # orientation preservation, and non-collapsed area ratio.
    x, y, w, h = src_bbox
    corners = np.array(
        [[x, y, 1.0], [x + w, y, 1.0], [x + w, y + h, 1.0], [x, y + h, 1.0]],
        dtype=np.float64,
    )
    proj = (arr @ corners.T).T
    if np.any(proj[:, 2] <= 0.1):
        return False
    pts2 = proj[:, :2] / proj[:, 2:3]
    if not np.all(np.isfinite(pts2)):
        return False
    # Check convexity + positive orientation (all 4 cross products > 0)
    crosses: list[float] = []
    for k in range(4):
        p0 = pts2[k]
        p1 = pts2[(k + 1) % 4]
        p2 = pts2[(k + 2) % 4]
        v1 = p1 - p0
        v2 = p2 - p1
        crosses.append(float(v1[0] * v2[1] - v1[1] * v2[0]))
    if not (all(c > 0 for c in crosses) or all(c < 0 for c in crosses)):
        return False
    # Require positive orientation (no unintended mirror fold inside H)
    if all(c < 0 for c in crosses):
        return False
    # Shoelace area of projected quad vs source bbox area
    src_area = float(w * h)
    dst_area = 0.5 * abs(
        sum(
            float(pts2[k, 0] * pts2[(k + 1) % 4, 1] - pts2[(k + 1) % 4, 0] * pts2[k, 1])
            for k in range(4)
        )
    )
    if dst_area < 80.0:
        return False
    area_ratio = dst_area / max(src_area, 1.0)
    # Linear scale in [0.25, 4.0] => area ratio in [0.0625, 16.0]
    if area_ratio < 0.0625 or area_ratio > 16.0:
        return False
    # Check edge scale ratios individually to reject extreme squash/stretch
    edge_lens_src = [float(w), float(h), float(w), float(h)]
    for k in range(4):
        e_dst = float(np.linalg.norm(pts2[(k + 1) % 4] - pts2[k]))
        ratio = e_dst / max(edge_lens_src[k], 1.0)
        if ratio < 0.25 or ratio > 4.0:
            return False
    return True


def _verify_patch_ncc(
    gray_a: Any,
    gray_b: Any,
    bbox_a: list[int] | None,
    bbox_b: list[int] | None,
    matrix: Any | None = None,
    model: str = "",
) -> tuple[float, float]:
    """Compute warped-patch NCC and min patch texture std between matched regions."""
    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None or gray_a is None or gray_b is None:
        return 0.0, 0.0
    if bbox_a is None or bbox_b is None:
        return 0.0, 0.0
    ha, wa = gray_a.shape[:2]
    hb, wb = gray_b.shape[:2]
    ax, ay, aw, ah = [int(v) for v in bbox_a]
    bx, by, bw, bh = [int(v) for v in bbox_b]
    ax0, ay0 = max(0, ax), max(0, ay)
    ax1, ay1 = min(wa, ax + max(aw, 1)), min(ha, ay + max(ah, 1))
    bx0, by0 = max(0, bx), max(0, by)
    bx1, by1 = min(wb, bx + max(bw, 1)), min(hb, by + max(bh, 1))
    if (ax1 - ax0) < 8 or (ay1 - ay0) < 8 or (bx1 - bx0) < 8 or (by1 - by0) < 8:
        return 0.0, 0.0
    crop_a = gray_a[ay0:ay1, ax0:ax1]
    crop_b = gray_b[by0:by1, bx0:bx1]
    min_std = float(min(crop_a.std(), crop_b.std()))

    if matrix is not None and model == "affine":
        try:
            tw, th = bx1 - bx0, by1 - by0
            M_shift = np.array(matrix, dtype=np.float64).copy()
            M_shift[0, 2] -= float(bx0)
            M_shift[1, 2] -= float(by0)
            warped = cv2.warpAffine(gray_a, M_shift, (tw, th), flags=cv2.INTER_LINEAR, borderValue=0)
            valid = cv2.warpAffine(
                np.full_like(gray_a, 255), M_shift, (tw, th), flags=cv2.INTER_NEAREST, borderValue=0
            ) > 127
            if int(valid.sum()) >= 64:
                wa_v = warped[valid].astype(np.float32)
                wb_v = crop_b[valid].astype(np.float32)
                std_w = float(min(wa_v.std(), wb_v.std()))
                wa_v -= float(wa_v.mean())
                wb_v -= float(wb_v.mean())
                denom = float(np.sqrt(np.sum(wa_v * wa_v) * np.sum(wb_v * wb_v)))
                if denom > 1e-6:
                    return round(float(np.sum(wa_v * wb_v) / denom), 4), round(std_w, 2)
        except Exception:  # noqa: BLE001
            pass
    return round(fast_ncc_gray(crop_a, crop_b), 4), round(min_std, 2)


def _ransac_verify_with_matrix(
    keypoints: Any,
    pairs: list[tuple[int, int]],
    *,
    keypoints_b: Any | None = None,
) -> tuple[int, str, list[int] | None, list[int] | None, Any | None]:
    """RANSAC affine (then homography) returning ``(inliers, model, bbox_a, bbox_b, matrix)``."""
    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None or len(pairs) < MIN_RANSAC_INLIERS:
        return 0, "", None, None, None

    kpb = keypoints if keypoints_b is None else keypoints_b
    src = np.float32([keypoints[i].pt for i, _ in pairs]).reshape(-1, 1, 2)
    dst = np.float32([kpb[j].pt for _, j in pairs]).reshape(-1, 1, 2)

    try:
        M, mask = cv2.estimateAffinePartial2D(
            src,
            dst,
            method=cv2.RANSAC,
            ransacReprojThreshold=RANSAC_REPROJ_THRESH,
            maxIters=1000,
            confidence=0.99,
        )
        if mask is not None and _affine_matrix_ok(np, M):
            inlier_mask = mask.ravel().astype(bool)
            inl = int(inlier_mask.sum())
            if inl >= MIN_RANSAC_INLIERS:
                ok_a, bbox_a = _inlier_geometry_ok(np, src[inlier_mask])
                ok_b, bbox_b = _inlier_geometry_ok(np, dst[inlier_mask])
                if ok_a and ok_b:
                    return inl, "affine", bbox_a, bbox_b, M
    except Exception:  # noqa: BLE001
        pass

    if len(pairs) >= 4:
        try:
            H, mask = cv2.findHomography(
                src,
                dst,
                method=cv2.RANSAC,
                ransacReprojThreshold=RANSAC_REPROJ_THRESH,
                maxIters=1000,
                confidence=0.99,
            )
            if mask is not None:
                inlier_mask = mask.ravel().astype(bool)
                inl = int(inlier_mask.sum())
                if inl >= MIN_RANSAC_INLIERS:
                    ok_a, bbox_a = _inlier_geometry_ok(np, src[inlier_mask])
                    ok_b, bbox_b = _inlier_geometry_ok(np, dst[inlier_mask])
                    if (
                        ok_a
                        and ok_b
                        and bbox_a is not None
                        and _homography_matrix_ok(np, H, bbox_a)
                    ):
                        return inl, "homography", bbox_a, bbox_b, H
        except Exception:  # noqa: BLE001
            pass
    return 0, "", None, None, None


def _ransac_verify_detailed(
    keypoints: Any,
    pairs: list[tuple[int, int]],
    *,
    keypoints_b: Any | None = None,
) -> tuple[int, str, list[int] | None, list[int] | None]:
    """RANSAC affine (then homography) with geometric sanity checks.

    Returns ``(inlier_count, model_name, bbox_a, bbox_b)``.
    """
    inl, model, ba, bb, _mat = _ransac_verify_with_matrix(
        keypoints, pairs, keypoints_b=keypoints_b
    )
    return inl, model, ba, bb


def _ransac_verify(
    keypoints: Any,
    pairs: list[tuple[int, int]],
    *,
    keypoints_b: Any | None = None,
) -> tuple[int, str]:
    """RANSAC affine (then homography) on keypoint pairs.

    For self copy-move, ``keypoints_b`` is None (same set).
    Returns ``(inlier_count, model_name)``.
    """
    inl, model, _ba, _bb = _ransac_verify_detailed(
        keypoints, pairs, keypoints_b=keypoints_b
    )
    return inl, model


def _analyze_copymove_from_features(
    keypoints: Any,
    descriptors: Any,
    backend: str,
    gray_scaled: Any,
    scale: float,
    orig_w: int,
    orig_h: int,
) -> CopyMoveAnalysis:
    sh, sw = gray_scaled.shape[:2]
    if len(keypoints) < MIN_CLUSTER_SIZE * 2:
        return CopyMoveAnalysis(
            ok=True,
            reason="few_keypoints",
            keypoint_count=len(keypoints),
            width=orig_w,
            height=orig_h,
            backend=backend,
        )

    matches = _match_self(descriptors, backend=backend, keypoints=keypoints)
    cluster, best_pairs = _cluster_by_translation(keypoints, matches, sw, sh)
    inliers, model, bbox_a, bbox_b, mat = _ransac_verify_with_matrix(
        keypoints, best_pairs
    )

    if inliers < MIN_RANSAC_INLIERS and len(matches) >= MIN_CLUSTER_SIZE:
        min_px_scaled = max(12.0, MIN_PIXEL_DISTANCE * scale)
        sep_pairs = [
            (qi, ti)
            for qi, ti, _ in matches[:160]
            if _spatial_distance(keypoints, qi, ti) >= min_px_scaled
        ]
        if len(sep_pairs) >= MIN_CLUSTER_SIZE:
            r_inl, r_mod, r_ba, r_bb, r_mat = _ransac_verify_with_matrix(
                keypoints, sep_pairs
            )
            if r_inl >= max(MIN_CLUSTER_SIZE, MIN_RANSAC_INLIERS):
                inliers, model, bbox_a, bbox_b, mat = r_inl, r_mod, r_ba, r_bb, r_mat
                cluster = max(cluster, r_inl)
                best_pairs = sep_pairs

    confirmed = inliers >= MIN_RANSAC_INLIERS
    soft_ok = cluster >= HIGH_SEVERITY_THRESHOLD and cluster >= MIN_CLUSTER_SIZE
    flagged = cluster >= MIN_CLUSTER_SIZE and (confirmed or soft_ok)

    patch_ncc, patch_std = (0.0, 0.0)
    if flagged and bbox_a is not None and bbox_b is not None:
        patch_ncc, patch_std = _verify_patch_ncc(
            gray_scaled, gray_scaled, bbox_a, bbox_b, matrix=mat, model=model
        )

    if flagged and confirmed:
        # Require pixel-level warped-patch NCC corroboration for HIGH severity
        ncc_verified = patch_ncc >= 0.78 and patch_std >= 16.0
        severity = (
            "high"
            if (inliers >= HIGH_INLIERS or cluster >= HIGH_INLIERS) and ncc_verified
            else "medium"
        )
    elif flagged:
        severity = "medium"
    else:
        severity = "low"

    orig_ba = _scale_bbox_up(bbox_a, scale)
    orig_bb = _scale_bbox_up(bbox_b, scale)
    extra: dict[str, Any] = {
        "lowe_ratio": LOWE_RATIO,
        "min_cluster": MIN_CLUSTER_SIZE,
        "min_inliers": MIN_RANSAC_INLIERS,
        "cluster_pairs": len(best_pairs),
        "patch_ncc": patch_ncc,
        "patch_std": patch_std,
    }
    if orig_ba is not None:
        extra["bbox_a"] = orig_ba
    if orig_bb is not None:
        extra["bbox_b"] = orig_bb
    if orig_ba is not None and orig_bb is not None:
        extra["regions"] = [orig_ba, orig_bb]

    return CopyMoveAnalysis(
        ok=True,
        reason="ok" if flagged else "below_threshold",
        keypoint_count=len(keypoints),
        match_count=len(matches),
        largest_cluster=cluster,
        ransac_inliers=inliers,
        ransac_model=model,
        width=orig_w,
        height=orig_h,
        backend=backend,
        flagged=flagged,
        severity=severity,
        extra=extra,
    )


def analyze_copymove_array(img_bgr: Any) -> CopyMoveAnalysis:
    """Run SIFT-CMFD + RANSAC + patch-NCC verification on a BGR numpy array."""
    if img_bgr is None:
        return CopyMoveAnalysis(ok=False, reason="null_image")
    if not available():
        return CopyMoveAnalysis(ok=False, reason="opencv_unavailable")

    h, w = img_bgr.shape[:2]
    if h < 64 or w < 64:
        return CopyMoveAnalysis(ok=True, reason="too_small", width=w, height=h)

    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None:
        return CopyMoveAnalysis(ok=False, reason="opencv_unavailable")

    gray_full = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    gray_s, scale = _downscale_gray(gray_full, MAX_WORK_SIDE)
    if is_synthetic_chart_fast(gray_s):
        return CopyMoveAnalysis(ok=True, reason="chart_or_diagram", width=w, height=h)

    detected = _detect_features_gray(gray_s)
    if detected is None:
        return CopyMoveAnalysis(ok=True, reason="no_keypoints", width=w, height=h)
    keypoints, descriptors, backend = detected
    return _analyze_copymove_from_features(
        keypoints, descriptors, backend, gray_s, scale, w, h
    )


def analyze_copymove_path(path: str | None, *, doc: ParsedDoc | None = None) -> CopyMoveAnalysis:
    """Run CMFD on an image file path (cached per-document when runtime_cache is active)."""
    from ..path_utils import existing_file_path

    p = existing_file_path(path)
    if p is None:
        return CopyMoveAnalysis(ok=False, reason="read_failed")
    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.sift_copymove:
        return cache.sift_copymove[path_str]
    feats = extract_features_cached(path_str, doc=doc, hflip=False)
    if feats is None:
        scaled = read_scaled_gray_cached(path_str, max_side=MAX_WORK_SIDE, doc=doc)
        if scaled is None:
            res = CopyMoveAnalysis(ok=False, reason="read_failed")
        else:
            res = CopyMoveAnalysis(ok=True, reason="chart_or_no_keypoints")
    else:
        kp, des, backend, gray_s, scale, ow, oh = feats
        res = _analyze_copymove_from_features(kp, des, backend, gray_s, scale, ow, oh)
    if cache is not None:
        cache.sift_copymove[path_str] = res
    return res


def match_feature_sets(
    kp_a: Any,
    des_a: Any,
    backend_a: str,
    gray_a: Any,
    scale_a: float,
    kp_b: Any,
    des_b: Any,
    backend_b: str,
    gray_b: Any,
    scale_b: float,
) -> CrossMatchAnalysis:
    """Cross-match two precomputed feature sets + warped-patch NCC verification."""
    if backend_a != backend_b:
        return CrossMatchAnalysis(ok=True, reason="backend_mismatch", backend=backend_a)
    backend = backend_a
    matches = _knn_match(des_a, des_b, backend, self_match=False)
    if len(matches) < CROSS_MIN_MATCHES:
        return CrossMatchAnalysis(
            ok=True, reason="few_matches", match_count=len(matches), backend=backend
        )
    pairs = [(i, j) for i, j, _ in matches[: max(CROSS_MIN_MATCHES * 4, 80)]]
    inliers, model, bbox_a, bbox_b, mat = _ransac_verify_with_matrix(
        kp_a, pairs, keypoints_b=kp_b
    )
    flagged = inliers >= CROSS_MIN_INLIERS
    patch_ncc, patch_std = (0.0, 0.0)
    if flagged and bbox_a is not None and bbox_b is not None:
        patch_ncc, patch_std = _verify_patch_ncc(
            gray_a, gray_b, bbox_a, bbox_b, matrix=mat, model=model
        )
    if flagged:
        ncc_verified = patch_ncc >= 0.80 and patch_std >= 16.0
        severity = (
            "high" if (inliers >= CROSS_HIGH_INLIERS and ncc_verified) else "medium"
        )
    else:
        severity = "low"

    orig_ba = _scale_bbox_up(bbox_a, scale_a)
    orig_bb = _scale_bbox_up(bbox_b, scale_b)
    extra: dict[str, Any] = {
        "kp_a": len(kp_a),
        "kp_b": len(kp_b),
        "min_matches": CROSS_MIN_MATCHES,
        "min_inliers": CROSS_MIN_INLIERS,
        "patch_ncc": patch_ncc,
        "patch_std": patch_std,
    }
    if orig_ba is not None:
        extra["bbox_a"] = orig_ba
    if orig_bb is not None:
        extra["bbox_b"] = orig_bb
    return CrossMatchAnalysis(
        ok=True,
        reason="ok" if flagged else "below_threshold",
        match_count=len(matches),
        inlier_count=inliers,
        ransac_model=model,
        backend=backend,
        flagged=flagged,
        severity=severity,
        extra=extra,
    )


def match_two_arrays(
    img_a_bgr: Any,
    img_b_bgr: Any,
) -> CrossMatchAnalysis:
    """Cross-match two BGR arrays with SIFT/ORB + RANSAC + patch-NCC."""
    if img_a_bgr is None or img_b_bgr is None:
        return CrossMatchAnalysis(ok=False, reason="null_image")
    if not available():
        return CrossMatchAnalysis(ok=False, reason="opencv_unavailable")

    ha, wa = img_a_bgr.shape[:2]
    hb, wb = img_b_bgr.shape[:2]
    if min(ha, wa, hb, wb) < 48:
        return CrossMatchAnalysis(ok=True, reason="too_small")

    cv2 = _load_cv2()
    if cv2 is None:
        return CrossMatchAnalysis(ok=False, reason="opencv_unavailable")
    ga_full = cv2.cvtColor(img_a_bgr, cv2.COLOR_BGR2GRAY) if img_a_bgr.ndim == 3 else img_a_bgr
    gb_full = cv2.cvtColor(img_b_bgr, cv2.COLOR_BGR2GRAY) if img_b_bgr.ndim == 3 else img_b_bgr
    ga, sa = _downscale_gray(ga_full, MAX_WORK_SIDE)
    gb, sb = _downscale_gray(gb_full, MAX_WORK_SIDE)
    if is_synthetic_chart_fast(ga) or is_synthetic_chart_fast(gb):
        return CrossMatchAnalysis(ok=True, reason="chart_or_diagram")

    da = _detect_features_gray(ga)
    db = _detect_features_gray(gb)
    if da is None or db is None:
        return CrossMatchAnalysis(ok=True, reason="no_keypoints")
    kp_a, des_a, backend_a = da
    kp_b, des_b, backend_b = db
    return match_feature_sets(kp_a, des_a, backend_a, ga, sa, kp_b, des_b, backend_b, gb, sb)


def match_two_images(path_a: str, path_b: str) -> CrossMatchAnalysis:
    """Cross-match two image files."""
    fa = extract_features_cached(path_a, hflip=False)
    fb = extract_features_cached(path_b, hflip=False)
    if fa is None or fb is None:
        return CrossMatchAnalysis(ok=True, reason="no_keypoints_or_chart")
    return match_feature_sets(
        fa[0], fa[1], fa[2], fa[3], fa[4],
        fb[0], fb[1], fb[2], fb[3], fb[4],
    )


class SiftCopyMoveDetector:
    """Run SIFT-CMFD + RANSAC on every image in the document."""

    name = "image_sift_copymove"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not available():
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )
        findings: list[Finding] = []
        from ._image_size import summarize_image_sizes

        size_stats = summarize_image_sizes(doc.images)
        seen_paths: set[str] = set()
        candidates = []
        from ..path_utils import existing_file_path

        for img in doc.images:
            p_file = existing_file_path(img.image_path)
            if p_file is None:
                continue
            path = str(p_file)
            if path in seen_paths:
                continue
            if img.bytes_size and img.bytes_size < 5 * 1024:
                if (img.width or 0) < 64 or (img.height or 0) < 64:
                    continue
            seen_paths.add(path)
            candidates.append(img)
        if len(candidates) > 6:
            candidates.sort(
                key=lambda im: -(int(im.width or 0) * int(im.height or 0) or int(im.bytes_size or 0))
            )
            candidates = candidates[:6]

        for img in candidates:
            path = img.image_path
            analysis = analyze_copymove_path(path, doc=doc)
            if not analysis.ok or not analysis.flagged:
                continue
            raw_payload: dict[str, Any] = {
                "kind": "sift_copy_move",
                "page": img.page,
                "index": img.index,
                "image_index": img.index,
                "keypoint_count": analysis.keypoint_count,
                "match_count": analysis.match_count,
                "largest_cluster": analysis.largest_cluster,
                "ransac_inliers": analysis.ransac_inliers,
                "ransac_model": analysis.ransac_model,
                "backend": analysis.backend,
                "width": analysis.width,
                "height": analysis.height,
            }
            for k in ("bbox_a", "bbox_b", "regions", "patch_ncc", "patch_std"):
                if k in analysis.extra:
                    raw_payload[k] = analysis.extra[k]
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=analysis.severity,
                    title=(
                        f"Image {img.index} on page {img.page + 1} "
                        f"shows copy-move forgery "
                        f"({analysis.largest_cluster} cluster / "
                        f"{analysis.ransac_inliers} RANSAC inliers)"
                    ),
                    location=f"Page {img.page + 1} / image {img.index}",
                    evidence=json.dumps(
                        {
                            **raw_payload,
                            **analysis.extra,
                        }
                    ),
                    raw=raw_payload,
                )
            )
        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
            stats=size_stats.to_stats_dict(),
        )
