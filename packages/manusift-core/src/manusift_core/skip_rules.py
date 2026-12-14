"""Pure conservative skip-rules determining when a detector is a known no-op for a document shape.

Extracted from legacy `detector_trace.py` with zero dependency on EventBus, TUI, or legacy logging.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .path_utils import existing_file_path

_SKIP_RULES: dict[str, tuple[str, str]] = {
    "stat_grim": (
        "no eligible integer table",
        "no eligible integer / percentage table for GRIM test",
    ),
    "stat_pvalue": (
        "no tabular or text data",
        "no body text or tables available for p-value consistency check",
    ),
    "stat_pvalue_pileup": (
        "no tabular or text data",
        "no body text or tables available for p-value pileup check",
    ),
    "stat_sprite": (
        "no tabular or text data",
        "no body text or tables available for SPRITE consistency check",
    ),
    "stat_percent": (
        "no percentage column",
        "no table with percentage-like values to test",
    ),
    "stat_corr_psd": (
        "no tabular data",
        "no tabular correlation matrix extracted from PDF or companion files",
    ),
    "stat_clinical_integrity": (
        "no tabular or text data",
        "no body text or tables available for clinical statistical integrity check",
    ),
    "figure_grim": (
        "no images extracted",
        "no raster figures extracted for figure GRIM OCR check",
    ),
    "figure_stat_text": (
        "no figure OCR",
        "no figure region recognised for OCR pass",
    ),
    "figure_table_ocr": (
        "no OCR table grid",
        "no raster images extracted for figure table OCR",
    ),
    "figure_table_consistency": (
        "no tabular data",
        "no tabular data extracted to cross-check against prose percentages",
    ),
    "chart_data_extract": (
        "no chart-like image",
        "no chart-like image extracted from PDF",
    ),
    "forest_plot": (
        "no body text",
        "no body text extracted for forest-plot numeric column check",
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
        "no tabular data available for near-duplicate row check",
    ),
    "table_cross_copy": (
        "no cross-table copies",
        "fewer than two tables available for cross-table row copy check",
    ),
    "table_file_metadata": (
        "no companion spreadsheet",
        "no XLSX/CSV companion files with readable metadata",
    ),
    "table_forensics": (
        "no tabular data",
        "no tables available for table-forensics suite",
    ),
    "table_relationships": (
        "no tabular data",
        "no tabular data available for table relationship checks",
    ),
    "table_highlight_focus": (
        "no highlighted cells",
        "no spreadsheet cells with visible fills/highlighters",
    ),
    "supplementary": (
        "no tabular or text data",
        "no body text or companion data file (XLSX / CSV) available",
    ),
    "xlsx_xml_formula_forensics": (
        "no xlsx companion",
        "no companion .xlsx/.xlsm workbook available for XML/formula forensics",
    ),
    "compliance": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "data_availability_concern": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "author_emails": (
        "no body text",
        "no body text extracted from PDF",
    ),
    "paper_mill_authorship": (
        "no body text",
        "no body text extracted from PDF",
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
    "bio_misidentified_cell_lines": (
        "no body text",
        "no body text extracted for ICLAC cell-line screening",
    ),
    "bio_nucleotide_reagent_screen": (
        "no body text",
        "no body text extracted for nucleotide/primer reagent screening",
    ),
    "image_dup": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "image_forensics": (
        "no images extracted",
        "no raster images extracted from PDF",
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
    "panel_duplicate": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "cross_paper_image": (
        "no images extracted",
        "no raster images extracted from PDF",
    ),
    "ai_generated_figure": (
        "no image or PDF source",
        "neither raster images nor PDF source available for AI-generated figure probe",
    ),
    "page_raster_dup": (
        "no pages",
        "no page bitmaps rendered for raster duplicate check",
    ),
    "panel_dup": (
        "no pages",
        "no PDF pages available for panel duplicate check",
    ),
    "metadata": (
        "PDF not ingested",
        "PDF could not be parsed; no metadata to inspect",
    ),
    "pdf_metadata": (
        "PDF not ingested",
        "PDF could not be parsed; no metadata to inspect",
    ),
    "pdf_hidden_prompt_injection": (
        "no PDF source",
        "no readable PDF source_path available for hidden/prompt-injection scan",
    ),
    "pdf_occlusion_and_clipped_images": (
        "no PDF source",
        "no readable PDF source_path available for occlusion/clipping scan",
    ),
    "pdf_vector_curve_duplication": (
        "no PDF source",
        "no readable PDF source_path available for vector curve duplication scan",
    ),
}

HANDLED_SKIP_CODES: frozenset[str] = frozenset(
    {
        "no eligible integer table",
        "no percentage column",
        "no numeric column",
        "no tabular data",
        "no tabular or text data",
        "no cross-source numbers",
        "no near-duplicate rows",
        "no cross-table copies",
        "no companion spreadsheet",
        "no xlsx companion",
        "no highlighted cells",
        "no figure OCR",
        "no OCR table grid",
        "no chart-like image",
        "no images extracted",
        "no image or PDF source",
        "no reference list",
        "no body text",
        "no pages",
        "PDF not ingested",
        "no PDF source",
    }
)


def _collect_doc_paths(doc: Any) -> list[str]:
    candidates: list[str] = []
    sp = getattr(doc, "source_path", None)
    if sp:
        candidates.append(str(sp))
    for t in getattr(doc, "tables", None) or []:
        tsp = getattr(t, "source_path", None)
        if tsp:
            candidates.append(str(tsp))
    materials = getattr(doc, "materials", None)
    if isinstance(materials, (list, tuple)):
        for m in materials:
            if isinstance(m, (str, Path)):
                candidates.append(str(m))
            elif hasattr(m, "path"):
                candidates.append(str(getattr(m, "path")))
    meta = getattr(doc, "metadata", None)
    if isinstance(meta, dict):
        for key in ("materials", "companion_paths", "source_data_paths"):
            vals = meta.get(key)
            if isinstance(vals, (list, tuple)):
                for v in vals:
                    candidates.append(str(v))
    return candidates


def _has_companion_ext(doc: Any, exts: tuple[str, ...]) -> bool:
    for raw_p in _collect_doc_paths(doc):
        p = existing_file_path(raw_p)
        if p is not None and p.suffix.lower() in exts:
            return True
    return False


def _is_readable_pdf(source_path: Any) -> bool:
    p = existing_file_path(source_path)
    return p is not None and p.suffix.lower() == ".pdf"


def _pdf_has_pages(source_path: Any) -> bool:
    p = existing_file_path(source_path)
    if p is None or p.suffix.lower() != ".pdf":
        return False
    import pymupdf as fitz

    try:
        with fitz.open(str(p)) as pdf:
            return len(pdf) >= 1
    except (fitz.FileDataError, OSError, RuntimeError, ValueError):
        return False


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

    tables = getattr(doc, "tables", None) or []
    images = getattr(doc, "images", None) or []
    text_blocks = getattr(doc, "text_blocks", None) or []
    has_body_text = any(getattr(b, "text", "").strip() for b in text_blocks)

    if code in (
        "no eligible integer table",
        "no percentage column",
        "no numeric column",
        "no tabular data",
        "no near-duplicate rows",
    ):
        if not tables:
            return True, reason
        return False, ""

    if code == "no cross-table copies":
        if len(tables) < 2:
            return True, reason
        return False, ""

    if code == "no tabular or text data":
        if not tables and not has_body_text:
            return True, reason
        return False, ""

    if code == "no cross-source numbers":
        has_companion_tbl = any(
            getattr(t, "source_kind", "") in ("xlsx", "xlsm", "csv", "tsv")
            for t in tables
        )
        if not tables or not has_companion_tbl:
            return True, reason
        return False, ""

    if code == "no companion spreadsheet":
        has_tbl_comp = any(
            getattr(t, "source_kind", "") in ("xlsx", "xlsm", "csv", "tsv")
            for t in tables
        )
        if not has_tbl_comp and not _has_companion_ext(doc, (".xlsx", ".xlsm", ".csv", ".tsv")):
            return True, reason
        return False, ""

    if code == "no xlsx companion":
        if not _has_companion_ext(doc, (".xlsx", ".xlsm")):
            return True, reason
        return False, ""

    if code == "no highlighted cells":
        if not any(getattr(t, "highlighted_cells", None) for t in tables):
            return True, reason
        return False, ""

    if code in ("no figure OCR", "no OCR table grid", "no chart-like image", "no images extracted"):
        if not images:
            return True, reason
        return False, ""

    if code == "no image or PDF source":
        if not images and not getattr(doc, "source_path", ""):
            return True, reason
        return False, ""

    if code == "no reference list":
        full_text = " ".join(getattr(b, "text", "") for b in text_blocks).lower()
        if not any(kw in full_text for kw in ("references", "bibliography", "works cited", "literature cited")):
            return True, reason
        return False, ""

    if code == "no body text":
        if not has_body_text:
            return True, reason
        return False, ""

    if code == "no pages":
        sp = getattr(doc, "source_path", "")
        if _pdf_has_pages(sp):
            return False, ""
        if not sp or (not text_blocks and not images):
            return True, reason
        return False, ""

    if code == "PDF not ingested":
        if not getattr(doc, "source_path", "") and not getattr(doc, "metadata", None):
            return True, reason
        return False, ""

    if code == "no PDF source":
        if not _is_readable_pdf(getattr(doc, "source_path", "")):
            return True, reason
        return False, ""

    return False, ""
