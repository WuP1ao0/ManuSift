import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  Calculator,
  Check,
  Copy,
  Database,
  ExternalLink,
  FileText,
  Info,
  Quote,
  ShieldAlert,
  Tag,
} from "lucide-react";
import { extractPrimaryFindingPage, formatPageLabel } from "../lib/pages";
import type {
  CalibratedFinding,
  GenericEvidence,
  MetadataEvidence,
  Severity,
  StatCheckEvidence,
  TextSpanEvidence,
} from "../lib/types";

export interface StatAndTextInspectorProps {
  finding: CalibratedFinding;
  onJumpToPage?: (page: number) => void;
  onVerifyStat?: (finding: CalibratedFinding) => void;
}

interface SuspiciousToolMatch {
  tool: string;
  tier: "high" | "medium";
  reason: string;
  regex: RegExp;
}

const SUSPICIOUS_TOOLS: readonly SuspiciousToolMatch[] = [
  {
    tool: "Adobe Photoshop",
    tier: "high",
    reason: "Raster photo-manipulation editor detected in figure/PDF provenance.",
    regex: /adobe\s+photoshop|photoshop/i,
  },
  {
    tool: "GIMP",
    tier: "high",
    reason: "Raster image editor detected in provenance metadata.",
    regex: /\bgimp\b/i,
  },
  {
    tool: "Affinity Photo",
    tier: "high",
    reason: "Raster photo editor detected in provenance metadata.",
    regex: /affinity\s+photo/i,
  },
  {
    tool: "PaintShop Pro",
    tier: "high",
    reason: "Raster image editor detected in provenance metadata.",
    regex: /paint\s*shop/i,
  },
  {
    tool: "AI Image Generator",
    tier: "high",
    reason: "Generative AI tool signature detected in metadata.",
    regex: /midjourney|dall-?e|stable\s*diffusion|firefly|comfyui|automatic1111/i,
  },
  {
    tool: "CorelDRAW",
    tier: "medium",
    reason: "Graphics editing suite detected in document metadata.",
    regex: /corel\s*draw|corel\s*photo/i,
  },
  {
    tool: "Adobe Illustrator",
    tier: "medium",
    reason: "Vector/figure editing tool detected in provenance metadata.",
    regex: /adobe\s+illustrator/i,
  },
  {
    tool: "Canva",
    tier: "medium",
    reason: "Graphic design software detected in document metadata.",
    regex: /\bcanva\b/i,
  },
];

function humanizeCode(raw: string): string {
  const known: Record<string, string> = {
    stat_pvalue: "p-Value Consistency",
    stat_grim: "GRIM Granularity Test",
    stat_grimmer: "GRIMMER SD Test",
    stat_sprite: "SPRITE Distribution",
    figure_grim: "Figure GRIM Check",
    figure_stat_text: "Figure Stat Text Check",
    text_tortured_phrases: "Tortured Phrase",
    text_patterns: "Text Pattern Anomaly",
    paper_mill_template: "Paper-Mill Template",
    paper_mill_authorship: "Paper-Mill Authorship",
    cited_retraction: "Cited Retracted Paper",
    data_availability_concern: "Data Availability Concern",
  };
  if (known[raw]) {
    return known[raw];
  }
  return raw
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function formatNumericValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  const abs = Math.abs(value);
  if (abs > 0 && abs < 0.0001) {
    return value.toExponential(3);
  }
  if (abs >= 1000) {
    return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  if (Number.isInteger(value)) {
    return String(value);
  }
  if (abs < 1) {
    return Number(value.toFixed(5)).toString();
  }
  return Number(value.toFixed(4)).toString();
}

function extractFallbackPage(finding: CalibratedFinding): number | null {
  return extractPrimaryFindingPage(finding);
}

function escapeRegExp(input: string): string {
  return input.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function renderHighlightedText(
  text: string,
  pattern: string | RegExp | null | undefined,
  severity: Severity,
): React.ReactNode {
  if (!pattern) {
    return text;
  }
  let regex: RegExp;
  if (typeof pattern === "string") {
    const trimmed = pattern.trim();
    if (!trimmed) {
      return text;
    }
    regex = new RegExp(`(${escapeRegExp(trimmed)})`, "gi");
  } else {
    const flags = pattern.flags.includes("g")
      ? pattern.flags
      : `${pattern.flags}g`;
    regex = new RegExp(`(${pattern.source})`, flags);
  }

  const parts = text.split(regex);
  if (parts.length <= 1) {
    return text;
  }

  const bgVar =
    severity === "high"
      ? "var(--sev-high-bg)"
      : severity === "medium"
        ? "var(--sev-medium-bg)"
        : "var(--sev-low-bg)";
  const fgVar =
    severity === "high"
      ? "var(--sev-high)"
      : severity === "medium"
        ? "var(--sev-medium)"
        : "var(--sev-low)";
  const borderVar =
    severity === "high"
      ? "var(--sev-high-border)"
      : severity === "medium"
        ? "var(--sev-medium-border)"
        : "var(--sev-low-border)";

  return parts.map((part, idx) => {
    if (idx % 2 === 1) {
      return (
        <mark
          key={`${idx}-${part}`}
          style={{
            background: bgVar,
            color: fgVar,
            border: `1px solid ${borderVar}`,
            borderRadius: 4,
            padding: "0 4px",
            fontWeight: 650,
          }}
        >
          {part}
        </mark>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function CalibrationBadge({
  original,
  finalSeverity,
}: {
  original: Severity | null | undefined;
  finalSeverity: Severity;
}): React.JSX.Element {
  if (!original) {
    return (
      <span className="ms-badge" data-severity={finalSeverity}>
        {finalSeverity}
      </span>
    );
  }
  const changed = original !== finalSeverity;
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        padding: "2px 8px",
        borderRadius: 999,
        border: "1px solid var(--ms-border)",
        background: "var(--ms-surface-2)",
        fontSize: 11.5,
      }}
      title={
        changed
          ? `Calibrated from ${original} to ${finalSeverity}`
          : `Confirmed severity: ${finalSeverity}`
      }
    >
      <span
        className="ms-mono"
        style={{
          textTransform: "uppercase",
          fontWeight: 600,
          color: "var(--ms-muted)",
          textDecoration: changed ? "line-through" : "none",
        }}
      >
        {original}
      </span>
      <span style={{ color: "var(--ms-faint)" }}>→</span>
      <span className="ms-badge" data-severity={finalSeverity}>
        {finalSeverity}
      </span>
    </span>
  );
}

function InspectorHeader({
  finding,
  kindLabel,
  page,
  onJumpToPage,
  extraAction,
}: {
  finding: CalibratedFinding;
  kindLabel: string;
  page: number | null;
  onJumpToPage?: (page: number) => void;
  extraAction?: React.ReactNode;
}): React.JSX.Element {
  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "flex-start",
        justifyContent: "space-between",
        gap: 10,
        paddingBottom: 10,
        borderBottom: "1px solid var(--ms-border)",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 5, minWidth: 0, flex: 1 }}>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          <CalibrationBadge
            original={finding.original_severity}
            finalSeverity={finding.severity}
          />
          <span className="ms-badge ms-mono">{finding.detector}</span>
          <span className="ms-badge">{kindLabel}</span>
          <span className="ms-mono ms-faint" style={{ fontSize: 11.5 }}>
            {finding.finding_id}
          </span>
        </div>

        <h3
          className="ms-serif"
          style={{
            margin: 0,
            fontSize: 16.5,
            fontWeight: 650,
            color: "var(--ms-ink)",
            lineHeight: 1.35,
          }}
        >
          {finding.title}
        </h3>

        {finding.location ? (
          <div style={{ fontSize: 12, color: "var(--ms-muted)" }}>
            Location:{" "}
            <span className="ms-mono" style={{ color: "var(--ms-ink-2)" }}>
              {finding.location}
            </span>
          </div>
        ) : null}
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 6, flex: "none" }}>
        {extraAction}
        {onJumpToPage && page !== null ? (
          <button
            type="button"
            className="ms-btn"
            style={{ padding: "5px 10px", fontSize: 12 }}
            onClick={() => onJumpToPage(page)}
          >
            <ExternalLink size={13} />
            Jump to {formatPageLabel(page)}
          </button>
        ) : null}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 1. StatCheckCard                                                   */
/* ------------------------------------------------------------------ */

function analyzeStatCheck(evidence: StatCheckEvidence): {
  absDelta: number | null;
  signedDelta: number | null;
  isPValueTest: boolean;
  alphaReversal: null | {
    direction: "claimed_sig_actually_nonsig" | "claimed_nonsig_actually_sig";
    reportedSig: boolean;
    recomputedSig: boolean;
  };
} {
  const rep = evidence.reported_value;
  const rec = evidence.recomputed_value;
  const hasBoth =
    rep !== null &&
    rep !== undefined &&
    rec !== null &&
    rec !== undefined &&
    Number.isFinite(rep) &&
    Number.isFinite(rec);

  const absDelta = hasBoth ? Math.abs(rep - rec) : null;
  const signedDelta = hasBoth ? rec - rep : null;

  const isGranularityOnly = /grim|grimmer|sprite/i.test(evidence.test_type);
  const mentionsPValue =
    /p[_-]?val|stat_?check|chi|t_?test|f_?test|anova|cor|z_?test/i.test(
      evidence.test_type,
    ) || /\bp\s*[=<>≤≥]/i.test(evidence.reported_text || "");
  const isPValueTest =
    hasBoth &&
    !isGranularityOnly &&
    mentionsPValue &&
    rep >= 0 &&
    rep <= 1 &&
    rec >= 0 &&
    rec <= 1;

  let alphaReversal: {
    direction: "claimed_sig_actually_nonsig" | "claimed_nonsig_actually_sig";
    reportedSig: boolean;
    recomputedSig: boolean;
  } | null = null;

  if (isPValueTest) {
    const reportedSig = rep < 0.05;
    const recomputedSig = rec < 0.05;
    if (reportedSig !== recomputedSig) {
      alphaReversal = {
        direction: reportedSig
          ? "claimed_sig_actually_nonsig"
          : "claimed_nonsig_actually_sig",
        reportedSig,
        recomputedSig,
      };
    }
  }

  return { absDelta, signedDelta, isPValueTest, alphaReversal };
}

function StatCheckCard({
  finding,
  evidence,
  onJumpToPage,
  onVerifyStat,
}: {
  finding: CalibratedFinding;
  evidence: StatCheckEvidence;
  onJumpToPage?: (page: number) => void;
  onVerifyStat?: (finding: CalibratedFinding) => void;
}): React.JSX.Element {
  const [copied, setCopied] = useState(false);
  const page = extractFallbackPage(finding);
  const analysis = useMemo(() => analyzeStatCheck(evidence), [evidence]);

  const handleCopy = (): void => {
    const text = evidence.reported_text || finding.evidence_summary;
    if (!text || !navigator.clipboard) {
      return;
    }
    navigator.clipboard
      .writeText(text)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1600);
      })
      .catch(() => {
        // Ignore clipboard denial in restricted environments
      });
  };

  // Scale domain for compact visual p-value threshold bar
  const scaleMax = useMemo(() => {
    if (!analysis.isPValueTest) {
      return 0.1;
    }
    const maxVal = Math.max(
      evidence.reported_value ?? 0,
      evidence.recomputed_value ?? 0,
      0.06,
    );
    if (maxVal <= 0.1) {
      return 0.1;
    }
    if (maxVal <= 0.25) {
      return 0.25;
    }
    return 1.0;
  }, [analysis.isPValueTest, evidence.reported_value, evidence.recomputed_value]);

  const showSeparateSummary =
    Boolean(finding.evidence_summary) &&
    finding.evidence_summary.trim() !== (evidence.reported_text || "").trim();

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 14 }}
    >
      <InspectorHeader
        finding={finding}
        kindLabel={humanizeCode(evidence.test_type)}
        page={page}
        onJumpToPage={onJumpToPage}
        extraAction={
          onVerifyStat ? (
            <button
              type="button"
              className="ms-btn ms-btn--primary"
              style={{ padding: "5px 10px", fontSize: 12 }}
              onClick={() => onVerifyStat(finding)}
            >
              <Calculator size={13} />
              Verify Stat
            </button>
          ) : null
        }
      />

      {/* α = 0.05 Significance Reversal Warning Banner */}
      {analysis.alphaReversal ? (
        <div
          role="alert"
          style={{
            display: "flex",
            alignItems: "flex-start",
            gap: 10,
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--sev-high-border)",
            background: "var(--sev-high-bg)",
            color: "var(--sev-high)",
          }}
        >
          <ShieldAlert size={18} style={{ flex: "none", marginTop: 1 }} />
          <div style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12.5 }}>
            <strong style={{ fontWeight: 700 }}>
              Significance Reversal at α = 0.05 (Decision Error)
            </strong>
            <span>
              {analysis.alphaReversal.direction === "claimed_sig_actually_nonsig"
                ? `Paper reports a statistically significant result (p = ${formatNumericValue(evidence.reported_value)} < 0.05), whereas recomputation yields a non-significant value (p = ${formatNumericValue(evidence.recomputed_value)} ≥ 0.05).`
                : `Paper reports a non-significant result (p = ${formatNumericValue(evidence.reported_value)} ≥ 0.05), whereas recomputation yields a significant value (p = ${formatNumericValue(evidence.recomputed_value)} < 0.05).`}
            </span>
          </div>
        </div>
      ) : null}

      {/* Side-by-Side Comparison Boxes: Reported vs Recomputed */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))",
          gap: 10,
        }}
      >
        <div
          style={{
            padding: "12px 14px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-surface-2)",
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          <span
            style={{
              fontSize: 11,
              fontWeight: 650,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--ms-muted)",
            }}
          >
            Reported Value
          </span>
          <span
            className="ms-mono"
            style={{
              fontSize: 22,
              fontWeight: 700,
              color: "var(--ms-ink)",
              lineHeight: 1.2,
            }}
          >
            {formatNumericValue(evidence.reported_value)}
          </span>
          {analysis.isPValueTest && evidence.reported_value != null ? (
            <span className="ms-mono" style={{ fontSize: 11.5, color: "var(--ms-muted)" }}>
              {evidence.reported_value < 0.05 ? "p < 0.05 (significant)" : "p ≥ 0.05 (n.s.)"}
            </span>
          ) : null}
        </div>

        <div
          style={{
            padding: "12px 14px",
            borderRadius: "var(--ms-radius-sm)",
            border: `1px solid ${
              analysis.alphaReversal
                ? "var(--sev-high-border)"
                : analysis.absDelta !== null && analysis.absDelta > 0
                  ? "var(--sev-medium-border)"
                  : "var(--ms-border)"
            }`,
            background: analysis.alphaReversal
              ? "var(--sev-high-bg)"
              : analysis.absDelta !== null && analysis.absDelta > 0
                ? "var(--sev-medium-bg)"
                : "var(--ms-surface-2)",
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          <span
            style={{
              fontSize: 11,
              fontWeight: 650,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: analysis.alphaReversal
                ? "var(--sev-high)"
                : "var(--ms-muted)",
            }}
          >
            Recomputed Value
          </span>
          <span
            className="ms-mono"
            style={{
              fontSize: 22,
              fontWeight: 700,
              color: analysis.alphaReversal
                ? "var(--sev-high)"
                : analysis.absDelta !== null && analysis.absDelta > 0
                  ? "var(--sev-medium)"
                  : "var(--ms-ink)",
              lineHeight: 1.2,
            }}
          >
            {formatNumericValue(evidence.recomputed_value)}
          </span>
          {analysis.isPValueTest && evidence.recomputed_value != null ? (
            <span
              className="ms-mono"
              style={{
                fontSize: 11.5,
                color: analysis.alphaReversal
                  ? "var(--sev-high)"
                  : "var(--ms-muted)",
              }}
            >
              {evidence.recomputed_value < 0.05 ? "p < 0.05 (significant)" : "p ≥ 0.05 (n.s.)"}
            </span>
          ) : null}
        </div>

        {/* Delta & Sample Size Box */}
        <div
          style={{
            padding: "12px 14px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-bg-raised)",
            display: "flex",
            flexDirection: "column",
            justifyContent: "space-between",
            gap: 8,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <span
              style={{
                fontSize: 11,
                fontWeight: 650,
                textTransform: "uppercase",
                letterSpacing: "0.04em",
                color: "var(--ms-muted)",
              }}
            >
              Absolute Delta |Δ|
            </span>
            <span
              className="ms-mono"
              style={{ fontSize: 17, fontWeight: 700, color: "var(--ms-ink)" }}
            >
              {analysis.absDelta !== null
                ? formatNumericValue(analysis.absDelta)
                : "—"}
            </span>
          </div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              borderTop: "1px solid var(--ms-border)",
              paddingTop: 6,
              fontSize: 12,
            }}
          >
            <span className="ms-muted">Sample Size</span>
            <span className="ms-mono" style={{ fontWeight: 650 }}>
              {evidence.sample_n != null ? `n = ${evidence.sample_n}` : "—"}
            </span>
          </div>
        </div>
      </div>

      {/* Visual α = 0.05 Threshold Track for p-value checks */}
      {analysis.isPValueTest &&
      evidence.reported_value != null &&
      evidence.recomputed_value != null ? (
        <div
          style={{
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-bg-raised)",
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              fontSize: 11.5,
              color: "var(--ms-muted)",
            }}
          >
            <span className="ms-mono">p = 0</span>
            <span className="ms-mono" style={{ fontWeight: 650, color: "var(--ms-ink-2)" }}>
              α = 0.05 threshold
            </span>
            <span className="ms-mono">p = {scaleMax}</span>
          </div>
          <div
            style={{
              position: "relative",
              height: 18,
              borderRadius: 999,
              background: "var(--ms-surface-2)",
              border: "1px solid var(--ms-border)",
            }}
          >
            {/* Significant zone [0, 0.05] */}
            <div
              style={{
                position: "absolute",
                left: 0,
                top: 0,
                bottom: 0,
                width: `${(0.05 / scaleMax) * 100}%`,
                background: "var(--sev-low-bg)",
                borderRadius: "999px 0 0 999px",
                borderRight: "2px dashed var(--sev-high)",
              }}
            />
            {/* Reported marker */}
            <div
              title={`Reported: ${formatNumericValue(evidence.reported_value)}`}
              style={{
                position: "absolute",
                left: `${Math.min(100, (evidence.reported_value / scaleMax) * 100)}%`,
                top: "50%",
                transform: "translate(-50%, -50%)",
                width: 11,
                height: 11,
                borderRadius: "50%",
                background: "var(--ms-accent)",
                border: "2px solid var(--ms-surface)",
                boxShadow: "0 1px 3px rgba(0,0,0,0.3)",
              }}
            />
            {/* Recomputed marker */}
            <div
              title={`Recomputed: ${formatNumericValue(evidence.recomputed_value)}`}
              style={{
                position: "absolute",
                left: `${Math.min(100, (evidence.recomputed_value / scaleMax) * 100)}%`,
                top: "50%",
                transform: "translate(-50%, -50%)",
                width: 11,
                height: 11,
                borderRadius: 2,
                background: analysis.alphaReversal
                  ? "var(--sev-high)"
                  : "var(--sev-medium)",
                border: "2px solid var(--ms-surface)",
                boxShadow: "0 1px 3px rgba(0,0,0,0.3)",
              }}
            />
          </div>
          <div
            className="ms-mono"
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: 14,
              fontSize: 11,
              color: "var(--ms-muted)",
            }}
          >
            <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <span
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: "50%",
                  background: "var(--ms-accent)",
                  display: "inline-block",
                }}
              />
              Reported ({formatNumericValue(evidence.reported_value)})
            </span>
            <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <span
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: 2,
                  background: analysis.alphaReversal
                    ? "var(--sev-high)"
                    : "var(--sev-medium)",
                  display: "inline-block",
                }}
              />
              Recomputed ({formatNumericValue(evidence.recomputed_value)})
            </span>
          </div>
        </div>
      ) : null}

      {/* Verbatim Reported Text Block */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
          }}
        >
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 5,
              fontSize: 11.5,
              fontWeight: 650,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--ms-muted)",
            }}
          >
            <Quote size={13} />
            Verbatim Reported Text
          </span>
          {evidence.reported_text ? (
            <button
              type="button"
              className="ms-btn ms-btn--ghost"
              style={{ padding: "2px 7px", fontSize: 11.5 }}
              onClick={handleCopy}
            >
              {copied ? <Check size={12} /> : <Copy size={12} />}
              {copied ? "Copied" : "Copy"}
            </button>
          ) : null}
        </div>
        <blockquote
          className="ms-mono"
          style={{
            margin: 0,
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            borderLeft: "3px solid var(--ms-accent)",
            background: "var(--ms-surface-2)",
            fontSize: 12.5,
            lineHeight: 1.5,
            color: "var(--ms-ink)",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {evidence.reported_text || finding.evidence_summary || "No verbatim excerpt recorded."}
        </blockquote>
      </div>

      {showSeparateSummary ? (
        <div
          style={{
            fontSize: 12.5,
            color: "var(--ms-ink-2)",
            padding: "8px 10px",
            borderRadius: "var(--ms-radius-sm)",
            background: "var(--ms-bg-raised)",
            border: "1px solid var(--ms-border)",
          }}
        >
          <strong style={{ color: "var(--ms-ink)" }}>Summary: </strong>
          {finding.evidence_summary}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 2. TextSpanCard                                                    */
/* ------------------------------------------------------------------ */

function TextSpanCard({
  finding,
  evidence,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: TextSpanEvidence;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const page = extractFallbackPage(finding);
  const count = evidence.count ?? 1;

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 14 }}
    >
      <InspectorHeader
        finding={finding}
        kindLabel="Text Forensics"
        page={page}
        onJumpToPage={onJumpToPage}
      />

      {/* Check Badge & Occurrence Metrics */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
        <span
          className="ms-badge"
          data-severity={finding.severity}
          title={evidence.check}
        >
          <Tag size={12} />
          {humanizeCode(evidence.check)}
        </span>
        <span
          className="ms-mono"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            padding: "3px 9px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-surface-2)",
            fontSize: 12,
            fontWeight: 650,
            color: "var(--ms-ink)",
          }}
        >
          {count} {count === 1 ? "occurrence" : "occurrences"}
        </span>
        {page !== null ? (
          <span
            className="ms-mono"
            style={{
              padding: "3px 9px",
              borderRadius: "var(--ms-radius-sm)",
              border: "1px solid var(--ms-border)",
              background: "var(--ms-bg-raised)",
              fontSize: 12,
              color: "var(--ms-ink-2)",
            }}
          >
            {formatPageLabel(page)}
          </span>
        ) : null}
        {evidence.bbox ? (
          <span
            className="ms-mono ms-muted"
            style={{
              padding: "3px 9px",
              borderRadius: "var(--ms-radius-sm)",
              border: "1px solid var(--ms-border)",
              background: "var(--ms-bg-raised)",
              fontSize: 11.5,
            }}
          >
            bbox ({evidence.bbox.x0.toFixed(1)}, {evidence.bbox.y0.toFixed(1)})→(
            {evidence.bbox.x1.toFixed(1)}, {evidence.bbox.y1.toFixed(1)}) [
            {evidence.bbox.coord_space}]
          </span>
        ) : null}
      </div>

      {/* Highlighted Matched Phrase */}
      {evidence.phrase ? (
        <div
          style={{
            padding: "12px 14px",
            borderRadius: "var(--ms-radius-sm)",
            border: `1px solid ${
              finding.severity === "high"
                ? "var(--sev-high-border)"
                : finding.severity === "medium"
                  ? "var(--sev-medium-border)"
                  : "var(--sev-low-border)"
            }`,
            background:
              finding.severity === "high"
                ? "var(--sev-high-bg)"
                : finding.severity === "medium"
                  ? "var(--sev-medium-bg)"
                  : "var(--sev-low-bg)",
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          <span
            style={{
              fontSize: 11,
              fontWeight: 650,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--ms-muted)",
            }}
          >
            Matched Phrase
          </span>
          <div
            className="ms-serif"
            style={{
              fontSize: 16,
              fontWeight: 650,
              color:
                finding.severity === "high"
                  ? "var(--sev-high)"
                  : finding.severity === "medium"
                    ? "var(--sev-medium)"
                    : "var(--sev-low)",
              wordBreak: "break-word",
            }}
          >
            “{evidence.phrase}”
          </div>
        </div>
      ) : null}

      {/* Evidence Summary with Inline Phrase Highlighting */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            fontSize: 11.5,
            fontWeight: 650,
            textTransform: "uppercase",
            letterSpacing: "0.04em",
            color: "var(--ms-muted)",
          }}
        >
          <FileText size={13} />
          Evidence Summary
        </span>
        <div
          style={{
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-surface-2)",
            fontSize: 13,
            lineHeight: 1.55,
            color: "var(--ms-ink)",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {renderHighlightedText(
            finding.evidence_summary || "No textual context captured.",
            evidence.phrase,
            finding.severity,
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 3. MetadataCard                                                    */
/* ------------------------------------------------------------------ */

function detectSuspiciousTools(text: string): SuspiciousToolMatch[] {
  if (!text) {
    return [];
  }
  return SUSPICIOUS_TOOLS.filter((item) => item.regex.test(text));
}

function MetadataCard({
  finding,
  evidence,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: MetadataEvidence;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const page = extractFallbackPage(finding);
  const combinedInspectText = [evidence.value ?? "", finding.evidence_summary]
    .filter(Boolean)
    .join(" ");

  const suspiciousMatches = useMemo(
    () => detectSuspiciousTools(combinedInspectText),
    [combinedInspectText],
  );
  const topMatch = suspiciousMatches[0] ?? null;

  const combinedHighlightRegex = useMemo(() => {
    if (suspiciousMatches.length === 0) {
      return null;
    }
    return new RegExp(
      suspiciousMatches.map((m) => m.regex.source).join("|"),
      "gi",
    );
  }, [suspiciousMatches]);

  const showSeparateSummary =
    Boolean(finding.evidence_summary) &&
    finding.evidence_summary.trim() !== (evidence.value || "").trim();

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 14 }}
    >
      <InspectorHeader
        finding={finding}
        kindLabel="Provenance Metadata"
        page={page}
        onJumpToPage={onJumpToPage}
      />

      {/* Suspicious Creator / Producer Warning */}
      {topMatch ? (
        <div
          role="alert"
          style={{
            display: "flex",
            alignItems: "flex-start",
            gap: 10,
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: `1px solid ${
              topMatch.tier === "high"
                ? "var(--sev-high-border)"
                : "var(--sev-medium-border)"
            }`,
            background:
              topMatch.tier === "high"
                ? "var(--sev-high-bg)"
                : "var(--sev-medium-bg)",
            color:
              topMatch.tier === "high"
                ? "var(--sev-high)"
                : "var(--sev-medium)",
          }}
        >
          <AlertTriangle size={18} style={{ flex: "none", marginTop: 1 }} />
          <div style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12.5 }}>
            <strong>
              Suspicious Authoring / Editing Tool Detected:{" "}
              {suspiciousMatches.map((m) => m.tool).join(", ")}
            </strong>
            <span>{topMatch.reason}</span>
          </div>
        </div>
      ) : null}

      {/* Structured Provenance Key/Value Table */}
      <div
        style={{
          border: "1px solid var(--ms-border)",
          borderRadius: "var(--ms-radius-sm)",
          overflow: "hidden",
        }}
      >
        <table className="ms-table">
          <thead>
            <tr>
              <th style={{ width: "30%" }}>Provenance Field</th>
              <th>Recorded Value</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td style={{ fontWeight: 600, color: "var(--ms-ink-2)" }}>
                Source File
              </td>
              <td className="ms-mono" style={{ wordBreak: "break-all" }}>
                {evidence.source_file || "—"}
              </td>
            </tr>
            <tr>
              <td style={{ fontWeight: 600, color: "var(--ms-ink-2)" }}>
                Metadata Field
              </td>
              <td className="ms-mono">{evidence.field || "—"}</td>
            </tr>
            <tr>
              <td style={{ fontWeight: 600, color: "var(--ms-ink-2)" }}>
                Value
              </td>
              <td
                className="ms-mono"
                style={{
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                }}
              >
                {evidence.value
                  ? renderHighlightedText(
                      evidence.value,
                      combinedHighlightRegex,
                      topMatch?.tier === "high" ? "high" : "medium",
                    )
                  : "—"}
              </td>
            </tr>
            <tr>
              <td style={{ fontWeight: 600, color: "var(--ms-ink-2)" }}>
                Detector
              </td>
              <td className="ms-mono">{finding.detector}</td>
            </tr>
          </tbody>
        </table>
      </div>

      {showSeparateSummary ? (
        <div
          style={{
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-surface-2)",
            fontSize: 12.5,
            color: "var(--ms-ink-2)",
          }}
        >
          <strong style={{ color: "var(--ms-ink)" }}>Evidence Summary: </strong>
          {renderHighlightedText(
            finding.evidence_summary,
            combinedHighlightRegex,
            topMatch?.tier === "high" ? "high" : "medium",
          )}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 4. GenericCard                                                     */
/* ------------------------------------------------------------------ */

function GenericCard({
  finding,
  evidence,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: GenericEvidence;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const page = extractFallbackPage(finding);
  const entries = Object.entries(evidence.summary_kv ?? {});

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 14 }}
    >
      <InspectorHeader
        finding={finding}
        kindLabel={evidence.check ? humanizeCode(evidence.check) : "Structured Evidence"}
        page={page}
        onJumpToPage={onJumpToPage}
      />

      {finding.evidence_summary ? (
        <div
          style={{
            padding: "10px 12px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px solid var(--ms-border)",
            background: "var(--ms-surface-2)",
            fontSize: 13,
            lineHeight: 1.5,
            color: "var(--ms-ink)",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {finding.evidence_summary}
        </div>
      ) : null}

      {entries.length > 0 ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 5,
              fontSize: 11.5,
              fontWeight: 650,
              textTransform: "uppercase",
              letterSpacing: "0.04em",
              color: "var(--ms-muted)",
            }}
          >
            <Database size={13} />
            Evidence Attributes ({entries.length})
          </span>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))",
              gap: 8,
            }}
          >
            {entries.map(([key, val]) => (
              <div
                key={key}
                style={{
                  padding: "9px 11px",
                  borderRadius: "var(--ms-radius-sm)",
                  border: "1px solid var(--ms-border)",
                  background: "var(--ms-bg-raised)",
                  display: "flex",
                  flexDirection: "column",
                  gap: 3,
                  minWidth: 0,
                }}
              >
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 600,
                    color: "var(--ms-muted)",
                    textTransform: "uppercase",
                    letterSpacing: "0.03em",
                  }}
                >
                  {humanizeCode(key)}
                </span>
                <span
                  className="ms-mono"
                  style={{
                    fontSize: 13,
                    fontWeight: 600,
                    color:
                      val === null
                        ? "var(--ms-faint)"
                        : typeof val === "boolean"
                          ? val
                            ? "var(--sev-high)"
                            : "var(--ms-ink-2)"
                          : "var(--ms-ink)",
                    wordBreak: "break-word",
                  }}
                >
                  {val === null
                    ? "—"
                    : typeof val === "boolean"
                      ? val
                        ? "true"
                        : "false"
                      : typeof val === "number"
                        ? formatNumericValue(val)
                        : val}
                </span>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 5. Clean Fallback Card                                             */
/* ------------------------------------------------------------------ */

function FallbackEvidenceCard({
  finding,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const page = extractFallbackPage(finding);

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      <InspectorHeader
        finding={finding}
        kindLabel={humanizeCode(finding.evidence.kind)}
        page={page}
        onJumpToPage={onJumpToPage}
      />

      <div
        style={{
          display: "flex",
          alignItems: "flex-start",
          gap: 8,
          padding: "10px 12px",
          borderRadius: "var(--ms-radius-sm)",
          border: "1px solid var(--ms-border)",
          background: "var(--ms-surface-2)",
          fontSize: 13,
          color: "var(--ms-ink)",
          lineHeight: 1.5,
        }}
      >
        <Info size={16} style={{ flex: "none", marginTop: 2, color: "var(--ms-muted)" }} />
        <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
          {finding.evidence_summary || "No additional evidence summary available."}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Main Exported Component                                            */
/* ------------------------------------------------------------------ */

export function StatAndTextInspector({
  finding,
  onJumpToPage,
  onVerifyStat,
}: StatAndTextInspectorProps): React.JSX.Element {
  const ev = finding.evidence;

  switch (ev.kind) {
    case "stat_check":
      return (
        <StatCheckCard
          finding={finding}
          evidence={ev}
          onJumpToPage={onJumpToPage}
          onVerifyStat={onVerifyStat}
        />
      );
    case "text_span":
      return (
        <TextSpanCard
          finding={finding}
          evidence={ev}
          onJumpToPage={onJumpToPage}
        />
      );
    case "metadata":
      return (
        <MetadataCard
          finding={finding}
          evidence={ev}
          onJumpToPage={onJumpToPage}
        />
      );
    case "generic":
      return (
        <GenericCard
          finding={finding}
          evidence={ev}
          onJumpToPage={onJumpToPage}
        />
      );
    default:
      return (
        <FallbackEvidenceCard
          finding={finding}
          onJumpToPage={onJumpToPage}
        />
      );
  }
}

export default StatAndTextInspector;
