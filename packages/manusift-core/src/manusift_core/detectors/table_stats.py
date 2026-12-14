"""Statistical detectors for fabricated tabular data (T4-T7).

A surprising number of
data-fabrication cases come
down to the numbers, not the
text. Authors who fabricate
their datasets often:
  * Pick numbers "at random"
    that do not follow Benford's
    law (humans are bad at
    producing truly random
    leading digits).
  * Re-use the same row twice
    instead of producing a new
    one.
  * Generate values that are
    too "clean" (outliers are
    missing because humans
    unconsciously avoid
    ugly extremes).
  * Round to the nearest 0 or 5
    because that is what humans
    do when typing.

This module exposes four
detectors, one per category:

  * ``BenfordDetector`` -- checks
    each numeric column against
    Benford's law using a
    chi-squared goodness-of-fit
    test. A p-value below 0.01
    is a strong signal of
    fabrication.
  * ``DuplicateRowDetector`` --
    flags rows that are
    byte-identical to another
    row in the same table.
  * ``OutlierDetector`` --
    reports the per-column
    Z-score of every value. A
    suspiciously low fraction
    of |Z| > 3 suggests the
    values were generated to
    look "normal".
  * ``RoundBiasDetector`` --
    reports the fraction of
    values ending in 0 or 5.
    Truly random data has
    ~20% of values ending in
    0 or 5; hand-typed data
    often has > 35%.

All four are statistical and
deterministic -- no LLM, no
network. They run in
milliseconds and never modify
the input. The detectors are
plug-and-play: any table
representation that has a
``headers`` attribute and a
``rows`` attribute (list of
list of strings / numbers) can
be analysed.

The four detectors share a
common base class so the
report writer can render them
in a single section. Each
finding's ``severity`` is a
function of how badly the
table violates the expected
distribution; the cutoff
constants are hard-coded but
``MANUSIFT_BENFORD_ALPHA`` and
similar env vars can be added
later.

Borrowed from Benford's law
(1938) and the recent
academic-integrity literature
on fabricated data (Springer
2021, Stats journal).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from decimal import Decimal
from typing import Any

from ..contracts import Finding, ParsedDoc
from ..table_coords import (
    MAX_ALIGNED_PAIRS,
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    make_aligned_pair,
    make_cell_highlight,
)
from .base import DetectorResult


def _format_table_label(
    table: Any, t_index: int, *,
    suffix: str = "",
) -> str:
    """Build a human-friendly table label for a detector finding.

    R-2026-06-19
    (Phase
    C):
    preferred
    label
    is
    ``"Fig {fig_name} in {sheet_name}"``
    (e.g.
    ``"Fig Fig.S1a in Sfig.2"``)
    so the
    user
    can
    see
    *which
    fig* a
    finding
    belongs
    to.
    Falls
    back to
    ``"Table {sheet_name} #{t_index+1}"``
    for
    sheets
    without
    fig
    headers
    (the
    legacy
    case).

    ``suffix``
    is an
    optional
    short
    string
    appended
    after the
    label
    (e.g.
    ``"column 'A'"``)
    so the
    caller
    doesn't
    have to
    worry
    about
    separators.
    """
    fig_name = getattr(table, "fig_name", "") or ""
    sheet_name = getattr(table, "sheet_name", "") or ""
    if fig_name:
        # R-2026-06-19 (Phase C): the
        # detector's fig-boundary
        # regex (in safe_read_b.py)
        # matches ``"Fig.S1a"`` /
        # ``"Table S1"`` /
        # ``"Tab.1"`` /
        # ``"Figure 2"`` / etc.
        # We trust that regex and
        # treat *any* match
        # as already self-
        # descriptive -- the
        # only adjustment we
        # may want is to
        # prefix
        # ``"Fig "`` if the
        # name does NOT start
        # with a fig/table
        # keyword (rare; the
        # detector regex
        # guarantees it
        # does).
        first_word = re.match(
            r"^[A-Za-z]+", fig_name
        )
        if first_word and first_word.group(0).lower() in (
            "fig", "figure", "tab", "table",
        ):
            label = fig_name
        else:
            label = f"Fig {fig_name}"
        if sheet_name:
            label = f"{label} in {sheet_name}"
    else:
        # No fig header -- fall back to "Table {sheet} #{n}".
        if sheet_name:
            label = f"Table {sheet_name} #{t_index + 1}"
        else:
            label = f"Table #{t_index + 1}"
    if suffix:
        return f"{label} {suffix}"
    return label


# ---------- shared helpers ----------

_MAX_SAFE_INT_ABS = 1e18


def _safe_mean_pstdev(values: list[float]) -> tuple[float, float] | None:
    """Compute (mean, population_stdev) over finite floats without Fraction/.numerator.

    Python's ``statistics.pstdev`` converts inputs via exact fractions and raises
    ``AttributeError: 'float' object has no attribute 'numerator'`` on ``NaN``/``inf``
    or overflows on extreme magnitudes. Scaling by ``max_abs`` + ``math.fsum`` stays
    both numerically stable and immune to non-finite / huge-float crashes.
    """
    finite: list[float] = []
    for v in values:
        if isinstance(v, bool):
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(fv):
            finite.append(fv)
    n = len(finite)
    if n < 2:
        return None
    max_abs = max(abs(v) for v in finite)
    if not math.isfinite(max_abs):
        return None
    if max_abs == 0.0:
        return 0.0, 0.0
    scaled = [v / max_abs for v in finite]
    mean_s = math.fsum(scaled) / n
    var_s = math.fsum((x - mean_s) ** 2 for x in scaled) / n
    if not (math.isfinite(mean_s) and math.isfinite(var_s)) or var_s < 0.0:
        return None
    mean = mean_s * max_abs
    stdev = math.sqrt(var_s) * max_abs
    if not (math.isfinite(mean) and math.isfinite(stdev)):
        return None
    return mean, stdev


def _coerce_number(s: Any) -> float | None:
    """Try to interpret ``s`` as a finite float.

    Returns None for blanks, "n/a", non-numeric cells, booleans, or
    non-finite values (``NaN``, ``inf``, ``-inf``, overflowing literals).
    """
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        try:
            val = float(s)
        except (TypeError, ValueError, OverflowError):
            return None
        return val if math.isfinite(val) else None
    if isinstance(s, Decimal):
        if not s.is_finite():
            return None
        try:
            val = float(s)
        except (TypeError, ValueError, OverflowError):
            return None
        return val if math.isfinite(val) else None
    t = str(s).strip()
    if not t:
        return None
    if t.lower() in {"n/a", "na", "null", "none", "-", "nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
        return None
    # Strip thousands separators
    # and currency symbols; we
    # are not a money detector
    # so we just want the
    # number.
    cleaned = (
        t.replace(",", "")
         .replace("$", "")
         .replace("\u20ac", "")
    )
    # Handle scientific notation
    # and trailing percent.
    cleaned = cleaned.rstrip("%")
    try:
        val = float(cleaned)
    except (ValueError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def _safe_tables(
    doc: Any,
    table_ids: list[str] | None = None,
    *,
    include_text_stat: bool = False,
) -> list[Any]:
    """Return ``doc.tables`` if it
    exists, else an empty list.
    Synthetic ``pdf_text_stat`` tables (regex-scraped prose sentences) are
    excluded by default so table-forensics detectors do not false-positive
    on prose statistics.
    """
    tables = list(getattr(doc, "tables", []) or [])
    if not include_text_stat:
        tables = [
            t
            for t in tables
            if str(getattr(t, "source_kind", "") or "") != "pdf_text_stat"
        ]
    if not table_ids:
        return tables
    selected = set(table_ids)
    return [t for t in tables if getattr(t, "table_id", "") in selected]


_AXIS_HEADER_TOKENS = frozenset(
    {
        "time", "day", "days", "hour", "hours", "hr", "hrs",
        "min", "mins", "minute", "minutes", "sec", "secs", "second", "seconds",
        "week", "weeks", "month", "months", "year", "years",
        "id", "idx", "index", "row", "step", "bin", "bins",
        "dose", "visit", "cycle", "trial", "block", "replicate", "rep",
        "n", "sample", "samples", "group", "wavelength",
    }
)


def _is_axis_or_step_column(header: str, values: list[float]) -> bool:
    """True when a column is an axis, time/day/index grid, or small design factor."""
    h_spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", header or "")
    toks = set(re.findall(r"[a-z]+", h_spaced.lower()))
    if toks & _AXIS_HEADER_TOKENS:
        return True
    if re.search(r"(?i)(?:_h|_hr|_d|_s|_ms|_min|_day)$", (header or "").strip()):
        return True
    finite_vals = [
        float(v)
        for v in values
        if not isinstance(v, bool)
        and isinstance(v, (int, float))
        and math.isfinite(v)
    ]
    n = len(finite_vals)
    if n < 3:
        return False
    all_int = all(
        abs(v) <= _MAX_SAFE_INT_ABS and abs(v - round(v)) < 1e-9
        for v in finite_vals
    )
    # Small categorical / experimental-design integer levels (e.g. Day in {1, 3, 7, 14})
    if all_int:
        uniq = {int(round(v)) for v in finite_vals}
        if len(uniq) <= 5 and min(finite_vals) >= 0 and max(finite_vals) <= 100:
            return True
    # Monotonic non-decreasing with constant / near-constant step (time axis, bins)
    if all(finite_vals[i] <= finite_vals[i + 1] + 1e-12 for i in range(n - 1)):
        nz = [
            finite_vals[i + 1] - finite_vals[i]
            for i in range(n - 1)
            if finite_vals[i + 1] > finite_vals[i] + 1e-12
        ]
        if len(nz) >= 2:
            stats_nz = _safe_mean_pstdev(nz)
            if stats_nz is not None:
                m, sd = stats_nz
                if m > 0 and sd / m < 0.05:
                    return True
    # Repeated integer block (e.g. 0,2,4,6 repeated per group)
    if all_int:
        for k in (2, 3, 4, 5, 6):
            if n % k == 0 and (n // k) >= 3:
                chunk = n // k
                first = finite_vals[:chunk]
                if all(finite_vals[i * chunk : (i + 1) * chunk] == first for i in range(1, k)):
                    return True
    return False


def _table_id_of(table: Any) -> str | None:
    tid = str(getattr(table, "table_id", "") or "").strip()
    return tid or None


def _first_numeric_col_idx(row: list[Any]) -> int:
    for idx, cell in enumerate(row):
        if _coerce_number(cell) is not None:
            return idx
    for idx, cell in enumerate(row):
        if str(cell).strip():
            return idx
    return 0


def _leading_digit(val: float) -> int | None:
    av = abs(val)
    if not math.isfinite(av) or av <= 0.0:
        return None
    ch = f"{av:.15e}"[0]
    return int(ch) if "1" <= ch <= "9" else None


def _numeric_columns(
    headers: list[str],
    rows: list[list[str]],
) -> dict[int, list[float]]:
    """For every column index,
    collect the cells that parse
    as a float. Columns that
    have fewer than 2 numeric
    values are dropped -- there
    is no statistical test you
    can run on a single number.

    The result is a dict
    ``{col_index: [v0, v1, ...]}``.
    """
    out: dict[int, list[float]] = {}
    for col in range(len(headers)):
        values: list[float] = []
        for row in rows:
            if col >= len(row):
                continue
            v = _coerce_number(row[col])
            if v is not None:
                values.append(v)
        if len(values) >= 2:
            out[col] = values
    return out


def _indexed_numeric_columns(
    headers: list[str],
    rows: list[list[str]],
) -> dict[int, list[tuple[int, float, str]]]:
    """Like ``_numeric_columns`` but preserves exact 0-based ``row_idx`` and cell text."""
    out: dict[int, list[tuple[int, float, str]]] = {}
    for col in range(len(headers)):
        entries: list[tuple[int, float, str]] = []
        for r_idx, row in enumerate(rows):
            if col >= len(row):
                continue
            raw_cell = row[col]
            v = _coerce_number(raw_cell)
            if v is not None:
                entries.append((r_idx, v, str(raw_cell).strip()))
        if len(entries) >= 2:
            out[col] = entries
    return out


# ---------- 1. Benford's law ----------

_BENFORD_EXPECTED = [
    math.log10(1 + 1 / d) for d in range(1, 10)
]
# = [0.301, 0.176, 0.125, 0.097, 0.079, 0.067,
#    0.058, 0.051, 0.046] (sums to 1.0).


class BenfordDetector:
    """Apply the Benford goodness-
    of-fit test to every numeric
    column. A p-value below
    ``0.01`` triggers a
    ``medium`` finding; below
    ``0.001`` triggers ``high``.

    Domain gating (2026-07):
    skip or downgrade when n is
    small, values span <1 decade,
    or fig/sheet/header looks like
    DLS/NTA/histogram instrument
    bins — common false positives
    in nanotech Source Data.
    """

    name = "table_benford"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        # Lazy import avoids circular import at module load
        # (table_forensics imports helpers from this module).
        from .table_forensics import (
            assess_benford_applicability,
            _cap_severity,
        )

        findings: list[Finding] = []
        for t_index, table in enumerate(_safe_tables(doc)):
            headers = getattr(table, "headers", []) or []
            rows = getattr(table, "rows", []) or []
            fig_name = getattr(table, "fig_name", "") or ""
            sheet_name = getattr(table, "sheet_name", "") or ""
            cols = _indexed_numeric_columns(headers, rows)
            tid = _table_id_of(table)
            for col_idx, entries in cols.items():
                values = [v for _r, v, _t in entries]
                from ..stats_algo import benford_analyze

                analysis = benford_analyze(values, alpha=0.01)
                pvalue = float(analysis.get("pvalue") or 1.0)
                mad = float(analysis.get("mad") or 0.0)
                excess = float(analysis.get("excess_mad") or 0.0)
                conf = str(analysis.get("conformity_mad") or "")
                # Fire on chi2 reject OR Nigrini nonconforming MAD (>0.015)
                mad_bad = mad > 0.015 and excess > 0.004
                if pvalue >= 0.01 and not mad_bad:
                    continue
                observed_list = list(analysis.get("counts") or [0] * 9)
                header = (
                    headers[col_idx]
                    if col_idx < len(headers)
                    else ""
                )
                gate = assess_benford_applicability(
                    n=int(analysis.get("n") or len(values)),
                    values=values,
                    fig_name=fig_name,
                    sheet_name=sheet_name,
                    header=str(header),
                    observed_counts=observed_list,
                    sibling_headers=[str(h) for h in headers],
                )
                if not gate.get("applicable", True):
                    continue
                if pvalue < 0.001 or (mad > 0.02 and excess > 0.008):
                    severity = "high"
                elif pvalue < 0.01 or mad_bad:
                    severity = "medium"
                else:
                    severity = "low"
                severity = _cap_severity(
                    severity, str(gate.get("max_severity") or "high")
                )
                tbl_label = _format_table_label(table, t_index)
                total_obs = sum(observed_list) or 1
                over_digits = sorted(
                    [
                        d
                        for d in range(1, 10)
                        if (observed_list[d - 1] / total_obs) > _BENFORD_EXPECTED[d - 1]
                    ],
                    key=lambda d: (
                        (observed_list[d - 1] / total_obs) - _BENFORD_EXPECTED[d - 1]
                    ),
                    reverse=True,
                )
                target_digits: set[int] = set()
                chosen_count = 0
                for d in over_digits:
                    target_digits.add(d)
                    chosen_count += int(observed_list[d - 1])
                    if chosen_count >= MAX_ANNOTATED_ROWS:
                        break
                matched_benford: list[tuple[int, str, int]] = []
                for r_idx, v, raw_txt in entries:
                    ld = _leading_digit(v)
                    if ld is not None and (not target_digits or ld in target_digits):
                        matched_benford.append((r_idx, raw_txt, ld))
                row_indices = [r for r, _t, _d in matched_benford[:MAX_ANNOTATED_ROWS]]
                cell_highlights = [
                    make_cell_highlight(
                        table=table,
                        table_id=tid,
                        row_idx=r,
                        col_idx=col_idx,
                        role="anomaly",
                        value=raw_txt,
                        note=f"illustrative: leading digit {ld}",
                    )
                    for r, raw_txt, ld in matched_benford[:MAX_CELL_HIGHLIGHTS]
                ]
                benford_ev = {
                    "n": analysis.get("n"),
                    "chi2": analysis.get("chi2"),
                    "pvalue": pvalue,
                    "mad": mad,
                    "excess_mad": excess,
                    "conformity_mad": conf,
                    "method": "chi2+mad",
                    "source": (
                        "Brown–style first-digit + Nigrini MAD "
                        "/ Barney Excess MAD (open-source "
                        "benfordslaw-compatible)"
                    ),
                    "expected": [
                        round(x, 4)
                        for x in _BENFORD_EXPECTED
                    ],
                    "observed": observed_list,
                    "applicability": gate,
                    "algo_flags": analysis.get("flags") or [],
                }
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=severity,
                        title=(
                            f"{tbl_label} column "
                            f"'{headers[col_idx]}' violates "
                            f"Benford's law"
                        ),
                        location=(
                            f"{tbl_label}, column "
                            f"{col_idx} ('{headers[col_idx]}')"
                        ),
                        evidence=json.dumps(benford_ev),
                        raw={
                            "check": "table_benford",
                            "left_table": tbl_label,
                            "left_table_id": tid,
                            "left_column": str(header),
                            "left_col_idx": col_idx,
                            "row_indices": row_indices,
                            "first_row_idx": row_indices[0] if row_indices else None,
                            "total_matched_rows": len(matched_benford),
                            "cell_highlights": cell_highlights,
                            "n": int(analysis.get("n") or len(values)),
                            "p_raw": pvalue,
                            "chi2": float(analysis.get("chi2") or 0.0),
                            "mad": mad,
                            "excess_mad": excess,
                        },
                    )
                )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


def _chi2_sf(x: float, k: int) -> float:
    """Survival function P(chi2_k > x).

    Delegates to ``_chi2_sf_exact`` (correct upper-tail
    implementation using series + Lentz CF).  The previous
    inline series returned the *lower* tail CDF with the
    wrong argument (x instead of x/2), inverting p-values.
    Kept as a thin alias so legacy callers (_benford_chi2)
    remain source-compatible."""
    return _chi2_sf_exact(x, k)


# ---------- shared tail probabilities / multiple testing ----------

def _binom_tail(k: int, n: int, p: float) -> float:
    """Upper tail ``P(X >= k)`` for ``X ~ Binomial(n, p)``.

    Pure-Python (log-PMF + upward recurrence) so the detectors stay
    scipy-free like ``manusift.stats_algo``. Callers gate on effect
    size first, so ``k`` is always well above ``n * p`` and the
    recurrence converges in a handful of terms.
    """
    if k <= 0:
        return 1.0
    if not math.isfinite(p) or k > n or p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    try:
        log_pmf = (
            math.lgamma(n + 1)
            - math.lgamma(k + 1)
            - math.lgamma(n - k + 1)
            + k * math.log(p)
            + (n - k) * math.log1p(-p)
        )
        pmf = math.exp(log_pmf)
    except (ValueError, OverflowError):
        return 0.0
    total = pmf
    x = k
    while x < n:
        nxt = pmf * (n - x) / (x + 1) * p / (1.0 - p)
        total += nxt
        # Terms grow until the mode; only stop once they shrink again.
        if nxt < pmf and nxt < 1e-14 * max(total, 1e-300):
            break
        pmf = nxt
        x += 1
    return min(1.0, total)


def _poisson_tail(k: int, lam: float) -> float:
    """Upper tail ``P(X >= k)`` for ``X ~ Poisson(lam)``."""
    if k <= 0:
        return 1.0
    if not math.isfinite(lam) or lam <= 0.0:
        return 0.0
    try:
        pmf = math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))
    except (ValueError, OverflowError):
        return 0.0
    total = pmf
    x = k
    while x < k + 100000:
        nxt = pmf * lam / (x + 1)
        total += nxt
        if nxt < pmf and nxt < 1e-14 * max(total, 1e-300):
            break
        pmf = nxt
        x += 1
    return min(1.0, total)


def _bh_adjust(pvals: list[float]) -> list[float]:
    """Benjamini-Hochberg adjusted p-values (same order as input).

    Every per-column digit/duplicate test in this module is corrected
    against the family of all tests run on the same table -- without
    this, screening dozens of columns would false-positive by
    construction.
    """
    clean = [
        p if (isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(p)) else 1.0
        for p in pvals
    ]
    m = len(clean)
    order = sorted(range(m), key=lambda i: clean[i])
    qvals = [1.0] * m
    prev = 1.0
    for rank_from_end, i in enumerate(reversed(order)):
        rank = m - rank_from_end
        prev = min(prev, clean[i] * m / rank)
        qvals[i] = min(1.0, prev)
    return qvals


def _severity_for_q(q: float) -> str | None:
    """Severity discipline (2026-07 research review):

    * corrected p < 0.001 -> ``high``
    * corrected p < 0.01  -> ``medium``
    * corrected p < 0.05  -> ``low`` (screening hint)
    * otherwise           -> no finding

    A single weak signal must never be reported as ``high``.
    """
    if q < 0.001:
        return "high"
    if q < 0.01:
        return "medium"
    if q < 0.05:
        return "low"
    return None


def _chi2_sf_exact(x: float, df: int) -> float:
    """Survival function of the chi-squared distribution with ``df``
    degrees of freedom.

    Regularized upper incomplete gamma ``Q(df/2, x/2)``: series
    expansion below the mode, Lentz continued fraction above it
    (Numerical Recipes ``gammq``). Unlike the older ``_chi2_sf``
    above (kept for the legacy ``_benford_chi2`` helper), this is a
    true upper tail for all x, which the terminal-digit uniformity
    test needs for mid-range chi2 values.
    """
    if not math.isfinite(x):
        return 0.0 if (math.isinf(x) and x > 0) else 1.0
    if x <= 0:
        return 1.0
    a = df / 2.0
    z = x / 2.0
    if z < a + 1.0:
        term = 1.0 / a
        total = term
        for n in range(1, 1000):
            term *= z / (a + n)
            total += term
            if abs(term) < 1e-14 * abs(total):
                break
        try:
            p = math.exp(-z + a * math.log(z) - math.lgamma(a)) * total
        except (ValueError, OverflowError):
            return 0.0
        return max(0.0, min(1.0, 1.0 - p))
    tiny = 1e-300
    b = z + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    try:
        q = math.exp(-z + a * math.log(z) - math.lgamma(a)) * h
    except (ValueError, OverflowError):
        return 0.0
    return max(0.0, min(1.0, q))


# ---------- 2. Duplicate-row detection ----------

def _row_key_exact(row: list[Any]) -> tuple[str, ...]:
    return tuple(str(c).strip() for c in row)


def _row_key_numeric(row: list[Any]) -> tuple[str, ...] | None:
    """Normalize a row to its signed numeric tokens (order-preserving).

    Requires >= 3 numeric tokens (or >= 2 decimal tokens) to avoid count-table
    collisions, and preserves minus signs so -1.5 != +1.5.
    """
    nums: list[str] = []
    for c in row:
        s = str(c).strip().replace("−", "-")
        if not s or s.upper() in {"ND", "N/A", "NA", "-", "–", "—"}:
            continue
        for m in re.findall(r"-?\d+(?:\.\d+)?", s):
            nums.append(m)
    dec_count = sum(1 for tok in nums if "." in tok)
    if len(nums) < 3 and dec_count < 2:
        return None
    return tuple(nums)


class DuplicateRowDetector:
    """Find rows that are byte-identical or numerically identical
    to another row in the same table. Also scans the PDF text
    layer for repeated multi-number lines (table-like dups when
    formal extraction failed)."""

    name = "table_duplicate_row"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        for t_index, table in enumerate(_safe_tables(doc)):
            rows = getattr(table, "rows", []) or []
            if not rows:
                continue
            # Exact string rows + numeric near-dups with exact 0-based row indices.
            exact_rows_by_key: dict[tuple[str, ...], list[int]] = {}
            num_rows_by_key: dict[tuple[str, ...], list[int]] = {}
            for r_idx, row in enumerate(rows):
                ek = _row_key_exact(row)
                exact_rows_by_key.setdefault(ek, []).append(r_idx)
                nk = _row_key_numeric(row)
                if nk is not None:
                    num_rows_by_key.setdefault(nk, []).append(r_idx)
            dup_groups = [
                (row, len(r_idxs))
                for row, r_idxs in exact_rows_by_key.items()
                if len(r_idxs) > 1 and any(row)
            ]
            num_dups = [
                (row, len(r_idxs))
                for row, r_idxs in num_rows_by_key.items()
                if len(r_idxs) > 1
            ]
            if not dup_groups and not num_dups:
                continue
            severity = (
                "high"
                if any(n >= 3 for _, n in dup_groups)
                or any(n >= 3 for _, n in num_dups)
                else "medium"
            )
            tbl_label = _format_table_label(table, t_index)
            tid = _table_id_of(table)
            total_groups = len(dup_groups) + len(num_dups)
            all_dup_row_set: set[int] = set()
            for ek, _n in dup_groups:
                for r_i in exact_rows_by_key[ek]:
                    all_dup_row_set.add(r_i)
            for nk, _n in num_dups:
                for r_i in num_rows_by_key[nk]:
                    all_dup_row_set.add(r_i)
            all_dup_rows = sorted(all_dup_row_set)
            row_indices = all_dup_rows[:MAX_ANNOTATED_ROWS]
            aligned_pairs: list[dict[str, Any]] = []
            seen_pair_keys: set[tuple[int, int]] = set()
            for ek, _n in dup_groups:
                if len(aligned_pairs) >= MAX_ALIGNED_PAIRS:
                    break
                r_list = exact_rows_by_key[ek]
                r0 = r_list[0]
                c0 = _first_numeric_col_idx(rows[r0])
                for r_dup in r_list[1:]:
                    if len(aligned_pairs) >= MAX_ALIGNED_PAIRS:
                        break
                    pk = (r0, r_dup)
                    if pk in seen_pair_keys:
                        continue
                    seen_pair_keys.add(pk)
                    c_dup = _first_numeric_col_idx(rows[r_dup])
                    aligned_pairs.append(
                        make_aligned_pair(
                            left_table=table,
                            right_table=table,
                            left_row_idx=r0,
                            right_row_idx=r_dup,
                            left_col_idx=c0,
                            right_col_idx=c_dup,
                            relation_note="exact duplicate row",
                        )
                    )
            for nk, _n in num_dups:
                if len(aligned_pairs) >= MAX_ALIGNED_PAIRS:
                    break
                r_list = num_rows_by_key[nk]
                r0 = r_list[0]
                c0 = _first_numeric_col_idx(rows[r0])
                for r_dup in r_list[1:]:
                    if len(aligned_pairs) >= MAX_ALIGNED_PAIRS:
                        break
                    pk = (r0, r_dup)
                    if pk in seen_pair_keys:
                        continue
                    seen_pair_keys.add(pk)
                    c_dup = _first_numeric_col_idx(rows[r_dup])
                    aligned_pairs.append(
                        make_aligned_pair(
                            left_table=table,
                            right_table=table,
                            left_row_idx=r0,
                            right_row_idx=r_dup,
                            left_col_idx=c0,
                            right_col_idx=c_dup,
                            relation_note="numeric duplicate row",
                        )
                    )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=severity,
                    title=(
                        f"{tbl_label} has "
                        f"{total_groups} duplicate "
                        f"row group(s)"
                    ),
                    location=tbl_label,
                    evidence=json.dumps(
                        {
                            "duplicate_groups": [
                                {
                                    "row": list(row),
                                    "occurrences": n,
                                }
                                for row, n in dup_groups
                            ],
                            "numeric_duplicate_groups": [
                                {
                                    "numbers": list(row),
                                    "occurrences": n,
                                }
                                for row, n in num_dups
                            ],
                        }
                    ),
                    raw={
                        "check": "duplicate_row",
                        "left_table": tbl_label,
                        "left_table_id": tid,
                        "row_indices": row_indices,
                        "first_row_idx": row_indices[0] if row_indices else None,
                        "total_matched_rows": len(all_dup_rows),
                        "aligned_pairs": aligned_pairs,
                        "cell_highlights": [],
                        "n": total_groups,
                        "exact_duplicate_groups": len(dup_groups),
                        "numeric_duplicate_groups": len(num_dups),
                    },
                )
            )
        # Text-layer fallback: repeated multi-number lines that look
        # like table body rows (when formal tables were empty).
        if not findings:
            findings.extend(_text_layer_duplicate_rows(doc))
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


def _text_layer_duplicate_rows(doc: ParsedDoc) -> list[Finding]:
    """Scan text blocks for repeated numeric-heavy lines."""
    lines: list[str] = []
    for b in getattr(doc, "text_blocks", None) or []:
        t = getattr(b, "text", "") or ""
        for ln in t.splitlines():
            s = re.sub(r"\s+", " ", ln).strip()
            if len(s) < 12:
                continue
            # Skip journal footers / running headers.
            if re.search(
                r"(?i)frontiers in|volume \d|article \d{3,}|doi:|"
                r"january|february|march|april|may|june|july|"
                r"august|september|october|november|december|"
                r"www\.frontiersin",
                s,
            ):
                continue
            nums = re.findall(r"-?\d+(?:\.\d+)?", s.replace("−", "-"))
            if len(nums) < 3:
                continue
            lines.append(s)
    if not lines:
        return []
    counts = Counter(lines)
    dups = [(ln, n) for ln, n in counts.items() if n > 1]
    if not dups:
        # Also: same numeric signature, different labels.
        sig_counts: Counter[tuple[str, ...]] = Counter()
        sig_examples: dict[tuple[str, ...], str] = {}
        for ln in lines:
            sig = tuple(re.findall(r"-?\d+(?:\.\d+)?", ln.replace("−", "-")))
            if len(sig) >= 3:
                sig_counts[sig] += 1
                sig_examples.setdefault(sig, ln)
        dups = [
            (sig_examples[sig], n)
            for sig, n in sig_counts.items()
            if n > 1
        ]
    if not dups:
        return []
    return [
        Finding.make(
            trace_id=doc.trace_id,
            detector="table_duplicate_row",
            severity="medium",
            title=(
                f"Text layer has {len(dups)} repeated multi-number "
                f"row(s) (table-like duplicate signal)"
            ),
            location="text",
            evidence=json.dumps(
                {
                    "duplicate_groups": [
                        {"row": [ln], "occurrences": n}
                        for ln, n in dups[:10]
                    ],
                    "source": "text_layer",
                }
            ),
            raw={
                "check": "duplicate_row_text_layer",
                "n": len(dups),
                "source": "text_layer",
            },
        )
    ]


# ---------- 3. Outlier detection ----------

class OutlierDetector:
    """Detect "too clean" numeric columns (fabrication / over-smoothing).

    Combines classical z-score tails with robust MAD z-scores and IQR
    fences (PyOD-style robust anomaly features, without sklearn).
    """

    name = "table_outlier"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        from ..stats_algo import iqr_outlier_fraction, robust_z_scores

        findings: list[Finding] = []
        for t_index, table in enumerate(_safe_tables(doc)):
            headers = getattr(table, "headers", []) or []
            rows = getattr(table, "rows", []) or []
            cols = _indexed_numeric_columns(headers, rows)
            tid = _table_id_of(table)
            for col_idx, raw_entries in cols.items():
                entries = [
                    (r_idx, v, raw_txt)
                    for r_idx, v, raw_txt in raw_entries
                    if math.isfinite(v)
                ]
                values = [v for _r, v, _t in entries]
                n_val = len(values)
                # Under N(0,1), P(no |Z|>3) = (1-0.0027)^n is 87% at n=50;
                # require n >= 400 AND calibrated tail-order-statistic + kurtosis test.
                if n_val < 400:
                    continue
                header = headers[col_idx] if col_idx < len(headers) else f"col_{col_idx + 1}"
                if _is_axis_or_step_column(str(header), values):
                    continue
                mean_sd = _safe_mean_pstdev(values)
                if mean_sd is None:
                    continue
                mean, stdev = mean_sd
                if not math.isfinite(stdev) or stdev <= 1e-12:
                    continue
                z = [(v - mean) / stdev for v in values]
                if not all(math.isfinite(x) for x in z):
                    continue
                extreme = sum(1 for x in z if abs(x) > 3.0)
                ratio = extreme / n_val
                if extreme > 0:
                    continue
                max_z = max(abs(x) for x in z)
                rz = robust_z_scores(values)
                extreme_mad = sum(1 for x in rz if math.isfinite(x) and abs(x) > 3.5)
                mad_ratio = extreme_mad / n_val
                iqr_info = iqr_outlier_fraction(values)
                # Tail order-statistic p-value under i.i.d. Normal:
                # P(max_i |Z_i| <= max_z) = erf(max_z / sqrt(2))^n
                p_tail = math.erf(max_z / math.sqrt(2.0)) ** n_val
                # Sample excess kurtosis (strongly negative when tails are truncated)
                m4 = math.fsum(x ** 4 for x in z) / n_val
                excess_kurtosis = m4 - 3.0
                if not (math.isfinite(p_tail) and math.isfinite(excess_kurtosis)):
                    continue
                too_clean = (
                    extreme == 0
                    and mad_ratio <= 0.001
                    and p_tail < 0.005
                    and excess_kurtosis < -0.8
                )
                if not too_clean:
                    continue
                tbl_label = _format_table_label(table, t_index)
                scored_cells: list[tuple[int, int, str, float, float | None]] = []
                for idx_i, (r_idx, _v, raw_txt) in enumerate(entries):
                    zi = z[idx_i]
                    mzi = rz[idx_i] if idx_i < len(rz) and math.isfinite(rz[idx_i]) else None
                    is_mad_ext = 1 if (mzi is not None and abs(mzi) > 3.5) else 0
                    scored_cells.append((is_mad_ext, r_idx, raw_txt, zi, mzi))
                scored_cells.sort(
                    key=lambda item: (-item[0], -abs(item[3]), item[1])
                )
                row_indices = [item[1] for item in scored_cells[:MAX_ANNOTATED_ROWS]]
                cell_highlights = [
                    make_cell_highlight(
                        table=table,
                        table_id=tid,
                        row_idx=r_idx,
                        col_idx=col_idx,
                        role="anomaly",
                        value=raw_txt,
                        note=(
                            f"illustrative: mad_z={mzi:.2f}"
                            if is_mad_ext and mzi is not None
                            else f"illustrative: z={zi:.2f}"
                        ),
                    )
                    for is_mad_ext, r_idx, raw_txt, zi, mzi in scored_cells[
                        :MAX_CELL_HIGHLIGHTS
                    ]
                ]
                out_ev = {
                    "n": n_val,
                    "mean": mean,
                    "stdev": stdev,
                    "max_abs_z": round(max_z, 4),
                    "p_tail_order": p_tail,
                    "excess_kurtosis": round(excess_kurtosis, 4),
                    "extreme_count": extreme,
                    "extreme_ratio": ratio,
                    "mad_extreme_count": extreme_mad,
                    "mad_extreme_ratio": mad_ratio,
                    "iqr": iqr_info,
                    "method": "tail_order_stat+kurtosis+mad",
                }
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="low",
                        title=(
                            f"{tbl_label} column "
                            f"'{header}' has "
                            f"suspiciously truncated tails"
                        ),
                        location=(
                            f"{tbl_label}, column "
                            f"{col_idx} ('{header}')"
                        ),
                        evidence=json.dumps(out_ev),
                        raw={
                            "check": "table_outlier",
                            "left_table": tbl_label,
                            "left_table_id": tid,
                            "left_column": str(header),
                            "left_col_idx": col_idx,
                            "row_indices": row_indices,
                            "first_row_idx": row_indices[0] if row_indices else None,
                            "total_matched_rows": n_val,
                            "cell_highlights": cell_highlights,
                            "n": n_val,
                            "p_raw": p_tail,
                            "max_abs_z": round(max_z, 4),
                            "excess_kurtosis": round(excess_kurtosis, 4),
                        },
                    )
                )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )


# ---------- 4. Round-number bias ----------

# Thresholds for the hypothesis-tested terminal-digit checks.
# References: Al-Marzouki et al. 2005 (BMJ), Beber & Scacco 2012,
# Preece 1981 -- last digits of honestly reported measurements are
# ~uniform over 0-9, so each digit is expected at 10%, 0/5 together
# at 20%, and any specific two-digit terminal pair at 1%.
_TERMINAL_DIGIT_MIN_N = 30
_TERMINAL_UNIFORM_EFFECT = 1.5  # max digit count >= 1.5x uniform expectation
_TERMINAL_FIVE_MIN_FRAC = 0.15  # effect gate before testing digit 5 vs 10%
_TERMINAL_ROUND_MIN_FRAC = 0.30  # effect gate before testing {0,5} vs 20%
_TERMINAL_PAIR_MIN_COUNT = 5
_TERMINAL_PAIR_EFFECT = 3.0  # top pair count >= 3x the 1% expectation
_TERMINAL_PAIR_BONFERRONI = 100  # selecting the max of 100 pairs


def _indexed_numeric_text_columns(
    headers: list[str],
    rows: list[list[str]],
) -> dict[int, list[tuple[int, str]]]:
    """Like ``_numeric_text_columns`` but preserves exact 0-based ``row_idx``."""
    out: dict[int, list[tuple[int, str]]] = {}
    for col in range(len(headers)):
        entries: list[tuple[int, str]] = []
        for r_idx, row in enumerate(rows):
            if col >= len(row):
                continue
            raw_cell = row[col]
            val = _coerce_number(raw_cell)
            if val is not None and math.isfinite(val) and abs(val) <= _MAX_SAFE_INT_ABS:
                text = str(raw_cell).strip()
                if text:
                    entries.append((r_idx, text))
        if len(entries) >= 2:
            out[col] = entries
    return out


def _numeric_text_columns(
    headers: list[str],
    rows: list[list[str]],
) -> dict[int, list[str]]:
    """Like ``_numeric_columns`` but keeps the raw cell *strings*.

    Terminal-digit and precision analysis must work on the reported
    text, not on parsed floats: parsing collapses trailing zeros
    (``"1.50"`` -> ``1.5``) and destroys the very signal under test.
    """
    return {
        col: [t for _r, t in entries]
        for col, entries in _indexed_numeric_text_columns(headers, rows).items()
    }


def _last_digit_of_text(text: str) -> str | None:
    """Last digit character of a numeric cell string."""
    for char in reversed(text.strip()):
        if char.isdigit():
            return char
    return None


def _fraction_of_text(text: str) -> str:
    """Fraction digits of a plain decimal cell string (``""`` if none).

    Scientific-notation cells are excluded (their mantissa digits are
    not the reported terminal digits)."""
    t = text.strip().lstrip("+-").rstrip("%")
    if "e" in t.lower() or "." not in t:
        return ""
    frac = t.split(".", 1)[1]
    return frac if frac.isdigit() else ""


def _has_excel_stripped_zeros(texts: list[str], source_kind: str) -> bool:
    """True when decimal Excel floats lost trailing '0' under General format."""
    if source_kind != "xlsx":
        return False
    dec_texts = [t for t in texts if "." in t and "e" not in t.lower()]
    if len(dec_texts) < max(10, int(0.4 * len(texts))):
        return False
    # If zero decimal cells end in '0', Excel str(float) stripped trailing zeros.
    return all(_last_digit_of_text(t) != "0" for t in dec_texts)


def _terminal_digit_tests(
    texts: list[str],
    *,
    source_kind: str = "",
) -> list[dict[str, Any]]:
    """Run the terminal-digit hypothesis tests on one scope of cells.

    Returns a list of test records ``{"check", "p", "detail"}``;
    tests whose effect-size gate fails are skipped entirely (this
    keeps large-n instrument columns from going "significant" on
    trivial deviations). P-values are *raw*: the caller BH-corrects
    them across the table family.
    """
    records: list[dict[str, Any]] = []
    digit_counts: Counter[str] = Counter()
    for text in texts:
        digit = _last_digit_of_text(text)
        if digit is not None:
            digit_counts[digit] += 1
    n_digits = sum(digit_counts.values())
    stripped_zeros = _has_excel_stripped_zeros(texts, source_kind)
    if n_digits >= _TERMINAL_DIGIT_MIN_N:
        if stripped_zeros:
            # Test uniformity strictly over non-zero digits 1..9 (df=8)
            nz_counts = {str(d): digit_counts.get(str(d), 0) for d in range(1, 10)}
            n_nz = sum(nz_counts.values())
            if n_nz >= _TERMINAL_DIGIT_MIN_N:
                exp_nz = n_nz / 9.0
                top_digit, top_count = max(nz_counts.items(), key=lambda kv: kv[1])
                if top_count >= _TERMINAL_UNIFORM_EFFECT * exp_nz:
                    chi2 = sum(
                        (nz_counts[str(d)] - exp_nz) ** 2 / exp_nz
                        for d in range(1, 10)
                    )
                    records.append(
                        {
                            "check": "terminal_digit_uniformity",
                            "p": _chi2_sf_exact(chi2, 8),
                            "detail": {
                                "n": n_nz,
                                "chi2": round(chi2, 4),
                                "top_digit": [top_digit, top_count],
                                "digits_tested": "1..9",
                                "counts": nz_counts,
                            },
                        }
                    )
                five = nz_counts.get("5", 0)
                if five / n_nz >= 0.17:
                    records.append(
                        {
                            "check": "terminal_digit_five_bias",
                            "p": _binom_tail(five, n_nz, 1.0 / 9.0),
                            "detail": {
                                "n": n_nz,
                                "digit": "5",
                                "count": five,
                                "fraction": round(five / n_nz, 4),
                                "expected_fraction": round(1.0 / 9.0, 4),
                            },
                        }
                    )
        else:
            exp = n_digits / 10.0
            top_digit, top_count = digit_counts.most_common(1)[0]
            if top_count >= _TERMINAL_UNIFORM_EFFECT * exp:
                chi2 = sum(
                    (digit_counts.get(str(d), 0) - exp) ** 2 / exp
                    for d in range(10)
                )
                records.append(
                    {
                        "check": "terminal_digit_uniformity",
                        "p": _chi2_sf_exact(chi2, 9),
                        "detail": {
                            "n": n_digits,
                            "chi2": round(chi2, 4),
                            "top_digit": [top_digit, top_count],
                            "counts": {
                                str(d): digit_counts.get(str(d), 0)
                                for d in range(10)
                            },
                        },
                    }
                )
            five = digit_counts.get("5", 0)
            if five / n_digits >= _TERMINAL_FIVE_MIN_FRAC:
                records.append(
                    {
                        "check": "terminal_digit_five_bias",
                        "p": _binom_tail(five, n_digits, 0.1),
                        "detail": {
                            "n": n_digits,
                            "digit": "5",
                            "count": five,
                            "fraction": round(five / n_digits, 4),
                            "expected_fraction": 0.1,
                        },
                    }
                )
        round_ = digit_counts.get("0", 0) + digit_counts.get("5", 0)
        if round_ / n_digits >= _TERMINAL_ROUND_MIN_FRAC:
            records.append(
                {
                    "check": "terminal_digit_round_bias",
                    "p": _binom_tail(round_, n_digits, 0.2),
                    "detail": {
                        "n": n_digits,
                        "digits": ["0", "5"],
                        "count": round_,
                        "fraction": round(round_ / n_digits, 4),
                        "expected_fraction": 0.2,
                    },
                }
            )
    # Last-two-decimal-digit pair concentration (Beber & Scacco
    # style): test the single most frequent pair against its 1%
    # null with a Bonferroni x100 for max-selection. We deliberately
    # do NOT chi-square over all 100 pairs -- power is far too low.
    pair_counts: Counter[str] = Counter()
    for text in texts:
        frac = _fraction_of_text(text)
        if len(frac) >= 2:
            pair_counts[frac[-2:]] += 1
    m = sum(pair_counts.values())
    if m >= _TERMINAL_DIGIT_MIN_N and pair_counts:
        pair, k = pair_counts.most_common(1)[0]
        if k >= _TERMINAL_PAIR_MIN_COUNT and k >= _TERMINAL_PAIR_EFFECT * m / 100.0:
            p = _binom_tail(k, m, 0.01) * _TERMINAL_PAIR_BONFERRONI
            records.append(
                {
                    "check": "terminal_digit_pair_binomial",
                    "p": min(1.0, p),
                    "detail": {
                        "n": m,
                        "pair": pair,
                        "count": k,
                        "expected_fraction": 0.01,
                        "bonferroni_pairs": _TERMINAL_PAIR_BONFERRONI,
                    },
                }
            )
    return records


class RoundBiasDetector:
    """Last-digit forensic bias (0/5 over-representation).

    Two layers:

    * Hypothesis-tested terminal-digit checks (2026-07): per column
      and pooled per table -- last-digit uniformity (chi2, 9 df),
      digit-5 bias and 0/5 bias (binomial vs 0.1 / 0.2), and most-
      frequent last-two-decimal-digit pair (binomial vs 0.01,
      Bonferroni x100). All p-values in a table are BH-corrected as
      one family; severity follows the corrected p (``<0.001`` high,
      ``<0.01`` medium, ``<0.05`` low). Requires n>=30 per scope.
    * Legacy ratio heuristic via
      :func:`manusift.stats_algo.last_digit_round_bias`, kept for
      small columns (n 10-29) where the chi-square/binomial tests
      are underpowered. Columns already flagged by the statistical
      layer are not double-reported.
    """

    name = "table_round_bias"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        from ..stats_algo import last_digit_round_bias

        findings: list[Finding] = []
        for t_index, table in enumerate(_safe_tables(doc)):
            headers = getattr(table, "headers", []) or []
            rows = getattr(table, "rows", []) or []
            source_kind = str(getattr(table, "source_kind", "") or "")
            label = _format_table_label(table, t_index)
            tid = _table_id_of(table)
            indexed_text_cols = _indexed_numeric_text_columns(headers, rows)
            text_cols = {
                c: [t for _r, t in entries]
                for c, entries in indexed_text_cols.items()
            }
            cols = _numeric_columns(headers, rows)
            # Exclude axis/time/day/integer-step columns from both layers
            axis_cols = {
                col_idx
                for col_idx, values in cols.items()
                if _is_axis_or_step_column(
                    str(headers[col_idx] if col_idx < len(headers) else ""),
                    values,
                )
            }
            filtered_text_cols = {
                c: ts for c, ts in text_cols.items() if c not in axis_cols
            }
            filtered_indexed_text_cols = {
                c: entries for c, entries in indexed_text_cols.items() if c not in axis_cols
            }
            covered = self._statistical_findings(
                doc,
                table,
                t_index,
                label,
                headers,
                filtered_text_cols,
                findings,
                source_kind=source_kind,
                indexed_text_cols=filtered_indexed_text_cols,
            )
            # Legacy heuristic strictly restricted to 10 <= n < _TERMINAL_DIGIT_MIN_N
            # (never re-test n >= 30 columns that were non-significant under BH!).
            for col_idx, values in cols.items():
                if (
                    col_idx in axis_cols
                    or col_idx in covered
                    or not (10 <= len(values) < _TERMINAL_DIGIT_MIN_N)
                ):
                    continue
                safe_values = [
                    v for v in values if math.isfinite(v) and abs(v) <= _MAX_SAFE_INT_ABS
                ]
                if not (10 <= len(safe_values) < _TERMINAL_DIGIT_MIN_N):
                    continue
                header = headers[col_idx] if col_idx < len(headers) else f"col_{col_idx + 1}"
                texts = text_cols.get(col_idx, [])
                stripped_zeros = _has_excel_stripped_zeros(texts, source_kind)
                analysis = last_digit_round_bias(safe_values)
                ratio = float(analysis.get("round_ratio") or 0.0)
                flags = list(analysis.get("flags") or [])
                p_val = float(analysis.get("pvalue") or 1.0)
                if stripped_zeros:
                    # Only flag genuine 0/5 dominance when trailing zeros were stripped
                    if ratio <= 0.45:
                        continue
                    flags = ["last_digit_round_bias"]
                elif ratio <= 0.35 and "last_digit_nonuniform" not in flags:
                    continue
                severity = "high" if ratio > 0.6 else "medium"
                if ratio <= 0.35 and "last_digit_nonuniform" in flags:
                    severity = "low"
                col_entries = indexed_text_cols.get(col_idx, [])
                if ratio > 0.35 or "last_digit_round_bias" in flags:
                    leg_matched = [
                        (r_idx, txt)
                        for r_idx, txt in col_entries
                        if _last_digit_of_text(txt) in ("0", "5")
                    ]
                    leg_note = "ends in 0/5"
                else:
                    counts_map = analysis.get("counts") or {}
                    top_d = (
                        str(max(counts_map.items(), key=lambda kv: kv[1])[0])
                        if isinstance(counts_map, dict) and counts_map
                        else None
                    )
                    leg_matched = (
                        [
                            (r_idx, txt)
                            for r_idx, txt in col_entries
                            if _last_digit_of_text(txt) == top_d
                        ]
                        if top_d is not None
                        else []
                    )
                    leg_note = f"modal last digit {top_d}" if top_d is not None else "modal last digit"
                if not leg_matched:
                    leg_matched = list(col_entries)
                row_indices = [r for r, _t in leg_matched[:MAX_ANNOTATED_ROWS]]
                cell_highlights = [
                    make_cell_highlight(
                        table=table,
                        table_id=tid,
                        row_idx=r,
                        col_idx=col_idx,
                        role="anomaly",
                        value=txt,
                        note=leg_note,
                    )
                    for r, txt in leg_matched[:MAX_CELL_HIGHLIGHTS]
                ]
                ev_payload = {
                    "n": analysis.get("n"),
                    "round_ratio": ratio,
                    "last_digit_counts": analysis.get("counts"),
                    "last_digit_chi2": analysis.get("chi2"),
                    "last_digit_pvalue": p_val,
                    "flags": flags,
                    "method": "last_digit_forensics",
                }
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=severity,
                        title=(
                            f"{label} column "
                            f"'{header}' shows "
                            f"round-number / last-digit bias"
                        ),
                        location=(
                            f"{label}, column "
                            f"{col_idx} ('{header}')"
                        ),
                        evidence=json.dumps(ev_payload),
                        raw={
                            "check": "round_bias_legacy",
                            "left_table": label,
                            "left_table_id": tid,
                            "left_column": str(header),
                            "left_col_idx": col_idx,
                            "row_indices": row_indices,
                            "first_row_idx": row_indices[0] if row_indices else None,
                            "total_matched_rows": len(leg_matched),
                            "cell_highlights": cell_highlights,
                            "n": int(analysis.get("n") or len(values)),
                            "round_ratio": ratio,
                            "p_raw": p_val,
                        },
                    )
                )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )

    def _statistical_findings(
        self,
        doc: ParsedDoc,
        table: Any,
        t_index: int,
        label: str,
        headers: list[str],
        text_cols: dict[int, list[str]],
        findings: list[Finding],
        *,
        source_kind: str = "",
        indexed_text_cols: dict[int, list[tuple[int, str]]] | None = None,
    ) -> set[int]:
        """Run the BH-corrected terminal-digit tests for one table.

        Returns the set of ALL column indices tested by the BH layer
        (i.e. every column with ``n >= _TERMINAL_DIGIT_MIN_N``), whether
        or not it passed BH, so non-significant columns never leak into
        the uncorrected legacy fallback.
        """
        records: list[dict[str, Any]] = []
        covered: set[int] = set()
        for col_idx, texts in sorted(text_cols.items()):
            if len(texts) < _TERMINAL_DIGIT_MIN_N:
                continue
            covered.add(col_idx)
            for rec in _terminal_digit_tests(texts, source_kind=source_kind):
                rec["scope"] = ("column", col_idx)
                records.append(rec)
        if len(text_cols) >= 2:
            pooled = [t for texts in text_cols.values() for t in texts]
            if len(pooled) >= _TERMINAL_DIGIT_MIN_N:
                for rec in _terminal_digit_tests(pooled, source_kind=source_kind):
                    rec["scope"] = ("table", None)
                    records.append(rec)
        if not records:
            return covered
        qvals = _bh_adjust([float(rec["p"]) for rec in records])
        for rec, q in zip(records, qvals):
            rec["q_bh"] = q
        # Group by scope; emit one finding per significant scope.
        by_scope: dict[tuple[str, Any], list[dict[str, Any]]] = {}
        for rec in records:
            sev = _severity_for_q(float(rec["q_bh"]))
            if sev is not None:
                by_scope.setdefault(rec["scope"], []).append(rec)
        tid = _table_id_of(table)
        idx_cols = indexed_text_cols or {}
        for (scope, col_idx), scope_records in sorted(
            by_scope.items(), key=lambda item: str(item[0])
        ):
            best_rec = min(scope_records, key=lambda r: float(r["q_bh"]))
            best_q = float(best_rec["q_bh"])
            best_p = float(best_rec["p"])
            best_n = int(best_rec["detail"].get("n") or 0)
            severity = _severity_for_q(best_q) or "low"
            checks = [str(r["check"]) for r in scope_records]
            col_name: str | None = None
            best_check = str(best_rec["check"])
            best_detail = best_rec.get("detail") or {}
            if best_check == "terminal_digit_round_bias":
                hl_note = "ends in 0/5"

                def _matches_td(txt: str) -> bool:
                    return _last_digit_of_text(txt) in ("0", "5")
            elif best_check == "terminal_digit_five_bias":
                hl_note = "ends in 5"

                def _matches_td(txt: str) -> bool:
                    return _last_digit_of_text(txt) == "5"
            elif best_check == "terminal_digit_pair_binomial":
                pair_str = str(best_detail.get("pair") or "")
                hl_note = f"ends in .{pair_str}" if pair_str else "modal last-2 digits"

                def _matches_td(txt: str, _p: str = pair_str) -> bool:
                    frac = _fraction_of_text(txt)
                    return len(frac) >= 2 and frac[-2:] == _p
            else:
                top_info = best_detail.get("top_digit")
                top_d = str(top_info[0]) if isinstance(top_info, (list, tuple)) and top_info else ""
                hl_note = f"modal last digit {top_d}" if top_d else "modal last digit"

                def _matches_td(txt: str, _d: str = top_d) -> bool:
                    return bool(_d) and _last_digit_of_text(txt) == _d

            matched_cells: list[tuple[int, int, str]] = []
            if scope == "column":
                header = (
                    headers[col_idx] if col_idx < len(headers) else f"col_{col_idx + 1}"
                )
                col_name = str(header)
                title = (
                    f"{label} column '{header}' shows statistically "
                    f"improbable terminal digits"
                )
                location = f"{label}, column {col_idx} ('{header}')"
                for r_idx, txt in idx_cols.get(col_idx, []):
                    if _matches_td(txt):
                        matched_cells.append((r_idx, col_idx, txt))
            else:
                title = (
                    f"{label} shows statistically improbable terminal "
                    f"digits (pooled across columns)"
                )
                location = label
                for c_idx, entries in sorted(idx_cols.items()):
                    for r_idx, txt in entries:
                        if _matches_td(txt):
                            matched_cells.append((r_idx, c_idx, txt))
            unique_rows_rb: list[int] = []
            seen_rb_rows: set[int] = set()
            for r_idx, _c_idx, _txt in matched_cells:
                if r_idx not in seen_rb_rows:
                    seen_rb_rows.add(r_idx)
                    unique_rows_rb.append(r_idx)
            row_indices = unique_rows_rb[:MAX_ANNOTATED_ROWS]
            cell_note = f"illustrative: {hl_note}" if scope != "column" else hl_note
            cell_highlights = [
                make_cell_highlight(
                    table=table,
                    table_id=tid,
                    row_idx=r_idx,
                    col_idx=c_idx,
                    role="anomaly",
                    value=txt,
                    note=cell_note,
                )
                for r_idx, c_idx, txt in matched_cells[:MAX_CELL_HIGHLIGHTS]
            ]
            raw_stat: dict[str, Any] = {
                "check": best_check,
                "scope": scope,
                "left_table": label,
                "left_table_id": tid,
                "left_column": col_name,
                "row_indices": row_indices,
                "first_row_idx": row_indices[0] if row_indices else None,
                "total_matched_rows": len(unique_rows_rb),
                "cell_highlights": cell_highlights,
                "n": best_n,
                "p_raw": best_p,
                "q_bh": round(best_q, 6),
                "checks": checks,
            }
            if scope == "column":
                raw_stat["left_col_idx"] = col_idx
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=severity,
                    title=title,
                    location=location,
                    evidence=json.dumps(
                        {
                            "method": (
                                "terminal_digit_hypothesis_tests "
                                "(uniformity chi2 / binomial 5-bias / "
                                "binomial 0,5-bias / pair binomial), "
                                "BH-corrected per table"
                            ),
                            "scope": scope,
                            "checks": checks,
                            "tests": [
                                {
                                    "check": r["check"],
                                    "p_raw": r["p"],
                                    "q_bh": round(float(r["q_bh"]), 6),
                                    **r["detail"],
                                }
                                for r in scope_records
                            ],
                            "family_size": len(records),
                        }
                    ),
                    raw=raw_stat,
                )
            )
        return covered
