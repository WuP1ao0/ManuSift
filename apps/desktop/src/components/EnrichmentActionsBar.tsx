import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  BookX,
  ChevronDown,
  ChevronRight,
  FileSearch,
  Images,
  Loader2,
  ScanEye,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { Switch } from "@/components/ui/switch";
import type { ManuSiftApiClient } from "@/lib/api";
import {
  localizeCitationSource,
  localizeFindingTitle,
  localizeLocation,
  localizeVlmAction,
  localizeVlmClassification,
} from "@/lib/forensicTranslate";
import {
  getDetectorLabel,
  getSeverityLabel,
  getUiCopy,
  getVerdictLabel,
} from "@/lib/i18n";
import { formatPageLabel } from "@/lib/pages";
import type {
  CitationCheckResponse,
  CrossPaperCheckResponse,
  Severity,
  UiLanguage,
  VlmAction,
  VlmVerifyResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";

export interface EnrichmentActionsBarProps {
  api: ManuSiftApiClient | null;
  jobId: string;
  docHash: string;
  language: UiLanguage;
  onSelectFindingId: (findingId: string) => void;
  onJumpToPage?: (page: number) => void;
  onRefreshActiveJob?: () => void;
}

interface AsyncSlot<T> {
  loading: boolean;
  data: T | null;
  error: string | null;
  open: boolean;
}

function emptySlot<T>(): AsyncSlot<T> {
  return {
    loading: false,
    data: null,
    error: null,
    open: true,
  };
}

function isAbortLikeError(err: unknown): boolean {
  if (err instanceof DOMException) {
    return err.name === "AbortError" || err.name === "TimeoutError";
  }
  if (err instanceof Error && err.name === "AbortError") {
    return true;
  }
  return false;
}

function formatErrorReason(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message.trim().length > 0) {
    return err.message.trim();
  }
  if (typeof err === "string" && err.trim().length > 0) {
    return err.trim();
  }
  return fallback;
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

function vlmActionDotClass(action: VlmAction): string {
  switch (action) {
    case "promote_to_high":
      return "bg-sev-high";
    case "keep_medium":
      return "bg-sev-medium";
    case "demote_to_info":
      return "bg-sev-info";
  }
}

function formatFindingIdShort(findingId: string): string {
  return findingId.length > 22 ? `${findingId.slice(0, 20)}…` : findingId;
}

function MontageThumbnail({
  api,
  relPath,
  alt,
  language,
  onClick,
}: {
  api: ManuSiftApiClient | null;
  relPath: string | null | undefined;
  alt: string;
  language: UiLanguage;
  onClick?: () => void;
}): React.JSX.Element | null {
  const copy = getUiCopy(language);
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!api || !relPath) {
      setUrl(null);
      setFailed(false);
      return;
    }
    let cancelled = false;
    setUrl(null);
    setFailed(false);

    api
      .fetchArtifactObjectUrl(relPath)
      .then((objectUrl) => {
        if (!cancelled) {
          setUrl(objectUrl);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setFailed(true);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [api, relPath]);

  if (!relPath) {
    return null;
  }

  return (
    <button
      type="button"
      onClick={onClick}
      title={alt}
      className="group relative flex h-14 w-24 shrink-0 cursor-pointer items-center justify-center overflow-hidden rounded border border-border bg-background transition-colors hover:border-foreground/40 focus-visible:outline-2 focus-visible:outline-ring"
    >
      {url ? (
        <img
          src={url}
          alt={alt}
          className="h-full w-full object-contain"
          loading="lazy"
        />
      ) : failed ? (
        <span className="px-1 text-center text-[10px] text-muted-foreground">
          {language === "zh" ? "预览不可用" : "No preview"}
        </span>
      ) : (
        <span className="inline-flex items-center gap-1 text-[10px] text-muted-foreground">
          <Loader2 className="size-3 animate-spin" aria-hidden />
          <span className="sr-only">{copy.tableViewer.loadingInline}</span>
        </span>
      )}
    </button>
  );
}

export function EnrichmentActionsBar({
  api,
  jobId,
  docHash,
  language,
  onSelectFindingId,
  onJumpToPage,
  onRefreshActiveJob,
}: EnrichmentActionsBarProps): React.JSX.Element {
  const copy = getUiCopy(language);
  const colon = language === "zh" ? "：" : ": ";
  const listSep = language === "zh" ? "、" : ", ";

  const [allowNetwork, setAllowNetwork] = useState(false);
  const [vlm, setVlm] = useState<AsyncSlot<VlmVerifyResponse>>(emptySlot);
  const [crossPaper, setCrossPaper] =
    useState<AsyncSlot<CrossPaperCheckResponse>>(emptySlot);
  const [citation, setCitation] =
    useState<AsyncSlot<CitationCheckResponse>>(emptySlot);

  const vlmSeqRef = useRef(0);
  const crossSeqRef = useRef(0);
  const citationSeqRef = useRef(0);

  const vlmAbortRef = useRef<AbortController | null>(null);
  const crossAbortRef = useRef<AbortController | null>(null);
  const citationAbortRef = useRef<AbortController | null>(null);

  const abortAll = useCallback((): void => {
    vlmSeqRef.current += 1;
    crossSeqRef.current += 1;
    citationSeqRef.current += 1;
    vlmAbortRef.current?.abort();
    crossAbortRef.current?.abort();
    citationAbortRef.current?.abort();
    vlmAbortRef.current = null;
    crossAbortRef.current = null;
    citationAbortRef.current = null;
  }, []);

  useEffect(() => {
    abortAll();
    setVlm(emptySlot());
    setCrossPaper(emptySlot());
    setCitation(emptySlot());
  }, [jobId, docHash, abortAll]);

  useEffect(() => {
    return () => {
      abortAll();
    };
  }, [abortAll]);

  const handleRunVlmVerify = useCallback(async (): Promise<void> => {
    if (!api || !jobId) {
      return;
    }
    vlmAbortRef.current?.abort();
    const controller = new AbortController();
    vlmAbortRef.current = controller;
    const seq = ++vlmSeqRef.current;

    setVlm((prev) => ({
      ...prev,
      loading: true,
      error: null,
      open: true,
    }));

    try {
      const res = await api.vlmVerifyJob(jobId, {}, controller.signal);
      if (seq !== vlmSeqRef.current || controller.signal.aborted) {
        return;
      }
      setVlm({
        loading: false,
        data: res,
        error: null,
        open: true,
      });
      if (
        res.mode === "vlm_verified" &&
        (res.new_verdict !== res.prior_verdict ||
          res.new_score !== res.prior_score)
      ) {
        onRefreshActiveJob?.();
      }
    } catch (err) {
      if (
        seq !== vlmSeqRef.current ||
        controller.signal.aborted ||
        isAbortLikeError(err)
      ) {
        return;
      }
      setVlm((prev) => ({
        ...prev,
        loading: false,
        error: formatErrorReason(err, copy.banners.unknownError),
        open: true,
      }));
    }
  }, [api, jobId, onRefreshActiveJob, copy.banners.unknownError]);

  const handleRunCrossPaper = useCallback(async (): Promise<void> => {
    if (!api || !docHash) {
      return;
    }
    crossAbortRef.current?.abort();
    const controller = new AbortController();
    crossAbortRef.current = controller;
    const seq = ++crossSeqRef.current;

    setCrossPaper((prev) => ({
      ...prev,
      loading: true,
      error: null,
      open: true,
    }));

    try {
      const res = await api.crossPaperCheck(docHash, {}, controller.signal);
      if (seq !== crossSeqRef.current || controller.signal.aborted) {
        return;
      }
      setCrossPaper({
        loading: false,
        data: res,
        error: null,
        open: true,
      });
    } catch (err) {
      if (
        seq !== crossSeqRef.current ||
        controller.signal.aborted ||
        isAbortLikeError(err)
      ) {
        return;
      }
      setCrossPaper((prev) => ({
        ...prev,
        loading: false,
        error: formatErrorReason(err, copy.banners.unknownError),
        open: true,
      }));
    }
  }, [api, docHash, copy.banners.unknownError]);

  const handleRunCitationCheck = useCallback(async (): Promise<void> => {
    if (!api || !docHash) {
      return;
    }
    citationAbortRef.current?.abort();
    const controller = new AbortController();
    citationAbortRef.current = controller;
    const seq = ++citationSeqRef.current;

    setCitation((prev) => ({
      ...prev,
      loading: true,
      error: null,
      open: true,
    }));

    try {
      const res = await api.citationCheck(
        docHash,
        { allow_network: allowNetwork },
        controller.signal,
      );
      if (seq !== citationSeqRef.current || controller.signal.aborted) {
        return;
      }
      setCitation({
        loading: false,
        data: res,
        error: null,
        open: true,
      });
    } catch (err) {
      if (
        seq !== citationSeqRef.current ||
        controller.signal.aborted ||
        isAbortLikeError(err)
      ) {
        return;
      }
      setCitation((prev) => ({
        ...prev,
        loading: false,
        error: formatErrorReason(err, copy.banners.unknownError),
        open: true,
      }));
    }
  }, [api, docHash, allowNetwork, copy.banners.unknownError]);

  const disabled = !api;
  const showVlmCard = vlm.loading || vlm.data !== null || vlm.error !== null;
  const showCrossCard =
    crossPaper.loading || crossPaper.data !== null || crossPaper.error !== null;
  const showCitationCard =
    citation.loading || citation.data !== null || citation.error !== null;

  const networkToggleShortLabel = language === "zh" ? "联网" : "Crossref";

  return (
    <div
      data-testid="enrichment-actions-bar"
      aria-label={copy.enrichment.panelTitle}
      className="flex flex-col gap-2"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-0.5 text-[10.5px] font-semibold tracking-[0.04em] text-muted-foreground uppercase">
          {copy.enrichment.panelTitle}
        </span>

        <Button
          type="button"
          variant="outline"
          size="xs"
          data-testid="btn-vlm-verify"
          disabled={disabled || vlm.loading}
          title={copy.enrichment.vlmDescription}
          onClick={() => void handleRunVlmVerify()}
          className="h-6.5 rounded-md border-border bg-background px-2 text-[11.5px] font-medium text-foreground shadow-none hover:bg-muted"
        >
          {vlm.loading ? (
            <Loader2 className="size-3 animate-spin" aria-hidden />
          ) : (
            <ScanEye
              className="size-3 text-foreground-secondary"
              aria-hidden
            />
          )}
          <span>{copy.enrichment.vlmTitle}</span>
        </Button>

        <Button
          type="button"
          variant="outline"
          size="xs"
          data-testid="btn-cross-paper"
          disabled={disabled || crossPaper.loading}
          title={copy.enrichment.crossPaperDescription}
          onClick={() => void handleRunCrossPaper()}
          className="h-6.5 rounded-md border-border bg-background px-2 text-[11.5px] font-medium text-foreground shadow-none hover:bg-muted"
        >
          {crossPaper.loading ? (
            <Loader2 className="size-3 animate-spin" aria-hidden />
          ) : (
            <Images
              className="size-3 text-foreground-secondary"
              aria-hidden
            />
          )}
          <span>{copy.enrichment.crossPaperTitle}</span>
        </Button>

        <div className="inline-flex items-center gap-1.5 rounded-md border border-border bg-background pr-2">
          <Button
            type="button"
            variant="ghost"
            size="xs"
            data-testid="btn-citation-check"
            disabled={disabled || citation.loading}
            title={copy.enrichment.citationDescription}
            onClick={() => void handleRunCitationCheck()}
            className="h-6.5 rounded-r-none border-r border-border px-2 text-[11.5px] font-medium text-foreground shadow-none hover:bg-muted"
          >
            {citation.loading ? (
              <Loader2 className="size-3 animate-spin" aria-hidden />
            ) : (
              <BookX
                className="size-3 text-foreground-secondary"
                aria-hidden
              />
            )}
            <span>{copy.enrichment.citationTitle}</span>
          </Button>

          <label
            title={copy.enrichment.citationAllowNetworkHint}
            className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-foreground-secondary select-none"
          >
            <Switch
              size="sm"
              checked={allowNetwork}
              disabled={disabled || citation.loading}
              aria-label={copy.enrichment.citationAllowNetwork}
              data-testid="toggle-citation-network"
              onCheckedChange={setAllowNetwork}
            />
            <span>{networkToggleShortLabel}</span>
          </label>
        </div>
      </div>

      {showVlmCard ? (
        <Collapsible
          open={vlm.open}
          onOpenChange={(open) => setVlm((prev) => ({ ...prev, open }))}
        >
          <div
            data-testid="vlm-verify-result"
            className="rounded-lg border border-border bg-muted/60 p-3"
          >
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className="flex w-full cursor-pointer flex-wrap items-center justify-between gap-x-2 gap-y-1 text-left text-[12px] font-semibold text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
              >
                <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                  {vlm.open ? (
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
                  <ScanEye
                    className="size-3.5 shrink-0 text-foreground-secondary"
                    aria-hidden
                  />
                  <span>{copy.enrichment.vlmTitle}</span>
                </span>
                {vlm.data ? (
                  <span className="min-w-0 font-mono text-[11px] font-normal text-muted-foreground tabular-nums">
                    {copy.enrichment.vlmCandidatesPrepared(
                      vlm.data.candidates_prepared,
                    )}
                  </span>
                ) : null}
              </button>
            </CollapsibleTrigger>

            <CollapsibleContent className="mt-2.5 flex flex-col gap-2">
              {vlm.loading ? (
                <div className="inline-flex items-center gap-2 text-[12px] text-muted-foreground">
                  <Loader2 className="size-3.5 animate-spin" aria-hidden />
                  <span>{copy.enrichment.vlmRunning}</span>
                </div>
              ) : null}

              {vlm.error ? (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-sev-high"
                >
                  <AlertCircle
                    className="mt-0.5 size-3.5 shrink-0"
                    aria-hidden
                  />
                  <span className="break-words">
                    {copy.enrichment.vlmError(vlm.error)}
                  </span>
                </div>
              ) : null}

              {vlm.data ? (
                vlm.data.mode === "unconfigured_offline" ? (
                  <div className="flex flex-col gap-2">
                    <div className="flex items-start gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-foreground-secondary">
                      <span
                        aria-hidden
                        className="mt-1.5 size-1.5 shrink-0 rounded-full bg-sev-medium"
                      />
                      <span>{copy.enrichment.vlmOfflineNotice}</span>
                    </div>

                    {(vlm.data.candidates ?? []).length === 0 ? (
                      <p className="text-[11.5px] text-muted-foreground">
                        {copy.enrichment.vlmEmpty}
                      </p>
                    ) : (
                      <div className="flex flex-col gap-1.5">
                        {(vlm.data.candidates ?? []).map((cand) => {
                          const localizedTitle = localizeFindingTitle(
                            cand.title,
                            language,
                          );
                          const localizedLoc = localizeLocation(
                            cand.location,
                            language,
                          );
                          const detLabel = getDetectorLabel(
                            cand.detector,
                            language,
                          );
                          return (
                            <div
                              key={cand.finding_id}
                              className="flex items-start gap-2.5 rounded-md border border-border bg-background p-2"
                            >
                              <MontageThumbnail
                                api={api}
                                relPath={cand.montage_artifact?.rel_path}
                                alt={copy.enrichment.vlmMontageCaption(
                                  cand.finding_id,
                                )}
                                language={language}
                                onClick={() =>
                                  onSelectFindingId(cand.finding_id)
                                }
                              />
                              <div className="flex min-w-0 flex-1 flex-col gap-1">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span
                                    aria-hidden
                                    className={cn(
                                      "size-1.5 shrink-0 rounded-full",
                                      severityDotClass(cand.severity),
                                    )}
                                  />
                                  <span className="text-[10.5px] font-medium text-foreground-secondary">
                                    {getSeverityLabel(cand.severity, language)}
                                  </span>
                                  <span className="text-[10.5px] text-muted-foreground">
                                    {detLabel}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      onSelectFindingId(cand.finding_id)
                                    }
                                    title={`${copy.tree.inspectFindingTitle}${colon}${cand.finding_id}`}
                                    className="ml-auto inline-flex cursor-pointer items-center gap-1 rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] text-foreground transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                                  >
                                    <FileSearch
                                      className="size-2.5 text-foreground-secondary"
                                      aria-hidden
                                    />
                                    {formatFindingIdShort(cand.finding_id)}
                                  </button>
                                </div>
                                <div className="truncate text-[12px] font-medium text-foreground">
                                  {localizedTitle}
                                </div>
                                {localizedLoc ? (
                                  <div className="truncate font-mono text-[10.5px] text-muted-foreground">
                                    {localizedLoc}
                                  </div>
                                ) : null}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="flex flex-col gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge
                        variant="secondary"
                        className="border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case"
                      >
                        {copy.enrichment.vlmVerdictChange(
                          getVerdictLabel(vlm.data.prior_verdict, language),
                          getVerdictLabel(vlm.data.new_verdict, language),
                        )}
                      </Badge>
                      <Badge
                        variant="secondary"
                        className="border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                      >
                        {copy.enrichment.vlmScoreChange(
                          vlm.data.prior_score.toFixed(3),
                          vlm.data.new_score.toFixed(3),
                        )}
                      </Badge>
                      <Badge
                        variant="secondary"
                        className="gap-1.5 border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                      >
                        {vlm.data.promoted_count > 0 ? (
                          <span
                            aria-hidden
                            className="size-1.5 shrink-0 rounded-full bg-sev-high"
                          />
                        ) : null}
                        {copy.enrichment.vlmPromotedLabel}
                        {colon}
                        {vlm.data.promoted_count}
                      </Badge>
                      <Badge
                        variant="secondary"
                        className="border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                      >
                        {copy.enrichment.vlmDemotedLabel}
                        {colon}
                        {vlm.data.demoted_count}
                      </Badge>
                      {vlm.data.model ? (
                        <Badge
                          variant="secondary"
                          className="border-border bg-background font-mono text-[10.5px] font-normal text-muted-foreground normal-case"
                        >
                          {copy.enrichment.vlmModelLabel}
                          {colon}
                          {vlm.data.model}
                        </Badge>
                      ) : null}
                    </div>

                    {(vlm.data.adjudications ?? []).length === 0 ? (
                      <p className="text-[11.5px] text-muted-foreground">
                        {copy.enrichment.vlmEmpty}
                      </p>
                    ) : (
                      <div className="flex flex-col gap-1.5">
                        {(vlm.data.adjudications ?? []).map((adj) => {
                          const confPct = Math.round(
                            Math.max(0, Math.min(1, adj.confidence)) * 100,
                          );
                          return (
                            <div
                              key={adj.finding_id}
                              className="flex items-start gap-2.5 rounded-md border border-border bg-background p-2"
                            >
                              <MontageThumbnail
                                api={api}
                                relPath={adj.montage_artifact?.rel_path}
                                alt={copy.enrichment.vlmMontageCaption(
                                  adj.finding_id,
                                )}
                                language={language}
                                onClick={() =>
                                  onSelectFindingId(adj.finding_id)
                                }
                              />
                              <div className="flex min-w-0 flex-1 flex-col gap-1">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span
                                    aria-hidden
                                    className={cn(
                                      "size-1.5 shrink-0 rounded-full",
                                      vlmActionDotClass(adj.action),
                                    )}
                                  />
                                  <span className="text-[11.5px] font-semibold text-foreground">
                                    {localizeVlmClassification(
                                      adj.classification,
                                      language,
                                    )}
                                  </span>
                                  <span className="rounded border border-border bg-muted px-1.5 py-px text-[10.5px] font-medium text-foreground-secondary">
                                    {localizeVlmAction(adj.action, language)}
                                  </span>
                                  <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
                                    {copy.enrichment.vlmConfidenceLabel}{" "}
                                    {confPct}%
                                  </span>
                                  <span className="font-mono text-[10.5px] text-foreground-secondary">
                                    {getSeverityLabel(
                                      adj.prior_severity,
                                      language,
                                    )}{" "}
                                    →{" "}
                                    {getSeverityLabel(
                                      adj.new_severity,
                                      language,
                                    )}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      onSelectFindingId(adj.finding_id)
                                    }
                                    title={`${copy.tree.inspectFindingTitle}${colon}${adj.finding_id}`}
                                    className="ml-auto inline-flex cursor-pointer items-center gap-1 rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] text-foreground transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                                  >
                                    <FileSearch
                                      className="size-2.5 text-foreground-secondary"
                                      aria-hidden
                                    />
                                    {formatFindingIdShort(adj.finding_id)}
                                  </button>
                                </div>

                                <div className="text-[11px] text-muted-foreground">
                                  {getDetectorLabel(adj.detector, language)}
                                </div>

                                {adj.rationale ? (
                                  <p className="text-[11.5px] leading-relaxed text-foreground-secondary">
                                    <span className="font-medium text-foreground">
                                      {copy.enrichment.vlmRationaleLabel}
                                      {colon}
                                    </span>
                                    {adj.rationale}
                                  </p>
                                ) : null}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )
              ) : null}
            </CollapsibleContent>
          </div>
        </Collapsible>
      ) : null}

      {showCrossCard ? (
        <Collapsible
          open={crossPaper.open}
          onOpenChange={(open) => setCrossPaper((prev) => ({ ...prev, open }))}
        >
          <div
            data-testid="cross-paper-result"
            className="rounded-lg border border-border bg-muted/60 p-3"
          >
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className="flex w-full cursor-pointer flex-wrap items-center justify-between gap-x-2 gap-y-1 text-left text-[12px] font-semibold text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
              >
                <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                  {crossPaper.open ? (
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
                  <Images
                    className="size-3.5 shrink-0 text-foreground-secondary"
                    aria-hidden
                  />
                  <span>{copy.enrichment.crossPaperTitle}</span>
                </span>
                {crossPaper.data ? (
                  <span className="min-w-0 font-mono text-[11px] font-normal text-muted-foreground tabular-nums">
                    {copy.enrichment.crossPaperSummary(
                      crossPaper.data.query_image_count,
                      crossPaper.data.newly_indexed_count,
                      crossPaper.data.match_count,
                    )}
                  </span>
                ) : null}
              </button>
            </CollapsibleTrigger>

            <CollapsibleContent className="mt-2.5 flex flex-col gap-2">
              {crossPaper.loading ? (
                <div className="inline-flex items-center gap-2 text-[12px] text-muted-foreground">
                  <Loader2 className="size-3.5 animate-spin" aria-hidden />
                  <span>{copy.enrichment.crossPaperRunning}</span>
                </div>
              ) : null}

              {crossPaper.error ? (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-sev-high"
                >
                  <AlertCircle
                    className="mt-0.5 size-3.5 shrink-0"
                    aria-hidden
                  />
                  <span className="break-words">
                    {copy.enrichment.crossPaperError(crossPaper.error)}
                  </span>
                </div>
              ) : null}

              {crossPaper.data ? (
                crossPaper.data.match_count === 0 ||
                (crossPaper.data.matches ?? []).length === 0 ? (
                  <div className="flex items-center gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-foreground-secondary">
                    <span
                      aria-hidden
                      className="size-1.5 shrink-0 rounded-full bg-verdict-clean"
                    />
                    <span>{copy.enrichment.crossPaperEmpty}</span>
                  </div>
                ) : (
                  <div className="flex flex-col gap-1.5">
                    {(crossPaper.data.matches ?? []).map((match, idx) => {
                      const queryPageLabel = formatPageLabel(
                        match.query_page,
                        language,
                      );
                      const matchedPageLabel = formatPageLabel(
                        match.matched_page,
                        language,
                      );
                      const jumpTitle =
                        copy.statInspector.jumpToPage(queryPageLabel);
                      const rowContent = (
                        <>
                          <span
                            aria-hidden
                            className={cn(
                              "size-1.5 shrink-0 rounded-full",
                              match.hamming_distance <= 2
                                ? "bg-sev-high"
                                : "bg-sev-medium",
                            )}
                          />
                          <span className="shrink-0 font-mono text-[11px] font-medium text-foreground tabular-nums">
                            {queryPageLabel} / #{match.query_image_index}
                          </span>
                          <span
                            aria-hidden
                            className="shrink-0 text-muted-foreground"
                          >
                            ↔
                          </span>
                          <span
                            className="min-w-0 flex-1 truncate text-[11.5px] text-foreground-secondary"
                            title={`${match.matched_source} · ${matchedPageLabel} / #${match.matched_image_index}`}
                          >
                            <span className="font-medium text-foreground">
                              {match.matched_source}
                            </span>{" "}
                            · {matchedPageLabel} / #{match.matched_image_index}
                          </span>
                          <span className="shrink-0 rounded border border-border bg-muted px-1.5 py-px font-mono text-[10.5px] text-foreground-secondary tabular-nums">
                            {copy.enrichment.crossPaperHammingLabel}{" "}
                            {match.hamming_distance}
                          </span>
                        </>
                      );

                      const key = `${match.query_page}-${match.query_image_index}-${match.matched_doc_hash}-${match.matched_page}-${match.matched_image_index}-${idx}`;
                      return onJumpToPage ? (
                        <button
                          key={key}
                          type="button"
                          title={jumpTitle}
                          onClick={() => onJumpToPage(match.query_page)}
                          className="flex w-full cursor-pointer items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5 text-left transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                        >
                          {rowContent}
                        </button>
                      ) : (
                        <div
                          key={key}
                          className="flex items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5"
                        >
                          {rowContent}
                        </div>
                      );
                    })}
                  </div>
                )
              ) : null}
            </CollapsibleContent>
          </div>
        </Collapsible>
      ) : null}

      {showCitationCard ? (
        <Collapsible
          open={citation.open}
          onOpenChange={(open) => setCitation((prev) => ({ ...prev, open }))}
        >
          <div
            data-testid="citation-check-result"
            className="rounded-lg border border-border bg-muted/60 p-3"
          >
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className="flex w-full cursor-pointer flex-wrap items-center justify-between gap-x-2 gap-y-1 text-left text-[12px] font-semibold text-foreground focus-visible:rounded-xs focus-visible:outline-2 focus-visible:outline-ring"
              >
                <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                  {citation.open ? (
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
                  <BookX
                    className="size-3.5 shrink-0 text-foreground-secondary"
                    aria-hidden
                  />
                  <span>{copy.enrichment.citationTitle}</span>
                </span>
                {citation.data ? (
                  <span className="min-w-0 font-mono text-[11px] font-normal text-muted-foreground tabular-nums">
                    {copy.enrichment.citationDoisChecked}
                    {colon}
                    {citation.data.cited_dois_checked}/
                    {citation.data.cited_dois_found}
                  </span>
                ) : null}
              </button>
            </CollapsibleTrigger>

            <CollapsibleContent className="mt-2.5 flex flex-col gap-2">
              {citation.loading ? (
                <div className="inline-flex items-center gap-2 text-[12px] text-muted-foreground">
                  <Loader2 className="size-3.5 animate-spin" aria-hidden />
                  <span>{copy.enrichment.citationRunning}</span>
                </div>
              ) : null}

              {citation.error ? (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-sev-high"
                >
                  <AlertCircle
                    className="mt-0.5 size-3.5 shrink-0"
                    aria-hidden
                  />
                  <span className="break-words">
                    {copy.enrichment.citationError(citation.error)}
                  </span>
                </div>
              ) : null}

              {citation.data ? (
                <div className="flex flex-col gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge
                      variant="secondary"
                      className="border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                    >
                      {copy.enrichment.citationDoisFound}
                      {colon}
                      {citation.data.cited_dois_found}
                    </Badge>
                    <Badge
                      variant="secondary"
                      className="border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                    >
                      {copy.enrichment.citationDoisChecked}
                      {colon}
                      {citation.data.cited_dois_checked}
                    </Badge>
                    <Badge
                      variant="secondary"
                      className="gap-1.5 border-border bg-background font-mono text-[11px] font-medium text-foreground normal-case tabular-nums"
                    >
                      <span
                        aria-hidden
                        className={cn(
                          "size-1.5 shrink-0 rounded-full",
                          citation.data.retracted_citation_count > 0
                            ? "bg-sev-high"
                            : "bg-verdict-clean",
                        )}
                      />
                      {copy.enrichment.citationRetractedCount}
                      {colon}
                      {citation.data.retracted_citation_count}
                    </Badge>
                    <Badge
                      variant="secondary"
                      className="border-border bg-background text-[11px] font-normal text-muted-foreground normal-case"
                    >
                      {copy.enrichment.citationSourcesLabel}
                      {colon}
                      {(citation.data.sources_used ?? []).length > 0
                        ? (citation.data.sources_used ?? [])
                            .map((src) => localizeCitationSource(src, language))
                            .join(listSep)
                        : copy.enrichment.citationOfflineBadge}
                    </Badge>
                  </div>

                  {citation.data.cited_dois_found === 0 ? (
                    <p className="rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-muted-foreground">
                      {copy.enrichment.citationNoDois}
                    </p>
                  ) : citation.data.retracted_citation_count === 0 ||
                    (citation.data.hits ?? []).length === 0 ? (
                    <div className="flex items-center gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-[11.5px] text-foreground-secondary">
                      <span
                        aria-hidden
                        className="size-1.5 shrink-0 rounded-full bg-verdict-clean"
                      />
                      <span>{copy.enrichment.citationEmpty}</span>
                    </div>
                  ) : (
                    <div className="flex flex-col gap-1.5">
                      {(citation.data.hits ?? []).map((hit, idx) => {
                        const pageLabel = formatPageLabel(hit.page, language);
                        return (
                          <div
                            key={`${hit.cited_doi}-${hit.page}-${idx}`}
                            className="flex flex-col gap-1 rounded-md border border-border bg-background p-2.5"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span
                                aria-hidden
                                className="size-1.5 shrink-0 rounded-full bg-sev-high"
                              />
                              <span className="font-mono text-[11.5px] font-semibold text-foreground">
                                {hit.cited_doi}
                              </span>
                              <span className="rounded border border-border bg-muted px-1.5 py-px text-[10.5px] text-foreground-secondary">
                                {localizeCitationSource(hit.source, language)}
                              </span>
                              {onJumpToPage ? (
                                <button
                                  type="button"
                                  title={copy.statInspector.jumpToPage(
                                    pageLabel,
                                  )}
                                  onClick={() => onJumpToPage(hit.page)}
                                  className="ml-auto cursor-pointer rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] text-foreground transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                                >
                                  {pageLabel}
                                </button>
                              ) : (
                                <span className="ml-auto font-mono text-[10.5px] text-muted-foreground">
                                  {pageLabel}
                                </span>
                              )}
                            </div>

                            {hit.title ? (
                              <div className="text-[12px] font-medium text-foreground">
                                {hit.title}
                              </div>
                            ) : null}

                            <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-foreground-secondary">
                              {hit.reason ? (
                                <span>
                                  <span className="text-muted-foreground">
                                    {copy.enrichment.citationReasonLabel}
                                    {colon}
                                  </span>
                                  {hit.reason}
                                </span>
                              ) : null}
                              {hit.retraction_date ? (
                                <span className="font-mono tabular-nums">
                                  <span className="font-sans text-muted-foreground">
                                    {
                                      copy.enrichment
                                        .citationRetractionDateLabel
                                    }
                                    {colon}
                                  </span>
                                  {hit.retraction_date}
                                </span>
                              ) : null}
                              {hit.notice_doi ? (
                                <span className="font-mono">
                                  <span className="font-sans text-muted-foreground">
                                    {copy.enrichment.citationNoticeDoiLabel}
                                    {colon}
                                  </span>
                                  {hit.notice_doi}
                                </span>
                              ) : null}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : null}
            </CollapsibleContent>
          </div>
        </Collapsible>
      ) : null}
    </div>
  );
}
