"""Key-aligned cell-by-cell target-vs-reproduced table diff engine (Tier-0 ROI M03).

Replaces multiset ``source_data_consistency.py`` with deterministic alignment:
- Supports CSV/TSV/JSON/XLSX file paths OR raw header/row dicts OR ``ExtractedTable``.
- Automatic transpose detection (``allow_transpose``) when transposed alignment
  strictly improves row-key + column-header match score.
- Half-ULP rounding-interval equivalence (``0.5 * 10^(-d)``), configurable
  ``rtol`` & ``atol``, and ``± SD/SEM`` uncertainty-band awareness.
- Fail-Closed ``% <-> [0,1]`` scale-ambiguity detection: when a 100x scale ratio
  appears without explicit ``%`` unit markers on both sides, emits a blocking
  ``AMBIGUOUS_TABLE_UNIT`` escalation rather than silently guessing.
- Exact Excel A1 coordinate binding via ``manusift_primitives.table_coords`` and
  honest ``CoverageLedger`` tracking via ``manusift_primitives.coverage``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import (
    KNOWN_TRUNCATION_FLAGS,
    ReproducibilityTier,
    TruncationEvent,
    evaluate_coverage,
)
from manusift_primitives.escalation import (
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
)
from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.schemas import TableDiffCell, TableDiffResult
from manusift_primitives.stats_math import ulp_rounding_interval
from manusift_primitives.table_coords import cell_a1_ref, col_index_to_letters

from ..contracts import ExtractedTable

_FOOTNOTE_CHARS_RE = re.compile(r"[*†‡§¶#]+$")
_UNIT_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_PCT_UNIT_RE = re.compile(r"(?:%|\bpercent(?:age)?\b|\bpct\b)", re.IGNORECASE)

_NUM_BASE = r"[-−+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
_MEAN_UNC_RE = re.compile(
    rf"^\s*(?P<v1>{_NUM_BASE})\s*(?P<p1>%?)\s*(?:±|\+/-|\+-)\s*(?P<u1>{_NUM_BASE})\s*(?P<p2>%?)\s*$"
    r"|"
    rf"^\s*(?P<v2>{_NUM_BASE})\s*(?P<p3>%?)\s*\(\s*(?P<u2>{_NUM_BASE})\s*(?P<p4>%?)\s*\)\s*$"
)
_PLAIN_NUM_RE = re.compile(rf"^\s*(?P<val>{_NUM_BASE})\s*(?P<pct>%?)\s*$")


@dataclass(frozen=True)
class _ParsedCellNumber:
    value: float
    decimals: int
    has_explicit_pct: bool
    uncertainty: float | None = None


def _norm_label(raw: str) -> str:
    s = _FOOTNOTE_CHARS_RE.sub("", str(raw or "").strip())
    s = re.sub(r"[\s_\-]+", " ", s).strip().lower()
    return s


def _norm_label_no_unit(raw: str) -> str:
    stripped = _UNIT_PAREN_RE.sub("", str(raw or "").strip())
    return _norm_label(stripped)


def _count_decimals(num_str: str) -> int:
    s = num_str.strip().replace(",", "").lstrip("+-−")
    if "e" in s or "E" in s:
        mantissa, exp_s = re.split(r"[eE]", s, maxsplit=1)
        try:
            exp = int(exp_s)
        except ValueError:
            exp = 0
        m_dec = len(mantissa.split(".", 1)[1]) if "." in mantissa else 0
        return max(0, m_dec - exp)
    return len(s.split(".", 1)[1]) if "." in s else 0


def _to_float(num_str: str) -> float | None:
    try:
        v = float(num_str.replace(",", "").replace("−", "-"))
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _parse_cell_number(raw: str, *, header_has_pct: bool = False) -> _ParsedCellNumber | None:
    text = _FOOTNOTE_CHARS_RE.sub("", str(raw or "").strip()).strip()
    if not text or text.lower() in ("na", "n/a", "nan", "null", "-", "–", "—", "nd"):
        return None

    m_unc = _MEAN_UNC_RE.match(text)
    if m_unc:
        v_s = m_unc.group("v1") if m_unc.group("v1") is not None else m_unc.group("v2")
        u_s = m_unc.group("u1") if m_unc.group("u1") is not None else m_unc.group("u2")
        has_pct = bool(
            header_has_pct
            or m_unc.group("p1")
            or m_unc.group("p2")
            or m_unc.group("p3")
            or m_unc.group("p4")
        )
        v = _to_float(v_s)
        u = _to_float(u_s)
        if v is not None and u is not None and u >= 0.0:
            return _ParsedCellNumber(
                value=v,
                decimals=_count_decimals(v_s),
                has_explicit_pct=has_pct,
                uncertainty=u,
            )

    m_plain = _PLAIN_NUM_RE.match(text)
    if m_plain:
        v_s = m_plain.group("val")
        v = _to_float(v_s)
        if v is not None:
            return _ParsedCellNumber(
                value=v,
                decimals=_count_decimals(v_s),
                has_explicit_pct=bool(header_has_pct or m_plain.group("pct")),
                uncertainty=None,
            )
    return None


def _coerce_table(
    source: ExtractedTable | Mapping[str, Any] | str | Path, *, default_id: str
) -> ExtractedTable:
    if isinstance(source, ExtractedTable):
        return source
    if isinstance(source, (str, Path)):
        resolved = existing_file_path(source)
        if resolved is None:
            raise FileNotFoundError(f"Reproduced table source not found: {source}")
        from ..ingest.xlsx import parse_data_file

        tables = parse_data_file(resolved)
        if not tables:
            raise ValueError(f"No tabular data parsed from {resolved}")
        return tables[0]
    if isinstance(source, Mapping):
        raw_headers = source.get("headers") or source.get("columns") or []
        raw_rows = source.get("rows") or source.get("data") or []
        headers = [str(h) for h in raw_headers]
        rows = [["" if c is None else str(c) for c in row] for row in raw_rows]
        ncols = max([len(headers), *(len(r) for r in rows)], default=0)
        if not headers and ncols > 0:
            headers = [f"col_{i + 1}" for i in range(ncols)]
        headers = (headers + [""] * ncols)[:ncols]
        rows = [(r + [""] * ncols)[:ncols] for r in rows]
        return ExtractedTable(
            table_id=str(source.get("table_id") or default_id),
            source_kind=str(source.get("source_kind") or "dict"),
            source_path=str(source.get("source_path") or ""),
            sheet_name=str(source.get("sheet_name") or ""),
            source_index=int(source.get("source_index", 0)),
            headers=headers,
            rows=rows,
            fig_name=str(source.get("fig_name") or ""),
            truncation_info=dict(source.get("truncation_info") or {}),
            row_source_numbers=[int(n) for n in (source.get("row_source_numbers") or ())],
            col_source_offset=int(source.get("col_source_offset", 0)),
        )
    raise TypeError(f"Unsupported table source type: {type(source).__name__}")


def _transpose_table(tbl: ExtractedTable) -> ExtractedTable:
    if not tbl.headers or not tbl.rows:
        return tbl
    matrix = [list(tbl.headers), *[list(r) for r in tbl.rows]]
    ncols = max(len(r) for r in matrix)
    padded = [(r + [""] * ncols)[:ncols] for r in matrix]
    transposed = [[padded[r][c] for r in range(len(padded))] for c in range(ncols)]
    return ExtractedTable(
        table_id=tbl.table_id,
        source_kind=tbl.source_kind,
        source_path=tbl.source_path,
        sheet_name=tbl.sheet_name,
        source_index=tbl.source_index,
        headers=transposed[0],
        rows=transposed[1:],
        fig_name=tbl.fig_name,
        truncation_info=dict(tbl.truncation_info),
        row_source_numbers=[],
        col_source_offset=0,
    )


def _resolve_key_col_indices(tbl: ExtractedTable, key_cols: Sequence[str] | None) -> list[int]:
    if not tbl.headers:
        return []
    if key_cols:
        indices: list[int] = []
        norm_headers = [_norm_label(h) for h in tbl.headers]
        norm_headers_nu = [_norm_label_no_unit(h) for h in tbl.headers]
        for kc in key_cols:
            nk = _norm_label(str(kc))
            nk_nu = _norm_label_no_unit(str(kc))
            matched: int | None = None
            for idx, (nh, nhu) in enumerate(zip(norm_headers, norm_headers_nu)):
                if nh == nk or nhu == nk_nu:
                    matched = idx
                    break
            if matched is not None and matched not in indices:
                indices.append(matched)
        return indices

    # Auto-detect leading label column when majority of cells in col 0 are non-numeric strings.
    if tbl.rows:
        col0_vals = [r[0].strip() for r in tbl.rows if r and r[0].strip()]
        if col0_vals:
            non_num = sum(1 for v in col0_vals if _parse_cell_number(v) is None)
            if non_num * 2 >= len(col0_vals):
                return [0]
    return []


def _align_columns(
    paper: ExtractedTable,
    repro: ExtractedTable,
    paper_key_idxs: list[int],
    repro_key_idxs: list[int],
) -> tuple[list[tuple[int, int]], list[str], list[str]]:
    p_non_key = [i for i in range(len(paper.headers)) if i not in paper_key_idxs]
    r_non_key = [i for i in range(len(repro.headers)) if i not in repro_key_idxs]

    matched: list[tuple[int, int]] = []
    used_r: set[int] = set()

    # Pass 1: exact normalized header match
    for pi in p_non_key:
        pn = _norm_label(paper.headers[pi])
        for ri in r_non_key:
            if ri in used_r:
                continue
            if _norm_label(repro.headers[ri]) == pn and pn:
                matched.append((pi, ri))
                used_r.add(ri)
                break

    # Pass 2: unit-stripped header match (e.g. "Accuracy (%)" <-> "Accuracy")
    matched_p = {pi for pi, _ in matched}
    for pi in p_non_key:
        if pi in matched_p:
            continue
        pnu = _norm_label_no_unit(paper.headers[pi])
        if not pnu:
            continue
        cands = [
            ri
            for ri in r_non_key
            if ri not in used_r and _norm_label_no_unit(repro.headers[ri]) == pnu
        ]
        if len(cands) == 1:
            matched.append((pi, cands[0]))
            used_r.add(cands[0])
            matched_p.add(pi)

    unmatched_p = [paper.headers[pi] for pi in p_non_key if pi not in matched_p]
    unmatched_r = [repro.headers[ri] for ri in r_non_key if ri not in used_r]
    return matched, unmatched_p, unmatched_r


def _row_key_tuple(row: list[str], key_idxs: list[int], fallback_idx: int) -> tuple[str, ...]:
    if not key_idxs:
        return (f"__row_{fallback_idx}__",)
    return tuple(_norm_label(row[k]) if k < len(row) else "" for k in key_idxs)


def _align_rows(
    paper: ExtractedTable,
    repro: ExtractedTable,
    paper_key_idxs: list[int],
    repro_key_idxs: list[int],
) -> tuple[list[tuple[int, int, str]], list[str], list[str]]:
    repro_by_key: dict[tuple[str, ...], list[int]] = {}
    for r_idx, row in enumerate(repro.rows):
        k = _row_key_tuple(row, repro_key_idxs, r_idx)
        repro_by_key.setdefault(k, []).append(r_idx)

    matched: list[tuple[int, int, str]] = []
    used_repro: set[int] = set()
    unmatched_paper: list[str] = []

    for p_idx, row in enumerate(paper.rows):
        k = _row_key_tuple(row, paper_key_idxs, p_idx)
        lbl = (
            " | ".join(row[i] for i in paper_key_idxs if i < len(row))
            if paper_key_idxs
            else f"row_{p_idx}"
        )
        cand_list = repro_by_key.get(k) or []
        picked: int | None = None
        for ri in cand_list:
            if ri not in used_repro:
                picked = ri
                break
        if picked is not None:
            used_repro.add(picked)
            matched.append((p_idx, picked, lbl))
        else:
            unmatched_paper.append(lbl)

    unmatched_repro = [
        (
            " | ".join(repro.rows[ri][i] for i in repro_key_idxs if i < len(repro.rows[ri]))
            if repro_key_idxs
            else f"row_{ri}"
        )
        for ri in range(len(repro.rows))
        if ri not in used_repro
    ]
    return matched, unmatched_paper, unmatched_repro


def _alignment_score(
    paper: ExtractedTable,
    repro: ExtractedTable,
    key_cols: Sequence[str] | None,
) -> tuple[int, int, int]:
    p_keys = _resolve_key_col_indices(paper, key_cols)
    r_keys = _resolve_key_col_indices(repro, key_cols)
    col_matches, _, _ = _align_columns(paper, repro, p_keys, r_keys)
    row_matches, _, _ = _align_rows(paper, repro, p_keys, r_keys)
    return (2 * len(col_matches) + len(row_matches), len(col_matches), len(row_matches))


def _is_100x_scale_match(
    p_num: _ParsedCellNumber,
    r_num: _ParsedCellNumber,
    *,
    rtol: float,
    atol: float,
) -> tuple[bool, str]:
    """Return ``(is_100x_match, direction)`` when one value is in [0,1] and the other is ~100x in [0,100]."""
    pv, rv = p_num.value, r_num.value
    if abs(pv) < 1e-12 and abs(rv) < 1e-12:
        return False, ""
    half_ulp = 0.5 * (10.0 ** (-p_num.decimals))
    # Paper is percent-like (e.g. 84.2) and reproduced is proportion-like (0.842)
    if 0.0 <= abs(rv) <= 1.0001 and 1.0 < abs(pv) <= 100.0001:
        scaled = rv * 100.0
        tol = max(half_ulp, atol + rtol * abs(pv))
        if abs(pv - scaled) <= tol + 1e-12:
            return True, "paper_100x_repro"
    # Paper is proportion-like (0.842) and reproduced is percent-like (84.2)
    if 0.0 <= abs(pv) <= 1.0001 and 1.0 < abs(rv) <= 100.0001:
        scaled = pv * 100.0
        tol = max(half_ulp * 100.0, atol + rtol * abs(rv))
        if abs(rv - scaled) <= tol + 1e-12:
            return True, "repro_100x_paper"
    return False, ""


def _collect_truncation_events(tbl: ExtractedTable, label: str) -> list[TruncationEvent]:
    events: list[TruncationEvent] = []
    for k, v in sorted((tbl.truncation_info or {}).items()):
        if k in KNOWN_TRUNCATION_FLAGS and bool(v):
            events.append(
                TruncationEvent(
                    source_kind=label,
                    scope=tbl.table_id or label,
                    reason=k,
                )
            )
    return events


def diff_paper_vs_reproduced_table(
    paper_table: ExtractedTable | Mapping[str, Any],
    reproduced_source: str | Path | ExtractedTable | Mapping[str, Any],
    *,
    key_cols: list[str] | None = None,
    rtol: float = 1e-3,
    atol: float = 1e-6,
    allow_transpose: bool = True,
    allow_pct_scale: bool = True,
) -> dict[str, Any]:
    """Key-aligned cell-by-cell numerical diff between a paper table and reproduced output."""
    paper = _coerce_table(paper_table, default_id="paper_table")
    repro_raw = _coerce_table(reproduced_source, default_id="reproduced_table")

    transposed = False
    repro = repro_raw
    if allow_transpose and len(repro_raw.headers) >= 2 and len(repro_raw.rows) >= 1:
        norm_score = _alignment_score(paper, repro_raw, key_cols)
        repro_t = _transpose_table(repro_raw)
        trans_score = _alignment_score(paper, repro_t, key_cols)
        if trans_score[0] > norm_score[0] and trans_score[1] >= 1 and trans_score[2] >= 1:
            repro = repro_t
            transposed = True

    paper_key_idxs = _resolve_key_col_indices(paper, key_cols)
    repro_key_idxs = _resolve_key_col_indices(repro, key_cols)

    col_pairs, unmatched_p_cols, unmatched_r_cols = _align_columns(
        paper, repro, paper_key_idxs, repro_key_idxs
    )
    row_pairs, unmatched_p_rows, unmatched_r_rows = _align_rows(
        paper, repro, paper_key_idxs, repro_key_idxs
    )

    cells: list[TableDiffCell] = []
    matched_count = 0
    mismatched_count = 0
    borderline_count = 0
    unaligned_count = 0
    max_abs_diff: float | None = None
    max_rel_diff: float | None = None
    ambiguous_unit_examples: list[dict[str, Any]] = []

    for p_ridx, r_ridx, row_label in row_pairs:
        p_row = paper.rows[p_ridx]
        r_row = repro.rows[r_ridx]
        for p_cidx, r_cidx in col_pairs:
            p_hdr = paper.headers[p_cidx] if p_cidx < len(paper.headers) else f"col_{p_cidx}"
            r_hdr = repro.headers[r_cidx] if r_cidx < len(repro.headers) else f"col_{r_cidx}"
            p_txt = p_row[p_cidx] if p_cidx < len(p_row) else ""
            r_txt = r_row[r_cidx] if r_cidx < len(r_row) else ""

            ref = cell_a1_ref(paper, p_ridx, p_cidx)
            if ref is None:
                ref = f"{col_index_to_letters(paper.col_source_offset + p_cidx)}{p_ridx + 2}"

            p_hdr_pct = bool(_PCT_UNIT_RE.search(p_hdr))
            r_hdr_pct = bool(_PCT_UNIT_RE.search(r_hdr))
            p_num = _parse_cell_number(p_txt, header_has_pct=p_hdr_pct)
            r_num = _parse_cell_number(r_txt, header_has_pct=r_hdr_pct)

            if p_num is None and r_num is None:
                same_text = _norm_label(p_txt) == _norm_label(r_txt)
                status = "matched" if same_text else "unaligned"
                if same_text:
                    matched_count += 1
                else:
                    unaligned_count += 1
                cells.append(
                    TableDiffCell(
                        table_id=paper.table_id,
                        row_idx=p_ridx,
                        col_idx=p_cidx,
                        row_label=row_label,
                        col_label=p_hdr,
                        reported_text=p_txt,
                        reproduced_text=r_txt,
                        status=status,
                        cell_ref=ref,
                        note="text_match" if same_text else "non_numeric_diff",
                    )
                )
                continue

            if p_num is None or r_num is None:
                unaligned_count += 1
                cells.append(
                    TableDiffCell(
                        table_id=paper.table_id,
                        row_idx=p_ridx,
                        col_idx=p_cidx,
                        row_label=row_label,
                        col_label=p_hdr,
                        reported_text=p_txt,
                        reproduced_text=r_txt,
                        reported_value=p_num.value if p_num is not None else None,
                        reproduced_value=r_num.value if r_num is not None else None,
                        status="unaligned",
                        cell_ref=ref,
                        note="one_side_non_numeric",
                    )
                )
                continue

            lo_ulp, hi_ulp = ulp_rounding_interval(p_num.value, p_num.decimals)
            half_ulp = 0.5 * (hi_ulp - lo_ulp)
            abs_diff = abs(r_num.value - p_num.value)
            rel_diff = abs_diff / max(abs(p_num.value), 1e-12)
            eff_tol = max(half_ulp, float(atol) + float(rtol) * abs(p_num.value))

            if abs_diff <= eff_tol + 1e-12:
                status = "matched"
                note = "within_ulp_or_tolerance"
                matched_count += 1
            else:
                # Check for 100x % <-> [0,1] scale ambiguity BEFORE calling plain mismatch.
                is_100x = False
                scale_dir = ""
                if allow_pct_scale:
                    is_100x, scale_dir = _is_100x_scale_match(p_num, r_num, rtol=rtol, atol=atol)
                if is_100x and not (p_num.has_explicit_pct and r_num.has_explicit_pct):
                    status = "ambiguous_unit"
                    note = f"scale_100x_ambiguity:{scale_dir}"
                    unaligned_count += 1
                    ambiguous_unit_examples.append(
                        {
                            "cell_ref": ref,
                            "row_label": row_label,
                            "col_label": p_hdr,
                            "paper_text": p_txt,
                            "reproduced_text": r_txt,
                            "paper_value": p_num.value,
                            "reproduced_value": r_num.value,
                            "direction": scale_dir,
                            "paper_has_pct": p_num.has_explicit_pct,
                            "repro_has_pct": r_num.has_explicit_pct,
                        }
                    )
                elif (
                    p_num.uncertainty is not None
                    and abs_diff <= p_num.uncertainty + half_ulp + 1e-12
                ):
                    status = "borderline"
                    note = "within_reported_uncertainty_band"
                    borderline_count += 1
                elif abs_diff <= max(2.0 * eff_tol, eff_tol + 1e-6):
                    status = "borderline"
                    note = "within_2x_tolerance"
                    borderline_count += 1
                else:
                    status = "mismatched"
                    note = "exceeds_tolerance"
                    mismatched_count += 1

            if status != "ambiguous_unit":
                max_abs_diff = abs_diff if max_abs_diff is None else max(max_abs_diff, abs_diff)
                max_rel_diff = rel_diff if max_rel_diff is None else max(max_rel_diff, rel_diff)

            cells.append(
                TableDiffCell(
                    table_id=paper.table_id,
                    row_idx=p_ridx,
                    col_idx=p_cidx,
                    row_label=row_label,
                    col_label=p_hdr,
                    reported_text=p_txt,
                    reproduced_text=r_txt,
                    reported_value=p_num.value,
                    reproduced_value=r_num.value,
                    abs_diff=round(abs_diff, 8),
                    rel_diff=round(rel_diff, 8),
                    tolerance=round(eff_tol, 8),
                    status=status,
                    cell_ref=ref,
                    note=note,
                )
            )

    escalations: list[EscalationItem] = []
    if ambiguous_unit_examples:
        ex0 = ambiguous_unit_examples[0]
        escalations.append(
            EscalationItem(
                code=EscalationCode.AMBIGUOUS_TABLE_UNIT,
                question=(
                    f"Detected {len(ambiguous_unit_examples)} cell(s) with a 100x scale difference "
                    f"(e.g., {ex0['row_label']} / {ex0['col_label']}: paper={ex0['paper_text']!r} "
                    f"vs reproduced={ex0['reproduced_text']!r}) without explicit '%' unit on both sides. "
                    "Are these values percentages [0, 100] vs proportions [0, 1] or a true 100x mismatch?"
                ),
                blocking=True,
                candidates=(
                    EscalationCandidate(
                        candidate_id="treat_as_percent_vs_proportion",
                        label="Normalize 100x (% <-> [0,1]) scale",
                        description="Interpret larger values as percentage [0,100] and smaller values as [0,1] proportion.",
                        value={"scale_factor": 100.0},
                    ),
                    EscalationCandidate(
                        candidate_id="treat_as_raw_mismatch",
                        label="Keep raw units (100x discrepancy)",
                        description="Re-run diff with allow_pct_scale=False and treat cells as mismatched.",
                        value={"allow_pct_scale": False},
                    ),
                ),
                evidence=tuple(
                    EscalationEvidence(
                        source=f"{paper.table_id}!{ex['cell_ref']}",
                        excerpt=(
                            f"row={ex['row_label']!r}, col={ex['col_label']!r}: "
                            f"paper={ex['paper_text']!r} vs reproduced={ex['reproduced_text']!r}"
                        ),
                    )
                    for ex in ambiguous_unit_examples[:5]
                ),
                remediation="Specify explicit unit mapping or pass allow_pct_scale=False.",
            )
        )

    total_cells = len(cells)
    pass_rate = round(matched_count / total_cells, 6) if total_cells > 0 else 0.0

    trunc_events = [
        *_collect_truncation_events(paper, "paper_table"),
        *_collect_truncation_events(repro, "reproduced_table"),
    ]
    missing_modalities: list[str] = []
    if unmatched_p_cols:
        missing_modalities.append("unmatched_paper_columns")
    if unmatched_p_rows:
        missing_modalities.append("unmatched_paper_rows")
    if escalations:
        missing_modalities.append("unresolved_unit_scale_escalation")

    checks_failed = mismatched_count + (len(ambiguous_unit_examples) if escalations else 0)
    coverage = evaluate_coverage(
        checked_modalities=("table_numeric_diff",) if total_cells > 0 else (),
        missing_modalities=missing_modalities,
        requested_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
        achieved_tier=(
            ReproducibilityTier.L4_FULL_REPRODUCED
            if total_cells > 0
            and checks_failed == 0
            and not missing_modalities
            and not trunc_events
            else ReproducibilityTier.L1_INTERNAL_CONSISTENCY
        ),
        truncation_events=trunc_events,
        checks_executed=total_cells,
        checks_skipped=unaligned_count,
        checks_failed=checks_failed,
    )

    result = TableDiffResult(
        table_id=paper.table_id,
        total_cells=total_cells,
        matched_cells=matched_count,
        mismatched_cells=mismatched_count,
        borderline_cells=borderline_count,
        unaligned_cells=unaligned_count,
        max_abs_diff=round(max_abs_diff, 8) if max_abs_diff is not None else None,
        max_rel_diff=round(max_rel_diff, 8) if max_rel_diff is not None else None,
        pass_rate=pass_rate,
        cells=tuple(cells),
    )

    out = result.to_dict()
    out.update(
        {
            "never_guessed": True,
            "transposed": transposed,
            "matched_columns": [
                {"paper_col": paper.headers[pi], "reproduced_col": repro.headers[ri]}
                for pi, ri in col_pairs
            ],
            "unmatched_paper_columns": unmatched_p_cols,
            "unmatched_reproduced_columns": unmatched_r_cols,
            "unmatched_paper_rows": unmatched_p_rows,
            "unmatched_reproduced_rows": unmatched_r_rows,
            "escalations": [esc.to_dict() for esc in escalations],
            "coverage": coverage.to_dict(),
        }
    )
    return out


__all__ = ["diff_paper_vs_reproduced_table"]
