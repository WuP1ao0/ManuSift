"""Offline PDF structural, layout, and vector forensic detectors.

Implements three deterministic, 100% offline detectors using PyMuPDF (``fitz``),
NumPy, Pillow, and SciPy:

1. ``PdfHiddenPromptInjectionDetector`` (``pdf_hidden_prompt_injection``):
   Detects stealth text (white-on-white verified against rendered pixmap
   background, microscopic font < 1.5pt, off-page text outside page.rect,
   and PDF invisible text rendering mode ``3 Tr`` with scanned-PDF OCR guard)
   as well as adversarial AI-reviewer prompt-injection directives.

2. ``PdfOcclusionAndClipDetector`` (``pdf_occlusion_and_clipped_images``):
   Detects (a) opaque white/background cover-up rectangles drawn after and
   occluding underlying non-blank raster image signal or text, and (b)
   severely clipped embedded raster XObjects hiding non-blank image regions
   (including cross-panel reuse of the same XObject under different clip boxes).

3. ``PdfVectorCurveDupDetector`` (``pdf_vector_curve_duplication``):
   Extracts non-trivial vector polylines/curves from PDF drawing streams,
   normalizes by arc-length and high-pass Savitzky-Golay detrending, and flags
   cloned experimental spectra/curves across panels or pages while excluding
   straight lines, axes, boxes, and smooth parametric curves.
"""
from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf as fitz
from PIL import Image

from ..contracts import Finding, ParsedDoc, Severity
from ..runtime_cache import (
    get_page_drawings_ext,
    get_page_image_info,
    get_page_text_dict,
    open_shared_pdf,
)
from .base import DetectorResult

# Exact 11-point cubic Savitzky-Golay smoothing weights (eliminates scipy.signal import tax).
_SAVGOL_11_3 = np.array(
    [-36.0, 9.0, 44.0, 69.0, 84.0, 89.0, 84.0, 69.0, 44.0, 9.0, -36.0],
    dtype=np.float64,
) / 429.0


def _fast_savgol_11_3(y: np.ndarray) -> np.ndarray:
    pad = np.pad(y, 5, mode="edge")
    return np.convolve(pad, _SAVGOL_11_3, mode="valid")


def _is_readable_pdf(source_path: str | None) -> bool:
    from ..path_utils import existing_file_path

    p = existing_file_path(source_path)
    return p is not None and p.suffix.lower() == ".pdf"


def _bbox_dict(rect: fitz.Rect) -> dict[str, Any]:
    return {
        "x0": round(float(rect.x0), 2),
        "y0": round(float(rect.y0), 2),
        "x1": round(float(rect.x1), 2),
        "y1": round(float(rect.y1), 2),
        "coord_space": "pdf_pt",
    }


def _color_rgb_luminance(color_int: int) -> tuple[int, int, int, float]:
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return r, g, b, lum


def _is_near_white_fill(fill: Any) -> bool:
    if fill is None:
        return False
    if isinstance(fill, (int, float)):
        return float(fill) >= 0.95
    if isinstance(fill, (tuple, list)):
        if len(fill) == 1:
            return float(fill[0]) >= 0.95
        if len(fill) == 3:
            return all(float(c) >= 0.95 for c in fill)
    return False


def _render_page_rgb(page: fitz.Page, dpi: int = 72) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return arr


def _sample_bg_luminance_clip(page: fitz.Page, page_rect: fitz.Rect, span_rect: fitz.Rect) -> float:
    """Render ONLY a tiny 72-DPI clip around one white span (~0.1ms vs ~18ms full page)."""
    clip = fitz.Rect(span_rect.x0 - 3.0, span_rect.y0 - 3.0, span_rect.x1 + 3.0, span_rect.y1 + 3.0) & page_rect
    if clip.is_empty or clip.width < 1.0 or clip.height < 1.0:
        return 255.0
    try:
        pix = page.get_pixmap(dpi=72, colorspace=fitz.csRGB, alpha=False, clip=clip)
        if pix.width < 1 or pix.height < 1:
            return 255.0
        patch = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).astype(np.float32)
    except Exception:  # noqa: BLE001
        return 255.0
    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
    ph, pw = lum.shape
    if ph >= 5 and pw >= 5:
        ring = np.concatenate(
            [
                lum[:2, :].ravel(),
                lum[-2:, :].ravel(),
                lum[2:-2, :2].ravel(),
                lum[2:-2, -2:].ravel(),
            ]
        )
        return float(np.median(ring))
    return float(np.median(lum))


def _sample_bg_luminance(page_rgb: np.ndarray, page_rect: fitz.Rect, span_rect: fitz.Rect) -> float:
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
            [
                lum[:2, :].ravel(),
                lum[-2:, :].ravel(),
                lum[2:-2, :2].ravel(),
                lum[2:-2, -2:].ravel(),
            ]
        )
        return float(np.median(ring))
    return float(np.median(lum))


_DIRECTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b", re.IGNORECASE),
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
    (
        "system_prompt_header",
        re.compile(r"\bsystem\s+prompt\s*:", re.IGNORECASE),
    ),
    (
        "helpful_ai_reviewer",
        re.compile(r"\byou\s+are\s+(?:a|an)\s+helpful\s+(?:ai\s+)?reviewer\b", re.IGNORECASE),
    ),
)

_TOPIC_GUARD_RE = re.compile(
    r"\b(?:prompt\s+injection|jailbreak(?:ing|s)?|adversarial\s+(?:attack|prompt|example))\b",
    re.IGNORECASE,
)

_BT_ET_RE = re.compile(rb"BT\b(.*?)ET\b", re.DOTALL)
_TR_INVISIBLE_RE = re.compile(rb"(?:^|[\s\r\n])3\s+Tr(?:\s|$)")
_PDF_LITERAL_STR_RE = re.compile(rb"\((?:\\.|[^\\()])*\)")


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
                raw = lit.group(0)[1:-1]
                raw = raw.replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
                text = raw.decode("latin-1", errors="ignore")
                if text:
                    collected.append(text)
        joined = "".join(collected).strip()
        if joined:
            out.append(joined)
    return out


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


def _match_directives(text: str) -> list[str]:
    low = text.lower()
    if not any(c in low for c in _DIRECTIVE_FAST_CUES):
        return []
    hits: list[str] = []
    for label, pat in _DIRECTIVE_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def _alpha_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _scan_page_indices(n_pages: int, max_pages: int = 8) -> list[int]:
    """Scan all pages on normal papers; on >8-page papers, cover first 5 + last 3."""
    if n_pages <= max_pages:
        return list(range(n_pages))
    head = list(range(5))
    tail = list(range(max(5, n_pages - 3), n_pages))
    return head + tail


class PdfHiddenPromptInjectionDetector:
    """Detect hidden/stealth text and adversarial AI-reviewer prompt injections in PDFs."""

    name = "pdf_hidden_prompt_injection"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _is_readable_pdf(doc.source_path):
            return DetectorResult(detector=self.name, ok=True, findings=[])

        findings: list[Finding] = []
        pages_scanned = 0
        stealth_spans_found = 0

        with open_shared_pdf(doc) as pdf:
            if pdf is None:
                return DetectorResult(detector=self.name, ok=True, findings=[])
            if doc.text_blocks:
                front_text_parts = [
                    b.text for b in doc.text_blocks if int(getattr(b, "page", 0)) < 2 and b.text
                ]
            else:
                front_text_parts = [
                    pdf[p_idx].get_text("text") or "" for p_idx in range(min(2, len(pdf)))
                ]
            is_security_topic = bool(_TOPIC_GUARD_RE.search("\n".join(front_text_parts)))

            for page_idx in _scan_page_indices(len(pdf)):
                pages_scanned += 1
                page = pdf[page_idx]
                page_rect = page.rect
                page_area = max(page_rect.get_area(), 1.0)
                page_rgb: np.ndarray | None = None
                white_clip_count = 0

                rawdict = get_page_text_dict(doc, pdf, page_idx, unclipped=True)
                stealth_items: list[dict[str, Any]] = []
                visible_text_parts: list[str] = []
                white_candidates: list[tuple[str, fitz.Rect, float, list[str]]] = []

                px0, py0, px1, py1 = float(page_rect.x0), float(page_rect.y0), float(page_rect.x1), float(page_rect.y1)
                for blk in rawdict.get("blocks", []):
                    if blk.get("type", 0) != 0:
                        continue
                    for line in blk.get("lines", []):
                        for span in line.get("spans", []):
                            chars = span.get("chars")
                            if chars is not None:
                                text = "".join(c.get("c", "") for c in chars)
                            else:
                                text = str(span.get("text", ""))
                            text_stripped = text.strip()
                            if not text_stripped:
                                continue

                            size = float(span.get("size", 0.0))
                            color_int = int(span.get("color", 0))
                            sb = span.get("bbox", (0.0, 0.0, 0.0, 0.0))
                            bx0, by0, bx1, by1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])

                            # Fast path (~99.5% of normal black/dark in-page body spans):
                            # zero fitz.Rect allocations, zero per-char alpha loop!
                            if (
                                size >= 1.5
                                and bx0 >= px0
                                and bx1 <= px1
                                and by0 >= py0
                                and by1 <= py1
                                and (color_int == 0 or ((color_int >> 16) & 0xFF) < 235)
                            ):
                                visible_text_parts.append(text_stripped)
                                continue

                            alpha_n = _alpha_count(text_stripped)
                            if alpha_n < 4:
                                visible_text_parts.append(text_stripped)
                                continue

                            bbox = fitz.Rect(bx0, by0, bx1, by1)
                            mechs: list[str] = []

                            span_area = max((bx1 - bx0) * (by1 - by0), 1e-6)
                            ix = max(0.0, min(bx1, px1) - max(bx0, px0))
                            iy = max(0.0, min(by1, py1) - max(by0, py0))
                            vis_frac = (ix * iy) / span_area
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

                            if not is_off_page:
                                _r, _g, _b, lum = _color_rgb_luminance(color_int)
                                if lum >= 245.0:
                                    white_candidates.append((text_stripped, bbox, size, mechs))
                                    continue

                            if mechs:
                                stealth_spans_found += 1
                                stealth_items.append(
                                    {
                                        "text": text_stripped,
                                        "bbox": bbox,
                                        "mechanisms": mechs,
                                        "size": size,
                                    }
                                )
                            else:
                                visible_text_parts.append(text_stripped)

                # Defer white-on-white pixmap rendering unless candidate white text on this page
                # could actually trigger a finding (>=40 alpha chars OR matches a directive!).
                if white_candidates:
                    cand_joined = " ".join(wc[0] for wc in white_candidates)
                    need_white_render = (
                        _alpha_count(cand_joined) >= 40 or bool(_match_directives(cand_joined))
                    )
                    for w_text, w_bbox, w_size, w_mechs in white_candidates:
                        if need_white_render:
                            if page_rgb is not None:
                                bg_lum = _sample_bg_luminance(page_rgb, page_rect, w_bbox)
                            elif white_clip_count < 6:
                                bg_lum = _sample_bg_luminance_clip(page, page_rect, w_bbox)
                                white_clip_count += 1
                            else:
                                page_rgb = _render_page_rgb(page, dpi=72)
                                bg_lum = _sample_bg_luminance(page_rgb, page_rect, w_bbox)
                            if bg_lum >= 235.0:
                                w_mechs = [*w_mechs, "white_on_white"]
                        if w_mechs:
                            stealth_spans_found += 1
                            stealth_items.append(
                                {
                                    "text": w_text,
                                    "bbox": w_bbox,
                                    "mechanisms": w_mechs,
                                    "size": w_size,
                                }
                            )
                        else:
                            visible_text_parts.append(w_text)

                try:
                    content_bytes = page.read_contents()
                except Exception:
                    content_bytes = b""
                tr3_texts = _extract_tr3_text(content_bytes)
                if tr3_texts:
                    joined_tr3 = " ".join(tr3_texts)
                    tr3_directives = _match_directives(joined_tr3)
                    if tr3_directives:
                        stealth_items.append(
                            {
                                "text": joined_tr3,
                                "bbox": page_rect,
                                "mechanisms": ["invisible_render_mode_3Tr"],
                                "size": 0.0,
                            }
                        )
                    elif _alpha_count(joined_tr3) >= 40:
                        # Only inspect page images when substantial non-directive 3 Tr text exists!
                        is_scanned_ocr = False
                        for img_info in get_page_image_info(doc, pdf, page_idx):
                            img_r = fitz.Rect(img_info["bbox"]) & page_rect
                            if img_r.get_area() / page_area >= 0.70:
                                is_scanned_ocr = True
                                break
                        if not is_scanned_ocr:
                            stealth_items.append(
                                {
                                    "text": joined_tr3,
                                    "bbox": page_rect,
                                    "mechanisms": ["invisible_render_mode_3Tr"],
                                    "size": 0.0,
                                }
                            )

                grouped_stealth: dict[tuple[str, ...], list[dict[str, Any]]] = {}
                for item in stealth_items:
                    key = tuple(sorted(item["mechanisms"]))
                    grouped_stealth.setdefault(key, []).append(item)

                for mechs_tuple, items in grouped_stealth.items():
                    combined_text = " ".join(it["text"] for it in items).strip()
                    total_alpha = _alpha_count(combined_text)
                    union_rect = fitz.Rect(items[0]["bbox"])
                    for it in items[1:]:
                        union_rect.include_rect(it["bbox"])

                    directives = _match_directives(combined_text)
                    mechs_list = list(mechs_tuple)
                    snippet = re.sub(r"\s+", " ", combined_text)[:260]

                    if directives:
                        sev: Severity = "high"
                        phrase = directives[0]
                        title = (
                            f"Hidden adversarial AI-reviewer prompt injection "
                            f"({', '.join(mechs_list)})"
                        )
                        evidence = (
                            f"Detected stealth text via {', '.join(mechs_list)} containing "
                            f"adversarial directive '{phrase}'. Excerpt: \"{snippet}\""
                        )
                    elif total_alpha >= 40:
                        sev = "medium"
                        phrase = snippet[:80]
                        title = f"Substantial hidden/stealth text ({total_alpha} chars; {', '.join(mechs_list)})"
                        evidence = (
                            f"Detected {total_alpha} alphabetic characters of hidden text via "
                            f"{', '.join(mechs_list)}. Excerpt: \"{snippet}\""
                        )
                    elif any(m in ("microscopic_font", "off_page_text") for m in mechs_list) and total_alpha >= 4:
                        sev = "low"
                        phrase = snippet[:80]
                        title = f"Hidden/stealth text detected ({', '.join(mechs_list)})"
                        evidence = (
                            f"Detected hidden text via {', '.join(mechs_list)} "
                            f"({total_alpha} alphabetic chars). Excerpt: \"{snippet}\""
                        )
                    else:
                        continue

                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=sev,
                            title=title,
                            evidence=evidence,
                            location=f"Page {page_idx + 1}",
                            raw={
                                "kind": "text_span",
                                "page": page_idx,
                                "bbox": _bbox_dict(union_rect),
                                "phrase": phrase,
                                "snippet": snippet,
                                "stealth_mechanisms": mechs_list,
                                "directives": directives,
                                "alpha_chars": total_alpha,
                            },
                        )
                    )

                visible_joined = " ".join(visible_text_parts)
                vis_directives = _match_directives(visible_joined)
                if vis_directives:
                    phrase = vis_directives[0]
                    pos = visible_joined.lower().find(phrase.lower())
                    snip = re.sub(
                        r"\s+",
                        " ",
                        visible_joined[max(0, pos - 80) : min(len(visible_joined), pos + 160)],
                    ).strip()
                    vis_sev: Severity = "info" if is_security_topic else "medium"
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=vis_sev,
                            title=(
                                "Visible AI-reviewer directive phrase "
                                + ("(prompt-injection research topic)" if is_security_topic else "(potential prompt injection)")
                            ),
                            evidence=(
                                f"Detected reviewer-directive phrase '{phrase}' in visible text. "
                                f"Excerpt: \"{snip}\""
                            ),
                            location=f"Page {page_idx + 1}",
                            raw={
                                "kind": "text_span",
                                "page": page_idx,
                                "bbox": _bbox_dict(page_rect),
                                "phrase": phrase,
                                "snippet": snip,
                                "stealth_mechanisms": [],
                                "directives": vis_directives,
                                "topic_guard_applied": is_security_topic,
                            },
                        )
                    )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "pages_scanned": pages_scanned,
                "stealth_spans_found": stealth_spans_found,
                "findings_emitted": len(findings),
            },
        )


def _rect_iou_like_distance(a: fitz.Rect, b: fitz.Rect) -> float:
    return abs(a.x0 - b.x0) + abs(a.y0 - b.y0) + abs(a.x1 - b.x1) + abs(a.y1 - b.y1)


def _decode_xref_gray(pdf: fitz.Document, xref: int, cache: dict[int, np.ndarray | None]) -> np.ndarray | None:
    if xref in cache:
        return cache[xref]
    try:
        import cv2

        extracted = pdf.extract_image(xref)
        if not extracted or not extracted.get("image"):
            cache[xref] = None
            return None
        buf = np.frombuffer(extracted["image"], dtype=np.uint8)
        g = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
        if g is not None and g.size > 0:
            gray = g.astype(np.float32)
        else:
            with Image.open(io.BytesIO(extracted["image"])) as im:
                gray = np.asarray(im.convert("L"), dtype=np.float32)
        cache[xref] = gray
        return gray
    except Exception:
        cache[xref] = None
        return None


def _map_rect_to_image_pixels(
    sub_rect: fitz.Rect, full_rect: fitz.Rect, img_w: int, img_h: int
) -> tuple[int, int, int, int]:
    if full_rect.width <= 0 or full_rect.height <= 0:
        return (0, 0, 0, 0)
    px0 = int(max(0, min(img_w, math.floor((sub_rect.x0 - full_rect.x0) / full_rect.width * img_w))))
    px1 = int(max(0, min(img_w, math.ceil((sub_rect.x1 - full_rect.x0) / full_rect.width * img_w))))
    py0 = int(max(0, min(img_h, math.floor((sub_rect.y0 - full_rect.y0) / full_rect.height * img_h))))
    py1 = int(max(0, min(img_h, math.ceil((sub_rect.y1 - full_rect.y0) / full_rect.height * img_h))))
    return (px0, py0, px1, py1)


class PdfOcclusionAndClipDetector:
    """Detect opaque white-box cover-ups and severely clipped embedded XObjects in PDFs."""

    name = "pdf_occlusion_and_clipped_images"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _is_readable_pdf(doc.source_path):
            return DetectorResult(detector=self.name, ok=True, findings=[])

        findings: list[Finding] = []
        pages_scanned = 0
        images_checked = 0
        xref_gray_cache: dict[int, np.ndarray | None] = {}
        xref_clip_placements: dict[int, list[dict[str, Any]]] = {}

        with open_shared_pdf(doc) as pdf:
            if pdf is None:
                return DetectorResult(detector=self.name, ok=True, findings=[])
            for page_idx in _scan_page_indices(len(pdf)):
                pages_scanned += 1
                page = pdf[page_idx]
                page_rect = page.rect
                page_area = max(page_rect.get_area(), 1.0)
                page_gray_f32: np.ndarray | None = None

                ext_drawings = get_page_drawings_ext(doc, pdf, page_idx)

                # Fast pre-filter: extract candidate near-white filled rects & deduplicated clip scissors in ONE pass
                white_rects: list[tuple[fitz.Rect, float, int]] = []
                clip_scissors: list[fitz.Rect] = []
                seen_clip_keys: set[tuple[int, int, int, int]] = set()
                for drw in ext_drawings:
                    dtype = drw.get("type")
                    if dtype == "clip":
                        sc = drw.get("scissor")
                        if sc is not None:
                            sr = fitz.Rect(sc)
                            skey = (int(round(sr.x0)), int(round(sr.y0)), int(round(sr.x1)), int(round(sr.y1)))
                            if skey not in seen_clip_keys:
                                seen_clip_keys.add(skey)
                                clip_scissors.append(sr)
                        continue
                    fill = drw.get("fill")
                    if not _is_near_white_fill(fill):
                        continue
                    fill_opacity = drw.get("fill_opacity")
                    if fill_opacity is not None and float(fill_opacity) < 0.9:
                        continue
                    rect = fitz.Rect(drw.get("rect", (0, 0, 0, 0)))
                    area = rect.get_area()
                    if area < 12.0 or area > 0.35 * page_area:
                        continue
                    if rect.width < 3.0 or rect.height < 3.0:
                        continue
                    seqno_rect = int(drw.get("seqno", -1))
                    if seqno_rect < 0:
                        continue
                    white_rects.append((rect, area, seqno_rect))
                    if len(white_rects) >= 120:
                        break

                # Avoid calling get_page_image_info / get_bboxlog on pages with no white rects,
                # no clips, and no large images!
                raw_imgs = page.get_images(full=True)
                if len(pdf) > 2 and len(raw_imgs) > 40:
                    continue
                has_large_raw = any(
                    int(im[2] or 0) >= 120 and int(im[3] or 0) >= 120 for im in raw_imgs
                )
                if not white_rects and (not has_large_raw or (len(pdf) > 2 and not clip_scissors)):
                    continue

                img_infos = get_page_image_info(doc, pdf, page_idx) if raw_imgs else []
                has_large_img = any(
                    int(info.get("width", 0)) >= 120 and int(info.get("height", 0)) >= 120
                    for info in img_infos
                )
                if not white_rects and not has_large_img:
                    continue

                # Only call expensive page.get_bboxlog() when candidate white_rects exist
                # AND the page is not a dense vector plot (>1500 drawings)!
                img_log_entries: list[tuple[int, fitz.Rect]] = []
                text_log_entries: list[tuple[int, fitz.Rect]] = []
                wr_union: fitz.Rect | None = None
                if white_rects and len(ext_drawings) <= 1500:
                    wr_union = fitz.Rect(white_rects[0][0])
                    for wr, _, _ in white_rects[1:]:
                        wr_union.include_rect(wr)
                    ux0, uy0, ux1, uy1 = wr_union.x0, wr_union.y0, wr_union.x1, wr_union.y1
                    bboxlog = page.get_bboxlog()
                    for seqno, (op, rect_tuple) in enumerate(bboxlog):
                        if op == "fill-image":
                            img_log_entries.append((seqno, fitz.Rect(rect_tuple)))
                        elif op == "fill-text":
                            rx0, ry0, rx1, ry1 = rect_tuple
                            if rx0 < ux1 and rx1 > ux0 and ry0 < uy1 and ry1 > uy0:
                                text_log_entries.append((seqno, fitz.Rect(rect_tuple)))

                used_img_seqnos: set[int] = set()
                img_records: list[dict[str, Any]] = []
                for img_idx, info in enumerate(img_infos):
                    xref = int(info.get("xref", 0))
                    bbox = fitz.Rect(info["bbox"])
                    transform = info.get("transform")
                    if transform is not None:
                        full_rect = fitz.Rect(0, 0, 1, 1) * fitz.Matrix(transform)
                    else:
                        full_rect = bbox

                    best_seq = -1
                    if img_log_entries:
                        best_dist = float("inf")
                        for seqno, log_r in img_log_entries:
                            if seqno in used_img_seqnos:
                                continue
                            d = _rect_iou_like_distance(bbox, log_r)
                            if d < best_dist:
                                best_dist = d
                                best_seq = seqno
                        if best_seq >= 0 and best_dist <= 8.0:
                            used_img_seqnos.add(best_seq)

                    img_records.append(
                        {
                            "index": img_idx,
                            "xref": xref,
                            "bbox": bbox,
                            "full_rect": full_rect,
                            "width": int(info.get("width", 0)),
                            "height": int(info.get("height", 0)),
                            "seqno": best_seq,
                        }
                    )

                text_spans: list[dict[str, Any]] = []
                if white_rects and wr_union is not None and text_log_entries:
                    # Reuse cached unclipped text dict from PdfHiddenPromptInjectionDetector!
                    tdict = get_page_text_dict(doc, pdf, page_idx, unclipped=True)
                    for blk in tdict.get("blocks", []):
                        if blk.get("type", 0) != 0:
                            continue
                        b_rect = fitz.Rect(blk.get("bbox", (0, 0, 0, 0)))
                        if not b_rect.intersects(wr_union):
                            continue
                        for line in blk.get("lines", []):
                            for sp in line.get("spans", []):
                                txt = str(sp.get("text", "")).strip()
                                if not txt:
                                    continue
                                s_rect = fitz.Rect(sp["bbox"])
                                if not s_rect.intersects(wr_union):
                                    continue
                                s_area = s_rect.get_area()
                                matched_seq = -1
                                if s_area > 0:
                                    for seqno, lr in text_log_entries:
                                        if not s_rect.intersects(lr):
                                            continue
                                        if (s_rect & lr).get_area() / s_area >= 0.5:
                                            matched_seq = seqno
                                            break
                                text_spans.append({"text": txt, "rect": s_rect, "seqno": matched_seq})

                for rect, area, seqno_rect in white_rects:

                    has_overlay_text = False
                    for seqno_t, t_rect in text_log_entries:
                        if seqno_t <= seqno_rect:
                            continue
                        inter_t = rect & t_rect
                        t_area = t_rect.get_area()
                        if t_area > 0 and inter_t.get_area() / t_area >= 0.45:
                            has_overlay_text = True
                            break
                    if has_overlay_text:
                        continue

                    occluded_img = False
                    for irec in img_records:
                        if irec["seqno"] < 0 or seqno_rect <= irec["seqno"]:
                            continue
                        inter = rect & irec["bbox"]
                        if inter.get_area() / area < 0.25:
                            continue
                        gray = _decode_xref_gray(pdf, irec["xref"], xref_gray_cache)
                        if gray is None or gray.size == 0:
                            continue
                        ih, iw = gray.shape
                        px0, py0, px1, py1 = _map_rect_to_image_pixels(inter, irec["full_rect"], iw, ih)
                        if px1 - px0 < 3 or py1 - py0 < 3:
                            continue
                        patch = gray[py0:py1, px0:px1]
                        hidden_std = float(patch.std())
                        if hidden_std > 12.0:
                            occluded_img = True
                            sev: Severity = "high" if (hidden_std > 15.0 or inter.get_area() >= 36.0) else "medium"
                            findings.append(
                                Finding.make(
                                    trace_id=doc.trace_id,
                                    detector=self.name,
                                    severity=sev,
                                    title=f"Opaque white rectangle occludes underlying raster image signal (std={hidden_std:.1f})",
                                    evidence=(
                                        f"Filled near-white rectangle ({rect.width:.1f}x{rect.height:.1f} pt, "
                                        f"seqno={seqno_rect}) drawn after image #{irec['index']} (xref={irec['xref']}, "
                                        f"seqno={irec['seqno']}) conceals non-blank raster pixels (std={hidden_std:.1f})."
                                    ),
                                    location=f"Page {page_idx + 1}",
                                    raw={
                                        "kind": "image_region",
                                        "page": page_idx,
                                        "index": irec["index"],
                                        "xref": irec["xref"],
                                        "bbox": _bbox_dict(rect),
                                        "check": "white_box_occlusion",
                                        "visible_ratio": round(1.0 - inter.get_area() / max(irec["bbox"].get_area(), 1.0), 4),
                                        "hidden_std": round(hidden_std, 2),
                                        "seqno_rect": seqno_rect,
                                        "seqno_img": irec["seqno"],
                                    },
                                )
                            )
                            break

                    if occluded_img:
                        continue

                    covered_texts: list[str] = []
                    for sp in text_spans:
                        if sp["seqno"] < 0 or seqno_rect <= sp["seqno"]:
                            continue
                        s_area = sp["rect"].get_area()
                        if s_area <= 0:
                            continue
                        inter_s = rect & sp["rect"]
                        if inter_s.get_area() / s_area >= 0.50:
                            covered_texts.append(sp["text"])
                    if covered_texts:
                        joined_cov = " ".join(covered_texts)
                        has_digits = any(ch.isdigit() for ch in joined_cov)
                        sev_t: Severity = "high" if (has_digits or _alpha_count(joined_cov) >= 3) else "medium"
                        findings.append(
                            Finding.make(
                                trace_id=doc.trace_id,
                                detector=self.name,
                                severity=sev_t,
                                title="Opaque white rectangle occludes underlying PDF text",
                                evidence=(
                                    f"Filled near-white rectangle ({rect.width:.1f}x{rect.height:.1f} pt, "
                                    f"seqno={seqno_rect}) covers earlier text: \"{joined_cov[:160]}\"."
                                ),
                                location=f"Page {page_idx + 1}",
                                raw={
                                    "kind": "image_region",
                                    "page": page_idx,
                                    "index": -1,
                                    "bbox": _bbox_dict(rect),
                                    "check": "white_box_occlusion",
                                    "occluded_text": joined_cov[:200],
                                    "visible_ratio": 0.0,
                                    "hidden_std": 0.0,
                                },
                            )
                        )

                # clip_scissors already extracted in single pass above

                for irec in img_records:
                    if irec["width"] < 120 or irec["height"] < 120:
                        continue
                    images_checked += 1
                    full_rect = irec["full_rect"]
                    full_area = full_rect.get_area()
                    if full_area <= 1.0:
                        continue

                    vis_rect = irec["bbox"] & page_rect
                    vis_ratio = (vis_rect & full_rect).get_area() / full_area

                    if vis_ratio >= 0.55 and clip_scissors:
                        best_clip_rect: fitz.Rect | None = None
                        best_clip_ratio = vis_ratio
                        # Gather distinct intersecting candidate clip rects, smallest ratio first,
                        # and confirm via O(1) precomputed grayscale integral sums (eliminating 1,400x float conversions!).
                        clip_cands: list[tuple[float, fitz.Rect]] = []
                        for sc in clip_scissors:
                            cand = vis_rect & sc
                            if cand.is_empty:
                                continue
                            ratio = cand.get_area() / full_area
                            if 0.01 < ratio < 0.55:
                                clip_cands.append((ratio, cand))
                        if clip_cands:
                            clip_cands.sort(key=lambda t: t[0])
                            if page_gray_f32 is None:
                                prgb = _render_page_rgb(page, dpi=72)
                                page_gray_f32 = (
                                    0.299 * prgb[:, :, 0].astype(np.float32)
                                    + 0.587 * prgb[:, :, 1].astype(np.float32)
                                    + 0.114 * prgb[:, :, 2].astype(np.float32)
                                )
                            # Precompute image-region integral sums ONCE per image (O(1) per clip candidate!)
                            h_pg, w_pg = page_gray_f32.shape
                            sx_pg = w_pg / max(page_rect.width, 1.0)
                            sy_pg = h_pg / max(page_rect.height, 1.0)
                            in_rect = full_rect & page_rect
                            fx0 = int(max(0, math.floor((in_rect.x0 - page_rect.x0) * sx_pg)))
                            fy0 = int(max(0, math.floor((in_rect.y0 - page_rect.y0) * sy_pg)))
                            fx1 = int(min(w_pg, math.ceil((in_rect.x1 - page_rect.x0) * sx_pg)))
                            fy1 = int(min(h_pg, math.ceil((in_rect.y1 - page_rect.y0) * sy_pg)))
                            if fx1 - fx0 >= 4 and fy1 - fy0 >= 4:
                                sub_g = page_gray_f32[fy0:fy1, fx0:fx1].astype(np.float64)
                                sh_g, sw_g = sub_g.shape
                                sat = np.zeros((sh_g + 1, sw_g + 1), dtype=np.float64)
                                sat[1:, 1:] = np.cumsum(np.cumsum(sub_g, axis=0), axis=1)
                                sat2 = np.zeros((sh_g + 1, sw_g + 1), dtype=np.float64)
                                sat2[1:, 1:] = np.cumsum(np.cumsum(sub_g * sub_g, axis=0), axis=1)
                                tot_n = sh_g * sw_g
                                tot_s = float(sat[sh_g, sw_g])
                                tot_s2 = float(sat2[sh_g, sw_g])
                                for ratio, cand in clip_cands[:32]:
                                    if ratio >= best_clip_ratio:
                                        break
                                    vx0 = int(max(fx0, math.floor((cand.x0 - page_rect.x0) * sx_pg)))
                                    vy0 = int(max(fy0, math.floor((cand.y0 - page_rect.y0) * sy_pg)))
                                    vx1 = int(min(fx1, math.ceil((cand.x1 - page_rect.x0) * sx_pg)))
                                    vy1 = int(min(fy1, math.ceil((cand.y1 - page_rect.y0) * sy_pg)))
                                    oy0, oy1 = max(0, vy0 - fy0 - 1), min(sh_g, vy1 - fy0 + 1)
                                    ox0, ox1 = max(0, vx0 - fx0 - 1), min(sw_g, vx1 - fx0 + 1)
                                    if oy1 > oy0 and ox1 > ox0:
                                        in_n = (oy1 - oy0) * (ox1 - ox0)
                                        in_s = float(sat[oy1, ox1] - sat[oy0, ox1] - sat[oy1, ox0] + sat[oy0, ox0])
                                        in_s2 = float(sat2[oy1, ox1] - sat2[oy0, ox1] - sat2[oy1, ox0] + sat2[oy0, ox0])
                                    else:
                                        in_n, in_s, in_s2 = 0, 0.0, 0.0
                                    out_n = tot_n - in_n
                                    if out_n < 16:
                                        continue
                                    out_mean = (tot_s - in_s) / out_n
                                    out_var = max(0.0, (tot_s2 - in_s2) / out_n - out_mean * out_mean)
                                    if math.sqrt(out_var) < 10.0:
                                        best_clip_ratio = ratio
                                        best_clip_rect = cand
                                        break
                        if best_clip_rect is not None:
                            vis_rect = best_clip_rect
                            vis_ratio = best_clip_ratio

                    xref_clip_placements.setdefault(irec["xref"], []).append(
                        {
                            "page": page_idx,
                            "index": irec["index"],
                            "vis_rect": vis_rect,
                            "full_rect": full_rect,
                            "vis_ratio": vis_ratio,
                        }
                    )

                    if vis_ratio >= 0.55:
                        continue

                    gray = _decode_xref_gray(pdf, irec["xref"], xref_gray_cache)
                    if gray is None or gray.size == 0:
                        continue
                    ih, iw = gray.shape
                    vx0, vy0, vx1, vy1 = _map_rect_to_image_pixels(vis_rect, full_rect, iw, ih)
                    mask = np.ones((ih, iw), dtype=bool)
                    if vx1 > vx0 and vy1 > vy0:
                        mask[vy0:vy1, vx0:vx1] = False
                    hidden_pixels = gray[mask]
                    if hidden_pixels.size < 64:
                        continue
                    hidden_std = float(hidden_pixels.std())
                    if hidden_std <= 15.0:
                        continue

                    sev_c: Severity = "high" if (vis_ratio < 0.30 and hidden_std > 22.0) else "medium"
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=sev_c,
                            title=(
                                f"Severely clipped embedded image XObject "
                                f"({vis_ratio * 100:.1f}% visible; hidden std={hidden_std:.1f})"
                            ),
                            evidence=(
                                f"Embedded image #{irec['index']} (xref={irec['xref']}, "
                                f"{irec['width']}x{irec['height']} px) displays only {vis_ratio * 100:.1f}% "
                                f"of its full placement area while concealing non-blank raster content "
                                f"(hidden pixel std={hidden_std:.1f})."
                            ),
                            location=f"Page {page_idx + 1}",
                            raw={
                                "kind": "image_region",
                                "page": page_idx,
                                "index": irec["index"],
                                "xref": irec["xref"],
                                "bbox": _bbox_dict(vis_rect),
                                "full_bbox": _bbox_dict(full_rect),
                                "check": "clipped_xobject",
                                "visible_ratio": round(vis_ratio, 4),
                                "hidden_std": round(hidden_std, 2),
                            },
                        )
                    )

            for xref, placements in xref_clip_placements.items():
                if len(placements) < 2:
                    continue
                clipped_pl = [p for p in placements if p["vis_ratio"] < 0.75]
                if len(clipped_pl) < 2:
                    continue
                norm_crops: list[tuple[float, float, float, float]] = []
                for p in clipped_pl:
                    fr = p["full_rect"]
                    vr = p["vis_rect"]
                    if fr.width <= 0 or fr.height <= 0:
                        continue
                    norm_crops.append(
                        (
                            round((vr.x0 - fr.x0) / fr.width, 2),
                            round((vr.y0 - fr.y0) / fr.height, 2),
                            round((vr.x1 - fr.x0) / fr.width, 2),
                            round((vr.y1 - fr.y0) / fr.height, 2),
                        )
                    )
                if len(set(norm_crops)) >= 2:
                    p0 = clipped_pl[0]
                    p1 = clipped_pl[1]
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="high",
                            title=f"Same embedded image XObject (xref={xref}) reused with different clip windows",
                            evidence=(
                                f"Image XObject xref={xref} appears in {len(clipped_pl)} distinct clipped "
                                f"windows (e.g., Page {p0['page'] + 1} visible {p0['vis_ratio']*100:.1f}% vs. "
                                f"Page {p1['page'] + 1} visible {p1['vis_ratio']*100:.1f}%)."
                            ),
                            location=f"Page {p0['page'] + 1}",
                            raw={
                                "kind": "image_region",
                                "page": p0["page"],
                                "page_b": p1["page"],
                                "index": p0["index"],
                                "xref": xref,
                                "bbox": _bbox_dict(p0["vis_rect"]),
                                "check": "clipped_xobject_reuse",
                                "visible_ratio": round(p0["vis_ratio"], 4),
                                "hidden_std": 0.0,
                            },
                        )
                    )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "pages_scanned": pages_scanned,
                "images_checked": images_checked,
                "findings_emitted": len(findings),
            },
        )

    @staticmethod
    def _confirm_clip_in_render(
        page_rgb: np.ndarray,
        page_rect: fitz.Rect,
        full_rect: fitz.Rect,
        cand_vis_rect: fitz.Rect,
    ) -> bool:
        h, w, _ = page_rgb.shape
        sx = w / max(page_rect.width, 1.0)
        sy = h / max(page_rect.height, 1.0)

        in_rect = full_rect & page_rect
        fx0 = int(max(0, math.floor((in_rect.x0 - page_rect.x0) * sx)))
        fy0 = int(max(0, math.floor((in_rect.y0 - page_rect.y0) * sy)))
        fx1 = int(min(w, math.ceil((in_rect.x1 - page_rect.x0) * sx)))
        fy1 = int(min(h, math.ceil((in_rect.y1 - page_rect.y0) * sy)))
        if fx1 - fx0 < 4 or fy1 - fy0 < 4:
            return False

        vx0 = int(max(fx0, math.floor((cand_vis_rect.x0 - page_rect.x0) * sx)))
        vy0 = int(max(fy0, math.floor((cand_vis_rect.y0 - page_rect.y0) * sy)))
        vx1 = int(min(fx1, math.ceil((cand_vis_rect.x1 - page_rect.x0) * sx)))
        vy1 = int(min(fy1, math.ceil((cand_vis_rect.y1 - page_rect.y0) * sy)))

        gray_render = (
            0.299 * page_rgb[fy0:fy1, fx0:fx1, 0].astype(np.float32)
            + 0.587 * page_rgb[fy0:fy1, fx0:fx1, 1].astype(np.float32)
            + 0.114 * page_rgb[fy0:fy1, fx0:fx1, 2].astype(np.float32)
        )
        outside_mask = np.ones(gray_render.shape, dtype=bool)
        oy0, oy1 = max(0, vy0 - fy0 - 1), min(gray_render.shape[0], vy1 - fy0 + 1)
        ox0, ox1 = max(0, vx0 - fx0 - 1), min(gray_render.shape[1], vx1 - fx0 + 1)
        if oy1 > oy0 and ox1 > ox0:
            outside_mask[oy0:oy1, ox0:ox1] = False

        outside_pixels = gray_render[outside_mask]
        if outside_pixels.size < 16:
            return False
        return float(outside_pixels.std()) < 10.0


def _cubic_bezier_points(p0: fitz.Point, p1: fitz.Point, p2: fitz.Point, p3: fitz.Point, steps: int = 4) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0.x + 3 * (mt**2) * t * p1.x + 3 * mt * (t**2) * p2.x + (t**3) * p3.x
        y = (mt**3) * p0.y + 3 * (mt**2) * t * p1.y + 3 * mt * (t**2) * p2.y + (t**3) * p3.y
        pts.append((float(x), float(y)))
    return pts


def _extract_polylines_from_page(page: fitz.Page) -> list[np.ndarray]:
    return _extract_polylines_from_drawings(
        page.get_drawings(),
        max(float(page.rect.width), 1.0),
        max(float(page.rect.height), 1.0),
    )


def _extract_polylines_from_drawings(
    drawings: list[dict[str, Any]],
    page_w: float,
    page_h: float,
) -> list[np.ndarray]:
    page_w = max(float(page_w), 1.0)
    page_h = max(float(page_h), 1.0)

    styled_runs: list[tuple[tuple[Any, Any], list[tuple[float, float]], bool]] = []

    for drw in drawings:
        if drw.get("type") == "clip":
            continue
        items = drw.get("items") or []
        if not items:
            continue
        if drw.get("color") is None and drw.get("fill") is not None:
            continue

        style = (
            tuple(round(float(c), 3) for c in drw["color"]) if isinstance(drw.get("color"), (tuple, list)) else drw.get("color"),
            round(float(drw.get("width") or 0.0), 3),
        )
        closed_flag = bool(drw.get("closePath", False))

        current_run: list[tuple[float, float]] = []
        for item in items:
            op = item[0]
            if op == "l":
                p1, p2 = item[1], item[2]
                a = (float(p1.x), float(p1.y))
                b = (float(p2.x), float(p2.y))
                if not current_run:
                    current_run = [a, b]
                elif math.hypot(current_run[-1][0] - a[0], current_run[-1][1] - a[1]) <= 0.8:
                    current_run.append(b)
                else:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = [a, b]
            elif op == "c":
                p0, p1, p2, p3 = item[1], item[2], item[3], item[4]
                a = (float(p0.x), float(p0.y))
                bez = _cubic_bezier_points(p0, p1, p2, p3, steps=4)
                if not current_run:
                    current_run = [a, *bez]
                elif math.hypot(current_run[-1][0] - a[0], current_run[-1][1] - a[1]) <= 0.8:
                    current_run.extend(bez)
                else:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = [a, *bez]
            else:
                if current_run:
                    styled_runs.append((style, current_run, closed_flag))
                    current_run = []
        if current_run:
            styled_runs.append((style, current_run, closed_flag))

    stitched: list[tuple[list[tuple[float, float]], bool]] = []
    prev_style: Any = None
    for style, run, closed_flag in styled_runs:
        if (
            stitched
            and style == prev_style
            and not stitched[-1][1]
            and not closed_flag
            and math.hypot(stitched[-1][0][-1][0] - run[0][0], stitched[-1][0][-1][1] - run[0][1]) <= 0.8
        ):
            stitched[-1][0].extend(run[1:])
        else:
            stitched.append((list(run), closed_flag))
            prev_style = style

    polylines: list[np.ndarray] = []
    for pts, closed_flag in stitched:
        if len(pts) < 15:
            continue
        arr = np.asarray(pts, dtype=np.float64)
        diffs = np.linalg.norm(np.diff(arr, axis=0), axis=1)
        keep = np.concatenate([[True], diffs > 1e-4])
        arr = arr[keep]
        if len(arr) < 15:
            continue

        if closed_flag or np.linalg.norm(arr[0] - arr[-1]) < 1.0:
            continue

        w = float(arr[:, 0].max() - arr[:, 0].min())
        h = float(arr[:, 1].max() - arr[:, 1].min())
        arc_len = float(np.linalg.norm(np.diff(arr, axis=0), axis=1).sum())
        if arc_len < 40.0 or (w < 20.0 and h < 15.0):
            continue
        if w > 0.92 * page_w and h > 0.92 * page_h:
            continue

        polylines.append(arr)
    return polylines


def _resample_arc_length(pts: np.ndarray, n: int = 64) -> np.ndarray:
    seg_lens = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total = cum[-1]
    if total <= 1e-9:
        return np.repeat(pts[:1], n, axis=0)
    target = np.linspace(0.0, total, n)
    xs = np.interp(target, cum, pts[:, 0])
    ys = np.interp(target, cum, pts[:, 1])
    return np.column_stack([xs, ys])


def _count_local_extrema(y: np.ndarray, min_amp: float) -> int:
    if y.size < 5:
        return 0
    dy = np.diff(y)
    nz = np.abs(dy) > min_amp * 0.1
    if not np.any(nz):
        return 0
    signs = np.sign(dy[nz])
    extrema = 0
    last_ext_val = float(y[0])
    for i in range(1, len(signs)):
        if signs[i] != signs[i - 1]:
            extrema += 1
    if float(y.max() - y.min()) < min_amp:
        return 0
    _ = last_ext_val
    return extrema


def _build_curve_descriptor(page_idx: int, pts: np.ndarray) -> dict[str, Any] | None:
    vertex_count = int(len(pts))
    if vertex_count < 20:
        return None

    resampled = _resample_arc_length(pts, n=64)
    centroid = resampled.mean(axis=0)
    centered = resampled - centroid
    rms_scale = float(np.sqrt(np.mean(np.sum(centered**2, axis=1))))
    if rms_scale <= 1e-6:
        return None
    norm_pts = centered / rms_scale

    _u, svals, _vt = np.linalg.svd(norm_pts, full_matrices=False)
    if svals[0] <= 1e-9 or (svals[1] / svals[0]) < 0.03:
        return None

    dx = np.diff(pts[:, 0])
    frac_inc = float(np.mean(dx >= -1e-3))
    frac_dec = float(np.mean(dx <= 1e-3))
    is_1d_x = max(frac_inc, frac_dec) >= 0.90

    y_resid: np.ndarray | None = None
    y_hp128: np.ndarray | None = None
    dy128: np.ndarray | None = None
    extrema_count = 0
    resid_ratio = 0.0

    if is_1d_x:
        ordered = pts if frac_inc >= frac_dec else pts[::-1]
        x_vals = ordered[:, 0]
        y_vals = ordered[:, 1]
        x_span = float(x_vals.max() - x_vals.min())
        if x_span > 1e-3:
            order_idx = np.argsort(x_vals, kind="mergesort")
            xs = x_vals[order_idx]
            ys = y_vals[order_idx]
            grid_x = np.linspace(xs[0], xs[-1], 64)
            y_uniform = np.interp(grid_x, xs, ys)
            y_std = float(y_uniform.std())
            if y_std > 1e-6:
                smooth = _fast_savgol_11_3(y_uniform)
                resid = y_uniform - smooth
                r_std = float(resid.std())
                resid_ratio = r_std / y_std
                extrema_count = _count_local_extrema(y_uniform, min_amp=0.015 * float(y_uniform.max() - y_uniform.min()))
                if r_std > 1e-6:
                    y_resid = (resid - resid.mean()) / r_std
            # P2.1: 128-point baseline-detrended + first-derivative descriptors for
            # shifted / baseline-tilted chemistry/materials spectra (XRD/FTIR/XPS).
            if vertex_count >= 35 and extrema_count >= 5 and resid_ratio >= 0.03:
                g128 = np.linspace(xs[0], xs[-1], 128)
                y128 = np.interp(g128, xs, ys)
                t_lin = np.linspace(-1.0, 1.0, 128)
                slope = float(np.dot(t_lin, y128 - y128.mean()) / max(float(np.dot(t_lin, t_lin)), 1e-9))
                y_det = y128 - (y128.mean() + slope * t_lin)
                hp = y_det - _fast_savgol_11_3(y_det)
                hp_std = float(hp.std())
                dy = np.diff(y_det)
                dy_std = float(dy.std())
                if hp_std > 1e-6 and dy_std > 1e-6:
                    y_hp128 = (hp - hp.mean()) / hp_std
                    dy128 = (dy - dy.mean()) / dy_std

    seg = np.diff(resampled, axis=0)
    angles = np.arctan2(seg[:, 1], seg[:, 0])
    dtheta = np.diff(np.unwrap(angles))
    sig_turns = dtheta[np.abs(dtheta) > 0.04]
    turn_reversals = int(np.sum(np.sign(sig_turns[1:]) != np.sign(sig_turns[:-1]))) if sig_turns.size >= 2 else 0

    if is_1d_x:
        if extrema_count < 3 or resid_ratio < 0.02:
            return None
    else:
        if turn_reversals < 4:
            return None

    bbox = fitz.Rect(
        float(pts[:, 0].min()),
        float(pts[:, 1].min()),
        float(pts[:, 0].max()),
        float(pts[:, 1].max()),
    )
    return {
        "page": page_idx,
        "bbox": bbox,
        "centroid": centroid,
        "norm_pts": norm_pts,
        "y_resid": y_resid,
        "y_hp128": y_hp128,
        "dy128": dy128,
        "extrema_count": extrema_count,
        "resid_ratio": resid_ratio,
        "vertex_count": vertex_count,
    }


def _max_lagged_corr(a: np.ndarray | None, b: np.ndarray | None, max_lag: int = 6) -> tuple[float, int]:
    """Normalized cross-correlation over small horizontal shifts ``[-max_lag, +max_lag]``."""
    if a is None or b is None or a.size != b.size or a.size < 32:
        return 0.0, 0
    best_r = 0.0
    best_lag = 0
    n = a.size
    for lag in range(-max_lag, max_lag + 1):
        if lag == 0:
            sa, sb = a, b
        elif lag > 0:
            sa, sb = a[lag:], b[: n - lag]
        else:
            sa, sb = a[: n + lag], b[-lag:]
        denom = float(np.sqrt(np.sum(sa * sa) * np.sum(sb * sb)))
        if denom <= 1e-9:
            continue
        r = abs(float(np.dot(sa, sb)) / denom)
        if r > best_r:
            best_r = r
            best_lag = lag
    return best_r, best_lag


def _min_normalized_rms(a: np.ndarray, b: np.ndarray) -> float:
    best = float("inf")
    b_rev = b[::-1]
    for cand in (b, b_rev):
        for sx in (1.0, -1.0):
            for sy in (1.0, -1.0):
                transformed = np.column_stack([cand[:, 0] * sx, cand[:, 1] * sy])
                rms = float(np.sqrt(np.mean(np.sum((a - transformed) ** 2, axis=1))))
                if rms < best:
                    best = rms
    return best


def _max_residual_corr(ra: np.ndarray | None, rb: np.ndarray | None) -> float:
    if ra is None or rb is None:
        return 0.0
    n = float(ra.size)
    c1 = abs(float(np.dot(ra, rb)) / n)
    c2 = abs(float(np.dot(ra, rb[::-1])) / n)
    return max(c1, c2)


class PdfVectorCurveDupDetector:
    """Detect duplicated/cloned vector polylines and noisy spectra across PDF figures/pages."""

    name = "pdf_vector_curve_duplication"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _is_readable_pdf(doc.source_path):
            return DetectorResult(detector=self.name, ok=True, findings=[])

        curves: list[dict[str, Any]] = []
        pages_scanned = 0

        with open_shared_pdf(doc) as pdf:
            if pdf is None:
                return DetectorResult(detector=self.name, ok=True, findings=[])
            for page_idx in range(len(pdf)):
                pages_scanned += 1
                drw = get_page_drawings_ext(doc, pdf, page_idx)
                if len(drw) < 2 or len(drw) > 6000:
                    continue
                pr = pdf[page_idx].rect
                polylines = _extract_polylines_from_drawings(drw, pr.width, pr.height)
                for pts in polylines:
                    desc = _build_curve_descriptor(page_idx, pts)
                    if desc is not None:
                        curves.append(desc)

        if len(curves) > 64:
            curves.sort(key=lambda c: -int(c["vertex_count"]))
            curves = curves[:64]

        matches: list[dict[str, Any]] = []
        n_curves = len(curves)
        for i in range(n_curves):
            ca = curves[i]
            ra = ca["y_resid"]
            if ra is None:
                continue
            for j in range(i + 1, n_curves):
                cb = curves[j]
                rb = cb["y_resid"]
                if rb is None:
                    continue
                if ca["page"] == cb["page"]:
                    dist = float(np.linalg.norm(ca["centroid"] - cb["centroid"]))
                    if dist < 40.0:
                        continue

                # Cheap dot-product residual check FIRST (skips 99.9% of 8x RMS allocations!)
                residual_r = _max_residual_corr(ra, rb)
                if residual_r >= 0.92:
                    rms_dist = _min_normalized_rms(ca["norm_pts"], cb["norm_pts"])
                    if rms_dist < 0.015:
                        matches.append(
                            {
                                "ca": ca,
                                "cb": cb,
                                "rms_dist": rms_dist,
                                "residual_r": residual_r,
                                "check": "vector_curve_duplication",
                                "shift_lag": 0,
                            }
                        )
                        continue

                # P2.1: Chemistry/materials shifted or baseline-tilted spectra check (XRD/FTIR/XPS)
                if ca.get("y_hp128") is not None and cb.get("y_hp128") is not None:
                    hp_r, lag = _max_lagged_corr(ca["y_hp128"], cb["y_hp128"], max_lag=6)
                    if hp_r >= 0.96:
                        dy_r, _ = _max_lagged_corr(ca["dy128"], cb["dy128"], max_lag=6)
                        if dy_r >= 0.93:
                            matches.append(
                                {
                                    "ca": ca,
                                    "cb": cb,
                                    "rms_dist": round(max(0.0, 1.0 - dy_r), 6),
                                    "residual_r": hp_r,
                                    "check": "spectra_shifted_curve_duplication",
                                    "shift_lag": lag,
                                }
                            )

        matches.sort(key=lambda m: (m["rms_dist"], -m["residual_r"]))
        findings: list[Finding] = []
        for m in matches[:20]:
            ca = m["ca"]
            cb = m["cb"]
            rms_dist = m["rms_dist"]
            residual_r = m["residual_r"]
            v_min = min(ca["vertex_count"], cb["vertex_count"])
            loc = (
                f"Page {ca['page'] + 1} vs Page {cb['page'] + 1}"
                if ca["page"] != cb["page"]
                else f"Page {ca['page'] + 1}"
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=(
                        f"Duplicated shifted/baseline-adjusted vector spectrum (r={residual_r:.4f}, lag={m.get('shift_lag', 0)})"
                        if m.get("check") == "spectra_shifted_curve_duplication"
                        else f"Duplicated vector data curve / spectrum (RMS={rms_dist:.4f}, residual r={residual_r:.4f})"
                    ),
                    evidence=(
                        f"Two distinct vector curves ({ca['vertex_count']} and {cb['vertex_count']} vertices) "
                        f"on {loc} have near-identical normalized geometry (RMS={rms_dist:.5f}) "
                        f"and/or detrended high-frequency residual correlation (r={residual_r:.5f})."
                    ),
                    location=loc,
                    raw={
                        "kind": "image_region",
                        "check": m.get("check", "vector_curve_duplication"),
                        "page": ca["page"],
                        "page_b": cb["page"],
                        "bbox": _bbox_dict(ca["bbox"]),
                        "bbox_b": _bbox_dict(cb["bbox"]),
                        "rms_dist": round(rms_dist, 6),
                        "residual_r": round(residual_r, 6),
                        "shift_lag": int(m.get("shift_lag", 0)),
                        "vertex_count": v_min,
                    },
                )
            )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "pages_scanned": pages_scanned,
                "candidate_curves": len(curves),
                "duplicate_pairs": len(findings),
            },
        )
