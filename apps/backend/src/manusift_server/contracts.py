from __future__ import annotations

from typing import Annotated, Any, Literal
from pydantic import BaseModel, Field

Severity = Literal["info", "low", "medium", "high"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
Verdict = Literal["clean", "suspect", "flagged"]
DetectorCategory = Literal["image", "stat", "table", "pdf", "bio", "text", "other"]


class BBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float
    coord_space: Literal["normalized", "pdf_pt", "image_px"] = "image_px"


class ArtifactRef(BaseModel):
    artifact_id: str = Field(description="SHA-256 content digest prefix")
    rel_path: str = Field(description="Path relative to workspace CAS root")
    mime_type: str = "image/png"
    width: int | None = None
    height: int | None = None


class ImagePairEvidence(BaseModel):
    kind: Literal["image_pair"] = "image_pair"
    algorithm: str
    page_a: int | None = None
    page_b: int | None = None
    image_index_a: int | None = None
    image_index_b: int | None = None
    left_artifact: ArtifactRef | None = None
    right_artifact: ArtifactRef | None = None
    overlay_artifact: ArtifactRef | None = None
    bbox_a: BBox | None = None
    bbox_b: BBox | None = None
    hamming_distance: int | None = None
    match_count: int | None = None
    inlier_count: int | None = None
    ransac_model: str | None = None


class ImageRegionEvidence(BaseModel):
    kind: Literal["image_region"] = "image_region"
    sub_kind: str
    page: int | None = None
    image_index: int | None = None
    artifact: ArtifactRef | None = None
    heatmap_artifact: ArtifactRef | None = None
    regions: list[BBox] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)


class TableRelationEvidence(BaseModel):
    kind: Literal["table_relation"] = "table_relation"
    check: str
    left_table: str | None = None
    left_column: str | None = None
    right_table: str | None = None
    right_column: str | None = None
    sample_size: int | None = None
    match_fraction: float | None = None
    offset: float | None = None
    ratio: float | None = None
    p_value: float | None = None
    q_bh: float | None = None
    pubpeer_pattern: str | None = None


class StatCheckEvidence(BaseModel):
    kind: Literal["stat_check"] = "stat_check"
    test_type: str
    page: int | None = None
    reported_text: str
    reported_value: float | None = None
    recomputed_value: float | None = None
    sample_n: int | None = None


class TextSpanEvidence(BaseModel):
    kind: Literal["text_span"] = "text_span"
    check: str
    page: int | None = None
    phrase: str | None = None
    count: int = 1
    bbox: BBox | None = None


class MetadataEvidence(BaseModel):
    kind: Literal["metadata"] = "metadata"
    source_file: str | None = None
    field: str | None = None
    value: str | None = None


class GenericEvidence(BaseModel):
    kind: Literal["generic"] = "generic"
    check: str | None = None
    summary_kv: dict[str, str | float | int | bool | None] = Field(default_factory=dict)


EvidencePayload = Annotated[
    ImagePairEvidence
    | ImageRegionEvidence
    | TableRelationEvidence
    | StatCheckEvidence
    | TextSpanEvidence
    | MetadataEvidence
    | GenericEvidence,
    Field(discriminator="kind"),
]


class CalibratedFinding(BaseModel):
    finding_id: str
    detector: str
    severity: Severity
    original_severity: Severity | None = None
    title: str
    evidence_summary: str
    location: str
    evidence: EvidencePayload


class AggregatedIssue(BaseModel):
    issue_id: str
    kind: str
    severity: Severity
    title: str
    member_count: int
    finding_ids: list[str]
    primary_detector: str


class ScreenRequest(BaseModel):
    pdf_path: str
    companion_paths: list[str] = Field(default_factory=list)
    tier: Literal["fast", "full"] = "full"
    inject_stdout_noise: bool = False
    inject_crash_detector: str | None = None
    inject_delay_ms: int = 0


class ProbeRequest(BaseModel):
    detector: str


class JobCreatedResponse(BaseModel):
    job_id: str
    doc_hash: str
    status: JobStatus


class JobSummary(BaseModel):
    job_id: str
    doc_hash: str
    pdf_path: str
    tier: str
    status: JobStatus
    verdict: Verdict | None = None
    score: float | None = None
    finding_count: int = 0
    issue_count: int = 0
    progress_pct: int = 0
    stage: str = "queued"
    error: str | None = None
    created_at: float
    updated_at: float
    finished_at: float | None = None


class JobProgressEvent(BaseModel):
    event_type: Literal[
        "job_started",
        "ingest_done",
        "detector_started",
        "detector_done",
        "detector_skipped",
        "detector_failed",
        "job_done",
        "job_failed",
        "job_cancelled",
    ]
    job_id: str
    stage: str
    detector: str = ""
    module_file: str = ""
    category: DetectorCategory = "other"
    tier: Literal["fast", "heavy", "ingest", ""] = ""
    steps_done: int = 0
    steps_total: int = 0
    progress_pct: int = 0
    duration_ms: float = 0.0
    finding_count: int = 0
    cumulative_findings: int = 0
    message: str = ""


class ScreeningStepRecord(BaseModel):
    detector: str
    module_file: str = ""
    category: DetectorCategory = "other"
    tier: Literal["fast", "heavy", ""] = ""
    status: Literal["done", "skipped", "failed"]
    duration_ms: float = 0.0
    finding_count: int = 0
    reason: str = ""


class ScreenResult(BaseModel):
    schema_version: Literal["manusift.v2.result"] = "manusift.v2.result"
    job_id: str
    doc_hash: str
    status: JobStatus
    verdict: Verdict
    score: float
    parse_ms: float
    total_ms: float
    cache_hit: bool
    finding_count: int
    issue_count: int
    findings: list[CalibratedFinding]
    issues: list[AggregatedIssue]
    detector_errors: dict[str, str] = Field(default_factory=dict)
    steps: list[ScreeningStepRecord] = Field(default_factory=list)


class ProbeResult(BaseModel):
    doc_hash: str
    detector: str
    cache_hit: bool
    parse_pdf_calls: int
    duration_ms: float
    findings: list[CalibratedFinding]


class TableSummary(BaseModel):
    table_id: str
    title: str
    source_file: str
    row_count: int
    col_count: int
    headers: list[str] = Field(default_factory=list)


class ImageSummary(BaseModel):
    page: int
    index: int
    width: int | None = None
    height: int | None = None
    artifact: ArtifactRef | None = None


class DocumentOverview(BaseModel):
    doc_hash: str
    source_filename: str
    page_count: int
    image_count: int
    table_count: int
    companion_files: list[str] = Field(default_factory=list)
    images: list[ImageSummary] = Field(default_factory=list)
    tables: list[TableSummary] = Field(default_factory=list)


class TableSliceResponse(BaseModel):
    doc_hash: str
    table_id: str
    title: str
    source_file: str
    headers: list[str]
    rows: list[list[str]]
    total_rows: int
    offset: int
    limit: int


class PageRenderResponse(BaseModel):
    doc_hash: str
    page: int
    dpi: int
    artifact: ArtifactRef


class AgentToolSpec(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class AgentToolCallTrace(BaseModel):
    tool: str
    arguments: dict[str, Any]
    duration_ms: float
    summary: str


class AgentQueryRequest(BaseModel):
    job_id: str
    question: str
    issue_id: str | None = None
    use_llm: bool = False


class AgentQueryResponse(BaseModel):
    job_id: str
    mode: Literal["deterministic_offline", "llm_assisted"]
    answer: str
    tool_calls: list[AgentToolCallTrace] = Field(default_factory=list)
    referenced_finding_ids: list[str] = Field(default_factory=list)


class AgentTimelineItem(BaseModel):
    kind: Literal["reasoning", "tool_call"]
    seq: int
    round_index: int = 0
    text: str | None = None
    call_id: str | None = None
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    duration_ms: float | None = None
    summary: str | None = None
    referenced_finding_ids: list[str] = Field(default_factory=list)


class AgentStreamEvent(BaseModel):
    event_type: Literal[
        "turn_started",
        "thinking_delta",
        "tool_call_started",
        "tool_call_finished",
        "answer_delta",
        "turn_done",
        "turn_error",
        "turn_cancelled",
    ]
    turn_id: str
    job_id: str
    mode: Literal["deterministic_offline", "llm_assisted"] = "deterministic_offline"
    round_index: int | None = None
    call_id: str | None = None
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    duration_ms: float | None = None
    summary: str | None = None
    delta: str | None = None
    referenced_finding_ids: list[str] = Field(default_factory=list)
    error: str | None = None


class AgentTurnRecord(BaseModel):
    turn_id: str
    job_id: str
    question: str
    issue_id: str | None = None
    mode: Literal["deterministic_offline", "llm_assisted"]
    thinking_text: str = ""
    tool_calls: list[AgentToolCallTrace] = Field(default_factory=list)
    timeline: list[AgentTimelineItem] = Field(default_factory=list)
    answer: str = ""
    referenced_finding_ids: list[str] = Field(default_factory=list)
    status: Literal["running", "done", "failed", "cancelled"] = "done"
    created_at: float
    finished_at: float | None = None


class CancelResponse(BaseModel):
    job_id: str
    cancelled: bool
    cancel_ms: float


class HealthResponse(BaseModel):
    ok: bool
    version: str
    pid: int
    boot_ms: float
    cas_root: str
    heavy_modules_loaded: list[str]
    active_workers: int
