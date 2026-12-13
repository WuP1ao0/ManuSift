"""P4b: PDF-extracted tables vs companion Source Data (XLSX/CSV).

Compares rounded numeric multisets between:

  * PDF-side tables: ``pdf_native``, ``pdf_plumber``, ``pdf_text_stat``
  * Companion tables: ``xlsx``, ``csv`` (+ filename-derived SI tags)

Flags:
  * PDF values largely missing from Source Data (possible mismatch /
    incomplete SI / transcription error)
  * Source Data values largely missing from PDF tables (informational —
    SI often contains extra panels)
  * **SI figure alignment** (2026-07): per Source_Data_Fig* / ED_Fig*
    file, report how well its numbers overlap PDF-side numbers (and
    PDF text mentioning that figure)

Does not require OCR. Complements ``figure_table_ocr`` which checks
OCR figure numbers against companions.
"""
from __future__ import annotations

import math
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult

# Giant-workbook indexing & latency budgets for Source Data consistency checks.
MAX_SRC_NUMBERS_PER_WORKBOOK = 25_000
MAX_SRC_NUMBERS_TOTAL = 50_000
MAX_PDF_NUMBERS_TOTAL = 25_000
MAX_SECONDS_BUDGET = 1.5
_NUM_START_CHARS = frozenset("0123456789+-.")

_PDF_KINDS = frozenset(
    {"pdf_native", "pdf_plumber", "pdf_text_table", "pdf_text_stat", "ocr"}
)
_SRC_KINDS = frozenset({"xlsx", "csv", "json"})

_NUM_RE = re.compile(
    r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?%?$"
)

# Source_Data_Fig3_MOESM6.xlsx / Fig.S1A / ED_Fig2 / Extended_Data_Fig_4
_FIG_KEY_RE = re.compile(
    r"(?:"
    r"source[_\s-]?data[_\s-]?)?"
    r"(?:extended[_\s-]?data[_\s-]?)?"
    r"(?:ed[_\s-]?)?"
    r"fig(?:ure)?\.?\s*([sS]?\d+[a-zA-Z]?)",
    re.I,
)
_ED_KEY_RE = re.compile(
    r"(?:ed|extended[_\s-]?data)[_\s-]?fig(?:ure)?\.?\s*(\d+[a-zA-Z]?)",
    re.I,
)


def _env_flag(name: str, default: bool = True) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "off", "no"}


def _parse_number(text: Any) -> float | None:
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        try:
            val = float(text)
        except (TypeError, ValueError, OverflowError):
            return None
        return val if (math.isfinite(val) and abs(val) <= 1e18) else None
    t = str(text).strip()
    if not t or t[0] not in _NUM_START_CHARS:
        return None
    if "," in t:
        t = t.replace(",", "")
    if t.endswith("%"):
        t = t[:-1].strip()
    if not t:
        return None
    if t.startswith(".") and re.fullmatch(r"\.\d+", t):
        t = "0" + t
    try:
        val = float(t)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(val) or abs(val) > 1e18:
        return None
    return val


def _round_key(v: float, nd: int = 4) -> float:
    return round(float(v), nd)


def _ordered_match_keys(v: float) -> list[float]:
    """Multi-precision keys ordered finest-to-coarsest so 1.2300 matches 1.23."""
    keys: list[float] = []
    for nd in (4, 3, 2):
        k = _round_key(v, nd)
        if k not in keys:
            keys.append(k)
    if abs(v) >= 1.0 and abs(v - round(v)) < 1e-6:
        k0 = float(round(v))
        if k0 not in keys:
            keys.append(k0)
    return keys


def _match_keys(v: float) -> set[float]:
    """Multi-precision keys so 1.2300 matches 1.23 in SI."""
    return set(_ordered_match_keys(v))


def infer_fig_key(*parts: str) -> str | None:
    """Normalize a figure tag from path/sheet/fig_name → ``fig3`` / ``edfig2``."""
    blob = " ".join(p for p in parts if p)
    if not blob:
        return None
    m_ed = _ED_KEY_RE.search(blob)
    if m_ed:
        return f"edfig{m_ed.group(1).lower()}"
    m = _FIG_KEY_RE.search(blob)
    if m:
        tag = m.group(1).lower()
        if tag.startswith("s"):
            return f"figs{tag[1:]}"  # supplementary fig
        return f"fig{tag}"
    # bare filename like Source_Data_Fig1.xlsx
    stem = Path(blob).stem if ("/" in blob or "\\" in blob or "." in blob) else blob
    m2 = re.search(r"fig(?:ure)?[_\s-]*([sS]?\d+[a-zA-Z]?)", stem, re.I)
    if m2:
        tag = m2.group(1).lower()
        if tag.startswith("s"):
            return f"figs{tag[1:]}"
        return f"fig{tag}"
    return None


def _collect_numbers_and_figs(
    tables: Iterable[Any],
    *,
    kinds: frozenset[str],
    max_per_workbook: int | None = None,
    max_total: int | None = None,
    deadline: float | None = None,
) -> tuple[list[float], list[str], dict[str, list[float]], bool]:
    """Single-pass bounded numeric collector producing both flat numbers and fig buckets."""
    matched: list[Any] = [
        t for t in tables if str(getattr(t, "source_kind", "") or "") in kinds
    ]
    # Count tables per workbook so multi-sheet giant workbooks distribute their
    # numeric budget evenly across sheets instead of filling up on Sheet 1 alone.
    tables_per_wb: Counter[str] = Counter()
    for t in matched:
        wb_key = str(getattr(t, "source_path", "") or "") or str(
            getattr(t, "table_id", "") or ""
        )
        tables_per_wb[wb_key] += 1

    nums: list[float] = []
    labels: list[str] = []
    buckets: dict[str, list[float]] = defaultdict(list)
    wb_counts: Counter[str] = Counter()
    capped = False

    for t in matched:
        if deadline is not None and time.perf_counter() >= deadline:
            capped = True
            break
        if max_total is not None and len(nums) >= max_total:
            capped = True
            break
        sk = str(getattr(t, "source_kind", "") or "")
        fig = str(getattr(t, "fig_name", "") or "")
        sheet = str(getattr(t, "sheet_name", "") or "")
        tid = str(getattr(t, "table_id", "") or "")
        sp = str(getattr(t, "source_path", "") or "")
        label = fig or sheet or Path(sp).name or tid or sk
        labels.append(label)

        wb_key = sp or tid
        wb_used = wb_counts[wb_key]
        if max_per_workbook is not None and wb_used >= max_per_workbook:
            capped = True
            continue
        per_table_cap: int | None = None
        if max_per_workbook is not None:
            n_wb_tables = max(1, tables_per_wb[wb_key])
            fair_share = max(500, max_per_workbook // n_wb_tables)
            per_table_cap = min(fair_share, max_per_workbook - wb_used)

        fig_key = infer_fig_key(fig, sheet, sp, Path(sp).name) or "_untagged"
        bucket = buckets[fig_key]
        headers = getattr(t, "headers", None) or []
        rows = getattr(t, "rows", None) or []
        t_added = 0

        for cell in headers:
            if (per_table_cap is not None and t_added >= per_table_cap) or (
                max_total is not None and len(nums) >= max_total
            ):
                capped = True
                break
            v = _parse_number(cell)
            if v is not None:
                nums.append(v)
                bucket.append(v)
                t_added += 1

        for r_idx, row in enumerate(rows):
            if (r_idx & 255) == 0 and deadline is not None and time.perf_counter() >= deadline:
                capped = True
                break
            if (per_table_cap is not None and t_added >= per_table_cap) or (
                max_total is not None and len(nums) >= max_total
            ):
                capped = True
                break
            for cell in row:
                v = _parse_number(cell)
                if v is not None:
                    nums.append(v)
                    bucket.append(v)
                    t_added += 1
                    if (per_table_cap is not None and t_added >= per_table_cap) or (
                        max_total is not None and len(nums) >= max_total
                    ):
                        capped = True
                        break
        wb_counts[wb_key] += t_added
    return nums, labels, dict(buckets), capped


def collect_numbers(
    tables: Iterable[Any],
    *,
    kinds: frozenset[str],
    max_numbers: int | None = MAX_SRC_NUMBERS_TOTAL,
    deadline: float | None = None,
) -> tuple[list[float], list[str]]:
    nums, labels, _, _ = _collect_numbers_and_figs(
        tables,
        kinds=kinds,
        max_per_workbook=MAX_SRC_NUMBERS_PER_WORKBOOK if kinds == _SRC_KINDS else None,
        max_total=max_numbers,
        deadline=deadline,
    )
    return nums, labels


def collect_by_fig_key(
    tables: Iterable[Any],
    *,
    kinds: frozenset[str],
    max_numbers: int | None = MAX_SRC_NUMBERS_TOTAL,
    deadline: float | None = None,
) -> dict[str, list[float]]:
    """Group numeric cells by inferred SI/PDF figure key."""
    _, _, buckets, _ = _collect_numbers_and_figs(
        tables,
        kinds=kinds,
        max_per_workbook=MAX_SRC_NUMBERS_PER_WORKBOOK if kinds == _SRC_KINDS else None,
        max_total=max_numbers,
        deadline=deadline,
    )
    return buckets


def multiset_missing_fraction(
    query: list[float],
    reference: list[float],
    *,
    multi_precision: bool = True,
    deadline: float | None = None,
) -> tuple[float, int, int]:
    """Fraction of query multiset counts not covered by reference.

    Consumes at most one reference element per matched query element
    (no multi-precision over-crediting).
    """
    if not query:
        return 0.0, 0, 0
    if multi_precision:
        index_by_key: dict[float, list[int]] = defaultdict(list)
        for idx, v in enumerate(reference):
            if (idx & 2047) == 0 and deadline is not None and time.perf_counter() >= deadline:
                break
            for k in _ordered_match_keys(v):
                index_by_key[k].append(idx)
        used = [False] * len(reference)
        missing = 0
        total = 0
        for q_idx, v in enumerate(query):
            if (q_idx & 2047) == 0 and deadline is not None and time.perf_counter() >= deadline:
                break
            total += 1
            hit = False
            for k in _ordered_match_keys(v):
                bucket = index_by_key.get(k)
                while bucket:
                    idx = bucket.pop()
                    if not used[idx]:
                        used[idx] = True
                        hit = True
                        break
                if hit:
                    break
            if not hit:
                missing += 1
        return (missing / total if total else 0.0), missing, total

    ref_c = Counter(_round_key(v) for v in reference)
    q = Counter(_round_key(v) for v in query)
    missing = 0
    total = 0
    for k, c in q.items():
        total += c
        have = ref_c.get(k, 0)
        if have < c:
            missing += c - have
    return (missing / total if total else 0.0), missing, total


def overlap_fraction(
    a: list[float],
    b: list[float],
    *,
    deadline: float | None = None,
) -> float:
    """Fraction of a covered by b (1 - missing)."""
    miss, _, total = multiset_missing_fraction(a, b, deadline=deadline)
    if total == 0:
        return 0.0
    return 1.0 - miss


_TRUNCATION_FLAG_KEYS = (
    "truncated_rows",
    "truncated_sheets",
    "truncated_cols",
    "deadline_hit",
)


def _any_table_truncated(
    tables: Iterable[Any],
    *,
    kinds: frozenset[str],
) -> bool:
    for t in tables:
        if str(getattr(t, "source_kind", "") or "") not in kinds:
            continue
        info = getattr(t, "truncation_info", None)
        if isinstance(info, dict) and any(info.get(k) for k in _TRUNCATION_FLAG_KEYS):
            return True
    return False


class SourceDataConsistencyDetector:
    """Cross-check PDF table numbers against companion Source Data / SI."""

    name = "source_data_consistency"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _env_flag("MANUSIFT_SOURCE_DATA_CONSISTENCY", True):
            return DetectorResult(detector=self.name, findings=[], ok=True)

        deadline = time.perf_counter() + MAX_SECONDS_BUDGET
        tables = getattr(doc, "tables", None) or []
        pdf_nums, pdf_labels, pdf_by_fig, pdf_capped = _collect_numbers_and_figs(
            tables,
            kinds=_PDF_KINDS,
            max_total=MAX_PDF_NUMBERS_TOTAL,
            deadline=deadline,
        )
        src_nums, src_labels, src_by_fig, src_capped = _collect_numbers_and_figs(
            tables,
            kinds=_SRC_KINDS,
            max_per_workbook=MAX_SRC_NUMBERS_PER_WORKBOOK,
            max_total=MAX_SRC_NUMBERS_TOTAL,
            deadline=deadline,
        )
        src_truncated = bool(
            src_capped or _any_table_truncated(tables, kinds=_SRC_KINDS)
        )

        # Also harvest figure mentions from PDF text for soft SI alignment
        text_blob = "\n".join(
            str(getattr(b, "text", "") or "")
            for b in (getattr(doc, "text_blocks", None) or [])
        )
        text_fig_keys = set()
        for m in re.finditer(
            r"(?:extended\s+data\s+)?fig(?:ure)?\.?\s*([sS]?\d+[a-zA-Z]?)",
            text_blob,
            re.I,
        ):
            tag = m.group(1).lower()
            if tag.startswith("s"):
                text_fig_keys.add(f"figs{tag[1:]}")
            else:
                text_fig_keys.add(f"fig{tag}")
        for m in re.finditer(
            r"extended\s+data\s+fig(?:ure)?\.?\s*(\d+[a-zA-Z]?)",
            text_blob,
            re.I,
        ):
            text_fig_keys.add(f"edfig{m.group(1).lower()}")

        findings: list[Finding] = []

        if not src_nums:
            if len(pdf_nums) >= 20:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title="No companion Source Data numbers to cross-check",
                        evidence=(
                            f"PDF-side tables contributed {len(pdf_nums)} numeric "
                            "cells, but no xlsx/csv companion numbers were attached."
                        ),
                        location="companions",
                        raw={
                            "kind": "no_source_data",
                            "check": "source_data_si_align",
                            "pdf_numeric_cells": len(pdf_nums),
                            "pdf_tables": pdf_labels[:20],
                        },
                    )
                )
            return DetectorResult(
                detector=self.name,
                findings=findings,
                ok=True,
                stats={"n_src": 0, "n_pdf": len(pdf_nums)},
            )

        # ----- SI inventory + per-figure alignment -----
        si_alignments: list[dict[str, Any]] = []
        poor_si: list[dict[str, Any]] = []
        for fig_key, snums in sorted(src_by_fig.items()):
            if time.perf_counter() >= deadline:
                break
            if fig_key == "_untagged" or len(snums) < 6:
                continue
            # Prefer PDF table bucket with same key; else full PDF multiset
            pref = pdf_by_fig.get(fig_key) or []
            pool = pref if len(pref) >= 4 else pdf_nums
            if len(pool) < 4:
                continue
            # SI → PDF coverage (how many SI numbers appear in PDF)
            cov = overlap_fraction(snums, pool, deadline=deadline)
            # PDF-bucket → SI coverage when we have a dedicated PDF fig table
            cov_pdf = (
                overlap_fraction(pref, snums, deadline=deadline) if len(pref) >= 4 else None
            )
            rec = {
                "fig_key": fig_key,
                "si_cells": len(snums),
                "pdf_pool_cells": len(pool),
                "si_to_pdf_overlap": round(cov, 4),
                "pdf_to_si_overlap": (
                    round(cov_pdf, 4) if cov_pdf is not None else None
                ),
                "mentioned_in_text": fig_key in text_fig_keys
                or fig_key.replace("edfig", "fig") in text_fig_keys,
            }
            si_alignments.append(rec)
            # Poor SI alignment: SI numbers mostly absent from PDF extracts
            # but figure is claimed in the paper text → review signal
            if (
                cov < 0.15
                and len(snums) >= 12
                and len(pool) >= 20
                and rec["mentioned_in_text"]
            ):
                poor_si.append(rec)

        # Cap SI alignment findings
        for rec in poor_si[:8]:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"SI Source Data for {rec['fig_key']} poorly "
                        f"aligns with PDF table numbers"
                    ),
                    evidence=(
                        f"Companion numbers for {rec['fig_key']} "
                        f"(n={rec['si_cells']}) overlap PDF-extracted values "
                        f"at only {rec['si_to_pdf_overlap']:.0%}. "
                        "Figure is mentioned in the manuscript text. "
                        "Possible incomplete SI, wrong figure mapping, or "
                        "PDF table extraction missing the plotted values."
                    ),
                    location=f"SI {rec['fig_key']} ↔ PDF tables",
                    raw={
                        "kind": "si_fig_poor_align",
                        "check": "source_data_si_align",
                        "pubpeer_pattern": "source_data_vs_figure_mismatch",
                        **rec,
                    },
                )
            )

        # Global multiset checks (original behaviour, multi-precision)
        if len(pdf_nums) >= 8 and time.perf_counter() < deadline:
            miss_frac, miss_n, total = multiset_missing_fraction(
                pdf_nums, src_nums, deadline=deadline
            )
            if miss_frac >= 0.35 and miss_n >= 10:
                # Cap to medium on full data; demote to info when companion Source Data
                # was truncated/capped so incomplete indexing never inflates missing-fraction FPs.
                sev = "info" if src_truncated else "medium"
                trunc_note = (
                    " Companion Source Data was truncated by ingest/indexing caps, "
                    "so this missing fraction is an upper bound (demoted to info)."
                    if src_truncated
                    else ""
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,  # type: ignore[arg-type]
                        title="PDF table numbers largely absent from Source Data",
                        evidence=(
                            f"{miss_frac:.0%} of PDF-extracted numeric cells "
                            f"({miss_n}/{total}) have no matching value in companion "
                            f"xlsx/csv (source cells={len(src_nums)}). "
                            "Possible incomplete SI, transcription error, or "
                            f"PDF/table extraction noise.{trunc_note}"
                        ),
                        location="PDF tables ↔ Source Data",
                        raw={
                            "kind": "pdf_missing_in_source",
                            "check": "source_data_si_align",
                            "n": total,
                            "match_fraction": round(1.0 - miss_frac, 4),
                            "missing_fraction": round(miss_frac, 4),
                            "missing_count": miss_n,
                            "pdf_total": total,
                            "source_total": len(src_nums),
                            "source_truncated": src_truncated,
                            "pdf_tables": pdf_labels[:20],
                            "source_tables": src_labels[:20],
                            "si_alignments": si_alignments[:20],
                        },
                    )
                )

            inv_frac, inv_n, inv_total = (
                multiset_missing_fraction(src_nums, pdf_nums, deadline=deadline)
                if time.perf_counter() < deadline
                else (0.0, 0, 0)
            )
            if inv_frac >= 0.55 and inv_n >= 30 and len(pdf_nums) >= 20:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="low",
                        title=(
                            "Source Data contains many numbers not seen "
                            "in PDF tables"
                        ),
                        evidence=(
                            f"{inv_frac:.0%} of Source Data numeric cells "
                            f"({inv_n}/{inv_total}) are not present in PDF-extracted "
                            "tables. Often normal for multi-panel SI; review if PDF "
                            "tables claim to fully report the same experiments."
                        ),
                        location="Source Data ↔ PDF tables",
                        raw={
                            "kind": "source_extra_vs_pdf",
                            "check": "source_data_si_align",
                            "n": inv_total,
                            "match_fraction": round(1.0 - inv_frac, 4),
                            "missing_fraction": round(inv_frac, 4),
                            "missing_count": inv_n,
                            "source_total": inv_total,
                            "pdf_total": len(pdf_nums),
                            "si_alignments": si_alignments[:20],
                        },
                    )
                )

            # Plausible global overlap + SI fig map summary
            if not findings and len(pdf_nums) >= 20 and len(src_nums) >= 20:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title=(
                            "PDF tables and Source Data numeric overlap "
                            "looks plausible"
                        ),
                        evidence=(
                            f"PDF numeric cells={len(pdf_nums)}, "
                            f"source={len(src_nums)}; "
                            f"PDF→source missing fraction={miss_frac:.0%}. "
                            f"SI figure tags aligned: "
                            f"{len(si_alignments)} "
                            f"({', '.join(r['fig_key'] for r in si_alignments[:8])}"
                            f"{'…' if len(si_alignments) > 8 else ''})."
                        ),
                        location="PDF tables ↔ Source Data",
                        raw={
                            "kind": "overlap_ok",
                            "check": "source_data_si_align",
                            "missing_fraction": round(miss_frac, 4),
                            "pdf_total": len(pdf_nums),
                            "source_total": len(src_nums),
                            "si_alignments": si_alignments[:20],
                            "si_fig_keys": sorted(
                                k for k in src_by_fig if k != "_untagged"
                            )[:30],
                        },
                    )
                )
        elif src_nums and si_alignments:
            # PDF extracted few numbers but SI is rich — still report inventory
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="info",
                    title="Source Data SI attached; PDF tables sparse",
                    evidence=(
                        f"Companion xlsx/csv contributed {len(src_nums)} numeric "
                        f"cells across {len(si_alignments)} figure-tagged SI "
                        f"files, but PDF-side tables only had {len(pdf_nums)} "
                        "numbers — SI alignment is limited by PDF extraction."
                    ),
                    location="Source Data SI",
                    raw={
                        "kind": "si_present_pdf_sparse",
                        "check": "source_data_si_align",
                        "source_total": len(src_nums),
                        "pdf_total": len(pdf_nums),
                        "si_alignments": si_alignments[:20],
                    },
                )
            )

        # Always leave a lightweight SI inventory when source present and
        # nothing else fired (so smoke/gold can see the detector ran).
        if src_nums and not findings:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="info",
                    title="Source Data / SI companions inventoried",
                    evidence=(
                        f"Attached {len(src_labels)} companion table(s), "
                        f"{len(src_nums)} numeric cells; "
                        f"figure tags: "
                        f"{sorted(k for k in src_by_fig if k != '_untagged')[:12]}."
                    ),
                    location="companions",
                    raw={
                        "kind": "si_inventory",
                        "check": "source_data_si_align",
                        "source_total": len(src_nums),
                        "pdf_total": len(pdf_nums),
                        "si_fig_keys": sorted(
                            k for k in src_by_fig if k != "_untagged"
                        )[:30],
                        "si_alignments": si_alignments[:20],
                    },
                )
            )

        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
            stats={
                "n_src": len(src_nums),
                "n_pdf": len(pdf_nums),
                "n_si_fig_keys": len(
                    [k for k in src_by_fig if k != "_untagged"]
                ),
                "n_si_alignments": len(si_alignments),
                "budget_capped": bool(pdf_capped or src_capped or time.perf_counter() >= deadline),
                "source_truncated": src_truncated,
            },
        )
