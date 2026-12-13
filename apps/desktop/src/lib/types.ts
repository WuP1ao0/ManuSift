import type { components } from "../generated/api";

type Schemas = components["schemas"];

export type Severity = CalibratedFinding["severity"];
export type JobStatus = JobSummary["status"];
export type Verdict = ScreenResult["verdict"];
export type UiLanguage = "zh" | "en";
export type ScreeningStepRecord = Schemas["ScreeningStepRecord"];
export type DetectorCategory = ScreeningStepRecord["category"];
export type AgentTimelineItem = Schemas["AgentTimelineItem"];

export type BBox = Schemas["BBox"];
export type ArtifactRef = Schemas["ArtifactRef"];
export type ImagePairEvidence = Schemas["ImagePairEvidence"];
export type ImageRegionEvidence = Schemas["ImageRegionEvidence"];
export type TableRelationEvidence = Schemas["TableRelationEvidence"];
export type StatCheckEvidence = Schemas["StatCheckEvidence"];
export type TextSpanEvidence = Schemas["TextSpanEvidence"];
export type MetadataEvidence = Schemas["MetadataEvidence"];
export type GenericEvidence = Schemas["GenericEvidence"];

export type EvidencePayload = CalibratedFinding["evidence"];

export type CalibratedFinding = Schemas["CalibratedFinding"];
export type AggregatedIssue = Schemas["AggregatedIssue"];

export type ScreenRequest = Schemas["ScreenRequest"];
export type JobCreatedResponse = Schemas["JobCreatedResponse"];
export type JobSummary = Schemas["JobSummary"];
export type CancelResponse = Schemas["CancelResponse"];
export type EvidenceCoverageSummary = Schemas["EvidenceCoverageSummary"];
export type ScreenResult = Schemas["ScreenResult"];

export type VlmVisualCandidate = Schemas["VlmVisualCandidate"];
export type VlmVisualAdjudication = Schemas["VlmVisualAdjudication"];
export type VlmClassification = VlmVisualAdjudication["classification"];
export type VlmAction = VlmVisualAdjudication["action"];
export type VlmVerifyRequest = Schemas["VlmVerifyRequest"];
export type VlmVerifyResponse = Schemas["VlmVerifyResponse"];

export type CrossPaperMatch = Schemas["CrossPaperMatch"];
export type CrossPaperCheckRequest = Schemas["CrossPaperCheckRequest"];
export type CrossPaperCheckResponse = Schemas["CrossPaperCheckResponse"];

export type CitedRetractionHit = Schemas["CitedRetractionHit"];
export type CitationCheckRequest = Schemas["CitationCheckRequest"];
export type CitationCheckResponse = Schemas["CitationCheckResponse"];

export interface JobProgressEvent {
  event_type:
    | "job_started"
    | "ingest_done"
    | "detector_started"
    | "detector_done"
    | "detector_skipped"
    | "detector_failed"
    | "job_done"
    | "job_failed"
    | "job_cancelled";
  job_id: string;
  stage: string;
  steps_done: number;
  steps_total: number;
  progress_pct: number;
  duration_ms: number;
  finding_count: number;
  message: string;
  detector?: string;
  module_file?: string;
  category?: DetectorCategory;
  tier?: "fast" | "heavy" | "ingest" | "";
  cumulative_findings?: number;
}

export interface LiveScreeningStep {
  detector: string;
  module_file: string;
  category: DetectorCategory;
  tier: "fast" | "heavy" | "";
  status: "running" | "done" | "skipped" | "failed";
  duration_ms: number;
  finding_count: number;
  reason: string;
  order: number;
}

export type ProbeRequest = Schemas["ProbeRequest"];
export type ProbeResult = Schemas["ProbeResult"];
export type DocumentOverview = Schemas["DocumentOverview"];
export type TableSummary = Schemas["TableSummary"];
export type ImageSummary = Schemas["ImageSummary"];
export type TableSliceResponse = Schemas["TableSliceResponse"];
export type PageRenderResponse = Schemas["PageRenderResponse"];

export type AgentToolSpec = Schemas["AgentToolSpec"];
export type AgentToolCallTrace = Schemas["AgentToolCallTrace"];
export type AgentQueryRequest = Schemas["AgentQueryRequest"];
export type AgentQueryResponse = Schemas["AgentQueryResponse"];
export type AgentTurnRecord = Schemas["AgentTurnRecord"];

export interface AgentStreamEvent {
  event_type:
    | "turn_started"
    | "thinking_delta"
    | "tool_call_started"
    | "tool_call_finished"
    | "answer_delta"
    | "turn_done"
    | "turn_error"
    | "turn_cancelled";
  turn_id: string;
  job_id: string;
  mode: "deterministic_offline" | "llm_assisted";
  call_id?: string | null;
  tool?: string | null;
  arguments?: Record<string, unknown> | null;
  duration_ms?: number | null;
  summary?: string | null;
  delta?: string | null;
  referenced_finding_ids?: string[];
  error?: string | null;
  round_index?: number | null;
}

export type LiveTimelineNode =
  | {
      kind: "reasoning";
      key: string;
      round_index: number;
      text: string;
      isStreaming: boolean;
      started_at: number | null;
      finished_at: number | null;
    }
  | {
      kind: "tool_call";
      key: string;
      round_index: number;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      status: "running" | "done" | "error";
      duration_ms?: number;
      summary?: string;
      referenced_finding_ids: string[];
    };

export interface LiveToolCallStep {
  call_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  status: "running" | "done" | "error";
  duration_ms?: number;
  summary?: string;
  referenced_finding_ids: string[];
}

export interface LiveAgentTurn {
  turn_id: string;
  job_id: string;
  question: string;
  issue_id: string | null;
  mode: "deterministic_offline" | "llm_assisted";
  thinking_text: string;
  thinking_started_at: number | null;
  thinking_finished_at: number | null;
  tool_calls: LiveToolCallStep[];
  timeline?: LiveTimelineNode[];
  answer: string;
  referenced_finding_ids: string[];
  status: "running" | "done" | "failed" | "cancelled";
  error?: string | null;
  created_at: number;
}

export interface WorkbenchSettings {
  autoScreenOnDrop: boolean;
  defaultTier: "fast" | "full";
  useLlmDefault: boolean;
  evidenceDrawerWidth: number;
  language: UiLanguage;
}

export type HealthResponse = Schemas["HealthResponse"];

export interface BackendConnectionInfo {
  base_url: string;
  auth_token: string;
  cas_root: string;
  pid: number;
  boot_ms: number;
  ready: boolean;
  mode: "tauri" | "browser";
}
