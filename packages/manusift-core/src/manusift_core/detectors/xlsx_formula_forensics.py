"""Offline Excel (.xlsx / .xlsm) formula and OOXML forensic detector.

Implements ``XlsxFormulaAndXmlDetector`` (``xlsx_xml_formula_forensics``) with
six deterministic offline sub-probes:

1. Formula-column/row hardcoded literal overrides
2. Suspicious fudge-factor formulas (arbitrary offsets/multipliers, RAND/RANDBETWEEN)
3. Cached XML ``<v>`` vs. independently evaluated formula value mismatches
4. ``xl/calcChain.xml`` structural edit-order disorder (Data Colada #109 probe)
5. Hidden / ``veryHidden`` worksheets, hidden rows/columns with numeric data, and comments
6. Raw Excel replicate columns vs. reported ``Mean ± SD / SEM`` in PDF tables

Uses bounded streaming OOXML (``zipfile`` + ``ET.iterparse``) so giant omics
workbooks stay strictly within worksheet, cell, and wall-clock budgets.
"""
from __future__ import annotations

import math
import posixpath
import re
import statistics
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpyxl.utils import column_index_from_string, get_column_letter

from ..contracts import Finding, ParsedDoc, Severity
from ..table_coords import (
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    cell_text,
    make_cell_highlight,
    resolve_a1_to_table_coord,
)
from .base import DetectorResult
from .table_stats import _format_table_label


MAX_WORKSHEETS_PER_WORKBOOK = 12
MAX_CELLS_PER_WORKSHEET = 40_000
WORKBOOK_BUDGET_SECONDS = 2.5
MAX_CALC_CHAIN_ENTRIES = 100_000
MAX_SHARED_STRINGS = 200_000
MAX_SCAN_ROW = 2000
MAX_SCAN_COL = 200

_SUMMARY_LABEL_RE = re.compile(
    r"\b(?:header|summary|total|subtotal|grand\s*total|sum|mean|avg|average|"
    r"median|sd|s\.d\.|stdev|std|sem|s\.e\.m\.|p-?val(?:ue)?|sig|"
    r"note|notes|remark|remarks|comment|comments|footer)\b",
    re.IGNORECASE,
)

_CELL_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
_ABS_CELL_REF_RE = re.compile(r"(?<![A-Za-z0-9_])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])")
_RANGE_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)\s*:\s*\$?([A-Z]{1,3})\$?(\d+)")
_RAND_FUNC_RE = re.compile(r"\bRAND(?:BETWEEN|ARRAY)?\s*\(", re.IGNORECASE)
_AGG_FUNC_RE = re.compile(
    r"\b(?:SUM|AVERAGE|MEAN|STDEV(?:\.[SP]|P|S)?|MEDIAN|MIN|MAX|VAR(?:\.[SP]|P|S)?|COUNT)\s*\(",
    re.IGNORECASE,
)

_TRIVIAL_OVERRIDE_CONSTANTS: tuple[float, ...] = (0.0, 1.0, -1.0, 100.0)

_BENIGN_CONSTANTS: set[float] = {
    # Small integers, halves, quarters, percentages, pseudocounts
    0.0,
    1.0,
    2.0,
    3.0,
    4.0,
    5.0,
    6.0,
    7.0,
    8.0,
    9.0,
    10.0,
    12.0,
    16.0,
    20.0,
    24.0,
    25.0,
    30.0,
    45.0,
    50.0,
    52.0,
    60.0,
    90.0,
    100.0,
    180.0,
    360.0,
    365.0,
    365.25,
    366.0,
    1000.0,
    1024.0,
    1440.0,
    3600.0,
    10000.0,
    86400.0,
    100000.0,
    1000000.0,
    1e9,
    0.5,
    0.25,
    0.75,
    0.2,
    0.1,
    0.05,
    0.025,
    0.02,
    0.01,
    0.001,
    1.5,
    2.5,
    1e-6,
    # Standard scientific / physical / statistical constants
    273.15,
    1.96,
    2.576,
    1.645,
    9.8,
    9.81,
    9.80665,
    8.314,
    8.3145,
}

# Approximate mathematical constants (pi, 2*pi, deg/rad, e, log/ln base conversions)
_BENIGN_APPROX_CONSTANTS: tuple[tuple[float, float], ...] = (
    (math.pi, 1e-2),
    (2.0 * math.pi, 1e-2),
    (180.0 / math.pi, 5e-2),
    (math.pi / 180.0, 5e-4),
    (math.e, 1e-2),
    (math.log(10.0), 2e-3),       # ln(10) ≈ 2.302585
    (math.log(2.0), 2e-3),        # ln(2) ≈ 0.693147
    (math.log10(math.e), 2e-3),   # log10(e) ≈ 0.434294
    (math.log2(10.0), 2e-3),      # log2(10) ≈ 3.321928
    (math.log10(2.0), 2e-3),      # log10(2) ≈ 0.301030
)

_COMMENT_MANIP_RE = re.compile(
    r"\b(?:"
    r"change(?:d|s)?|adjust(?:ed|ing)?|remove\s+outlier|drop\s+outlier|"
    r"make\s+significant|make\s+it\s+significant|fake(?:d)?|fabricat(?:e|ed|ion)|"
    r"fudge|tweak(?:ed)?|hide\s+this|delete\s+before|lower\s+p"
    r")\b",
    re.IGNORECASE,
)

_MEAN_SD_CELL_RE = re.compile(
    r"(?P<mean>-?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+-)\s*(?P<sd>\d+(?:\.\d+)?)"
    r"|"
    r"(?P<mean2>-?\d+(?:\.\d+)?)\s*\(\s*(?P<sd2>\d+(?:\.\d+)?)\s*\)",
)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _is_numeric_value(val: Any) -> bool:
    if isinstance(val, bool) or val is None:
        return False
    if isinstance(val, (int, float)):
        return math.isfinite(float(val))
    return False


def _is_formula(val: Any) -> bool:
    return isinstance(val, str) and val.startswith("=") and len(val) > 1


def _is_trivial_override_constant(val: float) -> bool:
    return any(abs(val - c) <= 1e-9 for c in _TRIVIAL_OVERRIDE_CONSTANTS)


def _is_benign_constant(val: float) -> bool:
    av = abs(val)
    for c in _BENIGN_CONSTANTS:
        if abs(av - c) <= 1e-9:
            return True
    for approx_c, approx_tol in _BENIGN_APPROX_CONSTANTS:
        if abs(av - approx_c) <= approx_tol:
            return True
    if av > 0:
        log10 = math.log10(av)
        if abs(log10 - round(log10)) <= 1e-9 and -12 <= round(log10) <= 12:
            return True
    return False


def _decimal_places(num_str: str) -> int:
    if "." not in num_str:
        return 0
    return len(num_str.split(".", 1)[1])


def _shift_formula_refs(formula: str, dr: int, dc: int) -> str:
    """Shift relative A1 cell references in a shared Excel formula by (dr, dc)."""
    if dr == 0 and dc == 0:
        return formula

    # Preserve quoted string literals verbatim while shifting cell references outside them.
    parts = re.split(r'("[^"]*")', formula)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]

        def _repl(m: re.Match[str]) -> str:
            c_abs, c_str, r_abs, r_str = m.group(1), m.group(2), m.group(3), m.group(4)
            col_i = column_index_from_string(c_str)
            row_i = int(r_str)
            if not c_abs:
                col_i = max(1, col_i + dc)
            if not r_abs:
                row_i = max(1, row_i + dr)
            return f"{c_abs}{get_column_letter(col_i)}{r_abs}{row_i}"

        parts[idx] = _ABS_CELL_REF_RE.sub(_repl, seg)
    return "".join(parts)


def _formula_pattern(formula: str, axis: str, pos: int) -> str:
    """Normalize a formula into an axis-invariant structural pattern for sibling matching."""
    expr = formula.strip().upper()
    parts = re.split(r'("[^"]*")', expr)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]

        def _repl(m: re.Match[str]) -> str:
            c_abs, c_str, r_abs, r_str = m.group(1), m.group(2), m.group(3), m.group(4)
            if axis == "col":
                if r_abs:
                    return m.group(0)
                rel_r = int(r_str) - pos
                return f"{c_abs}{c_str}[R{rel_r:+d}]"
            else:
                if c_abs:
                    return m.group(0)
                rel_c = column_index_from_string(c_str) - pos
                return f"[C{rel_c:+d}]{r_abs}{r_str}"

        parts[idx] = _ABS_CELL_REF_RE.sub(_repl, seg)
    return "".join(parts)


def _strip_constant_from_formula(formula: str, op: str, num: float) -> str:
    """Remove a specific (op, num) constant term from a formula for orthogonal sibling matching."""
    op_esc = re.escape(op)
    trail_re = re.compile(
        rf"(?<![eE])\s*{op_esc}\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])"
    )
    dropped = [False]

    def _drop_trail(m: re.Match[str]) -> str:
        if dropped[0]:
            return m.group(0)
        try:
            if abs(float(m.group(1)) - num) <= 1e-6:
                dropped[0] = True
                return ""
        except ValueError:
            pass
        return m.group(0)

    out = trail_re.sub(_drop_trail, formula)
    if dropped[0]:
        return out

    lead_re = re.compile(
        rf"(^[=(\s]*)(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*{op_esc}\s*(?=[A-Za-z(])"
    )

    def _drop_lead(m: re.Match[str]) -> str:
        if dropped[0]:
            return m.group(0)
        try:
            if abs(float(m.group(2)) - num) <= 1e-6:
                dropped[0] = True
                return m.group(1)
        except ValueError:
            pass
        return m.group(0)

    return lead_re.sub(_drop_lead, formula)


@dataclass
class _FastSheet:
    name: str
    sheet_state: str = "visible"
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    comments: dict[tuple[int, int], str] = field(default_factory=dict)
    hidden_rows: set[int] = field(default_factory=set)
    hidden_cols: set[int] = field(default_factory=set)
    max_row: int = 0
    max_col: int = 0
    cells_scanned: int = 0
    truncated: bool = False


def _resolve_ooxml_target(base_dir: str, target: str) -> str:
    t = target.replace("\\", "/").strip()
    if t.startswith("/"):
        return t.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, t))


def _load_shared_strings_bounded(
    zf: zipfile.ZipFile,
    names: set[str],
    deadline: float,
) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    strings: list[str] = []
    try:
        with zf.open("xl/sharedStrings.xml") as fh:
            for _event, elem in ET.iterparse(fh, events=("end",)):
                if _local_tag(elem.tag) == "si":
                    text_parts = [
                        t.text or ""
                        for t in elem.iter()
                        if _local_tag(t.tag) == "t"
                    ]
                    strings.append("".join(text_parts))
                    elem.clear()
                    n_str = len(strings)
                    if n_str >= MAX_SHARED_STRINGS:
                        break
                    if (n_str & 0x7FF) == 0 and time.perf_counter() >= deadline:
                        break
    except (ET.ParseError, KeyError, OSError, zipfile.BadZipFile):
        pass
    return strings


def _load_sheet_comments(
    zf: zipfile.ZipFile,
    names: set[str],
    sheet_target: str,
) -> dict[tuple[int, int], str]:
    comments: dict[tuple[int, int], str] = {}
    sheet_dir = posixpath.dirname(sheet_target)
    sheet_base = posixpath.basename(sheet_target)
    rels_path = posixpath.join(sheet_dir, "_rels", f"{sheet_base}.rels")
    if rels_path not in names:
        return comments
    comment_targets: list[str] = []
    try:
        rels_root = ET.fromstring(zf.read(rels_path))
        for elem in rels_root.iter():
            if _local_tag(elem.tag) != "Relationship":
                continue
            rtype = elem.attrib.get("Type", "")
            tgt = elem.attrib.get("Target", "")
            if tgt and rtype.endswith("/comments"):
                resolved = _resolve_ooxml_target(sheet_dir, tgt)
                if resolved in names:
                    comment_targets.append(resolved)
    except (ET.ParseError, KeyError, OSError, zipfile.BadZipFile):
        return comments

    for ct in comment_targets:
        try:
            c_root = ET.fromstring(zf.read(ct))
            for elem in c_root.iter():
                if _local_tag(elem.tag) != "comment":
                    continue
                ref = elem.attrib.get("ref", "")
                m = _CELL_REF_RE.fullmatch(ref.upper())
                if not m:
                    continue
                col_i = column_index_from_string(m.group(1))
                row_i = int(m.group(2))
                txt = "".join(
                    t.text or ""
                    for t in elem.iter()
                    if _local_tag(t.tag) == "t"
                ).strip()
                if txt:
                    comments[(row_i, col_i)] = txt
        except (ET.ParseError, KeyError, OSError, zipfile.BadZipFile):
            continue
    return comments


def _parse_xlsx_bounded(
    path: Path,
    deadline: float,
) -> tuple[list[_FastSheet], dict[str, Any]]:
    """Stream-parse an .xlsx/.xlsm archive within strict sheet, cell, and time budgets."""
    sheets: list[_FastSheet] = []
    meta: dict[str, Any] = {
        "sheets_truncated": False,
        "cells_truncated": False,
        "budget_exceeded": False,
        "total_cells_scanned": 0,
    }
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                return sheets, meta

            rels_map: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                try:
                    rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                    for elem in rels_root.iter():
                        if _local_tag(elem.tag) == "Relationship":
                            rid = elem.attrib.get("Id")
                            tgt = elem.attrib.get("Target")
                            if rid and tgt:
                                rels_map[rid] = _resolve_ooxml_target("xl", tgt)
                except ET.ParseError:
                    pass

            sheet_specs: list[tuple[str, str, str]] = []
            try:
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                for elem in wb_root.iter():
                    if _local_tag(elem.tag) != "sheet":
                        continue
                    sname = elem.attrib.get("name") or f"Sheet{len(sheet_specs) + 1}"
                    state = elem.attrib.get("state") or "visible"
                    rid = ""
                    for ak, av in elem.attrib.items():
                        if _local_tag(ak) == "id":
                            rid = av
                            break
                    target = rels_map.get(rid, "")
                    if not target:
                        sid = elem.attrib.get("sheetId", str(len(sheet_specs) + 1))
                        cand = f"xl/worksheets/sheet{sid}.xml"
                        if cand in names:
                            target = cand
                    if target in names:
                        sheet_specs.append((sname, state, target))
            except ET.ParseError:
                return sheets, meta

            if len(sheet_specs) > MAX_WORKSHEETS_PER_WORKBOOK:
                meta["sheets_truncated"] = True
                # Preserve hidden/veryHidden sheets within the 12-sheet cap while keeping order.
                hidden_specs = [s for s in sheet_specs if s[1] in ("hidden", "veryHidden")]
                visible_specs = [s for s in sheet_specs if s[1] not in ("hidden", "veryHidden")]
                selected_set = set(
                    (hidden_specs + visible_specs)[:MAX_WORKSHEETS_PER_WORKBOOK]
                )
                sheet_specs = [s for s in sheet_specs if s in selected_set][:MAX_WORKSHEETS_PER_WORKBOOK]

            if time.perf_counter() >= deadline:
                meta["budget_exceeded"] = True
                return sheets, meta

            shared_strings = _load_shared_strings_bounded(zf, names, deadline)
            if time.perf_counter() >= deadline:
                meta["budget_exceeded"] = True
                return sheets, meta

            for sname, state, target in sheet_specs:
                if time.perf_counter() >= deadline:
                    meta["budget_exceeded"] = True
                    break

                fs = _FastSheet(name=sname, sheet_state=state)
                fs.comments = _load_sheet_comments(zf, names, target)
                shared_masters: dict[str, tuple[int, int, str]] = {}
                cur_row = 0
                cur_col = 0
                cells_seen = 0

                try:
                    with zf.open(target) as fh:
                        for event, elem in ET.iterparse(fh, events=("start", "end")):
                            tag = _local_tag(elem.tag)
                            if event == "start":
                                if tag == "row":
                                    r_attr = elem.attrib.get("r")
                                    if r_attr and r_attr.isdigit():
                                        cur_row = int(r_attr)
                                    else:
                                        cur_row += 1
                                    cur_col = 0
                                    if elem.attrib.get("hidden") in ("1", "true", "TRUE"):
                                        fs.hidden_rows.add(cur_row)
                                    if (cur_row & 0xFF) == 0 and time.perf_counter() >= deadline:
                                        meta["budget_exceeded"] = True
                                        fs.truncated = True
                                        break
                                continue

                            # event == "end"
                            if tag == "col":
                                if elem.attrib.get("hidden") in ("1", "true", "TRUE"):
                                    try:
                                        c_min = int(elem.attrib.get("min", "0"))
                                        c_max = int(elem.attrib.get("max", "0"))
                                    except ValueError:
                                        c_min = c_max = 0
                                    if c_min >= 1:
                                        for ci in range(c_min, min(c_max, MAX_SCAN_COL) + 1):
                                            fs.hidden_cols.add(ci)
                                elem.clear()
                            elif tag == "c":
                                cells_seen += 1
                                if cells_seen > MAX_CELLS_PER_WORKSHEET:
                                    meta["cells_truncated"] = True
                                    fs.truncated = True
                                    elem.clear()
                                    break
                                if (cells_seen & 0x3FF) == 0 and time.perf_counter() >= deadline:
                                    meta["budget_exceeded"] = True
                                    fs.truncated = True
                                    elem.clear()
                                    break

                                ref = elem.attrib.get("r", "")
                                m = _CELL_REF_RE.fullmatch(ref.upper()) if ref else None
                                if m:
                                    col_i = column_index_from_string(m.group(1))
                                    row_i = int(m.group(2))
                                else:
                                    row_i = max(1, cur_row)
                                    col_i = cur_col + 1
                                cur_col = col_i
                                if row_i > fs.max_row:
                                    fs.max_row = row_i
                                if col_i > fs.max_col:
                                    fs.max_col = col_i

                                cell_type = elem.attrib.get("t", "")
                                f_formula: str | None = None
                                v_text: str | None = None
                                inline_str: str | None = None

                                for child in elem:
                                    ctag = _local_tag(child.tag)
                                    if ctag == "f":
                                        ft = child.attrib.get("t", "")
                                        si = child.attrib.get("si")
                                        raw_ft = (child.text or "").strip()
                                        if ft == "shared" and si is not None:
                                            if raw_ft:
                                                shared_masters[si] = (row_i, col_i, raw_ft)
                                                f_formula = raw_ft if raw_ft.startswith("=") else f"={raw_ft}"
                                            elif si in shared_masters:
                                                r0, c0, base_f = shared_masters[si]
                                                shifted = _shift_formula_refs(base_f, row_i - r0, col_i - c0)
                                                f_formula = shifted if shifted.startswith("=") else f"={shifted}"
                                        elif raw_ft:
                                            f_formula = raw_ft if raw_ft.startswith("=") else f"={raw_ft}"
                                    elif ctag == "v":
                                        v_text = child.text
                                    elif ctag == "is":
                                        inline_str = "".join(
                                            t.text or ""
                                            for t in child.iter()
                                            if _local_tag(t.tag) == "t"
                                        )

                                if row_i <= MAX_SCAN_ROW and col_i <= MAX_SCAN_COL:
                                    if f_formula is not None:
                                        fs.formulas[(row_i, col_i)] = f_formula

                                    parsed_val: Any = None
                                    if cell_type == "s":
                                        if v_text is not None:
                                            try:
                                                sidx = int(v_text.strip())
                                                if 0 <= sidx < len(shared_strings):
                                                    parsed_val = shared_strings[sidx]
                                            except ValueError:
                                                pass
                                    elif cell_type == "inlineStr":
                                        parsed_val = inline_str
                                    elif cell_type == "str":
                                        parsed_val = v_text
                                    elif cell_type in ("b", "e"):
                                        parsed_val = None
                                    elif v_text is not None:
                                        vt = v_text.strip()
                                        if vt:
                                            try:
                                                fv = float(vt)
                                                if math.isfinite(fv):
                                                    parsed_val = fv
                                            except ValueError:
                                                parsed_val = vt

                                    if parsed_val is not None:
                                        fs.values[(row_i, col_i)] = parsed_val

                                elem.clear()
                            elif tag == "row":
                                elem.clear()
                except (ET.ParseError, KeyError, OSError, zipfile.BadZipFile):
                    pass

                fs.cells_scanned = cells_seen
                meta["total_cells_scanned"] += cells_seen
                sheets.append(fs)
    except (zipfile.BadZipFile, OSError):
        pass

    return sheets, meta


_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<FUNC>[A-Za-z_][A-Za-z0-9_.]*(?=\s*\())"
    r"|(?P<RANGE>\$?[A-Za-z]{1,3}\$?\d+\s*:\s*\$?[A-Za-z]{1,3}\$?\d+)"
    r"|(?P<CELL>\$?[A-Za-z]{1,3}\$?\d+)"
    r"|(?P<NUM>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<OP>[+\-*/^(),])"
    r"|(?P<BAD>.)"
    r")"
)

_SUPPORTED_FUNCS = {
    "SUM",
    "AVERAGE",
    "MEAN",
    "STDEV",
    "STDEV.S",
    "STDEVS",
    "STDEV.P",
    "STDEVP",
    "MIN",
    "MAX",
    "MEDIAN",
    "ABS",
    "SQRT",
}


class _EvalError(Exception):
    pass


class _SimpleExcelEvaluator:
    def __init__(self, cell_values: dict[tuple[int, int], float]) -> None:
        self._vals = cell_values
        self._tokens: list[tuple[str, str]] = []
        self._pos = 0

    def evaluate(self, formula: str) -> float | None:
        expr = formula.strip()
        if not expr.startswith("="):
            return None
        expr = expr[1:].strip()
        if any(ch in expr for ch in ("!", "'", '"', "<", ">", "=", "{", "}", "&")):
            return None
        tokens: list[tuple[str, str]] = []
        for m in _TOKEN_RE.finditer(expr):
            kind = m.lastgroup
            if kind is None or kind == "BAD":
                return None
            tokens.append((kind, m.group(kind)))
        if not tokens:
            return None
        self._tokens = tokens
        self._pos = 0
        try:
            res = self._parse_expr()
            if self._pos != len(self._tokens):
                return None
            if not math.isfinite(res):
                return None
            return res
        except (_EvalError, ZeroDivisionError, ValueError, OverflowError):
            return None

    def _peek(self) -> tuple[str, str] | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _consume(self, expected_op: str | None = None) -> tuple[str, str]:
        tok = self._peek()
        if tok is None:
            raise _EvalError("unexpected EOF")
        if expected_op is not None and (tok[0] != "OP" or tok[1] != expected_op):
            raise _EvalError(f"expected {expected_op}")
        self._pos += 1
        return tok

    def _parse_expr(self) -> float:
        val = self._parse_term()
        while True:
            tok = self._peek()
            if tok is not None and tok[0] == "OP" and tok[1] in ("+", "-"):
                self._pos += 1
                rhs = self._parse_term()
                val = val + rhs if tok[1] == "+" else val - rhs
            else:
                break
        return val

    def _parse_term(self) -> float:
        val = self._parse_power()
        while True:
            tok = self._peek()
            if tok is not None and tok[0] == "OP" and tok[1] in ("*", "/"):
                self._pos += 1
                rhs = self._parse_power()
                if tok[1] == "*":
                    val *= rhs
                else:
                    if abs(rhs) <= 1e-15:
                        raise _EvalError("div by zero")
                    val /= rhs
            else:
                break
        return val

    def _parse_power(self) -> float:
        val = self._parse_unary()
        tok = self._peek()
        if tok is not None and tok[0] == "OP" and tok[1] == "^":
            self._pos += 1
            exp = self._parse_unary()
            val = val**exp
        return val

    def _parse_unary(self) -> float:
        tok = self._peek()
        if tok is not None and tok[0] == "OP" and tok[1] in ("+", "-"):
            self._pos += 1
            v = self._parse_unary()
            return -v if tok[1] == "-" else v
        return self._parse_primary()

    def _parse_primary(self) -> float:
        tok = self._peek()
        if tok is None:
            raise _EvalError("unexpected EOF")
        kind, text = tok
        if kind == "NUM":
            self._pos += 1
            return float(text)
        if kind == "CELL":
            self._pos += 1
            return self._lookup_cell(text)
        if kind == "FUNC":
            return self._parse_func()
        if kind == "OP" and text == "(":
            self._pos += 1
            v = self._parse_expr()
            self._consume(")")
            return v
        raise _EvalError(f"unexpected token {tok}")

    def _lookup_cell(self, ref: str) -> float:
        m = _CELL_REF_RE.fullmatch(ref.upper())
        if not m:
            raise _EvalError("bad ref")
        col = column_index_from_string(m.group(1))
        row = int(m.group(2))
        if (row, col) not in self._vals:
            raise _EvalError("missing cell")
        return self._vals[(row, col)]

    def _expand_range(self, rng: str) -> list[float]:
        m = _RANGE_REF_RE.fullmatch(rng.upper())
        if not m:
            raise _EvalError("bad range")
        c1 = column_index_from_string(m.group(1))
        r1 = int(m.group(2))
        c2 = column_index_from_string(m.group(3))
        r2 = int(m.group(4))
        if abs(r2 - r1) * abs(c2 - c1) > 100000:
            raise _EvalError("range too large")
        vals: list[float] = []
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                if (r, c) in self._vals:
                    vals.append(self._vals[(r, c)])
        return vals

    def _parse_func(self) -> float:
        _, fname = self._consume()
        fn = fname.upper()
        if fn not in _SUPPORTED_FUNCS:
            raise _EvalError(f"unsupported func {fn}")
        self._consume("(")
        args: list[float] = []
        while True:
            tok = self._peek()
            if tok is None:
                raise _EvalError("unclosed func")
            if tok == ("OP", ")"):
                self._pos += 1
                break
            if tok[0] == "RANGE":
                self._pos += 1
                args.extend(self._expand_range(tok[1]))
            else:
                args.append(self._parse_expr())
            nxt = self._peek()
            if nxt == ("OP", ","):
                self._pos += 1
            elif nxt == ("OP", ")"):
                self._pos += 1
                break
            else:
                raise _EvalError("expected , or )")

        if not args:
            raise _EvalError("empty args")
        if fn == "SUM":
            return float(sum(args))
        if fn in ("AVERAGE", "MEAN"):
            return float(sum(args) / len(args))
        if fn in ("STDEV", "STDEV.S", "STDEVS"):
            if len(args) < 2:
                raise _EvalError("stdev needs >=2")
            return float(statistics.stdev(args))
        if fn in ("STDEV.P", "STDEVP"):
            return float(statistics.pstdev(args))
        if fn == "MIN":
            return float(min(args))
        if fn == "MAX":
            return float(max(args))
        if fn == "MEDIAN":
            return float(statistics.median(args))
        if fn == "ABS":
            if len(args) != 1:
                raise _EvalError("abs needs 1 arg")
            return abs(args[0])
        if fn == "SQRT":
            if len(args) != 1 or args[0] < 0:
                raise _EvalError("sqrt invalid")
            return math.sqrt(args[0])
        raise _EvalError(f"unhandled {fn}")


def _match_sheet_table_unique(
    tables: list[Any],
    *,
    file_name: str,
    sheet_name: str | None = None,
) -> tuple[str, Any] | None:
    """Return ``(table_id, table)`` if ``(file_name, sheet_name)`` uniquely matches a table."""
    want_base = file_name.strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    want_sheet = (sheet_name or "").strip().lower()
    matches: list[tuple[str, Any]] = []
    for tbl in tables:
        tid = str(getattr(tbl, "table_id", "") or "").strip()
        if not tid:
            continue
        sp = str(getattr(tbl, "source_path", "") or "").strip().replace("\\", "/")
        t_base = sp.rsplit("/", 1)[-1].lower() if sp else ""
        if want_base and t_base != want_base:
            continue
        if want_sheet:
            t_sheet = str(getattr(tbl, "sheet_name", "") or "").strip().lower()
            if t_sheet != want_sheet:
                continue
        matches.append((tid, tbl))
    uniq_ids = {tid for tid, _t in matches}
    if len(uniq_ids) == 1 and matches:
        return matches[0]
    return None


def _resolve_xlsx_cells_coords(
    doc: ParsedDoc,
    *,
    file_name: str,
    sheet_name: str | None,
    cell_refs: list[str],
    note: str,
    formula_detail: str | None = None,
    fallback_values: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve one or more Excel A1 cell refs to standardized table coordinate fields."""
    tables = list(getattr(doc, "tables", None) or [])
    table_by_id: dict[str, tuple[int, Any]] = {}
    for idx, tbl in enumerate(tables):
        tid = str(getattr(tbl, "table_id", "") or "").strip()
        if tid and tid not in table_by_id:
            table_by_id[tid] = (idx, tbl)

    resolved_entries: list[tuple[str, int, Any, int, int, str]] = []
    for c_ref in cell_refs:
        hit = resolve_a1_to_table_coord(
            tables,
            file_name=file_name,
            sheet_name=sheet_name,
            cell_ref=c_ref,
        )
        if hit is None:
            continue
        tid, r_idx, c_idx = hit
        if tid in table_by_id:
            t_idx, tbl = table_by_id[tid]
            resolved_entries.append((tid, t_idx, tbl, r_idx, c_idx, c_ref))

    out: dict[str, Any] = {}
    if formula_detail is not None:
        out["formula_detail"] = formula_detail

    if not resolved_entries:
        uniq = _match_sheet_table_unique(
            tables, file_name=file_name, sheet_name=sheet_name
        )
        if uniq is not None:
            tid, tbl = uniq
            out["left_table_id"] = tid
            out["annotation_left_table"] = _format_table_label(
                tbl, table_by_id[tid][0] if tid in table_by_id else 0
            )
        return out

    first_tid, first_t_idx, first_tbl, _first_r, first_c, _first_ref = resolved_entries[0]
    out["left_table_id"] = first_tid
    out["annotation_left_table"] = _format_table_label(first_tbl, first_t_idx)
    out["left_col_idx"] = first_c
    headers = getattr(first_tbl, "headers", None) or []
    if 0 <= first_c < len(headers):
        hdr_txt = str(headers[first_c] or "").strip()
        if hdr_txt:
            out["left_column"] = hdr_txt

    unique_rows: list[int] = []
    seen_rows: set[int] = set()
    for tid, _t_idx, _tbl, r_idx, _c_idx, _c_ref in resolved_entries:
        if tid == first_tid and r_idx not in seen_rows:
            seen_rows.add(r_idx)
            unique_rows.append(r_idx)
    row_indices = unique_rows[:MAX_ANNOTATED_ROWS]
    out["row_indices"] = row_indices
    out["first_row_idx"] = row_indices[0] if row_indices else None
    out["total_matched_rows"] = len(unique_rows)

    fb = fallback_values or {}
    highlights: list[dict[str, Any]] = []
    for tid, _t_idx, tbl, r_idx, c_idx, c_ref in resolved_entries[:MAX_CELL_HIGHLIGHTS]:
        val = cell_text(tbl, r_idx, c_idx)
        if val is None and c_ref in fb:
            val = fb[c_ref]
        highlights.append(
            make_cell_highlight(
                table=tbl,
                table_id=tid,
                row_idx=r_idx,
                col_idx=c_idx,
                role="formula",
                cell_ref=c_ref,
                value=val,
                note=note,
            )
        )
    out["cell_highlights"] = highlights
    return out


class XlsxFormulaAndXmlDetector:
    """Offline Excel formula, calcChain.xml, hidden-layer, and raw-vs-PDF forensics."""

    name = "xlsx_xml_formula_forensics"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        xlsx_paths = self._collect_xlsx_paths(doc)
        if not xlsx_paths:
            return DetectorResult(
                detector=self.name,
                ok=True,
                findings=[],
                stats={"workbooks_scanned": 0},
            )

        findings: list[Finding] = []
        workbooks_scanned = 0
        raw_replicate_groups: list[dict[str, Any]] = []
        budget_exceeded_count = 0
        sheets_truncated_count = 0
        cells_truncated_count = 0

        for path in xlsx_paths:
            workbooks_scanned += 1
            deadline = time.perf_counter() + WORKBOOK_BUDGET_SECONDS
            sheets, parse_meta = _parse_xlsx_bounded(path, deadline)
            if parse_meta.get("sheets_truncated"):
                sheets_truncated_count += 1
            if parse_meta.get("cells_truncated"):
                cells_truncated_count += 1
            if parse_meta.get("budget_exceeded"):
                budget_exceeded_count += 1

            for sheet in sheets:
                if time.perf_counter() >= deadline:
                    budget_exceeded_count += 1
                    break
                findings.extend(self._probe_hidden_layers(doc, path, sheet))
                findings.extend(self._probe_formula_overrides(doc, path, sheet, deadline))
                findings.extend(self._probe_fudge_factors(doc, path, sheet, deadline))
                findings.extend(self._probe_cached_vs_eval(doc, path, sheet, deadline))
                findings.extend(self._probe_sheet_comments(doc, path, sheet))
                raw_replicate_groups.extend(self._extract_raw_replicate_columns(path, sheet))

            if time.perf_counter() < deadline:
                findings.extend(self._probe_zip_xml(doc, path, deadline))

        if raw_replicate_groups:
            findings.extend(self._probe_raw_vs_pdf_summary(doc, raw_replicate_groups))

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "workbooks_scanned": workbooks_scanned,
                "findings_emitted": len(findings),
                "budget_exceeded": budget_exceeded_count > 0,
                "sheets_truncated": sheets_truncated_count > 0,
                "cells_truncated": cells_truncated_count > 0,
                "budget_exceeded_workbooks": budget_exceeded_count,
                "sheets_truncated_workbooks": sheets_truncated_count,
                "cells_truncated_workbooks": cells_truncated_count,
            },
        )

    @staticmethod
    def _collect_xlsx_paths(doc: ParsedDoc) -> list[Path]:
        candidates: list[str] = []
        if doc.source_path:
            candidates.append(str(doc.source_path))
        for t in doc.tables or []:
            if t.source_path:
                candidates.append(str(t.source_path))
        materials = getattr(doc, "materials", None)
        if isinstance(materials, (list, tuple)):
            for m in materials:
                if isinstance(m, (str, Path)):
                    candidates.append(str(m))
                elif hasattr(m, "path"):
                    candidates.append(str(getattr(m, "path")))
        meta = doc.metadata if isinstance(doc.metadata, dict) else {}
        for key in ("materials", "companion_paths", "source_data_paths"):
            vals = meta.get(key)
            if isinstance(vals, (list, tuple)):
                for v in vals:
                    candidates.append(str(v))

        from ..path_utils import existing_file_path

        seen: set[Path] = set()
        out: list[Path] = []
        for raw_p in candidates:
            p = existing_file_path(raw_p)
            if p is None or p.suffix.lower() not in (".xlsx", ".xlsm"):
                continue
            try:
                rp = p.resolve()
            except OSError:
                continue
            if rp.is_file() and rp not in seen:
                seen.add(rp)
                out.append(rp)
        return out

    @staticmethod
    def _contiguous_pattern_run(
        pos: int,
        patterns_by_pos: dict[int, str],
        raw_by_pos: dict[int, str],
    ) -> int:
        """Count contiguous identical-pattern sibling formulas strictly bracketing ``pos``."""
        if (pos - 1) not in patterns_by_pos or (pos + 1) not in patterns_by_pos:
            return 0
        target_pat = patterns_by_pos[pos - 1]
        use_pat = patterns_by_pos[pos + 1] == target_pat
        target_raw = raw_by_pos[pos - 1].strip().upper()
        use_raw = (not use_pat) and (raw_by_pos[pos + 1].strip().upper() == target_raw)
        if not (use_pat or use_raw):
            return 0

        def _matches(p: int) -> bool:
            if p not in patterns_by_pos:
                return False
            if use_pat:
                return patterns_by_pos[p] == target_pat
            return raw_by_pos[p].strip().upper() == target_raw

        before = 0
        k = pos - 1
        while _matches(k):
            before += 1
            k -= 1
        after = 0
        k = pos + 1
        while _matches(k):
            after += 1
            k += 1
        return before + after if (before >= 1 and after >= 1) else 0

    def _probe_formula_overrides(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet: _FastSheet,
        deadline: float,
    ) -> list[Finding]:
        findings: list[Finding] = []
        if not sheet.formulas:
            return findings

        sheet_name = sheet.name
        fname = path.name
        flagged_coords: set[str] = set()
        literal_input_cols: set[int] = set()

        # Group occupied numeric/formula cells by column and by row (r >= 2).
        col_formulas: dict[int, list[tuple[int, str]]] = {}
        col_literals: dict[int, list[tuple[int, float]]] = {}
        row_formulas: dict[int, list[tuple[int, str]]] = {}
        row_literals: dict[int, list[tuple[int, float]]] = {}

        for (r, c), f_str in sheet.formulas.items():
            if r < 2 or r > MAX_SCAN_ROW or c < 1 or c > MAX_SCAN_COL:
                continue
            vv = sheet.values.get((r, c))
            if vv is None or _is_numeric_value(vv):
                col_formulas.setdefault(c, []).append((r, f_str))
                if c >= 2:
                    row_formulas.setdefault(r, []).append((c, f_str))

        for (r, c), vv in sheet.values.items():
            if r < 2 or r > MAX_SCAN_ROW or c < 1 or c > MAX_SCAN_COL:
                continue
            if (r, c) in sheet.formulas:
                continue
            if _is_numeric_value(vv):
                fv = float(vv)
                col_literals.setdefault(c, []).append((r, fv))
                if c >= 2:
                    row_literals.setdefault(r, []).append((c, fv))

        all_cols = sorted(set(col_formulas.keys()) | set(col_literals.keys()))
        for c in all_cols:
            if time.perf_counter() >= deadline:
                return findings
            f_cells = sorted(col_formulas.get(c, []))
            l_cells = sorted(col_literals.get(c, []))
            total_num = len(f_cells) + len(l_cells)
            if total_num >= 4 and (len(f_cells) / total_num) < 0.15:
                literal_input_cols.add(c)
            if total_num < 4 or not l_cells or not f_cells:
                continue
            formula_frac = len(f_cells) / total_num
            if formula_frac < 0.70:
                continue

            col_letter = get_column_letter(c)
            col_formula_rows = {r: f for r, f in f_cells}
            col_patterns = {r: _formula_pattern(f, "col", r) for r, f in f_cells}
            min_f_row = min(col_formula_rows)
            max_f_row = max(col_formula_rows)

            for r, lit_val in l_cells:
                if _is_trivial_override_constant(lit_val):
                    continue
                # Skip boundary cells (not strictly interior between formulas in the column).
                if r <= min_f_row or r >= max_f_row:
                    continue
                row_label = str(sheet.values.get((r, 1), "") or "")
                left_label = str(sheet.values.get((r, c - 1), "") or "") if c > 1 else ""
                if _SUMMARY_LABEL_RE.search(row_label) or (
                    left_label and not _is_numeric_value(sheet.values.get((r, c - 1))) and _SUMMARY_LABEL_RE.search(left_label)
                ):
                    continue

                coord = f"{col_letter}{r}"
                if coord in flagged_coords:
                    continue
                flagged_coords.add(coord)

                contig_run = self._contiguous_pattern_run(r, col_patterns, col_formula_rows)
                is_high = (
                    (contig_run >= 5)
                    or (formula_frac >= 0.85 and total_num >= 6 and len(l_cells) <= 2)
                )
                sev: Severity = "high" if is_high else "medium"
                nearest_r = min(col_formula_rows, key=lambda rr: abs(rr - r))
                sibling_formula = col_formula_rows[nearest_r]
                coord_fields = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=[coord],
                    note="hardcoded literal in formula col",
                    formula_detail=(
                        f"literal {lit_val:g} overrides column formula {sibling_formula}"
                    ),
                    fallback_values={coord: f"{lit_val:g}"},
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=f"Hardcoded value {lit_val:g} overrides formula column {col_letter} at {sheet_name}!{coord}",
                        evidence=(
                            f"Column {col_letter} in '{sheet_name}' ({fname}) contains {len(f_cells)}/{total_num} "
                            f"({formula_frac * 100:.0f}%) formula cells, but interior cell {coord} holds hardcoded literal {lit_val:g}."
                        ),
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "formula_hardcoded_override",
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "axis": "column",
                            "literal_value": lit_val,
                            "formula_count": len(f_cells),
                            "total_numeric": total_num,
                            "formula_density": round(formula_frac, 4),
                            "contiguous_pattern_run": contig_run,
                            **coord_fields,
                        },
                    )
                )

        all_rows = sorted(set(row_formulas.keys()) | set(row_literals.keys()))
        for r in all_rows:
            if time.perf_counter() >= deadline:
                return findings
            f_cells_r = sorted(row_formulas.get(r, []))
            l_cells_r = sorted(row_literals.get(r, []))
            total_num = len(f_cells_r) + len(l_cells_r)
            if total_num < 4 or not l_cells_r or not f_cells_r:
                continue
            formula_frac = len(f_cells_r) / total_num
            if formula_frac < 0.70:
                continue

            row_label = str(sheet.values.get((r, 1), "") or "")
            if _SUMMARY_LABEL_RE.search(row_label):
                continue

            row_formula_cols = {c: f for c, f in f_cells_r}
            row_patterns = {c: _formula_pattern(f, "row", c) for c, f in f_cells_r}
            min_f_col = min(row_formula_cols)
            max_f_col = max(row_formula_cols)

            for c, lit_val in l_cells_r:
                if c in literal_input_cols:
                    continue
                if _is_trivial_override_constant(lit_val):
                    continue
                # Skip boundary cells (not strictly interior between formulas in the row).
                if c <= min_f_col or c >= max_f_col:
                    continue
                col_header = str(sheet.values.get((1, c), "") or "")
                if _SUMMARY_LABEL_RE.search(col_header):
                    continue

                col_letter = get_column_letter(c)
                coord = f"{col_letter}{r}"
                if coord in flagged_coords:
                    continue
                flagged_coords.add(coord)

                contig_run = self._contiguous_pattern_run(c, row_patterns, row_formula_cols)
                is_high = (
                    (contig_run >= 5)
                    or (formula_frac >= 0.85 and total_num >= 6 and len(l_cells_r) <= 2)
                )
                sev_r: Severity = "high" if is_high else "medium"
                nearest_c = min(row_formula_cols, key=lambda cc: abs(cc - c))
                sibling_formula_r = row_formula_cols[nearest_c]
                coord_fields_r = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=[coord],
                    note="hardcoded literal in formula row",
                    formula_detail=(
                        f"literal {lit_val:g} overrides row formula {sibling_formula_r}"
                    ),
                    fallback_values={coord: f"{lit_val:g}"},
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev_r,
                        title=f"Hardcoded value {lit_val:g} overrides formula row {r} at {sheet_name}!{coord}",
                        evidence=(
                            f"Row {r} ('{row_label[:40]}') in '{sheet_name}' ({fname}) contains "
                            f"{len(f_cells_r)}/{total_num} ({formula_frac * 100:.0f}%) formula cells, "
                            f"but interior cell {coord} holds hardcoded literal {lit_val:g}."
                        ),
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "formula_hardcoded_override",
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "axis": "row",
                            "literal_value": lit_val,
                            "formula_count": len(f_cells_r),
                            "total_numeric": total_num,
                            "formula_density": round(formula_frac, 4),
                            "contiguous_pattern_run": contig_run,
                            **coord_fields_r,
                        },
                    )
                )

        return findings

    def _probe_fudge_factors(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet: _FastSheet,
        deadline: float,
    ) -> list[Finding]:
        findings: list[Finding] = []
        if not sheet.formulas:
            return findings

        sheet_name = sheet.name
        fname = path.name
        arith_const_re = re.compile(
            r"(?<![eE])([+\-*/])\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])"
        )
        lead_const_re = re.compile(
            r"^[=(\s]*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([+\-*/])\s*(?=[A-Za-z(])"
        )

        # First pass: classify every formula cell, counting total non-RNG formulas
        # and per-constant occurrences along each column and row.
        cell_info: dict[tuple[int, int], dict[str, Any]] = {}
        col_formula_total: dict[int, int] = {}
        row_formula_total: dict[int, int] = {}
        col_const_counts: dict[tuple[int, str, float], int] = {}
        row_const_counts: dict[tuple[int, str, float], int] = {}
        row_formula_patterns: dict[int, list[tuple[str, set[tuple[str, float]]]]] = {}

        for idx, ((r, c), raw_f) in enumerate(sorted(sheet.formulas.items())):
            if (idx & 0x3FF) == 0 and time.perf_counter() >= deadline:
                return findings
            formula = raw_f.strip()
            if _RAND_FUNC_RE.search(formula):
                cell_info[(r, c)] = {
                    "formula": formula,
                    "is_rng": True,
                    "has_agg": False,
                    "suspicious": [],
                }
                continue

            has_agg = bool(_AGG_FUNC_RE.search(formula))
            has_ref = bool(_CELL_REF_RE.search(formula))
            if not (has_agg or has_ref):
                continue

            col_formula_total[c] = col_formula_total.get(c, 0) + 1
            row_formula_total[r] = row_formula_total.get(r, 0) + 1

            scrubbed = _CELL_REF_RE.sub("REF", formula)
            suspicious_consts: list[tuple[str, float]] = []
            seen_keys: set[tuple[str, float]] = set()
            for m in arith_const_re.finditer(scrubbed):
                op = m.group(1)
                try:
                    num = float(m.group(2))
                except ValueError:
                    continue
                if not _is_benign_constant(num):
                    k = (op, round(num, 6))
                    if k not in seen_keys:
                        seen_keys.add(k)
                        suspicious_consts.append((op, num))
            for m in lead_const_re.finditer(scrubbed):
                op = m.group(2)
                try:
                    num = float(m.group(1))
                except ValueError:
                    continue
                if not _is_benign_constant(num):
                    k = (op, round(num, 6))
                    if k not in seen_keys:
                        seen_keys.add(k)
                        suspicious_consts.append((op, num))

            row_formula_patterns.setdefault(r, []).append(
                (_formula_pattern(formula, "row", c), seen_keys)
            )

            if suspicious_consts:
                cell_info[(r, c)] = {
                    "formula": formula,
                    "is_rng": False,
                    "has_agg": has_agg,
                    "suspicious": suspicious_consts,
                }
                for op, rnum in seen_keys:
                    col_const_counts[(c, op, rnum)] = col_const_counts.get((c, op, rnum), 0) + 1
                    row_const_counts[(r, op, rnum)] = row_const_counts.get((r, op, rnum), 0) + 1

        sev_rank_map: dict[Severity, int] = {"low": 1, "medium": 2, "high": 3}
        ortho_row_groups: dict[tuple[int, str, float], list[dict[str, Any]]] = {}

        # Second pass: evaluate every suspicious constant in a cell independently and keep max severity.
        for (r, c), info in sorted(cell_info.items()):
            if time.perf_counter() >= deadline:
                break
            coord = f"{get_column_letter(c)}{r}"
            formula = info["formula"]

            if info["is_rng"]:
                val_rng = sheet.values.get((r, c))
                coord_fields_rng = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=[coord],
                    note="volatile RNG formula",
                    formula_detail=formula,
                    fallback_values=(
                        {coord: str(val_rng)} if val_rng is not None else None
                    ),
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=f"Random-number generator formula at {sheet_name}!{coord}",
                        evidence=f"Cell {sheet_name}!{coord} ({fname}) uses volatile RNG formula '{formula}'.",
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "fudge_factor_formula",
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "formula": formula,
                            "reason": "rng_formula",
                            **coord_fields_rng,
                        },
                    )
                )
                continue

            col_total = col_formula_total.get(c, 1)
            row_total = row_formula_total.get(r, 1)
            row_pat_entries = row_formula_patterns.get(r, [])

            best_candidate: tuple[int, Severity, str, float, int, int, int, int, bool] | None = None
            for op, num in info["suspicious"]:
                rnum = round(num, 6)
                ckey = (op, rnum)
                same_col = col_const_counts.get((c, op, rnum), 1)
                same_row = row_const_counts.get((r, op, rnum), 1)
                col_other = max(0, col_total - same_col)
                row_other = max(0, row_total - same_row)

                col_frac = same_col / max(col_total, 1)
                row_frac = same_row / max(row_total, 1)

                col_is_minority = (col_other >= 4) and (col_frac <= (1.0 / 3.0) + 1e-9)
                row_is_minority = (row_other >= 4) and (row_frac <= (1.0 / 3.0) + 1e-9)

                # Uniform conversion requires >= 3 cells and >= 80% axis dominance so half-column
                # group tampering (e.g. 5 of 10 rows) is not misclassified as unit conversion.
                col_is_uniform = (same_col >= 3) and (col_other == 0 or col_frac >= 0.80)
                row_is_uniform = (same_row >= 3) and (row_other == 0 or row_frac >= 0.80)

                cand_sev: Severity | None
                via_ortho_row = False
                if col_is_uniform:
                    # A 100% uniform column constant (col_other == 0) is a whole-column conversion
                    # by construction and must never fire through orthogonal-row triage.
                    if col_other == 0:
                        cand_sev = None
                    elif row_is_minority:
                        # Only triage when >= 4 orthogonal row siblings share the target cell's
                        # own row-axis pattern with the candidate constant removed.
                        stripped_pat = _formula_pattern(
                            _strip_constant_from_formula(formula, op, num), "row", c
                        )
                        matching_row_siblings = sum(
                            1
                            for pat, keys_in_cell in row_pat_entries
                            if ckey not in keys_in_cell and pat == stripped_pat
                        )
                        if matching_row_siblings >= 4:
                            cand_sev = "medium"
                            via_ortho_row = True
                        else:
                            cand_sev = None
                    else:
                        cand_sev = None
                elif row_is_uniform:
                    # Row-uniform constants (e.g. 1 sample row fudged across 3 columns where each
                    # column has clean siblings) triage as medium rather than skipping.
                    cand_sev = "medium" if col_is_minority else None
                elif col_is_minority or row_is_minority:
                    cand_sev = "high"
                else:
                    cand_sev = "medium"

                if cand_sev is None:
                    continue
                cand_rank = sev_rank_map[cand_sev]
                if best_candidate is None or cand_rank > best_candidate[0]:
                    best_candidate = (
                        cand_rank,
                        cand_sev,
                        op,
                        num,
                        col_other,
                        row_other,
                        same_col,
                        same_row,
                        via_ortho_row,
                    )

            if best_candidate is None:
                continue

            _rank, sev, op, num, clean_col, clean_row, same_col, same_row, via_ortho_row = best_candidate
            if via_ortho_row:
                ortho_row_groups.setdefault((c, op, round(num, 6)), []).append(
                    {
                        "coord": coord,
                        "formula": formula,
                        "has_agg": bool(info["has_agg"]),
                        "op": op,
                        "num": num,
                        "clean_col": clean_col,
                        "clean_row": clean_row,
                        "same_col": same_col,
                        "same_row": same_row,
                    }
                )
                continue

            has_agg = bool(info["has_agg"])
            val_ff = sheet.values.get((r, c))
            coord_fields_ff = _resolve_xlsx_cells_coords(
                doc,
                file_name=fname,
                sheet_name=sheet_name,
                cell_refs=[coord],
                note=f"rogue constant {op}{num:g}",
                formula_detail=formula,
                fallback_values={coord: str(val_ff)} if val_ff is not None else None,
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=sev,
                    title=f"Suspicious hardcoded fudge-factor constant ({op}{num:g}) in formula at {sheet_name}!{coord}",
                    evidence=(
                        f"Formula '{formula}' at {sheet_name}!{coord} ({fname}) combines "
                        f"{'an aggregation function' if has_agg else 'a cell reference'} with "
                        f"non-standard constant {op}{num:g} "
                        f"(siblings without constant: col={clean_col}, row={clean_row})."
                    ),
                    location=f"{fname} :: {sheet_name}!{coord}",
                    raw={
                        "kind": "table_relation",
                        "check": "fudge_factor_formula",
                        "file": fname,
                        "sheet": sheet_name,
                        "cell": coord,
                        "formula": formula,
                        "operator": op,
                        "constant": num,
                        "clean_col_siblings": clean_col,
                        "clean_row_siblings": clean_row,
                        "same_col_constant_count": same_col,
                        "same_row_constant_count": same_row,
                        **coord_fields_ff,
                    },
                )
            )

        # Deduplicate orthogonal-row triage emissions to at most one finding per (sheet, column, constant).
        for (c, _op, _rnum), group in sorted(ortho_row_groups.items()):
            first = group[0]
            cells_list = [item["coord"] for item in group]
            col_letter = get_column_letter(c)
            op = first["op"]
            num = first["num"]
            coord_fields_grp = _resolve_xlsx_cells_coords(
                doc,
                file_name=fname,
                sheet_name=sheet_name,
                cell_refs=cells_list,
                note=f"rogue constant {op}{num:g}",
                formula_detail=first["formula"],
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"Suspicious hardcoded fudge-factor constant ({op}{num:g}) in column {col_letter} "
                        f"at {sheet_name}!{first['coord']}"
                    ),
                    evidence=(
                        f"Column {col_letter} in '{sheet_name}' ({fname}) applies non-standard constant "
                        f"{op}{num:g} across {len(cells_list)} cell(s) ({', '.join(cells_list[:8])}), "
                        f"deviating from homogeneous row siblings without this constant "
                        f"(siblings without constant: col={first['clean_col']}, row={first['clean_row']})."
                    ),
                    location=f"{fname} :: {sheet_name}!{first['coord']}",
                    raw={
                        "kind": "table_relation",
                        "check": "fudge_factor_formula",
                        "file": fname,
                        "sheet": sheet_name,
                        "column": col_letter,
                        "cell": first["coord"],
                        "cells": cells_list,
                        "formula": first["formula"],
                        "operator": op,
                        "constant": num,
                        "clean_col_siblings": first["clean_col"],
                        "clean_row_siblings": first["clean_row"],
                        "same_col_constant_count": first["same_col"],
                        "same_row_constant_count": first["same_row"],
                        **coord_fields_grp,
                    },
                )
            )
        return findings

    def _probe_cached_vs_eval(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet: _FastSheet,
        deadline: float,
    ) -> list[Finding]:
        findings: list[Finding] = []
        if not sheet.formulas:
            return findings

        sheet_name = sheet.name
        fname = path.name
        cell_values: dict[tuple[int, int], float] = {
            coord: float(v)
            for coord, v in sheet.values.items()
            if _is_numeric_value(v)
        }
        if not cell_values:
            return findings

        evaluator = _SimpleExcelEvaluator(cell_values)
        for idx, ((r, c), vf) in enumerate(sorted(sheet.formulas.items())):
            if (idx & 0x3FF) == 0 and time.perf_counter() >= deadline:
                break
            if (r, c) not in cell_values:
                continue
            cached = cell_values[(r, c)]
            computed = evaluator.evaluate(vf)
            if computed is None:
                continue
            abs_diff = abs(computed - cached)
            rel_diff = abs_diff / max(abs(computed), abs(cached), 1e-12)
            if rel_diff > 1e-3 and abs_diff > 1e-5:
                coord = f"{get_column_letter(c)}{r}"
                coord_fields_ev = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=[coord],
                    note="cached!=recomputed",
                    formula_detail=f"{vf} -> recomputed {computed:g} vs cached {cached:g}",
                    fallback_values={coord: f"{cached:g}"},
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=f"Cached value ({cached:g}) disagrees with evaluated formula ({computed:g}) at {sheet_name}!{coord}",
                        evidence=(
                            f"Cell {sheet_name}!{coord} ({fname}) stores cached XML value {cached:g}, "
                            f"but formula '{vf}' evaluates to {computed:g} (rel diff {rel_diff * 100:.2f}%)."
                        ),
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "cached_vs_evaluated_mismatch",
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "formula": vf,
                            "cached_value": cached,
                            "computed_value": round(computed, 8),
                            "rel_diff": round(rel_diff, 6),
                            **coord_fields_ev,
                        },
                    )
                )
        return findings

    def _probe_zip_xml(
        self,
        doc: ParsedDoc,
        path: Path,
        deadline: float,
    ) -> list[Finding]:
        findings: list[Finding] = []
        fname = path.name
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                sheet_id_map: dict[str, str] = {}
                if "xl/workbook.xml" in names:
                    try:
                        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                        for elem in wb_root.iter():
                            if _local_tag(elem.tag) == "sheet":
                                sid = elem.attrib.get("sheetId")
                                sname = elem.attrib.get("name")
                                if sid and sname:
                                    sheet_id_map[str(sid)] = str(sname)
                    except ET.ParseError:
                        pass

                if "xl/calcChain.xml" in names and time.perf_counter() < deadline:
                    try:
                        entries_by_col: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
                        current_sid = "1"
                        seq_idx = 0
                        with zf.open("xl/calcChain.xml") as fh:
                            for _event, elem in ET.iterparse(fh, events=("end",)):
                                if _local_tag(elem.tag) != "c":
                                    continue
                                ref = elem.attrib.get("r", "")
                                sid = elem.attrib.get("i")
                                if sid:
                                    current_sid = str(sid)
                                m = _CELL_REF_RE.fullmatch(ref.upper())
                                elem.clear()
                                if not m:
                                    continue
                                col_str = m.group(1)
                                row_num = int(m.group(2))
                                entries_by_col.setdefault((current_sid, col_str), []).append(
                                    (seq_idx, row_num, ref.upper())
                                )
                                seq_idx += 1
                                if seq_idx >= MAX_CALC_CHAIN_ENTRIES:
                                    break
                                if (seq_idx & 0xFFF) == 0 and time.perf_counter() >= deadline:
                                    break

                        for (sid, col_str), items in sorted(entries_by_col.items()):
                            if time.perf_counter() >= deadline:
                                break
                            if len(items) < 10:
                                continue
                            chain_rank = {row_num: rank for rank, (_seq, row_num, _ref) in enumerate(items)}
                            sorted_rows = sorted(chain_rank.keys())
                            m_len = len(sorted_rows)
                            if m_len < 10:
                                continue
                            if (sorted_rows[-1] - sorted_rows[0] + 1) > int(1.5 * m_len) + 2:
                                continue

                            asc_ranks = [chain_rank[r] for r in sorted_rows]
                            desc_ranks = [m_len - 1 - rk for rk in asc_ranks]

                            asc_mono = sum(
                                1 for i in range(m_len - 1) if asc_ranks[i + 1] > asc_ranks[i]
                            ) / (m_len - 1)
                            desc_mono = sum(
                                1 for i in range(m_len - 1) if desc_ranks[i + 1] > desc_ranks[i]
                            ) / (m_len - 1)

                            if asc_mono >= desc_mono:
                                mono_frac = asc_mono
                                effective_ranks = asc_ranks
                            else:
                                mono_frac = desc_mono
                                effective_ranks = desc_ranks

                            in_place_frac = sum(
                                1 for idx, rk in enumerate(effective_ranks) if abs(rk - idx) <= 2
                            ) / m_len
                            if max(mono_frac, in_place_frac) < 0.80:
                                continue

                            jumped: list[tuple[int, int]] = []
                            for idx, rk in enumerate(effective_ranks):
                                jump = abs(rk - idx)
                                if jump >= 5:
                                    jumped.append((sorted_rows[idx], jump))

                            if 1 <= len(jumped) <= 4:
                                sname = sheet_id_map.get(sid, f"Sheet{sid}")
                                max_jump = max(j for _, j in jumped)
                                jumped_refs = [f"{col_str}{r}" for r, _ in jumped]
                                # Excel routinely reorders calcChain.xml during normal edits/sorting ->
                                # preserve as a corroborating triage clue, NEVER standalone high.
                                sev_cc: Severity = (
                                    "medium" if (max_jump >= 8 or len(jumped) <= 2) else "low"
                                )
                                coord_fields_cc = _resolve_xlsx_cells_coords(
                                    doc,
                                    file_name=fname,
                                    sheet_name=sname,
                                    cell_refs=jumped_refs,
                                    note="calcChain edit-order jump",
                                    formula_detail=(
                                        f"calcChain jump up to {max_jump} positions "
                                        f"across {m_len} cells ({', '.join(jumped_refs)})"
                                    ),
                                )
                                findings.append(
                                    Finding.make(
                                        trace_id=doc.trace_id,
                                        detector=self.name,
                                        severity=sev_cc,
                                        title=(
                                            f"calcChain.xml edit-order disorder in {sname}!{col_str} "
                                            f"({len(jumped)} row(s) jumped up to {max_jump} positions)"
                                        ),
                                        evidence=(
                                            f"In '{sname}' column {col_str} ({fname}), {m_len} contiguous formula "
                                            f"cells are {max(mono_frac, in_place_frac) * 100:.0f}% monotonic in "
                                            f"xl/calcChain.xml, except {', '.join(jumped_refs)} which jump by "
                                            f"up to {max_jump} positions (Data Colada #109 cut/paste reordering signal)."
                                        ),
                                        location=f"{fname} :: {sname}!{jumped_refs[0]}",
                                        raw={
                                            "kind": "table_relation",
                                            "check": "calc_chain_disorder",
                                            "file": fname,
                                            "sheet": sname,
                                            "column": col_str,
                                            "jumped_cells": jumped_refs,
                                            "max_jump": max_jump,
                                            "series_len": m_len,
                                            "monotonicity": round(max(mono_frac, in_place_frac), 4),
                                            **coord_fields_cc,
                                        },
                                    )
                                )
                    except ET.ParseError:
                        pass

                # Check XML comments that openpyxl might miss (e.g., threadedComments)
                for member in sorted(names):
                    if time.perf_counter() >= deadline:
                        break
                    if re.match(r"xl/threadedComments/threadedComment\d+\.xml$", member):
                        try:
                            c_root = ET.fromstring(zf.read(member))
                            for elem in c_root.iter():
                                if _local_tag(elem.tag) == "text" and (elem.text or "").strip():
                                    txt = elem.text.strip()
                                    is_manip = bool(_COMMENT_MANIP_RE.search(txt))
                                    uniq_tc = _match_sheet_table_unique(
                                        list(getattr(doc, "tables", None) or []),
                                        file_name=fname,
                                    )
                                    tc_extra: dict[str, Any] = {}
                                    if uniq_tc is not None:
                                        tc_extra["left_table_id"] = uniq_tc[0]
                                    findings.append(
                                        Finding.make(
                                            trace_id=doc.trace_id,
                                            detector=self.name,
                                            severity="medium" if is_manip else "low",
                                            title=(
                                                "Workbook threaded comment contains manipulation keywords"
                                                if is_manip
                                                else "Workbook contains non-empty threaded comment"
                                            ),
                                            evidence=f"Threaded comment in {fname} ({member}): \"{txt[:200]}\"",
                                            location=f"{fname} :: {member}",
                                            raw={
                                                "kind": "table_relation",
                                                "check": "workbook_comment",
                                                "file": fname,
                                                "comment": txt[:240],
                                                "manipulation_keyword": is_manip,
                                                **tc_extra,
                                            },
                                        )
                                    )
                        except ET.ParseError:
                            pass
        except (zipfile.BadZipFile, OSError):
            pass
        return findings

    def _probe_hidden_layers(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet: _FastSheet,
    ) -> list[Finding]:
        findings: list[Finding] = []
        fname = path.name
        sheet_name = sheet.name
        state = sheet.sheet_state

        if state in ("hidden", "veryHidden"):
            num_count = sum(1 for v in sheet.values.values() if _is_numeric_value(v))
            if num_count >= 3:
                sev: Severity = "high" if state == "veryHidden" else "medium"
                uniq_hw = _match_sheet_table_unique(
                    list(getattr(doc, "tables", None) or []),
                    file_name=fname,
                    sheet_name=sheet_name,
                )
                hw_extra: dict[str, Any] = {}
                if uniq_hw is not None:
                    hw_extra["left_table_id"] = uniq_hw[0]
                    hw_extra["annotation_left_table"] = _format_table_label(uniq_hw[1], 0)
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=f"{state} worksheet '{sheet_name}' contains {num_count} numeric cells",
                        evidence=(
                            f"Workbook {fname} contains a '{state}' worksheet named '{sheet_name}' "
                            f"holding {num_count} numeric data cells concealed from normal display."
                        ),
                        location=f"{fname} :: {sheet_name}",
                        raw={
                            "kind": "table_relation",
                            "check": "hidden_worksheet",
                            "file": fname,
                            "sheet": sheet_name,
                            "sheet_state": state,
                            "numeric_cells": num_count,
                            **hw_extra,
                        },
                    )
                )
            return findings

        if sheet.hidden_rows:
            rows_with_num = {
                r for (r, _c), v in sheet.values.items()
                if r in sheet.hidden_rows and _is_numeric_value(v)
            }
            if rows_with_num:
                hidden_rows_with_num = sorted(rows_with_num)
                hr_refs: list[str] = []
                for hr in hidden_rows_with_num[:MAX_CELL_HIGHLIGHTS]:
                    cols_in_hr = sorted(
                        c for (rr, c), v in sheet.values.items()
                        if rr == hr and _is_numeric_value(v)
                    )
                    if cols_in_hr:
                        hr_refs.append(f"{get_column_letter(cols_in_hr[0])}{hr}")
                hr_coords = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=hr_refs,
                    note="hidden row with numeric data",
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=f"Hidden row(s) containing numeric data in '{sheet_name}' ({len(hidden_rows_with_num)} rows)",
                        evidence=(
                            f"Worksheet '{sheet_name}' ({fname}) has {len(hidden_rows_with_num)} hidden row(s) "
                            f"with numeric values (rows: {hidden_rows_with_num[:10]})."
                        ),
                        location=f"{fname} :: {sheet_name} (rows {hidden_rows_with_num[0]}..{hidden_rows_with_num[-1]})",
                        raw={
                            "kind": "table_relation",
                            "check": "hidden_rows",
                            "file": fname,
                            "sheet": sheet_name,
                            "hidden_rows": hidden_rows_with_num[:50],
                            **hr_coords,
                        },
                    )
                )

        if sheet.hidden_cols:
            cols_with_num = {
                c for (_r, c), v in sheet.values.items()
                if c in sheet.hidden_cols and _is_numeric_value(v)
            }
            if cols_with_num:
                hidden_cols_with_num = [get_column_letter(ci) for ci in sorted(cols_with_num)]
                hc_refs: list[str] = []
                for (rr, cc), v in sorted(sheet.values.items()):
                    if cc in cols_with_num and _is_numeric_value(v):
                        hc_refs.append(f"{get_column_letter(cc)}{rr}")
                        if len(hc_refs) >= MAX_CELL_HIGHLIGHTS:
                            break
                hc_coords = _resolve_xlsx_cells_coords(
                    doc,
                    file_name=fname,
                    sheet_name=sheet_name,
                    cell_refs=hc_refs,
                    note="hidden column with numeric data",
                )
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=f"Hidden column(s) containing numeric data in '{sheet_name}' ({', '.join(hidden_cols_with_num[:6])})",
                        evidence=(
                            f"Worksheet '{sheet_name}' ({fname}) has {len(hidden_cols_with_num)} hidden column(s) "
                            f"with numeric values (columns: {', '.join(hidden_cols_with_num[:10])})."
                        ),
                        location=f"{fname} :: {sheet_name} (cols {', '.join(hidden_cols_with_num[:5])})",
                        raw={
                            "kind": "table_relation",
                            "check": "hidden_columns",
                            "file": fname,
                            "sheet": sheet_name,
                            "hidden_columns": hidden_cols_with_num[:50],
                            **hc_coords,
                        },
                    )
                )

        return findings

    def _probe_sheet_comments(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet: _FastSheet,
    ) -> list[Finding]:
        findings: list[Finding] = []
        fname = path.name
        sheet_name = sheet.name
        for (r, c), txt in sorted(sheet.comments.items()):
            if not txt:
                continue
            coord = f"{get_column_letter(c)}{r}"
            is_manip = bool(_COMMENT_MANIP_RE.search(txt))
            val_cm = sheet.values.get((r, c))
            coord_fields_cm = _resolve_xlsx_cells_coords(
                doc,
                file_name=fname,
                sheet_name=sheet_name,
                cell_refs=[coord],
                note="manipulative cell comment" if is_manip else "cell comment",
                formula_detail=f"comment: {txt[:160]}",
                fallback_values={coord: str(val_cm)} if val_cm is not None else None,
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium" if is_manip else "low",
                    title=(
                        f"Cell comment at {sheet_name}!{coord} contains manipulation keywords"
                        if is_manip
                        else f"Non-empty cell comment at {sheet_name}!{coord}"
                    ),
                    evidence=f"Comment at {sheet_name}!{coord} ({fname}): \"{txt[:200]}\"",
                    location=f"{fname} :: {sheet_name}!{coord}",
                    raw={
                        "kind": "table_relation",
                        "check": "workbook_comment",
                        "file": fname,
                        "sheet": sheet_name,
                        "cell": coord,
                        "comment": txt[:240],
                        "manipulation_keyword": is_manip,
                        **coord_fields_cm,
                    },
                )
            )
        return findings

    @staticmethod
    def _extract_raw_replicate_columns(
        path: Path,
        sheet: _FastSheet,
    ) -> list[dict[str, Any]]:
        if sheet.sheet_state != "visible":
            return []
        max_r = min(sheet.max_row, 500)
        max_c = min(sheet.max_col, 100)
        if max_r < 4 or max_c < 1:
            return []

        groups: list[dict[str, Any]] = []
        for c in range(1, max_c + 1):
            header = str(sheet.values.get((1, c), "") or "").strip()
            if not header or len(header) < 2 or _SUMMARY_LABEL_RE.fullmatch(header):
                continue
            vals: list[float] = []
            for r in range(2, max_r + 1):
                row_lbl = str(sheet.values.get((r, 1), "") or "").strip()
                if c > 1 and _SUMMARY_LABEL_RE.search(row_lbl):
                    break
                vf = sheet.formulas.get((r, c))
                if vf and _AGG_FUNC_RE.search(vf):
                    break
                vv = sheet.values.get((r, c))
                if _is_numeric_value(vv):
                    vals.append(float(vv))
            if len(vals) >= 3:
                mean = statistics.mean(vals)
                sd_s = statistics.stdev(vals)
                sd_p = statistics.pstdev(vals)
                sem = sd_s / math.sqrt(len(vals))
                groups.append(
                    {
                        "file": path.name,
                        "sheet": sheet.name,
                        "column": get_column_letter(c),
                        "label": header,
                        "norm_label": re.sub(r"\s+", " ", header).strip().lower(),
                        "n": len(vals),
                        "mean": mean,
                        "sd_s": sd_s,
                        "sd_p": sd_p,
                        "sem": sem,
                    }
                )
        return groups

    def _probe_raw_vs_pdf_summary(
        self,
        doc: ParsedDoc,
        raw_groups: list[dict[str, Any]],
    ) -> list[Finding]:
        findings: list[Finding] = []
        group_by_label: dict[str, list[dict[str, Any]]] = {}
        for g in raw_groups:
            group_by_label.setdefault(g["norm_label"], []).append(g)

        for table in doc.tables or []:
            if table.source_kind in ("xlsx", "xlsm"):
                continue
            headers = [str(h or "").strip() for h in (table.headers or [])]
            rows = table.rows or []
            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            loc = f"Page {page_0idx + 1} (Table {table.table_id})"

            for r_idx, row in enumerate(rows):
                row_strs = [str(c or "").strip() for c in row]
                row_label = re.sub(r"\s+", " ", row_strs[0]).strip().lower() if row_strs else ""

                for c_idx, cell in enumerate(row_strs):
                    m = _MEAN_SD_CELL_RE.search(cell)
                    if not m:
                        continue
                    col_label = (
                        re.sub(r"\s+", " ", headers[c_idx]).strip().lower()
                        if c_idx < len(headers)
                        else ""
                    )

                    matched_group: dict[str, Any] | None = None
                    if col_label in group_by_label and len(group_by_label[col_label]) == 1:
                        matched_group = group_by_label[col_label][0]
                    elif row_label in group_by_label and len(group_by_label[row_label]) == 1:
                        matched_group = group_by_label[row_label][0]
                    if matched_group is None:
                        continue

                    m_str = m.group("mean") if m.group("mean") is not None else m.group("mean2")
                    s_str = m.group("sd") if m.group("sd") is not None else m.group("sd2")
                    rep_mean = float(m_str)
                    rep_sd = float(s_str)
                    slack_m = 0.5 * (10 ** (-_decimal_places(m_str)))
                    slack_s = 0.5 * (10 ** (-_decimal_places(s_str)))

                    exp_mean = matched_group["mean"]
                    mean_err = abs(rep_mean - exp_mean)
                    mean_bad = mean_err > (slack_m + 0.05 * max(abs(exp_mean), 1e-6))

                    cand_spreads = (matched_group["sd_s"], matched_group["sd_p"], matched_group["sem"])
                    best_spread = min(cand_spreads, key=lambda s: abs(rep_sd - s))
                    sd_err = abs(rep_sd - best_spread)
                    sd_bad = sd_err > (slack_s + 0.05 * max(abs(best_spread), 1e-6))

                    if mean_bad or sd_bad:
                        # PDF table extraction rounding, unit conversions, and partial sheet
                        # matching routinely disagree with raw replicate means -> cap at medium.
                        pdf_tid = str(getattr(table, "table_id", "") or "").strip() or None
                        pdf_col_hdr = (
                            headers[c_idx]
                            if c_idx < len(headers) and headers[c_idx]
                            else None
                        )
                        raw_pdf_cmp: dict[str, Any] = {
                            "kind": "table_relation",
                            "check": "raw_replicate_vs_pdf_summary",
                            "page": page_0idx,
                            "file": matched_group["file"],
                            "sheet": matched_group["sheet"],
                            "label": matched_group["label"],
                            "n": matched_group["n"],
                            "reported_mean": rep_mean,
                            "recomputed_mean": round(exp_mean, 6),
                            "reported_sd": rep_sd,
                            "recomputed_sd": round(matched_group["sd_s"], 6),
                            "recomputed_sem": round(matched_group["sem"], 6),
                            "annotation_left_table": loc,
                            "left_table_id": pdf_tid,
                            "left_col_idx": c_idx,
                            "row_indices": [r_idx],
                            "first_row_idx": r_idx,
                            "total_matched_rows": 1,
                            "formula_detail": (
                                f"Excel Mean={exp_mean:.4g}, SD={matched_group['sd_s']:.4g} "
                                f"vs PDF {m_str} ± {s_str}"
                            ),
                            "cell_highlights": [
                                make_cell_highlight(
                                    table=table,
                                    table_id=pdf_tid,
                                    row_idx=r_idx,
                                    col_idx=c_idx,
                                    role="formula",
                                    value=cell,
                                    note="disagrees with raw Excel replicates",
                                )
                            ],
                        }
                        if pdf_col_hdr:
                            raw_pdf_cmp["left_column"] = pdf_col_hdr
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity="medium",
                                title=(
                                    f"Raw Excel replicates for '{matched_group['label']}' disagree with "
                                    f"reported PDF summary ({m_str} ± {s_str})"
                                ),
                                evidence=(
                                    f"Excel raw replicates ({matched_group['file']}::{matched_group['sheet']}!"
                                    f"{matched_group['column']}, n={matched_group['n']}) yield "
                                    f"Mean={exp_mean:.4g}, SD={matched_group['sd_s']:.4g} "
                                    f"(SEM={matched_group['sem']:.4g}), whereas PDF Table {table.table_id} "
                                    f"reports {m_str} ± {s_str}."
                                ),
                                location=loc,
                                raw=raw_pdf_cmp,
                            )
                        )
        return findings
