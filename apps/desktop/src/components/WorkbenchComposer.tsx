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
import { getDetectorLabel, getSeverityLabel, getUiCopy } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import type { ManuSiftApiClient } from "@/lib/api";
import type {
  AggregatedIssue,
  ProbeResult,
  Severity,
  UiLanguage,
} from "@/lib/types";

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
  language?: UiLanguage;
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
  language = "en",
}: WorkbenchComposerProps): React.JSX.Element {
  const copy = getUiCopy(language);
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
      setProbeError(
        errorMessage(
          cause,
          language === "zh"
            ? "定向探针执行失败。"
            : "Targeted detector probe failed.",
        ),
      );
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
                aria-label={copy.composer.clearPdfAria}
                title={copy.composer.clearPdfAria}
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
            title={copy.composer.browsePdfTitle}
            className="rounded-full border-dashed border-input bg-background text-foreground/80 shadow-none hover:bg-accent"
          >
            <FolderOpen className="size-3" aria-hidden />
            {copy.composer.browsePdf}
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
              title={copy.composer.pathToggleTitle}
              className={cn(
                "rounded-full text-foreground/80 shadow-none",
                showPathInput && "border-border bg-secondary text-foreground",
              )}
            >
              <Link2 className="size-3" aria-hidden />
              {copy.composer.pathToggle}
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
                aria-label={
                  language === "zh"
                    ? `移除 ${basename(path)}`
                    : `Remove ${basename(path)}`
                }
                title={
                  language === "zh"
                    ? `移除 ${basename(path)}`
                    : `Remove ${basename(path)}`
                }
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
            title={copy.composer.sourceDataTitle}
            className="rounded-full border-dashed border-input bg-background text-foreground/80 shadow-none hover:bg-accent"
          >
            <Plus className="size-3" aria-hidden />
            {copy.composer.sourceData}
          </Button>

          {selectedIssue ? (
            <Badge
              variant="sevMedium"
              title={`${copy.composer.scopedPrefix}${language === "zh" ? "" : " "}${selectedIssue.title}`}
              className="ml-auto max-w-[290px] gap-1 py-0.5 pr-1 pl-2 text-[11.5px] font-medium tracking-normal normal-case"
            >
              <Target className="size-3 shrink-0" aria-hidden />
              <span className="truncate">
                {copy.composer.scopedPrefix}
                {language === "zh" ? "" : " "}
                {scopedTitle}
              </span>
              <button
                type="button"
                onClick={onClearSelectedIssue}
                aria-label={copy.composer.clearScopeAria}
                title={copy.composer.clearScopeAria}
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
              placeholder={copy.composer.pathPlaceholder}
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
                  ? copy.composer.placeholderScoped
                  : copy.composer.placeholderActive
                : copy.composer.placeholderIdle
            }
            className="max-h-[160px] min-h-[44px] resize-none border-0 bg-transparent px-0.5 py-1 text-[13px] leading-relaxed shadow-none focus-visible:border-transparent focus-visible:ring-0"
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 px-2.5 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <div
              role="group"
              aria-label={copy.composer.tierAria}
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
                        ? copy.composer.tierFastTitle
                        : copy.composer.tierFullTitle
                    }
                    className={cn(
                      "cursor-pointer rounded-full px-2.5 py-0.5 text-[11.5px] transition-colors disabled:cursor-not-allowed disabled:opacity-50",
                      active
                        ? "bg-background font-semibold text-foreground shadow-2xs"
                        : "font-medium text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {option === "fast"
                      ? copy.composer.tierFast
                      : copy.composer.tierFull}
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
                {copy.composer.cancel}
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
                    ? language === "zh"
                      ? `对 ${basename(pdfPath)} 运行${tier === "fast" ? copy.composer.tierFast : copy.composer.tierFull}排查`
                      : `Run ${tier} screening on ${basename(pdfPath)}`
                    : copy.composer.browsePdfTitle
                }
              >
                <Play className="size-3" aria-hidden />
                {copy.composer.screen}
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
                      ? copy.composer.probeDescription
                      : language === "zh"
                        ? "请先排查或选择一个论文案例，再运行定向探针"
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
                  {copy.composer.probeButton}
                </Button>
              </PopoverTrigger>

              <PopoverContent
                side="top"
                align="start"
                sideOffset={8}
                aria-label={copy.composer.probeTitle}
                className="flex w-[380px] max-w-[calc(100vw-32px)] flex-col gap-2.5 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-foreground">
                    <FlaskConical
                      className="size-3.5 text-primary"
                      aria-hidden
                    />
                    {copy.composer.probeTitle}
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    onClick={() => setProbeOpen(false)}
                    aria-label={
                      language === "zh"
                        ? "关闭定向探针弹窗"
                        : "Close probe popover"
                    }
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <X className="size-3.5" aria-hidden />
                  </Button>
                </div>

                <p className="text-[11.5px] leading-snug text-muted-foreground">
                  {copy.composer.probeDescription}
                </p>

                <div className="flex items-center gap-1.5">
                  <Select
                    value={effectiveDetector}
                    onValueChange={setProbeDetector}
                    disabled={probeLoading}
                  >
                    <SelectTrigger
                      size="xs"
                      aria-label={copy.composer.probeSelectPlaceholder}
                      className="min-w-0 flex-1 text-[11.5px]"
                    >
                      <SelectValue
                        placeholder={copy.composer.probeSelectPlaceholder}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {detectors.map((det) => (
                        <SelectItem
                          key={det}
                          value={det}
                          className="text-[11.5px]"
                        >
                          <span className="inline-flex max-w-[290px] items-center gap-1.5">
                            <span className="truncate font-medium">
                              {getDetectorLabel(det, language)}
                            </span>
                            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                              {det}
                            </span>
                          </span>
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
                    {probeLoading
                      ? copy.composer.probeRunning
                      : copy.composer.probeRun}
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
                          ? copy.composer.probeZeroReparse
                          : language === "zh"
                            ? `${probeResult.parse_pdf_calls} 次重解析`
                            : `${probeResult.parse_pdf_calls} re-parse${probeResult.parse_pdf_calls === 1 ? "" : "s"}`}
                      </Badge>

                      <Badge
                        variant={probeResult.cache_hit ? "sevLow" : "sevInfo"}
                        className="tracking-normal normal-case"
                      >
                        {probeResult.cache_hit
                          ? copy.composer.probeCacheHit
                          : copy.composer.probeNoCacheHit}
                      </Badge>

                      <Badge variant="duration">
                        {formatMs(probeResult.duration_ms)}
                      </Badge>
                    </div>

                    {probeResult.findings.length === 0 ? (
                      <p className="text-[11.5px] text-muted-foreground">
                        {copy.composer.probeNoFindings}{" "}
                        <span className="font-medium text-foreground">
                          {getDetectorLabel(probeResult.detector, language)}
                        </span>{" "}
                        <span className="font-mono text-[10.5px] text-muted-foreground">
                          ({probeResult.detector})
                        </span>
                        {language === "zh" ? "。" : "."}
                      </p>
                    ) : (
                      <div className="flex max-h-[190px] flex-col gap-1 overflow-y-auto">
                        {probeResult.findings.map((finding) => (
                          <button
                            key={finding.finding_id}
                            type="button"
                            onClick={() => onSelectFindingId(finding.finding_id)}
                            title={
                              language === "zh"
                                ? `检视 ${finding.finding_id}：${finding.title}`
                                : `Inspect ${finding.finding_id}: ${finding.title}`
                            }
                            className={cn(
                              "flex w-full cursor-pointer items-center gap-1.5 rounded-md border border-border border-l-[3px] bg-background px-2 py-1.5 text-left text-[11.5px] transition-colors hover:border-input hover:bg-muted/60 focus-visible:outline-2 focus-visible:outline-ring",
                              severityLeftBorderClass(finding.severity),
                            )}
                          >
                            <Badge
                              variant={severityBadgeVariant(finding.severity)}
                              className="px-1.5 py-0 text-[9.5px] leading-4"
                            >
                              {getSeverityLabel(finding.severity, language)}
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
                  ? copy.composer.modeLlmTitle
                  : copy.composer.modeOfflineTitle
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
                  {copy.composer.modeLlm}
                </>
              ) : (
                <>
                  <Terminal className="size-3" aria-hidden />
                  {copy.composer.modeOffline}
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
                {copy.composer.stop}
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
                    ? language === "zh"
                      ? "发送有据可查的取证问题"
                      : "Send grounded forensic question"
                    : activeJobId
                      ? language === "zh"
                        ? "输入问题后发送"
                        : "Type a question to send"
                      : language === "zh"
                        ? "请先排查或选择一个案例"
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
                {copy.composer.send}
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
