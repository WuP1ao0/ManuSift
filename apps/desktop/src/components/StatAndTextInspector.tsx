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
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";
import {
  extractPrimaryFindingPage,
  formatPageLabel,
  normalizeFindingPage,
} from "../lib/pages";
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

interface MetadataAnomalyMatch {
  label: string;
  category: "editor" | "anomaly";
  tier: "high" | "medium";
  reason: string;
  regex: RegExp;
}

const METADATA_PATTERNS: readonly MetadataAnomalyMatch[] = [
  {
    label: "Adobe Photoshop",
    category: "editor",
    tier: "high",
    reason: "Raster photo-manipulation editor detected in figure/PDF provenance.",
    regex: /adobe\s+photoshop|photoshop/i,
  },
  {
    label: "GIMP",
    category: "editor",
    tier: "high",
    reason: "Raster image editor detected in provenance metadata.",
    regex: /\bgimp\b/i,
  },
  {
    label: "Affinity Photo",
    category: "editor",
    tier: "high",
    reason: "Raster photo editor detected in provenance metadata.",
    regex: /affinity\s+photo/i,
  },
  {
    label: "PaintShop Pro",
    category: "editor",
    tier: "high",
    reason: "Raster image editor detected in provenance metadata.",
    regex: /paint\s*shop/i,
  },
  {
    label: "AI Image Generator",
    category: "editor",
    tier: "high",
    reason: "Generative AI tool signature detected in metadata.",
    regex: /midjourney|dall-?e|stable\s*diffusion|firefly|comfyui|automatic1111/i,
  },
  {
    label: "Inverted Peer-Review Timeline",
    category: "anomaly",
    tier: "high",
    reason: "Peer-review milestone ordering is inverted or chronologically impossible.",
    regex:
      /inverted\s*(?:peer[- ]?review\s*)?timeline|timeline\s*invert|accepted\s*(?:before|prior\s*to)\s*received|published\s*(?:before|prior\s*to)\s*(?:accepted|received)|received\s*after\s*accepted|peer[- ]?review\s*timeline/i,
  },
  {
    label: "Backdated / Anomalous Date",
    category: "anomaly",
    tier: "high",
    reason: "Document creation or modification timestamp shows backdating or date inconsistency.",
    regex:
      /backdat(?:ed|ing)?|creation\s*date.*after|mod\s*date.*before|future\s*date|timestamp\s*(?:mismatch|anomal|inconsisten)|date\s*mismatch/i,
  },
  {
    label: "BioRender",
    category: "editor",
    tier: "medium",
    reason: "Illustration platform (BioRender) signature detected in figure/PDF metadata.",
    regex: /\bbiorender\b/i,
  },
  {
    label: "XMP Edit History",
    category: "anomaly",
    tier: "medium",
    reason: "Embedded XMP edit history or authoring provenance entries detected.",
    regex: /\bxmp\b|xmp:creatortool|xmpmm:history|stevt:|photoshop:history|xmp\s+history/i,
  },
  {
    label: "CorelDRAW",
    category: "editor",
    tier: "medium",
    reason: "Graphics editing suite detected in document metadata.",
    regex: /corel\s*draw|corel\s*photo/i,
  },
  {
    label: "Adobe Illustrator",
    category: "editor",
    tier: "medium",
    reason: "Vector/figure editing tool detected in provenance metadata.",
    regex: /adobe\s+illustrator/i,
  },
  {
    label: "Canva",
    category: "editor",
    tier: "medium",
    reason: "Graphic design software detected in document metadata.",
    regex: /\bcanva\b/i,
  },
];

function severityBadgeVariant(
  severity: Severity,
): "sevHigh" | "sevMedium" | "sevLow" | "sevInfo" {
  switch (severity) {
    case "high":
      return "sevHigh";
    case "medium":
      return "sevMedium";
    case "low":
      return "sevLow";
    default:
      return "sevInfo";
  }
}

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

function formatSignedDelta(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  if (value === 0) {
    return "0";
  }
  const sign = value > 0 ? "+" : "−";
  return `${sign}${formatNumericValue(Math.abs(value))}`;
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

  const markClass =
    severity === "high"
      ? "rounded-[4px] border border-sev-high-border bg-sev-high-bg px-1 py-0 font-semibold text-sev-high"
      : "rounded-[4px] border border-sev-medium-border bg-sev-medium-bg px-1 py-0 font-semibold text-sev-medium";

  return parts.map((part, idx) => {
    if (idx % 2 === 1) {
      return (
        <mark key={`${idx}-${part}`} className={markClass}>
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
      <Badge variant={severityBadgeVariant(finalSeverity)}>
        {finalSeverity}
      </Badge>
    );
  }
  const changed = original !== finalSeverity;
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border border-border bg-secondary/70 py-0.5 pr-1 pl-2 text-[11px]"
      title={
        changed
          ? `Calibrated from ${original} to ${finalSeverity}`
          : `Confirmed severity: ${finalSeverity}`
      }
    >
      <span
        className={cn(
          "font-mono text-[10.5px] font-semibold uppercase text-muted-foreground",
          changed && "line-through",
        )}
      >
        {original}
      </span>
      <span className="text-muted-foreground/70" aria-hidden>
        →
      </span>
      <Badge variant={severityBadgeVariant(finalSeverity)} className="py-0 text-[10.5px]">
        {finalSeverity}
      </Badge>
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
    <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2.5 p-0">
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <CalibrationBadge
            original={finding.original_severity}
            finalSeverity={finding.severity}
          />
          <Badge variant="outline" className="font-mono text-[10.5px] font-medium">
            {finding.detector}
          </Badge>
          <Badge variant="secondary" className="text-[10.5px]">
            {kindLabel}
          </Badge>
          <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
            {finding.finding_id}
          </span>
        </div>

        <CardTitle className="font-serif text-[15.5px] font-semibold leading-snug text-foreground">
          {finding.title}
        </CardTitle>

        {finding.location ? (
          <div className="text-xs text-muted-foreground">
            Location:{" "}
            <span className="font-mono text-[11.5px] text-foreground/85">
              {finding.location}
            </span>
          </div>
        ) : null}
      </div>

      <div className="flex flex-none flex-wrap items-center gap-1.5">
        {extraAction}
        {onJumpToPage && page !== null ? (
          <Button
            type="button"
            variant="outline"
            size="xs"
            onClick={() => onJumpToPage(page)}
          >
            <ExternalLink className="size-3" aria-hidden />
            Jump to {formatPageLabel(page)}
          </Button>
        ) : null}
      </div>
    </CardHeader>
  );
}

/* ------------------------------------------------------------------ */
/* 1. StatCheckCard                                                   */
/* ------------------------------------------------------------------ */

type StatCheckEvidenceWithOptionalDecisionError = StatCheckEvidence & {
  decision_error?: boolean | null;
  decision_error_at_0_05?: boolean | null;
};

function analyzeStatCheck(evidence: StatCheckEvidenceWithOptionalDecisionError): {
  absDelta: number | null;
  signedDelta: number | null;
  isPValueTest: boolean;
  explicitDecisionError: boolean;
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

  const explicitDecisionError =
    evidence.decision_error === true || evidence.decision_error_at_0_05 === true;

  return {
    absDelta,
    signedDelta,
    isPValueTest,
    explicitDecisionError,
    alphaReversal,
  };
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
  const page =
    normalizeFindingPage(evidence.page, finding, "single") ??
    extractPrimaryFindingPage(finding);
  const analysis = useMemo(() => analyzeStatCheck(evidence), [evidence]);
  const hasDecisionError =
    analysis.alphaReversal !== null || analysis.explicitDecisionError;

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
    <Card className="gap-3 border-border bg-background p-3.5 shadow-2xs">
      <InspectorHeader
        finding={finding}
        kindLabel={humanizeCode(evidence.test_type)}
        page={page}
        onJumpToPage={onJumpToPage}
        extraAction={
          onVerifyStat ? (
            <Button
              type="button"
              variant="default"
              size="xs"
              onClick={() => onVerifyStat(finding)}
            >
              <Calculator className="size-3" aria-hidden />
              Verify in Agent
            </Button>
          ) : null
        }
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {/* α = 0.05 Significance Reversal Warning Banner */}
        {hasDecisionError ? (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-md border border-sev-high-border bg-sev-high-bg px-3 py-2.5 text-sev-high"
          >
            <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
            <div className="flex flex-col gap-0.5 text-xs leading-relaxed">
              <div className="flex flex-wrap items-center gap-1.5">
                <strong className="font-semibold">
                  Significance Reversal at α = 0.05 (Decision Error)
                </strong>
                <Badge variant="sevHigh" className="px-1.5 py-0 text-[10px]">
                  decision_error
                </Badge>
              </div>
              <span className="text-sev-high/90">
                {analysis.alphaReversal?.direction === "claimed_sig_actually_nonsig"
                  ? `Paper reports a statistically significant result (p = ${formatNumericValue(evidence.reported_value)} < 0.05), whereas recomputation yields a non-significant value (p = ${formatNumericValue(evidence.recomputed_value)} ≥ 0.05).`
                  : analysis.alphaReversal?.direction === "claimed_nonsig_actually_sig"
                    ? `Paper reports a non-significant result (p = ${formatNumericValue(evidence.reported_value)} ≥ 0.05), whereas recomputation yields a significant value (p = ${formatNumericValue(evidence.recomputed_value)} < 0.05).`
                    : `Reported statistic (${formatNumericValue(evidence.reported_value)}) and recomputed value (${formatNumericValue(evidence.recomputed_value)}) cross the α = 0.05 significance threshold.`}
              </span>
            </div>
          </div>
        ) : null}

        {/* Side-by-Side Comparison Boxes: Reported vs Recomputed vs Delta/n */}
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <div className="flex flex-col gap-1 rounded-md border border-border bg-muted/40 px-3 py-2.5">
            <span className="text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              Reported Value
            </span>
            <span className="font-mono text-xl font-bold leading-tight text-foreground tabular-nums">
              {formatNumericValue(evidence.reported_value)}
            </span>
            {analysis.isPValueTest && evidence.reported_value != null ? (
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                {evidence.reported_value < 0.05
                  ? "p < 0.05 (significant)"
                  : "p ≥ 0.05 (n.s.)"}
              </span>
            ) : null}
          </div>

          <div
            className={cn(
              "flex flex-col gap-1 rounded-md border px-3 py-2.5",
              hasDecisionError
                ? "border-sev-high-border bg-sev-high-bg"
                : analysis.absDelta !== null && analysis.absDelta > 0
                  ? "border-sev-medium-border bg-sev-medium-bg"
                  : "border-border bg-muted/40",
            )}
          >
            <span
              className={cn(
                "text-[10.5px] font-semibold uppercase tracking-[0.05em]",
                hasDecisionError ? "text-sev-high" : "text-muted-foreground",
              )}
            >
              Recomputed Value
            </span>
            <span
              className={cn(
                "font-mono text-xl font-bold leading-tight tabular-nums",
                hasDecisionError
                  ? "text-sev-high"
                  : analysis.absDelta !== null && analysis.absDelta > 0
                    ? "text-sev-medium"
                    : "text-foreground",
              )}
            >
              {formatNumericValue(evidence.recomputed_value)}
            </span>
            {analysis.isPValueTest && evidence.recomputed_value != null ? (
              <span
                className={cn(
                  "font-mono text-[11px] tabular-nums",
                  hasDecisionError ? "text-sev-high" : "text-muted-foreground",
                )}
              >
                {evidence.recomputed_value < 0.05
                  ? "p < 0.05 (significant)"
                  : "p ≥ 0.05 (n.s.)"}
              </span>
            ) : null}
          </div>

          <div className="flex flex-col justify-between gap-2 rounded-md border border-border bg-background px-3 py-2.5">
            <div className="flex flex-col gap-0.5">
              <span className="text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
                Discrepancy |Δ|
              </span>
              <span className="font-mono text-base font-bold text-foreground tabular-nums">
                {analysis.absDelta !== null
                  ? formatNumericValue(analysis.absDelta)
                  : "—"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2 border-t border-border pt-1.5 text-xs">
              <span className="text-muted-foreground">Sample Size</span>
              <span className="font-mono font-semibold text-foreground tabular-nums">
                {evidence.sample_n != null ? `n = ${evidence.sample_n}` : "—"}
              </span>
            </div>
          </div>
        </div>

        {/* Visual α = 0.05 Threshold Track for p-value checks */}
        {analysis.isPValueTest &&
        evidence.reported_value != null &&
        evidence.recomputed_value != null ? (
          <div className="flex flex-col gap-2 rounded-md border border-border bg-background px-3 py-2.5">
            <div className="flex items-center justify-between font-mono text-[11px] text-muted-foreground tabular-nums">
              <span>p = 0</span>
              <span className="font-semibold text-foreground/85">
                α = 0.05 threshold
              </span>
              <span>p = {scaleMax}</span>
            </div>
            <div className="relative h-4 rounded-full border border-border bg-secondary">
              {/* Significant zone [0, 0.05] */}
              <div
                className="absolute inset-y-0 left-0 rounded-l-full border-r-2 border-dashed border-sev-high bg-sev-low-bg"
                style={{ width: `${(0.05 / scaleMax) * 100}%` }}
              />
              {/* Reported marker */}
              <div
                title={`Reported: ${formatNumericValue(evidence.reported_value)}`}
                className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-background bg-primary shadow-xs"
                style={{
                  left: `${Math.min(100, (evidence.reported_value / scaleMax) * 100)}%`,
                }}
              />
              {/* Recomputed marker */}
              <div
                title={`Recomputed: ${formatNumericValue(evidence.recomputed_value)}`}
                className={cn(
                  "absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-[2px] border-2 border-background shadow-xs",
                  hasDecisionError ? "bg-sev-high" : "bg-sev-medium",
                )}
                style={{
                  left: `${Math.min(100, (evidence.recomputed_value / scaleMax) * 100)}%`,
                }}
              />
            </div>
            <div className="flex flex-wrap items-center gap-3.5 font-mono text-[11px] text-muted-foreground tabular-nums">
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block size-2 rounded-full bg-primary" />
                Reported ({formatNumericValue(evidence.reported_value)})
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={cn(
                    "inline-block size-2 rounded-[2px]",
                    hasDecisionError ? "bg-sev-high" : "bg-sev-medium",
                  )}
                />
                Recomputed ({formatNumericValue(evidence.recomputed_value)})
              </span>
            </div>
          </div>
        ) : null}

        {/* Structured Statistical Audit Grid */}
        <div className="overflow-hidden rounded-md border border-border">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-[36%] border-r border-border bg-muted">
                  Metric
                </TableHead>
                <TableHead className="bg-muted">Value</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Test Type
                </TableCell>
                <TableCell className="font-mono text-foreground">
                  {humanizeCode(evidence.test_type)}{" "}
                  <span className="text-muted-foreground">
                    ({evidence.test_type})
                  </span>
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Reported vs Recomputed
                </TableCell>
                <TableCell className="font-mono text-foreground tabular-nums">
                  {formatNumericValue(evidence.reported_value)} →{" "}
                  <span
                    className={cn(
                      "font-semibold",
                      hasDecisionError
                        ? "text-sev-high"
                        : analysis.absDelta !== null && analysis.absDelta > 0
                          ? "text-sev-medium"
                          : "text-foreground",
                    )}
                  >
                    {formatNumericValue(evidence.recomputed_value)}
                  </span>
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Discrepancy (Signed / |Δ|)
                </TableCell>
                <TableCell className="font-mono text-foreground tabular-nums">
                  {formatSignedDelta(analysis.signedDelta)} (|Δ| ={" "}
                  {formatNumericValue(analysis.absDelta)})
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Sample Size (n)
                </TableCell>
                <TableCell className="font-mono text-foreground tabular-nums">
                  {evidence.sample_n != null ? evidence.sample_n : "—"}
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </div>

        {/* Verbatim Reported Text Block */}
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              <Quote className="size-3" aria-hidden />
              Verbatim Reported Text
            </span>
            {evidence.reported_text ? (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={handleCopy}
              >
                {copied ? (
                  <Check className="size-3" aria-hidden />
                ) : (
                  <Copy className="size-3" aria-hidden />
                )}
                {copied ? "Copied" : "Copy"}
              </Button>
            ) : null}
          </div>
          <blockquote className="m-0 rounded-md border border-border border-l-[3px] border-l-primary bg-muted/40 px-3 py-2 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words text-foreground">
            {evidence.reported_text ||
              finding.evidence_summary ||
              "No verbatim excerpt recorded."}
          </blockquote>
        </div>

        {showSeparateSummary ? (
          <div className="rounded-md border border-border bg-background px-3 py-2 text-xs leading-relaxed text-foreground/85">
            <strong className="font-semibold text-foreground">Summary: </strong>
            {finding.evidence_summary}
          </div>
        ) : null}
      </CardContent>
    </Card>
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
  const page =
    normalizeFindingPage(evidence.page, finding, "single") ??
    extractPrimaryFindingPage(finding);
  const count = evidence.count ?? 1;

  return (
    <Card className="gap-3 border-border bg-background p-3.5 shadow-2xs">
      <InspectorHeader
        finding={finding}
        kindLabel="Text Forensics"
        page={page}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {/* Check Badge & Occurrence Metrics */}
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge
            variant={severityBadgeVariant(finding.severity)}
            title={evidence.check}
          >
            <Tag className="size-3" aria-hidden />
            {humanizeCode(evidence.check)}
          </Badge>
          <Badge
            variant="outline"
            className="rounded-[5px] font-mono text-[11px] tabular-nums"
          >
            {count} {count === 1 ? "occurrence" : "occurrences"}
          </Badge>
          {page !== null ? (
            <Badge
              variant="secondary"
              className="rounded-[5px] font-mono text-[11px] tabular-nums"
            >
              {formatPageLabel(page)}
            </Badge>
          ) : null}
          {evidence.bbox ? (
            <Badge
              variant="outline"
              className="rounded-[5px] font-mono text-[10.5px] font-normal text-muted-foreground tabular-nums"
            >
              bbox ({evidence.bbox.x0.toFixed(1)}, {evidence.bbox.y0.toFixed(1)})→(
              {evidence.bbox.x1.toFixed(1)}, {evidence.bbox.y1.toFixed(1)}) [
              {evidence.bbox.coord_space}]
            </Badge>
          ) : null}
        </div>

        {/* Highlighted Matched Phrase Quote Block */}
        {evidence.phrase ? (
          <div
            className={cn(
              "flex flex-col gap-1 rounded-md border px-3 py-2.5",
              finding.severity === "high"
                ? "border-sev-high-border bg-sev-high-bg"
                : "border-sev-medium-border bg-sev-medium-bg",
            )}
          >
            <span className="text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              Matched Phrase
            </span>
            <blockquote
              className={cn(
                "m-0 font-serif text-[15px] font-semibold leading-snug break-words",
                finding.severity === "high"
                  ? "text-sev-high"
                  : "text-sev-medium",
              )}
            >
              “{evidence.phrase}”
            </blockquote>
          </div>
        ) : null}

        {/* Evidence Summary Quote Block with Inline <mark> Highlighting */}
        <div className="flex flex-col gap-1.5">
          <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
            <FileText className="size-3" aria-hidden />
            Evidence Context
          </span>
          <blockquote className="m-0 rounded-md border border-border border-l-[3px] border-l-border bg-muted/40 px-3 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap break-words text-foreground">
            {renderHighlightedText(
              finding.evidence_summary || "No textual context captured.",
              evidence.phrase,
              finding.severity,
            )}
          </blockquote>
        </div>
      </CardContent>
    </Card>
  );
}

/* ------------------------------------------------------------------ */
/* 3. MetadataCard                                                    */
/* ------------------------------------------------------------------ */

function detectMetadataAnomalies(text: string): MetadataAnomalyMatch[] {
  if (!text) {
    return [];
  }
  return METADATA_PATTERNS.filter((item) => item.regex.test(text));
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
  const page = extractPrimaryFindingPage(finding);
  const combinedInspectText = [
    finding.title,
    evidence.field ?? "",
    evidence.value ?? "",
    finding.evidence_summary,
  ]
    .filter(Boolean)
    .join(" ");

  const anomalyMatches = useMemo(
    () => detectMetadataAnomalies(combinedInspectText),
    [combinedInspectText],
  );
  const topMatch = anomalyMatches[0] ?? null;

  const combinedHighlightRegex = useMemo(() => {
    if (anomalyMatches.length === 0) {
      return null;
    }
    return new RegExp(
      anomalyMatches.map((m) => m.regex.source).join("|"),
      "gi",
    );
  }, [anomalyMatches]);

  const showSeparateSummary =
    Boolean(finding.evidence_summary) &&
    finding.evidence_summary.trim() !== (evidence.value || "").trim();

  return (
    <Card className="gap-3 border-border bg-background p-3.5 shadow-2xs">
      <InspectorHeader
        finding={finding}
        kindLabel="Provenance Metadata"
        page={page}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {/* Suspicious Editor / Metadata Anomaly Alert & Badges */}
        {topMatch ? (
          <div
            role="alert"
            className={cn(
              "flex items-start gap-2.5 rounded-md border px-3 py-2.5",
              topMatch.tier === "high"
                ? "border-sev-high-border bg-sev-high-bg text-sev-high"
                : "border-sev-medium-border bg-sev-medium-bg text-sev-medium",
            )}
          >
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <div className="flex min-w-0 flex-1 flex-col gap-1.5 text-xs">
              <strong className="font-semibold">
                {topMatch.category === "editor"
                  ? "Suspicious Authoring / Editing Tool Detected"
                  : "Metadata Provenance Anomaly Detected"}
              </strong>
              <div className="flex flex-wrap items-center gap-1.5">
                {anomalyMatches.map((match) => (
                  <Badge
                    key={match.label}
                    variant={match.tier === "high" ? "sevHigh" : "sevMedium"}
                    className="normal-case"
                    title={match.reason}
                  >
                    {match.label}
                  </Badge>
                ))}
              </div>
              <span className="leading-relaxed opacity-90">{topMatch.reason}</span>
            </div>
          </div>
        ) : null}

        {/* Structured Provenance Key/Value Audit Table */}
        <div className="overflow-hidden rounded-md border border-border">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-[32%] border-r border-border bg-muted">
                  Provenance Field
                </TableHead>
                <TableHead className="bg-muted">Recorded Value</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Source File
                </TableCell>
                <TableCell className="font-mono break-all whitespace-normal text-foreground">
                  {evidence.source_file || "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Metadata Field
                </TableCell>
                <TableCell className="font-mono whitespace-normal text-foreground">
                  {evidence.field
                    ? renderHighlightedText(
                        evidence.field,
                        combinedHighlightRegex,
                        topMatch?.tier === "high" ? "high" : "medium",
                      )
                    : "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Value
                </TableCell>
                <TableCell className="font-mono whitespace-pre-wrap break-words text-foreground">
                  {evidence.value
                    ? renderHighlightedText(
                        evidence.value,
                        combinedHighlightRegex,
                        topMatch?.tier === "high" ? "high" : "medium",
                      )
                    : "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  Detector
                </TableCell>
                <TableCell className="font-mono text-foreground">
                  {finding.detector}
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </div>

        {showSeparateSummary ? (
          <div className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs leading-relaxed text-foreground/90">
            <strong className="font-semibold text-foreground">
              Evidence Summary:{" "}
            </strong>
            {renderHighlightedText(
              finding.evidence_summary,
              combinedHighlightRegex,
              topMatch?.tier === "high" ? "high" : "medium",
            )}
          </div>
        ) : null}
      </CardContent>
    </Card>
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
  const page = extractPrimaryFindingPage(finding);
  const entries = Object.entries(evidence.summary_kv ?? {});

  return (
    <Card className="gap-3 border-border bg-background p-3.5 shadow-2xs">
      <InspectorHeader
        finding={finding}
        kindLabel={
          evidence.check ? humanizeCode(evidence.check) : "Structured Evidence"
        }
        page={page}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {finding.evidence_summary ? (
          <div className="rounded-md border border-border bg-muted/40 px-3 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap break-words text-foreground">
            {finding.evidence_summary}
          </div>
        ) : null}

        {entries.length > 0 ? (
          <div className="flex flex-col gap-1.5">
            <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              <Database className="size-3" aria-hidden />
              Evidence Attributes ({entries.length})
            </span>
            <div className="overflow-hidden rounded-md border border-border">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead className="w-[36%] border-r border-border bg-muted">
                      Attribute
                    </TableHead>
                    <TableHead className="bg-muted">Value</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {entries.map(([key, val]) => (
                    <TableRow key={key}>
                      <TableCell
                        className="border-r border-border font-medium text-muted-foreground whitespace-normal"
                        title={key}
                      >
                        {humanizeCode(key)}
                      </TableCell>
                      <TableCell className="font-mono whitespace-normal break-words tabular-nums">
                        {val === null || val === undefined ? (
                          <span className="text-muted-foreground/60">—</span>
                        ) : typeof val === "boolean" ? (
                          <Badge
                            variant={val ? "sevHigh" : "outline"}
                            className="font-mono text-[10.5px] lowercase"
                          >
                            {val ? "true" : "false"}
                          </Badge>
                        ) : typeof val === "number" ? (
                          <span className="font-semibold text-foreground">
                            {formatNumericValue(val)}
                          </span>
                        ) : (
                          <span className="text-foreground">
                            {val === "" ? "—" : val}
                          </span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
        ) : !finding.evidence_summary ? (
          <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
            No structured evidence attributes recorded for this finding.
          </div>
        ) : null}
      </CardContent>
    </Card>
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
  const page = extractPrimaryFindingPage(finding);

  return (
    <Card className="gap-3 border-border bg-background p-3.5 shadow-2xs">
      <InspectorHeader
        finding={finding}
        kindLabel={humanizeCode(finding.evidence.kind)}
        page={page}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="p-0">
        <div className="flex items-start gap-2 rounded-md border border-border bg-muted/40 px-3 py-2.5 text-[13px] leading-relaxed text-foreground">
          <Info
            className="mt-0.5 size-4 shrink-0 text-muted-foreground"
            aria-hidden
          />
          <div className="whitespace-pre-wrap break-words">
            {finding.evidence_summary ||
              "No additional evidence summary available."}
          </div>
        </div>
      </CardContent>
    </Card>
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
