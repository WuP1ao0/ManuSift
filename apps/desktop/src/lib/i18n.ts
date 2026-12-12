import type {
  DetectorCategory,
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
}

const ZH_COPY: UiCopy = {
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
};

const EN_COPY: UiCopy = {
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
