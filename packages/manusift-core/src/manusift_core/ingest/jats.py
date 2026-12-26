"""Lossless PMC / bioRxiv / eLife JATS XML manuscript ingestion (lazy ``lxml.etree``).

Parses JATS/NLM XML safely with ``resolve_entities=False`` and ``no_network=True``
(preventing XXE and SSRF), extracting bibliographic metadata, structured section
``TextBlock``s, lossless ``<table-wrap>`` tables respecting ``colspan``/``rowspan``,
``<disp-formula>`` equations, external/supplementary links, funding, data
availability statements, and ``RRID:`` tokens without PDF OCR loss.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

from ..contracts import ExtractedTable, ParsedDoc, TextBlock

_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_RRID_RE = re.compile(r"\b(RRID\s*:\s*[A-Za-z0-9_:\-]+)\b")
_MAX_SPAN = 64
_MAX_ROWS_PER_TABLE = 2_000
_MAX_COLS_PER_TABLE = 128


def _local_name(el: Any) -> str:
    tag = getattr(el, "tag", None)
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _iter_by_local(root: Any, name: str) -> list[Any]:
    return [el for el in root.iter() if _local_name(el) == name]


def _first_by_local(root: Any, name: str) -> Any | None:
    for el in root.iter():
        if _local_name(el) == name:
            return el
    return None


def _children_by_local(parent: Any, name: str) -> list[Any]:
    return [ch for ch in parent if _local_name(ch) == name]


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _inner_text(el: Any | None) -> str:
    if el is None:
        return ""
    return _norm_ws("".join(el.itertext()))


def _get_xlink_href(el: Any) -> str:
    return str(el.get(_XLINK_HREF) or el.get("href") or "").strip()


def _parse_int_attr(el: Any, attr: str, default: int = 1, cap: int = _MAX_SPAN) -> int:
    raw = str(el.get(attr) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(1, min(cap, val))


def _format_pub_date(article_meta: Any | None) -> str:
    """Extract ISO ``YYYY-MM-DD`` publication date from JATS ``<pub-date>`` nodes."""
    if article_meta is None:
        return ""
    pub_dates = _iter_by_local(article_meta, "pub-date")
    if not pub_dates:
        return ""

    def _priority(pd: Any) -> tuple[int, int]:
        pt = (pd.get("pub-type") or pd.get("date-type") or "").lower()
        order = {
            "epub": 0,
            "pub": 1,
            "ppub": 2,
            "collection": 3,
            "pmc-release": 4,
        }
        iso_ok = 0 if pd.get("iso-8601-date") else 1
        return (order.get(pt, 5), iso_ok)

    for pd in sorted(pub_dates, key=_priority):
        iso_attr = str(pd.get("iso-8601-date") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso_attr):
            return iso_attr
        if re.fullmatch(r"\d{4}-\d{2}", iso_attr):
            return f"{iso_attr}-01"
        if re.fullmatch(r"\d{4}", iso_attr):
            return f"{iso_attr}-01-01"

        year_el = _first_by_local(pd, "year")
        year_s = _inner_text(year_el)
        if not re.fullmatch(r"\d{4}", year_s):
            continue
        month_s = _inner_text(_first_by_local(pd, "month"))
        day_s = _inner_text(_first_by_local(pd, "day"))
        month_i = int(month_s) if month_s.isdigit() and 1 <= int(month_s) <= 12 else 1
        day_i = int(day_s) if day_s.isdigit() and 1 <= int(day_s) <= 31 else 1
        return f"{int(year_s):04d}-{month_i:02d}-{day_i:02d}"
    return ""


def _extract_bibliographic_meta(root: Any) -> dict[str, Any]:
    front = _first_by_local(root, "front")
    article_meta = _first_by_local(front, "article-meta") if front is not None else None
    journal_meta = _first_by_local(front, "journal-meta") if front is not None else None

    title = ""
    if article_meta is not None:
        tg = _first_by_local(article_meta, "title-group")
        title = _inner_text(_first_by_local(tg, "article-title") if tg is not None else None)
    if not title:
        title = _inner_text(_first_by_local(root, "article-title"))

    doi = ""
    pmid = ""
    pmcid = ""
    if article_meta is not None:
        for aid in _children_by_local(article_meta, "article-id"):
            kind = str(aid.get("pub-id-type") or "").lower().strip()
            val = _inner_text(aid)
            if not val:
                continue
            if kind == "doi" and not doi:
                doi = val
            elif kind == "pmid" and not pmid:
                pmid = val
            elif kind in ("pmc", "pmcid") and not pmcid:
                pmcid = val if val.upper().startswith("PMC") else f"PMC{val}"

    pub_date = _format_pub_date(article_meta)

    authors: list[str] = []
    if article_meta is not None:
        for contrib in _iter_by_local(article_meta, "contrib"):
            ctype = str(contrib.get("contrib-type") or "author").lower()
            if ctype and ctype != "author":
                continue
            name_el = _first_by_local(contrib, "name")
            if name_el is not None:
                given = _inner_text(_first_by_local(name_el, "given-names"))
                surname = _inner_text(_first_by_local(name_el, "surname"))
                full = " ".join(p for p in (given, surname) if p).strip()
                if full:
                    authors.append(full)
                    continue
            str_name = _inner_text(_first_by_local(contrib, "string-name"))
            if str_name:
                authors.append(str_name)
                continue
            collab = _inner_text(_first_by_local(contrib, "collab"))
            if collab:
                authors.append(collab)

    journal = ""
    if journal_meta is not None:
        journal = _inner_text(_first_by_local(journal_meta, "journal-title"))
        if not journal:
            journal = _inner_text(_first_by_local(journal_meta, "journal-id"))

    license_str = ""
    license_url = ""
    if article_meta is not None:
        lic_el = _first_by_local(article_meta, "license")
        if lic_el is not None:
            lic_type = str(lic_el.get("license-type") or "").strip()
            license_url = _get_xlink_href(lic_el)
            lic_text = _inner_text(_first_by_local(lic_el, "license-p")) or _inner_text(lic_el)
            parts = [p for p in (lic_type, license_url, lic_text) if p]
            license_str = " | ".join(parts)[:300]

    abstract = ""
    if article_meta is not None:
        abs_el = _first_by_local(article_meta, "abstract")
        if abs_el is not None:
            abstract = _inner_text(abs_el)

    funding: list[dict[str, Any]] = []
    for fg in _iter_by_local(root, "funding-group"):
        for ag in _iter_by_local(fg, "award-group"):
            sources = [_inner_text(fs) for fs in _iter_by_local(ag, "funding-source")]
            award_ids = [_inner_text(ai) for ai in _iter_by_local(ag, "award-id")]
            funding.append(
                {
                    "funding_sources": [s for s in sources if s],
                    "award_ids": [a for a in award_ids if a],
                }
            )
        for fs_stmt in _iter_by_local(fg, "funding-statement"):
            stmt = _inner_text(fs_stmt)
            if stmt:
                funding.append({"statement": stmt})

    return {
        "title": title,
        "doi": doi,
        "pmid": pmid,
        "pmcid": pmcid,
        "pub_date": pub_date,
        "authors": authors,
        "journal": journal,
        "license": license_str,
        "license_url": license_url,
        "abstract": abstract,
        "funding": funding,
    }


def _cell_has_highlight(cell_el: Any) -> str | None:
    has_bold = False
    has_ul = False
    for desc in cell_el.iter():
        nm = _local_name(desc)
        if nm in ("bold", "b", "strong"):
            has_bold = True
        elif nm in ("underline", "u"):
            has_ul = True
    if has_bold and has_ul:
        return "bold_underline"
    if has_bold:
        return "bold"
    if has_ul:
        return "underline"
    return None


def _clean_jats_cell_text(raw: str) -> str:
    """Strip embedded standalone LaTeX preambles and stray TeX tokens from JATS cells.

    PMC ``<table-wrap>`` cells sometimes carry a complete
    ``\\documentclass[12pt]{minimal} \\usepackage{...}`` preamble around their
    math payload; keeping it would leak raw TeX markup into downstream numeric
    table extraction.
    """
    s = _norm_ws(raw)
    m = re.search(r"\\begin\{document\}", s)
    if m is not None:
        s = s[m.end() :]
        end_m = re.search(r"\\end\{document\}", s)
        if end_m is not None:
            s = s[: end_m.start()]
    s = re.sub(r"\\documentclass\b(?:\[[^\]]*\])?\s*\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:usepackage|RequirePackage)\b(?:\[[^\]]*\])?\s*\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:begin|end)\{[A-Za-z]+\*?\}", " ", s)
    s = s.replace("$", "").replace("\\", " ")
    return _norm_ws(s)


def _expand_html_table(
    table_el: Any,
) -> tuple[list[str], list[list[str]], list[dict[str, Any]], dict[str, Any]] | None:
    """Expand a JATS HTML/XHTML ``<table>`` respecting ``colspan`` and ``rowspan``."""
    thead_els = _children_by_local(table_el, "thead")
    tbody_els = _children_by_local(table_el, "tbody")

    header_trs: list[Any] = []
    for th_sec in thead_els:
        header_trs.extend(_children_by_local(th_sec, "tr"))

    body_trs: list[Any] = []
    for tb_sec in tbody_els:
        body_trs.extend(_children_by_local(tb_sec, "tr"))

    if not header_trs and not body_trs:
        direct_trs = _children_by_local(table_el, "tr")
        for tr in direct_trs:
            cell_tags = [_local_name(ch) for ch in tr if _local_name(ch) in ("th", "td")]
            if not body_trs and cell_tags and all(t == "th" for t in cell_tags):
                header_trs.append(tr)
            else:
                body_trs.append(tr)

    all_trs = header_trs + body_trs
    if not all_trs:
        return None

    trunc_info: dict[str, Any] = {}
    if len(all_trs) > _MAX_ROWS_PER_TABLE:
        all_trs = all_trs[:_MAX_ROWS_PER_TABLE]
        trunc_info["truncated_rows"] = True

    grid: dict[tuple[int, int], str] = {}
    highlight_grid: dict[tuple[int, int], tuple[str, str]] = {}
    max_col = 0
    num_rows = len(all_trs)

    for r_idx, tr in enumerate(all_trs):
        c_idx = 0
        for cell in tr:
            tag = _local_name(cell)
            if tag not in ("th", "td"):
                continue
            while (r_idx, c_idx) in grid:
                c_idx += 1
            colspan = _parse_int_attr(cell, "colspan", default=1)
            rowspan = _parse_int_attr(cell, "rowspan", default=1)
            text = _clean_jats_cell_text(_inner_text(cell))
            hl_style = _cell_has_highlight(cell)
            for dr in range(rowspan):
                rr = r_idx + dr
                if rr >= num_rows + 16:
                    break
                for dc in range(colspan):
                    cc = c_idx + dc
                    if cc >= _MAX_COLS_PER_TABLE:
                        trunc_info["truncated_cols"] = True
                        break
                    grid[(rr, cc)] = text
                    if hl_style is not None and dr == 0 and dc == 0 and text:
                        highlight_grid[(rr, cc)] = (hl_style, text)
                    if cc + 1 > max_col:
                        max_col = cc + 1
            c_idx += colspan

    if max_col == 0:
        return None

    total_rows = max((r for r, _ in grid), default=0) + 1
    matrix: list[list[str]] = [
        [grid.get((r, c), "") for c in range(max_col)] for r in range(total_rows)
    ]

    header_row_count = min(len(header_trs), len(matrix)) if header_trs else 1

    header_slice = matrix[:header_row_count]
    data_rows = matrix[header_row_count:]

    headers: list[str] = []
    for c in range(max_col):
        parts: list[str] = []
        for r in range(len(header_slice)):
            val = header_slice[r][c].strip()
            if val and (not parts or parts[-1] != val):
                parts.append(val)
        headers.append(" / ".join(parts) if parts else f"col_{c + 1}")

    highlighted: list[dict[str, Any]] = []
    for (r, c), (style, txt) in sorted(highlight_grid.items()):
        if r >= header_row_count:
            highlighted.append(
                {
                    "row_idx": r - header_row_count,
                    "col_idx": c,
                    "style": style,
                    "text": txt,
                }
            )

    return headers, data_rows, highlighted, trunc_info


def _extract_tables(
    root: Any,
    source_path: str,
) -> tuple[list[ExtractedTable], list[dict[str, Any]]]:
    tables: list[ExtractedTable] = []
    tables_meta: list[dict[str, Any]] = []
    t_counter = 0

    for tw in _iter_by_local(root, "table-wrap"):
        xml_id = str(tw.get("id") or "").strip()
        label = _inner_text(_first_by_local(tw, "label"))
        caption_el = _first_by_local(tw, "caption")
        caption = _inner_text(caption_el)
        foot_el = _first_by_local(tw, "table-wrap-foot")
        footnotes = _inner_text(foot_el)
        line_no = int(getattr(tw, "sourceline", 0) or 0)

        html_tables = _iter_by_local(tw, "table")
        for tbl_el in html_tables:
            expanded = _expand_html_table(tbl_el)
            if expanded is None:
                continue
            headers, rows, highlighted, trunc_info = expanded
            seed = f"{source_path}|jats_xml|{t_counter}|{xml_id}|{label}"
            tid = f"jats-t{t_counter}-{hashlib.sha1(seed.encode('utf-8')).hexdigest()[:8]}"
            tables.append(
                ExtractedTable(
                    table_id=tid,
                    source_kind="jats_xml",
                    source_path=source_path,
                    sheet_name=label or xml_id or f"Table {t_counter + 1}",
                    source_index=t_counter,
                    headers=headers,
                    rows=rows,
                    fig_name=label or caption[:80] or f"Table {t_counter + 1}",
                    highlighted_cells=highlighted,
                    truncation_info=trunc_info,
                    row_source_numbers=(
                        list(range(line_no, line_no + len(rows))) if line_no > 0 else []
                    ),
                )
            )
            tables_meta.append(
                {
                    "table_id": tid,
                    "xml_id": xml_id,
                    "label": label,
                    "caption": caption,
                    "footnotes": footnotes,
                    "line": line_no,
                    "highlighted_count": len(highlighted),
                }
            )
            t_counter += 1

    return tables, tables_meta


def _unwrap_tex_math(raw: str) -> str:
    """Unwrap a full-document preamble and ``$$`` / ``\\[\\]`` display wrappers.

    PMC ``<tex-math>`` payloads commonly embed a complete stand-alone LaTeX
    document (``\\documentclass...\\begin{document}$$...$$\\end{document}``);
    only the document body is the equation.
    """
    s = (raw or "").strip()
    m = re.search(r"\\begin\{document\}", s)
    if m is not None:
        s = s[m.end() :]
        end_m = re.search(r"\\end\{document\}", s)
        if end_m is not None:
            s = s[: end_m.start()]
        s = s.strip()
    for _ in range(4):
        t = s.strip()
        if (
            (t.startswith("$$") and t.endswith("$$") and len(t) >= 4)
            or (t.startswith(r"\[") and t.endswith(r"\]"))
            or (t.startswith(r"\(") and t.endswith(r"\)"))
        ):
            s = t[2:-2].strip()
        elif t.startswith("$") and t.endswith("$") and len(t) >= 3 and t.count("$") == 2:
            s = t[1:-1].strip()
        else:
            break
    return s


def _extract_equations(root: Any, etree_mod: Any) -> list[dict[str, Any]]:
    equations: list[dict[str, Any]] = []
    for df in _iter_by_local(root, "disp-formula"):
        eq_id = str(df.get("id") or "").strip()
        label = _inner_text(_first_by_local(df, "label"))
        line_no = int(getattr(df, "sourceline", 0) or 0)

        tex_el = _first_by_local(df, "tex-math")
        raw_latex = ""
        clean_latex = ""
        if tex_el is not None:
            raw_latex = _norm_ws("".join(tex_el.itertext()))
            # ``clean_latex`` drops any embedded-document preamble and outer
            # display wrappers; ``raw_latex`` keeps the original payload.
            clean_latex = _unwrap_tex_math(raw_latex)

        math_el = _first_by_local(df, "math")
        mathml_xml = ""
        mathml_text = ""
        if math_el is not None:
            mathml_xml = etree_mod.tostring(math_el, encoding="unicode")[:2000]
            mathml_text = _inner_text(math_el)

        fallback_text = _inner_text(df)
        effective_clean = clean_latex if clean_latex else mathml_text
        equations.append(
            {
                "id": eq_id,
                "env": "disp-formula",
                "label": label or eq_id,
                "raw_latex": raw_latex[:500] if raw_latex else mathml_text[:500],
                "clean_latex": effective_clean[:500],
                "latex": effective_clean[:500],
                "mathml": mathml_xml,
                "text": fallback_text[:500],
                "line": line_no,
            }
        )
    return equations


def _extract_sections_and_blocks(
    root: Any,
    meta: dict[str, Any],
) -> tuple[list[TextBlock], list[dict[str, Any]], str]:
    blocks: list[TextBlock] = []
    sections: list[dict[str, Any]] = []
    das_texts: list[str] = []

    def _push_block(text: str) -> int:
        idx = len(blocks)
        blocks.append(TextBlock(page=0, bbox=(0.0, float(idx), 0.0, float(idx + 1)), text=text))
        return idx

    if meta.get("title"):
        _push_block(str(meta["title"]))
    if meta.get("abstract"):
        blk_i = _push_block(f"Abstract: {meta['abstract']}")
        sections.append(
            {
                "id": "abstract",
                "sec_type": "abstract",
                "title": "Abstract",
                "depth": 0,
                "block_index": blk_i,
            }
        )

    def _walk_sec(sec_el: Any, depth: int) -> None:
        sec_id = str(sec_el.get("id") or "").strip()
        sec_type = str(sec_el.get("sec-type") or "").strip()
        title_el = next((ch for ch in sec_el if _local_name(ch) == "title"), None)
        sec_title = _inner_text(title_el)

        # Direct paragraphs & lists in this section (excluding nested <sec> and <table-wrap>)
        para_texts: list[str] = []
        for ch in sec_el:
            nm = _local_name(ch)
            if nm in ("p", "list", "def-list"):
                txt = _inner_text(ch)
                if txt:
                    para_texts.append(txt)

        combined = "\n".join([t for t in (sec_title, *para_texts) if t]).strip()
        blk_i = _push_block(combined) if combined else len(blocks)
        sections.append(
            {
                "id": sec_id,
                "sec_type": sec_type,
                "title": sec_title,
                "depth": depth,
                "block_index": blk_i,
            }
        )

        if combined and (
            "data-availability" in sec_type.lower() or "data availability" in sec_title.lower()
        ):
            das_texts.append(combined)

        for child_sec in _children_by_local(sec_el, "sec"):
            _walk_sec(child_sec, depth + 1)

    body = _first_by_local(root, "body")
    if body is not None:
        top_secs = _children_by_local(body, "sec")
        if top_secs:
            for sec in top_secs:
                _walk_sec(sec, 1)
        else:
            body_text = _inner_text(body)
            if body_text:
                _push_block(body_text)

    # Back-matter data availability notes, acknowledgments, and supplementary notes
    back = _first_by_local(root, "back")
    if back is not None:
        for notes in _iter_by_local(back, "notes"):
            ntype = str(notes.get("notes-type") or "").lower()
            ntext = _inner_text(notes)
            if ntext:
                _push_block(ntext)
                if (
                    "data" in ntype
                    or "availability" in ntype
                    or "data availability" in ntext.lower()
                ):
                    das_texts.append(ntext)
        for sec in _children_by_local(back, "sec"):
            _walk_sec(sec, 1)
        for ack in _children_by_local(back, "ack"):
            atxt = _inner_text(ack)
            if atxt:
                _push_block(atxt)

    # Also capture notes under <article-meta>
    front = _first_by_local(root, "front")
    if front is not None:
        for notes in _iter_by_local(front, "notes"):
            ntype = str(notes.get("notes-type") or "").lower()
            ntext = _inner_text(notes)
            if ntext and ("data" in ntype or "availability" in ntype):
                _push_block(ntext)
                das_texts.append(ntext)

    return blocks, sections, "\n".join(das_texts).strip()


def _extract_links_and_rrids(root: Any) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    jats_links: list[dict[str, Any]] = []
    urls: list[str] = []
    seen_link_keys: set[tuple[str, str]] = set()
    seen_urls: set[str] = set()

    def _add(kind: str, target: str, label: str = "", extra: dict[str, Any] | None = None) -> None:
        t = target.strip()
        if not t:
            return
        k = (kind, t.lower())
        if k in seen_link_keys:
            return
        seen_link_keys.add(k)
        entry: dict[str, Any] = {"kind": kind, "target": t, "label": label}
        if extra:
            entry.update(extra)
        jats_links.append(entry)
        if t.startswith(("http://", "https://")) and t not in seen_urls:
            seen_urls.add(t)
            urls.append(t)

    for el in _iter_by_local(root, "ext-link"):
        href = _get_xlink_href(el) or _inner_text(el)
        ext_type = str(el.get("ext-link-type") or "uri").strip()
        _add("ext_link", href, label=_inner_text(el), extra={"ext_link_type": ext_type})

    for el in _iter_by_local(root, "uri"):
        href = _get_xlink_href(el) or _inner_text(el)
        _add("uri", href, label=_inner_text(el))

    for el in _iter_by_local(root, "supplementary-material"):
        href = _get_xlink_href(el)
        if not href:
            media = _first_by_local(el, "media")
            if media is not None:
                href = _get_xlink_href(media)
        supp_id = str(el.get("id") or "").strip()
        label = _inner_text(_first_by_local(el, "label"))
        caption = _inner_text(_first_by_local(el, "caption"))
        mimetype = str(el.get("mimetype") or "").strip()
        _add(
            "supplementary_material",
            href or supp_id or label,
            label=label or supp_id,
            extra={"id": supp_id, "caption": caption[:300], "mimetype": mimetype},
        )

    # Extract RRID tokens from full XML text cleanly and deterministically
    full_text = " ".join(root.itertext())
    rrids: list[str] = []
    seen_rrids: set[str] = set()
    for m in _RRID_RE.finditer(full_text):
        tok = re.sub(r"\s+", "", m.group(1)).rstrip(".,;:)]}")
        low = tok.lower()
        if low not in seen_rrids:
            seen_rrids.add(low)
            rrids.append(tok)

    return jats_links, urls, rrids


def parse_jats_xml(xml_path: str | Path, *, trace_id: str | None = None) -> ParsedDoc:
    """Parse a PMC / bioRxiv / eLife JATS XML file into a lossless :class:`ParsedDoc`."""
    resolved = existing_file_path(xml_path)
    if resolved is None:
        raise FileNotFoundError(str(xml_path))

    # Lazy import keeps Layer 1 import-time overhead at zero (MS002)
    from lxml import etree

    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        recover=False,
    )
    raw_bytes = resolved.read_bytes()
    root = etree.fromstring(raw_bytes, parser=parser)

    eff_trace_id = (
        trace_id
        if trace_id
        else f"bndl_{hashlib.sha256(str(resolved).encode('utf-8')).hexdigest()[:16]}"
    )

    bib = _extract_bibliographic_meta(root)
    tables, tables_meta = _extract_tables(root, str(resolved))
    equations = _extract_equations(root, etree)
    blocks, sections, das_text = _extract_sections_and_blocks(root, bib)
    jats_links, urls, rrids = _extract_links_and_rrids(root)

    dois = [bib["doi"]] if bib.get("doi") else []
    metadata: dict[str, Any] = {
        "source_kind": "jats_xml",
        "parser_tier": "jats_xml_lossless",
        "title": bib["title"],
        "doi": bib["doi"],
        "pmid": bib["pmid"],
        "pmcid": bib["pmcid"],
        "pub_date": bib["pub_date"],
        "authors": bib["authors"],
        "journal": bib["journal"],
        "license": bib["license"],
        "license_url": bib["license_url"],
        "abstract": bib["abstract"],
        "funding": bib["funding"],
        "data_availability_text": das_text,
        "sections": sections,
        "tables_meta": tables_meta,
        "equations": equations,
        "jats_links": jats_links,
        "rrids": rrids,
        "urls": urls,
        "dois": dois,
    }

    return ParsedDoc(
        trace_id=eff_trace_id,
        source_path=str(resolved),
        text_blocks=blocks,
        images=[],
        metadata=metadata,
        tables=tables,
    )


__all__ = ["parse_jats_xml"]
