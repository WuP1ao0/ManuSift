"""Pure-stdlib spreadsheet and table coordinate engine shared across ManuSift layers.

Provides exact 0-based table <-> 1-based Excel A1 coordinate conversion and
canonical highlight / aligned-pair payload builders with ZERO third-party deps.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ANNOTATED_ROWS = 50
MAX_ALIGNED_PAIRS = 25
MAX_CELL_HIGHLIGHTS = 30

_A1_REF_RE = re.compile(r"^\s*\$?([A-Za-z]{1,4})\$?([1-9]\d*)\s*$")
_COL_LETTERS_RE = re.compile(r"^\s*\$?([A-Za-z]{1,4})\s*$")


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_pos_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def col_index_to_letters(col_0based: int) -> str:
    """Convert a 0-based column index to Excel column letters (0 -> 'A', 26 -> 'AA')."""
    if not _is_nonneg_int(col_0based):
        raise ValueError(f"col_0based must be a non-negative int, got {col_0based!r}")
    n = col_0based + 1
    letters: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


# Backward-compatible alias for code migrated from v0.3 manusift_core.table_coords.
col_index_to_excel_letter = col_index_to_letters


def col_letters_to_index(letters: str) -> int:
    """Convert Excel column letters (e.g. 'A', 'AA', '$C') to a 0-based column index."""
    if not isinstance(letters, str):
        raise TypeError(f"letters must be a str, got {letters!r}")
    m = _COL_LETTERS_RE.match(letters)
    if not m:
        raise ValueError(f"Invalid Excel column letters: {letters!r}")
    col_1based = 0
    for ch in m.group(1).upper():
        col_1based = col_1based * 26 + (ord(ch) - ord("A") + 1)
    return col_1based - 1


def parse_a1_ref(ref: str) -> tuple[int, int] | None:
    """Parse an Excel A1 reference (e.g. 'C14', '$C$14') into ``(row_1based, col_0based)``."""
    if not isinstance(ref, str):
        return None
    m = _A1_REF_RE.match(ref)
    if not m:
        return None
    letters, row_str = m.group(1).upper(), m.group(2)
    row_1based = int(row_str)
    if row_1based <= 0:
        return None
    return row_1based, col_letters_to_index(letters)


# Backward-compatible alias for code migrated from v0.3 manusift_core.table_coords.
parse_a1_cell_ref = parse_a1_ref


def excel_row_for(table: Any, row_idx: int) -> int | None:
    """Return the 1-based source Excel/CSV row number for ``table.rows[row_idx]``."""
    if table is None or not _is_nonneg_int(row_idx):
        return None
    row_nums = getattr(table, "row_source_numbers", None)
    if isinstance(row_nums, (list, tuple)) and row_idx < len(row_nums):
        val = row_nums[row_idx]
        if _is_pos_int(val):
            return val
    return None


def cell_a1_ref(table: Any, row_idx: int, col_idx: int) -> str | None:
    """Compute the 1-based Excel A1 reference for ``(row_idx, col_idx)`` in ``table``."""
    if table is None or not _is_nonneg_int(row_idx) or not _is_nonneg_int(col_idx):
        return None
    excel_row = excel_row_for(table, row_idx)
    if excel_row is None:
        return None
    col_offset = getattr(table, "col_source_offset", 0)
    if not _is_nonneg_int(col_offset):
        col_offset = 0
    return f"{col_index_to_letters(col_offset + col_idx)}{excel_row}"


def cell_text(table: Any, row_idx: int, col_idx: int) -> str | None:
    """Safe bounds-checked string lookup of ``table.rows[row_idx][col_idx]``."""
    if table is None or not _is_nonneg_int(row_idx) or not _is_nonneg_int(col_idx):
        return None
    rows = getattr(table, "rows", None)
    if not isinstance(rows, (list, tuple)) or row_idx >= len(rows):
        return None
    row = rows[row_idx]
    if not isinstance(row, (list, tuple)) or col_idx >= len(row):
        return None
    val = row[col_idx]
    return None if val is None else str(val)


def _basename_and_stem(path_str: str | None) -> tuple[str, str]:
    if not path_str:
        return "", ""
    cleaned = str(path_str).strip().replace("\\", "/").rstrip("/")
    if not cleaned:
        return "", ""
    base = cleaned.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if ("." in base and not base.startswith(".")) else base
    return base.lower(), stem.lower()


def resolve_a1_to_table_coord(
    tables: list[Any],
    *,
    file_name: str | None,
    sheet_name: str | None,
    cell_ref: str,
) -> tuple[str, int, int] | None:
    """Map a 1-based Excel A1 ref + file/sheet name to ``(table_id, row_idx, col_idx)``."""
    parsed = parse_a1_ref(cell_ref)
    if parsed is None or not tables:
        return None
    row_1based, col_0based = parsed
    want_base, want_stem = _basename_and_stem(file_name)
    want_sheet = (sheet_name or "").strip().lower()

    def _match_tables(allow_stem_fallback: bool) -> tuple[str, int, int] | None:
        for table in tables:
            tid = str(getattr(table, "table_id", "") or "").strip()
            if not tid:
                continue
            if want_base:
                t_base, t_stem = _basename_and_stem(getattr(table, "source_path", None))
                if not allow_stem_fallback:
                    if t_base != want_base:
                        continue
                else:
                    if t_base != want_base and (not want_stem or t_stem != want_stem):
                        continue
            if want_sheet:
                t_sheet = str(getattr(table, "sheet_name", "") or "").strip().lower()
                if t_sheet != want_sheet:
                    continue
            row_nums = getattr(table, "row_source_numbers", None)
            if not isinstance(row_nums, (list, tuple)) or not row_nums:
                continue
            try:
                row_idx = row_nums.index(row_1based)
            except ValueError:
                continue
            rows = getattr(table, "rows", None) or []
            if row_idx >= len(rows):
                continue
            col_offset = getattr(table, "col_source_offset", 0)
            if not _is_nonneg_int(col_offset):
                col_offset = 0
            col_idx = col_0based - col_offset
            headers = getattr(table, "headers", None) or []
            row_len = len(rows[row_idx]) if isinstance(rows[row_idx], (list, tuple)) else 0
            width = max(len(headers), row_len)
            if 0 <= col_idx < width:
                return tid, row_idx, col_idx
        return None

    exact = _match_tables(allow_stem_fallback=False)
    if exact is not None:
        return exact
    if want_base:
        return _match_tables(allow_stem_fallback=True)
    return None


def make_cell_highlight(
    *,
    table: Any | None = None,
    table_id: str | None = None,
    row_idx: int,
    col_idx: int,
    role: str = "anomaly",
    value: str | None = None,
    note: str | None = None,
    cell_ref: str | None = None,
    excel_row: int | None = None,
) -> dict[str, Any]:
    """Build a canonical table cell highlight payload."""
    tid = table_id
    if tid is None and table is not None:
        raw_tid = str(getattr(table, "table_id", "") or "").strip()
        tid = raw_tid or None
    resolved_excel_row = (
        excel_row
        if excel_row is not None
        else (excel_row_for(table, row_idx) if table is not None else None)
    )
    resolved_cell_ref = (
        cell_ref
        if cell_ref is not None
        else (cell_a1_ref(table, row_idx, col_idx) if table is not None else None)
    )
    resolved_value = (
        value
        if value is not None
        else (cell_text(table, row_idx, col_idx) if table is not None else None)
    )
    return {
        "table_id": tid,
        "row_idx": int(row_idx),
        "col_idx": int(col_idx),
        "role": role,
        "cell_ref": resolved_cell_ref,
        "excel_row": resolved_excel_row,
        "value": resolved_value,
        "note": note,
    }


def make_aligned_pair(
    *,
    left_table: Any | None = None,
    right_table: Any | None = None,
    left_row_idx: int,
    right_row_idx: int | None = None,
    left_col_idx: int | None = None,
    right_col_idx: int | None = None,
    third_col_idx: int | None = None,
    third_row_idx: int | None = None,
    relation_note: str | None = None,
    left_value: str | None = None,
    right_value: str | None = None,
    third_value: str | None = None,
) -> dict[str, Any]:
    """Build a canonical aligned pair (or triple) payload for table comparisons."""
    r_tbl = right_table if right_table is not None else left_table
    r_row = (
        right_row_idx
        if right_row_idx is not None
        else (left_row_idx if right_col_idx is not None else None)
    )

    l_excel = excel_row_for(left_table, left_row_idx) if left_table is not None else None
    l_ref = (
        cell_a1_ref(left_table, left_row_idx, left_col_idx)
        if left_table is not None and left_col_idx is not None
        else None
    )
    l_val = (
        left_value
        if left_value is not None
        else (
            cell_text(left_table, left_row_idx, left_col_idx)
            if left_table is not None and left_col_idx is not None
            else None
        )
    )

    r_excel = excel_row_for(r_tbl, r_row) if r_tbl is not None and r_row is not None else None
    r_ref = (
        cell_a1_ref(r_tbl, r_row, right_col_idx)
        if r_tbl is not None and r_row is not None and right_col_idx is not None
        else None
    )
    r_val = (
        right_value
        if right_value is not None
        else (
            cell_text(r_tbl, r_row, right_col_idx)
            if r_tbl is not None and r_row is not None and right_col_idx is not None
            else None
        )
    )

    out: dict[str, Any] = {
        "left_row_idx": int(left_row_idx),
        "left_col_idx": int(left_col_idx) if left_col_idx is not None else None,
        "left_excel_row": l_excel,
        "left_cell_ref": l_ref,
        "left_value": l_val,
        "right_row_idx": int(r_row) if r_row is not None else None,
        "right_col_idx": int(right_col_idx) if right_col_idx is not None else None,
        "right_excel_row": r_excel,
        "right_cell_ref": r_ref,
        "right_value": r_val,
        "relation_note": relation_note,
    }

    if third_col_idx is not None or third_value is not None or third_row_idx is not None:
        t_row = third_row_idx if third_row_idx is not None else left_row_idx
        t_excel = (
            excel_row_for(left_table, t_row)
            if left_table is not None and t_row is not None
            else None
        )
        t_ref = (
            cell_a1_ref(left_table, t_row, third_col_idx)
            if left_table is not None and t_row is not None and third_col_idx is not None
            else None
        )
        t_val = (
            third_value
            if third_value is not None
            else (
                cell_text(left_table, t_row, third_col_idx)
                if left_table is not None and t_row is not None and third_col_idx is not None
                else None
            )
        )
        out["third_row_idx"] = int(t_row) if t_row is not None else None
        out["third_col_idx"] = int(third_col_idx) if third_col_idx is not None else None
        out["third_excel_row"] = t_excel
        out["third_cell_ref"] = t_ref
        out["third_value"] = t_val

    return out


__all__ = [
    "MAX_ALIGNED_PAIRS",
    "MAX_ANNOTATED_ROWS",
    "MAX_CELL_HIGHLIGHTS",
    "cell_a1_ref",
    "cell_text",
    "col_index_to_excel_letter",
    "col_index_to_letters",
    "col_letters_to_index",
    "excel_row_for",
    "make_aligned_pair",
    "make_cell_highlight",
    "parse_a1_cell_ref",
    "parse_a1_ref",
    "resolve_a1_to_table_coord",
]
