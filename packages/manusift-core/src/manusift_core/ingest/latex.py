"""Pure-stdlib arXiv ``.tex`` and bomb-safe ``.tar.gz`` LaTeX source ingestion.

Expands ``\\input`` / ``\\include`` safely within the source root (with cycle
and depth guards), extracts section hierarchy, LaTeX ``tabular`` tables with
captions & labels, display equations, ``\\includegraphics`` figure references,
and URLs/DOIs without PDF OCR corruption.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import tarfile
import zipfile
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
_TABULAR_ENV_RE = re.compile(
    r"\\begin\{(?P<env>tabular\*?|tabularx|tabulary|longtable)\}"
    r"(?:\s*\{[^}]*\})?(?:\s*\[[^\]]*\])?(?:\s*\{[^}]*\})?"
    r"(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_FIGURE_ENV_RE = re.compile(
    r"\\begin\{(?P<env>figure\*?|wrapfigure)\}(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_EQ_ENV_RE = re.compile(
    r"\\begin\{(?P<env>equation\*?|align\*?|gather\*?|eqnarray\*?|multline\*?)\}"
    r"(?P<body>.*?)\\end\{(?P=env)\}",
    re.DOTALL,
)
_DISPLAY_BRACKET_EQ_RE = re.compile(r"\\\[(?P<body>.*?)\\\]", re.DOTALL)
_DISPLAY_DOLLAR_EQ_RE = re.compile(r"\$\$(?P<body>.+?)\$\$", re.DOTALL)
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(?P<body>.*?)\\end\{abstract\}", re.DOTALL)
_URL_CMD_RE = re.compile(r"\\(?:url|href)\s*\{([^}]+)\}")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'{}\[\])]+", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;}\])\"'<>]+)", re.IGNORECASE)

_BOOKTABS_RULE_RE = re.compile(
    r"\\(?:toprule|midrule|bottomrule|hline|noalign\s*\{[^}]*\}|"
    r"cline\s*\{[^}]*\}|cmidrule(?:\([^)]*\))?\s*\{[^}]*\}|addlinespace(?:\[[^\]]*\])?)"
)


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


def _extract_command_arg(text: str, cmd_name: str) -> str:
    pat = re.compile(rf"\\{re.escape(cmd_name)}\*?\s*(?:\[[^\]]*\])?\s*\{{")
    m = pat.search(text)
    if not m:
        return ""
    extracted = _extract_brace_arg(text, m.end() - 1)
    return _clean_latex_inline(extracted[0]) if extracted is not None else ""


def _clean_latex_inline(raw: str) -> str:
    """Convert common inline LaTeX markup to plain UTF-8 text for downstream diffing."""
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace(r"\%", "%").replace(r"\_", "_").replace(r"\&", "&").replace(r"\#", "#")
    s = re.sub(r"\\pm\b", "±", s)
    s = re.sub(r"\\times\b", "×", s)
    s = re.sub(r"\\leq\b|\\le\b", "<=", s)
    s = re.sub(r"\\geq\b|\\ge\b", ">=", s)
    s = re.sub(r"\\approx\b", "~", s)
    s = re.sub(r"\\sim\b", "~", s)
    s = re.sub(r"\\(?:quad|qquad|,|;|!)\b", " ", s)
    s = s.replace("~", " ")

    # Unwrap \multicolumn{N}{align}{content} and \multirow{N}{w}{content}
    for _ in range(4):
        prev = s
        s = re.sub(
            r"\\multicolumn\s*\{[^}]*\}\s*\{[^}]*\}\s*\{([^{}]*)\}",
            r"\1",
            s,
        )
        s = re.sub(
            r"\\multirow\s*\{[^}]*\}\s*\{[^}]*\}\s*\{([^{}]*)\}",
            r"\1",
            s,
        )
        s = re.sub(
            r"\\(?:textbf|textit|emph|mathrm|mathbf|mathit|text|texttt|underline|hl|color\{[^}]*\})\s*\{([^{}]*)\}",
            r"\1",
            s,
        )
        if s == prev:
            break

    s = s.replace("$", "")
    s = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", "", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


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


def _parse_tabular_body(body: str) -> tuple[list[str], list[list[str]]] | None:
    cleaned_body = _BOOKTABS_RULE_RE.sub("", body)
    raw_rows = _split_unescaped(cleaned_body, r"\\")
    parsed_rows: list[list[str]] = []
    for raw_row in raw_rows:
        stripped = raw_row.strip()
        if not stripped:
            continue
        cells = [_clean_latex_inline(c) for c in _split_unescaped(stripped, "&")]
        if any(c for c in cells):
            parsed_rows.append(cells)
    if len(parsed_rows) < 2:
        return None
    ncols = max(len(r) for r in parsed_rows)
    norm_rows = [(r + [""] * ncols)[:ncols] for r in parsed_rows]
    headers = norm_rows[0]
    data_rows = norm_rows[1:]
    if not any(h for h in headers):
        headers = [f"col_{i + 1}" for i in range(ncols)]
    return headers, data_rows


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


def extract_latex_structure(
    tex_source: str,
    *,
    source_path: str = "",
) -> dict[str, Any]:
    """Extract sections, tables, equations, figures, URLs, and DOIs from expanded LaTeX."""
    title = _extract_command_arg(tex_source, "title")
    abs_m = _ABSTRACT_RE.search(tex_source)
    abstract = _clean_latex_inline(abs_m.group("body")) if abs_m else ""

    sections: list[dict[str, Any]] = []
    for m in _SECTION_RE.finditer(tex_source):
        extracted = _extract_brace_arg(tex_source, m.end() - 1)
        if extracted is None:
            continue
        sec_title, end_pos = extracted
        after = tex_source[end_pos : end_pos + 120]
        lbl_m = _LABEL_RE.search(after)
        sections.append(
            {
                "level": m.group("kind"),
                "title": _clean_latex_inline(sec_title),
                "label": lbl_m.group(1).strip() if lbl_m else "",
                "line": _line_number_at(tex_source, m.start()),
            }
        )

    tables: list[ExtractedTable] = []
    covered_table_spans: list[tuple[int, int]] = []
    t_counter = 0

    for env_m in _TABLE_ENV_RE.finditer(tex_source):
        covered_table_spans.append(env_m.span())
        env_body = env_m.group("body")
        caption = _extract_command_arg(env_body, "caption")
        lbl_m = _LABEL_RE.search(env_body)
        label = lbl_m.group(1).strip() if lbl_m else ""
        line_no = _line_number_at(tex_source, env_m.start())
        tab_matches = list(_TABULAR_ENV_RE.finditer(env_body))
        bodies = (
            [tm.group("body") for tm in tab_matches]
            if tab_matches
            else ([env_body] if env_m.group("env") == "longtable" else [])
        )
        for tb in bodies:
            parsed = _parse_tabular_body(tb)
            if parsed is None:
                continue
            headers, rows = parsed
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
                    row_source_numbers=list(range(line_no, line_no + len(rows))),
                )
            )
            t_counter += 1

    # Also catch standalone tabular environments outside \begin{table}
    for tm in _TABULAR_ENV_RE.finditer(tex_source):
        if any(s <= tm.start() and tm.end() <= e for s, e in covered_table_spans):
            continue
        parsed = _parse_tabular_body(tm.group("body"))
        if parsed is None:
            continue
        headers, rows = parsed
        line_no = _line_number_at(tex_source, tm.start())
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
                row_source_numbers=list(range(line_no, line_no + len(rows))),
            )
        )
        t_counter += 1

    equations: list[dict[str, Any]] = []
    for eq_m in _EQ_ENV_RE.finditer(tex_source):
        body = eq_m.group("body").strip()
        lbl_m = _LABEL_RE.search(body)
        equations.append(
            {
                "env": eq_m.group("env"),
                "label": lbl_m.group(1).strip() if lbl_m else "",
                "raw_latex": re.sub(r"\s+", " ", body)[:500],
                "line": _line_number_at(tex_source, eq_m.start()),
            }
        )
    for pat, env_name in (
        (_DISPLAY_BRACKET_EQ_RE, "display_bracket"),
        (_DISPLAY_DOLLAR_EQ_RE, "display_dollar"),
    ):
        for eq_m in pat.finditer(tex_source):
            body = eq_m.group("body").strip()
            if body:
                equations.append(
                    {
                        "env": env_name,
                        "label": "",
                        "raw_latex": re.sub(r"\s+", " ", body)[:500],
                        "line": _line_number_at(tex_source, eq_m.start()),
                    }
                )
    equations.sort(key=lambda e: int(e["line"]))

    figures: list[dict[str, Any]] = []
    covered_fig_spans: list[tuple[int, int]] = []
    for fm in _FIGURE_ENV_RE.finditer(tex_source):
        covered_fig_spans.append(fm.span())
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
                    "line": _line_number_at(tex_source, fm.start() + gm.start()),
                }
            )
    for gm in _INCLUDEGRAPHICS_RE.finditer(tex_source):
        if any(s <= gm.start() and gm.end() <= e for s, e in covered_fig_spans):
            continue
        figures.append(
            {
                "path": gm.group("path").strip(),
                "options": (gm.group("opts") or "").strip(),
                "caption": "",
                "label": "",
                "line": _line_number_at(tex_source, gm.start()),
            }
        )

    urls: list[str] = []
    seen_urls: set[str] = set()
    for pat in (_URL_CMD_RE, _BARE_URL_RE):
        for m in pat.finditer(tex_source):
            u = m.group(1 if pat is _URL_CMD_RE else 0).strip().rstrip(".,;:)]}")
            if u.startswith(("http://", "https://")) and u not in seen_urls:
                seen_urls.add(u)
                urls.append(u)

    dois: list[str] = []
    seen_dois: set[str] = set()
    for m in _DOI_RE.finditer(tex_source):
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
        "equations": equations,
        "figures": figures,
        "urls": urls,
        "dois": dois,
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
    text_blocks = _tex_to_text_blocks(expanded)
    metadata: dict[str, Any] = {
        "source_kind": "latex",
        "title": struct["title"],
        "abstract": struct["abstract"],
        "main_tex": main_rel,
        "expanded_files": expanded_files,
        "sections": struct["sections"],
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
    "extract_latex_structure",
    "parse_latex",
]
