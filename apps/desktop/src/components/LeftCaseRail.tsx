import { useEffect, useMemo, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Loader2,
  MessageSquare,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldQuestion,
  TriangleAlert,
} from "lucide-react";
import type {
  AggregatedIssue,
  CalibratedFinding,
  JobSummary,
  ScreenResult,
  Severity,
} from "../lib/types";

export interface LeftCaseRailProps {
  jobs: JobSummary[];
  jobsLoading: boolean;
  activeJobId: string | null;
  activeResult: ScreenResult | null;
  selectedIssueId: string | null;
  selectedFindingId: string | null;
  onNewScreening: () => void;
  onSelectJob: (job: JobSummary) => void;
  onRefreshJobs: () => void;
  onSelectIssue: (issue: AggregatedIssue) => void;
  onSelectFinding: (finding: CalibratedFinding, parentIssueId?: string) => void;
  onAskAboutIssue: (issue: AggregatedIssue) => void;
}

const SEVERITIES: Severity[] = ["high", "medium", "low", "info"];

const SEVERITY_RANK: Record<Severity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

const sectionHeaderStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  gap: 6,
  padding: "6px 8px 6px 10px",
  flex: "none",
  userSelect: "none",
};

const sectionToggleBtnStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: 5,
  flex: 1,
  minWidth: 0,
  padding: "2px 0",
  border: "none",
  background: "transparent",
  color: "var(--ms-muted)",
  font: "inherit",
  fontSize: 11,
  fontWeight: 650,
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  cursor: "pointer",
  textAlign: "left",
};

const countPillStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  justifyContent: "center",
  minWidth: 18,
  height: 16,
  padding: "0 5px",
  borderRadius: 999,
  background: "var(--ms-surface-3)",
  color: "var(--ms-ink-2)",
  fontSize: 10.5,
  fontWeight: 600,
  letterSpacing: 0,
  textTransform: "none",
};

function basename(path: string, fallback: string): string {
  const parts = path.split(/[\\/]/).filter((part) => part.length > 0);
  return parts.length > 0 ? parts[parts.length - 1] : fallback;
}

function formatJobTime(epoch: number | null | undefined): string {
  if (epoch == null || !Number.isFinite(epoch) || epoch <= 0) {
    return "";
  }
  const ms = epoch > 1e12 ? epoch : epoch * 1000;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) {
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString([], { month: "short", day: "numeric" });
}

function formatMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) {
    return "—";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  return `${(ms / 1000).toFixed(1)} s`;
}

function scorePct(score: number): number {
  if (!Number.isFinite(score) || score <= 0) {
    return 0;
  }
  return Math.min(100, Math.max(0, score * 100));
}

function verdictConfig(verdict: ScreenResult["verdict"]): {
  label: string;
  colorVar: string;
  bgColor: string;
  borderColor: string;
  Icon: typeof ShieldCheck;
} {
  switch (verdict) {
    case "clean":
      return {
        label: "CLEAN",
        colorVar: "var(--verdict-clean)",
        bgColor: "#ecfdf5",
        borderColor: "#a7f3d0",
        Icon: ShieldCheck,
      };
    case "suspect":
      return {
        label: "SUSPECT",
        colorVar: "var(--verdict-suspect)",
        bgColor: "var(--sev-medium-bg)",
        borderColor: "var(--sev-medium-border)",
        Icon: ShieldQuestion,
      };
    case "flagged":
      return {
        label: "FLAGGED",
        colorVar: "var(--verdict-flagged)",
        bgColor: "var(--sev-high-bg)",
        borderColor: "var(--sev-high-border)",
        Icon: ShieldAlert,
      };
  }
}

interface JobBadgeSpec {
  label: string;
  dotColor: string;
  textColor: string;
  bgColor: string;
  borderColor: string;
  spinning: boolean;
}

function jobBadgeSpec(job: JobSummary): JobBadgeSpec {
  if (job.status === "done") {
    if (job.verdict === "flagged") {
      return {
        label: "FLAGGED",
        dotColor: "var(--verdict-flagged)",
        textColor: "var(--sev-high)",
        bgColor: "var(--sev-high-bg)",
        borderColor: "var(--sev-high-border)",
        spinning: false,
      };
    }
    if (job.verdict === "suspect") {
      return {
        label: "SUSPECT",
        dotColor: "var(--verdict-suspect)",
        textColor: "var(--sev-medium)",
        bgColor: "var(--sev-medium-bg)",
        borderColor: "var(--sev-medium-border)",
        spinning: false,
      };
    }
    return {
      label: "CLEAN",
      dotColor: "var(--verdict-clean)",
      textColor: "var(--verdict-clean)",
      bgColor: "#ecfdf5",
      borderColor: "#a7f3d0",
      spinning: false,
    };
  }
  if (job.status === "running" || job.status === "queued") {
    return {
      label: job.status === "running" ? "RUNNING" : "QUEUED",
      dotColor: "var(--ms-accent)",
      textColor: "var(--sev-low)",
      bgColor: "var(--sev-low-bg)",
      borderColor: "var(--sev-low-border)",
      spinning: true,
    };
  }
  if (job.status === "failed") {
    return {
      label: "FAILED",
      dotColor: "var(--sev-high)",
      textColor: "var(--sev-high)",
      bgColor: "var(--sev-high-bg)",
      borderColor: "var(--sev-high-border)",
      spinning: false,
    };
  }
  return {
    label: "CANCELLED",
    dotColor: "var(--ms-faint)",
    textColor: "var(--sev-info)",
    bgColor: "var(--sev-info-bg)",
    borderColor: "var(--sev-info-border)",
    spinning: false,
  };
}

function severityPill(severity: Severity): ReactNode {
  return (
    <span
      className={`ms-badge ms-badge--${severity}`}
      style={{ fontSize: 10, padding: "1px 6px", lineHeight: 1.35 }}
    >
      {severity}
    </span>
  );
}

export function LeftCaseRail({
  jobs,
  jobsLoading,
  activeJobId,
  activeResult,
  selectedIssueId,
  selectedFindingId,
  onNewScreening,
  onSelectJob,
  onRefreshJobs,
  onSelectIssue,
  onSelectFinding,
  onAskAboutIssue,
}: LeftCaseRailProps): React.JSX.Element {
  const [casesExpanded, setCasesExpanded] = useState(true);
  const [triageExpanded, setTriageExpanded] = useState(true);
  const [severityFilter, setSeverityFilter] = useState<Set<Severity>>(
    () => new Set(SEVERITIES),
  );
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [expandedIssueIds, setExpandedIssueIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);

  const activeResultJobId = activeResult?.job_id ?? null;

  useEffect(() => {
    if (activeResultJobId) {
      setTriageExpanded(true);
    }
  }, [activeResultJobId]);

  useEffect(() => {
    if (!selectedIssueId) {
      return;
    }
    setExpandedIssueIds((prev) => {
      if (prev.has(selectedIssueId)) {
        return prev;
      }
      const next = new Set(prev);
      next.add(selectedIssueId);
      return next;
    });
  }, [selectedIssueId]);

  const findingsById = useMemo(() => {
    const map = new Map<string, CalibratedFinding>();
    if (activeResult) {
      for (const finding of activeResult.findings) {
        map.set(finding.finding_id, finding);
      }
    }
    return map;
  }, [activeResult]);

  const severityCounts = useMemo(() => {
    const counts: Record<Severity, number> = {
      high: 0,
      medium: 0,
      low: 0,
      info: 0,
    };
    if (activeResult) {
      for (const issue of activeResult.issues) {
        counts[issue.severity] += 1;
      }
    }
    return counts;
  }, [activeResult]);

  const kindOptions = useMemo(() => {
    const kinds = new Set<string>();
    if (activeResult) {
      for (const issue of activeResult.issues) {
        if (issue.kind) {
          kinds.add(issue.kind);
        }
        for (const findingId of issue.finding_ids) {
          const finding = findingsById.get(findingId);
          if (finding) {
            kinds.add(finding.evidence.kind);
          }
        }
      }
      for (const finding of activeResult.findings) {
        kinds.add(finding.evidence.kind);
      }
    }
    return [...kinds].sort((a, b) => a.localeCompare(b));
  }, [activeResult, findingsById]);

  useEffect(() => {
    if (kindFilter !== "all" && !kindOptions.includes(kindFilter)) {
      setKindFilter("all");
    }
  }, [kindFilter, kindOptions]);

  const visibleIssues = useMemo(() => {
    if (!activeResult) {
      return [];
    }
    const filtered = activeResult.issues.filter((issue) => {
      if (!severityFilter.has(issue.severity)) {
        return false;
      }
      if (kindFilter !== "all") {
        const matchesKind =
          issue.kind === kindFilter ||
          issue.finding_ids.some(
            (id) => findingsById.get(id)?.evidence.kind === kindFilter,
          );
        if (!matchesKind) {
          return false;
        }
      }
      return true;
    });

    return [...filtered].sort(
      (a, b) =>
        SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] ||
        b.member_count - a.member_count ||
        a.title.localeCompare(b.title),
    );
  }, [activeResult, severityFilter, kindFilter, findingsById]);

  const filtersActive =
    severityFilter.size !== SEVERITIES.length || kindFilter !== "all";

  const toggleSeverity = (severity: Severity): void => {
    setSeverityFilter((prev) => {
      const next = new Set(prev);
      if (next.has(severity)) {
        next.delete(severity);
      } else {
        next.add(severity);
      }
      return next;
    });
  };

  const toggleIssueExpanded = (issueId: string): void => {
    setExpandedIssueIds((prev) => {
      const next = new Set(prev);
      if (next.has(issueId)) {
        next.delete(issueId);
      } else {
        next.add(issueId);
      }
      return next;
    });
  };

  const clearFilters = (): void => {
    setSeverityFilter(new Set(SEVERITIES));
    setKindFilter("all");
  };

  const memberFindings = (issue: AggregatedIssue): CalibratedFinding[] =>
    issue.finding_ids
      .map((id) => findingsById.get(id))
      .filter((finding): finding is CalibratedFinding => finding !== undefined);

  const detectorErrors = activeResult
    ? Object.entries(activeResult.detector_errors ?? {})
    : [];

  const casesFlexStyle: CSSProperties = !casesExpanded
    ? { flex: "none" }
    : activeResult && triageExpanded
      ? {
          flex: "0 1 auto",
          maxHeight: 204,
          overflowY: "auto",
          padding: "0 8px 8px",
        }
      : {
          flex: "1 1 0",
          minHeight: 0,
          overflowY: "auto",
          padding: "0 8px 10px",
        };

  return (
    <aside
      className="ms-left-rail"
      data-testid="left-case-rail"
      aria-label="Cases and triage"
    >
      <div
        style={{
          padding: "10px 10px 8px",
          flex: "none",
          borderBottom: "1px solid var(--ms-border)",
        }}
      >
        <button
          type="button"
          className="ms-btn"
          data-testid="new-screening-btn"
          onClick={onNewScreening}
          style={{
            width: "100%",
            height: 34,
            padding: "0 12px",
            justifyContent: "flex-start",
            background: "#ffffff",
            borderColor: "var(--ms-border)",
            borderRadius: 8,
            boxShadow: "0 1px 2px rgb(17 24 39 / 0.04)",
            fontSize: 13,
            fontWeight: 550,
            color: "var(--ms-ink)",
          }}
        >
          <Plus
            size={15}
            aria-hidden
            style={{ color: "var(--ms-accent)", flex: "none" }}
          />
          <span>New Screening</span>
        </button>
      </div>

      <section
        aria-label="Recent screening cases"
        style={{
          display: "flex",
          flexDirection: "column",
          minHeight: 0,
          flex:
            casesExpanded && (!activeResult || !triageExpanded)
              ? "1 1 0"
              : "none",
        }}
      >
        <div style={sectionHeaderStyle}>
          <button
            type="button"
            style={sectionToggleBtnStyle}
            aria-expanded={casesExpanded}
            onClick={() => setCasesExpanded((prev) => !prev)}
          >
            {casesExpanded ? (
              <ChevronDown size={13} aria-hidden style={{ flex: "none" }} />
            ) : (
              <ChevronRight size={13} aria-hidden style={{ flex: "none" }} />
            )}
            <span>Cases</span>
            <span className="ms-mono" style={countPillStyle}>
              {jobs.length}
            </span>
          </button>

          <button
            type="button"
            className="ms-btn ms-btn--ghost"
            data-testid="refresh-cases-btn"
            onClick={onRefreshJobs}
            disabled={jobsLoading}
            title="Refresh cases"
            aria-label="Refresh cases"
            style={{
              padding: 4,
              height: 22,
              width: 22,
              borderRadius: 5,
              color: "var(--ms-muted)",
              flex: "none",
            }}
          >
            <RefreshCw
              size={12.5}
              aria-hidden
              className={jobsLoading ? "ms-spin" : undefined}
            />
          </button>
        </div>

        {casesExpanded ? (
          <div style={casesFlexStyle}>
            {jobs.length === 0 ? (
              <div
                style={{
                  padding: "14px 10px",
                  textAlign: "center",
                  color: "var(--ms-muted)",
                  fontSize: 12,
                  background: "#ffffff",
                  border: "1px dashed var(--ms-border)",
                  borderRadius: 8,
                }}
              >
                {jobsLoading ? (
                  <span
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                    }}
                  >
                    <Loader2 size={13} aria-hidden className="ms-spin" />
                    Loading cases…
                  </span>
                ) : (
                  <div
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "center",
                      gap: 4,
                    }}
                  >
                    <FileText
                      size={18}
                      aria-hidden
                      style={{ color: "var(--ms-faint)" }}
                    />
                    <span style={{ fontWeight: 550, color: "var(--ms-ink-2)" }}>
                      No cases yet
                    </span>
                    <span className="ms-faint" style={{ fontSize: 11.5 }}>
                      Start a screening or drop a PDF
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                {jobs.map((job) => {
                  const isActive = job.job_id === activeJobId;
                  const hoverId = `case:${job.job_id}`;
                  const isHovered = hoveredKey === hoverId;
                  const badge = jobBadgeSpec(job);
                  const filename = basename(job.pdf_path, job.job_id);
                  const timestamp = formatJobTime(
                    job.finished_at ?? job.updated_at ?? job.created_at,
                  );

                  return (
                    <button
                      key={job.job_id}
                      type="button"
                      data-testid="case-item"
                      data-job-id={job.job_id}
                      data-active={isActive ? "true" : "false"}
                      aria-current={isActive ? "true" : undefined}
                      onClick={() => onSelectJob(job)}
                      onMouseEnter={() => setHoveredKey(hoverId)}
                      onMouseLeave={() =>
                        setHoveredKey((prev) => (prev === hoverId ? null : prev))
                      }
                      title={`${job.pdf_path || job.job_id} (${badge.label})`}
                      style={{
                        position: "relative",
                        display: "flex",
                        flexDirection: "column",
                        gap: 4,
                        width: "100%",
                        textAlign: "left",
                        font: "inherit",
                        cursor: "pointer",
                        padding: "7px 8px 7px 11px",
                        borderRadius: 7,
                        border: isActive
                          ? "1px solid var(--ms-border)"
                          : "1px solid transparent",
                        background: isActive
                          ? "#ffffff"
                          : isHovered
                            ? "#eceef2"
                            : "transparent",
                        boxShadow: isActive
                          ? "0 1px 2px rgb(17 24 39 / 0.05)"
                          : "none",
                        color: "var(--ms-ink)",
                        transition:
                          "background 110ms ease, border-color 110ms ease",
                        overflow: "hidden",
                      }}
                    >
                      {isActive ? (
                        <span
                          aria-hidden
                          style={{
                            position: "absolute",
                            left: 0,
                            top: 5,
                            bottom: 5,
                            width: 3,
                            borderRadius: "0 3px 3px 0",
                            background: "var(--ms-accent)",
                          }}
                        />
                      ) : null}

                      <span
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          minWidth: 0,
                          width: "100%",
                        }}
                      >
                        {badge.spinning ? (
                          <Loader2
                            size={11}
                            aria-hidden
                            className="ms-spin"
                            style={{ color: badge.dotColor, flex: "none" }}
                          />
                        ) : (
                          <span
                            aria-hidden
                            style={{
                              width: 7,
                              height: 7,
                              borderRadius: 999,
                              background: badge.dotColor,
                              flex: "none",
                            }}
                          />
                        )}
                        <span
                          style={{
                            flex: 1,
                            minWidth: 0,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                            fontSize: 12.5,
                            fontWeight: isActive ? 600 : 500,
                            color: "var(--ms-ink)",
                          }}
                        >
                          {filename}
                        </span>
                        <span
                          style={{
                            flex: "none",
                            fontSize: 9.5,
                            fontWeight: 650,
                            letterSpacing: "0.03em",
                            lineHeight: 1.25,
                            padding: "1px 5px",
                            borderRadius: 999,
                            color: badge.textColor,
                            background: badge.bgColor,
                            border: `1px solid ${badge.borderColor}`,
                          }}
                        >
                          {badge.label}
                        </span>
                      </span>

                      <span
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 6,
                          paddingLeft: 13,
                          fontSize: 11,
                          color: "var(--ms-muted)",
                        }}
                      >
                        <span
                          className="ms-mono"
                          style={{
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {badge.spinning && job.progress_pct > 0
                            ? `${Math.round(job.progress_pct)}% · ${job.stage}`
                            : `${job.issue_count}i / ${job.finding_count}f`}
                        </span>
                        {timestamp ? (
                          <span
                            className="ms-mono ms-faint"
                            style={{ fontSize: 10.5, flex: "none" }}
                          >
                            {timestamp}
                          </span>
                        ) : null}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        ) : null}
      </section>

      {activeResult ? (
        <section
          aria-label="Active case triage issues"
          style={{
            display: "flex",
            flexDirection: "column",
            minHeight: 0,
            flex: triageExpanded ? "1 1 0" : "none",
            borderTop: "1px solid var(--ms-border)",
          }}
        >
          <div style={sectionHeaderStyle}>
            <button
              type="button"
              style={sectionToggleBtnStyle}
              aria-expanded={triageExpanded}
              onClick={() => setTriageExpanded((prev) => !prev)}
            >
              {triageExpanded ? (
                <ChevronDown size={13} aria-hidden style={{ flex: "none" }} />
              ) : (
                <ChevronRight size={13} aria-hidden style={{ flex: "none" }} />
              )}
              <span>Triage Issues</span>
              <span className="ms-mono" style={countPillStyle}>
                {filtersActive
                  ? `${visibleIssues.length}/${activeResult.issue_count}`
                  : activeResult.issue_count}
              </span>
            </button>
            <span
              className="ms-mono ms-faint"
              style={{ fontSize: 10.5, flex: "none", paddingRight: 2 }}
              title={`${activeResult.finding_count} calibrated finding(s)`}
            >
              {activeResult.finding_count}f
            </span>
          </div>

          {triageExpanded ? (
            <div
              style={{
                flex: "1 1 0",
                minHeight: 0,
                overflowY: "auto",
                padding: "0 8px 12px",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              {(() => {
                const verdict = verdictConfig(activeResult.verdict);
                const VerdictIcon = verdict.Icon;
                const pct = scorePct(activeResult.score);
                const clampedScore = Math.min(
                  1,
                  Math.max(0, Number.isFinite(activeResult.score) ? activeResult.score : 0),
                );
                return (
                  <div
                    style={{
                      background: "#ffffff",
                      border: "1px solid var(--ms-border)",
                      borderRadius: 8,
                      padding: "8px 10px",
                      display: "flex",
                      flexDirection: "column",
                      gap: 6,
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        justifyContent: "space-between",
                      }}
                    >
                      <span
                        data-verdict={activeResult.verdict}
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 4,
                          fontSize: 11,
                          fontWeight: 650,
                          letterSpacing: "0.03em",
                          padding: "2px 7px",
                          borderRadius: 999,
                          color: verdict.colorVar,
                          background: verdict.bgColor,
                          border: `1px solid ${verdict.borderColor}`,
                        }}
                      >
                        <VerdictIcon size={12} aria-hidden />
                        {verdict.label}
                      </span>

                      <span
                        className="ms-mono"
                        style={{
                          fontSize: 12,
                          fontWeight: 650,
                          color: "var(--ms-ink)",
                        }}
                        title={`Risk score ${activeResult.score.toFixed(3)} (${Math.round(pct)}%)`}
                      >
                        {activeResult.score.toFixed(3)}
                      </span>
                    </div>

                    <div
                      role="meter"
                      aria-label="Severity-weighted risk score"
                      aria-valuemin={0}
                      aria-valuemax={1}
                      aria-valuenow={clampedScore}
                      aria-valuetext={`${activeResult.score.toFixed(3)} (${Math.round(pct)}%)`}
                      style={{
                        height: 6,
                        borderRadius: 999,
                        background: "var(--ms-surface-3)",
                        overflow: "hidden",
                      }}
                    >
                      <div
                        style={{
                          width: `${pct}%`,
                          height: "100%",
                          borderRadius: 999,
                          background: verdict.colorVar,
                          transition: "width 240ms ease",
                        }}
                      />
                    </div>

                    <div
                      className="ms-mono ms-faint"
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 6,
                        fontSize: 10.5,
                      }}
                    >
                      <span>
                        {formatMs(activeResult.parse_ms)} /{" "}
                        {formatMs(activeResult.total_ms)}
                      </span>
                      {activeResult.cache_hit ? (
                        <span
                          style={{
                            color: "var(--sev-low)",
                            fontWeight: 600,
                          }}
                        >
                          cached
                        </span>
                      ) : null}
                    </div>
                  </div>
                );
              })()}

              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                }}
              >
                <div
                  role="group"
                  aria-label="Filter issues by severity"
                  style={{ display: "flex", gap: 4, flexWrap: "wrap" }}
                >
                  {SEVERITIES.map((severity) => {
                    const active = severityFilter.has(severity);
                    return (
                      <button
                        key={severity}
                        type="button"
                        aria-pressed={active}
                        onClick={() => toggleSeverity(severity)}
                        className={`ms-badge ms-badge--${severity}`}
                        title={`${active ? "Hide" : "Show"} ${severity} issues`}
                        style={{
                          cursor: "pointer",
                          font: "inherit",
                          fontSize: 10.5,
                          fontWeight: 600,
                          padding: "2px 6px",
                          opacity: active ? 1 : 0.38,
                          textDecoration: active ? "none" : "line-through",
                        }}
                      >
                        {severity} {severityCounts[severity]}
                      </button>
                    );
                  })}
                </div>

                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 5,
                  }}
                >
                  <select
                    aria-label="Filter by evidence kind"
                    className="ms-input"
                    value={kindFilter}
                    onChange={(event) => setKindFilter(event.target.value)}
                    style={{
                      flex: 1,
                      minWidth: 0,
                      padding: "4px 7px",
                      fontSize: 11.5,
                      background: "#ffffff",
                      borderColor: "var(--ms-border)",
                      borderRadius: 6,
                    }}
                  >
                    <option value="all">All evidence kinds</option>
                    {kindOptions.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind}
                      </option>
                    ))}
                  </select>

                  {filtersActive ? (
                    <button
                      type="button"
                      className="ms-btn ms-btn--ghost"
                      onClick={clearFilters}
                      style={{
                        padding: "3px 6px",
                        fontSize: 11,
                        color: "var(--ms-accent)",
                        flex: "none",
                      }}
                    >
                      Reset
                    </button>
                  ) : null}
                </div>
              </div>

              {detectorErrors.length > 0 ? (
                <div
                  role="alert"
                  aria-label="Detector errors"
                  style={{
                    background: "var(--sev-medium-bg)",
                    border: "1px solid var(--sev-medium-border)",
                    borderRadius: 8,
                    padding: "8px 9px",
                    fontSize: 11.5,
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 5,
                      fontWeight: 600,
                      color: "var(--sev-medium)",
                    }}
                  >
                    <TriangleAlert size={13} aria-hidden style={{ flex: "none" }} />
                    <span>
                      {detectorErrors.length} detector error
                      {detectorErrors.length === 1 ? "" : "s"}
                    </span>
                  </div>
                  <ul
                    className="ms-mono"
                    style={{
                      margin: "5px 0 0",
                      paddingLeft: 15,
                      fontSize: 10.5,
                      color: "var(--ms-ink-2)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 2,
                    }}
                  >
                    {detectorErrors.map(([detector, message]) => (
                      <li
                        key={detector}
                        title={`${detector}: ${message}`}
                        style={{ wordBreak: "break-word" }}
                      >
                        <strong>{detector}:</strong> {message}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {activeResult.issues.length === 0 ? (
                <div
                  style={{
                    background: "#ffffff",
                    border: "1px solid var(--ms-border)",
                    borderRadius: 8,
                    padding: "14px 10px",
                    textAlign: "center",
                  }}
                >
                  <ShieldCheck
                    size={20}
                    aria-hidden
                    style={{ color: "var(--verdict-clean)" }}
                  />
                  <p
                    style={{
                      margin: "5px 0 2px",
                      fontSize: 12.5,
                      fontWeight: 600,
                    }}
                  >
                    No issues found
                  </p>
                  <p className="ms-muted" style={{ margin: 0, fontSize: 11.5 }}>
                    Screening completed cleanly.
                  </p>
                </div>
              ) : visibleIssues.length === 0 ? (
                <div
                  style={{
                    background: "#ffffff",
                    border: "1px solid var(--ms-border)",
                    borderRadius: 8,
                    padding: "12px 10px",
                    textAlign: "center",
                  }}
                >
                  <p
                    style={{
                      margin: "0 0 6px",
                      fontSize: 12,
                      fontWeight: 600,
                    }}
                  >
                    No matching issues
                  </p>
                  <button
                    type="button"
                    className="ms-btn"
                    onClick={clearFilters}
                    style={{ padding: "4px 10px", fontSize: 11.5 }}
                  >
                    Clear filters
                  </button>
                </div>
              ) : (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 6 }}
                >
                  {visibleIssues.map((issue) => {
                    const isSelected = issue.issue_id === selectedIssueId;
                    const isExpanded = expandedIssueIds.has(issue.issue_id);
                    const members = memberFindings(issue);
                    const hoverId = `issue:${issue.issue_id}`;
                    const isHovered = hoveredKey === hoverId;

                    return (
                      <article
                        key={issue.issue_id}
                        data-testid="triage-issue-item"
                        data-issue-id={issue.issue_id}
                        data-severity={issue.severity}
                        data-selected={isSelected ? "true" : "false"}
                        onMouseEnter={() => setHoveredKey(hoverId)}
                        onMouseLeave={() =>
                          setHoveredKey((prev) =>
                            prev === hoverId ? null : prev,
                          )
                        }
                        style={{
                          background: isSelected ? "var(--sev-low-bg)" : "#ffffff",
                          border: isSelected
                            ? "1px solid var(--ms-accent)"
                            : isHovered
                              ? "1px solid var(--ms-border-strong)"
                              : "1px solid var(--ms-border)",
                          borderLeft: isSelected
                            ? "3px solid var(--ms-accent)"
                            : `3px solid var(--sev-${issue.severity})`,
                          borderRadius: 8,
                          padding: "7px 7px 7px 6px",
                          boxShadow: isSelected
                            ? "0 1px 4px rgb(23 85 122 / 0.12)"
                            : "none",
                          transition:
                            "border-color 110ms ease, box-shadow 110ms ease",
                        }}
                      >
                        <div
                          style={{
                            display: "flex",
                            alignItems: "flex-start",
                            gap: 4,
                          }}
                        >
                          <button
                            type="button"
                            className="ms-btn ms-btn--ghost"
                            aria-expanded={isExpanded}
                            aria-label={`${isExpanded ? "Collapse" : "Expand"} member findings for ${issue.title}`}
                            onClick={() => toggleIssueExpanded(issue.issue_id)}
                            style={{
                              padding: 2,
                              width: 20,
                              height: 20,
                              flex: "none",
                              color: "var(--ms-muted)",
                              borderRadius: 4,
                            }}
                          >
                            {isExpanded ? (
                              <ChevronDown size={13.5} aria-hidden />
                            ) : (
                              <ChevronRight size={13.5} aria-hidden />
                            )}
                          </button>

                          <button
                            type="button"
                            aria-pressed={isSelected}
                            onClick={() => onSelectIssue(issue)}
                            style={{
                              flex: 1,
                              minWidth: 0,
                              textAlign: "left",
                              font: "inherit",
                              background: "transparent",
                              border: "none",
                              padding: 0,
                              cursor: "pointer",
                              color: "var(--ms-ink)",
                            }}
                          >
                            <span
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 5,
                                flexWrap: "wrap",
                              }}
                            >
                              {severityPill(issue.severity)}
                              <span
                                className="ms-mono ms-faint"
                                style={{ fontSize: 10.5 }}
                              >
                                ×{issue.member_count}
                              </span>
                            </span>

                            <span
                              style={{
                                display: "block",
                                fontSize: 12.5,
                                fontWeight: 600,
                                lineHeight: 1.32,
                                marginTop: 4,
                                color: "var(--ms-ink)",
                                wordBreak: "break-word",
                              }}
                            >
                              {issue.title}
                            </span>

                            <span
                              className="ms-mono ms-muted"
                              title={`${issue.primary_detector} · ${issue.kind}`}
                              style={{
                                display: "block",
                                fontSize: 10.5,
                                marginTop: 2,
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                whiteSpace: "nowrap",
                              }}
                            >
                              {issue.primary_detector}
                            </span>
                          </button>

                          <button
                            type="button"
                            className="ms-btn ms-btn--ghost"
                            data-testid="ask-issue-btn"
                            title="Ask assistant about this issue"
                            aria-label={`Ask about ${issue.title}`}
                            onClick={() => onAskAboutIssue(issue)}
                            style={{
                              padding: 3,
                              width: 22,
                              height: 22,
                              flex: "none",
                              borderRadius: 5,
                              color: "var(--ms-muted)",
                            }}
                          >
                            <MessageSquare size={12.5} aria-hidden />
                          </button>
                        </div>

                        {isExpanded ? (
                          <div
                            style={{
                              marginTop: 7,
                              marginLeft: 9,
                              paddingLeft: 8,
                              borderLeft: "1px solid var(--ms-border)",
                              display: "flex",
                              flexDirection: "column",
                              gap: 4,
                            }}
                          >
                            {members.length > 0 ? (
                              members.map((finding) => {
                                const isFindingSelected =
                                  finding.finding_id === selectedFindingId;
                                const fHoverId = `finding:${finding.finding_id}`;
                                const isFindingHovered =
                                  hoveredKey === fHoverId;
                                return (
                                  <button
                                    key={finding.finding_id}
                                    type="button"
                                    data-testid="triage-finding-item"
                                    data-finding-id={finding.finding_id}
                                    aria-pressed={isFindingSelected}
                                    onClick={() =>
                                      onSelectFinding(finding, issue.issue_id)
                                    }
                                    onMouseEnter={() => setHoveredKey(fHoverId)}
                                    onMouseLeave={() =>
                                      setHoveredKey((prev) =>
                                        prev === fHoverId ? null : prev,
                                      )
                                    }
                                    style={{
                                      display: "block",
                                      width: "100%",
                                      textAlign: "left",
                                      font: "inherit",
                                      cursor: "pointer",
                                      padding: "5px 7px",
                                      borderRadius: 6,
                                      border: isFindingSelected
                                        ? "1px solid var(--ms-focus)"
                                        : "1px solid var(--ms-border)",
                                      background: isFindingSelected
                                        ? "var(--sev-low-bg)"
                                        : isFindingHovered
                                          ? "var(--ms-surface-2)"
                                          : "#fafafa",
                                      color: "var(--ms-ink)",
                                      transition:
                                        "background 100ms ease, border-color 100ms ease",
                                    }}
                                  >
                                    <span
                                      style={{
                                        display: "flex",
                                        alignItems: "center",
                                        gap: 4,
                                        flexWrap: "wrap",
                                      }}
                                    >
                                      {severityPill(finding.severity)}
                                      <span
                                        className="ms-mono ms-muted"
                                        style={{ fontSize: 10 }}
                                      >
                                        {finding.evidence.kind}
                                      </span>
                                    </span>
                                    <span
                                      style={{
                                        display: "block",
                                        fontSize: 11.5,
                                        fontWeight: 550,
                                        lineHeight: 1.3,
                                        marginTop: 3,
                                        wordBreak: "break-word",
                                      }}
                                    >
                                      {finding.title}
                                    </span>
                                    <span
                                      className="ms-mono ms-faint"
                                      title={`${finding.location || finding.finding_id} · ${finding.detector}`}
                                      style={{
                                        display: "block",
                                        fontSize: 10,
                                        marginTop: 2,
                                        overflow: "hidden",
                                        textOverflow: "ellipsis",
                                        whiteSpace: "nowrap",
                                      }}
                                    >
                                      {finding.location || finding.detector}
                                    </span>
                                  </button>
                                );
                              })
                            ) : (
                              <p
                                className="ms-muted"
                                style={{ margin: 0, fontSize: 11 }}
                              >
                                {issue.member_count > 0
                                  ? `${issue.member_count} member finding(s) unavailable.`
                                  : "No member findings."}
                              </p>
                            )}
                          </div>
                        ) : null}
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          ) : null}
        </section>
      ) : null}
    </aside>
  );
}
