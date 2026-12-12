"""Pure conservative skip-rules determining when a detector is a known no-op for a document shape.

Extracted from legacy `detector_trace.py` with zero dependency on EventBus, TUI, or legacy logging.
"""
from __future__ import annotations

from typing import Any

_SKIP_RULES: dict[str, tuple[str, str]] = {
    "stat_grim": (
        "no integer table",
        "no eligible integer / percentage table for GRIM test",
    ),
    "stat_pvalue": (
        "no p-value column",
        "no column with p-value-like values to test",
    ),
    "stat_percent": (
        "no percentage column",
        "no column with percentage-like values to test",
    ),
    "stat_consistency": (
        "no numeric table",
        "no numeric table for consistency check",
    ),
    "figure_grim": (
        "no recognised percentage",
        "no percentage recognised in figure body via OCR",
    ),
    "figure_stat_text": (
        "no figure OCR",
        "no figure region recognised for OCR pass",
    ),
    "figure_table_ocr": (
        "no OCR table grid",
        "no table-like numeric grid recovered from figure OCR",
    ),
    "source_data_consistency": (
        "no cross-source numbers",
        "insufficient PDF and/or companion numeric cells to compare",
    ),
    "table_benford": (
        "no numeric column",
        "no numeric column long enough for Benford test",
    ),
    "table_duplicate_row": (
        "no tabular data",
        "no tabular data extracted from PDF or companion files",
    ),
    "table_outlier": (
        "no numeric column",
        "no numeric column long enough for outlier test",
    ),
    "table_round_bias": (
        "no numeric column",
        "no numeric column long enough for round-bias test",
    ),
    "table_near_duplicate_row": (
        "no near-duplicate rows",
        "no near-duplicate row pairs (1-2 cell diffs) found",
    ),
    "table_cross_copy": (
        "no cross-table copies",
        "no identical rows shared across multiple tables",
    ),
    "table_file_metadata": (
        "no companion spreadsheet",
        "no XLSX/CSV companion files with readable metadata",
    ),
    "table_forensics": (
        "no tabular data",
        "no tables available for table-forensics suite",
    ),
    "table_highlight_focus": (
        "no highlighted cells",
        "no spreadsheet cells with visible fills/highlighters",
    ),
    "chart_data_extract": (
        "no chart-like image",
        "no chart-like image extracted from PDF",
    ),
    "supplementary": (
        "no source data",
        "no companion data file (XLSX / CSV) uploaded",
    ),
    "compliance": (
        "no compliance section",
        "no compliance section text extracted",
    ),
    "data_availability_concern": (
        "no source data",
        "no source data / data-availability statement found",
    ),
    "ref_duplicate": (
        "no reference list",
        "no reference list extracted from PDF",
    ),
    "ref_format_anomaly": (
        "no reference list",
        "no reference list extracted from PDF",
    ),
    "citation_network": (
        "no reference list",
        "no reference list extracted from PDF",
    ),
    "cited_retraction": (
        "no reference list",
        "no reference list extracted from PDF",
    ),
    "text_patterns": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "text_tortured_phrases": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "paper_mill_template": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "image_sift_copymove": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "image_ssim": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "image_noise_inconsistency": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "panel_duplicate": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "panel_segmentation": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "page_raster_dup": (
        "no pages",
        "no page bitmaps rendered for raster duplicate check",
    ),
    "image_statistics": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "imagehash_ahash": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "imagehash_dhash": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "imagehash_phash": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "imagehash_whash": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "image_dup": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "ai_generated_figure": (
        "PDF not ingested",
        "PDF metadata + XMP could not be read; cannot run AI probe",
    ),
    "metadata": (
        "PDF not ingested",
        "PDF could not be parsed; no metadata to inspect",
    ),
    "pdf_metadata": (
        "PDF not ingested",
        "PDF could not be parsed; no metadata to inspect",
    ),
}


def should_skip_detector(
    detector_name: str,
    doc: Any,
    *,
    is_builtin: bool = True,
) -> tuple[bool, str]:
    """Return (True, reason) when detector is a known no-op for this document shape."""
    if not is_builtin:
        return False, ""
    rule = _SKIP_RULES.get(detector_name)
    if rule is None:
        return False, ""
    code, reason = rule

    if code in ("no eligible integer table", "no p-value column", "no percentage column", "no numeric table", "no numeric column", "no tabular data"):
        tables = getattr(doc, "tables", None) or []
        if not tables:
            return True, reason
    if code == "no recognised percentage":
        return False, ""
    if code in ("no figure OCR", "no chart-like image", "no images extracted"):
        images = getattr(doc, "images", None) or []
        if not images:
            return True, reason
    if code == "no source data":
        tables = getattr(doc, "tables", None) or []
        if not tables:
            text_blocks = getattr(doc, "text_blocks", None) or []
            full_text = " ".join(getattr(b, "text", "") for b in text_blocks).lower()
            if "data availability" not in full_text:
                return True, reason
    if code == "no compliance section":
        text_blocks = getattr(doc, "text_blocks", None) or []
        full_text = " ".join(getattr(b, "text", "") for b in text_blocks).lower()
        if not any(
            kw in full_text
            for kw in (
                "ethics",
                "irb",
                "iacuc",
                "approval",
                "data availability",
                "conflict of interest",
                "funding",
                "trial registration",
            )
        ):
            return True, reason
    if code == "no reference list":
        text_blocks = getattr(doc, "text_blocks", None) or []
        full_text = " ".join(getattr(b, "text", "") for b in text_blocks).lower()
        if "references" not in full_text and "bibliography" not in full_text:
            return True, reason
    if code == "no body text":
        text_blocks = getattr(doc, "text_blocks", None) or []
        if not any(getattr(b, "text", "").strip() for b in text_blocks):
            return True, reason
    if code == "no pages":
        text_blocks = getattr(doc, "text_blocks", None) or []
        if not text_blocks:
            return True, reason
    if code == "PDF not ingested":
        if not getattr(doc, "source_path", ""):
            return True, reason
    return False, ""
