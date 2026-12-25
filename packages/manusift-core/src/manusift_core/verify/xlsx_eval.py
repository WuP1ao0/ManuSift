"""Deterministic OOXML spreadsheet formula evaluator & raw-replicate verifier (pure stdlib).

Extracted cleanly from legacy ``xlsx_formula_forensics.py`` (<500 LOC):
- Bounded streaming OOXML parser (``_parse_xlsx_bounded``) via ``zipfile`` + ``ET.iterparse``.
- Safe pure-stdlib recursive-descent ``_SimpleExcelEvaluator`` (``SUM``, ``AVERAGE``,
  ``STDEV``, ``STDEV.S``, ``STDEV.P``, ``MIN``, ``MAX``, ``MEDIAN``, ``ABS``, ``SQRT``).
- Verifies cached ``<v>`` values against independently evaluated formulas.
- Recomputes raw replicate column ``Mean ± SD/SEM`` and verifies against PDF summary text/tables.
Zero forensic ``calcChain`` or fudge-factor probes; uses ``manusift_primitives.table_coords``.
"""

from __future__ import annotations

import math
import posixpath
import re
import statistics
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import ReproducibilityTier, TruncationEvent, evaluate_coverage
from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.table_coords import col_index_to_letters, col_letters_to_index

MAX_WORKSHEETS_PER_WORKBOOK = 12
MAX_CELLS_PER_WORKSHEET = 40_000
WORKBOOK_BUDGET_SECONDS = 2.5
MAX_SHARED_STRINGS = 200_000
MAX_SCAN_ROW = 2_000
MAX_SCAN_COL = 200

_CELL_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
_ABS_CELL_REF_RE = re.compile(r"(?<![A-Za-z0-9_])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])")
_RANGE_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)\s*:\s*\$?([A-Z]{1,3})\$?(\d+)")
_SUMMARY_LABEL_RE = re.compile(
    r"\b(?:header|summary|total|subtotal|grand\s*total|sum|mean|avg|average|"
    r"median|sd|s\.d\.|stdev|std|sem|s\.e\.m\.|p-?val(?:ue)?|sig|note|notes|footer)\b",
    re.IGNORECASE,
)
_AGG_FUNC_RE = re.compile(
    r"\b(?:SUM|AVERAGE|MEAN|STDEV(?:\.[SP]|P|S)?|MEDIAN|MIN|MAX|VAR(?:\.[SP]|P|S)?|COUNT)\s*\(",
    re.IGNORECASE,
)
_MEAN_SD_RE = re.compile(
    r"(?P<mean>-?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+-)\s*(?P<sd>\d+(?:\.\d+)?)"
    r"|"
    r"(?P<mean2>-?\d+(?:\.\d+)?)\s*\(\s*(?P<sd2>\d+(?:\.\d+)?)\s*\)"
)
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
_SUPPORTED_FUNCS = frozenset(
    {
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
)


def _col_idx_1based(letters: str) -> int:
    return col_letters_to_index(letters) + 1


def _col_letter_1based(col_1based: int) -> str:
    return col_index_to_letters(max(0, col_1based - 1))


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[1] if "}" in tag else tag


def _is_numeric_value(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _decimal_places(num_str: str) -> int:
    return len(num_str.split(".", 1)[1]) if "." in num_str else 0


def _shift_formula_refs(formula: str, dr: int, dc: int) -> str:
    if dr == 0 and dc == 0:
        return formula
    parts = re.split(r'("[^"]*")', formula)
    for idx in range(0, len(parts), 2):

        def _repl(m: re.Match[str]) -> str:
            c_abs, c_str, r_abs, r_str = m.group(1), m.group(2), m.group(3), m.group(4)
            col_i = _col_idx_1based(c_str)
            row_i = int(r_str)
            if not c_abs:
                col_i = max(1, col_i + dc)
            if not r_abs:
                row_i = max(1, row_i + dr)
            return f"{c_abs}{_col_letter_1based(col_i)}{r_abs}{row_i}"

        parts[idx] = _ABS_CELL_REF_RE.sub(_repl, parts[idx])
    return "".join(parts)


@dataclass
class _FastSheet:
    name: str
    sheet_state: str = "visible"
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    max_row: int = 0
    max_col: int = 0
    cells_scanned: int = 0
    truncated: bool = False


def _resolve_ooxml_target(base_dir: str, target: str) -> str:
    t = target.replace("\\", "/").strip()
    return t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(base_dir, t))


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
                    strings.append(
                        "".join(t.text or "" for t in elem.iter() if _local_tag(t.tag) == "t")
                    )
                    elem.clear()
                    n_str = len(strings)
                    if n_str >= MAX_SHARED_STRINGS:
                        break
                    if (n_str & 0x7FF) == 0 and time.perf_counter() >= deadline:
                        break
    except (ET.ParseError, KeyError, OSError, zipfile.BadZipFile):
        pass
    return strings


def _parse_xlsx_bounded(path: Path, deadline: float) -> tuple[list[_FastSheet], dict[str, Any]]:
    """Stream-parse an ``.xlsx``/``.xlsm`` archive within strict worksheet/cell/time caps."""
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
                    rid = next((av for ak, av in elem.attrib.items() if _local_tag(ak) == "id"), "")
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
                sheet_specs = sheet_specs[:MAX_WORKSHEETS_PER_WORKBOOK]

            if time.perf_counter() >= deadline:
                meta["budget_exceeded"] = True
                return sheets, meta

            shared_strings = _load_shared_strings_bounded(zf, names, deadline)
            for sname, state, target in sheet_specs:
                if time.perf_counter() >= deadline:
                    meta["budget_exceeded"] = True
                    break

                fs = _FastSheet(name=sname, sheet_state=state)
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
                                    cur_row = (
                                        int(r_attr)
                                        if (r_attr and r_attr.isdigit())
                                        else cur_row + 1
                                    )
                                    cur_col = 0
                                    if (cur_row & 0xFF) == 0 and time.perf_counter() >= deadline:
                                        meta["budget_exceeded"] = True
                                        fs.truncated = True
                                        break
                                continue

                            if tag == "c":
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
                                    col_i = _col_idx_1based(m.group(1))
                                    row_i = int(m.group(2))
                                else:
                                    row_i = max(1, cur_row)
                                    col_i = cur_col + 1
                                cur_col = col_i
                                fs.max_row = max(fs.max_row, row_i)
                                fs.max_col = max(fs.max_col, col_i)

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
                                                f_formula = (
                                                    raw_ft
                                                    if raw_ft.startswith("=")
                                                    else f"={raw_ft}"
                                                )
                                            elif si in shared_masters:
                                                r0, c0, base_f = shared_masters[si]
                                                shifted = _shift_formula_refs(
                                                    base_f, row_i - r0, col_i - c0
                                                )
                                                f_formula = (
                                                    shifted
                                                    if shifted.startswith("=")
                                                    else f"={shifted}"
                                                )
                                        elif raw_ft:
                                            f_formula = (
                                                raw_ft if raw_ft.startswith("=") else f"={raw_ft}"
                                            )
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
                                    if cell_type == "s" and v_text is not None:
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
                                    elif cell_type not in ("b", "e") and v_text is not None:
                                        vt = v_text.strip()
                                        if vt:
                                            try:
                                                fv = float(vt)
                                                parsed_val = fv if math.isfinite(fv) else vt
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


class _EvalError(Exception):
    pass


class _SimpleExcelEvaluator:
    """Safe pure-stdlib recursive-descent evaluator for common scientific Excel formulas."""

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
            if self._pos != len(self._tokens) or not math.isfinite(res):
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
            val = val ** self._parse_unary()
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
        coord = (int(m.group(2)), _col_idx_1based(m.group(1)))
        if coord not in self._vals:
            raise _EvalError("missing cell")
        return self._vals[coord]

    def _expand_range(self, rng: str) -> list[float]:
        m = _RANGE_REF_RE.fullmatch(rng.upper())
        if not m:
            raise _EvalError("bad range")
        c1, r1 = _col_idx_1based(m.group(1)), int(m.group(2))
        c2, r2 = _col_idx_1based(m.group(3)), int(m.group(4))
        if abs(r2 - r1) * abs(c2 - c1) > 100_000:
            raise _EvalError("range too large")
        return [
            self._vals[(r, c)]
            for r in range(min(r1, r2), max(r1, r2) + 1)
            for c in range(min(c1, c2), max(c1, c2) + 1)
            if (r, c) in self._vals
        ]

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


def _extract_raw_replicate_columns(file_name: str, sheet: _FastSheet) -> list[dict[str, Any]]:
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
                    "file": file_name,
                    "sheet": sheet.name,
                    "column": _col_letter_1based(c),
                    "label": header,
                    "norm_label": re.sub(r"\s+", " ", header).strip().lower(),
                    "n": len(vals),
                    "mean": round(mean, 6),
                    "sd_s": round(sd_s, 6),
                    "sd_p": round(sd_p, 6),
                    "sem": round(sem, 6),
                }
            )
    return groups


def _compare_replicates_vs_text_blocks(
    raw_groups: list[dict[str, Any]],
    paper_text_blocks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not raw_groups or not paper_text_blocks:
        return []
    comparisons: list[dict[str, Any]] = []
    for grp in raw_groups:
        label = grp["label"]
        label_pat = re.compile(rf"\b{re.escape(label)}\b", re.IGNORECASE)
        for blk in paper_text_blocks:
            txt = str(blk.get("text") or "")
            if not txt or not label_pat.search(txt):
                continue
            page_idx = int(blk.get("page", 0))
            for m_lbl in label_pat.finditer(txt):
                window = txt[m_lbl.end() : min(len(txt), m_lbl.end() + 120)]
                m_ms = _MEAN_SD_RE.search(window)
                if not m_ms:
                    continue
                m_str = (
                    m_ms.group("mean") if m_ms.group("mean") is not None else m_ms.group("mean2")
                )
                s_str = m_ms.group("sd") if m_ms.group("sd") is not None else m_ms.group("sd2")
                rep_mean = float(m_str)
                rep_sd = float(s_str)
                slack_m = 0.5 * (10.0 ** (-_decimal_places(m_str)))
                slack_s = 0.5 * (10.0 ** (-_decimal_places(s_str)))
                exp_mean = float(grp["mean"])
                mean_ok = abs(rep_mean - exp_mean) <= (slack_m + 0.02 * max(abs(exp_mean), 1e-6))
                best_spread = min(
                    (float(grp["sd_s"]), float(grp["sd_p"]), float(grp["sem"])),
                    key=lambda s: abs(rep_sd - s),
                )
                sd_ok = abs(rep_sd - best_spread) <= (slack_s + 0.05 * max(abs(best_spread), 1e-6))
                comparisons.append(
                    {
                        "label": label,
                        "sheet": grp["sheet"],
                        "column": grp["column"],
                        "page": page_idx,
                        "n": grp["n"],
                        "reported_mean": rep_mean,
                        "recomputed_mean": exp_mean,
                        "reported_spread": rep_sd,
                        "recomputed_sd": grp["sd_s"],
                        "recomputed_sem": grp["sem"],
                        "consistent": bool(mean_ok and sd_ok),
                    }
                )
                break
    return comparisons


def verify_spreadsheet(
    xlsx_path: str | Path,
    paper_text_blocks: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate OOXML spreadsheet formulas against cached values and optional PDF summary claims."""
    resolved = existing_file_path(xlsx_path)
    if resolved is None:
        raise FileNotFoundError(f"Spreadsheet not found: {xlsx_path}")

    deadline = time.perf_counter() + WORKBOOK_BUDGET_SECONDS
    sheets, meta = _parse_xlsx_bounded(resolved, deadline)

    formula_total = 0
    formula_evaluated = 0
    formula_mismatches: list[dict[str, Any]] = []
    replicate_groups: list[dict[str, Any]] = []
    sheets_summary: list[dict[str, Any]] = []

    for sheet in sheets:
        numeric_map = {
            coord: float(val) for coord, val in sheet.values.items() if _is_numeric_value(val)
        }
        evaluator = _SimpleExcelEvaluator(numeric_map)
        sheet_formulas = len(sheet.formulas)
        formula_total += sheet_formulas
        sheet_eval_ok = 0

        for (r, c), formula in sorted(sheet.formulas.items()):
            evaluated = evaluator.evaluate(formula)
            if evaluated is None:
                continue
            formula_evaluated += 1
            sheet_eval_ok += 1
            cached = numeric_map.get((r, c))
            if cached is None:
                continue
            abs_diff = abs(evaluated - cached)
            tol = max(1e-6, 1e-4 * max(abs(evaluated), abs(cached)))
            if abs_diff > tol:
                formula_mismatches.append(
                    {
                        "sheet": sheet.name,
                        "cell_ref": f"{_col_letter_1based(c)}{r}",
                        "formula": formula,
                        "cached_value": round(cached, 8),
                        "evaluated_value": round(evaluated, 8),
                        "abs_diff": round(abs_diff, 8),
                    }
                )

        replicate_groups.extend(_extract_raw_replicate_columns(resolved.name, sheet))
        sheets_summary.append(
            {
                "name": sheet.name,
                "state": sheet.sheet_state,
                "max_row": sheet.max_row,
                "max_col": sheet.max_col,
                "cells_scanned": sheet.cells_scanned,
                "formula_count": sheet_formulas,
                "formula_evaluated": sheet_eval_ok,
                "truncated": sheet.truncated,
            }
        )

    pdf_comparisons = (
        _compare_replicates_vs_text_blocks(replicate_groups, paper_text_blocks)
        if paper_text_blocks
        else []
    )
    pdf_mismatches = [c for c in pdf_comparisons if not c["consistent"]]

    trunc_events: list[TruncationEvent] = []
    for key in ("sheets_truncated", "cells_truncated", "budget_exceeded"):
        if meta.get(key):
            trunc_events.append(
                TruncationEvent(source_kind="xlsx", scope=resolved.name, reason=key)
            )

    checks_failed = len(formula_mismatches) + len(pdf_mismatches)
    coverage = evaluate_coverage(
        checked_modalities=("xlsx_formula_eval",) if sheets else (),
        requested_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        truncation_events=trunc_events,
        checks_executed=formula_evaluated + len(pdf_comparisons),
        checks_failed=checks_failed,
    )

    return {
        "workbook": str(resolved),
        "sheets_summary": sheets_summary,
        "formula_checks": {
            "total_formulas": formula_total,
            "evaluated": formula_evaluated,
            "mismatch_count": len(formula_mismatches),
        },
        "formula_mismatches": formula_mismatches,
        "replicate_groups": replicate_groups,
        "pdf_comparisons": pdf_comparisons,
        "consistent": checks_failed == 0,
        "truncation_flags": {
            k: bool(meta.get(k)) for k in ("sheets_truncated", "cells_truncated", "budget_exceeded")
        },
        "coverage": coverage.to_dict(),
    }


__all__ = [
    "_FastSheet",
    "_SimpleExcelEvaluator",
    "_parse_xlsx_bounded",
    "verify_spreadsheet",
]
