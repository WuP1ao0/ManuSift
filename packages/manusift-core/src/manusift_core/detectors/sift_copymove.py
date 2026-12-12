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
# Cap descriptors for speed on huge figures
MAX_KEYPOINTS: int = int(os.environ.get("MANUSIFT_SIFT_MAX_KP", "2000"))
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
    """Read an image as a BGR numpy array."""
    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None:
        return None
    try:
        arr = cv2.imread(path)
    except Exception:  # noqa: BLE001
        return None
    if arr is None:
        try:
            pil = Image.open(path).convert("RGB")
            arr = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
        except Exception:  # noqa: BLE001
            return None
    return arr


def _create_detector(cv2: Any) -> tuple[Any, str] | None:
    """Create SIFT (preferred) or ORB feature detector."""
    prefer = (FEATURE_BACKEND or "auto").strip().lower()
    if prefer in {"auto", "sift"}:
        try:
            return cv2.SIFT_create(nfeatures=MAX_KEYPOINTS), "sift"
        except Exception:  # noqa: BLE001
            if prefer == "sift":
                return None
    if prefer in {"auto", "orb"}:
        try:
            return cv2.ORB_create(nfeatures=MAX_KEYPOINTS), "orb"
        except Exception:  # noqa: BLE001
            return None
    return None


def _detect_features(img_bgr: Any) -> tuple[Any, Any, str] | None:
    """Detect keypoints + descriptors. Returns ``(kp, des, backend)``."""
    cv2 = _load_cv2()
    if cv2 is None:
        return None
    created = _create_detector(cv2)
    if created is None:
        return None
    det, backend = created
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    kp, des = det.detectAndCompute(gray, None)
    if des is None or len(kp) < 2:
        return None
    # Cap for speed / memory
    if len(kp) > MAX_KEYPOINTS:
        # Keep strongest by response
        order = sorted(
            range(len(kp)),
            key=lambda i: float(getattr(kp[i], "response", 0.0)),
            reverse=True,
        )[:MAX_KEYPOINTS]
        kp = [kp[i] for i in order]
        des = des[order]
    return kp, des, backend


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

    # ORB uses Hamming; SIFT uses L2
    if backend == "orb":
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    else:
        # FLANN for SIFT float descriptors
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


def _ransac_verify_detailed(
    keypoints: Any,
    pairs: list[tuple[int, int]],
    *,
    keypoints_b: Any | None = None,
) -> tuple[int, str, list[int] | None, list[int] | None]:
    """RANSAC affine (then homography) with geometric sanity checks.

    Returns ``(inlier_count, model_name, bbox_a, bbox_b)``.
    """
    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is None or np is None or len(pairs) < MIN_RANSAC_INLIERS:
        return 0, "", None, None

    kpb = keypoints if keypoints_b is None else keypoints_b
    src = np.float32([keypoints[i].pt for i, _ in pairs]).reshape(-1, 1, 2)
    dst = np.float32([kpb[j].pt for _, j in pairs]).reshape(-1, 1, 2)

    # Affine partial (similarity: translation + rotation + scale)
    try:
        M, mask = cv2.estimateAffinePartial2D(
            src,
            dst,
            method=cv2.RANSAC,
            ransacReprojThreshold=RANSAC_REPROJ_THRESH,
            maxIters=2000,
            confidence=0.99,
        )
        if mask is not None and _affine_matrix_ok(np, M):
            inlier_mask = mask.ravel().astype(bool)
            inl = int(inlier_mask.sum())
            if inl >= MIN_RANSAC_INLIERS:
                ok_a, bbox_a = _inlier_geometry_ok(np, src[inlier_mask])
                ok_b, bbox_b = _inlier_geometry_ok(np, dst[inlier_mask])
                if ok_a and ok_b:
                    return inl, "affine", bbox_a, bbox_b
    except Exception:  # noqa: BLE001
        pass

    # Homography fallback (handles stronger warps / perspective paste)
    if len(pairs) >= 4:
        try:
            H, mask = cv2.findHomography(
                src,
                dst,
                method=cv2.RANSAC,
                ransacReprojThreshold=RANSAC_REPROJ_THRESH,
                maxIters=2000,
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
                        return inl, "homography", bbox_a, bbox_b
        except Exception:  # noqa: BLE001
            pass
    return 0, "", None, None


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


def analyze_copymove_array(img_bgr: Any) -> CopyMoveAnalysis:
    """Run SIFT-CMFD + RANSAC on a BGR numpy array."""
    if img_bgr is None:
        return CopyMoveAnalysis(ok=False, reason="null_image")
    if not available():
        return CopyMoveAnalysis(ok=False, reason="opencv_unavailable")

    h, w = img_bgr.shape[:2]
    if h < 64 or w < 64:
        return CopyMoveAnalysis(
            ok=True, reason="too_small", width=w, height=h
        )

    cv2 = _load_cv2()
    np = _load_numpy()
    if cv2 is not None and np is not None:
        from .panel_segmentation import _is_chart_or_diagram

        gray = (
            cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
            if img_bgr.ndim == 3
            else img_bgr
        )
        if _is_chart_or_diagram(np, gray):
            return CopyMoveAnalysis(
                ok=True, reason="chart_or_diagram", width=w, height=h
            )

    detected = _detect_features(img_bgr)
    if detected is None:
        return CopyMoveAnalysis(
            ok=True, reason="no_keypoints", width=w, height=h
        )
    keypoints, descriptors, backend = detected
    if len(keypoints) < MIN_CLUSTER_SIZE * 2:
        return CopyMoveAnalysis(
            ok=True,
            reason="few_keypoints",
            keypoint_count=len(keypoints),
            width=w,
            height=h,
            backend=backend,
        )

    matches = _match_self(descriptors, backend=backend, keypoints=keypoints)
    cluster, best_pairs = _cluster_by_translation(keypoints, matches, w, h)
    inliers, model, bbox_a, bbox_b = _ransac_verify_detailed(
        keypoints, best_pairs
    )

    # Fallback for rotated/scaled intra-image clones: if translation clustering
    # did not reach threshold, run RANSAC directly on all spatially-separated
    # matches so rotated/scaled clones can still be verified geometrically.
    if inliers < MIN_RANSAC_INLIERS and len(matches) >= MIN_CLUSTER_SIZE:
        sep_pairs = [
            (qi, ti)
            for qi, ti, _ in matches[:200]
            if _spatial_distance(keypoints, qi, ti) >= MIN_PIXEL_DISTANCE
        ]
        if len(sep_pairs) >= MIN_CLUSTER_SIZE:
            r_inl, r_mod, r_ba, r_bb = _ransac_verify_detailed(
                keypoints, sep_pairs
            )
            if r_inl >= max(MIN_CLUSTER_SIZE, MIN_RANSAC_INLIERS):
                inliers, model, bbox_a, bbox_b = r_inl, r_mod, r_ba, r_bb
                cluster = max(cluster, r_inl)
                best_pairs = sep_pairs

    # Flag when cluster large AND RANSAC confirms (or cluster very large
    # even if RANSAC soft-fails — pure translation clones sometimes
    # under-fit affine when noise is high).
    confirmed = inliers >= MIN_RANSAC_INLIERS
    soft_ok = cluster >= HIGH_SEVERITY_THRESHOLD and cluster >= MIN_CLUSTER_SIZE
    flagged = cluster >= MIN_CLUSTER_SIZE and (confirmed or soft_ok)

    if flagged and confirmed:
        severity = (
            "high"
            if inliers >= HIGH_INLIERS or cluster >= HIGH_INLIERS
            else "medium"
        )
    elif flagged:
        severity = "medium"  # soft-only, no solid RANSAC
    else:
        severity = "low"

    extra: dict[str, Any] = {
        "lowe_ratio": LOWE_RATIO,
        "min_cluster": MIN_CLUSTER_SIZE,
        "min_inliers": MIN_RANSAC_INLIERS,
        "cluster_pairs": len(best_pairs),
    }
    if bbox_a is not None:
        extra["bbox_a"] = bbox_a
    if bbox_b is not None:
        extra["bbox_b"] = bbox_b
    if bbox_a is not None and bbox_b is not None:
        extra["regions"] = [bbox_a, bbox_b]

    return CopyMoveAnalysis(
        ok=True,
        reason="ok" if flagged else "below_threshold",
        keypoint_count=len(keypoints),
        match_count=len(matches),
        largest_cluster=cluster,
        ransac_inliers=inliers,
        ransac_model=model,
        width=w,
        height=h,
        backend=backend,
        flagged=flagged,
        severity=severity,
        extra=extra,
    )


def analyze_copymove_path(path: str) -> CopyMoveAnalysis:
    """Run CMFD on an image file path."""
    arr = _read_image(path)
    if arr is None:
        return CopyMoveAnalysis(ok=False, reason="read_failed")
    return analyze_copymove_array(arr)


def match_two_arrays(
    img_a_bgr: Any,
    img_b_bgr: Any,
) -> CrossMatchAnalysis:
    """Cross-match two BGR arrays with SIFT/ORB + RANSAC."""
    if img_a_bgr is None or img_b_bgr is None:
        return CrossMatchAnalysis(ok=False, reason="null_image")
    if not available():
        return CrossMatchAnalysis(ok=False, reason="opencv_unavailable")

    ha, wa = img_a_bgr.shape[:2]
    hb, wb = img_b_bgr.shape[:2]
    if min(ha, wa, hb, wb) < 48:
        return CrossMatchAnalysis(ok=True, reason="too_small")

    da = _detect_features(img_a_bgr)
    db = _detect_features(img_b_bgr)
    if da is None or db is None:
        return CrossMatchAnalysis(ok=True, reason="no_keypoints")
    kp_a, des_a, backend_a = da
    kp_b, des_b, backend_b = db
    backend = backend_a if backend_a == backend_b else backend_a

    # Descriptor dtype/backend mismatch (SIFT float vs ORB uint8)
    if backend_a != backend_b:
        return CrossMatchAnalysis(
            ok=True, reason="backend_mismatch", backend=backend_a
        )

    matches = _knn_match(des_a, des_b, backend, self_match=False)
    if len(matches) < CROSS_MIN_MATCHES:
        return CrossMatchAnalysis(
            ok=True,
            reason="few_matches",
            match_count=len(matches),
            backend=backend,
        )

    pairs = [(i, j) for i, j, _ in matches[: max(CROSS_MIN_MATCHES * 4, 80)]]
    inliers, model, bbox_a, bbox_b = _ransac_verify_detailed(
        kp_a, pairs, keypoints_b=kp_b
    )
    flagged = inliers >= CROSS_MIN_INLIERS
    if flagged:
        severity = (
            "high"
            if inliers >= CROSS_HIGH_INLIERS
            else "medium"
        )
    else:
        severity = "low"

    extra: dict[str, Any] = {
        "kp_a": len(kp_a),
        "kp_b": len(kp_b),
        "min_matches": CROSS_MIN_MATCHES,
        "min_inliers": CROSS_MIN_INLIERS,
    }
    if bbox_a is not None:
        extra["bbox_a"] = bbox_a
    if bbox_b is not None:
        extra["bbox_b"] = bbox_b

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


def match_two_images(path_a: str, path_b: str) -> CrossMatchAnalysis:
    """Cross-match two image files."""
    a = _read_image(path_a)
    b = _read_image(path_b)
    if a is None or b is None:
        return CrossMatchAnalysis(ok=False, reason="read_failed")
    return match_two_arrays(a, b)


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
        for i, img in enumerate(doc.images):
            path = img.image_path
            if not path:
                continue
            # Skip tiny / decorative by byte size when known
            if img.bytes_size and img.bytes_size < 5 * 1024:
                if (img.width or 0) < 64 or (img.height or 0) < 64:
                    continue
            analysis = analyze_copymove_path(path)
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
            for k in ("bbox_a", "bbox_b", "regions"):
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
