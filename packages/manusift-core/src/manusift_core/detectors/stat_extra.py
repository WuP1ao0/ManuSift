"""P6.2 statistical screening extras (PubPeer / forensic-stats aligned).

Three lightweight detectors, independent of the GRIM/statcheck core:

1. **stat_pvalue_pileup** — concentration of reported p-values just
   below α=0.05 (classic optional-stopping / selective reporting cue).
2. **stat_sprite** — summary-level mean±SD+n feasibility on discrete
   scales (SPRITE-*lite*; not full dataset reconstruction). Default OFF.
3. **stat_corr_psd** — correlation / covariance square tables that fail
   positive semi-definiteness (impossible fabricated matrices).

All emit findings only; they never delete data. Network is not used.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult

# ---------- shared helpers ----------

_P_EQ_RE = re.compile(
    r"\bp\s*(?:=|≈|~)\s*(0?\.\d+(?:e-?\d+)?|\.\d+)\b",
    re.IGNORECASE,
)
_P_LT_RE = re.compile(
    r"\bp\s*(?:<|≤)\s*(0?\.\d+(?:e-?\d+)?|\.\d+)\b",
    re.IGNORECASE,
)
_MEAN_SD_N_RE = re.compile(
    r"(?:"
    r"(?:M|mean|Average)\s*[=≈]\s*"
    r"(?P<mean>-?\d+(?:\.\d+)?)"
    r".{0,40}?"
    r"(?:SD|S\.D\.|std(?:\.?\s*dev)?)\s*[=≈]?\s*"
    r"(?P<sd>\d+(?:\.\d+)?)"
    r".{0,40}?"
    r"(?:n|N)\s*[=≈]?\s*(?P<n>\d+)"
    r"|"
    r"(?P<mean2>-?\d+(?:\.\d+)?)\s*±\s*(?P<sd2>\d+(?:\.\d+)?)"
    r".{0,30}?"
    r"[\(\[]\s*(?:n|N)\s*[=≈]?\s*(?P<n2>\d+)\s*[\)\]]"
    r")",
    re.IGNORECASE | re.DOTALL,
)


def _env_on(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "off", "no"}


def _safe_float(s: Any) -> float | None:
    try:
        t = str(s).strip().replace(",", "")
        if t.startswith("."):
            t = "0" + t
        return float(t)
    except (TypeError, ValueError):
        return None


def _doc_text(doc: ParsedDoc) -> str:
    return " ".join(
        getattr(b, "text", "") or "" for b in (doc.text_blocks or [])
    )


def _collect_p_values(doc: ParsedDoc) -> list[dict[str, Any]]:
    """Exact p= reports (not only p<); include deduplicated table p-columns."""
    out: list[dict[str, Any]] = []
    text = _doc_text(doc)
    text_p_counts: Counter[float] = Counter()
    for m in _P_EQ_RE.finditer(text):
        v = _safe_float(m.group(1))
        if v is None or not (0.0 < v < 1.0):
            continue
        text_p_counts[round(v, 4)] += 1
        out.append(
            {
                "p": v,
                "source": "text",
                "snippet": m.group(0)[:40],
            }
        )
    for t_idx, table in enumerate(getattr(doc, "tables", None) or []):
        headers = getattr(table, "headers", None) or []
        rows = getattr(table, "rows", None) or []
        p_cols = [
            i
            for i, h in enumerate(headers)
            if re.search(r"\bp\b|sig|p-value|p value", str(h or ""), re.I)
        ]
        for c in p_cols:
            for r_idx, row in enumerate(rows):
                if c >= len(row):
                    continue
                cell = str(row[c]).strip()
                # skip p<.05 style cells for pile-up (no exact value)
                if re.match(r"^[<>≤≥]", cell):
                    continue
                v = _safe_float(cell.lstrip("pP=").strip())
                if v is None or not (0.0 < v < 1.0):
                    continue
                key = round(v, 4)
                if text_p_counts[key] > 0:
                    text_p_counts[key] -= 1
                    continue
                out.append(
                    {
                        "p": v,
                        "source": f"table{t_idx + 1}",
                        "snippet": cell[:40],
                        "row": r_idx + 1,
                    }
                )
    return out


def _binom_sf(k: int, n: int, p: float) -> float:
    """Exact one-sided upper tail P(Binom(n, p) >= k)."""
    if k <= 0:
        return 1.0
    if k > n or p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    log_p = math.log(p)
    log_q = math.log(1.0 - p)
    lg_n1 = math.lgamma(n + 1)
    total = 0.0
    for i in range(k, n + 1):
        lp = (
            lg_n1
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        if lp > -700.0:
            total += math.exp(lp)
    return min(1.0, max(0.0, total))


# ---------- 1. p-value pile-up ----------

_PILE_LO = 0.04
_PILE_HI = 0.05
_PILE_MIN_TOTAL = 8
_PILE_MIN_IN_BAND = 4
_PILE_MIN_FRAC = 0.35


class PValuePileupDetector:
    """Flag over-representation of p in (0.04, 0.05] among exact p=.

    Screening signal only (not proof of p-hacking). Requires enough
    exact p= reports in a broad (0.001, 0.10] window so papers with
    two p=.04 values do not false-alarm.
    """

    name = "stat_pvalue_pileup"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        if not _env_on("MANUSIFT_PVALUE_PILEUP_ENABLED", True):
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        vals = _collect_p_values(doc)
        # Analysis window: avoid flooding with p<.001-only papers
        window = [x for x in vals if 0.001 < x["p"] <= 0.10]
        if len(window) < _PILE_MIN_TOTAL:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        in_band = [
            x for x in window if _PILE_LO < x["p"] <= _PILE_HI
        ]
        frac = len(in_band) / len(window)
        # Expected uniform share of (0.04,0.05] inside (0.001,0.10]
        expected_frac = (_PILE_HI - _PILE_LO) / (0.10 - 0.001)
        p_binom = _binom_sf(len(in_band), len(window), expected_frac)
        # Exact one-sided binomial test + effect-size + minimum count guard
        triggered = (
            len(in_band) >= 5
            and frac >= 2.0 * expected_frac
            and p_binom < 0.005
        )
        if not triggered:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        severity = (
            "high"
            if p_binom < 0.0005 or frac >= 0.5
            else "medium"
        )
        findings.append(
            Finding.make(
                trace_id=doc.trace_id,
                detector=self.name,
                severity=severity,  # type: ignore[arg-type]
                title=(
                    f"p-value pile-up near .05: {len(in_band)}/"
                    f"{len(window)} exact p in ({_PILE_LO}, {_PILE_HI}] "
                    f"(binomial p={p_binom:.3g})"
                ),
                location="text+tables",
                evidence=json.dumps(
                    {
                        "check": "pvalue_pileup",
                        "n_window": len(window),
                        "n_in_band": len(in_band),
                        "fraction_in_band": round(frac, 4),
                        "expected_uniform_fraction": round(
                            expected_frac, 4
                        ),
                        "p_binomial": p_binom,
                        "band": [_PILE_LO, _PILE_HI],
                        "examples": [x["p"] for x in in_band[:12]],
                        "pubpeer_pattern": "stat_phacking_cue",
                    }
                ),
                raw={
                    "check": "pvalue_pileup",
                    "n": len(in_band),
                    "n_window": len(window),
                    "fraction_in_band": round(frac, 4),
                    "reported": round(frac, 4),
                    "expected": round(expected_frac, 4),
                    "p_raw": p_binom,
                    "p_binomial": p_binom,
                    "decision_error": False,
                    "test_statistic": f"binomial({len(in_band)}/{len(window)})",
                    "context_snippet": (
                        f"Exact p in ({_PILE_LO}, {_PILE_HI}]: "
                        + ", ".join(f"p={x['p']:g}" for x in in_band[:10])
                    )[:240],
                    "pubpeer_pattern": "stat_phacking_cue",
                },
            )
        )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


# ---------- 2. SPRITE-lite ----------


def _max_sd_discrete(
    mean: float, n: int, lo: float, hi: float
) -> float:
    """Max possible SD for n scores in [lo, hi] with given mean.

    Put as much mass as possible at the extremes while hitting mean.
    """
    if n < 2 or hi <= lo:
        return 0.0
    # Fraction at hi: let k at hi, n-k at lo → mean = (k*hi+(n-k)*lo)/n
    # For max variance, values only at endpoints.
    # mean = lo + f*(hi-lo) where f = proportion at hi
    f = (mean - lo) / (hi - lo) if hi > lo else 0.0
    f = max(0.0, min(1.0, f))
    # population variance of Bernoulli scaled
    var = f * (1.0 - f) * (hi - lo) ** 2
    # sample SD uses n-1
    return math.sqrt(var * n / (n - 1)) if n > 1 else 0.0


def _min_sd_discrete(mean: float, n: int, step: float = 1.0) -> float:
    """Rough lower SD bound: scores near mean on a grid."""
    if n < 2:
        return 0.0
    # If mean is integer and step=1, min SD can be 0.
    nearest = round(mean / step) * step
    if abs(mean - nearest) < 1e-9:
        return 0.0
    # Otherwise at least one point must sit off the mean grid cell.
    return 0.0  # soft: only enforce max SD in lite mode


_EXPLICIT_SCALE_RE = re.compile(
    r"(?:\b(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\s*(?:[-–—]?\s*point\s+)?"
    r"(?:likert|scale|rating|vas|score|questionnaire|subscale|inventory)\b"
    r"|\b(?:likert|rating|vas|visual\s+analog(?:ue)?)\s*(?:scale)?\s*"
    r"(?:of\s*|from\s*|range[d]?\s*)?(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\b"
    r"|\b([2-9]|10)\s*[-–]?\s*point\s+(?:likert|rating|scale|response)\b"
    r"|\b(?:on\s+a|scale\s+of)\s+(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\b)",
    re.IGNORECASE,
)


def _extract_context_scale(ctx: str) -> tuple[float, float, str] | None:
    """Extract explicit discrete scale bounds ``(lo, hi, label)`` from context."""
    m = _EXPLICIT_SCALE_RE.search(ctx)
    if not m:
        return None
    if m.group(1) is not None and m.group(2) is not None:
        lo, hi = int(m.group(1)), int(m.group(2))
    elif m.group(3) is not None and m.group(4) is not None:
        lo, hi = int(m.group(3)), int(m.group(4))
    elif m.group(5) is not None:
        lo, hi = 1, int(m.group(5))
    elif m.group(6) is not None and m.group(7) is not None:
        lo, hi = int(m.group(6)), int(m.group(7))
    else:
        return None
    if hi <= lo or hi > 100:
        return None
    return float(lo), float(hi), f"{lo}-{hi}"


def _dec_places(s: str | None) -> int:
    if not s:
        return 2
    t = str(s).strip().lstrip("+-−")
    return len(t.split(".", 1)[1]) if "." in t else 0


class SpriteLiteDetector:
    """Summary feasibility for mean±SD (n) on an explicitly declared discrete scale.

    Full SPRITE enumerates datasets; this lite check tests endpoint max SD
    and Allard (2018) exact analytic GRIMMER only when the local context
    explicitly declares a discrete/Likert scale (e.g. '5-point Likert',
    '1-7 scale', '0-10 VAS'). Gated by ``MANUSIFT_SPRITE_ENABLED`` (default off).
    """

    name = "stat_sprite"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        from ..stats_algo import grimmer_exact_consistent

        findings: list[Finding] = []
        if not _env_on("MANUSIFT_SPRITE_ENABLED", False):
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        text = _doc_text(doc)
        hits: list[dict[str, Any]] = []
        for m in _MEAN_SD_N_RE.finditer(text):
            gd = m.groupdict()
            mean_str = gd.get("mean") or gd.get("mean2")
            sd_str = gd.get("sd") or gd.get("sd2")
            mean = _safe_float(mean_str)
            sd = _safe_float(sd_str)
            n_raw = gd.get("n") or gd.get("n2")
            if mean is None or sd is None or not n_raw:
                continue
            n = int(n_raw)
            if n < 3 or sd < 0:
                continue
            ctx = text[max(0, m.start() - 200) : min(len(text), m.end() + 200)]
            scale_info = _extract_context_scale(ctx)
            if scale_info is None:
                continue
            lo, hi, scale = scale_info
            hits.append(
                {
                    "mean": mean,
                    "sd": sd,
                    "n": n,
                    "dec_m": _dec_places(mean_str),
                    "dec_s": _dec_places(sd_str),
                    "lo": lo,
                    "hi": hi,
                    "scale": scale,
                    "snippet": m.group(0)[:80].replace("\n", " "),
                    "context_snippet": re.sub(r"\s+", " ", ctx).strip()[:240],
                }
            )
        # Dedup by rounded triple
        seen: set[tuple[float, float, int]] = set()
        for h in hits:
            key = (round(h["mean"], 4), round(h["sd"], 4), h["n"])
            if key in seen:
                continue
            seen.add(key)
            mean, sd, n = h["mean"], h["sd"], h["n"]
            lo, hi, scale = h["lo"], h["hi"], h["scale"]
            dec_m, dec_s = h["dec_m"], h["dec_s"]
            if mean < lo - 1e-6 or mean > hi + 1e-6:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=(
                            f"Mean {mean} outside declared scale "
                            f"[{lo:g}, {hi:g}] (n={n})"
                        ),
                        location="text",
                        evidence=json.dumps(
                            {
                                "check": "sprite_lite_mean_oor",
                                "scale": scale,
                                **h,
                            }
                        ),
                        raw={
                            "check": "sprite_lite_mean_oor",
                            "mean": mean,
                            "reported": mean,
                            "sd": sd,
                            "n": n,
                            "scale": scale,
                            "test_statistic": f"M={mean:g}, SD={sd:g} (n={n})",
                            "context_snippet": str(h.get("context_snippet") or h.get("snippet") or "")[:240],
                        },
                    )
                )
                continue
            half_m = 0.5 * (10.0 ** (-dec_m))
            max_sd = max(
                _max_sd_discrete(mean - half_m, n, lo, hi),
                _max_sd_discrete(mean + half_m, n, lo, hi),
            )
            half_s = 0.5 * (10.0 ** (-dec_s))
            exceeds = sd > max_sd + half_s + 1e-6
            exact_ok = (
                grimmer_exact_consistent(
                    mean,
                    sd,
                    n,
                    decimals_mean=dec_m,
                    decimals_sd=dec_s,
                    lo=int(lo),
                    hi=int(hi),
                )
                if n <= 200
                else True
            )
            if exceeds or not exact_ok:
                check_kind = (
                    "sprite_lite_sd_max" if exceeds else "sprite_lite_grimmer"
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=(
                            f"SD={sd} impossible (max≈{max_sd:.3g}) "
                            f"for M={mean}, n={n} on declared scale {scale}"
                        ),
                        location="text",
                        evidence=json.dumps(
                            {
                                "check": check_kind,
                                "scale": scale,
                                "max_sd": max_sd,
                                **h,
                                "pubpeer_pattern": "stat_impossible_summary",
                            }
                        ),
                        raw={
                            "check": check_kind,
                            "mean": mean,
                            "sd": sd,
                            "reported": sd,
                            "expected": max_sd,
                            "n": n,
                            "max_sd": max_sd,
                            "scale": scale,
                            "test_statistic": f"M={mean:g}, SD={sd:g} (n={n})",
                            "context_snippet": str(h.get("context_snippet") or h.get("snippet") or "")[:240],
                            "pubpeer_pattern": "stat_impossible_summary",
                        },
                    )
                )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


# ---------- 3. correlation matrix PSD ----------


_DASH_CELLS = {"", "-", "–", "—", "--", "−", "n/a", "na"}


def _parse_corr_cell(cell: Any) -> tuple[float | None, int | None, bool]:
    """Parse a correlation cell: returns ``(value, decimals, is_blank_or_dash)``."""
    raw = str(cell if cell is not None else "").strip()
    if raw.lower() in _DASH_CELLS:
        return None, None, True
    cleaned = raw.replace("−", "-").replace("–", "-").rstrip("*†‡§# ")
    v = _safe_float(cleaned)
    if v is None:
        return None, None, False
    dec = len(cleaned.split(".", 1)[1]) if "." in cleaned else 0
    return v, dec, False


def _parse_square_grid(
    raw_rows: list[list[Any]], k: int
) -> tuple[list[list[float]], int] | None:
    """Parse a k×k full or triangular correlation matrix with symmetry guard."""
    if len(raw_rows) != k or k < 3:
        return None
    vals: list[list[float | None]] = []
    blanks: list[list[bool]] = []
    decs: list[int] = []
    for i in range(k):
        row = raw_rows[i]
        if len(row) < k:
            return None
        v_row: list[float | None] = []
        b_row: list[bool] = []
        for j in range(k):
            v, d, is_bd = _parse_corr_cell(row[j])
            if v is None and not is_bd:
                return None
            v_row.append(v)
            b_row.append(is_bd)
            if v is not None and i != j and d is not None:
                decs.append(d)
        vals.append(v_row)
        blanks.append(b_row)

    lower_all_num = all(vals[i][j] is not None for i in range(k) for j in range(i))
    upper_all_num = all(vals[i][j] is not None for i in range(k) for j in range(i + 1, k))
    upper_all_blank = all(blanks[i][j] for i in range(k) for j in range(i + 1, k))
    lower_all_blank = all(blanks[i][j] for i in range(k) for j in range(i))
    diag_valid = all(
        blanks[i][i] or (vals[i][i] is not None)
        for i in range(k)
    )
    if not diag_valid:
        return None

    mat: list[list[float]] = [[0.0] * k for _ in range(k)]
    if lower_all_num and upper_all_num:
        # Full matrix: require symmetry max|A - A.T| <= 0.02
        for i in range(k):
            for j in range(i + 1, k):
                vi = vals[i][j]
                vj = vals[j][i]
                assert vi is not None and vj is not None
                if abs(vi - vj) > 0.02:
                    return None
                avg = 0.5 * (vi + vj)
                mat[i][j] = avg
                mat[j][i] = avg
            mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
    elif lower_all_num and upper_all_blank:
        # Lower-triangular APA correlation table
        for i in range(k):
            mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
            for j in range(i):
                v = float(vals[i][j])  # type: ignore[arg-type]
                mat[i][j] = v
                mat[j][i] = v
    elif upper_all_num and lower_all_blank:
        # Upper-triangular correlation table
        for i in range(k):
            mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
            for j in range(i + 1, k):
                v = float(vals[i][j])  # type: ignore[arg-type]
                mat[i][j] = v
                mat[j][i] = v
    else:
        return None

    if not decs:
        est_dec = 2
    else:
        s_decs = sorted(decs)
        # Upper-quartile decimal precision preserves true rounding scale (e.g. d=2)
        # even when trailing zeros are stripped (e.g. "0.5" or "0").
        q75 = s_decs[int(0.75 * (len(s_decs) - 1))]
        est_dec = max(1, min(6, q75)) if max(s_decs) > 0 else 0
    return mat, est_dec


def _table_to_float_matrix(
    headers: list[str], rows: list[list[Any]]
) -> tuple[list[str], list[list[float]], int] | None:
    """Try to read a square or triangular numeric matrix (optional leading label col)."""
    if not headers or not rows:
        return None
    # Case A: first column is labels, remaining k columns form k×k
    if len(headers) >= 4:
        k = len(headers) - 1
        cand_rows = [r for r in rows if len(r) >= 2]
        if len(cand_rows) == k:
            labels = [str(r[0]).strip() for r in cand_rows]
            sub = [list(r[1 : len(headers)]) + [""] * max(0, k - len(r[1 : len(headers)])) for r in cand_rows]
            parsed = _parse_square_grid(sub, k)
            if parsed is not None:
                mat, dec = parsed
                return (labels or [f"v{i}" for i in range(k)], mat, dec)
    # Case B: pure numeric square, headers are names
    k2 = len(headers)
    if k2 >= 3 and len(rows) == k2:
        sub2 = [list(r[:k2]) + [""] * max(0, k2 - len(r[:k2])) for r in rows]
        parsed2 = _parse_square_grid(sub2, k2)
        if parsed2 is not None:
            mat2, dec2 = parsed2
            return ([str(h) for h in headers], mat2, dec2)
    return None


def _min_eigenvalue(mat: list[list[float]]) -> float | None:
    n = len(mat)
    if n == 0:
        return None
    try:
        import numpy as np

        a = np.array(mat, dtype=float)
        if a.shape != (n, n):
            return None
        if float(np.max(np.abs(a - a.T))) > 0.02:
            return None
        a = 0.5 * (a + a.T)
        w = np.linalg.eigvalsh(a)
        return float(w.min())
    except Exception:  # noqa: BLE001
        return None


class CorrelationMatrixPSDDetector:
    """Flag square/triangular correlation-like tables that are not PSD."""

    name = "stat_corr_psd"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        if not _env_on("MANUSIFT_CORR_PSD_ENABLED", True):
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        tables = getattr(doc, "tables", None) or []
        for t_idx, table in enumerate(tables):
            headers = list(getattr(table, "headers", None) or [])
            rows = list(getattr(table, "rows", None) or [])
            sheet = str(getattr(table, "sheet_name", "") or "")
            parsed = _table_to_float_matrix(headers, rows)
            if parsed is None:
                continue
            names, mat, dec = parsed
            n = len(mat)
            if n < 3 or n > 40:
                continue
            # Verify correlation-matrix structure: unit diagonal (|d - 1| < 0.02)
            # and off-diagonal correlations in [-1.001, 1.001] (symmetry already
            # enforced in _parse_square_grid and _min_eigenvalue).
            diag = [mat[i][i] for i in range(n)]
            if not all(abs(d - 1.0) < 0.02 for d in diag):
                continue
            off_diag_ok = all(
                -1.001 <= mat[i][j] <= 1.001
                for i in range(n)
                for j in range(n)
                if i != j
            )
            if not off_diag_ok:
                continue
            min_ev = _min_eigenvalue(mat)
            if min_ev is None:
                continue
            # Weyl's eigenvalue perturbation bound for decimal rounding to d places:
            # |E_ij| <= 0.5 * 10^-d => ||E||_2 <= ||E||_F < 0.5 * p * 10^-d.
            rounding_bound = 0.5 * n * (10.0 ** (-dec))
            noise_floor = max(1e-3, rounding_bound)
            tol = max(noise_floor, min(0.5, max(0.05, 1.5 * rounding_bound)))
            if min_ev >= -noise_floor:
                continue
            if min_ev < -tol:
                severity = "high"
            elif min_ev < -0.03:
                severity = "medium"
            else:
                severity = "low"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=severity,  # type: ignore[arg-type]
                    title=(
                        f"Table {t_idx + 1} correlation-like matrix is "
                        f"not positive semi-definite "
                        f"(λ_min={min_ev:.4g})"
                    ),
                    location=f"table {t_idx + 1}"
                    + (f" ({sheet})" if sheet else ""),
                    evidence=json.dumps(
                        {
                            "check": "corr_matrix_not_psd",
                            "n": n,
                            "min_eigenvalue": min_ev,
                            "weyl_tolerance": tol,
                            "weyl_rounding_bound": rounding_bound,
                            "noise_floor": noise_floor,
                            "decimals": dec,
                            "variables": names[:20],
                            "diag": diag,
                            "pubpeer_pattern": "stat_impossible_corr_matrix",
                        }
                    ),
                    raw={
                        "check": "corr_matrix_not_psd",
                        "n": n,
                        "min_eigenvalue": min_ev,
                        "reported": min_ev,
                        "expected": 0.0,
                        "weyl_tolerance": tol,
                        "weyl_rounding_bound": rounding_bound,
                        "noise_floor": noise_floor,
                        "decimals": dec,
                        "test_statistic": f"lambda_min = {min_ev:.4g}",
                        "df": str(n),
                        "context_snippet": f"Variables: {', '.join(names[:10])}"[:240],
                        "pubpeer_pattern": "stat_impossible_corr_matrix",
                    },
                )
            )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )
