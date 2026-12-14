"""Offline clinical and epidemiological statistical integrity detector.

Implements ``ClinicalStatIntegrityDetector`` (``stat_clinical_integrity``) using
pure Python and ``scipy.stats`` across four deterministic offline checks:

1. Carlisle-Stouffer-Fisher RCT Table 1 baseline randomization balance test
2. OR / HR / RR + 95% CI (+ optional p-value) internal consistency across prose & tables
3. Inline ``k/N (X%)`` numerator-percentage arithmetic verification
4. CONSORT participant-flow arithmetic & exhaustive categorical table conservation
"""
from __future__ import annotations

import math
import re
from statistics import NormalDist
from typing import Any

from ..contracts import ExtractedTable, Finding, ParsedDoc, Severity
from ..stats_algo import _reg_inc_beta, chi2_sf_approx
from .base import DetectorResult


def _t_survival(t_abs: float, df: float) -> float:
    if t_abs <= 0.0 or df <= 0.0:
        return 1.0
    x = df / (df + t_abs * t_abs)
    return _reg_inc_beta(x, df / 2.0, 0.5)


def _f_survival(f_stat: float, df1: float, df2: float) -> float:
    if f_stat <= 0.0 or df1 <= 0.0 or df2 <= 0.0:
        return 1.0
    x = df2 / (df2 + df1 * f_stat)
    return _reg_inc_beta(x, df2 / 2.0, df1 / 2.0)

_STD_NORM = NormalDist(0.0, 1.0)


def _norm_cdf(z: float) -> float:
    return float(_STD_NORM.cdf(z))


def _norm_sf(z: float) -> float:
    return max(0.0, min(1.0, 0.5 * math.erfc(z / math.sqrt(2.0))))


def _norm_ppf(p: float) -> float:
    return float(_STD_NORM.inv_cdf(max(1e-15, min(1.0 - 1e-15, p))))


_REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:references|bibliography|works\s+cited|literature\s+cited)\s*$",
    re.IGNORECASE,
)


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


def _decimal_places(num_str: str) -> int:
    s = num_str.strip()
    if "." not in s:
        return 0
    return len(s.split(".", 1)[1])


def _snippet(text: str, start: int, end: int, radius: int = 100) -> str:
    s = max(0, start - radius)
    e = min(len(text), end + radius)
    return re.sub(r"\s+", " ", text[s:e]).strip()


_BASELINE_TABLE_RE = re.compile(
    r"\b(?:table\s*1|baseline|characteristics|demographics?|randomi[sz](?:ed|ation)|patient\s+profile)\b",
    re.IGNORECASE,
)

_MATCHED_STUDY_RE = re.compile(
    r"\b(?:propensity\s+score\s+match|propensity[- ]matched|case[- ]control\s+matched|"
    r"matched\s+cohort|matched\s+pairs?|crossover\s+trial|cross[- ]over\s+design)\b",
    re.IGNORECASE,
)

_RCT_MENTION_RE = re.compile(
    r"\b(?:randomi[sz]ed|randomly\s+assign(?:ed|ment)|randomly\s+allocated|rct\b)\b",
    re.IGNORECASE,
)

_ARM_N_RE = re.compile(r"\b[nN]\s*=\s*(\d{2,6})\b")

_CONT_MEAN_SD_RE = re.compile(
    r"^\s*(?P<m1>-?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+-)\s*(?P<s1>\d+(?:\.\d+)?)\s*$"
    r"|"
    r"^\s*(?P<m2>-?\d+(?:\.\d+)?)\s*\(\s*(?P<s2>\d+(?:\.\d+)?)\s*\)\s*$"
)

_SEM_HINT_RE = re.compile(r"\b(?:sem|s\.e\.m\.|standard\s+error)\b", re.IGNORECASE)
_TOTAL_COL_RE = re.compile(r"\b(?:total|overall|all\s+patients|p[- ]?val|p\b|sig|diff)\b", re.IGNORECASE)


def _parse_mean_sd_cell(cell: str) -> tuple[float, float] | None:
    s = (cell or "").strip()
    if not s or "%" in s or "," in s or "–" in s or "—" in s:
        return None
    if re.search(r"\(\s*\d+(?:\.\d+)?\s*[-–—]\s*\d+", s):
        return None
    m = _CONT_MEAN_SD_RE.match(s)
    if not m:
        return None
    if m.group("m1") is not None:
        mean_v, sd_v = float(m.group("m1")), float(m.group("s1"))
    else:
        mean_v, sd_v = float(m.group("m2")), float(m.group("s2"))
    if sd_v <= 0.0 or not (math.isfinite(mean_v) and math.isfinite(sd_v)):
        return None
    return (mean_v, sd_v)


def _baseline_row_pvalue(arms: list[tuple[float, float, int]]) -> float | None:
    k = len(arms)
    if k < 2:
        return None
    if k == 2:
        (m1, s1, n1), (m2, s2, n2) = arms[0], arms[1]
        if n1 < 2 or n2 < 2:
            return None
        v1 = (s1 * s1) / n1
        v2 = (s2 * s2) / n2
        denom_v = v1 + v2
        if denom_v <= 1e-18:
            return None
        t_stat = abs(m1 - m2) / math.sqrt(denom_v)
        df_denom = (v1 * v1) / (n1 - 1) + (v2 * v2) / (n2 - 1)
        if df_denom <= 1e-18:
            return None
        df = (denom_v * denom_v) / df_denom
        p = float(_t_survival(t_stat, df))
        return max(0.0, min(1.0, p))

    n_tot = sum(n for _, _, n in arms)
    if n_tot <= k:
        return None
    grand_mean = sum(n * m for m, _, n in arms) / n_tot
    ss_between = sum(n * ((m - grand_mean) ** 2) for m, _, n in arms)
    ss_within = sum((n - 1) * (s * s) for _, s, n in arms)
    if ss_within <= 1e-18:
        return None
    df1 = k - 1
    df2 = n_tot - k
    f_stat = (ss_between / df1) / (ss_within / df2)
    p = float(_f_survival(f_stat, df1, df2))
    return max(0.0, min(1.0, p))


_EFFECT_CI_PROSE_RE = re.compile(
    r"\b(?P<metric>a?OR|a?HR|a?RR|IRR)\s*(?:=|of|:)?\s*"
    r"(?P<est>\d+(?:\.\d+)?)\s*"
    r"(?:,\s*)?"
    r"(?:\(\s*(?:95%\s*CI\s*[:=]?\s*)?|95%\s*CI\s*[:=]?\s*\(?\s*)"
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?:[-–—~]|to|,)\s*(?P<hi>\d+(?:\.\d+)?)"
    r"(?:\s*[,;]\s*[pP]\s*(?P<pop1>[=<>≤≥])\s*(?P<pval1>0?\.\d+(?:[eE]-?\d+)?|\.\d+))?"
    r"\s*\)?"
    r"(?:\s*[,;]\s*[pP]\s*(?P<pop2>[=<>≤≥])\s*(?P<pval2>0?\.\d+(?:[eE]-?\d+)?|\.\d+))?",
    re.IGNORECASE,
)

_TABLE_EST_CI_CELL_RE = re.compile(
    r"(?P<est>\d+(?:\.\d+)?)\s*\(\s*(?:95%\s*CI\s*[:=]?\s*)?"
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?:[-–—~]|to|,)\s*(?P<hi>\d+(?:\.\d+)?)\s*\)"
)

_TABLE_CI_ONLY_RE = re.compile(
    r"\(?\s*(?P<lo>\d+(?:\.\d+)?)\s*(?:[-–—~]|to|,)\s*(?P<hi>\d+(?:\.\d+)?)\s*\)?"
)

_EXACT_CI_GUARD_RE = re.compile(
    r"\b(?:exact\s+(?:ci|confidence)|clopper[- ]pearson|bootstrap(?:ped)?|"
    r"bayesian|credible\s+interval|profile\s+likelihood|fisher(?:'s)?\s+exact)\b",
    re.IGNORECASE,
)

_RATIO_HEADER_RE = re.compile(
    r"\b(?:a?or|a?hr|a?rr|irr|odds\s+ratio|hazard\s+ratio|risk\s+ratio|relative\s+risk)\b",
    re.IGNORECASE,
)
_CI_HEADER_RE = re.compile(r"\b(?:95%\s*ci|ci\s*\(?95%\)?|confidence\s+interval)\b", re.IGNORECASE)
_P_HEADER_RE = re.compile(r"^\s*p(?:\s*-?\s*val(?:ue)?)?\s*$", re.IGNORECASE)
_P_CELL_RE = re.compile(r"^\s*(?:[pP]\s*)?(?P<op>[=<>≤≥])?\s*(?P<val>0?\.\d+(?:[eE]-?\d+)?|\.\d+)\s*$")


_KN_PCT_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?P<k>\d{1,5})\s*/\s*(?P<n>\d{1,5})\s*"
    r"\(\s*(?P<pct>\d+(?:\.\d+)?)\s*(?P<sym>%?)\s*\)"
)

_PCT_KN_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?P<pct>\d+(?:\.\d+)?)\s*%\s*"
    r"\(\s*(?P<k>\d{1,5})\s*/\s*(?P<n>\d{1,5})\s*\)"
)


_CONSORT_ASSESSED_RE = re.compile(
    r"(?:"
    r"(?:assessed|screened)\s+for\s+eligibility\s*[\(\[,]?\s*(?:n\s*=\s*)?(?P<a1>\d{1,6})"
    r"|"
    r"(?P<a2>\d{1,6})\s+(?:patients|participants|subjects|individuals|cases)?\s*(?:were\s+)?(?:assessed|screened)\s+for\s+eligibility"
    r")",
    re.IGNORECASE,
)

_CONSORT_EXCLUDED_RE = re.compile(
    r"(?:"
    r"excluded\s*[\(\[,]?\s*(?:n\s*=\s*)?(?P<e1>\d{1,6})"
    r"|"
    r"(?P<e2>\d{1,6})\s+(?:patients|participants|subjects|individuals|cases)?\s*(?:were\s+)?excluded"
    r")",
    re.IGNORECASE,
)

_CONSORT_RANDOMIZED_RE = re.compile(
    r"(?:"
    r"(?:randomi[sz]ed|enrolled|allocated)\s*[\(\[,]?\s*(?:n\s*=\s*)?(?P<r1>\d{1,6})"
    r"|"
    r"(?P<r2>\d{1,6})\s+(?:patients|participants|subjects|individuals|cases)?\s*(?:were\s+)?(?:randomi[sz]ed|allocated)"
    r")",
    re.IGNORECASE,
)

_COUNT_LEADING_RE = re.compile(r"^\s*(\d{1,6})(?:\s*\(\s*\d+(?:\.\d+)?\s*%?\s*\))?\s*$")
_PCT_ONLY_CELL_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


class ClinicalStatIntegrityDetector:
    """Offline clinical/epidemiological statistical consistency checks."""

    name = "stat_clinical_integrity"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        page_blocks = _split_non_reference_blocks(doc)
        page_texts: dict[int, str] = {}
        for page_idx, txt in page_blocks:
            page_texts[page_idx] = (page_texts.get(page_idx, "") + "\n" + txt).strip()
        full_body_text = "\n".join(page_texts[p] for p in sorted(page_texts))

        findings: list[Finding] = []
        findings.extend(self._check_carlisle_table1(doc, page_texts, full_body_text))
        findings.extend(self._check_effect_ci_consistency(doc, page_texts))
        findings.extend(self._check_kn_percentage_arithmetic(doc, page_texts))
        findings.extend(self._check_consort_and_conservation(doc, page_texts))

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "tables_scanned": len(doc.tables or []),
                "pages_scanned": len(page_texts),
                "findings_emitted": len(findings),
            },
        )

    def _check_carlisle_table1(
        self,
        doc: ParsedDoc,
        page_texts: dict[int, str],
        full_body_text: str,
    ) -> list[Finding]:
        findings: list[Finding] = []
        is_matched = bool(_MATCHED_STUDY_RE.search(full_body_text))
        is_rct = bool(_RCT_MENTION_RE.search(full_body_text))
        # Carlisle's baseline randomization test is ONLY statistically valid on randomized trials.
        if not is_rct:
            return findings

        for table in doc.tables or []:
            headers = [str(h or "").strip() for h in (table.headers or [])]
            rows = table.rows or []
            if len(rows) < 4 or len(headers) < 3:
                continue

            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            page_ctx = page_texts.get(page_0idx, "")
            table_meta = " ".join([table.table_id, table.fig_name, *headers])

            if not (
                _BASELINE_TABLE_RE.search(table_meta)
                or _BASELINE_TABLE_RE.search(page_ctx[:1200])
                or (is_rct and len(headers) >= 3)
            ):
                continue

            arm_cols: list[tuple[int, int, str]] = []
            for c_idx, h in enumerate(headers):
                if c_idx == 0 or _TOTAL_COL_RE.search(h):
                    continue
                m = _ARM_N_RE.search(h)
                if m:
                    n_val = int(m.group(1))
                    if n_val >= 10:
                        arm_cols.append((c_idx, n_val, h))

            start_row = 0
            if len(arm_cols) < 2 and rows:
                first_lbl = str(rows[0][0] or "").strip().lower()
                if first_lbl in ("n", "sample size", "subjects", "patients", "participants", "total n"):
                    cand_arms: list[tuple[int, int, str]] = []
                    for c_idx in range(1, min(len(headers), len(rows[0]))):
                        if _TOTAL_COL_RE.search(headers[c_idx]):
                            continue
                        cell_s = str(rows[0][c_idx] or "").strip()
                        m_num = re.fullmatch(r"(?:n\s*=\s*)?(\d{2,6})", cell_s, re.IGNORECASE)
                        if m_num:
                            n_val = int(m_num.group(1))
                            if n_val >= 10:
                                cand_arms.append((c_idx, n_val, headers[c_idx]))
                    if len(cand_arms) >= 2:
                        arm_cols = cand_arms
                        start_row = 1

            if len(arm_cols) < 2:
                continue

            uses_sem = bool(_SEM_HINT_RE.search(table_meta)) and not bool(
                re.search(r"\b(?:sd|s\.d\.|standard\s+deviation)\b", table_meta, re.IGNORECASE)
            )

            row_pvals: list[tuple[str, float]] = []
            for row in rows[start_row:]:
                if not row:
                    continue
                lbl = str(row[0] or "").strip()
                if re.search(r"^\s*(?:total|overall|sum)\b", lbl, re.IGNORECASE):
                    continue
                arms_data: list[tuple[float, float, int]] = []
                valid_row = True
                for c_idx, n_val, _h in arm_cols:
                    if c_idx >= len(row):
                        valid_row = False
                        break
                    parsed = _parse_mean_sd_cell(str(row[c_idx] or ""))
                    if parsed is None:
                        valid_row = False
                        break
                    m_v, s_v = parsed
                    if uses_sem:
                        s_v = s_v * math.sqrt(n_val)
                    arms_data.append((m_v, s_v, n_val))
                if not valid_row or len(arms_data) != len(arm_cols):
                    continue
                pval = _baseline_row_pvalue(arms_data)
                if pval is not None:
                    row_pvals.append((lbl or f"row_{len(row_pvals) + 1}", pval))

            k = len(row_pvals)
            if k < 4:
                continue

            eps = 1e-15
            clamped = [max(eps, min(1.0 - eps, p)) for _, p in row_pvals]
            z_scores = [_norm_ppf(p) for p in clamped]
            z_stouffer = sum(z_scores) / math.sqrt(k)
            p_stouffer = _norm_cdf(z_stouffer)

            chi2_diff = -2.0 * sum(math.log(p) for p in clamped)
            p_fisher_diff = float(chi2_sf_approx(chi2_diff, 2 * k))
            chi2_sim = -2.0 * sum(math.log(1.0 - p) for p in clamped)
            p_fisher_sim = float(chi2_sf_approx(chi2_sim, 2 * k))

            loc = (
                f"Page {page_0idx + 1} (Table {table.table_id})"
                if table.source_kind == "pdf_native"
                else f"Table {table.table_id}"
            )

            if (p_stouffer > 0.9999 or p_fisher_sim < 0.0001) and not (is_matched and not is_rct):
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=(
                            f"Carlisle baseline test: implausibly identical RCT Table 1 arms "
                            f"(Stouffer P={p_stouffer:.6f}, k={k})"
                        ),
                        evidence=(
                            f"Table {table.table_id} ({len(arm_cols)} arms, {k} continuous baseline rows) "
                            f"yields Carlisle-Stouffer Z={z_stouffer:.2f} (P={p_stouffer:.6f}) and "
                            f"Fisher similarity P={p_fisher_sim:.2e}, indicating baseline means are "
                            f"impossibly close across randomized arms (classic fabricated randomization signal)."
                        ),
                        location=loc,
                        raw={
                            "kind": "stat_consistency",
                            "check": "carlisle_table1_too_similar",
                            "page": page_0idx,
                            "table_id": table.table_id,
                            "arms": [{"label": h, "n": n} for _, n, h in arm_cols],
                            "k_variables": k,
                            "z_stouffer": round(z_stouffer, 4),
                            "p_combined": round(p_stouffer, 8),
                            "p_fisher_sim": float(f"{p_fisher_sim:.4e}"),
                            "row_pvalues": {lbl: round(p, 5) for lbl, p in row_pvals[:20]},
                            "decision_error": False,
                            "test_statistic": f"Z = {z_stouffer:.2f}",
                            "df": str(k),
                            "context_snippet": (
                                f"Table {table.table_id}: {len(arm_cols)} arms, {k} baseline rows, "
                                f"Stouffer Z={z_stouffer:.2f}"
                            )[:240],
                        },
                    )
                )
            elif p_stouffer < 0.0001 or p_fisher_diff < 0.0001:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=(
                            f"Carlisle baseline test: implausibly imbalanced RCT Table 1 arms "
                            f"(Stouffer P={p_stouffer:.2e}, k={k})"
                        ),
                        evidence=(
                            f"Table {table.table_id} ({len(arm_cols)} arms, {k} continuous baseline rows) "
                            f"yields Carlisle-Stouffer Z={z_stouffer:.2f} (P={p_stouffer:.2e}) and "
                            f"Fisher imbalance P={p_fisher_diff:.2e}, indicating severe randomization failure."
                        ),
                        location=loc,
                        raw={
                            "kind": "stat_consistency",
                            "check": "carlisle_table1_imbalanced",
                            "page": page_0idx,
                            "table_id": table.table_id,
                            "arms": [{"label": h, "n": n} for _, n, h in arm_cols],
                            "k_variables": k,
                            "z_stouffer": round(z_stouffer, 4),
                            "p_combined": float(f"{p_stouffer:.4e}"),
                            "p_fisher_diff": float(f"{p_fisher_diff:.4e}"),
                            "row_pvalues": {lbl: round(p, 5) for lbl, p in row_pvals[:20]},
                            "decision_error": False,
                            "test_statistic": f"Z = {z_stouffer:.2f}",
                            "df": str(k),
                            "context_snippet": (
                                f"Table {table.table_id}: {len(arm_cols)} arms, {k} baseline rows, "
                                f"Stouffer Z={z_stouffer:.2f}"
                            )[:240],
                        },
                    )
                )

        return findings

    def _check_effect_ci_consistency(
        self,
        doc: ParsedDoc,
        page_texts: dict[int, str],
    ) -> list[Finding]:
        findings: list[Finding] = []
        seen_keys: set[tuple[int, str, str, str]] = set()

        for page_idx in sorted(page_texts):
            text = page_texts[page_idx]
            for m in _EFFECT_CI_PROSE_RE.finditer(text):
                metric = m.group("metric").upper()
                est_s, lo_s, hi_s = m.group("est"), m.group("lo"), m.group("hi")
                p_op = m.group("pop1") or m.group("pop2")
                p_s = m.group("pval1") or m.group("pval2")
                key = (page_idx, est_s, lo_s, hi_s)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                ctx = _snippet(text, m.start(), m.end(), 120)
                findings.extend(
                    self._evaluate_ratio_ci(
                        doc=doc,
                        metric=metric,
                        est_s=est_s,
                        lo_s=lo_s,
                        hi_s=hi_s,
                        p_op=p_op,
                        p_s=p_s,
                        page_0idx=page_idx,
                        location=f"Page {page_idx + 1}",
                        snippet=ctx,
                        exact_ci_guard=bool(_EXACT_CI_GUARD_RE.search(ctx)),
                    )
                )

        for table in doc.tables or []:
            headers = [str(h or "").strip() for h in (table.headers or [])]
            rows = table.rows or []
            if not rows:
                continue
            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            loc = (
                f"Page {page_0idx + 1} (Table {table.table_id})"
                if table.source_kind == "pdf_native"
                else f"Table {table.table_id}"
            )
            header_joined = " ".join(headers)
            table_exact_guard = bool(_EXACT_CI_GUARD_RE.search(header_joined))

            p_col: int | None = None
            ratio_cols: list[tuple[int, str]] = []
            ci_cols: list[int] = []
            for idx, h in enumerate(headers):
                if p_col is None and _P_HEADER_RE.match(h):
                    p_col = idx
                m_rat = _RATIO_HEADER_RE.search(h)
                if m_rat:
                    ratio_cols.append((idx, m_rat.group(0).upper()))
                if _CI_HEADER_RE.search(h):
                    ci_cols.append(idx)

            for row in rows:
                row_strs = [str(c or "").strip() for c in row]
                row_snip = " | ".join(row_strs)[:220]
                p_op: str | None = None
                p_s: str | None = None
                if p_col is not None and p_col < len(row_strs):
                    mp = _P_CELL_RE.match(row_strs[p_col])
                    if mp:
                        p_op = mp.group("op") or "="
                        p_s = mp.group("val")

                for c_idx, metric_lbl in ratio_cols:
                    if c_idx >= len(row_strs):
                        continue
                    cell = row_strs[c_idx]
                    m_comb = _TABLE_EST_CI_CELL_RE.search(cell)
                    if m_comb:
                        est_s, lo_s, hi_s = m_comb.group("est"), m_comb.group("lo"), m_comb.group("hi")
                    elif c_idx + 1 in ci_cols and c_idx + 1 < len(row_strs):
                        m_est = re.fullmatch(r"\d+(?:\.\d+)?", cell)
                        m_ci = _TABLE_CI_ONLY_RE.fullmatch(row_strs[c_idx + 1])
                        if not (m_est and m_ci):
                            continue
                        est_s, lo_s, hi_s = m_est.group(0), m_ci.group("lo"), m_ci.group("hi")
                    else:
                        continue

                    key = (page_0idx, est_s, lo_s, hi_s)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    findings.extend(
                        self._evaluate_ratio_ci(
                            doc=doc,
                            metric=metric_lbl,
                            est_s=est_s,
                            lo_s=lo_s,
                            hi_s=hi_s,
                            p_op=p_op,
                            p_s=p_s,
                            page_0idx=page_0idx,
                            location=loc,
                            snippet=row_snip,
                            exact_ci_guard=table_exact_guard or bool(_EXACT_CI_GUARD_RE.search(row_snip)),
                        )
                    )

        return findings

    def _evaluate_ratio_ci(
        self,
        *,
        doc: ParsedDoc,
        metric: str,
        est_s: str,
        lo_s: str,
        hi_s: str,
        p_op: str | None,
        p_s: str | None,
        page_0idx: int,
        location: str,
        snippet: str,
        exact_ci_guard: bool,
    ) -> list[Finding]:
        try:
            est = float(est_s)
            lo = float(lo_s)
            hi = float(hi_s)
        except ValueError:
            return []
        if est <= 0.0 or lo <= 0.0 or hi <= 0.0:
            return []

        u_est = 0.5 * (10 ** (-_decimal_places(est_s)))
        u_lo = 0.5 * (10 ** (-_decimal_places(lo_s)))
        u_hi = 0.5 * (10 ** (-_decimal_places(hi_s)))

        out: list[Finding] = []

        if (lo - u_lo > hi + u_hi) or (est + u_est < lo - u_lo) or (est - u_est > hi + u_hi):
            out.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=f"Impossible {metric} confidence interval: {metric}={est_s} outside 95% CI ({lo_s}–{hi_s})",
                    evidence=(
                        f"Reported {metric} = {est_s} does not lie within its 95% CI [{lo_s}, {hi_s}]. "
                        f"Context: \"{snippet}\""
                    ),
                    location=location,
                    raw={
                        "kind": "stat_consistency",
                        "check": "effect_ci_bracket_violation",
                        "page": page_0idx,
                        "metric": metric,
                        "estimate": est,
                        "ci_low": lo,
                        "ci_high": hi,
                        "snippet": snippet,
                        "context_snippet": snippet[:240],
                        "test_statistic": f"{metric} = {est_s} (95% CI {lo_s}-{hi_s})",
                    },
                )
            )
            return out

        if not exact_ci_guard and hi > lo:
            hw = 0.5 * (math.log(hi) - math.log(lo))
            if hw >= 0.04:
                log_est_lo = math.log(max(est - u_est, 1e-12))
                log_est_hi = math.log(est + u_est)
                mid_lo = 0.5 * (math.log(max(lo - u_lo, 1e-12)) + math.log(max(hi - u_hi, 1e-12)))
                mid_hi = 0.5 * (math.log(lo + u_lo) + math.log(hi + u_hi))
                gap = max(0.0, log_est_lo - mid_hi, mid_lo - log_est_hi)
                rel_asym = gap / hw
                if rel_asym > 0.15 and gap > 0.03:
                    sev_sym: Severity = "high" if (rel_asym > 0.25 and gap > 0.05) else "medium"
                    expected_est = math.sqrt(lo * hi)
                    out.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=sev_sym,
                            title=(
                                f"Asymmetric log-scale 95% CI for {metric}={est_s} ({lo_s}–{hi_s}); "
                                f"geometric midpoint={expected_est:.2f}"
                            ),
                            evidence=(
                                f"On the log scale, {metric}={est_s} deviates from the midpoint of "
                                f"95% CI [{lo_s}, {hi_s}] (expected geometric mean ≈ {expected_est:.3f}) "
                                f"by {rel_asym * 100:.1f}% of the half-width beyond rounding bounds. "
                                f"Context: \"{snippet}\""
                            ),
                            location=location,
                            raw={
                                "kind": "stat_consistency",
                                "check": "effect_ci_log_asymmetry",
                                "page": page_0idx,
                                "metric": metric,
                                "estimate": est,
                                "expected_midpoint": round(expected_est, 4),
                                "ci_low": lo,
                                "ci_high": hi,
                                "rel_asymmetry": round(rel_asym, 4),
                                "snippet": snippet,
                                "context_snippet": snippet[:240],
                                "test_statistic": f"{metric} = {est_s} (95% CI {lo_s}-{hi_s})",
                            },
                        )
                    )

        if p_s is not None and hi > lo:
            try:
                p_rep = float(p_s if not p_s.startswith(".") else "0" + p_s)
            except ValueError:
                p_rep = -1.0
            if 0.0 <= p_rep <= 1.0:
                z95 = 1.95996398454
                se_nom = (math.log(hi) - math.log(lo)) / (2.0 * z95)
                se_min = max((math.log(max(hi - u_hi, 1e-12)) - math.log(lo + u_lo)) / (2.0 * z95), 1e-9)
                se_max = max((math.log(hi + u_hi) - math.log(max(lo - u_lo, 1e-12))) / (2.0 * z95), 1e-9)

                if est - u_est <= 1.0 <= est + u_est:
                    abs_log_min = 0.0
                else:
                    abs_log_min = min(abs(math.log(max(est - u_est, 1e-12))), abs(math.log(est + u_est)))
                abs_log_max = max(abs(math.log(max(est - u_est, 1e-12))), abs(math.log(est + u_est)))

                p_wald_lo = float(2.0 * _norm_sf(abs_log_max / se_min))
                p_wald_hi = float(2.0 * _norm_sf(abs_log_min / se_max))
                p_wald_nom = float(2.0 * _norm_sf(abs(math.log(est)) / max(se_nom, 1e-9)))

                op = p_op or "="
                decision_reversal = (
                    (op in ("=", ">", "≥") and p_rep > 0.06 and p_wald_hi < 0.04 and (lo > 1.02 or hi < 0.98))
                    or (op in ("=", "<", "≤") and p_rep < 0.04 and p_wald_lo > 0.08 and lo < 0.97 and hi > 1.03)
                )
                severe_mismatch = (
                    op == "="
                    and abs(p_rep - p_wald_nom) > 0.05
                    and (p_rep < p_wald_lo * 0.2 or p_rep > min(1.0, p_wald_hi * 5.0))
                )
                if decision_reversal or severe_mismatch:
                    out.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="high",
                            title=(
                                f"{metric} 95% CI ({lo_s}–{hi_s}) contradicts reported p {op} {p_s} "
                                f"(Wald p ≈ {p_wald_nom:.4g})"
                            ),
                            evidence=(
                                f"For {metric}={est_s} (95% CI {lo_s}–{hi_s}), Wald recomputation gives "
                                f"p ≈ {p_wald_nom:.4g} (rounding interval [{p_wald_lo:.4g}, {p_wald_hi:.4g}]), "
                                f"contradicting reported p {op} {p_s}"
                                + (" with α=0.05 significance reversal." if decision_reversal else ".")
                                + f" Context: \"{snippet}\""
                            ),
                            location=location,
                            raw={
                                "kind": "stat_consistency",
                                "check": "effect_ci_pvalue_contradiction",
                                "page": page_0idx,
                                "metric": metric,
                                "estimate": est,
                                "ci_low": lo,
                                "ci_high": hi,
                                "reported_p": p_rep,
                                "computed_p": round(p_wald_nom, 6),
                                "decision_reversal": decision_reversal,
                                "decision_error": bool(decision_reversal),
                                "test_statistic": f"{metric} = {est_s} (95% CI {lo_s}-{hi_s})",
                                "snippet": snippet,
                                "context_snippet": snippet[:240],
                            },
                        )
                    )

        return out

    def _check_kn_percentage_arithmetic(
        self,
        doc: ParsedDoc,
        page_texts: dict[int, str],
    ) -> list[Finding]:
        findings: list[Finding] = []
        seen: set[tuple[int, int, int, str]] = set()

        def _check_match(
            k_s: str,
            n_s: str,
            pct_s: str,
            has_pct_symbol: bool,
            page_0idx: int,
            location: str,
            snippet: str,
            table_pct_hint: bool = False,
        ) -> None:
            k = int(k_s)
            n = int(n_s)
            rep_pct = float(pct_s)
            if not (2 <= n <= 50000 and 0 <= k <= n):
                return
            if not (0.0 <= rep_pct <= 100.0):
                return
            if not has_pct_symbol:
                if n < 5 or (not table_pct_hint and "%" not in snippet and "percent" not in snippet.lower()):
                    return

            d = _decimal_places(pct_s)
            expected = 100.0 * k / n
            slack = 0.5 * (10 ** (-d)) + 0.05
            gap = abs(expected - rep_pct)
            if gap <= slack or gap < 0.3:
                return

            key = (page_0idx, k, n, pct_s)
            if key in seen:
                return
            seen.add(key)

            sev: Severity = "high" if gap >= 2.0 else "medium"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=sev,
                    title=f"Percentage arithmetic error: {k}/{n} reported as {pct_s}% (expected {expected:.2f}%)",
                    evidence=(
                        f"Fraction {k}/{n} equals {expected:.2f}%, differing from reported {pct_s}% "
                        f"by {gap:.2f} percentage points (exceeding rounding slack ±{slack:.2f}%). "
                        f"Context: \"{snippet}\""
                    ),
                    location=location,
                    raw={
                        "kind": "stat_consistency",
                        "check": "kn_percentage_mismatch",
                        "page": page_0idx,
                        "k": k,
                        "n": n,
                        "reported": rep_pct,
                        "expected": round(expected, 4),
                        "gap_pct": round(gap, 4),
                        "snippet": snippet,
                        "context_snippet": snippet[:240],
                        "test_statistic": f"{k}/{n} = {pct_s}%",
                    },
                )
            )

        for page_idx in sorted(page_texts):
            text = page_texts[page_idx]
            loc = f"Page {page_idx + 1}"
            for m in _KN_PCT_RE.finditer(text):
                _check_match(
                    m.group("k"),
                    m.group("n"),
                    m.group("pct"),
                    bool(m.group("sym")),
                    page_idx,
                    loc,
                    _snippet(text, m.start(), m.end(), 80),
                )
            for m in _PCT_KN_RE.finditer(text):
                _check_match(
                    m.group("k"),
                    m.group("n"),
                    m.group("pct"),
                    True,
                    page_idx,
                    loc,
                    _snippet(text, m.start(), m.end(), 80),
                )

        for table in doc.tables or []:
            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            loc = (
                f"Page {page_0idx + 1} (Table {table.table_id})"
                if table.source_kind == "pdf_native"
                else f"Table {table.table_id}"
            )
            headers = [str(h or "") for h in (table.headers or [])]
            for row in table.rows or []:
                row_snip = " | ".join(str(c or "") for c in row)[:200]
                for c_idx, cell in enumerate(row):
                    s = str(cell or "")
                    h_hint = c_idx < len(headers) and ("%" in headers[c_idx] or "percent" in headers[c_idx].lower())
                    for m in _KN_PCT_RE.finditer(s):
                        _check_match(
                            m.group("k"),
                            m.group("n"),
                            m.group("pct"),
                            bool(m.group("sym")),
                            page_0idx,
                            loc,
                            row_snip,
                            table_pct_hint=h_hint,
                        )
                    for m in _PCT_KN_RE.finditer(s):
                        _check_match(
                            m.group("k"),
                            m.group("n"),
                            m.group("pct"),
                            True,
                            page_0idx,
                            loc,
                            row_snip,
                            table_pct_hint=h_hint,
                        )

        return findings

    def _check_consort_and_conservation(
        self,
        doc: ParsedDoc,
        page_texts: dict[int, str],
    ) -> list[Finding]:
        findings: list[Finding] = []

        for page_idx in sorted(page_texts):
            text = page_texts[page_idx]
            for m_a in _CONSORT_ASSESSED_RE.finditer(text):
                a_val = int(m_a.group("a1") or m_a.group("a2"))
                win_start = max(0, m_a.start() - 40)
                win_end = min(len(text), m_a.end() + 450)
                window = text[win_start:win_end]

                m_e = _CONSORT_EXCLUDED_RE.search(window)
                m_r = _CONSORT_RANDOMIZED_RE.search(window)
                if not (m_e and m_r):
                    continue
                e_val = int(m_e.group("e1") or m_e.group("e2"))
                r_val = int(m_r.group("r1") or m_r.group("r2"))
                if a_val <= 0:
                    continue
                expected_r = a_val - e_val
                if expected_r != r_val:
                    snip = re.sub(r"\s+", " ", window[:260]).strip()
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="high",
                            title=(
                                f"CONSORT flow arithmetic error: {a_val} assessed - {e_val} excluded "
                                f"= {expected_r} != {r_val} randomized"
                            ),
                            evidence=(
                                f"Participant flow reports {a_val} assessed for eligibility, {e_val} excluded, "
                                f"and {r_val} randomized/allocated, violating A - E = R ({a_val} - {e_val} = {expected_r}). "
                                f"Context: \"{snip}\""
                            ),
                            location=f"Page {page_idx + 1}",
                            raw={
                                "kind": "stat_consistency",
                                "check": "consort_flow_mismatch",
                                "page": page_idx,
                                "assessed": a_val,
                                "excluded": e_val,
                                "reported": r_val,
                                "expected": expected_r,
                                "snippet": snip,
                                "context_snippet": snip[:240],
                            },
                        )
                    )

        for table in doc.tables or []:
            headers = [str(h or "").strip() for h in (table.headers or [])]
            rows = table.rows or []
            if len(rows) < 2:
                continue
            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            loc = (
                f"Page {page_0idx + 1} (Table {table.table_id})"
                if table.source_kind == "pdf_native"
                else f"Table {table.table_id}"
            )

            col_total_n: dict[int, int] = {}
            total_row_idx: int | None = None
            for c_idx, h in enumerate(headers):
                m_n = _ARM_N_RE.search(h)
                if m_n:
                    col_total_n[c_idx] = int(m_n.group(1))

            for r_idx, row in enumerate(rows):
                if not row:
                    continue
                lbl = str(row[0] or "").strip().lower()
                if re.fullmatch(r"total(?:\s*\(?n\)?|\s*\(?100%?\)?)?", lbl):
                    total_row_idx = r_idx
                    for c_idx in range(1, len(row)):
                        mc = _COUNT_LEADING_RE.match(str(row[c_idx] or ""))
                        if mc:
                            col_total_n[c_idx] = int(mc.group(1))

            labels_lower = [str(r[0] or "").strip().lower() if r else "" for r in rows]
            has_other_sex = any(
                re.search(r"\b(?:other|unknown|missing|non-?binary|unspecified)\b", lbl) for lbl in labels_lower
            )
            if not has_other_sex:
                for pair_a, pair_b in (("male", "female"), ("men", "women")):
                    idx_a = next((i for i, l in enumerate(labels_lower) if re.fullmatch(rf"{pair_a}s?", l)), None)
                    idx_b = next((i for i, l in enumerate(labels_lower) if re.fullmatch(rf"{pair_b}s?", l)), None)
                    if idx_a is not None and idx_b is not None:
                        for c_idx, expected_n in col_total_n.items():
                            if expected_n < 2 or c_idx >= len(rows[idx_a]) or c_idx >= len(rows[idx_b]):
                                continue
                            ma = _COUNT_LEADING_RE.match(str(rows[idx_a][c_idx] or ""))
                            mb = _COUNT_LEADING_RE.match(str(rows[idx_b][c_idx] or ""))
                            if ma and mb:
                                ca, cb = int(ma.group(1)), int(mb.group(1))
                                if ca + cb != expected_n:
                                    col_name = headers[c_idx] if c_idx < len(headers) else f"col {c_idx + 1}"
                                    findings.append(
                                        Finding.make(
                                            trace_id=doc.trace_id,
                                            detector=self.name,
                                            severity="high",
                                            title=(
                                                f"Exhaustive category counts ({pair_a}+{pair_b}={ca + cb}) "
                                                f"do not sum to N={expected_n} in {col_name}"
                                            ),
                                            evidence=(
                                                f"In Table {table.table_id} ({col_name}), {pair_a}={ca} and "
                                                f"{pair_b}={cb} sum to {ca + cb} instead of reported Total N={expected_n}."
                                            ),
                                            location=loc,
                                            raw={
                                                "kind": "stat_consistency",
                                                "check": "categorical_sum_mismatch",
                                                "page": page_0idx,
                                                "table_id": table.table_id,
                                                "column": col_name,
                                                "reported": ca + cb,
                                                "expected": expected_n,
                                                "categories": {pair_a: ca, pair_b: cb},
                                            },
                                        )
                                    )

            if total_row_idx is not None and 2 <= total_row_idx <= 12:
                comp_rows = rows[:total_row_idx]
                for c_idx in range(1, len(rows[total_row_idx])):
                    tot_cell = str(rows[total_row_idx][c_idx] or "").strip()
                    mt_cnt = _COUNT_LEADING_RE.match(tot_cell)
                    if not mt_cnt:
                        continue
                    tot_n = int(mt_cnt.group(1))
                    if tot_n < 2:
                        continue
                    comp_counts: list[int] = []
                    all_counts = True
                    for r in comp_rows:
                        if c_idx >= len(r):
                            all_counts = False
                            break
                        mc = _COUNT_LEADING_RE.match(str(r[c_idx] or ""))
                        if not mc:
                            all_counts = False
                            break
                        comp_counts.append(int(mc.group(1)))
                    if all_counts and comp_counts and sum(comp_counts) != tot_n:
                        col_name = headers[c_idx] if c_idx < len(headers) else f"col {c_idx + 1}"
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity="high",
                                title=(
                                    f"Table component counts sum to {sum(comp_counts)} != Total {tot_n} "
                                    f"in {col_name}"
                                ),
                                evidence=(
                                    f"In Table {table.table_id} ({col_name}), the {len(comp_counts)} rows above "
                                    f"'Total' sum to {sum(comp_counts)} ({comp_counts}), disagreeing with "
                                    f"reported Total={tot_n}."
                                ),
                                location=loc,
                                raw={
                                    "kind": "stat_consistency",
                                    "check": "table_total_sum_mismatch",
                                    "page": page_0idx,
                                    "table_id": table.table_id,
                                    "column": col_name,
                                    "reported": sum(comp_counts),
                                    "expected": tot_n,
                                    "component_counts": comp_counts,
                                },
                            )
                        )

        return findings
