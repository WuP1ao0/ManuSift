"""Vector curve axis calibration, curve-series diffing, and visual figure comparison.

Implements Phase 2 verifier ``curve_visual_diff``:
1. ``calibrate_vector_curves``: combines ``extract/vector_curves.py`` polylines with
   ``pymupdf`` word-level numeric tick extraction + OLS linear axis calibration ($R^2$).
2. ``compare_curve_series``: pure ``numpy`` RMSE, NRMSE, MAE, $R^2$, exact $O(NM)$ DP
   Dynamic Time Warping (DTW), exact discrete Fréchet distance, monotonicity match,
   and peak ``(x, y)`` shift on a shared interpolated grid.
3. ``compare_figure_images``: lazy ``PIL`` + ``numpy`` + ``scipy`` (ZERO ``scikit-image``,
   ZERO ``imagehash``) Gaussian-windowed SSIM, 2D-DCT 64-bit pHash Hamming distance,
   pixel MAE, and 3-panel ``[Target | Reproduced | |A-B| Residual Heatmap]`` PNG bytes.
4. ``diff_curves_or_figures``: unified dispatcher across ``series``, ``image``, and
   ``pdf_vector`` modes.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

_NUMERIC_TICK_RE = re.compile(r"^[+-−]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?%?$")
_MAX_DP_POINTS = 256


def _parse_tick_number(word: str) -> float | None:
    cleaned = str(word or "").strip().replace(",", "")
    if not _NUMERIC_TICK_RE.match(cleaned):
        return None
    cleaned = cleaned.replace("−", "-").rstrip("%")
    try:
        val = float(cleaned)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _fit_linear_axis(
    coords: Sequence[float],
    values: Sequence[float],
) -> tuple[float, float, float] | None:
    """Fit ``value = slope * coord + intercept`` via OLS and return ``(slope, intercept, r2)``."""
    import numpy as np

    if len(coords) < 2:
        return None
    x = np.asarray(coords, dtype=np.float64)
    y = np.asarray(values, dtype=np.float64)
    if float(np.ptp(x)) < 1e-6 or float(np.ptp(y)) < 1e-12:
        return None

    x_mean = float(np.mean(x))
    y_mean = float(np.mean(y))
    denom = float(np.sum((x - x_mean) ** 2))
    if denom <= 1e-12:
        return None
    slope = float(np.sum((x - x_mean) * (y - y_mean)) / denom)
    intercept = y_mean - slope * x_mean
    pred = slope * x + intercept
    ss_res = float(np.sum((y - pred) ** 2))
    ss_tot = float(np.sum((y - y_mean) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-15 else 1.0
    r2 = max(0.0, min(1.0, r2))
    return slope, intercept, r2


def _cluster_ticks_by_band(
    ticks: list[dict[str, Any]],
    *,
    band_key: str,
    coord_key: str,
    band_tol: float,
) -> list[dict[str, Any]]:
    """Select the strongest aligned band of >=2 distinct numeric ticks."""
    if len(ticks) < 2:
        return []
    best_band: list[dict[str, Any]] = []
    for anchor in ticks:
        center = float(anchor[band_key])
        band = [t for t in ticks if abs(float(t[band_key]) - center) <= band_tol]
        # Deduplicate close coordinates along the axis
        band.sort(key=lambda t: float(t[coord_key]))
        deduped: list[dict[str, Any]] = []
        for item in band:
            if not deduped or abs(float(item[coord_key]) - float(deduped[-1][coord_key])) > 2.0:
                deduped.append(item)
        if len(deduped) > len(best_band):
            best_band = deduped
    return best_band if len(best_band) >= 2 else []


def calibrate_vector_curves(
    pdf_path: str | Path,
    page_0idx: int,
) -> dict[str, Any]:
    """Extract PDF vector polylines and calibrate them to data units via axis tick OLS."""
    resolved = existing_file_path(pdf_path)
    if resolved is None:
        raise FileNotFoundError(str(pdf_path))

    from ..extract.vector_curves import extract_vector_polylines

    vec_data = extract_vector_polylines(resolved, page_0idx=page_0idx)
    curves = list(vec_data["curves"])
    axes = list(vec_data["axis_candidates"])

    import pymupdf

    numeric_words: list[dict[str, Any]] = []
    with pymupdf.open(resolved) as doc:
        if page_0idx < 0 or page_0idx >= len(doc):
            raise IndexError(f"page_0idx {page_0idx} out of range [0, {len(doc)})")
        page = doc[page_0idx]
        words = page.get_text("words") or []
        for w in words:
            x0, y0, x1, y1, text = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])
            val = _parse_tick_number(text)
            if val is not None:
                numeric_words.append(
                    {
                        "text": text,
                        "value": val,
                        "x0": x0,
                        "y0": y0,
                        "x1": x1,
                        "y1": y1,
                        "xc": 0.5 * (x0 + x1),
                        "yc": 0.5 * (y0 + y1),
                    }
                )

    # Identify plot bounding box from longest horizontal & vertical axis lines or curves
    h_axes = [a for a in axes if a.get("orientation") == "horizontal"]
    v_axes = [a for a in axes if a.get("orientation") == "vertical"]

    plot_x0: float | None = None
    plot_x1: float | None = None
    plot_y0: float | None = None
    plot_y1: float | None = None

    if h_axes:
        # Prefer lowest (largest PDF y) longest horizontal axis line as bottom x-axis
        main_h = max(h_axes, key=lambda a: (float(a["length"]), float(a["bbox"][1])))
        plot_x0 = float(main_h["bbox"][0])
        plot_x1 = float(main_h["bbox"][2])
        plot_y1 = float(main_h["bbox"][3])
    if v_axes:
        # Prefer leftmost longest vertical axis line as left y-axis
        main_v = max(v_axes, key=lambda a: (float(a["length"]), -float(a["bbox"][0])))
        plot_y0 = float(main_v["bbox"][1])
        if plot_y1 is None:
            plot_y1 = float(main_v["bbox"][3])
        if plot_x0 is None:
            plot_x0 = float(main_v["bbox"][0])

    if curves and (plot_x0 is None or plot_x1 is None or plot_y0 is None or plot_y1 is None):
        cx0 = min(float(c["bbox"][0]) for c in curves)
        cy0 = min(float(c["bbox"][1]) for c in curves)
        cx1 = max(float(c["bbox"][2]) for c in curves)
        cy1 = max(float(c["bbox"][3]) for c in curves)
        plot_x0 = cx0 if plot_x0 is None else plot_x0
        plot_x1 = cx1 if plot_x1 is None else plot_x1
        plot_y0 = cy0 if plot_y0 is None else plot_y0
        plot_y1 = cy1 if plot_y1 is None else plot_y1

    x_ticks: list[dict[str, Any]] = []
    y_ticks: list[dict[str, Any]] = []
    if plot_x0 is not None and plot_x1 is not None and plot_y0 is not None and plot_y1 is not None:
        x_cands = [
            w
            for w in numeric_words
            if (plot_x0 - 25.0) <= w["xc"] <= (plot_x1 + 25.0)
            and (plot_y1 - 8.0) <= w["yc"] <= (plot_y1 + 45.0)
        ]
        x_ticks = _cluster_ticks_by_band(x_cands, band_key="yc", coord_key="xc", band_tol=8.0)

        y_cands = [
            w
            for w in numeric_words
            if (plot_y0 - 25.0) <= w["yc"] <= (plot_y1 + 25.0)
            and (plot_x0 - 75.0) <= w["x1"] <= (plot_x0 + 12.0)
        ]
        y_ticks = _cluster_ticks_by_band(y_cands, band_key="x1", coord_key="yc", band_tol=18.0)

    x_fit = (
        _fit_linear_axis([t["xc"] for t in x_ticks], [t["value"] for t in x_ticks])
        if x_ticks
        else None
    )
    y_fit = (
        _fit_linear_axis([t["yc"] for t in y_ticks], [t["value"] for t in y_ticks])
        if y_ticks
        else None
    )

    calibrated_curves: list[dict[str, Any]] = []
    for c in curves:
        raw_pts = c.get("points") or []
        cal_pts: list[list[float]] = []
        if x_fit is not None and y_fit is not None:
            sx, ix, _ = x_fit
            sy, iy, _ = y_fit
            for px, py in raw_pts:
                cal_pts.append([round(sx * float(px) + ix, 6), round(sy * float(py) + iy, 6)])
        calibrated_curves.append(
            {
                "curve_index": int(c.get("curve_index", 0)),
                "vertex_count": int(c.get("vertex_count", len(raw_pts))),
                "stroke_color": c.get("stroke_color"),
                "bbox_pdf_pts": c.get("bbox"),
                "raw_points": raw_pts,
                "calibrated_points": cal_pts,
            }
        )

    both_calibrated = x_fit is not None and y_fit is not None
    confidence = min(x_fit[2], y_fit[2]) if both_calibrated else 0.0

    return {
        "status": "ok" if both_calibrated else "uncalibrated",
        "pdf_path": str(resolved),
        "page_0idx": int(page_0idx),
        "calibration": {
            "x_calibrated": x_fit is not None,
            "y_calibrated": y_fit is not None,
            "x_slope": x_fit[0] if x_fit is not None else None,
            "x_intercept": x_fit[1] if x_fit is not None else None,
            "x_r2": x_fit[2] if x_fit is not None else None,
            "x_ticks_used": [{"coord": round(t["xc"], 2), "value": t["value"]} for t in x_ticks],
            "y_slope": y_fit[0] if y_fit is not None else None,
            "y_intercept": y_fit[1] if y_fit is not None else None,
            "y_r2": y_fit[2] if y_fit is not None else None,
            "y_ticks_used": [{"coord": round(t["yc"], 2), "value": t["value"]} for t in y_ticks],
            "confidence": round(confidence, 6),
        },
        "curve_count": len(calibrated_curves),
        "curves": calibrated_curves,
    }


def _dtw_and_frechet_dp(p: Any, q: Any) -> tuple[float, float, float]:
    """Compute exact O(NM) DP Dynamic Time Warping and discrete Fréchet distance."""
    import numpy as np

    n = len(p)
    m = len(q)
    # Pairwise Euclidean distance matrix
    diff = p[:, None, :] - q[None, :, :]
    dist_mat = np.sqrt(np.sum(diff * diff, axis=2))

    # Exact DTW DP with path length tracking
    dtw = np.full((n + 1, m + 1), np.inf, dtype=np.float64)
    plen = np.zeros((n + 1, m + 1), dtype=np.int64)
    dtw[0, 0] = 0.0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            c_diag = dtw[i - 1, j - 1]
            c_up = dtw[i - 1, j]
            c_left = dtw[i, j - 1]
            if c_diag <= c_up and c_diag <= c_left:
                prev_cost = c_diag
                prev_len = plen[i - 1, j - 1]
            elif c_up <= c_left:
                prev_cost = c_up
                prev_len = plen[i - 1, j]
            else:
                prev_cost = c_left
                prev_len = plen[i, j - 1]
            dtw[i, j] = dist_mat[i - 1, j - 1] + prev_cost
            plen[i, j] = prev_len + 1

    dtw_total = float(dtw[n, m])
    dtw_mean = dtw_total / max(1, int(plen[n, m]))

    # Exact discrete Fréchet DP
    frechet = np.full((n, m), np.inf, dtype=np.float64)
    frechet[0, 0] = dist_mat[0, 0]
    for i in range(1, n):
        frechet[i, 0] = max(frechet[i - 1, 0], dist_mat[i, 0])
    for j in range(1, m):
        frechet[0, j] = max(frechet[0, j - 1], dist_mat[0, j])
    for i in range(1, n):
        for j in range(1, m):
            frechet[i, j] = max(
                dist_mat[i, j],
                min(frechet[i - 1, j], frechet[i - 1, j - 1], frechet[i, j - 1]),
            )

    return dtw_mean, dtw_total, float(frechet[n - 1, m - 1])


def _monotonicity_label(y: Any) -> str:
    import numpy as np

    if len(y) < 2:
        return "constant"
    dy = np.diff(y)
    tol = max(1e-9, 1e-6 * float(np.ptp(y)))
    if bool(np.all(np.abs(dy) <= tol)):
        return "constant"
    if bool(np.all(dy >= -tol)):
        return "increasing"
    if bool(np.all(dy <= tol)):
        return "decreasing"
    net = float(y[-1] - y[0])
    if net > tol:
        return "net_increasing"
    if net < -tol:
        return "net_decreasing"
    return "non_monotonic"


def _prepare_1d_series(points: Sequence[Sequence[float]]) -> tuple[Any, Any]:
    """Sort 2D points by ``x`` and collapse duplicate ``x`` values by mean ``y``."""
    import numpy as np

    arr = np.asarray(points, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 2:
        raise ValueError("Curve series requires at least 2 (x, y) points")
    order = np.argsort(arr[:, 0], kind="mergesort")
    arr = arr[order]
    uniq_x, inv = np.unique(arr[:, 0], return_inverse=True)
    if len(uniq_x) == len(arr):
        return arr[:, 0], arr[:, 1]
    mean_y = np.zeros(len(uniq_x), dtype=np.float64)
    counts = np.zeros(len(uniq_x), dtype=np.float64)
    np.add.at(mean_y, inv, arr[:, 1])
    np.add.at(counts, inv, 1.0)
    return uniq_x, mean_y / counts


def compare_curve_series(
    target_points: Sequence[Sequence[float]],
    reproduced_points: Sequence[Sequence[float]],
    *,
    rmse_max: float = 0.05,
    dtw_max: float = 0.1,
    r2_min: float = 0.95,
) -> dict[str, Any]:
    """Compare two ``(x, y)`` curves via RMSE, NRMSE, MAE, $R^2$, DTW, Fréchet, and peaks."""
    import numpy as np

    tx, ty = _prepare_1d_series(target_points)
    rx, ry = _prepare_1d_series(reproduced_points)

    x_lo = max(float(tx[0]), float(rx[0]))
    x_hi = min(float(tx[-1]), float(rx[-1]))
    if x_hi < x_lo:
        return {
            "adapter": "curve_visual_diff",
            "mode": "series",
            "status": "discrepant",
            "detail": "No overlapping x-range between target and reproduced series.",
            "overlap_x_range": [x_lo, x_hi],
        }

    n_grid = max(64, min(_MAX_DP_POINTS, max(len(tx), len(rx)) * 2))
    if x_hi == x_lo:
        x_grid = np.asarray([x_lo], dtype=np.float64)
    else:
        x_grid = np.linspace(x_lo, x_hi, n_grid)

    yt_grid = np.interp(x_grid, tx, ty)
    yr_grid = np.interp(x_grid, rx, ry)
    residuals = yt_grid - yr_grid

    rmse = float(np.sqrt(np.mean(residuals * residuals)))
    mae = float(np.mean(np.abs(residuals)))
    y_span = float(np.ptp(yt_grid))
    y_scale = y_span if y_span > 1e-12 else max(float(np.max(np.abs(yt_grid))), 1.0)
    nrmse = rmse / y_scale

    ss_res = float(np.sum(residuals * residuals))
    ss_tot = float(np.sum((yt_grid - float(np.mean(yt_grid))) ** 2))
    r2 = (1.0 if ss_res <= 1e-15 else 0.0) if ss_tot <= 1e-15 else float(1.0 - ss_res / ss_tot)

    std_t = float(np.std(yt_grid))
    std_r = float(np.std(yr_grid))
    if std_t > 1e-15 and std_r > 1e-15:
        pearson_r = float(np.corrcoef(yt_grid, yr_grid)[0, 1])
    else:
        pearson_r = 1.0 if ss_res <= 1e-15 else 0.0

    # Downsample deterministically for O(NM) DP only if raw series exceed cap
    p_arr = np.column_stack([tx, ty])
    q_arr = np.column_stack([rx, ry])
    resampled_for_dp = False
    if len(p_arr) > _MAX_DP_POINTS:
        idx = np.linspace(0, len(p_arr) - 1, _MAX_DP_POINTS).astype(int)
        p_arr = p_arr[idx]
        resampled_for_dp = True
    if len(q_arr) > _MAX_DP_POINTS:
        idx = np.linspace(0, len(q_arr) - 1, _MAX_DP_POINTS).astype(int)
        q_arr = q_arr[idx]
        resampled_for_dp = True

    dtw_mean, dtw_total, frechet_dist = _dtw_and_frechet_dp(p_arr, q_arr)

    mono_t = _monotonicity_label(yt_grid)
    mono_r = _monotonicity_label(yr_grid)
    monotonicity_match = mono_t == mono_r or (
        ("increasing" in mono_t and "increasing" in mono_r)
        or ("decreasing" in mono_t and "decreasing" in mono_r)
    )

    peak_t_idx = int(np.argmax(yt_grid))
    peak_r_idx = int(np.argmax(yr_grid))
    peak_t = [float(x_grid[peak_t_idx]), float(yt_grid[peak_t_idx])]
    peak_r = [float(x_grid[peak_r_idx]), float(yr_grid[peak_r_idx])]
    peak_shift = {
        "dx": round(peak_r[0] - peak_t[0], 6),
        "dy": round(peak_r[1] - peak_t[1], 6),
        "target_peak": [round(peak_t[0], 6), round(peak_t[1], 6)],
        "reproduced_peak": [round(peak_r[0], 6), round(peak_r[1], 6)],
    }

    if rmse <= 1e-9 and dtw_mean <= 1e-9:
        status = "reproduced_exact"
    elif rmse <= rmse_max and dtw_mean <= dtw_max and r2 >= r2_min:
        status = "reproduced_within_tol"
    elif monotonicity_match and (pearson_r >= 0.8 or r2 >= 0.7):
        status = "directionally_consistent"
    else:
        status = "discrepant"

    return {
        "adapter": "curve_visual_diff",
        "mode": "series",
        "status": status,
        "metrics": {
            "rmse": round(rmse, 8),
            "nrmse": round(nrmse, 8),
            "mae": round(mae, 8),
            "r2": round(r2, 8),
            "pearson_r": round(pearson_r, 8),
            "dtw_distance": round(dtw_mean, 8),
            "dtw_total": round(dtw_total, 8),
            "frechet_distance": round(frechet_dist, 8),
            "monotonicity_target": mono_t,
            "monotonicity_reproduced": mono_r,
            "monotonicity_match": monotonicity_match,
            "peak_shift": peak_shift,
        },
        "tolerances": {"rmse_max": rmse_max, "dtw_max": dtw_max, "r2_min": r2_min},
        "grid_points": len(x_grid),
        "overlap_x_range": [round(x_lo, 6), round(x_hi, 6)],
        "resampled_for_dp": resampled_for_dp,
    }


def _compute_dct_phash64(gray_img: Any) -> tuple[int, str]:
    """Compute a 64-bit 2D-DCT pHash via ``scipy.fft.dctn`` (zero ``imagehash``)."""
    import numpy as np
    from PIL import Image
    from scipy import fft as scipy_fft

    small = gray_img.resize((32, 32), Image.Resampling.LANCZOS)
    arr = np.asarray(small, dtype=np.float64)
    dct = scipy_fft.dctn(arr, type=2, norm="ortho")
    low = dct[:8, :8].ravel()
    # Median of 63 AC coefficients (excluding DC term at index 0)
    med = float(np.median(low[1:]))
    bits = low > med
    hash_int = 0
    for b in bits:
        hash_int = (hash_int << 1) | int(bool(b))
    return hash_int, f"{hash_int:016x}"


def _gaussian_ssim(gray_a: Any, gray_b: Any) -> float:
    """Compute Wang et al. (2004) Gaussian-windowed SSIM via ``scipy.ndimage``."""
    import numpy as np
    from scipy import ndimage as scipy_ndimage

    x = np.asarray(gray_a, dtype=np.float64)
    y = np.asarray(gray_b, dtype=np.float64)
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2

    mu_x = scipy_ndimage.gaussian_filter(x, sigma=1.5, truncate=3.5)
    mu_y = scipy_ndimage.gaussian_filter(y, sigma=1.5, truncate=3.5)
    mu_x2 = mu_x * mu_x
    mu_y2 = mu_y * mu_y
    mu_xy = mu_x * mu_y

    sig_x2 = np.maximum(0.0, scipy_ndimage.gaussian_filter(x * x, sigma=1.5, truncate=3.5) - mu_x2)
    sig_y2 = np.maximum(0.0, scipy_ndimage.gaussian_filter(y * y, sigma=1.5, truncate=3.5) - mu_y2)
    sig_xy = scipy_ndimage.gaussian_filter(x * y, sigma=1.5, truncate=3.5) - mu_xy

    num = (2.0 * mu_xy + c1) * (2.0 * sig_xy + c2)
    den = (mu_x2 + mu_y2 + c1) * (sig_x2 + sig_y2 + c2)
    ssim_map = num / np.where(den == 0.0, 1.0, den)
    return float(max(-1.0, min(1.0, float(np.mean(ssim_map)))))


def _render_residual_overlay_png(a_rgb: Any, b_rgb: Any) -> bytes:
    """Render a 3-panel ``[Target | Reproduced | Normalized |A-B| Heatmap]`` PNG."""
    import numpy as np
    from PIL import Image

    diff = np.mean(np.abs(a_rgb.astype(np.float64) - b_rgb.astype(np.float64)), axis=2)
    peak = float(np.max(diff))
    norm = diff / peak if peak > 1e-6 else np.zeros_like(diff)

    # Deterministic 4-stop heatmap: navy -> cyan -> yellow -> red
    r_ch = np.clip(np.where(norm < 0.5, 0.0, (norm - 0.5) * 2.0 * 255.0), 0, 255)
    g_ch = np.clip(
        np.where(norm < 0.5, norm * 2.0 * 220.0, (1.0 - (norm - 0.5) * 1.6) * 220.0),
        0,
        255,
    )
    b_ch = np.clip(np.where(norm < 0.5, 40.0 + norm * 2.0 * 180.0, (1.0 - norm) * 200.0), 0, 255)
    heatmap = np.stack([r_ch, g_ch, b_ch], axis=2).astype(np.uint8)

    h, _w, _ = a_rgb.shape
    sep = np.full((h, 4, 3), 32, dtype=np.uint8)
    panel = np.concatenate(
        [a_rgb.astype(np.uint8), sep, b_rgb.astype(np.uint8), sep, heatmap], axis=1
    )

    buf = io.BytesIO()
    Image.fromarray(panel, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def compare_figure_images(
    target_img_path: str | Path,
    reproduced_img_path: str | Path,
    *,
    ssim_min: float = 0.85,
) -> dict[str, Any]:
    """Compare two figure images via Gaussian SSIM, 64-bit DCT pHash, MAE, and heatmap PNG."""
    t_path = existing_file_path(target_img_path)
    if t_path is None:
        raise FileNotFoundError(str(target_img_path))
    r_path = existing_file_path(reproduced_img_path)
    if r_path is None:
        raise FileNotFoundError(str(reproduced_img_path))

    import numpy as np
    from PIL import Image

    with Image.open(t_path) as im_t_raw, Image.open(r_path) as im_r_raw:
        im_t = im_t_raw.convert("RGB")
        im_r = im_r_raw.convert("RGB")
        orig_t_size = list(im_t.size)
        orig_r_size = list(im_r.size)
        resized = im_r.size != im_t.size
        if resized:
            im_r = im_r.resize(im_t.size, Image.Resampling.LANCZOS)

        gray_t = im_t.convert("L")
        gray_r = im_r.convert("L")

        ssim = _gaussian_ssim(gray_t, gray_r)
        h_t_int, h_t_hex = _compute_dct_phash64(gray_t)
        h_r_int, h_r_hex = _compute_dct_phash64(gray_r)
        phash_hamming = int((h_t_int ^ h_r_int).bit_count())

        a_rgb = np.asarray(im_t, dtype=np.float64)
        b_rgb = np.asarray(im_r, dtype=np.float64)
        pixel_mae_255 = float(np.mean(np.abs(a_rgb - b_rgb)))
        pixel_mae = pixel_mae_255 / 255.0

        overlay_png_bytes = _render_residual_overlay_png(a_rgb, b_rgb)

    if ssim >= 0.9999 and pixel_mae <= 1e-6 and phash_hamming == 0:
        status = "reproduced_exact"
    elif ssim >= ssim_min:
        status = "reproduced_within_tol"
    elif ssim >= max(0.5, ssim_min - 0.2) or phash_hamming <= 12:
        status = "directionally_consistent"
    else:
        status = "discrepant"

    return {
        "adapter": "curve_visual_diff",
        "mode": "image",
        "status": status,
        "target_img_path": str(t_path),
        "reproduced_img_path": str(r_path),
        "dimensions": {
            "target": orig_t_size,
            "reproduced": orig_r_size,
            "resized_reproduced_to_target": resized,
        },
        "metrics": {
            "ssim": round(ssim, 6),
            "phash_hamming": phash_hamming,
            "target_phash": h_t_hex,
            "reproduced_phash": h_r_hex,
            "pixel_mae": round(pixel_mae, 6),
            "pixel_mae_255": round(pixel_mae_255, 4),
        },
        "tolerances": {"ssim_min": ssim_min},
        "overlay_png_bytes": overlay_png_bytes,
    }


def diff_curves_or_figures(
    mode: str = "series",
    *,
    target_points: Sequence[Sequence[float]] | None = None,
    reproduced_points: Sequence[Sequence[float]] | None = None,
    target_img_path: str | Path | None = None,
    reproduced_img_path: str | Path | None = None,
    pdf_path: str | Path | None = None,
    page_0idx: int = 0,
    rmse_max: float = 0.05,
    dtw_max: float = 0.1,
    r2_min: float = 0.95,
    ssim_min: float = 0.85,
) -> dict[str, Any]:
    """Top-level dispatcher across ``series``, ``image``, and ``pdf_vector`` modes."""
    norm_mode = mode.strip().lower()
    if norm_mode == "series":
        if target_points is None or reproduced_points is None:
            raise ValueError("mode='series' requires both target_points and reproduced_points")
        return compare_curve_series(
            target_points,
            reproduced_points,
            rmse_max=rmse_max,
            dtw_max=dtw_max,
            r2_min=r2_min,
        )
    if norm_mode == "image":
        if target_img_path is None or reproduced_img_path is None:
            raise ValueError("mode='image' requires both target_img_path and reproduced_img_path")
        return compare_figure_images(target_img_path, reproduced_img_path, ssim_min=ssim_min)
    if norm_mode in ("pdf_vector", "calibrate_pdf"):
        if pdf_path is None:
            raise ValueError(f"mode={mode!r} requires pdf_path")
        cal = calibrate_vector_curves(pdf_path, page_0idx)
        if reproduced_points is not None:
            cal_curves = [c for c in cal["curves"] if len(c.get("calibrated_points") or ()) >= 2]
            if cal_curves:
                best_cmp = compare_curve_series(
                    cal_curves[0]["calibrated_points"],
                    reproduced_points,
                    rmse_max=rmse_max,
                    dtw_max=dtw_max,
                    r2_min=r2_min,
                )
                return {
                    **cal,
                    "mode": "pdf_vector",
                    "comparison": best_cmp,
                    "status": best_cmp["status"],
                }
            return {
                **cal,
                "mode": "pdf_vector",
                "comparison": None,
                "status": "unverifiable_uncalibrated_curve",
            }
        return {**cal, "mode": "pdf_vector"}
    raise ValueError(f"Unsupported mode {mode!r}; expected 'series', 'image', or 'pdf_vector'")


__all__ = [
    "calibrate_vector_curves",
    "compare_curve_series",
    "compare_figure_images",
    "diff_curves_or_figures",
]
