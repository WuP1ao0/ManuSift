import { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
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
} from "../lib/types";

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

function verdictMeta(verdict: Verdict): {
  label: string;
  color: string;
  bg: string;
  border: string;
} {
  switch (verdict) {
    case "flagged":
      return {
        label: "FLAGGED",
        color: "var(--verdict-flagged)",
        bg: "var(--sev-high-bg)",
        border: "var(--sev-high-border)",
      };
    case "suspect":
      return {
        label: "SUSPECT",
        color: "var(--verdict-suspect)",
        bg: "var(--sev-medium-bg)",
        border: "var(--sev-medium-border)",
      };
    case "clean":
      return {
        label: "CLEAN",
        color: "var(--verdict-clean)",
        bg: "#ecfdf3",
        border: "#abefc6",
      };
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

const inlineCodeStyle: CSSProperties = {
  fontFamily: "var(--ms-font-mono)",
  fontSize: "0.9em",
  padding: "1px 5px",
  borderRadius: 4,
  background: "var(--ms-surface-2)",
  border: "1px solid var(--ms-border)",
  color: "var(--ms-ink)",
};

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
          <code key={`${keyPrefix}-c-${tokenIdx++}`} style={inlineCodeStyle}>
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
          <strong key={`${keyPrefix}-b-${tokenIdx++}`} style={{ fontWeight: 650 }}>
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
            style={{ color: "var(--ms-ink-2)" }}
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
        const fontSize = level === 1 ? 16 : level === 2 ? 15 : 14;
        elements.push(
          <h4
            key={`h-${blockIdx++}`}
            style={{
              margin: elements.length === 0 ? "0 0 6px" : "12px 0 6px",
              fontSize,
              fontWeight: 650,
              color: "var(--ms-ink)",
              lineHeight: 1.35,
            }}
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
            style={{
              margin: "4px 0 8px",
              paddingLeft: 20,
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            {items.map((item, idx) => (
              <li key={`${listKey}-${idx}`} style={{ lineHeight: 1.55 }}>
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
            style={{
              margin: "4px 0 8px",
              paddingLeft: 20,
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            {items.map((item, idx) => (
              <li key={`${listKey}-${idx}`} style={{ lineHeight: 1.55 }}>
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
          style={{
            margin: elements.length === 0 ? "0 0 8px" : "6px 0 8px",
            lineHeight: 1.6,
            whiteSpace: "pre-wrap",
          }}
        >
          {renderInlineMarkdown(paraLines.join("\n"), paraKey)}
        </p>,
      );
    }

    return elements;
  }, [content]);

  return <div style={{ color: "var(--ms-ink)", fontSize: 13.5 }}>{blocks}</div>;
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

function ToolStepCard({
  step,
  onSelectFindingId,
}: {
  step: DisplayToolStep;
  onSelectFindingId: (findingId: string) => void;
}): React.JSX.Element {
  const [argsOpen, setArgsOpen] = useState(false);
  const argKeys = Object.keys(step.arguments);

  return (
    <div className="ms-trace-card" data-testid="tool-trace-item">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "7px 10px",
          flexWrap: "wrap",
        }}
      >
        {step.status === "running" ? (
          <Loader2
            size={14}
            className="ms-spin"
            style={{ color: "var(--ms-focus)", flex: "none" }}
            aria-label="Running"
          />
        ) : step.status === "error" ? (
          <AlertCircle
            size={14}
            style={{ color: "var(--sev-high)", flex: "none" }}
            aria-label="Error"
          />
        ) : (
          <CheckCircle2
            size={14}
            style={{ color: "#059669", flex: "none" }}
            aria-label="Done"
          />
        )}

        <span
          className="ms-mono"
          style={{
            fontWeight: 650,
            fontSize: 12,
            color: "var(--ms-ink)",
          }}
        >
          {step.tool}
        </span>

        {step.duration_ms !== undefined ? (
          <span className="ms-trace-duration">{formatMs(step.duration_ms)}</span>
        ) : step.status === "running" ? (
          <span
            className="ms-mono"
            style={{ fontSize: 11, color: "var(--ms-focus)" }}
          >
            running…
          </span>
        ) : null}

        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          onClick={() => setArgsOpen((prev) => !prev)}
          aria-expanded={argsOpen}
          style={{
            marginLeft: "auto",
            padding: "2px 6px",
            fontSize: 11,
            color: "var(--ms-muted)",
          }}
        >
          {argsOpen ? (
            <ChevronDown size={12} aria-hidden />
          ) : (
            <ChevronRight size={12} aria-hidden />
          )}
          Arguments{argKeys.length > 0 ? ` (${argKeys.length})` : ""}
        </button>
      </div>

      {step.summary ? (
        <div
          style={{
            padding: "0 10px 8px 32px",
            fontSize: 12.5,
            color: "var(--ms-ink-2)",
            lineHeight: 1.45,
          }}
        >
          {step.summary}
        </div>
      ) : null}

      {step.referenced_finding_ids.length > 0 ? (
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 5,
            padding: "0 10px 8px 32px",
          }}
        >
          {step.referenced_finding_ids.map((fid) => (
            <button
              key={fid}
              type="button"
              onClick={() => onSelectFindingId(fid)}
              className="ms-mono"
              title={`Inspect finding ${fid}`}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 4,
                padding: "2px 7px",
                fontSize: 11,
                borderRadius: 999,
                border: "1px solid var(--sev-low-border)",
                background: "var(--sev-low-bg)",
                color: "var(--ms-accent)",
                cursor: "pointer",
              }}
            >
              <FileSearch size={11} aria-hidden />
              {fid.length > 20 ? `${fid.slice(0, 18)}…` : fid}
            </button>
          ))}
        </div>
      ) : null}

      {argsOpen ? <pre>{stringifyJson(step.arguments)}</pre> : null}
    </div>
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

  const [thinkingOverride, setThinkingOverride] = useState<boolean | null>(null);
  const thinkingExpanded = thinkingOverride ?? isCurrentlyThinking;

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
    <article
      data-testid="agent-turn"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4 }}>
        {turn.issue_id ? (
          <span
            className="ms-mono"
            style={{
              fontSize: 11,
              color: "var(--ms-accent)",
              background: "var(--sev-low-bg)",
              border: "1px solid var(--sev-low-border)",
              borderRadius: 999,
              padding: "1px 8px",
            }}
          >
            Scoped: {turn.issue_id}
          </span>
        ) : null}
        <div
          style={{
            maxWidth: "85%",
            padding: "9px 14px",
            borderRadius: "14px 14px 4px 14px",
            background: "var(--ms-surface-2)",
            border: "1px solid var(--ms-border)",
            color: "var(--ms-ink)",
            fontSize: 13.5,
            lineHeight: 1.5,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {turn.question}
        </div>
      </div>

      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 8,
        }}
      >
        {showThinking ? (
          <div className="ms-thinking-box" data-testid="thinking-trace">
            <button
              type="button"
              onClick={() => setThinkingOverride(!thinkingExpanded)}
              aria-expanded={thinkingExpanded}
              style={{
                width: "100%",
                display: "flex",
                alignItems: "center",
                gap: 8,
                padding: "8px 12px",
                border: "none",
                background: "transparent",
                cursor: "pointer",
                font: "inherit",
                fontWeight: 550,
                fontSize: 12.5,
                color: "var(--ms-muted)",
                textAlign: "left",
              }}
            >
              {isCurrentlyThinking ? (
                <Loader2
                  size={13}
                  className="ms-spin"
                  style={{ color: "var(--ms-accent)", flex: "none" }}
                  aria-hidden
                />
              ) : (
                <Brain
                  size={14}
                  style={{ color: "var(--ms-accent)", flex: "none" }}
                  aria-hidden
                />
              )}
              <span>
                {isCurrentlyThinking
                  ? "Thinking…"
                  : `Thought · ${turn.thinking_text.length} chars${thinkingElapsedLabel}`}
              </span>
              <span style={{ marginLeft: "auto", display: "inline-flex" }}>
                {thinkingExpanded ? (
                  <ChevronDown size={14} aria-hidden />
                ) : (
                  <ChevronRight size={14} aria-hidden />
                )}
              </span>
            </button>
            {thinkingExpanded ? (
              <pre
                className="ms-mono"
                style={{
                  margin: 0,
                  padding: "10px 12px",
                  borderTop: "1px solid var(--ms-border)",
                  background: "#f9fafb",
                  fontSize: 12,
                  lineHeight: 1.55,
                  color: "var(--ms-ink-2)",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                  maxHeight: 280,
                  overflowY: "auto",
                }}
              >
                {turn.thinking_text}
              </pre>
            ) : null}
          </div>
        ) : null}

        {turn.tool_calls.length > 0 ? (
          <div className="ms-trace-group" data-testid="tool-trace-group">
            <button
              type="button"
              data-testid="tool-trace-toggle"
              aria-expanded={traceExpanded}
              onClick={() => setTraceOverride(!traceExpanded)}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                width: "100%",
                padding: "7px 10px",
                borderRadius: 8,
                border: "1px solid var(--ms-border)",
                background: "#f9fafb",
                color: "var(--ms-ink-2)",
                font: "inherit",
                fontSize: 12.5,
                fontWeight: 550,
                cursor: "pointer",
                textAlign: "left",
              }}
            >
              {activeToolStep ? (
                <Loader2
                  size={14}
                  className="ms-spin"
                  style={{ color: "var(--ms-focus)", flex: "none" }}
                  aria-hidden
                />
              ) : (
                <Wrench
                  size={14}
                  style={{ color: "var(--ms-accent)", flex: "none" }}
                  aria-hidden
                />
              )}

              <span>
                {activeToolStep ? (
                  <>
                    Running{" "}
                    <span className="ms-mono" style={{ color: "var(--ms-ink)" }}>
                      {activeToolStep.tool}
                    </span>
                    …
                  </>
                ) : (
                  `Used ${turn.tool_calls.length} forensic tool${turn.tool_calls.length === 1 ? "" : "s"}`
                )}
              </span>

              {totalToolDurationMs > 0 || !activeToolStep ? (
                <span className="ms-trace-duration">
                  {formatMs(totalToolDurationMs)}
                </span>
              ) : null}

              <span
                style={{
                  marginLeft: "auto",
                  display: "inline-flex",
                  color: "var(--ms-muted)",
                }}
              >
                {traceExpanded ? (
                  <ChevronDown size={14} aria-hidden />
                ) : (
                  <ChevronRight size={14} aria-hidden />
                )}
              </span>
            </button>

            {traceExpanded ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, paddingLeft: 6 }}>
                {turn.tool_calls.map((step) => (
                  <ToolStepCard
                    key={step.key}
                    step={step}
                    onSelectFindingId={onSelectFindingId}
                  />
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        <div
          data-testid="turn-answer"
          style={{
            padding: "2px 2px 0",
          }}
        >
          {turn.answer.trim().length > 0 ? (
            <SafeMarkdown content={turn.answer} />
          ) : turn.isLive && turn.status === "running" ? (
            <div
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 7,
                fontSize: 13,
                color: "var(--ms-muted)",
                padding: "4px 0",
              }}
            >
              <Loader2 size={14} className="ms-spin" aria-hidden />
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
              style={{
                marginTop: 6,
                padding: "8px 10px",
                borderRadius: 8,
                border: "1px solid var(--sev-high-border)",
                background: "var(--sev-high-bg)",
                color: "var(--sev-high)",
                fontSize: 12.5,
                display: "flex",
                alignItems: "flex-start",
                gap: 8,
              }}
            >
              <AlertCircle size={15} style={{ flex: "none", marginTop: 1 }} aria-hidden />
              <span className="ms-mono" style={{ wordBreak: "break-word" }}>
                {turn.error || "This investigation turn failed."}
              </span>
            </div>
          ) : null}

          {turn.status === "cancelled" ? (
            <p className="ms-muted" style={{ margin: "6px 0 0", fontSize: 12, fontStyle: "italic" }}>
              Turn cancelled by operator.
            </p>
          ) : null}

          {turn.referenced_finding_ids.length > 0 ? (
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: 6,
                marginTop: 8,
              }}
              aria-label="Referenced findings"
            >
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 600,
                  textTransform: "uppercase",
                  letterSpacing: "0.04em",
                  color: "var(--ms-muted)",
                }}
              >
                Evidence:
              </span>
              {turn.referenced_finding_ids.map((fid) => (
                <button
                  key={fid}
                  type="button"
                  data-testid="finding-ref-chip"
                  onClick={() => onSelectFindingId(fid)}
                  className="ms-mono"
                  title={`Open finding ${fid} in Evidence Drawer`}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    padding: "3px 9px",
                    fontSize: 11.5,
                    fontWeight: 550,
                    borderRadius: 999,
                    border: "1px solid var(--sev-low-border)",
                    background: "var(--sev-low-bg)",
                    color: "var(--ms-accent)",
                    cursor: "pointer",
                    transition: "background 120ms ease, border-color 120ms ease",
                  }}
                >
                  <FileSearch size={12} aria-hidden />
                  {fid.length > 24 ? `${fid.slice(0, 22)}…` : fid}
                </button>
              ))}
            </div>
          ) : null}
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            paddingTop: 2,
          }}
        >
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 5,
              fontSize: 11.5,
              color: "var(--ms-faint)",
            }}
          >
            {turn.mode === "llm_assisted" ? (
              <>
                <Sparkles size={12} aria-hidden />
                LLM narrative
              </>
            ) : (
              <>
                <Terminal size={12} aria-hidden />
                Offline deterministic · read-only tools
              </>
            )}
          </span>

          {turn.isLive && turn.status === "running" ? (
            <button
              type="button"
              className="ms-btn ms-btn--danger"
              onClick={onCancelTurn}
              style={{ padding: "3px 9px", fontSize: 11.5 }}
            >
              <Square size={11} aria-hidden />
              Stop
            </button>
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
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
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
      className="ms-stream-scroll"
      onScroll={handleScroll}
      role="region"
      aria-label="Forensic investigation stream"
    >
      {isEmptyWelcome ? (
        <div
          style={{
            minHeight: "100%",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: "24px 0",
          }}
        >
          <section
            style={{
              maxWidth: 640,
              width: "100%",
              textAlign: "center",
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              gap: 16,
            }}
          >
            <div
              style={{
                width: 48,
                height: 48,
                borderRadius: 12,
                background: "var(--sev-low-bg)",
                border: "1px solid var(--sev-low-border)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: "var(--ms-accent)",
              }}
            >
              <ShieldCheck size={24} aria-hidden />
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <h1
                className="ms-serif"
                style={{
                  margin: 0,
                  fontSize: 26,
                  fontWeight: 650,
                  color: "var(--ms-ink)",
                  letterSpacing: "-0.01em",
                  lineHeight: 1.25,
                }}
              >
                Screen a manuscript for forensic integrity
              </h1>
              <p
                className="ms-muted"
                style={{
                  margin: 0,
                  fontSize: 14,
                  lineHeight: 1.55,
                  maxWidth: 520,
                }}
              >
                Drag &amp; drop a PDF (and optional .xlsx/.csv Source Data)
                anywhere into this window, or browse below.
              </p>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", justifyContent: "center" }}>
              <button
                type="button"
                className="ms-btn ms-btn--primary"
                onClick={onPickPdf}
                style={{ padding: "9px 18px", fontSize: 13.5, borderRadius: 8 }}
              >
                <FolderOpen size={15} aria-hidden />
                Choose PDF…
              </button>

              <span
                className="ms-badge"
                style={{
                  textTransform: "none",
                  letterSpacing: 0,
                  fontWeight: 550,
                  padding: "4px 10px",
                  color: autoScreenOnDrop
                    ? "var(--verdict-clean)"
                    : "var(--ms-muted)",
                  background: autoScreenOnDrop ? "#ecfdf3" : "var(--ms-surface-2)",
                  borderColor: autoScreenOnDrop ? "#abefc6" : "var(--ms-border)",
                }}
              >
                {autoScreenOnDrop
                  ? "Auto-screen on drop: ON"
                  : "Auto-screen on drop: OFF — configure in Settings"}
              </span>
            </div>

            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                justifyContent: "center",
                gap: 8,
                marginTop: 6,
              }}
            >
              {CAPABILITY_CHIPS.map(({ label, icon: Icon }) => (
                <span
                  key={label}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    padding: "6px 11px",
                    borderRadius: 999,
                    border: "1px solid var(--ms-border)",
                    background: "#ffffff",
                    color: "var(--ms-ink-2)",
                    fontSize: 12,
                    fontWeight: 500,
                  }}
                >
                  <Icon size={13} style={{ color: "var(--ms-accent)" }} aria-hidden />
                  {label}
                </span>
              ))}
            </div>
          </section>
        </div>
      ) : (
        <div className="ms-stream-inner">
          {isRunning ? (
            <section
              className="ms-card"
              data-elevation="raised"
              aria-live="polite"
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 10,
                padding: 16,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  flexWrap: "wrap",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
                  <Loader2
                    size={16}
                    className="ms-spin"
                    style={{ color: "var(--ms-accent)", flex: "none" }}
                    aria-hidden
                  />
                  <div>
                    <div style={{ fontWeight: 650, fontSize: 14, color: "var(--ms-ink)" }}>
                      Screening manuscript…
                    </div>
                    <div className="ms-muted" style={{ fontSize: 12 }}>
                      {progressEvent?.stage
                        ? `Stage: ${progressEvent.stage}`
                        : "Starting forensic pipeline…"}
                      {progressEvent?.message ? ` · ${progressEvent.message}` : ""}
                    </div>
                  </div>
                </div>

                <button
                  type="button"
                  className="ms-btn ms-btn--danger"
                  onClick={onCancelScreen}
                  style={{ padding: "5px 11px", fontSize: 12.5 }}
                >
                  <Square size={12} aria-hidden />
                  Cancel
                </button>
              </div>

              <div
                style={{
                  height: 7,
                  borderRadius: 999,
                  background: "var(--ms-surface-3)",
                  overflow: "hidden",
                }}
                role="progressbar"
                aria-valuenow={Math.round(progressPct)}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div
                  style={{
                    width: `${progressPct}%`,
                    height: "100%",
                    background: "var(--ms-accent)",
                    borderRadius: 999,
                    transition: "width 200ms ease",
                  }}
                />
              </div>

              <div
                className="ms-mono"
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  fontSize: 12,
                  color: "var(--ms-muted)",
                }}
              >
                <span>
                  {stepsTotal > 0
                    ? `${stepsDone} / ${stepsTotal} steps (${Math.round(progressPct)}%)`
                    : `${Math.round(progressPct)}%`}
                </span>
                <span>
                  {liveFindingCount} finding{liveFindingCount === 1 ? "" : "s"} so far
                </span>
              </div>
            </section>
          ) : null}

          {!isRunning && loadingJobResult && !activeResult ? (
            <section
              className="ms-card"
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                padding: 16,
                color: "var(--ms-muted)",
              }}
            >
              <Loader2
                size={16}
                className="ms-spin"
                style={{ color: "var(--ms-accent)" }}
                aria-hidden
              />
              <span>Loading screening results…</span>
            </section>
          ) : null}

          {activeResult && !isRunning ? (
            <section
              className="ms-card"
              data-elevation="raised"
              data-testid="screening-summary-card"
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 12,
                padding: 16,
              }}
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
                    <div
                      style={{
                        display: "flex",
                        alignItems: "flex-start",
                        justifyContent: "space-between",
                        gap: 12,
                        flexWrap: "wrap",
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 9, minWidth: 0 }}>
                        <FileText
                          size={18}
                          style={{ color: "var(--ms-accent)", flex: "none" }}
                          aria-hidden
                        />
                        <div style={{ minWidth: 0 }}>
                          <div
                            style={{
                              fontWeight: 650,
                              fontSize: 15,
                              color: "var(--ms-ink)",
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                            title={filename}
                          >
                            {filename}
                          </div>
                          <div
                            className="ms-mono ms-muted"
                            style={{ fontSize: 11.5, marginTop: 2 }}
                          >
                            parse {formatMs(activeResult.parse_ms)} · total{" "}
                            {formatMs(activeResult.total_ms)}
                            {activeResult.cache_hit ? " · cache hit" : ""}
                          </div>
                        </div>
                      </div>

                      <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "none" }}>
                        <span
                          className="ms-badge"
                          style={{
                            color: vm.color,
                            background: vm.bg,
                            borderColor: vm.border,
                            fontWeight: 700,
                            padding: "3px 10px",
                          }}
                        >
                          {activeResult.verdict === "clean" ? (
                            <ShieldCheck size={13} aria-hidden />
                          ) : (
                            <ShieldAlert size={13} aria-hidden />
                          )}
                          {vm.label}
                        </span>
                        <span
                          className="ms-mono"
                          title="Aggregated forensic risk score"
                          style={{
                            fontSize: 13,
                            fontWeight: 650,
                            color: "var(--ms-ink)",
                            padding: "2px 8px",
                            borderRadius: 6,
                            background: "var(--ms-surface-2)",
                            border: "1px solid var(--ms-border)",
                          }}
                        >
                          {activeResult.score.toFixed(3)}
                        </span>
                      </div>
                    </div>

                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        gap: 8,
                        paddingTop: 2,
                      }}
                    >
                      {[
                        { label: "pages", value: overview?.page_count ?? "—" },
                        { label: "figures", value: overview?.image_count ?? "—" },
                        { label: "tables", value: overview?.table_count ?? "—" },
                        { label: "issues", value: activeResult.issue_count },
                        { label: "findings", value: activeResult.finding_count },
                      ].map((stat) => (
                        <div
                          key={stat.label}
                          style={{
                            display: "inline-flex",
                            alignItems: "baseline",
                            gap: 5,
                            padding: "4px 10px",
                            borderRadius: 6,
                            background: "#f9fafb",
                            border: "1px solid var(--ms-border)",
                            fontSize: 12,
                          }}
                        >
                          <span
                            className="ms-mono"
                            style={{ fontWeight: 650, color: "var(--ms-ink)" }}
                          >
                            {stat.value}
                          </span>
                          <span className="ms-muted">{stat.label}</span>
                        </div>
                      ))}
                    </div>

                    {detectorErrors.length > 0 ? (
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 7,
                          padding: "6px 10px",
                          borderRadius: 6,
                          background: "var(--sev-medium-bg)",
                          border: "1px solid var(--sev-medium-border)",
                          color: "var(--sev-medium)",
                          fontSize: 12,
                        }}
                      >
                        <AlertTriangle size={14} style={{ flex: "none" }} aria-hidden />
                        <span>
                          {detectorErrors.length} detector warning
                          {detectorErrors.length === 1 ? "" : "s"}:{" "}
                          <span className="ms-mono">
                            {detectorErrors.map(([det]) => det).join(", ")}
                          </span>
                        </span>
                      </div>
                    ) : null}

                    <div
                      style={{
                        borderTop: "1px solid var(--ms-border)",
                        paddingTop: 10,
                      }}
                    >
                      <button
                        type="button"
                        onClick={() => setIssuesExpanded((prev) => !prev)}
                        aria-expanded={issuesExpanded}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          width: "100%",
                          padding: "2px 0",
                          border: "none",
                          background: "transparent",
                          cursor: "pointer",
                          font: "inherit",
                          fontSize: 12.5,
                          fontWeight: 650,
                          color: "var(--ms-ink-2)",
                          textAlign: "left",
                        }}
                      >
                        {issuesExpanded ? (
                          <ChevronDown size={14} aria-hidden />
                        ) : (
                          <ChevronRight size={14} aria-hidden />
                        )}
                        <span>
                          Prioritized Issues ({sortedIssues.length})
                        </span>
                      </button>

                      {issuesExpanded ? (
                        sortedIssues.length === 0 ? (
                          <p
                            className="ms-muted"
                            style={{ margin: "8px 0 2px", fontSize: 12.5 }}
                          >
                            No integrity issues were flagged in this screening run.
                          </p>
                        ) : (
                          <div
                            style={{
                              display: "flex",
                              flexDirection: "column",
                              gap: 6,
                              marginTop: 8,
                            }}
                          >
                            {visibleIssues.map((issue) => (
                              <button
                                key={issue.issue_id}
                                type="button"
                                onClick={() => onSelectIssue(issue)}
                                style={{
                                  display: "flex",
                                  alignItems: "center",
                                  gap: 8,
                                  width: "100%",
                                  padding: "8px 10px",
                                  borderRadius: 8,
                                  border: "1px solid var(--ms-border)",
                                  borderLeft: `3px solid var(--sev-${issue.severity})`,
                                  background: "#ffffff",
                                  cursor: "pointer",
                                  textAlign: "left",
                                  font: "inherit",
                                  transition: "background 110ms ease, border-color 110ms ease",
                                }}
                              >
                                <span
                                  className={`ms-badge ms-badge--${issue.severity}`}
                                  style={{ flex: "none" }}
                                >
                                  {issue.severity}
                                </span>
                                <span
                                  style={{
                                    flex: 1,
                                    minWidth: 0,
                                    fontWeight: 550,
                                    fontSize: 13,
                                    color: "var(--ms-ink)",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    whiteSpace: "nowrap",
                                  }}
                                  title={issue.title}
                                >
                                  {issue.title}
                                </span>
                                <span
                                  className="ms-mono ms-faint"
                                  style={{ fontSize: 11.5, flex: "none" }}
                                >
                                  {issue.primary_detector}
                                </span>
                                <span
                                  className="ms-mono ms-muted"
                                  style={{
                                    fontSize: 11.5,
                                    flex: "none",
                                    padding: "1px 6px",
                                    borderRadius: 999,
                                    background: "var(--ms-surface-2)",
                                  }}
                                >
                                  {issue.member_count}
                                </span>
                                <ChevronRight
                                  size={14}
                                  style={{ color: "var(--ms-faint)", flex: "none" }}
                                  aria-hidden
                                />
                              </button>
                            ))}

                            {sortedIssues.length > 5 ? (
                              <button
                                type="button"
                                className="ms-btn ms-btn--ghost"
                                onClick={() => setShowAllIssues((prev) => !prev)}
                                style={{
                                  alignSelf: "flex-start",
                                  padding: "4px 8px",
                                  fontSize: 12,
                                  color: "var(--ms-accent)",
                                }}
                              >
                                {showAllIssues
                                  ? "Show top 5 issues"
                                  : `Show all ${sortedIssues.length} issues`}
                              </button>
                            ) : null}
                          </div>
                        )
                      ) : null}
                    </div>

                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        gap: 6,
                        paddingTop: 6,
                        borderTop: "1px solid var(--ms-border)",
                      }}
                    >
                      {QUICK_PROMPTS.map((prompt) => (
                        <button
                          key={prompt}
                          type="button"
                          disabled={isAskingLive}
                          onClick={() => onRunQuickPrompt(prompt)}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 5,
                            padding: "5px 11px",
                            borderRadius: 999,
                            border: "1px solid var(--ms-border)",
                            background: "var(--ms-surface-2)",
                            color: "var(--ms-ink-2)",
                            font: "inherit",
                            fontSize: 12,
                            fontWeight: 500,
                            cursor: isAskingLive ? "not-allowed" : "pointer",
                            opacity: isAskingLive ? 0.55 : 1,
                          }}
                        >
                          <Sparkles
                            size={12}
                            style={{ color: "var(--ms-accent)" }}
                            aria-hidden
                          />
                          {prompt}
                        </button>
                      ))}
                    </div>
                  </>
                );
              })()}
            </section>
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
