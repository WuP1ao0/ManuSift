// @generated from contracts/openapi.json (Pydantic v2 Single Source of Truth).
// Run `python scripts/codegen_contracts.py` to regenerate — DO NOT EDIT BY HAND.
#![allow(dead_code)]
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind")]
pub enum EvidencePayload {
    #[serde(rename = "image_pair")]
    ImagePairEvidence(ImagePairEvidence),
    #[serde(rename = "image_region")]
    ImageRegionEvidence(ImageRegionEvidence),
    #[serde(rename = "table_relation")]
    TableRelationEvidence(TableRelationEvidence),
    #[serde(rename = "stat_check")]
    StatCheckEvidence(StatCheckEvidence),
    #[serde(rename = "text_span")]
    TextSpanEvidence(TextSpanEvidence),
    #[serde(rename = "metadata")]
    MetadataEvidence(MetadataEvidence),
    #[serde(rename = "generic")]
    GenericEvidence(GenericEvidence),
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentQueryRequest {
    pub job_id: String,
    pub question: String,
    #[serde(default)]
    pub issue_id: Option<String>,
    #[serde(default)]
    pub use_llm: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentQueryResponse {
    pub job_id: String,
    pub mode: String,
    pub answer: String,
    #[serde(default)]
    pub tool_calls: Option<Vec<AgentToolCallTrace>>,
    #[serde(default)]
    pub referenced_finding_ids: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentTimelineItem {
    pub kind: String,
    pub seq: i64,
    #[serde(default)]
    pub round_index: Option<i64>,
    #[serde(default)]
    pub text: Option<String>,
    #[serde(default)]
    pub call_id: Option<String>,
    #[serde(default)]
    pub tool: Option<String>,
    #[serde(default)]
    pub arguments: Option<serde_json::Value>,
    #[serde(default)]
    pub duration_ms: Option<f64>,
    #[serde(default)]
    pub summary: Option<String>,
    #[serde(default)]
    pub referenced_finding_ids: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentToolCallTrace {
    pub tool: String,
    pub arguments: serde_json::Value,
    pub duration_ms: f64,
    pub summary: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentToolSpec {
    pub name: String,
    pub description: String,
    pub parameters: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AgentTurnRecord {
    pub turn_id: String,
    pub job_id: String,
    pub question: String,
    #[serde(default)]
    pub issue_id: Option<String>,
    pub mode: String,
    #[serde(default)]
    pub thinking_text: Option<String>,
    #[serde(default)]
    pub tool_calls: Option<Vec<AgentToolCallTrace>>,
    #[serde(default)]
    pub timeline: Option<Vec<AgentTimelineItem>>,
    #[serde(default)]
    pub answer: Option<String>,
    #[serde(default)]
    pub referenced_finding_ids: Option<Vec<String>>,
    #[serde(default)]
    pub status: Option<String>,
    pub created_at: f64,
    #[serde(default)]
    pub finished_at: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct AggregatedIssue {
    pub issue_id: String,
    pub kind: String,
    pub severity: String,
    pub title: String,
    pub member_count: i64,
    pub finding_ids: Vec<String>,
    pub primary_detector: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ArtifactRef {
    pub artifact_id: String,
    pub rel_path: String,
    #[serde(default)]
    pub mime_type: Option<String>,
    #[serde(default)]
    pub width: Option<i64>,
    #[serde(default)]
    pub height: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BBox {
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
    #[serde(default)]
    pub coord_space: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CalibratedFinding {
    pub finding_id: String,
    pub detector: String,
    pub severity: String,
    #[serde(default)]
    pub original_severity: Option<String>,
    pub title: String,
    pub evidence_summary: String,
    pub location: String,
    pub evidence: EvidencePayload,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CancelResponse {
    pub job_id: String,
    pub cancelled: bool,
    pub cancel_ms: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CitationCheckRequest {
    #[serde(default)]
    pub max_dois: Option<i64>,
    #[serde(default)]
    pub allow_network: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CitationCheckResponse {
    pub doc_hash: String,
    pub cited_dois_found: i64,
    pub cited_dois_checked: i64,
    pub retracted_citation_count: i64,
    #[serde(default)]
    pub sources_used: Option<Vec<String>>,
    #[serde(default)]
    pub hits: Option<Vec<CitedRetractionHit>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CitedRetractionHit {
    pub cited_doi: String,
    pub page: i64,
    pub source: String,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub retraction_date: Option<String>,
    #[serde(default)]
    pub notice_doi: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CrossPaperCheckRequest {
    #[serde(default)]
    pub max_hamming: Option<i64>,
    #[serde(default)]
    pub index_document: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CrossPaperCheckResponse {
    pub doc_hash: String,
    pub query_image_count: i64,
    pub newly_indexed_count: i64,
    pub match_count: i64,
    #[serde(default)]
    pub matches: Option<Vec<CrossPaperMatch>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CrossPaperMatch {
    pub query_page: i64,
    pub query_image_index: i64,
    pub query_phash: String,
    pub matched_doc_hash: String,
    pub matched_source: String,
    pub matched_page: i64,
    pub matched_image_index: i64,
    pub matched_phash: String,
    pub hamming_distance: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DocumentOverview {
    pub doc_hash: String,
    pub source_filename: String,
    pub page_count: i64,
    pub image_count: i64,
    pub table_count: i64,
    #[serde(default)]
    pub companion_files: Option<Vec<String>>,
    #[serde(default)]
    pub images: Option<Vec<ImageSummary>>,
    #[serde(default)]
    pub tables: Option<Vec<TableSummary>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct EvidenceCoverageSummary {
    pub sufficiency_status: String,
    #[serde(default)]
    pub abstention_recommended: Option<bool>,
    #[serde(default)]
    pub clearance_withheld: Option<bool>,
    #[serde(default)]
    pub abstention_reasons: Option<Vec<String>>,
    #[serde(default)]
    pub page_count: Option<i64>,
    #[serde(default)]
    pub text_char_count: Option<i64>,
    #[serde(default)]
    pub extracted_image_count: Option<i64>,
    #[serde(default)]
    pub pdf_table_count: Option<i64>,
    #[serde(default)]
    pub companion_table_count: Option<i64>,
    #[serde(default)]
    pub detectors_executed: Option<i64>,
    #[serde(default)]
    pub detectors_skipped: Option<i64>,
    #[serde(default)]
    pub detectors_failed: Option<i64>,
    #[serde(default)]
    pub checked_modalities: Option<Vec<String>>,
    #[serde(default)]
    pub missing_modalities: Option<Vec<String>>,
    #[serde(default)]
    pub unverifiable_reasons: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct GenericEvidence {
    #[serde(default)]
    pub check: Option<String>,
    #[serde(default)]
    pub summary_kv: Option<std::collections::BTreeMap<String, Option<serde_json::Value>>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HTTPValidationError {
    #[serde(default)]
    pub detail: Option<Vec<ValidationError>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HealthResponse {
    pub ok: bool,
    pub version: String,
    pub pid: i64,
    pub boot_ms: f64,
    pub cas_root: String,
    pub heavy_modules_loaded: Vec<String>,
    pub active_workers: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ImagePairEvidence {
    pub algorithm: String,
    #[serde(default)]
    pub page_a: Option<i64>,
    #[serde(default)]
    pub page_b: Option<i64>,
    #[serde(default)]
    pub image_index_a: Option<i64>,
    #[serde(default)]
    pub image_index_b: Option<i64>,
    #[serde(default)]
    pub left_artifact: Option<ArtifactRef>,
    #[serde(default)]
    pub right_artifact: Option<ArtifactRef>,
    #[serde(default)]
    pub overlay_artifact: Option<ArtifactRef>,
    #[serde(default)]
    pub bbox_a: Option<BBox>,
    #[serde(default)]
    pub bbox_b: Option<BBox>,
    #[serde(default)]
    pub hamming_distance: Option<i64>,
    #[serde(default)]
    pub match_count: Option<i64>,
    #[serde(default)]
    pub inlier_count: Option<i64>,
    #[serde(default)]
    pub ransac_model: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ImageRegionEvidence {
    pub sub_kind: String,
    #[serde(default)]
    pub page: Option<i64>,
    #[serde(default)]
    pub image_index: Option<i64>,
    #[serde(default)]
    pub artifact: Option<ArtifactRef>,
    #[serde(default)]
    pub heatmap_artifact: Option<ArtifactRef>,
    #[serde(default)]
    pub regions: Option<Vec<BBox>>,
    #[serde(default)]
    pub metrics: Option<std::collections::BTreeMap<String, f64>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ImageSummary {
    pub page: i64,
    pub index: i64,
    #[serde(default)]
    pub width: Option<i64>,
    #[serde(default)]
    pub height: Option<i64>,
    #[serde(default)]
    pub bbox: Option<BBox>,
    #[serde(default)]
    pub artifact: Option<ArtifactRef>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct JobCreatedResponse {
    pub job_id: String,
    pub doc_hash: String,
    pub status: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct JobSummary {
    pub job_id: String,
    pub doc_hash: String,
    pub pdf_path: String,
    pub tier: String,
    pub status: String,
    #[serde(default)]
    pub verdict: Option<String>,
    #[serde(default)]
    pub score: Option<f64>,
    #[serde(default)]
    pub finding_count: Option<i64>,
    #[serde(default)]
    pub issue_count: Option<i64>,
    #[serde(default)]
    pub progress_pct: Option<i64>,
    #[serde(default)]
    pub stage: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
    pub created_at: f64,
    pub updated_at: f64,
    #[serde(default)]
    pub finished_at: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct MetadataEvidence {
    #[serde(default)]
    pub source_file: Option<String>,
    #[serde(default)]
    pub field: Option<String>,
    #[serde(default)]
    pub value: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PageRenderResponse {
    pub doc_hash: String,
    pub page: i64,
    pub dpi: i64,
    pub artifact: ArtifactRef,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ProbeRequest {
    pub detector: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ProbeResult {
    pub doc_hash: String,
    pub detector: String,
    pub cache_hit: bool,
    pub parse_pdf_calls: i64,
    pub duration_ms: f64,
    pub findings: Vec<CalibratedFinding>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ScreenRequest {
    pub pdf_path: String,
    #[serde(default)]
    pub companion_paths: Option<Vec<String>>,
    #[serde(default)]
    pub tier: Option<String>,
    #[serde(default)]
    pub inject_stdout_noise: Option<bool>,
    #[serde(default)]
    pub inject_crash_detector: Option<String>,
    #[serde(default)]
    pub inject_delay_ms: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ScreenResult {
    #[serde(default)]
    pub schema_version: Option<String>,
    pub job_id: String,
    pub doc_hash: String,
    pub status: String,
    pub verdict: String,
    pub score: f64,
    pub parse_ms: f64,
    pub total_ms: f64,
    pub cache_hit: bool,
    pub finding_count: i64,
    pub issue_count: i64,
    pub findings: Vec<CalibratedFinding>,
    pub issues: Vec<AggregatedIssue>,
    #[serde(default)]
    pub detector_errors: Option<std::collections::BTreeMap<String, String>>,
    #[serde(default)]
    pub steps: Option<Vec<ScreeningStepRecord>>,
    #[serde(default)]
    pub evidence_coverage: Option<EvidenceCoverageSummary>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ScreeningStepRecord {
    pub detector: String,
    #[serde(default)]
    pub module_file: Option<String>,
    #[serde(default)]
    pub category: Option<String>,
    #[serde(default)]
    pub tier: Option<String>,
    pub status: String,
    #[serde(default)]
    pub duration_ms: Option<f64>,
    #[serde(default)]
    pub finding_count: Option<i64>,
    #[serde(default)]
    pub reason: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct StatCheckEvidence {
    pub test_type: String,
    #[serde(default)]
    pub page: Option<i64>,
    pub reported_text: String,
    #[serde(default)]
    pub reported_value: Option<f64>,
    #[serde(default)]
    pub recomputed_value: Option<f64>,
    #[serde(default)]
    pub sample_n: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TableRelationEvidence {
    pub check: String,
    #[serde(default)]
    pub page: Option<i64>,
    #[serde(default)]
    pub bbox: Option<BBox>,
    #[serde(default)]
    pub left_table: Option<String>,
    #[serde(default)]
    pub left_column: Option<String>,
    #[serde(default)]
    pub right_table: Option<String>,
    #[serde(default)]
    pub right_column: Option<String>,
    #[serde(default)]
    pub sample_size: Option<i64>,
    #[serde(default)]
    pub match_fraction: Option<f64>,
    #[serde(default)]
    pub offset: Option<f64>,
    #[serde(default)]
    pub ratio: Option<f64>,
    #[serde(default)]
    pub p_value: Option<f64>,
    #[serde(default)]
    pub q_bh: Option<f64>,
    #[serde(default)]
    pub pubpeer_pattern: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TableSliceResponse {
    pub doc_hash: String,
    pub table_id: String,
    pub title: String,
    pub source_file: String,
    pub headers: Vec<String>,
    pub rows: Vec<Vec<String>>,
    pub total_rows: i64,
    pub offset: i64,
    pub limit: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TableSummary {
    pub table_id: String,
    pub title: String,
    pub source_file: String,
    pub row_count: i64,
    pub col_count: i64,
    #[serde(default)]
    pub headers: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TextSpanEvidence {
    pub check: String,
    #[serde(default)]
    pub page: Option<i64>,
    #[serde(default)]
    pub phrase: Option<String>,
    #[serde(default)]
    pub count: Option<i64>,
    #[serde(default)]
    pub bbox: Option<BBox>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ValidationError {
    pub loc: Vec<serde_json::Value>,
    pub msg: String,
    #[serde(rename = "type")]
    pub r#type: String,
    #[serde(default)]
    pub input: Option<serde_json::Value>,
    #[serde(default)]
    pub ctx: Option<serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VlmVerifyRequest {
    #[serde(default)]
    pub max_candidates: Option<i64>,
    #[serde(default)]
    pub promote_confidence_threshold: Option<f64>,
    #[serde(default)]
    pub demote_confidence_threshold: Option<f64>,
    #[serde(default)]
    pub apply_verdict: Option<bool>,
    #[serde(default)]
    pub model: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VlmVerifyResponse {
    pub job_id: String,
    pub doc_hash: String,
    pub mode: String,
    #[serde(default)]
    pub model: Option<String>,
    pub candidates_prepared: i64,
    pub promoted_count: i64,
    pub demoted_count: i64,
    pub prior_verdict: String,
    pub new_verdict: String,
    pub prior_score: f64,
    pub new_score: f64,
    #[serde(default)]
    pub adjudications: Option<Vec<VlmVisualAdjudication>>,
    #[serde(default)]
    pub candidates: Option<Vec<VlmVisualCandidate>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VlmVisualAdjudication {
    pub finding_id: String,
    pub detector: String,
    pub prior_severity: String,
    pub new_severity: String,
    pub classification: String,
    pub confidence: f64,
    pub action: String,
    pub rationale: String,
    pub montage_artifact: ArtifactRef,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct VlmVisualCandidate {
    pub finding_id: String,
    pub detector: String,
    pub severity: String,
    pub title: String,
    pub location: String,
    pub montage_artifact: ArtifactRef,
    #[serde(default)]
    pub pages: Option<Vec<i64>>,
}
