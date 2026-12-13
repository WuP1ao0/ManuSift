import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileSearch,
  FileText,
  FolderOpen,
  Image,
  Loader2,
  ShieldCheck,
  Sparkles,
  Square,
  Table2,
  Terminal,
} from "lucide-react";
import {
  AgentActionTree,
  ScreeningActionTree,
} from "@/components/ActionTraceTree";
import type { NormalizedAgentNode } from "@/components/ActionTraceTree";
import { EnrichmentActionsBar } from "@/components/EnrichmentActionsBar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import type { ManuSiftApiClient } from "@/lib/api";
import {
  formatCompactMs,
  getDetectorLabel,
  getSeverityLabel,
  getToolActionLabel,
  getUiCopy,
  getVerdictLabel,
} from "@/lib/i18n";
import {
  localizeCoverageReason,
  localizeIssueTitle,
  localizeModality,
  localizeOfflineAnswer,
} from "@/lib/forensicTranslate";
import type {
  AgentTimelineItem,
  AgentToolCallTrace,
  AgentTurnRecord,
  AggregatedIssue,
  DocumentOverview,
  JobProgressEvent,
  LiveAgentTurn,
  LiveScreeningStep,
  LiveToolCallStep,
  ScreenResult,
  Severity,
  UiLanguage,
  Verdict,
} from "@/lib/types";
import { cn } from "@/lib/utils";

export interface InvestigationStreamProps {
  isRunning: boolean;
  progressEvent: JobProgressEvent | null;
  activeResult: ScreenResult | null;
  overview: DocumentOverview | null;
  loadingJobResult: boolean;
  turns: AgentTurnRecord[];
  liveTurn: LiveAgentTurn | null;
  autoScreenOnDrop: boolean;
  onCancelScreen: () => void;
  onPickPdf: () => void;
  onSelectIssue: (issue: AggregatedIssue) => void;
  onSelectFindingId: (findingId: string) => void;
  onRunQuickPrompt: (prompt: string) => void;
  onCancelTurn: () => void;
  language?: UiLanguage;
  screeningSteps?: LiveScreeningStep[];
  screeningElapsedMs?: number | null;
  api?: ManuSiftApiClient | null;
  onJumpToPage?: (page: number) => void;
  onRefreshActiveJob?: () => void;
}

const SEVERITY_ORDER: Record<Severity, number> = {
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

function verdictDotClass(verdict: Verdict): string {
  switch (verdict) {
    case "flagged":
      return "bg-verdict-flagged";
    case "suspect":
      return "bg-verdict-suspect";
    case "clean":
      return "bg-verdict-clean";
  }
}

function sortIssues(issues: AggregatedIssue[]): AggregatedIssue[] {
  return [...issues].sort((a, b) => {
    const sevDiff = SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity];
    if (sevDiff !== 0) {
      return sevDiff;
    }
    return b.member_count - a.member_count;
  });
}

function dedupeStrings(items: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    if (item && !seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function isWordChar(ch: string | undefined): boolean {
  if (!ch) {
    return false;
  }
  return /[A-Za-z0-9_]/.test(ch);
}

function renderInlineMarkdown(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let plainStart = 0;
  let tokenIdx = 0;

  const flushPlain = (end: number): void => {
    if (end > plainStart) {
      nodes.push(text.slice(plainStart, end));
    }
  };

  while (cursor < text.length) {
    const ch = text[cursor];

    if (ch === "`") {
      const close = text.indexOf("`", cursor + 1);
      if (close > cursor + 1) {
        flushPlain(cursor);
        nodes.push(
          <code
            key={`${keyPrefix}-c-${tokenIdx++}`}
            className="rounded border border-border bg-muted px-1.5 py-px font-mono text-[0.88em] text-foreground"
          >
            {text.slice(cursor + 1, close)}
          </code>,
        );
        cursor = close + 1;
        plainStart = cursor;
        continue;
      }
    }

    if (ch === "*" && text[cursor + 1] === "*") {
      const close = text.indexOf("**", cursor + 2);
      if (close > cursor + 2) {
        flushPlain(cursor);
        nodes.push(
          <strong
            key={`${keyPrefix}-b-${tokenIdx++}`}
            className="font-semibold text-foreground"
          >
            {renderInlineMarkdown(
              text.slice(cursor + 2, close),
              `${keyPrefix}-b${tokenIdx}`,
            )}
          </strong>,
        );
        cursor = close + 2;
        plainStart = cursor;
        continue;
      }
    }

    if (ch === "_" && !isWordChar(text[cursor - 1])) {
      let close = text.indexOf("_", cursor + 1);
      while (close !== -1 && isWordChar(text[close + 1])) {
        close = text.indexOf("_", close + 1);
      }
      if (close > cursor + 1) {
        flushPlain(cursor);
        nodes.push(
          <em
            key={`${keyPrefix}-i-${tokenIdx++}`}
            className="text-foreground-secondary italic"
          >
            {renderInlineMarkdown(
              text.slice(cursor + 1, close),
              `${keyPrefix}-i${tokenIdx}`,
            )}
          </em>,
        );
        cursor = close + 1;
        plainStart = cursor;
        continue;
      }
    }

    cursor += 1;
  }

  flushPlain(text.length);
  return nodes;
}

function SafeMarkdown({ content }: { content: string }): React.JSX.Element {
  const blocks = useMemo(() => {
    const lines = content.replace(/\r\n/g, "\n").split("\n");
    const elements: ReactNode[] = [];
    let i = 0;
    let blockIdx = 0;

    while (i < lines.length) {
      const raw = lines[i];
      const trimmed = raw.trim();

      if (!trimmed) {
        i += 1;
        continue;
      }

      const headingMatch = /^(#{1,3})\s+(.*)$/.exec(trimmed);
      if (headingMatch) {
        const level = headingMatch[1].length;
        const headingText = headingMatch[2];
        const sizeClass =
          level === 1
            ? "text-[15.5px]"
            : level === 2
              ? "text-[14.5px]"
              : "text-[13.5px]";
        elements.push(
          <h4
            key={`h-${blockIdx++}`}
            className={cn(
              "leading-snug font-semibold text-foreground",
              sizeClass,
              elements.length === 0 ? "mb-1.5" : "mt-3 mb-1.5",
            )}
          >
            {renderInlineMarkdown(headingText, `h-${blockIdx}`)}
          </h4>,
        );
        i += 1;
        continue;
      }

      if (/^[-*]\s+/.test(trimmed)) {
        const items: string[] = [];
        while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
          items.push(lines[i].trim().replace(/^[-*]\s+/, ""));
          i += 1;
        }
        const listKey = `ul-${blockIdx++}`;
        elements.push(
          <ul
            key={listKey}
            className="my-1.5 flex list-disc flex-col gap-1 pl-5"
          >
            {items.map((item, idx) => (
              <li key={`${listKey}-${idx}`} className="leading-relaxed">
                {renderInlineMarkdown(item, `${listKey}-${idx}`)}
              </li>
            ))}
          </ul>,
        );
        continue;
      }

      if (/^\d+\.\s+/.test(trimmed)) {
        const items: string[] = [];
        while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
          items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
          i += 1;
        }
        const listKey = `ol-${blockIdx++}`;
        elements.push(
          <ol
            key={listKey}
            className="my-1.5 flex list-decimal flex-col gap-1 pl-5"
          >
            {items.map((item, idx) => (
              <li key={`${listKey}-${idx}`} className="leading-relaxed">
                {renderInlineMarkdown(item, `${listKey}-${idx}`)}
              </li>
            ))}
          </ol>,
        );
        continue;
      }

      const paraLines: string[] = [];
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !/^(#{1,3})\s+/.test(lines[i].trim()) &&
        !/^[-*]\s+/.test(lines[i].trim()) &&
        !/^\d+\.\s+/.test(lines[i].trim())
      ) {
        paraLines.push(lines[i]);
        i += 1;
      }
      const paraKey = `p-${blockIdx++}`;
      elements.push(
        <p
          key={paraKey}
          className={cn(
            "leading-relaxed whitespace-pre-wrap",
            elements.length === 0 ? "mb-2" : "my-1.5",
          )}
        >
          {renderInlineMarkdown(paraLines.join("\n"), paraKey)}
        </p>,
      );
    }

    return elements;
  }, [content]);

  return <div className="text-[13.5px] text-foreground">{blocks}</div>;
}

interface DisplayTurn {
  turn_id: string;
  question: string;
  issue_id: string | null;
  mode: "deterministic_offline" | "llm_assisted";
  timeline: NormalizedAgentNode[];
  elapsedMs: number | null;
  answer: string;
  referenced_finding_ids: string[];
  status: "running" | "done" | "failed" | "cancelled";
  error?: string | null;
  isLive: boolean;
}

function buildRecordTimeline(record: AgentTurnRecord): NormalizedAgentNode[] {
  const allowReasoning = record.mode === "llm_assisted";
  const persisted: AgentTimelineItem[] = record.timeline ?? [];

  if (persisted.length > 0) {
    const sorted = [...persisted].sort((a, b) => a.seq - b.seq);
    const out: NormalizedAgentNode[] = [];
    for (let idx = 0; idx < sorted.length; idx += 1) {
      const item = sorted[idx];
      if (item.kind === "reasoning") {
        const text = item.text ?? "";
        if (allowReasoning && text.trim().length > 0) {
          out.push({
            kind: "reasoning",
            key: `${record.turn_id}-r-${item.seq}-${idx}`,
            round_index: item.round_index ?? 0,
            text,
            isStreaming: false,
            duration_ms: item.duration_ms ?? null,
          });
        }
      } else if (item.kind === "tool_call") {
        const callId = item.call_id || `${record.turn_id}-tc-${item.seq}-${idx}`;
        out.push({
          kind: "tool_call",
          key: `${record.turn_id}-tc-${item.seq}-${idx}`,
          round_index: item.round_index ?? 0,
          call_id: callId,
          tool: item.tool ?? "",
          arguments: item.arguments ?? {},
          status: "done",
          duration_ms: item.duration_ms ?? null,
          summary: item.summary ?? null,
          referenced_finding_ids: dedupeStrings(
            item.referenced_finding_ids ?? [],
          ),
        });
      }
    }
    return out;
  }

  // Fallback chronological synthesis when persisted timeline is absent.
  const out: NormalizedAgentNode[] = [];
  const thinkingText = record.thinking_text ?? "";
  if (allowReasoning && thinkingText.trim().length > 0) {
    out.push({
      kind: "reasoning",
      key: `${record.turn_id}-r-0`,
      round_index: 0,
      text: thinkingText,
      isStreaming: false,
      duration_ms: null,
    });
  }

  const traces: AgentToolCallTrace[] = record.tool_calls ?? [];
  for (let idx = 0; idx < traces.length; idx += 1) {
    const tc = traces[idx];
    out.push({
      kind: "tool_call",
      key: `${record.turn_id}-tc-${idx}`,
      round_index: 0,
      call_id: `${record.turn_id}-tc-${idx}`,
      tool: tc.tool,
      arguments: tc.arguments ?? {},
      status: "done",
      duration_ms: tc.duration_ms,
      summary: tc.summary,
      referenced_finding_ids: [],
    });
  }
  return out;
}

function computeRecordElapsedMs(
  record: AgentTurnRecord,
  timeline: NormalizedAgentNode[],
): number | null {
  if (
    record.finished_at !== null &&
    record.finished_at !== undefined &&
    Number.isFinite(record.finished_at) &&
    Number.isFinite(record.created_at) &&
    record.finished_at >= record.created_at
  ) {
    const diff = record.finished_at - record.created_at;
    return record.created_at > 1e12 ? Math.round(diff) : Math.round(diff * 1000);
  }
  const sum = timeline.reduce(
    (acc, node) => acc + (node.kind === "tool_call" ? (node.duration_ms ?? 0) : 0),
    0,
  );
  return sum > 0 ? sum : null;
}

function fromRecord(record: AgentTurnRecord): DisplayTurn {
  const timeline = buildRecordTimeline(record);
  return {
    turn_id: record.turn_id,
    question: record.question,
    issue_id: record.issue_id ?? null,
    mode: record.mode,
    timeline,
    elapsedMs: computeRecordElapsedMs(record, timeline),
    answer: record.answer ?? "",
    referenced_finding_ids: dedupeStrings(record.referenced_finding_ids ?? []),
    status: record.status,
    error: null,
    isLive: false,
  };
}

function buildLiveTimeline(live: LiveAgentTurn): NormalizedAgentNode[] {
  const allowReasoning = live.mode === "llm_assisted";

  if (live.timeline && live.timeline.length > 0) {
    const out: NormalizedAgentNode[] = [];
    for (const node of live.timeline) {
      if (node.kind === "reasoning") {
        if (allowReasoning && node.text.trim().length > 0) {
          const durationMs =
            node.started_at !== null && node.finished_at !== null
              ? Math.max(0, node.finished_at - node.started_at)
              : null;
          out.push({
            kind: "reasoning",
            key: node.key,
            round_index: node.round_index,
            text: node.text,
            isStreaming: node.isStreaming && live.status === "running",
            duration_ms: durationMs,
          });
        }
      } else {
        out.push({
          kind: "tool_call",
          key: node.key,
          round_index: node.round_index,
          call_id: node.call_id,
          tool: node.tool,
          arguments: node.arguments ?? {},
          status: node.status,
          duration_ms: node.duration_ms ?? null,
          summary: node.summary ?? null,
          referenced_finding_ids: dedupeStrings(
            node.referenced_finding_ids ?? [],
          ),
        });
      }
    }
    return out;
  }

  // Fallback chronological synthesis when live.timeline is absent.
  const out: NormalizedAgentNode[] = [];
  const thinkingText = live.thinking_text ?? "";
  if (allowReasoning && thinkingText.trim().length > 0) {
    const durationMs =
      live.thinking_started_at !== null && live.thinking_finished_at !== null
        ? Math.max(0, live.thinking_finished_at - live.thinking_started_at)
        : null;
    out.push({
      kind: "reasoning",
      key: `${live.turn_id}-r-0`,
      round_index: 0,
      text: thinkingText,
      isStreaming:
        live.status === "running" && live.thinking_finished_at === null,
      duration_ms: durationMs,
    });
  }

  for (const tc of live.tool_calls as LiveToolCallStep[]) {
    out.push({
      kind: "tool_call",
      key: tc.call_id,
      round_index: 0,
      call_id: tc.call_id,
      tool: tc.tool,
      arguments: tc.arguments ?? {},
      status: tc.status,
      duration_ms: tc.duration_ms ?? null,
      summary: tc.summary ?? null,
      referenced_finding_ids: dedupeStrings(tc.referenced_finding_ids ?? []),
    });
  }

  return out;
}

function fromLive(live: LiveAgentTurn): DisplayTurn {
  const timeline = buildLiveTimeline(live);
  const sumMs = timeline.reduce((acc, node) => {
    if (node.duration_ms !== undefined && node.duration_ms !== null) {
      return acc + node.duration_ms;
    }
    return acc;
  }, 0);

  return {
    turn_id: live.turn_id,
    question: live.question,
    issue_id: live.issue_id,
    mode: live.mode,
    timeline,
    elapsedMs: sumMs > 0 ? sumMs : null,
    answer: live.answer ?? "",
    referenced_finding_ids: dedupeStrings(live.referenced_finding_ids ?? []),
    status: live.status,
    error: live.error ?? null,
    isLive: true,
  };
}

function localizePresetQuestion(
  question: string,
  lang: UiLanguage,
): string {
  const trimmed = question.trim();
  if (!trimmed) {
    return question;
  }
  const zhPrompts = getUiCopy("zh").stream.quickPrompts;
  const enPrompts = getUiCopy("en").stream.quickPrompts;
  const zhIdx = zhPrompts.indexOf(trimmed);
  if (zhIdx !== -1) {
    return lang === "zh" ? zhPrompts[zhIdx] : (enPrompts[zhIdx] ?? question);
  }
  const enIdx = enPrompts.indexOf(trimmed);
  if (enIdx !== -1) {
    return lang === "en" ? enPrompts[enIdx] : (zhPrompts[enIdx] ?? question);
  }
  return question;
}

function AgentTurnView({
  turn,
  isMostRecent,
  language,
  onSelectFindingId,
  onCancelTurn,
}: {
  turn: DisplayTurn;
  isMostRecent: boolean;
  language: UiLanguage;
  onSelectFindingId: (findingId: string) => void;
  onCancelTurn: () => void;
}): React.JSX.Element {
  const copy = getUiCopy(language);
  const activeToolNode = turn.timeline.find(
    (node) => node.kind === "tool_call" && node.status === "running",
  );
  const activeToolLabel =
    activeToolNode && activeToolNode.kind === "tool_call"
      ? getToolActionLabel(
          activeToolNode.tool,
          activeToolNode.arguments,
          language,
        )
      : null;

  return (
    <article data-testid="agent-turn" className="flex flex-col gap-2.5">
      <div className="flex flex-col items-end gap-1">
        {turn.issue_id ? (
          <Badge
            variant="secondary"
            className="border-border bg-muted font-mono text-[10.5px] font-medium text-foreground normal-case"
          >
            {language === "zh"
              ? `${copy.composer.scopedPrefix}${turn.issue_id}`
              : `${copy.composer.scopedPrefix} ${turn.issue_id}`}
          </Badge>
        ) : null}
        <div className="max-w-[85%] rounded-2xl rounded-br-sm border border-border bg-muted px-3.5 py-2 text-[13px] leading-relaxed break-words whitespace-pre-wrap text-foreground">
          {localizePresetQuestion(turn.question, language)}
        </div>
      </div>

      <div className="flex flex-col gap-2">
        {turn.timeline.length > 0 ? (
          <AgentActionTree
            mode={turn.mode}
            timeline={turn.timeline}
            isLive={turn.isLive}
            isRunning={turn.isLive && turn.status === "running"}
            isMostRecent={isMostRecent}
            elapsedMs={turn.elapsedMs}
            language={language}
            onSelectFindingId={onSelectFindingId}
          />
        ) : null}

        <div data-testid="turn-answer" className="px-0.5 pt-0.5">
          {turn.answer.trim().length > 0 ? (
            <SafeMarkdown
              content={localizeOfflineAnswer(turn.answer, turn.mode, language)}
            />
          ) : turn.isLive && turn.status === "running" ? (
            <div className="inline-flex items-center gap-2 py-1 text-[12.5px] text-muted-foreground">
              <Loader2
                className="size-3.5 animate-spin text-foreground"
                aria-hidden
              />
              <span>
                {activeToolLabel
                  ? `${activeToolLabel.verb}…`
                  : copy.stream.investigatingFallback}
              </span>
            </div>
          ) : null}

          {turn.error || turn.status === "failed" ? (
            <div
              role="alert"
              className="mt-1.5 flex items-start gap-2 rounded-md border border-border bg-muted px-2.5 py-2 text-[12px] text-sev-high"
            >
              <AlertCircle
                className="mt-0.5 size-3.5 shrink-0"
                aria-hidden
              />
              <span className="font-mono break-words">
                {turn.error || copy.stream.turnFailed}
              </span>
            </div>
          ) : null}

          {turn.status === "cancelled" ? (
            <p className="mt-1.5 text-xs text-muted-foreground italic">
              {copy.stream.turnCancelled}
            </p>
          ) : null}

          {turn.referenced_finding_ids.length > 0 ? (
            <div
              aria-label={copy.stream.evidenceLabel}
              className="mt-2 flex flex-wrap items-center gap-1.5"
            >
              <span className="text-[10.5px] font-semibold tracking-[0.04em] text-muted-foreground uppercase">
                {copy.stream.evidenceLabel}
                {language === "zh" ? "：" : ":"}
              </span>
              {turn.referenced_finding_ids.map((fid) => (
                <Badge
                  key={fid}
                  variant="secondary"
                  asChild
                  className="cursor-pointer border-border bg-muted px-2 py-0.5 font-mono text-[11px] font-medium text-foreground normal-case transition-colors hover:bg-accent"
                >
                  <button
                    type="button"
                    data-testid="finding-ref-chip"
                    onClick={() => onSelectFindingId(fid)}
                    title={
                      language === "zh"
                        ? `${copy.tree.inspectFindingTitle}：${fid}`
                        : `${copy.tree.inspectFindingTitle}: ${fid}`
                    }
                  >
                    <FileSearch
                      className="size-3 text-foreground-secondary"
                      aria-hidden
                    />
                    {fid.length > 24 ? `${fid.slice(0, 22)}…` : fid}
                  </button>
                </Badge>
              ))}
            </div>
          ) : null}
        </div>

        <div className="flex items-center justify-between gap-2 pt-0.5">
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
            {turn.mode === "llm_assisted" ? (
              <>
                <Sparkles className="size-3" aria-hidden />
                {copy.stream.llmModeFooter}
              </>
            ) : (
              <>
                <Terminal className="size-3" aria-hidden />
                {copy.stream.offlineModeFooter}
              </>
            )}
          </span>

          {turn.isLive && turn.status === "running" ? (
            <Button
              type="button"
              variant="destructive"
              size="xs"
              onClick={onCancelTurn}
            >
              <Square className="size-2.5" aria-hidden />
              {copy.stream.stop}
            </Button>
          ) : null}
        </div>
      </div>
    </article>
  );
}

export function InvestigationStream({
  isRunning,
  progressEvent,
  activeResult,
  overview,
  loadingJobResult,
  turns,
  liveTurn,
  autoScreenOnDrop,
  onCancelScreen,
  onPickPdf,
  onSelectIssue,
  onSelectFindingId,
  onRunQuickPrompt,
  onCancelTurn,
  language = "en",
  screeningSteps = [],
  screeningElapsedMs = null,
  api = null,
  onJumpToPage,
  onRefreshActiveJob,
}: InvestigationStreamProps): React.JSX.Element {
  const copy = getUiCopy(language);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const prevTurnCountRef = useRef(0);
  const prevLiveTurnIdRef = useRef<string | null>(null);

  const [issuesExpanded, setIssuesExpanded] = useState(true);
  const [showAllIssues, setShowAllIssues] = useState(false);
  const [coverageExpanded, setCoverageExpanded] = useState(() =>
    Boolean(activeResult?.evidence_coverage?.clearance_withheld),
  );

  useEffect(() => {
    setIssuesExpanded(true);
    setShowAllIssues(false);
  }, [activeResult?.job_id]);

  useEffect(() => {
    setCoverageExpanded(
      Boolean(activeResult?.evidence_coverage?.clearance_withheld),
    );
  }, [
    activeResult?.job_id,
    activeResult?.evidence_coverage?.clearance_withheld,
  ]);

  const sortedIssues = useMemo(
    () => (activeResult ? sortIssues(activeResult.issues) : []),
    [activeResult],
  );

  // Historical case restoration: hydrate screening steps from activeResult.steps when idle and live steps are empty.
  const effectiveScreeningSteps = useMemo<LiveScreeningStep[]>(() => {
    if (screeningSteps.length > 0) {
      return screeningSteps;
    }
    if (!isRunning && activeResult?.steps && activeResult.steps.length > 0) {
      return activeResult.steps.map((step, index) => ({
        detector: step.detector,
        module_file: step.module_file ?? "",
        category: step.category ?? "other",
        tier: step.tier ?? "",
        status: step.status,
        duration_ms: step.duration_ms ?? 0,
        finding_count: step.finding_count ?? 0,
        reason: step.reason ?? "",
        order: index,
      }));
    }
    return [];
  }, [isRunning, screeningSteps, activeResult?.steps]);

  const effectiveScreeningElapsedMs = useMemo<number | null>(() => {
    if (
      screeningElapsedMs !== null &&
      screeningElapsedMs !== undefined &&
      Number.isFinite(screeningElapsedMs)
    ) {
      return screeningElapsedMs;
    }
    if (!isRunning && activeResult && Number.isFinite(activeResult.total_ms)) {
      return activeResult.total_ms;
    }
    if (effectiveScreeningSteps.length > 0) {
      return effectiveScreeningSteps.reduce(
        (sum, step) => sum + (step.duration_ms || 0),
        0,
      );
    }
    return null;
  }, [isRunning, screeningElapsedMs, activeResult, effectiveScreeningSteps]);

  const displayTurns = useMemo(() => {
    const list: DisplayTurn[] = turns.map(fromRecord);
    const seenIds = new Set(list.map((t) => t.turn_id));
    if (liveTurn && !seenIds.has(liveTurn.turn_id)) {
      list.push(fromLive(liveTurn));
    }
    return list;
  }, [turns, liveTurn]);

  const handleScroll = (): void => {
    const el = scrollRef.current;
    if (!el) {
      return;
    }
    const distanceFromBottom =
      el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = distanceFromBottom < 96;
  };

  const liveStreamSignature = liveTurn
    ? `${liveTurn.turn_id}:${liveTurn.status}:${liveTurn.thinking_text.length}:${liveTurn.tool_calls.length}:${liveTurn.timeline?.length ?? 0}:${liveTurn.tool_calls.map((c) => c.status).join(",")}:${liveTurn.answer.length}`
    : "";

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) {
      return;
    }
    const isNewTurn =
      turns.length > prevTurnCountRef.current ||
      (liveTurn !== null && liveTurn.turn_id !== prevLiveTurnIdRef.current);

    prevTurnCountRef.current = turns.length;
    prevLiveTurnIdRef.current = liveTurn?.turn_id ?? null;

    if (isNewTurn) {
      stickToBottomRef.current = true;
    }
    if (stickToBottomRef.current && (isNewTurn || liveTurn !== null)) {
      el.scrollTo({
        top: el.scrollHeight,
        behavior: "smooth",
      });
    }
  }, [turns.length, liveTurn, liveStreamSignature]);

  const showScreeningTree = isRunning || effectiveScreeningSteps.length > 0;

  const isEmptyWelcome =
    !isRunning &&
    !activeResult &&
    !loadingJobResult &&
    effectiveScreeningSteps.length === 0 &&
    displayTurns.length === 0;

  const isAskingLive = liveTurn?.status === "running";

  const detectorErrors = activeResult?.detector_errors
    ? Object.entries(activeResult.detector_errors)
    : [];

  const capabilityChips = [
    { label: copy.stream.capabilityImage, icon: Image },
    { label: copy.stream.capabilityStat, icon: FileSearch },
    { label: copy.stream.capabilityTable, icon: Table2 },
  ];

  return (
    <div
      ref={scrollRef}
      onScroll={handleScroll}
      role="region"
      aria-label={copy.stream.ariaLabel}
      className="min-h-0 flex-1 overflow-y-auto bg-background"
    >
      {isEmptyWelcome ? (
        <div className="flex min-h-full items-center justify-center px-5 py-6">
          <section className="flex w-full max-w-[600px] flex-col items-center gap-4 text-center">
            <div className="flex size-11 items-center justify-center rounded-xl border border-border bg-muted text-foreground">
              <ShieldCheck className="size-5.5" aria-hidden />
            </div>

            <div className="flex flex-col items-center gap-1.5">
              <h1 className="font-serif text-[25px] leading-tight font-semibold tracking-[-0.015em] text-foreground">
                {copy.stream.welcomeTitle}
              </h1>
              <p className="max-w-[480px] text-[13.5px] leading-relaxed text-muted-foreground">
                {copy.stream.welcomeSubtitle}
              </p>
            </div>

            <div className="flex flex-wrap items-center justify-center gap-2.5">
              <Button
                type="button"
                size="default"
                onClick={onPickPdf}
                className="h-9 bg-primary px-4 text-[13px] text-primary-foreground shadow-none"
              >
                <FolderOpen className="size-4" aria-hidden />
                {copy.stream.choosePdf}
              </Button>

              <Badge
                variant="secondary"
                className="border-border bg-muted px-2.5 py-1 text-[11.5px] font-medium tracking-normal text-foreground normal-case"
              >
                <span
                  aria-hidden
                  className={cn(
                    "size-1.5 rounded-full",
                    autoScreenOnDrop
                      ? "bg-verdict-clean"
                      : "bg-disabled-foreground",
                  )}
                />
                {autoScreenOnDrop
                  ? copy.stream.autoDropOn
                  : copy.stream.autoDropOff}
              </Badge>
            </div>

            <div className="mt-1 flex flex-wrap justify-center gap-2">
              {capabilityChips.map(({ label, icon: Icon }) => (
                <span
                  key={label}
                  className="inline-flex items-center gap-1.5 rounded-full border border-border bg-background px-2.5 py-1 text-[11.5px] font-medium text-foreground-secondary"
                >
                  <Icon
                    className="size-3.5 text-foreground-secondary"
                    aria-hidden
                  />
                  {label}
                </span>
              ))}
            </div>
          </section>
        </div>
      ) : (
        <div className="mx-auto flex max-w-[780px] flex-col gap-4 px-5 py-5">
          {showScreeningTree ? (
            <ScreeningActionTree
              steps={effectiveScreeningSteps}
              isRunning={isRunning}
              elapsedMs={effectiveScreeningElapsedMs}
              progressEvent={progressEvent}
              findings={isRunning ? [] : (activeResult?.findings ?? [])}
              language={language}
              caseKey={
                isRunning
                  ? (progressEvent?.job_id ?? "running")
                  : (activeResult?.job_id ?? null)
              }
              onCancelScreen={onCancelScreen}
              onSelectFindingId={onSelectFindingId}
            />
          ) : null}

          {!isRunning && loadingJobResult && !activeResult ? (
            <Card className="flex-row items-center gap-2.5 border border-border bg-background p-3.5 text-[13px] text-muted-foreground shadow-none">
              <Loader2
                className="size-4 shrink-0 animate-spin text-foreground"
                aria-hidden
              />
              <span>{copy.stream.loadingResults}</span>
            </Card>
          ) : null}

          {activeResult && !isRunning ? (
            <Card
              data-testid="screening-summary-card"
              className="gap-3 border border-border bg-background p-3.5 shadow-none"
            >
              {(() => {
                const coverage = activeResult.evidence_coverage ?? null;
                const isClearanceWithheld =
                  activeResult.verdict === "clean" &&
                  Boolean(coverage?.clearance_withheld);
                const verdictLabel = isClearanceWithheld
                  ? coverage?.sufficiency_status === "partial_coverage"
                    ? copy.coverage.partialWithheld
                    : copy.coverage.insufficientWithheld
                  : getVerdictLabel(activeResult.verdict, language);
                const verdictDot = isClearanceWithheld
                  ? "bg-sev-medium"
                  : verdictDotClass(activeResult.verdict);
                const abstentionReasons = coverage?.abstention_reasons ?? [];
                const unverifiableReasons =
                  coverage?.unverifiable_reasons ?? [];
                const checkedModalities = coverage?.checked_modalities ?? [];
                const missingModalities = coverage?.missing_modalities ?? [];
                const showCoverageNotice = Boolean(
                  coverage &&
                    (coverage.clearance_withheld ||
                      coverage.abstention_recommended ||
                      unverifiableReasons.length > 0 ||
                      missingModalities.length > 0),
                );
                const coverageHeading = coverage?.clearance_withheld
                  ? copy.coverage.withheldNoticeTitle
                  : coverage?.sufficiency_status === "partial_coverage"
                    ? copy.coverage.partialWithheld
                    : coverage?.sufficiency_status === "insufficient_evidence"
                      ? copy.coverage.insufficientWithheld
                      : copy.coverage.sufficient;
                const filename =
                  overview?.source_filename ||
                  `${copy.drawer.screenedDocumentFallback} ${activeResult.doc_hash.slice(0, 12)}`;
                const visibleIssues = showAllIssues
                  ? sortedIssues
                  : sortedIssues.slice(0, 5);

                return (
                  <>
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="flex min-w-0 items-center gap-2">
                        <FileText
                          className="size-4 shrink-0 text-foreground-secondary"
                          aria-hidden
                        />
                        <div className="min-w-0">
                          <div
                            className="truncate text-[14px] font-semibold text-foreground"
                            title={filename}
                          >
                            {filename}
                          </div>
                          <div className="mt-0.5 font-mono text-[11px] text-muted-foreground tabular-nums">
                            {copy.stream.parseLabel}{" "}
                            {formatCompactMs(activeResult.parse_ms)} ·{" "}
                            {copy.stream.totalLabel}{" "}
                            {formatCompactMs(activeResult.total_ms)}
                            {activeResult.cache_hit
                              ? ` · ${copy.stream.cacheHit}`
                              : ""}
                          </div>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        <Badge
                          variant="secondary"
                          data-testid="screening-verdict-badge"
                          data-withheld={
                            isClearanceWithheld ? "true" : undefined
                          }
                          className={cn(
                            "gap-1.5 border-border bg-muted px-2.5 py-0.5 text-[11px] font-semibold text-foreground",
                            isClearanceWithheld ? "normal-case" : "uppercase",
                          )}
                        >
                          <span
                            aria-hidden
                            className={cn(
                              "size-1.5 shrink-0 rounded-full",
                              verdictDot,
                            )}
                          />
                          {verdictLabel}
                        </Badge>
                        <span
                          title={copy.rail.riskScoreAria}
                          className="rounded-md border border-border bg-muted px-2 py-0.5 font-mono text-[12.5px] font-semibold text-foreground tabular-nums"
                        >
                          {activeResult.score.toFixed(3)}
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      {[
                        {
                          key: "pages",
                          label: copy.stream.statPages,
                          value: overview?.page_count ?? "—",
                        },
                        {
                          key: "figures",
                          label: copy.stream.statFigures,
                          value: overview?.image_count ?? "—",
                        },
                        {
                          key: "tables",
                          label: copy.stream.statTables,
                          value: overview?.table_count ?? "—",
                        },
                        {
                          key: "issues",
                          label: copy.stream.statIssues,
                          value: activeResult.issue_count,
                        },
                        {
                          key: "findings",
                          label: copy.stream.statFindings,
                          value: activeResult.finding_count,
                        },
                      ].map((stat) => (
                        <div
                          key={stat.key}
                          className="inline-flex items-baseline gap-1 rounded-md border border-border bg-muted px-2 py-0.5 text-[11.5px]"
                        >
                          <span className="font-mono font-semibold text-foreground tabular-nums">
                            {stat.value}
                          </span>
                          <span className="text-muted-foreground">
                            {stat.label}
                          </span>
                        </div>
                      ))}
                    </div>

                    {showCoverageNotice && coverage ? (
                      <Collapsible
                        open={coverageExpanded}
                        onOpenChange={setCoverageExpanded}
                      >
                        <div
                          data-testid="coverage-notice"
                          className="rounded-md border border-border bg-muted"
                        >
                          <CollapsibleTrigger asChild>
                            <button
                              type="button"
                              className="flex w-full cursor-pointer items-center justify-between gap-2 px-2.5 py-2 text-left text-[12px] font-semibold text-foreground transition-colors hover:bg-accent/60 focus-visible:rounded-md focus-visible:outline-2 focus-visible:outline-ring"
                            >
                              <span className="inline-flex min-w-0 items-center gap-2">
                                <span
                                  aria-hidden
                                  className="size-1.5 shrink-0 rounded-full bg-sev-medium"
                                />
                                <span className="truncate">
                                  {coverageHeading}
                                </span>
                              </span>
                              {coverageExpanded ? (
                                <ChevronDown
                                  className="size-3.5 shrink-0 text-muted-foreground"
                                  aria-hidden
                                />
                              ) : (
                                <ChevronRight
                                  className="size-3.5 shrink-0 text-muted-foreground"
                                  aria-hidden
                                />
                              )}
                            </button>
                          </CollapsibleTrigger>

                          <CollapsibleContent className="flex flex-col gap-2 border-t border-border px-2.5 py-2 text-[11.5px]">
                            {coverage.clearance_withheld ? (
                              <p className="leading-relaxed text-foreground-secondary">
                                {copy.coverage.withheldNoticeDesc}
                              </p>
                            ) : null}

                            {abstentionReasons.length > 0 ? (
                              <div className="flex flex-col gap-1">
                                <span className="text-[10.5px] font-semibold text-muted-foreground">
                                  {copy.coverage.abstentionReasonsLabel}
                                </span>
                                <ul className="flex list-disc flex-col gap-0.5 pl-4 text-foreground">
                                  {abstentionReasons.map((reason) => (
                                    <li key={reason}>
                                      {localizeCoverageReason(reason, language)}
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}

                            {unverifiableReasons.length > 0 ? (
                              <div className="flex flex-col gap-1">
                                <span className="text-[10.5px] font-semibold text-muted-foreground">
                                  {copy.coverage.unverifiableReasonsLabel}
                                </span>
                                <ul className="flex list-disc flex-col gap-0.5 pl-4 text-foreground-secondary">
                                  {unverifiableReasons.map((reason) => (
                                    <li key={reason}>
                                      {localizeCoverageReason(reason, language)}
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}

                            {checkedModalities.length > 0 ||
                            missingModalities.length > 0 ? (
                              <div className="flex flex-col gap-1.5">
                                {checkedModalities.length > 0 ? (
                                  <div className="flex flex-wrap items-center gap-1">
                                    <span className="mr-1 text-[10.5px] font-semibold text-muted-foreground">
                                      {copy.coverage.checkedModalitiesLabel}
                                      {language === "zh" ? "：" : ":"}
                                    </span>
                                    {checkedModalities.map((mod) => (
                                      <span
                                        key={mod}
                                        className="inline-flex items-center gap-1 rounded border border-border bg-background px-1.5 py-px text-[10.5px] text-foreground"
                                      >
                                        <span
                                          aria-hidden
                                          className="size-1.5 shrink-0 rounded-full bg-verdict-clean"
                                        />
                                        {localizeModality(mod, language)}
                                      </span>
                                    ))}
                                  </div>
                                ) : null}

                                {missingModalities.length > 0 ? (
                                  <div className="flex flex-wrap items-center gap-1">
                                    <span className="mr-1 text-[10.5px] font-semibold text-muted-foreground">
                                      {copy.coverage.missingModalitiesLabel}
                                      {language === "zh" ? "：" : ":"}
                                    </span>
                                    {missingModalities.map((mod) => (
                                      <span
                                        key={mod}
                                        className="inline-flex items-center gap-1 rounded border border-border bg-background px-1.5 py-px text-[10.5px] text-foreground-secondary"
                                      >
                                        <span
                                          aria-hidden
                                          className="size-1.5 shrink-0 rounded-full bg-sev-medium"
                                        />
                                        {localizeModality(mod, language)}
                                      </span>
                                    ))}
                                  </div>
                                ) : null}
                              </div>
                            ) : null}

                            <div className="border-t border-border pt-1.5 font-mono text-[10.5px] text-muted-foreground tabular-nums">
                              {copy.coverage.countsSummary(coverage)}
                            </div>
                          </CollapsibleContent>
                        </div>
                      </Collapsible>
                    ) : null}

                    {detectorErrors.length > 0 ? (
                      <div className="flex items-center gap-1.5 rounded-md border border-border bg-muted px-2.5 py-1.5 text-[11.5px] text-foreground">
                        <AlertTriangle
                          className="size-3.5 shrink-0 text-sev-medium"
                          aria-hidden
                        />
                        <span>
                          {detectorErrors.length} {copy.stream.detectorWarnings}
                          {language === "zh" ? "：" : ": "}
                          <span className="text-foreground-secondary">
                            {detectorErrors
                              .map(([det]) => getDetectorLabel(det, language))
                              .join(language === "zh" ? "、" : ", ")}
                          </span>
                        </span>
                      </div>
                    ) : null}

                    <Collapsible
                      open={issuesExpanded}
                      onOpenChange={setIssuesExpanded}
                    >
                      <div className="border-t border-border pt-2.5">
                        <CollapsibleTrigger asChild>
                          <button
                            type="button"
                            className="flex w-full cursor-pointer items-center gap-1.5 py-0.5 text-left text-[12px] font-semibold text-foreground-secondary transition-colors hover:text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
                          >
                            {issuesExpanded ? (
                              <ChevronDown
                                className="size-3.5 shrink-0"
                                aria-hidden
                              />
                            ) : (
                              <ChevronRight
                                className="size-3.5 shrink-0"
                                aria-hidden
                              />
                            )}
                            <span>
                              {copy.stream.prioritizedIssues} (
                              {sortedIssues.length})
                            </span>
                          </button>
                        </CollapsibleTrigger>

                        <CollapsibleContent>
                          {sortedIssues.length === 0 ? (
                            <p className="mt-1.5 text-xs text-muted-foreground">
                              {copy.stream.noIssuesSummary}
                            </p>
                          ) : (
                            <div className="mt-2 flex flex-col gap-1.5">
                              {visibleIssues.map((issue) => {
                                const localizedTitle = localizeIssueTitle(
                                  issue.title,
                                  language,
                                );
                                const detectorLabel = getDetectorLabel(
                                  issue.primary_detector,
                                  language,
                                );
                                return (
                                  <button
                                    key={issue.issue_id}
                                    type="button"
                                    onClick={() => onSelectIssue(issue)}
                                    className="group flex w-full cursor-pointer items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5 text-left transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                                  >
                                    <span
                                      aria-hidden
                                      className={cn(
                                        "size-1.5 shrink-0 rounded-full",
                                        severityDotClass(issue.severity),
                                      )}
                                    />
                                    <span className="shrink-0 rounded border border-border bg-muted px-1.5 py-px font-mono text-[10px] leading-4 font-semibold text-foreground-secondary uppercase">
                                      {getSeverityLabel(
                                        issue.severity,
                                        language,
                                      )}
                                    </span>
                                    <span
                                      className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-foreground"
                                      title={
                                        language === "zh"
                                          ? issue.title
                                          : localizedTitle
                                      }
                                    >
                                      {localizedTitle}
                                    </span>
                                    <span
                                      title={`${detectorLabel} (${issue.primary_detector})`}
                                      className="max-w-[160px] shrink-0 truncate text-[11px] text-muted-foreground"
                                    >
                                      {detectorLabel}
                                    </span>
                                    <span className="shrink-0 rounded-full border border-border bg-muted px-1.5 py-px font-mono text-[11px] text-muted-foreground tabular-nums">
                                      {issue.member_count}
                                    </span>
                                    <ChevronRight
                                      className="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-foreground"
                                      aria-hidden
                                    />
                                  </button>
                                );
                              })}

                              {sortedIssues.length > 5 ? (
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="xs"
                                  onClick={() =>
                                    setShowAllIssues((prev) => !prev)
                                  }
                                  className="self-start text-foreground-secondary hover:text-foreground"
                                >
                                  {showAllIssues
                                    ? copy.stream.showTop5
                                    : language === "zh"
                                      ? `${copy.stream.showAllPrefix} ${sortedIssues.length} 项${copy.stream.statIssues}`
                                      : `${copy.stream.showAllPrefix} ${sortedIssues.length} ${copy.stream.statIssues}`}
                                </Button>
                              ) : null}
                            </div>
                          )}
                        </CollapsibleContent>
                      </div>
                    </Collapsible>

                    <div className="flex flex-wrap gap-1.5 border-t border-border pt-2.5">
                      {copy.stream.quickPrompts.map((prompt) => (
                        <Button
                          key={prompt}
                          type="button"
                          variant="outline"
                          size="xs"
                          disabled={isAskingLive}
                          onClick={() => onRunQuickPrompt(prompt)}
                          className="h-6.5 rounded-full border-border bg-muted px-2.5 text-[11.5px] font-medium text-foreground shadow-none hover:bg-accent"
                        >
                          <Sparkles
                            className="size-3 text-foreground-secondary"
                            aria-hidden
                          />
                          {prompt}
                        </Button>
                      ))}
                    </div>

                    {api ? (
                      <div className="border-t border-border pt-2.5">
                        <EnrichmentActionsBar
                          api={api}
                          jobId={activeResult.job_id}
                          docHash={activeResult.doc_hash}
                          language={language}
                          onSelectFindingId={onSelectFindingId}
                          onJumpToPage={onJumpToPage}
                          onRefreshActiveJob={onRefreshActiveJob}
                        />
                      </div>
                    ) : null}
                  </>
                );
              })()}
            </Card>
          ) : null}

          {displayTurns.map((turn, idx) => (
            <AgentTurnView
              key={turn.turn_id}
              turn={turn}
              isMostRecent={idx === displayTurns.length - 1}
              language={language}
              onSelectFindingId={onSelectFindingId}
              onCancelTurn={onCancelTurn}
            />
          ))}
        </div>
      )}
    </div>
  );
}
