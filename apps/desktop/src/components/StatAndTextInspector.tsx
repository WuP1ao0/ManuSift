import React, { useMemo, useState } from "react";
import {
  Calculator,
  Check,
  Copy,
  Database,
  ExternalLink,
  FileText,
  Info,
  Quote,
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
  localizeEvidenceKind,
  localizeFindingDetail,
  localizeFindingTitle,
  localizeLocation,
  localizeTechToken,
} from "../lib/forensicTranslate";
import {
  getDetectorLabel,
  getSeverityLabel,
  getUiCopy,
} from "../lib/i18n";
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
  UiLanguage,
} from "../lib/types";

export interface StatAndTextInspectorProps {
  finding: CalibratedFinding;
  onJumpToPage?: (page: number) => void;
  onVerifyStat?: (finding: CalibratedFinding) => void;
  language?: UiLanguage;
}

interface BilingualText {
  readonly zh: string;
  readonly en: string;
}

interface MetadataAnomalyMatch {
  label: BilingualText;
  category: "editor" | "anomaly";
  tier: "high" | "medium";
  reason: BilingualText;
  regex: RegExp;
}

const METADATA_PATTERNS: readonly MetadataAnomalyMatch[] = [
  {
    label: { zh: "Adobe Photoshop", en: "Adobe Photoshop" },
    category: "editor",
    tier: "high",
    reason: {
      zh: "在图像或 PDF 溯源元数据中检测到光栅图像编辑软件（Adobe Photoshop）。",
      en: "Raster photo-manipulation editor detected in figure/PDF provenance.",
    },
    regex: /adobe\s+photoshop|photoshop/i,
  },
  {
    label: { zh: "GIMP", en: "GIMP" },
    category: "editor",
    tier: "high",
    reason: {
      zh: "在溯源元数据中检测到光栅图像编辑软件（GIMP）。",
      en: "Raster image editor detected in provenance metadata.",
    },
    regex: /\bgimp\b/i,
  },
  {
    label: { zh: "Affinity Photo", en: "Affinity Photo" },
    category: "editor",
    tier: "high",
    reason: {
      zh: "在溯源元数据中检测到光栅图像编辑软件（Affinity Photo）。",
      en: "Raster photo editor detected in provenance metadata.",
    },
    regex: /affinity\s+photo/i,
  },
  {
    label: { zh: "PaintShop Pro", en: "PaintShop Pro" },
    category: "editor",
    tier: "high",
    reason: {
      zh: "在溯源元数据中检测到光栅图像编辑软件（PaintShop Pro）。",
      en: "Raster image editor detected in provenance metadata.",
    },
    regex: /paint\s*shop/i,
  },
  {
    label: { zh: "AI 图像生成工具", en: "AI Image Generator" },
    category: "editor",
    tier: "high",
    reason: {
      zh: "在元数据中检测到生成式 AI 图像工具特征。",
      en: "Generative AI tool signature detected in metadata.",
    },
    regex: /midjourney|dall-?e|stable\s*diffusion|firefly|comfyui|automatic1111/i,
  },
  {
    label: { zh: "审稿时间线倒置", en: "Inverted Peer-Review Timeline" },
    category: "anomaly",
    tier: "high",
    reason: {
      zh: "同行评审关键时间节点顺序倒置或存在时间逻辑矛盾。",
      en: "Peer-review milestone ordering is inverted or chronologically impossible.",
    },
    regex:
      /inverted\s*(?:peer[- ]?review\s*)?timeline|timeline\s*invert|accepted\s*(?:before|prior\s*to)\s*received|published\s*(?:before|prior\s*to)\s*(?:accepted|received)|received\s*after\s*accepted|peer[- ]?review\s*timeline/i,
  },
  {
    label: { zh: "日期倒签/异常", en: "Backdated / Anomalous Date" },
    category: "anomaly",
    tier: "high",
    reason: {
      zh: "文档创建时间或修改时间戳存在倒签或日期不一致。",
      en: "Document creation or modification timestamp shows backdating or date inconsistency.",
    },
    regex:
      /backdat(?:ed|ing)?|creation\s*date.*after|mod\s*date.*before|future\s*date|timestamp\s*(?:mismatch|anomal|inconsisten)|date\s*mismatch/i,
  },
  {
    label: { zh: "BioRender", en: "BioRender" },
    category: "editor",
    tier: "medium",
    reason: {
      zh: "在图像或 PDF 元数据中检测到科研绘图平台（BioRender）特征。",
      en: "Illustration platform (BioRender) signature detected in figure/PDF metadata.",
    },
    regex: /\bbiorender\b/i,
  },
  {
    label: { zh: "XMP 编辑历史", en: "XMP Edit History" },
    category: "anomaly",
    tier: "medium",
    reason: {
      zh: "检测到嵌入的 XMP 编辑历史或制作溯源记录。",
      en: "Embedded XMP edit history or authoring provenance entries detected.",
    },
    regex: /\bxmp\b|xmp:creatortool|xmpmm:history|stevt:|photoshop:history|xmp\s+history/i,
  },
  {
    label: { zh: "CorelDRAW", en: "CorelDRAW" },
    category: "editor",
    tier: "medium",
    reason: {
      zh: "在文档元数据中检测到图形编辑套件（CorelDRAW）。",
      en: "Graphics editing suite detected in document metadata.",
    },
    regex: /corel\s*draw|corel\s*photo/i,
  },
  {
    label: { zh: "Adobe Illustrator", en: "Adobe Illustrator" },
    category: "editor",
    tier: "medium",
    reason: {
      zh: "在溯源元数据中检测到矢量/图像编辑工具（Adobe Illustrator）。",
      en: "Vector/figure editing tool detected in provenance metadata.",
    },
    regex: /adobe\s+illustrator/i,
  },
  {
    label: { zh: "Canva", en: "Canva" },
    category: "editor",
    tier: "medium",
    reason: {
      zh: "在文档元数据中检测到平面设计软件（Canva）。",
      en: "Graphic design software detected in document metadata.",
    },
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

function severityDotClass(severity: Severity): string {
  switch (severity) {
    case "high":
      return "bg-sev-high";
    case "medium":
      return "bg-sev-medium";
    case "low":
      return "bg-sev-low";
    default:
      return "bg-sev-info";
  }
}

const EXTRA_INSPECTOR_TOKENS: Readonly<Record<string, BilingualText>> = {
  stat_grimmer: { zh: "GRIMMER 标准差检验", en: "GRIMMER SD Test" },
  t_test: { zh: "t 检验", en: "t-test" },
  f_test: { zh: "F 检验", en: "F-test" },
  z_test: { zh: "z 检验", en: "z-test" },
  r_test: { zh: "相关系数 r 检验", en: "Correlation r-test" },
  chi2: { zh: "χ² 检验", en: "Chi-Square Test" },
  chi_square: { zh: "χ² 检验", en: "Chi-Square Test" },
  anova: { zh: "方差分析 (ANOVA)", en: "ANOVA" },
  correlation: { zh: "相关性检验", en: "Correlation" },
  test_statistic: { zh: "检验统计量", en: "Test Statistic" },
  stat_value: { zh: "统计量数值", en: "Statistic Value" },
  df: { zh: "自由度 (df)", en: "df" },
  df1: { zh: "分子自由度 (df1)", en: "df1" },
  df2: { zh: "分母自由度 (df2)", en: "df2" },
  reported_p: { zh: "报告 p 值", en: "Reported p-value" },
  recomputed_p: { zh: "复算 p 值", en: "Recomputed p-value" },
  reported_value: { zh: "报告值", en: "Reported Value" },
  recomputed_value: { zh: "复算值", en: "Recomputed Value" },
  decision_error: { zh: "判定错误", en: "Decision Error" },
  delta: { zh: "差值 (Δ)", en: "Delta" },
  abs_delta: { zh: "绝对差值 (|Δ|)", en: "Abs Delta" },
  sample_n: { zh: "样本量 (N)", en: "Sample Size (N)" },
  n: { zh: "样本量 (N)", en: "N" },
  mean: { zh: "均值", en: "Mean" },
  sd: { zh: "标准差 (SD)", en: "SD" },
  page: { zh: "页码", en: "Page" },
  pages: { zh: "页码列表", en: "Pages" },
  count: { zh: "计数", en: "Count" },
  total: { zh: "总数", en: "Total" },
  score: { zh: "评分", en: "Score" },
  confidence: { zh: "置信度", en: "Confidence" },
  similarity: { zh: "相似度", en: "Similarity" },
  distance: { zh: "距离", en: "Distance" },
  phrase: { zh: "短语", en: "Phrase" },
  matched_phrase: { zh: "命中短语", en: "Matched Phrase" },
  pattern: { zh: "模式", en: "Pattern" },
  source_file: { zh: "源文件", en: "Source File" },
  file: { zh: "文件", en: "File" },
  location: { zh: "位置", en: "Location" },
  severity: { zh: "严重度", en: "Severity" },
  status: { zh: "状态", en: "Status" },
  reason: { zh: "原因", en: "Reason" },
  detail: { zh: "详情", en: "Detail" },
  summary: { zh: "摘要", en: "Summary" },
  producer: { zh: "生成程序 (Producer)", en: "Producer" },
  creator: { zh: "创建程序 (Creator)", en: "Creator" },
  creation_date: { zh: "创建日期", en: "Creation Date" },
  mod_date: { zh: "修改日期", en: "Modification Date" },
  author: { zh: "作者", en: "Author" },
  title: { zh: "标题", en: "Title" },
  revisions: { zh: "修订次数", en: "Revisions" },
  eof_count: { zh: "%%EOF 计数", en: "%%EOF Count" },
  cell_line: { zh: "细胞系", en: "Cell Line" },
  primer: { zh: "引物序列", en: "Primer" },
  sequence: { zh: "核酸序列", en: "Sequence" },
  retracted_doi: { zh: "撤稿文献 DOI", en: "Retracted DOI" },
  table_id: { zh: "表格 ID", en: "Table ID" },
  sheet: { zh: "工作表", en: "Sheet" },
  cell: { zh: "单元格", en: "Cell" },
  formula: { zh: "公式", en: "Formula" },
  rows: { zh: "行数", en: "Rows" },
  columns: { zh: "列数", en: "Columns" },
  expected: { zh: "期望值", en: "Expected" },
  observed: { zh: "观测值", en: "Observed" },
};

function localizeCodeLabel(raw: string, language: UiLanguage): string {
  const key = (raw ?? "").trim().toLowerCase();
  if (!key) {
    return "";
  }
  const extra = EXTRA_INSPECTOR_TOKENS[key];
  if (extra) {
    return extra[language];
  }
  return localizeTechToken(raw, language);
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

  const markClass = "rounded bg-selection px-1 font-medium text-foreground";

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
  language,
}: {
  original: Severity | null | undefined;
  finalSeverity: Severity;
  language: UiLanguage;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const finalLabel = getSeverityLabel(finalSeverity, language);

  if (!original) {
    return (
      <Badge variant={severityBadgeVariant(finalSeverity)}>
        {finalLabel}
      </Badge>
    );
  }
  const origLabel = getSeverityLabel(original, language);
  const changed = original !== finalSeverity;
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted py-0.5 pr-1 pl-2 text-[11px]"
      title={
        changed
          ? copy.calibratedFromTo(origLabel, finalLabel)
          : copy.confirmedSeverity(finalLabel)
      }
    >
      <span
        className={cn(
          "font-mono text-[10.5px] font-semibold uppercase text-muted-foreground",
          changed && "line-through",
        )}
      >
        {origLabel}
      </span>
      <span className="text-muted-foreground/70" aria-hidden>
        →
      </span>
      <Badge variant={severityBadgeVariant(finalSeverity)} className="py-0 text-[10.5px]">
        {finalLabel}
      </Badge>
    </span>
  );
}

function InspectorHeader({
  finding,
  kindLabel,
  page,
  language,
  onJumpToPage,
  extraAction,
}: {
  finding: CalibratedFinding;
  kindLabel: string;
  page: number | null;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
  extraAction?: React.ReactNode;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const localizedTitle = localizeFindingTitle(finding.title, language);
  const localizedLocation = finding.location
    ? localizeLocation(finding.location, language)
    : "";

  return (
    <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2.5 p-0">
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <CalibrationBadge
            original={finding.original_severity}
            finalSeverity={finding.severity}
            language={language}
          />
          <Badge
            variant="outline"
            className="font-mono text-[10.5px] font-medium"
            title={language === "zh" ? finding.detector : undefined}
          >
            {getDetectorLabel(finding.detector, language)}
          </Badge>
          <Badge variant="secondary" className="text-[10.5px]">
            {kindLabel}
          </Badge>
          <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
            {finding.finding_id}
          </span>
        </div>

        <CardTitle
          className="font-serif text-[15.5px] font-semibold leading-snug text-foreground"
          title={language === "zh" ? finding.title : undefined}
        >
          {localizedTitle}
        </CardTitle>

        {finding.location ? (
          <div className="text-xs text-muted-foreground">
            {copy.locationLabel}
            {language === "zh" ? "：" : ": "}
            <span
              className="font-mono text-[11.5px] text-foreground/85"
              title={language === "zh" ? finding.location : undefined}
            >
              {localizedLocation}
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
            {copy.jumpToPage(formatPageLabel(page, language))}
          </Button>
        ) : null}
      </div>
    </CardHeader>
  );
}

/* ------------------------------------------------------------------ */
/* 1. StatCheckCard                                                   */
/* ------------------------------------------------------------------ */

type StatCheckEvidenceWithOptionalFields = StatCheckEvidence & {
  decision_error?: boolean | null;
  decision_error_at_0_05?: boolean | null;
  test_statistic?: number | string | null;
  df?: number | string | null;
};

function analyzeStatCheck(evidence: StatCheckEvidenceWithOptionalFields): {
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
  language,
  onJumpToPage,
  onVerifyStat,
}: {
  finding: CalibratedFinding;
  evidence: StatCheckEvidence;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
  onVerifyStat?: (finding: CalibratedFinding) => void;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const extEvidence = evidence as StatCheckEvidenceWithOptionalFields;
  const [copied, setCopied] = useState(false);
  const page =
    normalizeFindingPage(evidence.page, finding, "single") ??
    extractPrimaryFindingPage(finding);
  const analysis = useMemo(() => analyzeStatCheck(extEvidence), [extEvidence]);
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

  const localizedTestType = localizeCodeLabel(evidence.test_type, language);
  const formattedReported = formatNumericValue(evidence.reported_value);
  const formattedRecomputed = formatNumericValue(evidence.recomputed_value);

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <InspectorHeader
        finding={finding}
        kindLabel={localizedTestType}
        page={page}
        language={language}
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
              {copy.verifyInAgent}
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
            className="flex items-start gap-2.5 rounded-md border border-border bg-muted px-3 py-2.5 text-foreground"
          >
            <span
              className="mt-1.5 size-1.5 shrink-0 rounded-full bg-sev-high"
              aria-hidden
            />
            <div className="flex flex-col gap-0.5 text-xs leading-relaxed">
              <div className="flex flex-wrap items-center gap-1.5">
                <strong className="font-semibold text-foreground">
                  {copy.significanceReversalTitle}
                </strong>
                <Badge variant="sevHigh" className="px-1.5 py-0 text-[10px]">
                  {copy.decisionErrorBadge}
                </Badge>
              </div>
              <span className="text-foreground-secondary">
                {analysis.alphaReversal?.direction === "claimed_sig_actually_nonsig"
                  ? copy.reversalClaimedSig(formattedReported, formattedRecomputed)
                  : analysis.alphaReversal?.direction ===
                      "claimed_nonsig_actually_sig"
                    ? copy.reversalClaimedNonSig(
                        formattedReported,
                        formattedRecomputed,
                      )
                    : copy.reversalGeneric(formattedReported, formattedRecomputed)}
              </span>
            </div>
          </div>
        ) : null}

        {/* Side-by-Side Comparison Boxes: Reported vs Recomputed vs Delta/n */}
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <div className="flex flex-col gap-1 rounded-md border border-border bg-muted px-3 py-2.5">
            <span className="text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              {copy.reportedLabel}
            </span>
            <span className="font-mono text-xl font-bold leading-tight text-foreground tabular-nums">
              {formattedReported}
            </span>
            {analysis.isPValueTest && evidence.reported_value != null ? (
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                {evidence.reported_value < 0.05
                  ? copy.significantTag
                  : copy.nonSignificantTag}
              </span>
            ) : null}
          </div>

          <div className="flex flex-col gap-1 rounded-md border border-border bg-muted px-3 py-2.5">
            <span className="inline-flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              {hasDecisionError ? (
                <span
                  className="size-1.5 shrink-0 rounded-full bg-sev-high"
                  aria-hidden
                />
              ) : analysis.absDelta !== null && analysis.absDelta > 0 ? (
                <span
                  className="size-1.5 shrink-0 rounded-full bg-sev-medium"
                  aria-hidden
                />
              ) : null}
              {copy.recomputedLabel}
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
              {formattedRecomputed}
            </span>
            {analysis.isPValueTest && evidence.recomputed_value != null ? (
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                {evidence.recomputed_value < 0.05
                  ? copy.significantTag
                  : copy.nonSignificantTag}
              </span>
            ) : null}
          </div>

          <div className="flex flex-col justify-between gap-2 rounded-md border border-border bg-card px-3 py-2.5">
            <div className="flex flex-col gap-0.5">
              <span className="text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
                {copy.discrepancyLabel}
              </span>
              <span className="font-mono text-base font-bold text-foreground tabular-nums">
                {analysis.absDelta !== null
                  ? formatNumericValue(analysis.absDelta)
                  : "—"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2 border-t border-border pt-1.5 text-xs">
              <span className="text-muted-foreground">{copy.sampleSizeLabel}</span>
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
          <div className="flex flex-col gap-2 rounded-md border border-border bg-card px-3 py-2.5">
            <div className="flex items-center justify-between font-mono text-[11px] text-muted-foreground tabular-nums">
              <span>p = 0</span>
              <span className="font-semibold text-foreground/85">
                {copy.alphaThresholdLabel}
              </span>
              <span>p = {scaleMax}</span>
            </div>
            <div className="relative h-4 rounded-full border border-border bg-muted">
              {/* Significant zone [0, 0.05] */}
              <div
                className="absolute inset-y-0 left-0 rounded-l-full border-r-2 border-dashed border-sev-high bg-secondary/80"
                style={{ width: `${(0.05 / scaleMax) * 100}%` }}
              />
              {/* Reported marker */}
              <div
                title={copy.reportedMarkerTooltip(formattedReported)}
                className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-card bg-primary"
                style={{
                  left: `${Math.min(100, (evidence.reported_value / scaleMax) * 100)}%`,
                }}
              />
              {/* Recomputed marker */}
              <div
                title={copy.recomputedMarkerTooltip(formattedRecomputed)}
                className={cn(
                  "absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-[2px] border-2 border-card",
                  hasDecisionError ? "bg-sev-high" : "bg-sev-medium",
                )}
                style={{
                  left: `${Math.min(100, (evidence.recomputed_value / scaleMax) * 100)}%`,
                }}
              />
            </div>
            <div className="flex flex-wrap items-center gap-3.5 font-mono text-[11px] text-muted-foreground tabular-nums">
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block size-1.5 rounded-full bg-primary" />
                {copy.reportedLegend(formattedReported)}
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={cn(
                    "inline-block size-1.5 rounded-full",
                    hasDecisionError ? "bg-sev-high" : "bg-sev-medium",
                  )}
                />
                {copy.recomputedLegend(formattedRecomputed)}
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
                  {copy.metricHeader}
                </TableHead>
                <TableHead className="bg-muted">{copy.valueHeader}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.testTypeLabel}
                </TableCell>
                <TableCell
                  className="font-mono text-foreground"
                  title={evidence.test_type}
                >
                  {localizedTestType}
                </TableCell>
              </TableRow>
              {extEvidence.test_statistic !== null &&
              extEvidence.test_statistic !== undefined ? (
                <TableRow>
                  <TableCell className="border-r border-border font-medium text-muted-foreground">
                    {copy.testStatisticLabel}
                  </TableCell>
                  <TableCell className="font-mono text-foreground tabular-nums">
                    {typeof extEvidence.test_statistic === "number"
                      ? formatNumericValue(extEvidence.test_statistic)
                      : extEvidence.test_statistic}
                  </TableCell>
                </TableRow>
              ) : null}
              {extEvidence.df !== null && extEvidence.df !== undefined ? (
                <TableRow>
                  <TableCell className="border-r border-border font-medium text-muted-foreground">
                    {copy.dfLabel}
                  </TableCell>
                  <TableCell className="font-mono text-foreground tabular-nums">
                    {typeof extEvidence.df === "number"
                      ? formatNumericValue(extEvidence.df)
                      : extEvidence.df}
                  </TableCell>
                </TableRow>
              ) : null}
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.reportedVsRecomputedLabel}
                </TableCell>
                <TableCell className="font-mono text-foreground tabular-nums">
                  {formattedReported} →{" "}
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
                    {formattedRecomputed}
                  </span>
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.discrepancySignedLabel}
                </TableCell>
                <TableCell className="font-mono text-foreground tabular-nums">
                  {formatSignedDelta(analysis.signedDelta)} (|Δ| ={" "}
                  {formatNumericValue(analysis.absDelta)})
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.sampleSizeShort}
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
              {copy.verbatimReportedText}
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
                {copied ? copy.copied : copy.copy}
              </Button>
            ) : null}
          </div>
          <blockquote
            className="m-0 rounded-md border border-border bg-muted px-3 py-2 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words text-foreground"
            title={
              !evidence.reported_text &&
              language === "zh" &&
              finding.evidence_summary
                ? finding.evidence_summary
                : undefined
            }
          >
            {evidence.reported_text
              ? evidence.reported_text
              : finding.evidence_summary
                ? localizeFindingDetail(finding.evidence_summary, language)
                : copy.noVerbatimExcerpt}
          </blockquote>
        </div>

        {showSeparateSummary ? (
          <div
            className="rounded-md border border-border bg-muted px-3 py-2 text-xs leading-relaxed text-foreground-secondary"
            title={
              language === "zh" ? finding.evidence_summary : undefined
            }
          >
            <strong className="font-semibold text-foreground">
              {copy.summaryPrefix}
            </strong>
            {localizeFindingDetail(finding.evidence_summary, language)}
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
  language,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: TextSpanEvidence;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const page =
    normalizeFindingPage(evidence.page, finding, "single") ??
    extractPrimaryFindingPage(finding);
  const count = evidence.count ?? 1;

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <InspectorHeader
        finding={finding}
        kindLabel={copy.textForensicsKind}
        page={page}
        language={language}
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
            {localizeCodeLabel(evidence.check, language)}
          </Badge>
          <Badge
            variant="outline"
            className="rounded-[5px] font-mono text-[11px] tabular-nums"
          >
            {copy.occurrencesLabel(count)}
          </Badge>
          {page !== null ? (
            <Badge
              variant="secondary"
              className="rounded-[5px] font-mono text-[11px] tabular-nums"
            >
              {formatPageLabel(page, language)}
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

        {/* Highlighted Matched Phrase Quote Block (verbatim manuscript quote preserved) */}
        {evidence.phrase ? (
          <div className="flex flex-col gap-1 rounded-md border border-border bg-muted px-3 py-2.5">
            <span className="inline-flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              <span
                className={cn(
                  "size-1.5 shrink-0 rounded-full",
                  severityDotClass(finding.severity),
                )}
                aria-hidden
              />
              {copy.matchedSpanLabel}
            </span>
            <blockquote className="m-0 font-serif text-[15px] font-semibold leading-snug break-words text-foreground">
              “{evidence.phrase}”
            </blockquote>
          </div>
        ) : null}

        {/* Evidence Summary Quote Block with Inline <mark> Highlighting */}
        <div className="flex flex-col gap-1.5">
          <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
            <FileText className="size-3" aria-hidden />
            {copy.contextLabel}
          </span>
          <blockquote
            className="m-0 rounded-md border border-border bg-muted px-3 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap break-words text-foreground"
            title={
              language === "zh" && finding.evidence_summary
                ? finding.evidence_summary
                : undefined
            }
          >
            {finding.evidence_summary
              ? renderHighlightedText(
                  localizeFindingDetail(finding.evidence_summary, language),
                  evidence.phrase,
                )
              : copy.noTextContext}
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
  language,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: MetadataEvidence;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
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
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <InspectorHeader
        finding={finding}
        kindLabel={copy.metadataKind}
        page={page}
        language={language}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {/* Suspicious Editor / Metadata Anomaly Alert & Badges */}
        {topMatch ? (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-md border border-border bg-muted px-3 py-2.5 text-foreground"
          >
            <span
              className={cn(
                "mt-1.5 size-1.5 shrink-0 rounded-full",
                topMatch.tier === "high" ? "bg-sev-high" : "bg-sev-medium",
              )}
              aria-hidden
            />
            <div className="flex min-w-0 flex-1 flex-col gap-1.5 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                <strong className="font-semibold text-foreground">
                  {topMatch.category === "editor"
                    ? copy.suspiciousEditorTitle
                    : copy.metadataAnomalyTitle}
                </strong>
                {topMatch.category === "editor" ? (
                  <Badge
                    variant={topMatch.tier === "high" ? "sevHigh" : "sevMedium"}
                    className="px-1.5 py-0 text-[10px]"
                  >
                    {copy.suspiciousEditorBadge}
                  </Badge>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {anomalyMatches.map((match) => (
                  <Badge
                    key={match.label.en}
                    variant={match.tier === "high" ? "sevHigh" : "sevMedium"}
                    className="gap-1.5 bg-card normal-case"
                    title={match.reason[language]}
                  >
                    <span
                      className={cn(
                        "size-1.5 shrink-0 rounded-full",
                        match.tier === "high" ? "bg-sev-high" : "bg-sev-medium",
                      )}
                      aria-hidden
                    />
                    {match.label[language]}
                  </Badge>
                ))}
              </div>
              <span className="leading-relaxed text-foreground-secondary">
                {topMatch.reason[language]}
              </span>
            </div>
          </div>
        ) : null}

        {/* Structured Provenance Key/Value Audit Table */}
        <div className="overflow-hidden rounded-md border border-border bg-card">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-[32%] border-r border-border bg-muted">
                  {copy.provenanceFieldHeader}
                </TableHead>
                <TableHead className="bg-muted">
                  {copy.recordedValueHeader}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.sourceFileLabel}
                </TableCell>
                <TableCell className="font-mono break-all whitespace-normal text-foreground">
                  {evidence.source_file || "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.metadataFieldLabel}
                </TableCell>
                <TableCell className="font-mono whitespace-normal text-foreground">
                  {evidence.field
                    ? renderHighlightedText(
                        evidence.field,
                        combinedHighlightRegex,
                      )
                    : "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.valueLabel}
                </TableCell>
                <TableCell className="font-mono whitespace-pre-wrap break-words text-foreground">
                  {evidence.value
                    ? renderHighlightedText(
                        evidence.value,
                        combinedHighlightRegex,
                      )
                    : "—"}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="border-r border-border font-medium text-muted-foreground">
                  {copy.detectorLabel}
                </TableCell>
                <TableCell
                  className="font-mono text-foreground"
                  title={language === "zh" ? finding.detector : undefined}
                >
                  {getDetectorLabel(finding.detector, language)}
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </div>

        {showSeparateSummary ? (
          <div
            className="rounded-md border border-border bg-muted px-3 py-2 text-xs leading-relaxed text-foreground-secondary"
            title={language === "zh" ? finding.evidence_summary : undefined}
          >
            <strong className="font-semibold text-foreground">
              {copy.evidenceSummaryLabel}
              {language === "zh" ? "：" : ": "}
            </strong>
            {renderHighlightedText(
              localizeFindingDetail(finding.evidence_summary, language),
              combinedHighlightRegex,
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
  language,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  evidence: GenericEvidence;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const page = extractPrimaryFindingPage(finding);
  const entries = Object.entries(evidence.summary_kv ?? {});

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <InspectorHeader
        finding={finding}
        kindLabel={
          evidence.check
            ? localizeCodeLabel(evidence.check, language)
            : copy.structuredEvidenceKind
        }
        page={page}
        language={language}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="flex flex-col gap-3 p-0">
        {finding.evidence_summary ? (
          <div
            className="rounded-md border border-border bg-muted px-3 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap break-words text-foreground"
            title={language === "zh" ? finding.evidence_summary : undefined}
          >
            {localizeFindingDetail(finding.evidence_summary, language)}
          </div>
        ) : null}

        {entries.length > 0 ? (
          <div className="flex flex-col gap-1.5">
            <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
              <Database className="size-3" aria-hidden />
              {copy.evidenceAttributesHeading(entries.length)}
            </span>
            <div className="overflow-hidden rounded-md border border-border bg-card">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead className="w-[36%] border-r border-border bg-muted">
                      {copy.attributeHeader}
                    </TableHead>
                    <TableHead className="bg-muted">{copy.valueHeader}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {entries.map(([key, val]) => (
                    <TableRow key={key}>
                      <TableCell
                        className="border-r border-border font-medium text-muted-foreground whitespace-normal"
                        title={key}
                      >
                        {localizeCodeLabel(key, language)}
                      </TableCell>
                      <TableCell className="font-mono whitespace-normal break-words tabular-nums">
                        {val === null || val === undefined ? (
                          <span className="text-muted-foreground/60">—</span>
                        ) : typeof val === "boolean" ? (
                          <Badge
                            variant="secondary"
                            className="gap-1.5 border-border bg-muted font-mono text-[10.5px] text-foreground lowercase"
                          >
                            <span
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                val ? "bg-sev-high" : "bg-muted-foreground",
                              )}
                              aria-hidden
                            />
                            {val ? copy.boolTrue : copy.boolFalse}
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
          <div className="rounded-md border border-border bg-muted px-3 py-2 text-xs text-muted-foreground">
            {copy.noStructuredAttributes}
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
  language,
  onJumpToPage,
}: {
  finding: CalibratedFinding;
  language: UiLanguage;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
  const copy = getUiCopy(language).statInspector;
  const page = extractPrimaryFindingPage(finding);

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <InspectorHeader
        finding={finding}
        kindLabel={localizeEvidenceKind(finding.evidence.kind, language)}
        page={page}
        language={language}
        onJumpToPage={onJumpToPage}
      />

      <Separator />

      <CardContent className="p-0">
        <div className="flex items-start gap-2 rounded-md border border-border bg-muted px-3 py-2.5 text-[13px] leading-relaxed text-foreground">
          <Info
            className="mt-0.5 size-4 shrink-0 text-muted-foreground"
            aria-hidden
          />
          <div
            className="whitespace-pre-wrap break-words"
            title={
              language === "zh" && finding.evidence_summary
                ? finding.evidence_summary
                : undefined
            }
          >
            {finding.evidence_summary
              ? localizeFindingDetail(finding.evidence_summary, language)
              : copy.noAdditionalSummary}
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
  language = "en",
}: StatAndTextInspectorProps): React.JSX.Element {
  const ev = finding.evidence;

  switch (ev.kind) {
    case "stat_check":
      return (
        <StatCheckCard
          finding={finding}
          evidence={ev}
          language={language}
          onJumpToPage={onJumpToPage}
          onVerifyStat={onVerifyStat}
        />
      );
    case "text_span":
      return (
        <TextSpanCard
          finding={finding}
          evidence={ev}
          language={language}
          onJumpToPage={onJumpToPage}
        />
      );
    case "metadata":
      return (
        <MetadataCard
          finding={finding}
          evidence={ev}
          language={language}
          onJumpToPage={onJumpToPage}
        />
      );
    case "generic":
      return (
        <GenericCard
          finding={finding}
          evidence={ev}
          language={language}
          onJumpToPage={onJumpToPage}
        />
      );
    default:
      return (
        <FallbackEvidenceCard
          finding={finding}
          language={language}
          onJumpToPage={onJumpToPage}
        />
      );
  }
}

export default StatAndTextInspector;
