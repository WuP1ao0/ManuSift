"""Tests for canonical detector metadata, module_file/category taxonomy, and on_step_start pre-events."""
from __future__ import annotations

from pathlib import Path

import manusift_core.detectors as detectors_pkg
from manusift_core import CoreConfig, ParsedDoc, TextBlock, run_screening
from manusift_core.detectors import (
    DETECTOR_CATEGORIES,
    DetectorSpec,
    _DETECTOR_SPECS,
    get_detector_spec,
)
from manusift_core.engine import HEAVY_VISION_DETECTORS


VALID_CATEGORIES = {"image", "stat", "table", "pdf", "bio", "text"}


def test_all_59_detector_specs_have_real_module_and_valid_category() -> None:
    """Every built-in DetectorSpec must map to an existing .py file and one of the 6 canonical categories."""
    assert set(DETECTOR_CATEGORIES) == VALID_CATEGORIES
    assert len(_DETECTOR_SPECS) == 59

    detectors_dir = Path(detectors_pkg.__file__).resolve().parent
    seen_names: set[str] = set()

    for spec in _DETECTOR_SPECS:
        assert isinstance(spec, DetectorSpec)
        assert spec.detector_name not in seen_names, f"Duplicate detector_name: {spec.detector_name}"
        seen_names.add(spec.detector_name)

        assert spec.category in VALID_CATEGORIES, (
            f"Detector {spec.detector_name!r} has invalid category {spec.category!r}"
        )

        mod_path = detectors_dir / f"{spec.module}.py"
        assert mod_path.is_file(), (
            f"Detector {spec.detector_name!r} references missing module file: {mod_path}"
        )

        looked_up = get_detector_spec(spec.detector_name)
        assert looked_up == spec

    assert get_detector_spec("__nonexistent_detector__") is None


def test_run_screening_emits_on_step_start_strictly_before_non_skipped_and_never_for_skipped() -> None:
    """run_screening must emit on_step_start before on_step for executed detectors and skip it for skipped ones."""
    doc = ParsedDoc(
        trace_id="action_stream_unit",
        source_path="",
        metadata={"creator": "Adobe Photoshop 2024", "title": "Synthetic Paper"},
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0.0, 0.0, 500.0, 40.0),
                text="Correspondence: test@gmail.com. Across n = 10, mean = 5.14, t(18) = 1.12, p = 0.001.",
            )
        ],
        tables=[],
        images=[],
    )

    selected = [
        "metadata",              # fast, pdf, executed
        "stat_pvalue",           # fast, stat, executed
        "xlsx_xml_formula_forensics",  # fast, table, skipped (no xlsx companion)
        "image_sift_copymove",   # heavy, image, skipped (no images)
        "citation_network",      # heavy, text, skipped or executed depending on skip rules
    ]

    trace_events: list[tuple[str, str, str, str, str, int, int]] = []

    def _on_start(
        dname: str,
        module_file: str,
        category: str,
        det_tier: str,
        idx: int,
        total: int,
    ) -> None:
        trace_events.append(("start", dname, module_file, category, det_tier, idx, total))

    def _on_step(step, idx: int, total: int) -> None:
        trace_events.append(
            (f"step:{step.status}", step.detector, step.module_file, step.category, step.tier, idx, total)
        )

    outcome = run_screening(
        doc,
        detectors=selected,
        config=CoreConfig(
            crossref_enabled=False,
            openalex_enabled=False,
            das_resolution_enabled=False,
            fingerprint_index_path=None,
        ),
        on_step=_on_step,
        on_step_start=_on_start,
    )

    step_by_det = {s.detector: s for s in outcome.steps}
    assert set(step_by_det.keys()) == set(selected)

    executed = [s for s in outcome.steps if s.status != "skipped"]
    skipped = [s for s in outcome.steps if s.status == "skipped"]
    assert len(executed) >= 2
    assert len(skipped) >= 1
    assert step_by_det["image_sift_copymove"].status == "skipped"
    assert step_by_det["image_sift_copymove"].module_file == "sift_copymove.py"
    assert step_by_det["image_sift_copymove"].category == "image"
    assert step_by_det["image_sift_copymove"].tier == "heavy"

    heavy_set = set(HEAVY_VISION_DETECTORS)
    for s in outcome.steps:
        spec = get_detector_spec(s.detector)
        assert spec is not None
        assert s.module_file == f"{spec.module}.py"
        assert s.category == spec.category
        assert s.category in VALID_CATEGORIES
        assert s.tier == ("heavy" if s.detector in heavy_set else "fast")

    # Verify ordering: start strictly precedes step for non-skipped; never emitted for skipped
    started_detectors = [e[1] for e in trace_events if e[0] == "start"]
    assert set(started_detectors) == {s.detector for s in executed}
    for s in skipped:
        assert s.detector not in started_detectors

    for s in executed:
        start_positions = [i for i, e in enumerate(trace_events) if e[0] == "start" and e[1] == s.detector]
        end_positions = [i for i, e in enumerate(trace_events) if e[0].startswith("step:") and e[1] == s.detector]
        assert len(start_positions) == 1 and len(end_positions) == 1
        assert start_positions[0] < end_positions[0]
        assert end_positions[0] == start_positions[0] + 1
        start_ev = trace_events[start_positions[0]]
        assert start_ev[2] == s.module_file
        assert start_ev[3] == s.category
        assert start_ev[4] == s.tier
