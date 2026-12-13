import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  Copy,
  FileSearch2,
  Loader2,
  Minus,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
  RotateCcw,
  Settings,
  Square,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { getUiCopy, getVerdictLabel } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import type {
  BackendConnectionInfo,
  EvidenceCoverageSummary,
  HealthResponse,
  ScreenResult,
  WorkbenchSettings,
} from "../lib/types";

export interface TitleBarProps {
  leftRailOpen: boolean;
  onToggleLeftRail: () => void;
  leftRailWidth?: number;
  evidenceOpen: boolean;
  onToggleEvidence: () => void;
  evidenceDrawerWidth?: number;
  activeFilename: string | null;
  activeVerdict: ScreenResult["verdict"] | null;
  activeCoverage?: EvidenceCoverageSummary | null;
  isRunning: boolean;
  connecting: boolean;
  backendInfo: BackendConnectionInfo | null;
  health: HealthResponse | null;
  detectorCount: number;
  onRestartBackend: () => void;
  onReconnectBackend: () => void;
  settings: WorkbenchSettings;
  onUpdateSettings: (patch: Partial<WorkbenchSettings>) => void;
  isTauri: boolean;
}

type OpenPopover = "sidecar" | "settings" | null;

const DEFAULT_LEFT_RAIL_WIDTH = 256;

const VERDICT_DOT_CLASS: Record<ScreenResult["verdict"], string> = {
  flagged: "bg-verdict-flagged",
  suspect: "bg-verdict-suspect",
  clean: "bg-verdict-clean",
};

function TelemetryRow({
  label,
  value,
  title,
  mono = true,
}: {
  label: string;
  value: ReactNode;
  title?: string;
  mono?: boolean;
}): React.JSX.Element {
  return (
    <div className="flex items-center justify-between gap-3 text-xs leading-[1.4]">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      {typeof value === "string" || typeof value === "number" ? (
        <span
          title={title}
          className={cn(
            "min-w-0 truncate text-right text-[11.5px] text-foreground",
            mono ? "font-mono tabular-nums" : "font-medium",
          )}
        >
          {value}
        </span>
      ) : (
        value
      )}
    </div>
  );
}

export function TitleBar({
  leftRailOpen,
  onToggleLeftRail,
  leftRailWidth = DEFAULT_LEFT_RAIL_WIDTH,
  evidenceOpen,
  onToggleEvidence,
  evidenceDrawerWidth,
  activeFilename,
  activeVerdict,
  activeCoverage = null,
  isRunning,
  connecting,
  backendInfo,
  health,
  detectorCount,
  onRestartBackend,
  onReconnectBackend,
  settings,
  onUpdateSettings,
  isTauri,
}: TitleBarProps): React.JSX.Element {
  const [openPopover, setOpenPopover] = useState<OpenPopover>(null);
  const [isMaximized, setIsMaximized] = useState(false);

  useEffect(() => {
    if (!isTauri) {
      setIsMaximized(false);
      return;
    }

    let active = true;
    let unlisten: (() => void) | null = null;
    const win = getCurrentWindow();

    const syncMaximized = async (): Promise<void> => {
      try {
        const maximized = await win.isMaximized();
        if (active) {
          setIsMaximized(maximized);
        }
      } catch {
        // Ignore transient window state queries during teardown.
      }
    };

    void syncMaximized();
    void win
      .onResized(() => {
        void syncMaximized();
      })
      .then((dispose) => {
        if (active) {
          unlisten = dispose;
        } else {
          dispose();
        }
      })
      .catch(() => {
        // Ignore if native window listener is unavailable.
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [isTauri]);

  const handleMinimize = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      return;
    }
    try {
      await getCurrentWindow().minimize();
    } catch {
      // Ignore native window errors.
    }
  }, [isTauri]);

  const handleToggleMaximize = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      return;
    }
    try {
      const win = getCurrentWindow();
      await win.toggleMaximize();
      const maximized = await win.isMaximized();
      setIsMaximized(maximized);
    } catch {
      // Ignore native window errors.
    }
  }, [isTauri]);

  const handleClose = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      return;
    }
    try {
      await getCurrentWindow().close();
    } catch {
      // Ignore native window errors.
    }
  }, [isTauri]);

  const lang = settings.language;
  const copy = getUiCopy(lang);
  const isOnline = Boolean(health && health.ok);
  const modeLabel =
    backendInfo?.mode === "tauri" || (isTauri && !backendInfo)
      ? copy.sidecar.modeTauri
      : copy.sidecar.modeBrowser;
  const resolvedPid = health?.pid || backendInfo?.pid || 0;
  const resolvedBootMs =
    health !== null
      ? health.boot_ms
      : backendInfo && backendInfo.boot_ms > 0
        ? backendInfo.boot_ms
        : null;
  const resolvedCasRoot = health?.cas_root || backendInfo?.cas_root || "";
  const heavyModules = health?.heavy_modules_loaded ?? null;
  const isClearanceWithheld =
    activeVerdict === "clean" && Boolean(activeCoverage?.clearance_withheld);
  const verdictDotClass = isClearanceWithheld
    ? "bg-sev-medium"
    : activeVerdict
      ? VERDICT_DOT_CLASS[activeVerdict]
      : null;
  const verdictLabel = isClearanceWithheld
    ? activeCoverage?.sufficiency_status === "partial_coverage"
      ? copy.coverage.partialWithheld
      : copy.coverage.insufficientWithheld
    : activeVerdict
      ? getVerdictLabel(activeVerdict, lang)
      : null;
  const sidecarDotClass = connecting
    ? "bg-sev-medium"
    : isOnline
      ? "bg-verdict-clean"
      : "bg-sev-high";

  const leftRailToggleButton = (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          className="border border-transparent"
          aria-label={copy.titleBar.toggleCasesAria}
          aria-expanded={leftRailOpen}
          data-active={leftRailOpen ? "true" : undefined}
          data-testid="toggle-left-rail"
          onClick={onToggleLeftRail}
        >
          {leftRailOpen ? (
            <PanelLeftClose className="size-[15px]" aria-hidden />
          ) : (
            <PanelLeftOpen className="size-[15px]" aria-hidden />
          )}
        </Button>
      </TooltipTrigger>
      <TooltipContent side="bottom">
        {leftRailOpen ? copy.titleBar.hideCases : copy.titleBar.showCases}
      </TooltipContent>
    </Tooltip>
  );

  const brandMark = (
    <div className="inline-flex shrink-0 items-center gap-1.5 px-1">
      <FileSearch2 className="size-4 shrink-0 text-foreground" aria-hidden />
      <span className="text-[13px] font-semibold leading-none tracking-[-0.01em] text-foreground">
        {copy.titleBar.brand}
      </span>
    </div>
  );

  return (
    <TooltipProvider delayDuration={300}>
      <header className="relative z-40 flex h-[38px] shrink-0 items-stretch border-b border-border bg-background select-none">
        {/* Zone 1: Left rail header (aligned with LeftCaseRail seam when open) */}
        <div
          style={leftRailOpen ? { width: `${leftRailWidth}px` } : undefined}
          className={cn(
            "flex h-full shrink-0 items-center gap-1.5",
            leftRailOpen
              ? "justify-between border-r border-border bg-sidebar px-2.5"
              : "bg-background pl-2 pr-1",
          )}
        >
          {leftRailOpen ? (
            <>
              {brandMark}
              {leftRailToggleButton}
            </>
          ) : (
            <>
              {leftRailToggleButton}
              {brandMark}
            </>
          )}
        </div>

        {/* Zone 2: Center pure-white canvas header + active document pill + Tauri drag region */}
        <div
          className={cn(
            "flex h-full min-w-0 flex-1 items-center gap-2 bg-background pr-2",
            leftRailOpen ? "pl-3" : "pl-2",
          )}
        >
          {activeFilename ? (
            <span
              title={activeFilename}
              className="inline-flex max-w-[360px] shrink-0 items-center gap-1.5 rounded-md border border-border bg-muted px-2 py-0.5 text-[11.5px] leading-[1.35] text-foreground"
            >
              {!isRunning && verdictDotClass ? (
                <span
                  aria-hidden
                  className={cn(
                    "size-1.5 shrink-0 rounded-full",
                    verdictDotClass,
                  )}
                />
              ) : null}
              <span className="min-w-0 truncate font-mono">
                {activeFilename}
              </span>
              {!isRunning && verdictLabel ? (
                <span
                  data-testid={
                    isClearanceWithheld ? "verdict-withheld-badge" : undefined
                  }
                  className="shrink-0 border-l border-border pl-1.5 text-[10.5px] font-medium text-foreground-secondary"
                >
                  {verdictLabel}
                </span>
              ) : null}
            </span>
          ) : !isRunning && verdictDotClass && verdictLabel ? (
            <span
              data-testid={
                isClearanceWithheld ? "verdict-withheld-badge" : undefined
              }
              className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-border bg-muted px-2 py-0.5 text-[11px] font-medium text-foreground-secondary"
            >
              <span
                aria-hidden
                className={cn("size-1.5 shrink-0 rounded-full", verdictDotClass)}
              />
              <span>{verdictLabel}</span>
            </span>
          ) : null}

          {isRunning ? (
            <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-border bg-muted px-2 py-0.5 text-[11px] font-medium text-foreground-secondary">
              <Loader2
                className="size-3 shrink-0 animate-spin text-foreground"
                aria-hidden
              />
              <span>{copy.titleBar.screeningBadge}</span>
            </span>
          ) : null}

          {/* Center spacer: native Tauri drag/maximize region ONLY in desktop mode */}
          <div
            className="h-full min-w-8 flex-1"
            data-tauri-drag-region={isTauri ? "" : undefined}
            data-testid="titlebar-drag-region"
            onDoubleClick={
              isTauri ? () => void handleToggleMaximize() : undefined
            }
          />
        </div>

        {/* Zone 3: Right inspector header (aligned with Evidence Drawer seam when open) */}
        <div
          style={
            evidenceOpen && evidenceDrawerWidth
              ? { width: `${evidenceDrawerWidth}px` }
              : undefined
          }
          className={cn(
            "flex h-full shrink-0 items-center justify-end gap-1",
            evidenceOpen
              ? "min-w-fit border-l border-border bg-inspector-header pl-2"
              : "bg-background pl-1",
            !isTauri && "pr-2.5",
          )}
        >
          {evidenceOpen && evidenceDrawerWidth ? (
            <div
              className="h-full min-w-0 flex-1"
              data-tauri-drag-region={isTauri ? "" : undefined}
              onDoubleClick={
                isTauri ? () => void handleToggleMaximize() : undefined
              }
            />
          ) : null}

          <Popover
            open={openPopover === "sidecar"}
            onOpenChange={(open) =>
              setOpenPopover((prev) =>
                open ? "sidecar" : prev === "sidecar" ? null : prev,
              )
            }
          >
            <PopoverTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                title={copy.sidecar.ariaLabel}
                className="border border-transparent"
                data-active={openPopover === "sidecar" ? "true" : undefined}
                data-testid="sidecar-status-btn"
              >
                {connecting ? (
                  <>
                    <span
                      aria-hidden
                      className="size-1.5 shrink-0 animate-pulse rounded-full bg-sev-medium"
                    />
                    <span className="text-[11.5px] font-medium text-foreground-secondary">
                      {copy.titleBar.connecting}
                    </span>
                  </>
                ) : isOnline && health ? (
                  <>
                    <span
                      aria-hidden
                      className="size-1.5 shrink-0 rounded-full bg-verdict-clean"
                    />
                    <span className="font-mono text-[11.5px] tabular-nums text-foreground">
                      {copy.titleBar.readyPrefix} · {Math.round(health.boot_ms)}
                      ms
                    </span>
                  </>
                ) : (
                  <>
                    <span
                      aria-hidden
                      className="size-1.5 shrink-0 rounded-full bg-sev-high"
                    />
                    <span className="text-[11.5px] font-medium text-sev-high">
                      {copy.titleBar.offline}
                    </span>
                  </>
                )}
              </Button>
            </PopoverTrigger>

            <PopoverContent
              align="end"
              sideOffset={6}
              aria-label={copy.sidecar.ariaLabel}
              data-testid="sidecar-popover"
              className="flex w-[332px] flex-col gap-2.5 rounded-[10px] border-border bg-popover p-3.5"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    aria-hidden
                    className={cn(
                      "size-1.5 shrink-0 rounded-full",
                      sidecarDotClass,
                    )}
                  />
                  <span className="text-[13px] font-semibold text-foreground">
                    {copy.sidecar.title}
                  </span>
                </div>
                {health?.version ? (
                  <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                    v{health.version}
                  </span>
                ) : null}
              </div>

              <Separator />

              <div className="flex flex-col gap-1.5">
                <TelemetryRow
                  label={copy.sidecar.mode}
                  value={modeLabel}
                  mono={false}
                />
                <TelemetryRow
                  label={copy.sidecar.pid}
                  value={resolvedPid > 0 ? resolvedPid : "—"}
                />
                <TelemetryRow
                  label={copy.sidecar.bootMs}
                  value={
                    resolvedBootMs !== null
                      ? `${Math.round(resolvedBootMs)} ms`
                      : "—"
                  }
                />
                <TelemetryRow
                  label={copy.sidecar.activeWorkers}
                  value={health ? health.active_workers : "—"}
                />
                <TelemetryRow
                  label={copy.sidecar.heavyModules}
                  value={
                    heavyModules === null ? (
                      "—"
                    ) : heavyModules.length === 0 ? (
                      <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-foreground">
                        <span
                          aria-hidden
                          className="size-1.5 shrink-0 rounded-full bg-verdict-clean"
                        />
                        {copy.sidecar.lazyZero}
                      </span>
                    ) : (
                      <span
                        title={heavyModules.join(", ")}
                        className="min-w-0 truncate text-right font-mono text-[11.5px] tabular-nums text-foreground"
                      >
                        {heavyModules.length}
                      </span>
                    )
                  }
                />
                <TelemetryRow
                  label={copy.sidecar.detectors}
                  value={detectorCount > 0 || health ? detectorCount : "—"}
                />
                <TelemetryRow
                  label={copy.sidecar.baseUrl}
                  value={backendInfo?.base_url || "—"}
                  title={backendInfo?.base_url ?? undefined}
                />
                <TelemetryRow
                  label={copy.sidecar.casRoot}
                  value={resolvedCasRoot || "—"}
                  title={resolvedCasRoot || undefined}
                />
              </div>

              <Separator />

              <div className="flex justify-end">
                {isOnline ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="w-full"
                    disabled={connecting}
                    onClick={() => {
                      setOpenPopover(null);
                      onRestartBackend();
                    }}
                  >
                    <RotateCcw className="size-3.5" aria-hidden />
                    {copy.sidecar.restartBackend}
                  </Button>
                ) : (
                  <Button
                    type="button"
                    variant="default"
                    size="sm"
                    className="w-full"
                    disabled={connecting}
                    onClick={() => {
                      setOpenPopover(null);
                      onReconnectBackend();
                    }}
                  >
                    <RefreshCw className="size-3.5" aria-hidden />
                    {copy.sidecar.reconnect}
                  </Button>
                )}
              </div>
            </PopoverContent>
          </Popover>

          <Popover
            open={openPopover === "settings"}
            onOpenChange={(open) =>
              setOpenPopover((prev) =>
                open ? "settings" : prev === "settings" ? null : prev,
              )
            }
          >
            <Tooltip>
              <TooltipTrigger asChild>
                <PopoverTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    className="border border-transparent"
                    aria-label={copy.titleBar.settingsAria}
                    data-active={
                      openPopover === "settings" ? "true" : undefined
                    }
                    data-testid="settings-btn"
                  >
                    <Settings className="size-3.5" aria-hidden />
                  </Button>
                </PopoverTrigger>
              </TooltipTrigger>
              <TooltipContent side="bottom">
                {copy.titleBar.settingsTooltip}
              </TooltipContent>
            </Tooltip>

            <PopoverContent
              align="end"
              sideOffset={6}
              aria-label={copy.settings.ariaLabel}
              data-testid="settings-popover"
              className="flex w-[348px] flex-col gap-3 rounded-[10px] border-border bg-popover p-3.5"
            >
              <div className="text-[13px] font-semibold text-foreground">
                {copy.settings.title}
              </div>

              <Separator />

              <div className="flex flex-col gap-1">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[12.5px] font-medium text-foreground">
                    {copy.settings.languageLabel}
                  </span>

                  <div
                    role="group"
                    aria-label={copy.settings.languageLabel}
                    data-testid="language-switcher"
                    className="inline-flex items-center gap-0.5 rounded-[6px] border border-border bg-muted p-0.5"
                  >
                    {(["zh", "en"] as const).map((langOption) => {
                      const selected = lang === langOption;
                      const label =
                        langOption === "zh"
                          ? copy.settings.languageZh
                          : copy.settings.languageEn;
                      return (
                        <button
                          key={langOption}
                          type="button"
                          data-testid={
                            langOption === "zh" ? "lang-zh" : "lang-en"
                          }
                          aria-pressed={selected}
                          onClick={() =>
                            onUpdateSettings({ language: langOption })
                          }
                          className={cn(
                            "cursor-pointer rounded-[4px] border px-2.5 py-0.5 text-xs transition-colors",
                            selected
                              ? "border-border bg-background font-semibold text-foreground"
                              : "border-transparent bg-transparent font-medium text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {label}
                        </button>
                      );
                    })}
                  </div>
                </div>
                <p className="m-0 text-[11.5px] leading-[1.4] text-muted-foreground">
                  {copy.settings.languageDescription}
                </p>
              </div>

              <Separator />

              <div className="flex flex-col gap-1">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[12.5px] font-medium text-foreground">
                    {copy.settings.autoScreenLabel}
                  </span>
                  <Switch
                    size="sm"
                    checked={settings.autoScreenOnDrop}
                    aria-label={copy.settings.autoScreenLabel}
                    data-testid="setting-auto-screen-drop"
                    onCheckedChange={(checked) =>
                      onUpdateSettings({ autoScreenOnDrop: checked })
                    }
                  />
                </div>
                <p className="m-0 text-[11.5px] leading-[1.4] text-muted-foreground">
                  {copy.settings.autoScreenDescription}
                </p>
              </div>

              <Separator />

              <div className="flex items-center justify-between gap-3">
                <span className="text-[12.5px] font-medium text-foreground">
                  {copy.settings.defaultTierLabel}
                </span>

                <div
                  role="group"
                  aria-label={copy.settings.defaultTierLabel}
                  data-testid="setting-default-tier"
                  className="inline-flex items-center gap-0.5 rounded-[6px] border border-border bg-muted p-0.5"
                >
                  {(["fast", "full"] as const).map((tierValue) => {
                    const selected = settings.defaultTier === tierValue;
                    const label =
                      tierValue === "fast"
                        ? copy.settings.tierFast
                        : copy.settings.tierFull;
                    return (
                      <button
                        key={tierValue}
                        type="button"
                        aria-pressed={selected}
                        onClick={() =>
                          onUpdateSettings({ defaultTier: tierValue })
                        }
                        className={cn(
                          "cursor-pointer rounded-[4px] border px-2.5 py-0.5 text-xs transition-colors",
                          selected
                            ? "border-border bg-background font-semibold text-foreground"
                            : "border-transparent bg-transparent font-medium text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <Separator />

              <div className="flex flex-col gap-1">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[12.5px] font-medium text-foreground">
                    {copy.settings.defaultLlmLabel}
                  </span>
                  <Switch
                    size="sm"
                    checked={settings.useLlmDefault}
                    aria-label={copy.settings.defaultLlmLabel}
                    data-testid="setting-default-llm"
                    onCheckedChange={(checked) =>
                      onUpdateSettings({ useLlmDefault: checked })
                    }
                  />
                </div>
                <p className="m-0 text-[11.5px] leading-[1.4] text-muted-foreground">
                  {copy.settings.defaultLlmDescription}
                </p>
              </div>
            </PopoverContent>
          </Popover>

          <Separator orientation="vertical" className="mx-0.5 h-3.5" />

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                className="border border-transparent"
                aria-label={copy.titleBar.toggleEvidenceAria}
                aria-expanded={evidenceOpen}
                data-active={evidenceOpen ? "true" : undefined}
                data-testid="toggle-evidence-drawer"
                onClick={onToggleEvidence}
              >
                {evidenceOpen ? (
                  <PanelRightClose className="size-[15px]" aria-hidden />
                ) : (
                  <PanelRightOpen className="size-[15px]" aria-hidden />
                )}
                <span>{copy.titleBar.evidenceButton}</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent side="bottom">
              {evidenceOpen
                ? copy.titleBar.hideEvidence
                : copy.titleBar.showEvidence}
            </TooltipContent>
          </Tooltip>

          {isTauri ? (
            <div className="ml-1 inline-flex h-[38px] shrink-0 items-stretch">
              <button
                type="button"
                className="inline-flex h-[38px] w-[46px] cursor-pointer items-center justify-center border-0 bg-transparent p-0 text-foreground-secondary transition-colors duration-100 hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                aria-label={copy.titleBar.minimizeWindow}
                data-testid="win-minimize"
                title={copy.titleBar.minimizeTitle}
                onClick={() => void handleMinimize()}
              >
                <Minus className="size-3.5" aria-hidden />
              </button>

              <button
                type="button"
                className="inline-flex h-[38px] w-[46px] cursor-pointer items-center justify-center border-0 bg-transparent p-0 text-foreground-secondary transition-colors duration-100 hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                aria-label={
                  isMaximized
                    ? copy.titleBar.restoreWindow
                    : copy.titleBar.maximizeWindow
                }
                data-testid="win-maximize"
                title={
                  isMaximized
                    ? copy.titleBar.restoreTitle
                    : copy.titleBar.maximizeTitle
                }
                onClick={() => void handleToggleMaximize()}
              >
                {isMaximized ? (
                  <Copy className="size-3 -scale-x-100" aria-hidden />
                ) : (
                  <Square className="size-3" aria-hidden />
                )}
              </button>

              <button
                type="button"
                className="inline-flex h-[38px] w-[46px] cursor-pointer items-center justify-center border-0 bg-transparent p-0 text-foreground-secondary transition-colors duration-100 hover:bg-[#e81123] hover:text-white focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                aria-label={copy.titleBar.closeWindow}
                data-testid="win-close"
                title={copy.titleBar.closeTitle}
                onClick={() => void handleClose()}
              >
                <X className="size-3.5" aria-hidden />
              </button>
            </div>
          ) : null}
        </div>
      </header>
    </TooltipProvider>
  );
}
