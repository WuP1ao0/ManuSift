"""Clean, stateless deterministic forensic engine entrypoints for manusift-core.

Zero UI, zero FastAPI, zero LLM, zero ambient global directories.
"""
from __future__ import annotations

import math
import os
import shutil
import time
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any, Callable

from .config import CoreConfig, use_config
from .contracts import Finding, ParsedDoc
from .detectors import _DETECTOR_SPECS, DetectorResult
from .postprocess import (
    EvidenceCoverage,
    Issue,
    aggregate_findings,
    calibrate_findings,
    compute_calibrated_verdict,
    compute_evidence_coverage,
    enrich_findings_with_locations,
)
from .runtime_cache import bind_runtime_cache
from .skip_rules import should_skip_detector

# Canonical 51 offline-pipeline detectors split into fast (<60ms) vs heavy vision/raster tiers.
FAST_TIER_DETECTORS: tuple[str, ...] = (
    "metadata",
    "pdf_metadata",
    "supplementary",
    "author_emails",
    "compliance",
    "data_availability_concern",
    "paper_mill_authorship",
    "paper_mill_template",
    "ref_duplicate",
    "ref_format_anomaly",
    "text_patterns",
    "text_tortured_phrases",
    "bio_misidentified_cell_lines",
    "bio_nucleotide_reagent_screen",
    "pdf_hidden_prompt_injection",
    "stat_grim",
    "stat_pvalue",
    "stat_pvalue_pileup",
    "stat_sprite",
    "stat_percent",
    "stat_corr_psd",
    "stat_clinical_integrity",
    "table_relationships",
    "table_benford",
    "table_duplicate_row",
    "table_near_duplicate_row",
    "table_cross_copy",
    "table_outlier",
    "table_round_bias",
    "table_file_metadata",
    "table_highlight_focus",
    "source_data_consistency",
    "xlsx_xml_formula_forensics",
)

HEAVY_VISION_DETECTORS: tuple[str, ...] = (
    "image_dup",
    "image_forensics",
    "image_sift_copymove",
    "image_noise_inconsistency",
    "ai_generated_figure",
    "panel_dup",
    "panel_duplicate",
    "page_raster_dup",
    "pdf_occlusion_and_clipped_images",
    "pdf_vector_curve_duplication",
    "chart_data_extract",
    "forest_plot",
    "figure_table_consistency",
    "figure_stat_text",
    "figure_grim",
    "cross_paper_image",
    "citation_network",
    "cited_retraction",
)

BUILTIN_PIPELINE_DETECTORS: tuple[str, ...] = FAST_TIER_DETECTORS + HEAVY_VISION_DETECTORS

_SPEC_BY_NAME = {s.detector_name: s for s in _DETECTOR_SPECS}
_DETECTOR_CLASS_CACHE: dict[str, type[Any]] = {}


@dataclass(frozen=True)
class DetectorStepOutcome:
    detector: str
    status: str  # "done" | "skipped" | "failed"
    duration_ms: float
    finding_count: int = 0
    reason: str = ""
    module_file: str = ""
    category: str = "other"
    tier: str = "fast"
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScreeningOutcome:
    trace_id: str
    findings: list[Finding]
    issues: list[Issue]
    verdict: str  # "clean" | "suspect" | "flagged"
    score: float
    steps: list[DetectorStepOutcome] = field(default_factory=list)
    detector_errors: dict[str, str] = field(default_factory=dict)
    evidence_coverage: EvidenceCoverage | None = None


def list_registered_detectors() -> list[str]:
    return sorted(_SPEC_BY_NAME.keys())


def load_detector(detector_name: str) -> Any:
    cls = _DETECTOR_CLASS_CACHE.get(detector_name)
    if cls is None:
        spec = _SPEC_BY_NAME.get(detector_name)
        if spec is None:
            raise KeyError(f"Unknown detector: {detector_name}")
        mod = import_module(f"manusift_core.detectors.{spec.module}")
        cls = getattr(mod, spec.class_name)
        _DETECTOR_CLASS_CACHE[detector_name] = cls
    return cls()


def ingest_document(
    pdf_path: Path,
    *,
    trace_id: str,
    work_dir: Path,
    companion_paths: list[Path] | None = None,
    config: CoreConfig | None = None,
) -> ParsedDoc:
    """Parse a PDF + optional companion Source Data (.xlsx/.csv/SI .pdf) into an immutable ParsedDoc.

    All extracted files are scoped strictly under `work_dir / trace_id`.
    """
    from .ingest.companion_pdf import merge_companion_pdf_images
    from .ingest.pdf import parse_pdf
    from .path_utils import existing_file_path

    src_pdf = existing_file_path(pdf_path)
    if src_pdf is None:
        raise FileNotFoundError(f"PDF file not found: {pdf_path!r}")

    cfg = config or CoreConfig(cache_dir=work_dir / "_cache")
    job_root = work_dir / trace_id
    inputs_dir = job_root / "inputs"
    materials_dir = inputs_dir / "materials"
    images_dir = job_root / "images"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    staged_pdf = inputs_dir / "original.pdf"
    if not staged_pdf.is_file():
        try:
            os.link(src_pdf, staged_pdf)
        except OSError:
            shutil.copy2(src_pdf, staged_pdf)

    if companion_paths:
        materials_dir.mkdir(parents=True, exist_ok=True)
        seen_sources: set[Path] = set()
        for idx, raw_cp in enumerate(companion_paths):
            cp = existing_file_path(raw_cp)
            if cp is None:
                continue
            try:
                resolved_cp = cp.resolve()
            except OSError:
                resolved_cp = cp
            if resolved_cp in seen_sources:
                continue
            seen_sources.add(resolved_cp)
            dst = materials_dir / cp.name
            if dst.exists():
                try:
                    if os.path.samefile(cp, dst):
                        continue
                except OSError:
                    pass
                dst = materials_dir / f"{idx:02d}__{cp.name}"
            if not dst.is_file():
                try:
                    os.link(cp, dst)
                except OSError:
                    shutil.copy2(cp, dst)

    with use_config(cfg):
        doc = parse_pdf(staged_pdf, trace_id=trace_id, workspace_dir=work_dir)
        if materials_dir.is_dir():
            doc = merge_companion_pdf_images(doc, materials_dir=materials_dir, images_dir=images_dir)
        return doc


def run_single_detector(
    doc: ParsedDoc,
    detector_name: str,
    *,
    config: CoreConfig | None = None,
    respect_skip_rules: bool = False,
) -> DetectorResult:
    """Execute one named detector against an already-ingested ParsedDoc."""
    cfg = config or CoreConfig()
    with use_config(cfg):
        if respect_skip_rules:
            skip_it, _ = should_skip_detector(detector_name, doc, is_builtin=True)
            if skip_it:
                return DetectorResult(detector=detector_name, ok=True, findings=[], duration_ms=0)
        det = load_detector(detector_name)
        t0 = time.perf_counter()
        try:
            res = det.run(doc)
            return res
        except Exception as exc:  # noqa: BLE001
            dur_ms = int((time.perf_counter() - t0) * 1000)
            return DetectorResult(
                detector=detector_name,
                ok=False,
                findings=[],
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=dur_ms,
            )


def compute_verdict(
    issues: list[Issue],
    suspect_medium_threshold: int | None = None,
    *,
    findings: list[Finding] | None = None,
) -> tuple[str, float]:
    return compute_calibrated_verdict(
        issues,
        findings=findings,
        suspect_medium_threshold=suspect_medium_threshold,
    )


def run_screening(
    doc: ParsedDoc,
    *,
    tier: str = "full",
    detectors: list[str] | None = None,
    config: CoreConfig | None = None,
    on_step: Callable[[DetectorStepOutcome, int, int], None] | None = None,
    on_step_start: Callable[[str, str, str, str, int, int], None] | None = None,
) -> ScreeningOutcome:
    """Run tiered screening -> severity calibration -> union-find issue aggregation."""
    cfg = config or CoreConfig()
    if detectors is not None:
        selected = list(detectors)
    elif tier == "fast":
        selected = list(FAST_TIER_DETECTORS)
    else:
        selected = list(BUILTIN_PIPELINE_DETECTORS)

    raw_findings: list[Finding] = []
    steps: list[DetectorStepOutcome] = []
    errors: dict[str, str] = {}
    total = len(selected)
    heavy_set = frozenset(HEAVY_VISION_DETECTORS)

    with use_config(cfg), bind_runtime_cache(doc):
        for idx, dname in enumerate(selected, 1):
            spec = _SPEC_BY_NAME.get(dname)
            module_file = f"{spec.module}.py" if spec else f"{dname}.py"
            category = spec.category if spec else "other"
            det_tier = "heavy" if dname in heavy_set else "fast"

            skip_it, skip_reason = should_skip_detector(dname, doc, is_builtin=True)
            if skip_it:
                step = DetectorStepOutcome(
                    detector=dname,
                    status="skipped",
                    duration_ms=0.0,
                    reason=skip_reason,
                    module_file=module_file,
                    category=category,
                    tier=det_tier,
                )
                steps.append(step)
                if on_step:
                    on_step(step, idx, total)
                continue

            if on_step_start:
                on_step_start(dname, module_file, category, det_tier, idx, total)

            t0 = time.perf_counter()
            try:
                det = load_detector(dname)
                res = det.run(doc)
                dur = round((time.perf_counter() - t0) * 1000.0, 1)
                if res.ok:
                    raw_findings.extend(res.findings)
                    step = DetectorStepOutcome(
                        detector=dname,
                        status="done",
                        duration_ms=dur,
                        finding_count=len(res.findings),
                        module_file=module_file,
                        category=category,
                        tier=det_tier,
                        stats=dict(getattr(res, "stats", None) or {}),
                    )
                else:
                    err = str(res.error or "unknown detector failure")
                    errors[dname] = err
                    step = DetectorStepOutcome(
                        detector=dname,
                        status="failed",
                        duration_ms=dur,
                        reason=err,
                        module_file=module_file,
                        category=category,
                        tier=det_tier,
                        stats=dict(getattr(res, "stats", None) or {}),
                    )
            except Exception as exc:  # noqa: BLE001
                dur = round((time.perf_counter() - t0) * 1000.0, 1)
                err = f"{type(exc).__name__}: {exc}"
                errors[dname] = err
                step = DetectorStepOutcome(
                    detector=dname,
                    status="failed",
                    duration_ms=dur,
                    reason=err,
                    module_file=module_file,
                    category=category,
                    tier=det_tier,
                )

            steps.append(step)
            if on_step:
                on_step(step, idx, total)

        raw_findings = enrich_findings_with_locations(raw_findings, doc)

        if cfg.finding_calibrate:
            front_text = "\n".join(b.text for b in getattr(doc, "text_blocks", []) if getattr(b, "page", 99) < 2)
            calibrated = calibrate_findings(raw_findings, metadata=getattr(doc, "metadata", None), text=front_text)
        else:
            calibrated = raw_findings

        issues = aggregate_findings(calibrated)
        verdict, score = compute_verdict(issues, findings=calibrated)
        offline_mode = not (
            bool(cfg.crossref_enabled)
            or bool(cfg.openalex_enabled)
            or cfg.fingerprint_index_path is not None
        )
        coverage = compute_evidence_coverage(doc, steps, verdict=verdict, offline_mode=offline_mode)

    return ScreeningOutcome(
        trace_id=doc.trace_id,
        findings=calibrated,
        issues=issues,
        verdict=verdict,
        score=score,
        steps=steps,
        detector_errors=errors,
        evidence_coverage=coverage,
    )
