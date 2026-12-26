"""Pure-stdlib arXiv ``.tex`` and bomb-safe ``.tar.gz`` LaTeX source ingestion.

Expands ``\\input`` / ``\\include`` safely within the source root (with cycle
and depth guards), deterministically expands zero-arg and single-arg
``\\newcommand`` / ``\\renewcommand`` / ``\\providecommand`` macros before
table and equation extraction, detects bold/underline best-highlighted cells,
extracts section hierarchy, LaTeX ``tabular``/``booktabs`` tables with captions
& labels, numbered/display equations with line anchors, ``\\includegraphics``
figure references, and URLs/DOIs without PDF OCR corruption.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import shutil
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manusift_primitives.cas import validate_archive_member_path
from manusift_primitives.path_utils import existing_file_path

from ..contracts import ExtractedTable, ParsedDoc, TextBlock

MAX_ARCHIVE_MEMBERS = 2_000
MAX_MEMBER_BYTES = 20 * 1024 * 1024
MAX_TOTAL_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_EXPANSION_DEPTH = 12
MAX_EXPANDED_CHARS = 5_000_000
MAX_MACRO_PASSES = 6
MAX_MACROS_COLLECTED = 512

_TEX_EXTS: frozenset[str] = frozenset({".tex", ".ltx"})
_TAR_SUFFIXES: tuple[str, ...] = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")

_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")
_SECTION_RE = re.compile(
    r"\\(?P<kind>section|subsection|subsubsection|chapter|paragraph)\*?\s*(?:\[[^\]]*\])?\s*\{",
)
_LABEL_RE = re.compile(r"\\label\s*\{([^}]+)\}")
_INCLUDEGRAPHICS_RE = re.compile(
    r"\\includegraphics(?:\s*\[(?P<opts>[^\]]*)\])?\s*\{(?P<path>[^}]+)\}"
)
_TABLE_ENV_RE = re.compile(
    r"\\begin\{(?P<env>table\*?|sidewaystable\*?|longtable)\}(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_TABULAR_BEGIN_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}")
_FIGURE_ENV_RE = re.compile(
    r"\\begin\{(?P<env>figure\*?|wrapfigure)\}(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_EQ_ENV_RE = re.compile(
    r"\\begin\{(?P<env>equation\*?|align\*?|alignat\*?|flalign\*?|gather\*?|"
    r"eqnarray\*?|multline\*?|displaymath\*?)\}"
    r"(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_DISPLAY_BRACKET_EQ_RE = re.compile(r"\\\[(?P<body>.*?)\\\]", re.DOTALL)
_DISPLAY_DOLLAR_EQ_RE = re.compile(r"\$\$(?P<body>.+?)\$\$", re.DOTALL)
_INLINE_EQ_RE = re.compile(r"(?<!\\)(?<!\$)\$(?!\$)(?P<body>[^$\n]{10,400}?)(?<!\\)(?<!\$)\$(?!\$)")
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(?P<body>.*?)\\end\{abstract\}", re.DOTALL)
_URL_CMD_RE = re.compile(r"\\(?:url|href)\s*\{([^}]+)\}")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'{}\[\])]+", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;}\])\"'<>]+)", re.IGNORECASE)

_BOOKTABS_RULE_RE = re.compile(
    r"\\(?:toprule|midrule|bottomrule|hline|noalign\s*\{[^}]*\}|"
    r"cline\s*\{[^}]*\}|cmidrule(?:\([^)]*\))?\s*\{[^}]*\}|addlinespace(?:\[[^\]]*\])?)"
)

_MACRO_DEF_START_RE = re.compile(r"\\(?P<kind>newcommand|renewcommand|providecommand)\*?\s*")
_BOLD_CELL_RE = re.compile(r"(?:\\(?:textbf|mathbf|bm)\s*\{|\{\s*\\(?:bf|bfseries)\b|\\bfseries\b)")
_UNDERLINE_CELL_RE = re.compile(r"\\(?:underline|ul)\s*\{")


@dataclass(frozen=True)
class _LatexMacro:
    name: str
    num_args: int
    body: str
    default_arg: str | None = None


def _strip_latex_comments(text: str) -> str:
    """Strip unescaped ``%`` comments line-by-line while preserving line numbers."""
    out_lines: list[str] = []
    for line in text.splitlines():
        i = 0
        cut: int | None = None
        while i < len(line):
            ch = line[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "%":
                cut = i
                break
            i += 1
        out_lines.append(line if cut is None else line[:cut])
    return "\n".join(out_lines)


def _extract_brace_arg(text: str, open_brace_idx: int) -> tuple[str, int] | None:
    """Extract balanced ``{...}`` content starting at ``open_brace_idx``."""
    if open_brace_idx >= len(text) or text[open_brace_idx] != "{":
        return None
    depth = 0
    i = open_brace_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : i], i + 1
        i += 1
    return None


def _extract_bracket_arg(text: str, open_bracket_idx: int) -> tuple[str, int] | None:
    """Extract balanced ``[...]`` content starting at ``open_bracket_idx``."""
    if open_bracket_idx >= len(text) or text[open_bracket_idx] != "[":
        return None
    depth = 0
    i = open_bracket_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[open_bracket_idx + 1 : i], i + 1
        i += 1
    return None


def _skip_ws(text: str, idx: int) -> int:
    while idx < len(text) and text[idx] in " \t\r\n":
        idx += 1
    return idx


def _parse_and_strip_macro_defs(tex_source: str) -> tuple[dict[str, _LatexMacro], str]:
    """Collect zero-arg and single-arg ``\\newcommand``/``\\renewcommand`` definitions.

    Replaces parsed definition spans with equivalent newline counts so downstream
    line numbers remain exact and definition headers are never self-expanded.
    """
    macros: dict[str, _LatexMacro] = {}
    out: list[str] = []
    pos = 0
    n = len(tex_source)

    while pos < n:
        m = _MACRO_DEF_START_RE.search(tex_source, pos)
        if m is None:
            out.append(tex_source[pos:])
            break

        out.append(tex_source[pos : m.start()])
        kind = m.group("kind")
        cur = m.end()

        # Parse macro name: either {\name} or \name
        macro_name: str | None = None
        if cur < n and tex_source[cur] == "{":
            brace = _extract_brace_arg(tex_source, cur)
            if brace is not None:
                raw_name, cur = brace
                raw_name = raw_name.strip()
                if re.fullmatch(r"\\[A-Za-z]+", raw_name):
                    macro_name = raw_name[1:]
        elif cur < n and tex_source[cur] == "\\":
            nm_m = re.match(r"\\([A-Za-z]+)", tex_source[cur:])
            if nm_m is not None:
                macro_name = nm_m.group(1)
                cur += len(nm_m.group(0))

        if not macro_name:
            out.append(tex_source[m.start() : m.end()])
            pos = m.end()
            continue

        cur = _skip_ws(tex_source, cur)
        num_args = 0
        default_arg: str | None = None

        # Optional [num_args]
        if cur < n and tex_source[cur] == "[":
            arg_cnt_res = _extract_bracket_arg(tex_source, cur)
            if arg_cnt_res is None:
                out.append(tex_source[m.start() : cur])
                pos = cur
                continue
            cnt_str, cur = arg_cnt_res
            try:
                num_args = int(cnt_str.strip())
            except ValueError:
                out.append(tex_source[m.start() : cur])
                pos = cur
                continue
            cur = _skip_ws(tex_source, cur)

            # Optional [default_arg] for 1-arg macros
            if cur < n and tex_source[cur] == "[":
                def_res = _extract_bracket_arg(tex_source, cur)
                if def_res is not None:
                    default_arg, cur = def_res
                    cur = _skip_ws(tex_source, cur)

        if cur >= n or tex_source[cur] != "{":
            out.append(tex_source[m.start() : cur])
            pos = cur
            continue

        body_res = _extract_brace_arg(tex_source, cur)
        if body_res is None:
            out.append(tex_source[m.start() : cur])
            pos = cur
            continue

        body, end_pos = body_res

        # Only register deterministic zero-arg and single-arg macros (cap total count)
        if num_args in (0, 1) and len(macros) < MAX_MACROS_COLLECTED:
            # Guard against trivial direct self-recursion (\newcommand{\foo}{\foo})
            self_pat = re.compile(rf"\\{re.escape(macro_name)}(?![A-Za-z])")
            if not self_pat.search(body) and (kind != "providecommand" or macro_name not in macros):
                macros[macro_name] = _LatexMacro(
                    name=macro_name,
                    num_args=num_args,
                    body=body,
                    default_arg=default_arg,
                )

        # Preserve exact newline count from the stripped macro definition span
        nl_count = tex_source[m.start() : end_pos].count("\n")
        out.append("\n" * nl_count)
        pos = end_pos

    return macros, "".join(out)


def _expand_macros_once(
    text: str,
    macros: dict[str, _LatexMacro],
    cmd_re: re.Pattern[str],
) -> tuple[str, int]:
    """Perform a single left-to-right macro expansion pass preserving line counts."""
    out: list[str] = []
    pos = 0
    n = len(text)
    replacements = 0

    while pos < n:
        m = cmd_re.search(text, pos)
        if m is None:
            out.append(text[pos:])
            break

        name = m.group(1)
        macro = macros.get(name)
        if macro is None:
            out.append(text[pos : m.end()])
            pos = m.end()
            continue

        # Avoid expanding if preceded by an escaped backslash (\\foo is line break + foo)
        backslashes = 0
        k = m.start() - 1
        while k >= 0 and text[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 1:
            out.append(text[pos : m.end()])
            pos = m.end()
            continue

        out.append(text[pos : m.start()])
        cur = m.end()

        if macro.num_args == 0:
            # Consume optional empty braces {} right after a zero-arg macro (\ours{})
            if cur + 1 < n and text[cur : cur + 2] == "{}":
                cur += 2
            expanded_body = re.sub(r"\r?\n", " ", macro.body)
            out.append(expanded_body)
            replacements += 1
            pos = cur
        else:
            # Single-arg macro: optional [opt] if default_arg else required {arg}
            scan = cur
            while scan < n and text[scan] in " \t":
                scan += 1
            arg_val: str | None = None
            next_pos = cur
            if macro.default_arg is not None:
                if scan < n and text[scan] == "[":
                    br = _extract_bracket_arg(text, scan)
                    if br is not None:
                        arg_val, next_pos = br
                else:
                    arg_val = macro.default_arg
                    next_pos = cur
            elif scan < n and text[scan] == "{":
                br = _extract_brace_arg(text, scan)
                if br is not None:
                    arg_val, next_pos = br

            if arg_val is None:
                out.append(text[m.start() : m.end()])
                pos = m.end()
                continue

            span_newlines = text[m.start() : next_pos].count("\n")
            expanded_body = re.sub(r"\r?\n", " ", macro.body).replace("#1", arg_val)
            if span_newlines:
                expanded_body = expanded_body + ("\n" * span_newlines)
            out.append(expanded_body)
            replacements += 1
            pos = next_pos

    return "".join(out), replacements


def expand_latex_macros(tex_source: str) -> tuple[str, dict[str, Any]]:
    """Deterministically expand zero-arg and single-arg LaTeX macros.

    Returns ``(expanded_source, macro_report)`` with cycle and character-budget guards.
    """
    macros, stripped = _parse_and_strip_macro_defs(tex_source)
    if not macros:
        return tex_source, {"defined": [], "replacements": 0, "passes": 0, "capped": False}

    # Sort longer names first so regex alternation never prefers a prefix
    sorted_names = sorted(macros.keys(), key=lambda s: (-len(s), s))
    cmd_re = re.compile(r"\\(" + "|".join(re.escape(nm) for nm in sorted_names) + r")(?![A-Za-z])")

    cur = stripped
    total_replacements = 0
    passes = 0
    capped = False

    for _ in range(MAX_MACRO_PASSES):
        nxt, count = _expand_macros_once(cur, macros, cmd_re)
        if count == 0:
            break
        passes += 1
        total_replacements += count
        if len(nxt) > MAX_EXPANDED_CHARS:
            cur = nxt[:MAX_EXPANDED_CHARS]
            capped = True
            break
        cur = nxt

    return cur, {
        "defined": sorted(macros.keys()),
        "replacements": total_replacements,
        "passes": passes,
        "capped": capped,
    }


def _extract_command_arg(text: str, cmd_name: str) -> str:
    pat = re.compile(rf"\\{re.escape(cmd_name)}\*?\s*(?:\[[^\]]*\])?\s*\{{")
    m = pat.search(text)
    if not m:
        return ""
    extracted = _extract_brace_arg(text, m.end() - 1)
    return _clean_latex_inline(extracted[0]) if extracted is not None else ""


def _detect_cell_highlight(raw_cell: str) -> str | None:
    """Detect bold / underline best-metric highlighting in a raw LaTeX tabular cell."""
    has_bold = bool(_BOLD_CELL_RE.search(raw_cell))
    has_ul = bool(_UNDERLINE_CELL_RE.search(raw_cell))
    if has_bold and has_ul:
        return "bold_underline"
    if has_bold:
        return "bold"
    if has_ul:
        return "underline"
    return None


def _replace_command_with_arg(text: str, name: str, nargs: int, keep_idx: int | None) -> str:
    """Replace ``\\name{a}{b}...`` with argument ``keep_idx`` (or a space to drop)."""
    out = text
    for _ in range(16):
        m = re.search(rf"\\{re.escape(name)}\*?\s*[\[\(]?\s*\{{", out)
        if m is None:
            return out
        cur = m.end() - 1
        args: list[str] = []
        ok = True
        for _arg in range(nargs):
            cur = _skip_ws(out, cur)
            if cur >= len(out) or out[cur] != "{":
                ok = False
                break
            res = _extract_brace_arg(out, cur)
            if res is None:
                ok = False
                break
            args.append(res[0])
            cur = res[1]
        if not ok or len(args) != nargs:
            return out
        replacement = args[keep_idx] if keep_idx is not None else " "
        out = f"{out[: m.start()]}{replacement}{out[cur:]}"
    return out


def _clean_latex_inline(raw: str) -> str:
    """Convert common inline LaTeX markup to plain UTF-8 text for downstream diffing."""
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace(r"\%", "%").replace(r"\_", "_").replace(r"\&", "&").replace(r"\#", "#")
    # Escaped literal braces (``\{16,32\}``) become plain braces that are
    # removed below; without this they leak a stray ``\`` into table cells.
    s = s.replace(r"\{", "{").replace(r"\}", "}")
    # Balanced-argument structural commands first (nested braces in args such
    # as ``\multirow{2}{*}{\vspace{-2mm}Model}`` defeat ``[^{}]*`` regexes).
    s = _replace_command_with_arg(s, "multicolumn", 3, 2)
    s = _replace_command_with_arg(s, "multirow", 3, 2)
    s = _replace_command_with_arg(s, "tabincell", 2, 1)
    s = _replace_command_with_arg(s, "makecell", 1, 0)
    for _drop_name, _drop_nargs in (
        ("rule", 2),
        ("vspace", 1),
        ("hspace", 1),
        ("color", 1),
        ("label", 1),
    ):
        s = _replace_command_with_arg(s, _drop_name, _drop_nargs, None)
    s = s.replace(r"\\", " ")
    s = re.sub(r"\\pm\b", "±", s)
    s = re.sub(r"\\times\b", "×", s)
    s = re.sub(r"\\leq\b|\\le\b", "<=", s)
    s = re.sub(r"\\geq\b|\\ge\b", ">=", s)
    s = re.sub(r"\\approx\b", "~", s)
    s = re.sub(r"\\sim\b", "~", s)
    s = re.sub(r"\\(?:quad|qquad|,|;|!)\b", " ", s)
    s = s.replace("~", " ")

    # Strip old-style font switches like {\bf 88.5} or {\bfseries 88.5}
    s = re.sub(r"\\(?:bf|bfseries|it|itshape|rm|sc|tt)\b\s*", "", s)

    # Unwrap simple text-formatting commands (balanced multirow/multicolumn
    # and dropped-arg commands were already handled above).
    for _ in range(4):
        prev = s
        s = re.sub(
            r"\\(?:textbf|textit|emph|mathrm|mathbf|bm|mathit|text|texttt|ct|underline|ul|hl|color\{[^}]*\})\s*\{([^{}]*)\}",
            r"\1",
            s,
        )
        if s == prev:
            break

    s = s.replace("$", "")
    s = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", "", s)
    s = s.replace("{", "").replace("}", "").replace("\\", " ")
    # Normalize ``87.1±.0`` -> ``87.1±0.0`` so numeric TargetTableCell parsing
    # accepts the cell without changing its mathematical value.
    s = re.sub(r"(±|\+/-|\+-|\+)\s*\.(\d)", r"\g<1>0.\g<2>", s)
    s = re.sub(r"\s+", " ", s).strip(" .;,\\")
    return s


def _split_unescaped(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    brace_depth = 0
    i = 0
    sep_len = len(sep)
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            if sep == r"\\" and text[i : i + 2] == r"\\" and brace_depth == 0:
                parts.append("".join(buf))
                buf = []
                i += 2
                # Skip optional row height adjustment like \\[2pt]
                while i < len(text) and text[i] in " \t":
                    i += 1
                if i < len(text) and text[i] == "[":
                    end_br = text.find("]", i)
                    if end_br != -1:
                        i = end_br + 1
                continue
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        if sep != r"\\" and brace_depth == 0 and text[i : i + sep_len] == sep:
            parts.append("".join(buf))
            buf = []
            i += sep_len
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _iter_tabular_envs(text: str) -> list[dict[str, Any]]:
    """Scan tabular-like environments, skipping balanced width/spec arguments.

    Column specs routinely contain nested braces (``x{42}``, ``p{1.6cm}``,
    ``@{\\extracolsep{\\fill}}``, ``!{\\color{lightgray}\\vline}``), which a
    ``\\{[^}]*\\}`` regex truncates mid-spec and leaks into the first row.
    ``tabular``/``longtable`` take one braced spec argument;
    ``tabular*``/``tabularx``/``tabulary`` take ``{width}{spec}`` (with an
    optional ``[pos]`` bracket before/between them).  Nested occurrences of
    the same environment are depth-matched.
    """
    results: list[dict[str, Any]] = []
    pos = 0
    n = len(text)
    while True:
        m = _TABULAR_BEGIN_RE.search(text, pos)
        if m is None:
            break
        env = m.group(1)
        cur = m.end()
        brace_needed = 2 if env in ("tabular*", "tabularx", "tabulary") else 1
        braces = 0
        brackets = 0
        for _ in range(6):
            cur = _skip_ws(text, cur)
            if cur < n and text[cur] == "[" and brackets < 1 and braces < brace_needed:
                br = _extract_bracket_arg(text, cur)
                if br is None:
                    break
                cur = br[1]
                brackets += 1
                continue
            if cur < n and text[cur] == "{" and braces < brace_needed:
                br = _extract_brace_arg(text, cur)
                if br is None:
                    break
                cur = br[1]
                braces += 1
                continue
            break
        body_start = cur
        token_re = re.compile(rf"\\(?:begin|end)\{{{re.escape(env)}\}}")
        depth = 1
        body_end = -1
        end_end = -1
        for tm in token_re.finditer(text, body_start):
            if tm.group(0).startswith(r"\begin"):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    body_end = tm.start()
                    end_end = tm.end()
                    break
        if body_end == -1:
            pos = m.end()
            continue
        results.append(
            {
                "env": env,
                "start": m.start(),
                "end": end_end,
                "body": text[body_start:body_end],
                "body_start": body_start,
            }
        )
        pos = end_end
    return results


def _parse_tabular_body(
    body: str,
) -> tuple[list[str], list[list[str]], list[dict[str, Any]]] | None:
    cleaned_body = _BOOKTABS_RULE_RE.sub("", body)
    raw_rows = _split_unescaped(cleaned_body, r"\\")
    parsed_rows: list[list[str]] = []
    raw_cell_rows: list[list[str]] = []
    for raw_row in raw_rows:
        stripped = raw_row.strip()
        if not stripped:
            continue
        raw_cells = _split_unescaped(stripped, "&")
        cells = [_clean_latex_inline(c) for c in raw_cells]
        if any(c for c in cells):
            parsed_rows.append(cells)
            raw_cell_rows.append([c.strip() for c in raw_cells])
    if len(parsed_rows) < 2:
        return None
    ncols = max(len(r) for r in parsed_rows)
    norm_rows = [(r + [""] * ncols)[:ncols] for r in parsed_rows]
    norm_raw = [(r + [""] * ncols)[:ncols] for r in raw_cell_rows]
    headers = norm_rows[0]
    data_rows = norm_rows[1:]
    data_raw = norm_raw[1:]
    if not any(h for h in headers):
        headers = [f"col_{i + 1}" for i in range(ncols)]

    highlighted: list[dict[str, Any]] = []
    for r_idx, (raw_r, clean_r) in enumerate(zip(data_raw, data_rows, strict=True)):
        for c_idx, (raw_c, clean_c) in enumerate(zip(raw_r, clean_r, strict=True)):
            style = _detect_cell_highlight(raw_c)
            if style is not None and clean_c:
                highlighted.append(
                    {
                        "row_idx": r_idx,
                        "col_idx": c_idx,
                        "style": style,
                        "text": clean_c,
                        "raw": raw_c[:160],
                    }
                )
    return headers, data_rows, highlighted


def _line_number_at(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def _is_tar_archive(path: Path) -> bool:
    low = path.name.lower()
    return any(low.endswith(sfx) for sfx in _TAR_SUFFIXES)


def _read_archive_tex_files(archive_path: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """Safely load text files from a ``.tar.gz`` / ``.tar`` / ``.zip`` into an in-memory map."""
    files: dict[str, str] = {}
    trunc: dict[str, Any] = {}
    total_bytes = 0

    if archive_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = sorted(zf.infolist(), key=lambda x: x.filename)
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(
                    f"Archive bomb rejected: {len(infos)} members exceeds {MAX_ARCHIVE_MEMBERS}"
                )
            for info in infos:
                if info.is_dir():
                    continue
                rel = validate_archive_member_path(info.filename)
                if info.file_size > MAX_MEMBER_BYTES:
                    raise ValueError(
                        f"Archive member too large ({info.file_size} > {MAX_MEMBER_BYTES}): {rel}"
                    )
                total_bytes += info.file_size
                if total_bytes > MAX_TOTAL_ARCHIVE_BYTES:
                    raise ValueError("Archive bomb rejected: total uncompressed bytes exceeded")
                if rel.suffix.lower() in _TEX_EXTS or rel.suffix.lower() in (
                    ".bbl",
                    ".sty",
                    ".cls",
                ):
                    raw = zf.read(info)
                    if len(raw) > MAX_MEMBER_BYTES:
                        raise ValueError(f"Archive member exceeded byte cap on read: {rel}")
                    files[rel.as_posix()] = raw.decode("utf-8", errors="replace")
        return files, trunc

    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise ValueError(
                f"Archive bomb rejected: {len(members)} members exceeds {MAX_ARCHIVE_MEMBERS}"
            )
        for member in sorted(members, key=lambda m: m.name):
            if member.isdir():
                continue
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise ValueError(
                    f"Unsafe tar member (symlink/hardlink/device) rejected: {member.name!r}"
                )
            rel = validate_archive_member_path(member.name)
            if member.size > MAX_MEMBER_BYTES:
                raise ValueError(
                    f"Archive member too large ({member.size} > {MAX_MEMBER_BYTES}): {rel}"
                )
            total_bytes += member.size
            if total_bytes > MAX_TOTAL_ARCHIVE_BYTES:
                raise ValueError("Archive bomb rejected: total uncompressed bytes exceeded")
            if rel.suffix.lower() in _TEX_EXTS or rel.suffix.lower() in (".bbl", ".sty", ".cls"):
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read(MAX_MEMBER_BYTES + 1)
                if len(raw) > MAX_MEMBER_BYTES:
                    raise ValueError(f"Archive member exceeded byte cap on read: {rel}")
                files[rel.as_posix()] = raw.decode("utf-8", errors="replace")
    return files, trunc


def _pick_main_tex(files: dict[str, str]) -> str | None:
    tex_keys = sorted(k for k in files if Path(k).suffix.lower() in _TEX_EXTS)
    if not tex_keys:
        return None
    if len(tex_keys) == 1:
        return tex_keys[0]

    def _rank(key: str) -> tuple[int, int, int, str]:
        content = files[key]
        has_doc = 0 if (r"\documentclass" in content and r"\begin{document}" in content) else 1
        stem = Path(key).stem.lower()
        preferred = 0 if stem in ("main", "paper", "ms", "manuscript", "article") else 1
        depth = key.count("/")
        return (has_doc, preferred, depth, key)

    return min(tex_keys, key=_rank)


def _resolve_tex_include(
    ref_raw: str,
    current_rel: str,
    *,
    virtual_files: dict[str, str] | None,
    root_dir: Path | None,
) -> tuple[str, str] | None:
    """Resolve ``\\input`` / ``\\include`` safely within the archive or root directory."""
    cleaned = ref_raw.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or "\x00" in cleaned:
        return None
    base_dir = posixpath.dirname(current_rel)
    candidates = [cleaned]
    if not cleaned.lower().endswith(".tex"):
        candidates.append(f"{cleaned}.tex")

    for cand in candidates:
        joined = (
            posixpath.normpath(posixpath.join(base_dir, cand))
            if base_dir
            else posixpath.normpath(cand)
        )
        for trial in (joined, posixpath.normpath(cand)):
            try:
                safe_rel = validate_archive_member_path(trial).as_posix()
            except ValueError:
                continue
            if virtual_files is not None:
                if safe_rel in virtual_files:
                    return safe_rel, virtual_files[safe_rel]
            elif root_dir is not None:
                full = (root_dir / Path(safe_rel)).resolve()
                try:
                    full.relative_to(root_dir.resolve())
                except ValueError:
                    continue
                valid_file = existing_file_path(full)
                if valid_file is not None:
                    return safe_rel, valid_file.read_text(encoding="utf-8", errors="replace")
    return None


def _expand_tex_source(
    main_rel: str,
    main_source: str,
    *,
    virtual_files: dict[str, str] | None = None,
    root_dir: Path | None = None,
) -> tuple[str, list[str], dict[str, Any]]:
    expanded_files: list[str] = [main_rel]
    trunc: dict[str, Any] = {}

    def _recurse(rel: str, src: str, stack: frozenset[str], depth: int) -> str:
        stripped = _strip_latex_comments(src)
        if depth >= MAX_EXPANSION_DEPTH:
            trunc["latex_include_depth_capped"] = True
            return stripped

        def _repl(m: re.Match[str]) -> str:
            resolved = _resolve_tex_include(
                m.group(1),
                rel,
                virtual_files=virtual_files,
                root_dir=root_dir,
            )
            if resolved is None:
                return m.group(0)
            child_rel, child_src = resolved
            if child_rel in stack:
                return ""
            if child_rel not in expanded_files:
                expanded_files.append(child_rel)
            return _recurse(child_rel, child_src, stack | {child_rel}, depth + 1)

        return _INPUT_RE.sub(_repl, stripped)

    expanded = _recurse(main_rel, main_source, frozenset({main_rel}), 0)
    if len(expanded) > MAX_EXPANDED_CHARS:
        expanded = expanded[:MAX_EXPANDED_CHARS]
        trunc["truncated"] = True
    return expanded, expanded_files, trunc


def _try_latexml_enhance(tex_path: Path, *, timeout_s: int = 15) -> dict[str, Any]:
    """Optional ``latexml`` CLI enhancement hook; never fails if binary is absent."""
    latexml_bin = shutil.which("latexml")
    if not latexml_bin:
        return {"available": False, "used": False, "binary": None}
    if tex_path.suffix.lower() not in _TEX_EXTS:
        return {"available": True, "used": False, "binary": latexml_bin, "reason": "archive_input"}
    try:
        proc = subprocess.run(
            [latexml_bin, "--nocomments", "--quiet", "--dest=-", str(tex_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return {
                "available": True,
                "used": True,
                "binary": latexml_bin,
                "xml_bytes": len(proc.stdout.encode("utf-8")),
            }
        return {
            "available": True,
            "used": False,
            "binary": latexml_bin,
            "exit_code": proc.returncode,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "available": True,
            "used": False,
            "binary": latexml_bin,
            "error": f"{type(exc).__name__}: {exc}",
        }


_MULTILINE_EQ_ENVS: frozenset[str] = frozenset(
    {"align", "align*", "eqnarray", "eqnarray*", "gather", "gather*", "multline", "multline*"}
)


def _split_top_level_lines(body: str) -> list[tuple[int, str]]:
    """Split an align-like body on top-level ``\\\\`` rows, keeping offsets."""
    parts: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    depth = 0
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            if body[i : i + 2] == r"\\" and depth == 0:
                parts.append((start, "".join(buf)))
                buf = []
                i += 2
                while i < n and body[i] in " \t":
                    i += 1
                if i < n and body[i] == "[":
                    end_br = body.find("]", i)
                    if end_br != -1:
                        i = end_br + 1
                start = i
                continue
            buf.append(body[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        buf.append(ch)
        i += 1
    parts.append((start, "".join(buf)))
    return parts


def _clean_equation_line(raw: str) -> tuple[str, str]:
    """Return ``(raw_line, clean_line)`` for one displayed equation row."""
    line = raw.strip()
    clean = _LABEL_RE.sub("", line)
    clean = re.sub(r"\\(?:tag|eqref)\s*\{[^}]*\}", "", clean)
    clean = re.sub(r"\\(?:nonumber|notag)\b", "", clean)
    clean = re.sub(
        r"\\(?:begin|end)\{(?:split|aligned|gathered|alignedat|multlined)\*?\}", " ", clean
    )
    clean = re.sub(
        r"^\\(?:text|mathrm|textbf|textit)\s*\{\s*(?:where|for|such\s+that)\s*\}\s*[~ ]*",
        "",
        clean.strip(),
        flags=re.IGNORECASE,
    )
    clean = clean.strip().rstrip("\\").strip()
    # Alignment markers: ``&=`` -> ``=``; ``&&`` side conditions and later
    # ``&`` columns terminate the primary equation of this row.
    clean = re.sub(r"(?<!&)&(?!&)\s*=", "=", clean)
    amp = clean.find("&&")
    if amp != -1:
        clean = clean[:amp]
    clean = re.sub(r"(?<!&)&(?!&)", " ", clean)
    return re.sub(r"\s+", " ", line).strip(), re.sub(r"\s+", " ", clean).strip()


def extract_latex_structure(
    tex_source: str,
    *,
    source_path: str = "",
) -> dict[str, Any]:
    """Extract sections, tables, equations, figures, URLs, and DOIs from expanded LaTeX."""
    expanded_source, macro_report = expand_latex_macros(tex_source)

    title = _extract_command_arg(expanded_source, "title")
    abs_m = _ABSTRACT_RE.search(expanded_source)
    abstract = _clean_latex_inline(abs_m.group("body")) if abs_m else ""

    sections: list[dict[str, Any]] = []
    for m in _SECTION_RE.finditer(expanded_source):
        extracted = _extract_brace_arg(expanded_source, m.end() - 1)
        if extracted is None:
            continue
        sec_title, end_pos = extracted
        after = expanded_source[end_pos : end_pos + 120]
        lbl_m = _LABEL_RE.search(after)
        sections.append(
            {
                "level": m.group("kind"),
                "title": _clean_latex_inline(sec_title),
                "label": lbl_m.group(1).strip() if lbl_m else "",
                "line": _line_number_at(expanded_source, m.start()),
            }
        )

    tables: list[ExtractedTable] = []
    tables_meta: list[dict[str, Any]] = []
    covered_table_spans: list[tuple[int, int]] = []
    t_counter = 0

    for env_m in _TABLE_ENV_RE.finditer(expanded_source):
        covered_table_spans.append(env_m.span())
        env_body = env_m.group("body")
        caption = _extract_command_arg(env_body, "caption")
        lbl_m = _LABEL_RE.search(env_body)
        label = lbl_m.group(1).strip() if lbl_m else ""
        line_no = _line_number_at(expanded_source, env_m.start())
        tab_matches = _iter_tabular_envs(env_body)
        bodies = (
            [str(tm["body"]) for tm in tab_matches]
            if tab_matches
            else ([env_body] if env_m.group("env") == "longtable" else [])
        )
        for tb in bodies:
            parsed = _parse_tabular_body(tb)
            if parsed is None:
                continue
            headers, rows, highlighted = parsed
            tid_seed = f"{source_path}|latex|{t_counter}|{label}"
            tid = f"latex-t{t_counter}-{hashlib.sha1(tid_seed.encode('utf-8')).hexdigest()[:8]}"
            tables.append(
                ExtractedTable(
                    table_id=tid,
                    source_kind="latex",
                    source_path=source_path,
                    sheet_name=label or f"Table {t_counter + 1}",
                    source_index=t_counter,
                    headers=headers,
                    rows=rows,
                    fig_name=label or caption[:80] or f"Table {t_counter + 1}",
                    highlighted_cells=highlighted,
                    row_source_numbers=list(range(line_no, line_no + len(rows))),
                )
            )
            tables_meta.append(
                {
                    "table_id": tid,
                    "label": label,
                    "caption": caption,
                    "line": line_no,
                    "highlighted_count": len(highlighted),
                }
            )
            t_counter += 1

    # Also catch standalone tabular environments outside \begin{table}
    for tm in _iter_tabular_envs(expanded_source):
        if any(s <= int(tm["start"]) and int(tm["end"]) <= e for s, e in covered_table_spans):
            continue
        parsed = _parse_tabular_body(str(tm["body"]))
        if parsed is None:
            continue
        headers, rows, highlighted = parsed
        line_no = _line_number_at(expanded_source, int(tm["start"]))
        tid_seed = f"{source_path}|latex_tab|{t_counter}"
        tid = f"latex-t{t_counter}-{hashlib.sha1(tid_seed.encode('utf-8')).hexdigest()[:8]}"
        tables.append(
            ExtractedTable(
                table_id=tid,
                source_kind="latex",
                source_path=source_path,
                sheet_name=f"Table {t_counter + 1}",
                source_index=t_counter,
                headers=headers,
                rows=rows,
                fig_name=f"Table {t_counter + 1}",
                highlighted_cells=highlighted,
                row_source_numbers=list(range(line_no, line_no + len(rows))),
            )
        )
        tables_meta.append(
            {
                "table_id": tid,
                "label": "",
                "caption": "",
                "line": line_no,
                "highlighted_count": len(highlighted),
            }
        )
        t_counter += 1

    covered_fig_spans: list[tuple[int, int]] = [
        fm.span() for fm in _FIGURE_ENV_RE.finditer(expanded_source)
    ]
    equations: list[dict[str, Any]] = []

    def _add_eq(
        env_name: str,
        numbered: bool,
        label: str,
        line_no: int,
        raw_line: str,
        clean_line: str,
    ) -> None:
        if not clean_line or len(re.sub(r"[\s&\\]", "", clean_line)) < 3:
            return
        equations.append(
            {
                "env": env_name,
                "numbered": numbered,
                "label": label,
                "raw_latex": raw_line[:500],
                "clean_latex": clean_line[:500],
                "latex": clean_line[:500],
                "line": line_no,
            }
        )

    covered_eq_spans: list[tuple[int, int]] = []
    for eq_m in _EQ_ENV_RE.finditer(expanded_source):
        covered_eq_spans.append(eq_m.span())
        env_name = eq_m.group("env")
        body = eq_m.group("body")
        lbl_m = _LABEL_RE.search(body)
        label = lbl_m.group(1).strip() if lbl_m else ""
        numbered = not env_name.endswith("*")
        if env_name in _MULTILINE_EQ_ENVS:
            # Multi-line align/eqnarray/gather/multline blocks contain one
            # independent equation per ``\\`` row; splitting them both boosts
            # recall and makes each record parseable by SymPy.
            for offset, line_body in _split_top_level_lines(body):
                raw_line, clean_line = _clean_equation_line(line_body)
                _add_eq(
                    env_name,
                    numbered,
                    label,
                    _line_number_at(expanded_source, eq_m.start() + offset),
                    raw_line,
                    clean_line,
                )
        else:
            raw_line, clean_line = _clean_equation_line(body)
            _add_eq(
                env_name,
                numbered,
                label,
                _line_number_at(expanded_source, eq_m.start()),
                raw_line,
                clean_line,
            )
    for pat, env_name in (
        (_DISPLAY_BRACKET_EQ_RE, "display_bracket"),
        (_DISPLAY_DOLLAR_EQ_RE, "display_dollar"),
    ):
        for eq_m in pat.finditer(expanded_source):
            covered_eq_spans.append(eq_m.span())
            body = eq_m.group("body")
            lbl_m = _LABEL_RE.search(body)
            label = lbl_m.group(1).strip() if lbl_m else ""
            for offset, line_body in _split_top_level_lines(body):
                raw_line, clean_line = _clean_equation_line(line_body)
                _add_eq(
                    env_name,
                    False,
                    label,
                    _line_number_at(expanded_source, eq_m.start() + offset),
                    raw_line,
                    clean_line,
                )

    # Inline math assigning a value or defining a relation is also a genuine
    # paper equation (e.g. ``$\mathbf{z} = (z_1, ..., z_n)$``); skip matches
    # inside tables, figures, or display equation spans so math is never
    # double-counted.
    covered_math_spans = covered_table_spans + covered_fig_spans + covered_eq_spans
    for eq_m in _INLINE_EQ_RE.finditer(expanded_source):
        if any(s <= eq_m.start() and eq_m.end() <= e for s, e in covered_math_spans):
            continue
        body = eq_m.group("body").strip()
        if "=" not in body or body.startswith("=") or r"\label" in body or "$$" in body:
            continue
        raw_line, clean_line = _clean_equation_line(body)
        _add_eq(
            "inline_math",
            False,
            "",
            _line_number_at(expanded_source, eq_m.start()),
            raw_line,
            clean_line,
        )
    equations.sort(key=lambda e: int(e["line"]))

    figures: list[dict[str, Any]] = []
    for fm in _FIGURE_ENV_RE.finditer(expanded_source):
        body = fm.group("body")
        caption = _extract_command_arg(body, "caption")
        lbl_m = _LABEL_RE.search(body)
        label = lbl_m.group(1).strip() if lbl_m else ""
        for gm in _INCLUDEGRAPHICS_RE.finditer(body):
            figures.append(
                {
                    "path": gm.group("path").strip(),
                    "options": (gm.group("opts") or "").strip(),
                    "caption": caption,
                    "label": label,
                    "line": _line_number_at(expanded_source, fm.start() + gm.start()),
                }
            )
    for gm in _INCLUDEGRAPHICS_RE.finditer(expanded_source):
        if any(s <= gm.start() and gm.end() <= e for s, e in covered_fig_spans):
            continue
        figures.append(
            {
                "path": gm.group("path").strip(),
                "options": (gm.group("opts") or "").strip(),
                "caption": "",
                "label": "",
                "line": _line_number_at(expanded_source, gm.start()),
            }
        )

    urls: list[str] = []
    seen_urls: set[str] = set()
    for pat in (_URL_CMD_RE, _BARE_URL_RE):
        for m in pat.finditer(expanded_source):
            u = m.group(1 if pat is _URL_CMD_RE else 0).strip().rstrip(".,;:)]}")
            if u.startswith(("http://", "https://")) and u not in seen_urls:
                seen_urls.add(u)
                urls.append(u)

    dois: list[str] = []
    seen_dois: set[str] = set()
    for m in _DOI_RE.finditer(expanded_source):
        d = m.group(1).rstrip(".,;:)]}")
        low = d.lower()
        if low not in seen_dois:
            seen_dois.add(low)
            dois.append(d)

    return {
        "title": title,
        "abstract": abstract,
        "sections": sections,
        "tables": tables,
        "tables_meta": tables_meta,
        "equations": equations,
        "figures": figures,
        "urls": urls,
        "dois": dois,
        "macros": macro_report,
        "expanded_source": expanded_source,
    }


def _tex_to_text_blocks(tex_source: str) -> list[TextBlock]:
    """Turn expanded LaTeX body into clean paragraph-level :class:`TextBlock`s."""
    doc_start = tex_source.find(r"\begin{document}")
    body = tex_source[doc_start + len(r"\begin{document}") :] if doc_start != -1 else tex_source
    doc_end = body.find(r"\end{document}")
    if doc_end != -1:
        body = body[:doc_end]

    blocks: list[TextBlock] = []
    paragraphs = re.split(r"\n\s*\n+", body)
    for idx, para in enumerate(paragraphs):
        cleaned = _clean_latex_inline(para)
        if cleaned:
            blocks.append(
                TextBlock(page=0, bbox=(0.0, float(idx), 0.0, float(idx + 1)), text=cleaned)
            )
    if not blocks and tex_source.strip():
        blocks.append(
            TextBlock(page=0, bbox=(0.0, 0.0, 0.0, 1.0), text=_clean_latex_inline(tex_source))
        )
    return blocks


def parse_latex(latex_path: str | Path, trace_id: str) -> ParsedDoc:
    """Ingest a ``.tex`` file or bomb-safe arXiv ``.tar.gz``/``.zip`` source bundle."""
    resolved = existing_file_path(latex_path)
    if resolved is None:
        raise FileNotFoundError(str(latex_path))

    trunc_info: dict[str, Any] = {}
    if _is_tar_archive(resolved) or resolved.suffix.lower() == ".zip":
        virtual_files, archive_trunc = _read_archive_tex_files(resolved)
        trunc_info.update(archive_trunc)
        main_rel = _pick_main_tex(virtual_files)
        if main_rel is None:
            raise ValueError(f"No .tex source file found inside archive: {resolved.name}")
        expanded, expanded_files, exp_trunc = _expand_tex_source(
            main_rel,
            virtual_files[main_rel],
            virtual_files=virtual_files,
        )
        trunc_info.update(exp_trunc)
    else:
        main_rel = resolved.name
        raw_src = resolved.read_text(encoding="utf-8", errors="replace")
        expanded, expanded_files, exp_trunc = _expand_tex_source(
            main_rel,
            raw_src,
            root_dir=resolved.parent,
        )
        trunc_info.update(exp_trunc)

    struct = extract_latex_structure(expanded, source_path=str(resolved))
    if struct["macros"].get("capped"):
        trunc_info["truncated"] = True
    latexml_info = _try_latexml_enhance(resolved)
    text_blocks = _tex_to_text_blocks(struct["expanded_source"])
    metadata: dict[str, Any] = {
        "source_kind": "latex",
        "parser_tier": "latex_native",
        "latexml": latexml_info,
        "title": struct["title"],
        "abstract": struct["abstract"],
        "main_tex": main_rel,
        "expanded_files": expanded_files,
        "macros": struct["macros"],
        "sections": struct["sections"],
        "tables_meta": struct["tables_meta"],
        "equations": struct["equations"],
        "figures": struct["figures"],
        "urls": struct["urls"],
        "dois": struct["dois"],
        "truncation_info": trunc_info,
    }
    return ParsedDoc(
        trace_id=trace_id,
        source_path=str(resolved),
        text_blocks=text_blocks,
        images=[],
        metadata=metadata,
        tables=struct["tables"],
    )


__all__ = [
    "expand_latex_macros",
    "extract_latex_structure",
    "parse_latex",
]
