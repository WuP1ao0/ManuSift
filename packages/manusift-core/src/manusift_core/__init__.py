"""ManuSift v2 pure deterministic forensic kernel."""
from .config import CoreConfig, get_settings, use_config
from .contracts import ExtractedImage, ExtractedTable, Finding, ParsedDoc, TextBlock
from .engine import (
    BUILTIN_PIPELINE_DETECTORS,
    FAST_TIER_DETECTORS,
    HEAVY_VISION_DETECTORS,
    DetectorStepOutcome,
    ScreeningOutcome,
    compute_verdict,
    ingest_document,
    list_registered_detectors,
    load_detector,
    run_screening,
    run_single_detector,
)
from .normalize import normalize_finding
from .postprocess import Issue, aggregate_findings, calibrate_findings

__all__ = [
    "BUILTIN_PIPELINE_DETECTORS",
    "FAST_TIER_DETECTORS",
    "HEAVY_VISION_DETECTORS",
    "CoreConfig",
    "DetectorStepOutcome",
    "ExtractedImage",
    "ExtractedTable",
    "Finding",
    "Issue",
    "ParsedDoc",
    "ScreeningOutcome",
    "TextBlock",
    "aggregate_findings",
    "calibrate_findings",
    "compute_verdict",
    "get_settings",
    "ingest_document",
    "list_registered_detectors",
    "load_detector",
    "normalize_finding",
    "run_screening",
    "run_single_detector",
    "use_config",
]
