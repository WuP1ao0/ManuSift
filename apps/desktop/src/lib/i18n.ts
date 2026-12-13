import type {
  DetectorCategory,
  EvidenceCoverageSummary,
  Severity,
  UiLanguage,
  Verdict,
} from "./types";

export interface LocalizedPair {
  readonly zh: string;
  readonly en: string;
}

export type CategoryIconKey =
  | "image"
  | "calculator"
  | "table"
  | "file-text"
  | "dna"
  | "book-open"
  | "puzzle";

export const CATEGORY_ORDER: readonly DetectorCategory[] = [
  "image",
  "stat",
  "table",
  "pdf",
  "bio",
  "text",
  "other",
] as const;

export const CATEGORY_META: Readonly<
  Record<
    DetectorCategory,
    {
      readonly zh: string;
      readonly en: string;
      readonly icon: CategoryIconKey;
    }
  >
> = {
  image: {
    zh: "图像取证",
    en: "Image Forensics",
    icon: "image",
  },
  stat: {
    zh: "统计核验",
    en: "Statistical Integrity",
    icon: "calculator",
  },
  table: {
    zh: "表格与原始数据",
    en: "Tables & Source Data",
    icon: "table",
  },
  pdf: {
    zh: "PDF 结构与元数据",
    en: "PDF Structure & Metadata",
    icon: "file-text",
  },
  bio: {
    zh: "生物试剂核验",
    en: "Bio-Reagent Checks",
    icon: "dna",
  },
  text: {
    zh: "文本与引文",
    en: "Text & Citations",
    icon: "book-open",
  },
  other: {
    zh: "其他检测",
    en: "Other Checks",
    icon: "puzzle",
  },
};

export function getCategoryLabel(
  category: DetectorCategory,
  lang: UiLanguage,
): string {
  const entry = CATEGORY_META[category] ?? CATEGORY_META.other;
  return entry[lang];
}

export function getCategoryIconKey(category: DetectorCategory): CategoryIconKey {
  return (CATEGORY_META[category] ?? CATEGORY_META.other).icon;
}

/**
 * Complete bilingual registry for all 59 built-in detectors declared in
 * `packages/manusift-core/src/manusift_core/detectors/__init__.py` (`_DETECTOR_SPECS`).
 */
export const DETECTOR_LABELS: Readonly<Record<string, LocalizedPair>> = {
  ai_generated_figure: {
    zh: "AI 生成图像筛查",
    en: "AI-Generated Figure Screen",
  },
  imagehash_ahash: {
    zh: "图像均值哈希重复",
    en: "Average-Hash Image Duplicate",
  },
  paper_mill_authorship: {
    zh: "论文工厂署名模式",
    en: "Paper-Mill Authorship Pattern",
  },
  author_emails: {
    zh: "作者邮箱域名核查",
    en: "Author Email Domain Audit",
  },
  table_benford: {
    zh: "表格本福特定律分布",
    en: "Table Benford Distribution",
  },
  chart_data_extract: {
    zh: "图表数据提取复核",
    en: "Chart Data Extraction Audit",
  },
  citation_network: {
    zh: "异常引文网络分析",
    en: "Citation Network Anomaly",
  },
  cited_retraction: {
    zh: "引用已撤稿文献核查",
    en: "Cited Retracted Paper Check",
  },
  stat_clinical_integrity: {
    zh: "临床试验统计完整性",
    en: "Clinical Trial Stat Integrity",
  },
  compliance: {
    zh: "伦理与合规声明核查",
    en: "Compliance & Ethics Statements",
  },
  imagehash_dhash: {
    zh: "图像差值哈希重复",
    en: "Difference-Hash Image Duplicate",
  },
  data_availability_concern: {
    zh: "数据可用性声明异常",
    en: "Data Availability Concern",
  },
  ref_duplicate: {
    zh: "参考文献重复检测",
    en: "Duplicate Reference Check",
  },
  table_duplicate_row: {
    zh: "表格重复行检测",
    en: "Duplicate Table Row Check",
  },
  figure_grim: {
    zh: "图表均值 GRIM 检验",
    en: "Figure GRIM Consistency",
  },
  figure_stat_text: {
    zh: "图内统计文本一致性",
    en: "Figure Statistical Text Check",
  },
  figure_table_ocr: {
    zh: "图表 OCR 数值核对",
    en: "Figure & Table OCR Cross-Check",
  },
  figure_table_consistency: {
    zh: "图与正文数值交叉核对",
    en: "Figure-Text Consistency Check",
  },
  forest_plot: {
    zh: "森林图效应量复核",
    en: "Forest Plot Effect-Size Audit",
  },
  source_data_consistency: {
    zh: "原始数据与正文一致性",
    en: "Source Data Consistency",
  },
  stat_grim: {
    zh: "GRIM 均值粒度检验",
    en: "GRIM Mean Granularity Test",
  },
  stat_pvalue_pileup: {
    zh: "p 值边界堆积分析",
    en: "P-Value Boundary Pileup",
  },
  stat_sprite: {
    zh: "SPRITE 分布可行性检验",
    en: "SPRITE Distribution Feasibility",
  },
  stat_corr_psd: {
    zh: "相关矩阵半正定检验",
    en: "Correlation Matrix PSD Check",
  },
  image_dup: {
    zh: "图像重复与复用检测",
    en: "Image Duplication Detection",
  },
  cross_paper_image: {
    zh: "跨论文图像复用比对",
    en: "Cross-Paper Image Reuse",
  },
  image_forensics: {
    zh: "图像 ELA / 拼接取证",
    en: "Image ELA & Splicing Forensics",
  },
  image_statistics: {
    zh: "图像像素统计特征",
    en: "Image Pixel Statistics",
  },
  metadata: {
    zh: "文档基础元数据检查",
    en: "Document Metadata Inspection",
  },
  bio_misidentified_cell_lines: {
    zh: "误认/污染细胞系筛查",
    en: "Misidentified Cell Line Screen",
  },
  image_noise_inconsistency: {
    zh: "图像局部噪声一致性",
    en: "Local Noise Inconsistency",
  },
  bio_nucleotide_reagent_screen: {
    zh: "引物与核酸序列核验",
    en: "Primer & Nucleotide Reagent Screen",
  },
  table_outlier: {
    zh: "表格数值离群点检测",
    en: "Table Outlier Detection",
  },
  imagehash_phash: {
    zh: "图像感知哈希重复",
    en: "Perceptual-Hash Image Duplicate",
  },
  stat_pvalue: {
    zh: "p 值与检验统计量复算",
    en: "P-Value Consistency Recompute",
  },
  page_raster_dup: {
    zh: "页面光栅区域重复",
    en: "Page Raster Duplication",
  },
  panel_dup: {
    zh: "子图面板重复检测",
    en: "Sub-Panel Duplication",
  },
  panel_duplicate: {
    zh: "子图分割与重复比对",
    en: "Segmented Panel Duplication",
  },
  paper_mill_template: {
    zh: "论文工厂模板特征",
    en: "Paper-Mill Template Signature",
  },
  pdf_hidden_prompt_injection: {
    zh: "PDF 隐藏文本与提示注入",
    en: "Hidden Text & Prompt Injection",
  },
  pdf_metadata: {
    zh: "PDF 制作工具与元数据",
    en: "PDF Producer & Metadata Audit",
  },
  pdf_occlusion_and_clipped_images: {
    zh: "PDF 遮挡块与裁剪图像",
    en: "PDF Occlusion & Clipped Images",
  },
  pdf_vector_curve_duplication: {
    zh: "PDF 矢量曲线/谱图重复",
    en: "Vector Curve & Spectrum Duplication",
  },
  stat_percent: {
    zh: "百分比整除与样本量核验",
    en: "Percentage Divisibility Check",
  },
  ref_format_anomaly: {
    zh: "参考文献格式异常",
    en: "Reference Format Anomaly",
  },
  table_round_bias: {
    zh: "表格尾数舍入偏差",
    en: "Table Rounding Bias",
  },
  image_sift_copymove: {
    zh: "SIFT 局部复制粘贴检测",
    en: "SIFT Copy-Move Forgery",
  },
  image_ssim: {
    zh: "图像 SSIM 结构相似比对",
    en: "SSIM Structural Similarity",
  },
  supplementary: {
    zh: "补充材料完整性核查",
    en: "Supplementary File Check",
  },
  table_relationships: {
    zh: "表格跨列线性/复制关系",
    en: "Table Column Relations",
  },
  table_near_duplicate_row: {
    zh: "表格近似重复行检测",
    en: "Near-Duplicate Table Rows",
  },
  table_cross_copy: {
    zh: "跨表格数据复制检测",
    en: "Cross-Table Data Copy",
  },
  table_file_metadata: {
    zh: "表格附件元数据检查",
    en: "Spreadsheet File Metadata",
  },
  table_forensics: {
    zh: "表格综合取证分析",
    en: "Table Forensics Suite",
  },
  table_highlight_focus: {
    zh: "表格异常聚焦定位",
    en: "Table Anomaly Highlight Focus",
  },
  text_patterns: {
    zh: "可疑文本模式扫描",
    en: "Suspicious Text Patterns",
  },
  text_tortured_phrases: {
    zh: "扭曲短语（同义改写）检测",
    en: "Tortured Phrases Detection",
  },
  imagehash_whash: {
    zh: "图像小波哈希重复",
    en: "Wavelet-Hash Image Duplicate",
  },
  xlsx_xml_formula_forensics: {
    zh: "Excel 公式与 XML 结构取证",
    en: "Excel Formula & XML Forensics",
  },
};

const ACRONYMS = new Set([
  "ai",
  "pdf",
  "ocr",
  "xml",
  "xlsx",
  "csv",
  "sift",
  "ssim",
  "grim",
  "sprite",
  "psd",
  "ela",
  "rct",
  "ci",
  "or",
  "hr",
  "rr",
  "pcr",
]);

function titleCaseIdentifier(raw: string): string {
  const tokens = raw
    .trim()
    .split(/[_\-\s]+/)
    .filter((token) => token.length > 0);
  if (tokens.length === 0) {
    return raw;
  }
  return tokens
    .map((token) => {
      const lower = token.toLowerCase();
      if (ACRONYMS.has(lower)) {
        return lower.toUpperCase();
      }
      return lower.charAt(0).toUpperCase() + lower.slice(1);
    })
    .join(" ");
}

export function getDetectorLabel(detector: string, lang: UiLanguage): string {
  const key = detector.trim();
  const hit = DETECTOR_LABELS[key];
  if (hit) {
    return hit[lang];
  }
  return titleCaseIdentifier(key || detector);
}

function readStringArg(
  args: Record<string, unknown>,
  key: string,
): string | null {
  const value = args[key];
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : null;
  }
  return null;
}

function readNumberArg(
  args: Record<string, unknown>,
  key: string,
): number | null {
  const value = args[key];
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return null;
}

function formatSeverityToken(raw: string, lang: UiLanguage): string {
  const normalized = raw.toLowerCase();
  if (
    normalized === "high" ||
    normalized === "medium" ||
    normalized === "low" ||
    normalized === "info"
  ) {
    return getSeverityLabel(normalized, lang);
  }
  return raw;
}

function truncateInline(value: string, maxLen = 40): string {
  if (value.length <= maxLen) {
    return value;
  }
  return `${value.slice(0, maxLen - 1)}…`;
}

export interface ToolActionLabel {
  verb: string;
  target: string;
}

export function getToolActionLabel(
  tool: string,
  args: Record<string, unknown>,
  lang: UiLanguage,
): ToolActionLabel {
  const safeArgs: Record<string, unknown> = args ?? {};

  switch (tool) {
    case "get_document_overview":
      return {
        verb: lang === "zh" ? "读取了文档概览" : "Read document overview",
        target: "",
      };

    case "list_issues": {
      const severity = readStringArg(safeArgs, "severity");
      return {
        verb: lang === "zh" ? "列出了聚合异常" : "Listed prioritized issues",
        target: severity ? formatSeverityToken(severity, lang) : "",
      };
    }

    case "inspect_issue": {
      const issueId = readStringArg(safeArgs, "issue_id");
      return {
        verb: lang === "zh" ? "检视了异常详情" : "Inspected issue",
        target: issueId ? truncateInline(issueId, 32) : "",
      };
    }

    case "list_findings": {
      const parts: string[] = [];
      const detector = readStringArg(safeArgs, "detector");
      const kind =
        readStringArg(safeArgs, "evidence_kind") ??
        readStringArg(safeArgs, "kind");
      const severity = readStringArg(safeArgs, "severity");
      if (detector) {
        parts.push(getDetectorLabel(detector, lang));
      }
      if (kind) {
        parts.push(kind);
      }
      if (severity) {
        parts.push(formatSeverityToken(severity, lang));
      }
      return {
        verb: lang === "zh" ? "筛选了取证发现" : "Filtered findings",
        target: parts.join(" · "),
      };
    }

    case "query_table_slice": {
      const tableId = readStringArg(safeArgs, "table_id");
      return {
        verb: lang === "zh" ? "读取了表格数据" : "Queried table slice",
        target: tableId ? truncateInline(tableId, 36) : "",
      };
    }

    case "run_targeted_detector": {
      const detector = readStringArg(safeArgs, "detector");
      return {
        verb: lang === "zh" ? "运行了定向探针" : "Ran targeted probe",
        target: detector ? getDetectorLabel(detector, lang) : "",
      };
    }

    case "render_page_image": {
      const page = readNumberArg(safeArgs, "page");
      let target = "";
      if (page !== null && page >= 0) {
        const displayPage = Math.trunc(page) + 1;
        target = lang === "zh" ? `第 ${displayPage} 页` : `Page ${displayPage}`;
      }
      return {
        verb: lang === "zh" ? "渲染了论文页面" : "Rendered PDF page",
        target,
      };
    }

    case "verify_stat_recompute": {
      const testType = readStringArg(safeArgs, "test_type");
      const statVal =
        readNumberArg(safeArgs, "stat_value") ??
        readNumberArg(safeArgs, "stat");
      const parts: string[] = [];
      if (testType) {
        parts.push(testType);
      }
      if (statVal !== null) {
        parts.push(`= ${statVal}`);
      }
      return {
        verb: lang === "zh" ? "复算了统计检验" : "Recomputed statistic",
        target: parts.join(" "),
      };
    }

    case "search_document_text": {
      const query = readStringArg(safeArgs, "query");
      return {
        verb: lang === "zh" ? "检索了论文全文" : "Searched manuscript text",
        target: query ? `"${truncateInline(query, 32)}"` : "",
      };
    }

    default: {
      const fallbackVerb =
        lang === "zh"
          ? `调用了 ${titleCaseIdentifier(tool)}`
          : `Ran ${titleCaseIdentifier(tool)}`;
      return {
        verb: fallbackVerb,
        target: "",
      };
    }
  }
}

export function formatWorkedDuration(
  ms: number | null | undefined,
  lang: UiLanguage,
): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return "";
  }
  if (ms < 1000) {
    const rounded = Math.round(ms);
    return lang === "zh" ? `工作了 ${rounded}ms` : `Worked ${rounded}ms`;
  }
  if (ms < 60_000) {
    const secs = (ms / 1000).toFixed(1);
    return lang === "zh" ? `工作了 ${secs}s` : `Worked ${secs}s`;
  }
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return lang === "zh"
    ? `工作了 ${minutes}m ${seconds}s`
    : `Worked ${minutes}m ${seconds}s`;
}

export function formatCompactMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return "—";
  }
  if (Math.round(ms) === 0) {
    return "0 ms";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  return `${(ms / 1000).toFixed(2)} s`;
}

const EN_SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

export function formatShortDate(epochSec: number, lang: UiLanguage): string {
  if (!Number.isFinite(epochSec) || epochSec <= 0) {
    return "";
  }
  const ms = epochSec > 1e12 ? epochSec : epochSec * 1000;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) {
    const hh = String(date.getHours()).padStart(2, "0");
    const mm = String(date.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }
  const month = date.getMonth();
  const day = date.getDate();
  if (lang === "zh") {
    return `${month + 1}月${day}日`;
  }
  return `${EN_SHORT_MONTHS[month]} ${day}`;
}

export function formatPageBadge(
  pageIndex: number,
  pageCount: number,
  lang: UiLanguage,
): string {
  const displayPage = Math.max(0, Math.trunc(pageIndex)) + 1;
  const safeCount = Math.max(0, Math.trunc(pageCount));
  if (lang === "zh") {
    return `第 ${displayPage}/${safeCount} 页`;
  }
  return `p.${displayPage}/${safeCount}`;
}

export interface ScreeningSummaryCounts {
  ran: number;
  skipped: number;
  failed: number;
  findings: number;
  runningDetector?: string | null;
  runningModule?: string | null;
}

export function formatScreeningSummary(
  counts: ScreeningSummaryCounts,
  lang: UiLanguage,
): string {
  const runningTarget =
    (counts.runningModule && counts.runningModule.trim()) ||
    (counts.runningDetector && counts.runningDetector.trim()
      ? getDetectorLabel(counts.runningDetector, lang)
      : "");

  if (runningTarget) {
    return lang === "zh"
      ? `正在检测 ${runningTarget}（已完成 ${counts.ran} 项、跳过 ${counts.skipped} 项）`
      : `Checking ${runningTarget} (${counts.ran} done, ${counts.skipped} skipped)`;
  }

  if (lang === "zh") {
    const parts: string[] = [`已检测 ${counts.ran} 项`];
    if (counts.skipped > 0) {
      parts.push(`跳过 ${counts.skipped} 项`);
    }
    if (counts.failed > 0) {
      parts.push(`失败 ${counts.failed} 项`);
    }
    parts.push(
      counts.findings > 0 ? `发现 ${counts.findings} 处异常` : "未发现异常",
    );
    return parts.join("、");
  }

  const parts: string[] = [`Screened ${counts.ran}`];
  if (counts.skipped > 0) {
    parts.push(`skipped ${counts.skipped}`);
  }
  if (counts.failed > 0) {
    parts.push(`failed ${counts.failed}`);
  }
  parts.push(
    counts.findings > 0
      ? `${counts.findings} ${counts.findings === 1 ? "finding" : "findings"}`
      : "no anomalies",
  );
  return parts.join(", ");
}

export interface AgentSummaryCounts {
  reasoningCount: number;
  toolCount: number;
  runningTool?: string | null;
  isThinking?: boolean;
}

export function formatAgentSummary(
  counts: AgentSummaryCounts,
  lang: UiLanguage,
): string {
  const { reasoningCount, toolCount, runningTool, isThinking } = counts;

  if (isThinking) {
    if (toolCount > 0) {
      return lang === "zh"
        ? `正在推理（已调用 ${toolCount} 个工具）`
        : `Reasoning (${toolCount} ${toolCount === 1 ? "tool" : "tools"} called)`;
    }
    return lang === "zh" ? "正在推理分析…" : "Reasoning…";
  }

  const activeTool = runningTool?.trim() ?? "";
  if (activeTool) {
    const action = getToolActionLabel(activeTool, {}, lang);
    if (toolCount > 0) {
      return lang === "zh"
        ? `${action.verb}…（已完成 ${toolCount} 项）`
        : `${action.verb}… (${toolCount} done)`;
    }
    return `${action.verb}…`;
  }

  if (reasoningCount > 0 && toolCount > 0) {
    return lang === "zh"
      ? `推理 ${reasoningCount} 轮、调用了 ${toolCount} 个工具`
      : `${reasoningCount} reasoning ${reasoningCount === 1 ? "step" : "steps"}, ${toolCount} tool ${toolCount === 1 ? "call" : "calls"}`;
  }

  if (reasoningCount > 0) {
    return lang === "zh"
      ? `推理 ${reasoningCount} 轮`
      : `${reasoningCount} reasoning ${reasoningCount === 1 ? "step" : "steps"}`;
  }

  if (toolCount > 0) {
    return lang === "zh"
      ? `调用了 ${toolCount} 个取证工具`
      : `Used ${toolCount} forensic ${toolCount === 1 ? "tool" : "tools"}`;
  }

  return lang === "zh" ? "准备取证调查" : "Preparing investigation";
}

export interface UiCopy {
  readonly documentTitle: string;
  readonly titleBar: {
    readonly brand: string;
    readonly toggleCasesAria: string;
    readonly hideCases: string;
    readonly showCases: string;
    readonly screeningBadge: string;
    readonly connecting: string;
    readonly readyPrefix: string;
    readonly offline: string;
    readonly settingsAria: string;
    readonly settingsTooltip: string;
    readonly evidenceButton: string;
    readonly toggleEvidenceAria: string;
    readonly hideEvidence: string;
    readonly showEvidence: string;
    readonly minimizeWindow: string;
    readonly maximizeWindow: string;
    readonly restoreWindow: string;
    readonly closeWindow: string;
    readonly minimizeTitle: string;
    readonly maximizeTitle: string;
    readonly restoreTitle: string;
    readonly closeTitle: string;
  };
  readonly settings: {
    readonly title: string;
    readonly ariaLabel: string;
    readonly languageLabel: string;
    readonly languageDescription: string;
    readonly languageZh: string;
    readonly languageEn: string;
    readonly autoScreenLabel: string;
    readonly autoScreenDescription: string;
    readonly defaultTierLabel: string;
    readonly tierFast: string;
    readonly tierFull: string;
    readonly defaultLlmLabel: string;
    readonly defaultLlmDescription: string;
  };
  readonly sidecar: {
    readonly title: string;
    readonly ariaLabel: string;
    readonly mode: string;
    readonly modeTauri: string;
    readonly modeBrowser: string;
    readonly pid: string;
    readonly bootMs: string;
    readonly activeWorkers: string;
    readonly heavyModules: string;
    readonly lazyZero: string;
    readonly detectors: string;
    readonly baseUrl: string;
    readonly casRoot: string;
    readonly restartBackend: string;
    readonly reconnect: string;
  };
  readonly rail: {
    readonly ariaLabel: string;
    readonly newScreening: string;
    readonly casesHeading: string;
    readonly recentCasesAria: string;
    readonly refreshCases: string;
    readonly loadingCases: string;
    readonly noCasesTitle: string;
    readonly noCasesHint: string;
    readonly triageHeading: string;
    readonly triageAria: string;
    readonly cached: string;
    readonly filterSeverityAria: string;
    readonly filterKindAria: string;
    readonly allEvidenceKinds: string;
    readonly resetFilters: string;
    readonly detectorErrorsTitle: string;
    readonly noIssuesTitle: string;
    readonly noIssuesHint: string;
    readonly noMatchingIssues: string;
    readonly askAboutIssue: string;
    readonly statusRunning: string;
    readonly statusQueued: string;
    readonly statusFailed: string;
    readonly statusCancelled: string;
    readonly issuesUnit: string;
    readonly findingsUnit: string;
    readonly riskScoreAria: string;
  };
  readonly stream: {
    readonly ariaLabel: string;
    readonly welcomeTitle: string;
    readonly welcomeSubtitle: string;
    readonly choosePdf: string;
    readonly autoDropOn: string;
    readonly autoDropOff: string;
    readonly capabilityImage: string;
    readonly capabilityStat: string;
    readonly capabilityTable: string;
    readonly screeningRunningBadge: string;
    readonly screeningTitle: string;
    readonly startingPipeline: string;
    readonly cancel: string;
    readonly loadingResults: string;
    readonly parseLabel: string;
    readonly totalLabel: string;
    readonly cacheHit: string;
    readonly statPages: string;
    readonly statFigures: string;
    readonly statTables: string;
    readonly statIssues: string;
    readonly statFindings: string;
    readonly detectorWarnings: string;
    readonly prioritizedIssues: string;
    readonly noIssuesSummary: string;
    readonly showTop5: string;
    readonly showAllPrefix: string;
    readonly quickPrompts: readonly [string, string, string];
    readonly scopedPrefix: string;
    readonly evidenceLabel: string;
    readonly llmModeFooter: string;
    readonly offlineModeFooter: string;
    readonly stop: string;
    readonly turnFailed: string;
    readonly turnCancelled: string;
    readonly investigatingFallback: string;
  };
  readonly tree: {
    readonly reasoningLabel: string;
    readonly reasoningStreaming: string;
    readonly screeningPipelineTitle: string;
    readonly agentTimelineTitle: string;
    readonly argumentsLabel: string;
    readonly expandAll: string;
    readonly collapseAll: string;
    readonly showSkipped: string;
    readonly hideSkipped: string;
    readonly statusRunning: string;
    readonly statusDone: string;
    readonly statusSkipped: string;
    readonly statusFailed: string;
    readonly statusError: string;
    readonly findingsBadge: string;
    readonly noFindingsBadge: string;
    readonly tierFast: string;
    readonly tierHeavy: string;
    readonly inspectFindingTitle: string;
    readonly roundLabel: string;
  };
  readonly composer: {
    readonly browsePdf: string;
    readonly browsePdfTitle: string;
    readonly clearPdfAria: string;
    readonly pathToggle: string;
    readonly pathToggleTitle: string;
    readonly pathPlaceholder: string;
    readonly sourceData: string;
    readonly sourceDataTitle: string;
    readonly sourceDataPathLabel: string;
    readonly add: string;
    readonly done: string;
    readonly scopedPrefix: string;
    readonly clearScopeAria: string;
    readonly placeholderActive: string;
    readonly placeholderScoped: string;
    readonly placeholderIdle: string;
    readonly tierAria: string;
    readonly tierFast: string;
    readonly tierFull: string;
    readonly tierFastTitle: string;
    readonly tierFullTitle: string;
    readonly screen: string;
    readonly cancel: string;
    readonly probeButton: string;
    readonly probeTitle: string;
    readonly probeDescription: string;
    readonly probeSelectPlaceholder: string;
    readonly probeRun: string;
    readonly probeRunning: string;
    readonly probeZeroReparse: string;
    readonly probeCacheHit: string;
    readonly probeNoCacheHit: string;
    readonly probeNoFindings: string;
    readonly modeLlm: string;
    readonly modeOffline: string;
    readonly modeLlmTitle: string;
    readonly modeOfflineTitle: string;
    readonly send: string;
    readonly stop: string;
  };
  readonly drawer: {
    readonly ariaLabel: string;
    readonly tabsAria: string;
    readonly resizeAria: string;
    readonly tabEvidence: string;
    readonly tabPdf: string;
    readonly tabTables: string;
    readonly initializingTitle: string;
    readonly initializingSubtitle: string;
    readonly loadingTitle: string;
    readonly loadingSubtitle: string;
    readonly connectingBackend: string;
    readonly screenedDocumentFallback: string;
    readonly metricPages: string;
    readonly metricImages: string;
    readonly metricTables: string;
    readonly metricFindings: string;
    readonly hasFindingsHint: string;
    readonly cleanHint: string;
    readonly browsePdfPages: string;
    readonly sourceDataTables: string;
    readonly emptyTitle: string;
    readonly emptySubtitle: string;
    readonly cardImageTitle: string;
    readonly cardImageDesc: string;
    readonly cardStatTitle: string;
    readonly cardStatDesc: string;
    readonly cardTableTitle: string;
    readonly cardTableDesc: string;
    readonly modality: {
      readonly image_pair: string;
      readonly image_region: string;
      readonly table_relation: string;
      readonly stat_check: string;
      readonly text_span: string;
      readonly metadata: string;
      readonly generic: string;
    };
  };
  readonly dropOverlay: {
    readonly titleAutoScreen: string;
    readonly titleAttachOnly: string;
    readonly filesReadySuffix: string;
    readonly autoScreenPrefix: string;
    readonly on: string;
    readonly off: string;
  };
  readonly verdict: Readonly<Record<Verdict, string>>;
  readonly severity: Readonly<Record<Severity, string>>;
  readonly imageInspector: {
    readonly inspectionModeAria: string;
    readonly modeSideBySide: string;
    readonly modeBlinkDiff: string;
    readonly modeAbsDiff: string;
    readonly modeOverlay: string;
    readonly jumpToPageA: (pageLabel: string) => string;
    readonly jumpToPageB: (pageLabel: string) => string;
    readonly jumpToPage: (pageLabel: string) => string;
    readonly jumpToPageTitle: (pageLabel: string) => string;
    readonly algorithm: string;
    readonly panelA: string;
    readonly panelB: string;
    readonly regionA: string;
    readonly regionB: string;
    readonly imgPrefix: (idx: number) => string;
    readonly hamming: string;
    readonly matches: string;
    readonly inliers: string;
    readonly ransac: string;
    readonly transform: string;
    readonly analysis: string;
    readonly source: string;
    readonly flaggedRegions: string;
    readonly meanAbsDiff: string;
    readonly identicalPixels: string;
    readonly psnr: string;
    readonly psnrExact: string;
    readonly diffGrid: string;
    readonly resampledB: string;
    readonly coords: string;
    readonly coordsTooltip: string;
    readonly boxes: string;
    readonly boxesTooltip: string;
    readonly regionsButton: (count: number) => string;
    readonly enhance: string;
    readonly enhanceTooltip: string;
    readonly resetView: string;
    readonly resetViewTooltip: string;
    readonly resetBoost: string;
    readonly zoomIn: string;
    readonly zoomOut: string;
    readonly gain: string;
    readonly gainAria: string;
    readonly brightness: string;
    readonly brightnessAria: string;
    readonly contrast: string;
    readonly contrastAria: string;
    readonly grayscale: string;
    readonly grayShort: string;
    readonly invert: string;
    readonly invertAria: string;
    readonly heatmap: string;
    readonly heatmapTint: string;
    readonly heatmapOpacityAria: string;
    readonly blinkInterval: string;
    readonly blinkIntervalAria: string;
    readonly pauseBlink: string;
    readonly playBlink: string;
    readonly frameA: string;
    readonly frameB: string;
    readonly alignB: string;
    readonly holdSpaceToFlip: string;
    readonly orientationOriginal: string;
    readonly flipHorizontalTooltip: string;
    readonly flipVerticalTooltip: string;
    readonly rotate180Tooltip: string;
    readonly blinkComparatorShowing: (panelLabel: string) => string;
    readonly frameBadge: (frame: "A" | "B", mode: "space" | "auto" | "manual") => string;
    readonly absDiffLabel: (gain: string, grayscale: boolean, heatmap: boolean) => string;
    readonly backendOverlayLabel: string;
    readonly calibratedFromTo: (original: string, finalSeverity: string) => string;
    readonly calibrationConfirmed: (finalSeverity: string) => string;
    readonly hoverHintPair: (minZoom: number, maxZoom: number) => string;
    readonly hoverHintSingle: (minZoom: number, maxZoom: number) => string;
    readonly pixelLabel: string;
    readonly lumaLabel: string;
    readonly loadingArtifact: string;
    readonly artifactUnavailableTitle: string;
    readonly artifactUnavailableHint: string;
    readonly artifactLoadFailedTitle: string;
    readonly artifactLoadFailedFallback: string;
    readonly retry: string;
    readonly missingPairTitle: string;
    readonly missingPairHint: (location: string) => string;
    readonly missingPairLocationFallback: string;
    readonly missingRegionTitle: string;
    readonly missingRegionHint: (location: string, canJump: boolean) => string;
    readonly missingRegionLocationFallback: string;
    readonly nonVisualFallback: string;
    readonly metricLabels: {
      readonly ela_global_std: string;
      readonly ela_max_local_std: string;
      readonly ghost_strength: string;
      readonly anomalous_block_count: string;
      readonly risk_score: string;
      readonly threshold: string;
    };
  };
  readonly pdfViewer: {
    readonly prevPage: string;
    readonly nextPage: string;
    readonly pageLabel: string;
    readonly pageInputAria: string;
    readonly ofTotal: (count: number) => string;
    readonly ofUnknown: string;
    readonly go: string;
    readonly dpiLabel: string;
    readonly dpiAria: string;
    readonly zoomOut: string;
    readonly zoomIn: string;
    readonly fit: string;
    readonly resetZoomTooltip: string;
    readonly noDocumentTitle: string;
    readonly noDocumentHint: string;
    readonly renderErrorTitle: (pageNum: number) => string;
    readonly renderErrorFallback: string;
    readonly retryRender: string;
    readonly renderingPage: (pageNum: number, dpi: number) => string;
    readonly reRendering: string;
    readonly renderedPageAlt: (pageNum: number, dpi: number) => string;
    readonly renderingFooter: (pageNum: number, dpi: number) => string;
    readonly noPageRendered: string;
    readonly highlightedRegionsAria: (count: number) => string;
    readonly regionFallback: (index: number) => string;
    readonly noHighlightsEmpty: string;
  };
  readonly tableViewer: {
    readonly heading: string;
    readonly tableCountSummary: (count: number, filename: string) => string;
    readonly tableLabel: string;
    readonly selectTablePlaceholder: string;
    readonly optionDimensions: (rows: number, cols: number) => string;
    readonly showingRows: (start: number, end: number, total: number) => string;
    readonly showingRowsEmpty: string;
    readonly rowsPerPage: (size: number) => string;
    readonly prev: string;
    readonly next: string;
    readonly prevRowsAria: string;
    readonly nextRowsAria: string;
    readonly relationBannerAria: string;
    readonly checkLabel: string;
    readonly leftColumn: string;
    readonly rightColumn: string;
    readonly leftBadge: string;
    readonly rightBadge: string;
    readonly bothBadge: string;
    readonly leftLegend: string;
    readonly rightLegend: string;
    readonly offsetLabel: string;
    readonly ratioLabel: string;
    readonly matchFractionLabel: string;
    readonly pValueLabel: string;
    readonly qBhLabel: string;
    readonly patternLabel: string;
    readonly sampleSizeLabel: string;
    readonly jumpToLeftTable: (title: string) => string;
    readonly jumpToRightTable: (title: string) => string;
    readonly implicatedLeftColumnTitle: (col?: string) => string;
    readonly comparedRightColumnTitle: (col?: string) => string;
    readonly bothImplicatedColumnsTitle: string;
    readonly noDocumentTitle: string;
    readonly noDocumentHint: string;
    readonly noTablesTitle: string;
    readonly noTablesHint: (filename?: string | null) => string;
    readonly loadErrorTitle: (title?: string | null) => string;
    readonly loadErrorFallback: string;
    readonly retry: string;
    readonly loadingTable: (title?: string | null) => string;
    readonly loadingInline: string;
    readonly emptyRowsTitle: string;
    readonly emptyRowsDetail: (title: string, colCount: number) => string;
    readonly noTableSelected: string;
    readonly jumpToPage: (pageLabel: string) => string;
    readonly captionAnchorBadge: string;
  };
  readonly coverage: {
    readonly partialWithheld: string;
    readonly insufficientWithheld: string;
    readonly sufficient: string;
    readonly withheldNoticeTitle: string;
    readonly withheldNoticeDesc: string;
    readonly abstentionReasonsLabel: string;
    readonly unverifiableReasonsLabel: string;
    readonly checkedModalitiesLabel: string;
    readonly missingModalitiesLabel: string;
    readonly countsSummary: (
      cov: Pick<
        EvidenceCoverageSummary,
        | "page_count"
        | "text_char_count"
        | "extracted_image_count"
        | "pdf_table_count"
        | "companion_table_count"
        | "detectors_executed"
        | "detectors_skipped"
        | "detectors_failed"
      >,
    ) => string;
  };
  readonly enrichment: {
    readonly panelTitle: string;
    readonly panelSubtitle: string;
    readonly vlmTitle: string;
    readonly vlmDescription: string;
    readonly vlmRun: string;
    readonly vlmRunning: string;
    readonly vlmOfflineNotice: string;
    readonly vlmEmpty: string;
    readonly vlmError: (reason: string) => string;
    readonly vlmModelLabel: string;
    readonly vlmCandidatesPrepared: (count: number) => string;
    readonly vlmPromotedLabel: string;
    readonly vlmDemotedLabel: string;
    readonly vlmVerdictChange: (prior: string, next: string) => string;
    readonly vlmScoreChange: (prior: string, next: string) => string;
    readonly vlmMontageCaption: (findingId: string) => string;
    readonly vlmConfidenceLabel: string;
    readonly vlmActionLabel: string;
    readonly vlmClassificationLabel: string;
    readonly vlmRationaleLabel: string;
    readonly crossPaperTitle: string;
    readonly crossPaperDescription: string;
    readonly crossPaperRun: string;
    readonly crossPaperRunning: string;
    readonly crossPaperEmpty: string;
    readonly crossPaperError: (reason: string) => string;
    readonly crossPaperSummary: (
      queryImages: number,
      newlyIndexed: number,
      matches: number,
    ) => string;
    readonly crossPaperHammingLabel: string;
    readonly crossPaperQueryImage: (pageNum: number, imageIndex: number) => string;
    readonly crossPaperMatchedSource: (
      source: string,
      pageNum: number,
      imageIndex: number,
    ) => string;
    readonly citationTitle: string;
    readonly citationDescription: string;
    readonly citationRun: string;
    readonly citationRunning: string;
    readonly citationAllowNetwork: string;
    readonly citationAllowNetworkHint: string;
    readonly citationOfflineBadge: string;
    readonly citationEmpty: string;
    readonly citationNoDois: string;
    readonly citationError: (reason: string) => string;
    readonly citationDoisFound: string;
    readonly citationDoisChecked: string;
    readonly citationRetractedCount: string;
    readonly citationSourcesLabel: string;
    readonly citationNoticeDoiLabel: string;
    readonly citationRetractionDateLabel: string;
    readonly citationReasonLabel: string;
    readonly jumpToPageNum: (pageNum: number) => string;
  };
  readonly statInspector: {
    readonly locationLabel: string;
    readonly jumpToPage: (pageLabel: string) => string;
    readonly jumpToPageGeneric: string;
    readonly calibratedFromTo: (original: string, finalSeverity: string) => string;
    readonly confirmedSeverity: (severity: string) => string;
    readonly verifyInAgent: string;
    readonly reportedLabel: string;
    readonly recomputedLabel: string;
    readonly discrepancyLabel: string;
    readonly significanceReversalTitle: string;
    readonly decisionErrorBadge: string;
    readonly reversalClaimedSig: (reported: string, recomputed: string) => string;
    readonly reversalClaimedNonSig: (reported: string, recomputed: string) => string;
    readonly reversalGeneric: (reported: string, recomputed: string) => string;
    readonly significantTag: string;
    readonly nonSignificantTag: string;
    readonly alphaThresholdLabel: string;
    readonly reportedMarkerTooltip: (val: string) => string;
    readonly recomputedMarkerTooltip: (val: string) => string;
    readonly reportedLegend: (val: string) => string;
    readonly recomputedLegend: (val: string) => string;
    readonly metricHeader: string;
    readonly valueHeader: string;
    readonly testTypeLabel: string;
    readonly testStatisticLabel: string;
    readonly dfLabel: string;
    readonly sampleSizeLabel: string;
    readonly sampleSizeShort: string;
    readonly reportedVsRecomputedLabel: string;
    readonly discrepancySignedLabel: string;
    readonly verbatimReportedText: string;
    readonly copy: string;
    readonly copied: string;
    readonly noVerbatimExcerpt: string;
    readonly summaryPrefix: string;
    readonly textForensicsKind: string;
    readonly matchedSpanLabel: string;
    readonly contextLabel: string;
    readonly occurrencesLabel: (count: number) => string;
    readonly noTextContext: string;
    readonly metadataKind: string;
    readonly suspiciousEditorBadge: string;
    readonly suspiciousEditorTitle: string;
    readonly metadataAnomalyTitle: string;
    readonly pdfMetadataLabel: string;
    readonly provenanceFieldHeader: string;
    readonly recordedValueHeader: string;
    readonly sourceFileLabel: string;
    readonly metadataFieldLabel: string;
    readonly valueLabel: string;
    readonly detectorLabel: string;
    readonly evidenceSummaryLabel: string;
    readonly structuredEvidenceKind: string;
    readonly evidenceAttributesHeading: (count: number) => string;
    readonly attributeHeader: string;
    readonly noStructuredAttributes: string;
    readonly noAdditionalSummary: string;
    readonly boolTrue: string;
    readonly boolFalse: string;
  };
  readonly banners: {
    readonly dismissNotification: string;
    readonly unknownError: string;
    readonly unavailable: string;
    readonly connectionLost: string;
    readonly hostBridgeError: string;
    readonly unreachable: string;
    readonly requestRejected: string;
    readonly unableToOpenDialog: string;
    readonly noErrorDetails: string;
    readonly overviewFailed: (reason: string) => string;
    readonly loadResultFailed: (jobId: string, reason: string) => string;
    readonly jobFailed: (jobId: string) => string;
    readonly jobCancelled: (jobId: string) => string;
    readonly jobStreamError: (jobId: string, reason: string) => string;
    readonly restartingSidecar: string;
    readonly reconnectingBackend: string;
    readonly backendResolveError: (reason: string) => string;
    readonly backendHealthTimeout: (baseUrl: string, reason: string) => string;
    readonly submitJobFailed: (reason: string) => string;
    readonly cancelJobConfirmed: (jobId: string, cancelMs: number) => string;
    readonly cancelJobRequested: (jobId: string) => string;
    readonly cancelJobFailed: (reason: string) => string;
    readonly unsupportedFileDropped: string;
    readonly attachedSourceDataNeedPdf: (count: number) => string;
    readonly dropStagedWhileRunning: string;
    readonly dropWaitingBackend: string;
    readonly dropAttachedAutoOff: string;
    readonly browserModeNoNativeDialog: string;
    readonly pdfPickerFailed: (reason: string) => string;
    readonly companionPickerFailed: (reason: string) => string;
    readonly cancelBeforeNewScreening: string;
    readonly attachedRunningJobStream: (jobId: string) => string;
    readonly historicalJobFailed: (jobId: string, filename: string, detail: string) => string;
    readonly historicalJobCancelled: (jobId: string, filename: string) => string;
    readonly agentQueryCancelled: string;
    readonly agentStreamError: (reason: string) => string;
    readonly findingNotInCurrentResult: (findingId: string) => string;
    readonly siPageOutsideMainPdf: (pageLabel: string) => string;
    readonly probeFailed: (detector: string, reason: string) => string;
    readonly missingPdfPath: string;
    readonly backendNotReady: string;
    readonly verifyStatPrompt: (summary: string) => string;
  };
}

const ZH_COPY: UiCopy = {
  documentTitle: "ManuSift — 学术诚信取证工作台",
  titleBar: {
    brand: "ManuSift",
    toggleCasesAria: "切换案例侧边栏",
    hideCases: "收起案例侧边栏",
    showCases: "展开案例侧边栏",
    screeningBadge: "排查中…",
    connecting: "连接中…",
    readyPrefix: "就绪",
    offline: "离线",
    settingsAria: "工作台设置",
    settingsTooltip: "工作台设置",
    evidenceButton: "证据",
    toggleEvidenceAria: "切换证据抽屉",
    hideEvidence: "收起证据抽屉",
    showEvidence: "展开证据抽屉",
    minimizeWindow: "最小化窗口",
    maximizeWindow: "最大化窗口",
    restoreWindow: "还原窗口",
    closeWindow: "关闭窗口",
    minimizeTitle: "最小化",
    maximizeTitle: "最大化",
    restoreTitle: "还原",
    closeTitle: "关闭",
  },
  settings: {
    title: "工作台设置",
    ariaLabel: "工作台设置",
    languageLabel: "界面语言",
    languageDescription: "切换界面文案、检测项名称与行动树摘要语言。",
    languageZh: "中文",
    languageEn: "English",
    autoScreenLabel: "拖入文件后自动排查",
    autoScreenDescription: "将 PDF 或原始数据拖入窗口后立即开始离线排查。",
    defaultTierLabel: "默认排查档位",
    tierFast: "快速",
    tierFull: "完整",
    defaultLlmLabel: "默认启用 LLM 解读",
    defaultLlmDescription: "离线模式仅展示工具调用轨迹；LLM 模式需要配置 API 密钥。",
  },
  sidecar: {
    title: "本地取证引擎",
    ariaLabel: "本地取证引擎状态",
    mode: "运行模式",
    modeTauri: "Tauri 本地进程",
    modeBrowser: "浏览器模式",
    pid: "进程 PID",
    bootMs: "启动耗时",
    activeWorkers: "活跃工作进程",
    heavyModules: "重型模块加载",
    lazyZero: "0（按需加载）",
    detectors: "注册检测器",
    baseUrl: "服务地址",
    casRoot: "缓存目录",
    restartBackend: "重启后端",
    reconnect: "重新连接",
  },
  rail: {
    ariaLabel: "案例与分诊列表",
    newScreening: "新建排查",
    casesHeading: "案例",
    recentCasesAria: "近期排查案例",
    refreshCases: "刷新案例",
    loadingCases: "正在加载案例…",
    noCasesTitle: "暂无排查案例",
    noCasesHint: "点击新建排查或直接拖入 PDF",
    triageHeading: "分诊异常",
    triageAria: "当前案例分诊异常",
    cached: "命中缓存",
    filterSeverityAria: "按严重程度筛选",
    filterKindAria: "按证据类型筛选",
    allEvidenceKinds: "全部证据类型",
    resetFilters: "重置",
    detectorErrorsTitle: "检测器错误",
    noIssuesTitle: "未发现异常",
    noIssuesHint: "本次排查未检出完整性风险。",
    noMatchingIssues: "当前筛选条件下无匹配异常",
    askAboutIssue: "围绕此异常提问",
    statusRunning: "运行中",
    statusQueued: "排队中",
    statusFailed: "失败",
    statusCancelled: "已取消",
    issuesUnit: "异常",
    findingsUnit: "发现",
    riskScoreAria: "严重度加权风险分",
  },
  stream: {
    ariaLabel: "取证调查流",
    welcomeTitle: "论文科研诚信取证排查",
    welcomeSubtitle:
      "将 PDF（及可选的 .xlsx/.csv 原始数据）拖入窗口任意位置，或点击下方选择文件。",
    choosePdf: "选择 PDF…",
    autoDropOn: "拖入自动排查：开",
    autoDropOff: "拖入自动排查：关（可在设置中开启）",
    capabilityImage: "图像重复与电泳条带取证",
    capabilityStat: "统计一致性核验（GRIM / p 值）",
    capabilityTable: "原始数据表格与公式审计",
    screeningRunningBadge: "排查中",
    screeningTitle: "正在排查论文…",
    startingPipeline: "正在启动取证流水线…",
    cancel: "取消",
    loadingResults: "正在加载排查结果…",
    parseLabel: "解析",
    totalLabel: "总计",
    cacheHit: "缓存命中",
    statPages: "页",
    statFigures: "图",
    statTables: "表",
    statIssues: "异常",
    statFindings: "发现",
    detectorWarnings: "项检测器警告",
    prioritizedIssues: "优先分诊异常",
    noIssuesSummary: "本次排查未检出科研诚信异常。",
    showTop5: "仅显示前 5 项",
    showAllPrefix: "展开全部",
    quickPrompts: [
      "汇总高风险异常",
      "核查统计数据一致性",
      "检查图像重复与复用",
    ],
    scopedPrefix: "限定范围",
    evidenceLabel: "关联证据",
    llmModeFooter: "LLM 辅助解读",
    offlineModeFooter: "离线确定性 · 只读取证工具",
    stop: "停止",
    turnFailed: "本次调查对话执行失败。",
    turnCancelled: "已由操作员取消本轮调查。",
    investigatingFallback: "正在查证取证证据…",
  },
  tree: {
    reasoningLabel: "推理",
    reasoningStreaming: "正在推理…",
    screeningPipelineTitle: "取证检测流水线",
    agentTimelineTitle: "取证行动轨迹",
    argumentsLabel: "参数",
    expandAll: "展开详情",
    collapseAll: "收起详情",
    showSkipped: "显示跳过项",
    hideSkipped: "隐藏跳过项",
    statusRunning: "检测中",
    statusDone: "已完成",
    statusSkipped: "已跳过",
    statusFailed: "失败",
    statusError: "出错",
    findingsBadge: "处异常",
    noFindingsBadge: "正常",
    tierFast: "快速",
    tierHeavy: "深度",
    inspectFindingTitle: "在证据抽屉中查看发现",
    roundLabel: "轮次",
  },
  composer: {
    browsePdf: "选择 PDF",
    browsePdfTitle: "选择待排查的论文 PDF",
    clearPdfAria: "清除 PDF 路径",
    pathToggle: "路径",
    pathToggleTitle: "粘贴本地 PDF 路径（浏览器模式）",
    pathPlaceholder: "粘贴本地 PDF 路径，例如 D:\\papers\\manuscript.pdf",
    sourceData: "原始数据",
    sourceDataTitle: "附加配套原始数据文件（.xlsx、.csv 等）",
    sourceDataPathLabel: "原始数据路径：",
    add: "添加",
    done: "完成",
    scopedPrefix: "限定：",
    clearScopeAria: "清除异常范围限定",
    placeholderActive: "针对当前论文提出有据可查的取证问题…（Enter 发送）",
    placeholderScoped: "针对当前选定的异常提出取证问题…（Enter 发送）",
    placeholderIdle: "附加或拖入 PDF 开始排查，或选择历史案例发起取证追问…",
    tierAria: "排查档位",
    tierFast: "快速",
    tierFull: "完整",
    tierFastTitle: "快速档位：轻量高信噪比检测器",
    tierFullTitle: "完整档位：全套深度取证检测器",
    screen: "开始排查",
    cancel: "取消",
    probeButton: "定向探针（零重解析）",
    probeTitle: "定向探针（0 次 PDF 重解析）",
    probeDescription: "直接基于已缓存的解析结果运行单个检测器，无需重新解析 PDF。",
    probeSelectPlaceholder: "选择检测器",
    probeRun: "运行探针",
    probeRunning: "探测中…",
    probeZeroReparse: "0 次重解析",
    probeCacheHit: "命中缓存",
    probeNoCacheHit: "未命中缓存",
    probeNoFindings: "未报告异常：",
    modeLlm: "LLM",
    modeOffline: "离线",
    modeLlmTitle:
      "LLM 模式（需 API 密钥）：流式展示推理过程（如有）、工具轨迹与解读。点击切换为离线模式。",
    modeOfflineTitle:
      "离线确定性模式（无需 API 密钥）：仅展示只读工具调用轨迹，不产生推理文本。点击切换为 LLM 模式。",
    send: "发送",
    stop: "停止",
  },
  drawer: {
    ariaLabel: "证据抽屉",
    tabsAria: "证据视图",
    resizeAria: "调整证据抽屉宽度",
    tabEvidence: "证据检视",
    tabPdf: "PDF 页面",
    tabTables: "原始数据表",
    initializingTitle: "正在初始化 ManuSift 工作台…",
    initializingSubtitle: "正在连接本地取证后端服务。",
    loadingTitle: "正在加载取证证据…",
    loadingSubtitle: "正在获取校准后的取证发现与文档概览。",
    connectingBackend: "正在连接后端服务…",
    screenedDocumentFallback: "已排查文档",
    metricPages: "页数",
    metricImages: "图像",
    metricTables: "表格",
    metricFindings: "发现",
    hasFindingsHint:
      "在左侧分诊栏或调查流中点击任意异常或证据标签，即可查看像素差分画布、统计核验或表格关联。",
    cleanHint:
      "未检出科研诚信异常。您可以浏览渲染后的 PDF 页面、检查提取的原始数据表，或在底部运行定向探针。",
    browsePdfPages: "浏览 PDF 页面",
    sourceDataTables: "查看原始数据表",
    emptyTitle: "证据检视器",
    emptySubtitle: "右侧停靠的取证视图会与当前案例和调查流保持同步。",
    cardImageTitle: "图像取证",
    cardImageDesc: "并排裁剪比对、像素差分热图与子图重复叠加视图。",
    cardStatTitle: "统计与文本核验",
    cardStatDesc: "GRIM / p 值复算、扭曲短语检出与 PDF 元数据审计。",
    cardTableTitle: "PDF 页面与原始数据表",
    cardTableDesc: "页面级异常框选定位与提取表格/电子表格核查。",
    modality: {
      image_pair: "图像对",
      image_region: "图像区域",
      table_relation: "表格关系",
      stat_check: "统计核验",
      text_span: "文本片段",
      metadata: "元数据",
      generic: "取证证据",
    },
  },
  dropOverlay: {
    titleAutoScreen: "松开即可立即开始离线排查",
    titleAttachOnly: "松开即可将文件附加到底部输入框",
    filesReadySuffix: "个文件已就绪（.pdf / .xlsx / .xls / .csv）",
    autoScreenPrefix: "拖入自动排查：",
    on: "开",
    off: "关",
  },
  verdict: {
    flagged: "高危标记",
    suspect: "存疑待核",
    clean: "未见异常",
  },
  severity: {
    high: "高",
    medium: "中",
    low: "低",
    info: "提示",
  },
  imageInspector: {
    inspectionModeAria: "图像比对模式",
    modeSideBySide: "并排同步对比",
    modeBlinkDiff: "闪烁对比",
    modeAbsDiff: "像素差值 |A-B|",
    modeOverlay: "匹配叠加",
    jumpToPageA: (pageLabel) => `跳转至图 A（${pageLabel}）`,
    jumpToPageB: (pageLabel) => `跳转至图 B（${pageLabel}）`,
    jumpToPage: (pageLabel) => `跳转至 ${pageLabel}`,
    jumpToPageTitle: (pageLabel) => `跳转至 ${pageLabel}`,
    algorithm: "算法",
    panelA: "图 A",
    panelB: "图 B",
    regionA: "区域 A",
    regionB: "区域 B",
    imgPrefix: (idx) => `图 #${idx}`,
    hamming: "汉明距离",
    matches: "匹配数",
    inliers: "内点数",
    ransac: "RANSAC",
    transform: "变换",
    analysis: "分析类型",
    source: "来源",
    flaggedRegions: "异常区域数",
    meanAbsDiff: "平均 |A−B|",
    identicalPixels: "一致像素 (Δ≤2)",
    psnr: "PSNR",
    psnrExact: "∞ dB（完全一致）",
    diffGrid: "差分网格",
    resampledB: "重采样 B",
    coords: "坐标",
    coordsTooltip: "切换像素坐标与 RGB 实时读数",
    boxes: "标注框",
    boxesTooltip: "切换异常区域标注框",
    regionsButton: (count) => `异常区域 (${count})`,
    enhance: "图像增强",
    enhanceTooltip: "切换亮度、对比度与灰度增强控制",
    resetView: "重置视图",
    resetViewTooltip: "重置缩放与平移位置",
    resetBoost: "重置增强",
    zoomIn: "放大",
    zoomOut: "缩小",
    gain: "增益",
    gainAria: "像素差值增益",
    brightness: "亮度",
    brightnessAria: "亮度调节",
    contrast: "对比度",
    contrastAria: "对比度调节",
    grayscale: "灰度",
    grayShort: "灰度",
    invert: "反色",
    invertAria: "反色显示",
    heatmap: "热力图",
    heatmapTint: "热力图着色",
    heatmapOpacityAria: "热力图叠加不透明度",
    blinkInterval: "切换间隔",
    blinkIntervalAria: "闪烁切换间隔（毫秒）",
    pauseBlink: "暂停闪烁",
    playBlink: "播放闪烁",
    frameA: "帧 A",
    frameB: "帧 B",
    alignB: "对齐图 B：",
    holdSpaceToFlip: "按住空格切换",
    orientationOriginal: "原始方向",
    flipHorizontalTooltip: "水平翻转图 B",
    flipVerticalTooltip: "垂直翻转图 B",
    rotate180Tooltip: "旋转图 B 180°",
    blinkComparatorShowing: (panelLabel) => `闪烁对比 — 当前显示 ${panelLabel}`,
    frameBadge: (frame, mode) =>
      `帧 ${frame}${mode === "space" ? "（空格）" : mode === "auto" ? " · 自动" : " · 手动"}`,
    absDiffLabel: (gain, grayscale, heatmap) =>
      `像素差值 |A − B| × ${gain}${grayscale ? "（灰度）" : ""}${heatmap ? "（热力图）" : ""}`,
    backendOverlayLabel: "后端特征匹配叠加图",
    calibratedFromTo: (original, finalSeverity) =>
      `严重度已由 ${original} 校准为 ${finalSeverity}`,
    calibrationConfirmed: (finalSeverity) => `校准确认严重度：${finalSeverity}`,
    hoverHintPair: (minZoom, maxZoom) =>
      `悬停画布同步查看像素坐标与 RGB 读数 · 滚轮缩放（${minZoom}×–${maxZoom}×）· 拖拽平移`,
    hoverHintSingle: (minZoom, maxZoom) =>
      `悬停图像查看像素坐标与 RGB 读数 · 滚轮缩放（${minZoom}×–${maxZoom}×）· 拖拽平移`,
    pixelLabel: "像素",
    lumaLabel: "亮度 Y",
    loadingArtifact: "正在加载受保护的 CAS 图像产物…",
    artifactUnavailableTitle: "图像产物不可用",
    artifactUnavailableHint:
      "该子图未附带提取的 CAS 光栅图像，请点击上方页码跳转按钮直接查看渲染后的 PDF 页面。",
    artifactLoadFailedTitle: "图像产物加载失败",
    artifactLoadFailedFallback: "加载图像产物失败",
    retry: "重试",
    missingPairTitle: "未附带提取的图像对产物",
    missingPairHint: (location) =>
      `该发现指向「${location}」，但未缓存 CAS 光栅图像。请点击上方页码跳转按钮直接核查原始 PDF 页面。`,
    missingPairLocationFallback: "该图像对",
    missingRegionTitle: "未附带提取的图像产物",
    missingRegionHint: (location, canJump) =>
      `上方取证指标对应「${location}」。${canJump ? "请点击“跳转至页面”按钮查看渲染后的 PDF 原页。" : ""}`,
    missingRegionLocationFallback: "该图像",
    nonVisualFallback: "该取证发现不包含图像取证视觉产物。",
    metricLabels: {
      ela_global_std: "ELA 全局标准差",
      ela_max_local_std: "ELA 最大局部标准差",
      ghost_strength: "JPEG 重影强度",
      anomalous_block_count: "异常区块数",
      risk_score: "风险评分",
      threshold: "阈值",
    },
  },
  pdfViewer: {
    prevPage: "上一页",
    nextPage: "下一页",
    pageLabel: "页码",
    pageInputAria: "输入跳转页码",
    ofTotal: (count) => `共 ${count} 页`,
    ofUnknown: "共 — 页",
    go: "跳转",
    dpiLabel: "DPI",
    dpiAria: "渲染 DPI 分辨率",
    zoomOut: "缩小",
    zoomIn: "放大",
    fit: "适应",
    resetZoomTooltip: "重置缩放至 100%",
    noDocumentTitle: "尚未加载文档",
    noDocumentHint:
      "请先选择 PDF 并运行排查 — 渲染后的论文页面将按需逐页展示于此。",
    renderErrorTitle: (pageNum) => `无法渲染第 ${pageNum} 页`,
    renderErrorFallback: "渲染该页面失败。",
    retryRender: "重新渲染",
    renderingPage: (pageNum, dpi) => `正在以 ${dpi} DPI 渲染第 ${pageNum} 页…`,
    reRendering: "正在重新渲染…",
    renderedPageAlt: (pageNum, dpi) => `以 ${dpi} DPI 渲染的第 ${pageNum} 页 PDF`,
    renderingFooter: (pageNum, dpi) => `正在渲染第 ${pageNum} 页 @ ${dpi} DPI…`,
    noPageRendered: "尚未渲染页面",
    highlightedRegionsAria: (count) => `${count} 处高亮异常区域`,
    regionFallback: (index) => `区域 ${index}`,
    noHighlightsEmpty: "当前页无异常标注框",
  },
  tableViewer: {
    heading: "原始数据表",
    tableCountSummary: (count, filename) => `共 ${count} 张表 · ${filename}`,
    tableLabel: "表格",
    selectTablePlaceholder: "选择数据表…",
    optionDimensions: (rows, cols) => `${rows} 行 × ${cols} 列`,
    showingRows: (start, end, total) => `显示第 ${start}–${end} 行，共 ${total} 行`,
    showingRowsEmpty: "显示第 0–0 行，共 0 行",
    rowsPerPage: (size) => `每页 ${size} 行`,
    prev: "上一页",
    next: "下一页",
    prevRowsAria: "上一页数据行",
    nextRowsAria: "下一页数据行",
    relationBannerAria: "表格关系取证证据",
    checkLabel: "检验类型",
    leftColumn: "左列",
    rightColumn: "右列",
    leftBadge: "左列",
    rightBadge: "右列",
    bothBadge: "左 + 右列",
    leftLegend: "左列（涉事列）",
    rightLegend: "右列（比对列）",
    offsetLabel: "偏移量",
    ratioLabel: "比例",
    matchFractionLabel: "匹配率",
    pValueLabel: "p 值",
    qBhLabel: "BH q 值",
    patternLabel: "模式",
    sampleSizeLabel: "样本量",
    jumpToLeftTable: (title) => `跳转至左表（${title}）`,
    jumpToRightTable: (title) => `跳转至右表（${title}）`,
    implicatedLeftColumnTitle: (col) =>
      col ? `涉事左列（${col}）` : "涉事左列",
    comparedRightColumnTitle: (col) =>
      col ? `比对右列（${col}）` : "比对右列",
    bothImplicatedColumnsTitle: "同时涉及左列与右列",
    noDocumentTitle: "尚未加载文档",
    noDocumentHint:
      "请先选择 PDF 并运行排查 — 提取的原始数据表与 PDF 表格将分页展示于此。",
    noTablesTitle: "未提取到表格",
    noTablesHint: (filename) =>
      `该论文${filename ? `（${filename}）` : ""}未提取到任何表格数据，PDF 与配套原始数据中暂无表格关系可供核查。`,
    loadErrorTitle: (title) => `无法加载${title ? `「${title}」` : "该表格"}`,
    loadErrorFallback: "加载表格数据切片失败。",
    retry: "重试",
    loadingTable: (title) => `正在加载${title ? `「${title}」` : "表格"}…`,
    loadingInline: "加载中…",
    emptyRowsTitle: "该表格无数据行",
    emptyRowsDetail: (title, colCount) => `${title} 报告为 0 行 × ${colCount} 列。`,
    noTableSelected: "未选择任何表格。",
    jumpToPage: (pageLabel) => `跳转至 ${pageLabel}`,
    captionAnchorBadge: "表注锚定",
  },
  coverage: {
    partialWithheld: "部分覆盖 · 暂不放行",
    insufficientWithheld: "证据不足 · 暂不放行",
    sufficient: "证据覆盖充分",
    withheldNoticeTitle: "暂不放行：证据覆盖尚不充分",
    withheldNoticeDesc:
      "本次离线排查未检出异常，但部分证据模态缺失、未能提取或发生截断，系统暂不签发“无异常放行”结论。请核查下方未覆盖原因，或补充原始数据与按需核查。",
    abstentionReasonsLabel: "暂不放行原因",
    unverifiableReasonsLabel: "未核查 / 受限范围",
    checkedModalitiesLabel: "已覆盖模态",
    missingModalitiesLabel: "未覆盖模态",
    countsSummary: (cov) => {
      const failPart =
        cov.detectors_failed > 0 ? ` / ${cov.detectors_failed} 失败` : "";
      return `${cov.page_count} 页 · ${cov.text_char_count.toLocaleString()} 字符 · ${cov.extracted_image_count} 图 · ${cov.pdf_table_count} 张 PDF 表 · ${cov.companion_table_count} 张原始数据表 · 检测器 ${cov.detectors_executed} 完成 / ${cov.detectors_skipped} 跳过${failPart}`;
    },
  },
  enrichment: {
    panelTitle: "按需深度核查",
    panelSubtitle: "在离线初筛基础上按需触发 VLM 视觉裁决、跨论文复图查重与撤稿引用核查。",
    vlmTitle: "VLM 视觉裁决",
    vlmDescription:
      "将中危图像候选拼接为蒙太奇交由视觉大模型复核，区分真实实验复图/拼接与良性示意图、色条或图例。",
    vlmRun: "运行 VLM 裁决",
    vlmRunning: "正在执行 VLM 视觉裁决…",
    vlmOfflineNotice:
      "未配置视觉模型 API 密钥（离线模式），已生成候选蒙太奇预览供人工检视，未修改原排查结论。",
    vlmEmpty: "当前案例无待裁决的中危图像候选。",
    vlmError: (reason) => `VLM 视觉裁决失败：${reason}`,
    vlmModelLabel: "视觉模型",
    vlmCandidatesPrepared: (count) => `已准备 ${count} 个候选蒙太奇`,
    vlmPromotedLabel: "升级高危",
    vlmDemotedLabel: "降级提示",
    vlmVerdictChange: (prior, next) => `结论变更：${prior} → ${next}`,
    vlmScoreChange: (prior, next) => `风险分：${prior} → ${next}`,
    vlmMontageCaption: (findingId) => `候选图像蒙太奇预览 · ${findingId}`,
    vlmConfidenceLabel: "置信度",
    vlmActionLabel: "裁决动作",
    vlmClassificationLabel: "视觉分类",
    vlmRationaleLabel: "裁决依据",
    crossPaperTitle: "跨论文复图查重",
    crossPaperDescription:
      "基于本地 64 位 DCT pHash 索引检索当前论文与其他已入库论文之间的高度相似图像。",
    crossPaperRun: "运行复图查重",
    crossPaperRunning: "正在比对跨论文图像库…",
    crossPaperEmpty: "在当前本地索引库中未发现跨论文重复图像。",
    crossPaperError: (reason) => `跨论文复图查重失败：${reason}`,
    crossPaperSummary: (queryImages, newlyIndexed, matches) =>
      `比对 ${queryImages} 张图 · 新入库 ${newlyIndexed} 张 · 命中 ${matches} 处跨论文匹配`,
    crossPaperHammingLabel: "汉明距离",
    crossPaperQueryImage: (pageNum, imageIndex) =>
      `本文第 ${pageNum} 页 / 图 #${imageIndex}`,
    crossPaperMatchedSource: (source, pageNum, imageIndex) =>
      `匹配「${source}」第 ${pageNum} 页 / 图 #${imageIndex}`,
    citationTitle: "撤稿引用核查",
    citationDescription:
      "提取论文引用的 DOI，对照本地 Retraction Watch 索引（及可选的 Crossref 在线接口）排查已撤稿参考文献。",
    citationRun: "运行引用核查",
    citationRunning: "正在核查引用撤稿状态…",
    citationAllowNetwork: "允许 Crossref 联网核查",
    citationAllowNetworkHint:
      "勾选后将对本地未命中的 DOI 发起 Crossref 在线撤稿查询（默认纯离线）。",
    citationOfflineBadge: "仅本地索引",
    citationEmpty: "未在已核查的引用 DOI 中发现撤稿记录。",
    citationNoDois: "未在文档正文中提取到可核查的引用 DOI。",
    citationError: (reason) => `撤稿引用核查失败：${reason}`,
    citationDoisFound: "发现引用 DOI",
    citationDoisChecked: "已核查 DOI",
    citationRetractedCount: "命中撤稿",
    citationSourcesLabel: "数据来源",
    citationNoticeDoiLabel: "撤稿声明 DOI",
    citationRetractionDateLabel: "撤稿日期",
    citationReasonLabel: "撤稿原因",
    jumpToPageNum: (pageNum) => `跳转至第 ${pageNum} 页`,
  },
  statInspector: {
    locationLabel: "位置",
    jumpToPage: (pageLabel) => `跳转至 ${pageLabel}`,
    jumpToPageGeneric: "跳转至所在页",
    calibratedFromTo: (original, finalSeverity) =>
      `严重度已由 ${original} 校准为 ${finalSeverity}`,
    confirmedSeverity: (severity) => `已确认严重度：${severity}`,
    verifyInAgent: "在助手中复算验证",
    reportedLabel: "报告值",
    recomputedLabel: "复算值",
    discrepancyLabel: "差异 |Δ|",
    significanceReversalTitle: "显著性反转警告（α = 0.05 判定错误）",
    decisionErrorBadge: "判定错误",
    reversalClaimedSig: (reported, recomputed) =>
      `论文报告结果具有统计显著性（p = ${reported} < 0.05），但独立复算结果为不显著（p = ${recomputed} ≥ 0.05）。`,
    reversalClaimedNonSig: (reported, recomputed) =>
      `论文报告结果为不显著（p = ${reported} ≥ 0.05），但独立复算结果具有统计显著性（p = ${recomputed} < 0.05）。`,
    reversalGeneric: (reported, recomputed) =>
      `报告统计量（${reported}）与复算值（${recomputed}）跨越了 α = 0.05 显著性阈值。`,
    significantTag: "p < 0.05（显著）",
    nonSignificantTag: "p ≥ 0.05（不显著）",
    alphaThresholdLabel: "α = 0.05 显著性阈值",
    reportedMarkerTooltip: (val) => `报告值：${val}`,
    recomputedMarkerTooltip: (val) => `复算值：${val}`,
    reportedLegend: (val) => `报告值 (${val})`,
    recomputedLegend: (val) => `复算值 (${val})`,
    metricHeader: "指标",
    valueHeader: "数值",
    testTypeLabel: "检验类型",
    testStatisticLabel: "检验统计量",
    dfLabel: "自由度",
    sampleSizeLabel: "样本量",
    sampleSizeShort: "样本量 (N)",
    reportedVsRecomputedLabel: "报告值 → 复算值",
    discrepancySignedLabel: "差异（有符号 / |Δ|）",
    verbatimReportedText: "原文统计表述",
    copy: "复制",
    copied: "已复制",
    noVerbatimExcerpt: "未记录原文统计摘录。",
    summaryPrefix: "摘要：",
    textForensicsKind: "文本取证",
    matchedSpanLabel: "命中片段",
    contextLabel: "上下文",
    occurrencesLabel: (count) => `出现 ${count} 次`,
    noTextContext: "未捕获文本上下文。",
    metadataKind: "PDF 元数据",
    suspiciousEditorBadge: "可疑编辑软件",
    suspiciousEditorTitle: "检测到可疑编辑/制图软件痕迹",
    metadataAnomalyTitle: "检测到 PDF 元数据溯源异常",
    pdfMetadataLabel: "PDF 元数据",
    provenanceFieldHeader: "溯源字段",
    recordedValueHeader: "记录值",
    sourceFileLabel: "源文件",
    metadataFieldLabel: "元数据字段",
    valueLabel: "数值",
    detectorLabel: "检测器",
    evidenceSummaryLabel: "证据摘要",
    structuredEvidenceKind: "结构化证据",
    evidenceAttributesHeading: (count) => `证据属性（${count}）`,
    attributeHeader: "属性",
    noStructuredAttributes: "该发现未记录结构化证据属性。",
    noAdditionalSummary: "暂无更多证据摘要。",
    boolTrue: "是",
    boolFalse: "否",
  },
  banners: {
    dismissNotification: "关闭通知",
    unknownError: "未知错误",
    unavailable: "暂不可用",
    connectionLost: "连接已断开",
    hostBridgeError: "宿主桥接异常",
    unreachable: "无法访问",
    requestRejected: "请求被拒绝",
    unableToOpenDialog: "无法打开文件对话框",
    noErrorDetails: "未记录错误详情。",
    overviewFailed: (reason) => `已加载排查发现，但文档概览获取失败：${reason}`,
    loadResultFailed: (jobId, reason) => `加载任务 ${jobId} 的排查结果失败：${reason}`,
    jobFailed: (jobId) => `排查任务 ${jobId} 执行失败。`,
    jobCancelled: (jobId) => `排查任务 ${jobId} 已取消。`,
    jobStreamError: (jobId, reason) => `任务 ${jobId} 事件流异常：${reason}`,
    restartingSidecar: "正在重启本地 ManuSift 后端服务…",
    reconnectingBackend: "正在重新连接 ManuSift 后端服务…",
    backendResolveError: (reason) => `无法解析后端连接信息：${reason}`,
    backendHealthTimeout: (baseUrl, reason) =>
      `后端 ${baseUrl} 未响应 /health 健康检查（${reason}）。`,
    submitJobFailed: (reason) => `提交排查任务失败：${reason}`,
    cancelJobConfirmed: (jobId, cancelMs) =>
      `已取消任务 ${jobId}（${Math.round(cancelMs)} ms）。`,
    cancelJobRequested: (jobId) => `已请求取消任务 ${jobId}。`,
    cancelJobFailed: (reason) => `取消请求失败：${reason}`,
    unsupportedFileDropped:
      "不支持的文件类型。请拖入 .pdf 论文文件，和/或 .xlsx、.xls、.csv 原始数据文件。",
    attachedSourceDataNeedPdf: (count) =>
      `已附加 ${count} 个原始数据文件。请拖入或选择论文 PDF 以开始排查。`,
    dropStagedWhileRunning:
      "当前已有排查任务在运行，拖入的文件已暂存至底部输入框，待当前任务完成后可启动。",
    dropWaitingBackend: "已附加拖入的文件，正在等待本地后端完成连接。",
    dropAttachedAutoOff:
      "已附加拖入的文件。设置中已关闭“拖入后自动排查”，准备好后请点击“开始排查”。",
    browserModeNoNativeDialog:
      "浏览器模式无法打开系统原生文件路径选择框，请直接在底部“路径”输入框中粘贴本地 PDF 路径。",
    pdfPickerFailed: (reason) => `PDF 文件选择失败：${reason}`,
    companionPickerFailed: (reason) => `原始数据文件选择失败：${reason}`,
    cancelBeforeNewScreening:
      "当前有排查任务正在运行，请先取消后再新建排查，或直接拖入文件暂存下一次排查。",
    attachedRunningJobStream: (jobId) => `已连接到运行中任务 ${jobId} 的实时进度流。`,
    historicalJobFailed: (jobId, filename, detail) =>
      `任务 ${jobId}（${filename}）执行失败：${detail}`,
    historicalJobCancelled: (jobId, filename) =>
      `任务 ${jobId}（${filename}）已取消，暂无排查结果。`,
    agentQueryCancelled: "已取消本次取证调查查询。",
    agentStreamError: (reason) => `取证调查流式响应异常：${reason}`,
    findingNotInCurrentResult: (findingId) =>
      `发现 ${findingId} 不在当前排查结果中（可能来自定向探针）。`,
    siPageOutsideMainPdf: (pageLabel) =>
      `该证据指向补充材料（${pageLabel}），超出主论文 PDF 页码范围。`,
    probeFailed: (detector, reason) => `定向探针「${detector}」运行失败：${reason}`,
    missingPdfPath: "请先选择或输入待排查的论文 PDF 路径。",
    backendNotReady: "本地取证后端尚未就绪，请稍候重试。",
    verifyStatPrompt: (summary) => `请使用只读统计复算工具核验该统计异常：${summary}`,
  },
};

const EN_COPY: UiCopy = {
  documentTitle: "ManuSift — Forensic Paper Integrity Workbench",
  titleBar: {
    brand: "ManuSift",
    toggleCasesAria: "Toggle cases sidebar",
    hideCases: "Hide cases sidebar",
    showCases: "Show cases sidebar",
    screeningBadge: "Screening…",
    connecting: "Connecting…",
    readyPrefix: "Ready",
    offline: "Offline",
    settingsAria: "Workbench settings",
    settingsTooltip: "Workbench settings",
    evidenceButton: "Evidence",
    toggleEvidenceAria: "Toggle evidence drawer",
    hideEvidence: "Hide evidence drawer",
    showEvidence: "Show evidence drawer",
    minimizeWindow: "Minimize window",
    maximizeWindow: "Maximize window",
    restoreWindow: "Restore window",
    closeWindow: "Close window",
    minimizeTitle: "Minimize",
    maximizeTitle: "Maximize",
    restoreTitle: "Restore",
    closeTitle: "Close",
  },
  settings: {
    title: "Workbench Settings",
    ariaLabel: "Workbench settings",
    languageLabel: "Interface language",
    languageDescription:
      "Switch UI copy, detector names, and action-tree summaries.",
    languageZh: "中文",
    languageEn: "English",
    autoScreenLabel: "Auto-screen on file drop",
    autoScreenDescription:
      "Drag a PDF or Source Data onto the window to start offline screening immediately.",
    defaultTierLabel: "Default screening tier",
    tierFast: "Fast",
    tierFull: "Full",
    defaultLlmLabel: "Default LLM narrative",
    defaultLlmDescription:
      "Offline mode displays tool-call traces only; LLM mode requires an API key.",
  },
  sidecar: {
    title: "Backend Sidecar",
    ariaLabel: "Sidecar backend status",
    mode: "Mode",
    modeTauri: "Tauri Sidecar",
    modeBrowser: "Browser",
    pid: "PID",
    bootMs: "Boot time",
    activeWorkers: "Active workers",
    heavyModules: "Heavy modules",
    lazyZero: "0 (lazy)",
    detectors: "Detectors",
    baseUrl: "Base URL",
    casRoot: "CAS root",
    restartBackend: "Restart backend",
    reconnect: "Reconnect",
  },
  rail: {
    ariaLabel: "Cases and triage",
    newScreening: "New Screening",
    casesHeading: "Cases",
    recentCasesAria: "Recent screening cases",
    refreshCases: "Refresh cases",
    loadingCases: "Loading cases…",
    noCasesTitle: "No cases yet",
    noCasesHint: "Start a screening or drop a PDF",
    triageHeading: "Triage Issues",
    triageAria: "Active case triage issues",
    cached: "cached",
    filterSeverityAria: "Filter issues by severity",
    filterKindAria: "Filter by evidence kind",
    allEvidenceKinds: "All evidence kinds",
    resetFilters: "Reset",
    detectorErrorsTitle: "Detector errors",
    noIssuesTitle: "No anomalies flagged",
    noIssuesHint: "No integrity issues were flagged in this screening run.",
    noMatchingIssues: "No issues match current filters",
    askAboutIssue: "Ask about issue",
    statusRunning: "RUNNING",
    statusQueued: "QUEUED",
    statusFailed: "FAILED",
    statusCancelled: "CANCELLED",
    issuesUnit: "issues",
    findingsUnit: "findings",
    riskScoreAria: "Severity-weighted risk score",
  },
  stream: {
    ariaLabel: "Forensic investigation stream",
    welcomeTitle: "Screen a manuscript for forensic integrity",
    welcomeSubtitle:
      "Drag & drop a PDF (and optional .xlsx/.csv Source Data) anywhere into this window, or browse below.",
    choosePdf: "Choose PDF…",
    autoDropOn: "Auto-screen on drop: ON",
    autoDropOff: "Auto-screen on drop: OFF (configure in Settings)",
    capabilityImage: "Image Duplication & Blot Forensics",
    capabilityStat: "Statistical Consistency (GRIM / p-value)",
    capabilityTable: "Source Data Table & Formula Audits",
    screeningRunningBadge: "Running",
    screeningTitle: "Screening manuscript…",
    startingPipeline: "Starting forensic pipeline…",
    cancel: "Cancel",
    loadingResults: "Loading screening results…",
    parseLabel: "parse",
    totalLabel: "total",
    cacheHit: "cache hit",
    statPages: "pages",
    statFigures: "figures",
    statTables: "tables",
    statIssues: "issues",
    statFindings: "findings",
    detectorWarnings: "detector warnings",
    prioritizedIssues: "Prioritized Issues",
    noIssuesSummary: "No integrity issues were flagged in this screening run.",
    showTop5: "Show top 5 issues",
    showAllPrefix: "Show all",
    quickPrompts: [
      "Summarize high-risk issues",
      "Check statistical inconsistencies",
      "Inspect image duplications",
    ],
    scopedPrefix: "Scoped",
    evidenceLabel: "Evidence",
    llmModeFooter: "LLM narrative",
    offlineModeFooter: "Offline deterministic · read-only tools",
    stop: "Stop",
    turnFailed: "This investigation turn failed.",
    turnCancelled: "Turn cancelled by operator.",
    investigatingFallback: "Investigating forensic evidence…",
  },
  tree: {
    reasoningLabel: "Reasoning",
    reasoningStreaming: "Reasoning…",
    screeningPipelineTitle: "Forensic Screening Pipeline",
    agentTimelineTitle: "Investigation Trace",
    argumentsLabel: "Arguments",
    expandAll: "Expand details",
    collapseAll: "Collapse details",
    showSkipped: "Show skipped",
    hideSkipped: "Hide skipped",
    statusRunning: "Running",
    statusDone: "Done",
    statusSkipped: "Skipped",
    statusFailed: "Failed",
    statusError: "Error",
    findingsBadge: "findings",
    noFindingsBadge: "clean",
    tierFast: "fast",
    tierHeavy: "heavy",
    inspectFindingTitle: "Open finding in Evidence Drawer",
    roundLabel: "Round",
  },
  composer: {
    browsePdf: "Browse PDF",
    browsePdfTitle: "Choose a manuscript PDF",
    clearPdfAria: "Clear PDF path",
    pathToggle: "Path",
    pathToggleTitle: "Paste a local PDF path (browser mode)",
    pathPlaceholder: "Paste local PDF path, e.g. D:\\papers\\manuscript.pdf",
    sourceData: "Source Data",
    sourceDataTitle: "Attach companion Source Data (.xlsx, .csv, etc.)",
    sourceDataPathLabel: "Source Data path:",
    add: "Add",
    done: "Done",
    scopedPrefix: "Scoped:",
    clearScopeAria: "Clear scoped issue",
    placeholderActive:
      "Ask a grounded forensic question about this manuscript… (Enter to send)",
    placeholderScoped:
      "Ask a grounded forensic question about this scoped issue… (Enter to send)",
    placeholderIdle:
      "Attach or drop a PDF to screen, or select a case to ask grounded forensic questions…",
    tierAria: "Screening tier",
    tierFast: "Fast",
    tierFull: "Full",
    tierFastTitle: "Fast tier: quick forensic detectors",
    tierFullTitle: "Full tier: complete forensic suite",
    screen: "Screen",
    cancel: "Cancel",
    probeButton: "Probe (0 Re-parse)",
    probeTitle: "Targeted Probe (0 Re-parse)",
    probeDescription:
      "Run one detector directly against the cached parse without re-parsing the PDF.",
    probeSelectPlaceholder: "Select detector",
    probeRun: "Run Probe",
    probeRunning: "Probing…",
    probeZeroReparse: "0 re-parses",
    probeCacheHit: "cache hit",
    probeNoCacheHit: "no cache hit",
    probeNoFindings: "No findings reported by",
    modeLlm: "LLM",
    modeOffline: "Offline",
    modeLlmTitle:
      "LLM mode (requires API key): streams thinking trace when present + tool traces + LLM narrative. Click to switch to Offline.",
    modeOfflineTitle:
      "Offline deterministic mode (no API key): shows read-only tool call traces only, never a thinking trace. Click to switch to LLM (requires API key).",
    send: "Send",
    stop: "Stop",
  },
  drawer: {
    ariaLabel: "Evidence Drawer",
    tabsAria: "Evidence views",
    resizeAria: "Resize evidence drawer",
    tabEvidence: "Evidence Inspector",
    tabPdf: "PDF Pages",
    tabTables: "Source Data Tables",
    initializingTitle: "Initializing ManuSift Workbench…",
    initializingSubtitle: "Connecting to the local forensic sidecar.",
    loadingTitle: "Loading screening evidence…",
    loadingSubtitle: "Fetching calibrated findings and document overview.",
    connectingBackend: "Connecting to backend…",
    screenedDocumentFallback: "Screened Document",
    metricPages: "Pages",
    metricImages: "Images",
    metricTables: "Tables",
    metricFindings: "Findings",
    hasFindingsHint:
      "Select any triage issue or finding chip from the left rail or investigation stream to inspect pixel-diff canvases, statistical checks, or tabular relations.",
    cleanHint:
      "No forensic anomalies were flagged. You can inspect rendered PDF pages, browse extracted Source Data tables, or run a targeted 0-reparse detector probe from the composer.",
    browsePdfPages: "Browse PDF Pages",
    sourceDataTables: "Source Data Tables",
    emptyTitle: "Evidence Inspector",
    emptySubtitle:
      "Docked forensic viewers stay synchronized with your active case and investigation stream.",
    cardImageTitle: "Image Forensics",
    cardImageDesc:
      "Side-by-side crops, pixel-diff heatmaps, and panel duplication overlays.",
    cardStatTitle: "Statistical & Text Checks",
    cardStatDesc:
      "GRIM / p-value recomputations, tortured phrases, and PDF metadata audits.",
    cardTableTitle: "PDF Pages & Source Data Tables",
    cardTableDesc:
      "Page-level bounding boxes and extracted spreadsheet / table inspection.",
    modality: {
      image_pair: "Image Pair",
      image_region: "Image Region",
      table_relation: "Table Relation",
      stat_check: "Stat Check",
      text_span: "Text Span",
      metadata: "Metadata",
      generic: "Evidence",
    },
  },
  dropOverlay: {
    titleAutoScreen: "Drop to start offline screening immediately",
    titleAttachOnly: "Drop to attach files to composer",
    filesReadySuffix: "files ready (.pdf / .xlsx / .xls / .csv)",
    autoScreenPrefix: "Auto-screen on drop:",
    on: "ON",
    off: "OFF",
  },
  verdict: {
    flagged: "FLAGGED",
    suspect: "SUSPECT",
    clean: "CLEAN",
  },
  severity: {
    high: "HIGH",
    medium: "MEDIUM",
    low: "LOW",
    info: "INFO",
  },
  imageInspector: {
    inspectionModeAria: "Inspection mode",
    modeSideBySide: "Side-by-Side Sync",
    modeBlinkDiff: "Blink-Diff",
    modeAbsDiff: "Pixel |A-B| Diff",
    modeOverlay: "Match Overlay",
    jumpToPageA: (pageLabel) => `Jump to Page A (${pageLabel})`,
    jumpToPageB: (pageLabel) => `Jump to Page B (${pageLabel})`,
    jumpToPage: (pageLabel) => `Jump to ${pageLabel}`,
    jumpToPageTitle: (pageLabel) => `Jump to ${pageLabel}`,
    algorithm: "Algorithm",
    panelA: "Panel A",
    panelB: "Panel B",
    regionA: "Region A",
    regionB: "Region B",
    imgPrefix: (idx) => `Img #${idx}`,
    hamming: "Hamming",
    matches: "Matches",
    inliers: "Inliers",
    ransac: "RANSAC",
    transform: "Transform",
    analysis: "Analysis",
    source: "Source",
    flaggedRegions: "Flagged Regions",
    meanAbsDiff: "Mean |A−B|",
    identicalPixels: "Identical Pixels (Δ≤2)",
    psnr: "PSNR",
    psnrExact: "∞ dB (exact)",
    diffGrid: "Diff Grid",
    resampledB: "Resampled B",
    coords: "Coords",
    coordsTooltip: "Toggle pixel coordinate & RGB readout",
    boxes: "Boxes",
    boxesTooltip: "Toggle bounding boxes",
    regionsButton: (count) => `Regions (${count})`,
    enhance: "Enhance",
    enhanceTooltip: "Toggle contrast, brightness, and grayscale boost",
    resetView: "Reset View",
    resetViewTooltip: "Reset zoom and pan",
    resetBoost: "Reset Boost",
    zoomIn: "Zoom in",
    zoomOut: "Zoom out",
    gain: "Gain",
    gainAria: "Pixel difference gain",
    brightness: "Brightness",
    brightnessAria: "Brightness boost",
    contrast: "Contrast",
    contrastAria: "Contrast boost",
    grayscale: "Grayscale",
    grayShort: "Gray",
    invert: "Invert",
    invertAria: "Invert colors",
    heatmap: "Heatmap",
    heatmapTint: "Heatmap Tint",
    heatmapOpacityAria: "Heatmap overlay opacity",
    blinkInterval: "Blink interval",
    blinkIntervalAria: "Blink interval in milliseconds",
    pauseBlink: "Pause Blink",
    playBlink: "Play Blink",
    frameA: "Frame A",
    frameB: "Frame B",
    alignB: "Align B:",
    holdSpaceToFlip: "Hold Space to flip",
    orientationOriginal: "Original orientation",
    flipHorizontalTooltip: "Flip Panel B horizontally",
    flipVerticalTooltip: "Flip Panel B vertically",
    rotate180Tooltip: "Rotate Panel B 180°",
    blinkComparatorShowing: (panelLabel) => `Blink Comparator — Showing ${panelLabel}`,
    frameBadge: (frame, mode) =>
      `FRAME ${frame}${mode === "space" ? " (SPACE)" : mode === "auto" ? " · AUTO" : " · MANUAL"}`,
    absDiffLabel: (gain, grayscale, heatmap) =>
      `Pixel Abs-Diff |A − B| × ${gain}${grayscale ? " (Grayscale)" : ""}${heatmap ? " (Heatmap)" : ""}`,
    backendOverlayLabel: "Backend Match Overlay Artifact",
    calibratedFromTo: (original, finalSeverity) =>
      `Calibrated from ${original} to ${finalSeverity}`,
    calibrationConfirmed: (finalSeverity) => `Calibration confirmed ${finalSeverity}`,
    hoverHintPair: (minZoom, maxZoom) =>
      `Hover over canvas for synced pixel coordinates & RGB readout · Scroll to zoom (${minZoom}×–${maxZoom}×) · Drag to pan`,
    hoverHintSingle: (minZoom, maxZoom) =>
      `Hover over image for pixel coordinates & RGB · Scroll to zoom (${minZoom}×–${maxZoom}×) · Drag to pan`,
    pixelLabel: "Pixel",
    lumaLabel: "Luma",
    loadingArtifact: "Loading authenticated CAS artifact…",
    artifactUnavailableTitle: "Artifact image unavailable",
    artifactUnavailableHint:
      "No extracted CAS raster was attached for this panel. Use the page jump control to inspect the rendered PDF page directly.",
    artifactLoadFailedTitle: "Failed to load image artifact",
    artifactLoadFailedFallback: "Failed to load artifact",
    retry: "Retry",
    missingPairTitle: "Extracted image pair artifacts not attached",
    missingPairHint: (location) =>
      `This finding references ${location} without cached CAS raster blobs. Use the page jump buttons above to inspect the source PDF pages directly.`,
    missingPairLocationFallback: "image pair",
    missingRegionTitle: "Extracted figure artifact not attached",
    missingRegionHint: (location, canJump) =>
      `Forensic metrics above were computed for ${location}.${canJump ? " Use Jump to Page to inspect the rendered PDF page." : ""}`,
    missingRegionLocationFallback: "this figure",
    nonVisualFallback: "This finding does not carry visual image-forensics artifacts.",
    metricLabels: {
      ela_global_std: "ELA Global Std",
      ela_max_local_std: "ELA Max Local Std",
      ghost_strength: "JPEG Ghost Strength",
      anomalous_block_count: "Anomalous Blocks",
      risk_score: "Risk Score",
      threshold: "Threshold",
    },
  },
  pdfViewer: {
    prevPage: "Previous page",
    nextPage: "Next page",
    pageLabel: "Page",
    pageInputAria: "Jump to page",
    ofTotal: (count) => `of ${count}`,
    ofUnknown: "of —",
    go: "Go",
    dpiLabel: "DPI",
    dpiAria: "Render DPI",
    zoomOut: "Zoom out",
    zoomIn: "Zoom in",
    fit: "Fit",
    resetZoomTooltip: "Reset zoom to 100%",
    noDocumentTitle: "No document loaded",
    noDocumentHint:
      "Select a PDF and run screening first — rendered pages will appear here on demand, page by page.",
    renderErrorTitle: (pageNum) => `Couldn’t render page ${pageNum}`,
    renderErrorFallback: "Failed to render this page.",
    retryRender: "Retry render",
    renderingPage: (pageNum, dpi) => `Rendering page ${pageNum} at ${dpi} DPI…`,
    reRendering: "Re-rendering…",
    renderedPageAlt: (pageNum, dpi) => `PDF page ${pageNum} rendered at ${dpi} DPI`,
    renderingFooter: (pageNum, dpi) => `rendering page ${pageNum} @ ${dpi} DPI…`,
    noPageRendered: "No page rendered",
    highlightedRegionsAria: (count) =>
      `${count} highlighted ${count === 1 ? "region" : "regions"}`,
    regionFallback: (index) => `region ${index}`,
    noHighlightsEmpty: "No highlighted regions on this page",
  },
  tableViewer: {
    heading: "Source Data Tables",
    tableCountSummary: (count, filename) =>
      `${count} ${count === 1 ? "table" : "tables"} · ${filename}`,
    tableLabel: "Table",
    selectTablePlaceholder: "Select a table…",
    optionDimensions: (rows, cols) => `${rows} rows × ${cols} cols`,
    showingRows: (start, end, total) => `Showing rows ${start}–${end} of ${total}`,
    showingRowsEmpty: "Showing rows 0–0 of 0",
    rowsPerPage: (size) => `${size} per page`,
    prev: "Prev",
    next: "Next",
    prevRowsAria: "Previous rows",
    nextRowsAria: "Next rows",
    relationBannerAria: "Table relation evidence",
    checkLabel: "Check",
    leftColumn: "Left Column",
    rightColumn: "Right Column",
    leftBadge: "Left",
    rightBadge: "Right",
    bothBadge: "Left + Right",
    leftLegend: "left column",
    rightLegend: "right column",
    offsetLabel: "Offset",
    ratioLabel: "Ratio",
    matchFractionLabel: "Match",
    pValueLabel: "p-value",
    qBhLabel: "q_bh",
    patternLabel: "Pattern",
    sampleSizeLabel: "Sample Size",
    jumpToLeftTable: (title) => `Jump to left table (${title})`,
    jumpToRightTable: (title) => `Jump to right table (${title})`,
    implicatedLeftColumnTitle: (col) =>
      col ? `Implicated left column (${col})` : "Left (implicated) column",
    comparedRightColumnTitle: (col) =>
      col ? `Compared right column (${col})` : "Right (compared) column",
    bothImplicatedColumnsTitle: "Both implicated columns",
    noDocumentTitle: "No document loaded",
    noDocumentHint:
      "Select a PDF and run screening first — extracted source-data tables will appear here, page by page.",
    noTablesTitle: "No tables found",
    noTablesHint: (filename) =>
      `This paper has no extracted tables${filename ? ` (${filename})` : ""}. Table-relation checks have nothing to inspect in the PDF or its companion source-data files.`,
    loadErrorTitle: (title) => `Couldn’t load ${title || "this table"}`,
    loadErrorFallback: "Failed to load this table slice.",
    retry: "Retry",
    loadingTable: (title) => `Loading ${title || "table"}…`,
    loadingInline: "Loading…",
    emptyRowsTitle: "This table has no rows",
    emptyRowsDetail: (title, colCount) =>
      `${title} reported 0 rows × ${colCount} columns.`,
    noTableSelected: "No table is selected.",
    jumpToPage: (pageLabel) => `Jump to ${pageLabel}`,
    captionAnchorBadge: "Caption anchor",
  },
  coverage: {
    partialWithheld: "Partial · Withheld",
    insufficientWithheld: "Insufficient · Withheld",
    sufficient: "Sufficient coverage",
    withheldNoticeTitle: "Clearance withheld: incomplete evidence coverage",
    withheldNoticeDesc:
      "No anomalies were flagged in this offline run, but clearance is withheld because key evidence modalities were missing, unextracted, or truncated. Review the gaps below or attach Source Data and run on-demand checks.",
    abstentionReasonsLabel: "Abstention reasons",
    unverifiableReasonsLabel: "Unverifiable / limited scope",
    checkedModalitiesLabel: "Checked modalities",
    missingModalitiesLabel: "Missing modalities",
    countsSummary: (cov) => {
      const failPart =
        cov.detectors_failed > 0 ? ` / ${cov.detectors_failed} failed` : "";
      return `${cov.page_count} ${cov.page_count === 1 ? "page" : "pages"} · ${cov.text_char_count.toLocaleString()} chars · ${cov.extracted_image_count} ${cov.extracted_image_count === 1 ? "image" : "images"} · ${cov.pdf_table_count} PDF ${cov.pdf_table_count === 1 ? "table" : "tables"} · ${cov.companion_table_count} source ${cov.companion_table_count === 1 ? "table" : "tables"} · detectors ${cov.detectors_executed} done / ${cov.detectors_skipped} skipped${failPart}`;
    },
  },
  enrichment: {
    panelTitle: "On-Demand Enrichment",
    panelSubtitle:
      "Run optional Stage-2 VLM visual adjudication, cross-paper figure reuse search, and retracted-citation checks on demand.",
    vlmTitle: "VLM Visual Verify",
    vlmDescription:
      "Send medium-tier image match montages to a Vision-Language Model to separate genuine experimental duplication/splicing from benign schematics, colorbars, or legends.",
    vlmRun: "Run VLM Verify",
    vlmRunning: "Running VLM visual verification…",
    vlmOfflineNotice:
      "No VLM API key is configured (offline mode). Candidate montages were prepared for manual inspection without changing the screening verdict.",
    vlmEmpty: "No medium-tier image candidates require VLM adjudication in this case.",
    vlmError: (reason) => `VLM visual verification failed: ${reason}`,
    vlmModelLabel: "Vision model",
    vlmCandidatesPrepared: (count) =>
      `${count} candidate ${count === 1 ? "montage" : "montages"} prepared`,
    vlmPromotedLabel: "Promoted",
    vlmDemotedLabel: "Demoted",
    vlmVerdictChange: (prior, next) => `Verdict: ${prior} → ${next}`,
    vlmScoreChange: (prior, next) => `Score: ${prior} → ${next}`,
    vlmMontageCaption: (findingId) => `Candidate montage preview · ${findingId}`,
    vlmConfidenceLabel: "Confidence",
    vlmActionLabel: "Action",
    vlmClassificationLabel: "Classification",
    vlmRationaleLabel: "Rationale",
    crossPaperTitle: "Cross-Paper Check",
    crossPaperDescription:
      "Query the local 64-bit DCT pHash SQLite index for near-identical figures reused across distinct screened papers.",
    crossPaperRun: "Run Cross-Paper Check",
    crossPaperRunning: "Searching cross-paper figure index…",
    crossPaperEmpty: "No cross-paper figure matches were found in the local index.",
    crossPaperError: (reason) => `Cross-paper check failed: ${reason}`,
    crossPaperSummary: (queryImages, newlyIndexed, matches) =>
      `${queryImages} ${queryImages === 1 ? "image" : "images"} queried · ${newlyIndexed} newly indexed · ${matches} cross-paper ${matches === 1 ? "match" : "matches"}`,
    crossPaperHammingLabel: "Hamming distance",
    crossPaperQueryImage: (pageNum, imageIndex) =>
      `Page ${pageNum} / Img #${imageIndex}`,
    crossPaperMatchedSource: (source, pageNum, imageIndex) =>
      `Matched "${source}" · Page ${pageNum} / Img #${imageIndex}`,
    citationTitle: "Citation Check",
    citationDescription:
      "Extract cited DOIs from cached text blocks and check them against the local Retraction Watch index plus optional Crossref lookup.",
    citationRun: "Run Citation Check",
    citationRunning: "Checking cited DOIs for retractions…",
    citationAllowNetwork: "Allow Crossref network lookup",
    citationAllowNetworkHint:
      "When enabled, DOIs not matched locally are queried against Crossref online (strictly opt-in; offline by default).",
    citationOfflineBadge: "Local index only",
    citationEmpty: "No retracted citations were detected among the checked DOIs.",
    citationNoDois: "No cited DOIs were extracted from the manuscript text.",
    citationError: (reason) => `Citation check failed: ${reason}`,
    citationDoisFound: "DOIs found",
    citationDoisChecked: "DOIs checked",
    citationRetractedCount: "Retracted",
    citationSourcesLabel: "Sources",
    citationNoticeDoiLabel: "Notice DOI",
    citationRetractionDateLabel: "Retraction date",
    citationReasonLabel: "Reason",
    jumpToPageNum: (pageNum) => `Jump to Page ${pageNum}`,
  },
  statInspector: {
    locationLabel: "Location",
    jumpToPage: (pageLabel) => `Jump to ${pageLabel}`,
    jumpToPageGeneric: "Jump to page",
    calibratedFromTo: (original, finalSeverity) =>
      `Calibrated from ${original} to ${finalSeverity}`,
    confirmedSeverity: (severity) => `Confirmed severity: ${severity}`,
    verifyInAgent: "Verify in Agent",
    reportedLabel: "Reported",
    recomputedLabel: "Recomputed",
    discrepancyLabel: "Discrepancy |Δ|",
    significanceReversalTitle: "Significance reversal",
    decisionErrorBadge: "decision_error",
    reversalClaimedSig: (reported, recomputed) =>
      `Paper reports a statistically significant result (p = ${reported} < 0.05), whereas recomputation yields a non-significant value (p = ${recomputed} ≥ 0.05).`,
    reversalClaimedNonSig: (reported, recomputed) =>
      `Paper reports a non-significant result (p = ${reported} ≥ 0.05), whereas recomputation yields a significant value (p = ${recomputed} < 0.05).`,
    reversalGeneric: (reported, recomputed) =>
      `Reported statistic (${reported}) and recomputed value (${recomputed}) cross the α = 0.05 significance threshold.`,
    significantTag: "p < 0.05 (significant)",
    nonSignificantTag: "p ≥ 0.05 (n.s.)",
    alphaThresholdLabel: "α = 0.05 threshold",
    reportedMarkerTooltip: (val) => `Reported: ${val}`,
    recomputedMarkerTooltip: (val) => `Recomputed: ${val}`,
    reportedLegend: (val) => `Reported (${val})`,
    recomputedLegend: (val) => `Recomputed (${val})`,
    metricHeader: "Metric",
    valueHeader: "Value",
    testTypeLabel: "Test Type",
    testStatisticLabel: "Test statistic",
    dfLabel: "df",
    sampleSizeLabel: "N",
    sampleSizeShort: "Sample Size (N)",
    reportedVsRecomputedLabel: "Reported vs Recomputed",
    discrepancySignedLabel: "Discrepancy (Signed / |Δ|)",
    verbatimReportedText: "Verbatim Reported Text",
    copy: "Copy",
    copied: "Copied",
    noVerbatimExcerpt: "No verbatim excerpt recorded.",
    summaryPrefix: "Summary: ",
    textForensicsKind: "Text Forensics",
    matchedSpanLabel: "Matched span",
    contextLabel: "Context",
    occurrencesLabel: (count) =>
      `${count} ${count === 1 ? "occurrence" : "occurrences"}`,
    noTextContext: "No textual context captured.",
    metadataKind: "PDF metadata",
    suspiciousEditorBadge: "Suspicious editor",
    suspiciousEditorTitle: "Suspicious Authoring / Editing Tool Detected",
    metadataAnomalyTitle: "Metadata Provenance Anomaly Detected",
    pdfMetadataLabel: "PDF metadata",
    provenanceFieldHeader: "Provenance Field",
    recordedValueHeader: "Recorded Value",
    sourceFileLabel: "Source File",
    metadataFieldLabel: "Metadata Field",
    valueLabel: "Value",
    detectorLabel: "Detector",
    evidenceSummaryLabel: "Evidence summary",
    structuredEvidenceKind: "Structured Evidence",
    evidenceAttributesHeading: (count) => `Evidence Attributes (${count})`,
    attributeHeader: "Attribute",
    noStructuredAttributes: "No structured evidence attributes recorded for this finding.",
    noAdditionalSummary: "No additional evidence summary available.",
    boolTrue: "true",
    boolFalse: "false",
  },
  banners: {
    dismissNotification: "Dismiss notification",
    unknownError: "unknown error",
    unavailable: "unavailable",
    connectionLost: "connection lost",
    hostBridgeError: "host bridge error",
    unreachable: "unreachable",
    requestRejected: "request rejected",
    unableToOpenDialog: "unable to open file dialog",
    noErrorDetails: "no error details recorded.",
    overviewFailed: (reason) =>
      `Loaded screening findings, but document overview failed: ${reason}`,
    loadResultFailed: (jobId, reason) =>
      `Failed to load result for job ${jobId}: ${reason}`,
    jobFailed: (jobId) => `Screening job ${jobId} failed.`,
    jobCancelled: (jobId) => `Screening job ${jobId} was cancelled.`,
    jobStreamError: (jobId, reason) => `Event stream error for job ${jobId}: ${reason}`,
    restartingSidecar: "Restarting local ManuSift sidecar…",
    reconnectingBackend: "Reconnecting to ManuSift backend…",
    backendResolveError: (reason) => `Could not resolve backend connection: ${reason}`,
    backendHealthTimeout: (baseUrl, reason) =>
      `Backend at ${baseUrl} did not respond to /health (${reason}).`,
    submitJobFailed: (reason) => `Failed to submit screening job: ${reason}`,
    cancelJobConfirmed: (jobId, cancelMs) =>
      `Cancelled job ${jobId} (${Math.round(cancelMs)} ms).`,
    cancelJobRequested: (jobId) => `Cancel requested for job ${jobId}.`,
    cancelJobFailed: (reason) => `Cancel request failed: ${reason}`,
    unsupportedFileDropped:
      "Unsupported file type dropped. Drop a .pdf manuscript and/or .xlsx, .xls, or .csv Source Data files.",
    attachedSourceDataNeedPdf: (count) =>
      `Attached ${count} Source Data ${count === 1 ? "file" : "files"}. Drop or browse a PDF manuscript to start screening.`,
    dropStagedWhileRunning:
      "A screening job is already running; dropped file(s) were staged in the composer for your next run.",
    dropWaitingBackend:
      "Attached dropped file(s). Waiting for the local backend to finish connecting.",
    dropAttachedAutoOff:
      "Attached dropped file(s). Auto-screen on drop is off in Settings; click Screen when ready.",
    browserModeNoNativeDialog:
      "Browser mode cannot open a native file path dialog. Paste a local PDF path directly into the composer Path input.",
    pdfPickerFailed: (reason) => `PDF picker failed: ${reason}`,
    companionPickerFailed: (reason) => `Companion file picker failed: ${reason}`,
    cancelBeforeNewScreening:
      "A screening job is currently running. Cancel it first or drop files to stage your next screening.",
    attachedRunningJobStream: (jobId) =>
      `Attached live progress stream to running job ${jobId}.`,
    historicalJobFailed: (jobId, filename, detail) =>
      `Job ${jobId} (${filename}) failed: ${detail}`,
    historicalJobCancelled: (jobId, filename) =>
      `Job ${jobId} (${filename}) was cancelled and has no screening result.`,
    agentQueryCancelled: "Forensic agent query cancelled.",
    agentStreamError: (reason) => `Forensic agent stream error: ${reason}`,
    findingNotInCurrentResult: (findingId) =>
      `Finding ${findingId} is not in the current screening result (it may have come from a targeted probe).`,
    siPageOutsideMainPdf: (pageLabel) =>
      `That evidence points to supplementary material (${pageLabel}), which is outside the main PDF page range.`,
    probeFailed: (detector, reason) => `Targeted probe ${detector} failed: ${reason}`,
    missingPdfPath: "Select or enter a manuscript PDF path before screening.",
    backendNotReady: "Local forensic backend is not ready yet; try again shortly.",
    verifyStatPrompt: (summary) =>
      `Verify this statistical check using the read-only stat recompute tool: ${summary}`,
  },
};

export function getUiCopy(lang: UiLanguage): UiCopy {
  return lang === "zh" ? ZH_COPY : EN_COPY;
}

export function getVerdictLabel(verdict: Verdict, lang: UiLanguage): string {
  return getUiCopy(lang).verdict[verdict];
}

export function getSeverityLabel(severity: Severity, lang: UiLanguage): string {
  return getUiCopy(lang).severity[severity];
}
