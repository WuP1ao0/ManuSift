"""R-2026-06-12: Figure-derived GRIM consistency detector.

The case_004 official retraction cites "Sample size issue" and
"Image interpretation concerns" but the numbers are *inside* the
figures, not in the paper text. The existing ``stat_grim``
detector only reads raw numeric tables, so it cannot see them.

This detector closes that gap. It runs the same EasyOCR pass
that ``figure_stat_text`` runs, then for every recognised
percentage in a figure body it asks: *if the experiment used
N total samples, would this percentage be possible?*

The GRIM test (Granularity-Related Inconsistency of Means,
Brown & Heathers 2016) states that for a reported mean M
of N integer samples rounded to D decimals, M is consistent
with N only if M * 10^D / N is an integer after rounding
back. Applied to percentages, the test is even simpler:
"X.X% of N samples" implies ``X/100 * N`` must be an integer.

  * Figure says "95.0%", N=20: 0.95*20 = 19.0 ✓
  * Figure says "7.9%", N=20: 0.079*20 = 1.58 ✗
  * Figure says "7.5%", N=20: 0.075*20 = 1.5, then check if
    1.5 is an integer (it is not, but if the original count
    were N=40 then 0.075*40 = 3.0 which IS an integer).

The detector's job is NOT to prove fraud. It surfaces
percentages that *cannot* be reconciled with a wide range
of plausible sample sizes (N in [3, 100]) so a downstream
detector or a human reviewer can see them.

Honest limits
-------------

  * EasyOCR is noisy. The detector only fires on
    percentages it parsed confidently (>0.50 confidence).
  * We do not know N from the figure alone -- it is
    often in the figure caption, the methods section, or
    the text. The detector scans paper text for the nearest
    "n = N" mention within ±500 words of the page and uses
    that as a candidate N. If no N is found, we sweep N
    in a small range and report the first failed value.
  * The detector is best-effort. Its findings are
    "GRIM-inconsistent percentage" -- the alignment
    matrix counts them as evidence for the "sample
    size" target.
  * There can be legitimate non-integer counts
    (e.g. when a percentage is averaged across
    replicates, not raw counts). A single GRIM
    failure is a *signal*, not a *proof*.
"""
from __future__ import annotations

import logging
import re
from importlib.util import find_spec
from typing import Any, Iterable

_HAS_EASYOCR = find_spec("easyocr") is not None
_HAS_PYMUPDF = find_spec("pymupdf") is not None or find_spec("fitz") is not None
_HAS_FITZ = _HAS_PYMUPDF

from ..contracts import Finding, ParsedDoc
from ..runtime_cache import get_page_image_info, open_shared_pdf
from .base import DetectorResult

log = logging.getLogger(__name__)


# A percentage in OCR text looks like "7.9%" or "98.7%" or "100%".
# R-2026-06-12: the original pattern required a decimal
# place (``\\d{1,3}\\.\\d{1,3}``) which rejects the
# very common integer-percentage labels ("50%", "100%").
# For Frontiers papers (and others using bar charts) this
# means almost zero figure-body percentages are detected.
# We now accept both: ``\\d{1,3}(?:\\.\\d+)?``.
# Whole-number percentages yield a less precise GRIM
# check (multiple N can give exactly 50%) but they still
# produce useful findings.
_PCT_PATTERN = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")

# A "n = N" or "N=12" mention in paper text. We use this to
# find the most likely sample size for the figure.
_N_PATTERN = re.compile(
    r"\b[nN]\s*[=≈]\s*(\d{1,4})\b",
)

# Candidate N values to sweep when no N is found in the
# paper text. Small N values are common in biological
# experiments (3-30); we go up to 100.
_DEFAULT_N_RANGE: tuple[int, ...] = tuple(range(3, 101))

# Confidence floor for OCR text. EasyOCR below 0.50 is
# usually noise.
_MIN_OCR_CONF = 0.50

# Cap the number of pages the detector OCRs per document.
_MAX_PAGES_TO_OCR = 6

# Cap the number of GRIM findings emitted per page.
_MAX_FINDINGS_PER_PAGE = 6


class FigureGRIMDetector:
    """Run EasyOCR over each figure region, then GRIM-check
    every recognised percentage against plausible sample
    sizes.
    """

    name = "figure_grim"

    def __init__(self) -> None:
        self._reader: Any = None

    def _get_reader(self) -> Any:
        if self._reader is None:
            if not _HAS_EASYOCR:
                return None
            try:
                import easyocr  # type: ignore
            except ImportError:  # pragma: no cover
                return None
            try:
                self._reader = easyocr.Reader(
                    ["en"], gpu=False, verbose=False,
                )
            except Exception:  # noqa: BLE001
                return None
        return self._reader

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not _HAS_PYMUPDF:
            log.warning(
                "figure_grim: PyMuPDF missing -- no-op"
            )
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )

        try:
            import pymupdf  # type: ignore
        except Exception as exc:  # noqa: BLE001
            log.warning("figure_grim: failed to import pymupdf: %s", exc)
            return DetectorResult(
                detector=self.name, findings=[], ok=True,
            )

        from .page_raster_dup import _RENDER_DPI, _extract_figure_regions
        px_to_pt = 72.0 / float(_RENDER_DPI or 200)

        paper_text_by_page: dict[int, str] = {}
        for tb in doc.text_blocks:
            page_idx_0 = max(0, int(tb.page or 0))
            paper_text_by_page.setdefault(page_idx_0, "")
            paper_text_by_page[page_idx_0] += " " + tb.text

        findings: list[Finding] = []
        pages_scanned = 0
        reader: Any = None
        reader_checked = False

        with open_shared_pdf(doc) as pdf:
            if pdf is None:
                return DetectorResult(detector=self.name, findings=[], ok=True)
            for page_idx in range(len(pdf)):
                if pages_scanned >= _MAX_PAGES_TO_OCR:
                    break
                # Fast pre-check: if no EasyOCR and page text has no '%', skip immediately!
                if not _HAS_EASYOCR and "%" not in paper_text_by_page.get(page_idx, ""):
                    continue
                try:
                    page = pdf[page_idx]
                except Exception:  # noqa: BLE001
                    continue
                if not _HAS_EASYOCR:
                    # Use PDF image rects directly (zero 200-DPI bitmap rendering!), capped to 8 largest per page
                    img_infos = get_page_image_info(doc, pdf, page_idx)
                    regions_pt: list[tuple[float, Any, Any]] = []
                    for info in img_infos:
                        bb = info.get("bbox")
                        if bb and len(bb) == 4 and (bb[2] - bb[0]) >= 60 and (bb[3] - bb[1]) >= 60:
                            area = float(bb[2] - bb[0]) * float(bb[3] - bb[1])
                            regions_pt.append((area, None, pymupdf.Rect(bb[0], bb[1], bb[2], bb[3])))
                    if not regions_pt:
                        continue
                    if len(regions_pt) > 8:
                        regions_pt.sort(key=lambda t: -t[0])
                        regions_pt = regions_pt[:8]
                    regions = [(c, r) for _a, c, r in regions_pt]
                    using_pt_rects = True
                else:
                    try:
                        regions = _extract_figure_regions(page)
                    except Exception:  # noqa: BLE001
                        continue
                    if not regions:
                        continue
                    using_pt_rects = False
                pages_scanned += 1
                page_findings: list[Finding] = []
                for r_idx, (crop, bbox) in enumerate(regions):
                    if len(page_findings) >= _MAX_FINDINGS_PER_PAGE:
                        break
                    text_items: list[tuple[str, float, str]] = []
                    if bbox is not None:
                        try:
                            if using_pt_rects:
                                clip = bbox
                            elif len(bbox) == 4:
                                rx, ry, rw, rh = (
                                    float(bbox[0]),
                                    float(bbox[1]),
                                    float(bbox[2]),
                                    float(bbox[3]),
                                )
                                clip = pymupdf.Rect(
                                    rx * px_to_pt,
                                    ry * px_to_pt,
                                    (rx + rw) * px_to_pt,
                                    (ry + rh) * px_to_pt,
                                )
                            else:
                                clip = None
                            words = (page.get_text("words", clip=clip) or []) if clip is not None else []
                            if words:
                                lines_map: dict[tuple[int, int], list[str]] = {}
                                for w in words:
                                    if len(w) >= 7:
                                        key = (int(w[5]), int(w[6]))
                                        lines_map.setdefault(key, []).append(str(w[4]))
                                for _, wlist in sorted(lines_map.items()):
                                    line_txt = " ".join(wlist).strip()
                                    if line_txt:
                                        text_items.append((line_txt, 1.0, "pymupdf_vector"))
                        except Exception as exc:  # noqa: BLE001
                            log.debug(
                                "Vector text extraction failed on page %d region %d: %s",
                                page_idx + 1, r_idx, exc,
                            )

                    # 2. Fall back to optional EasyOCR only if no vector text found
                    if not text_items and _HAS_EASYOCR:
                        if not reader_checked:
                            reader = self._get_reader()
                            reader_checked = True
                        if reader is not None:
                            try:
                                import numpy as np

                                arr = np.array(crop.convert("RGB"))
                                ocr_res = reader.readtext(arr)
                                for _box, otxt, conf in ocr_res:
                                    if conf >= _MIN_OCR_CONF and otxt:
                                        text_items.append((str(otxt), float(conf), "easyocr"))
                            except Exception as exc:  # noqa: BLE001
                                log.debug(
                                    "OCR failed on page %d region %d: %s",
                                    page_idx + 1, r_idx, exc,
                                )

                    if not text_items:
                        continue

                    # Prefer an explicit n = N inside the figure's own text;
                    # fall back to the page's text/caption only if unambiguous.
                    region_blob = " ".join(t for t, _, _ in text_items)
                    m_reg_n = _N_PATTERN.search(region_blob)
                    if m_reg_n:
                        try:
                            n_candidate: int | None = int(m_reg_n.group(1))
                        except ValueError:
                            n_candidate = None
                    else:
                        n_candidate = _find_nearby_n(paper_text_by_page, page_idx)
                    if n_candidate is None:
                        continue

                    for text, conf, src_mode in text_items:
                        pcts = _PCT_PATTERN.findall(text)
                        if not pcts:
                            continue
                        for pct_str in pcts:
                            if len(page_findings) >= _MAX_FINDINGS_PER_PAGE:
                                break
                            try:
                                pct = float(pct_str)
                            except ValueError:
                                continue
                            if pct < 0.0 or pct > 100.0:
                                continue
                            dec = (
                                len(pct_str.split(".", 1)[1])
                                if "." in pct_str
                                else 0
                            )
                            failure = _grim_check(
                                pct,
                                n_candidate,
                                _DEFAULT_N_RANGE,
                                decimals=dec,
                            )
                            if failure is None:
                                continue
                            n_used, count = failure
                            page_findings.append(
                                Finding.make(
                                    trace_id=doc.trace_id,
                                    detector=self.name,
                                    severity="medium",
                                    title=(
                                        "GRIM-inconsistent "
                                        "percentage recognised "
                                        "in figure body"
                                    ),
                                    evidence=(
                                        f"Page {page_idx + 1} "
                                        f"figure region ({src_mode}): "
                                        f"recognised text "
                                        f"{text!r} (confidence "
                                        f"{conf:.2f}) contains "
                                        f"{pct_str}%. With "
                                        f"sample size N={n_used}, "
                                        f"the implied count "
                                        f"is {count:.3f} (not "
                                        f"an integer)."
                                    ),
                                    location=(
                                        f"Page {page_idx + 1}/"
                                        f"region {r_idx}"
                                    ),
                                    raw={
                                        "check": "figure_grim",
                                        "page": page_idx + 1,
                                        "region": r_idx,
                                        "text": text,
                                        "confidence": conf,
                                        "extraction_source": src_mode,
                                        "percentage": pct,
                                        "reported": pct,
                                        "n_used": n_used,
                                        "n": n_used,
                                        "decimals": dec,
                                        "implied_count": count,
                                        "expected": round(count) * 100.0 / n_used,
                                        "test_statistic": f"{pct_str}% (N={n_used})",
                                        "df": str(n_used),
                                        "context_snippet": re.sub(r"\s+", " ", region_blob).strip()[:240],
                                    },
                                )
                            )
                findings.extend(page_findings)

        return DetectorResult(
            detector=self.name, ok=True, findings=findings,
        )


def _find_nearby_n(
    paper_text_by_page: dict[int, str], page_idx: int,
) -> int | None:
    """Look for a "n = N" mention in the page text.
    Returns the first N found, or None."""
    text = paper_text_by_page.get(page_idx, "")
    if not text:
        return None
    m = _N_PATTERN.search(text)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _infer_pct_decimals(pct: float) -> int:
    s = f"{pct:.6f}".rstrip("0").rstrip(".")
    if "." in s:
        return len(s.split(".", 1)[1])
    return 0


def _grim_check(
    pct: float,
    n_candidate: int | None,
    n_range: Iterable[int] = _DEFAULT_N_RANGE,
    *,
    decimals: int | None = None,
) -> tuple[int, float] | None:
    """Apply rounding-aware GRIM to ``pct`` against an explicitly verified ``n_candidate``.

    Never sweeps ``range(3, 101)`` to fail on the first incompatible ``n``:
    when ``n_candidate`` is ``None`` (or outside ``[2, 200]``), returns ``None``
    because GRIM cannot refute a percentage without a known sample size.
    """
    from ..stats_algo import grim_consistent

    if n_candidate is None or n_candidate < 2 or n_candidate > 200:
        return None
    if pct < 0.0 or pct > 100.0:
        return None
    dec = _infer_pct_decimals(pct) if decimals is None else max(0, int(decimals))
    if grim_consistent(pct / 100.0, n_candidate, decimals=dec + 2):
        return None
    return (n_candidate, pct / 100.0 * n_candidate)
