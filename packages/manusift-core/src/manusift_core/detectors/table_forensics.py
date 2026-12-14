"""Table-data forgery suite (near-dup, cross-copy, file meta, orchestrator).

Complements ``table_stats`` (Benford / exact dup / outlier / round-bias)
and ``table_relationships``. Designed as the tabular counterpart of
``image_forensics``: multi-signal, explainable, severity-gated.
"""
from __future__ import annotations

import json
import math
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from ..contracts import Finding, ParsedDoc
from ..path_utils import existing_file_path
from ..table_coords import (
    MAX_ALIGNED_PAIRS,
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    make_aligned_pair,
    make_cell_highlight,
)
from .base import DetectorResult
from .table_stats import (
    BenfordDetector,
    DuplicateRowDetector,
    OutlierDetector,
    RoundBiasDetector,
    _coerce_number,
    _format_table_label,
    _safe_tables,
)

# Keywords that strongly suggest instrument bins / non-scale-free data
# where Benford's law does not apply (DLS, NTA, histograms, etc.).
_INSTRUMENT_KEYWORDS = re.compile(
    r"(?i)\b("
    r"dls|nta|nanoparticle\s*track|dynamic\s*light\s*scatter|"
    r"size\s*distrib|particle\s*size|diameter|"
    r"zeta\s*potential|histogram|bin(ned|ning)?|wavelength|"
    r"flow\s*cytom|fcs|fluorescence\s*intens|"
    r"mass\s*spectrom|mz|retention\s*time|chromatog"
    r")\b"
)

# Particle-size distribution figure/sheet context (Nature-style Source Data).
# e.g. Fig.S1a–f, Sfig.2 — often DLS/NTA multi-channel exports without
# the word "DLS" in the column header.
_PSD_CONTEXT = re.compile(
    r"(?i)("
    r"fig\.?\s*s0*1[a-f]\b|"  # Fig.S1a … Fig.S1f
    r"figure\s*s0*1[a-f]\b|"
    r"sfig\.?\s*2\b|"  # Sfig.2 packing of S1 panels
    r"supp(lementary)?\.?\s*fig\.?\s*2\b|"
    r"particle\s*size|size\s*distrib|psd\b"
    r")"
)

# DLS / PSD channel columns: intensity / number / volume (± %).
# Matched against header primarily; also against full label when PSD context.
_DLS_CHANNEL = re.compile(
    r"(?i)("
    r"\bintensity\b|\bintens\.?\b|"
    r"\bnumber\b|\bnum\.?\b|\bcount\b|"
    r"\bvolume\b|\bvol\.?\b|"
    r"%\s*(intensity|number|volume)|(intensity|number|volume)\s*%|"
    r"size\s*\(?\s*nm\s*\)?|diameter\s*\(?\s*nm\s*\)?|"
    r"\bd\.?\s*nm\b|\bdh\b|\bz[-\s]?average\b"
    r")"
)

# Explicit DLS/NTA toolkit phrases (always gate).
_DLS_EXPLICIT = re.compile(
    r"(?i)\b("
    r"dls|dynamic\s*light\s*scatter|nta|"
    r"nanoparticle\s*track(ing)?\s*analy"
    r")\b"
)

# Minimum sample sizes and magnitude span for Benford applicability.
BENFORD_MIN_N = 100
BENFORD_RELIABLE_N = 100
BENFORD_MIN_LOG10_SPAN = 1.5


def _looks_like_size_bin_axis(values: list[float] | None) -> bool:
    """True if values look like DLS size bins (monotone, small positive steps)."""
    if not values or len(values) < BENFORD_MIN_N:
        return False
    pos = [v for v in values if v >= 0]
    if len(pos) < BENFORD_MIN_N:
        return False
    # Mostly non-decreasing
    rises = sum(1 for i in range(1, len(pos)) if pos[i] >= pos[i - 1] - 1e-12)
    if rises / (len(pos) - 1) < 0.95:
        return False
    # Span typically within a few decades of nm-scale bins, start near 0
    if pos[0] > 50:
        return False
    # Median step small relative to range (histogram axis)
    steps = [pos[i] - pos[i - 1] for i in range(1, min(len(pos), 200))]
    steps = [s for s in steps if s >= 0]
    if not steps:
        return False
    med = sorted(steps)[len(steps) // 2]
    span = pos[-1] - pos[0]
    if span <= 0:
        return False
    # Many tiny equal-ish steps → bin axis
    return med <= max(0.05 * span, 5.0) and span < 1e6


def assess_benford_applicability(
    *,
    n: int,
    values: list[float] | None = None,
    fig_name: str = "",
    sheet_name: str = "",
    header: str = "",
    observed_counts: list[int] | None = None,
    sibling_headers: list[str] | None = None,
) -> dict[str, Any]:
    """Return applicability verdict for a Benford test column.

    Keys:
      applicable (bool) — if False, detector should not emit a finding
      max_severity (str) — cap severity when applicable
      reasons (list[str]) — human-readable explainers
      flags (list[str]) — machine tags (instrument_binning, small_n, …)
    """
    reasons: list[str] = []
    flags: list[str] = []
    max_sev = "high"

    if n < BENFORD_MIN_N:
        return {
            "applicable": False,
            "max_severity": "low",
            "reasons": [
                f"n={n} < {BENFORD_MIN_N}; Benford test has no power"
            ],
            "flags": ["small_n"],
        }

    if n < BENFORD_RELIABLE_N:
        max_sev = "medium"
        reasons.append(
            f"n={n} < {BENFORD_RELIABLE_N}; severity capped at medium"
        )
        flags.append("moderate_n")

    fig = fig_name or ""
    sheet = sheet_name or ""
    hdr = header or ""
    label_blob = " ".join([fig, sheet, hdr])
    siblings = " ".join(sibling_headers or [])
    context_blob = " ".join([label_blob, siblings])

    psd_ctx = bool(_PSD_CONTEXT.search(label_blob) or _PSD_CONTEXT.search(siblings))
    dls_explicit = bool(_DLS_EXPLICIT.search(context_blob))
    channel_in_header = bool(_DLS_CHANNEL.search(hdr))
    channel_in_label = bool(_DLS_CHANNEL.search(label_blob))

    # --- DLS intensity / number / volume (and size-axis) hard gate ---
    # Residual high-severity false positives on Nature Source Data often
    # come from Fig.S1b/d/e columns whose headers are bare "intensity" /
    # "number" / "volume" or missing, with only fig_name=Fig.S1*.
    if dls_explicit:
        max_sev = "low"
        reasons.append(
            "explicit DLS/NTA wording in labels; Benford not applicable "
            "to instrument channel outputs"
        )
        flags.append("dls_explicit")

    if psd_ctx:
        max_sev = "low"
        reasons.append(
            "figure/sheet is a particle-size distribution panel "
            "(e.g. Fig.S1a–f / Sfig.2); DLS/NTA-style channels "
            "systematically violate Benford"
        )
        flags.append("psd_figure_context")

    if channel_in_header and (psd_ctx or dls_explicit or _INSTRUMENT_KEYWORDS.search(context_blob)):
        max_sev = "low"
        reasons.append(
            f"column header looks like a DLS/PSD channel ({hdr!r}: "
            "intensity/number/volume/size); cap severity at low"
        )
        flags.append("dls_channel")
    elif channel_in_header and not psd_ctx:
        # Bare "intensity"/"number"/"volume" without PSD context: still
        # downgrade (common DLS export), but keep as low not silent.
        max_sev = "low"
        reasons.append(
            f"column header matches DLS-style channel name ({hdr!r}); "
            "Benford false-positive risk high for intensity/number/volume"
        )
        flags.append("dls_channel_header")

    # Size-bin axis (first column of DLS export): 0, 0.008, 0.016, …
    if _looks_like_size_bin_axis(values):
        max_sev = "low"
        reasons.append(
            "values look like a size-bin axis (monotone small steps); "
            "not multi-scale free data for Benford"
        )
        flags.append("size_bin_axis")

    if _INSTRUMENT_KEYWORDS.search(label_blob):
        max_sev = "low"
        reasons.append(
            "column/fig/sheet name suggests instrument bins or "
            "bounded measurement (DLS/NTA/histogram/etc.); "
            "Benford often false-positive here"
        )
        flags.append("instrument_keyword")

    # Uniform mid-digit pattern (classic DLS intensity bins).
    if observed_counts and len(observed_counts) == 9:
        mid = observed_counts[1:]  # digits 2-9
        if mid and min(mid) > 0:
            mean_mid = sum(mid) / len(mid)
            if mean_mid > 0:
                cv = (statistics_pstdev(mid) / mean_mid) if mean_mid else 0.0
                # Very flat mid-digit counts + large n → binning
                if cv < 0.08 and n >= 200:
                    max_sev = "low"
                    reasons.append(
                        "leading-digit mid-bin counts nearly uniform "
                        f"(cv={cv:.3f}); likely instrument histogram bins"
                    )
                    flags.append("instrument_binning_pattern")
        # Dominant leading digit + PSD/DLS context → still low
        total = sum(observed_counts) or 1
        top = max(observed_counts)
        if top / total >= 0.45 and (psd_ctx or dls_explicit or "dls_channel" in flags):
            max_sev = "low"
            if "dls_skewed_channel" not in flags:
                reasons.append(
                    f"leading digit heavily skewed ({top}/{total}) under "
                    "DLS/PSD context; typical of intensity/number/volume channels"
                )
                flags.append("dls_skewed_channel")

    # Values confined to a narrow positive range (<1.5 orders of magnitude)
    # mathematically never follow Benford's law — suppress completely.
    if values:
        pos = [v for v in values if v > 0]
        if len(pos) < BENFORD_MIN_N:
            return {
                "applicable": False,
                "max_severity": "low",
                "reasons": [
                    f"only {len(pos)} positive values (< {BENFORD_MIN_N}); "
                    "Benford not applicable"
                ],
                "flags": ["small_n"],
            }
        logs = [math.log10(v) for v in pos]
        span = max(logs) - min(logs)
        if span < BENFORD_MIN_LOG10_SPAN:
            return {
                "applicable": False,
                "max_severity": "low",
                "reasons": [
                    f"values span <{BENFORD_MIN_LOG10_SPAN} orders of magnitude "
                    f"(log10 span={span:.2f}); Benford assumes multi-scale free data"
                ],
                "flags": ["narrow_magnitude"],
            }
        # DLS intensity often spans >1.5 decades but is still instrument output
        if span < 2.5 and (psd_ctx or dls_explicit or channel_in_header):
            max_sev = "low"
            reasons.append(
                f"values span only {span:.2f} decades under DLS/PSD "
                "context; treat as instrument channel not free-scale data"
            )
            flags.append("limited_magnitude_dls")

    return {
        "applicable": True,
        "max_severity": max_sev,
        "reasons": reasons,
        "flags": flags,
    }


def statistics_pstdev(xs: list[float | int]) -> float:
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _cap_severity(sev: str, max_sev: str) -> str:
    order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    if order.get(sev, 0) <= order.get(max_sev, 2):
        return sev
    return max_sev


def _row_key(row: list[Any]) -> tuple[str, ...]:
    return tuple(str(c).strip() for c in row)


def _row_hamming(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    n = max(len(a), len(b))
    diffs = 0
    for i in range(n):
        av = a[i] if i < len(a) else ""
        bv = b[i] if i < len(b) else ""
        if av != bv:
            diffs += 1
    return diffs


MAX_ROWS_NEAR_DUP = 600
MAX_SECONDS_NEAR_DUP = 1.5
MAX_CANDIDATE_PAIRS_PER_TABLE = 15_000
MAX_SECONDS_CROSS_COPY = 1.5
MAX_SECONDS_FILE_METADATA = 1.5
MAX_META_SHEETS_PER_WORKBOOK = 16
MAX_SHEET_XML_SCAN_BYTES = 1_000_000
MAX_TOTAL_XML_SCAN_BYTES = 4_000_000


def _row_hamming_le2(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    """Return exact Hamming distance when <= 2, else 3 (early-exit)."""
    diffs = 0
    for av, bv in zip(a, b):
        if av != bv:
            diffs += 1
            if diffs > 2:
                return 3
    return diffs


def _table_id_of(table: Any) -> str | None:
    tid = str(getattr(table, "table_id", "") or "").strip()
    return tid or None


def _first_numeric_col(row: list[Any] | tuple[str, ...]) -> int:
    for idx, cell in enumerate(row):
        if _coerce_number(cell) is not None:
            return idx
    for idx, cell in enumerate(row):
        if str(cell).strip():
            return idx
    return 0


class NearDuplicateRowDetector:
    """Flag rows that differ by only 1–2 cells (copy-paste + tweak).

    Requires >= 5 total columns and >= 4 matching numeric cells (ignoring
    categorical grouping columns) so 3-column replicate tables like
    ``Group | Day | Measurement`` never false-positive.

    Uses exact 3-block pigeonhole signature bucketing: any two rows of equal
    width that differ in <= 2 positions MUST match identically on at least
    one of the 3 disjoint column slices (``0::3``, ``1::3``, ``2::3``). This
    gives O(R) average-case indexing with 100% recall on Hamming <= 2 pairs,
    plus a hard per-document wall-clock budget (1.5 s).
    """

    name = "table_near_duplicate_row"
    # Cap rows compared per table & pairwise work for large tables.
    MAX_ROWS = MAX_ROWS_NEAR_DUP
    MAX_PAIRS_REPORTED = 25
    MIN_TOTAL_COLS = 5
    MIN_MATCHING_NUMERIC_CELLS = 4

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        deadline = time.perf_counter() + MAX_SECONDS_NEAR_DUP
        rows_capped = 0
        tables_row_capped = 0
        budget_exceeded = False
        candidate_cap_hit = False
        for t_index, table in enumerate(_safe_tables(doc)):
            if time.perf_counter() >= deadline:
                budget_exceeded = True
                break
            rows = getattr(table, "rows", []) or []
            if len(rows) < 2:
                continue
            # Drop exact duplicates from near-dup scan (exact has its own det),
            # stopping once we have MAX_ROWS unique rows.
            seen_keys: set[tuple[str, ...]] = set()
            sample: list[tuple[str, ...]] = []
            sample_orig_rows: list[int] = []
            for r_pos, r in enumerate(rows):
                k = _row_key(r)
                if k not in seen_keys:
                    if len(sample) >= self.MAX_ROWS:
                        rows_capped += len(rows) - r_pos
                        tables_row_capped += 1
                        break
                    seen_keys.add(k)
                    sample.append(k)
                    sample_orig_rows.append(r_pos)
            if len(sample) < 2:
                continue
            min_cols = min(len(k) for k in sample)
            if min_cols < self.MIN_TOTAL_COLS:
                continue
            width = max(len(k) for k in sample)
            padded: list[tuple[str, ...]] = [
                k if len(k) == width else k + ("",) * (width - len(k))
                for k in sample
            ]
            num_flags: list[list[bool]] = []
            eligible: list[int] = []
            for idx, row in enumerate(padded):
                flags = [(_coerce_number(cell) is not None) for cell in row]
                num_flags.append(flags)
                if sum(flags) >= self.MIN_MATCHING_NUMERIC_CELLS:
                    eligible.append(idx)
            if len(eligible) < 2:
                continue

            # Exact 3-block pigeonhole signature index (100% recall for d <= 2).
            buckets: dict[tuple[int, tuple[str, ...]], list[int]] = defaultdict(list)
            for idx in eligible:
                row = padded[idx]
                buckets[(0, row[0::3])].append(idx)
                buckets[(1, row[1::3])].append(idx)
                buckets[(2, row[2::3])].append(idx)

            # Check smallest multi-row buckets first so genuine near-dup pairs
            # are found immediately even if a table has degenerate sparse buckets.
            multi_buckets = [m for m in buckets.values() if len(m) >= 2]
            multi_buckets.sort(key=len)

            pairs: list[dict[str, Any]] = []
            pair_meta: list[tuple[int, int, list[int], int]] = []
            seen_pairs: set[tuple[int, int]] = set()
            candidate_checks = 0
            budget_hit = False
            for members in multi_buckets:
                if budget_hit or len(pairs) >= self.MAX_PAIRS_REPORTED:
                    break
                m_len = len(members)
                for a_pos in range(m_len):
                    if budget_hit or len(pairs) >= self.MAX_PAIRS_REPORTED:
                        break
                    ia = members[a_pos]
                    row_a = padded[ia]
                    flags_a = num_flags[ia]
                    for b_pos in range(a_pos + 1, m_len):
                        ib = members[b_pos]
                        pair_key = (ia, ib) if ia < ib else (ib, ia)
                        if pair_key in seen_pairs:
                            continue
                        seen_pairs.add(pair_key)
                        candidate_checks += 1
                        if (candidate_checks & 255) == 0 and time.perf_counter() >= deadline:
                            budget_hit = True
                            budget_exceeded = True
                            break
                        if candidate_checks > MAX_CANDIDATE_PAIRS_PER_TABLE:
                            budget_hit = True
                            candidate_cap_hit = True
                            break
                        row_b = padded[ib]
                        d = _row_hamming_le2(row_a, row_b)
                        if 1 <= d <= 2:
                            flags_b = num_flags[ib]
                            shared_num = sum(
                                1
                                for c_idx in range(width)
                                if row_a[c_idx] == row_b[c_idx]
                                and flags_a[c_idx]
                                and flags_b[c_idx]
                            )
                            if shared_num < self.MIN_MATCHING_NUMERIC_CELLS:
                                continue
                            ra_orig = sample_orig_rows[pair_key[0]]
                            rb_orig = sample_orig_rows[pair_key[1]]
                            pad_a = padded[pair_key[0]]
                            pad_b = padded[pair_key[1]]
                            diff_cols = [
                                c_idx
                                for c_idx in range(width)
                                if pad_a[c_idx] != pad_b[c_idx]
                            ]
                            pair_meta.append((ra_orig, rb_orig, diff_cols, shared_num))
                            pairs.append(
                                {
                                    "row_a": list(sample[pair_key[0]])[:12],
                                    "row_b": list(sample[pair_key[1]])[:12],
                                    "diff_cells": d,
                                    "matching_numeric_cells": shared_num,
                                }
                            )
                            if len(pairs) >= self.MAX_PAIRS_REPORTED:
                                break
            if not pairs:
                continue
            label = _format_table_label(table, t_index)
            tid = _table_id_of(table)
            headers = getattr(table, "headers", []) or []
            unique_rows_list: list[int] = []
            seen_row_set: set[int] = set()
            for ra_orig, rb_orig, _dcols, _snum in pair_meta:
                for r_i in (ra_orig, rb_orig):
                    if r_i not in seen_row_set:
                        seen_row_set.add(r_i)
                        unique_rows_list.append(r_i)
            row_indices = unique_rows_list[:MAX_ANNOTATED_ROWS]
            first_diff_col = (
                pair_meta[0][2][0] if pair_meta and pair_meta[0][2] else None
            )
            aligned_pairs: list[dict[str, Any]] = []
            for ra_orig, rb_orig, diff_cols, shared_num in pair_meta[:MAX_ALIGNED_PAIRS]:
                dc0 = diff_cols[0] if diff_cols else None
                col_labels = ", ".join(
                    str(headers[c]).strip()
                    if c < len(headers) and str(headers[c]).strip()
                    else f"col_{c + 1}"
                    for c in diff_cols
                )
                rel_note = (
                    f"diff col(s) {col_labels}; {shared_num} identical numeric cells"
                )
                aligned_pairs.append(
                    make_aligned_pair(
                        left_table=table,
                        right_table=table,
                        left_row_idx=ra_orig,
                        right_row_idx=rb_orig,
                        left_col_idx=dc0,
                        right_col_idx=dc0,
                        relation_note=rel_note,
                    )
                )
            cell_highlights: list[dict[str, Any]] = []
            seen_hl: set[tuple[int, int]] = set()
            for ra_orig, rb_orig, diff_cols, _shared_num in pair_meta:
                if len(cell_highlights) >= MAX_CELL_HIGHLIGHTS:
                    break
                for dc in diff_cols:
                    if (
                        (ra_orig, dc) not in seen_hl
                        and len(cell_highlights) < MAX_CELL_HIGHLIGHTS
                    ):
                        seen_hl.add((ra_orig, dc))
                        cell_highlights.append(
                            make_cell_highlight(
                                table=table,
                                table_id=tid,
                                row_idx=ra_orig,
                                col_idx=dc,
                                role="diff",
                                note=f"differs vs row {rb_orig + 1}",
                            )
                        )
                    if (
                        (rb_orig, dc) not in seen_hl
                        and len(cell_highlights) < MAX_CELL_HIGHLIGHTS
                    ):
                        seen_hl.add((rb_orig, dc))
                        cell_highlights.append(
                            make_cell_highlight(
                                table=table,
                                table_id=tid,
                                row_idx=rb_orig,
                                col_idx=dc,
                                role="diff",
                                note=f"differs vs row {ra_orig + 1}",
                            )
                        )
            severity = "high" if any(p["diff_cells"] == 1 for p in pairs) else "medium"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=severity,
                    title=(
                        f"{label} has "
                        f"{len(pairs)} near-duplicate row pair(s)"
                    ),
                    location=label,
                    evidence=json.dumps(
                        {
                            "pair_count": len(pairs),
                            "pairs_preview": pairs[:10],
                            "note": (
                                "Rows share >=4 identical numeric cells and "
                                "differ by 1–2 cells only; often copy-paste "
                                "with a single cell tweak."
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    raw={
                        "check": "near_duplicate_row",
                        "left_table": label,
                        "left_table_id": tid,
                        "right_table_id": tid,
                        "left_col_idx": first_diff_col,
                        "row_indices": row_indices,
                        "first_row_idx": row_indices[0] if row_indices else None,
                        "total_matched_rows": len(unique_rows_list),
                        "aligned_pairs": aligned_pairs,
                        "cell_highlights": cell_highlights,
                        "n": len(pairs),
                        "pair_count": len(pairs),
                        "min_diff_cells": min(p["diff_cells"] for p in pairs),
                    },
                )
            )
        stats: dict[str, Any] = {}
        if rows_capped > 0:
            stats["rows_capped"] = rows_capped
            stats["tables_row_capped"] = tables_row_capped
        if budget_exceeded:
            stats["budget_exceeded"] = True
        if candidate_cap_hit:
            stats["candidate_cap_hit"] = True
        return DetectorResult(
            detector=self.name, findings=findings, ok=True, stats=stats
        )


def _row_has_substantive_numbers(key: tuple[str, ...]) -> bool:
    """True when a row has >= 3 numeric cells, at least 2 non-trivial/decimal."""
    num_cells: list[tuple[str, float]] = []
    for cell in key:
        val = _coerce_number(cell)
        if val is not None:
            num_cells.append((cell, val))
    if len(num_cells) < 3:
        return False
    nontrivial = sum(
        1
        for cell, val in num_cells
        if "." in cell or (abs(val) > 10.0 and abs(val % 10.0) > 1e-9)
    )
    return nontrivial >= 2


class CrossTableCopyDetector:
    """Detect identical data rows shared across different tables/sheets."""

    name = "table_cross_copy"
    MIN_ROW_LEN = 3
    MAX_SHARED_REPORT = 20

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        tables = _safe_tables(doc)
        if len(tables) < 2:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        # map row_hash -> list of (table_index, table_label, source)
        deadline = time.perf_counter() + MAX_SECONDS_CROSS_COPY
        budget_exceeded = False
        locations: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for t_index, table in enumerate(tables):
            if time.perf_counter() >= deadline:
                budget_exceeded = True
                break
            rows = getattr(table, "rows", []) or []
            label = _format_table_label(table, t_index)
            tid = getattr(table, "table_id", "") or f"t{t_index}"
            path = getattr(table, "source_path", "") or ""
            sheet = getattr(table, "sheet_name", "") or ""
            seen_in_table: set[tuple[str, ...]] = set()
            for r_idx, row in enumerate(rows):
                if (r_idx & 255) == 0 and time.perf_counter() >= deadline:
                    budget_exceeded = True
                    break
                key = _row_key(row)
                if len(key) < self.MIN_ROW_LEN:
                    continue
                if not _row_has_substantive_numbers(key):
                    continue
                if key in seen_in_table:
                    continue
                seen_in_table.add(key)
                locations[key].append(
                    {
                        "table": table,
                        "table_index": t_index,
                        "table_id": tid,
                        "label": label,
                        "source_path": path,
                        "sheet_name": sheet,
                        "row_idx": r_idx,
                    }
                )

        shared: list[dict[str, Any]] = []
        shared_entries: list[tuple[tuple[str, ...], list[dict[str, Any]]]] = []
        for key, locs in locations.items():
            # Distinct tables (by table_id)
            distinct = {loc["table_id"] for loc in locs}
            if len(distinct) < 2:
                continue
            shared.append(
                {
                    "row": list(key)[:12],
                    "tables": list(distinct)[:8],
                    "labels": [loc["label"] for loc in locs[:8]],
                    "n_tables": len(distinct),
                }
            )
            shared_entries.append((key, locs))
            if len(shared) >= self.MAX_SHARED_REPORT:
                break

        if not shared:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        multi = [s for s in shared if s["n_tables"] >= 3]
        severity = "high" if multi else "medium"
        first_labels = shared[0]["labels"]
        first_locs = shared_entries[0][1]
        left_loc = first_locs[0]
        right_loc = next(
            (loc for loc in first_locs[1:] if loc["table_id"] != left_loc["table_id"]),
            first_locs[1] if len(first_locs) > 1 else left_loc,
        )
        left_tbl = left_loc["table"]
        right_tbl = right_loc["table"]
        left_tid = _table_id_of(left_tbl) or left_loc["table_id"]
        right_tid = _table_id_of(right_tbl) or right_loc["table_id"]
        left_rows_all = getattr(left_tbl, "rows", []) or []
        right_rows_all = getattr(right_tbl, "rows", []) or []

        cc_pairs: list[tuple[tuple[str, ...], int, int, int]] = []
        for key, locs in locations.items():
            l_hit = next(
                (loc for loc in locs if loc["table_id"] == left_loc["table_id"]),
                None,
            )
            r_hit = next(
                (loc for loc in locs if loc["table_id"] == right_loc["table_id"]),
                None,
            )
            if l_hit is not None and r_hit is not None:
                n_tbls = len({loc["table_id"] for loc in locs})
                cc_pairs.append(
                    (key, int(l_hit["row_idx"]), int(r_hit["row_idx"]), n_tbls)
                )

        left_unique_rows: list[int] = []
        right_unique_rows: list[int] = []
        seen_lr: set[int] = set()
        seen_rr: set[int] = set()
        for _key, lr, rr, _n_tbls in cc_pairs:
            if lr not in seen_lr:
                seen_lr.add(lr)
                left_unique_rows.append(lr)
            if rr not in seen_rr:
                seen_rr.add(rr)
                right_unique_rows.append(rr)

        cc_aligned_pairs: list[dict[str, Any]] = []
        for key, lr, rr, n_tbls in cc_pairs[:MAX_ALIGNED_PAIRS]:
            l_col = _first_numeric_col(left_rows_all[lr]) if 0 <= lr < len(left_rows_all) else 0
            r_col = _first_numeric_col(right_rows_all[rr]) if 0 <= rr < len(right_rows_all) else 0
            rel_note = (
                f"identical row ({len(key)} cells; {n_tbls} tables)"
                if n_tbls > 2
                else f"identical row ({len(key)} cells)"
            )
            cc_aligned_pairs.append(
                make_aligned_pair(
                    left_table=left_tbl,
                    right_table=right_tbl,
                    left_row_idx=lr,
                    right_row_idx=rr,
                    left_col_idx=l_col,
                    right_col_idx=r_col,
                    relation_note=rel_note,
                )
            )

        row_indices = left_unique_rows[:MAX_ANNOTATED_ROWS]
        right_row_indices = right_unique_rows[:MAX_ANNOTATED_ROWS]
        findings.append(
            Finding.make(
                trace_id=doc.trace_id,
                detector=self.name,
                severity=severity,
                title=(
                    f"{len(shared)} numeric row pattern(s) reused across "
                    f"multiple tables/sheets"
                ),
                location="cross-table",
                evidence=json.dumps(
                    {
                        "shared_count": len(shared),
                        "shared_preview": shared[:10],
                        "note": (
                            "Identical multi-number rows appear in multiple "
                            "tables/sheets — review for copy-paste."
                        ),
                    },
                    ensure_ascii=False,
                ),
                raw={
                    "check": "cross_table_copy",
                    "n": len(shared),
                    "shared_count": len(shared),
                    "max_tables": max(s["n_tables"] for s in shared),
                    "left_table": first_labels[0] if len(first_labels) > 0 else None,
                    "left_table_id": left_tid,
                    "right_table": first_labels[1] if len(first_labels) > 1 else None,
                    "right_table_id": right_tid,
                    "row_indices": row_indices,
                    "right_row_indices": right_row_indices,
                    "first_row_idx": row_indices[0] if row_indices else None,
                    "total_matched_rows": len(left_unique_rows),
                    "aligned_pairs": cc_aligned_pairs,
                    "cell_highlights": [],
                },
            )
        )
        cc_stats: dict[str, Any] = {"budget_exceeded": True} if budget_exceeded else {}
        return DetectorResult(
            detector=self.name, findings=findings, ok=True, stats=cc_stats
        )


class TableFileMetadataDetector:
    """Inspect companion spreadsheet file metadata, hidden sheets, and hidden rows/cols."""

    name = "table_file_metadata"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        paths: dict[str, list[str]] = defaultdict(list)
        tables_by_path: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for t_index, table in enumerate(_safe_tables(doc)):
            path = str(getattr(table, "source_path", "") or "").strip()
            if not path or path in {".", ".."} or "\x00" in path:
                continue
            existing = existing_file_path(path)
            try:
                p = existing if existing is not None else Path(path)
            except (OSError, ValueError):
                continue
            if p.suffix.lower() not in {".xlsx", ".xlsm", ".csv", ".tsv"}:
                continue
            try:
                key = str(existing.resolve()) if existing is not None else path
            except OSError:
                key = str(existing) if existing is not None else path
            paths[key].append(
                _format_table_label(table, t_index)
            )
            tid = _table_id_of(table)
            if tid:
                sname = str(getattr(table, "sheet_name", "") or "").strip().lower()
                tables_by_path[key].append((tid, sname))

        def _unique_tid(tids: list[str]) -> str | None:
            uniq = {t for t in tids if t}
            return next(iter(uniq)) if len(uniq) == 1 else None

        if not paths:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        meta_rows: list[dict[str, Any]] = []
        deadline = time.perf_counter() + MAX_SECONDS_FILE_METADATA
        budget_exceeded = False
        for path_str, labels in paths.items():
            if time.perf_counter() >= deadline:
                budget_exceeded = True
                break
            existing = existing_file_path(path_str)
            p = existing if existing is not None else Path(path_str)
            entry: dict[str, Any] = {
                "path": path_str,
                "name": p.name,
                "labels": labels[:4],
                "exists": existing is not None,
            }
            if existing is not None and existing.suffix.lower() in {".xlsx", ".xlsm"}:
                props = _read_xlsx_props(existing, deadline=deadline)
                entry.update(props)
            elif existing is not None:
                try:
                    st = existing.stat()
                    entry["mtime"] = datetime.fromtimestamp(
                        st.st_mtime
                    ).isoformat(timespec="seconds")
                    entry["size"] = st.st_size
                except OSError:
                    pass
            meta_rows.append(entry)

            file_tables = tables_by_path.get(path_str, [])
            file_unique_tid = _unique_tid([t for t, _s in file_tables])

            # 1. Timestamp inversion: created > modified
            if entry.get("timestamp_inversion"):
                raw_ts: dict[str, Any] = {
                    "check": "timestamp_inversion",
                    "left_table": p.name,
                    "created": entry.get("created"),
                    "modified": entry.get("modified"),
                }
                if file_unique_tid:
                    raw_ts["left_table_id"] = file_unique_tid
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=(
                            f"Spreadsheet '{p.name}' has inverted timestamps "
                            f"(created {entry.get('created')} > modified {entry.get('modified')})"
                        ),
                        location=p.name,
                        evidence=json.dumps(
                            {
                                "check": "timestamp_inversion",
                                "file": p.name,
                                "created": entry.get("created"),
                                "modified": entry.get("modified"),
                                "creator": entry.get("creator"),
                                "last_modified_by": entry.get("last_modified_by"),
                            },
                            ensure_ascii=False,
                        ),
                        raw=raw_ts,
                    )
                )

            # 2. Hidden / veryHidden worksheets containing data
            for hs in entry.get("hidden_sheets") or []:
                if hs.get("non_empty_cells", 0) <= 0:
                    continue
                state = str(hs.get("state") or "hidden")
                num_cells = int(hs.get("numeric_cells") or 0)
                sev = (
                    "high"
                    if state == "veryHidden" and num_cells > 0
                    else "medium"
                )
                hs_sheet_norm = str(hs.get("sheet") or "").strip().lower()
                hs_tid = _unique_tid(
                    [t for t, s in file_tables if s and s == hs_sheet_norm]
                )
                raw_hs: dict[str, Any] = {
                    "check": "hidden_worksheet",
                    "left_table": f"{p.name}:{hs['sheet']}",
                    "state": state,
                    "n": int(hs.get("non_empty_cells") or 0),
                    "numeric_cells": num_cells,
                }
                if hs_tid:
                    raw_hs["left_table_id"] = hs_tid
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=(
                            f"Spreadsheet '{p.name}' contains {state} worksheet "
                            f"'{hs['sheet']}' with {hs['non_empty_cells']} non-empty cell(s)"
                        ),
                        location=f"{p.name}:{hs['sheet']}",
                        evidence=json.dumps(
                            {
                                "check": "hidden_worksheet",
                                "file": p.name,
                                **hs,
                            },
                            ensure_ascii=False,
                        ),
                        raw=raw_hs,
                    )
                )

            # 3. Hidden rows / columns in visible worksheets
            hidden_rc = entry.get("hidden_rows_cols") or []
            if hidden_rc:
                total_hr = sum(int(x.get("hidden_row_count") or 0) for x in hidden_rc)
                total_hc = sum(int(x.get("hidden_col_count") or 0) for x in hidden_rc)
                rc_sheets = {
                    str(x.get("sheet") or "").strip().lower()
                    for x in hidden_rc
                    if str(x.get("sheet") or "").strip()
                }
                rc_tid: str | None = None
                if len(rc_sheets) == 1:
                    only_sheet = next(iter(rc_sheets))
                    rc_tid = _unique_tid(
                        [t for t, s in file_tables if s and s == only_sheet]
                    )
                if rc_tid is None:
                    rc_tid = file_unique_tid
                raw_rc: dict[str, Any] = {
                    "check": "hidden_rows_or_columns",
                    "left_table": p.name,
                    "n": total_hr + total_hc,
                    "total_hidden_rows": total_hr,
                    "total_hidden_cols": total_hc,
                }
                if rc_tid:
                    raw_rc["left_table_id"] = rc_tid
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=(
                            f"Spreadsheet '{p.name}' contains hidden rows/columns "
                            f"({total_hr} row(s), {total_hc} col(s))"
                        ),
                        location=p.name,
                        evidence=json.dumps(
                            {
                                "check": "hidden_rows_or_columns",
                                "file": p.name,
                                "sheets": hidden_rc[:12],
                                "total_hidden_rows": total_hr,
                                "total_hidden_cols": total_hc,
                            },
                            ensure_ascii=False,
                        ),
                        raw=raw_rc,
                    )
                )

        # 4. Flag: multiple xlsx share identical creator + identical created second
        by_fingerprint: dict[str, list[str]] = defaultdict(list)
        for m in meta_rows:
            if not m.get("creator") and not m.get("created"):
                continue
            fp = f"{m.get('creator','')}|{m.get('created','')}"
            by_fingerprint[fp].append(m["path"])

        for fp, plist in by_fingerprint.items():
            if len(plist) < 3:
                continue
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"{len(plist)} spreadsheet files share identical "
                        f"creator/created fingerprint"
                    ),
                    location="source-data files",
                    evidence=json.dumps(
                        {
                            "fingerprint": fp,
                            "files": plist[:12],
                            "note": (
                                "Batch-identical spreadsheet metadata can "
                                "indicate a paper-mill template pack."
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    raw={
                        "check": "shared_file_fingerprint",
                        "n": len(plist),
                        "fingerprint": fp,
                    },
                )
            )

        fm_stats: dict[str, Any] = {"budget_exceeded": True} if budget_exceeded else {}
        return DetectorResult(
            detector=self.name, findings=findings, ok=True, stats=fm_stats
        )


def _strip_tz(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.replace(tzinfo=None)
    return dt


_HIDDEN_COL_TAG_RE = re.compile(
    rb'<col\b[^>]*\bhidden="(?:1|true)"[^>]*>', re.IGNORECASE
)
_HIDDEN_ROW_TAG_RE = re.compile(
    rb'<row\b[^>]*\bhidden="(?:1|true)"[^>]*>', re.IGNORECASE
)
_ATTR_MIN_RE = re.compile(rb'\bmin="(\d+)"')
_ATTR_MAX_RE = re.compile(rb'\bmax="(\d+)"')
_ATTR_ROW_R_RE = re.compile(rb'\br="(\d+)"')
_CELL_REF_ROW_RE = re.compile(r"([A-Za-z]+)(\d+)")


def _col_index_to_letters(idx: int) -> str:
    if idx < 1:
        return ""
    chars: list[str] = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _col_letters_to_index_str(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - 64)
    return idx


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _scan_hidden_sheet_cells(
    zf: zipfile.ZipFile,
    target: str,
    *,
    deadline: float | None = None,
) -> tuple[int, int]:
    """Bounded streaming scan of a hidden worksheet XML for non-empty & numeric cells."""
    non_empty = 0
    num_cells = 0
    try:
        info = zf.getinfo(target)
    except KeyError:
        return 0, 0
    if info.file_size <= 0:
        return 0, 0
    try:
        with zf.open(info, "r") as fh:
            for idx, (_ev, elem) in enumerate(ET.iterparse(fh, events=("end",))):
                if (idx & 511) == 0 and deadline is not None and time.perf_counter() >= deadline:
                    break
                tag = _local_tag(elem.tag)
                if tag == "c":
                    ref = elem.attrib.get("r", "")
                    if ref:
                        m = _CELL_REF_ROW_RE.match(ref)
                        if m:
                            col_i = _col_letters_to_index_str(m.group(1))
                            row_i = int(m.group(2))
                            if row_i > 500:
                                elem.clear()
                                break
                            if col_i > 50:
                                elem.clear()
                                continue
                    t_attr = elem.attrib.get("t", "")
                    val_text = ""
                    for child in elem:
                        ctag = _local_tag(child.tag)
                        if ctag == "v" and child.text and child.text.strip():
                            val_text = child.text.strip()
                            break
                        if ctag == "is":
                            txt = "".join(child.itertext()).strip()
                            if txt:
                                val_text = txt
                                break
                    if val_text:
                        non_empty += 1
                        if t_attr in ("", "n"):
                            try:
                                fv = float(val_text)
                                if math.isfinite(fv):
                                    num_cells += 1
                            except ValueError:
                                pass
                    elem.clear()
                    if non_empty >= 25_000:
                        break
                elif tag == "row":
                    r_attr = elem.attrib.get("r", "")
                    if r_attr.isdigit() and int(r_attr) > 500:
                        elem.clear()
                        break
                    elem.clear()
    except Exception:  # noqa: BLE001
        return non_empty, num_cells
    return non_empty, num_cells


def _read_xlsx_props(
    path: Path,
    *,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Read XLSX core metadata, hidden sheets, and hidden rows/cols via bounded ZIP/XML.

    Avoids loading the full openpyxl DOM (``read_only=False``) which takes 15+ s
    on giant multi-million-cell workbooks.
    """
    if deadline is None:
        deadline = time.perf_counter() + MAX_SECONDS_FILE_METADATA
    try:
        zf_ctx = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

    with zf_ctx as zf:
        names = set(zf.namelist())
        creator = ""
        last_modified_by = ""
        title = ""
        created_str: str | None = None
        modified_str: str | None = None
        created_dt: datetime | None = None
        modified_dt: datetime | None = None

        # 1. docProps/core.xml (always tiny, < 10 KB)
        if "docProps/core.xml" in names:
            try:
                with zf.open("docProps/core.xml", "r") as fh:
                    core_bytes = fh.read(65_536)
                root = ET.fromstring(core_bytes)
                for elem in root.iter():
                    lt = _local_tag(elem.tag)
                    txt = (elem.text or "").strip()
                    if not txt:
                        continue
                    if lt == "creator":
                        creator = txt
                    elif lt == "lastModifiedBy":
                        last_modified_by = txt
                    elif lt == "title":
                        title = txt
                    elif lt == "created":
                        created_dt = _parse_iso_dt(txt)
                        created_str = (
                            created_dt.isoformat(timespec="seconds")
                            if created_dt is not None
                            else txt
                        )
                    elif lt == "modified":
                        modified_dt = _parse_iso_dt(txt)
                        modified_str = (
                            modified_dt.isoformat(timespec="seconds")
                            if modified_dt is not None
                            else txt
                        )
            except Exception:  # noqa: BLE001
                pass

        timestamp_inversion = False
        if created_dt is not None and modified_dt is not None:
            if (_strip_tz(created_dt) - _strip_tz(modified_dt)).total_seconds() > 60:
                timestamp_inversion = True

        # 2. xl/_rels/workbook.xml.rels + xl/workbook.xml
        rid_to_target: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            try:
                with zf.open("xl/_rels/workbook.xml.rels", "r") as fh:
                    rels_bytes = fh.read(524_288)
                rels_root = ET.fromstring(rels_bytes)
                for elem in rels_root.iter():
                    if _local_tag(elem.tag) != "Relationship":
                        continue
                    rid = elem.attrib.get("Id", "")
                    target = elem.attrib.get("Target", "").replace("\\", "/")
                    if not rid or not target:
                        continue
                    if target.startswith("/"):
                        norm = target.lstrip("/")
                    elif target.startswith("xl/"):
                        norm = target
                    else:
                        norm = f"xl/{target}"
                    rid_to_target[rid] = norm
            except Exception:  # noqa: BLE001
                pass

        sheets_meta: list[tuple[str, str, str]] = []
        if "xl/workbook.xml" in names:
            try:
                with zf.open("xl/workbook.xml", "r") as fh:
                    wb_bytes = fh.read(524_288)
                wb_root = ET.fromstring(wb_bytes)
                for elem in wb_root.iter():
                    if _local_tag(elem.tag) != "sheet":
                        continue
                    sname = elem.attrib.get("name", "")
                    state = elem.attrib.get("state", "visible") or "visible"
                    rid = ""
                    for ak, av in elem.attrib.items():
                        if _local_tag(ak) == "id":
                            rid = av
                            break
                    target = rid_to_target.get(rid, "")
                    sheets_meta.append((sname, state, target))
                    if len(sheets_meta) >= MAX_META_SHEETS_PER_WORKBOOK:
                        break
            except Exception:  # noqa: BLE001
                pass

        hidden_sheets: list[dict[str, Any]] = []
        hidden_rows_cols: list[dict[str, Any]] = []
        total_xml_scanned = 0

        for sname, state, target in sheets_meta:
            if time.perf_counter() >= deadline:
                break
            if state in ("hidden", "veryHidden"):
                non_empty, num_cells = (
                    _scan_hidden_sheet_cells(zf, target, deadline=deadline)
                    if target and target in names
                    else (0, 0)
                )
                hidden_sheets.append(
                    {
                        "sheet": sname,
                        "state": state,
                        "non_empty_cells": non_empty,
                        "numeric_cells": num_cells,
                    }
                )
                continue

            if not target or target not in names:
                continue
            remaining_bytes = MAX_TOTAL_XML_SCAN_BYTES - total_xml_scanned
            if remaining_bytes <= 0:
                continue
            read_cap = min(MAX_SHEET_XML_SCAN_BYTES, remaining_bytes)
            try:
                with zf.open(target, "r") as fh:
                    chunk = fh.read(read_cap)
            except Exception:  # noqa: BLE001
                continue
            total_xml_scanned += len(chunk)

            h_rows: list[int] = []
            for m_row in _HIDDEN_ROW_TAG_RE.finditer(chunk):
                m_r = _ATTR_ROW_R_RE.search(m_row.group(0))
                if m_r:
                    h_rows.append(int(m_r.group(1)))

            h_cols_count = 0
            h_cols_sample: list[str] = []
            for m_col in _HIDDEN_COL_TAG_RE.finditer(chunk):
                tag_bytes = m_col.group(0)
                m_min = _ATTR_MIN_RE.search(tag_bytes)
                m_max = _ATTR_MAX_RE.search(tag_bytes)
                if not m_min:
                    continue
                c_min = int(m_min.group(1))
                c_max = int(m_max.group(1)) if m_max else c_min
                if c_max < c_min:
                    c_max = c_min
                span = c_max - c_min + 1
                # Excel commonly hides all trailing unused columns (e.g. max=16384);
                # count as 1 range marker if huge so counts stay realistic.
                eff_span = 1 if span > 1000 else span
                h_cols_count += eff_span
                if len(h_cols_sample) < 12:
                    for c_idx in range(c_min, min(c_min + eff_span, c_min + 12)):
                        letter = _col_index_to_letters(c_idx)
                        if letter and len(h_cols_sample) < 12:
                            h_cols_sample.append(letter)

            if h_rows or h_cols_count:
                h_rows.sort()
                hidden_rows_cols.append(
                    {
                        "sheet": sname,
                        "hidden_row_count": len(h_rows),
                        "hidden_col_count": h_cols_count,
                        "hidden_rows_sample": h_rows[:12],
                        "hidden_cols_sample": sorted(h_cols_sample)[:12],
                    }
                )

        return {
            "creator": creator,
            "last_modified_by": last_modified_by,
            "created": created_str,
            "modified": modified_str,
            "title": title,
            "timestamp_inversion": timestamp_inversion,
            "hidden_sheets": hidden_sheets,
            "hidden_rows_cols": hidden_rows_cols,
        }


class TableForensicsDetector:
    """Agent-only orchestrator for the table-forgery suite.

    **Not** run in the offline pipeline (``PIPELINE_EXCLUDED``): batch
    screen already runs each component detector once. Invoking this
    class again would double-report. Prefer calling individual table_*
    tools, or this suite as a single agent convenience. See
    ``docs/DETECTOR_LAYERS.md``.

    Runs Benford (domain-gated), exact/near duplicate rows, cross-table
    copy, outlier, round-bias, relationships, file metadata, highlight.
    Emits component findings plus one summary risk score.
    """

    name = "table_forensics"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        from .table_relationships import TableRelationshipDetector

        from .table_highlight import TableHighlightFocusDetector

        components: list[Any] = [
            BenfordDetector(),
            DuplicateRowDetector(),
            NearDuplicateRowDetector(),
            CrossTableCopyDetector(),
            OutlierDetector(),
            RoundBiasDetector(),
            TableRelationshipDetector(),
            TableFileMetadataDetector(),
            TableHighlightFocusDetector(),
        ]
        all_findings: list[Finding] = []
        by_det: Counter = Counter()
        by_sev: Counter = Counter()
        for det in components:
            try:
                res = det.run(doc)
            except Exception as exc:  # noqa: BLE001
                all_findings.append(
                    Finding.make(
                        trace_id=getattr(doc, "trace_id", "") or "",
                        detector=self.name,
                        severity="low",
                        title=f"sub-detector {getattr(det, 'name', '?')} failed",
                        location="table_forensics",
                        evidence=json.dumps(
                            {"error": f"{type(exc).__name__}: {exc}"},
                            ensure_ascii=False,
                        ),
                    )
                )
                continue
            for f in res.findings or []:
                all_findings.append(f)
                by_det[f.detector] += 1
                by_sev[str(f.severity)] += 1

        # Risk score: weighted by severity, ignore pure informational low
        # file-meta "audited N files" noise slightly.
        score = 0.0
        actionable = 0
        for f in all_findings:
            sev = str(f.severity)
            if sev == "high":
                score += 0.25
                actionable += 1
            elif sev == "medium":
                score += 0.12
                actionable += 1
            elif sev == "low":
                # skip generic file-meta audit breadcrumb
                if f.detector == "table_file_metadata" and "audited metadata" in (
                    f.title or ""
                ):
                    continue
                score += 0.03
                actionable += 1
        score = min(1.0, score)

        if score >= 0.55 or by_sev.get("high", 0) >= 2:
            summary_sev = "high"
        elif score >= 0.25 or by_sev.get("medium", 0) >= 2:
            summary_sev = "medium"
        else:
            summary_sev = "low"

        if actionable == 0 and not all_findings:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )

        n_tables = len(_safe_tables(doc))
        summary = Finding.make(
            trace_id=getattr(doc, "trace_id", "") or "",
            detector=self.name,
            severity=summary_sev,
            title=(
                f"table forensics: {actionable} signal(s) across "
                f"{n_tables} table(s); risk={score:.2f}"
            ),
            location="table_forensics",
            evidence=json.dumps(
                {
                    "risk_score": round(score, 3),
                    "n_tables": n_tables,
                    "actionable_findings": actionable,
                    "by_detector": dict(by_det),
                    "by_severity": dict(by_sev),
                    "suite": [getattr(d, "name", "?") for d in components],
                    "note": (
                        "Aggregate of table forgery detectors. "
                        "High risk requires multi-signal review; "
                        "Benford on instrument bins may be downgraded."
                    ),
                },
                ensure_ascii=False,
            ),
        )
        # Summary first for report skimming
        return DetectorResult(
            detector=self.name,
            findings=[summary, *all_findings],
            ok=True,
        )
