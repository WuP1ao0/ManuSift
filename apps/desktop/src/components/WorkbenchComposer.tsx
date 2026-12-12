import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import {
  ArrowUp,
  FileSearch,
  FileSpreadsheet,
  FileText,
  FlaskConical,
  FolderOpen,
  Link2,
  Loader2,
  Play,
  Plus,
  Sparkles,
  Square,
  Target,
  Terminal,
  X,
  Zap,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type { ManuSiftApiClient } from "@/lib/api";
import type { AggregatedIssue, ProbeResult, Severity } from "@/lib/types";

export interface WorkbenchComposerProps {
  api: ManuSiftApiClient | null;
  isTauri: boolean;
  pdfPath: string;
  onPdfPathChange: (path: string) => void;
  companionPaths: string[];
  onCompanionPathsChange: (paths: string[]) => void;
  tier: "fast" | "full";
  onTierChange: (tier: "fast" | "full") => void;
  isRunning: boolean;
  onStartScreen: () => void;
  onCancelScreen: () => void;
  onPickPdf: () => void;
  onPickCompanions: () => void;
  activeJobId: string | null;
  activeDocHash: string | null;
  selectedIssue: AggregatedIssue | null;
  onClearSelectedIssue: () => void;
  useLlm: boolean;
  onUseLlmChange: (useLlm: boolean) => void;
  isAsking: boolean;
  onAsk: (question: string) => void;
  onCancelTurn: () => void;
  availableDetectors: string[];
  onSelectFindingId: (findingId: string) => void;
}

const FALLBACK_DETECTORS = [
  "image_dup",
  "table_relationships",
  "stat_pvalue",
  "text_tortured_phrases",
] as const;

type SeverityBadgeVariant = "sevHigh" | "sevMedium" | "sevLow" | "sevInfo";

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

function basename(path: string): string {
  const parts = path.split(/[\\/]/).filter((part) => part.length > 0);
  return parts.length > 0 ? parts[parts.length - 1] : path;
}

function formatMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) {
    return "—";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  return `${(ms / 1000).toFixed(2)} s`;
}

function errorMessage(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback;
}

export function WorkbenchComposer({
  api,
  isTauri,
  pdfPath,
  onPdfPathChange,
  companionPaths,
  onCompanionPathsChange,
  tier,
  onTierChange,
  isRunning,
  onStartScreen,
  onCancelScreen,
  onPickPdf,
  onPickCompanions,
  activeJobId,
  activeDocHash,
  selectedIssue,
  onClearSelectedIssue,
  useLlm,
  onUseLlmChange,
  isAsking,
  onAsk,
  onCancelTurn,
  availableDetectors,
  onSelectFindingId,
}: WorkbenchComposerProps): React.JSX.Element {
  const [draft, setDraft] = useState("");
  const [showPathInput, setShowPathInput] = useState(false);

  const [probeOpen, setProbeOpen] = useState(false);
  const [probeDetector, setProbeDetector] = useState("");
  const [probeResult, setProbeResult] = useState<ProbeResult | null>(null);
  const [probeLoading, setProbeLoading] = useState(false);
  const [probeError, setProbeError] = useState<string | null>(null);

  const probeSeqRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    probeSeqRef.current += 1;
    setProbeResult(null);
    setProbeError(null);
    setProbeLoading(false);
    if (!activeDocHash) {
      setProbeOpen(false);
    }
  }, [activeDocHash]);

  const filteredDetectors = availableDetectors.filter(
    (d) => d.trim().length > 0,
  );
  const detectors =
    filteredDetectors.length > 0
      ? filteredDetectors
      : [...FALLBACK_DETECTORS];
  const effectiveDetector = detectors.includes(probeDetector)
    ? probeDetector
    : (detectors[0] ?? "");

  const canScreen = pdfPath.trim().length > 0 && api !== null;
  const canProbe = Boolean(activeDocHash && api);
  const canSubmitQuestion = Boolean(
    activeJobId && api && !isAsking && draft.trim().length > 0,
  );

  const submitDraft = (): void => {
    const trimmed = draft.trim();
    if (!activeJobId || !api || isAsking || !trimmed) {
      return;
    }
    onAsk(trimmed);
    setDraft("");
  };

  const handleTextareaKeyDown = (
    event: KeyboardEvent<HTMLTextAreaElement>,
  ): void => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      if (!isAsking && activeJobId && draft.trim().length > 0) {
        submitDraft();
      }
    }
  };

  const handleRemoveCompanion = (targetPath: string): void => {
    onCompanionPathsChange(companionPaths.filter((p) => p !== targetPath));
  };

  const handleRunProbe = async (): Promise<void> => {
    if (!api || !activeDocHash || !effectiveDetector || probeLoading) {
      return;
    }
    const seq = ++probeSeqRef.current;
    setProbeLoading(true);
    setProbeError(null);
    try {
      const result = await api.probeDocument(activeDocHash, {
        detector: effectiveDetector,
      });
      if (!mountedRef.current || probeSeqRef.current !== seq) {
        return;
      }
      setProbeResult(result);
    } catch (cause: unknown) {
      if (!mountedRef.current || probeSeqRef.current !== seq) {
        return;
      }
      setProbeResult(null);
      setProbeError(errorMessage(cause, "Targeted detector probe failed."));
    } finally {
      if (mountedRef.current && probeSeqRef.current === seq) {
        setProbeLoading(false);
      }
    }
  };

  const scopedTitle = selectedIssue
    ? selectedIssue.title.length > 36
      ? `${selectedIssue.title.slice(0, 36)}…`
      : selectedIssue.title
    : "";

  return (
    <div className="shrink-0 bg-gradient-to-t from-background via-background/95 to-transparent px-5 pt-2 pb-3.5">
      <div className="mx-auto flex max-w-[780px] flex-col rounded-xl border border-input bg-background shadow-xs transition focus-within:border-primary focus-within:ring-2 focus-within:ring-ring/15">
        <div className="flex flex-wrap items-center gap-1.5 px-3 pt-2.5 pb-1">
          {pdfPath.trim() ? (
            <span
              title={pdfPath}
              className="inline-flex max-w-[260px] items-center gap-1.5 rounded-full border border-sev-low-border bg-sev-low-bg py-0.5 pr-1 pl-2.5 text-[11.5px] font-medium text-primary"
            >
              <FileText className="size-3 shrink-0" aria-hidden />
              <span className="truncate font-mono">{basename(pdfPath)}</span>
              <button
                type="button"
                disabled={isRunning}
                onClick={() => onPdfPathChange("")}
                aria-label="Clear PDF path"
                title="Remove PDF"
                className="inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-full text-primary/70 transition-colors hover:bg-primary/10 hover:text-primary disabled:pointer-events-none disabled:opacity-40"
              >
                <X className="size-3" aria-hidden />
              </button>
            </span>
          ) : null}

          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={isRunning}
            onClick={onPickPdf}
            title="Choose a manuscript PDF"
            className="rounded-full border-dashed border-input bg-background text-foreground/80 shadow-none hover:bg-accent"
          >
            <FolderOpen className="size-3" aria-hidden />
            Browse PDF
          </Button>

          {!isTauri ? (
            <Button
              type="button"
              variant="outline"
              size="xs"
              data-testid="composer-path-toggle"
              data-active={showPathInput ? "true" : "false"}
              aria-expanded={showPathInput}
              disabled={isRunning}
              onClick={() => setShowPathInput((prev) => !prev)}
              title="Paste a local PDF path (browser mode)"
              className={cn(
                "rounded-full text-foreground/80 shadow-none",
                showPathInput && "border-border bg-secondary text-foreground",
              )}
            >
              <Link2 className="size-3" aria-hidden />
              Path
            </Button>
          ) : null}

          {companionPaths.map((path) => (
            <span
              key={path}
              title={path}
              className="inline-flex max-w-[240px] items-center gap-1.5 rounded-full border border-border bg-secondary py-0.5 pr-1 pl-2.5 text-[11.5px] text-foreground/80"
            >
              <FileSpreadsheet
                className="size-3 shrink-0 text-muted-foreground"
                aria-hidden
              />
              <span className="truncate font-mono">{basename(path)}</span>
              <button
                type="button"
                disabled={isRunning}
                onClick={() => handleRemoveCompanion(path)}
                aria-label={`Remove ${basename(path)}`}
                title={`Remove ${basename(path)}`}
                className="inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-border/60 hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
              >
                <X className="size-3" aria-hidden />
              </button>
            </span>
          ))}

          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={isRunning}
            onClick={onPickCompanions}
            title="Attach companion Source Data (.xlsx, .csv, etc.)"
            className="rounded-full border-dashed border-input bg-background text-foreground/80 shadow-none hover:bg-accent"
          >
            <Plus className="size-3" aria-hidden />
            Source Data
          </Button>

          {selectedIssue ? (
            <Badge
              variant="sevMedium"
              title={`Scoped to issue: ${selectedIssue.title}`}
              className="ml-auto max-w-[290px] gap-1 py-0.5 pr-1 pl-2 text-[11.5px] font-medium tracking-normal normal-case"
            >
              <Target className="size-3 shrink-0" aria-hidden />
              <span className="truncate">Scoped: {scopedTitle}</span>
              <button
                type="button"
                onClick={onClearSelectedIssue}
                aria-label="Clear scoped issue"
                title="Clear issue scope"
                className="inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-full text-sev-medium/80 transition-colors hover:bg-sev-medium/10 hover:text-sev-medium"
              >
                <X className="size-3" aria-hidden />
              </button>
            </Badge>
          ) : null}
        </div>

        {!isTauri && showPathInput ? (
          <div className="px-3 pt-1 pb-0.5">
            <Input
              type="text"
              data-testid="composer-path-input"
              value={pdfPath}
              disabled={isRunning}
              onChange={(event) => onPdfPathChange(event.target.value)}
              placeholder="Paste local PDF path, e.g. D:\papers\manuscript.pdf"
              className="h-7 font-mono text-xs"
            />
          </div>
        ) : null}

        <div className="px-3 py-1">
          <Textarea
            data-testid="composer-input"
            rows={2}
            value={draft}
            disabled={!activeJobId}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={handleTextareaKeyDown}
            placeholder={
              activeJobId
                ? selectedIssue
                  ? "Ask a grounded forensic question about this scoped issue… (Enter to send)"
                  : "Ask a grounded forensic question about this manuscript… (Enter to send)"
                : "Attach or drop a PDF to screen, or select a case to ask grounded forensic questions…"
            }
            className="max-h-[160px] min-h-[44px] resize-none border-0 bg-transparent px-0.5 py-1 text-[13px] leading-relaxed shadow-none focus-visible:border-transparent focus-visible:ring-0"
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 px-2.5 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <div
              role="group"
              aria-label="Screening tier"
              className="inline-flex items-center rounded-full border border-border bg-secondary p-0.5"
            >
              {(["fast", "full"] as const).map((option) => {
                const active = tier === option;
                return (
                  <button
                    key={option}
                    type="button"
                    aria-pressed={active}
                    disabled={isRunning}
                    onClick={() => onTierChange(option)}
                    title={
                      option === "fast"
                        ? "Fast tier — quick forensic detectors"
                        : "Full tier — complete forensic suite"
                    }
                    className={cn(
                      "cursor-pointer rounded-full px-2.5 py-0.5 text-[11.5px] transition-colors disabled:cursor-not-allowed disabled:opacity-50",
                      active
                        ? "bg-background font-semibold text-foreground shadow-2xs"
                        : "font-medium text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {option === "fast" ? "Fast" : "Full"}
                  </button>
                );
              })}
            </div>

            {isRunning ? (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                data-testid="composer-screen-btn"
                onClick={onCancelScreen}
              >
                <Square className="size-3" aria-hidden />
                Cancel
              </Button>
            ) : (
              <Button
                type="button"
                variant={canScreen && !activeJobId ? "default" : "outline"}
                size="sm"
                data-testid="composer-screen-btn"
                disabled={!canScreen}
                onClick={onStartScreen}
                title={
                  canScreen
                    ? `Run ${tier} screening on ${basename(pdfPath)}`
                    : "Attach a PDF to run screening"
                }
              >
                <Play className="size-3" aria-hidden />
                Screen
              </Button>
            )}

            <Popover
              open={probeOpen && canProbe}
              onOpenChange={(open) => setProbeOpen(canProbe ? open : false)}
            >
              <PopoverTrigger asChild>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  data-testid="probe-popover-btn"
                  data-active={probeOpen && canProbe ? "true" : "false"}
                  disabled={!canProbe}
                  title={
                    canProbe
                      ? "Run a single detector against the cached document parse (0 re-parses)"
                      : "Screen or select a manuscript first to run a targeted probe"
                  }
                  className={cn(
                    "text-[11.5px]",
                    probeOpen && canProbe && "bg-secondary",
                  )}
                >
                  <FlaskConical
                    className={cn("size-3.5", canProbe && "text-primary")}
                    aria-hidden
                  />
                  Probe (0 Re-parse)
                </Button>
              </PopoverTrigger>

              <PopoverContent
                side="top"
                align="start"
                sideOffset={8}
                aria-label="Targeted Detector Probe"
                className="flex w-[380px] max-w-[calc(100vw-32px)] flex-col gap-2.5 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-foreground">
                    <FlaskConical
                      className="size-3.5 text-primary"
                      aria-hidden
                    />
                    Targeted Probe (0 Re-parse)
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    onClick={() => setProbeOpen(false)}
                    aria-label="Close probe popover"
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <X className="size-3.5" aria-hidden />
                  </Button>
                </div>

                <p className="text-[11.5px] leading-snug text-muted-foreground">
                  Run one detector directly against the cached parse without
                  re-parsing the PDF.
                </p>

                <div className="flex items-center gap-1.5">
                  <Select
                    value={effectiveDetector}
                    onValueChange={setProbeDetector}
                    disabled={probeLoading}
                  >
                    <SelectTrigger
                      size="xs"
                      aria-label="Detector"
                      className="min-w-0 flex-1 font-mono text-[11.5px]"
                    >
                      <SelectValue placeholder="Select detector" />
                    </SelectTrigger>
                    <SelectContent>
                      {detectors.map((det) => (
                        <SelectItem
                          key={det}
                          value={det}
                          className="font-mono text-[11.5px]"
                        >
                          {det}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>

                  <Button
                    type="button"
                    variant="default"
                    size="xs"
                    disabled={!effectiveDetector || probeLoading}
                    onClick={() => void handleRunProbe()}
                    className="h-6 px-2.5 text-[11.5px]"
                  >
                    {probeLoading ? (
                      <Loader2 className="size-3 animate-spin" aria-hidden />
                    ) : (
                      <Zap className="size-3" aria-hidden />
                    )}
                    {probeLoading ? "Probing…" : "Run Probe"}
                  </Button>
                </div>

                {probeError ? (
                  <div
                    role="alert"
                    className="rounded-md border border-sev-high-border bg-sev-high-bg px-2.5 py-1.5 font-mono text-[11px] break-words text-sev-high"
                  >
                    {probeError}
                  </div>
                ) : null}

                {probeResult ? (
                  <div className="flex flex-col gap-2 border-t border-border pt-2.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge
                        variant="duration"
                        className="font-semibold"
                        title={`parse_pdf_calls: ${probeResult.parse_pdf_calls}`}
                      >
                        <Zap className="size-2.5" aria-hidden />
                        {probeResult.parse_pdf_calls === 0
                          ? "0 re-parses"
                          : `${probeResult.parse_pdf_calls} re-parse${probeResult.parse_pdf_calls === 1 ? "" : "s"}`}
                      </Badge>

                      <Badge
                        variant={probeResult.cache_hit ? "sevLow" : "sevInfo"}
                        className="tracking-normal normal-case"
                      >
                        {probeResult.cache_hit ? "cache hit" : "no cache hit"}
                      </Badge>

                      <Badge variant="duration">
                        {formatMs(probeResult.duration_ms)}
                      </Badge>
                    </div>

                    {probeResult.findings.length === 0 ? (
                      <p className="text-[11.5px] text-muted-foreground">
                        No findings reported by{" "}
                        <span className="font-mono text-foreground">
                          {probeResult.detector}
                        </span>
                        .
                      </p>
                    ) : (
                      <div className="flex max-h-[190px] flex-col gap-1 overflow-y-auto">
                        {probeResult.findings.map((finding) => (
                          <button
                            key={finding.finding_id}
                            type="button"
                            onClick={() => onSelectFindingId(finding.finding_id)}
                            title={`Inspect ${finding.finding_id}: ${finding.title}`}
                            className={cn(
                              "flex w-full cursor-pointer items-center gap-1.5 rounded-md border border-border border-l-[3px] bg-background px-2 py-1.5 text-left text-[11.5px] transition-colors hover:border-input hover:bg-muted/60 focus-visible:outline-2 focus-visible:outline-ring",
                              severityLeftBorderClass(finding.severity),
                            )}
                          >
                            <Badge
                              variant={severityBadgeVariant(finding.severity)}
                              className="px-1.5 py-0 text-[9.5px] leading-4"
                            >
                              {finding.severity}
                            </Badge>
                            <span className="min-w-0 flex-1 truncate font-medium text-foreground">
                              {finding.title}
                            </span>
                            <FileSearch
                              className="size-3 shrink-0 text-primary"
                              aria-hidden
                            />
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ) : null}
              </PopoverContent>
            </Popover>
          </div>

          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="composer-llm-toggle"
              aria-pressed={useLlm}
              disabled={isAsking}
              onClick={() => onUseLlmChange(!useLlm)}
              title={
                useLlm
                  ? "LLM mode (requires API key): streams thinking trace when present + tool traces + LLM narrative. Click to switch to Offline."
                  : "Offline deterministic mode (no API key): shows read-only tool call traces only, never a thinking trace. Click to switch to LLM (requires API key)."
              }
              className={cn(
                "rounded-full px-2.5 text-[11.5px] font-semibold shadow-none",
                useLlm
                  ? "border-sev-low-border bg-sev-low-bg text-primary hover:bg-[#dceef8] hover:text-primary"
                  : "border-border bg-secondary text-foreground/80 hover:bg-accent",
              )}
            >
              {useLlm ? (
                <>
                  <Sparkles className="size-3" aria-hidden />
                  LLM
                </>
              ) : (
                <>
                  <Terminal className="size-3" aria-hidden />
                  Offline
                </>
              )}
            </Button>

            {isAsking ? (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                data-testid="composer-send-btn"
                onClick={onCancelTurn}
                className="rounded-full px-3 text-[12px]"
              >
                <Square className="size-3" aria-hidden />
                Stop
              </Button>
            ) : (
              <Button
                type="button"
                variant="default"
                size="sm"
                data-testid="composer-send-btn"
                disabled={!canSubmitQuestion}
                onClick={submitDraft}
                title={
                  canSubmitQuestion
                    ? "Send grounded forensic question"
                    : activeJobId
                      ? "Type a question to send"
                      : "Screen or select a case first"
                }
                className={cn(
                  "rounded-full px-3 text-[12px] font-semibold",
                  canSubmitQuestion
                    ? "bg-foreground text-background hover:bg-foreground/90"
                    : "bg-secondary text-muted-foreground",
                )}
              >
                <ArrowUp className="size-3.5" aria-hidden />
                Send
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
