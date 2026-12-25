"""PDF table extraction with Fig/Table caption alignment (PyMuPDF + optional pdfplumber)."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Any

from ..contracts import ExtractedTable

log = logging.getLogger(__name__)

_CAPTION_RE = re.compile(r"(?i)\b((?:fig(?:ure)?|tab(?:le)?)\.?\s*[Ss]?\d+[a-z]?)(?:\b|[.:)\]])")
_CAPTION_LOOSE_RE = re.compile(r"(?i)\b((?:fig(?:ure)?|tab(?:le)?)\.?\s*[Ss]?\d+\s*[a-z])")
_TABLE_HEADING_RE = re.compile(
    r"(?im)^\s*(?:supplementary\s+)?(?:table|tab\.)\s*[Ss]?\d+[A-Za-z]?"
    r"(?:\s*[.:\-|–—]|\s+[A-Z0-9])"
    r"|\b(?:baseline\s+characteristics|participant\s+characteristics|demographic\s+characteristics)\b"
)
_TABLE_PROSE_REF_RE = re.compile(
    r"(?i)^\s*(?:table|tab\.)\s*[Ss]?\d+[A-Za-z]?\s+"
    r"(?:shows?|lists?|presents?|summarizes?|summarises?|indicates?|reports?|compares?|"
    r"illustrates?|gives?|provides?|contains?|describes?|displays?|demonstrates?|depicts?|"
    r"and\b|or\b|in\b|of\b|for\b|with\b|was\b|were\b|is\b|are\b)"
)


def _short_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _norm_caption(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw.strip()).rstrip(".:);]")
    return re.sub(
        r"(?i)^(fig(?:ure)?|tab(?:le)?)\.?\s*([Ss]?)(\d+)\s*([a-z]?)$",
        lambda m: (
            f"{'Fig' if m.group(1).lower().startswith('fig') else 'Table'}"
            f".{m.group(2)}{m.group(3)}{m.group(4)}"
        ),
        s,
    )


def _page_caption_candidates(page: Any) -> list[tuple[float, float, float, float, str]]:
    out: list[tuple[float, float, float, float, str]] = []
    try:
        blocks = page.get_text("blocks")
    except Exception:  # noqa: BLE001
        return out
    for b in blocks:
        if len(b) < 5:
            continue
        x0, y0, x1, y1, text = b[0], b[1], b[2], b[3], str(b[4] or "")
        head = text.strip().replace("\n", " ")[:240]
        if not head:
            continue
        m = _CAPTION_RE.search(head) or _CAPTION_LOOSE_RE.search(head)
        if m:
            out.append((float(x0), float(y0), float(x1), float(y1), _norm_caption(m.group(1))))
    return out


def match_caption_to_bbox(
    captions: list[tuple[float, float, float, float, str]],
    table_bbox: tuple[float, float, float, float],
    *,
    max_gap: float = 120.0,
) -> str:
    if not captions:
        return ""
    tx0, ty0, tx1, _ty1 = table_bbox
    best: tuple[float, str] | None = None
    for x0, _y0, x1, y1, name in captions:
        if y1 > ty0 + 8:
            continue
        gap = ty0 - y1
        if gap < -8 or gap > max_gap:
            continue
        overlap = max(0.0, min(x1, tx1) - max(x0, tx0))
        width = max(1.0, min(x1 - x0, tx1 - tx0))
        score = gap + (40.0 if overlap / width < 0.15 else 0.0)
        if best is None or score < best[0]:
            best = (score, name)
    return best[1] if best else ""


def _rows_from_matrix(data: list[list[Any]]) -> tuple[list[str], list[list[str]]] | None:
    if not data or len(data) < 2:
        return None
    header_row = data[0]
    ncols = max(len(r) for r in data)
    if all(h is None or str(h).strip() == "" for h in header_row):
        headers = [f"col_{c}" for c in range(ncols)]
        body = data
    else:
        headers = ["" if h is None else str(h) for h in header_row]
        headers += [""] * (ncols - len(headers))
        body = data[1:]
    rows: list[list[str]] = []
    for r in body:
        cells = ["" if v is None else str(v) for v in r]
        cells += [""] * (ncols - len(cells))
        if any(c.strip() for c in cells):
            rows.append(cells[:ncols])
    if not rows:
        return None
    return headers[:ncols], rows


def _extract_fast_word_tables_on_page(
    page: Any,
    p_index: int,
    sp: str,
    captions: list[tuple[float, float, float, float, str]],
) -> list[ExtractedTable]:
    try:
        words = page.get_text("words") or []
    except Exception:  # noqa: BLE001
        return []
    if len(words) < 8:
        return []
    table_caps = sorted(
        (c for c in captions if c[4].lower().startswith("table")),
        key=lambda c: c[1],
    )
    if not table_caps:
        return []
    pr = page.rect
    page_h = float(pr.height) if pr else 800.0

    h_rules: list[tuple[float, float, float]] = []
    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r is not None and float(r.x1 - r.x0) >= 80.0 and float(r.y1 - r.y0) <= 4.0:
                h_rules.append((float(r.y0), float(r.x0), float(r.x1)))
    except Exception as exc:  # noqa: BLE001
        log.debug("get_drawings failed on page %d: %s", p_index, exc)
    h_rules.sort(key=lambda t: t[0])

    out: list[ExtractedTable] = []
    for ci, (_cx0, _cy0, _cx1, cy1, fig_name) in enumerate(table_caps):
        next_cap_y = table_caps[ci + 1][1] if ci + 1 < len(table_caps) else page_h - 24.0
        below_rules = [ry for ry, _rx0, _rx1 in h_rules if cy1 - 4.0 <= ry <= next_cap_y]
        if len(below_rules) >= 2:
            y_start = below_rules[0] - 2.0
            y_end = below_rules[-1] + 2.0
        else:
            y_start = cy1 - 2.0
            y_end = min(next_cap_y - 4.0, cy1 + 360.0)
        if y_end - y_start < 16.0:
            continue

        band_words = [w for w in words if float(w[1]) >= y_start and float(w[3]) <= y_end]
        if len(band_words) < 6:
            continue

        band_words.sort(key=lambda w: (round((float(w[1]) + float(w[3])) * 0.5 / 3.5), float(w[0])))
        rows_words: list[list[tuple[float, float, str]]] = []
        cur_y = -1e9
        for w in band_words:
            yc = 0.5 * (float(w[1]) + float(w[3]))
            if not rows_words or abs(yc - cur_y) > 4.0:
                rows_words.append([(float(w[0]), float(w[2]), str(w[4]))])
                cur_y = yc
            else:
                rows_words[-1].append((float(w[0]), float(w[2]), str(w[4])))

        cell_rows: list[list[str]] = []
        for rw in rows_words:
            rw.sort(key=lambda t: t[0])
            cells: list[str] = []
            cur_txt = rw[0][2]
            prev_x1 = rw[0][1]
            for wx0, wx1, wtxt in rw[1:]:
                if wx0 - prev_x1 <= 8.5:
                    cur_txt += " " + wtxt
                else:
                    cells.append(cur_txt.strip())
                    cur_txt = wtxt
                prev_x1 = max(prev_x1, wx1)
            cells.append(cur_txt.strip())
            if len(cells) >= 2:
                cell_rows.append(cells)

        if len(cell_rows) < 3:
            continue
        col_counts = [len(r) for r in cell_rows]
        if sum(1 for c in col_counts if c >= 3) < 2 and len(cell_rows) < 4:
            continue
        parsed = _rows_from_matrix(cell_rows)
        if parsed is None:
            continue
        headers, body = parsed
        tx0 = min(float(w[0]) for w in band_words)
        ty0 = min(float(w[1]) for w in band_words)
        tx1 = max(float(w[2]) for w in band_words)
        ty1 = max(float(w[3]) for w in band_words)
        out.append(
            ExtractedTable(
                table_id=f"pdf{p_index}-t{ci}",
                source_kind="pdf_native",
                source_path=sp,
                sheet_name=f"page_{p_index + 1}",
                source_index=p_index,
                headers=headers,
                rows=body,
                fig_name=fig_name,
                bbox={"top": int(ty0), "bottom": int(ty1), "left": int(tx0), "right": int(tx1)},
            )
        )
    return out


def extract_native_tables_with_captions(
    pdf_doc: Any,
    pdf_path: Path | str,
    *,
    blocks_by_page: dict[int, list[tuple[float, float, float, float, str]]] | None = None,
) -> list[ExtractedTable]:
    """Extract PDF tables + caption -> fig_name."""
    out: list[ExtractedTable] = []
    sp = str(pdf_path)
    n_pages = len(pdf_doc)
    use_slow_native = (n_pages <= 2) or os_environ_flag("MANUSIFT_NATIVE_FIND_TABLES")
    try:
        for p_index in range(n_pages):
            page = pdf_doc[p_index]
            page_blks = blocks_by_page.get(p_index) if blocks_by_page is not None else None
            if page_blks is not None:
                has_table_heading = any(
                    btxt
                    and _TABLE_HEADING_RE.search(btxt)
                    and not _TABLE_PROSE_REF_RE.match(btxt.strip())
                    for _x0, _y0, _x1, _y1, btxt in page_blks
                )
                if not has_table_heading:
                    if n_pages <= 2:
                        try:
                            if len(page.get_drawings()) < 3:
                                continue
                        except Exception as exc:  # noqa: BLE001
                            log.debug(
                                "get_drawings count check failed on page %d: %s", p_index, exc
                            )
                    else:
                        continue
            elif n_pages > 2:
                continue

            if page_blks is not None:
                captions: list[tuple[float, float, float, float, str]] = []
                for x0, y0, x1, y1, text in page_blks:
                    head = text.strip().replace("\n", " ")[:240]
                    if not head or _TABLE_PROSE_REF_RE.match(head):
                        continue
                    m = _CAPTION_RE.search(head) or _CAPTION_LOOSE_RE.search(head)
                    if m:
                        captions.append((x0, y0, x1, y1, _norm_caption(m.group(1))))
            else:
                captions = _page_caption_candidates(page)

            if not use_slow_native:
                out.extend(_extract_fast_word_tables_on_page(page, p_index, sp, captions))
                continue

            try:
                tabs = page.find_tables()
            except Exception as exc:  # noqa: BLE001
                log.info("find_tables failed", extra={"page": p_index, "err": str(exc)})
                continue
            for t_index, tab in enumerate(tabs):
                try:
                    data = tab.extract()
                except Exception as exc:  # noqa: BLE001
                    log.info(
                        "pdf-native table extract failed",
                        extra={"err": str(exc), "page": p_index, "index": t_index},
                    )
                    continue
                parsed = _rows_from_matrix(data or [])
                if parsed is None:
                    continue
                headers, rows = parsed
                bbox_t: tuple[float, float, float, float] | None = None
                try:
                    bb = getattr(tab, "bbox", None)
                    if bb is not None and len(bb) >= 4:
                        bbox_t = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                except Exception:  # noqa: BLE001
                    bbox_t = None
                fig_name = ""
                bbox_dict: dict[str, int] | None = None
                if bbox_t is not None:
                    fig_name = match_caption_to_bbox(captions, bbox_t)
                    bbox_dict = {
                        "top": int(bbox_t[1]),
                        "bottom": int(bbox_t[3]),
                        "left": int(bbox_t[0]),
                        "right": int(bbox_t[2]),
                    }
                out.append(
                    ExtractedTable(
                        table_id=f"pdf{p_index}-t{t_index}",
                        source_kind="pdf_native",
                        source_path=sp,
                        sheet_name=f"page_{p_index + 1}",
                        source_index=p_index,
                        headers=headers,
                        rows=rows,
                        fig_name=fig_name,
                        bbox=bbox_dict,
                    )
                )
    except Exception as exc:  # noqa: BLE001
        log.info("pdf-native table scan failed", extra={"err": str(exc)})
    return out


def extract_pdfplumber_tables(
    pdf_path: Path | str,
    *,
    skip_pages: set[int] | None = None,
) -> list[ExtractedTable]:
    """Optional pdfplumber fallback for pages without native tables."""
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover
        return []

    sp = str(pdf_path)
    skip = skip_pages or set()
    out: list[ExtractedTable] = []
    try:
        with pdfplumber.open(sp) as pdf:
            for p_index, page in enumerate(pdf.pages):
                if p_index in skip:
                    continue
                try:
                    tables = page.extract_tables() or []
                except Exception as exc:  # noqa: BLE001
                    log.debug("pdfplumber extract_tables failed on page %d: %s", p_index, exc)
                    continue
                captions: list[tuple[float, float, float, float, str]] = []
                try:
                    words = page.extract_words() or []
                    line_map: dict[int, list[dict[str, Any]]] = {}
                    for w in words:
                        line_map.setdefault(int(float(w.get("top", 0))), []).append(w)
                    for ws in line_map.values():
                        ws_sorted = sorted(ws, key=lambda x: float(x.get("x0", 0)))
                        text = " ".join(str(w.get("text", "")) for w in ws_sorted)
                        m = _CAPTION_RE.search(text) or _CAPTION_LOOSE_RE.search(text)
                        if not m:
                            continue
                        x0 = min(float(w.get("x0", 0)) for w in ws_sorted)
                        x1 = max(float(w.get("x1", 0)) for w in ws_sorted)
                        y0 = min(float(w.get("top", 0)) for w in ws_sorted)
                        y1 = max(float(w.get("bottom", 0)) for w in ws_sorted)
                        captions.append((x0, y0, x1, y1, _norm_caption(m.group(1))))
                except Exception as exc:  # noqa: BLE001
                    log.debug("pdfplumber caption scan failed on page %d: %s", p_index, exc)

                for t_index, matrix in enumerate(tables):
                    if not matrix:
                        continue
                    parsed = _rows_from_matrix(matrix)
                    if parsed is None:
                        continue
                    headers, rows = parsed
                    fig_name = ""
                    bbox_dict: dict[str, int] | None = None
                    try:
                        found = page.find_tables() or []
                        if t_index < len(found):
                            bb = found[t_index].bbox
                            bbox_t = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                            fig_name = match_caption_to_bbox(captions, bbox_t)
                            bbox_dict = {
                                "top": int(bbox_t[1]),
                                "bottom": int(bbox_t[3]),
                                "left": int(bbox_t[0]),
                                "right": int(bbox_t[2]),
                            }
                    except Exception as exc:  # noqa: BLE001
                        log.debug("pdfplumber bbox scan failed on page %d: %s", p_index, exc)
                    if not fig_name and captions:
                        fig_name = captions[0][4]
                    out.append(
                        ExtractedTable(
                            table_id=(
                                f"plumb{p_index}-t{t_index}-"
                                f"{_short_id(sp, str(p_index), str(t_index))}"
                            ),
                            source_kind="pdf_plumber",
                            source_path=sp,
                            sheet_name=f"page_{p_index + 1}",
                            source_index=p_index,
                            headers=headers,
                            rows=rows,
                            fig_name=fig_name,
                            bbox=bbox_dict,
                        )
                    )
    except Exception as exc:  # noqa: BLE001
        log.info("pdfplumber table scan failed", extra={"err": str(exc)})
    return out


def _body_lines_to_rows(body: list[str]) -> list[list[str]]:
    if not body:
        return []
    simple: list[list[str]] = []
    for ln in body:
        parts = [p.strip() for p in re.split(r"\s{2,}|\t+", ln) if p.strip()]
        if len(parts) >= 2:
            simple.append(parts)
        elif simple:
            simple[-1][-1] = (simple[-1][-1] + " " + ln).strip()
        else:
            simple.append([ln])
    return simple


def extract_text_layer_tables(
    pdf_doc: Any,
    pdf_path: Path | str,
    *,
    page_texts_by_page: dict[int, str] | None = None,
) -> list[ExtractedTable]:
    """Recover plain-text ``TABLE N`` blocks from the PDF text layer."""
    sp = str(pdf_path)
    out: list[ExtractedTable] = []
    try:
        n_pages = len(pdf_doc)
    except Exception:  # noqa: BLE001
        return out

    table_start = re.compile(r"(?im)^\s*TABLE\s+(\d+[A-Za-z]?)\s*[|.—:\-–]?\s*(.*)$")
    for p_index in range(n_pages):
        try:
            text = (
                page_texts_by_page.get(p_index, "")
                if page_texts_by_page is not None
                else (pdf_doc[p_index].get_text("text") or "")
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("text-layer read failed on page %d: %s", p_index, exc)
            continue
        if "table" not in text.lower():
            continue
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            m = table_start.match(lines[i].strip())
            if not m:
                i += 1
                continue
            table_no = m.group(1)
            body: list[str] = []
            j = i + 1
            while j < len(lines):
                ln = lines[j].strip()
                if not ln:
                    j += 1
                    continue
                if re.match(
                    r"(?i)^(FIGURE|TABLE|DISCUSSION|RESULTS|METHODS|REFERENCES|Frontiers in)\b",
                    ln,
                ):
                    break
                if re.match(r"^\d+\s*$", ln) and j > i + 2:
                    break
                body.append(ln)
                j += 1
                if len(body) > 80:
                    break
            rows = _body_lines_to_rows(body)
            if len(rows) >= 2 and rows[1:]:
                out.append(
                    ExtractedTable(
                        table_id=f"pdf_text_table:p{p_index}:t{table_no}",
                        source_kind="pdf_text_table",
                        source_path=sp,
                        sheet_name=f"Table {table_no}",
                        source_index=p_index,
                        headers=rows[0],
                        rows=rows[1:],
                        fig_name=f"Table {table_no}",
                    )
                )
            i = max(j, i + 1)
    return out


def extract_pdf_tables(
    pdf_doc: Any,
    pdf_path: Path | str,
    *,
    use_plumber_fallback: bool | None = None,
    text_blocks: list[Any] | None = None,
) -> list[ExtractedTable]:
    """Full PDF table path: PyMuPDF native + text-layer (+ opt-in pdfplumber gap-fill)."""
    blocks_by_page: dict[int, list[tuple[float, float, float, float, str]]] | None = None
    page_texts_by_page: dict[int, str] | None = None
    if text_blocks is not None:
        blocks_by_page = {}
        tmp_texts: dict[int, list[str]] = {}
        for b in text_blocks:
            pi = int(getattr(b, "page", 0))
            bb = getattr(b, "bbox", (0.0, 0.0, 0.0, 0.0))
            txt = str(getattr(b, "text", "") or "")
            blocks_by_page.setdefault(pi, []).append(
                (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]), txt)
            )
            if txt:
                tmp_texts.setdefault(pi, []).append(txt)
        page_texts_by_page = {pi: "\n".join(parts) for pi, parts in tmp_texts.items()}

    native = extract_native_tables_with_captions(pdf_doc, pdf_path, blocks_by_page=blocks_by_page)
    if use_plumber_fallback is None:
        use_plumber_fallback = os_environ_flag("MANUSIFT_PDF_PLUMBER_FALLBACK") or os_environ_flag(
            "MANUSIFT_PDF_PLUMBER_ALWAYS"
        )
    seen = {(t.source_index, tuple(t.headers), tuple(t.rows[0]) if t.rows else ()) for t in native}
    if use_plumber_fallback:
        pages_with = {t.source_index for t in native}
        skip: set[int] = set() if os_environ_flag("MANUSIFT_PDF_PLUMBER_ALWAYS") else pages_with
        for t in extract_pdfplumber_tables(pdf_path, skip_pages=skip):
            key = (t.source_index, tuple(t.headers), tuple(t.rows[0]) if t.rows else ())
            if key not in seen:
                native.append(t)
                seen.add(key)

    for t in extract_text_layer_tables(pdf_doc, pdf_path, page_texts_by_page=page_texts_by_page):
        key = (t.source_index, tuple(t.headers), tuple(t.rows[0]) if t.rows else ())
        if key not in seen:
            native.append(t)
            seen.add(key)
    return native


def os_environ_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


__all__ = [
    "extract_native_tables_with_captions",
    "extract_pdf_tables",
    "extract_pdfplumber_tables",
    "extract_text_layer_tables",
    "match_caption_to_bbox",
    "os_environ_flag",
]
