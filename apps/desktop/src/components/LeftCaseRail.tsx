import { useEffect, useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Loader2,
  MessageSquare,
  Plus,
  RefreshCw,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  formatShortDate,
  getDetectorLabel,
  getSeverityLabel,
  getUiCopy,
  getVerdictLabel,
} from "@/lib/i18n";
import {
  localizeEvidenceKind,
  localizeFindingTitle,
  localizeIssueTitle,
  localizeLocation,
} from "@/lib/forensicTranslate";
import { cn } from "@/lib/utils";
import type {
  AggregatedIssue,
  CalibratedFinding,
  EvidenceCoverageSummary,
  JobSummary,
  ScreenResult,
  Severity,
  UiLanguage,
} from "@/lib/types";

export interface LeftCaseRailProps {
  jobs: JobSummary[];
  jobsLoading: boolean;
  activeJobId: string | null;
  activeResult: ScreenResult | null;
  coverageByJobId?: Record<string, EvidenceCoverageSummary | null>;
  selectedIssueId: string | null;
  selectedFindingId: string | null;
  onNewScreening: () => void;
  onSelectJob: (job: JobSummary) => void;
  onRefreshJobs: () => void;
  onSelectIssue: (issue: AggregatedIssue) => void;
  onSelectFinding: (finding: CalibratedFinding, parentIssueId?: string) => void;
  onAskAboutIssue: (issue: AggregatedIssue) => void;
  language?: UiLanguage;
}

const SEVERITIES: Severity[] = ["high", "medium", "low", "info"];

const SEVERITY_RANK: Record<Severity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

function severityDotClass(severity: Severity): string {
  switch (severity) {
    case "high":
      return "bg-sev-high";
    case "medium":
      return "bg-sev-medium";
    case "low":
      return "bg-sev-low";
    case "info":
      return "bg-sev-info";
  }
}

function basename(path: string, fallback: string): string {
  const parts = path.split(/[\\/]/).filter((part) => part.length > 0);
  return parts.length > 0 ? parts[parts.length - 1] : fallback;
}

function localizeStage(stage: string, lang: UiLanguage): string {
  const raw = (stage || "").trim();
  if (!raw) {
    return "";
  }
  const key = raw.toLowerCase();
  const stageMap: Readonly<Record<string, { readonly zh: string; readonly en: string }>> = {
    queued: { zh: "排队中", en: "Queued" },
    starting: { zh: "启动中", en: "Starting" },
    ingest: { zh: "解析文档", en: "Parsing PDF" },
    done: { zh: "已完成", en: "Done" },
    failed: { zh: "失败", en: "Failed" },
    cancelled: { zh: "已取消", en: "Cancelled" },
    interrupted: { zh: "已中断", en: "Interrupted" },
  };
  if (stageMap[key]) {
    return stageMap[key][lang];
  }
  return getDetectorLabel(raw, lang);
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

function verdictConfig(
  verdict: ScreenResult["verdict"],
  lang: UiLanguage,
  coverage?: EvidenceCoverageSummary | null,
): {
  label: string;
  dotClass: string;
  withheld: boolean;
} {
  if (verdict === "clean" && coverage?.clearance_withheld) {
    const copy = getUiCopy(lang);
    return {
      label:
        coverage.sufficiency_status === "partial_coverage"
          ? copy.coverage.partialWithheld
          : copy.coverage.insufficientWithheld,
      dotClass: "bg-sev-medium",
      withheld: true,
    };
  }
  const label = getVerdictLabel(verdict, lang);
  switch (verdict) {
    case "clean":
      return {
        label,
        dotClass: "bg-verdict-clean",
        withheld: false,
      };
    case "suspect":
      return {
        label,
        dotClass: "bg-verdict-suspect",
        withheld: false,
      };
    case "flagged":
      return {
        label,
        dotClass: "bg-verdict-flagged",
        withheld: false,
      };
  }
}

interface JobBadgeSpec {
  label: string;
  dotClass: string;
  spinning: boolean;
  withheld?: boolean;
}

function jobBadgeSpec(
  job: JobSummary,
  lang: UiLanguage,
  activeCoverage?: EvidenceCoverageSummary | null,
): JobBadgeSpec {
  const copy = getUiCopy(lang);
  if (job.status === "done") {
    if (job.verdict === "flagged") {
      return {
        label: getVerdictLabel("flagged", lang),
        dotClass: "bg-verdict-flagged",
        spinning: false,
      };
    }
    if (job.verdict === "suspect") {
      return {
        label: getVerdictLabel("suspect", lang),
        dotClass: "bg-verdict-suspect",
        spinning: false,
      };
    }
    if (activeCoverage?.clearance_withheld) {
      return {
        label:
          activeCoverage.sufficiency_status === "partial_coverage"
            ? copy.coverage.partialWithheld
            : copy.coverage.insufficientWithheld,
        dotClass: "bg-sev-medium",
        spinning: false,
        withheld: true,
      };
    }
    return {
      label: getVerdictLabel("clean", lang),
      dotClass: "bg-verdict-clean",
      spinning: false,
    };
  }
  if (job.status === "running" || job.status === "queued") {
    return {
      label:
        job.status === "running"
          ? copy.rail.statusRunning
          : copy.rail.statusQueued,
      dotClass: "text-foreground-secondary",
      spinning: true,
    };
  }
  if (job.status === "failed") {
    return {
      label: copy.rail.statusFailed,
      dotClass: "bg-sev-high",
      spinning: false,
    };
  }
  return {
    label: copy.rail.statusCancelled,
    dotClass: "bg-muted-foreground/50",
    spinning: false,
  };
}

export function LeftCaseRail({
  jobs,
  jobsLoading,
  activeJobId,
  activeResult,
  coverageByJobId,
  selectedIssueId,
  selectedFindingId,
  onNewScreening,
  onSelectJob,
  onRefreshJobs,
  onSelectIssue,
  onSelectFinding,
  onAskAboutIssue,
  language = "en",
}: LeftCaseRailProps): React.JSX.Element {
  const copy = getUiCopy(language);
  const [casesExpanded, setCasesExpanded] = useState(true);
  const [triageExpanded, setTriageExpanded] = useState(true);
  const [severityFilter, setSeverityFilter] = useState<Set<Severity>>(
    () => new Set(SEVERITIES),
  );
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [expandedIssueIds, setExpandedIssueIds] = useState<Set<string>>(
    () => new Set(),
  );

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
          if (finding?.evidence.kind) {
            kinds.add(finding.evidence.kind);
          }
        }
      }
      for (const finding of activeResult.findings) {
        if (finding.evidence.kind) {
          kinds.add(finding.evidence.kind);
        }
      }
    }
    return [...kinds]
      .filter((k) => k.length > 0)
      .sort((a, b) => a.localeCompare(b));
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

  const casesTakesFlex = casesExpanded && (!activeResult || !triageExpanded);

  return (
    <TooltipProvider delayDuration={250}>
      <aside
        data-testid="left-case-rail"
        aria-label={copy.rail.ariaLabel}
        className="flex min-h-0 w-[256px] shrink-0 flex-col overflow-hidden border-r border-border bg-sidebar"
      >
        <div className="shrink-0 border-b border-border px-2.5 py-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="new-screening-btn"
            onClick={onNewScreening}
            className="h-8 w-full justify-start rounded-md border border-border bg-background px-2.5 text-[12.5px] font-medium text-foreground shadow-none hover:bg-accent"
          >
            <Plus className="size-3.5 shrink-0 text-foreground-secondary" aria-hidden />
            <span>{copy.rail.newScreening}</span>
          </Button>
        </div>

        <Collapsible
          open={casesExpanded}
          onOpenChange={setCasesExpanded}
          asChild
        >
          <section
            aria-label={copy.rail.recentCasesAria}
            className={cn(
              "flex min-h-0 flex-col",
              casesTakesFlex ? "flex-1" : "shrink-0",
            )}
          >
            <div className="flex shrink-0 items-center justify-between gap-1.5 px-2.5 py-1.5 select-none">
              <CollapsibleTrigger asChild>
                <button
                  type="button"
                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 py-0.5 text-left text-[10.5px] font-semibold tracking-[0.06em] text-muted-foreground uppercase transition-colors hover:text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {casesExpanded ? (
                    <ChevronDown className="size-3 shrink-0" aria-hidden />
                  ) : (
                    <ChevronRight className="size-3 shrink-0" aria-hidden />
                  )}
                  <span>{copy.rail.casesHeading}</span>
                  <span className="inline-flex h-4 min-w-[18px] items-center justify-center rounded-full bg-secondary px-1.5 font-mono text-[10px] font-semibold tracking-normal text-foreground-secondary normal-case tabular-nums">
                    {jobs.length}
                  </span>
                </button>
              </CollapsibleTrigger>

              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                data-testid="refresh-cases-btn"
                onClick={onRefreshJobs}
                disabled={jobsLoading}
                title={copy.rail.refreshCases}
                aria-label={copy.rail.refreshCases}
                className="size-5.5 shrink-0 text-muted-foreground hover:text-foreground"
              >
                <RefreshCw
                  className={cn("size-3", jobsLoading && "animate-spin")}
                  aria-hidden
                />
              </Button>
            </div>

            <CollapsibleContent
              className={cn(
                "overflow-y-auto px-2",
                activeResult && triageExpanded
                  ? "max-h-[192px] pb-2"
                  : "min-h-0 flex-1 pb-2.5",
              )}
            >
              {jobs.length === 0 ? (
                <div className="rounded-md border border-dashed border-border bg-background px-2.5 py-3.5 text-center text-xs text-muted-foreground">
                  {jobsLoading ? (
                    <span className="inline-flex items-center gap-1.5">
                      <Loader2
                        className="size-3.5 animate-spin text-primary"
                        aria-hidden
                      />
                      {copy.rail.loadingCases}
                    </span>
                  ) : (
                    <div className="flex flex-col items-center gap-1">
                      <FileText
                        className="size-4 text-muted-foreground/50"
                        aria-hidden
                      />
                      <span className="font-medium text-foreground/85">
                        {copy.rail.noCasesTitle}
                      </span>
                      <span className="text-[11px] text-muted-foreground/80">
                        {copy.rail.noCasesHint}
                      </span>
                    </div>
                  )}
                </div>
              ) : (
                <div className="flex flex-col gap-0.5">
                  {jobs.map((job) => {
                    const isActive = job.job_id === activeJobId;
                    const jobCoverage =
                      activeResult && job.job_id === activeResult.job_id
                        ? (activeResult.evidence_coverage ?? null)
                        : (coverageByJobId?.[job.job_id] ?? null);
                    const badge = jobBadgeSpec(job, language, jobCoverage);
                    const filename = basename(job.pdf_path, job.job_id);
                    const epoch =
                      job.finished_at ?? job.updated_at ?? job.created_at;
                    const timestamp =
                      epoch != null ? formatShortDate(epoch, language) : "";
                    const localizedStage = localizeStage(job.stage, language);

                    return (
                      <button
                        key={job.job_id}
                        type="button"
                        data-testid="case-item"
                        data-job-id={job.job_id}
                        data-active={isActive ? "true" : "false"}
                        data-withheld={badge.withheld ? "true" : undefined}
                        aria-current={isActive ? "true" : undefined}
                        onClick={() => onSelectJob(job)}
                        title={`${job.pdf_path || job.job_id} (${badge.label})`}
                        className={cn(
                          "relative flex w-full cursor-pointer flex-col gap-1 overflow-hidden rounded-md px-2.5 py-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                          isActive
                            ? "bg-selection text-foreground"
                            : "bg-transparent hover:bg-accent",
                        )}
                      >
                        <span className="flex w-full min-w-0 items-center gap-1.5">
                          {badge.spinning ? (
                            <Loader2
                              aria-hidden
                              className={cn(
                                "size-2.5 shrink-0 animate-spin",
                                badge.dotClass,
                              )}
                            />
                          ) : (
                            <span
                              aria-hidden
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                badge.dotClass,
                              )}
                            />
                          )}
                          <span
                            className={cn(
                              "min-w-0 flex-1 truncate text-[12px] text-foreground",
                              isActive ? "font-medium" : "font-normal",
                            )}
                          >
                            {filename}
                          </span>
                          <span className="shrink-0 text-[10.5px] font-medium text-foreground-secondary">
                            {badge.label}
                          </span>
                        </span>

                        <span className="flex items-center justify-between gap-1.5 pl-3 text-[10.5px] text-muted-foreground">
                          <span className="truncate font-mono tabular-nums">
                            {badge.spinning && job.progress_pct > 0
                              ? `${Math.round(job.progress_pct)}% · ${localizedStage}`
                              : `${job.issue_count} ${copy.rail.issuesUnit} / ${job.finding_count} ${copy.rail.findingsUnit}`}
                          </span>
                          {timestamp ? (
                            <span className="shrink-0 font-mono text-[10px] text-muted-foreground tabular-nums">
                              {timestamp}
                            </span>
                          ) : null}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </CollapsibleContent>
          </section>
        </Collapsible>

        {activeResult ? (
          <Collapsible
            open={triageExpanded}
            onOpenChange={setTriageExpanded}
            asChild
          >
            <section
              aria-label={copy.rail.triageAria}
              className={cn(
                "flex min-h-0 flex-col border-t border-border",
                triageExpanded ? "flex-1" : "shrink-0",
              )}
            >
              <div className="flex shrink-0 items-center justify-between gap-1.5 px-2.5 py-1.5 select-none">
                <CollapsibleTrigger asChild>
                  <button
                    type="button"
                    className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 py-0.5 text-left text-[10.5px] font-semibold tracking-[0.06em] text-muted-foreground uppercase transition-colors hover:text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    {triageExpanded ? (
                      <ChevronDown className="size-3 shrink-0" aria-hidden />
                    ) : (
                      <ChevronRight className="size-3 shrink-0" aria-hidden />
                    )}
                    <span>{copy.rail.triageHeading}</span>
                    <span className="inline-flex h-4 min-w-[18px] items-center justify-center rounded-full bg-secondary px-1.5 font-mono text-[10px] font-semibold tracking-normal text-foreground-secondary normal-case tabular-nums">
                      {filtersActive
                        ? `${visibleIssues.length}/${activeResult.issue_count}`
                        : activeResult.issue_count}
                    </span>
                  </button>
                </CollapsibleTrigger>

                <span
                  className="shrink-0 pr-0.5 font-mono text-[10px] text-muted-foreground/80 tabular-nums"
                  title={`${activeResult.finding_count} ${copy.rail.findingsUnit}`}
                >
                  {activeResult.finding_count} {copy.rail.findingsUnit}
                </span>
              </div>

              <CollapsibleContent className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
                <div className="flex flex-col gap-2">
                  {(() => {
                    const verdict = verdictConfig(
                      activeResult.verdict,
                      language,
                      activeResult.evidence_coverage,
                    );
                    const pct = scorePct(activeResult.score);
                    const clampedScore = Math.min(
                      1,
                      Math.max(
                        0,
                        Number.isFinite(activeResult.score)
                          ? activeResult.score
                          : 0,
                      ),
                    );
                    const meterFillClass =
                      clampedScore >= 0.7 ? "bg-sev-high" : "bg-foreground";
                    return (
                      <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-background p-2.5">
                        <div className="flex items-center justify-between gap-1.5">
                          <span
                            data-verdict={activeResult.verdict}
                            data-withheld={verdict.withheld ? "true" : undefined}
                            className="inline-flex items-center gap-1.5 text-[11.5px] font-semibold text-foreground"
                          >
                            <span
                              aria-hidden
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                verdict.dotClass,
                              )}
                            />
                            <span>{verdict.label}</span>
                          </span>

                          <span
                            className="font-mono text-xs font-semibold text-foreground tabular-nums"
                            title={`${copy.rail.riskScoreAria} ${activeResult.score.toFixed(3)} (${Math.round(pct)}%)`}
                          >
                            {activeResult.score.toFixed(3)}
                          </span>
                        </div>

                        <div
                          role="meter"
                          aria-label={copy.rail.riskScoreAria}
                          aria-valuemin={0}
                          aria-valuemax={1}
                          aria-valuenow={clampedScore}
                          aria-valuetext={`${activeResult.score.toFixed(3)} (${Math.round(pct)}%)`}
                          className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
                        >
                          <div
                            className={cn(
                              "h-full rounded-full transition-[width] duration-200",
                              meterFillClass,
                            )}
                            style={{ width: `${pct}%` }}
                          />
                        </div>

                        <div className="flex items-center justify-between gap-1.5 font-mono text-[10px] text-muted-foreground tabular-nums">
                          <span>
                            {formatMs(activeResult.parse_ms)} /{" "}
                            {formatMs(activeResult.total_ms)}
                          </span>
                          {activeResult.cache_hit ? (
                            <span className="font-medium text-foreground-secondary">
                              {copy.rail.cached}
                            </span>
                          ) : null}
                        </div>
                      </div>
                    );
                  })()}

                  <div className="flex flex-col gap-1.5">
                    <div
                      role="group"
                      aria-label={copy.rail.filterSeverityAria}
                      className="flex flex-wrap gap-1"
                    >
                      {SEVERITIES.map((severity) => {
                        const active = severityFilter.has(severity);
                        const sevLabel = getSeverityLabel(severity, language);
                        return (
                          <button
                            key={severity}
                            type="button"
                            aria-pressed={active}
                            onClick={() => toggleSeverity(severity)}
                            title={
                              language === "zh"
                                ? `${active ? "隐藏" : "显示"}${sevLabel}严重度异常`
                                : `${active ? "Hide" : "Show"} ${sevLabel} issues`
                            }
                            className={cn(
                              "inline-flex cursor-pointer items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10.5px] leading-4 font-medium tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                              active
                                ? "border-border bg-selection text-foreground"
                                : "border-border bg-background text-muted-foreground opacity-55 line-through hover:bg-accent hover:text-foreground",
                            )}
                          >
                            <span
                              aria-hidden
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                severityDotClass(severity),
                              )}
                            />
                            <span>{sevLabel}</span>
                            <span className="font-mono text-[10px] text-foreground-secondary">
                              {severityCounts[severity]}
                            </span>
                          </button>
                        );
                      })}
                    </div>

                    <div className="flex items-center gap-1">
                      <Select value={kindFilter} onValueChange={setKindFilter}>
                        <SelectTrigger
                          size="xs"
                          aria-label={copy.rail.filterKindAria}
                          className="min-w-0 flex-1 border-border bg-background text-[11px] text-foreground"
                        >
                          <SelectValue
                            placeholder={copy.rail.allEvidenceKinds}
                          />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">
                            {copy.rail.allEvidenceKinds}
                          </SelectItem>
                          {kindOptions.map((kind) => (
                            <SelectItem key={kind} value={kind}>
                              {localizeEvidenceKind(kind, language)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>

                      {filtersActive ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={clearFilters}
                          className="h-6 shrink-0 px-1.5 text-[11px] text-foreground-secondary hover:text-foreground"
                        >
                          {copy.rail.resetFilters}
                        </Button>
                      ) : null}
                    </div>
                  </div>

                  {detectorErrors.length > 0 ? (
                    <div
                      role="alert"
                      aria-label={copy.rail.detectorErrorsTitle}
                      className="rounded-md border border-border bg-muted p-2 text-[11px]"
                    >
                      <div className="flex items-center gap-1.5 font-semibold text-foreground">
                        <TriangleAlert
                          className="size-3.5 shrink-0 text-sev-medium"
                          aria-hidden
                        />
                        <span>
                          {copy.rail.detectorErrorsTitle} (
                          {detectorErrors.length})
                        </span>
                      </div>
                      <ul className="mt-1 flex list-disc flex-col gap-0.5 pl-4 font-mono text-[10px] text-foreground-secondary">
                        {detectorErrors.map(([detector, message]) => {
                          const detLabel = getDetectorLabel(detector, language);
                          return (
                            <li
                              key={detector}
                              title={`${detLabel} (${detector}): ${message}`}
                              className="break-words"
                            >
                              <strong className="font-semibold text-foreground">
                                {detLabel}
                                {language === "zh" ? "：" : ":"}
                              </strong>{" "}
                              {message}
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  ) : null}

                  {activeResult.issues.length === 0 ? (
                    activeResult.verdict === "clean" &&
                    activeResult.evidence_coverage?.clearance_withheld ? (
                      <div className="flex flex-col items-center rounded-md border border-border bg-background px-2.5 py-3.5 text-center">
                        <TriangleAlert
                          className="size-5 text-sev-medium"
                          aria-hidden
                        />
                        <p className="mt-1.5 text-xs font-semibold text-foreground">
                          {activeResult.evidence_coverage.sufficiency_status ===
                          "partial_coverage"
                            ? copy.coverage.partialWithheld
                            : copy.coverage.insufficientWithheld}
                        </p>
                        <p className="mt-0.5 text-[11px] text-muted-foreground">
                          {copy.coverage.withheldNoticeTitle}
                        </p>
                      </div>
                    ) : (
                      <div className="flex flex-col items-center rounded-md border border-border bg-background px-2.5 py-3.5 text-center">
                        <ShieldCheck
                          className="size-5 text-verdict-clean"
                          aria-hidden
                        />
                        <p className="mt-1.5 text-xs font-semibold text-foreground">
                          {copy.rail.noIssuesTitle}
                        </p>
                        <p className="mt-0.5 text-[11px] text-muted-foreground">
                          {copy.rail.noIssuesHint}
                        </p>
                      </div>
                    )
                  ) : visibleIssues.length === 0 ? (
                    <div className="flex flex-col items-center gap-1.5 rounded-md border border-border bg-background px-2.5 py-3 text-center">
                      <p className="text-xs font-semibold text-foreground">
                        {copy.rail.noMatchingIssues}
                      </p>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={clearFilters}
                      >
                        {copy.rail.resetFilters}
                      </Button>
                    </div>
                  ) : (
                    <div className="flex flex-col gap-1.5">
                      {visibleIssues.map((issue) => {
                        const isSelected = issue.issue_id === selectedIssueId;
                        const isExpanded = expandedIssueIds.has(issue.issue_id);
                        const members = memberFindings(issue);
                        const primaryDetectorLabel = getDetectorLabel(
                          issue.primary_detector,
                          language,
                        );
                        const localizedIssueTitle = localizeIssueTitle(
                          issue.title,
                          language,
                        );
                        const localizedIssueKind = localizeEvidenceKind(
                          issue.kind,
                          language,
                        );

                        return (
                          <article
                            key={issue.issue_id}
                            data-testid="triage-issue-item"
                            data-issue-id={issue.issue_id}
                            data-severity={issue.severity}
                            data-selected={isSelected ? "true" : "false"}
                            className={cn(
                              "rounded-md border p-2 transition-colors",
                              isSelected
                                ? "border-foreground/40 bg-selection/60"
                                : "border-border bg-background hover:bg-accent",
                            )}
                          >
                            <div className="flex items-start gap-1">
                              <Button
                                type="button"
                                variant="ghost"
                                size="icon-xs"
                                aria-expanded={isExpanded}
                                aria-label={
                                  language === "zh"
                                    ? `${isExpanded ? "收起" : "展开"}「${localizedIssueTitle}」的关联发现`
                                    : `${isExpanded ? "Collapse" : "Expand"} member findings for ${localizedIssueTitle}`
                                }
                                title={
                                  language === "zh"
                                    ? isExpanded
                                      ? "收起关联发现"
                                      : "展开关联发现"
                                    : isExpanded
                                      ? "Collapse member findings"
                                      : "Expand member findings"
                                }
                                onClick={() =>
                                  toggleIssueExpanded(issue.issue_id)
                                }
                                className="size-5 shrink-0 text-muted-foreground hover:text-foreground"
                              >
                                {isExpanded ? (
                                  <ChevronDown
                                    className="size-3.5"
                                    aria-hidden
                                  />
                                ) : (
                                  <ChevronRight
                                    className="size-3.5"
                                    aria-hidden
                                  />
                                )}
                              </Button>

                              <button
                                type="button"
                                aria-pressed={isSelected}
                                onClick={() => onSelectIssue(issue)}
                                className="min-w-0 flex-1 cursor-pointer text-left text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
                              >
                                <span className="flex flex-wrap items-center gap-1.5">
                                  <span
                                    aria-hidden
                                    className={cn(
                                      "size-1.5 shrink-0 rounded-full",
                                      severityDotClass(issue.severity),
                                    )}
                                  />
                                  <span className="text-[10.5px] font-medium text-foreground-secondary">
                                    {getSeverityLabel(issue.severity, language)}
                                  </span>
                                  <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                                    ×{issue.member_count}
                                  </span>
                                </span>

                                <span
                                  className="mt-1 block text-[12px] leading-snug font-semibold break-words text-foreground"
                                  title={
                                    language === "zh" &&
                                    localizedIssueTitle !== issue.title
                                      ? issue.title
                                      : undefined
                                  }
                                >
                                  {localizedIssueTitle}
                                </span>

                                <span
                                  className="mt-0.5 block truncate text-[10.5px] text-muted-foreground"
                                  title={`${primaryDetectorLabel} (${issue.primary_detector}) · ${localizedIssueKind}`}
                                >
                                  {primaryDetectorLabel}
                                </span>
                              </button>

                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="icon-xs"
                                    data-testid="ask-issue-btn"
                                    aria-label={
                                      language === "zh"
                                        ? `${copy.rail.askAboutIssue}：${localizedIssueTitle}`
                                        : `${copy.rail.askAboutIssue}: ${localizedIssueTitle}`
                                    }
                                    onClick={() => onAskAboutIssue(issue)}
                                    className="size-5.5 shrink-0 text-muted-foreground hover:text-foreground"
                                  >
                                    <MessageSquare
                                      className="size-3"
                                      aria-hidden
                                    />
                                  </Button>
                                </TooltipTrigger>
                                <TooltipContent side="right">
                                  {copy.rail.askAboutIssue}
                                </TooltipContent>
                              </Tooltip>
                            </div>

                            {isExpanded ? (
                              <div className="mt-1.5 ml-2 flex flex-col gap-1 border-l border-border pl-2">
                                {members.length > 0 ? (
                                  members.map((finding) => {
                                    const isFindingSelected =
                                      finding.finding_id === selectedFindingId;
                                    const findingDetectorLabel =
                                      getDetectorLabel(
                                        finding.detector,
                                        language,
                                      );
                                    const localizedFindingTitle =
                                      localizeFindingTitle(
                                        finding.title,
                                        language,
                                      );
                                    const localizedFindingLoc =
                                      localizeLocation(
                                        finding.location,
                                        language,
                                      );
                                    const localizedFindingKind =
                                      localizeEvidenceKind(
                                        finding.evidence.kind,
                                        language,
                                      );
                                    return (
                                      <button
                                        key={finding.finding_id}
                                        type="button"
                                        data-testid="triage-finding-item"
                                        data-finding-id={finding.finding_id}
                                        aria-pressed={isFindingSelected}
                                        onClick={() =>
                                          onSelectFinding(
                                            finding,
                                            issue.issue_id,
                                          )
                                        }
                                        className={cn(
                                          "block w-full cursor-pointer rounded-[5px] border px-2 py-1 text-left transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                                          isFindingSelected
                                            ? "border-foreground/40 bg-selection/60"
                                            : "border-border bg-muted hover:bg-accent",
                                        )}
                                      >
                                        <span className="flex flex-wrap items-center gap-1.5">
                                          <span
                                            aria-hidden
                                            className={cn(
                                              "size-1.5 shrink-0 rounded-full",
                                              severityDotClass(
                                                finding.severity,
                                              ),
                                            )}
                                          />
                                          <span className="text-[10px] font-medium text-foreground-secondary">
                                            {getSeverityLabel(
                                              finding.severity,
                                              language,
                                            )}
                                          </span>
                                          <span className="text-[9.5px] text-muted-foreground">
                                            {localizedFindingKind}
                                          </span>
                                        </span>
                                        <span
                                          className="mt-0.5 block text-[11px] leading-snug font-medium break-words text-foreground"
                                          title={
                                            language === "zh" &&
                                            localizedFindingTitle !==
                                              finding.title
                                              ? finding.title
                                              : undefined
                                          }
                                        >
                                          {localizedFindingTitle}
                                        </span>
                                        <span
                                          className="mt-0.5 block truncate font-mono text-[10px] text-muted-foreground"
                                          title={
                                            localizedFindingLoc
                                              ? `${localizedFindingLoc}${language === "zh" && finding.location && localizedFindingLoc !== finding.location ? ` (${finding.location})` : ""} · ${findingDetectorLabel} (${finding.detector})`
                                              : `${finding.finding_id} · ${findingDetectorLabel} (${finding.detector})`
                                          }
                                        >
                                          {localizedFindingLoc ||
                                            findingDetectorLabel}
                                        </span>
                                      </button>
                                    );
                                  })
                                ) : (
                                  <p className="text-[11px] text-muted-foreground">
                                    {language === "zh"
                                      ? issue.member_count > 0
                                        ? `有 ${issue.member_count} 条关联发现暂不可用。`
                                        : "暂无关联发现。"
                                      : issue.member_count > 0
                                        ? `${issue.member_count} member ${issue.member_count === 1 ? "finding" : "findings"} unavailable.`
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
              </CollapsibleContent>
            </section>
          </Collapsible>
        ) : null}
      </aside>
    </TooltipProvider>
  );
}
