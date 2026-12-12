"""Lightweight detector registry.

The public API still supports ``from manusift.detectors import
MetadataDetector`` and ``iter_registered_detectors()``, but importing this
package no longer imports every detector implementation. Several image/OCR
detectors pull in numpy, OpenCV, EasyOCR, or Torch; importing them during
pytest collection made a plain ``python -m pytest -q`` consume gigabytes of
memory before most tests had even started.

Detector metadata lives in ``_DETECTOR_SPECS``. Class objects are imported
only when a caller asks for a specific detector or iterates the full registry.
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Iterable, Literal

from .base import Detector, DetectorResult, run_detectors
from .registry import entry_point_names, iter_entrypoint_detectors

DetectorCategory = Literal["image", "stat", "table", "pdf", "bio", "text"]
DETECTOR_CATEGORIES: tuple[DetectorCategory, ...] = (
    "image",
    "stat",
    "table",
    "pdf",
    "bio",
    "text",
)


@dataclass(frozen=True)
class DetectorSpec:
    class_name: str
    module: str
    detector_name: str
    category: str = "other"
    description: str = ""
    requires: tuple[str, ...] = ()
    default_enabled: bool = True


_DETECTOR_SPECS: tuple[DetectorSpec, ...] = (
    DetectorSpec("AIGeneratedFigureDetector", "ai_generated_figure", "ai_generated_figure", category="image"),
    DetectorSpec("AHashDetector", "imagehash_dup", "imagehash_ahash", category="image"),
    DetectorSpec("PaperMillAuthorshipDetector", "paper_mill_authorship", "paper_mill_authorship", category="text"),
    DetectorSpec("AuthorEmailAnalyzer", "author_emails", "author_emails", category="text"),
    DetectorSpec("BenfordDetector", "table_stats", "table_benford", category="table"),
    DetectorSpec("ChartDataExtractorDetector", "chart_data_extract", "chart_data_extract", category="stat"),
    DetectorSpec("CitationNetworkDetector", "citation_network", "citation_network", category="text"),
    DetectorSpec("CitedRetractionDetector", "cited_retraction", "cited_retraction", category="text"),
    DetectorSpec(
        "ClinicalStatIntegrityDetector",
        "stat_clinical_integrity",
        "stat_clinical_integrity",
        category="stat",
        description="Run Carlisle-Stouffer-Fisher RCT Table 1 balance test, OR/HR/RR 95% CI consistency, k/N percentage arithmetic, and CONSORT participant-flow checks.",
        requires=("text_blocks", "tables"),
        default_enabled=True,
    ),
    DetectorSpec("ComplianceStatementDetector", "compliance", "compliance", category="text"),
    DetectorSpec("DHashDetector", "imagehash_dup", "imagehash_dhash", category="image"),
    DetectorSpec("DataAvailabilityConcernDetector", "data_availability_concern", "data_availability_concern", category="text"),
    DetectorSpec("DuplicateReferenceDetector", "references", "ref_duplicate", category="text"),
    DetectorSpec("DuplicateRowDetector", "table_stats", "table_duplicate_row", category="table"),
    DetectorSpec("FigureGRIMDetector", "figure_grim", "figure_grim", category="stat"),
    DetectorSpec("FigureStatTextDetector", "figure_stat_text", "figure_stat_text", category="stat"),
    DetectorSpec("FigureTableOCRDetector", "figure_table_ocr", "figure_table_ocr", category="stat"),
    DetectorSpec("FigureTextCrossCheckDetector", "figure_table_consistency", "figure_table_consistency", category="stat"),
    DetectorSpec("ForestPlotDetector", "forest_plot", "forest_plot", category="stat"),
    DetectorSpec(
        "SourceDataConsistencyDetector",
        "source_data_consistency",
        "source_data_consistency",
        category="table",
    ),
    DetectorSpec("GrimTestDetector", "stat_consistency", "stat_grim", category="stat"),
    DetectorSpec(
        "PValuePileupDetector", "stat_extra", "stat_pvalue_pileup", category="stat"
    ),
    DetectorSpec("SpriteLiteDetector", "stat_extra", "stat_sprite", category="stat"),
    DetectorSpec(
        "CorrelationMatrixPSDDetector", "stat_extra", "stat_corr_psd", category="stat"
    ),
    DetectorSpec("ImageDuplicateDetector", "image_dup", "image_dup", category="image"),
    DetectorSpec(
        "CrossPaperImageDetector", "cross_paper_image", "cross_paper_image", category="image"
    ),
    DetectorSpec("ImageForensicsDetector", "image_forensics", "image_forensics", category="image"),
    DetectorSpec("ImageStatisticsDetector", "image_statistics", "image_statistics", category="image"),
    DetectorSpec("MetadataDetector", "metadata", "metadata", category="pdf"),
    DetectorSpec(
        "MisidentifiedCellLineDetector",
        "bio_reagents",
        "bio_misidentified_cell_lines",
        category="bio",
        description="Screen manuscript prose and tables against offline ICLAC register of misidentified and cross-contaminated cell lines.",
        requires=("text_blocks",),
        default_enabled=True,
    ),
    DetectorSpec("NoiseInconsistencyDetector", "noise_inconsistency", "image_noise_inconsistency", category="image"),
    DetectorSpec(
        "NucleotideReagentDetector",
        "bio_reagents",
        "bio_nucleotide_reagent_screen",
        category="bio",
        description="Screen PCR primers and siRNA/shRNA sequences for cross-target reuse, identical F/R primers, non-IUPAC typos, and extreme homopolymer/GC anomalies.",
        requires=("text_blocks",),
        default_enabled=True,
    ),
    DetectorSpec("OutlierDetector", "table_stats", "table_outlier", category="table"),
    DetectorSpec("PHashDetector", "imagehash_dup", "imagehash_phash", category="image"),
    DetectorSpec("PValueConsistencyDetector", "stat_consistency", "stat_pvalue", category="stat"),
    DetectorSpec("PageRasterDuplicateDetector", "page_raster_dup", "page_raster_dup", category="image"),
    DetectorSpec("PanelDuplicateDetector", "panel_dup", "panel_dup", category="image"),
    DetectorSpec("PanelSegmentationDetector", "panel_segmentation", "panel_duplicate", category="image"),
    DetectorSpec("PaperMillTemplateDetector", "paper_mill_template", "paper_mill_template", category="text"),
    DetectorSpec(
        "PdfHiddenPromptInjectionDetector",
        "pdf_structural_forensics",
        "pdf_hidden_prompt_injection",
        category="pdf",
        description="Detect stealth PDF text (white-on-white, microscopic font, off-page, invisible 3 Tr) and adversarial AI-reviewer prompt injections.",
        requires=("source_path",),
        default_enabled=True,
    ),
    DetectorSpec("PdfMetadataDetector", "pdf_metadata", "pdf_metadata", category="pdf"),
    DetectorSpec(
        "PdfOcclusionAndClipDetector",
        "pdf_structural_forensics",
        "pdf_occlusion_and_clipped_images",
        category="pdf",
        description="Detect opaque white cover-up rectangles occluding underlying image/text and severely clipped embedded raster XObjects.",
        requires=("source_path",),
        default_enabled=True,
    ),
    DetectorSpec(
        "PdfVectorCurveDupDetector",
        "pdf_structural_forensics",
        "pdf_vector_curve_duplication",
        category="pdf",
        description="Detect duplicated vector polylines and experimental spectra across PDF figures and pages.",
        requires=("source_path",),
        default_enabled=True,
    ),
    DetectorSpec("PercentDivisibilityDetector", "stat_consistency", "stat_percent", category="stat"),
    DetectorSpec("ReferenceFormatAnomalyDetector", "references", "ref_format_anomaly", category="text"),
    DetectorSpec("RoundBiasDetector", "table_stats", "table_round_bias", category="table"),
    DetectorSpec("SiftCopyMoveDetector", "sift_copymove", "image_sift_copymove", category="image"),
    DetectorSpec("SsimDuplicateDetector", "ssim", "image_ssim", category="image"),
    DetectorSpec("SupplementaryFileDetector", "supplementary", "supplementary", category="pdf"),
    DetectorSpec("TableRelationshipDetector", "table_relationships", "table_relationships", category="table"),
    DetectorSpec("NearDuplicateRowDetector", "table_forensics", "table_near_duplicate_row", category="table"),
    DetectorSpec("CrossTableCopyDetector", "table_forensics", "table_cross_copy", category="table"),
    DetectorSpec("TableFileMetadataDetector", "table_forensics", "table_file_metadata", category="table"),
    DetectorSpec("TableForensicsDetector", "table_forensics", "table_forensics", category="table"),
    DetectorSpec("TableHighlightFocusDetector", "table_highlight", "table_highlight_focus", category="table"),
    DetectorSpec("TextPatternDetector", "text_patterns", "text_patterns", category="text"),
    DetectorSpec("TorturedPhrasesDetector", "tortured_phrases", "text_tortured_phrases", category="text"),
    DetectorSpec("WHashDetector", "imagehash_dup", "imagehash_whash", category="image"),
    DetectorSpec(
        "XlsxFormulaAndXmlDetector",
        "xlsx_formula_forensics",
        "xlsx_xml_formula_forensics",
        category="table",
        description="Screen companion Excel workbooks for hardcoded formula overrides, fudge-factor constants, cached-vs-eval mismatches, calcChain.xml disorder, hidden sheets/rows/cols, and raw-vs-PDF Mean±SD discrepancies.",
        requires=("xlsx_companion",),
        default_enabled=True,
    ),
)

_SPECS_BY_CLASS = {spec.class_name: spec for spec in _DETECTOR_SPECS}
_SPECS_BY_NAME = {spec.detector_name: spec for spec in _DETECTOR_SPECS}


def get_detector_spec(detector_name: str) -> DetectorSpec | None:
    """Return canonical metadata for a built-in detector without importing it."""
    return _SPECS_BY_NAME.get(detector_name)


def detector_class_names() -> list[str]:
    return [spec.class_name for spec in _DETECTOR_SPECS]


def detector_name_for_class(class_name: str) -> str:
    return _SPECS_BY_CLASS[class_name].detector_name


def load_detector_class(class_name: str) -> type:
    spec = _SPECS_BY_CLASS[class_name]
    module = import_module(f"{__name__}.{spec.module}")
    cls = getattr(module, spec.class_name)
    globals()[class_name] = cls
    return cls


def __getattr__(name: str) -> object:
    if name in _SPECS_BY_CLASS:
        return load_detector_class(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def iter_registered_detectors() -> Iterable[Detector]:
    """Yield every built-in detector instance in canonical order."""
    for spec in _DETECTOR_SPECS:
        yield load_detector_class(spec.class_name)()


def detector_names() -> list[str]:
    """Return built-in detector names without importing implementations."""
    return [spec.detector_name for spec in _DETECTOR_SPECS]


def _parse_allowlist_env() -> set[str] | None:
    """Parse the
    ``MANUSIFT_DETECTORS``
    environment variable
    into a detector
    allowlist set.

    R-2026-06-15 (Phase 3 + P3-9):
    the audit's recommended
    detector allowlist.
    Format:
    ``MANUSIFT_DETECTORS="image_dup,image_forensics,..."``
    (comma-separated,
    whitespace
    ignored).  Empty
    string or unset
    means "all
    detectors" (no
    filtering).  Unknown
    names in the
    allowlist are
    silently ignored
    (the user can
    mistype without
    crashing; the
    actual filter
    happens in
    ``iter_allowed_detectors``).

    Returns:
      ``None`` for "no
      allowlist" (run
      all detectors), or
      a ``set`` of
      detector names to
      keep.
    """
    import os

    raw = os.environ.get("MANUSIFT_DETECTORS", "")
    raw = raw.strip()
    if not raw:
        return None
    names = {
        n.strip()
        for n in raw.split(",")
        if n.strip()
    }
    return names or None


def iter_allowed_detectors() -> Iterable[Detector]:
    """Yield only the
    detectors enabled
    by the
    ``MANUSIFT_DETECTORS``
    allowlist env var.

    R-2026-06-15 (Phase 3 + P3-9):
    the audit's
    recommended filter
    for CI / per-pipeline
    subsets.  The
    pipeline runner
    (``run_manusift.py``)
    should switch to
    this function in
    P3-9 follow-up;
    the change here is
    the helper itself.
    """
    allow = _parse_allowlist_env()
    if allow is None:
        yield from iter_registered_detectors()
        return
    for det in iter_registered_detectors():
        if getattr(det, "name", "") in allow:
            yield det


__all__ = sorted(
    {
        "DETECTOR_CATEGORIES",
        "Detector",
        "DetectorCategory",
        "DetectorResult",
        "DetectorSpec",
        "get_detector_spec",
        "run_detectors",
        "iter_registered_detectors",
        "detector_names",
        "detector_class_names",
        "detector_name_for_class",
        "load_detector_class",
        "entry_point_names",
        "iter_entrypoint_detectors",
        *detector_class_names(),
    }
)
