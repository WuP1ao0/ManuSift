"""Offline Excel (.xlsx / .xlsm) formula and OOXML forensic detector.

Implements ``XlsxFormulaAndXmlDetector`` (``xlsx_xml_formula_forensics``) with
six deterministic offline sub-probes:

1. Formula-column/row hardcoded literal overrides
2. Suspicious fudge-factor formulas (arbitrary offsets/multipliers, RAND/RANDBETWEEN)
3. Cached XML ``<v>`` vs. independently evaluated formula value mismatches
4. ``xl/calcChain.xml`` structural edit-order disorder (Data Colada #109 probe)
5. Hidden / ``veryHidden`` worksheets, hidden rows/columns with numeric data, and comments
6. Raw Excel replicate columns vs. reported ``Mean ± SD / SEM`` in PDF tables
"""
from __future__ import annotations

import math
import re
import statistics
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter

from ..contracts import ExtractedTable, Finding, ParsedDoc, Severity
from .base import DetectorResult


_SUMMARY_LABEL_RE = re.compile(
    r"\b(?:mean|avg|average|sd|s\.d\.|stdev|std|sem|s\.e\.m\.|p-?val(?:ue)?|sig|total|sum|summary|median)\b",
    re.IGNORECASE,
)

_CELL_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
_RANGE_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)\s*:\s*\$?([A-Z]{1,3})\$?(\d+)")
_RAND_FUNC_RE = re.compile(r"\bRAND(?:BETWEEN|ARRAY)?\s*\(", re.IGNORECASE)
_AGG_FUNC_RE = re.compile(
    r"\b(?:SUM|AVERAGE|MEAN|STDEV(?:\.[SP]|P|S)?|MEDIAN|MIN|MAX|VAR(?:\.[SP]|P|S)?|COUNT)\s*\(",
    re.IGNORECASE,
)

_BENIGN_CONSTANTS: set[float] = {
    0.0,
    1.0,
    2.0,
    3.0,
    4.0,
    5.0,
    10.0,
    12.0,
    24.0,
    60.0,
    100.0,
    1000.0,
    10000.0,
    100000.0,
    1000000.0,
    1e9,
    3600.0,
    365.0,
    0.5,
    0.1,
    0.01,
    0.001,
    1e-6,
    273.15,
    1.96,
    2.0,
}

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


def _is_numeric_value(val: Any) -> bool:
    if isinstance(val, bool) or val is None:
        return False
    if isinstance(val, (int, float)):
        return math.isfinite(float(val))
    return False


def _is_formula(val: Any) -> bool:
    return isinstance(val, str) and val.startswith("=") and len(val) > 1


def _is_benign_constant(val: float) -> bool:
    av = abs(val)
    for c in _BENIGN_CONSTANTS:
        if abs(av - c) <= 1e-9:
            return True
    if av > 0:
        log10 = math.log10(av)
        if abs(log10 - round(log10)) <= 1e-9 and -9 <= round(log10) <= 9:
            return True
    return False


def _decimal_places(num_str: str) -> int:
    if "." not in num_str:
        return 0
    return len(num_str.split(".", 1)[1])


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

        for path in xlsx_paths:
            workbooks_scanned += 1
            wb_f = None
            wb_v = None
            try:
                wb_f = openpyxl.load_workbook(path, data_only=False, read_only=False)
                wb_v = openpyxl.load_workbook(path, data_only=True, read_only=False)

                for sheet_name in wb_f.sheetnames:
                    ws_f = wb_f[sheet_name]
                    ws_v = wb_v[sheet_name]
                    findings.extend(self._probe_hidden_layers(doc, path, sheet_name, ws_v))
                    findings.extend(self._probe_formula_overrides(doc, path, sheet_name, ws_f, ws_v))
                    findings.extend(self._probe_fudge_factors(doc, path, sheet_name, ws_f))
                    findings.extend(self._probe_cached_vs_eval(doc, path, sheet_name, ws_f, ws_v))
                    findings.extend(self._probe_openpyxl_comments(doc, path, sheet_name, ws_f))
                    raw_replicate_groups.extend(self._extract_raw_replicate_columns(path, sheet_name, ws_f, ws_v))
            finally:
                if wb_f is not None:
                    wb_f.close()
                if wb_v is not None:
                    wb_v.close()

            findings.extend(self._probe_zip_xml(doc, path))

        if raw_replicate_groups:
            findings.extend(self._probe_raw_vs_pdf_summary(doc, raw_replicate_groups))

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "workbooks_scanned": workbooks_scanned,
                "findings_emitted": len(findings),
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

        seen: set[Path] = set()
        out: list[Path] = []
        for raw_p in candidates:
            if not raw_p:
                continue
            p = Path(raw_p)
            if p.suffix.lower() not in (".xlsx", ".xlsm"):
                continue
            try:
                rp = p.resolve()
            except OSError:
                continue
            if rp.is_file() and rp not in seen:
                seen.add(rp)
                out.append(rp)
        return out

    def _probe_formula_overrides(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet_name: str,
        ws_f: Any,
        ws_v: Any,
    ) -> list[Finding]:
        findings: list[Finding] = []
        max_r = min(ws_f.max_row or 0, 2000)
        max_c = min(ws_f.max_column or 0, 200)
        if max_r < 2 or max_c < 1:
            return findings

        fname = path.name
        flagged_coords: set[str] = set()

        for c in range(1, max_c + 1):
            col_letter = get_column_letter(c)
            formula_cells: list[tuple[int, str]] = []
            literal_cells: list[tuple[int, float]] = []
            for r in range(2, max_r + 1):
                vf = ws_f.cell(r, c).value
                vv = ws_v.cell(r, c).value
                if _is_formula(vf):
                    if vv is None or _is_numeric_value(vv):
                        formula_cells.append((r, str(vf)))
                elif _is_numeric_value(vf):
                    literal_cells.append((r, float(vf)))

            total_num = len(formula_cells) + len(literal_cells)
            if total_num < 4 or not literal_cells:
                continue
            formula_frac = len(formula_cells) / total_num
            if formula_frac < 0.70:
                continue

            col_formula_rows = {r: f for r, f in formula_cells}
            for r, lit_val in literal_cells:
                coord = f"{col_letter}{r}"
                if coord in flagged_coords:
                    continue
                next_f = col_formula_rows.get(r + 1, "")
                if next_f and re.search(rf"\$?{col_letter}\$?{r}\b", next_f, re.IGNORECASE) and r == min(
                    [r0 for r0, _ in literal_cells] + [r0 for r0, _ in formula_cells]
                ):
                    continue
                flagged_coords.add(coord)
                row_label = str(ws_v.cell(r, 1).value or "")
                is_summary = bool(_SUMMARY_LABEL_RE.search(row_label))
                sev: Severity = "high" if (is_summary or len(literal_cells) <= 2) else "medium"
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=f"Hardcoded value {lit_val:g} overrides formula column {col_letter} at {sheet_name}!{coord}",
                        evidence=(
                            f"Column {col_letter} in '{sheet_name}' ({fname}) contains {len(formula_cells)}/{total_num} "
                            f"({formula_frac * 100:.0f}%) formula cells, but cell {coord} holds hardcoded literal {lit_val:g}."
                        ),
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "formula_hardcoded_override",
                            "page": 0,
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "axis": "column",
                            "literal_value": lit_val,
                            "formula_count": len(formula_cells),
                            "total_numeric": total_num,
                        },
                    )
                )

        for r in range(2, max_r + 1):
            formula_cells_r: list[tuple[int, str]] = []
            literal_cells_r: list[tuple[int, float]] = []
            for c in range(2, max_c + 1):
                vf = ws_f.cell(r, c).value
                vv = ws_v.cell(r, c).value
                if _is_formula(vf):
                    if vv is None or _is_numeric_value(vv):
                        formula_cells_r.append((c, str(vf)))
                elif _is_numeric_value(vf):
                    literal_cells_r.append((c, float(vf)))

            total_num = len(formula_cells_r) + len(literal_cells_r)
            if total_num < 4 or not literal_cells_r:
                continue
            formula_frac = len(formula_cells_r) / total_num
            if formula_frac < 0.70:
                continue

            row_label = str(ws_v.cell(r, 1).value or "")
            is_summary = bool(_SUMMARY_LABEL_RE.search(row_label))
            for c, lit_val in literal_cells_r:
                col_letter = get_column_letter(c)
                coord = f"{col_letter}{r}"
                if coord in flagged_coords:
                    continue
                flagged_coords.add(coord)
                sev_r: Severity = "high" if (is_summary or len(literal_cells_r) <= 2) else "medium"
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev_r,
                        title=f"Hardcoded value {lit_val:g} overrides formula row {r} at {sheet_name}!{coord}",
                        evidence=(
                            f"Row {r} ('{row_label[:40]}') in '{sheet_name}' ({fname}) contains "
                            f"{len(formula_cells_r)}/{total_num} ({formula_frac * 100:.0f}%) formula cells, "
                            f"but cell {coord} holds hardcoded literal {lit_val:g}."
                        ),
                        location=f"{fname} :: {sheet_name}!{coord}",
                        raw={
                            "kind": "table_relation",
                            "check": "formula_hardcoded_override",
                            "page": 0,
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "axis": "row",
                            "literal_value": lit_val,
                            "formula_count": len(formula_cells_r),
                            "total_numeric": total_num,
                        },
                    )
                )

        return findings

    def _probe_fudge_factors(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet_name: str,
        ws_f: Any,
    ) -> list[Finding]:
        findings: list[Finding] = []
        max_r = min(ws_f.max_row or 0, 2000)
        max_c = min(ws_f.max_column or 0, 200)
        fname = path.name

        arith_const_re = re.compile(r"([+\-*/])\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])")
        lead_const_re = re.compile(r"^[=(\s]*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([+\-*/])\s*(?=[A-Za-z(])")

        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                val = ws_f.cell(r, c).value
                if not _is_formula(val):
                    continue
                formula = str(val).strip()
                coord = f"{get_column_letter(c)}{r}"

                if _RAND_FUNC_RE.search(formula):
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
                                "page": 0,
                                "file": fname,
                                "sheet": sheet_name,
                                "cell": coord,
                                "formula": formula,
                                "reason": "rng_formula",
                            },
                        )
                    )
                    continue

                has_agg = bool(_AGG_FUNC_RE.search(formula))
                has_ref = bool(_CELL_REF_RE.search(formula))
                if not (has_agg or has_ref):
                    continue

                scrubbed = _CELL_REF_RE.sub("REF", formula)
                suspicious_consts: list[tuple[str, float]] = []
                for m in arith_const_re.finditer(scrubbed):
                    op = m.group(1)
                    try:
                        num = float(m.group(2))
                    except ValueError:
                        continue
                    if not _is_benign_constant(num):
                        suspicious_consts.append((op, num))
                for m in lead_const_re.finditer(scrubbed):
                    op = m.group(2)
                    try:
                        num = float(m.group(1))
                    except ValueError:
                        continue
                    if not _is_benign_constant(num):
                        suspicious_consts.append((op, num))

                if suspicious_consts:
                    op, num = suspicious_consts[0]
                    sev: Severity = "high" if has_agg else "medium"
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=sev,
                            title=f"Suspicious hardcoded fudge-factor constant ({op}{num:g}) in formula at {sheet_name}!{coord}",
                            evidence=(
                                f"Formula '{formula}' at {sheet_name}!{coord} ({fname}) combines "
                                f"{'an aggregation function' if has_agg else 'a cell reference'} with "
                                f"non-standard constant {op}{num:g}."
                            ),
                            location=f"{fname} :: {sheet_name}!{coord}",
                            raw={
                                "kind": "table_relation",
                                "check": "fudge_factor_formula",
                                "page": 0,
                                "file": fname,
                                "sheet": sheet_name,
                                "cell": coord,
                                "formula": formula,
                                "operator": op,
                                "constant": num,
                            },
                        )
                    )
        return findings

    def _probe_cached_vs_eval(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet_name: str,
        ws_f: Any,
        ws_v: Any,
    ) -> list[Finding]:
        findings: list[Finding] = []
        max_r = min(ws_f.max_row or 0, 2000)
        max_c = min(ws_f.max_column or 0, 200)
        fname = path.name

        cell_values: dict[tuple[int, int], float] = {}
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                vv = ws_v.cell(r, c).value
                if _is_numeric_value(vv):
                    cell_values[(r, c)] = float(vv)

        evaluator = _SimpleExcelEvaluator(cell_values)
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                vf = ws_f.cell(r, c).value
                if not _is_formula(vf):
                    continue
                if (r, c) not in cell_values:
                    continue
                cached = cell_values[(r, c)]
                computed = evaluator.evaluate(str(vf))
                if computed is None:
                    continue
                abs_diff = abs(computed - cached)
                rel_diff = abs_diff / max(abs(computed), abs(cached), 1e-12)
                if rel_diff > 1e-3 and abs_diff > 1e-5:
                    coord = f"{get_column_letter(c)}{r}"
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
                                "page": 0,
                                "file": fname,
                                "sheet": sheet_name,
                                "cell": coord,
                                "formula": str(vf),
                                "cached_value": cached,
                                "computed_value": round(computed, 8),
                                "rel_diff": round(rel_diff, 6),
                            },
                        )
                    )
        return findings

    def _probe_zip_xml(self, doc: ParsedDoc, path: Path) -> list[Finding]:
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
                            if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                                sid = elem.attrib.get("sheetId")
                                sname = elem.attrib.get("name")
                                if sid and sname:
                                    sheet_id_map[str(sid)] = str(sname)
                    except ET.ParseError:
                        pass

                if "xl/calcChain.xml" in names:
                    try:
                        cc_root = ET.fromstring(zf.read("xl/calcChain.xml"))
                        entries_by_col: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
                        current_sid = "1"
                        seq_idx = 0
                        for elem in cc_root.iter():
                            if not (elem.tag.endswith("}c") or elem.tag == "c"):
                                continue
                            ref = elem.attrib.get("r", "")
                            sid = elem.attrib.get("i")
                            if sid:
                                current_sid = str(sid)
                            m = _CELL_REF_RE.fullmatch(ref.upper())
                            if not m:
                                continue
                            col_str = m.group(1)
                            row_num = int(m.group(2))
                            entries_by_col.setdefault((current_sid, col_str), []).append((seq_idx, row_num, ref.upper()))
                            seq_idx += 1

                        for (sid, col_str), items in sorted(entries_by_col.items()):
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

                            asc_mono = sum(1 for i in range(m_len - 1) if asc_ranks[i + 1] > asc_ranks[i]) / (m_len - 1)
                            desc_mono = sum(1 for i in range(m_len - 1) if desc_ranks[i + 1] > desc_ranks[i]) / (m_len - 1)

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
                                sev_cc: Severity = "high" if (max_jump >= 8 or len(jumped) <= 2) else "medium"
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
                                            "page": 0,
                                            "file": fname,
                                            "sheet": sname,
                                            "column": col_str,
                                            "jumped_cells": jumped_refs,
                                            "max_jump": max_jump,
                                            "series_len": m_len,
                                            "monotonicity": round(max(mono_frac, in_place_frac), 4),
                                        },
                                    )
                                )
                    except ET.ParseError:
                        pass

                # Check XML comments that openpyxl might miss (e.g., threadedComments)
                for member in sorted(names):
                    if re.match(r"xl/threadedComments/threadedComment\d+\.xml$", member):
                        try:
                            c_root = ET.fromstring(zf.read(member))
                            for elem in c_root.iter():
                                if elem.tag.endswith("}text") and (elem.text or "").strip():
                                    txt = elem.text.strip()
                                    is_manip = bool(_COMMENT_MANIP_RE.search(txt))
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
                                                "page": 0,
                                                "file": fname,
                                                "comment": txt[:240],
                                                "manipulation_keyword": is_manip,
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
        sheet_name: str,
        ws_v: Any,
    ) -> list[Finding]:
        findings: list[Finding] = []
        fname = path.name
        max_r = min(ws_v.max_row or 0, 2000)
        max_c = min(ws_v.max_column or 0, 200)

        state = getattr(ws_v, "sheet_state", "visible")
        if state in ("hidden", "veryHidden"):
            num_count = 0
            for r in range(1, max_r + 1):
                for c in range(1, max_c + 1):
                    if _is_numeric_value(ws_v.cell(r, c).value):
                        num_count += 1
            if num_count >= 3:
                sev: Severity = "high" if state == "veryHidden" else "medium"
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
                            "page": 0,
                            "file": fname,
                            "sheet": sheet_name,
                            "sheet_state": state,
                            "numeric_cells": num_count,
                        },
                    )
                )
            return findings

        hidden_rows_with_num: list[int] = []
        for r_idx, rdim in ws_v.row_dimensions.items():
            if getattr(rdim, "hidden", False) and 1 <= int(r_idx) <= max_r:
                if any(_is_numeric_value(ws_v.cell(int(r_idx), c).value) for c in range(1, max_c + 1)):
                    hidden_rows_with_num.append(int(r_idx))
        if hidden_rows_with_num:
            hidden_rows_with_num.sort()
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
                        "page": 0,
                        "file": fname,
                        "sheet": sheet_name,
                        "hidden_rows": hidden_rows_with_num[:50],
                    },
                )
            )

        hidden_col_indices: set[int] = set()
        for col_key, cdim in ws_v.column_dimensions.items():
            if not getattr(cdim, "hidden", False):
                continue
            c_min = getattr(cdim, "min", None)
            c_max = getattr(cdim, "max", None)
            if c_min is not None and c_max is not None:
                for ci in range(int(c_min), min(int(c_max), max_c) + 1):
                    hidden_col_indices.add(ci)
            elif isinstance(col_key, str) and col_key.isalpha():
                ci = column_index_from_string(col_key)
                if ci <= max_c:
                    hidden_col_indices.add(ci)

        hidden_cols_with_num: list[str] = []
        for ci in sorted(hidden_col_indices):
            if any(_is_numeric_value(ws_v.cell(r, ci).value) for r in range(1, max_r + 1)):
                hidden_cols_with_num.append(get_column_letter(ci))
        if hidden_cols_with_num:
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
                        "page": 0,
                        "file": fname,
                        "sheet": sheet_name,
                        "hidden_columns": hidden_cols_with_num[:50],
                    },
                )
            )

        return findings

    def _probe_openpyxl_comments(
        self,
        doc: ParsedDoc,
        path: Path,
        sheet_name: str,
        ws_f: Any,
    ) -> list[Finding]:
        findings: list[Finding] = []
        fname = path.name
        max_r = min(ws_f.max_row or 0, 2000)
        max_c = min(ws_f.max_column or 0, 200)
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                comment = ws_f.cell(r, c).comment
                if comment is None:
                    continue
                txt = str(getattr(comment, "text", "") or "").strip()
                if not txt:
                    continue
                coord = f"{get_column_letter(c)}{r}"
                is_manip = bool(_COMMENT_MANIP_RE.search(txt))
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
                            "page": 0,
                            "file": fname,
                            "sheet": sheet_name,
                            "cell": coord,
                            "comment": txt[:240],
                            "manipulation_keyword": is_manip,
                        },
                    )
                )
        return findings

    @staticmethod
    def _extract_raw_replicate_columns(
        path: Path,
        sheet_name: str,
        ws_f: Any,
        ws_v: Any,
    ) -> list[dict[str, Any]]:
        if getattr(ws_v, "sheet_state", "visible") != "visible":
            return []
        max_r = min(ws_v.max_row or 0, 500)
        max_c = min(ws_v.max_column or 0, 100)
        if max_r < 4 or max_c < 1:
            return []

        groups: list[dict[str, Any]] = []
        for c in range(1, max_c + 1):
            header = str(ws_v.cell(1, c).value or "").strip()
            if not header or len(header) < 2 or _SUMMARY_LABEL_RE.fullmatch(header):
                continue
            vals: list[float] = []
            for r in range(2, max_r + 1):
                row_lbl = str(ws_v.cell(r, 1).value or "").strip()
                if c > 1 and _SUMMARY_LABEL_RE.search(row_lbl):
                    break
                vf = ws_f.cell(r, c).value
                vv = ws_v.cell(r, c).value
                if _is_formula(vf) and _AGG_FUNC_RE.search(str(vf)):
                    break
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
                        "sheet": sheet_name,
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
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity="high",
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
                                raw={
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
                                },
                            )
                        )
        return findings
