"""Companion-data-file ingest (R-audit, 2026-06).

The PDF is not the whole
story. Many manuscripts
ship their raw numbers in
companion XLSX / CSV / TSV
files: ``Source_Data_Fig1.xlsx``,
``MOESM3_supplementary_data.xlsx``,
``data.csv`` and so on.
The four table-statistics
detectors (``BenfordDetector``,
``DuplicateRowDetector``,
``OutlierDetector``,
``RoundBiasDetector``) all
read ``doc.tables`` -- and
before this module existed
``doc.tables`` was always
empty because nothing ever
populated it.

This module turns a path
into a list of
``ExtractedTable`` records.
It supports three input
formats:

  1. ``.xlsx`` -- via
     ``openpyxl`` (3.1.x).
     Each sheet becomes one
     ``ExtractedTable``. Empty
     sheets and sheets with
     no header row are
     skipped.

  2. ``.csv`` / ``.tsv`` --
     ``csv`` from the standard
     library. Each file
     becomes one
     ``ExtractedTable``.

  3. ``.json`` -- a
     ``{"headers": [...],
     "rows": [[...]]}`` shape.
     Useful when the user has
     already exported data via
     the ``extract_table_from_image``
     tool.

The module is deliberately
*filesystem-only*. Callers
point it at a path and get
back records; it does not
decide *which* files to read
or *when*. The web upload
flow uses
``ingest.discover_companion_files``
to find the right files for a
given job, then calls
``parse_data_file`` on each
one. CLI callers use the
public ``iter_data_files_in``
helper.
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import math
import re
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from ..contracts import ExtractedTable
from ..path_utils import existing_dir_path, existing_file_path

log = logging.getLogger(__name__)


# File extensions we
# know how to parse.
# Anything else is
# silently skipped --
# the caller's loop
# iterates many
# files and the
# vast majority are
# images / PDFs we
# do not want to
# false-positive on.
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".xlsx", ".xlsm", ".csv", ".tsv", ".json"}
)
ARCHIVE_EXTENSIONS: frozenset[str] = frozenset({".zip"})
MAX_ARCHIVE_MEMBER_BYTES = 25 * 1024 * 1024

# Companion spreadsheet ingestion caps (giant-workbook stability & latency budgets).
MAX_SHEETS_PER_WORKBOOK = 16
MAX_ROWS_PER_SHEET = 2_000
MAX_EMPTY_ROW_PROBE = 5_000
EMPTY_ROW_PROBE_SECONDS = 0.15
MAX_COLS_PER_SHEET = 64
MAX_TOTAL_CELLS_PER_FILE = 150_000
MAX_SECONDS_PER_WORKBOOK = 3.0
MAX_FULL_DOM_BYTES = 2_500_000
MAX_FULL_DOM_CELLS = 50_000
MAX_FULL_DOM_UNCOMPRESSED_XML_BYTES = 4_000_000
MAX_CSV_BYTES = 25 * 1024 * 1024

_DIM_REF_RE = re.compile(
    rb'dimension\s+ref="([A-Za-z]+)(\d+)(?::([A-Za-z]+)(\d+))?"'
)
_GBK_COMMON_PAIR_RE = re.compile(rb"[\xb0-\xf7][\xa1-\xfe]")


def _cell_is_numeric_like(s: str) -> bool:
    t = s.strip()
    if not t:
        return False
    cleaned = t.replace(",", "").replace("$", "").replace("\u20ac", "").rstrip("%").strip()
    if not cleaned:
        return False
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def _row_is_header_like(cells: list[str]) -> bool:
    """True when strictly more than half of non-empty cells are non-numeric labels."""
    non_empty = [c.strip() for c in cells if c.strip()]
    if not non_empty:
        return False
    label_cnt = sum(1 for c in non_empty if not _cell_is_numeric_like(c))
    return label_cnt * 2 > len(non_empty)


def _is_single_cell_banner(cells: list[str]) -> str | None:
    """Return stripped banner text if row has exactly 1 non-empty non-numeric cell."""
    non_empty = [c.strip() for c in cells if c.strip()]
    if len(non_empty) != 1:
        return None
    text = non_empty[0]
    if _cell_is_numeric_like(text):
        return None
    return text


def _effective_row_width(cells: list[str]) -> int:
    w = len(cells)
    while w > 0 and not cells[w - 1].strip():
        w -= 1
    return w


def _decode_csv_bytes(raw: bytes) -> tuple[str, str]:
    """Decode CSV/TSV bytes with fallback: utf-8-sig -> gb18030(CJK) -> cp1252 -> gb18030 -> latin-1."""
    try:
        return raw.decode("utf-8-sig"), "utf-8-sig"
    except UnicodeDecodeError:
        pass
    if _GBK_COMMON_PAIR_RE.search(raw):
        try:
            text = raw.decode("gb18030")
            if any("\u4e00" <= ch <= "\u9fff" for ch in text):
                return text, "gb18030"
        except UnicodeDecodeError:
            pass
    for enc in ("cp1252", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


_EXCEL_DEC_ZERO_RE = re.compile(r"\.(0+)(#*)")


def _format_excel_number(value: int | float, number_format: str) -> str:
    """Format an Excel numeric value using ``cell.number_format`` to preserve
    displayed trailing zeros (e.g. ``102.30`` under ``0.00``)."""
    fmt = (number_format or "").strip()
    if not fmt or fmt.lower() in ("general", "@"):
        return str(value)
    # Positive format section (before first ';')
    sec = fmt.split(";", 1)[0]
    # Remove quoted literal text and bracketed color/locale tokens
    sec = re.sub(r'"[^"]*"', "", sec)
    sec = re.sub(r"\[[^\]]*\]", "", sec)
    # Skip scientific notation and date/time formats
    if re.search(r"[eE][+-]|(?:yy|mm|dd|hh|ss)", sec):
        return str(value)
    is_pct = "%" in sec
    m = _EXCEL_DEC_ZERO_RE.search(sec)
    if is_pct:
        scaled = float(value) * 100.0
        dec = len(m.group(1)) if m else 0
        return f"{scaled:.{dec}f}%"
    if not m:
        return str(value)
    min_dec = len(m.group(1))
    opt_dec = len(m.group(2))
    if opt_dec == 0:
        return f"{float(value):.{min_dec}f}"
    # Format to max decimals, then trim trailing zeros down to min_dec
    s = f"{float(value):.{min_dec + opt_dec}f}"
    if "." in s:
        head, frac = s.split(".", 1)
        trimmed = frac.rstrip("0")
        if len(trimmed) < min_dec:
            trimmed = trimmed.ljust(min_dec, "0")
        return f"{head}.{trimmed}" if trimmed else head
    return s


def _raw_value_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return str(value)
        return str(value)
    return str(value)


def _row_has_non_empty_value(raw_row: Iterable[object]) -> bool:
    for v in raw_row:
        if v is not None and _raw_value_text(v).strip():
            return True
    return False


def _cell_text(cell: object) -> str:
    value = getattr(cell, "value", None)
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return str(value)
        fmt = str(getattr(cell, "number_format", "") or "")
        return _format_excel_number(value, fmt)
    return str(value)


def _col_letters_to_index(letters: bytes) -> int:
    idx = 0
    for ch in letters.upper():
        if 65 <= ch <= 90:
            idx = idx * 26 + (ch - 64)
    return idx


def _should_use_read_only_xlsx(path: Path) -> bool:
    """Return True when an .xlsx/.xlsm should be streamed with ``read_only=True``.

    Full-DOM openpyxl loading (needed for fill highlights & multi-fig bbox scan)
    is strictly gated to small workbooks (compressed <= 2.5 MB, uncompressed
    sheet XML <= 4 MB, estimated cells <= 50,000, sheets <= 16). Giant omics
    workbooks fall back to fast streaming so ingestion never blows up latency.
    """
    try:
        if path.stat().st_size > MAX_FULL_DOM_BYTES:
            return True
    except OSError:
        return True
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            sheet_infos = [
                info
                for info in infos
                if info.filename.startswith("xl/worksheets/sheet")
                and info.filename.endswith(".xml")
            ]
            if len(sheet_infos) > MAX_SHEETS_PER_WORKBOOK:
                return True
            if sum(info.file_size for info in sheet_infos) > MAX_FULL_DOM_UNCOMPRESSED_XML_BYTES:
                return True
            for info in infos:
                if (
                    info.filename == "xl/sharedStrings.xml"
                    and info.file_size > MAX_FULL_DOM_UNCOMPRESSED_XML_BYTES
                ):
                    return True
            est_cells = 0
            for info in sheet_infos:
                try:
                    with zf.open(info, "r") as fh:
                        head = fh.read(2048)
                except Exception:  # noqa: BLE001
                    continue
                m = _DIM_REF_RE.search(head)
                if m:
                    c1 = _col_letters_to_index(m.group(1))
                    r1 = int(m.group(2))
                    c2 = _col_letters_to_index(m.group(3)) if m.group(3) else c1
                    r2 = int(m.group(4)) if m.group(4) else r1
                    rows_n = max(0, r2 - r1 + 1)
                    cols_n = max(0, c2 - c1 + 1)
                    est_cells += rows_n * cols_n
                    if est_cells > MAX_FULL_DOM_CELLS:
                        return True
    except (zipfile.BadZipFile, OSError):
        return True
    return False


def _cell_fill(cell: object) -> str | None:
    """Return a compact fill marker for visibly highlighted cells."""
    fill = getattr(cell, "fill", None)
    if fill is None or getattr(fill, "fill_type", None) in (None, "none"):
        return None
    color = getattr(fill, "fgColor", None) or getattr(fill, "start_color", None)
    if color is None:
        return None
    rgb = getattr(color, "rgb", None)
    if isinstance(rgb, str):
        normalized = rgb.upper()
        if normalized in {"00000000", "000000"}:
            return None
        return normalized[-6:] if len(normalized) == 8 else normalized
    indexed = getattr(color, "indexed", None)
    if indexed is not None:
        return f"indexed:{indexed}"
    theme = getattr(color, "theme", None)
    if theme is not None:
        return f"theme:{theme}"
    return None


def _highlight_entry(
    cell: object,
    *,
    row: int,
    col: int,
    value: str,
) -> dict[str, object] | None:
    fill = _cell_fill(cell)
    if fill is None:
        return None
    return {
        "row": row,
        "col": col,
        "source_row": getattr(cell, "row", 0),
        "source_col": getattr(cell, "column", 0),
        "value": value,
        "fill": fill,
    }


def _short_id(*parts: str) -> str:
    """Stable, short
    identifier for a
    table -- the
    renderer's
    ``markdown_path``
    uses this so the
    LLM can quote
    a specific table
    in its report
    without
    re-discovering
    it.

    Hash the joined
    parts (file path
    + sheet name +
    index) with the
    first 12 hex
    chars of
    ``sha1``. Avoids
    PII in the
    table id while
    still being
    reproducible
    across runs.
    """
    h = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()
    return h[:12]


def parse_xlsx(
    path: str | Path,
    *,
    source_path: str | None = None,
) -> list[ExtractedTable]:
    """Turn an ``.xlsx`` file
    into a list of
    ``ExtractedTable``
    (one per non-empty
    sheet, or
    **one per
    fig** if a
    sheet
    contains
    multiple
    fig
    panels).

    OpenPyXL is imported
    lazily so the rest of
    the package loads even
    if ``openpyxl`` is not
    installed -- the
    upload endpoint still
    works for PDF-only
    jobs.

    **R-2026-06-19 (Phase
    C, per-fig
    xlsx):** a sheet like
    ``Sfig.2`` containing
    6 side-by-side figs
    (``Fig.S1a`` ...
    ``Fig.S1f``) now
    produces **6
    ``ExtractedTable``
    records** instead of
    one big flattened
    table. Each
    ``ExtractedTable``
    carries the matched
    fig name in
    ``fig_name`` and the
    (top, bottom, left, right)
    bbox in ``bbox`` so
    detectors can emit
    fig-aware finding
    titles and the user
    can pass precise
    ranges to a
    detector.

    Sheets with **no
    detected fig
    headers** (the
    common single-table
    case) still produce
    **one
    ``ExtractedTable``**
    with the full sheet
    as before.

    Empty sheets (zero rows
    after the header row)
    are skipped. Sheets
    where the header row is
    entirely ``None`` are
    also skipped (they
    usually indicate an
    image-only sheet).
    """
    import openpyxl  # type: ignore

    p = existing_file_path(path)
    if p is None:
        raise FileNotFoundError(str(path))
    out: list[ExtractedTable] = []
    sp = source_path or str(p)
    t_start = time.perf_counter()
    deadline = t_start + MAX_SECONDS_PER_WORKBOOK
    remaining_cells = MAX_TOTAL_CELLS_PER_FILE
    use_read_only = _should_use_read_only_xlsx(p)

    wb = openpyxl.load_workbook(
        str(p),
        read_only=use_read_only,
        data_only=True,
    )
    sheets_total = 0
    sheets_parsed = 0
    workbook_deadline_hit = False
    try:
        all_sheet_names = list(wb.sheetnames)
        sheets_total = len(all_sheet_names)
        sheet_names = all_sheet_names[:MAX_SHEETS_PER_WORKBOOK]
        for s_index, sheet_name in enumerate(sheet_names):
            if time.perf_counter() >= deadline:
                workbook_deadline_hit = True
                log.info(
                    "xlsx parse cap reached for %s at sheet %d/%d (remaining_cells=%d, elapsed=%.2fs)",
                    p.name,
                    s_index,
                    sheets_total,
                    remaining_cells,
                    time.perf_counter() - t_start,
                )
                break
            if remaining_cells <= 0:
                log.info(
                    "xlsx parse cap reached for %s at sheet %d/%d (remaining_cells=%d, elapsed=%.2fs)",
                    p.name,
                    s_index,
                    sheets_total,
                    remaining_cells,
                    time.perf_counter() - t_start,
                )
                break
            ws = wb[sheet_name]
            try:
                if use_read_only:
                    sheet_tables, cells_used = _parse_xlsx_sheet_streaming(
                        ws,
                        sp,
                        sheet_name,
                        s_index,
                        remaining_cells=remaining_cells,
                        deadline=deadline,
                    )
                else:
                    sheet_tables, cells_used = _parse_xlsx_sheet(
                        ws,
                        sp,
                        sheet_name,
                        s_index,
                        remaining_cells=remaining_cells,
                        deadline=deadline,
                    )
            except Exception as exc:  # noqa: BLE001
                log.info(
                    "xlsx sheet %r failed: %s",
                    sheet_name,
                    exc,
                )
                continue
            sheets_parsed += 1
            remaining_cells = max(0, remaining_cells - cells_used)
            for t in sheet_tables:
                if t.truncation_info.get("deadline_hit"):
                    workbook_deadline_hit = True
            out.extend(sheet_tables)
    finally:
        wb.close()

    truncated_sheets = sheets_parsed < sheets_total
    for t in out:
        info = t.truncation_info
        if use_read_only:
            info["streamed_no_highlights"] = True
            info["fig_split_skipped"] = True
        if truncated_sheets:
            info["truncated_sheets"] = True
        if workbook_deadline_hit:
            info["deadline_hit"] = True
        if info:
            info["sheets_total"] = sheets_total
            info["sheets_parsed"] = sheets_parsed
    # Stamp figure key from filename when sheet-level fig headers
    # were not detected (Nature Source_Data_Fig3.xlsx style).
    file_fig = _fig_name_from_path(sp)
    if file_fig:
        for t in out:
            if not (getattr(t, "fig_name", None) or "").strip():
                try:
                    object.__setattr__(t, "fig_name", file_fig)
                except Exception:
                    try:
                        t.fig_name = file_fig  # type: ignore[misc]
                    except Exception:
                        pass
    return out


def _fig_name_from_path(path: str) -> str:
    """``Source_Data_Fig3_MOESM6.xlsx`` → ``Fig.3``; ED_Fig2 → ``ED_Fig.2``."""
    stem = Path(path).stem
    m_ed = re.search(
        r"(?:ed|extended[_\s-]?data)[_\s-]?fig(?:ure)?[_\s.-]*(\d+[a-zA-Z]?)",
        stem,
        re.I,
    )
    if m_ed:
        return f"ED_Fig.{m_ed.group(1)}"
    m = re.search(r"fig(?:ure)?[_\s.-]*([sS]?\d+[a-zA-Z]?)", stem, re.I)
    if m:
        tag = m.group(1)
        if tag.lower().startswith("s"):
            return f"Fig.S{tag[1:]}"
        return f"Fig.{tag}"
    return ""


def _parse_xlsx_sheet_streaming(
    ws: Any,
    sp: str,
    sheet_name: str,
    s_index: int,
    *,
    remaining_cells: int = MAX_TOTAL_CELLS_PER_FILE,
    deadline: float | None = None,
) -> tuple[list[ExtractedTable], int]:
    """Stream one worksheet in ``read_only=True, values_only=True`` mode with strict caps.

    Preserves full non-empty column width (up to ``MAX_COLS_PER_SHEET``), detects
    single-cell title banners (promoting the following wider row to ``headers``
    and recording the banner text as ``fig_name``), and populates ``truncation_info``.
    """
    if remaining_cells <= 0:
        return [], 0
    headers: list[str] = []
    rows: list[list[str]] = []
    row_source_numbers: list[int] = []
    header_found = False
    banner_candidate: str | None = None
    synthetic_headers = False
    fig_name = ""
    cells_used = 0
    max_width = 0
    truncated_rows = False
    truncated_cols = False
    deadline_hit = False

    ws_max_col = getattr(ws, "max_column", None)
    if isinstance(ws_max_col, int) and ws_max_col > MAX_COLS_PER_SHEET:
        truncated_cols = True
        effective_max_col = MAX_COLS_PER_SHEET
    elif isinstance(ws_max_col, int) and ws_max_col > 0:
        effective_max_col = ws_max_col
    else:
        effective_max_col = MAX_COLS_PER_SHEET + 1

    max_scan_rows = MAX_ROWS_PER_SHEET + 12
    probe_max_row = max_scan_rows + MAX_EMPTY_ROW_PROBE
    rows_beyond_window_unverified = False
    probe_deadline: float | None = None
    for i, raw_row in enumerate(
        ws.iter_rows(
            max_row=probe_max_row + 1,
            max_col=effective_max_col,
            values_only=True,
        )
    ):
        if i >= max_scan_rows:
            if _row_has_non_empty_value(raw_row):
                truncated_rows = True
                break
            if i >= probe_max_row:
                rows_beyond_window_unverified = True
                break
            if probe_deadline is None:
                now = time.perf_counter()
                probe_deadline = (
                    min(now + EMPTY_ROW_PROBE_SECONDS, deadline)
                    if deadline is not None
                    else now + EMPTY_ROW_PROBE_SECONDS
                )
            if ((i - max_scan_rows) % 200 == 199) and time.perf_counter() >= probe_deadline:
                rows_beyond_window_unverified = True
                break
            continue
        if deadline is not None and i > 0 and (i % 200 == 0) and time.perf_counter() >= deadline:
            deadline_hit = True
            truncated_rows = True
            break
        raw_cells = [_raw_value_text(v) for v in raw_row]
        if len(raw_cells) > MAX_COLS_PER_SHEET:
            if any(c.strip() for c in raw_cells[MAX_COLS_PER_SHEET:]):
                truncated_cols = True
            raw_cells = raw_cells[:MAX_COLS_PER_SHEET]
        row_w = _effective_row_width(raw_cells)
        if row_w == 0:
            if not header_found and i >= 9:
                return [], cells_used
            continue
        cells = raw_cells[:row_w]
        if not header_found:
            headers = cells
            header_found = True
            banner_candidate = _is_single_cell_banner(cells)
            max_width = max(max_width, row_w)
            cells_used += row_w
            continue
        if banner_candidate is not None and not rows:
            non_empty_cnt = sum(1 for c in cells if c.strip())
            if non_empty_cnt >= 2:
                fig_name = banner_candidate
                banner_candidate = None
                if _row_is_header_like(cells):
                    headers = cells
                    max_width = max(max_width, row_w)
                    cells_used += row_w
                    continue
                synthetic_headers = True
                headers = [f"col_{k + 1}" for k in range(row_w)]
            else:
                banner_candidate = None
        if len(rows) >= MAX_ROWS_PER_SHEET or cells_used >= remaining_cells:
            truncated_rows = True
            break
        rows.append(cells)
        row_source_numbers.append(i + 1)
        max_width = max(max_width, row_w)
        cells_used += max(row_w, max_width)
    if not rows or not any(h.strip() for h in headers):
        return [], cells_used

    target_width = min(max_width, MAX_COLS_PER_SHEET)
    norm_headers = (
        [f"col_{k + 1}" for k in range(target_width)]
        if synthetic_headers
        else (headers + [""] * target_width)[:target_width]
    )
    norm_rows = [
        (r + [""] * target_width)[:target_width] if len(r) != target_width else r
        for r in rows
    ]
    trunc_info: dict[str, Any] = {
        "streamed_no_highlights": True,
        "fig_split_skipped": True,
    }
    if truncated_rows:
        trunc_info["truncated_rows"] = True
    elif rows_beyond_window_unverified:
        trunc_info["rows_beyond_window_unverified"] = True
    if truncated_cols:
        trunc_info["truncated_cols"] = True
    if deadline_hit:
        trunc_info["deadline_hit"] = True

    return [
        ExtractedTable(
            table_id=_short_id(sp, sheet_name, str(s_index), fig_name),
            source_kind="xlsx",
            source_path=sp,
            sheet_name=sheet_name,
            source_index=s_index,
            headers=norm_headers,
            rows=norm_rows,
            fig_name=fig_name,
            bbox=None,
            highlighted_cells=[],
            truncation_info=trunc_info,
            row_source_numbers=row_source_numbers,
            col_source_offset=0,
        )
    ], cells_used


def _parse_xlsx_sheet(
    ws: Any,
    sp: str,
    sheet_name: str,
    s_index: int,
    *,
    remaining_cells: int = MAX_TOTAL_CELLS_PER_FILE,
    deadline: float | None = None,
) -> tuple[list[ExtractedTable], int]:
    """Parse one xlsx worksheet into one or more ``ExtractedTable``.

    R-2026-06-19 (Phase C):
    splits the sheet into
    one ``ExtractedTable``
    per fig (when multiple
    fig headers are
    detected), or one
    ``ExtractedTable`` for
    the whole sheet when
    no fig headers are
    found.

    The bbox stored on each
    ``ExtractedTable`` uses
    0-indexed
    [top..bottom] rows
    (inclusive) and
    [left..right] columns
    (right is exclusive on
    the slice but
    inclusive in the
    stored ``bbox`` dict
    so the renderer can
    show "rows 1-6, cols
    1-3" without +1
    arithmetic).
    """
    out: list[ExtractedTable] = []
    if remaining_cells <= 0:
        return out, 0
    bboxes: list[dict[str, Any]] = []
    max_r = getattr(ws, "max_row", 0) or 0
    max_c = getattr(ws, "max_column", 0) or 0
    if max_r <= MAX_ROWS_PER_SHEET * 2 and max_c <= MAX_COLS_PER_SHEET * 2:
        from .xlsx_figs import detect_xlsx_figs

        bboxes = detect_xlsx_figs(ws)
    if not bboxes:
        # No fig headers --
        # emit the sheet as
        # one table (legacy
        # behavior, preserves
        # the single-table
        # case).
        used = _append_sheet_as_one_table(
            ws,
            sp,
            sheet_name,
            s_index,
            out,
            remaining_cells=remaining_cells,
            deadline=deadline,
        )
        return out, used

    if len(bboxes) == 1:
        # One fig header but
        # the sheet also has
        # data below it -- a
        # "single-fig sheet".
        # Emit one table for
        # the whole sheet
        # but tag it with
        # ``fig_name`` so the
        # detector title can
        # still mention the
        # fig.
        bb = bboxes[0]
        used = _append_sheet_as_one_table(
            ws,
            sp,
            sheet_name,
            s_index,
            out,
            fig_name=bb["name"],
            bbox={
                "top": bb["top"],
                "bottom": bb["bottom"],
                "left": bb["left"],
                "right": bb["right"],
            },
            remaining_cells=remaining_cells,
            deadline=deadline,
        )
        return out, used

    # Multi-fig sheet:
    # emit one
    # ``ExtractedTable``
    # per fig, each
    # bounded to its
    # (rows, cols) bbox.
    total_used = 0
    for bb in bboxes:
        if total_used >= remaining_cells:
            break
        if deadline is not None and time.perf_counter() >= deadline:
            break
        headers: list[str] = []
        rows: list[list[str]] = []
        row_source_numbers: list[int] = []
        highlighted_cells: list[dict[str, object]] = []
        orig_right = int(bb["right"])
        orig_bottom = int(bb["bottom"])
        col_right = min(orig_right, int(bb["left"]) + MAX_COLS_PER_SHEET - 1)
        row_bottom = min(orig_bottom, int(bb["top"]) + MAX_ROWS_PER_SHEET)
        bb_truncated_cols = col_right < orig_right
        bb_truncated_rows = row_bottom < orig_bottom
        bb_deadline_hit = False
        for r_idx, r in enumerate(range(int(bb["top"]), row_bottom + 1)):
            if deadline is not None and r_idx > 0 and (r_idx % 200 == 0) and time.perf_counter() >= deadline:
                bb_deadline_hit = True
                bb_truncated_rows = True
                break
            row_cells: list[str] = []
            row_highlights: list[dict[str, object]] = []
            for c in range(int(bb["left"]), col_right + 1):
                cell = ws.cell(row=r + 1, column=c + 1)
                value = _cell_text(cell)
                row_cells.append(value)
                entry = _highlight_entry(
                    cell,
                    row=len(rows),
                    col=c - int(bb["left"]),
                    value=value,
                )
                if entry is not None:
                    row_highlights.append(entry)
            if r == int(bb["top"]):
                non_empty = [
                    c for c in row_cells if c.strip()
                ]
                if non_empty and all(
                    self_str_is_label(c)
                    for c in non_empty[:3]
                ):
                    headers = row_cells
                else:
                    headers = [
                        f"col_{i + 1}"
                        for i in range(len(row_cells))
                    ]
                    rows.append(row_cells)
                    row_source_numbers.append(r + 1)
                    highlighted_cells.extend(row_highlights)
                total_used += len(row_cells)
            else:
                if not any(c.strip() for c in row_cells):
                    continue
                if len(rows) >= MAX_ROWS_PER_SHEET or total_used >= remaining_cells:
                    bb_truncated_rows = True
                    break
                rows.append(row_cells)
                row_source_numbers.append(r + 1)
                highlighted_cells.extend(row_highlights)
                total_used += len(row_cells)
        if not rows:
            continue
        bb_trunc_info: dict[str, Any] = {}
        if bb_truncated_rows:
            bb_trunc_info["truncated_rows"] = True
        if bb_truncated_cols:
            bb_trunc_info["truncated_cols"] = True
        if bb_deadline_hit:
            bb_trunc_info["deadline_hit"] = True
        out.append(
            ExtractedTable(
                table_id=_short_id(
                    sp, sheet_name, str(s_index), bb["name"],
                ),
                source_kind="xlsx",
                source_path=sp,
                sheet_name=sheet_name,
                source_index=s_index,
                headers=headers,
                rows=rows,
                fig_name=bb["name"],
                bbox={
                    "top": bb["top"],
                    "bottom": row_bottom,
                    "left": bb["left"],
                    "right": col_right,
                },
                highlighted_cells=highlighted_cells,
                truncation_info=bb_trunc_info,
                row_source_numbers=row_source_numbers,
                col_source_offset=int(bb["left"]),
            )
        )
    return out, total_used


def _append_sheet_as_one_table(
    ws: Any,
    sp: str,
    sheet_name: str,
    s_index: int,
    out: list[ExtractedTable],
    *,
    fig_name: str = "",
    bbox: dict[str, int] | None = None,
    remaining_cells: int = MAX_TOTAL_CELLS_PER_FILE,
    deadline: float | None = None,
) -> int:
    """Append the whole sheet as one ``ExtractedTable`` (legacy / single-fig path)."""
    if remaining_cells <= 0:
        return 0
    headers: list[str] = []
    rows: list[list[str]] = []
    row_source_numbers: list[int] = []
    highlighted_cells: list[dict[str, object]] = []
    header_found = False
    banner_candidate: str | None = None
    synthetic_headers = False
    eff_fig_name = fig_name
    cells_used = 0
    max_width = 0
    truncated_rows = False
    truncated_cols = False
    deadline_hit = False

    ws_max_row = getattr(ws, "max_row", None)
    ws_max_col = getattr(ws, "max_column", None)
    if isinstance(ws_max_col, int) and ws_max_col > MAX_COLS_PER_SHEET:
        truncated_cols = True
    max_scan_rows = MAX_ROWS_PER_SHEET + 12
    iter_max_row = (
        min(int(ws_max_row), max_scan_rows)
        if isinstance(ws_max_row, int) and ws_max_row > 0
        else max_scan_rows + 1
    )
    iter_max_col = (
        min(int(ws_max_col), MAX_COLS_PER_SHEET)
        if isinstance(ws_max_col, int) and ws_max_col > 0
        else MAX_COLS_PER_SHEET
    )
    scanned_rows = 0
    rows_beyond_window_unverified = False
    for i, row in enumerate(
        ws.iter_rows(
            max_row=iter_max_row,
            max_col=iter_max_col,
        )
    ):
        if i >= max_scan_rows:
            if any(_cell_text(cell).strip() for cell in row):
                truncated_rows = True
            else:
                rows_beyond_window_unverified = True
            break
        scanned_rows = i + 1
        if deadline is not None and i > 0 and (i % 200 == 0) and time.perf_counter() >= deadline:
            deadline_hit = True
            truncated_rows = True
            break
        raw_cells = [_cell_text(cell) for cell in row]
        row_w = _effective_row_width(raw_cells)
        if row_w == 0:
            if not header_found and i >= 9:
                return cells_used
            continue
        cells = raw_cells[:row_w]
        if not header_found:
            headers = cells
            header_found = True
            banner_candidate = _is_single_cell_banner(cells)
            max_width = max(max_width, row_w)
            cells_used += row_w
            continue
        if banner_candidate is not None and not rows:
            non_empty_cnt = sum(1 for c in cells if c.strip())
            if non_empty_cnt >= 2:
                if not eff_fig_name:
                    eff_fig_name = banner_candidate
                banner_candidate = None
                if _row_is_header_like(cells):
                    headers = cells
                    max_width = max(max_width, row_w)
                    cells_used += row_w
                    continue
                synthetic_headers = True
                headers = [f"col_{k + 1}" for k in range(row_w)]
            else:
                banner_candidate = None
        if len(rows) >= MAX_ROWS_PER_SHEET or cells_used >= remaining_cells:
            truncated_rows = True
            break
        table_row = len(rows)
        for j, cell in enumerate(row[:row_w]):
            entry = _highlight_entry(
                cell,
                row=table_row,
                col=j,
                value=cells[j],
            )
            if entry is not None:
                highlighted_cells.append(entry)
        rows.append(cells)
        row_source_numbers.append(
            int(getattr(row[0], "row", 0) or (i + 1)) if row else (i + 1)
        )
        max_width = max(max_width, row_w)
        cells_used += max(row_w, max_width)
    if (
        not truncated_rows
        and not deadline_hit
        and isinstance(ws_max_row, int)
        and ws_max_row > scanned_rows
        and scanned_rows >= max_scan_rows
    ):
        probe_end_row = min(int(ws_max_row), scanned_rows + MAX_EMPTY_ROW_PROBE)
        now = time.perf_counter()
        probe_deadline = (
            min(now + EMPTY_ROW_PROBE_SECONDS, deadline)
            if deadline is not None
            else now + EMPTY_ROW_PROBE_SECONDS
        )
        probe_timed_out = False
        for p_idx, raw_row in enumerate(
            ws.iter_rows(
                min_row=scanned_rows + 1,
                max_row=probe_end_row,
                max_col=iter_max_col,
                values_only=True,
            )
        ):
            if _row_has_non_empty_value(raw_row):
                truncated_rows = True
                break
            if (p_idx % 200 == 199) and time.perf_counter() >= probe_deadline:
                probe_timed_out = True
                break
        if not truncated_rows and (probe_timed_out or int(ws_max_row) > probe_end_row):
            rows_beyond_window_unverified = True
    if not rows:
        return cells_used
    if not any(h.strip() for h in headers):
        return cells_used
    target_width = min(max_width, MAX_COLS_PER_SHEET)
    norm_headers = (
        [f"col_{k + 1}" for k in range(target_width)]
        if synthetic_headers
        else (headers + [""] * target_width)[:target_width]
    )
    norm_rows = [
        (r + [""] * target_width)[:target_width] if len(r) != target_width else r
        for r in rows
    ]
    trunc_info: dict[str, Any] = {}
    if truncated_rows:
        trunc_info["truncated_rows"] = True
    elif rows_beyond_window_unverified:
        trunc_info["rows_beyond_window_unverified"] = True
    if truncated_cols:
        trunc_info["truncated_cols"] = True
    if deadline_hit:
        trunc_info["deadline_hit"] = True
    out.append(
        ExtractedTable(
            table_id=_short_id(
                sp, sheet_name, str(s_index), eff_fig_name,
            ),
            source_kind="xlsx",
            source_path=sp,
            sheet_name=sheet_name,
            source_index=s_index,
            headers=norm_headers,
            rows=norm_rows,
            fig_name=eff_fig_name,
            bbox=bbox,
            highlighted_cells=highlighted_cells,
            truncation_info=trunc_info,
            row_source_numbers=row_source_numbers,
            col_source_offset=0,
        )
    )
    return cells_used


def self_str_is_label(s: str) -> bool:
    """Return True if ``s`` looks like a column header (text) not a data cell.

    R-2026-06-19 (Phase C):
    heuristic used by
    ``_parse_xlsx_sheet`` to
    decide whether the first
    row of a fig bbox is a
    header (use as
    ``ExtractedTable.headers``)
    or already a data row
    (wrap with generic
    ``col_N`` headers so the
    detector has something
    to reference).

    The heuristic: a string
    "looks like a label" if
    it (a) cannot be parsed
    as a float and (b) is
    short (≤ 40 chars) and
    (c) contains at least one
    non-digit character.
    """
    s = s.strip()
    if not s or len(s) > 40:
        return False
    try:
        float(s)
        return False
    except ValueError:
        pass
    return any(not c.isdigit() for c in s)


def parse_csv(
    path: str | Path,
    *,
    delimiter: str | None = None,
    source_path: str | None = None,
) -> list[ExtractedTable]:
    """Turn a CSV / TSV
    file into one
    ``ExtractedTable``.

    The delimiter is
    auto-detected (``csv.Sniffer``)
    if not provided. If the
    sniffer fails -- or
    returns an ambiguous
    single-column result on
    a file that visually
    contains commas -- we
    fall back to
    ``","`` so a manual
    retry is only needed
    for genuinely exotic
    separators.
    The caller can force
    ``"\\t"`` via
    ``delimiter=...`` for
    TSV files that confuse
    the sniffer.
    """
    p = existing_file_path(path)
    if p is None:
        raise FileNotFoundError(str(path))
    sp = source_path or str(p)
    truncated_bytes = False
    with open(p, "rb") as bf:
        raw_bytes = bf.read(MAX_CSV_BYTES + 1)
    if len(raw_bytes) > MAX_CSV_BYTES:
        truncated_bytes = True
        raw_bytes = raw_bytes[:MAX_CSV_BYTES]
        last_nl = raw_bytes.rfind(b"\n")
        if last_nl > 0:
            raw_bytes = raw_bytes[:last_nl]
    decoded_text, _encoding = _decode_csv_bytes(raw_bytes)

    f = io.StringIO(decoded_text, newline="")
    sample = f.read(8192)
    f.seek(0)
    resolved_delimiter: str | None = delimiter
    if resolved_delimiter is None:
        try:
            dialect = csv.Sniffer().sniff(
                sample, delimiters=",;\t|"
            )
            resolved_delimiter = dialect.delimiter
        except csv.Error:
            resolved_delimiter = ","
    if delimiter is None:
        first_guess = next(
            csv.reader(
                io.StringIO(sample),
                delimiter=resolved_delimiter,
            ),
            None,
        )
        if (
            first_guess is not None
            and len(first_guess) == 1
            and resolved_delimiter in sample
        ):
            for alt in (",", "\t", ";", "|"):
                if alt == resolved_delimiter:
                    continue
                alt_guess = next(
                    csv.reader(
                        io.StringIO(sample),
                        delimiter=alt,
                    ),
                    None,
                )
                if (
                    alt_guess is not None
                    and len(alt_guess) > 1
                ):
                    resolved_delimiter = alt
                    break
    t_start = time.perf_counter()
    deadline = t_start + MAX_SECONDS_PER_WORKBOOK
    reader = csv.reader(
        f, delimiter=resolved_delimiter
    )
    first_row = next(reader, None)
    if first_row is None:
        return []
    truncated_cols = len(first_row) > MAX_COLS_PER_SHEET
    truncated_rows = truncated_bytes
    deadline_hit = False
    headers = [(h or "").strip() for h in first_row[:MAX_COLS_PER_SHEET]]
    banner_candidate = _is_single_cell_banner(headers)
    synthetic_headers = False
    fig_name = ""
    rows: list[list[str]] = []
    row_source_numbers: list[int] = []
    max_width = _effective_row_width(headers)
    total_cells = max_width
    prev_line_num = reader.line_num
    for idx, r in enumerate(reader):
        row_start_line = prev_line_num + 1
        prev_line_num = reader.line_num
        if idx > 0 and (idx % 200 == 0) and time.perf_counter() >= deadline:
            deadline_hit = True
            truncated_rows = True
            break
        if len(r) > MAX_COLS_PER_SHEET:
            truncated_cols = True
        cells = [(c or "").strip() for c in r[:MAX_COLS_PER_SHEET]]
        row_w = _effective_row_width(cells)
        if row_w == 0:
            continue
        cells = cells[:row_w]
        if banner_candidate is not None and not rows:
            if sum(1 for c in cells if c.strip()) >= 2:
                fig_name = banner_candidate
                banner_candidate = None
                if _row_is_header_like(cells):
                    headers = cells
                    max_width = max(max_width, row_w)
                    total_cells += row_w
                    continue
                synthetic_headers = True
                headers = [f"col_{k + 1}" for k in range(row_w)]
            else:
                banner_candidate = None
        if len(rows) >= MAX_ROWS_PER_SHEET or total_cells >= MAX_TOTAL_CELLS_PER_FILE:
            truncated_rows = True
            break
        rows.append(cells)
        row_source_numbers.append(row_start_line)
        max_width = max(max_width, row_w)
        total_cells += max(row_w, max_width)
    if not rows:
        return []
    target_width = min(max_width, MAX_COLS_PER_SHEET)
    norm_headers = (
        [f"col_{k + 1}" for k in range(target_width)]
        if synthetic_headers
        else (headers + [""] * target_width)[:target_width]
    )
    norm_rows = [
        (r + [""] * target_width)[:target_width] if len(r) != target_width else r
        for r in rows
    ]
    trunc_info: dict[str, Any] = {}
    if truncated_rows:
        trunc_info["truncated_rows"] = True
    if truncated_cols:
        trunc_info["truncated_cols"] = True
    if deadline_hit:
        trunc_info["deadline_hit"] = True
    return [
        ExtractedTable(
            table_id=_short_id(sp, "", "0"),
            source_kind="csv",
            source_path=sp,
            sheet_name="",
            source_index=0,
            headers=norm_headers,
            rows=norm_rows,
            fig_name=fig_name,
            truncation_info=trunc_info,
            row_source_numbers=row_source_numbers,
            col_source_offset=0,
        )
    ]


def parse_json_table(
    path: str | Path,
    *,
    source_path: str | None = None,
) -> list[ExtractedTable]:
    """Read a JSON file of
    the form
    ``{"headers": [...],
    "rows": [[...]]}`` and
    return one
    ``ExtractedTable``.

    This is the format the
    ``extract_table_from_image``
    tool emits. Reusing the
    same shape means the
    table-statistics
    detectors can analyse
    OCR'd data without
    changing their input
    contract.
    """
    import json

    p = existing_file_path(path)
    if p is None:
        raise FileNotFoundError(str(path))
    try:
        if p.stat().st_size > MAX_ARCHIVE_MEMBER_BYTES:
            log.info("json table skipped as too large: %s", p.name)
            return []
    except OSError:
        return []
    sp = source_path or str(p)
    payload = json.loads(p.read_text(encoding="utf-8"))
    raw_headers = payload.get("headers") or []
    truncated_cols = len(raw_headers) > MAX_COLS_PER_SHEET
    truncated_rows = False
    headers = [str(h) for h in raw_headers[:MAX_COLS_PER_SHEET]]
    rows_raw = payload.get("rows") or []
    rows: list[list[str]] = []
    total_cells = len(headers)
    for r in rows_raw:
        if not isinstance(r, list):
            continue
        if len(r) > MAX_COLS_PER_SHEET:
            truncated_cols = True
        cells = ["" if c is None else str(c) for c in r[:MAX_COLS_PER_SHEET]]
        if not any(c.strip() for c in cells):
            continue
        if len(rows) >= MAX_ROWS_PER_SHEET or total_cells >= MAX_TOTAL_CELLS_PER_FILE:
            truncated_rows = True
            break
        rows.append(cells)
        total_cells += len(cells)
    if not rows:
        return []
    trunc_info: dict[str, Any] = {}
    if truncated_rows:
        trunc_info["truncated_rows"] = True
    if truncated_cols:
        trunc_info["truncated_cols"] = True
    return [
        ExtractedTable(
            table_id=_short_id(sp, "", "0"),
            source_kind="json",
            source_path=sp,
            sheet_name="",
            source_index=0,
            headers=headers,
            rows=rows,
            truncation_info=trunc_info,
        )
    ]


def parse_data_file(
    path: str | Path,
) -> list[ExtractedTable]:
    """Parse a single file
    by extension.

    Returns an empty list
    if the extension is not
    one of
    ``SUPPORTED_EXTENSIONS``.
    Raises
    ``FileNotFoundError``
    if the path does not
    exist and ``ValueError``
    if openpyxl is not
    installed but the file
    is an .xlsx (so the
    caller can surface a
    helpful error to the
    user rather than a
    bare ``ModuleNotFoundError``).
    """
    p = existing_file_path(path)
    if p is None:
        raise FileNotFoundError(str(path))
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return []
    if ext in (".xlsx", ".xlsm"):
        try:
            return parse_xlsx(p)
        except ModuleNotFoundError as exc:
            raise ValueError(
                "XLSX parsing requires the openpyxl package; "
                "run `pip install openpyxl`."
            ) from exc
    if ext == ".csv":
        return parse_csv(p)
    if ext == ".tsv":
        return parse_csv(p, delimiter="\t")
    if ext == ".json":
        return parse_json_table(p)
    # unreachable
    return []


def _safe_archive_base(zip_path: Path) -> str:
    stem = "".join(
        c if c.isalnum() or c in ("_", "-") else "_"
        for c in zip_path.stem
    )
    return f"{stem}_{_short_id(str(zip_path.resolve()))}"


def _iter_zip_data_files(
    zip_path: Path,
    extract_root: Path,
) -> Iterable[Path]:
    dest_root = extract_root / _safe_archive_base(zip_path)
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        log.info(
            "supplementary archive is not a valid zip",
            extra={"file": str(zip_path)},
        )
        return
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            member = PurePosixPath(info.filename.replace("\\", "/"))
            if (
                member.is_absolute()
                or ".." in member.parts
                or member.suffix.lower() not in SUPPORTED_EXTENSIONS
            ):
                continue
            if info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
                log.info(
                    "supplementary archive member skipped as too large",
                    extra={
                        "file": str(zip_path),
                        "member": info.filename,
                        "size": info.file_size,
                    },
                )
                continue
            target = dest_root.joinpath(*member.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
            yield target


def iter_data_files_in(
    root: str | Path,
    *,
    max_depth: int = 3,
    extract_archives_to: str | Path | None = None,
) -> Iterable[Path]:
    """Yield every supported
    data file under
    ``root`` up to
    ``max_depth`` levels
    deep.

    The companion-file
    discovery uses this
    helper to enumerate
    every XLSX / CSV /
    TSV / JSON it can find
    without recursing
    indefinitely. Hidden
    directories (``\\.name``)
    are skipped so the
    helper does not pick
    up ``.git`` /
    ``__pycache__`` etc.
    """
    root_p = existing_dir_path(root)
    if root_p is None:
        return
    base_depth = len(root_p.resolve().parts)
    for p in root_p.rglob("*"):
        if p.is_dir():
            continue
        # Skip
        # hidden
        # dirs
        # by
        # looking
        # at
        # any
        # parent
        # part.
        try:
            depth = len(p.resolve().parts) - base_depth
        except OSError:
            continue
        if depth > max_depth:
            continue
        if any(
            part.startswith(".")
            for part in p.relative_to(root_p).parts[:-1]
        ):
            continue
        suffix = p.suffix.lower()
        if suffix in SUPPORTED_EXTENSIONS:
            yield p
            continue
        if suffix in ARCHIVE_EXTENSIONS and extract_archives_to is not None:
            yield from _iter_zip_data_files(
                p, Path(extract_archives_to)
            )


def discover_companion_files(
    upload_dir: str | Path,
    *,
    extract_archives_to: str | Path | None = None,
) -> list[Path]:
    """Find every XLSX /
    CSV / TSV / JSON in the
    user's upload
    directory.

    The web upload endpoint
    stores companion files
    in ``<job_dir>/materials/``
    (see the upload
    handler in
    ``manusift/web/app.py``);
    the CLI expects them in
    the same dir as the
    PDF. This helper
    abstracts over both.
    """
    return list(
        iter_data_files_in(
            upload_dir,
            extract_archives_to=extract_archives_to,
        )
    )
