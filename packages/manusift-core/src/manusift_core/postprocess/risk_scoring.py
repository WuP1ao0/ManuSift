"""Calibrated non-negative forensic risk scoring (P1.2).

Replaces naive unweighted ``medium >= 3`` suspect counting (which marked ~30-38%
of clean hard negatives as ``suspect``) with Empirical-Bayes smoothed non-negative
detector weights learned strictly on ``dev_60 + calib_20`` (zero ``val_20`` access,
zero PDF metadata/producer/file-size shortcuts) and ``log1p`` per-channel saturation.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Iterable

from ..contracts import Finding
from .finding_aggregation import Issue

# Empirical-Bayes shrunk non-negative log-odds weights fitted strictly on
# bench_500 dev_60 + calib_20 (800 papers, alpha=6.0). Zero metadata features;
# zero-lift / negative-lift medium channels (e.g. PDF table_relationships,
# vertical_gel_seam, texture_overlap) receive weight 0.0.
CALIBRATED_MEDIUM_WEIGHTS: dict[str, float] = {
    "source_data_consistency": 0.619,
    "table_highlight_focus": 0.619,
    "paper_mill_authorship": 0.593,
    "image_forensics::rotated_texture_overlap": 0.559,
    "image_forensics::cross_image_sift": 0.495,
    "bio_misidentified_cell_lines": 0.411,
    "forest_plot": 0.395,
    "figure_grim": 0.378,
    "stat_grim": 0.343,
    "image_forensics::near_texture_overlap": 0.314,
    "image_sift_copymove": 0.314,
    "bio_nucleotide_reagent_screen": 0.293,
    "pdf_vector_curve_duplication": 0.293,
    "table_benford": 0.293,
    "panel_duplicate": 0.286,
    "image_dup": 0.220,
    "text_tortured_phrases": 0.215,
    "image_forensics::full_image_duplicate": 0.173,
    "stat_pvalue_pileup": 0.157,
    "table_file_metadata": 0.157,
    "xlsx_xml_formula_forensics": 0.157,
    "data_availability_concern": 0.156,
    "image_forensics::sift_copy_move": 0.139,
    "image_forensics::panel_sift_match": 0.136,
    "page_raster_dup": 0.090,
}

# Threshold calibrated on dev_60 + calib_20 to slash clean hard-negative
# suspect rate from ~30% -> ~4% while preserving high-precision review recall.
DEFAULT_SUSPECT_RISK_THRESHOLD: float = 2.0


def _finding_channel_key(f: Finding) -> str:
    det = str(f.detector or "").strip().lower()
    raw = f.raw if isinstance(f.raw, dict) else {}
    if det == "image_forensics":
        kind = str(raw.get("kind") or raw.get("check") or "").strip().lower()
        if kind:
            return f"image_forensics::{kind}"
    return det


def compute_calibrated_medium_risk(findings: Iterable[Finding]) -> tuple[float, dict[str, float]]:
    """Return ``(total_medium_risk, per_channel_contributions)`` with ``log1p`` saturation."""
    counts: Counter[str] = Counter()
    for f in findings:
        if str(f.severity or "") == "medium":
            counts[_finding_channel_key(f)] += 1
    contrib: dict[str, float] = {}
    total = 0.0
    for ch, cnt in sorted(counts.items()):
        w = CALIBRATED_MEDIUM_WEIGHTS.get(ch, 0.0)
        if w > 0.0:
            c_val = w * math.log1p(cnt)
            contrib[ch] = round(c_val, 4)
            total += c_val
    return round(total, 4), contrib


def compute_calibrated_verdict(
    issues: list[Issue],
    findings: list[Finding] | None = None,
    *,
    suspect_risk_threshold: float = DEFAULT_SUSPECT_RISK_THRESHOLD,
    suspect_medium_threshold: int | None = None,
) -> tuple[str, float]:
    """Compute ``(verdict, score)`` using calibrated non-negative risk weights.

    - ``flagged`` whenever ``>= 1`` calibrated ``high`` issue exists.
    - When ``findings`` is supplied (standard ``run_screening`` path), ``suspect``
      triggers when the calibrated weighted medium risk ``>= suspect_risk_threshold``
      (cutting false ``suspect`` alerts ~7.5x on clean hard negatives).
    - When ``findings`` is omitted (direct ``compute_verdict(issues)`` callers),
      falls back gracefully to issue-level calibrated detector weights or explicit
      ``suspect_medium_threshold``.
    """
    h = sum(1 for i in issues if i.severity == "high")
    l = sum(1 for i in issues if i.severity == "low")

    if findings is not None:
        med_risk, _ = compute_calibrated_medium_risk(findings)
        if h >= 1:
            verdict = "flagged"
        elif suspect_medium_threshold is not None:
            m_cnt = sum(1 for i in issues if i.severity == "medium")
            verdict = "suspect" if m_cnt >= suspect_medium_threshold else "clean"
        else:
            verdict = "suspect" if med_risk >= suspect_risk_threshold else "clean"
        raw_risk = 4.0 * h + med_risk + 0.02 * l
    else:
        m_issues = [i for i in issues if i.severity == "medium"]
        m_cnt = len(m_issues)
        thresh = 3 if suspect_medium_threshold is None else suspect_medium_threshold
        med_risk = 0.0
        for iss in m_issues:
            # Best known positive-lift detector weight for this issue (default 0.30 for custom/synthetic issues)
            w_best = max(
                (CALIBRATED_MEDIUM_WEIGHTS.get(str(d).lower(), 0.30) for d in (iss.detectors or ())),
                default=0.30,
            )
            med_risk += w_best * math.log1p(max(1, int(getattr(iss, "member_count", 1))))
        if h >= 1:
            verdict = "flagged"
        elif suspect_medium_threshold is not None:
            verdict = "suspect" if m_cnt >= thresh else "clean"
        else:
            verdict = "suspect" if (m_cnt >= 3 and med_risk >= 1.5) else "clean"
        raw_risk = 4.0 * h + med_risk + 0.02 * l

    score = round(1.0 - math.exp(-raw_risk / 3.0), 4) if raw_risk > 0.0 else 0.0
    return verdict, score
