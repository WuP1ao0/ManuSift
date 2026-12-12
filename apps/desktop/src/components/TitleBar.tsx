import { useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";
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
import type {
  BackendConnectionInfo,
  HealthResponse,
  ScreenResult,
  WorkbenchSettings,
} from "../lib/types";

export interface TitleBarProps {
  leftRailOpen: boolean;
  onToggleLeftRail: () => void;
  evidenceOpen: boolean;
  onToggleEvidence: () => void;
  activeFilename: string | null;
  activeVerdict: ScreenResult["verdict"] | null;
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

const VERDICT_META: Record<
  ScreenResult["verdict"],
  { label: string; style: CSSProperties }
> = {
  flagged: {
    label: "FLAGGED",
    style: {
      color: "var(--verdict-flagged)",
      background: "var(--sev-high-bg)",
      borderColor: "var(--sev-high-border)",
    },
  },
  suspect: {
    label: "SUSPECT",
    style: {
      color: "var(--verdict-suspect)",
      background: "var(--sev-medium-bg)",
      borderColor: "var(--sev-medium-border)",
    },
  },
  clean: {
    label: "CLEAN",
    style: {
      color: "var(--verdict-clean)",
      background: "#ecfdf3",
      borderColor: "#a6f4c5",
    },
  },
};

const POPOVER_ROW_STYLE: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  gap: 12,
  fontSize: 12,
  lineHeight: 1.4,
};

const POPOVER_LABEL_STYLE: CSSProperties = {
  color: "var(--ms-muted)",
  flex: "none",
};

const POPOVER_VALUE_STYLE: CSSProperties = {
  color: "var(--ms-ink)",
  fontSize: 11.5,
  textAlign: "right",
  minWidth: 0,
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

export function TitleBar({
  leftRailOpen,
  onToggleLeftRail,
  evidenceOpen,
  onToggleEvidence,
  activeFilename,
  activeVerdict,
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

  const sidecarContainerRef = useRef<HTMLDivElement | null>(null);
  const settingsContainerRef = useRef<HTMLDivElement | null>(null);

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
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [isTauri]);

  useEffect(() => {
    if (openPopover === null) {
      return;
    }

    const handlePointerDown = (event: MouseEvent): void => {
      const target = event.target as Node | null;
      if (!target) {
        return;
      }
      if (
        sidecarContainerRef.current?.contains(target) ||
        settingsContainerRef.current?.contains(target)
      ) {
        return;
      }
      setOpenPopover(null);
    };

    const handleKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        setOpenPopover(null);
      }
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [openPopover]);

  const handleMinimize = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      return;
    }
    try {
      await getCurrentWindow().minimize();
    } catch {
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
    }
  }, [isTauri]);

  const handleClose = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      return;
    }
    try {
      await getCurrentWindow().close();
    } catch {
    }
  }, [isTauri]);

  const isOnline = Boolean(health && health.ok);
  const modeLabel =
    backendInfo?.mode === "tauri" || (isTauri && !backendInfo)
      ? "Tauri Sidecar"
      : "Browser";
  const resolvedPid = health?.pid || backendInfo?.pid || 0;
  const resolvedBootMs =
    health !== null
      ? health.boot_ms
      : backendInfo && backendInfo.boot_ms > 0
        ? backendInfo.boot_ms
        : null;
  const resolvedCasRoot = health?.cas_root || backendInfo?.cas_root || "";
  const heavyModules = health?.heavy_modules_loaded ?? null;
  const verdictMeta = activeVerdict ? VERDICT_META[activeVerdict] : null;

  const disabledWinBtnStyle: CSSProperties | undefined = !isTauri
    ? { opacity: 0.35, cursor: "default" }
    : undefined;

  return (
    <header className="ms-titlebar">
      <div className="ms-titlebar-group" style={{ minWidth: 0 }}>
        <button
          type="button"
          className="ms-titlebar-btn"
          style={{ width: 28, padding: 0 }}
          aria-label="Toggle cases sidebar"
          aria-expanded={leftRailOpen}
          data-active={leftRailOpen ? "true" : undefined}
          data-testid="toggle-left-rail"
          title={leftRailOpen ? "Hide cases sidebar" : "Show cases sidebar"}
          onClick={onToggleLeftRail}
        >
          {leftRailOpen ? (
            <PanelLeftClose size={15} aria-hidden />
          ) : (
            <PanelLeftOpen size={15} aria-hidden />
          )}
        </button>

        <div
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            padding: "0 4px",
            flex: "none",
          }}
        >
          <FileSearch2
            size={16}
            aria-hidden
            style={{ color: "var(--ms-accent)", flex: "none" }}
          />
          <span
            style={{
              fontSize: 13,
              fontWeight: 650,
              letterSpacing: "-0.01em",
              color: "var(--ms-ink)",
              lineHeight: 1,
            }}
          >
            ManuSift
          </span>
        </div>

        {activeFilename || isRunning ? (
          <>
            <span
              aria-hidden
              style={{
                width: 1,
                height: 14,
                background: "var(--ms-border)",
                flex: "none",
                margin: "0 2px",
              }}
            />

            {activeFilename ? (
              <span
                className="ms-mono"
                title={activeFilename}
                style={{
                  maxWidth: 240,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  fontSize: 11.5,
                  color: "var(--ms-ink-2)",
                  background: "var(--ms-surface-2)",
                  border: "1px solid var(--ms-border)",
                  borderRadius: 6,
                  padding: "2px 8px",
                  lineHeight: 1.35,
                }}
              >
                {activeFilename}
              </span>
            ) : null}

            {isRunning ? (
              <>
                <style>{`@keyframes ms-titlebar-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.58; } }`}</style>
                <span
                  className="ms-badge ms-badge--low"
                  style={{
                    fontSize: 11,
                    padding: "2px 8px",
                    textTransform: "none",
                    letterSpacing: 0,
                    animation: "ms-titlebar-pulse 1.5s ease-in-out infinite",
                  }}
                >
                  <Loader2 size={11} aria-hidden className="ms-spin" />
                  Screening…
                </span>
              </>
            ) : verdictMeta ? (
              <span
                className="ms-badge"
                style={{
                  fontSize: 10.5,
                  padding: "2px 7px",
                  ...verdictMeta.style,
                }}
              >
                {verdictMeta.label}
              </span>
            ) : null}
          </>
        ) : null}
      </div>

      <div
        className="ms-titlebar-drag"
        data-tauri-drag-region=""
        data-testid="titlebar-drag-region"
        onDoubleClick={() => void handleToggleMaximize()}
      />

      <div className="ms-titlebar-group">
        <div ref={sidecarContainerRef} style={{ position: "relative" }}>
          <button
            type="button"
            className="ms-titlebar-btn"
            data-active={openPopover === "sidecar" ? "true" : undefined}
            aria-expanded={openPopover === "sidecar"}
            aria-haspopup="dialog"
            data-testid="sidecar-status-btn"
            onClick={() =>
              setOpenPopover((prev) => (prev === "sidecar" ? null : "sidecar"))
            }
          >
            {connecting ? (
              <>
                <Loader2
                  size={12}
                  aria-hidden
                  className="ms-spin"
                  style={{ color: "#d97706", flex: "none" }}
                />
                <span style={{ fontSize: 12, color: "#b54708" }}>
                  Connecting…
                </span>
              </>
            ) : isOnline && health ? (
              <>
                <span
                  aria-hidden
                  style={{
                    width: 7,
                    height: 7,
                    borderRadius: "50%",
                    background: "#12b76a",
                    boxShadow: "0 0 0 2px rgb(18 183 106 / 0.18)",
                    flex: "none",
                  }}
                />
                <span className="ms-mono" style={{ fontSize: 11.5 }}>
                  Ready · {Math.round(health.boot_ms)}ms
                </span>
              </>
            ) : (
              <>
                <span
                  aria-hidden
                  style={{
                    width: 7,
                    height: 7,
                    borderRadius: "50%",
                    background: "#d92d20",
                    boxShadow: "0 0 0 2px rgb(217 45 32 / 0.16)",
                    flex: "none",
                  }}
                />
                <span style={{ fontSize: 12, color: "var(--sev-high)" }}>
                  Offline
                </span>
              </>
            )}
          </button>

          {openPopover === "sidecar" ? (
            <div
              className="ms-popover"
              role="dialog"
              aria-label="Sidecar backend status"
              data-testid="sidecar-popover"
              style={{
                top: "calc(100% + 6px)",
                right: 0,
                width: 332,
                padding: 14,
                display: "flex",
                flexDirection: "column",
                gap: 10,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  paddingBottom: 8,
                  borderBottom: "1px solid var(--ms-border)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                  <span
                    aria-hidden
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: "50%",
                      background: connecting
                        ? "#d97706"
                        : isOnline
                          ? "#12b76a"
                          : "#d92d20",
                    }}
                  />
                  <span style={{ fontWeight: 600, fontSize: 13 }}>
                    Backend Sidecar
                  </span>
                </div>
                {health?.version ? (
                  <span
                    className="ms-mono ms-muted"
                    style={{ fontSize: 11 }}
                  >
                    v{health.version}
                  </span>
                ) : null}
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>Mode</span>
                  <span style={{ ...POPOVER_VALUE_STYLE, fontWeight: 550 }}>
                    {modeLabel}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>PID</span>
                  <span className="ms-mono" style={POPOVER_VALUE_STYLE}>
                    {resolvedPid > 0 ? resolvedPid : "—"}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>boot_ms</span>
                  <span className="ms-mono" style={POPOVER_VALUE_STYLE}>
                    {resolvedBootMs !== null
                      ? `${Math.round(resolvedBootMs)} ms`
                      : "—"}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>active_workers</span>
                  <span className="ms-mono" style={POPOVER_VALUE_STYLE}>
                    {health ? health.active_workers : "—"}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>heavy_modules_loaded</span>
                  {heavyModules === null ? (
                    <span className="ms-mono" style={POPOVER_VALUE_STYLE}>
                      —
                    </span>
                  ) : heavyModules.length === 0 ? (
                    <span
                      className="ms-mono"
                      style={{
                        fontSize: 11,
                        fontWeight: 600,
                        color: "#027a48",
                        background: "#ecfdf3",
                        border: "1px solid #a6f4c5",
                        borderRadius: 999,
                        padding: "1px 8px",
                        whiteSpace: "nowrap",
                      }}
                    >
                      0 (lazy)
                    </span>
                  ) : (
                    <span
                      className="ms-mono"
                      title={heavyModules.join(", ")}
                      style={POPOVER_VALUE_STYLE}
                    >
                      {heavyModules.length}
                    </span>
                  )}
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>detectors</span>
                  <span className="ms-mono" style={POPOVER_VALUE_STYLE}>
                    {detectorCount > 0 || health ? detectorCount : "—"}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>base_url</span>
                  <span
                    className="ms-mono"
                    title={backendInfo?.base_url ?? undefined}
                    style={POPOVER_VALUE_STYLE}
                  >
                    {backendInfo?.base_url || "—"}
                  </span>
                </div>

                <div style={POPOVER_ROW_STYLE}>
                  <span style={POPOVER_LABEL_STYLE}>cas_root</span>
                  <span
                    className="ms-mono"
                    title={resolvedCasRoot || undefined}
                    style={POPOVER_VALUE_STYLE}
                  >
                    {resolvedCasRoot || "—"}
                  </span>
                </div>
              </div>

              <div
                style={{
                  paddingTop: 8,
                  borderTop: "1px solid var(--ms-border)",
                  display: "flex",
                  justifyContent: "flex-end",
                }}
              >
                {isOnline ? (
                  <button
                    type="button"
                    className="ms-btn"
                    style={{ width: "100%", padding: "6px 10px", fontSize: 12 }}
                    disabled={connecting}
                    onClick={() => {
                      setOpenPopover(null);
                      onRestartBackend();
                    }}
                  >
                    <RotateCcw size={13} aria-hidden />
                    Restart backend
                  </button>
                ) : (
                  <button
                    type="button"
                    className="ms-btn ms-btn--primary"
                    style={{ width: "100%", padding: "6px 10px", fontSize: 12 }}
                    disabled={connecting}
                    onClick={() => {
                      setOpenPopover(null);
                      onReconnectBackend();
                    }}
                  >
                    <RefreshCw size={13} aria-hidden />
                    Reconnect
                  </button>
                )}
              </div>
            </div>
          ) : null}
        </div>

        <div ref={settingsContainerRef} style={{ position: "relative" }}>
          <button
            type="button"
            className="ms-titlebar-btn"
            style={{ width: 28, padding: 0 }}
            aria-label="Workbench settings"
            aria-expanded={openPopover === "settings"}
            aria-haspopup="dialog"
            data-active={openPopover === "settings" ? "true" : undefined}
            data-testid="settings-btn"
            title="Workbench settings"
            onClick={() =>
              setOpenPopover((prev) =>
                prev === "settings" ? null : "settings",
              )
            }
          >
            <Settings size={14} aria-hidden />
          </button>

          {openPopover === "settings" ? (
            <div
              className="ms-popover"
              role="dialog"
              aria-label="Workbench settings"
              data-testid="settings-popover"
              style={{
                top: "calc(100% + 6px)",
                right: 0,
                width: 348,
                padding: 14,
                display: "flex",
                flexDirection: "column",
                gap: 12,
              }}
            >
              <div
                style={{
                  fontWeight: 600,
                  fontSize: 13,
                  paddingBottom: 8,
                  borderBottom: "1px solid var(--ms-border)",
                }}
              >
                Workbench Settings
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 12,
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    <div
                      style={{
                        fontSize: 12.5,
                        fontWeight: 550,
                        color: "var(--ms-ink)",
                      }}
                    >
                      Auto-screen on file drop
                    </div>
                    <div
                      style={{
                        fontSize: 11.5,
                        color: "var(--ms-ink-2)",
                      }}
                    >
                      拖入文件后自动开始离线排查
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={settings.autoScreenOnDrop}
                    aria-label="Auto-screen on file drop"
                    data-testid="setting-auto-screen-drop"
                    className="ms-toggle"
                    onClick={() =>
                      onUpdateSettings({
                        autoScreenOnDrop: !settings.autoScreenOnDrop,
                      })
                    }
                  >
                    <span className="ms-toggle-track">
                      <span className="ms-toggle-thumb" />
                    </span>
                  </button>
                </div>
                <p
                  className="ms-muted"
                  style={{ margin: 0, fontSize: 11.5, lineHeight: 1.4 }}
                >
                  Drag a PDF or Source Data onto the window to start offline
                  screening immediately.
                </p>
              </div>

              <div
                style={{
                  height: 1,
                  background: "var(--ms-border)",
                }}
              />

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                }}
              >
                <span
                  style={{
                    fontSize: 12.5,
                    fontWeight: 550,
                    color: "var(--ms-ink)",
                  }}
                >
                  Default screening tier
                </span>

                <div
                  role="group"
                  aria-label="Default screening tier"
                  data-testid="setting-default-tier"
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    padding: 2,
                    borderRadius: 7,
                    background: "var(--ms-surface-2)",
                    border: "1px solid var(--ms-border)",
                    gap: 2,
                  }}
                >
                  {(["fast", "full"] as const).map((tierValue) => {
                    const selected = settings.defaultTier === tierValue;
                    const label = tierValue === "fast" ? "Fast" : "Full";
                    return (
                      <button
                        key={tierValue}
                        type="button"
                        aria-pressed={selected}
                        onClick={() =>
                          onUpdateSettings({ defaultTier: tierValue })
                        }
                        style={{
                          font: "inherit",
                          fontSize: 12,
                          fontWeight: selected ? 600 : 500,
                          padding: "3px 10px",
                          borderRadius: 5,
                          border: selected
                            ? "1px solid var(--ms-border)"
                            : "1px solid transparent",
                          background: selected ? "#ffffff" : "transparent",
                          color: selected
                            ? "var(--ms-ink)"
                            : "var(--ms-muted)",
                          boxShadow: selected
                            ? "0 1px 2px rgb(17 24 39 / 0.06)"
                            : "none",
                          cursor: "pointer",
                          transition:
                            "background 120ms ease, color 120ms ease",
                        }}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div
                style={{
                  height: 1,
                  background: "var(--ms-border)",
                }}
              />

              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 12,
                  }}
                >
                  <span
                    style={{
                      fontSize: 12.5,
                      fontWeight: 550,
                      color: "var(--ms-ink)",
                    }}
                  >
                    Default LLM narrative
                  </span>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={settings.useLlmDefault}
                    aria-label="Default LLM narrative"
                    data-testid="setting-default-llm"
                    className="ms-toggle"
                    onClick={() =>
                      onUpdateSettings({
                        useLlmDefault: !settings.useLlmDefault,
                      })
                    }
                  >
                    <span className="ms-toggle-track">
                      <span className="ms-toggle-thumb" />
                    </span>
                  </button>
                </div>
                <p
                  className="ms-muted"
                  style={{ margin: 0, fontSize: 11.5, lineHeight: 1.4 }}
                >
                  Offline mode displays tool-call traces only; LLM mode requires
                  an API key.
                </p>
              </div>
            </div>
          ) : null}
        </div>

        <button
          type="button"
          className="ms-titlebar-btn"
          aria-label="Toggle evidence drawer"
          aria-expanded={evidenceOpen}
          data-active={evidenceOpen ? "true" : undefined}
          data-testid="toggle-evidence-drawer"
          title={
            evidenceOpen ? "Hide evidence drawer" : "Show evidence drawer"
          }
          onClick={onToggleEvidence}
        >
          {evidenceOpen ? (
            <PanelRightClose size={15} aria-hidden />
          ) : (
            <PanelRightOpen size={15} aria-hidden />
          )}
          <span>Evidence</span>
        </button>

        <div className="ms-win-controls">
          <button
            type="button"
            className="ms-win-btn"
            style={disabledWinBtnStyle}
            disabled={!isTauri}
            aria-label="Minimize window"
            data-testid="win-minimize"
            title={isTauri ? "Minimize" : "Minimize (desktop app only)"}
            onClick={() => void handleMinimize()}
          >
            <Minus size={14} aria-hidden />
          </button>

          <button
            type="button"
            className="ms-win-btn"
            style={disabledWinBtnStyle}
            disabled={!isTauri}
            aria-label={isMaximized ? "Restore window" : "Maximize window"}
            data-testid="win-maximize"
            title={
              !isTauri
                ? "Maximize (desktop app only)"
                : isMaximized
                  ? "Restore"
                  : "Maximize"
            }
            onClick={() => void handleToggleMaximize()}
          >
            {isMaximized ? (
              <Copy size={12} aria-hidden style={{ transform: "scaleX(-1)" }} />
            ) : (
              <Square size={12} aria-hidden />
            )}
          </button>

          <button
            type="button"
            className="ms-win-btn ms-win-btn--close"
            style={disabledWinBtnStyle}
            disabled={!isTauri}
            aria-label="Close window"
            data-testid="win-close"
            title={isTauri ? "Close" : "Close (desktop app only)"}
            onClick={() => void handleClose()}
          >
            <X size={14} aria-hidden />
          </button>
        </div>
      </div>
    </header>
  );
}
