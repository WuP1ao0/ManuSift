import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileSearch,
  FileText,
  FolderOpen,
  Image,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Table2,
  Terminal,
  Wrench,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";
import type {
  AgentToolCallTrace,
  AgentTurnRecord,
  AggregatedIssue,
  DocumentOverview,
  JobProgressEvent,
  LiveAgentTurn,
  LiveToolCallStep,
  ScreenResult,
  Severity,
  Verdict,
} from "@/lib/types";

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
}

const SEVERITY_ORDER: Record<Severity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

const QUICK_PROMPTS = [
  "Summarize high-risk issues",
  "Check statistical inconsistencies",
  "Inspect image duplications",
] as const;

const CAPABILITY_CHIPS = [
  { label: "Image Duplication & Blot Forensics", icon: Image },
  { label: "Statistical Consistency (GRIM / p-value)", icon: FileSearch },
  { label: "Source Data Table & Formula Audits", icon: Table2 },
] as const;

type SeverityBadgeVariant = "sevHigh" | "sevMedium" | "sevLow" | "sevInfo";
type VerdictBadgeVariant = "verdictClean" | "verdictSuspect" | "verdictFlagged";

function severityBadgeVariant(severity: Severity): SeverityBadgeVariant {
  switch (severity) {
    case "high":
      return "sevHigh";
    case "medium":
      return "sevMedium";
    case "low":
      return "sevLow";
    case "info":
      return "sevInfo";
  }
}

function severityLeftBorderClass(severity: Severity): string {
  switch (severity) {
    case "high":
      return "border-l-sev-high";
    case "medium":
      return "border-l-sev-medium";
    case "low":
      return "border-l-sev-low";
    case "info":
      return "border-l-sev-info";
  }
}

function verdictMeta(verdict: Verdict): {
  label: string;
  variant: VerdictBadgeVariant;
} {
  switch (verdict) {
    case "flagged":
      return { label: "FLAGGED", variant: "verdictFlagged" };
    case "suspect":
      return { label: "SUSPECT", variant: "verdictSuspect" };
    case "clean":
      return { label: "CLEAN", variant: "verdictClean" };
  }
}

function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return "—";
  }
  if (ms === 0) {
    return "0 ms";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  return `${(ms / 1000).toFixed(2)} s`;
}

function clampPct(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(100, Math.max(0, value));
}

function stringifyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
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
            className="rounded border border-border bg-secondary px-1.5 py-px font-mono text-[0.88em] text-foreground"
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
            className="text-foreground/80 italic"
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

interface DisplayToolStep {
  key: string;
  tool: string;
  arguments: Record<string, unknown>;
  status: "running" | "done" | "error";
  duration_ms?: number;
  summary?: string;
  referenced_finding_ids: string[];
}

interface DisplayTurn {
  turn_id: string;
  question: string;
  issue_id: string | null;
  mode: "deterministic_offline" | "llm_assisted";
  thinking_text: string;
  thinking_started_at: number | null;
  thinking_finished_at: number | null;
  tool_calls: DisplayToolStep[];
  answer: string;
  referenced_finding_ids: string[];
  status: "running" | "done" | "failed" | "cancelled";
  error?: string | null;
  isLive: boolean;
}

function fromRecord(record: AgentTurnRecord): DisplayTurn {
  const traces: AgentToolCallTrace[] = record.tool_calls ?? [];
  return {
    turn_id: record.turn_id,
    question: record.question,
    issue_id: record.issue_id ?? null,
    mode: record.mode,
    thinking_text: record.thinking_text ?? "",
    thinking_started_at: null,
    thinking_finished_at: null,
    tool_calls: traces.map((tc, idx) => ({
      key: `${record.turn_id}-tc-${idx}`,
      tool: tc.tool,
      arguments: tc.arguments ?? {},
      status: "done",
      duration_ms: tc.duration_ms,
      summary: tc.summary,
      referenced_finding_ids: [],
    })),
    answer: record.answer ?? "",
    referenced_finding_ids: dedupeStrings(record.referenced_finding_ids ?? []),
    status: record.status,
    error: null,
    isLive: false,
  };
}

function fromLive(live: LiveAgentTurn): DisplayTurn {
  return {
    turn_id: live.turn_id,
    question: live.question,
    issue_id: live.issue_id,
    mode: live.mode,
    thinking_text: live.thinking_text ?? "",
    thinking_started_at: live.thinking_started_at,
    thinking_finished_at: live.thinking_finished_at,
    tool_calls: live.tool_calls.map((tc: LiveToolCallStep) => ({
      key: tc.call_id,
      tool: tc.tool,
      arguments: tc.arguments ?? {},
      status: tc.status,
      duration_ms: tc.duration_ms,
      summary: tc.summary,
      referenced_finding_ids: dedupeStrings(tc.referenced_finding_ids ?? []),
    })),
    answer: live.answer ?? "",
    referenced_finding_ids: dedupeStrings(live.referenced_finding_ids ?? []),
    status: live.status,
    error: live.error ?? null,
    isLive: true,
  };
}

function ToolStepRow({
  step,
  totalDurationMs,
  onSelectFindingId,
}: {
  step: DisplayToolStep;
  totalDurationMs: number;
  onSelectFindingId: (findingId: string) => void;
}): React.JSX.Element {
  const [argsOpen, setArgsOpen] = useState(false);
  const argKeys = Object.keys(step.arguments);

  const waterfallPct =
    step.duration_ms !== undefined && totalDurationMs > 0
      ? Math.min(100, Math.max(8, (step.duration_ms / totalDurationMs) * 100))
      : 0;

  return (
    <Collapsible open={argsOpen} onOpenChange={setArgsOpen} asChild>
      <div
        data-testid="tool-trace-item"
        className="bg-background transition-colors hover:bg-muted/25"
      >
        <div className="flex flex-wrap items-center gap-2 px-2.5 py-1.5">
          {step.status === "running" ? (
            <Loader2
              className="size-3.5 shrink-0 animate-spin text-ring"
              aria-label="Running"
            />
          ) : step.status === "error" ? (
            <AlertCircle
              className="size-3.5 shrink-0 text-sev-high"
              aria-label="Error"
            />
          ) : (
            <CheckCircle2
              className="size-3.5 shrink-0 text-emerald-600"
              aria-label="Done"
            />
          )}

          <span className="font-mono text-[11.5px] font-semibold text-foreground">
            {step.tool}
          </span>

          {step.duration_ms !== undefined ? (
            <span className="inline-flex items-center gap-1.5">
              {totalDurationMs > 0 ? (
                <span
                  aria-hidden
                  className="hidden h-1 w-10 overflow-hidden rounded-full bg-secondary sm:inline-block"
                >
                  <span
                    className="block h-full rounded-full bg-emerald-500/70"
                    style={{ width: `${waterfallPct}%` }}
                  />
                </span>
              ) : null}
              <Badge
                variant="duration"
                className="px-1.5 py-0 text-[10px] leading-4"
              >
                {formatMs(step.duration_ms)}
              </Badge>
            </span>
          ) : step.status === "running" ? (
            <span className="animate-pulse font-mono text-[10.5px] text-ring">
              running…
            </span>
          ) : null}

          <CollapsibleTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="ml-auto h-5.5 px-1.5 text-[10.5px] text-muted-foreground hover:text-foreground"
            >
              {argsOpen ? (
                <ChevronDown className="size-3" aria-hidden />
              ) : (
                <ChevronRight className="size-3" aria-hidden />
              )}
              Arguments{argKeys.length > 0 ? ` (${argKeys.length})` : ""}
            </Button>
          </CollapsibleTrigger>
        </div>

        {step.summary ? (
          <div className="px-2.5 pb-1.5 pl-8 text-[12px] leading-snug text-foreground/80">
            {step.summary}
          </div>
        ) : null}

        {step.referenced_finding_ids.length > 0 ? (
          <div className="flex flex-wrap gap-1 px-2.5 pb-2 pl-8">
            {step.referenced_finding_ids.map((fid) => (
              <Badge
                key={fid}
                variant="sevLow"
                asChild
                className="cursor-pointer font-mono text-[10.5px] font-medium normal-case hover:bg-[#dceef8]"
              >
                <button
                  type="button"
                  onClick={() => onSelectFindingId(fid)}
                  title={`Inspect finding ${fid}`}
                >
                  <FileSearch className="size-2.5" aria-hidden />
                  {fid.length > 20 ? `${fid.slice(0, 18)}…` : fid}
                </button>
              </Badge>
            ))}
          </div>
        ) : null}

        <CollapsibleContent>
          <pre className="m-0 overflow-x-auto border-t border-border/70 bg-muted/60 px-3 py-2 font-mono text-[11px] leading-relaxed break-words whitespace-pre-wrap text-foreground/80">
            {stringifyJson(step.arguments)}
          </pre>
        </CollapsibleContent>
      </div>
    </Collapsible>
  );
}

function AgentTurnView({
  turn,
  isMostRecent,
  onSelectFindingId,
  onCancelTurn,
}: {
  turn: DisplayTurn;
  isMostRecent: boolean;
  onSelectFindingId: (findingId: string) => void;
  onCancelTurn: () => void;
}): React.JSX.Element {
  const [traceOverride, setTraceOverride] = useState<boolean | null>(null);
  const traceExpanded = traceOverride ?? (turn.isLive || isMostRecent);

  const isCurrentlyThinking =
    turn.isLive &&
    turn.status === "running" &&
    turn.thinking_finished_at === null &&
    turn.thinking_text.trim().length > 0;

  const [thinkingOverride, setThinkingOverride] = useState<boolean | null>(
    null,
  );
  const thinkingExpanded = thinkingOverride ?? isCurrentlyThinking;

  // STRICT INVARIANT: Render Thinking Trace ONLY in llm_assisted mode with non-empty thinking_text.
  const showThinking =
    turn.mode === "llm_assisted" && turn.thinking_text.trim().length > 0;

  const activeToolStep = turn.tool_calls.find((tc) => tc.status === "running");
  const totalToolDurationMs = turn.tool_calls.reduce(
    (sum, tc) => sum + (tc.duration_ms ?? 0),
    0,
  );

  const thinkingElapsedLabel =
    turn.thinking_started_at !== null && turn.thinking_finished_at !== null
      ? ` · ${formatMs(Math.max(0, turn.thinking_finished_at - turn.thinking_started_at))}`
      : "";

  return (
    <article data-testid="agent-turn" className="flex flex-col gap-2.5">
      <div className="flex flex-col items-end gap-1">
        {turn.issue_id ? (
          <Badge
            variant="sevLow"
            className="font-mono text-[10.5px] font-medium normal-case"
          >
            Scoped: {turn.issue_id}
          </Badge>
        ) : null}
        <div className="max-w-[85%] rounded-2xl rounded-br-sm border border-border bg-secondary px-3.5 py-2 text-[13px] leading-relaxed break-words whitespace-pre-wrap text-foreground">
          {turn.question}
        </div>
      </div>

      <div className="flex flex-col gap-2">
        {showThinking ? (
          <Collapsible
            open={thinkingExpanded}
            onOpenChange={(open) => setThinkingOverride(open)}
            asChild
          >
            <div
              data-testid="thinking-trace"
              className="overflow-hidden rounded-lg border border-border border-l-[3px] border-l-primary bg-muted/50"
            >
              <CollapsibleTrigger asChild>
                <button
                  type="button"
                  className="flex w-full cursor-pointer items-center gap-2 px-3 py-1.5 text-left text-[12px] font-medium text-muted-foreground transition-colors hover:bg-accent/70 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {isCurrentlyThinking ? (
                    <Loader2
                      className="size-3.5 shrink-0 animate-spin text-primary"
                      aria-hidden
                    />
                  ) : (
                    <Brain
                      className="size-3.5 shrink-0 text-primary"
                      aria-hidden
                    />
                  )}
                  <span className="tabular-nums">
                    {isCurrentlyThinking
                      ? "Thinking…"
                      : `Thought · ${turn.thinking_text.length} chars${thinkingElapsedLabel}`}
                  </span>
                  <span className="ml-auto inline-flex text-muted-foreground">
                    {thinkingExpanded ? (
                      <ChevronDown className="size-3.5" aria-hidden />
                    ) : (
                      <ChevronRight className="size-3.5" aria-hidden />
                    )}
                  </span>
                </button>
              </CollapsibleTrigger>

              <CollapsibleContent>
                <pre className="m-0 max-h-[260px] overflow-y-auto border-t border-border bg-muted/70 px-3 py-2.5 font-mono text-[11.5px] leading-relaxed break-words whitespace-pre-wrap text-foreground/80">
                  {turn.thinking_text}
                </pre>
              </CollapsibleContent>
            </div>
          </Collapsible>
        ) : null}

        {turn.tool_calls.length > 0 ? (
          <Collapsible
            open={traceExpanded}
            onOpenChange={(open) => setTraceOverride(open)}
            asChild
          >
            <div
              data-testid="tool-trace-group"
              className="overflow-hidden rounded-lg border border-border bg-background"
            >
              <CollapsibleTrigger asChild>
                <button
                  type="button"
                  data-testid="tool-trace-toggle"
                  className="flex w-full cursor-pointer items-center gap-2 bg-muted/50 px-2.5 py-1.5 text-left text-[12px] font-medium text-foreground/85 transition-colors hover:bg-accent/70 focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {activeToolStep ? (
                    <Loader2
                      className="size-3.5 shrink-0 animate-spin text-ring"
                      aria-hidden
                    />
                  ) : (
                    <Wrench
                      className="size-3.5 shrink-0 text-primary"
                      aria-hidden
                    />
                  )}

                  <span className="truncate">
                    {activeToolStep ? (
                      <>
                        Running{" "}
                        <span className="font-mono text-foreground">
                          {activeToolStep.tool}
                        </span>
                        …
                      </>
                    ) : (
                      `Used ${turn.tool_calls.length} forensic tool${turn.tool_calls.length === 1 ? "" : "s"}`
                    )}
                  </span>

                  {totalToolDurationMs > 0 || !activeToolStep ? (
                    <Badge
                      variant="duration"
                      className="px-1.5 py-0 text-[10.5px] leading-4.5"
                    >
                      {formatMs(totalToolDurationMs)}
                    </Badge>
                  ) : null}

                  <span className="ml-auto inline-flex text-muted-foreground">
                    {traceExpanded ? (
                      <ChevronDown className="size-3.5" aria-hidden />
                    ) : (
                      <ChevronRight className="size-3.5" aria-hidden />
                    )}
                  </span>
                </button>
              </CollapsibleTrigger>

              <CollapsibleContent>
                <div className="divide-y divide-border/70 border-t border-border">
                  {turn.tool_calls.map((step) => (
                    <ToolStepRow
                      key={step.key}
                      step={step}
                      totalDurationMs={totalToolDurationMs}
                      onSelectFindingId={onSelectFindingId}
                    />
                  ))}
                </div>
              </CollapsibleContent>
            </div>
          </Collapsible>
        ) : null}

        <div data-testid="turn-answer" className="px-0.5 pt-0.5">
          {turn.answer.trim().length > 0 ? (
            <SafeMarkdown content={turn.answer} />
          ) : turn.isLive && turn.status === "running" ? (
            <div className="inline-flex items-center gap-2 py-1 text-[12.5px] text-muted-foreground">
              <Loader2
                className="size-3.5 animate-spin text-primary"
                aria-hidden
              />
              <span>
                {activeToolStep
                  ? `Inspecting with ${activeToolStep.tool}…`
                  : "Investigating forensic evidence…"}
              </span>
            </div>
          ) : null}

          {turn.error || turn.status === "failed" ? (
            <div
              role="alert"
              className="mt-1.5 flex items-start gap-2 rounded-md border border-sev-high-border bg-sev-high-bg px-2.5 py-2 text-[12px] text-sev-high"
            >
              <AlertCircle
                className="mt-0.5 size-3.5 shrink-0"
                aria-hidden
              />
              <span className="font-mono break-words">
                {turn.error || "This investigation turn failed."}
              </span>
            </div>
          ) : null}

          {turn.status === "cancelled" ? (
            <p className="mt-1.5 text-xs text-muted-foreground italic">
              Turn cancelled by operator.
            </p>
          ) : null}

          {turn.referenced_finding_ids.length > 0 ? (
            <div
              aria-label="Referenced findings"
              className="mt-2 flex flex-wrap items-center gap-1.5"
            >
              <span className="text-[10.5px] font-semibold tracking-[0.04em] text-muted-foreground uppercase">
                Evidence:
              </span>
              {turn.referenced_finding_ids.map((fid) => (
                <Badge
                  key={fid}
                  variant="sevLow"
                  asChild
                  className="cursor-pointer px-2 py-0.5 font-mono text-[11px] font-medium normal-case transition-colors hover:bg-[#dceef8]"
                >
                  <button
                    type="button"
                    data-testid="finding-ref-chip"
                    onClick={() => onSelectFindingId(fid)}
                    title={`Open finding ${fid} in Evidence Drawer`}
                  >
                    <FileSearch className="size-3" aria-hidden />
                    {fid.length > 24 ? `${fid.slice(0, 22)}…` : fid}
                  </button>
                </Badge>
              ))}
            </div>
          ) : null}
        </div>

        <div className="flex items-center justify-between gap-2 pt-0.5">
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground/80">
            {turn.mode === "llm_assisted" ? (
              <>
                <Sparkles className="size-3" aria-hidden />
                LLM narrative
              </>
            ) : (
              <>
                <Terminal className="size-3" aria-hidden />
                Offline deterministic · read-only tools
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
              Stop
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
}: InvestigationStreamProps): React.JSX.Element {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const prevTurnCountRef = useRef(0);
  const prevLiveTurnIdRef = useRef<string | null>(null);

  const [issuesExpanded, setIssuesExpanded] = useState(true);
  const [showAllIssues, setShowAllIssues] = useState(false);

  useEffect(() => {
    setIssuesExpanded(true);
    setShowAllIssues(false);
  }, [activeResult?.job_id]);

  const sortedIssues = useMemo(
    () => (activeResult ? sortIssues(activeResult.issues) : []),
    [activeResult],
  );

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
    ? `${liveTurn.turn_id}:${liveTurn.status}:${liveTurn.thinking_text.length}:${liveTurn.tool_calls.length}:${liveTurn.tool_calls.map((c) => c.status).join(",")}:${liveTurn.answer.length}`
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

  const isEmptyWelcome =
    !isRunning &&
    !activeResult &&
    !loadingJobResult &&
    displayTurns.length === 0;

  const progressPct = progressEvent ? clampPct(progressEvent.progress_pct) : 0;
  const stepsDone = progressEvent?.steps_done ?? 0;
  const stepsTotal = progressEvent?.steps_total ?? 0;
  const liveFindingCount = progressEvent?.finding_count ?? 0;

  const isAskingLive = liveTurn?.status === "running";

  const detectorErrors = activeResult?.detector_errors
    ? Object.entries(activeResult.detector_errors)
    : [];

  return (
    <div
      ref={scrollRef}
      onScroll={handleScroll}
      role="region"
      aria-label="Forensic investigation stream"
      className="min-h-0 flex-1 overflow-y-auto bg-background"
    >
      {isEmptyWelcome ? (
        <div className="flex min-h-full items-center justify-center px-5 py-6">
          <section className="flex w-full max-w-[600px] flex-col items-center gap-4 text-center">
            <div className="flex size-11 items-center justify-center rounded-xl border border-sev-low-border bg-sev-low-bg text-primary">
              <ShieldCheck className="size-5.5" aria-hidden />
            </div>

            <div className="flex flex-col items-center gap-1.5">
              <h1 className="font-serif text-[25px] leading-tight font-semibold tracking-[-0.015em] text-foreground">
                Screen a manuscript for forensic integrity
              </h1>
              <p className="max-w-[480px] text-[13.5px] leading-relaxed text-muted-foreground">
                Drag &amp; drop a PDF (and optional .xlsx/.csv Source Data)
                anywhere into this window, or browse below.
              </p>
            </div>

            <div className="flex flex-wrap items-center justify-center gap-2.5">
              <Button
                type="button"
                size="default"
                onClick={onPickPdf}
                className="h-9 px-4 text-[13px] shadow-2xs"
              >
                <FolderOpen className="size-4" aria-hidden />
                Choose PDF…
              </Button>

              <Badge
                variant={autoScreenOnDrop ? "verdictClean" : "secondary"}
                className="px-2.5 py-1 text-[11.5px] font-medium tracking-normal normal-case"
              >
                <span
                  aria-hidden
                  className={cn(
                    "size-1.5 rounded-full",
                    autoScreenOnDrop
                      ? "bg-verdict-clean"
                      : "bg-muted-foreground/50",
                  )}
                />
                {autoScreenOnDrop
                  ? "Auto-screen on drop: ON"
                  : "Auto-screen on drop: OFF — configure in Settings"}
              </Badge>
            </div>

            <div className="mt-1 flex flex-wrap justify-center gap-2">
              {CAPABILITY_CHIPS.map(({ label, icon: Icon }) => (
                <span
                  key={label}
                  className="inline-flex items-center gap-1.5 rounded-full border border-border bg-background px-2.5 py-1 text-[11.5px] font-medium text-foreground/80"
                >
                  <Icon className="size-3.5 text-primary" aria-hidden />
                  {label}
                </span>
              ))}
            </div>
          </section>
        </div>
      ) : (
        <div className="mx-auto flex max-w-[780px] flex-col gap-4 px-5 py-5">
          {isRunning ? (
            <Card
              aria-live="polite"
              className="gap-2.5 p-3.5 shadow-2xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2.5">
                <div className="flex min-w-0 items-center gap-2.5">
                  <Badge
                    variant="sevLow"
                    className="gap-1.5 px-2 py-0.5 text-[10.5px] font-semibold tracking-normal normal-case"
                  >
                    <span className="relative flex size-2" aria-hidden>
                      <span className="absolute inline-flex size-full animate-ping rounded-full bg-primary opacity-60" />
                      <span className="relative inline-flex size-2 rounded-full bg-primary" />
                    </span>
                    Running
                  </Badge>
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-semibold text-foreground">
                      Screening manuscript…
                    </div>
                    <div className="truncate text-xs text-muted-foreground">
                      {progressEvent?.stage
                        ? `Stage: ${progressEvent.stage}`
                        : "Starting forensic pipeline…"}
                      {progressEvent?.message
                        ? ` · ${progressEvent.message}`
                        : ""}
                    </div>
                  </div>
                </div>

                <Button
                  type="button"
                  variant="destructive"
                  size="xs"
                  onClick={onCancelScreen}
                >
                  <Square className="size-3" aria-hidden />
                  Cancel
                </Button>
              </div>

              <div
                role="progressbar"
                aria-valuenow={Math.round(progressPct)}
                aria-valuemin={0}
                aria-valuemax={100}
                className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
              >
                <div
                  className="h-full rounded-full bg-primary transition-[width] duration-200"
                  style={{ width: `${progressPct}%` }}
                />
              </div>

              <div className="flex items-center justify-between gap-2 font-mono text-[11.5px] text-muted-foreground tabular-nums">
                <span>
                  {stepsTotal > 0
                    ? `${stepsDone} / ${stepsTotal} steps (${Math.round(progressPct)}%)`
                    : `${Math.round(progressPct)}%`}
                </span>
                <span>
                  {liveFindingCount} finding
                  {liveFindingCount === 1 ? "" : "s"} so far
                </span>
              </div>
            </Card>
          ) : null}

          {!isRunning && loadingJobResult && !activeResult ? (
            <Card className="flex-row items-center gap-2.5 p-3.5 text-[13px] text-muted-foreground shadow-2xs">
              <Loader2
                className="size-4 shrink-0 animate-spin text-primary"
                aria-hidden
              />
              <span>Loading screening results…</span>
            </Card>
          ) : null}

          {activeResult && !isRunning ? (
            <Card
              data-testid="screening-summary-card"
              className="gap-3 p-3.5 shadow-2xs"
            >
              {(() => {
                const vm = verdictMeta(activeResult.verdict);
                const filename =
                  overview?.source_filename ||
                  `Document ${activeResult.doc_hash.slice(0, 12)}`;
                const visibleIssues = showAllIssues
                  ? sortedIssues
                  : sortedIssues.slice(0, 5);

                return (
                  <>
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="flex min-w-0 items-center gap-2">
                        <FileText
                          className="size-4 shrink-0 text-primary"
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
                            parse {formatMs(activeResult.parse_ms)} · total{" "}
                            {formatMs(activeResult.total_ms)}
                            {activeResult.cache_hit ? " · cache hit" : ""}
                          </div>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        <Badge
                          variant={vm.variant}
                          className="px-2.5 py-0.5 text-[11px] font-bold"
                        >
                          {activeResult.verdict === "clean" ? (
                            <ShieldCheck className="size-3" aria-hidden />
                          ) : (
                            <ShieldAlert className="size-3" aria-hidden />
                          )}
                          {vm.label}
                        </Badge>
                        <span
                          title="Aggregated forensic risk score"
                          className="rounded-md border border-border bg-secondary px-2 py-0.5 font-mono text-[12.5px] font-semibold text-foreground tabular-nums"
                        >
                          {activeResult.score.toFixed(3)}
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      {[
                        { label: "pages", value: overview?.page_count ?? "—" },
                        {
                          label: "figures",
                          value: overview?.image_count ?? "—",
                        },
                        {
                          label: "tables",
                          value: overview?.table_count ?? "—",
                        },
                        { label: "issues", value: activeResult.issue_count },
                        {
                          label: "findings",
                          value: activeResult.finding_count,
                        },
                      ].map((stat) => (
                        <div
                          key={stat.label}
                          className="inline-flex items-baseline gap-1 rounded-md border border-border bg-muted/60 px-2 py-0.5 text-[11.5px]"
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

                    {detectorErrors.length > 0 ? (
                      <div className="flex items-center gap-1.5 rounded-md border border-sev-medium-border bg-sev-medium-bg px-2.5 py-1.5 text-[11.5px] text-sev-medium">
                        <AlertTriangle
                          className="size-3.5 shrink-0"
                          aria-hidden
                        />
                        <span>
                          {detectorErrors.length} detector warning
                          {detectorErrors.length === 1 ? "" : "s"}:{" "}
                          <span className="font-mono">
                            {detectorErrors.map(([det]) => det).join(", ")}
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
                            className="flex w-full cursor-pointer items-center gap-1.5 py-0.5 text-left text-[12px] font-semibold text-foreground/85 transition-colors hover:text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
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
                              Prioritized Issues ({sortedIssues.length})
                            </span>
                          </button>
                        </CollapsibleTrigger>

                        <CollapsibleContent>
                          {sortedIssues.length === 0 ? (
                            <p className="mt-1.5 text-xs text-muted-foreground">
                              No integrity issues were flagged in this screening
                              run.
                            </p>
                          ) : (
                            <div className="mt-2 flex flex-col gap-1.5">
                              {visibleIssues.map((issue) => (
                                <button
                                  key={issue.issue_id}
                                  type="button"
                                  onClick={() => onSelectIssue(issue)}
                                  className={cn(
                                    "group flex w-full cursor-pointer items-center gap-2 rounded-md border border-border border-l-[3px] bg-background px-2.5 py-1.5 text-left transition-colors hover:border-input hover:bg-muted/60 focus-visible:outline-2 focus-visible:outline-ring",
                                    severityLeftBorderClass(issue.severity),
                                  )}
                                >
                                  <Badge
                                    variant={severityBadgeVariant(
                                      issue.severity,
                                    )}
                                    className="px-1.5 py-0 text-[10px] leading-4"
                                  >
                                    {issue.severity}
                                  </Badge>
                                  <span
                                    className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-foreground"
                                    title={issue.title}
                                  >
                                    {issue.title}
                                  </span>
                                  <span className="shrink-0 font-mono text-[11px] text-muted-foreground/80">
                                    {issue.primary_detector}
                                  </span>
                                  <span className="shrink-0 rounded-full bg-secondary px-1.5 py-px font-mono text-[11px] text-muted-foreground tabular-nums">
                                    {issue.member_count}
                                  </span>
                                  <ChevronRight
                                    className="size-3.5 shrink-0 text-muted-foreground/60 transition-colors group-hover:text-foreground"
                                    aria-hidden
                                  />
                                </button>
                              ))}

                              {sortedIssues.length > 5 ? (
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="xs"
                                  onClick={() =>
                                    setShowAllIssues((prev) => !prev)
                                  }
                                  className="self-start text-primary"
                                >
                                  {showAllIssues
                                    ? "Show top 5 issues"
                                    : `Show all ${sortedIssues.length} issues`}
                                </Button>
                              ) : null}
                            </div>
                          )}
                        </CollapsibleContent>
                      </div>
                    </Collapsible>

                    <div className="flex flex-wrap gap-1.5 border-t border-border pt-2.5">
                      {QUICK_PROMPTS.map((prompt) => (
                        <Button
                          key={prompt}
                          type="button"
                          variant="outline"
                          size="xs"
                          disabled={isAskingLive}
                          onClick={() => onRunQuickPrompt(prompt)}
                          className="h-6.5 rounded-full border-border bg-muted/50 px-2.5 text-[11.5px] font-medium text-foreground/85 shadow-none hover:bg-accent"
                        >
                          <Sparkles
                            className="size-3 text-primary"
                            aria-hidden
                          />
                          {prompt}
                        </Button>
                      ))}
                    </div>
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
              onSelectFindingId={onSelectFindingId}
              onCancelTurn={onCancelTurn}
            />
          ))}
        </div>
      )}
    </div>
  );
}
