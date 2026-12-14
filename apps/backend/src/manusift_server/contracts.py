from __future__ import annotations

from typing import Annotated, Any, Literal
from pydantic import BaseModel, Field

Severity = Literal["info", "low", "medium", "high"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
Verdict = Literal["clean", "suspect", "flagged"]
DetectorCategory = Literal["image", "stat", "table", "pdf", "bio", "text", "other"]
PdfRoleHint = Literal["primary_manuscript", "supplementary_pdf", "admin_pdf"]
SourceDataKind = Literal["spreadsheet", "delimited", "json", "archive"]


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


TableCellRole = Literal["left", "right", "third", "anomaly", "diff", "formula", "highlight"]


class TableCellHighlight(BaseModel):
    table_id: str | None = None
    row_idx: int
    col_idx: int
    excel_row: int | None = None
    cell_ref: str | None = None
    role: TableCellRole = "anomaly"
    value: str | None = None
    note: str | None = None


class TableAlignedPair(BaseModel):
    left_row_idx: int
    left_col_idx: int | None = None
    left_excel_row: int | None = None
    left_cell_ref: str | None = None
    left_value: str | None = None
    right_row_idx: int | None = None
    right_col_idx: int | None = None
    right_excel_row: int | None = None
    right_cell_ref: str | None = None
    right_value: str | None = None
    third_row_idx: int | None = None
    third_col_idx: int | None = None
    third_excel_row: int | None = None
    third_cell_ref: str | None = None
    third_value: str | None = None
    relation_note: str | None = None


class TableRelationEvidence(BaseModel):
    kind: Literal["table_relation"] = "table_relation"
    check: str
    page: int | None = None
    bbox: BBox | None = None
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
    left_table_id: str | None = None
    right_table_id: str | None = None
    left_col_idx: int | None = None
    right_col_idx: int | None = None
    third_col_idx: int | None = None
    third_column: str | None = None
    row_indices: list[int] = Field(default_factory=list)
    right_row_indices: list[int] = Field(default_factory=list)
    first_row_idx: int | None = None
    total_matched_rows: int | None = None
    cell_highlights: list[TableCellHighlight] = Field(default_factory=list)
    aligned_pairs: list[TableAlignedPair] = Field(default_factory=list)
    formula_detail: str | None = None


class StatCheckEvidence(BaseModel):
    kind: Literal["stat_check"] = "stat_check"
    test_type: str
    page: int | None = None
    reported_text: str
    reported_value: float | None = None
    recomputed_value: float | None = None
    sample_n: int | None = None
    test_statistic: str | None = None
    df: str | None = None
    decision_error: bool | None = None
    context_snippet: str | None = None
    bbox: BBox | None = None


class TextSpanEvidence(BaseModel):
    kind: Literal["text_span"] = "text_span"
    check: str
    page: int | None = None
    phrase: str | None = None
    count: int = 1
    bbox: BBox | None = None
    context_snippet: str | None = None
    matched_items: list[str] = Field(default_factory=list)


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


class FolderScanRequest(BaseModel):
    folder_path: str
    max_depth: int = Field(default=3, ge=1, le=6)
    max_entries: int = Field(default=500, ge=10, le=2000)


class ScannedPdfCandidate(BaseModel):
    abs_path: str
    relative_path: str
    name: str
    size_bytes: int
    depth: int
    role_hint: PdfRoleHint
    score: float
    reason: str


class ScannedSourceDataItem(BaseModel):
    abs_path: str
    relative_path: str
    name: str
    ext: str
    kind: SourceDataKind
    size_bytes: int
    depth: int
    archive_member_count: int = 0
    archive_members_preview: list[str] = Field(default_factory=list)


class FolderScanResponse(BaseModel):
    folder_path: str
    folder_name: str
    primary_pdf: ScannedPdfCandidate | None = None
    candidate_pdfs: list[ScannedPdfCandidate] = Field(default_factory=list)
    supplementary_pdfs: list[ScannedPdfCandidate] = Field(default_factory=list)
    source_data_files: list[ScannedSourceDataItem] = Field(default_factory=list)
    total_source_data_count: int = 0
    effective_tabular_file_count: int = 0
    ignored_summary: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    truncated: bool = False
    scan_ms: float = 0.0


class ScreenRequest(BaseModel):
    pdf_path: str = ""
    folder_path: str | None = None
    companion_paths: list[str] = Field(default_factory=list)
    initial_note: str | None = Field(default=None, max_length=4000)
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
    folder_path: str | None = None
    initial_note: str | None = None
    companion_count: int = 0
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


class EvidenceCoverageSummary(BaseModel):
    sufficiency_status: Literal["sufficient_for_screening", "partial_coverage", "insufficient_evidence"]
    abstention_recommended: bool = False
    clearance_withheld: bool = False
    abstention_reasons: list[str] = Field(default_factory=list)
    page_count: int = 0
    text_char_count: int = 0
    extracted_image_count: int = 0
    pdf_table_count: int = 0
    companion_table_count: int = 0
    detectors_executed: int = 0
    detectors_skipped: int = 0
    detectors_failed: int = 0
    checked_modalities: list[str] = Field(default_factory=list)
    missing_modalities: list[str] = Field(default_factory=list)
    unverifiable_reasons: list[str] = Field(default_factory=list)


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
    evidence_coverage: EvidenceCoverageSummary | None = None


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
    bbox: BBox | None = None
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
    row_source_numbers: list[int] = Field(default_factory=list)
    col_source_offset: int = 0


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


# --- P1.3 Stage-2 VLM Visual Verification Contracts ---

VlmClassification = Literal[
    "confirmed_experimental_duplication",
    "confirmed_splicing_or_tampering",
    "benign_schematic_or_diagram",
    "benign_colorbar_or_legend",
    "benign_unrelated_similarity",
    "inconclusive",
]

VlmAction = Literal["promote_to_high", "keep_medium", "demote_to_info"]


class VlmVisualCandidate(BaseModel):
    finding_id: str
    detector: str
    severity: Severity
    title: str
    location: str
    montage_artifact: ArtifactRef
    pages: list[int] = Field(default_factory=list)


class VlmVisualAdjudication(BaseModel):
    finding_id: str
    detector: str
    prior_severity: Severity
    new_severity: Severity
    classification: VlmClassification
    confidence: float
    action: VlmAction
    rationale: str
    montage_artifact: ArtifactRef


class VlmVerifyRequest(BaseModel):
    max_candidates: int = Field(default=6, ge=1, le=20)
    promote_confidence_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    demote_confidence_threshold: float = Field(default=0.75, ge=0.5, le=1.0)
    apply_verdict: bool = True
    model: str | None = None


class VlmVerifyResponse(BaseModel):
    job_id: str
    doc_hash: str
    mode: Literal["vlm_verified", "unconfigured_offline"]
    model: str = ""
    candidates_prepared: int
    promoted_count: int
    demoted_count: int
    prior_verdict: Verdict
    new_verdict: Verdict
    prior_score: float
    new_score: float
    adjudications: list[VlmVisualAdjudication] = Field(default_factory=list)
    candidates: list[VlmVisualCandidate] = Field(default_factory=list)


# --- P2.3 Optional Online & Cross-Paper Enrichment Contracts ---

class CrossPaperMatch(BaseModel):
    query_page: int
    query_image_index: int
    query_phash: str
    matched_doc_hash: str
    matched_source: str
    matched_page: int
    matched_image_index: int
    matched_phash: str
    hamming_distance: int


class CrossPaperCheckRequest(BaseModel):
    max_hamming: int = Field(default=4, ge=0, le=12)
    index_document: bool = True


class CrossPaperCheckResponse(BaseModel):
    doc_hash: str
    query_image_count: int
    newly_indexed_count: int
    match_count: int
    matches: list[CrossPaperMatch] = Field(default_factory=list)


class CitedRetractionHit(BaseModel):
    cited_doi: str
    page: int
    source: Literal["local_rw_index", "crossref_api"]
    title: str = ""
    reason: str = ""
    retraction_date: str = ""
    notice_doi: str = ""


class CitationCheckRequest(BaseModel):
    max_dois: int = Field(default=60, ge=1, le=200)
    allow_network: bool = False


class CitationCheckResponse(BaseModel):
    doc_hash: str
    cited_dois_found: int
    cited_dois_checked: int
    retracted_citation_count: int
    sources_used: list[str] = Field(default_factory=list)
    hits: list[CitedRetractionHit] = Field(default_factory=list)
