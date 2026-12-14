"""Table highlight-focus detector (P0 deep-screen).

Authors / journals often mark suspicious or source-of-truth cells with
yellow (or other) fills in SI spreadsheets. ManuSift already extracts
those into ``ExtractedTable.highlighted_cells`` during XLSX ingest.

This detector **closes the loop**:

1. Inventory every table that has visible fills.
2. Focus numeric forensics on highlighted columns / rows
   (duplicate values, fixed offsets, perfect arithmetic, zero SD-like
   concentration on marked cells).
3. Surface findings that name the fig (``fig_name``) and cell coords
   so a reviewer can jump straight to the author's marks.

Not a misconduct verdict — a prioritization + local-pattern screen.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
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
from .table_stats import _format_table_label, _safe_tables

# Common "highlighter" RGB fills (case-insensitive, no #).
# Includes Excel standard yellows and light amber themes used in SI.
_YELLOW_LIKE = {
    "FFFF00",
    "FFFFFF00",
    "FFFF99",
    "FFEB9C",
    "FFF2CC",
    "FFC000",
    "FFD966",
    "FFE699",
    "FFFFCC",
    "00FFFF00",  # some xlsx store AARRGGBB
}

MIN_MARKED_VALUES = 3
MIN_HIGHLIGHT_OFFSET_HIGH_N = 6
MIN_HIGHLIGHT_OFFSET_DISTINCT = 3
MAX_HIGHLIGHT_OFFSET_PER_TABLE = 10
_TRIVIAL_OFFSET_VALUES = frozenset({Decimal("0"), Decimal("1"), Decimal("-1")})


def _decimal_cell(cell: Any) -> Decimal | None:
    text = str(cell).strip()
    if not text:
        return None
    try:
        return Decimal(text.replace(",", "").rstrip("%"))
    except InvalidOperation:
        return None


def _round_d(value: Decimal, places: str = "0.000001") -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _is_yellow_like(fill: str | None) -> bool:
    if not fill:
        return False
    f = str(fill).upper().replace("#", "")
    if f in _YELLOW_LIKE:
        return True
    # AARRGGBB → RRGGBB
    if len(f) == 8 and f[2:] in _YELLOW_LIKE:
        return True
    # Loose: high R+G, low B → yellowish
    if len(f) == 6:
        try:
            r, g, b = int(f[0:2], 16), int(f[2:4], 16), int(f[4:6], 16)
            if r >= 200 and g >= 180 and b <= 160:
                return True
        except ValueError:
            pass
    return False


def _json(payload: dict[str, Any]) -> str:
    def conv(v: Any) -> Any:
        if isinstance(v, Decimal):
            if v == int(v):
                return int(v)
            return float(v)
        if isinstance(v, list):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        return v

    return json.dumps(conv(payload), ensure_ascii=False)


def _safe_nonneg_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return None
    return iv if iv >= 0 else None


def _safe_pos_int(val: Any) -> int | None:
    iv = _safe_nonneg_int(val)
    return iv if (iv is not None and iv > 0) else None


def _cell_value_str(c: dict[str, Any], rows: list[list[Any]], ri: int, ci: int) -> str | None:
    val = c.get("value")
    if val is None and 0 <= ri < len(rows) and 0 <= ci < len(rows[ri]):
        val = rows[ri][ci]
    if val is None:
        return None
    return str(val).strip()


def _fill_note(fill: str | None, prefix: str = "") -> str:
    f = str(fill or "").strip().lstrip("#")
    if prefix and f:
        return f"{prefix} (fill #{f})"
    if prefix:
        return prefix
    if f:
        return f"fill #{f}"
    return "highlighted cell"


class TableHighlightFocusDetector:
    """Prioritize author-highlighted spreadsheet cells for deep table checks."""

    name = "table_highlight_focus"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        tables = _safe_tables(doc)
        n_with_hl = 0
        n_hl_cells = 0
        n_yellow = 0
        seen_offset_pairs: set[tuple[str, int, int]] = set()
        first_hl_label: str | None = None
        first_hl_tid: str | None = None
        first_hl_rows: list[int] = []
        first_hl_total_rows = 0
        summary_cell_highlights: list[dict[str, Any]] = []

        for t_index, table in enumerate(tables):
            cells = list(getattr(table, "highlighted_cells", None) or [])
            if not cells:
                continue
            n_with_hl += 1
            n_hl_cells += len(cells)
            label = _format_table_label(table, t_index)
            headers = list(getattr(table, "headers", None) or [])
            rows = list(getattr(table, "rows", None) or [])
            fig_name = getattr(table, "fig_name", "") or ""
            table_id = str(getattr(table, "table_id", "") or "").strip()
            tid_or_none = table_id or None

            yellow = [c for c in cells if _is_yellow_like(str(c.get("fill") or ""))]
            n_yellow += len(yellow)
            fills = Counter(str(c.get("fill") or "?") for c in cells)

            inv_unique_rows: list[int] = []
            seen_inv_rows: set[int] = set()
            inv_highlights: list[dict[str, Any]] = []
            for c in cells:
                ri = _safe_nonneg_int(c.get("row"))
                ci = _safe_nonneg_int(c.get("col"))
                if ri is None:
                    continue
                if ri not in seen_inv_rows:
                    seen_inv_rows.add(ri)
                    inv_unique_rows.append(ri)
                if ci is not None and len(inv_highlights) < MAX_CELL_HIGHLIGHTS:
                    fill_str = str(c.get("fill") or "").strip()
                    val_str = _cell_value_str(c, rows, ri, ci)
                    src_row = _safe_pos_int(c.get("source_row"))
                    hl_item = make_cell_highlight(
                        table=table,
                        table_id=tid_or_none,
                        row_idx=ri,
                        col_idx=ci,
                        role="highlight",
                        value=val_str,
                        note=_fill_note(
                            fill_str,
                            "yellow highlight" if _is_yellow_like(fill_str) else "",
                        ),
                        excel_row=src_row,
                    )
                    inv_highlights.append(hl_item)
                    if len(summary_cell_highlights) < MAX_CELL_HIGHLIGHTS:
                        summary_cell_highlights.append(hl_item)
            inv_row_indices = inv_unique_rows[:MAX_ANNOTATED_ROWS]
            if first_hl_tid is None and tid_or_none is not None:
                first_hl_label = label
                first_hl_tid = tid_or_none
                first_hl_rows = inv_row_indices
                first_hl_total_rows = len(inv_unique_rows)

            # --- 1) Inventory finding ---
            sev = "medium" if yellow or len(cells) >= 5 else "low"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=sev,  # type: ignore[arg-type]
                    title=(
                        f"{label}: {len(cells)} highlighted cell(s)"
                        + (f" ({len(yellow)} yellow-like)" if yellow else "")
                    ),
                    location=label,
                    evidence=_json(
                        {
                            "check": "highlight_inventory",
                            "table_id": table_id,
                            "fig_name": fig_name,
                            "n_highlighted": len(cells),
                            "n_yellow_like": len(yellow),
                            "fill_counts": dict(fills.most_common(8)),
                            "sample_cells": [
                                {
                                    "row": c.get("row"),
                                    "col": c.get("col"),
                                    "source_row": c.get("source_row"),
                                    "source_col": c.get("source_col"),
                                    "value": c.get("value"),
                                    "fill": c.get("fill"),
                                }
                                for c in cells[:12]
                            ],
                        }
                    ),
                    raw={
                        "kind": "highlight_inventory",
                        "table_id": table_id,
                        "annotation_left_table": label,
                        "left_table_id": tid_or_none,
                        "row_indices": inv_row_indices,
                        "first_row_idx": inv_row_indices[0] if inv_row_indices else None,
                        "total_matched_rows": len(inv_unique_rows),
                        "cell_highlights": inv_highlights,
                        "fig_name": fig_name,
                        "n_highlighted": len(cells),
                        "n_yellow_like": len(yellow),
                    },
                )
            )

            # --- 2) Column-focused checks on highlighted columns ---
            by_col: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for c in cells:
                try:
                    col = int(c.get("col", -1))
                except (TypeError, ValueError):
                    continue
                if col < 0:
                    continue
                by_col[col].append(c)

            for col, col_cells in sorted(by_col.items()):
                header = (
                    headers[col]
                    if col < len(headers)
                    else f"col_{col + 1}"
                )
                values: list[Decimal] = []
                texts: list[str] = []
                col_num_entries: list[tuple[int | None, Decimal, str, str, int | None]] = []
                for c in col_cells:
                    r = c.get("row")
                    ri = _safe_nonneg_int(r)
                    val = c.get("value")
                    if val is None:
                        # fall back to table grid
                        if ri is not None and ri < len(rows) and col < len(rows[ri]):
                            val = rows[ri][col]
                    text = str(val or "").strip()
                    if not text:
                        continue
                    texts.append(text)
                    d = _decimal_cell(text)
                    if d is not None:
                        values.append(d)
                        col_num_entries.append(
                            (
                                ri,
                                d,
                                text,
                                str(c.get("fill") or "").strip(),
                                _safe_pos_int(c.get("source_row")),
                            )
                        )

                if len(values) >= MIN_MARKED_VALUES:
                    # Improbable exact repeats among marked cells (ignore routine sparse 0 / binary 1 repeats)
                    most_val, most_n = Counter(values).most_common(1)[0]
                    is_trivial_repeat = most_val in (Decimal("0"), Decimal("1"), Decimal("-1"))
                    if most_n / len(values) >= 0.75 and most_n >= MIN_MARKED_VALUES:
                        rep_entries = [
                            e for e in col_num_entries if e[1] == most_val and e[0] is not None
                        ]
                        rep_unique_rows: list[int] = []
                        seen_rep_r: set[int] = set()
                        for ri, _d, _txt, _fl, _sr in rep_entries:
                            if ri is not None and ri not in seen_rep_r:
                                seen_rep_r.add(ri)
                                rep_unique_rows.append(ri)
                        rep_row_indices = rep_unique_rows[:MAX_ANNOTATED_ROWS]
                        rep_highlights = [
                            make_cell_highlight(
                                table=table,
                                table_id=tid_or_none,
                                row_idx=ri,
                                col_idx=col,
                                role="highlight",
                                value=txt,
                                note=_fill_note(fl, f"repeated {most_val}"),
                                excel_row=sr,
                            )
                            for ri, _d, txt, fl, sr in rep_entries[:MAX_CELL_HIGHLIGHTS]
                            if ri is not None
                        ]
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity="medium" if is_trivial_repeat else "high",
                                title=(
                                    f"{label} highlighted column '{header}' "
                                    f"repeats value {most_val} in {most_n}/"
                                    f"{len(values)} marked cells"
                                ),
                                location=f"{label}, highlighted col {col + 1}",
                                evidence=_json(
                                    {
                                        "check": "highlight_column_repeated_values",
                                        "column": header,
                                        "col_index": col,
                                        "n_marked_numeric": len(values),
                                        "repeated_value": most_val,
                                        "repeat_count": most_n,
                                        "fig_name": fig_name,
                                        "table_id": table_id,
                                    }
                                ),
                                raw={
                                    "kind": "highlight_column_repeated_values",
                                    "column": header,
                                    "annotation_left_table": label,
                                    "left_table_id": tid_or_none,
                                    "left_col_idx": col,
                                    "row_indices": rep_row_indices,
                                    "first_row_idx": (
                                        rep_row_indices[0] if rep_row_indices else None
                                    ),
                                    "total_matched_rows": len(rep_unique_rows),
                                    "cell_highlights": rep_highlights,
                                    "repeat_count": most_n,
                                    "n": len(values),
                                },
                            )
                        )
                    # Zero variance on marked cells
                    if len(set(values)) == 1:
                        zv_entries = [e for e in col_num_entries if e[0] is not None]
                        zv_unique_rows: list[int] = []
                        seen_zv_r: set[int] = set()
                        for ri, _d, _txt, _fl, _sr in zv_entries:
                            if ri is not None and ri not in seen_zv_r:
                                seen_zv_r.add(ri)
                                zv_unique_rows.append(ri)
                        zv_row_indices = zv_unique_rows[:MAX_ANNOTATED_ROWS]
                        zv_highlights = [
                            make_cell_highlight(
                                table=table,
                                table_id=tid_or_none,
                                row_idx=ri,
                                col_idx=col,
                                role="highlight",
                                value=txt,
                                note=_fill_note(fl, f"constant {values[0]}"),
                                excel_row=sr,
                            )
                            for ri, _d, txt, fl, sr in zv_entries[:MAX_CELL_HIGHLIGHTS]
                            if ri is not None
                        ]
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity="medium",
                                title=(
                                    f"{label} highlighted column '{header}' "
                                    "has zero variance among marked cells"
                                ),
                                location=f"{label}, highlighted col {col + 1}",
                                evidence=_json(
                                    {
                                        "check": "highlight_column_zero_variance",
                                        "column": header,
                                        "value": values[0],
                                        "n": len(values),
                                        "fig_name": fig_name,
                                    }
                                ),
                                raw={
                                    "kind": "highlight_column_zero_variance",
                                    "column": header,
                                    "annotation_left_table": label,
                                    "left_table_id": tid_or_none,
                                    "left_col_idx": col,
                                    "row_indices": zv_row_indices,
                                    "first_row_idx": (
                                        zv_row_indices[0] if zv_row_indices else None
                                    ),
                                    "total_matched_rows": len(zv_unique_rows),
                                    "cell_highlights": zv_highlights,
                                },
                            )
                        )
                    # Near-perfect arithmetic on marked numeric sequence
                    # (only when marks are in increasing row order)
                    ordered = sorted(
                        col_cells,
                        key=lambda x: int(x.get("row") or 0),
                    )
                    seq: list[Decimal] = []
                    seq_entries: list[tuple[int | None, str, str, int | None]] = []
                    for c in ordered:
                        ri = _safe_nonneg_int(c.get("row"))
                        d = _decimal_cell(c.get("value"))
                        val_txt = str(c.get("value") or "").strip() if d is not None else ""
                        if d is None:
                            if ri is not None and ri < len(rows) and col < len(rows[ri]):
                                d = _decimal_cell(rows[ri][col])
                                val_txt = str(rows[ri][col]).strip()
                        if d is not None:
                            seq.append(d)
                            seq_entries.append(
                                (
                                    ri,
                                    val_txt or str(d),
                                    str(c.get("fill") or "").strip(),
                                    _safe_pos_int(c.get("source_row")),
                                )
                            )
                    if len(seq) >= 4:
                        diffs = [
                            _round_d(seq[i + 1] - seq[i])
                            for i in range(len(seq) - 1)
                        ]
                        if len(set(diffs)) == 1 and diffs[0] != 0:
                            ap_unique_rows: list[int] = []
                            seen_ap_r: set[int] = set()
                            for ri, _txt, _fl, _sr in seq_entries:
                                if ri is not None and ri not in seen_ap_r:
                                    seen_ap_r.add(ri)
                                    ap_unique_rows.append(ri)
                            ap_row_indices = ap_unique_rows[:MAX_ANNOTATED_ROWS]
                            ap_highlights = [
                                make_cell_highlight(
                                    table=table,
                                    table_id=tid_or_none,
                                    row_idx=ri,
                                    col_idx=col,
                                    role="highlight",
                                    value=txt,
                                    note=_fill_note(fl, f"AP step {diffs[0]}"),
                                    excel_row=sr,
                                )
                                for ri, txt, fl, sr in seq_entries[:MAX_CELL_HIGHLIGHTS]
                                if ri is not None
                            ]
                            findings.append(
                                Finding.make(
                                    trace_id=doc.trace_id,
                                    detector=self.name,
                                    severity="medium",
                                    title=(
                                        f"{label} highlighted column '{header}' "
                                        "forms an arithmetic progression"
                                    ),
                                    location=f"{label}, highlighted col {col + 1}",
                                    evidence=_json(
                                        {
                                            "check": "highlight_arithmetic_progression",
                                            "column": header,
                                            "step": diffs[0],
                                            "n": len(seq),
                                            "fig_name": fig_name,
                                        }
                                    ),
                                    raw={
                                        "kind": "highlight_arithmetic_progression",
                                        "step": str(diffs[0]),
                                        "annotation_left_table": label,
                                        "left_table_id": tid_or_none,
                                        "left_col_idx": col,
                                        "row_indices": ap_row_indices,
                                        "first_row_idx": (
                                            ap_row_indices[0] if ap_row_indices else None
                                        ),
                                        "total_matched_rows": len(ap_unique_rows),
                                        "cell_highlights": ap_highlights,
                                        "formula_detail": f"step = {diffs[0]}",
                                    },
                                )
                            )

            # --- 3) Pair of highlighted columns: fixed offset ---
            col_items = sorted(by_col.items())
            col_row_values: dict[int, dict[int, Decimal]] = {}
            col_row_meta: dict[int, dict[int, tuple[str, str, int | None]]] = {}
            for col, col_cells in col_items:
                row_map: dict[int, Decimal] = {}
                meta_map: dict[int, tuple[str, str, int | None]] = {}
                for c in sorted(col_cells, key=lambda x: int(x.get("row") or 0)):
                    r = c.get("row")
                    try:
                        ri = int(r) if r is not None else -1
                    except (TypeError, ValueError):
                        ri = -1
                    if ri < 0 or ri in row_map:
                        continue
                    d = _decimal_cell(c.get("value"))
                    val_txt = str(c.get("value") or "").strip() if d is not None else ""
                    if d is None:
                        if 0 <= ri < len(rows) and col < len(rows[ri]):
                            d = _decimal_cell(rows[ri][col])
                            val_txt = str(rows[ri][col]).strip()
                    if d is not None:
                        row_map[ri] = d
                        meta_map[ri] = (
                            val_txt or str(d),
                            str(c.get("fill") or "").strip(),
                            _safe_pos_int(c.get("source_row")),
                        )
                if len(row_map) >= MIN_MARKED_VALUES:
                    col_row_values[col] = row_map
                    col_row_meta[col] = meta_map

            table_pair_key = table_id or f"table_{t_index}"
            offset_candidates: list[tuple[int, int, int, int, int, Finding]] = []
            col_keys = sorted(col_row_values)
            for i, left_col in enumerate(col_keys):
                for right_col in col_keys[i + 1 :]:
                    pair_key = (table_pair_key, min(left_col, right_col), max(left_col, right_col))
                    if pair_key in seen_offset_pairs:
                        continue
                    left_map = col_row_values[left_col]
                    right_map = col_row_values[right_col]
                    shared_rows = sorted(left_map.keys() & right_map.keys())
                    n = len(shared_rows)
                    if n < MIN_MARKED_VALUES:
                        continue
                    left = [left_map[ri] for ri in shared_rows]
                    right = [right_map[ri] for ri in shared_rows]
                    diffs = [_round_d(right[j] - left[j]) for j in range(n)]
                    if len(set(diffs)) != 1:
                        continue
                    offset = diffs[0]
                    abs_offset = abs(float(offset))
                    distinct_values = min(len(set(left)), len(set(right)))
                    is_trivial_set = (
                        set(left).issubset(_TRIVIAL_OFFSET_VALUES)
                        and set(right).issubset(_TRIVIAL_OFFSET_VALUES)
                    )
                    # Zero-offset identical trivial/low-diversity columns (flags, zeros,
                    # binary indicators, constant markers) are not additive shifts -> skip.
                    if abs_offset <= 1e-9 and (
                        is_trivial_set or distinct_values < MIN_HIGHLIGHT_OFFSET_DISTINCT
                    ):
                        continue
                    seen_offset_pairs.add(pair_key)

                    if (
                        abs_offset > 1e-6
                        and n >= MIN_HIGHLIGHT_OFFSET_HIGH_N
                        and distinct_values >= MIN_HIGHLIGHT_OFFSET_DISTINCT
                    ):
                        sev_off = "high"
                        sev_rank = 3
                    elif (
                        n >= MIN_HIGHLIGHT_OFFSET_HIGH_N
                        and distinct_values >= MIN_HIGHLIGHT_OFFSET_DISTINCT
                    ):
                        sev_off = "medium"
                        sev_rank = 2
                    else:
                        sev_off = "low"
                        sev_rank = 1

                    lh = (
                        headers[left_col]
                        if left_col < len(headers)
                        else f"col_{left_col + 1}"
                    )
                    rh = (
                        headers[right_col]
                        if right_col < len(headers)
                        else f"col_{right_col + 1}"
                    )
                    off_row_indices = shared_rows[:MAX_ANNOTATED_ROWS]
                    formula_text = f"{rh} - {lh} = {offset}"
                    left_meta = col_row_meta.get(left_col, {})
                    right_meta = col_row_meta.get(right_col, {})
                    off_aligned_pairs = [
                        make_aligned_pair(
                            left_table=table,
                            right_table=table,
                            left_row_idx=ri,
                            right_row_idx=ri,
                            left_col_idx=left_col,
                            right_col_idx=right_col,
                            left_value=left_meta[ri][0] if ri in left_meta else None,
                            right_value=right_meta[ri][0] if ri in right_meta else None,
                            relation_note=formula_text,
                        )
                        for ri in shared_rows[:MAX_ALIGNED_PAIRS]
                    ]
                    offset_candidates.append(
                        (
                            sev_rank,
                            n,
                            distinct_values,
                            left_col,
                            right_col,
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity=sev_off,  # type: ignore[arg-type]
                                title=(
                                    f"{label} highlighted columns '{lh}' and "
                                    f"'{rh}' have fixed offset {offset}"
                                ),
                                location=(
                                    f"{label}, highlighted cols "
                                    f"{left_col + 1} & {right_col + 1}"
                                ),
                                evidence=_json(
                                    {
                                        "check": "highlight_fixed_offset",
                                        "left_column": lh,
                                        "right_column": rh,
                                        "offset": offset,
                                        "n": n,
                                        "distinct_values": distinct_values,
                                        "fig_name": fig_name,
                                        "table_id": table_id,
                                    }
                                ),
                                raw={
                                    "kind": "highlight_fixed_offset",
                                    "check": "highlight_fixed_offset",
                                    "offset": str(offset),
                                    "n": n,
                                    "distinct_values": distinct_values,
                                    "annotation_left_table": label,
                                    "left_table_id": tid_or_none,
                                    "annotation_right_table": label,
                                    "right_table_id": tid_or_none,
                                    "left_column": lh,
                                    "left_col_idx": left_col,
                                    "right_column": rh,
                                    "right_col_idx": right_col,
                                    "row_indices": off_row_indices,
                                    "right_row_indices": off_row_indices,
                                    "first_row_idx": (
                                        off_row_indices[0] if off_row_indices else None
                                    ),
                                    "total_matched_rows": len(shared_rows),
                                    "aligned_pairs": off_aligned_pairs,
                                    "cell_highlights": [],
                                    "formula_detail": formula_text,
                                    "table_id": table_id,
                                },
                            ),
                        )
                    )

            offset_candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3], item[4]))
            for _sr, _n, _dv, _lc, _rc, f_off in offset_candidates[:MAX_HIGHLIGHT_OFFSET_PER_TABLE]:
                findings.append(f_off)

        if n_with_hl == 0:
            return DetectorResult(detector=self.name, findings=[], ok=True)

        summary_raw: dict[str, Any] = {
            "kind": "highlight_summary",
            "n_tables_with_highlights": n_with_hl,
            "n_highlighted_cells": n_hl_cells,
            "n_yellow_like": n_yellow,
        }
        if first_hl_tid is not None:
            summary_raw.update(
                {
                    "annotation_left_table": first_hl_label,
                    "left_table_id": first_hl_tid,
                    "row_indices": first_hl_rows,
                    "first_row_idx": first_hl_rows[0] if first_hl_rows else None,
                    "total_matched_rows": first_hl_total_rows,
                    "cell_highlights": summary_cell_highlights,
                }
            )
        summary = Finding.make(
            trace_id=doc.trace_id,
            detector=self.name,
            severity="medium" if n_yellow or n_hl_cells >= 10 else "low",
            title=(
                f"table highlight focus: {n_hl_cells} marked cell(s) across "
                f"{n_with_hl} table(s)"
                + (f"; {n_yellow} yellow-like" if n_yellow else "")
            ),
            location="table_highlight_focus",
            evidence=_json(
                {
                    "check": "highlight_summary",
                    "n_tables_with_highlights": n_with_hl,
                    "n_highlighted_cells": n_hl_cells,
                    "n_yellow_like": n_yellow,
                    "n_component_findings": len(findings),
                    "note": (
                        "Author/editor fills prioritize these cells for "
                        "manual review; component checks scan only marked "
                        "columns for copy/offset/AP patterns."
                    ),
                }
            ),
            raw=summary_raw,
        )
        return DetectorResult(
            detector=self.name,
            findings=[summary, *findings],
            ok=True,
        )
