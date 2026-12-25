"""Deterministic statistical consistency verifier delegating ALL math to Layer 0.

Runs reproduction-oriented internal statistical checks without duplicating any
special-function or distribution math (MS009 compliant):
1. ``statcheck`` — ``t``, ``F``, ``chi2``, ``z``, ``r`` p-value recomputation
2. ``grim_grimmer_debit`` — table-level Mean/SD/proportion feasibility
3. ``or_ci`` — OR/HR/RR 95% CI bracketing, log-symmetry, and Wald p-value check
4. ``k_over_n`` — inline ``k/N (X%)`` arithmetic check
5. ``carlisle_table1`` — RCT Table 1 baseline randomization balance
6. ``corr_matrix_psd`` — correlation matrix positive semi-definiteness (lazy NumPy)
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from statistics import NormalDist
from typing import Any

from manusift_primitives.coverage import ReproducibilityTier, evaluate_coverage
from manusift_primitives.schemas import SourceAnchor, StatTestRecord
from manusift_primitives.stats_math import (
    chi2_sf,
    debit_check,
    extract_statcheck_hits,
    f_sf,
    grim_consistent,
    grimmer_exact_consistent,
    k_over_n_check,
    or_ci_check,
    t_sf_two_tailed,
)

from ..contracts import ExtractedTable, ParsedDoc

_STD_NORM = NormalDist(0.0, 1.0)
_REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:references|bibliography|works\s+cited|literature\s+cited)\s*$",
    re.IGNORECASE,
)

_EFFECT_CI_RE = re.compile(
    r"\b(?P<metric>a?OR|a?HR|a?RR|IRR)\s*(?:=|of|:)?\s*"
    r"(?P<est>\d+(?:\.\d+)?)\s*(?:,\s*)?"
    r"(?:\(\s*(?:95%\s*CI\s*[:=]?\s*)?|95%\s*CI\s*[:=]?\s*\(?\s*)"
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?:[-–—~]|to|,)\s*(?P<hi>\d+(?:\.\d+)?)"
    r"(?:\s*[,;]\s*[pP]\s*(?P<pop1>[=<>≤≥])\s*(?P<pval1>0?\.\d+(?:[eE]-?\d+)?|\.\d+))?"
    r"\s*\)?"
    r"(?:\s*[,;]\s*[pP]\s*(?P<pop2>[=<>≤≥])\s*(?P<pval2>0?\.\d+(?:[eE]-?\d+)?|\.\d+))?",
    re.IGNORECASE,
)
_KN_PCT_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?P<k>\d{1,5})\s*/\s*(?P<n>\d{1,5})\s*\(\s*(?P<pct>\d+(?:\.\d+)?)\s*%\s*\)"
)
_PCT_KN_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?P<pct>\d+(?:\.\d+)?)\s*%\s*\(\s*(?P<k>\d{1,5})\s*/\s*(?P<n>\d{1,5})\s*\)"
)
_MEAN_SD_CELL_RE = re.compile(
    r"^\s*(?P<m1>-?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+-)\s*(?P<s1>\d+(?:\.\d+)?)\s*$"
    r"|"
    r"^\s*(?P<m2>-?\d+(?:\.\d+)?)\s*\(\s*(?P<s2>\d+(?:\.\d+)?)\s*\)\s*$"
)
_RCT_RE = re.compile(
    r"\b(?:randomi[sz]ed|randomly\s+assign(?:ed|ment)|randomly\s+allocated|rct\b)\b",
    re.IGNORECASE,
)
_BASELINE_TABLE_RE = re.compile(
    r"\b(?:table\s*1|baseline|characteristics|demographics?|randomi[sz](?:ed|ation))\b",
    re.IGNORECASE,
)
_ARM_N_RE = re.compile(r"\b[nN]\s*=\s*(\d{2,6})\b")
_TOTAL_COL_RE = re.compile(
    r"\b(?:total|overall|all\s+patients|p[- ]?val|p\b|sig|diff)\b", re.IGNORECASE
)
_DASH_CELLS = {"", "-", "–", "—", "--", "−", "n/a", "na"}


def _split_non_reference_blocks(doc: ParsedDoc) -> list[tuple[int, str]]:
    blocks = sorted(
        doc.text_blocks or [],
        key=lambda b: (b.page, b.bbox[1] if b.bbox else 0.0, b.bbox[0] if b.bbox else 0.0),
    )
    out: list[tuple[int, str]] = []
    in_refs = False
    for blk in blocks:
        text = blk.text or ""
        if not text.strip():
            continue
        kept: list[str] = []
        for line in text.splitlines():
            if not in_refs and _REFERENCES_HEADING_RE.match(line.strip()):
                in_refs = True
                break
            if not in_refs:
                kept.append(line)
        if kept:
            out.append((int(blk.page), "\n".join(kept)))
        if in_refs:
            break
    return out


def _dec_places(s: str) -> int:
    cleaned = s.strip().lstrip("+-−")
    return len(cleaned.split(".", 1)[1]) if "." in cleaned else 0


def _safe_float(val: Any) -> float | None:
    try:
        t = str(val or "").strip().replace(",", "").replace("−", "-")
        if not t:
            return None
        if t.startswith("."):
            t = "0" + t
        f = float(t)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _run_statcheck(
    page_texts: dict[int, str],
    source_path: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for page_idx in sorted(page_texts):
        hits = extract_statcheck_hits(page_texts[page_idx])
        for h in hits:
            p_low = h.get("p_low")
            p_up = h.get("p_up")
            interval = (
                (float(p_low), float(p_up)) if (p_low is not None and p_up is not None) else None
            )
            inconsistent = bool(h.get("inconsistent"))
            has_rep_p = h.get("p_reported") is not None
            rec = StatTestRecord(
                test_type=str(h["stat"]),
                reported_span=str(h["span"]),
                stat_value=float(h["value"]),
                df=float(h["df"])
                if h.get("df") is not None
                else (float(h["df1"]) if h.get("df1") is not None else None),
                df2=float(h["df2"]) if h.get("df2") is not None else None,
                n=int(h["n"]) if h.get("n") is not None else None,
                reported_p=float(h["p_reported"]) if has_rep_p else None,
                p_op=str(h["p_op"]) if h.get("p_op") is not None else None,
                recomputed_p=round(float(h["p_computed"]), 6),
                p_interval=(round(interval[0], 6), round(interval[1], 6))
                if interval is not None
                else None,
                consistent=(not inconsistent) if has_rep_p else None,
                decision_error=bool(h.get("decision_error")),
                anchor=SourceAnchor(
                    source_kind="pdf",
                    path=source_path,
                    page=page_idx,
                    excerpt=str(h["span"])[:200],
                ),
            )
            rec_dict = rec.to_dict()
            records.append(rec_dict)
            if inconsistent:
                issues.append(
                    {
                        "check": "statcheck",
                        "severity": "high" if rec.decision_error else "medium",
                        "page": page_idx,
                        "span": rec.reported_span,
                        "reported_p": rec.reported_p,
                        "recomputed_p": rec.recomputed_p,
                        "decision_error": rec.decision_error,
                    }
                )
    return records, issues


def _run_grim_grimmer_debit(tables: list[ExtractedTable]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for tbl in tables:
        headers = [str(h or "").strip() for h in (tbl.headers or [])]
        rows = tbl.rows or []
        if not headers or not rows:
            continue
        n_col: int | None = None
        mean_col: int | None = None
        sd_col: int | None = None
        prop_col: int | None = None
        for idx, h in enumerate(headers):
            hl = h.lower()
            if n_col is None and re.fullmatch(r"n|sample\s*size|count|subjects", hl):
                n_col = idx
            elif mean_col is None and re.search(r"\b(?:mean|avg|average|score)\b", hl):
                mean_col = idx
            elif sd_col is None and re.search(r"\b(?:sd|s\.d\.|std(?:\.?\s*dev)?)\b", hl):
                sd_col = idx
            elif prop_col is None and re.search(r"\b(?:prop(?:ortion)?|binary|rate)\b", hl):
                prop_col = idx

        if n_col is None:
            continue

        for r_idx, row in enumerate(rows):
            if n_col >= len(row):
                continue
            n_f = _safe_float(row[n_col])
            if n_f is None or not n_f.is_integer() or int(n_f) < 2 or int(n_f) > 99:
                continue
            n_val = int(n_f)

            if mean_col is not None and mean_col < len(row):
                m_raw = str(row[mean_col] or "").strip()
                m_val = _safe_float(m_raw)
                if m_val is not None and "." in m_raw:
                    dec_m = _dec_places(m_raw)
                    if dec_m <= 2 and not grim_consistent(m_val, n_val, decimals=dec_m):
                        issues.append(
                            {
                                "check": "grim",
                                "severity": "high",
                                "table_id": tbl.table_id,
                                "row_idx": r_idx,
                                "mean": m_val,
                                "n": n_val,
                                "decimals": dec_m,
                            }
                        )
                    elif sd_col is not None and sd_col < len(row):
                        sd_raw = str(row[sd_col] or "").strip()
                        sd_val = _safe_float(sd_raw)
                        if sd_val is not None and sd_val >= 0.0 and "." in sd_raw:
                            dec_s = _dec_places(sd_raw)
                            if (
                                dec_m <= 2
                                and dec_s <= 2
                                and not grimmer_exact_consistent(
                                    m_val, sd_val, n_val, decimals_mean=dec_m, decimals_sd=dec_s
                                )
                            ):
                                issues.append(
                                    {
                                        "check": "grimmer",
                                        "severity": "high",
                                        "table_id": tbl.table_id,
                                        "row_idx": r_idx,
                                        "mean": m_val,
                                        "sd": sd_val,
                                        "n": n_val,
                                    }
                                )

            if (
                prop_col is not None
                and sd_col is not None
                and prop_col < len(row)
                and sd_col < len(row)
            ):
                p_raw = str(row[prop_col] or "").strip()
                sd_raw = str(row[sd_col] or "").strip()
                p_val = _safe_float(p_raw)
                sd_val = _safe_float(sd_raw)
                if (
                    p_val is not None
                    and sd_val is not None
                    and 0.0 <= p_val <= 1.0
                    and sd_val >= 0.0
                ):
                    dres = debit_check(
                        p_val,
                        sd_val,
                        n_val,
                        prop_dec=_dec_places(p_raw),
                        sd_dec=_dec_places(sd_raw),
                    )
                    if not dres["consistent"]:
                        issues.append(
                            {
                                "check": "debit",
                                "severity": "high",
                                "table_id": tbl.table_id,
                                "row_idx": r_idx,
                                "proportion": p_val,
                                "reported_sd": sd_val,
                                "expected_sd": round(float(dres["expected_sd"]), 6),
                                "n": n_val,
                            }
                        )
    return issues


def _run_or_ci_and_kn(page_texts: dict[int, str]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    seen_or: set[tuple[int, str, str, str]] = set()
    seen_kn: set[tuple[int, int, int, str]] = set()

    for page_idx in sorted(page_texts):
        text = page_texts[page_idx]
        for m in _EFFECT_CI_RE.finditer(text):
            est_s, lo_s, hi_s = m.group("est"), m.group("lo"), m.group("hi")
            key = (page_idx, est_s, lo_s, hi_s)
            if key in seen_or:
                continue
            seen_or.add(key)
            est = _safe_float(est_s)
            lo = _safe_float(lo_s)
            hi = _safe_float(hi_s)
            if est is None or lo is None or hi is None or est <= 0 or lo <= 0 or hi <= 0:
                continue
            p_op = (m.group("pop1") or m.group("pop2") or "=").replace("≤", "<").replace("≥", ">")
            p_val = _safe_float(m.group("pval1") or m.group("pval2"))
            dec = max(_dec_places(est_s), _dec_places(lo_s), _dec_places(hi_s))
            res = or_ci_check(est, lo, hi, reported_p=p_val, p_op=p_op, decimals=dec)
            if not res.get("valid"):
                continue
            if not res.get("bracket_valid"):
                issues.append(
                    {
                        "check": "or_ci_bracket",
                        "severity": "high",
                        "page": page_idx,
                        "metric": m.group("metric").upper(),
                        **res,
                    }
                )
            elif not res.get("log_symmetric"):
                issues.append(
                    {
                        "check": "or_ci_asymmetry",
                        "severity": "medium",
                        "page": page_idx,
                        "metric": m.group("metric").upper(),
                        **res,
                    }
                )
            elif p_val is not None and res.get("decision_error"):
                issues.append(
                    {
                        "check": "or_ci_pvalue_contradiction",
                        "severity": "high",
                        "page": page_idx,
                        "metric": m.group("metric").upper(),
                        **res,
                    }
                )

        for pat in (_KN_PCT_RE, _PCT_KN_RE):
            for m in pat.finditer(text):
                k = int(m.group("k"))
                n = int(m.group("n"))
                pct_s = m.group("pct")
                pct = _safe_float(pct_s)
                if pct is None or not (2 <= n <= 50000 and 0 <= k <= n):
                    continue
                kkey = (page_idx, k, n, pct_s)
                if kkey in seen_kn:
                    continue
                seen_kn.add(kkey)
                kres = k_over_n_check(k, n, pct, decimals=_dec_places(pct_s))
                if (
                    kres.get("valid")
                    and not kres.get("consistent")
                    and float(kres.get("abs_diff", 0.0)) >= 0.3
                ):
                    issues.append(
                        {
                            "check": "k_over_n",
                            "severity": "high" if float(kres["abs_diff"]) >= 2.0 else "medium",
                            "page": page_idx,
                            **kres,
                        }
                    )
    return issues


def _parse_mean_sd(cell: str) -> tuple[float, float] | None:
    s = (cell or "").strip()
    if not s or "%" in s or "," in s:
        return None
    m = _MEAN_SD_CELL_RE.match(s)
    if not m:
        return None
    m_v = _safe_float(m.group("m1") if m.group("m1") is not None else m.group("m2"))
    s_v = _safe_float(m.group("s1") if m.group("s1") is not None else m.group("s2"))
    if m_v is None or s_v is None or s_v <= 0.0:
        return None
    return m_v, s_v


def _baseline_row_pvalue(arms: list[tuple[float, float, int]]) -> float | None:
    k = len(arms)
    if k < 2:
        return None
    if k == 2:
        (m1, s1, n1), (m2, s2, n2) = arms[0], arms[1]
        if n1 < 2 or n2 < 2:
            return None
        v1, v2 = (s1 * s1) / n1, (s2 * s2) / n2
        denom = v1 + v2
        if denom <= 1e-18:
            return None
        t_stat = abs(m1 - m2) / math.sqrt(denom)
        df_denom = (v1 * v1) / (n1 - 1) + (v2 * v2) / (n2 - 1)
        if df_denom <= 1e-18:
            return None
        return t_sf_two_tailed(t_stat, (denom * denom) / df_denom)

    n_tot = sum(n for _, _, n in arms)
    if n_tot <= k:
        return None
    grand_mean = sum(n * m for m, _, n in arms) / n_tot
    ss_between = sum(n * ((m - grand_mean) ** 2) for m, _, n in arms)
    ss_within = sum((n - 1) * (s * s) for _, s, n in arms)
    if ss_within <= 1e-18:
        return None
    return f_sf((ss_between / (k - 1)) / (ss_within / (n_tot - k)), float(k - 1), float(n_tot - k))


def _run_carlisle_table1(tables: list[ExtractedTable], full_body: str) -> list[dict[str, Any]]:
    if not _RCT_RE.search(full_body):
        return []
    issues: list[dict[str, Any]] = []
    for tbl in tables:
        headers = [str(h or "").strip() for h in (tbl.headers or [])]
        rows = tbl.rows or []
        if len(rows) < 4 or len(headers) < 3:
            continue
        meta = " ".join([tbl.table_id, tbl.fig_name, *headers])
        if not (_BASELINE_TABLE_RE.search(meta) or len(headers) >= 3):
            continue
        arm_cols: list[tuple[int, int, str]] = []
        for c_idx, h in enumerate(headers):
            if c_idx == 0 or _TOTAL_COL_RE.search(h):
                continue
            m = _ARM_N_RE.search(h)
            if m and int(m.group(1)) >= 10:
                arm_cols.append((c_idx, int(m.group(1)), h))
        if len(arm_cols) < 2:
            continue

        row_pvals: list[float] = []
        for row in rows:
            if not row:
                continue
            arms_data: list[tuple[float, float, int]] = []
            valid = True
            for c_idx, n_val, _ in arm_cols:
                if c_idx >= len(row):
                    valid = False
                    break
                parsed = _parse_mean_sd(str(row[c_idx] or ""))
                if parsed is None:
                    valid = False
                    break
                arms_data.append((parsed[0], parsed[1], n_val))
            if valid and len(arms_data) == len(arm_cols):
                p = _baseline_row_pvalue(arms_data)
                if p is not None:
                    row_pvals.append(p)
        k = len(row_pvals)
        if k < 4:
            continue
        clamped = [max(1e-15, min(1.0 - 1e-15, p)) for p in row_pvals]
        z_stouffer = sum(_STD_NORM.inv_cdf(p) for p in clamped) / math.sqrt(k)
        p_stouffer = float(_STD_NORM.cdf(z_stouffer))
        p_fisher_diff = chi2_sf(-2.0 * sum(math.log(p) for p in clamped), float(2 * k))
        p_fisher_sim = chi2_sf(-2.0 * sum(math.log(1.0 - p) for p in clamped), float(2 * k))

        if p_stouffer > 0.9999 or p_fisher_sim < 0.0001:
            issues.append(
                {
                    "check": "carlisle_table1_too_similar",
                    "severity": "high",
                    "table_id": tbl.table_id,
                    "k_variables": k,
                    "z_stouffer": round(z_stouffer, 4),
                    "p_stouffer": round(p_stouffer, 8),
                    "p_fisher_sim": p_fisher_sim,
                }
            )
        elif p_stouffer < 0.0001 or p_fisher_diff < 0.0001:
            issues.append(
                {
                    "check": "carlisle_table1_imbalanced",
                    "severity": "high",
                    "table_id": tbl.table_id,
                    "k_variables": k,
                    "z_stouffer": round(z_stouffer, 4),
                    "p_stouffer": p_stouffer,
                    "p_fisher_diff": p_fisher_diff,
                }
            )
    return issues


def _parse_corr_matrix(
    headers: list[str], rows: list[list[str]]
) -> tuple[list[list[float]], int] | None:
    def _parse_grid(raw_rows: list[list[str]], k: int) -> tuple[list[list[float]], int] | None:
        if len(raw_rows) != k or k < 3:
            return None
        vals: list[list[float | None]] = []
        blanks: list[list[bool]] = []
        decs: list[int] = []
        for i in range(k):
            if len(raw_rows[i]) < k:
                return None
            vr: list[float | None] = []
            br: list[bool] = []
            for j in range(k):
                raw = str(raw_rows[i][j] or "").strip()
                if raw.lower() in _DASH_CELLS:
                    vr.append(None)
                    br.append(True)
                    continue
                cleaned = raw.replace("−", "-").replace("–", "-").rstrip("*†‡§# ")
                v = _safe_float(cleaned)
                if v is None:
                    return None
                vr.append(v)
                br.append(False)
                if i != j:
                    decs.append(_dec_places(cleaned))
            vals.append(vr)
            blanks.append(br)

        lower_num = all(vals[i][j] is not None for i in range(k) for j in range(i))
        upper_num = all(vals[i][j] is not None for i in range(k) for j in range(i + 1, k))
        upper_blank = all(blanks[i][j] for i in range(k) for j in range(i + 1, k))
        lower_blank = all(blanks[i][j] for i in range(k) for j in range(i))
        if not all(blanks[i][i] or vals[i][i] is not None for i in range(k)):
            return None

        mat = [[0.0] * k for _ in range(k)]
        if lower_num and upper_num:
            for i in range(k):
                for j in range(i + 1, k):
                    vi, vj = vals[i][j], vals[j][i]
                    assert vi is not None and vj is not None
                    if abs(vi - vj) > 0.02:
                        return None
                    mat[i][j] = mat[j][i] = 0.5 * (vi + vj)
                mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
        elif lower_num and upper_blank:
            for i in range(k):
                mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
                for j in range(i):
                    mat[i][j] = mat[j][i] = float(vals[i][j])  # type: ignore[arg-type]
        elif upper_num and lower_blank:
            for i in range(k):
                mat[i][i] = 1.0 if vals[i][i] is None else float(vals[i][i])
                for j in range(i + 1, k):
                    mat[i][j] = mat[j][i] = float(vals[i][j])  # type: ignore[arg-type]
        else:
            return None

        est_dec = 2
        if decs:
            s_decs = sorted(decs)
            q75 = s_decs[int(0.75 * (len(s_decs) - 1))]
            est_dec = max(1, min(6, q75)) if max(s_decs) > 0 else 0
        return mat, est_dec

    if len(headers) >= 4:
        k = len(headers) - 1
        cand = [r for r in rows if len(r) >= 2]
        if len(cand) == k:
            sub = [
                list(r[1 : len(headers)]) + [""] * max(0, k - len(r[1 : len(headers)]))
                for r in cand
            ]
            parsed = _parse_grid(sub, k)
            if parsed is not None:
                return parsed
    k2 = len(headers)
    if k2 >= 3 and len(rows) == k2:
        sub2 = [list(r[:k2]) + [""] * max(0, k2 - len(r[:k2])) for r in rows]
        return _parse_grid(sub2, k2)
    return None


def _run_corr_psd(tables: list[ExtractedTable]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for tbl in tables:
        parsed = _parse_corr_matrix(list(tbl.headers or []), list(tbl.rows or []))
        if parsed is None:
            continue
        mat, dec = parsed
        n = len(mat)
        if n < 3 or n > 40:
            continue
        if not all(abs(mat[i][i] - 1.0) < 0.02 for i in range(n)):
            continue
        if not all(-1.001 <= mat[i][j] <= 1.001 for i in range(n) for j in range(n) if i != j):
            continue
        try:
            import numpy as np

            a = np.asarray(mat, dtype=float)
            a = 0.5 * (a + a.T)
            min_ev = float(np.linalg.eigvalsh(a).min())
        except (ImportError, ValueError, RuntimeError):
            continue
        rounding_bound = 0.5 * n * (10.0 ** (-dec))
        noise_floor = max(1e-3, rounding_bound)
        tol = max(noise_floor, min(0.5, max(0.05, 1.5 * rounding_bound)))
        if min_ev < -noise_floor:
            issues.append(
                {
                    "check": "corr_matrix_not_psd",
                    "severity": "high" if min_ev < -tol else "medium",
                    "table_id": tbl.table_id,
                    "n": n,
                    "min_eigenvalue": round(min_ev, 6),
                    "weyl_rounding_bound": round(rounding_bound, 6),
                }
            )
    return issues


def verify_document_statistics(doc: ParsedDoc | Mapping[str, Any]) -> dict[str, Any]:
    """Run all deterministic reproduction-oriented statistical checks on a manuscript."""
    parsed = doc if isinstance(doc, ParsedDoc) else ParsedDoc.from_dict(doc)
    page_texts: dict[int, str] = {}
    for pg, txt in _split_non_reference_blocks(parsed):
        page_texts[pg] = (page_texts.get(pg, "") + "\n" + txt).strip()
    full_body = "\n".join(page_texts[p] for p in sorted(page_texts))
    tables = list(parsed.tables or [])

    stat_records, statcheck_issues = _run_statcheck(page_texts, parsed.source_path)
    grim_issues = _run_grim_grimmer_debit(tables)
    or_kn_issues = _run_or_ci_and_kn(page_texts)
    carlisle_issues = _run_carlisle_table1(tables, full_body)
    psd_issues = _run_corr_psd(tables)

    all_issues = [
        *statcheck_issues,
        *grim_issues,
        *or_kn_issues,
        *carlisle_issues,
        *psd_issues,
    ]
    decision_errors = sum(1 for r in stat_records if r.get("decision_error")) + sum(
        1 for it in or_kn_issues if it.get("decision_error")
    )

    checks_run = [
        "statcheck",
        "grim_grimmer_debit",
        "or_ci",
        "k_over_n",
        "carlisle_table1",
        "corr_matrix_psd",
    ]
    checked_mods = tuple(
        m
        for m, cond in (
            ("text_statistics", bool(page_texts)),
            ("table_statistics", bool(tables)),
        )
        if cond
    )
    coverage = evaluate_coverage(
        checked_modalities=checked_mods,
        requested_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        checks_executed=len(checks_run),
        checks_failed=len(all_issues),
    )

    return {
        "checks_run": checks_run,
        "summary": {
            "stat_tests_parsed": len(stat_records),
            "issue_count": len(all_issues),
            "decision_error_count": decision_errors,
            "consistent": len(all_issues) == 0,
        },
        "stat_tests": stat_records,
        "issues": all_issues,
        "coverage": coverage.to_dict(),
    }


__all__ = ["verify_document_statistics"]
