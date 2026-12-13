import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BarChart3,
  BookOpenText,
  Brain,
  Calculator,
  Check,
  ChevronDown,
  ChevronRight,
  Dna,
  Eye,
  FileImage,
  FileSearch,
  FileText,
  Image as ImageIcon,
  ListFilter,
  Loader2,
  Minus,
  Puzzle,
  Radar,
  Search,
  Square,
  Table2,
  Wrench,
} from "lucide-react";
import {
  CATEGORY_ORDER,
  formatAgentSummary,
  formatCompactMs,
  formatScreeningSummary,
  formatWorkedDuration,
  getCategoryLabel,
  getDetectorLabel,
  getSeverityLabel,
  getToolActionLabel,
  getUiCopy,
  getVerdictLabel,
} from "@/lib/i18n";
import {
  localizeEvidenceKind,
  localizeFindingTitle,
  localizeLocation,
  localizeSkipReason,
  localizeToolSummary,
} from "@/lib/forensicTranslate";
import type {
  CalibratedFinding,
  DetectorCategory,
  JobProgressEvent,
  LiveScreeningStep,
  Severity,
  UiLanguage,
} from "@/lib/types";
import { cn } from "@/lib/utils";

export type NormalizedAgentNode =
  | {
      kind: "reasoning";
      key: string;
      round_index: number;
      text: string;
      isStreaming: boolean;
      duration_ms?: number | null;
    }
  | {
      kind: "tool_call";
      key: string;
      round_index: number;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      status: "running" | "done" | "error";
      duration_ms?: number | null;
      summary?: string | null;
      referenced_finding_ids: string[];
    };

function stringifyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

const EVIDENCE_KIND_KEYS = new Set([
  "image_pair",
  "image_region",
  "table_relation",
  "stat_check",
  "text_span",
  "metadata",
  "generic",
]);

function localizeProgressMessage(
  message: string | null | undefined,
  lang: UiLanguage,
): string {
  const raw = (message ?? "").trim();
  if (!raw) {
    return "";
  }
  if (lang === "en") {
    return localizeSkipReason(raw, "en");
  }
  const startMatch = /^Starting\s+(fast|full)\s+forensic\s+screen$/i.exec(raw);
  if (startMatch) {
    const tierZh = startMatch[1].toLowerCase() === "fast" ? "快速" : "完整";
    return `正在启动${tierZh}取证排查…`;
  }
  const ingestMatch =
    /^Ingest\s+(cache hit|fresh parse)\s*\((\d+)ms\)$/i.exec(raw);
  if (ingestMatch) {
    const kindZh =
      ingestMatch[1].toLowerCase() === "cache hit"
        ? "命中解析缓存"
        : "全新解析完成";
    return `文档解析：${kindZh}（${ingestMatch[2]} ms）`;
  }
  if (/^Cancelled before worker started$/i.test(raw)) {
    return "已在工作进程启动前取消";
  }
  if (/^Cancelled by user/i.test(raw)) {
    return "已由用户取消，独立工作进程已终止";
  }
  const statusMatch = /^status=([a-z_]+)$/i.exec(raw);
  if (statusMatch) {
    const st = statusMatch[1].toLowerCase();
    if (st === "queued") return "任务排队中…";
    if (st === "running") return "任务运行中…";
    if (st === "done") return "任务已完成";
    if (st === "failed") return "任务执行失败";
    if (st === "cancelled") return "任务已取消";
  }
  const verdictMatch =
    /^verdict=([a-z]+),\s*score=([^,]+),\s*issues=(\d+)$/i.exec(raw);
  if (verdictMatch) {
    const [, vRaw, score, issues] = verdictMatch;
    const vNorm = vRaw.toLowerCase();
    const vZh =
      vNorm === "flagged" || vNorm === "suspect" || vNorm === "clean"
        ? getVerdictLabel(vNorm, "zh")
        : vRaw;
    return `结论：${vZh}，风险分 ${score}，共 ${issues} 项异常`;
  }
  return localizeSkipReason(raw, "zh");
}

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

export function CategoryIcon({
  category,
  className = "size-3.5 shrink-0 text-muted-foreground",
}: {
  category: DetectorCategory;
  className?: string;
}): React.JSX.Element {
  switch (category) {
    case "image":
      return <ImageIcon className={className} aria-hidden />;
    case "stat":
      return <BarChart3 className={className} aria-hidden />;
    case "table":
      return <Table2 className={className} aria-hidden />;
    case "pdf":
      return <FileText className={className} aria-hidden />;
    case "bio":
      return <Dna className={className} aria-hidden />;
    case "text":
      return <BookOpenText className={className} aria-hidden />;
    case "other":
    default:
      return <Puzzle className={className} aria-hidden />;
  }
}

function ToolMicroIcon({
  tool,
  status,
}: {
  tool: string;
  status: "running" | "done" | "error";
}): React.JSX.Element {
  if (status === "running") {
    return (
      <Loader2
        className="size-3.5 shrink-0 animate-spin text-foreground"
        aria-hidden
      />
    );
  }
  if (status === "error") {
    return (
      <AlertCircle className="size-3.5 shrink-0 text-sev-high" aria-hidden />
    );
  }

  const cls = "size-3.5 shrink-0 text-foreground-secondary";
  switch (tool) {
    case "get_document_overview":
    case "inspect_issue":
      return <Eye className={cls} aria-hidden />;
    case "list_issues":
    case "list_findings":
      return <ListFilter className={cls} aria-hidden />;
    case "query_table_slice":
      return <Table2 className={cls} aria-hidden />;
    case "verify_stat_recompute":
      return <Calculator className={cls} aria-hidden />;
    case "render_page_image":
      return <FileImage className={cls} aria-hidden />;
    case "run_targeted_detector":
      return <Radar className={cls} aria-hidden />;
    case "search_document_text":
      return <Search className={cls} aria-hidden />;
    default:
      return <Wrench className={cls} aria-hidden />;
  }
}

export interface ScreeningActionTreeProps {
  steps: LiveScreeningStep[];
  isRunning: boolean;
  elapsedMs: number | null;
  progressEvent?: JobProgressEvent | null;
  findings?: CalibratedFinding[];
  language: UiLanguage;
  caseKey?: string | null;
  onCancelScreen?: () => void;
  onSelectFindingId: (findingId: string) => void;
}

export function ScreeningActionTree({
  steps,
  isRunning,
  elapsedMs,
  progressEvent = null,
  findings = [],
  language,
  caseKey = null,
  onCancelScreen,
  onSelectFindingId,
}: ScreeningActionTreeProps): React.JSX.Element {
  const copy = getUiCopy(language);
  const rootRef = useRef<HTMLElement | null>(null);
  const summaryBtnRef = useRef<HTMLButtonElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);

  // null defers to isRunning so completion collapses with zero 1-frame flash.
  const [l0Override, setL0Override] = useState<boolean | null>(null);
  const l0Open = l0Override ?? isRunning;
  const setL0Open = (next: boolean | ((prev: boolean) => boolean)): void => {
    setL0Override((prev) => {
      const current = prev ?? isRunning;
      return typeof next === "function" ? next(current) : next;
    });
  };

  const [openCategories, setOpenCategories] = useState<Record<string, boolean>>(
    {},
  );
  const [openDetectors, setOpenDetectors] = useState<Record<string, boolean>>(
    {},
  );

  const prevRunningRef = useRef<boolean>(isRunning);
  const focusWasInsideBodyRef = useRef<boolean>(false);

  const handleTreeFocusIn = (e: React.FocusEvent<HTMLElement>): void => {
    const target = e.target as Node | null;
    const isInsideBody =
      Boolean(target) &&
      target !== summaryBtnRef.current &&
      target !== cancelBtnRef.current &&
      Boolean(rootRef.current?.contains(target));
    focusWasInsideBodyRef.current = isInsideBody;
  };

  const handleTreeFocusOut = (e: React.FocusEvent<HTMLElement>): void => {
    const next = e.relatedTarget as Node | null;
    if (
      next !== null &&
      (!rootRef.current?.contains(next) ||
        next === summaryBtnRef.current ||
        next === cancelBtnRef.current)
    ) {
      focusWasInsideBodyRef.current = false;
    }
  };

  // Synchronous focus rescue when live screening auto-collapses to Level 0.
  useLayoutEffect(() => {
    const wasRunning = prevRunningRef.current;
    prevRunningRef.current = isRunning;

    if (isRunning && !wasRunning) {
      setL0Override(null);
      setOpenCategories({});
      setOpenDetectors({});
      return;
    }

    if (!isRunning && wasRunning) {
      setL0Override(null);
      setOpenCategories({});
      setOpenDetectors({});
      if (focusWasInsideBodyRef.current) {
        focusWasInsideBodyRef.current = false;
        summaryBtnRef.current?.focus({ preventScroll: true });
      }
    }
  }, [isRunning]);

  useEffect(() => {
    if (!isRunning) {
      setL0Override(null);
      setOpenCategories({});
      setOpenDetectors({});
    }
  }, [caseKey, isRunning]);

  const findingsByDetector = useMemo(() => {
    const map = new Map<string, CalibratedFinding[]>();
    for (const finding of findings) {
      const bucket = map.get(finding.detector);
      if (bucket) {
        bucket.push(finding);
      } else {
        map.set(finding.detector, [finding]);
      }
    }
    return map;
  }, [findings]);

  const counts = useMemo(() => {
    let ran = 0;
    let skipped = 0;
    let failed = 0;
    let totalFindings = 0;
    let runningStep: LiveScreeningStep | null = null;
    let durationSum = 0;

    for (const step of steps) {
      durationSum += step.duration_ms || 0;
      if (step.status === "running") {
        runningStep = step;
      } else if (step.status === "done") {
        ran += 1;
        totalFindings += step.finding_count;
      } else if (step.status === "skipped") {
        skipped += 1;
      } else if (step.status === "failed") {
        failed += 1;
      }
    }

    const effectiveFindings = Math.max(totalFindings, findings.length);
    return {
      ran,
      skipped,
      failed,
      findings: effectiveFindings,
      runningStep,
      durationSum,
    };
  }, [steps, findings.length]);

  const byCategory = useMemo(() => {
    const grouped: Record<DetectorCategory, LiveScreeningStep[]> = {
      image: [],
      stat: [],
      table: [],
      pdf: [],
      bio: [],
      text: [],
      other: [],
    };
    for (const step of steps) {
      const cat: DetectorCategory =
        step.category && step.category in grouped ? step.category : "other";
      grouped[cat].push(step);
    }
    return grouped;
  }, [steps]);

  const visibleCategories = useMemo(() => {
    return CATEGORY_ORDER.filter((cat) => byCategory[cat].length > 0);
  }, [byCategory]);

  // Keep a constant 4-row live tail to avoid 3<->4 row height bounce.
  const liveTailRows = useMemo(() => {
    const completed = steps.filter((s) => s.status !== "running");
    if (counts.runningStep) {
      return [...completed.slice(-3), counts.runningStep];
    }
    return completed.slice(-4);
  }, [steps, counts.runningStep]);

  const toggleCategory = (cat: DetectorCategory): void => {
    setOpenCategories((prev) => ({ ...prev, [cat]: !prev[cat] }));
  };

  const toggleDetector = (detector: string): void => {
    setOpenDetectors((prev) => ({ ...prev, [detector]: !prev[detector] }));
  };

  const effectiveElapsedMs =
    elapsedMs !== null && Number.isFinite(elapsedMs)
      ? elapsedMs
      : counts.durationSum > 0
        ? counts.durationSum
        : null;

  const workedLabel = formatWorkedDuration(effectiveElapsedMs, language);
  const completedTotal = counts.ran + counts.skipped + counts.failed;
  const stepsTotal = progressEvent?.steps_total ?? 0;

  const topMutedText = isRunning
    ? workedLabel
      ? stepsTotal > 0
        ? `${workedLabel} · ${completedTotal}/${stepsTotal}`
        : workedLabel
      : stepsTotal > 0
        ? `${copy.stream.screeningRunningBadge} · ${completedTotal}/${stepsTotal}`
        : copy.stream.screeningTitle
    : workedLabel || copy.tree.screeningPipelineTitle;

  const localizedProgressMessage = localizeProgressMessage(
    progressEvent?.message,
    language,
  );

  const summaryText =
    isRunning && !counts.runningStep && steps.length === 0
      ? localizedProgressMessage || copy.stream.startingPipeline
      : formatScreeningSummary(
          {
            ran: counts.ran,
            skipped: counts.skipped,
            failed: counts.failed,
            findings: counts.findings,
            runningDetector: isRunning
              ? (counts.runningStep?.detector ?? null)
              : null,
            runningModule: isRunning
              ? (counts.runningStep?.module_file ?? null)
              : null,
          },
          language,
        );

  const renderDetectorRow = (
    step: LiveScreeningStep,
    keyPrefix: string,
  ): React.JSX.Element => {
    const isRowOpen = Boolean(openDetectors[step.detector]);
    const labelText = getDetectorLabel(step.detector, language);
    const isRunningStep = step.status === "running";
    const isSkipped = step.status === "skipped";
    const isFailed = step.status === "failed";
    const matchedFindings = findingsByDetector.get(step.detector) ?? [];
    const effectiveFindingCount = Math.max(
      step.finding_count,
      matchedFindings.length,
    );
    const hasFindings = effectiveFindingCount > 0;

    const tierLabel =
      step.tier === "fast"
        ? copy.tree.tierFast
        : step.tier === "heavy"
          ? copy.tree.tierHeavy
          : "";

    const fallbackReason = isSkipped
      ? language === "zh"
        ? "前置条件不满足，已跳过"
        : "Skipped by precondition"
      : isFailed
        ? language === "zh"
          ? "执行失败"
          : "Execution failed"
        : isRunningStep
          ? copy.tree.statusRunning
          : language === "zh"
            ? "未发现异常"
            : "Clean (no anomalies)";

    const localizedReason = step.reason
      ? localizeSkipReason(step.reason, language)
      : fallbackReason;

    return (
      <div
        key={`${keyPrefix}-${step.detector}-${step.order}`}
        className="min-w-0"
      >
        <button
          type="button"
          data-testid={`detector-row-${step.detector}`}
          aria-expanded={isRowOpen}
          onClick={() => toggleDetector(step.detector)}
          className="group flex h-[27px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
        >
          {isRunningStep ? (
            <Loader2
              className="size-3.5 shrink-0 animate-spin text-foreground"
              aria-hidden
            />
          ) : isFailed ? (
            <AlertCircle
              className="size-3.5 shrink-0 text-sev-high"
              aria-hidden
            />
          ) : isSkipped ? (
            <Minus
              className="size-3.5 shrink-0 text-muted-foreground"
              aria-hidden
            />
          ) : hasFindings ? (
            <span
              className="inline-flex size-3.5 shrink-0 items-center justify-center"
              aria-hidden
            >
              <span
                className={cn(
                  "size-1.5 rounded-full",
                  effectiveFindingCount >= 3 ? "bg-sev-high" : "bg-sev-medium",
                )}
              />
            </span>
          ) : (
            <Check
              className="size-3.5 shrink-0 text-muted-foreground"
              aria-hidden
            />
          )}

          <span className="flex min-w-0 flex-1 items-baseline gap-1.5 overflow-hidden">
            <span
              className={cn(
                "truncate text-[12px] leading-[18px]",
                isSkipped
                  ? "text-muted-foreground"
                  : isRunningStep
                    ? "font-medium text-foreground"
                    : "text-foreground",
              )}
            >
              {labelText}
            </span>
            {step.module_file ? (
              <span
                title={step.module_file}
                className="font-mono text-[11px] text-muted-foreground shrink-0 truncate max-w-[148px] @min-[580px]:max-w-[220px]"
              >
                {step.module_file}
              </span>
            ) : null}
          </span>

          {hasFindings ? (
            <span
              className={cn(
                "shrink-0 font-mono text-[11px] font-semibold tabular-nums",
                effectiveFindingCount >= 3
                  ? "text-sev-high"
                  : "text-sev-medium",
              )}
            >
              +{effectiveFindingCount}
            </span>
          ) : null}

          <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
            {isRunningStep
              ? copy.tree.statusRunning
              : isSkipped
                ? copy.tree.statusSkipped
                : isFailed
                  ? copy.tree.statusFailed
                  : formatCompactMs(step.duration_ms)}
          </span>

          <span className="inline-flex shrink-0 text-muted-foreground group-hover:text-foreground">
            {isRowOpen ? (
              <ChevronDown className="size-3.5" aria-hidden />
            ) : (
              <ChevronRight className="size-3.5" aria-hidden />
            )}
          </span>
        </button>

        {isRowOpen ? (
          <div
            data-testid={`detector-detail-${step.detector}`}
            className="ml-2.5 mt-0.5 mb-1 border-l border-border pl-3 py-1 text-[11.5px]"
          >
            {matchedFindings.length > 0 ? (
              <div className="flex flex-col gap-1">
                {matchedFindings.map((finding) => {
                  const localizedTitle = localizeFindingTitle(
                    finding.title,
                    language,
                  );
                  const localizedLoc = localizeLocation(
                    finding.location,
                    language,
                  );
                  return (
                    <button
                      key={finding.finding_id}
                      type="button"
                      data-testid="finding-ref-chip"
                      onClick={() => onSelectFindingId(finding.finding_id)}
                      title={
                        language === "zh"
                          ? `${copy.tree.inspectFindingTitle}：${finding.finding_id}`
                          : `${copy.tree.inspectFindingTitle}: ${finding.finding_id}`
                      }
                      className="group flex min-h-[26px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded border border-border bg-muted px-2 py-0.5 text-left text-foreground transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                    >
                      <span
                        aria-hidden
                        className={cn(
                          "size-1.5 shrink-0 rounded-full",
                          severityDotClass(finding.severity),
                        )}
                      />
                      <span className="shrink-0 font-mono text-[10px] leading-[14px] font-semibold text-foreground-secondary uppercase">
                        {getSeverityLabel(finding.severity, language)}
                      </span>
                      <span
                        title={
                          language === "zh" ? finding.title : localizedTitle
                        }
                        className="min-w-0 flex-1 truncate text-[11.5px] text-foreground"
                      >
                        {localizedTitle}
                      </span>
                      {localizedLoc ? (
                        <span
                          title={
                            language === "zh" &&
                            finding.location &&
                            localizedLoc !== finding.location
                              ? finding.location
                              : localizedLoc
                          }
                          className="max-w-[140px] shrink-0 truncate font-mono text-[10.5px] text-muted-foreground"
                        >
                          {localizedLoc}
                        </span>
                      ) : null}
                      <ChevronRight
                        className="size-3 shrink-0 text-muted-foreground group-hover:text-foreground"
                        aria-hidden
                      />
                    </button>
                  );
                })}
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 leading-snug text-muted-foreground">
                {step.module_file ? (
                  <span
                    title={step.detector}
                    className="font-mono text-[11px] text-foreground-secondary"
                  >
                    {step.module_file}
                  </span>
                ) : (
                  <span
                    title={step.detector}
                    className="text-[11px] text-foreground-secondary"
                  >
                    {labelText}
                  </span>
                )}
                {tierLabel ? (
                  <>
                    <span aria-hidden>·</span>
                    <span className="font-mono text-[10.5px] uppercase">
                      {tierLabel}
                    </span>
                  </>
                ) : null}
                <span aria-hidden>·</span>
                <span className="font-mono tabular-nums">
                  {formatCompactMs(step.duration_ms)}
                </span>
                {hasFindings ? (
                  <>
                    <span aria-hidden>·</span>
                    <span
                      className={cn(
                        "font-mono font-semibold tabular-nums",
                        effectiveFindingCount >= 3
                          ? "text-sev-high"
                          : "text-sev-medium",
                      )}
                    >
                      +{effectiveFindingCount} {copy.tree.findingsBadge}
                    </span>
                  </>
                ) : null}
                <span aria-hidden>·</span>
                <span
                  title={
                    language === "zh" &&
                    step.reason &&
                    localizedReason !== step.reason
                      ? step.reason
                      : undefined
                  }
                  className={cn(isFailed && "text-sev-high")}
                >
                  {localizedReason}
                </span>
              </div>
            )}
          </div>
        ) : null}
      </div>
    );
  };

  return (
    <section
      ref={rootRef}
      data-testid="screening-action-tree"
      aria-label={copy.tree.screeningPipelineTitle}
      aria-live={isRunning ? "polite" : undefined}
      onFocus={handleTreeFocusIn}
      onBlur={handleTreeFocusOut}
      className="w-full min-w-0 bg-background text-foreground @container"
    >
      <button
        type="button"
        onClick={() => setL0Open((v) => !v)}
        className="mb-0.5 inline-flex cursor-pointer items-center gap-1 rounded px-1 py-0.5 text-[12px] leading-[18px] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring tabular-nums"
      >
        <span>{topMutedText}</span>
        {l0Open ? (
          <ChevronDown className="size-3 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="size-3 shrink-0" aria-hidden />
        )}
      </button>

      <div className="flex w-full min-w-0 items-center gap-1">
        <button
          ref={summaryBtnRef}
          type="button"
          data-testid="l0-summary-toggle"
          aria-expanded={l0Open}
          onClick={() => setL0Open((v) => !v)}
          className="flex min-h-[27px] min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-md px-1 py-[3px] text-left text-[12.5px] leading-[18px] text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
        >
          {isRunning ? (
            <Loader2
              className="size-3.5 shrink-0 animate-spin text-foreground"
              aria-hidden
            />
          ) : (
            <Wrench
              className="size-3.5 shrink-0 text-foreground-secondary"
              aria-hidden
            />
          )}
          <span className="inline-flex min-w-0 items-center gap-1 overflow-hidden">
            <span className="truncate">{summaryText}</span>
            <span className="inline-flex shrink-0 text-muted-foreground">
              {l0Open ? (
                <ChevronDown className="size-3.5" aria-hidden />
              ) : (
                <ChevronRight className="size-3.5" aria-hidden />
              )}
            </span>
          </span>
        </button>

        {isRunning && onCancelScreen ? (
          <button
            ref={cancelBtnRef}
            type="button"
            onClick={onCancelScreen}
            className="inline-flex h-[24px] shrink-0 cursor-pointer items-center gap-1 rounded-md px-2 text-[11.5px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-sev-high focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Square className="size-2.5" aria-hidden />
            {copy.stream.cancel}
          </button>
        ) : null}
      </div>

      {l0Open ? (
        <div className="ml-2.5 mt-0.5 border-l border-border pl-3 flex flex-col gap-0.5">
          {isRunning ? (
            liveTailRows.length === 0 ? (
              <div className="flex h-[27px] items-center gap-1.5 px-1.5 text-[12px] text-muted-foreground">
                <Loader2
                  className="size-3.5 shrink-0 animate-spin text-foreground"
                  aria-hidden
                />
                <span className="truncate">
                  {localizedProgressMessage || copy.stream.startingPipeline}
                </span>
              </div>
            ) : (
              liveTailRows.map((step) => renderDetectorRow(step, "tail"))
            )
          ) : (
            visibleCategories.map((cat) => {
              const catSteps = byCategory[cat];
              const isCatOpen = Boolean(openCategories[cat]);
              const catFindings = catSteps.reduce((acc, step) => {
                const matched = findingsByDetector.get(step.detector)?.length ?? 0;
                return acc + Math.max(step.finding_count, matched);
              }, 0);

              const checkCountLabel =
                language === "zh"
                  ? `${catSteps.length} 项检测`
                  : `${catSteps.length} ${catSteps.length === 1 ? "check" : "checks"}`;

              return (
                <div key={cat} className="min-w-0">
                  <button
                    type="button"
                    data-testid={`cat-toggle-${cat}`}
                    aria-expanded={isCatOpen}
                    onClick={() => toggleCategory(cat)}
                    className="group flex h-[27px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    <CategoryIcon
                      category={cat}
                      className={cn(
                        "size-3.5 shrink-0",
                        catFindings > 0
                          ? "text-foreground-secondary"
                          : "text-muted-foreground",
                      )}
                    />

                    <span className="truncate text-[12.5px] leading-[18px] font-medium text-foreground">
                      {getCategoryLabel(cat, language)}
                    </span>

                    <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
                      {checkCountLabel}
                    </span>

                    {catFindings > 0 ? (
                      <span
                        className={cn(
                          "shrink-0 font-mono text-[11px] font-semibold tabular-nums",
                          catFindings >= 10
                            ? "text-sev-high"
                            : "text-sev-medium",
                        )}
                      >
                        {language === "zh"
                          ? `+${catFindings} ${copy.tree.findingsBadge}`
                          : `+${catFindings}`}
                      </span>
                    ) : (
                      <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
                        0
                      </span>
                    )}

                    <span className="ml-auto inline-flex shrink-0 text-muted-foreground group-hover:text-foreground">
                      {isCatOpen ? (
                        <ChevronDown className="size-3.5" aria-hidden />
                      ) : (
                        <ChevronRight className="size-3.5" aria-hidden />
                      )}
                    </span>
                  </button>

                  {isCatOpen ? (
                    <div className="ml-2.5 mt-0.5 mb-1 border-l border-border pl-3 flex flex-col gap-0.5">
                      {catSteps.map((step) => renderDetectorRow(step, cat))}
                    </div>
                  ) : null}
                </div>
              );
            })
          )}
        </div>
      ) : null}
    </section>
  );
}

export interface AgentActionTreeProps {
  mode: "deterministic_offline" | "llm_assisted";
  timeline: NormalizedAgentNode[];
  isLive: boolean;
  isRunning: boolean;
  isMostRecent: boolean;
  elapsedMs: number | null;
  language: UiLanguage;
  onSelectFindingId: (findingId: string) => void;
}

export function AgentActionTree({
  mode,
  timeline,
  isLive,
  isRunning,
  isMostRecent,
  elapsedMs,
  language,
  onSelectFindingId,
}: AgentActionTreeProps): React.JSX.Element | null {
  const copy = getUiCopy(language);
  const [openOverride, setOpenOverride] = useState<boolean | null>(null);
  const [expandedItems, setExpandedItems] = useState<Record<string, boolean>>(
    {},
  );
  const [expandedArgs, setExpandedArgs] = useState<Record<string, boolean>>({});

  // STRICT INVARIANT: Never include or render any reasoning node outside llm_assisted mode.
  const visibleTimeline = useMemo<NormalizedAgentNode[]>(() => {
    if (mode !== "llm_assisted") {
      return timeline.filter((node) => node.kind !== "reasoning");
    }
    return timeline.filter(
      (node) => node.kind !== "reasoning" || node.text.trim().length > 0,
    );
  }, [mode, timeline]);

  if (visibleTimeline.length === 0) {
    return null;
  }

  const isOpen = openOverride ?? (isLive || isMostRecent);
  const toggleGroup = (): void => {
    setOpenOverride((prev) => !(prev ?? (isLive || isMostRecent)));
  };

  let reasoningCount = 0;
  let toolCount = 0;
  let runningToolName: string | null = null;
  let isCurrentlyThinking = false;
  let toolDurationSum = 0;

  for (const node of visibleTimeline) {
    if (node.kind === "reasoning") {
      reasoningCount += 1;
      if (node.isStreaming) {
        isCurrentlyThinking = true;
      }
    } else {
      toolCount += 1;
      if (node.status === "running") {
        runningToolName = node.tool;
      }
      if (node.duration_ms !== undefined && node.duration_ms !== null) {
        toolDurationSum += node.duration_ms;
      }
    }
  }

  const effectiveElapsedMs =
    elapsedMs !== null && Number.isFinite(elapsedMs) && elapsedMs >= 0
      ? elapsedMs
      : toolDurationSum > 0
        ? toolDurationSum
        : null;

  const workedLabel = formatWorkedDuration(effectiveElapsedMs, language);

  const summaryText = formatAgentSummary(
    {
      reasoningCount,
      toolCount,
      runningTool: isRunning ? runningToolName : null,
      isThinking: isRunning && isCurrentlyThinking,
    },
    language,
  );

  const toggleItem = (key: string, defaultOpen: boolean): void => {
    setExpandedItems((prev) => ({
      ...prev,
      [key]: !(prev[key] ?? defaultOpen),
    }));
  };

  const toggleArgs = (key: string): void => {
    setExpandedArgs((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <section
      data-testid="tool-trace-group"
      aria-label={copy.tree.agentTimelineTitle}
      className="w-full min-w-0 bg-background text-foreground @container"
    >
      {workedLabel ? (
        <button
          type="button"
          onClick={toggleGroup}
          className="mb-0.5 inline-flex cursor-pointer items-center gap-1 rounded px-1 py-0.5 text-[12px] leading-[18px] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring tabular-nums"
        >
          <span>{workedLabel}</span>
          {isOpen ? (
            <ChevronDown className="size-3 shrink-0" aria-hidden />
          ) : (
            <ChevronRight className="size-3 shrink-0" aria-hidden />
          )}
        </button>
      ) : null}

      <button
        type="button"
        data-testid="tool-trace-toggle"
        aria-expanded={isOpen}
        onClick={toggleGroup}
        className="flex min-h-[27px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1 py-[3px] text-left text-[12.5px] leading-[18px] text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
      >
        {isRunning && (runningToolName || isCurrentlyThinking) ? (
          <Loader2
            className="size-3.5 shrink-0 animate-spin text-foreground"
            aria-hidden
          />
        ) : (
          <Wrench
            className="size-3.5 shrink-0 text-foreground-secondary"
            aria-hidden
          />
        )}
        <span className="inline-flex min-w-0 items-center gap-1 overflow-hidden">
          <span className="truncate">{summaryText}</span>
          <span className="inline-flex shrink-0 text-muted-foreground">
            {isOpen ? (
              <ChevronDown className="size-3.5" aria-hidden />
            ) : (
              <ChevronRight className="size-3.5" aria-hidden />
            )}
          </span>
        </span>
      </button>

      {isOpen ? (
        <div className="ml-2.5 mt-0.5 border-l border-border pl-3 flex flex-col gap-0.5">
          {visibleTimeline.map((node) => {
            if (node.kind === "reasoning") {
              const isNodeOpen = expandedItems[node.key] ?? node.isStreaming;
              return (
                <div
                  key={node.key}
                  data-testid="thinking-trace"
                  className="min-w-0"
                >
                  <button
                    type="button"
                    aria-expanded={isNodeOpen}
                    onClick={() => toggleItem(node.key, node.isStreaming)}
                    className="group flex h-[27px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    {node.isStreaming ? (
                      <Loader2
                        className="size-3.5 shrink-0 animate-spin text-foreground"
                        aria-hidden
                      />
                    ) : (
                      <Brain
                        className="size-3.5 shrink-0 text-foreground-secondary"
                        aria-hidden
                      />
                    )}

                    <span className="min-w-0 flex-1 truncate text-[12px] leading-[18px] text-muted-foreground group-hover:text-foreground">
                      {node.isStreaming
                        ? copy.tree.reasoningStreaming
                        : copy.tree.reasoningLabel}
                      {reasoningCount > 1
                        ? language === "zh"
                          ? ` · 第 ${node.round_index + 1} 轮`
                          : ` · ${copy.tree.roundLabel} ${node.round_index + 1}`
                        : ""}
                    </span>

                    {node.duration_ms !== undefined &&
                    node.duration_ms !== null ? (
                      <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
                        {formatCompactMs(node.duration_ms)}
                      </span>
                    ) : null}

                    <span className="inline-flex shrink-0 text-muted-foreground group-hover:text-foreground">
                      {isNodeOpen ? (
                        <ChevronDown className="size-3.5" aria-hidden />
                      ) : (
                        <ChevronRight className="size-3.5" aria-hidden />
                      )}
                    </span>
                  </button>

                  {isNodeOpen ? (
                    <div className="ml-2.5 mt-0.5 mb-1 max-h-[260px] overflow-y-auto border-l border-border pl-3 py-1 text-[11.5px] leading-relaxed break-words whitespace-pre-wrap text-muted-foreground">
                      {node.text}
                    </div>
                  ) : null}
                </div>
              );
            }

            const isNodeOpen = Boolean(expandedItems[node.key]);
            const isArgsOpen = Boolean(expandedArgs[node.key]);
            const rawActionLabel = getToolActionLabel(
              node.tool,
              node.arguments,
              language,
            );
            const localizedTarget =
              node.tool === "list_findings" && rawActionLabel.target
                ? rawActionLabel.target
                    .split(" · ")
                    .map((part) => {
                      const key = part.trim().toLowerCase();
                      return EVIDENCE_KIND_KEYS.has(key)
                        ? localizeEvidenceKind(key, language)
                        : part;
                    })
                    .join(" · ")
                : rawActionLabel.target;
            const actionLabel = {
              verb: rawActionLabel.verb,
              target: localizedTarget,
            };
            const localizedSummary = node.summary
              ? localizeToolSummary(node.summary, language)
              : "";
            const argKeys = Object.keys(node.arguments);
            const matchedCount = node.referenced_finding_ids.length;

            return (
              <div
                key={node.key}
                data-testid="tool-trace-item"
                className="min-w-0"
              >
                <button
                  type="button"
                  aria-expanded={isNodeOpen}
                  onClick={() => toggleItem(node.key, false)}
                  className="group flex h-[27px] w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                >
                  <ToolMicroIcon tool={node.tool} status={node.status} />

                  <span className="flex min-w-0 flex-1 items-baseline gap-1.5 overflow-hidden">
                    <span
                      className={cn(
                        "shrink-0 text-[12px] leading-[18px] text-foreground",
                        node.status === "running" && "font-medium",
                      )}
                    >
                      {actionLabel.verb}
                    </span>
                    {actionLabel.target ? (
                      <span
                        title={actionLabel.target}
                        className="min-w-0 truncate font-mono text-[11px] text-muted-foreground"
                      >
                        {actionLabel.target}
                      </span>
                    ) : null}
                  </span>

                  {matchedCount > 0 ? (
                    <span className="shrink-0 font-mono text-[11px] font-semibold tabular-nums text-verdict-clean">
                      +{matchedCount}
                    </span>
                  ) : null}

                  <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
                    {node.status === "running"
                      ? copy.tree.statusRunning
                      : node.status === "error"
                        ? copy.tree.statusError
                        : node.duration_ms !== undefined &&
                            node.duration_ms !== null
                          ? formatCompactMs(node.duration_ms)
                          : ""}
                  </span>

                  <span className="inline-flex shrink-0 text-muted-foreground group-hover:text-foreground">
                    {isNodeOpen ? (
                      <ChevronDown className="size-3.5" aria-hidden />
                    ) : (
                      <ChevronRight className="size-3.5" aria-hidden />
                    )}
                  </span>
                </button>

                {isNodeOpen ? (
                  <div className="ml-2.5 mt-0.5 mb-1 border-l border-border pl-3 py-1 flex flex-col gap-1.5 text-[11.5px]">
                    {localizedSummary ? (
                      <div
                        title={
                          language === "zh" &&
                          node.summary &&
                          localizedSummary !== node.summary
                            ? node.summary
                            : undefined
                        }
                        className="leading-snug break-words text-foreground-secondary"
                      >
                        {localizedSummary}
                      </div>
                    ) : null}

                    {matchedCount > 0 ? (
                      <div className="flex flex-wrap items-center gap-1">
                        {node.referenced_finding_ids.map((fid) => (
                          <button
                            key={fid}
                            type="button"
                            data-testid="finding-ref-chip"
                            onClick={() => onSelectFindingId(fid)}
                            title={
                              language === "zh"
                                ? `${copy.tree.inspectFindingTitle}：${fid}`
                                : `${copy.tree.inspectFindingTitle}: ${fid}`
                            }
                            className="inline-flex cursor-pointer items-center gap-1 rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] leading-[15px] font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                          >
                            <FileSearch
                              className="size-2.5 shrink-0 text-foreground-secondary"
                              aria-hidden
                            />
                            <span>
                              {fid.length > 22 ? `${fid.slice(0, 20)}…` : fid}
                            </span>
                          </button>
                        ))}
                      </div>
                    ) : null}

                    {argKeys.length > 0 ? (
                      <div className="min-w-0">
                        <button
                          type="button"
                          aria-expanded={isArgsOpen}
                          onClick={() => toggleArgs(node.key)}
                          className="inline-flex cursor-pointer items-center gap-1 rounded px-1 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                        >
                          {isArgsOpen ? (
                            <ChevronDown className="size-3" aria-hidden />
                          ) : (
                            <ChevronRight className="size-3" aria-hidden />
                          )}
                          <span>
                            {copy.tree.argumentsLabel} ({argKeys.length})
                          </span>
                        </button>

                        {isArgsOpen ? (
                          <pre className="mt-1 m-0 overflow-x-auto rounded border border-border bg-muted px-2.5 py-1.5 font-mono text-[11px] leading-relaxed break-words whitespace-pre-wrap text-foreground-secondary">
                            {stringifyJson(node.arguments)}
                          </pre>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}
