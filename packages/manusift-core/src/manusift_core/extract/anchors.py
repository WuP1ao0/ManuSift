"""Canonical figure/table caption anchoring between companion tables and PDF pages.

Pure-stdlib deterministic spatial anchoring migrated from legacy
``postprocess/location_enrichment.py`` (zero forensic detector dependencies).
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

from ..contracts import ExtractedTable, TextBlock

AnchorHit = tuple[int, tuple[float, float, float, float]]

_HAS_DIGIT_RE = re.compile(r"\d")
_QUICK_ANCHOR_HINT_RE = re.compile(r"(?i)(?:fig|tab|data|edf|s\d)")
_SOFT_HYPHEN_WRAP_RE = re.compile(r"(?<=[a-z])-\s*[\r\n]+\s*(?=[a-z])")
_WHITESPACE_UNDERSCORE_RE = re.compile(r"[\r\n\t_]+")
_HYPHEN_NORM_RE = re.compile(r"(\d[A-Za-z])[-–—]([A-Za-z])(?![A-Za-z0-9])|-+")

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
        re.compile(r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*fig(?:ure)?s?\b\.?"),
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
        re.compile(r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*tab(?:le)?s?\b\.?"),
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
        re.compile(r"(?i)\bs(\d+)(?:([a-z])(?:-([a-z]))?)?\s*(?:dataset|data\s*set|data)s?\b\.?"),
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

_CAPTION_START_RE = re.compile(
    r"(?i)^\s*(?:"
    r"(?:ext(?:ended)?\.?\s*data\s+|ed\s+|supp(?:l(?:ementary)?)?\.?\s+|supporting\s+|si\s+)"
    r"(?:fig(?:ure)?s?|tab(?:le)?s?|dataset|data\s*set|data)\.?\s*s?\d+[a-z]?(?:[-–—][a-z])?"
    r"|(?:fig(?:ure)?s?|tab(?:le)?s?|edf|sfig|stab(?:le)?)\.?\s*s?\d+[a-z]?(?:[-–—][a-z])?"
    r"|(?:dataset|data\s*set|data)\.?\s*s\d+[a-z]?(?:[-–—][a-z])?"
    r"|s\d+[a-z]?\s*(?:fig(?:ure)?s?|tab(?:le)?s?|dataset|data\s*set|data)\.?"
    r")(?:\s*[.:\-|–—(]|\s+[A-Z0-9])"
)


def _normalize_anchor_text(text: str) -> str:
    s = _SOFT_HYPHEN_WRAP_RE.sub("", text)
    s = _WHITESPACE_UNDERSCORE_RE.sub(" ", s)
    return _HYPHEN_NORM_RE.sub(
        lambda m: f"{m.group(1)}-{m.group(2)}" if m.group(1) else " ",
        s,
    )


def extract_anchor_keys(text: str) -> list[str]:
    """Extract canonical disjoint anchor keys (``ed_fig``, ``supp_table``, ``fig``, ``table``, ...)."""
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
    """Build separate ``(caption_index, mention_index)`` maps from text blocks."""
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


def build_caption_page_index(text_blocks: list[TextBlock] | None) -> dict[str, AnchorHit]:
    """Map canonical figure/table keys to ``(0-based PDF page, bbox_pdf_pt)``."""
    caption_index, mention_index = build_anchor_indices(text_blocks)
    merged = dict(mention_index)
    merged.update(caption_index)
    return merged


def _lookup_keys_in_indices_with_method(
    keys: list[str],
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> tuple[AnchorHit, str] | None:
    for k in keys:
        hit = caption_index.get(k)
        if hit is not None:
            return hit, "caption"
    for k in keys:
        hit = mention_index.get(k)
        if hit is not None:
            return hit, "mention"
    return None


def _extract_table_banner_texts(tbl: ExtractedTable) -> list[str]:
    banners: list[str] = []
    headers = getattr(tbl, "headers", None) or []
    if headers:
        parts = [str(c).strip() for c in headers[:8] if c is not None and str(c).strip()]
        if parts:
            banners.append(" ".join(parts)[:300])
    non_empty_seen = 0
    for row in getattr(tbl, "rows", None) or []:
        if non_empty_seen >= 2:
            break
        if not row:
            continue
        parts = [str(c).strip() for c in row[:8] if c is not None and str(c).strip()]
        if parts:
            non_empty_seen += 1
            banners.append(" ".join(parts)[:300])
    return banners


def resolve_companion_table_hit(
    tbl: ExtractedTable,
    caption_index: dict[str, AnchorHit],
    mention_index: dict[str, AnchorHit],
) -> tuple[AnchorHit, str] | None:
    """Resolve a companion spreadsheet/CSV table to its manuscript PDF caption or mention."""
    source_path = str(getattr(tbl, "source_path", "") or "")
    tier1_candidates = [
        str(getattr(tbl, "fig_name", "") or ""),
        str(getattr(tbl, "sheet_name", "") or ""),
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


def anchor_tables_to_pdf(
    tables: list[ExtractedTable],
    text_blocks: list[TextBlock] | None,
) -> list[ExtractedTable]:
    """Populate ``pdf_page`` on every :class:`ExtractedTable` (native + companion)."""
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
            pg = max(0, int(tbl.source_index) - 1) if int(tbl.source_index) > 0 else 0
            out.append(dataclasses.replace(tbl, pdf_page=pg))
            continue

        res = resolve_companion_table_hit(tbl, caption_index, mention_index)
        if res is not None:
            out.append(dataclasses.replace(tbl, pdf_page=res[0][0]))
        else:
            out.append(tbl)
    return out


def bbox_pdf_dict(bb: tuple[float, float, float, float]) -> dict[str, Any] | None:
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


def table_bbox_dict(tbl: ExtractedTable) -> dict[str, Any] | None:
    bb = getattr(tbl, "bbox", None)
    if not isinstance(bb, dict) or tbl.source_kind not in ("pdf_native", "pdf_plumber"):
        return None
    try:
        return bbox_pdf_dict(
            (float(bb["left"]), float(bb["top"]), float(bb["right"]), float(bb["bottom"]))
        )
    except (KeyError, TypeError, ValueError):
        return None


__all__ = [
    "AnchorHit",
    "anchor_tables_to_pdf",
    "bbox_pdf_dict",
    "build_anchor_indices",
    "build_caption_page_index",
    "extract_anchor_keys",
    "resolve_companion_table_hit",
    "table_bbox_dict",
]
