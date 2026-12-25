"""Excel worksheet figure/table panel boundary detection.

Extracted cleanly from legacy `manusift.tools.safe_read_b` so `ingest.xlsx`
has zero dependency on legacy agent tools.
"""

from __future__ import annotations

import re
from typing import Any

_FIG_HEADER_RE = re.compile(
    r"^\s*(?:Fig|Tab|Table)\.?\s*\S+",
    re.IGNORECASE,
)


def _looks_like_fig_header(cell_value: object) -> str | None:
    if not isinstance(cell_value, str):
        return None
    s = cell_value.strip()
    if not s:
        return None
    if not _FIG_HEADER_RE.match(s):
        return None
    return s.rstrip(":").strip()


def _is_blank_row(ws: Any, row_idx: int, col_count: int) -> bool:
    for c in range(col_count):
        v = ws.cell(row=row_idx + 1, column=c + 1).value
        if v is not None and str(v).strip():
            return False
    return True


def _is_blank_col(ws: Any, col_idx: int, row_count: int, *, row_start: int = 0) -> bool:
    for r in range(row_start, row_count):
        v = ws.cell(row=r + 1, column=col_idx + 1).value
        if v is not None and str(v).strip():
            return False
    return True


def detect_xlsx_figs(ws: Any) -> list[dict[str, int | str]]:
    """Detect all fig/table panel boundaries in a single openpyxl worksheet."""
    max_row = ws.max_row
    max_col = ws.max_column
    if max_row == 0 or max_col == 0:
        return []

    headers: list[tuple[str, int, int]] = []

    def scan_band(r_start: int, r_end: int) -> None:
        for r in range(r_start, min(r_end, max_row)):
            for c in range(max_col):
                name = _looks_like_fig_header(ws.cell(row=r + 1, column=c + 1).value)
                if name:
                    headers.append((name, r, c))

    scan_band(0, 2)
    last_seen = max((h[1] for h in headers), default=-1)
    chunk = 50
    r = last_seen + 1
    while r < max_row:
        scan_band(r, r + chunk)
        new = [h for h in headers if h[1] >= r]
        if new:
            r = max(h[1] for h in new) + 1
        else:
            r += chunk

    seen: set[str] = set()
    unique: list[tuple[str, int, int]] = []
    for h in headers:
        if h[0] in seen:
            continue
        seen.add(h[0])
        unique.append(h)
    if not unique:
        return []

    by_row: dict[int, list[tuple[str, int, int]]] = {}
    by_col: dict[int, list[tuple[str, int, int]]] = {}
    for h in unique:
        by_row.setdefault(h[1], []).append(h)
        by_col.setdefault(h[2], []).append(h)
    for row_entries in by_row.values():
        row_entries.sort(key=lambda x: x[2])
    for col_entries in by_col.values():
        col_entries.sort(key=lambda x: x[1])

    bboxes: list[dict[str, int | str]] = []
    for name, hdr_row, hdr_col in unique:
        right_excl: int | None = None
        for h2 in by_row[hdr_row]:
            if h2[2] > hdr_col:
                right_excl = h2[2]
                break
        if right_excl is None:
            c = hdr_col + 1
            while c < max_col:
                if _is_blank_col(ws, c, max_row, row_start=hdr_row):
                    right_excl = c
                    break
                c += 1
        if right_excl is None:
            right_excl = max_col

        bottom_excl: int | None = None
        for h2 in by_col[hdr_col]:
            if h2[1] > hdr_row:
                bottom_excl = h2[1]
                break
        if bottom_excl is None:
            r = hdr_row + 1
            while r < max_row:
                if _is_blank_row(ws, r, max_col):
                    bottom_excl = r
                    break
                r += 1
        if bottom_excl is None:
            bottom_excl = max_row

        bboxes.append(
            {
                "name": name,
                "top": hdr_row,
                "left": hdr_col,
                "right": right_excl - 1,
                "bottom": bottom_excl - 1,
                "header_row": hdr_row,
                "header_col": hdr_col,
            }
        )
    return bboxes
