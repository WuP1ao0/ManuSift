"""Structured evidence coverage and abstention state machine (P2.2).

Quantifies what modalities were actually inspectable from the submitted
artifacts (PDF text layer, embedded rasters, PDF tables, companion Excel/CSV
Source Data, offline vs online cross-paper/citation scope) so downstream UIs
and forensic agents can distinguish ``verified_clean`` from
``insufficient_evidence`` rather than falsely endorsing unverifiable papers.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Sequence

from ..contracts import ParsedDoc
from ..path_utils import existing_file_path

SufficiencyStatus = Literal["sufficient_for_screening", "partial_coverage", "insufficient_evidence"]

_PDF_TABLE_KINDS = frozenset({"pdf_native", "pdf_plumber", "pdf_text_table", "pdf_text_stat"})
_COMPANION_TABLE_KINDS = frozenset({"xlsx", "xlsm", "xls", "csv", "tsv", "json"})
_COMPANION_DATA_EXTS = frozenset({".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".json", ".zip", ".ods"})
_KNOWN_TRUNCATION_FLAGS = frozenset(
    {
        "truncated_rows",
        "truncated_cols",
        "truncated_sheets",
        "deadline_hit",
        "streamed_no_highlights",
        "highlights_unavailable",
        "fig_split_skipped",
        "cells_truncated",
        "sheets_truncated",
        "sheets_truncated_workbooks",
        "sheets_skipped",
        "cells_skipped",
        "rows_capped",
        "budget_exceeded",
        "budget_exceeded_workbooks",
        "budget_capped",
        "src_capped",
        "pdf_capped",
        "truncated",
    }
)
_STEP_STAT_CAP_KEYS = frozenset(
    {
        "sheets_truncated_workbooks",
        "sheets_truncated",
        "cells_truncated",
        "budget_exceeded",
        "budget_exceeded_workbooks",
        "rows_capped",
        "budget_capped",
        "src_capped",
        "pdf_capped",
    }
)


@dataclass(frozen=True)
class EvidenceCoverage:
    sufficiency_status: SufficiencyStatus
    abstention_recommended: bool
    page_count: int
    text_char_count: int
    extracted_image_count: int
    pdf_table_count: int
    companion_table_count: int
    detectors_executed: int
    detectors_skipped: int
    detectors_failed: int
    checked_modalities: tuple[str, ...]
    missing_modalities: tuple[str, ...]
    unverifiable_reasons: tuple[str, ...]
    abstention_reasons: tuple[str, ...] = ()
    clearance_withheld: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "sufficiency_status": self.sufficiency_status,
            "abstention_recommended": self.abstention_recommended,
            "clearance_withheld": self.clearance_withheld,
            "abstention_reasons": list(self.abstention_reasons),
            "page_count": self.page_count,
            "text_char_count": self.text_char_count,
            "extracted_image_count": self.extracted_image_count,
            "pdf_table_count": self.pdf_table_count,
            "companion_table_count": self.companion_table_count,
            "detectors_executed": self.detectors_executed,
            "detectors_skipped": self.detectors_skipped,
            "detectors_failed": self.detectors_failed,
            "checked_modalities": list(self.checked_modalities),
            "missing_modalities": list(self.missing_modalities),
            "unverifiable_reasons": list(self.unverifiable_reasons),
        }


def _collect_truncation_reasons(
    doc: ParsedDoc,
    steps: list[Any],
    *,
    companion_table_count: int | None = None,
) -> list[str]:
    """Collect structured truncation / budget-cap reasons separated by source kind and detector."""
    companion_flags: set[str] = set()
    pdf_flags: set[str] = set()
    step_reasons: list[str] = []
    seen_step_reasons: set[str] = set()

    if companion_table_count is None:
        companion_table_count = sum(
            1
            for t in (getattr(doc, "tables", None) or [])
            if str(getattr(t, "source_kind", "")) in _COMPANION_TABLE_KINDS
        )

    def _is_truthy_cap(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val > 0
        if isinstance(val, str):
            return bool(val.strip()) and val.strip().lower() not in ("0", "false", "no", "none")
        return bool(val)

    def _scan_cap_dict(cap_dict: dict[str, Any], target: set[str]) -> None:
        for raw_k, val in cap_dict.items():
            k = str(raw_k).strip()
            if not k or not _is_truthy_cap(val):
                continue
            if (
                k in _KNOWN_TRUNCATION_FLAGS
                or k.startswith("truncated_")
                or k.endswith("_truncated")
                or k.endswith("_capped")
                or k.endswith("_skipped")
                or k.endswith("_exceeded")
            ):
                target.add(k)

    for tbl in getattr(doc, "tables", None) or []:
        tinfo = getattr(tbl, "truncation_info", None)
        if not isinstance(tinfo, dict) or not tinfo:
            continue
        sk = str(getattr(tbl, "source_kind", "") or "")
        if sk in _PDF_TABLE_KINDS:
            _scan_cap_dict(tinfo, pdf_flags)
        elif sk in _COMPANION_TABLE_KINDS:
            _scan_cap_dict(tinfo, companion_flags)
        else:
            _scan_cap_dict(tinfo, companion_flags)

    meta = getattr(doc, "metadata", None)
    if isinstance(meta, dict):
        ingest_caps = meta.get("ingest_caps")
        if isinstance(ingest_caps, dict) and ingest_caps:
            _scan_cap_dict(ingest_caps, companion_flags)

    for s in steps or []:
        det_name = str(getattr(s, "detector", "") or "detector").strip() or "detector"
        det_lower = det_name.lower()
        cat_lower = str(getattr(s, "category", "") or "").lower()
        is_table_detector = (
            cat_lower == "table" or det_lower.startswith("table_")
        ) and not det_lower.startswith(("xlsx_", "source_data_"))
        step_prefix = (
            "pdf_text_truncated"
            if (is_table_detector and companion_table_count == 0)
            else "companion_data_truncated"
        )
        stats = getattr(s, "stats", None)
        step_keys: list[str] = []
        if isinstance(stats, dict) and stats:
            for raw_k, val in stats.items():
                k = str(raw_k).strip()
                if not k or not _is_truthy_cap(val):
                    continue
                if (
                    k in _STEP_STAT_CAP_KEYS
                    or k.startswith("truncated_")
                    or k.endswith("_truncated")
                    or k.endswith("_capped")
                    or k.endswith("_exceeded")
                ):
                    step_keys.append(k)
        step_key_set = set(step_keys)
        step_key_set = {
            k
            for k in step_key_set
            if not (k.endswith("_workbooks") and k[: -len("_workbooks")] in step_key_set)
        }
        for k in sorted(step_key_set):
            r = f"{step_prefix}:{det_name}:{k}"
            if r not in seen_step_reasons:
                seen_step_reasons.add(r)
                step_reasons.append(r)

        if not step_key_set:
            reason = str(getattr(s, "reason", "") or "").lower()
            if getattr(s, "status", "") == "done" and reason:
                key_hint = ""
                if "budget_exceeded" in reason:
                    key_hint = "budget_exceeded"
                elif "budget_capped" in reason or "capped" in reason:
                    key_hint = "budget_capped"
                elif "truncat" in reason:
                    key_hint = "truncated"
                if key_hint:
                    r = f"{step_prefix}:{det_name}:{key_hint}"
                    if r not in seen_step_reasons:
                        seen_step_reasons.add(r)
                        step_reasons.append(r)

    out: list[str] = []
    if companion_flags:
        out.append(f"companion_data_truncated:{','.join(sorted(companion_flags))}")
    if pdf_flags:
        out.append(f"pdf_text_truncated:{','.join(sorted(pdf_flags))}")
    out.extend(step_reasons)
    return out


def _step_modalities(step: Any) -> set[str]:
    """Map a screening step to the evidence modality/modalities it inspects."""
    cat = str(getattr(step, "category", "") or "").lower()
    det = str(getattr(step, "detector", "") or "").lower()
    out: set[str] = set()

    if cat == "image" or det.startswith(
        ("image", "panel_", "page_raster", "ai_generated", "cross_paper", "chart_", "figure_", "forest_")
    ):
        out.add("embedded_images")
    if det.startswith(("pdf_occlusion", "pdf_vector")):
        out.add("embedded_images")

    if det.startswith(("xlsx_", "source_data_")):
        out.add("companion_source_data")
    elif cat == "table" or det.startswith("table_"):
        out.update({"pdf_tables", "companion_source_data"})

    if cat in ("text", "stat", "bio", "pdf") or det.startswith(
        ("text_", "stat_", "bio_", "ref_", "paper_mill_", "compliance", "citation_", "cited_", "author_", "data_availability")
    ):
        out.add("text_and_statistics")

    return out


def _failed_sole_available_modality(steps: list[Any], checked_modalities: list[str]) -> str | None:
    """Return the affected modality when detector failures hit the sole available evidence channel."""
    failed_steps = [s for s in (steps or []) if getattr(s, "status", "") == "failed"]
    if not failed_steps:
        return None

    non_text = [m for m in checked_modalities if m != "text_and_statistics"]
    if len(checked_modalities) == 1:
        sole = checked_modalities[0]
        for s in failed_steps:
            mods = _step_modalities(s)
            if not mods or sole in mods:
                return sole
    elif len(non_text) == 1:
        sole = non_text[0]
        for s in failed_steps:
            if sole in _step_modalities(s):
                return sole

    executed = sum(1 for s in (steps or []) if getattr(s, "status", "") == "done")
    if executed == 0:
        return checked_modalities[0] if checked_modalities else "all_detectors"

    return None


def _has_attached_companions(
    doc: ParsedDoc,
    companion_paths: Sequence[str | Path] | None = None,
) -> bool:
    """Return True when companion Source Data file(s) were supplied for this document."""
    if companion_paths:
        for cp in companion_paths:
            if cp is not None and str(cp).strip():
                return True

    for attr in ("companion_paths", "materials"):
        vals = getattr(doc, attr, None)
        if isinstance(vals, (list, tuple, set)):
            for v in vals:
                if v is not None and str(getattr(v, "path", v)).strip():
                    return True

    meta = getattr(doc, "metadata", None)
    if isinstance(meta, dict):
        for key in ("companion_paths", "companion_files", "materials", "source_data_paths"):
            vals = meta.get(key)
            if isinstance(vals, (list, tuple, set)):
                for v in vals:
                    if v is not None and str(getattr(v, "path", v)).strip():
                        return True
            elif isinstance(vals, (str, Path)) and str(vals).strip():
                return True
        if bool(meta.get("has_companions")) or int(meta.get("companion_file_count") or 0) > 0:
            return True

    source_path = existing_file_path(getattr(doc, "source_path", None))
    if source_path is not None:
        try:
            materials_dir = source_path.parent / "materials"
            if materials_dir.is_dir():
                for entry in materials_dir.iterdir():
                    if entry.name.startswith(".") or entry.name == "_archives":
                        continue
                    if entry.is_file() and entry.suffix.lower() in _COMPANION_DATA_EXTS:
                        return True
        except OSError:
            pass

    return False


def compute_evidence_coverage(
    doc: ParsedDoc,
    steps: list[Any],
    *,
    verdict: str,
    offline_mode: bool = True,
    companion_paths: Sequence[str | Path] | None = None,
) -> EvidenceCoverage:
    """Compute structured artifact coverage & abstention guidance for one screening run."""
    _ = verdict  # Retained for API compatibility; abstention is driven by evidence sufficiency.
    text_blocks = getattr(doc, "text_blocks", []) or []
    images = getattr(doc, "images", []) or []
    tables = getattr(doc, "tables", []) or []

    text_chars = sum(len(str(getattr(b, "text", "") or "").strip()) for b in text_blocks)
    pages_seen = {int(getattr(b, "page", 0)) for b in text_blocks}
    pages_seen.update(int(getattr(i, "page", 0)) for i in images if int(getattr(i, "page", 0)) < 1000)
    page_count = (max(pages_seen) + 1) if pages_seen else 0

    substantial_imgs = sum(
        1 for im in images if int(getattr(im, "width", 0) or 0) >= 48 and int(getattr(im, "height", 0) or 0) >= 48
    )
    pdf_tables = sum(
        1
        for t in tables
        if str(getattr(t, "source_kind", "")) in ("pdf_native", "pdf_plumber", "pdf_text_table")
    )
    companion_tables = sum(
        1
        for t in tables
        if str(getattr(t, "source_kind", "")) in _COMPANION_TABLE_KINDS
    )
    companions_attached = _has_attached_companions(doc, companion_paths=companion_paths)
    truncation_reasons = _collect_truncation_reasons(
        doc,
        steps,
        companion_table_count=companion_tables,
    )

    executed = sum(1 for s in steps if getattr(s, "status", "") == "done")
    skipped = sum(1 for s in steps if getattr(s, "status", "") == "skipped")
    failed = sum(1 for s in steps if getattr(s, "status", "") == "failed")

    checked: list[str] = []
    missing: list[str] = []
    reasons: list[str] = []

    if text_chars >= 600:
        checked.append("text_and_statistics")
    else:
        missing.append("text_layer")
        reasons.append("low_or_missing_text_layer_possibly_scanned_pdf")

    if substantial_imgs >= 1:
        checked.append("embedded_images")
    else:
        missing.append("embedded_images")
        reasons.append("no_substantial_embedded_raster_images")

    if pdf_tables >= 1:
        checked.append("pdf_tables")
    else:
        missing.append("pdf_tables")

    if companion_tables >= 1:
        checked.append("companion_source_data")
    else:
        missing.append("companion_source_data")
        if companions_attached:
            reasons.append("companion_tables_unextracted")
        else:
            reasons.append("no_companion_source_data_attached")

    if truncation_reasons:
        reasons.extend(truncation_reasons)

    if offline_mode:
        missing.extend(["cross_paper_image_corpus", "online_retraction_and_pubpeer_lookup"])
        reasons.append("offline_screening_cannot_verify_cross_paper_reuse_or_external_raw_data")

    if failed > 0:
        reasons.append(f"detector_failures_present:{failed}")

    # Determine overall evidence sufficiency status
    if text_chars < 600 and substantial_imgs == 0 and companion_tables == 0:
        status: SufficiencyStatus = "insufficient_evidence"
    elif companion_tables >= 1 and text_chars >= 600 and (substantial_imgs >= 1 or pdf_tables >= 1):
        status = "partial_coverage" if truncation_reasons else "sufficient_for_screening"
    elif text_chars >= 600 and (substantial_imgs >= 1 or pdf_tables >= 1):
        status = "partial_coverage"
    else:
        status = "insufficient_evidence"

    # Honest abstention invariants (M4):
    # (a) insufficient_evidence ALWAYS recommends abstention regardless of verdict;
    # (b) attached companion files with 0 extracted tables MUST recommend abstention;
    # (c) detector failures hitting the sole available evidence modality MUST recommend abstention.
    companions_unextracted = companions_attached and companion_tables == 0
    sole_modality_failed = _failed_sole_available_modality(steps, checked) if failed > 0 else None

    abstention_recommended = (
        (status == "insufficient_evidence")
        or companions_unextracted
        or (sole_modality_failed is not None)
    )
    abstention_reasons: list[str] = []
    if abstention_recommended:
        if status == "insufficient_evidence":
            if text_chars < 600:
                abstention_reasons.append("low_or_missing_text_layer_possibly_scanned_pdf")
            if substantial_imgs == 0 and pdf_tables == 0:
                abstention_reasons.append("no_embedded_images_or_pdf_tables")
        if companions_unextracted:
            abstention_reasons.append("companion_tables_unextracted")
        if sole_modality_failed is not None:
            abstention_reasons.append(f"sole_modality_detector_failure:{sole_modality_failed}")
        if failed > 0:
            abstention_reasons.append(f"detector_failures_present:{failed}")
        if not abstention_reasons:
            abstention_reasons.append("insufficient_evidence_for_reliable_screening")

    clearance_withheld = (status != "sufficient_for_screening") or abstention_recommended

    return EvidenceCoverage(
        sufficiency_status=status,
        abstention_recommended=abstention_recommended,
        page_count=page_count,
        text_char_count=text_chars,
        extracted_image_count=substantial_imgs,
        pdf_table_count=pdf_tables,
        companion_table_count=companion_tables,
        detectors_executed=executed,
        detectors_skipped=skipped,
        detectors_failed=failed,
        checked_modalities=tuple(checked),
        missing_modalities=tuple(missing),
        unverifiable_reasons=tuple(reasons),
        abstention_reasons=tuple(abstention_reasons),
        clearance_withheld=clearance_withheld,
    )
