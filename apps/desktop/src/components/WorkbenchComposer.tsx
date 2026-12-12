import { useEffect, useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent } from "react";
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
import type { ManuSiftApiClient } from "../lib/api";
import type { AggregatedIssue, ProbeResult } from "../lib/types";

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

const chipBaseStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: 5,
  maxWidth: 260,
  padding: "3px 6px 3px 9px",
  borderRadius: 999,
  border: "1px solid var(--ms-border)",
  background: "var(--ms-surface-2)",
  color: "var(--ms-ink-2)",
  fontSize: 12,
  lineHeight: 1.25,
};

const chipActionBtnStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: 5,
  padding: "3px 9px",
  borderRadius: 999,
  border: "1px dashed var(--ms-border-strong)",
  background: "#ffffff",
  color: "var(--ms-ink-2)",
  font: "inherit",
  fontSize: 12,
  fontWeight: 500,
  cursor: "pointer",
  whiteSpace: "nowrap",
};

const chipClearBtnStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  justifyContent: "center",
  width: 18,
  height: 18,
  padding: 0,
  border: "none",
  borderRadius: 999,
  background: "transparent",
  color: "var(--ms-muted)",
  cursor: "pointer",
  flex: "none",
};

const chipLabelStyle: CSSProperties = {
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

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
  const probeContainerRef = useRef<HTMLDivElement | null>(null);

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

  useEffect(() => {
    if (!probeOpen) {
      return;
    }
    const onPointerDown = (event: MouseEvent): void => {
      const container = probeContainerRef.current;
      if (container && !container.contains(event.target as Node)) {
        setProbeOpen(false);
      }
    };
    const onKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key === "Escape") {
        setProbeOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [probeOpen]);

  const detectors =
    availableDetectors.length > 0
      ? availableDetectors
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
    <div className="ms-composer-dock">
      <div
        className="ms-composer-card"
        style={{
          position: "relative",
          display: "flex",
          flexDirection: "column",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 6,
            padding: "9px 12px 4px",
          }}
        >
          {pdfPath.trim() ? (
            <span
              style={{
                ...chipBaseStyle,
                background: "var(--sev-low-bg)",
                borderColor: "var(--sev-low-border)",
                color: "var(--ms-accent)",
                fontWeight: 550,
              }}
              title={pdfPath}
            >
              <FileText size={12} style={{ flex: "none" }} aria-hidden />
              <span className="ms-mono" style={chipLabelStyle}>
                {basename(pdfPath)}
              </span>
              <button
                type="button"
                style={chipClearBtnStyle}
                disabled={isRunning}
                onClick={() => onPdfPathChange("")}
                aria-label="Clear PDF path"
                title="Remove PDF"
              >
                <X size={12} aria-hidden />
              </button>
            </span>
          ) : null}

          <button
            type="button"
            style={{
              ...chipActionBtnStyle,
              opacity: isRunning ? 0.5 : 1,
              cursor: isRunning ? "not-allowed" : "pointer",
            }}
            disabled={isRunning}
            onClick={onPickPdf}
            title="Choose a manuscript PDF"
          >
            <FolderOpen size={12} aria-hidden />
            Browse PDF
          </button>

          {!isTauri ? (
            <button
              type="button"
              data-testid="composer-path-toggle"
              style={{
                ...chipActionBtnStyle,
                borderStyle: "solid",
                background: showPathInput ? "var(--ms-surface-2)" : "#ffffff",
                opacity: isRunning ? 0.5 : 1,
                cursor: isRunning ? "not-allowed" : "pointer",
              }}
              disabled={isRunning}
              onClick={() => setShowPathInput((prev) => !prev)}
              aria-expanded={showPathInput}
              title="Paste a local PDF path (browser mode)"
            >
              <Link2 size={12} aria-hidden />
              Path
            </button>
          ) : null}

          {companionPaths.map((path) => (
            <span key={path} style={chipBaseStyle} title={path}>
              <FileSpreadsheet
                size={12}
                style={{ flex: "none", color: "var(--ms-muted)" }}
                aria-hidden
              />
              <span className="ms-mono" style={chipLabelStyle}>
                {basename(path)}
              </span>
              <button
                type="button"
                style={chipClearBtnStyle}
                disabled={isRunning}
                onClick={() => handleRemoveCompanion(path)}
                aria-label={`Remove ${basename(path)}`}
                title={`Remove ${basename(path)}`}
              >
                <X size={12} aria-hidden />
              </button>
            </span>
          ))}

          <button
            type="button"
            style={{
              ...chipActionBtnStyle,
              opacity: isRunning ? 0.5 : 1,
              cursor: isRunning ? "not-allowed" : "pointer",
            }}
            disabled={isRunning}
            onClick={onPickCompanions}
            title="Attach companion Source Data (.xlsx, .csv, etc.)"
          >
            <Plus size={12} aria-hidden />
            Source Data
          </button>

          {selectedIssue ? (
            <span
              style={{
                ...chipBaseStyle,
                marginLeft: "auto",
                background: "var(--sev-medium-bg)",
                borderColor: "var(--sev-medium-border)",
                color: "var(--sev-medium)",
                fontWeight: 550,
                maxWidth: 300,
              }}
              title={`Scoped to issue: ${selectedIssue.title}`}
            >
              <Target size={12} style={{ flex: "none" }} aria-hidden />
              <span style={chipLabelStyle}>Scoped: {scopedTitle}</span>
              <button
                type="button"
                style={{ ...chipClearBtnStyle, color: "var(--sev-medium)" }}
                onClick={onClearSelectedIssue}
                aria-label="Clear scoped issue"
                title="Clear issue scope"
              >
                <X size={12} aria-hidden />
              </button>
            </span>
          ) : null}
        </div>

        {!isTauri && showPathInput ? (
          <div style={{ padding: "4px 12px 2px" }}>
            <input
              type="text"
              data-testid="composer-path-input"
              className="ms-input ms-mono"
              value={pdfPath}
              disabled={isRunning}
              onChange={(event) => onPdfPathChange(event.target.value)}
              placeholder="Paste local PDF path, e.g. D:\papers\manuscript.pdf"
              style={{
                fontSize: 12,
                padding: "5px 8px",
              }}
            />
          </div>
        ) : null}

        <div style={{ padding: "4px 12px 2px" }}>
          <textarea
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
            style={{
              width: "100%",
              border: "none",
              outline: "none",
              resize: "none",
              background: "transparent",
              font: "inherit",
              fontSize: 13.5,
              lineHeight: 1.5,
              color: "var(--ms-ink)",
              padding: "4px 2px",
              cursor: activeJobId ? "text" : "not-allowed",
              opacity: activeJobId ? 1 : 0.72,
            }}
          />
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            flexWrap: "wrap",
            padding: "6px 10px 9px",
            borderTop: "1px solid var(--ms-border)",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 7, flexWrap: "wrap" }}>
            <div
              role="group"
              aria-label="Screening tier"
              style={{
                display: "inline-flex",
                padding: 2,
                borderRadius: 999,
                border: "1px solid var(--ms-border)",
                background: "var(--ms-surface-2)",
              }}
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
                    style={{
                      border: "none",
                      borderRadius: 999,
                      padding: "3px 10px",
                      font: "inherit",
                      fontSize: 12,
                      fontWeight: active ? 650 : 500,
                      background: active ? "#ffffff" : "transparent",
                      color: active ? "var(--ms-ink)" : "var(--ms-muted)",
                      boxShadow: active
                        ? "0 1px 2px rgb(17 24 39 / 0.08)"
                        : "none",
                      cursor: isRunning ? "not-allowed" : "pointer",
                      opacity: isRunning ? 0.55 : 1,
                    }}
                  >
                    {option === "fast" ? "Fast" : "Full"}
                  </button>
                );
              })}
            </div>

            {isRunning ? (
              <button
                type="button"
                data-testid="composer-screen-btn"
                className="ms-btn ms-btn--danger"
                onClick={onCancelScreen}
                style={{ padding: "5px 11px", fontSize: 12.5, borderRadius: 8 }}
              >
                <Square size={12} aria-hidden />
                Cancel
              </button>
            ) : (
              <button
                type="button"
                data-testid="composer-screen-btn"
                className={
                  canScreen && !activeJobId
                    ? "ms-btn ms-btn--primary"
                    : "ms-btn"
                }
                disabled={!canScreen}
                onClick={onStartScreen}
                title={
                  canScreen
                    ? `Run ${tier} screening on ${basename(pdfPath)}`
                    : "Attach a PDF to run screening"
                }
                style={{ padding: "5px 11px", fontSize: 12.5, borderRadius: 8 }}
              >
                <Play size={12} aria-hidden />
                Screen
              </button>
            )}

            <div ref={probeContainerRef} style={{ position: "relative" }}>
              <button
                type="button"
                data-testid="probe-popover-btn"
                className="ms-btn"
                disabled={!canProbe}
                aria-expanded={probeOpen}
                aria-haspopup="dialog"
                onClick={() => setProbeOpen((prev) => !prev)}
                title={
                  canProbe
                    ? "Run a single detector against the cached document parse (0 re-parses)"
                    : "Screen or select a manuscript first to run a targeted probe"
                }
                style={{
                  padding: "5px 10px",
                  fontSize: 12,
                  borderRadius: 8,
                  background: probeOpen ? "var(--ms-surface-2)" : "#ffffff",
                }}
              >
                <FlaskConical
                  size={13}
                  style={{ color: canProbe ? "var(--ms-accent)" : undefined }}
                  aria-hidden
                />
                Probe (0 Re-parse)
              </button>

              {probeOpen && canProbe ? (
                <div
                  className="ms-popover"
                  role="dialog"
                  aria-label="Targeted Detector Probe"
                  style={{
                    bottom: "calc(100% + 8px)",
                    left: 0,
                    width: 380,
                    maxWidth: "min(380px, calc(100vw - 48px))",
                    padding: 12,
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
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        fontWeight: 650,
                        fontSize: 13,
                      }}
                    >
                      <FlaskConical
                        size={14}
                        style={{ color: "var(--ms-accent)" }}
                        aria-hidden
                      />
                      Targeted Probe (0 Re-parse)
                    </div>
                    <button
                      type="button"
                      className="ms-btn ms-btn--ghost"
                      onClick={() => setProbeOpen(false)}
                      aria-label="Close probe popover"
                      style={{ padding: 4 }}
                    >
                      <X size={14} aria-hidden />
                    </button>
                  </div>

                  <p className="ms-muted" style={{ margin: 0, fontSize: 12 }}>
                    Run one detector directly against the cached parse without
                    re-parsing the PDF.
                  </p>

                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <select
                      aria-label="Detector"
                      className="ms-input ms-mono"
                      value={effectiveDetector}
                      disabled={probeLoading}
                      onChange={(event) => setProbeDetector(event.target.value)}
                      style={{
                        flex: 1,
                        fontSize: 12,
                        padding: "5px 8px",
                      }}
                    >
                      {detectors.map((det) => (
                        <option key={det} value={det}>
                          {det}
                        </option>
                      ))}
                    </select>

                    <button
                      type="button"
                      className="ms-btn ms-btn--primary"
                      disabled={!effectiveDetector || probeLoading}
                      onClick={() => void handleRunProbe()}
                      style={{ padding: "5px 11px", fontSize: 12 }}
                    >
                      {probeLoading ? (
                        <Loader2 size={13} className="ms-spin" aria-hidden />
                      ) : (
                        <Zap size={13} aria-hidden />
                      )}
                      {probeLoading ? "Probing…" : "Run Probe"}
                    </button>
                  </div>

                  {probeError ? (
                    <div
                      role="alert"
                      className="ms-mono"
                      style={{
                        padding: "7px 9px",
                        borderRadius: 6,
                        border: "1px solid var(--sev-high-border)",
                        background: "var(--sev-high-bg)",
                        color: "var(--sev-high)",
                        fontSize: 11.5,
                        wordBreak: "break-word",
                      }}
                    >
                      {probeError}
                    </div>
                  ) : null}

                  {probeResult ? (
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                        borderTop: "1px solid var(--ms-border)",
                        paddingTop: 9,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          alignItems: "center",
                          gap: 6,
                        }}
                      >
                        <span
                          className="ms-badge"
                          style={{
                            color: "#047857",
                            background: "#ecfdf5",
                            borderColor: "#a7f3d0",
                            fontWeight: 700,
                          }}
                          title={`parse_pdf_calls: ${probeResult.parse_pdf_calls}`}
                        >
                          <Zap size={11} aria-hidden />
                          {probeResult.parse_pdf_calls === 0
                            ? "0 re-parses"
                            : `${probeResult.parse_pdf_calls} re-parse${probeResult.parse_pdf_calls === 1 ? "" : "s"}`}
                        </span>

                        <span
                          className={
                            probeResult.cache_hit
                              ? "ms-badge ms-badge--low"
                              : "ms-badge ms-badge--info"
                          }
                        >
                          {probeResult.cache_hit ? "cache hit" : "no cache hit"}
                        </span>

                        <span className="ms-trace-duration">
                          {formatMs(probeResult.duration_ms)}
                        </span>
                      </div>

                      {probeResult.findings.length === 0 ? (
                        <p className="ms-muted" style={{ margin: 0, fontSize: 12 }}>
                          No findings reported by{" "}
                          <span className="ms-mono">{probeResult.detector}</span>.
                        </p>
                      ) : (
                        <div
                          style={{
                            display: "flex",
                            flexDirection: "column",
                            gap: 5,
                            maxHeight: 190,
                            overflowY: "auto",
                          }}
                        >
                          {probeResult.findings.map((finding) => (
                            <button
                              key={finding.finding_id}
                              type="button"
                              onClick={() => onSelectFindingId(finding.finding_id)}
                              title={`Inspect ${finding.finding_id}: ${finding.title}`}
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 6,
                                width: "100%",
                                padding: "6px 8px",
                                borderRadius: 7,
                                border: "1px solid var(--ms-border)",
                                borderLeft: `3px solid var(--sev-${finding.severity})`,
                                background: "#ffffff",
                                cursor: "pointer",
                                textAlign: "left",
                                font: "inherit",
                                fontSize: 12,
                              }}
                            >
                              <span
                                className={`ms-badge ms-badge--${finding.severity}`}
                                style={{ flex: "none", fontSize: 10.5, padding: "1px 6px" }}
                              >
                                {finding.severity}
                              </span>
                              <span
                                style={{
                                  flex: 1,
                                  minWidth: 0,
                                  overflow: "hidden",
                                  textOverflow: "ellipsis",
                                  whiteSpace: "nowrap",
                                  color: "var(--ms-ink)",
                                  fontWeight: 550,
                                }}
                              >
                                {finding.title}
                              </span>
                              <FileSearch
                                size={12}
                                style={{ color: "var(--ms-accent)", flex: "none" }}
                                aria-hidden
                              />
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
            <button
              type="button"
              data-testid="composer-llm-toggle"
              aria-pressed={useLlm}
              disabled={isAsking}
              onClick={() => onUseLlmChange(!useLlm)}
              title={
                useLlm
                  ? "LLM mode (requires API key): streams thinking trace when present + tool traces + LLM narrative. Click to switch to Offline."
                  : "Offline deterministic mode (no API key): shows read-only tool call traces only, never a thinking trace. Click to switch to LLM (requires API key)."
              }
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                padding: "4px 10px",
                borderRadius: 999,
                border: useLlm
                  ? "1px solid var(--sev-low-border)"
                  : "1px solid var(--ms-border)",
                background: useLlm ? "var(--sev-low-bg)" : "var(--ms-surface-2)",
                color: useLlm ? "var(--ms-accent)" : "var(--ms-ink-2)",
                font: "inherit",
                fontSize: 12,
                fontWeight: 600,
                cursor: isAsking ? "not-allowed" : "pointer",
                opacity: isAsking ? 0.55 : 1,
                whiteSpace: "nowrap",
              }}
            >
              {useLlm ? (
                <>
                  <Sparkles size={12} aria-hidden />
                  LLM
                </>
              ) : (
                <>
                  <Terminal size={12} aria-hidden />
                  Offline
                </>
              )}
            </button>

            {isAsking ? (
              <button
                type="button"
                data-testid="composer-send-btn"
                className="ms-btn ms-btn--danger"
                onClick={onCancelTurn}
                style={{
                  padding: "5px 12px",
                  fontSize: 12.5,
                  borderRadius: 999,
                }}
              >
                <Square size={12} aria-hidden />
                Stop
              </button>
            ) : (
              <button
                type="button"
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
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: 5,
                  padding: "5px 12px",
                  borderRadius: 999,
                  border: "1px solid transparent",
                  background: canSubmitQuestion
                    ? "var(--ms-ink)"
                    : "var(--ms-surface-3)",
                  color: canSubmitQuestion ? "#ffffff" : "var(--ms-faint)",
                  font: "inherit",
                  fontSize: 12.5,
                  fontWeight: 600,
                  cursor: canSubmitQuestion ? "pointer" : "not-allowed",
                  transition: "background 120ms ease",
                }}
              >
                <ArrowUp size={14} aria-hidden />
                Send
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
