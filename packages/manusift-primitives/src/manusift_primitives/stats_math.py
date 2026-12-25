"""Pure-stdlib statistical distribution math and forensic consistency checks.

Layer 0 single source of truth merging statistical distribution survival
functions, ULP rounding-interval propagation, ``recompute_stat`` (supporting
``z``, ``t``, ``F``, ``r``, ``chi2``, ``OR_CI``, ``GRIM``, ``GRIMMER``,
``DEBIT``, and ``k_over_n``), and text/distribution checks with ZERO
third-party dependencies (no SciPy, NumPy, or Statsmodels).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

_Z_975 = 1.959963984540054
_BENFORD_P: tuple[float, ...] = tuple(math.log10(1.0 + 1.0 / d) for d in range(1, 10))
_EXCESS_MAD_C_FIRST = 21.27


# ---------------------------------------------------------------------------
# Core special functions: regularized incomplete gamma & beta
# ---------------------------------------------------------------------------


def _reg_gamma_q(a: float, x: float) -> float:
    """Regularized upper incomplete gamma ``Q(a, x) = Gamma(a, x) / Gamma(a)``."""
    if a <= 0.0:
        raise ValueError(f"gamma shape parameter a must be > 0, got {a!r}")
    if x <= 0.0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(300):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) <= abs(total) * 1e-14:
                break
        try:
            p_lower = total * math.exp(-x + a * math.log(x) - gln)
        except (ValueError, OverflowError):
            return 0.0
        return max(0.0, min(1.0, 1.0 - p_lower))

    fpmin = 1e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) > fpmin else 1.0 / fpmin
    h = d
    for i in range(1, 300):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) <= 1e-14:
            break
    try:
        q = math.exp(-x + a * math.log(x) - gln) * h
    except (ValueError, OverflowError):
        return 0.0
    return max(0.0, min(1.0, q))


def _betacf(a: float, b: float, x: float) -> float:
    fpmin = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) <= 1e-14:
            break
    return h


def _reg_inc_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta ``I_x(a, b)`` (matches ``scipy.special.betainc(a, b, x)``)."""
    if a <= 0.0 or b <= 0.0:
        raise ValueError(f"beta shape parameters must be > 0, got a={a!r}, b={b!r}")
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    try:
        bt = math.exp(
            math.lgamma(a + b)
            - math.lgamma(a)
            - math.lgamma(b)
            + a * math.log(x)
            + b * math.log(1.0 - x)
        )
    except (ValueError, OverflowError):
        return 0.0 if x < (a + 1.0) / (a + b + 2.0) else 1.0
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * _betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * _betacf(b, a, 1.0 - x) / b))


# ---------------------------------------------------------------------------
# Distribution survival / p-value functions
# ---------------------------------------------------------------------------


def normal_sf(z: float, *, two_tailed: bool = False) -> float:
    """Standard normal survival function.

    By default returns the upper-tail probability ``P(Z > z) = 0.5 * erfc(z / sqrt(2))``.
    When ``two_tailed=True``, returns ``P(|Z| > |z|) = erfc(|z| / sqrt(2))``.
    """
    if not math.isfinite(z):
        raise ValueError(f"z must be finite, got {z!r}")
    if two_tailed:
        return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))
    return max(0.0, min(1.0, 0.5 * math.erfc(z / math.sqrt(2.0))))


def chi2_sf(x: float, df: float) -> float:
    """Upper-tail chi-square probability ``P(chi2_df > x)``."""
    if not math.isfinite(x) or not math.isfinite(df) or df <= 0.0:
        raise ValueError(f"chi2_sf requires finite x and df > 0, got x={x!r}, df={df!r}")
    if x <= 0.0:
        return 1.0
    return _reg_gamma_q(0.5 * df, 0.5 * x)


def t_sf_two_tailed(t_val: float, df: float) -> float:
    """Two-tailed Student's t probability ``P(|T_df| > |t_val|)``."""
    if not math.isfinite(t_val) or not math.isfinite(df) or df <= 0.0:
        raise ValueError(
            f"t_sf_two_tailed requires finite t_val and df > 0, got t_val={t_val!r}, df={df!r}"
        )
    x = df / (df + t_val * t_val)
    return _reg_inc_beta(0.5 * df, 0.5, x)


def f_sf(f_val: float, df1: float, df2: float) -> float:
    """Upper-tail F-distribution probability ``P(F_{df1, df2} > f_val)``."""
    if (
        not math.isfinite(f_val)
        or not math.isfinite(df1)
        or not math.isfinite(df2)
        or df1 <= 0.0
        or df2 <= 0.0
    ):
        raise ValueError(
            f"f_sf requires finite f_val and df1, df2 > 0, got {f_val!r}, {df1!r}, {df2!r}"
        )
    if f_val <= 0.0:
        return 1.0
    x = df2 / (df2 + df1 * f_val)
    return _reg_inc_beta(0.5 * df2, 0.5 * df1, x)


def pearson_r_p_value(r_val: float, df: float) -> float:
    """Two-tailed p-value for Pearson correlation ``r`` with ``df = n - 2 > 0``."""
    if not math.isfinite(r_val) or not math.isfinite(df) or df <= 0.0:
        raise ValueError(
            f"pearson_r_p_value requires finite r_val and df > 0, got r_val={r_val!r}, df={df!r}"
        )
    ar = abs(r_val)
    if ar > 1.0:
        raise ValueError(f"Pearson r must be in [-1, 1], got {r_val!r}")
    if ar >= 1.0:
        return 0.0
    x = max(0.0, 1.0 - ar * ar)
    return _reg_inc_beta(0.5 * df, 0.5, x)


# ---------------------------------------------------------------------------
# ULP rounding intervals
# ---------------------------------------------------------------------------


def _infer_decimals(val: float, *, default: int = 2, max_dec: int = 6) -> int:
    s = f"{val:.10f}".rstrip("0").rstrip(".")
    if "." not in s:
        return 0
    return min(max_dec, max(default, len(s.split(".", 1)[1])))


def ulp_rounding_interval(
    value: float,
    decimals: int | None = None,
    *,
    lower_bound: float | None = None,
    upper_bound: float | None = None,
) -> tuple[float, float]:
    """Compute the exact half-ULP rounding interval ``(lo, hi)`` for ``value``.

    If ``decimals`` is omitted, decimal precision is inferred from ``value``
    (minimum 2, maximum 6 decimal places). Optional ``lower_bound`` and
    ``upper_bound`` clamp the returned endpoints.
    """
    if not math.isfinite(value):
        raise ValueError(f"value must be finite, got {value!r}")
    dec = _infer_decimals(value, default=2) if decimals is None else int(decimals)
    if dec < 0:
        raise ValueError(f"decimals must be >= 0, got {dec!r}")
    half_ulp = 0.5 * (10.0 ** (-dec))
    lo = value - half_ulp
    hi = value + half_ulp
    if lower_bound is not None:
        lo = max(lower_bound, lo)
    if upper_bound is not None:
        hi = min(upper_bound, hi)
    return lo, hi


# ---------------------------------------------------------------------------
# GRIM / GRIMMER / DEBIT / k_over_n / OR_CI
# ---------------------------------------------------------------------------


def grim_consistent(
    mean: float,
    n: int,
    *,
    decimals: int = 2,
    n_items: int = 1,
) -> bool:
    """Return ``True`` if ``mean`` is a possible average of ``n * n_items`` integer scores."""
    if n < 1 or n_items < 1 or decimals < 0:
        return True
    if not math.isfinite(mean):
        return True
    total = n * n_items
    half = 0.5 * (10.0 ** (-decimals))
    lower = (mean - half) * total
    upper = (mean + half) * total
    s_min = math.ceil(lower + 1e-12)
    s_max = math.floor(upper + 1e-12)
    if s_min <= s_max:
        return True
    s_min2 = math.ceil(lower - 1e-12)
    s_max2 = math.floor(upper - 1e-12)
    return s_min2 <= s_max2


def grimmer_sd_max(mean: float, n: int, lo: float, hi: float) -> float:
    """Closed-form upper bound on the sample SD of ``n`` values in ``[lo, hi]``."""
    if n < 2 or hi <= lo:
        return 0.0
    m = min(max(mean, lo), hi)
    var = (m - lo) * (hi - m)
    return math.sqrt(var * n / (n - 1))


def grimmer_exact_consistent(
    mean: float,
    sd: float,
    n: int,
    decimals_mean: int = 2,
    decimals_sd: int = 2,
    *,
    lo: int | None = None,
    hi: int | None = None,
) -> bool:
    """Allard (2018) exact analytic GRIMMER test for integer-valued data."""
    if n < 2 or sd < 0 or decimals_mean < 0 or decimals_sd < 0:
        return True
    if not math.isfinite(mean) or not math.isfinite(sd):
        return True
    if not grim_consistent(mean, n, decimals=decimals_mean, n_items=1):
        return False

    half_m = 0.5 * (10.0 ** (-decimals_mean))
    s_lo = math.ceil((mean - half_m) * n - 1e-12)
    s_hi = math.floor((mean + half_m) * n + 1e-12)
    if lo is not None and hi is not None:
        if hi < lo:
            return False
        s_lo = max(s_lo, n * int(lo))
        s_hi = min(s_hi, n * int(hi))
    if s_lo > s_hi:
        return False

    if s_hi - s_lo > 500:
        return True

    half_s = 0.5 * (10.0 ** (-decimals_sd))
    sd_lo = max(0.0, sd - half_s)
    sd_hi = sd + half_s
    var_lo_scaled = (n - 1) * (sd_lo * sd_lo)
    var_hi_scaled = (n - 1) * (sd_hi * sd_hi)

    for s in range(s_lo, s_hi + 1):
        q, r = divmod(s, n)
        ss_min = (n - r) * (q * q) + r * ((q + 1) * (q + 1))

        ss_max: int | None = None
        if lo is not None and hi is not None:
            ilo, ihi = int(lo), int(hi)
            span = ihi - ilo
            if span == 0:
                ss_max = n * ilo * ilo
            else:
                k_hi, rem = divmod(s - n * ilo, span)
                if rem == 0:
                    ss_max = k_hi * (ihi * ihi) + (n - k_hi) * (ilo * ilo)
                else:
                    mid_val = ilo + rem
                    ss_max = k_hi * (ihi * ihi) + mid_val * mid_val + (n - k_hi - 1) * (ilo * ilo)

        mean_sq_term = (s * s) / n
        k_lo = max(ss_min, math.ceil(var_lo_scaled + mean_sq_term - 1e-9))
        k_hi_bound = math.floor(var_hi_scaled + mean_sq_term + 1e-9)
        if ss_max is not None:
            k_hi_bound = min(k_hi_bound, ss_max)

        if k_lo > k_hi_bound:
            continue
        if k_lo % 2 == s % 2:
            return True
        if k_lo + 1 <= k_hi_bound:
            return True

    return False


def grimmer_sd_possible(
    mean: float,
    sd: float,
    n: int,
    *,
    decimals_mean: int = 2,
    decimals_sd: int = 2,
    n_items: int = 1,
    lo: float | None = None,
    hi: float | None = None,
) -> bool:
    """Analytic GRIMMER check + optional endpoint SD upper bound."""
    if n < 2 or sd < 0:
        return True
    if not grim_consistent(mean, n, decimals=decimals_mean, n_items=n_items):
        return False
    if n_items == 1:
        ilo = int(lo) if lo is not None and float(lo).is_integer() else None
        ihi = int(hi) if hi is not None and float(hi).is_integer() else None
        if not grimmer_exact_consistent(
            mean,
            sd,
            n,
            decimals_mean=decimals_mean,
            decimals_sd=decimals_sd,
            lo=ilo,
            hi=ihi,
        ):
            return False
    if lo is None or hi is None or hi <= lo:
        return True

    total = n * n_items
    half_m = 0.5 * (10.0 ** (-decimals_mean))
    s_lo = math.ceil((mean - half_m) * total - 1e-12)
    s_hi = math.floor((mean + half_m) * total + 1e-12)
    if s_lo > s_hi:
        return False
    sd_max = max(
        grimmer_sd_max(s_lo / total, n, lo, hi),
        grimmer_sd_max(s_hi / total, n, lo, hi),
    )
    half_s = 0.5 * (10.0 ** (-decimals_sd))
    return sd <= sd_max + half_s + 1e-12


def debit_check(
    prop: float,
    sd: float,
    n: int,
    *,
    tol: float | None = None,
    prop_dec: int | None = None,
    sd_dec: int | None = None,
) -> dict[str, Any]:
    """DEBIT (Heathers & Brown 2019): binary 0/1 sample SD closed-form check."""
    out: dict[str, Any] = {
        "consistent": True,
        "expected_sd": None,
        "delta": None,
        "tol": tol,
    }
    if prop is None or sd is None or n is None or n < 2:
        return out
    if not math.isfinite(prop) or not math.isfinite(sd):
        return out
    if not (0.0 <= prop <= 1.0) or sd < 0.0:
        return out
    expected = math.sqrt(prop * (1.0 - prop) * n / (n - 1))
    if tol is None:
        tol = 0.5 * (10.0 ** (-(sd_dec if sd_dec is not None else 2)))
        if prop_dec is not None:
            h = 0.5 * (10.0 ** (-prop_dec))
            lo_p = min(max(prop - h, 0.0), 1.0)
            hi_p = min(max(prop + h, 0.0), 1.0)
            e_lo = math.sqrt(lo_p * (1.0 - lo_p) * n / (n - 1))
            e_hi = math.sqrt(hi_p * (1.0 - hi_p) * n / (n - 1))
            tol += max(abs(e_lo - expected), abs(e_hi - expected))
    delta = abs(sd - expected)
    out["consistent"] = delta <= tol + 1e-12
    out["expected_sd"] = expected
    out["delta"] = delta
    out["tol"] = tol
    return out


def k_over_n_check(
    k: int,
    n: int,
    reported_pct: float,
    *,
    decimals: int | None = None,
) -> dict[str, Any]:
    """Verify whether reported percentage ``reported_pct`` matches ``100 * k / n`` within half-ULP."""
    if n < 1 or k < 0 or k > n:
        return {
            "supported": False,
            "valid": False,
            "test_type": "k_over_n",
            "error": f"Requires 0 <= k <= n and n >= 1 (got k={k}, n={n})",
        }
    if not math.isfinite(reported_pct) or reported_pct < 0.0 or reported_pct > 100.0:
        return {
            "supported": False,
            "valid": False,
            "test_type": "k_over_n",
            "error": f"reported_pct must be in [0, 100] (got {reported_pct})",
        }
    dec = int(decimals) if decimals is not None else _infer_decimals(reported_pct, default=1)
    expected_pct = 100.0 * k / n
    abs_diff = abs(expected_pct - reported_pct)
    tol = 0.5 * (10.0 ** (-dec)) + 1e-9
    return {
        "supported": True,
        "valid": True,
        "test_type": "k_over_n",
        "k": int(k),
        "n": int(n),
        "decimals": dec,
        "reported_pct": reported_pct,
        "recomputed_pct": round(expected_pct, 6),
        "abs_diff": round(abs_diff, 6),
        "consistent": abs_diff <= tol,
    }


class _RoundingDecisionCheck(NamedTuple):
    consistent_with_rounding: bool
    decision_error: bool
    p_zero_error: bool


def _rounding_decision_check(
    reported_p: float,
    p_lo: float,
    p_hi: float,
    *,
    alpha: float = 0.05,
    p_op: str = "=",
    p_decimals: int | None = None,
) -> _RoundingDecisionCheck:
    p_dec = p_decimals if p_decimals is not None else _infer_decimals(reported_p, default=2)
    u_p = 0.5 * (10.0 ** (-min(max(p_dec, 0), 6)))
    rep_lo = max(0.0, reported_p - u_p)
    rep_hi = min(1.0, reported_p + u_p)
    p_zero_err = p_op == "=" and reported_p == 0.0

    if p_op == "<":
        consistent = p_lo <= reported_p + 1e-12
        if reported_p <= alpha + 1e-12:
            decision_err = p_lo >= alpha + 1e-12
        else:
            decision_err = False
    elif p_op == ">":
        consistent = p_hi >= reported_p - 1e-12
        if reported_p >= alpha - 1e-12:
            decision_err = p_hi < alpha - 1e-12
        else:
            decision_err = False
    else:
        consistent = (not p_zero_err) and not (rep_hi < p_lo - 1e-12 or rep_lo > p_hi + 1e-12)
        if abs(reported_p - alpha) <= u_p + 1e-12:
            decision_err = not (p_lo <= alpha + u_p + 1e-12 and p_hi >= alpha - u_p - 1e-12)
        elif reported_p < alpha:
            decision_err = p_lo >= alpha + 1e-12
        else:
            decision_err = p_hi < alpha - 1e-12

    return _RoundingDecisionCheck(
        consistent_with_rounding=consistent,
        decision_error=decision_err,
        p_zero_error=p_zero_err,
    )


def or_ci_check(
    estimate: float,
    ci_low: float,
    ci_high: float,
    *,
    reported_p: float | None = None,
    alpha: float = 0.05,
    p_op: str = "=",
    decimals: int | None = None,
) -> dict[str, Any]:
    """Check Odds/Hazard/Risk Ratio log-symmetry, bracketing, and Wald p consistency."""
    if not all(math.isfinite(v) for v in (estimate, ci_low, ci_high)):
        return {
            "supported": False,
            "valid": False,
            "test_type": "OR_CI",
            "error": "estimate, ci_low, and ci_high must be finite",
        }
    if estimate <= 0.0 or ci_low <= 0.0 or ci_high <= 0.0:
        return {
            "supported": False,
            "valid": False,
            "test_type": "OR_CI",
            "error": "estimate, ci_low, and ci_high must all be strictly positive",
        }

    bracket_ok = ci_low <= estimate <= ci_high and ci_low < ci_high
    geo_mid = math.sqrt(ci_low * ci_high)
    if ci_high > ci_low:
        hw = 0.5 * (math.log(ci_high) - math.log(ci_low))
        rel_asym = abs(math.log(estimate) - 0.5 * (math.log(ci_low) + math.log(ci_high))) / max(
            hw, 1e-12
        )
        se = (math.log(ci_high) - math.log(ci_low)) / (2.0 * _Z_975)
        z_wald = abs(math.log(estimate)) / max(se, 1e-12)
        p_wald = normal_sf(z_wald, two_tailed=True)

        # Propagate half-ULP uncertainty across (estimate, ci_low, ci_high) for Wald p interval.
        est_lo, est_hi = ulp_rounding_interval(estimate, decimals, lower_bound=1e-12)
        cil_lo, cil_hi = ulp_rounding_interval(ci_low, decimals, lower_bound=1e-12)
        cih_lo, cih_hi = ulp_rounding_interval(ci_high, decimals, lower_bound=1e-12)
        se_max = max(1e-12, (math.log(cih_hi) - math.log(cil_lo)) / (2.0 * _Z_975))
        se_min = max(
            1e-12, (math.log(max(cih_lo, cil_hi + 1e-12)) - math.log(cil_hi)) / (2.0 * _Z_975)
        )
        if est_lo <= 1.0 <= est_hi:
            abs_log_min = 0.0
        else:
            abs_log_min = min(abs(math.log(est_lo)), abs(math.log(est_hi)))
        abs_log_max = max(abs(math.log(est_lo)), abs(math.log(est_hi)))
        p_lo = normal_sf(abs_log_max / se_min, two_tailed=True)
        p_hi = normal_sf(abs_log_min / se_max, two_tailed=True)
    else:
        rel_asym = float("inf")
        z_wald = 0.0
        p_wald = 1.0
        p_lo, p_hi = 0.0, 1.0

    out: dict[str, Any] = {
        "supported": True,
        "valid": True,
        "test_type": "OR_CI",
        "estimate": estimate,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "bracket_valid": bracket_ok,
        "expected_geometric_midpoint": round(geo_mid, 6),
        "rel_log_asymmetry": round(rel_asym, 6) if math.isfinite(rel_asym) else None,
        "log_symmetric": bool(bracket_ok and rel_asym <= 0.15),
        "wald_z": round(z_wald, 6),
        "recomputed_p": round(p_wald, 6),
        "p_interval": [round(p_lo, 6), round(p_hi, 6)],
    }
    if reported_p is not None:
        if not math.isfinite(reported_p) or reported_p < 0.0 or reported_p > 1.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "OR_CI",
                "error": f"reported_p must be in [0.0, 1.0] (got {reported_p})",
            }
        check = _rounding_decision_check(reported_p, p_lo, p_hi, alpha=alpha, p_op=p_op)
        out["reported_p"] = reported_p
        out["abs_diff"] = round(abs(p_wald - reported_p), 6)
        out["consistent_with_rounding"] = check.consistent_with_rounding
        out["decision_error"] = check.decision_error
        out["decision_error_at_0_05"] = check.decision_error
        out["p_zero_error"] = check.p_zero_error
    return out


def recompute_stat(
    test_type: str,
    stat_value: float | None = None,
    df: float = 1,
    reported_p: float | None = None,
    *,
    df2: float | None = None,
    sd: float | None = None,
    ci_low: float | None = None,
    ci_high: float | None = None,
    k: int | None = None,
    n: int | None = None,
    n_items: int = 1,
    decimals: int | None = None,
    decimals_sd: int | None = None,
    lo: int | None = None,
    hi: int | None = None,
    alpha: float = 0.05,
    p_op: str = "=",
    p_decimals: int | None = None,
) -> dict[str, Any]:
    """Unified deterministic statistical recomputation with exact ULP rounding intervals.

    Supported ``test_type`` values:
    ``z``, ``t``, ``F``, ``r``, ``chi2``, ``OR_CI``, ``GRIM``, ``GRIMMER``,
    ``DEBIT``, and ``k_over_n``.
    """
    kind = str(test_type or "").strip()
    kind_low = kind.lower()

    if reported_p is not None and (
        not math.isfinite(reported_p) or reported_p < 0.0 or reported_p > 1.0
    ):
        return {
            "supported": False,
            "valid": False,
            "test_type": kind,
            "error": f"reported_p must be in [0.0, 1.0] (got {reported_p})",
        }

    if kind_low == "grim":
        if stat_value is None or not math.isfinite(stat_value):
            return {
                "supported": False,
                "valid": False,
                "test_type": "GRIM",
                "error": "stat_value (mean) is required",
            }
        sample_n = int(n if n is not None else df)
        if sample_n < 1 or n_items < 1:
            return {
                "supported": False,
                "valid": False,
                "test_type": "GRIM",
                "error": f"n >= 1 and n_items >= 1 required (got n={sample_n}, n_items={n_items})",
            }
        dec = int(decimals) if decimals is not None else _infer_decimals(stat_value, default=2)
        total = sample_n * n_items
        product = stat_value * total
        consistent = grim_consistent(stat_value, sample_n, decimals=dec, n_items=n_items)
        nearest_k = round(product)
        nearest_mean = round(nearest_k / total, dec)
        return {
            "supported": True,
            "valid": True,
            "test_type": "GRIM",
            "reported_mean": stat_value,
            "n": sample_n,
            "n_items": n_items,
            "decimals": dec,
            "implied_sum": round(product, 6),
            "nearest_integer_k": int(nearest_k),
            "nearest_valid_mean": nearest_mean,
            "consistent": consistent,
        }

    if kind_low == "grimmer":
        if stat_value is None or not math.isfinite(stat_value):
            return {
                "supported": False,
                "valid": False,
                "test_type": "GRIMMER",
                "error": "stat_value (mean) is required",
            }
        if sd is None or not math.isfinite(sd) or sd < 0.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "GRIMMER",
                "error": f"sd >= 0 is required (got {sd})",
            }
        sample_n = int(n if n is not None else df)
        if sample_n < 2:
            return {
                "supported": False,
                "valid": False,
                "test_type": "GRIMMER",
                "error": f"GRIMMER requires n >= 2 (got {sample_n})",
            }
        dec_m = int(decimals) if decimals is not None else _infer_decimals(stat_value, default=2)
        dec_sd = int(decimals_sd) if decimals_sd is not None else _infer_decimals(sd, default=2)
        grim_ok = grim_consistent(stat_value, sample_n, decimals=dec_m, n_items=1)
        grimmer_ok = grimmer_exact_consistent(
            stat_value,
            sd,
            sample_n,
            decimals_mean=dec_m,
            decimals_sd=dec_sd,
            lo=lo,
            hi=hi,
        )
        return {
            "supported": True,
            "valid": True,
            "test_type": "GRIMMER",
            "reported_mean": stat_value,
            "reported_sd": sd,
            "n": sample_n,
            "decimals_mean": dec_m,
            "decimals_sd": dec_sd,
            "grim_consistent": grim_ok,
            "consistent": grimmer_ok,
        }

    if kind_low == "debit":
        if stat_value is None or not math.isfinite(stat_value) or not (0.0 <= stat_value <= 1.0):
            return {
                "supported": False,
                "valid": False,
                "test_type": "DEBIT",
                "error": f"stat_value (proportion) must be in [0, 1] (got {stat_value})",
            }
        if sd is None or not math.isfinite(sd) or sd < 0.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "DEBIT",
                "error": f"sd >= 0 is required (got {sd})",
            }
        sample_n = int(n if n is not None else df)
        if sample_n < 2:
            return {
                "supported": False,
                "valid": False,
                "test_type": "DEBIT",
                "error": f"DEBIT requires n >= 2 (got {sample_n})",
            }
        prop_dec = int(decimals) if decimals is not None else _infer_decimals(stat_value, default=2)
        sd_dec = int(decimals_sd) if decimals_sd is not None else _infer_decimals(sd, default=2)
        res_debit = debit_check(
            stat_value,
            sd,
            sample_n,
            prop_dec=prop_dec,
            sd_dec=sd_dec,
        )
        return {
            "supported": True,
            "valid": True,
            "test_type": "DEBIT",
            "proportion": stat_value,
            "reported_sd": sd,
            "n": sample_n,
            "expected_sd": round(res_debit["expected_sd"], 6)
            if res_debit["expected_sd"] is not None
            else None,
            "delta": round(res_debit["delta"], 6) if res_debit["delta"] is not None else None,
            "tol": round(res_debit["tol"], 6) if res_debit["tol"] is not None else None,
            "consistent": bool(res_debit["consistent"]),
        }

    if kind_low in ("k_over_n", "k/n", "percent", "percentage"):
        sample_n = int(n if n is not None else df)
        if k is None or stat_value is None:
            return {
                "supported": False,
                "valid": False,
                "test_type": "k_over_n",
                "error": "k, n, and stat_value (reported_pct) are required",
            }
        return k_over_n_check(k, sample_n, stat_value, decimals=decimals)

    if kind_low in ("or_ci", "hr_ci", "rr_ci", "or/ci"):
        if stat_value is None or ci_low is None or ci_high is None:
            return {
                "supported": False,
                "valid": False,
                "test_type": "OR_CI",
                "error": "stat_value (estimate), ci_low, and ci_high are required",
            }
        return or_ci_check(
            stat_value,
            ci_low,
            ci_high,
            reported_p=reported_p,
            alpha=alpha,
            p_op=p_op,
            decimals=decimals,
        )

    if stat_value is None or not math.isfinite(stat_value):
        return {
            "supported": False,
            "valid": False,
            "test_type": kind,
            "error": "stat_value is required",
        }

    stat_dec = (
        int(decimals) if decimals is not None else _infer_decimals(stat_value, default=2, max_dec=4)
    )
    abs_lo, abs_hi = ulp_rounding_interval(abs(stat_value), stat_dec, lower_bound=0.0)

    if kind_low == "z":
        p_comp = normal_sf(stat_value, two_tailed=True)
        p_lo = normal_sf(abs_hi, two_tailed=True)
        p_hi = normal_sf(abs_lo, two_tailed=True)
    elif kind_low == "chi2":
        if stat_value < 0.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "chi2",
                "error": f"chi2 statistic cannot be negative (got {stat_value})",
            }
        if df < 1:
            return {
                "supported": False,
                "valid": False,
                "test_type": "chi2",
                "error": f"chi2 df must be >= 1 (got {df})",
            }
        p_comp = chi2_sf(stat_value, float(df))
        p_lo = chi2_sf(abs_hi, float(df))
        p_hi = chi2_sf(abs_lo, float(df))
    elif kind_low == "t":
        if df < 1:
            return {
                "supported": False,
                "valid": False,
                "test_type": "t",
                "error": f"t-test df must be >= 1 (got {df})",
            }
        p_comp = t_sf_two_tailed(stat_value, float(df))
        p_lo = t_sf_two_tailed(abs_hi, float(df))
        p_hi = t_sf_two_tailed(abs_lo, float(df))
    elif kind_low == "f":
        if stat_value < 0.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "F",
                "error": f"F statistic cannot be negative (got {stat_value})",
            }
        if df < 1 or df2 is None or df2 < 1:
            return {
                "supported": False,
                "valid": False,
                "test_type": "F",
                "error": f"F-test requires df >= 1 and df2 >= 1 (got df={df}, df2={df2})",
            }
        p_comp = f_sf(stat_value, float(df), float(df2))
        p_lo = f_sf(abs_hi, float(df), float(df2))
        p_hi = f_sf(abs_lo, float(df), float(df2))
    elif kind_low == "r":
        if abs(stat_value) > 1.0:
            return {
                "supported": False,
                "valid": False,
                "test_type": "r",
                "error": f"Pearson r must be in [-1, 1] (got {stat_value})",
            }
        eff_df = float((n - 2) if (n is not None and df == 1) else df)
        if eff_df < 1:
            return {
                "supported": False,
                "valid": False,
                "test_type": "r",
                "error": f"Pearson r requires df >= 1 (or n >= 3); got df={eff_df}",
            }
        p_comp = pearson_r_p_value(stat_value, eff_df)
        p_lo = pearson_r_p_value(min(1.0, abs_hi), eff_df)
        p_hi = pearson_r_p_value(abs_lo, eff_df)
        df = eff_df
    else:
        return {
            "supported": False,
            "valid": False,
            "test_type": kind,
            "error": f"Unsupported test_type: {kind}",
        }

    res: dict[str, Any] = {
        "supported": True,
        "valid": True,
        "test_type": "F" if kind_low == "f" else kind_low,
        "stat_value": stat_value,
        "df": df,
        "recomputed_p": round(p_comp, 6),
        "p_interval": [round(p_lo, 6), round(p_hi, 6)],
    }
    if df2 is not None:
        res["df2"] = df2
    if reported_p is not None:
        check = _rounding_decision_check(
            reported_p,
            p_lo,
            p_hi,
            alpha=alpha,
            p_op=p_op,
            p_decimals=p_decimals,
        )
        res["reported_p"] = reported_p
        res["p_op"] = p_op
        res["abs_diff"] = round(abs(p_comp - reported_p), 6)
        res["consistent_with_rounding"] = check.consistent_with_rounding
        res["decision_error"] = check.decision_error
        res["decision_error_at_0_05"] = check.decision_error
        res["p_zero_error"] = check.p_zero_error
    return res


# ---------------------------------------------------------------------------
# Benford / last-digit / robust outlier / statcheck helpers (migrated)
# ---------------------------------------------------------------------------


def leading_digit(v: float) -> int | None:
    """First significant digit of ``|v|``, or ``None`` if zero/non-finite."""
    if v is None or v == 0:
        return None
    try:
        a = abs(float(v))
    except (TypeError, ValueError):
        return None
    if a == 0.0 or not math.isfinite(a):
        return None
    exp = math.floor(math.log10(a))
    m = a / (10.0**exp)
    return min(9, max(1, int(m)))


def leading_digit_counts(values: Iterable[float]) -> list[int]:
    """Counts for leading digits ``1..9``."""
    counts = [0] * 9
    for v in values:
        d = leading_digit(v)
        if d is not None:
            counts[d - 1] += 1
    return counts


def benford_analyze(values: Sequence[float], *, alpha: float = 0.05) -> dict[str, Any]:
    """First-digit Benford analysis (chi-square + MAD + Excess MAD)."""
    counts = leading_digit_counts(values)
    n = sum(counts)
    out: dict[str, Any] = {
        "n": n,
        "counts": counts,
        "expected_probs": list(_BENFORD_P),
        "chi2": 0.0,
        "pvalue": 1.0,
        "mad": 0.0,
        "expected_mad": 0.0,
        "excess_mad": 0.0,
        "conformity_mad": "insufficient data",
        "significant_chi2": False,
        "flags": [],
    }
    if n < 1:
        return out

    chi2 = sum((obs - _BENFORD_P[i] * n) ** 2 / (_BENFORD_P[i] * n) for i, obs in enumerate(counts))
    p = chi2_sf(chi2, 8.0)
    mad = sum(abs(obs / n - _BENFORD_P[i]) for i, obs in enumerate(counts)) / 9.0
    expected_mad = 1.0 / math.sqrt(_EXCESS_MAD_C_FIRST * n)
    excess = mad - expected_mad

    out["chi2"] = chi2
    out["pvalue"] = p
    out["significant_chi2"] = p < alpha
    out["mad"] = mad
    out["expected_mad"] = expected_mad
    out["excess_mad"] = excess

    if excess < 0.0:
        conf = "close conformity"
    elif excess < 0.002:
        conf = "acceptable conformity"
    elif excess < 0.004:
        conf = "marginally acceptable conformity"
    else:
        conf = "nonconforming"
        out["flags"].append("benford_mad_nonconforming")
    out["conformity_mad"] = conf
    if out["significant_chi2"]:
        out["flags"].append("benford_chi2_reject")
    return out


def last_digit_counts(values: Sequence[float]) -> list[int]:
    """Counts of last significant integer digit ``0..9``."""
    counts = [0] * 10
    for v in values:
        try:
            a = abs(float(v))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(a):
            continue
        x = a
        for _ in range(6):
            if abs(x - round(x)) < 1e-9:
                break
            x *= 10.0
        counts[round(x) % 10] += 1
    return counts


def last_digit_round_bias(values: Sequence[float]) -> dict[str, Any]:
    """Fraction ending in 0 or 5 plus chi-square uniformity test."""
    counts = last_digit_counts(values)
    n = sum(counts)
    if n < 1:
        return {
            "n": 0,
            "round_ratio": 0.0,
            "chi2": 0.0,
            "pvalue": 1.0,
            "counts": counts,
            "flags": [],
        }
    ratio = (counts[0] + counts[5]) / n
    exp = n / 10.0
    chi2 = sum((obs - exp) ** 2 / exp for obs in counts)
    p = chi2_sf(chi2, 9.0)
    return {
        "n": n,
        "round_ratio": ratio,
        "chi2": chi2,
        "pvalue": p,
        "counts": counts,
        "flags": (["last_digit_round_bias"] if ratio > 0.35 else [])
        + (["last_digit_nonuniform"] if p < 0.01 else []),
    }


def robust_z_scores(values: Sequence[float]) -> list[float]:
    """Modified z-score using median absolute deviation (Iglewicz & Hoaglin)."""
    xs = [float(v) for v in values]
    if not xs:
        return []
    med = sorted(xs)[len(xs) // 2]
    abs_dev = sorted(abs(x - med) for x in xs)
    mad = abs_dev[len(abs_dev) // 2]
    if mad < 1e-12:
        return [0.0] * len(xs)
    return [0.6745 * (x - med) / mad for x in xs]


def iqr_outlier_fraction(values: Sequence[float], k: float = 1.5) -> dict[str, Any]:
    """Fraction of values outside ``[Q1 - k * IQR, Q3 + k * IQR]``."""
    xs = sorted(float(v) for v in values)
    n = len(xs)
    if n < 4:
        return {"n": n, "outlier_frac": 0.0, "n_outliers": 0}
    q1 = xs[n // 4]
    q3 = xs[(3 * n) // 4]
    iqr = q3 - q1
    if iqr <= 0.0:
        return {"n": n, "outlier_frac": 0.0, "n_outliers": 0, "iqr": iqr}
    lo, hi = q1 - k * iqr, q3 + k * iqr
    n_out = sum(1 for x in xs if x < lo or x > hi)
    return {
        "n": n,
        "outlier_frac": n_out / n,
        "n_outliers": n_out,
        "iqr": iqr,
        "q1": q1,
        "q3": q3,
    }


_STAT_NUM_SIGNED = r"[-−]?(?:\d+(?:\.\d+)?|\.\d+)"
_STAT_NUM_POS = r"(?:\d+(?:\.\d+)?|\.\d+)"
_P_NUM = r"(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_P_CLAUSE = rf"(?:\s*[,;]\s*p\s*([=<>])\s*({_P_NUM}))?"

_RE_T = re.compile(
    rf"\bt\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*([=<>])\s*({_STAT_NUM_SIGNED}){_P_CLAUSE}",
    re.IGNORECASE,
)
_RE_F = re.compile(
    rf"\bF\s*\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)\s*([=<>])\s*"
    rf"({_STAT_NUM_POS}){_P_CLAUSE}",
    re.IGNORECASE,
)
_RE_CHI2 = re.compile(
    rf"(?<![A-Za-z0-9_])(?:(?:χ|chi)\s*(?:²|\^?2)?|X\s*(?:²|\^2))\s*"
    rf"(?:\(\s*(\d+(?:\.\d+)?)(?:\s*,\s*[Nn]\s*=\s*\d+)?\s*\))?\s*([=<>])\s*"
    rf"({_STAT_NUM_POS}){_P_CLAUSE}",
    re.IGNORECASE,
)
_RE_Z = re.compile(rf"(?<![A-Za-z0-9_.])[zZ]\s*([=<>])\s*({_STAT_NUM_SIGNED}){_P_CLAUSE}")
_RE_R = re.compile(
    rf"\br\s*\(\s*(\d+)\s*\)\s*([=<>])\s*({_STAT_NUM_SIGNED}){_P_CLAUSE}",
    re.IGNORECASE,
)
_ONE_TAILED_RE = re.compile(r"one[- ](?:sided|tailed)|directional", re.IGNORECASE)


def _dec_count(s: str | None, default: int = 2) -> int:
    if not s:
        return default
    cleaned = s.strip().lstrip("+-−")
    if "e" in cleaned or "E" in cleaned:
        mantissa, exp_str = re.split(r"[eE]", cleaned, maxsplit=1)
        try:
            exp = int(exp_str)
        except ValueError:
            exp = 0
        m_dec = len(mantissa.split(".", 1)[1]) if "." in mantissa else 0
        return max(0, m_dec - exp)
    if "." in cleaned:
        return len(cleaned.split(".", 1)[1])
    return 0


def _p_float(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _reported_significance(p_rep: float, p_op: str) -> bool | None:
    if p_op == "=":
        return p_rep < 0.05
    if p_op == "<":
        return True if p_rep <= 0.05 else None
    if p_op == ">":
        return False if p_rep >= 0.05 else None
    return None


def _recomputed_significance(low_p: float, up_p: float) -> bool | None:
    if up_p < 0.05:
        return True
    if low_p >= 0.05:
        return False
    return None


def _interval_inconsistent(
    p_rep: float,
    p_op: str,
    p_dec: int,
    low_p: float,
    up_p: float,
    mid_p: float,
    tol: float,
) -> bool:
    eps = 1e-9
    if p_op == "=":
        lo_r = round(low_p, p_dec)
        up_r = round(up_p, p_dec)
        if lo_r - eps <= p_rep <= up_r + eps:
            return False
        gap = max(lo_r - p_rep, p_rep - up_r)
        return gap > max(tol, 0.05 * max(p_rep, mid_p, 1e-12))
    if p_op == "<":
        return low_p - p_rep > tol
    if p_op == ">":
        return p_rep - up_p > tol
    return False


def _judge_statcheck(
    p_of: Any,
    stat_val: float,
    stat_op: str,
    test_dec: int,
    p_rep: float | None,
    p_op: str | None,
    p_dec: int,
    *,
    one_tailed_text: bool,
    allow_one_tailed: bool,
    tol: float = 1e-4,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "inconsistent": False,
        "decision_error": False,
        "p_zero_error": False,
        "one_tailed_exempt": False,
        "p_low": None,
        "p_up": None,
    }
    if p_rep is None or p_op is None:
        return res
    a = abs(stat_val)
    lo_s, hi_s = ulp_rounding_interval(a, test_dec, lower_bound=0.0)
    low_p, up_p = p_of(hi_s), p_of(lo_s)
    mid_p = p_of(a)
    if stat_op == ">":
        low_p = 0.0
    elif stat_op == "<":
        up_p = 1.0
    res["p_low"], res["p_up"] = low_p, up_p

    rep_sig = _reported_significance(p_rep, p_op)
    rec_sig = _recomputed_significance(low_p, up_p)
    interval_decision_err = rep_sig is not None and rec_sig is not None and rep_sig != rec_sig

    if p_op == "=" and p_rep == 0.0:
        res["inconsistent"] = True
        res["p_zero_error"] = True
    else:
        res["inconsistent"] = _interval_inconsistent(p_rep, p_op, p_dec, low_p, up_p, mid_p, tol)
        if (
            not res["inconsistent"]
            and interval_decision_err
            and (
                p_op != "="
                or not (round(low_p, p_dec) - 1e-9 <= p_rep <= round(up_p, p_dec) + 1e-9)
            )
        ):
            res["inconsistent"] = True

    if res["inconsistent"] and not res["p_zero_error"] and allow_one_tailed and one_tailed_text:
        low1, up1 = p_of(hi_s) / 2.0, min(1.0, p_of(lo_s) / 2.0)
        mid1 = mid_p / 2.0
        if stat_op == ">":
            low1 = 0.0
        elif stat_op == "<":
            up1 = 1.0
        rec_sig_1 = _recomputed_significance(low1, up1)
        dec_err_1 = rep_sig is not None and rec_sig_1 is not None and rep_sig != rec_sig_1
        if not _interval_inconsistent(p_rep, p_op, p_dec, low1, up1, mid1, tol) and not dec_err_1:
            res["inconsistent"] = False
            res["one_tailed_exempt"] = True

    if res["inconsistent"]:
        res["decision_error"] = interval_decision_err
    return res


def extract_statcheck_hits(text: str) -> list[dict[str, Any]]:
    """Parse ``t``, ``F``, ``chi2``, ``z``, and ``r`` + optional ``p`` from free text."""
    hits: list[dict[str, Any]] = []
    if not text:
        return hits
    normalized = text.replace("−", "-").replace("–", "-").replace("≤", "<").replace("≥", ">")
    one_tailed = bool(_ONE_TAILED_RE.search(normalized))

    for m in _RE_T.finditer(normalized):
        try:
            df = float(m.group(1))
            tval = float(m.group(3))
        except ValueError:
            continue
        if df <= 0.0:
            continue
        p_rep = _p_float(m.group(5))
        stat_op = m.group(2) or "="
        j = _judge_statcheck(
            lambda s, df=df: t_sf_two_tailed(abs(s), df),
            tval,
            stat_op,
            _dec_count(m.group(3)),
            p_rep,
            m.group(4),
            _dec_count(m.group(5)),
            one_tailed_text=one_tailed,
            allow_one_tailed=True,
        )
        hits.append(
            {
                "stat": "t",
                "df": df,
                "value": tval,
                "stat_op": stat_op,
                "p_reported": p_rep,
                "p_op": m.group(4),
                "p_computed": t_sf_two_tailed(abs(tval), df),
                "span": m.group(0),
                **j,
            }
        )

    for m in _RE_F.finditer(normalized):
        try:
            d1, d2 = float(m.group(1)), float(m.group(2))
            fval = float(m.group(4))
        except ValueError:
            continue
        if d1 <= 0.0 or d2 <= 0.0:
            continue
        p_rep = _p_float(m.group(6))
        stat_op = m.group(3) or "="
        j = _judge_statcheck(
            lambda f, d1=d1, d2=d2: f_sf(f, d1, d2),
            fval,
            stat_op,
            _dec_count(m.group(4)),
            p_rep,
            m.group(5),
            _dec_count(m.group(6)),
            one_tailed_text=one_tailed,
            allow_one_tailed=False,
        )
        hits.append(
            {
                "stat": "F",
                "df1": d1,
                "df2": d2,
                "value": fval,
                "stat_op": stat_op,
                "p_reported": p_rep,
                "p_op": m.group(5),
                "p_computed": f_sf(fval, d1, d2),
                "span": m.group(0),
                **j,
            }
        )

    for m in _RE_CHI2.finditer(normalized):
        if not m.group(1):
            continue
        try:
            df = float(m.group(1))
            cval = float(m.group(3))
        except ValueError:
            continue
        if df <= 0.0:
            continue
        p_rep = _p_float(m.group(5))
        stat_op = m.group(2) or "="
        j = _judge_statcheck(
            lambda s, df=df: chi2_sf(s, df),
            cval,
            stat_op,
            _dec_count(m.group(3)),
            p_rep,
            m.group(4),
            _dec_count(m.group(5)),
            one_tailed_text=one_tailed,
            allow_one_tailed=False,
        )
        hits.append(
            {
                "stat": "chi2",
                "df": df,
                "value": cval,
                "stat_op": stat_op,
                "p_reported": p_rep,
                "p_op": m.group(4),
                "p_computed": chi2_sf(cval, df),
                "span": m.group(0),
                **j,
            }
        )

    for m in _RE_Z.finditer(normalized):
        try:
            zval = float(m.group(2))
        except ValueError:
            continue
        p_rep = _p_float(m.group(4))
        stat_op = m.group(1) or "="
        j = _judge_statcheck(
            lambda s: normal_sf(s, two_tailed=True),
            zval,
            stat_op,
            _dec_count(m.group(2)),
            p_rep,
            m.group(3),
            _dec_count(m.group(4)),
            one_tailed_text=one_tailed,
            allow_one_tailed=True,
        )
        hits.append(
            {
                "stat": "z",
                "value": zval,
                "stat_op": stat_op,
                "p_reported": p_rep,
                "p_op": m.group(3),
                "p_computed": normal_sf(zval, two_tailed=True),
                "span": m.group(0),
                **j,
            }
        )

    for m in _RE_R.finditer(normalized):
        try:
            df = int(m.group(1))
            rval = float(m.group(3))
        except ValueError:
            continue
        if df < 1 or abs(rval) > 1.0:
            continue
        p_rep = _p_float(m.group(5))
        stat_op = m.group(2) or "="
        j = _judge_statcheck(
            lambda s, df=df: pearson_r_p_value(min(1.0, abs(s)), float(df)),
            rval,
            stat_op,
            _dec_count(m.group(3)),
            p_rep,
            m.group(4),
            _dec_count(m.group(5)),
            one_tailed_text=one_tailed,
            allow_one_tailed=True,
        )
        hits.append(
            {
                "stat": "r",
                "df": df,
                "n": df + 2,
                "value": rval,
                "stat_op": stat_op,
                "p_reported": p_rep,
                "p_op": m.group(4),
                "p_computed": pearson_r_p_value(rval, float(df)),
                "span": m.group(0),
                **j,
            }
        )

    return hits


__all__ = [
    "_reg_gamma_q",
    "_reg_inc_beta",
    "benford_analyze",
    "chi2_sf",
    "debit_check",
    "extract_statcheck_hits",
    "f_sf",
    "grim_consistent",
    "grimmer_exact_consistent",
    "grimmer_sd_max",
    "grimmer_sd_possible",
    "iqr_outlier_fraction",
    "k_over_n_check",
    "last_digit_counts",
    "last_digit_round_bias",
    "leading_digit",
    "leading_digit_counts",
    "normal_sf",
    "or_ci_check",
    "pearson_r_p_value",
    "recompute_stat",
    "robust_z_scores",
    "t_sf_two_tailed",
    "ulp_rounding_interval",
]
