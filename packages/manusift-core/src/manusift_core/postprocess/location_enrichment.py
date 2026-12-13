"""Spatial bbox propagation and companion-table <-> PDF page/caption anchoring (P1.1).

Enriches extracted tables and detector Findings with exact PDF page indices and
bounding boxes (``pdf_pt`` coordinate space) without modifying detector outputs
or dropping any findings. Pure stdlib, <3ms per document.
"""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

from ..contracts import ExtractedTable, Finding, ParsedDoc, TextBlock

AnchorHit = tuple[int, tuple[float, float, float, float]]

_HAS_DIGIT_RE = re.compile(r"\d")
_QUICK_ANCHOR_HINT_RE = re.compile(r"(?i)(?:fig|tab|data|edf|s\d)")
_SOFT_HYPHEN_WRAP_RE = re.compile(r"(?<=[a-z])-\s*[\r\n]+\s*(?=[a-z])")
_WHITESPACE_UNDERSCORE_RE = re.compile(r"[\r\n\t_]+")
_HYPHEN_NORM_RE = re.compile(r"(\d[A-Za-z])[-–—]([A-Za-z])(?![A-Za-z0-9])|-+")

# Ordered from most specific to least specific. Matched character spans are
# masked after each pass so e.g. "Extended Data Fig. 1" or "Supplementary Fig. 1"
# never collides with "fig:1", and "Supplementary Table S1" / "S1 Table" never
# collides with "table:1".
_ANCHOR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ed_fig",
        re.compile(
            r"(?i)\b(?:ext(?:ended)?\.?\s*data\s+fig(?:ure)?s?|ed\s*fig(?:ure)?s?|edf)\.?\s*"
            r"(\d+)(?:([a-z])(?:-([a-z]))?)?\b"
        ),
    ),
    (
        "ed_table",
        re.compile(
            r"(?i)\b(?:ext(?:ended)?\.?\s*data\s+tab(?:le)?s?|ed\s*tab(?:le)?s?)\.?\s*"
            r"(\d+)(?:([a-z])(?:-([a-z]))?)?\b"
        ),
    ),
    (
        "supp_fig",
        re.compile(
            r"(?i)\b(?:"
            r"(?:supp(?:l(?:ementary)?)?\.?\s*|(?:supporting|si)\s+)fig(?:ure)?s?\.?\s*s?\s*"
            r"|sfig(?:ure)?s?\.?\s*"
            r"|fig(?:ure)?s?\.?\s+s\s*"
            r"|fig(?:ure)?\.?s"
            r")(\d+)(?:([a-z])(?:-([a-z]))?)?\b"
        ),
    ),
    (
        "supp_fig",
        re.compile(
            r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*fig(?:ure)?s?\b\.?"
        ),
    ),
    (
        "supp_table",
        re.compile(
            r"(?i)\b(?:"
            r"(?:supp(?:l(?:ementary)?)?\.?\s*|(?:supporting|si)\s+)tab(?:le)?s?\.?\s*s?\s*"
            r"|stab(?:le)?s?\.?\s*"
            r"|tab(?:le)?s?\.?\s+s\s*"
            r"|tab(?:le)?\.?s"
            r")(\d+)(?:([a-z])(?:-([a-z]))?)?\b"
        ),
    ),
    (
        "supp_table",
        re.compile(
            r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*tab(?:le)?s?\b\.?"
        ),
    ),
    (
        "supp_data",
        re.compile(
            r"(?i)\b(?:"
            r"(?:supp(?:l(?:ementary)?)?\.?\s*|supporting\s+)(?:source\s+)?(?:dataset|data\s*set|data)s?\.?\s*(?:file\s+)?s?\s*"
            r"|(?:source\s+)?(?:dataset|data\s*set|data)s?\.?\s+s\s*"
            r"|(?:dataset|data)\.?s"
            r")(\d+)(?:([a-z])(?:-([a-z]))?)?\b"
        ),
    ),
    (
        "supp_data",
        re.compile(
            r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*(?:dataset|data\s*set|data)s?\b\.?"
        ),
    ),
    (
        "fig",
        re.compile(r"(?i)\bfig(?:ure)?s?\.?\s*(\d+)(?:([a-z])(?:-([a-z]))?)?\b"),
    ),
    (
        "table",
        re.compile(r"(?i)\btab(?:le)?s?\.?\s*(\d+)(?:([a-z])(?:-([a-z]))?)?\b"),
    ),
)

# Caption-start heuristic: formal captions begin with a figure/table/dataset
# label followed by punctuation, pipe, paren, or capitalized title text.
_CAPTION_START_RE = re.compile(
    r"(?i)^\s*(?:"
    r"(?:ext(?:ended)?\.?\s*data\s+|ed\s+|supp(?:l(?:ementary)?)?\.?\s+|supporting\s+|si\s+)"
    r"(?:fig(?:ure)?s?|tab(?:le)?s?|dataset|data\s*set|data)\.?\s*s?\d+[a-z]?(?:[-–—][a-z])?"
    r"|(?:fig(?:ure)?s?|tab(?:le)?s?|edf|sfig|stab(?:le)?)\.?\s*s?\d+[a-z]?(?:[-–—][a-z])?"
    r"|(?:dataset|data\s*set|data)\.?\s*s\d+[a-z]?(?:[-–—][a-z])?"
    r"|s\d+[a-z]?\s*(?:fig(?:ure)?s?|tab(?:le)?s?|dataset|data\s*set|data)\.?"
    r")(?:\s*[.:\-|–—(]|\s+[A-Z0-9])"
)

_LOC_IMG_ON_PAGE_RE = re.compile(r"image\s+(\d+)\s+on\s+page\s+(\d+)", re.IGNORECASE)
_LOC_PAGE_NUM_RE = re.compile(r"\bp(?:age)?\.?\s*(\d+)\b", re.IGNORECASE)
_PDF_TABLE_ID_RE = re.compile(r"\bpdf(\d+)-t\d+\b", re.IGNORECASE)


def _normalize_anchor_text(text: str) -> str:
    """Normalize line wraps, underscores, and separator hyphens while keeping panel ranges."""
    s = _SOFT_HYPHEN_WRAP_RE.sub("", text)
    s = _WHITESPACE_UNDERSCORE_RE.sub(" ", s)
    s = _HYPHEN_NORM_RE.sub(
        lambda m: f"{m.group(1)}-{m.group(2)}" if m.group(1) else " ",
        s,
    )
    return s


def extract_anchor_keys(text: str) -> list[str]:
    """Extract canonical anchor keys (specific panel + parent figure/table) from label text.

    Canonical kinds are strictly disjoint:
    ``ed_fig``, ``ed_table``, ``supp_fig``, ``supp_table``, ``supp_data``, ``fig``, ``table``.
    """
    if not text or not _HAS_DIGIT_RE.search(text):
        return []
    masked = _normalize_anchor_text(text)
    if not _QUICK_ANCHOR_HINT_RE.search(masked):
        return []

    ordered_hits: list[tuple[int, int, str]] = []
    for kind, pat in _ANCHOR_PATTERNS:
        spans_to_mask: list[tuple[int, int]] = []
        for m in pat.finditer(masked):
            start = m.start()
            num = m.group(1)
            panel_start = (m.group(2) or "").lower()
            panel_end = (m.group(3) or "").lower()
            local_rank = 0
            if panel_start:
                if panel_end and ord(panel_start) < ord(panel_end) <= ord(panel_start) + 8:
                    for code in range(ord(panel_start), ord(panel_end) + 1):
                        ordered_hits.append((start, local_rank, f"{kind}:{num}{chr(code)}"))
                        local_rank += 1
                else:
                    ordered_hits.append((start, local_rank, f"{kind}:{num}{panel_start}"))
                    local_rank += 1
            ordered_hits.append((start, local_rank, f"{kind}:{num}"))
            spans_to_mask.append(m.span())
        if spans_to_mask:
            chars = list(masked)
            for s, e in spans_to_mask:
                for i in range(s, e):
                    chars[i] = " "
            masked = "".join(chars)

    if not ordered_hits:
        return []
    ordered_hits.sort(key=lambda item: (item[0], item[1]))
    keys: list[str] = []
    seen: set[str] = set()
    for _, _, k in ordered_hits:
        if k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


def build_anchor_indices(
    text_blocks: list[TextBlock] | None,
) -> tuple[dict[str, AnchorHit], dict[str, AnchorHit]]:
    """Build separate ``(caption_index, mention_index)`` maps from PDF text blocks.

    ``caption_index`` maps canonical keys from formal caption headings to
    ``(0-based PDF page, bbox_pdf_pt)``. ``mention_index`` maps canonical keys
    from their first in-text mention in body prose (or cross-references inside
    a caption body) to ``(0-based PDF page, bbox_pdf_pt)``.
    """
    caption_index: dict[str, AnchorHit] = {}
    mention_index: dict[str, AnchorHit] = {}
    for blk in text_blocks or []:
        raw_txt = (blk.text or "").strip()
        if not raw_txt or not _HAS_DIGIT_RE.search(raw_txt):
            continue
        page = int(blk.page)
        bb = (
            (float(blk.bbox[0]), float(blk.bbox[1]), float(blk.bbox[2]), float(blk.bbox[3]))
            if blk.bbox and len(blk.bbox) == 4
            else (0.0, 0.0, 0.0, 0.0)
        )
        hit: AnchorHit = (page, bb)
        # Collapse line breaks so multi-line headings like "Supplementary\nTable S1." match cleanly.
        collapsed = _WHITESPACE_UNDERSCORE_RE.sub(" ", _SOFT_HYPHEN_WRAP_RE.sub("", raw_txt))
        m_cap = _CAPTION_START_RE.match(collapsed)
        if m_cap:
            cap_head = collapsed[: m_cap.end()]
            for k in extract_anchor_keys(cap_head):
                caption_index.setdefault(k, hit)
                mention_index.setdefault(k, hit)
            cap_tail = collapsed[m_cap.end() :]
            if cap_tail:
                for k in extract_anchor_keys(cap_tail):
                    mention_index.setdefault(k, hit)
        else:
            for k in extract_anchor_keys(collapsed):
                mention_index.setdefault(k, hit)
    return caption_index, mention_index


def build_caption_page_index(
    text_blocks: list[TextBlock] | None,
) -> dict[str, AnchorHit]:
    """Map canonical figure/table anchor keys to ``(0-based PDF page, bbox_pdf_pt)``.

    Caption blocks (blocks starting with ``Fig. N`` / ``Table N`` / etc.) take
    strict priority over inline prose references.
    """
    caption_index, mention_index = build_anchor_indices(text_blocks)
    merged = dict(mention_index)
    merged.update(caption_index)
    return merged


def _lookup_keys_in_indices_with_method(
    keys: list[str],
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> tuple[AnchorHit, str] | None:
    """Resolve ``keys`` against formal captions first, then fall back to in-text mentions.

    Returns ``((page, bbox_tuple), method)`` where ``method`` is ``"caption"`` or ``"mention"``.
    """
    for k in keys:
        hit = caption_index.get(k)
        if hit is not None:
            return hit, "caption"
    for k in keys:
        hit = mention_index.get(k)
        if hit is not None:
            return hit, "mention"
    return None


def _lookup_keys_in_indices(
    keys: list[str],
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> AnchorHit | None:
    """Resolve ``keys`` against formal captions first, then fall back to in-text mentions."""
    res = _lookup_keys_in_indices_with_method(keys, caption_index, mention_index)
    return res[0] if res is not None else None


def _extract_table_banner_texts(tbl: ExtractedTable) -> list[str]:
    """Collect candidate banner/title strings from ``tbl.headers`` and first 2 non-empty rows."""
    banners: list[str] = []

    headers = getattr(tbl, "headers", None) or []
    if headers:
        parts = [str(c).strip() for c in headers[:8] if c is not None and str(c).strip()]
        if parts:
            banners.append(" ".join(parts)[:300])

    rows = getattr(tbl, "rows", None) or []
    non_empty_seen = 0
    for row in rows:
        if non_empty_seen >= 2:
            break
        if not row:
            continue
        parts = [str(c).strip() for c in row[:8] if c is not None and str(c).strip()]
        if not parts:
            continue
        non_empty_seen += 1
        banners.append(" ".join(parts)[:300])

    return banners


def _resolve_companion_table_hit_with_method(
    tbl: ExtractedTable,
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> tuple[AnchorHit, str] | None:
    """Anchor a companion table using priority order:
    1. Table name / title / sheet name / source filename stem
    2. Header and first 2 non-empty row banners
    Matching formal PDF captions first, then falling back to first in-text mention.
    """
    source_file = str(getattr(tbl, "source_file", "") or "")
    source_path = str(getattr(tbl, "source_path", "") or "")
    tier1_candidates = [
        str(getattr(tbl, "fig_name", "") or ""),
        str(getattr(tbl, "title", "") or ""),
        str(getattr(tbl, "sheet_name", "") or ""),
        Path(source_file).stem if source_file else "",
        Path(source_path).stem if source_path else "",
    ]
    for cand in tier1_candidates:
        if not cand:
            continue
        keys = extract_anchor_keys(cand)
        if not keys:
            continue
        res = _lookup_keys_in_indices_with_method(keys, caption_index, mention_index)
        if res is not None:
            return res

    for banner in _extract_table_banner_texts(tbl):
        keys = extract_anchor_keys(banner)
        if not keys:
            continue
        res = _lookup_keys_in_indices_with_method(keys, caption_index, mention_index)
        if res is not None:
            return res

    return None


def _resolve_companion_table_hit(
    tbl: ExtractedTable,
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> AnchorHit | None:
    res = _resolve_companion_table_hit_with_method(tbl, caption_index, mention_index)
    return res[0] if res is not None else None


def anchor_tables_to_pdf(
    tables: list[ExtractedTable],
    text_blocks: list[TextBlock] | None,
) -> list[ExtractedTable]:
    """Populate ``pdf_page`` on every ExtractedTable (native PDF + companion Excel/CSV)."""
    if not tables:
        return []
    caption_index, mention_index = build_anchor_indices(text_blocks)
    out: list[ExtractedTable] = []
    for tbl in tables:
        if tbl.pdf_page is not None:
            out.append(tbl)
            continue
        if tbl.source_kind in ("pdf_native", "pdf_plumber", "pdf_text_table"):
            out.append(dataclasses.replace(tbl, pdf_page=int(tbl.source_index)))
            continue
        if tbl.source_kind == "pdf_text_stat":
            # table_extractor uses 1-based page for text_blocks_for_stat; clamp safely
            pg = max(0, int(tbl.source_index) - 1) if int(tbl.source_index) > 0 else 0
            out.append(dataclasses.replace(tbl, pdf_page=pg))
            continue

        hit = _resolve_companion_table_hit(tbl, caption_index, mention_index)
        if hit is not None:
            out.append(dataclasses.replace(tbl, pdf_page=hit[0]))
        else:
            out.append(tbl)
    return out


def _bbox_pdf_dict(bb: tuple[float, float, float, float]) -> dict[str, Any] | None:
    x0, y0, x1, y1 = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return {
        "x0": round(x0, 2),
        "y0": round(y0, 2),
        "x1": round(x1, 2),
        "y1": round(y1, 2),
        "coord_space": "pdf_pt",
    }


def _table_bbox_dict(tbl: ExtractedTable) -> dict[str, Any] | None:
    bb = getattr(tbl, "bbox", None)
    if not isinstance(bb, dict):
        return None
    if tbl.source_kind not in ("pdf_native", "pdf_plumber"):
        return None
    try:
        x0 = float(bb["left"])
        y0 = float(bb["top"])
        x1 = float(bb["right"])
        y1 = float(bb["bottom"])
    except (KeyError, TypeError, ValueError):
        return None
    return _bbox_pdf_dict((x0, y0, x1, y1))


def _norm_key(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _safe_int(v: Any) -> int | None:
    try:
        if isinstance(v, bool) or v is None:
            return None
        return int(v)
    except (TypeError, ValueError):
        return None


def _is_valid_pdf_page(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _is_valid_bbox(v: Any) -> bool:
    if isinstance(v, dict):
        try:
            if all(k in v for k in ("x0", "y0", "x1", "y1")):
                return float(v["x1"]) > float(v["x0"]) and float(v["y1"]) > float(v["y0"])
            if all(k in v for k in ("x", "y")) and ("w" in v or "width" in v) and ("h" in v or "height" in v):
                w = float(v.get("w", v.get("width", 0)))
                h = float(v.get("h", v.get("height", 0)))
                return w > 0 and h > 0
        except (TypeError, ValueError):
            return False
    if isinstance(v, (list, tuple)) and len(v) == 4:
        try:
            nums = [float(x) for x in v]
            return nums[2] > nums[0] and nums[3] > nums[1]
        except (TypeError, ValueError):
            return False
    return False


def _strip_table_label_variants(s: str) -> list[str]:
    """Generate normalized table-label lookup variants for strings like 'Table Sheet1 #2'."""
    raw = (s or "").strip()
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        nk = _norm_key(val)
        if nk and nk not in seen:
            seen.add(nk)
            out.append(nk)

    _add(raw)
    no_prefix = re.sub(r"(?i)^table\s+", "", raw).strip()
    _add(no_prefix)
    no_suffix = re.sub(r"\s*#\d+\s*$", "", no_prefix).strip()
    _add(no_suffix)
    # Handle "filename.xlsx :: SheetName!B4" or "filename.xlsx::SheetName!B4"
    if "::" in raw:
        file_part, sheet_part = raw.split("::", 1)
        sheet_clean = sheet_part.split("!", 1)[0].strip()
        file_clean = file_part.strip()
        if file_clean and sheet_clean:
            _add(f"{file_clean}::{sheet_clean}")
            _add(f"{Path(file_clean).name}::{sheet_clean}")
            _add(f"{Path(file_clean).stem}::{sheet_clean}")
        if sheet_clean:
            _add(sheet_clean)
    elif "!" in raw:
        sheet_clean = raw.split("!", 1)[0].strip()
        if sheet_clean:
            _add(sheet_clean)
    return out


_COMPANION_CHANNEL_DETECTORS = frozenset(
    {
        "xlsx_xml_formula_forensics",
        "table_highlight_focus",
        "table_relationships",
        "table_benford",
        "table_outlier",
        "table_round_bias",
        "table_near_duplicate_row",
        "source_data_consistency",
    }
)
_COMPANION_SOURCE_KINDS = frozenset({"xlsx", "xlsm", "xls", "csv", "tsv", "json"})

# (page, optional bbox dict, anchor_method, optional bbox_kind)
TableAnchorEntry = tuple[int, dict[str, Any] | None, str, str | None]


def _parse_evidence_json(evidence: str) -> dict[str, Any]:
    txt = (evidence or "").lstrip()
    if not txt.startswith("{"):
        return {}
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _is_unanchored_companion_page_zero(
    det: str,
    raw: dict[str, Any],
    ev_json: dict[str, Any],
    location: str,
    has_bbox: bool,
    companion_table_ids: set[str],
) -> bool:
    """Detect legacy hardcoded ``raw['page'] == 0`` placeholders on companion findings (B2).

    Returns True only when ``page == 0`` is an unanchored companion default
    (no valid bbox, no ``pdf{N}-t`` / ``pdf_tables`` anchor, and carries companion
    ``file``/``sheet``/``source_kind`` or references a companion table).
    """
    if det not in _COMPANION_CHANNEL_DETECTORS:
        return False
    page_val = raw.get("page")
    if isinstance(page_val, bool) or page_val != 0:
        return False
    if has_bbox:
        return False

    merged = {**ev_json, **raw} if ev_json else raw
    if str(merged.get("check") or "") == "raw_replicate_vs_pdf_summary":
        return False

    pdf_tables_list = merged.get("pdf_tables")
    if isinstance(pdf_tables_list, list) and any(str(x or "").strip() for x in pdf_tables_list):
        return False

    for s in (
        str(merged.get("table_id") or ""),
        str(merged.get("left_table") or ""),
        str(merged.get("table") or ""),
        location,
    ):
        if s and _PDF_TABLE_ID_RE.search(s):
            return False

    if any(
        str(merged.get(k) or "").strip()
        for k in ("file", "source_file", "filename", "sheet", "sheet_name")
    ):
        return True

    if str(merged.get("source_kind") or "").lower() in _COMPANION_SOURCE_KINDS:
        return True

    tid = _norm_key(str(merged.get("table_id") or ""))
    if tid and tid in companion_table_ids:
        return True

    return False


def enrich_findings_with_locations(findings: list[Finding], doc: ParsedDoc) -> list[Finding]:
    """Attach PDF ``bbox`` / ``bbox_a`` / ``bbox_b`` and companion-table ``page`` to Findings.

    Never drops a finding or overwrites an already-present valid PDF page/bbox;
    returns a new list of Findings.
    """
    if not findings:
        return []

    img_bbox_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for im in doc.images or []:
        bb = getattr(im, "bbox", None)
        if bb is not None and len(bb) == 4:
            bb_dict = _bbox_pdf_dict(bb)
            if bb_dict is not None:
                img_bbox_by_key[(int(im.page), int(im.index))] = bb_dict

    caption_index, mention_index = build_anchor_indices(doc.text_blocks)
    doc_tables = list(doc.tables or [])

    # Count bare keys across ALL doc.tables (anchored + unanchored) so shared names
    # like "Sheet1" or multi-table "Table #1" never mis-resolve across workbooks (M3).
    sheet_name_counts: dict[str, int] = {}
    fig_name_counts: dict[str, int] = {}
    fig_in_sheet_counts: dict[str, int] = {}
    table_id_counts: dict[str, int] = {}
    has_text_stat = False
    companion_table_ids: set[str] = set()

    for tbl in doc_tables:
        if str(getattr(tbl, "source_kind", "") or "") == "pdf_text_stat":
            has_text_stat = True
        if str(getattr(tbl, "source_kind", "") or "") in _COMPANION_SOURCE_KINDS:
            tid_k = _norm_key(str(getattr(tbl, "table_id", "") or ""))
            if tid_k:
                companion_table_ids.add(tid_k)
        for nk_map, raw_val in (
            (table_id_counts, str(getattr(tbl, "table_id", "") or "")),
            (sheet_name_counts, str(getattr(tbl, "sheet_name", "") or "")),
            (fig_name_counts, str(getattr(tbl, "fig_name", "") or "")),
        ):
            nk = _norm_key(raw_val)
            if nk:
                nk_map[nk] = nk_map.get(nk, 0) + 1
        fn = str(getattr(tbl, "fig_name", "") or "")
        sn = str(getattr(tbl, "sheet_name", "") or "")
        if fn and sn:
            fis = _norm_key(f"{fn} in {sn}")
            fig_in_sheet_counts[fis] = fig_in_sheet_counts.get(fis, 0) + 1

    # Map table identifiers / unique sheet names / composite file::sheet -> TableAnchorEntry
    table_anchor_map: dict[str, TableAnchorEntry] = {}
    # Composite (file, sheet) anchor map (separate so method is explicitly "file_sheet")
    file_sheet_anchor_map: dict[str, TableAnchorEntry] = {}
    # Per-file tracking across ALL tables (including unanchored ones!) for safe M3 fallback
    file_table_records: dict[str, list[tuple[str, int | None, TableAnchorEntry | None]]] = {}
    unanchored_file_sheets: set[tuple[str, str]] = set()
    unanchored_unique_sheets: set[str] = set()

    safe_idx = 0
    for t_index, tbl in enumerate(doc_tables):
        is_text_stat = str(getattr(tbl, "source_kind", "") or "") == "pdf_text_stat"
        cur_safe_idx = safe_idx
        if not is_text_stat:
            safe_idx += 1

        is_pdf_native = tbl.source_kind in ("pdf_native", "pdf_plumber", "pdf_text_table")
        pg = getattr(tbl, "pdf_page", None)
        if pg is None and is_pdf_native:
            pg = int(tbl.source_index)

        t_bbox = _table_bbox_dict(tbl)
        anchor_method = "pdf_table_id" if is_pdf_native else "caption"
        bbox_kind: str | None = None

        if not is_pdf_native and (pg is None or t_bbox is None):
            hit_res = _resolve_companion_table_hit_with_method(tbl, caption_index, mention_index)
            if hit_res is not None:
                hit, hit_method = hit_res
                if pg is None:
                    pg = hit[0]
                    anchor_method = hit_method
                if t_bbox is None and hit[0] == pg:
                    t_bbox = _bbox_pdf_dict(hit[1])
                    if t_bbox is not None:
                        bbox_kind = "caption"
                        anchor_method = hit_method

        fig_name = str(getattr(tbl, "fig_name", "") or "")
        sheet_name = str(getattr(tbl, "sheet_name", "") or "")
        tbl_title = str(getattr(tbl, "title", "") or "")
        sheet_nk = _norm_key(sheet_name)

        src_keys: list[str] = []
        for src in (str(getattr(tbl, "source_file", "") or ""), str(getattr(tbl, "source_path", "") or "")):
            if not src:
                continue
            p = Path(src)
            for fk in (p.name, p.stem, src):
                fk_nk = _norm_key(fk)
                if fk_nk and fk_nk not in src_keys:
                    src_keys.append(fk_nk)

        if pg is None:
            for fk_nk in src_keys:
                file_table_records.setdefault(fk_nk, []).append((sheet_nk, None, None))
                if sheet_nk:
                    unanchored_file_sheets.add((fk_nk, sheet_nk))
            if sheet_nk and sheet_name_counts.get(sheet_nk, 0) == 1:
                unanchored_unique_sheets.add(sheet_nk)
            continue

        entry: TableAnchorEntry = (int(pg), t_bbox, anchor_method, bbox_kind)
        for fk_nk in src_keys:
            file_table_records.setdefault(fk_nk, []).append((sheet_nk, int(pg), entry))

        tid_nk = _norm_key(str(tbl.table_id or ""))
        if tid_nk and table_id_counts.get(tid_nk, 0) == 1:
            table_anchor_map.setdefault(tid_nk, entry)

        fn_nk = _norm_key(fig_name)
        if fn_nk and fig_name_counts.get(fn_nk, 0) == 1:
            table_anchor_map.setdefault(fn_nk, entry)

        title_nk = _norm_key(tbl_title)
        if title_nk and len(doc_tables) == 1:
            table_anchor_map.setdefault(title_nk, entry)

        # Bare sheet_name and Table {sheet_name} #N only when strictly unique across doc.tables (M3)
        if sheet_nk and sheet_name_counts.get(sheet_nk, 0) == 1:
            table_anchor_map.setdefault(sheet_nk, entry)
            if not is_text_stat:
                table_anchor_map.setdefault(_norm_key(f"Table {sheet_name} #{cur_safe_idx + 1}"), entry)
            if not has_text_stat:
                table_anchor_map.setdefault(_norm_key(f"Table {sheet_name} #{t_index + 1}"), entry)

        if fig_name and sheet_name:
            fis_nk = _norm_key(f"{fig_name} in {sheet_name}")
            if fig_in_sheet_counts.get(fis_nk, 0) == 1:
                table_anchor_map.setdefault(fis_nk, entry)
                table_anchor_map.setdefault(_norm_key(f"Fig {fig_name} in {sheet_name}"), entry)

        # Bare "Table #N" only when strictly unique across doc.tables (single-table document)
        if len(doc_tables) == 1:
            table_anchor_map.setdefault(_norm_key(f"Table #{t_index + 1}"), entry)

        if sheet_name:
            fs_entry: TableAnchorEntry = (int(pg), t_bbox, "file_sheet", bbox_kind)
            for fk_nk in src_keys:
                file_sheet_anchor_map.setdefault(_norm_key(f"{fk_nk}::{sheet_name}"), fs_entry)

    # Safe file-level fallback map (M3): ONLY include a file when EVERY table from
    # that file is anchored AND all resolve to the EXACT same PDF page.
    file_anchor_map: dict[str, TableAnchorEntry] = {}
    for fk_nk, recs in file_table_records.items():
        if not recs:
            continue
        if any(pg_val is None for _, pg_val, _ in recs):
            continue
        pages = {pg_val for _, pg_val, _ in recs if pg_val is not None}
        if len(pages) == 1:
            first_entry = recs[0][2]
            if first_entry is not None:
                file_anchor_map[fk_nk] = (first_entry[0], first_entry[1], "file_fallback", first_entry[3])

    def _lookup_img_bbox(page: int | None, idx: int | None) -> dict[str, Any] | None:
        if page is None or idx is None:
            return None
        hit = img_bbox_by_key.get((page, idx))
        if hit is not None:
            return hit
        if page > 0:
            return img_bbox_by_key.get((page - 1, idx))
        return None

    def _resolve_table_anchor(
        raw: dict[str, Any],
        ev_json: dict[str, Any],
        location: str,
        title: str,
    ) -> tuple[int | None, dict[str, Any] | None, str | None, str | None]:
        merged = {**ev_json, **raw} if ev_json else raw

        # 1. Explicit pdf{page}-t{i} table id
        pdf_id_candidates: list[str] = [
            str(merged.get("table_id") or ""),
            str(merged.get("left_table") or ""),
            str(merged.get("table") or ""),
            location,
        ]
        pdf_tables_list = merged.get("pdf_tables")
        if isinstance(pdf_tables_list, list):
            pdf_id_candidates.extend(str(x) for x in pdf_tables_list[:4] if x)
        for s in pdf_id_candidates:
            m = _PDF_TABLE_ID_RE.search(s)
            if m:
                pg = int(m.group(1))
                existing = table_anchor_map.get(_norm_key(m.group(0)))
                return pg, (existing[1] if existing is not None else None), "pdf_table_id", None

        # 2. Composite (file, sheet) lookup first so multi-sheet workbooks hit the exact sheet
        file_val = str(merged.get("file") or merged.get("source_file") or merged.get("filename") or "").strip()
        sheet_val = str(merged.get("sheet") or merged.get("sheet_name") or "").strip()
        loc_host = re.split(r"[,;↔]", location or "", maxsplit=1)[0].strip()

        # Infer (file, sheet) from "file.xlsx :: Sheet!B4" in location if absent from raw
        loc_file_val = ""
        loc_sheet_val = ""
        if "::" in loc_host:
            fp_part, sp_part = loc_host.split("::", 1)
            loc_file_val = fp_part.strip()
            loc_sheet_val = sp_part.split("!", 1)[0].strip()

        eff_file = file_val or loc_file_val
        eff_sheet = sheet_val or loc_sheet_val
        eff_sheet_nk = _norm_key(eff_sheet)

        is_known_unanchored_sheet = False
        if eff_file and eff_sheet_nk:
            for fk in (eff_file, Path(eff_file).name, Path(eff_file).stem):
                fk_nk = _norm_key(fk)
                if (fk_nk, eff_sheet_nk) in unanchored_file_sheets:
                    is_known_unanchored_sheet = True
                    break
        elif eff_sheet_nk and eff_sheet_nk in unanchored_unique_sheets:
            is_known_unanchored_sheet = True

        if eff_file and eff_sheet:
            for fk in (eff_file, Path(eff_file).name, Path(eff_file).stem):
                comp_key = _norm_key(f"{fk}::{eff_sheet}")
                if comp_key in file_sheet_anchor_map:
                    return file_sheet_anchor_map[comp_key]

        # 3. Direct table_anchor_map lookup across specific table/sheet/fig metadata fields
        direct_fields: list[str] = [
            str(merged.get(field) or "")
            for field in (
                "table_id",
                "fig_name",
                "left_table",
                "table",
                "table_name",
                "sheet",
                "sheet_name",
                "right_table",
            )
        ]
        for list_field in ("tables", "source_tables", "pdf_tables"):
            vals = merged.get(list_field)
            if isinstance(vals, list):
                direct_fields.extend(str(x) for x in vals[:4] if x)

        for val in direct_fields:
            if not val:
                continue
            for nk in _strip_table_label_variants(val):
                if nk in file_sheet_anchor_map:
                    return file_sheet_anchor_map[nk]
                if nk in table_anchor_map:
                    return table_anchor_map[nk]

        # 4. Location host prefix lookup (handles "Table Sheet1 #1, col 2", "file.xlsx :: Sheet!B4", etc.)
        for nk in _strip_table_label_variants(loc_host):
            if nk in file_sheet_anchor_map:
                return file_sheet_anchor_map[nk]
            if nk in table_anchor_map:
                return table_anchor_map[nk]

        # 5. Anchor-key lookup (formal captions first, then in-text mentions) across metadata, location, title.
        # If this finding targets a distinct unanchored sheet of a workbook, do NOT bleed the parent
        # workbook filename's anchor key onto the unrelated sheet (M3).
        anchor_text_candidates: list[str] = [
            str(merged.get("fig_name") or ""),
            str(merged.get("fig_key") or ""),
            eff_sheet,
            str(merged.get("left_table") or ""),
            str(merged.get("table") or ""),
        ]
        if not is_known_unanchored_sheet:
            anchor_text_candidates.append(eff_file)
            anchor_text_candidates.append(location)
        else:
            # Strip workbook filename prefix before "::" so only sheet-local text is inspected
            loc_after_file = loc_host.split("::", 1)[1] if "::" in loc_host else ""
            if loc_after_file:
                anchor_text_candidates.append(loc_after_file)
        anchor_text_candidates.append(title)
        for list_field in ("si_fig_keys", "source_tables", "tables"):
            vals = merged.get(list_field)
            if isinstance(vals, list):
                anchor_text_candidates.extend(str(x) for x in vals[:4] if x)

        for txt in anchor_text_candidates:
            if not txt:
                continue
            keys = extract_anchor_keys(txt)
            if not keys:
                continue
            hit_res = _lookup_keys_in_indices_with_method(keys, caption_index, mention_index)
            if hit_res is not None:
                hit, hit_method = hit_res
                tbb = _bbox_pdf_dict(hit[1])
                return hit[0], tbb, hit_method, ("caption" if tbb is not None else None)

        # 6. Safe workbook/CSV filename fallback in file_anchor_map (M3 / R2-m4):
        # Never apply when the finding targets a known distinct unanchored sheet,
        # and only use keys derived from an explicit file field or 'file :: sheet' host.
        if not is_known_unanchored_sheet and eff_file:
            for fk in (eff_file, Path(eff_file).name, Path(eff_file).stem):
                nk = _norm_key(fk)
                if nk and nk in file_anchor_map:
                    return file_anchor_map[nk]

        return None, None, None, None

    out: list[Finding] = []
    for f in findings:
        raw = dict(f.raw) if isinstance(f.raw, dict) else {}
        changed = False
        det = str(f.detector or "")

        # A. Image pair findings -> enrich bbox_a & bbox_b
        ia_d = raw.get("image_a") if isinstance(raw.get("image_a"), dict) else None
        ib_d = raw.get("image_b") if isinstance(raw.get("image_b"), dict) else None
        if ia_d is not None or ib_d is not None:
            pa = _safe_int((ia_d or {}).get("page", raw.get("page_a")))
            ia = _safe_int((ia_d or {}).get("index", raw.get("image_index_a")))
            pb = _safe_int((ib_d or {}).get("page", raw.get("page_b")))
            ib = _safe_int((ib_d or {}).get("index", raw.get("image_index_b")))
            if "bbox_a" not in raw:
                bba = _lookup_img_bbox(pa, ia)
                if bba is not None:
                    raw["bbox_a"] = bba
                    changed = True
            if "bbox_b" not in raw:
                bbb = _lookup_img_bbox(pb, ib)
                if bbb is not None:
                    raw["bbox_b"] = bbb
                    changed = True
        elif img_bbox_by_key and det in (
            "image_forensics",
            "image_sift_copymove",
            "image_noise_inconsistency",
            "ai_generated_figure",
            "panel_duplicate",
            "image_statistics",
            "chart_data_extract",
        ):
            if "bbox" not in raw and not raw.get("regions"):
                p = _safe_int(raw.get("page"))
                idx = _safe_int(raw.get("index", raw.get("image_index")))
                if p is None or idx is None:
                    m_img = _LOC_IMG_ON_PAGE_RE.search(f.location or "")
                    if m_img:
                        idx = int(m_img.group(1)) - 1
                        p = int(m_img.group(2))
                bb = _lookup_img_bbox(p, idx)
                if bb is not None:
                    raw["bbox"] = bb
                    changed = True

        # B. Table / companion Excel findings -> resolve PDF page & bbox anchor
        if det.startswith("table_") or det in (
            "source_data_consistency",
            "xlsx_xml_formula_forensics",
            "figure_table_consistency",
        ):
            has_bbox = _is_valid_bbox(raw.get("bbox"))
            ev_json = _parse_evidence_json(f.evidence or "")
            is_placeholder_zero = _is_unanchored_companion_page_zero(
                det,
                raw,
                ev_json,
                f.location or "",
                has_bbox,
                companion_table_ids,
            )
            has_page = _is_valid_pdf_page(raw.get("page")) and not is_placeholder_zero
            if not has_page or not has_bbox:
                pg, tbb, method, bbox_kind = _resolve_table_anchor(raw, ev_json, f.location or "", f.title or "")
                if not has_page:
                    if pg is not None:
                        raw["page"] = pg
                        changed = True
                        if method is not None:
                            raw["anchor_method"] = method
                    elif is_placeholder_zero:
                        # Clear legacy hardcoded page=0 when companion sheet is unanchorable (abstention)
                        raw["page"] = None
                        changed = True
                if not has_bbox and tbb is not None:
                    if not has_page or pg == raw.get("page"):
                        raw["bbox"] = tbb
                        changed = True
                        if method is not None and "anchor_method" not in raw:
                            raw["anchor_method"] = method
                        if bbox_kind is not None:
                            raw["bbox_kind"] = bbox_kind

        if changed:
            out.append(dataclasses.replace(f, raw=raw))
        else:
            out.append(f)
    return out
