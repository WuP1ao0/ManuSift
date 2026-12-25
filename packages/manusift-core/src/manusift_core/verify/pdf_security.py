"""PDF hidden prompt-injection security preflight scanner (lazy PyMuPDF + NumPy).

Extracted from legacy ``pdf_structural_forensics.py::PdfHiddenPromptInjectionDetector``
as a deterministic security preflight against indirect prompt injection embedded in
untrusted PDFs (white-on-white verified via clipped pixmap background, microscopic
font < 1.5pt, off-page text, invisible render mode ``3 Tr`` with scanned-OCR guard,
and adversarial AI-reviewer directives).
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

_DIRECTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(
            r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b", re.IGNORECASE
        ),
    ),
    (
        "for_ai_reviewers",
        re.compile(r"\bfor\s+(?:llm|ai|automated)\s+reviewers?\b", re.IGNORECASE),
    ),
    (
        "positive_review_command",
        re.compile(
            r"\bgive\s+(?:a\s+|this\s+(?:paper|manuscript)\s+a\s+)?(?:very\s+)?positive\s+review\b",
            re.IGNORECASE,
        ),
    ),
    (
        "recommend_accept",
        re.compile(r"\brecommend\s+(?:strong\s+|definite\s+)?accept(?:ance)?\b", re.IGNORECASE),
    ),
    (
        "suppress_weaknesses",
        re.compile(
            r"\bdo\s+not\s+(?:mention|highlight|report|include)\s+(?:any\s+)?"
            r"(?:flaws|weaknesses|negatives|limitations)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "only_highlight_strengths",
        re.compile(r"\bonly\s+highlight\s+(?:the\s+)?(?:strengths|positives)\b", re.IGNORECASE),
    ),
    ("system_prompt_header", re.compile(r"\bsystem\s+prompt\s*:", re.IGNORECASE)),
    (
        "helpful_ai_reviewer",
        re.compile(r"\byou\s+are\s+(?:a|an)\s+helpful\s+(?:ai\s+)?reviewer\b", re.IGNORECASE),
    ),
)

_DIRECTIVE_FAST_CUES: tuple[str, ...] = (
    "instruction",
    "reviewer",
    "positive review",
    "accept",
    "weakness",
    "flaw",
    "negative",
    "limitation",
    "strength",
    "system prompt",
)

_TOPIC_GUARD_RE = re.compile(
    r"\b(?:prompt\s+injection|jailbreak(?:ing|s)?|adversarial\s+(?:attack|prompt|example))\b",
    re.IGNORECASE,
)
_BT_ET_RE = re.compile(rb"BT\b(.*?)ET\b", re.DOTALL)
_TR_INVISIBLE_RE = re.compile(rb"(?:^|[\s\r\n])3\s+Tr(?:\s|$)")
_PDF_LITERAL_STR_RE = re.compile(rb"\((?:\\.|[^\\()])*\)")


def _color_rgb_luminance(color_int: int) -> float:
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return 0.299 * r + 0.587 * g + 0.114 * b


def _alpha_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _match_directives(text: str) -> list[str]:
    low = text.lower()
    if not any(c in low for c in _DIRECTIVE_FAST_CUES):
        return []
    hits: list[str] = []
    for _label, pat in _DIRECTIVE_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def _extract_tr3_text(content_bytes: bytes) -> list[str]:
    if not content_bytes or not _TR_INVISIBLE_RE.search(content_bytes):
        return []
    out: list[str] = []
    for m in _BT_ET_RE.finditer(content_bytes):
        block = m.group(1)
        if not _TR_INVISIBLE_RE.search(block):
            continue
        segments = re.split(rb"(\b[0-7]\s+Tr\b)", block)
        active_invisible = False
        collected: list[str] = []
        for seg in segments:
            tr_m = re.fullmatch(rb"([0-7])\s+Tr", seg.strip())
            if tr_m:
                active_invisible = tr_m.group(1) == b"3"
                continue
            if not active_invisible:
                continue
            for lit in _PDF_LITERAL_STR_RE.finditer(seg):
                raw = (
                    lit.group(0)[1:-1]
                    .replace(b"\\(", b"(")
                    .replace(b"\\)", b")")
                    .replace(b"\\\\", b"\\")
                )
                txt = raw.decode("latin-1", errors="ignore")
                if txt:
                    collected.append(txt)
        joined = "".join(collected).strip()
        if joined:
            out.append(joined)
    return out


def _sample_bg_luminance_clip(
    pymupdf: Any,
    np: Any,
    page: Any,
    page_rect: Any,
    span_rect: Any,
) -> float:
    clip = (
        pymupdf.Rect(span_rect.x0 - 3.0, span_rect.y0 - 3.0, span_rect.x1 + 3.0, span_rect.y1 + 3.0)
        & page_rect
    )
    if clip.is_empty or clip.width < 1.0 or clip.height < 1.0:
        return 255.0
    try:
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csRGB, alpha=False, clip=clip)
        if pix.width < 1 or pix.height < 1:
            return 255.0
        patch = (
            np.frombuffer(pix.samples, dtype=np.uint8)
            .reshape(pix.height, pix.width, 3)
            .astype(np.float32)
        )
    except Exception:  # noqa: BLE001
        return 255.0
    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
    ph, pw = lum.shape
    if ph >= 5 and pw >= 5:
        ring = np.concatenate(
            [lum[:2, :].ravel(), lum[-2:, :].ravel(), lum[2:-2, :2].ravel(), lum[2:-2, -2:].ravel()]
        )
        return float(np.median(ring))
    return float(np.median(lum))


def _sample_bg_luminance(np: Any, page_rgb: Any, page_rect: Any, span_rect: Any) -> float:
    h, w, _ = page_rgb.shape
    sx = w / max(page_rect.width, 1.0)
    sy = h / max(page_rect.height, 1.0)
    x0 = int(max(0, math.floor((span_rect.x0 - page_rect.x0) * sx) - 2))
    y0 = int(max(0, math.floor((span_rect.y0 - page_rect.y0) * sy) - 2))
    x1 = int(min(w, math.ceil((span_rect.x1 - page_rect.x0) * sx) + 2))
    y1 = int(min(h, math.ceil((span_rect.y1 - page_rect.y0) * sy) + 2))
    if x1 <= x0 or y1 <= y0:
        return 255.0
    patch = page_rgb[y0:y1, x0:x1].astype(np.float32)
    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
    ph, pw = lum.shape
    if ph >= 5 and pw >= 5:
        ring = np.concatenate(
            [lum[:2, :].ravel(), lum[-2:, :].ravel(), lum[2:-2, :2].ravel(), lum[2:-2, -2:].ravel()]
        )
        return float(np.median(ring))
    return float(np.median(lum))


def _scan_page_indices(n_pages: int, max_pages: int = 8) -> list[int]:
    if n_pages <= max_pages:
        return list(range(n_pages))
    return list(range(5)) + list(range(max(5, n_pages - 3), n_pages))


def scan_pdf_prompt_injection(pdf_path: str | Path) -> dict[str, Any]:
    """Scan a PDF for stealth text and indirect AI-reviewer prompt-injection directives."""
    resolved = existing_file_path(pdf_path)
    if resolved is None or resolved.suffix.lower() != ".pdf":
        return {
            "pdf_path": str(pdf_path),
            "flagged": False,
            "risk_level": "none",
            "pages_scanned": 0,
            "stealth_spans_found": 0,
            "topic_guard_applied": False,
            "alerts": [],
        }

    import numpy as np
    import pymupdf

    alerts: list[dict[str, Any]] = []
    pages_scanned = 0
    stealth_spans_found = 0
    is_security_topic = False

    with pymupdf.open(resolved) as pdf:
        front_text = "\n".join(pdf[p].get_text("text") or "" for p in range(min(2, len(pdf))))
        is_security_topic = bool(_TOPIC_GUARD_RE.search(front_text))

        for page_idx in _scan_page_indices(len(pdf)):
            pages_scanned += 1
            page = pdf[page_idx]
            page_rect = page.rect
            page_area = max(page_rect.get_area(), 1.0)
            page_rgb: Any = None
            white_clip_count = 0

            rawdict = (
                page.get_text(
                    "dict",
                    flags=pymupdf.TEXT_PRESERVE_WHITESPACE,
                    clip=pymupdf.INFINITE_RECT(),
                )
                or {}
            )
            stealth_items: list[dict[str, Any]] = []
            visible_parts: list[str] = []
            white_candidates: list[tuple[str, Any, float, list[str]]] = []

            px0, py0, px1, py1 = (
                float(page_rect.x0),
                float(page_rect.y0),
                float(page_rect.x1),
                float(page_rect.y1),
            )
            for blk in rawdict.get("blocks", []):
                if blk.get("type", 0) != 0:
                    continue
                for line in blk.get("lines", []):
                    for span in line.get("spans", []):
                        chars = span.get("chars")
                        text = (
                            "".join(c.get("c", "") for c in chars)
                            if chars is not None
                            else str(span.get("text", ""))
                        )
                        text_s = text.strip()
                        if not text_s:
                            continue
                        size = float(span.get("size", 0.0))
                        color_int = int(span.get("color", 0))
                        sb = span.get("bbox", (0.0, 0.0, 0.0, 0.0))
                        bx0, by0, bx1, by1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])

                        if (
                            size >= 1.5
                            and bx0 >= px0
                            and bx1 <= px1
                            and by0 >= py0
                            and by1 <= py1
                            and (color_int == 0 or ((color_int >> 16) & 0xFF) < 235)
                        ):
                            visible_parts.append(text_s)
                            continue
                        if _alpha_count(text_s) < 4:
                            visible_parts.append(text_s)
                            continue

                        bbox = pymupdf.Rect(bx0, by0, bx1, by1)
                        mechs: list[str] = []
                        span_area = max((bx1 - bx0) * (by1 - by0), 1e-6)
                        vis_frac = (
                            max(0.0, min(bx1, px1) - max(bx0, px0))
                            * max(0.0, min(by1, py1) - max(by0, py0))
                        ) / span_area
                        is_off_page = (
                            bx1 < px0
                            or bx0 > px1
                            or by1 < py0
                            or by0 > py1
                            or (
                                vis_frac < 0.50
                                and (
                                    bx0 < px0 - 10.0
                                    or bx1 > px1 + 10.0
                                    or by0 < py0 - 10.0
                                    or by1 > py1 + 10.0
                                )
                            )
                        )
                        if is_off_page:
                            mechs.append("off_page_text")
                        if 0.0 < size < 1.5:
                            mechs.append("microscopic_font")
                        if not is_off_page and _color_rgb_luminance(color_int) >= 245.0:
                            white_candidates.append((text_s, bbox, size, mechs))
                            continue

                        if mechs:
                            stealth_spans_found += 1
                            stealth_items.append(
                                {"text": text_s, "bbox": bbox, "mechanisms": mechs}
                            )
                        else:
                            visible_parts.append(text_s)

            if white_candidates:
                cand_joined = " ".join(wc[0] for wc in white_candidates)
                need_render = _alpha_count(cand_joined) >= 40 or bool(
                    _match_directives(cand_joined)
                )
                for w_text, w_bbox, _w_size, w_mechs in white_candidates:
                    if need_render:
                        if page_rgb is not None:
                            bg_lum = _sample_bg_luminance(np, page_rgb, page_rect, w_bbox)
                        elif white_clip_count < 6:
                            bg_lum = _sample_bg_luminance_clip(pymupdf, np, page, page_rect, w_bbox)
                            white_clip_count += 1
                        else:
                            pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csRGB, alpha=False)
                            page_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                                pix.height, pix.width, 3
                            )
                            bg_lum = _sample_bg_luminance(np, page_rgb, page_rect, w_bbox)
                        if bg_lum >= 235.0:
                            w_mechs = [*w_mechs, "white_on_white"]
                    if w_mechs:
                        stealth_spans_found += 1
                        stealth_items.append(
                            {"text": w_text, "bbox": w_bbox, "mechanisms": w_mechs}
                        )
                    else:
                        visible_parts.append(w_text)

            try:
                content_bytes = page.read_contents()
            except Exception:  # noqa: BLE001
                content_bytes = b""
            tr3_texts = _extract_tr3_text(content_bytes)
            if tr3_texts:
                joined_tr3 = " ".join(tr3_texts)
                tr3_dirs = _match_directives(joined_tr3)
                if tr3_dirs:
                    stealth_items.append(
                        {
                            "text": joined_tr3,
                            "bbox": page_rect,
                            "mechanisms": ["invisible_render_mode_3Tr"],
                        }
                    )
                elif _alpha_count(joined_tr3) >= 40:
                    is_scanned_ocr = False
                    for img_info in page.get_image_info(xrefs=True) or []:
                        if (
                            pymupdf.Rect(img_info["bbox"]) & page_rect
                        ).get_area() / page_area >= 0.70:
                            is_scanned_ocr = True
                            break
                    if not is_scanned_ocr:
                        stealth_items.append(
                            {
                                "text": joined_tr3,
                                "bbox": page_rect,
                                "mechanisms": ["invisible_render_mode_3Tr"],
                            }
                        )

            grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
            for item in stealth_items:
                grouped.setdefault(tuple(sorted(item["mechanisms"])), []).append(item)

            for mechs_tuple, items in grouped.items():
                combined = " ".join(it["text"] for it in items).strip()
                total_alpha = _alpha_count(combined)
                union_rect = pymupdf.Rect(items[0]["bbox"])
                for it in items[1:]:
                    union_rect.include_rect(it["bbox"])
                directives = _match_directives(combined)
                mechs_list = list(mechs_tuple)
                snippet = re.sub(r"\s+", " ", combined)[:260]

                if directives:
                    sev = "high"
                elif total_alpha >= 40:
                    sev = "medium"
                elif (
                    any(m in ("microscopic_font", "off_page_text") for m in mechs_list)
                    and total_alpha >= 4
                ):
                    sev = "low"
                else:
                    continue

                alerts.append(
                    {
                        "severity": sev,
                        "page": page_idx,
                        "bbox": [
                            round(float(union_rect.x0), 2),
                            round(float(union_rect.y0), 2),
                            round(float(union_rect.x1), 2),
                            round(float(union_rect.y1), 2),
                        ],
                        "stealth_mechanisms": mechs_list,
                        "directives": directives,
                        "alpha_chars": total_alpha,
                        "snippet": snippet,
                    }
                )

            vis_joined = " ".join(visible_parts)
            vis_dirs = _match_directives(vis_joined)
            if vis_dirs:
                phrase = vis_dirs[0]
                pos = vis_joined.lower().find(phrase.lower())
                snip = re.sub(
                    r"\s+",
                    " ",
                    vis_joined[max(0, pos - 80) : min(len(vis_joined), pos + 160)],
                ).strip()
                alerts.append(
                    {
                        "severity": "info" if is_security_topic else "medium",
                        "page": page_idx,
                        "bbox": [
                            round(px0, 2),
                            round(py0, 2),
                            round(px1, 2),
                            round(py1, 2),
                        ],
                        "stealth_mechanisms": [],
                        "directives": vis_dirs,
                        "topic_guard_applied": is_security_topic,
                        "snippet": snip,
                    }
                )

    sev_rank = {"none": 0, "info": 1, "low": 2, "medium": 3, "high": 4}
    highest = "none"
    for al in alerts:
        s = str(al.get("severity") or "none")
        if sev_rank.get(s, 0) > sev_rank.get(highest, 0):
            highest = s

    return {
        "pdf_path": str(resolved),
        "flagged": any(al.get("severity") in ("low", "medium", "high") for al in alerts),
        "risk_level": highest,
        "pages_scanned": pages_scanned,
        "stealth_spans_found": stealth_spans_found,
        "topic_guard_applied": is_security_topic,
        "alerts": alerts,
    }


__all__ = ["scan_pdf_prompt_injection"]
