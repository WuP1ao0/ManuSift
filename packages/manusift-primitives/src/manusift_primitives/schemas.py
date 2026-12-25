"""Pure-stdlib versioned IR schemas (``ir_schema_version = "1.0.0"``).

Frozen dataclasses with deterministic, lossless ``to_dict()`` / ``from_dict()``
JSON roundtrip for cross-layer data exchange (Layer 0 -> Layer 1 -> Layer 2 -> Layer 3)
with ZERO third-party dependencies (no Pydantic or pickle).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .coverage import BlockerCertificate, CoverageLedger, ReproducibilityTier
from .escalation import ErrorCode, EscalationCode

IR_SCHEMA_VERSION = "1.0.0"


def _opt_float(val: Any) -> float | None:
    return float(val) if val is not None else None


def _opt_int(val: Any) -> int | None:
    return int(val) if val is not None else None


def _opt_str(val: Any) -> str | None:
    return str(val) if val is not None else None


def _opt_bbox(val: Any) -> tuple[float, float, float, float] | None:
    if val is None:
        return None
    seq = list(val)
    if len(seq) != 4:
        raise ValueError(f"bbox must have 4 numbers, got {val!r}")
    return (float(seq[0]), float(seq[1]), float(seq[2]), float(seq[3]))


def _opt_pair_float(val: Any) -> tuple[float, float] | None:
    if val is None:
        return None
    seq = list(val)
    if len(seq) != 2:
        raise ValueError(f"Expected 2-element float interval, got {val!r}")
    return (float(seq[0]), float(seq[1]))


@dataclass(frozen=True)
class SourceAnchor:
    """Grounded provenance pointer into a PDF, LaTeX, spreadsheet, repo, or log."""

    source_kind: str
    path: str = ""
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    line_start: int | None = None
    line_end: int | None = None
    sheet_name: str | None = None
    cell_ref: str | None = None
    excerpt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "path": self.path,
            "page": self.page,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "sheet_name": self.sheet_name,
            "cell_ref": self.cell_ref,
            "excerpt": self.excerpt,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SourceAnchor:
        return cls(
            source_kind=str(data["source_kind"]),
            path=str(data.get("path", "")),
            page=_opt_int(data.get("page")),
            bbox=_opt_bbox(data.get("bbox")),
            line_start=_opt_int(data.get("line_start")),
            line_end=_opt_int(data.get("line_end")),
            sheet_name=_opt_str(data.get("sheet_name")),
            cell_ref=_opt_str(data.get("cell_ref")),
            excerpt=str(data.get("excerpt", "")),
        )


@dataclass(frozen=True)
class ArtifactLink:
    """External or companion artifact link discovered in a manuscript bundle."""

    kind: str
    url_or_path: str
    label: str = ""
    sha256: str | None = None
    resolved: bool = False
    anchor: SourceAnchor | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "url_or_path": self.url_or_path,
            "label": self.label,
            "sha256": self.sha256,
            "resolved": self.resolved,
            "anchor": self.anchor.to_dict() if self.anchor is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ArtifactLink:
        raw_anchor = data.get("anchor")
        return cls(
            kind=str(data["kind"]),
            url_or_path=str(data["url_or_path"]),
            label=str(data.get("label", "")),
            sha256=_opt_str(data.get("sha256")),
            resolved=bool(data.get("resolved", False)),
            anchor=SourceAnchor.from_dict(raw_anchor) if raw_anchor is not None else None,
        )


@dataclass(frozen=True)
class TargetTableCell:
    """Extracted manuscript target metric cell to verify against reproduction outputs."""

    table_id: str
    row_idx: int
    col_idx: int
    raw_text: str
    numeric_value: float | None = None
    uncertainty_value: float | None = None
    uncertainty_kind: str | None = None
    unit: str | None = None
    decimals: int | None = None
    row_label: str = ""
    col_label: str = ""
    cell_ref: str | None = None
    anchor: SourceAnchor | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "row_idx": self.row_idx,
            "col_idx": self.col_idx,
            "raw_text": self.raw_text,
            "numeric_value": self.numeric_value,
            "uncertainty_value": self.uncertainty_value,
            "uncertainty_kind": self.uncertainty_kind,
            "unit": self.unit,
            "decimals": self.decimals,
            "row_label": self.row_label,
            "col_label": self.col_label,
            "cell_ref": self.cell_ref,
            "anchor": self.anchor.to_dict() if self.anchor is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetTableCell:
        raw_anchor = data.get("anchor")
        return cls(
            table_id=str(data["table_id"]),
            row_idx=int(data["row_idx"]),
            col_idx=int(data["col_idx"]),
            raw_text=str(data["raw_text"]),
            numeric_value=_opt_float(data.get("numeric_value")),
            uncertainty_value=_opt_float(data.get("uncertainty_value")),
            uncertainty_kind=_opt_str(data.get("uncertainty_kind")),
            unit=_opt_str(data.get("unit")),
            decimals=_opt_int(data.get("decimals")),
            row_label=str(data.get("row_label", "")),
            col_label=str(data.get("col_label", "")),
            cell_ref=_opt_str(data.get("cell_ref")),
            anchor=SourceAnchor.from_dict(raw_anchor) if raw_anchor is not None else None,
        )


@dataclass(frozen=True)
class StatTestRecord:
    """One extracted and recomputed statistical claim from a manuscript."""

    test_type: str
    reported_span: str
    stat_value: float | None = None
    df: float | None = None
    df2: float | None = None
    n: int | None = None
    reported_p: float | None = None
    p_op: str | None = None
    recomputed_p: float | None = None
    p_interval: tuple[float, float] | None = None
    consistent: bool | None = None
    decision_error: bool = False
    anchor: SourceAnchor | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_type": self.test_type,
            "reported_span": self.reported_span,
            "stat_value": self.stat_value,
            "df": self.df,
            "df2": self.df2,
            "n": self.n,
            "reported_p": self.reported_p,
            "p_op": self.p_op,
            "recomputed_p": self.recomputed_p,
            "p_interval": list(self.p_interval) if self.p_interval is not None else None,
            "consistent": self.consistent,
            "decision_error": self.decision_error,
            "anchor": self.anchor.to_dict() if self.anchor is not None else None,
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StatTestRecord:
        raw_anchor = data.get("anchor")
        raw_cons = data.get("consistent")
        return cls(
            test_type=str(data["test_type"]),
            reported_span=str(data["reported_span"]),
            stat_value=_opt_float(data.get("stat_value")),
            df=_opt_float(data.get("df")),
            df2=_opt_float(data.get("df2")),
            n=_opt_int(data.get("n")),
            reported_p=_opt_float(data.get("reported_p")),
            p_op=_opt_str(data.get("p_op")),
            recomputed_p=_opt_float(data.get("recomputed_p")),
            p_interval=_opt_pair_float(data.get("p_interval")),
            consistent=bool(raw_cons) if raw_cons is not None else None,
            decision_error=bool(data.get("decision_error", False)),
            anchor=SourceAnchor.from_dict(raw_anchor) if raw_anchor is not None else None,
            details=dict(data.get("details") or {}),
        )


@dataclass(frozen=True)
class PaperBundle:
    """Canonical ingested paper bundle IR (strictly JSON-serializable)."""

    bundle_id: str
    title: str = ""
    primary_path: str = ""
    primary_sha256: str = ""
    companion_paths: tuple[str, ...] = ()
    page_count: int = 0
    text_char_count: int = 0
    target_cells: tuple[TargetTableCell, ...] = ()
    stat_tests: tuple[StatTestRecord, ...] = ()
    artifact_links: tuple[ArtifactLink, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "bundle_id": self.bundle_id,
            "title": self.title,
            "primary_path": self.primary_path,
            "primary_sha256": self.primary_sha256,
            "companion_paths": list(self.companion_paths),
            "page_count": self.page_count,
            "text_char_count": self.text_char_count,
            "target_cells": [c.to_dict() for c in self.target_cells],
            "stat_tests": [s.to_dict() for s in self.stat_tests],
            "artifact_links": [a.to_dict() for a in self.artifact_links],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PaperBundle:
        return cls(
            bundle_id=str(data["bundle_id"]),
            title=str(data.get("title", "")),
            primary_path=str(data.get("primary_path", "")),
            primary_sha256=str(data.get("primary_sha256", "")),
            companion_paths=tuple(str(p) for p in (data.get("companion_paths") or ())),
            page_count=int(data.get("page_count", 0)),
            text_char_count=int(data.get("text_char_count", 0)),
            target_cells=tuple(
                TargetTableCell.from_dict(c) for c in (data.get("target_cells") or ())
            ),
            stat_tests=tuple(StatTestRecord.from_dict(s) for s in (data.get("stat_tests") or ())),
            artifact_links=tuple(
                ArtifactLink.from_dict(a) for a in (data.get("artifact_links") or ())
            ),
            metadata=dict(data.get("metadata") or {}),
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class TableDiffCell:
    """Single cell-level comparison between reported and reproduced table values."""

    table_id: str
    row_idx: int
    col_idx: int
    row_label: str = ""
    col_label: str = ""
    reported_text: str = ""
    reproduced_text: str = ""
    reported_value: float | None = None
    reproduced_value: float | None = None
    abs_diff: float | None = None
    rel_diff: float | None = None
    tolerance: float | None = None
    status: str = "unaligned"
    cell_ref: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "row_idx": self.row_idx,
            "col_idx": self.col_idx,
            "row_label": self.row_label,
            "col_label": self.col_label,
            "reported_text": self.reported_text,
            "reproduced_text": self.reproduced_text,
            "reported_value": self.reported_value,
            "reproduced_value": self.reproduced_value,
            "abs_diff": self.abs_diff,
            "rel_diff": self.rel_diff,
            "tolerance": self.tolerance,
            "status": self.status,
            "cell_ref": self.cell_ref,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TableDiffCell:
        return cls(
            table_id=str(data["table_id"]),
            row_idx=int(data["row_idx"]),
            col_idx=int(data["col_idx"]),
            row_label=str(data.get("row_label", "")),
            col_label=str(data.get("col_label", "")),
            reported_text=str(data.get("reported_text", "")),
            reproduced_text=str(data.get("reproduced_text", "")),
            reported_value=_opt_float(data.get("reported_value")),
            reproduced_value=_opt_float(data.get("reproduced_value")),
            abs_diff=_opt_float(data.get("abs_diff")),
            rel_diff=_opt_float(data.get("rel_diff")),
            tolerance=_opt_float(data.get("tolerance")),
            status=str(data.get("status", "unaligned")),
            cell_ref=_opt_str(data.get("cell_ref")),
            note=str(data.get("note", "")),
        )


@dataclass(frozen=True)
class TableDiffResult:
    """Aggregated diff comparing a manuscript table against reproduced output."""

    table_id: str
    total_cells: int
    matched_cells: int
    mismatched_cells: int
    borderline_cells: int = 0
    unaligned_cells: int = 0
    max_abs_diff: float | None = None
    max_rel_diff: float | None = None
    pass_rate: float = 0.0
    cells: tuple[TableDiffCell, ...] = ()
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "table_id": self.table_id,
            "total_cells": self.total_cells,
            "matched_cells": self.matched_cells,
            "mismatched_cells": self.mismatched_cells,
            "borderline_cells": self.borderline_cells,
            "unaligned_cells": self.unaligned_cells,
            "max_abs_diff": self.max_abs_diff,
            "max_rel_diff": self.max_rel_diff,
            "pass_rate": self.pass_rate,
            "cells": [c.to_dict() for c in self.cells],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TableDiffResult:
        return cls(
            table_id=str(data["table_id"]),
            total_cells=int(data["total_cells"]),
            matched_cells=int(data["matched_cells"]),
            mismatched_cells=int(data["mismatched_cells"]),
            borderline_cells=int(data.get("borderline_cells", 0)),
            unaligned_cells=int(data.get("unaligned_cells", 0)),
            max_abs_diff=_opt_float(data.get("max_abs_diff")),
            max_rel_diff=_opt_float(data.get("max_rel_diff")),
            pass_rate=float(data.get("pass_rate", 0.0)),
            cells=tuple(TableDiffCell.from_dict(c) for c in (data.get("cells") or ())),
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class RepoAuditReport:
    """Static audit report of a reproduction code repository."""

    repo_path: str
    commit_sha: str | None = None
    languages: tuple[str, ...] = ()
    entrypoints: tuple[str, ...] = ()
    dependency_files: tuple[str, ...] = ()
    has_lockfile: bool = False
    has_container_spec: bool = False
    hardcoded_paths: tuple[str, ...] = ()
    missing_data_refs: tuple[str, ...] = ()
    random_seed_controls: tuple[str, ...] = ()
    gpu_required: bool = False
    risk_flags: tuple[str, ...] = ()
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "repo_path": self.repo_path,
            "commit_sha": self.commit_sha,
            "languages": list(self.languages),
            "entrypoints": list(self.entrypoints),
            "dependency_files": list(self.dependency_files),
            "has_lockfile": self.has_lockfile,
            "has_container_spec": self.has_container_spec,
            "hardcoded_paths": list(self.hardcoded_paths),
            "missing_data_refs": list(self.missing_data_refs),
            "random_seed_controls": list(self.random_seed_controls),
            "gpu_required": self.gpu_required,
            "risk_flags": list(self.risk_flags),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RepoAuditReport:
        return cls(
            repo_path=str(data["repo_path"]),
            commit_sha=_opt_str(data.get("commit_sha")),
            languages=tuple(str(x) for x in (data.get("languages") or ())),
            entrypoints=tuple(str(x) for x in (data.get("entrypoints") or ())),
            dependency_files=tuple(str(x) for x in (data.get("dependency_files") or ())),
            has_lockfile=bool(data.get("has_lockfile", False)),
            has_container_spec=bool(data.get("has_container_spec", False)),
            hardcoded_paths=tuple(str(x) for x in (data.get("hardcoded_paths") or ())),
            missing_data_refs=tuple(str(x) for x in (data.get("missing_data_refs") or ())),
            random_seed_controls=tuple(str(x) for x in (data.get("random_seed_controls") or ())),
            gpu_required=bool(data.get("gpu_required", False)),
            risk_flags=tuple(str(x) for x in (data.get("risk_flags") or ())),
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class LogCompactionResult:
    """Deterministic log compaction result preserving exceptions and extracted metrics."""

    source_path: str = ""
    total_lines: int = 0
    total_bytes: int = 0
    kept_lines: int = 0
    omitted_lines: int = 0
    compacted_text: str = ""
    error_signatures: tuple[str, ...] = ()
    metrics_extracted: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "source_path": self.source_path,
            "total_lines": self.total_lines,
            "total_bytes": self.total_bytes,
            "kept_lines": self.kept_lines,
            "omitted_lines": self.omitted_lines,
            "compacted_text": self.compacted_text,
            "error_signatures": list(self.error_signatures),
            "metrics_extracted": dict(self.metrics_extracted),
            "truncated": self.truncated,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LogCompactionResult:
        return cls(
            source_path=str(data.get("source_path", "")),
            total_lines=int(data.get("total_lines", 0)),
            total_bytes=int(data.get("total_bytes", 0)),
            kept_lines=int(data.get("kept_lines", 0)),
            omitted_lines=int(data.get("omitted_lines", 0)),
            compacted_text=str(data.get("compacted_text", "")),
            error_signatures=tuple(str(x) for x in (data.get("error_signatures") or ())),
            metrics_extracted=dict(data.get("metrics_extracted") or {}),
            truncated=bool(data.get("truncated", False)),
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class FailureDiagnosis:
    """Deterministic classification of a failed build or experiment execution."""

    error_code: ErrorCode
    summary: str
    exit_code: int | None = None
    root_cause_line: str = ""
    evidence_lines: tuple[str, ...] = ()
    remediation_steps: tuple[str, ...] = ()
    retryable: bool = False
    escalate_code: EscalationCode | None = None
    ir_schema_version: str = IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.error_code, ErrorCode):
            raise TypeError(f"error_code must be ErrorCode, got {self.error_code!r}")
        if self.escalate_code is not None and not isinstance(self.escalate_code, EscalationCode):
            raise TypeError(
                f"escalate_code must be EscalationCode or None, got {self.escalate_code!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "error_code": self.error_code.value,
            "summary": self.summary,
            "exit_code": self.exit_code,
            "root_cause_line": self.root_cause_line,
            "evidence_lines": list(self.evidence_lines),
            "remediation_steps": list(self.remediation_steps),
            "retryable": self.retryable,
            "escalate_code": self.escalate_code.value if self.escalate_code is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FailureDiagnosis:
        raw_err = data["error_code"]
        err_code = raw_err if isinstance(raw_err, ErrorCode) else ErrorCode(str(raw_err))
        raw_esc = data.get("escalate_code")
        esc_code = (
            None
            if raw_esc is None
            else (raw_esc if isinstance(raw_esc, EscalationCode) else EscalationCode(str(raw_esc)))
        )
        return cls(
            error_code=err_code,
            summary=str(data["summary"]),
            exit_code=_opt_int(data.get("exit_code")),
            root_cause_line=str(data.get("root_cause_line", "")),
            evidence_lines=tuple(str(x) for x in (data.get("evidence_lines") or ())),
            remediation_steps=tuple(str(x) for x in (data.get("remediation_steps") or ())),
            retryable=bool(data.get("retryable", False)),
            escalate_code=esc_code,
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class VerificationCheck:
    """Single auditable verification check recorded inside a VerificationLedger."""

    check_id: str
    category: str
    status: str
    tier: ReproducibilityTier
    summary: str
    metric_value: float | None = None
    expected_value: float | None = None
    evidence_refs: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.tier, ReproducibilityTier):
            raise TypeError(f"tier must be ReproducibilityTier, got {self.tier!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "category": self.category,
            "status": self.status,
            "tier": self.tier.value,
            "summary": self.summary,
            "metric_value": self.metric_value,
            "expected_value": self.expected_value,
            "evidence_refs": list(self.evidence_refs),
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VerificationCheck:
        raw_tier = data["tier"]
        tier = (
            raw_tier
            if isinstance(raw_tier, ReproducibilityTier)
            else ReproducibilityTier(str(raw_tier))
        )
        return cls(
            check_id=str(data["check_id"]),
            category=str(data["category"]),
            status=str(data["status"]),
            tier=tier,
            summary=str(data.get("summary", "")),
            metric_value=_opt_float(data.get("metric_value")),
            expected_value=_opt_float(data.get("expected_value")),
            evidence_refs=tuple(str(x) for x in (data.get("evidence_refs") or ())),
            details=dict(data.get("details") or {}),
        )


@dataclass(frozen=True)
class VerificationLedger:
    """End-to-end verifiable ledger tying bundle checks, coverage, diffs, and blockers."""

    bundle_id: str
    achieved_tier: ReproducibilityTier
    ceiling_tier: ReproducibilityTier
    verdict: str
    checks: tuple[VerificationCheck, ...] = ()
    coverage: CoverageLedger | None = None
    blockers: tuple[BlockerCertificate, ...] = ()
    table_diffs: tuple[TableDiffResult, ...] = ()
    diagnoses: tuple[FailureDiagnosis, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    ir_schema_version: str = IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.achieved_tier, ReproducibilityTier):
            raise TypeError("achieved_tier must be ReproducibilityTier")
        if not isinstance(self.ceiling_tier, ReproducibilityTier):
            raise TypeError("ceiling_tier must be ReproducibilityTier")
        if self.achieved_tier.rank > self.ceiling_tier.rank:
            raise ValueError(
                f"achieved_tier ({self.achieved_tier.value}) cannot exceed "
                f"ceiling_tier ({self.ceiling_tier.value})"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_schema_version": self.ir_schema_version,
            "bundle_id": self.bundle_id,
            "achieved_tier": self.achieved_tier.value,
            "ceiling_tier": self.ceiling_tier.value,
            "verdict": self.verdict,
            "checks": [c.to_dict() for c in self.checks],
            "coverage": self.coverage.to_dict() if self.coverage is not None else None,
            "blockers": [b.to_dict() for b in self.blockers],
            "table_diffs": [d.to_dict() for d in self.table_diffs],
            "diagnoses": [diag.to_dict() for diag in self.diagnoses],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VerificationLedger:
        raw_achieved = data["achieved_tier"]
        raw_ceiling = data["ceiling_tier"]
        raw_cov = data.get("coverage")
        return cls(
            bundle_id=str(data["bundle_id"]),
            achieved_tier=(
                raw_achieved
                if isinstance(raw_achieved, ReproducibilityTier)
                else ReproducibilityTier(str(raw_achieved))
            ),
            ceiling_tier=(
                raw_ceiling
                if isinstance(raw_ceiling, ReproducibilityTier)
                else ReproducibilityTier(str(raw_ceiling))
            ),
            verdict=str(data["verdict"]),
            checks=tuple(VerificationCheck.from_dict(c) for c in (data.get("checks") or ())),
            coverage=CoverageLedger.from_dict(raw_cov) if raw_cov is not None else None,
            blockers=tuple(BlockerCertificate.from_dict(b) for b in (data.get("blockers") or ())),
            table_diffs=tuple(
                TableDiffResult.from_dict(d) for d in (data.get("table_diffs") or ())
            ),
            diagnoses=tuple(
                FailureDiagnosis.from_dict(diag) for diag in (data.get("diagnoses") or ())
            ),
            metadata=dict(data.get("metadata") or {}),
            ir_schema_version=str(data.get("ir_schema_version", IR_SCHEMA_VERSION)),
        )


__all__ = [
    "IR_SCHEMA_VERSION",
    "ArtifactLink",
    "FailureDiagnosis",
    "LogCompactionResult",
    "PaperBundle",
    "RepoAuditReport",
    "SourceAnchor",
    "StatTestRecord",
    "TableDiffCell",
    "TableDiffResult",
    "TargetTableCell",
    "VerificationCheck",
    "VerificationLedger",
]
