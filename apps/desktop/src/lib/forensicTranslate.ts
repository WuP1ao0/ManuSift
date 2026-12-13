/**
 * Pure-frontend deterministic presentation-layer localizer for dynamic
 * forensic strings emitted by the Python backend (`manusift-core` &
 * `manusift-server`).
 *
 * Design invariants (`1A + 2A`):
 *  - Zero network/LLM calls, zero runtime side effects, 100% deterministic.
 *  - When `lang === "zh"`, translates dynamic forensic titles, details,
 *    locations, skip reasons, tool summaries, offline answers, and technical
 *    tokens into idiomatic Chinese while strictly preserving numbers, IDs,
 *    p-values, DOIs, URLs, filenames, `.py` names, scientific acronyms
 *    (`PDF`, `DPI`, `RGB`, `pHash`, `RANSAC`, `SIFT`, `GRIM`, `SSIM`, `ELA`,
 *    `XMP`, `OCR`, `BH`, `LLM`, `SSE`, `PID`), and verbatim manuscript quotes.
 *  - When `lang === "en"`, normalizes raw `snake_case` tokens cleanly while
 *    emitting STRICTLY 0 CJK characters.
 *  - Never mutates raw JSON payloads (`{...}` / `[...]`).
 *  - Never modifies `llm_assisted` answers.
 */

import {
  DETECTOR_LABELS,
  getDetectorLabel,
  getSeverityLabel,
  getVerdictLabel,
} from "./i18n";
import type {
  Severity,
  UiLanguage,
  Verdict,
  VlmAction,
  VlmClassification,
} from "./types";

interface BilingualPair {
  readonly zh: string;
  readonly en: string;
}

/* -------------------------------------------------------------------------- */
/* 1. Evidence kinds & technical tokens                                       */
/* -------------------------------------------------------------------------- */

const EVIDENCE_KIND_MAP: Readonly<Record<string, BilingualPair>> = {
  image_pair: { zh: "图像对", en: "Image Pair" },
  image_region: { zh: "图像区域", en: "Image Region" },
  table_relation: { zh: "表格关系", en: "Table Relation" },
  stat_check: { zh: "统计核验", en: "Stat Check" },
  text_span: { zh: "文本片段", en: "Text Span" },
  metadata: { zh: "元数据", en: "Metadata" },
  generic: { zh: "取证证据", en: "Evidence" },
};

const TECH_TOKEN_MAP: Readonly<Record<string, BilingualPair>> = {
  // Geometric / RANSAC / transforms
  affine: { zh: "仿射变换", en: "Affine" },
  homography: { zh: "单应性变换", en: "Homography" },
  identity: { zh: "恒等变换", en: "Identity" },
  similarity: { zh: "相似变换", en: "Similarity" },
  euclidean: { zh: "欧氏变换", en: "Euclidean" },
  rigid: { zh: "刚体变换", en: "Rigid" },
  translation: { zh: "平移变换", en: "Translation" },
  hflip: { zh: "水平翻转", en: "Horizontal Flip" },
  vflip: { zh: "垂直翻转", en: "Vertical Flip" },
  flip_h: { zh: "水平翻转", en: "Horizontal Flip" },
  flip_v: { zh: "垂直翻转", en: "Vertical Flip" },
  "horizontal flip": { zh: "水平翻转", en: "Horizontal Flip" },
  "vertical flip": { zh: "垂直翻转", en: "Vertical Flip" },
  rot90: { zh: "旋转 90°", en: "Rotate 90°" },
  rot180: { zh: "旋转 180°", en: "Rotate 180°" },
  rot270: { zh: "旋转 270°", en: "Rotate 270°" },
  rot_90: { zh: "旋转 90°", en: "Rotate 90°" },
  rot_180: { zh: "旋转 180°", en: "Rotate 180°" },
  rot_270: { zh: "旋转 270°", en: "Rotate 270°" },
  rot90_cw: { zh: "顺时针旋转 90°", en: "Rotate 90° CW" },
  rot90_ccw: { zh: "逆时针旋转 90°", en: "Rotate 90° CCW" },
  transpose: { zh: "转置", en: "Transpose" },
  transverse: { zh: "反对角翻转", en: "Transverse" },
  none: { zh: "无", en: "None" },

  // Image hash / feature algorithms & sub-kinds
  phash: { zh: "pHash", en: "pHash" },
  dhash: { zh: "dHash", en: "dHash" },
  ahash: { zh: "aHash", en: "aHash" },
  whash: { zh: "wHash", en: "wHash" },
  sift: { zh: "SIFT", en: "SIFT" },
  orb: { zh: "ORB", en: "ORB" },
  ssim: { zh: "SSIM", en: "SSIM" },
  ela: { zh: "ELA 误差级别分析", en: "ELA" },
  ncc: { zh: "NCC", en: "NCC" },
  ransac: { zh: "RANSAC", en: "RANSAC" },
  jpeg_ghost: { zh: "JPEG 重影检测", en: "JPEG Ghost" },
  sift_copy_move: { zh: "SIFT 复制粘贴", en: "SIFT Copy-Move" },
  copy_move: { zh: "局部复制粘贴", en: "Copy-Move" },
  grid_copy_move: { zh: "网格复制粘贴", en: "Grid Copy-Move" },
  noise_inconsistency: { zh: "局部噪声异常", en: "Noise Inconsistency" },
  vertical_gel_seam: { zh: "条带垂直拼接缝", en: "Vertical Gel Seam" },
  texture_overlap: { zh: "局部纹理重叠", en: "Texture Overlap" },
  identical_texture_overlap: { zh: "完全一致局部纹理重叠", en: "Identical Texture Overlap" },
  rotated_texture_overlap: { zh: "旋转局部纹理重叠", en: "Rotated Texture Overlap" },
  full_image_duplicate: { zh: "完整图像文件重复", en: "Full Image Duplicate" },
  cross_image_local_match: { zh: "跨图局部特征匹配", en: "Cross-Image Local Match" },
  panel_to_panel_match: { zh: "子图间特征匹配", en: "Panel-to-Panel Match" },
  region_tile_bridge: { zh: "分块区域复用", en: "Region Tile Bridge" },
  loading_control_strip: { zh: "内参条带复用", en: "Loading-Control Strip" },
  clipped_image: { zh: "严重裁剪图像", en: "Clipped Image" },
  white_occlusion: { zh: "白色遮挡块", en: "White Occlusion" },
  vector_curve_duplication: { zh: "矢量曲线重复", en: "Vector Curve Duplication" },
  spectra_shifted_curve_duplication: { zh: "平移/基线校正谱图重复", en: "Shifted Spectrum Duplication" },

  // Table relationship & statistical checks
  exact_copy: { zh: "完全复制", en: "Exact Copy" },
  constant_offset: { zh: "固定偏移", en: "Constant Offset" },
  fixed_offset: { zh: "固定偏移", en: "Fixed Offset" },
  partial_fixed_offset: { zh: "部分固定偏移", en: "Partial Fixed Offset" },
  constant_ratio: { zh: "固定比例", en: "Constant Ratio" },
  fixed_ratio: { zh: "固定比例", en: "Fixed Ratio" },
  linear_transform: { zh: "线性变换", en: "Linear Transform" },
  column_copy: { zh: "整列复制", en: "Column Copy" },
  row_duplicate: { zh: "重复行", en: "Duplicate Row" },
  duplicate_row: { zh: "重复行", en: "Duplicate Row" },
  near_duplicate_row: { zh: "近似重复行", en: "Near-Duplicate Row" },
  duplicate_excess: { zh: "异常重复值", en: "Duplicate Excess" },
  high_duplicate_rate: { zh: "高重复率", en: "High Duplicate Rate" },
  multi_column_duplicate_rate: { zh: "多列高重复率", en: "Multi-Column Duplicate Rate" },
  sequence_reuse: { zh: "数值序列复用", en: "Sequence Reuse" },
  repeated_values: { zh: "重复数值", en: "Repeated Values" },
  identical_parallel_replicates: { zh: "平行重复列完全一致", en: "Identical Parallel Replicates" },
  matching_decimal_tails: { zh: "小数尾数一致", en: "Matching Decimal Tails" },
  integer_shift_decimal_tail_reuse: { zh: "整数平移且小数尾数复用", en: "Integer-Shift Decimal-Tail Reuse" },
  integer_part_digit_change_decimal_tail_reuse: {
    zh: "整数位单数字改写且小数尾数复用",
    en: "Integer Digit-Change Decimal-Tail Reuse",
  },
  mixed_decimal_places: { zh: "小数精度混杂", en: "Mixed Decimal Precision" },
  arithmetic_progression: { zh: "等差数列", en: "Arithmetic Progression" },
  arithmetic_sequence_sorted: { zh: "有序等差数列", en: "Sorted Arithmetic Sequence" },
  near_perfect_arithmetic_progression: { zh: "近似严格等差数列", en: "Near-Perfect Arithmetic Progression" },
  dominant_repeated_spacing: { zh: "主导重复步长", en: "Dominant Repeated Spacing" },
  zero_variance: { zh: "零方差", en: "Zero Variance" },
  zero_sd: { zh: "零标准差", en: "Zero SD" },
  constant_sd: { zh: "恒定标准差", en: "Constant SD" },
  mirror_symmetric: { zh: "镜像对称", en: "Mirror-Symmetric" },
  terminal_digit_concentration: { zh: "末位数字集中", en: "Terminal Digit Concentration" },
  terminal_digit_pair_concentration: { zh: "末位数字对集中", en: "Terminal Digit Pair Concentration" },
  ones_mirrors_first_decimal: { zh: "个位与十分位镜像", en: "Ones Mirrors First Decimal" },
  three_column_additive_relationship: { zh: "三列加法关系", en: "Three-Column Additive Relationship" },
  three_column_subtractive_relationship: { zh: "三列减法关系", en: "Three-Column Subtractive Relationship" },
  excel_fabrication_span: { zh: "跨表伪造数值模式", en: "Excel Fabrication Span" },
  source_data_si_align: { zh: "原始数据与正文表格对齐", en: "Source Data SI Alignment" },
  benford: { zh: "本福特定律偏差", en: "Benford's Law Deviation" },
  outlier: { zh: "数值离群/截尾", en: "Outlier / Truncated Tails" },
  round_bias: { zh: "尾数舍入偏差", en: "Rounding Bias" },
  highlight_summary: { zh: "高亮单元格汇总", en: "Highlight Summary" },
  highlight_inventory: { zh: "高亮单元格清单", en: "Highlight Inventory" },
  highlight_column_repeated_values: { zh: "高亮列重复值", en: "Highlighted Column Repeated Values" },
  highlight_column_zero_variance: { zh: "高亮列零方差", en: "Highlighted Column Zero Variance" },
  highlight_fixed_offset: { zh: "高亮列固定偏移", en: "Highlighted Fixed Offset" },
  highlight_arithmetic_progression: { zh: "高亮列等差数列", en: "Highlighted Arithmetic Progression" },
  timestamp_inversion: { zh: "时间戳倒置", en: "Timestamp Inversion" },
  hidden_worksheet: { zh: "隐藏工作表", en: "Hidden Worksheet" },
  hidden_rows_or_columns: { zh: "隐藏行/列", en: "Hidden Rows/Columns" },
  pvalue_pileup: { zh: "p 值边界堆积", en: "P-Value Pileup" },
  corr_matrix_not_psd: { zh: "相关矩阵非半正定", en: "Non-PSD Correlation Matrix" },
  sprite_lite_mean_oor: { zh: "均值超出量表范围", en: "Mean Out of Scale Range" },
  stat_impossible_summary: { zh: "不可能统计汇总值", en: "Impossible Summary Statistic" },
  stat_impossible_corr_matrix: { zh: "不可能相关矩阵", en: "Impossible Correlation Matrix" },
  grim: { zh: "GRIM 检验", en: "GRIM Test" },
  grim_mean: { zh: "GRIM 均值检验", en: "GRIM Mean" },
  grim_sd: { zh: "GRIM 标准差检验", en: "GRIM SD" },
  grimmer: { zh: "GRIMMER 检验", en: "GRIMMER Test" },
  grimmer_sd: { zh: "GRIMMER 标准差检验", en: "GRIMMER SD" },
  debit: { zh: "DEBIT 检验", en: "DEBIT Test" },
  debit_check: { zh: "DEBIT 检验", en: "DEBIT Check" },
  sprite: { zh: "SPRITE 检验", en: "SPRITE Test" },
  stat_grim: { zh: "GRIM 均值粒度检验", en: "GRIM Mean Granularity Test" },
  stat_grimmer: { zh: "GRIMMER 标准差检验", en: "GRIMMER SD Test" },
  stat_pvalue: { zh: "p 值复算检验", en: "P-Value Recompute" },
  statcheck: { zh: "statcheck 复算", en: "statcheck" },
  carlisle: { zh: "Carlisle 基线检验", en: "Carlisle Baseline Test" },
  consort: { zh: "CONSORT 流程核验", en: "CONSORT Flow Check" },

  // Compliance / data availability / PDF stealth mechanisms / metadata checks
  vague_availability: { zh: "数据获取声明含糊", en: "Vague Availability" },
  upon_request: { zh: "仅限合理请求获取", en: "Upon Request" },
  not_applicable: { zh: "声明不适用", en: "Not Applicable" },
  broken_link: { zh: "数据链接失效", en: "Broken Link" },
  no_data_generated: { zh: "声称未产生数据", en: "No Data Generated" },
  conflict_of_interest: { zh: "利益冲突声明", en: "Conflict of Interest" },
  ethics_approval: { zh: "伦理审批声明", en: "Ethics Approval" },
  funding: { zh: "资助来源声明", en: "Funding" },
  trial_registration: { zh: "临床试验注册", en: "Trial Registration" },
  data_availability: { zh: "数据可用性声明", en: "Data Availability" },
  informed_consent: { zh: "知情同意声明", en: "Informed Consent" },
  author_contributions: { zh: "作者贡献声明", en: "Author Contributions" },
  xmp_image_editor: { zh: "XMP 图像编辑软件痕迹", en: "XMP Image Editor" },
  info_xmp_tool_mismatch: { zh: "/Info 与 XMP 软件不一致", en: "/Info vs XMP Tool Mismatch" },
  info_xmp_date_mismatch: { zh: "/Info 与 XMP 时间戳不一致", en: "/Info vs XMP Date Mismatch" },
  incremental_eof_revisions: { zh: "增量保存 %%EOF 修订", en: "Incremental %%EOF Revisions" },
  peer_review_timeline_inverted: { zh: "审稿时间线倒置", en: "Inverted Peer-Review Timeline" },
  peer_review_revised_before_received: { zh: "修订日期早于收稿日期", en: "Revised Before Received" },
  peer_review_timeline_ultra_fast: { zh: "审稿周期异常极短", en: "Ultra-Fast Peer-Review Timeline" },
  white_on_white: { zh: "白底白字", en: "White-on-White" },
  invisible_render_mode: { zh: "不可见渲染模式", en: "Invisible Render Mode" },
  microscopic_font: { zh: "极小字号", en: "Microscopic Font" },
  off_page_text: { zh: "页面外文本", en: "Off-Page Text" },
  zero_opacity: { zh: "零透明度", en: "Zero Opacity" },
  clipped_out: { zh: "裁剪区外隐藏", en: "Clipped Out" },
  general: { zh: "综合", en: "General" },
  detector: { zh: "检测器", en: "Detector" },

  // Metric keys
  ela_global_std: { zh: "ELA 全局标准差", en: "ELA Global Std" },
  ela_max_local_std: { zh: "ELA 最大局部标准差", en: "ELA Max Local Std" },
  ghost_strength: { zh: "JPEG 重影强度", en: "JPEG Ghost Strength" },
  anomalous_block_count: { zh: "异常区块数", en: "Anomalous Blocks" },
  risk_score: { zh: "风险评分", en: "Risk Score" },
  threshold: { zh: "阈值", en: "Threshold" },
  offset: { zh: "偏移量", en: "Offset" },
  ratio: { zh: "比例", en: "Ratio" },
  match_fraction: { zh: "匹配率", en: "Match Fraction" },
  p_value: { zh: "p 值", en: "p-value" },
  q_bh: { zh: "BH 校正 q 值", en: "BH q-value" },
  pubpeer_pattern: { zh: "PubPeer 模式", en: "PubPeer Pattern" },
  sample_size: { zh: "样本量", en: "Sample Size" },
  check: { zh: "检验类型", en: "Check" },
  horizontal: { zh: "水平", en: "Horizontal" },
  vertical: { zh: "垂直", en: "Vertical" },
};

const FAMILY_LABELS: Readonly<Record<string, BilingualPair>> = {
  image: { zh: "图像取证", en: "Image Forensics" },
  stat: { zh: "统计核验", en: "Statistical Integrity" },
  table: { zh: "表格取证", en: "Table Forensics" },
  bio: { zh: "生物试剂核验", en: "Bio-Reagent Checks" },
  pdf: { zh: "PDF 结构取证", en: "PDF Forensics" },
  metadata: { zh: "文档元数据", en: "Metadata" },
  compliance: { zh: "伦理与合规声明", en: "Compliance" },
  supplementary: { zh: "补充材料", en: "Supplementary" },
  paper_mill: { zh: "论文工厂特征", en: "Paper-Mill Signals" },
  text: { zh: "文本取证", en: "Text Forensics" },
  references: { zh: "参考文献", en: "References" },
};

const SCIENTIFIC_ACRONYM_CASE: Readonly<Record<string, string>> = {
  pdf: "PDF",
  dpi: "DPI",
  rgb: "RGB",
  phash: "pHash",
  dhash: "dHash",
  ahash: "aHash",
  whash: "wHash",
  ransac: "RANSAC",
  sift: "SIFT",
  orb: "ORB",
  grim: "GRIM",
  grimmer: "GRIMMER",
  debit: "DEBIT",
  sprite: "SPRITE",
  ssim: "SSIM",
  ela: "ELA",
  xmp: "XMP",
  ocr: "OCR",
  bh: "BH",
  llm: "LLM",
  sse: "SSE",
  pid: "PID",
  ai: "AI",
  ncc: "NCC",
  psd: "PSD",
  sd: "SD",
  sem: "SEM",
  ci: "CI",
  or: "OR",
  hr: "HR",
  rr: "RR",
  doi: "DOI",
  xml: "XML",
  xlsx: "XLSX",
  csv: "CSV",
  si: "SI",
  rct: "RCT",
  consort: "CONSORT",
  iclac: "ICLAC",
  iupac: "IUPAC",
  pcr: "PCR",
  gc: "GC",
  jpeg: "JPEG",
  png: "PNG",
  rng: "RNG",
  rms: "RMS",
  eof: "EOF",
  vlm: "VLM",
  api: "API",
  rw: "RW",
  tsv: "TSV",
  xls: "XLS",
  xlsm: "XLSM",
  json: "JSON",
  pubpeer: "PubPeer",
  crossref: "Crossref",
  sqlite: "SQLite",
};

function humanizeSnakeToken(raw: string): string {
  const tokens = raw
    .trim()
    .split(/[_\s]+/)
    .filter((t) => t.length > 0);
  if (tokens.length === 0) {
    return raw;
  }
  return tokens
    .map((tok) => {
      const lower = tok.toLowerCase();
      if (SCIENTIFIC_ACRONYM_CASE[lower]) {
        return SCIENTIFIC_ACRONYM_CASE[lower];
      }
      if (/^[a-z]/.test(tok)) {
        return tok.charAt(0).toUpperCase() + tok.slice(1);
      }
      return tok;
    })
    .join(" ");
}

export function localizeEvidenceKind(kind: string, lang: UiLanguage): string {
  const key = (kind || "").trim().toLowerCase();
  const hit = EVIDENCE_KIND_MAP[key];
  if (hit) {
    return hit[lang];
  }
  return localizeTechToken(kind, lang);
}

export function localizeTechToken(token: string, lang: UiLanguage): string {
  const raw = (token ?? "").trim();
  if (!raw) {
    return "";
  }
  const key = raw.toLowerCase();
  const direct = TECH_TOKEN_MAP[key];
  if (direct) {
    return direct[lang];
  }
  // Handle `cross_table_*` prefix cleanly
  if (key.startsWith("cross_table_")) {
    const rest = key.slice("cross_table_".length);
    const restLoc = TECH_TOKEN_MAP[rest];
    if (restLoc) {
      return lang === "zh" ? `跨表${restLoc.zh}` : `Cross-Table ${restLoc.en}`;
    }
    return lang === "zh"
      ? `跨表 ${humanizeSnakeToken(rest)}`
      : `Cross-Table ${humanizeSnakeToken(rest)}`;
  }
  if (key in DETECTOR_LABELS) {
    return DETECTOR_LABELS[key][lang];
  }
  if (key in EVIDENCE_KIND_MAP) {
    return EVIDENCE_KIND_MAP[key][lang];
  }
  if (key in FAMILY_LABELS) {
    return FAMILY_LABELS[key][lang];
  }
  if (key in SCIENTIFIC_ACRONYM_CASE) {
    return SCIENTIFIC_ACRONYM_CASE[key];
  }
  if (raw.includes("_")) {
    return humanizeSnakeToken(raw);
  }
  return raw;
}

function localizeCommaTokenList(raw: string, lang: UiLanguage): string {
  return raw
    .split(/,\s*/)
    .map((part) => localizeTechToken(part, lang))
    .join(lang === "zh" ? "、" : ", ");
}

/* -------------------------------------------------------------------------- */
/* 2. Location localizer                                                      */
/* -------------------------------------------------------------------------- */

const EXACT_LOCATION_MAP: Readonly<Record<string, BilingualPair>> = {
  "(document)": { zh: "全文", en: "Document" },
  document: { zh: "全文", en: "Document" },
  "(pipeline)": { zh: "检测流水线", en: "Pipeline" },
  "(citation_network)": { zh: "引文网络", en: "Citation Network" },
  text: { zh: "正文", en: "Body Text" },
  "text+tables": { zh: "正文与表格", en: "Body Text & Tables" },
  "text vs tables": { zh: "正文与表格比对", en: "Text vs Tables" },
  table: { zh: "表格", en: "Table" },
  tables: { zh: "表格", en: "Tables" },
  images: { zh: "全部图像", en: "All Images" },
  "all images": { zh: "全部图像", en: "All Images" },
  image_forensics: { zh: "图像取证", en: "Image Forensics" },
  table_forensics: { zh: "表格取证", en: "Table Forensics" },
  table_highlight_focus: { zh: "表格高亮聚焦", en: "Table Highlight Focus" },
  byline: { zh: "作者署名栏", en: "Author Byline" },
  "front-matter": { zh: "前置信息", en: "Front Matter" },
  references: { zh: "参考文献", en: "References" },
  metadata: { zh: "文档元数据", en: "Metadata" },
  pdf_metadata: { zh: "PDF 元数据", en: "PDF Metadata" },
  "pdf / info dictionary": { zh: "PDF /Info 字典", en: "PDF /Info Dictionary" },
  pdf: { zh: "PDF 文档", en: "PDF Document" },
  "data-availability section": {
    zh: "数据可用性声明",
    en: "Data Availability Section",
  },
  companions: { zh: "配套原始数据文件", en: "Source Data Files" },
  "source-data files": { zh: "配套原始数据文件", en: "Source Data Files" },
  "source data si": { zh: "原始数据补充材料", en: "Source Data SI" },
  "source data ↔ pdf tables": {
    zh: "原始数据 ↔ PDF 表格",
    en: "Source Data ↔ PDF Tables",
  },
  "pdf tables ↔ source data": {
    zh: "PDF 表格 ↔ 原始数据",
    en: "PDF Tables ↔ Source Data",
  },
  "paper-level source-data aggregate": {
    zh: "全文原始数据汇总",
    en: "Paper-Level Source-Data Aggregate",
  },
  "cross-table": { zh: "跨表格", en: "Cross-Table" },
  "<no path>": { zh: "（无路径）", en: "(no path)" },
};

function isFilePath(value: string): boolean {
  return (
    /^[A-Za-z]:[\\/]/.test(value) ||
    /^\/(?:[^/\s]+\/)+[^/\s]+$/.test(value) ||
    /^(?:[A-Za-z0-9._-]+[\\/])+[A-Za-z0-9._-]+\.(?:pdf|xlsx|xlsm|xls|csv|tsv|png|jpg|jpeg)$/i.test(
      value,
    )
  );
}

function formatTableInScopeZh(raw: string): string {
  // e.g. `Fig.1 in Fig1a` or `Table.1 in page_2` -> keep IDs intact
  return raw
    .replace(/\bTable\.(\d+)\s+in\s+page_(\d+)\b/gi, "表 $1（第 $2 页）")
    .replace(/\bTable\s*#?(\d+)\s+in\s+page_(\d+)\b/gi, "表 $1（第 $2 页）")
    .replace(/\bFig\.(\d+)\s+in\s+([A-Za-z0-9_.-]+)/gi, "图 $1（$2）")
    .replace(/\bTable\s*#(\d+)\b/gi, "表 #$1")
    .replace(/\bTable\s+(\d+)\b/gi, "表 $1")
    .replace(/\bFigure\s+(\d+)\b/gi, "图 $1")
    .replace(/\bFig\.\s*(\d+)\b/gi, "图 $1");
}

function localizeLocationSegment(seg: string, lang: UiLanguage): string {
  const s = seg.trim();
  if (!s) {
    return "";
  }
  const exact = EXACT_LOCATION_MAP[s.toLowerCase()];
  if (exact) {
    return exact[lang];
  }
  if (isFilePath(s)) {
    return s;
  }

  if (lang === "en") {
    return s
      .replace(/\s*<->\s*/g, " ↔ ")
      .replace(/\s*↔\s*/g, " ↔ ")
      .replace(/\bSI\s+Page\s+(\d+)\b/gi, "SI Page $1")
      .replace(/\bpage_(\d+)\b/g, "Page $1");
  }

  // `lang === "zh"`
  // Workbook location: `file.xlsx :: Sheet!A1` / `file.xlsx :: Sheet (rows 3..8)` / `file.xlsx :: Sheet (cols A, B)`
  const wbMatch = /^(.+?\.(?:xlsx|xlsm|xls|csv|tsv))\s*::\s*(.+)$/i.exec(s);
  if (wbMatch) {
    const file = wbMatch[1].trim();
    const rest = wbMatch[2]
      .trim()
      .replace(/\(rows\s+([^)]+)\)/i, "（第 $1 行）")
      .replace(/\(cols\s+([^)]+)\)/i, "（第 $1 列）");
    return `${file} :: ${rest}`;
  }

  // `SI Fig.1` -> `补充材料 Fig.1`
  if (/^SI\s+(?!Page\b)(.+)$/i.test(s)) {
    return s.replace(/^SI\s+/i, "补充材料 ");
  }

  // `Page N / image M, blocks: (0,0), (0,1)`
  let out = s;

  // Handle trailing `(+K more)`
  out = out.replace(/\(\+(\d+)\s+more\)/gi, "（另含 $1 处）");

  // `p0 (page 3)`
  out = out.replace(/\bp(\d+)\s*\(page\s+(\d+)\)/gi, "图 $1（第 $2 页）");

  // `SI Page N`
  out = out.replace(/\bSI\s+Page\s+(\d+)\b/gi, "补充材料第 $1 页");

  // `Page N · Table T`
  out = out.replace(
    /\bPage\s+(\d+)\s*·\s*Table\s+([A-Za-z0-9#._-]+)/gi,
    "第 $1 页 · 表 $2",
  );

  // `Page N / image M cell (r,c)` or `strip[id]` or `panels (...)`
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+)\s+cell\s*(\([^)]+\))/gi,
    "第 $1 页 / 图 $2 网格 $3",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+)\s+strip\[([^\]]+)\]/gi,
    "第 $1 页 / 图 $2 底部条带[$3]",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+)\s+panels\s+(\([^)]+\)|\[[^\]]+\])\s+vs\s+(\([^)]+\)|\[[^\]]+\])/gi,
    "第 $1 页 / 图 $2 子图 $3 对比 $4",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+),\s*panels\s*(\(.+\))/gi,
    "第 $1 页 / 图 $2，子图 $3",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+),\s*blocks:\s*(.+)$/gi,
    "第 $1 页 / 图 $2，区块：$3",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*image\s+(\d+)\b/gi,
    "第 $1 页 / 图 $2",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*panel\s+([A-Za-z0-9_-]+)\b/gi,
    "第 $1 页 / 子图 $2",
  );
  out = out.replace(
    /\bPage\s+(\d+)\s*\/\s*region\s+(\d+)\b/gi,
    "第 $1 页 / 区域 $2",
  );

  // `image N on page M, blocks: ...` or `image N on page M`
  out = out.replace(
    /\bimage\s+(\d+)\s+on\s+page\s+(\d+),\s*blocks:\s*(.+)$/gi,
    "第 $2 页图 $1，区块：$3",
  );
  out = out.replace(/\bimage\s+(\d+)\s+on\s+page\s+(\d+)\b/gi, "第 $2 页图 $1");

  // `page N, numeric column row R`
  out = out.replace(
    /\bpage\s+(\d+),\s*numeric\s+column\s+row\s+(\d+)\b/gi,
    "第 $1 页，数值列第 $2 行",
  );

  // `page(s) 1, 3, 4` / `Pages 1, 3–5`
  out = out.replace(
    /\bpage\(s\)\s+([\d,\s–-]+)\b/gi,
    (_, nums: string) => `第 ${nums.trim().replace(/,\s*/g, "、")} 页`,
  );
  out = out.replace(
    /\bPages\s+([\d,\s–-]+)\b/g,
    (_, nums: string) => `第 ${nums.trim().replace(/,\s*/g, "、")} 页`,
  );

  // `Fig.1 in Fig1a col 'Ctrl' @row 3`
  out = out.replace(
    /\bcol\s+'([^']+)'\s*@row\s+(\d+)\b/gi,
    "列 '$1' 第 $2 行",
  );

  // `highlighted cols 2 & 3` / `highlighted col 2`
  out = out.replace(/\bhighlighted\s+cols\s+(\d+)\s*&\s*(\d+)\b/gi, "高亮第 $1、$2 列");
  out = out.replace(/\bhighlighted\s+col\s+(\d+)\b/gi, "高亮第 $1 列");

  // `columns 3 and 5` / `columns 2, 5, 4` / `column 4 ('Treat_B')` / `column 4`
  out = out.replace(
    /\bcolumns\s+(\d+)\s+and\s+(\d+)\b/gi,
    "第 $1、$2 列",
  );
  out = out.replace(
    /\bcolumns\s+((?:\d+,\s*)+\d+)\b/gi,
    (_, nums: string) => `第 ${nums.replace(/,\s*/g, "、")} 列`,
  );
  out = out.replace(
    /\bcolumn\s+(\d+)\s*\('([^']+)'\)/gi,
    "第 $1 列（'$2'）",
  );
  out = out.replace(/\bcolumn\s+([A-Za-z0-9_]+)\b/gi, "第 $1 列");
  out = out.replace(/\bRow\s+(\d+)\b/gi, "第 $1 行");

  // Table/Figure labels inside segment
  out = formatTableInScopeZh(out);

  // Standalone `Page N` / `page N`
  out = out.replace(/\bPage\s+(\d+)\b/gi, "第 $1 页");

  // Clean Chinese commas between translated clauses
  out = out.replace(/,\s*(?=第\s+\d+\s+[行列])/g, "，");

  return out;
}

export function localizeLocation(
  location: string | null | undefined,
  lang: UiLanguage,
): string {
  const raw = (location ?? "").trim();
  if (!raw) {
    return "";
  }
  const exact = EXACT_LOCATION_MAP[raw.toLowerCase()];
  if (exact) {
    return exact[lang];
  }
  if (isFilePath(raw)) {
    return raw;
  }

  // Split paired locations on `↔`, `<->`, `->`, ` vs `, or `, column N to `
  const pairSplit = /^(.+?)\s*(↔|<->|->)\s*(.+)$/.exec(raw);
  if (pairSplit) {
    const left = localizeLocationSegment(pairSplit[1], lang);
    const arrow = pairSplit[2] === "->" ? " → " : " ↔ ";
    const right = localizeLocationSegment(pairSplit[3], lang);
    return `${left}${arrow}${right}`;
  }

  const vsSplit = /^(.+?)\s+vs\s+(.+)$/i.exec(raw);
  if (vsSplit && !/\bpanels\b/i.test(raw)) {
    const left = localizeLocationSegment(vsSplit[1], lang);
    const right = localizeLocationSegment(vsSplit[2], lang);
    return lang === "zh" ? `${left} 对比 ${right}` : `${left} vs ${right}`;
  }

  const toSplit = /^(.+?,\s*column\s+\d+(?:\s*\([^)]+\))?)\s+to\s+(.+)$/i.exec(raw);
  if (toSplit) {
    const left = localizeLocationSegment(toSplit[1], lang);
    const right = localizeLocationSegment(toSplit[2], lang);
    return lang === "zh" ? `${left} ↔ ${right}` : `${left} to ${right}`;
  }

  return localizeLocationSegment(raw, lang);
}

/* -------------------------------------------------------------------------- */
/* 3. Issue title localizer                                                   */
/* -------------------------------------------------------------------------- */

const CLUSTER_KIND_ZH: Readonly<Record<string, string>> = {
  image: "图像取证",
  statistical: "统计核验",
  stat: "统计核验",
  table: "表格取证",
  text: "文本取证",
  metadata: "元数据",
};

export function localizeIssueTitle(title: string, lang: UiLanguage): string {
  const raw = (title ?? "").trim();
  if (!raw) {
    return "";
  }

  // 1. `{Kind} evidence cluster on page(s) 1, 3, 4[, +2 more]`
  const clusterPages =
    /^(Image|Statistical|Stat|Table|Text|Metadata)\s+evidence\s+cluster\s+on\s+page\(s\)\s+([\d,\s]+?)(?:,\s*\+(\d+)\s+more)?$/i.exec(
      raw,
    );
  if (clusterPages) {
    const kindKey = clusterPages[1].toLowerCase();
    const pages = clusterPages[2].trim();
    const more = clusterPages[3];
    if (lang === "zh") {
      const kindZh = CLUSTER_KIND_ZH[kindKey] ?? "取证";
      const pageStr = pages.replace(/,\s*/g, "、");
      const moreStr = more ? `（另含 ${more} 页）` : "";
      return `第 ${pageStr} 页${moreStr}${kindZh}异常簇`;
    }
    return raw;
  }

  // 2. `{Kind} evidence cluster` / `Panel-level reuse cluster`
  const clusterPlain =
    /^(Image|Statistical|Stat|Table|Text|Metadata)\s+evidence\s+cluster$/i.exec(
      raw,
    );
  if (clusterPlain) {
    if (lang === "zh") {
      const kindZh = CLUSTER_KIND_ZH[clusterPlain[1].toLowerCase()] ?? "取证";
      return `${kindZh}异常簇`;
    }
    return raw;
  }
  if (/^Panel-level reuse cluster$/i.test(raw)) {
    return lang === "zh" ? "子图面板复用异常簇" : raw;
  }

  // 3. `Table '<identity>' — <check> signals`
  const tableIssue = /^Table\s+'([^']+)'\s*[—–-]\s*([A-Za-z0-9_ -]+?)\s+signals$/i.exec(
    raw,
  );
  if (tableIssue) {
    const rawIdentity = tableIssue[1].trim();
    const check = tableIssue[2].trim();
    if (lang === "zh") {
      const locId = localizeLocation(rawIdentity, "zh");
      const checkZh = localizeTechToken(check, "zh");
      return `表格「${locId}」— ${checkZh}信号`;
    }
    const checkEn = localizeTechToken(check, "en");
    const normId = rawIdentity.replace(/\s*<->\s*/g, " ↔ ");
    return `Table '${normId}' — ${checkEn} signals`;
  }

  // 4. `<detector> — <check> signals`
  const detCheckIssue = /^([a-z][a-z0-9_]*)\s*[—–-]\s*([A-Za-z0-9_]+)\s+signals$/i.exec(
    raw,
  );
  if (detCheckIssue) {
    const det = detCheckIssue[1].trim();
    const check = detCheckIssue[2].trim();
    const detLabel =
      det in DETECTOR_LABELS
        ? getDetectorLabel(det, lang)
        : localizeTechToken(det, lang);
    const checkLabel = localizeTechToken(check, lang);
    return lang === "zh"
      ? `${detLabel} — ${checkLabel}信号`
      : `${detLabel} — ${checkLabel} signals`;
  }

  // 5. `<family> — N finding(s)`
  const familyIssue = /^([A-Za-z0-9_ -]+?)\s*[—–-]\s*(\d+)\s+finding\(s\)$/i.exec(
    raw,
  );
  if (familyIssue) {
    const fam = familyIssue[1].trim();
    const count = Number.parseInt(familyIssue[2], 10);
    const famKey = fam.toLowerCase();
    const famLabel =
      FAMILY_LABELS[famKey]?.[lang] ??
      (famKey in DETECTOR_LABELS
        ? getDetectorLabel(famKey, lang)
        : localizeTechToken(fam, lang));
    if (lang === "zh") {
      return `${famLabel} — ${count} 项发现`;
    }
    return `${famLabel} — ${count} ${count === 1 ? "finding" : "findings"}`;
  }

  // 6. Delegate single-finding issue titles to `localizeFindingTitle`
  return localizeFindingTitle(raw, lang);
}

/* -------------------------------------------------------------------------- */
/* 4. Finding title localizer                                                 */
/* -------------------------------------------------------------------------- */

const EXACT_FINDING_TITLES: Readonly<Record<string, BilingualPair>> = {
  "near-duplicate image detected": {
    zh: "检测到近似重复图像",
    en: "Near-duplicate image detected",
  },
  "near-duplicate figure region detected (page raster)": {
    zh: "检测到近似重复图像区域（页面光栅比对）",
    en: "Near-duplicate figure region detected (page raster)",
  },
  "near-duplicate image / region (forensics bridge)": {
    zh: "近似重复图像/区域（取证桥接）",
    en: "Near-duplicate image / region (forensics bridge)",
  },
  "near-duplicate panel detected": {
    zh: "检测到近似重复子图面板",
    en: "Near-duplicate panel detected",
  },
  "local region reuse across images (tile bridge)": {
    zh: "跨图像局部区域复用（分块桥接）",
    en: "Local region reuse across images (tile bridge)",
  },
  "possible loading-control band reuse (bottom-strip roi)": {
    zh: "疑似内参条带复用（底部条带 ROI）",
    en: "Possible loading-control band reuse (bottom-strip ROI)",
  },
  "sift copy-move (ransac-confirmed) inside this image": {
    zh: "图内 SIFT 复制粘贴（RANSAC 确认）",
    en: "SIFT copy-move (RANSAC-confirmed) inside this image",
  },
  "sift copy-move cluster inside this image": {
    zh: "图内 SIFT 复制粘贴特征簇",
    en: "SIFT copy-move cluster inside this image",
  },
  "image has anomalously high jpeg re-encoding error": {
    zh: "图像 JPEG 重编码误差异常偏高（ELA）",
    en: "Image has anomalously high JPEG re-encoding error",
  },
  "possible copy-move region inside this image": {
    zh: "图内疑似存在复制粘贴区域",
    en: "Possible copy-move region inside this image",
  },
  "possible copy-move region (grid hash, secondary)": {
    zh: "疑似图内复制粘贴区域（网格哈希辅助检测）",
    en: "Possible copy-move region (grid hash, secondary)",
  },
  "jpeg ghost / double-compression residual anomaly": {
    zh: "JPEG 重影 / 双重压缩残差异常",
    en: "JPEG ghost / double-compression residual anomaly",
  },
  "possible vertical splice seam (gel/blot heuristic)": {
    zh: "疑似垂直拼接缝（凝胶/印迹启发式）",
    en: "Possible vertical splice seam (gel/blot heuristic)",
  },
  "near-identical local image texture reused across images": {
    zh: "跨图像复用高度一致的局部纹理",
    en: "Near-identical local image texture reused across images",
  },
  "similar local image texture reused across images": {
    zh: "跨图像复用相似局部纹理",
    en: "Similar local image texture reused across images",
  },
  "moddate precedes creationdate": {
    zh: "修改时间（ModDate）早于创建时间（CreationDate）",
    en: "ModDate precedes CreationDate",
  },
  "pdf has no /info dictionary (metadata stripped or absent)": {
    zh: "PDF 缺失 /Info 字典（元数据被剥离或为空）",
    en: "PDF has no /Info dictionary (metadata stripped or absent)",
  },
  "pdf /info and xmp metadata disagree on software tool": {
    zh: "PDF /Info 与 XMP 元数据的生成软件不一致",
    en: "PDF /Info and XMP metadata disagree on software tool",
  },
  "pdf /info and xmp metadata disagree on timestamps": {
    zh: "PDF /Info 与 XMP 元数据的时间戳不一致",
    en: "PDF /Info and XMP metadata disagree on timestamps",
  },
  "pdf metadata timestamp is in the future": {
    zh: "PDF 元数据时间戳晚于当前时间",
    en: "PDF metadata timestamp is in the future",
  },
  "pdf xmp timestamp is in the future": {
    zh: "PDF XMP 元数据时间戳晚于当前时间",
    en: "PDF XMP timestamp is in the future",
  },
  "pdf has no /author field": {
    zh: "PDF 缺失 /Author 作者字段",
    en: "PDF has no /Author field",
  },
  "pdf /subject holds abstract-length text under a tex producer (re-export / non-journal pipeline signal)": {
    zh: "TeX 生成的 PDF /Subject 字段包含摘要级长文本（疑似非期刊流程重导出）",
    en: "PDF /Subject holds abstract-length text under a TeX producer (re-export / non-journal pipeline signal)",
  },
  "pdf modification date is earlier than creation date": {
    zh: "PDF 修改日期早于创建日期",
    en: "PDF modification date is earlier than creation date",
  },
  "pdf modification date is more than 1 year after creation date": {
    zh: "PDF 修改日期晚于创建日期超过 1 年",
    en: "PDF modification date is more than 1 year after creation date",
  },
  "pdf /title field starts with 'retracted:' -- the paper has been officially retracted by the publisher (frontiers stamping convention)": {
    zh: "PDF /Title 字段以 'RETRACTED:' 开头（出版商官方撤稿标记）",
    en: "PDF /Title field starts with 'RETRACTED:' — officially retracted by publisher",
  },
  "opaque white rectangle occludes underlying pdf text": {
    zh: "不透明白色矩形遮挡底层 PDF 文本",
    en: "Opaque white rectangle occludes underlying PDF text",
  },
  "visible ai-reviewer directive phrase (potential prompt injection)": {
    zh: "检测到可见 AI 审稿指令短语（潜在提示注入）",
    en: "Visible AI-reviewer directive phrase (potential prompt injection)",
  },
  "visible ai-reviewer directive phrase (prompt-injection research topic)": {
    zh: "检测到可见 AI 审稿指令短语（提示注入研究主题）",
    en: "Visible AI-reviewer directive phrase (prompt-injection research topic)",
  },
  "no author email addresses found in front or back matter": {
    zh: "正文中未检索到作者邮箱地址",
    en: "No author email addresses found in front or back matter",
  },
  "no author email addresses found in the byline": {
    zh: "作者署名栏未检索到邮箱地址",
    en: "No author email addresses found in the byline",
  },
  "citation could not be verified": {
    zh: "参考文献无法核验",
    en: "Citation could not be verified",
  },
  "citation could not be verified (grey literature)": {
    zh: "参考文献无法核验（灰色文献）",
    en: "Citation could not be verified (grey literature)",
  },
  "citation not testable (offline mode)": {
    zh: "参考文献暂无法核验（离线模式）",
    en: "Citation not testable (offline mode)",
  },
  "some cited dois could not be checked against openalex": {
    zh: "部分引文 DOI 无法通过 OpenAlex 核查",
    en: "Some cited DOIs could not be checked against OpenAlex",
  },
  "data availability declared 'not applicable'": {
    zh: "数据可用性声明为“不适用”（not applicable）",
    en: "Data availability declared 'not applicable'",
  },
  "no data-availability section detected": {
    zh: "未检测到数据可用性声明章节",
    en: "No data-availability section detected",
  },
  "data-availability link does not resolve (confirmed dead)": {
    zh: "数据可用性链接已确认失效（死链）",
    en: "Data-availability link does not resolve (confirmed dead)",
  },
  "data-availability link could not be verified": {
    zh: "数据可用性链接暂无法核验",
    en: "Data-availability link could not be verified",
  },
  "grim-inconsistent percentage recognised in figure body": {
    zh: "图内识别出违反 GRIM 粒度的百分比数值",
    en: "GRIM-inconsistent percentage recognised in figure body",
  },
  "statistical descriptor recognised in figure body": {
    zh: "图内识别出统计描述文本",
    en: "Statistical descriptor recognised in figure body",
  },
  "prose percentages and table percentages disagree": {
    zh: "正文百分比与表格百分比不一致",
    en: "Prose percentages and table percentages disagree",
  },
  "figure region ocr recovered a numeric table-like grid": {
    zh: "图表区域 OCR 还原出类表格数值网格",
    en: "Figure region OCR recovered a numeric table-like grid",
  },
  "ocr figure table column has zero variance": {
    zh: "OCR 识别图表数据列方差为零",
    en: "OCR figure table column has zero variance",
  },
  "ocr figure numbers largely absent from companion source data": {
    zh: "OCR 识别图表数值在配套原始数据中大量缺失",
    en: "OCR figure numbers largely absent from companion Source Data",
  },
  "source data / si companions inventoried": {
    zh: "已完成配套原始数据/补充材料盘点",
    en: "Source Data / SI companions inventoried",
  },
  "no companion source data numbers to cross-check": {
    zh: "无配套原始数据数值可供交叉核对",
    en: "No companion Source Data numbers to cross-check",
  },
  "pdf table numbers largely absent from source data": {
    zh: "PDF 表格数值在原始数据中大量缺失",
    en: "PDF table numbers largely absent from Source Data",
  },
  "source data contains many numbers not seen in pdf tables": {
    zh: "原始数据包含大量未出现在 PDF 表格中的数值",
    en: "Source Data contains many numbers not seen in PDF tables",
  },
  "pdf tables and source data numeric overlap looks plausible": {
    zh: "PDF 表格与原始数据数值重合度正常",
    en: "PDF tables and Source Data numeric overlap looks plausible",
  },
  "source data si attached; pdf tables sparse": {
    zh: "已附带原始数据补充材料，但 PDF 提取表格较稀疏",
    en: "Source Data SI attached; PDF tables sparse",
  },
  "supplementary material referenced without companion files or external link": {
    zh: "正文提及补充材料但未附带文件或外部链接",
    en: "Supplementary material referenced without companion files or external link",
  },
  "workbook threaded comment contains manipulation keywords": {
    zh: "工作簿批注线索包含可疑篡改关键词",
    en: "Workbook threaded comment contains manipulation keywords",
  },
  "workbook contains non-empty threaded comment": {
    zh: "工作簿包含非空线索批注",
    en: "Workbook contains non-empty threaded comment",
  },
};

type TitleRule = readonly [RegExp, (...args: string[]) => string];

const ZH_FINDING_TITLE_RULES: readonly TitleRule[] = [
  // ---- Image forensics & duplication ----
  [
    /^Near-duplicate image detected \((.+?) secondary\)$/i,
    (_, algo) => `检测到近似重复图像（${localizeTechToken(algo, "zh")} 辅助通道）`,
  ],
  [
    /^Near-duplicate after (.+?) \(geometric pass\)$/i,
    (_, tf) => `几何变换（${localizeTechToken(tf, "zh")}）后检测到近似重复图像`,
  ],
  [
    /^Near-duplicate panel detected\s*\((.+?)\)$/i,
    (_, tf) => `检测到近似重复子图面板（${localizeTechToken(tf, "zh")}）`,
  ],
  [
    /^Identical image file reused (\d+) times across extractions$/i,
    (_, n) => `完全相同的图像文件在提取结果中被复用 ${n} 次`,
  ],
  [
    /^Cross-image local feature match(?:\s*\(([^)]+)\))?\s*\((\d+) RANSAC inliers\)$/i,
    (_, tf, n) =>
      tf
        ? `跨图像局部特征匹配（${localizeTechToken(tf, "zh")}，${n} 个 RANSAC 内点）`
        : `跨图像局部特征匹配（${n} 个 RANSAC 内点）`,
  ],
  [
    /^Panel-to-panel SIFT match \((\d+) inliers\)$/i,
    (_, n) => `子图间 SIFT 特征匹配（${n} 个内点）`,
  ],
  [
    /^Near-identical local image texture reused across images \((\d+) regions?\)$/i,
    (_, n) => `跨图像复用高度一致的局部纹理（${n} 个区域）`,
  ],
  [
    /^Rotated local image texture reused across images \((\d+) regions?,\s*([^)]+)\)$/i,
    (_, n, deg) => `跨图像复用旋转后的局部纹理（${n} 个区域，${deg}）`,
  ],
  [
    /^Similar local image texture reused across images \((\d+) regions?\)$/i,
    (_, n) => `跨图像复用相似局部纹理（${n} 个区域）`,
  ],
  [
    /^Image (\d+) on page (\d+) shows copy-move forgery \((\d+) cluster \/ (\d+) RANSAC inliers\)$/i,
    (_, img, pg, cl, inl) =>
      `第 ${pg} 页图 ${img} 检出复制粘贴伪造（${cl} 对平移簇 / ${inl} 个 RANSAC 内点）`,
  ],
  [
    /^Image (\d+) on page (\d+) has bimodal noise split \(([^ ]+) ratio=([^)]+)\)$/i,
    (_, img, pg, axis, ratio) =>
      `第 ${pg} 页图 ${img} 存在双峰噪声分裂（${localizeTechToken(axis, "zh")}方向比值=${ratio}）`,
  ],
  [
    /^Image (\d+) on page (\d+) has (\d+) block\(s\) with anomalous noise level$/i,
    (_, img, pg, k) => `第 ${pg} 页图 ${img} 有 ${k} 个区块噪声水平异常`,
  ],
  [
    /^Image (\d+) on page (\d+) looks like a synthesised figure \((\d+\/\d+) signals flagged\)$/i,
    (_, img, pg, sig) => `第 ${pg} 页图 ${img} 疑似合成图像（命中 ${sig} 项特征）`,
  ],
  [
    /^Image (\d+) on page (\d+) contains (\d+) bar\(s\) with extracted heights$/i,
    (_, img, pg, n) => `第 ${pg} 页图 ${img} 提取到 ${n} 根柱状图条形高度`,
  ],
  [
    /^Panels (\d+) and (\d+) in image (\d+) on page (\d+) are near-duplicates(?:\s*\(([^)]+)\))?\s*\(([^)]+)\)$/i,
    (_, a, b, img, pg, tf, metrics) =>
      `第 ${pg} 页图 ${img} 的子图 ${a} 与子图 ${b} 近似重复${tf ? `（${localizeTechToken(tf, "zh")}）` : ""}（${metrics}）`,
  ],
  [
    /^Cross-page (.+?) duplicate \(Hamming (\d+)\)$/i,
    (_, algo, d) => `跨页 ${localizeTechToken(algo, "zh")} 图像重复（汉明距离 ${d}）`,
  ],
  [
    /^Cross-paper image match \(pHash d=(\d+)\) vs «(.+)»$/i,
    (_, d, other) => `跨论文图像匹配（pHash 距离 d=${d}），对比文献《${other}》`,
  ],
  [
    /^Images (\d+) and (\d+) are visually near-duplicates \(SSIM=([^)]+)\)$/i,
    (_, a, b, score) => `图 ${a} 与图 ${b} 视觉近似重复（SSIM=${score}）`,
  ],
  [
    /^SSIM search truncated to the first (\d+) of (\d+) images$/i,
    (_, m, tot) => `SSIM 比对截断至前 ${m}/${tot} 张图像`,
  ],
  [
    /^image forensics:\s*(\d+) signal\(s\) across (\d+\/\d+) images;\s*risk=(.+)$/i,
    (_, s, imgs, r) => `图像取证汇总：在 ${imgs} 张图中检出 ${s} 项信号（风险分=${r}）`,
  ],
  [
    /^(\d+) photo-like images share AI-typical pixel dimensions \(([^)]+)\)\s*--\s*reviewer attention recommended$/i,
    (_, n, dims) => `${n} 张照片类图像具有典型 AI 生成分辨率（${dims}）— 建议人工复核`,
  ],
  [
    /^Embedded image (\d+) on page (\d+) contains AI generation metadata:\s*(.+)$/i,
    (_, idx, pg, labels) => `第 ${pg} 页嵌入图像 ${idx} 包含 AI 生成元数据：${labels}`,
  ],
  [
    /^Embedded image (\d+) on page (\d+) metadata contains AI-prompt tokens:\s*(.+)$/i,
    (_, idx, pg, toks) => `第 ${pg} 页嵌入图像 ${idx} 元数据包含 AI 提示词特征：${toks}`,
  ],
  [
    /^PDF metadata mentions known AI image generator\(s\):\s*(.+)$/i,
    (_, tools) => `PDF 元数据提及已知 AI 图像生成工具：${tools}`,
  ],
  [
    /^PDF metadata contains AI-prompt-style token\(s\):\s*(.+)$/i,
    (_, toks) => `PDF 元数据包含 AI 提示词风格标记：${toks}`,
  ],
  [
    /^Optional backend (.+?) signal$/i,
    (_, name) => `可选后端 ${name} 检出异常信号`,
  ],
  [
    /^PhotoHolmes\/(.+?) residual peak=([^ ]+) \(thr=([^)]+)\)$/i,
    (_, name, peak, thr) => `PhotoHolmes/${name} 残差峰值=${peak}（阈值=${thr}）`,
  ],
  [
    /^PhotoHolmes CLI '([^']+)' completed \(no score\)$/i,
    (_, name) => `PhotoHolmes CLI '${name}' 已完成（无评分）`,
  ],
  [
    /^PhotoHolmes CLI\/(.+?) peak=(.+)$/i,
    (_, name, peak) => `PhotoHolmes CLI/${name} 峰值=${peak}`,
  ],

  // ---- PDF metadata & structural forensics ----
  [
    /^PDF XMP metadata reveals image-editor touchup \((.+)\)$/i,
    (_, tools) => `PDF XMP 元数据暴露图像编辑软件修改痕迹（${tools}）`,
  ],
  [
    /^PDF producer\/creator name matches known paper-mill tools \((.+)\)$/i,
    (_, tools) => `PDF 生成器/创建工具命中已知论文工厂工具（${tools}）`,
  ],
  [
    /^PDF carries (\d+) incremental-save %%EOF revisions \(post-export edits\)$/i,
    (_, n) => `PDF 包含 ${n} 次增量保存 %%EOF 修订（导出后二次修改）`,
  ],
  [
    /^PDF contains (\d+) JavaScript \/ launch action\(s\)$/i,
    (_, n) => `PDF 包含 ${n} 个 JavaScript / 启动动作`,
  ],
  [
    /^PDF contains (\d+) embedded file\(s\)$/i,
    (_, n) => `PDF 包含 ${n} 个嵌入附件`,
  ],
  [
    /^PDF contains (\d+) suspicious embedded file\(s\)$/i,
    (_, n) => `PDF 包含 ${n} 个可疑嵌入附件`,
  ],
  [
    /^PDF carries (\d+) embedded file\(s\) totalling (\d+) bytes$/i,
    (_, n, bytes) => `PDF 携带 ${n} 个嵌入文件，总计 ${bytes} 字节`,
  ],
  [
    /^Implausible peer-review timeline: Accepted date \(([^)]+)\) precedes Received date \(([^)]+)\)$/i,
    (_, acc, rec) => `审稿时间线异常：录用日期（${acc}）早于收稿日期（${rec}）`,
  ],
  [
    /^Implausible peer-review timeline: Revised date \(([^)]+)\) precedes Received date \(([^)]+)\)$/i,
    (_, rev, rec) => `审稿时间线异常：修订日期（${rev}）早于收稿日期（${rec}）`,
  ],
  [
    /^Implausible peer-review timeline: accepted within (\d+) day\(s\) of submission$/i,
    (_, d) => `审稿时间线异常：投稿后仅 ${d} 天即录用`,
  ],
  [
    /^([A-Za-z]+) indicates a non-academic tool$/i,
    (_, field) => `${field} 字段指向非学术排版/编辑工具`,
  ],
  [
    /^Hidden adversarial AI-reviewer prompt injection \((.+)\)$/i,
    (_, mechs) => `隐藏对抗性 AI 审稿提示注入（${localizeCommaTokenList(mechs, "zh")}）`,
  ],
  [
    /^Substantial hidden\/stealth text \((\d+) chars;\s*(.+)\)$/i,
    (_, n, mechs) => `存在大量隐藏/隐形文本（${n} 字符；${localizeCommaTokenList(mechs, "zh")}）`,
  ],
  [
    /^Hidden\/stealth text detected \((.+)\)$/i,
    (_, mechs) => `检测到隐藏/隐形文本（${localizeCommaTokenList(mechs, "zh")}）`,
  ],
  [
    /^Opaque white rectangle occludes underlying raster image signal \(std=([^)]+)\)$/i,
    (_, std) => `不透明白色矩形遮挡底层光栅图像内容（std=${std}）`,
  ],
  [
    /^Severely clipped embedded image XObject \(([^;]+?) visible;\s*hidden std=([^)]+)\)$/i,
    (_, pct, std) => `嵌入图像 XObject 被严重裁剪（仅可见 ${pct}；隐藏区域 std=${std}）`,
  ],
  [
    /^Same embedded image XObject \(xref=(\d+)\) reused with different clip windows$/i,
    (_, xref) => `同一嵌入图像对象（xref=${xref}）以不同裁剪窗口被重复使用`,
  ],
  [
    /^Duplicated shifted\/baseline-adjusted vector spectrum \(r=([^,]+),\s*lag=([^)]+)\)$/i,
    (_, r, lag) => `检测到平移/基线校正后的重复矢量谱图（r=${r}，偏移=${lag}）`,
  ],
  [
    /^Duplicated vector data curve \/ spectrum \(RMS=([^,]+),\s*residual r=([^)]+)\)$/i,
    (_, rms, r) => `检测到重复矢量数据曲线/谱图（RMS=${rms}，残差 r=${r}）`,
  ],

  // ---- Statistical consistency & clinical integrity ----
  [
    /^statcheck: reported p inconsistent with ([^=]+)=([^ ]+) \(computed p≈([^)]+)\)(?:\s*\(decision error: significance reverses at alpha=\.05\))?$/i,
    (full, stat, val, pcomp) => {
      const rev = /decision error/i.test(full)
        ? "（显著性反转：在 α=0.05 处结论翻转）"
        : "";
      return `statcheck：报告的 p 值与 ${stat}=${val} 不一致（复算 p≈${pcomp}）${rev}`;
    },
  ],
  [
    /^Table ([^:]+): (\d+) summary-stat recompute mismatch\(es\) \(Welch t \/ ANOVA F\)$/i,
    (_, tid, n) => `表 ${tid}：${n} 处汇总统计量复算不一致（Welch t / ANOVA F）`,
  ],
  [
    /^Table ([^:]+): (\d+) reported t\/p pair\(s\) inconsistent with recomputed p$/i,
    (_, tid, n) => `表 ${tid}：${n} 组报告的 t/p 值与复算 p 值不一致`,
  ],
  [
    /^Table (\d+) row (\d+): reported SD ([^ ]+) impossible for binary proportion ([^ ]+) at N=(\d+) \(DEBIT;\s*expected SD≈([^)]+)\)$/i,
    (_, t, r, sd, prop, n, exp) =>
      `表 ${t} 第 ${r} 行：二分类比例 ${prop}（N=${n}）下报告的标准差 SD=${sd} 在数学上不可能（DEBIT；预期 SD≈${exp}）`,
  ],
  [
    /^Table (\d+) row (\d+): reported SD ([^ ]+) (.+?) for mean ([^ ]+) on scale (\[[^\]]+\]) at N=(\d+) \(GRIMMER\)$/i,
    (_, t, r, sd, reason, mean, scale, n) =>
      `表 ${t} 第 ${r} 行：量表 ${scale}、N=${n}、均值 ${mean} 下报告 SD=${sd} 违反 GRIMMER 检验（${reason}）`,
  ],
  [
    /^Table (\d+) column '([^']+)' value ([^ ]+) fails GRIM test for N=(\d+) \(decimals=(\d+)\)$/i,
    (_, t, col, val, n, dec) =>
      `表 ${t}「${col}」列数值 ${val} 未通过 GRIM 粒度检验（N=${n}，${dec} 位小数）`,
  ],
  [
    /^Table (\d+) column '([^']+)': (\d+) inline k \(%\) cells disagree with N=(\d+)$/i,
    (_, t, col, cnt, n) => `表 ${t}「${col}」列有 ${cnt} 个 k (%) 单元格与样本量 N=${n} 矛盾`,
  ],
  [
    /^Table (\d+) column '([^']+)' value ([^%]+)% does not correspond to a whole number of N=(\d+) cases$/i,
    (_, t, col, pct, n) => `表 ${t}「${col}」列百分比 ${pct}% 无法对应样本量 N=${n} 下的整数例数`,
  ],
  [
    /^Table (\d+) column '([^']+)' row (\d+): count (\d+) exceeds group sample size N=(\d+)$/i,
    (_, t, col, r, k, n) => `表 ${t}「${col}」列第 ${r} 行：频数 ${k} 超过组样本量 N=${n}`,
  ],
  [
    /^Table (\d+) column '([^']+)' row (\d+): inline (.+?) fails GRIMMER at N=(\d+)$/i,
    (_, t, col, r, cell, n) =>
      `表 ${t}「${col}」列第 ${r} 行：内联数值 ${cell} 未通过 GRIMMER 检验（N=${n}）`,
  ],
  [
    /^p-value pile-up near \.05:\s*(\d+\/\d+) exact p in \(([^\]]+)\] \(binomial p=([^)]+)\)$/i,
    (_, frac, band, pb) =>
      `p 值在 0.05 临界值附近异常堆积：${frac} 个精确 p 值落入 (${band}]（二项检验 p=${pb}）`,
  ],
  [
    /^Table (\d+) correlation-like matrix is not positive semi-definite \(λ_min=([^)]+)\)$/i,
    (_, t, ev) => `表 ${t} 相关系数矩阵非半正定（λ_min=${ev}）`,
  ],
  [
    /^Mean ([^ ]+) outside declared scale (\[[^\]]+\]) \(n=(\d+)\)$/i,
    (_, mean, scale, n) => `均值 ${mean} 超出声明量表范围 ${scale}（n=${n}）`,
  ],
  [
    /^SD=([^ ]+) impossible \(max≈([^)]+)\) for M=([^,]+),\s*n=(\d+) on declared scale (.+)$/i,
    (_, sd, maxSd, mean, n, scale) =>
      `SD=${sd} 在数学上不可能（最大允许≈${maxSd}；均值 M=${mean}，n=${n}，量表 ${scale}）`,
  ],
  [
    /^Impossible ([A-Za-z]+) confidence interval:\s*([A-Za-z]+)=([^ ]+) outside 95% CI \(([^)]+)\)$/i,
    (_, m1, m2, est, ci) => `${m1} 置信区间不可能：${m2}=${est} 落在 95% CI (${ci}) 之外`,
  ],
  [
    /^Asymmetric log-scale 95% CI for ([A-Za-z]+)=([^ ]+) \(([^)]+)\);\s*geometric midpoint=(.+)$/i,
    (_, m, est, ci, mid) => `${m}=${est} 的 95% CI (${ci}) 对数尺度不对称（预期几何中点=${mid}）`,
  ],
  [
    /^([A-Za-z]+) 95% CI \(([^)]+)\) contradicts reported p ([<>=≤≥]+) ([^ ]+) \(Wald p ≈ ([^)]+)\)$/i,
    (_, m, ci, op, p, pw) => `${m} 95% CI (${ci}) 与报告的 p ${op} ${p} 矛盾（Wald 复算 p ≈ ${pw}）`,
  ],
  [
    /^Percentage arithmetic error:\s*(\d+\/\d+) reported as ([^%]+)% \(expected ([^%]+)%\)$/i,
    (_, frac, rep, exp) => `百分比算术错误：${frac} 报告为 ${rep}%（应为 ${exp}%）`,
  ],
  [
    /^Carlisle baseline test: implausibly identical RCT Table 1 arms \(Stouffer P=([^,]+),\s*k=(\d+)\)$/i,
    (_, p, k) => `Carlisle 基线检验：RCT 表 1 各组基线过于相似（Stouffer P=${p}，k=${k}）`,
  ],
  [
    /^Carlisle baseline test: implausibly imbalanced RCT Table 1 arms \(Stouffer P=([^,]+),\s*k=(\d+)\)$/i,
    (_, p, k) => `Carlisle 基线检验：RCT 表 1 各组基线严重失衡（Stouffer P=${p}，k=${k}）`,
  ],
  [
    /^CONSORT flow arithmetic error:\s*(\d+) assessed - (\d+) excluded = (\d+) != (\d+) randomized$/i,
    (_, a, e, exp, r) => `CONSORT 流程图人数计算错误：评估 ${a} − 排除 ${e} = ${exp} ≠ 随机入组 ${r}`,
  ],
  [
    /^Table component counts sum to (\d+) != Total (\d+) in (.+)$/i,
    (_, s, tot, col) => `「${col}」列分项计数之和（${s}）与总计 Total=${tot} 不一致`,
  ],
  [
    /^Exhaustive category counts \(([^)]+)\) do not sum to N=(\d+) in (.+)$/i,
    (_, pair, n, col) => `「${col}」列互斥分类计数（${pair}）之和不等于总样本量 N=${n}`,
  ],
  [
    /^Prose percentage\(s\) disagree with table values for (\d+) labelled row\(s\)$/i,
    (_, n) => `${n} 个标注行的正文百分比与表格数值不一致`,
  ],
  [
    /^Forest plot on page (\d+): drawn whiskers disagree with printed CIs about crossing the null line \(row\(s\) ([^)]+)\)$/i,
    (_, pg, rows) => `第 ${pg} 页森林图：绘制误差线与印制 CI 是否跨越无效线不一致（第 ${rows} 行）`,
  ],
  [
    /^Forest plot detected on page (\d+) \(confidence ([^,]+),\s*(\d+) numeric row\(s\)\)$/i,
    (_, pg, conf, rows) => `第 ${pg} 页检测到森林图（置信度 ${conf}，${rows} 个数值行）`,
  ],
  [
    /^Forest-plot scan:\s*(\d+) plot\(s\) detected,\s*(\d+) numeric row\(s\) parsed$/i,
    (_, p, r) => `森林图扫描：检测到 ${p} 幅森林图，解析出 ${r} 个数值行`,
  ],
  [
    /^Forest plot row (\d+) on page (\d+): estimate ([^ ]+) outside printed CI (\[[^\]]+\])$/i,
    (_, r, pg, est, ci) => `第 ${pg} 页森林图第 ${r} 行：效应估计值 ${est} 落在印制 CI ${ci} 之外`,
  ],
  [
    /^Forest plot row (\d+) on page (\d+): CI (\[[^\]]+\]) asymmetric around estimate ([^ ]+) \((log|linear) deviation ([^ ]+) > ([^)]+)\)$/i,
    (_, r, pg, ci, est, axis, dev, tol) =>
      `第 ${pg} 页森林图第 ${r} 行：CI ${ci} 相对估计值 ${est} 不对称（${axis === "log" ? "对数" : "线性"}偏差 ${dev} > ${tol}）`,
  ],

  // ---- Table relationships, stats, highlight, forensics, source data & xlsx ----
  [
    /^Excel-style fabricated numeric patterns span (\d+) tables \((\d+) signals\)$/i,
    (_, t, s) => `跨 ${t} 张表格检测到类 Excel 伪造数值模式（共 ${s} 项信号）`,
  ],
  [
    /^table forensics:\s*(\d+) signal\(s\) across (\d+) table\(s\);\s*risk=(.+)$/i,
    (_, s, t, r) => `表格取证汇总：在 ${t} 张表中检出 ${s} 项信号（风险分=${r}）`,
  ],
  [
    /^table highlight focus:\s*(\d+) marked cell\(s\) across (\d+) table\(s\)(?:;\s*(\d+) yellow-like)?$/i,
    (_, c, t, y) =>
      `表格高亮聚焦：在 ${t} 张表中发现 ${c} 个高亮标记单元格${y ? `（其中 ${y} 个为黄色系）` : ""}`,
  ],
  [
    /^audited metadata for (\d+) data file\(s\)$/i,
    (_, n) => `已完成 ${n} 个数据文件的元数据审计`,
  ],
  [
    /^(\d+) numeric row pattern\(s\) reused across multiple tables\/sheets$/i,
    (_, n) => `${n} 组数值行模式在多张表格/工作表间重复复用`,
  ],
  [
    /^(\d+) spreadsheet files share identical creator\/created fingerprint$/i,
    (_, n) => `${n} 个电子表格文件共享完全一致的创建者/创建时间指纹`,
  ],
  [
    /^Spreadsheet '([^']+)' has inverted timestamps \(created ([^ ]+) > modified ([^)]+)\)$/i,
    (_, f, cr, mo) => `电子表格「${f}」时间戳倒置（创建时间 ${cr} > 修改时间 ${mo}）`,
  ],
  [
    /^Spreadsheet '([^']+)' contains (hidden|veryHidden|very hidden) worksheet '([^']+)' with (\d+) non-empty cell\(s\)$/i,
    (_, f, st, sh, n) =>
      `电子表格「${f}」包含${st.toLowerCase().includes("very") ? "深度隐藏" : "隐藏"}工作表「${sh}」（含 ${n} 个非空单元格）`,
  ],
  [
    /^Spreadsheet '([^']+)' contains hidden rows\/columns \((\d+) row\(s\),\s*(\d+) col\(s\)\)$/i,
    (_, f, r, c) => `电子表格「${f}」包含隐藏行列（${r} 行、${c} 列）`,
  ],
  [
    /^Text layer has (\d+) repeated multi-number row\(s\) \(table-like duplicate signal\)$/i,
    (_, n) => `文本层检出 ${n} 组重复多数值行（类表格重复信号）`,
  ],
  [
    /^(.+?) and (.+?) reuse the same (\d+)-value numeric sequence$/i,
    (_, a, b, w) => `${formatTableInScopeZh(a)} 与 ${formatTableInScopeZh(b)} 复用了相同的 ${w} 项数值序列`,
  ],
  [
    /^(.+?) and (.+?) show cross-table fixed offset$/i,
    (_, a, b) => `${formatTableInScopeZh(a)} 与 ${formatTableInScopeZh(b)} 存在跨表固定偏移`,
  ],
  [
    /^(.+?) and (.+?) show cross-table partial fixed offset$/i,
    (_, a, b) => `${formatTableInScopeZh(a)} 与 ${formatTableInScopeZh(b)} 存在跨表部分固定偏移`,
  ],
  [
    /^(.+?) and (.+?) show cross-table repeated values$/i,
    (_, a, b) => `${formatTableInScopeZh(a)} 与 ${formatTableInScopeZh(b)} 存在跨表重复数值`,
  ],
  [
    /^(.+?) and (.+?) show cross-table matching decimal tails$/i,
    (_, a, b) => `${formatTableInScopeZh(a)} 与 ${formatTableInScopeZh(b)} 存在跨表小数尾数一致`,
  ],
  [
    /^(.+?) columns '([^']+)', '([^']+)', and '([^']+)' show an additive relationship$/i,
    (_, lbl, c1, c2, c3) =>
      `${formatTableInScopeZh(lbl)}「${c1}」、「${c2}」与「${c3}」列存在精确加法关系`,
  ],
  [
    /^(.+?) columns '([^']+)', '([^']+)', and '([^']+)' show a subtractive relationship$/i,
    (_, lbl, c1, c2, c3) =>
      `${formatTableInScopeZh(lbl)}「${c1}」、「${c2}」与「${c3}」列存在精确减法关系`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' have a fixed offset$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列存在固定偏移`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' have a partial fixed offset$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列存在部分固定偏移`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' have a fixed ratio$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列存在固定比例关系`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' have a high duplicate rate$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列重复率异常偏高`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' are mirror-symmetric$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列呈镜像对称`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' have matching decimal tails$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列小数尾数一致`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' show integer-shift decimal-tail reuse$/i,
    (_, lbl, c1, c2) => `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列存在整数平移且小数尾数复用`,
  ],
  [
    /^(.+?) columns '([^']+)' and '([^']+)' show integer-part digit-change decimal-tail reuse$/i,
    (_, lbl, c1, c2) =>
      `${formatTableInScopeZh(lbl)}「${c1}」与「${c2}」列存在整数位单数字改写且小数尾数复用`,
  ],
  [
    /^(.+?) columns (.+?) are identical parallel replicates \(zero scatter\)$/i,
    (_, lbl, cols) => `${formatTableInScopeZh(lbl)} ${cols} 列为完全一致的平行重复（零离散）`,
  ],
  [
    /^(.+?) columns (.+?) share identical replicate values$/i,
    (_, lbl, cols) => `${formatTableInScopeZh(lbl)} ${cols} 列共享完全相同的重复测定值`,
  ],
  [
    /^(.+?) columns (.+?) show multi-column high duplicate rate$/i,
    (_, lbl, cols) => `${formatTableInScopeZh(lbl)} ${cols} 列呈现多列高重复率`,
  ],
  [
    /^(.+?) highlighted columns '([^']+)' and '([^']+)' have fixed offset (.+)$/i,
    (_, lbl, c1, c2, off) =>
      `${formatTableInScopeZh(lbl)}高亮列「${c1}」与「${c2}」存在固定偏移 ${off}`,
  ],
  [
    /^(.+?) highlighted column '([^']+)' repeats value ([^ ]+) in (\d+\/\d+) marked cells$/i,
    (_, lbl, col, val, frac) =>
      `${formatTableInScopeZh(lbl)}高亮列「${col}」在 ${frac} 个标记单元格中重复出现数值 ${val}`,
  ],
  [
    /^(.+?) highlighted column '([^']+)' has zero variance among marked cells$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}高亮列「${col}」标记单元格方差为零`,
  ],
  [
    /^(.+?) highlighted column '([^']+)' forms an arithmetic progression$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}高亮列「${col}」构成等差数列`,
  ],
  [
    /^(.+?): (\d+) highlighted cell\(s\)(?: \((\d+) yellow-like\))?$/i,
    (_, lbl, n, y) =>
      `${formatTableInScopeZh(lbl)}：${n} 个高亮单元格${y ? `（其中 ${y} 个为黄色系）` : ""}`,
  ],
  [
    /^(.+?) column '([^']+)' contains zero standard deviation entries$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列包含零标准差条目`,
  ],
  [
    /^(.+?) column '([^']+)' has constant standard deviation$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列标准差恒定不变`,
  ],
  [
    /^(.+?) column '([^']+)' has zero variance$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列方差为零`,
  ],
  [
    /^(.+?) column '([^']+)' has improbable repeated values$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列存在极低概率重复数值`,
  ],
  [
    /^(.+?) column '([^']+)' forms an arithmetic (?:progression|sequence)$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列构成等差数列`,
  ],
  [
    /^(.+?) column '([^']+)' forms a near-perfect arithmetic progression$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列构成近似严格等差数列`,
  ],
  [
    /^(.+?) column '([^']+)' shows a dominant repeated spacing$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列存在主导重复步长`,
  ],
  [
    /^(.+?) column '([^']+)' mixes decimal precision levels$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列混杂多种小数精度`,
  ],
  [
    /^(.+?) column '([^']+)' shows terminal digit concentration$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列末位数字异常集中`,
  ],
  [
    /^(.+?) column '([^']+)' shows terminal digit pair concentration$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列末位数字对异常集中`,
  ],
  [
    /^(.+?) column '([^']+)' ones digit mirrors first decimal digit$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列个位数字与小数第一位呈镜像关系`,
  ],
  [
    /^(.+?) column '([^']+)' violates Benford's law$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列违背本福特定律`,
  ],
  [
    /^(.+?) column '([^']+)' has suspiciously truncated tails$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列分布尾部疑似异常截断`,
  ],
  [
    /^(.+?) column '([^']+)' shows round-number \/ last-digit bias$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列存在整数舍入/末位数字偏差`,
  ],
  [
    /^(.+?) column '([^']+)' shows statistically improbable terminal digits$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列末位数字分布极低概率`,
  ],
  [
    /^(.+?) column '([^']+)' has statistically improbable duplicate values$/i,
    (_, lbl, col) => `${formatTableInScopeZh(lbl)}「${col}」列存在统计极低概率重复值`,
  ],
  [
    /^(.+?) has statistically improbable duplicate values across columns$/i,
    (_, lbl) => `${formatTableInScopeZh(lbl)}跨列存在统计极低概率重复值`,
  ],
  [
    /^(.+?) shows statistically improbable terminal digits \(pooled across columns\)$/i,
    (_, lbl) => `${formatTableInScopeZh(lbl)}末位数字分布极低概率（跨列汇总）`,
  ],
  [
    /^(.+?) has (\d+) near-duplicate row pair\(s\)$/i,
    (_, lbl, n) => `${formatTableInScopeZh(lbl)}包含 ${n} 对近似重复行`,
  ],
  [
    /^(.+?) has (\d+) duplicate row group\(s\)$/i,
    (_, lbl, n) => `${formatTableInScopeZh(lbl)}包含 ${n} 组重复行`,
  ],
  [
    /^SI Source Data for (.+?) poorly aligns with PDF table numbers$/i,
    (_, fig) => `补充材料 ${fig} 的原始数据与 PDF 表格数值一致性较差`,
  ],

  // ---- XLSX XML & formula forensics ----
  [
    /^Hardcoded value ([^ ]+) overrides formula column ([A-Z]+) at (.+)$/i,
    (_, val, col, ref) => `${ref} 单元格硬编码数值 ${val} 覆盖了公式列 ${col}`,
  ],
  [
    /^Hardcoded value ([^ ]+) overrides formula row (\d+) at (.+)$/i,
    (_, val, r, ref) => `${ref} 单元格硬编码数值 ${val} 覆盖了公式行第 ${r} 行`,
  ],
  [
    /^Random-number generator formula at (.+)$/i,
    (_, ref) => `${ref} 单元格包含随机数生成公式`,
  ],
  [
    /^Suspicious hardcoded fudge-factor constant \(([^)]+)\) in formula at (.+)$/i,
    (_, c, ref) => `${ref} 公式中包含可疑硬编码微调常数（${c}）`,
  ],
  [
    /^Cached value \(([^)]+)\) disagrees with evaluated formula \(([^)]+)\) at (.+)$/i,
    (_, cached, comp, ref) => `${ref} 缓存值（${cached}）与公式计算结果（${comp}）不一致`,
  ],
  [
    /^calcChain\.xml edit-order disorder in ([^ ]+) \((\d+) row\(s\) jumped up to (\d+) positions\)$/i,
    (_, target, rows, jump) =>
      `${target} 的 calcChain.xml 编辑顺序异常（${rows} 行跳转多达 ${jump} 位）`,
  ],
  [
    /^(hidden|veryHidden|very hidden) worksheet '([^']+)' contains (\d+) numeric cells$/i,
    (_, st, sh, n) =>
      `${st.toLowerCase().includes("very") ? "深度隐藏" : "隐藏"}工作表「${sh}」包含 ${n} 个数值单元格`,
  ],
  [
    /^Hidden row\(s\) containing numeric data in '([^']+)' \((\d+) rows\)$/i,
    (_, sh, n) => `工作表「${sh}」包含含数值的隐藏行（${n} 行）`,
  ],
  [
    /^Hidden column\(s\) containing numeric data in '([^']+)' \(([^)]+)\)$/i,
    (_, sh, cols) => `工作表「${sh}」包含含数值的隐藏列（${cols}）`,
  ],
  [
    /^Cell comment at (.+?) contains manipulation keywords$/i,
    (_, ref) => `${ref} 单元格批注包含可疑篡改关键词`,
  ],
  [
    /^Non-empty cell comment at (.+)$/i,
    (_, ref) => `${ref} 存在非空单元格批注`,
  ],
  [
    /^Raw Excel replicates for '([^']+)' disagree with reported PDF summary \(([^)]+)\)$/i,
    (_, grp, sum) => `「${grp}」的 Excel 原始重复数据与 PDF 报告汇总值（${sum}）不一致`,
  ],

  // ---- Bio-reagents ----
  [
    /^Misidentified cell line '([^']+)' \(([^)]+)\)(.*)$/i,
    (_, name, tbl, note) =>
      `误认/污染细胞系「${name}」（${tbl}）${note.trim() ? ` ${note.trim()}` : ""}`,
  ],
  [
    /^Invalid non-nucleotide letter\(s\) \[([^\]]+)\] in reagent sequence \(([^)]+)\)$/i,
    (_, bad, tgt) => `试剂序列中存在非法非核苷酸字符 [${bad}]（靶点：${tgt}）`,
  ],
  [
    /^Identical nucleotide sequence assigned to multiple targets:\s*(.+)$/i,
    (_, tgts) => `完全相同的核苷酸序列被分配给多个靶点：${tgts}`,
  ],
  [
    /^Identical Forward and Reverse primer sequence for (.+)$/i,
    (_, tgt) => `靶点 ${tgt} 的正向与反向引物序列完全相同`,
  ],
  [
    /^Extreme homopolymer run \(([^)]+)\) in nucleotide reagent \(([^)]+)\)$/i,
    (_, run, tgt) => `核苷酸试剂存在极端同聚物重复（${run}，靶点：${tgt}）`,
  ],
  [
    /^Extreme GC content \(([^)]+)\) in (\d+)-nt primer \(([^)]+)\)$/i,
    (_, gc, len, tgt) => `${len}-nt 引物 GC 含量极端异常（${gc}，靶点：${tgt}）`,
  ],

  // ---- Text, authorship, citations & compliance ----
  [
    /^Excess post-2023 LLM vocabulary burst \((\d+) distinct markers,\s*([^)]+)\)$/i,
    (_, n, dens) => `2023 年后高频 LLM 特征词汇爆发（${n} 个不同词汇，${dens.replace("/1k words", "/千词")}）`,
  ],
  [
    /^Placeholder token '([^']+)' found in paper text$/i,
    (_, tok) => `论文正文中检测到占位符标记「${tok}」`,
  ],
  [
    /^Chatbot-like disclaimer \('([^']+)'\) in paper text$/i,
    (_, ph) => `论文正文中检测到类聊天机器人免责声明（'${ph}'）`,
  ],
  [
    /^Citation looks broken or placeholder \(([^)]+)\)$/i,
    (_, lbl) => `引文疑似残缺或占位符（${lbl}）`,
  ],
  [
    /^Template-phrase pattern:\s*(.+)$/i,
    (_, reason) => `模板短语模式：${reason}`,
  ],
  [
    /^Duplicated paragraph across blocks: same ~(\d+)-token text appears (\d+) times$/i,
    (_, toks, n) => `跨文本块段落重复：约 ${toks} 词片段重复出现 ${n} 次`,
  ],
  [
    /^Copy-paste loop inside a single block \((\d+) repetitions of a (\d+)-gram\)$/i,
    (_, reps, gram) => `单段内出现复制粘贴循环（同一 ${gram}-gram 重复 ${reps} 次）`,
  ],
  [
    /^Document contains (\d+) distinct tortured phrase\(s\) \((\d+) total occurrences\)$/i,
    (_, d, t) => `全文检出 ${d} 种扭曲短语（累计出现 ${t} 次）`,
  ],
  [
    /^Document uses (\d+) tortured\/non-standard section heading\(s\) common in paper-mill output$/i,
    (_, n) => `文档使用 ${n} 个论文工厂常见的扭曲/非标准章节标题`,
  ],
  [
    /^(\d+) author email\(s\) use a disposable mail domain$/i,
    (_, n) => `${n} 个作者邮箱使用一次性临时邮箱域名`,
  ],
  [
    /^(\d+) of (\d+) author emails use a free-mail domain$/i,
    (_, f, tot) => `${tot} 个作者邮箱中有 ${f} 个使用免费公共邮箱`,
  ],
  [
    /^Majority of author emails \((\d+\/\d+)\) share free-mail domain \(([^)]+)\)$/i,
    (_, frac, dom) => `多数作者邮箱（${frac}）共用同一免费邮箱域名（${dom}）`,
  ],
  [
    /^(\d+)(?: distinct)? free-mail author address\(es\) \(([^)]+)\)\s*--\s*common in paper-mill \/ low-control corresponding-author patterns$/i,
    (_, n, ex) => `${n} 个免费邮箱作者地址（${ex}）— 论文工厂/低管控通讯作者常见模式`,
  ],
  [
    /^(\d+) author\(s\) list 3\+ affiliation indices\s*--\s*affiliation stacking seen in paper-mill bylines$/i,
    (_, n) => `${n} 位作者挂名 3 个以上机构编号 — 论文工厂署名常见机构堆砌模式`,
  ],
  [
    /^Retracted article with thin peer-review roster \((\d+) named reviewer\(s\)\)\s*--\s*consistent with peer-review manipulation investigations$/i,
    (_, n) => `已撤稿文章且具名审稿人极少（仅 ${n} 名）— 与审稿操纵调查特征一致`,
  ],
  [
    /^(\d+) authors but only (\d+) distinct affiliation\(s\) \(ratio ([^)]+)\)\s*--\s*possible paper-mill co-authorship pattern$/i,
    (_, a, aff, r) => `${a} 位作者仅对应 ${aff} 个机构（比例 ${r}）— 疑似论文工厂合著模式`,
  ],
  [
    /^Missing compliance statement:\s*(.+)$/i,
    (_, label) => `缺失合规声明：${localizeTechToken(label.replace(/\s+/g, "_"), "zh")}`,
  ],
  [
    /^Malformed or placeholder ([^ ]+) registration ID:\s*(.+)$/i,
    (_, reg, id) => `${reg} 注册编号格式异常或为占位符：${id}`,
  ],
  [
    /^Data-availability red flag:\s*(.+)$/i,
    (_, cat) => `数据可用性风险标记：${localizeTechToken(cat, "zh")}`,
  ],
  [
    /^Reference cites a retracted work \(DOI ([^)]+)\)$/i,
    (_, doi) => `参考文献引用了已撤稿文献（DOI ${doi}）`,
  ],
  [
    /^Reference list contains (\d+) malformed or placeholder DOI\(s\)$/i,
    (_, n) => `参考文献列表包含 ${n} 个格式错误或占位符 DOI`,
  ],
  [
    /^Reference list contains (\d+) impossible publication year\(s\)$/i,
    (_, n) => `参考文献列表包含 ${n} 个不可能的发表年份`,
  ],
  [
    /^Reference list contains (\d+) reversed\/impossible page range\(s\)$/i,
    (_, n) => `参考文献列表包含 ${n} 个倒置/不可能的页码范围`,
  ],
  [
    /^Reference list mixes (\d+) distinct styles \(([^)]+)\)$/i,
    (_, n, styles) => `参考文献列表混用 ${n} 种不同引文格式（${styles}）`,
  ],
  [
    /^Extreme self-citation ratio:\s*(\d+\/\d+) \(([^)]+)\) references match byline surname\(s\)$/i,
    (_, frac, pct) => `自引比例极端偏高：${frac}（${pct}）条引文匹配署名作者姓氏`,
  ],
  [
    /^Exact duplicate reference entry appears (\d+) times$/i,
    (_, n) => `完全重复的参考文献条目共出现 ${n} 次`,
  ],
  [
    /^Exact duplicate reference:\s*(.+?) appears (\d+) times$/i,
    (_, key, n) => `完全重复的参考文献：${key} 共出现 ${n} 次`,
  ],
  [
    /^Duplicate reference:\s*(.+?) appears with conflicting metadata \(([^)]+)\)$/i,
    (_, key, conflict) => `重复参考文献：${key} 元数据存在冲突（${conflict}）`,
  ],
  [
    /^Citation '([^']+)' does not match the top Crossref hit$/i,
    (_, snip) => `引文「${snip}」与 Crossref 最佳检索结果不匹配`,
  ],
  [
    /^sub-detector (.+?) failed$/i,
    (_, name) => `子检测器 ${getDetectorLabel(name, "zh")} 执行失败`,
  ],
  [
    /^([a-z0-9_]+) crashed$/i,
    (_, name) => `检测器 ${getDetectorLabel(name, "zh")} 运行异常中断`,
  ],
];

export function localizeFindingTitle(title: string, lang: UiLanguage): string {
  const raw = (title ?? "").trim();
  if (!raw) {
    return "";
  }
  const exact = EXACT_FINDING_TITLES[raw.toLowerCase()];
  if (exact) {
    return exact[lang];
  }

  if (lang === "en") {
    // Normalize bare snake_case tokens after colons (e.g. `Data-availability red flag: vague_availability`)
    return raw
      .replace(
        /^(Data-availability red flag:\s*)([a-z0-9_]+)$/i,
        (_, pfx: string, tok: string) => `${pfx}${localizeTechToken(tok, "en")}`,
      )
      .replace(/\s+--\s+/g, " — ");
  }

  for (const [pattern, formatter] of ZH_FINDING_TITLE_RULES) {
    const match = pattern.exec(raw);
    if (match) {
      return formatter(...match);
    }
  }

  return raw;
}

/* -------------------------------------------------------------------------- */
/* 5. Finding detail localizer                                                */
/* -------------------------------------------------------------------------- */

function isJsonLike(value: string): boolean {
  const trimmed = value.trim();
  return (
    (trimmed.startsWith("{") && (trimmed.endsWith("}") || trimmed.includes('":'))) ||
    (trimmed.startsWith("[") && trimmed.endsWith("]"))
  );
}

interface QuoteStash {
  readonly text: string;
  readonly suffix: string;
}

function splitTrailingQuote(detail: string, lang: UiLanguage): QuoteStash {
  // Preserve verbatim manuscript quotes untouched (`First match: "..."`, `First instance: "..."`, `Excerpt: "..."`, `Context: "..."`)
  const quoteMatch =
    /\s*(First match|First instance|Excerpt|Context):\s*("[\s\S]*")$/i.exec(detail);
  if (!quoteMatch) {
    return { text: detail, suffix: "" };
  }
  const labelRaw = quoteMatch[1].toLowerCase();
  const quote = quoteMatch[2];
  const labelZh =
    labelRaw === "first match"
      ? "首次命中"
      : labelRaw === "first instance"
        ? "首次出现"
        : labelRaw === "excerpt"
          ? "摘录"
          : "上下文";
  const prefix = detail.slice(0, quoteMatch.index).trimEnd();
  const suffix =
    lang === "zh" ? ` ${labelZh}：${quote}` : ` ${quoteMatch[1]}: ${quote}`;
  return { text: prefix, suffix };
}

const ZH_FINDING_DETAIL_RULES: readonly TitleRule[] = [
  // ---- image_dup ----
  [
    /^Image p(\d+) \(page (\d+)\) and p(\d+) \(page (\d+)\) share (pHash|aHash|dHash|wHash) distance (\d+) \(≤(\d+)\)\.?$/i,
    (_, i, pa, j, pb, algo, d, thr) =>
      `图 p${i}（第 ${pa} 页）与图 p${j}（第 ${pb} 页）的 ${localizeTechToken(algo, "zh")} 汉明距离为 ${d}（≤${thr}）。`,
  ],
  [
    /^Image p(\d+) \(page (\d+)\) and p(\d+) \(page (\d+)\) share ([A-Za-z0-9_]+) distance (\d+) \(≤(\d+) secondary band\)\.?$/i,
    (_, i, pa, j, pb, algo, d, thr) =>
      `图 p${i}（第 ${pa} 页）与图 p${j}（第 ${pb} 页）的 ${localizeTechToken(algo, "zh")} 距离为 ${d}（≤${thr} 辅助阈值带）。`,
  ],
  [
    /^Image p(\d+) \(page (\d+)\) and p(\d+) \(page (\d+)\) match at pHash distance (\d+) after geometric transform \(A:([^ ]+) vs B:([^;]+);\s*≤(\d+)\)\. Consistent with flipped\/rotated panel reuse\.?$/i,
    (_, i, pa, j, pb, d, ta, tb, thr) =>
      `图 p${i}（第 ${pa} 页）与图 p${j}（第 ${pb} 页）在几何变换（A:${localizeTechToken(ta, "zh")} 对比 B:${localizeTechToken(tb, "zh")}）后 pHash 距离为 ${d}（≤${thr}），符合翻转/旋转子图复用特征。`,
  ],
  [
    /^Image p(\d+) \(page (\d+)\) cell (\([^)]+\)) and p(\d+) \(page (\d+)\) cell (\([^)]+\)) share tile aHash distance (\d+) \(≤(\d+)\)\. Consistent with reused panel\/gel\/texture fragments.*$/i,
    (_, i, pa, ca, j, pb, cb, d, thr) =>
      `图 p${i}（第 ${pa} 页）网格 ${ca} 与图 p${j}（第 ${pb} 页）网格 ${cb} 的分块 aHash 距离为 ${d}（≤${thr}），符合整图哈希难以捕获的局部子图/凝胶条带/纹理复用特征。`,
  ],
  [
    /^Lower-figure strip on p(\d+) \(page (\d+),\s*y=([^)]+)\) matches p(\d+) \(page (\d+),\s*y=([^)]+)\) at aHash distance (\d+) \(≤(\d+)\)\..*$/i,
    (_, i, pa, ya, j, pb, yb, d, thr) =>
      `图 p${i}（第 ${pa} 页，y=${ya}）与图 p${j}（第 ${pb} 页，y=${yb}）的底部条带 aHash 距离为 ${d}（≤${thr}），疑似复用内参条带。`,
  ],

  // ---- page_raster_dup & panel_dup ----
  [
    /^Page (\d+) \(([^)]+)\) and page (\d+) \(([^)]+)\) share ([A-Za-z0-9_]+) distance (\d+) \(NCC=([^)]+)\)\.?$/i,
    (_, pa, ua, pb, ub, algo, d, ncc) =>
      `第 ${pa} 页（${ua}）与第 ${pb} 页（${ub}）的 ${localizeTechToken(algo, "zh")} 距离为 ${d}（NCC=${ncc}）。`,
  ],
  [
    /^Page (\d+) \(([^)]+)\) and page (\d+) \(([^)]+)\) share ([A-Za-z0-9_]+) distance (\d+) \(≤\s*(\d+)\)\.?$/i,
    (_, pa, ua, pb, ub, algo, d, thr) =>
      `第 ${pa} 页（${ua}）与第 ${pb} 页（${ub}）的 ${localizeTechToken(algo, "zh")} 距离为 ${d}（≤${thr}）。`,
  ],
  [
    /^Page (\d+) panel ([A-Za-z0-9_-]+) and page (\d+) panel ([A-Za-z0-9_-]+) share pHash distance (\d+) \(NCC=([^,]+),\s*transform=([^)]+)\)\.?$/i,
    (_, pa, ia, pb, ib, d, ncc, tf) =>
      `第 ${pa} 页子图 ${ia} 与第 ${pb} 页子图 ${ib} 的 pHash 距离为 ${d}（NCC=${ncc}，变换=${localizeTechToken(tf, "zh")}）。`,
  ],
  [
    /^Page (\d+) panel ([A-Za-z0-9_-]+) and page (\d+) panel ([A-Za-z0-9_-]+) share pHash distance (\d+) \(≤\s*(\d+)\)\.?$/i,
    (_, pa, ia, pb, ib, d, thr) =>
      `第 ${pa} 页子图 ${ia} 与第 ${pb} 页子图 ${ib} 的 pHash 距离为 ${d}（≤${thr}）。`,
  ],

  // ---- image_forensics ----
  [
    /^SIFT\/ORB self-match found a translation cluster of (\d+) pairs \((\d+) RANSAC inliers,\s*model=([^,]+),\s*backend=([^)]+)\)\. Keypoints=(\d+),\s*raw matches=(\d+)\..*$/i,
    (_, cl, inl, model, backend, kp, rawM) =>
      `SIFT/ORB 图内自匹配发现包含 ${cl} 对特征点的平移簇（${inl} 个 RANSAC 内点，模型=${localizeTechToken(model, "zh")}，后端=${localizeTechToken(backend, "zh")}；关键点=${kp}，原始匹配=${rawM}），符合图内局部克隆特征。`,
  ],
  [
    /^SIFT\/ORB matched two different extractions(?:\s*\(([^)]+)\))? with (\d+) Lowe-filtered matches and (\d+) RANSAC inliers \(model=([^,]+),\s*backend=([^,)]+)(?:,\s*transform=([^)]+))?\)\..*$/i,
    (_, tnote, m, inl, model, backend, tf) =>
      `SIFT/ORB 在两幅不同提取图像间${tnote ? `（${localizeTechToken(tnote, "zh")}）` : ""}检出 ${m} 对 Lowe 滤波匹配与 ${inl} 个 RANSAC 内点（模型=${localizeTechToken(model, "zh")}，后端=${localizeTechToken(backend, "zh")}${tf ? `，变换=${localizeTechToken(tf, "zh")}` : ""}），符合跨图缩放或旋转后的局部复用特征。`,
  ],
  [
    /^After panel segmentation, panels (\d+) and (\d+) share (\d+) RANSAC-confirmed local features \(matches=(\d+),\s*backend=([^,]+),\s*transform=([^)]+)\)\..*$/i,
    (_, a, b, inl, m, backend, tf) =>
      `子图分割后，子图 ${a} 与子图 ${b} 共享 ${inl} 个 RANSAC 确认的局部特征点（匹配数=${m}，后端=${localizeTechToken(backend, "zh")}，变换=${localizeTechToken(tf, "zh")}），疑似复合图内子图复用。`,
  ],
  [
    /^ELA global std = ([^;]+);\s*max local block std = ([^ ]+) \(threshold ([^,]+),\s*format=([^)]+)\)\..*$/i,
    (_, gstd, lstd, thr, fmt) =>
      `ELA 全局标准差 = ${gstd}；最大局部区块标准差 = ${lstd}（阈值 ${thr}，格式=${fmt}）。局部粘贴或拼接通常仅影响少量像素，最大局部标准差对局部篡改更敏感。`,
  ],
  [
    /^Multi-quality JPEG re-encode residual swing max=([^ ]+) \(threshold ([^)]+)\);\s*preferred-quality map entropy=([^\s]+?)\.(?:\s|$).*$/i,
    (_, swing, thr, ent) =>
      `多质量因子 JPEG 重编码残差最大波动=${swing}（阈值 ${thr}），最优质量图熵=${ent}。空间不一致的压缩指纹可能提示局部拼接或二次保存，建议结合视觉复核。`,
  ],
  [
    /^Found (\d+) near-duplicate grid-cell pair\(s\) within the same image\. The strongest match \(hamming=(\d+)\) is between cell (\([^)]+\)) and cell (\([^)]+)\)\..*$/i,
    (_, n, h, ca, cb) =>
      `同一图像内检出 ${n} 对近似重复网格单元，最强匹配（汉明距离=${h}）位于网格 ${ca} 与 ${cb}，常提示局部克隆遮盖痕迹（辅助通道，建议人工复核）。`,
  ],
  [
    /^Two or more extracted images share the same file bytes \(SHA-1\)\..*$/i,
    () =>
      `两幅及以上提取图像具有完全相同的原始字节（SHA-1），可能意味着同一子图被重复嵌入或替换（已通过尺寸门控排除微小装饰图标）。`,
  ],
  [
    /^Two different extracted images share (\d+) identical high-variance local texture block\(s\)\..*$/i,
    (_, n) =>
      `两幅不同提取图像共享 ${n} 个完全一致的高方差局部纹理块，符合条带、阴影或伪影纹理复用特征，建议对原始子图进行人工核查。`,
  ],
  [
    /^Two different extracted images contain an identical high-variance local texture block\..*$/i,
    () =>
      `两幅不同提取图像包含完全一致的高方差局部纹理块，符合条带、阴影或伪影纹理复用特征，建议对原始子图进行人工核查。`,
  ],
  [
    /^Two different extracted images share (\d+) matching high-variance local texture block\(s\) after a right-angle rotation \(([^)]+)\)\..*$/i,
    (_, n, deg) =>
      `两幅不同提取图像在直角旋转（${deg}）后共享 ${n} 个匹配的高方差局部纹理块，建议人工复核。`,
  ],
  [
    /^Two different extracted images share (\d+) highly similar high-variance local texture region\(s\) \(best hash distance (\d+)\)\..*$/i,
    (_, n, d) =>
      `两幅不同提取图像共享 ${n} 个高度相似的高方差局部纹理区域（最小哈希距离 ${d}），建议人工复核。`,
  ],
  [
    /^Two different extracted images contain highly similar high-variance local texture\..*$/i,
    () =>
      `两幅不同提取图像包含高度相似的高方差局部纹理，可能为经亮度或压缩调整后的条带/背景复用，建议人工复核。`,
  ],
  [
    /^Aggregate of SIFT-CMFD \(primary\),.*$/i,
    () =>
      `综合 SIFT-CMFD（主通道）、跨图局部匹配、子图分割匹配、JPEG 重影、ELA、辅助网格复制粘贴、条带垂直拼接缝、全图字节一致与纹理重叠检测结果（已排除微小装饰图）。`,
  ],
  [
    /^Bridged from image_forensics kind=([a-z0-9_]+)\. Cross-image local match between page (\d+) image (\d+) and page (\d+) image (\d+)\..*$/i,
    (_, kind, pa, ia, pb, ib) =>
      `桥接自 image_forensics（类型：${localizeTechToken(kind, "zh")}）：第 ${pa} 页图 ${ia} 与第 ${pb} 页图 ${ib} 存在跨图局部匹配，整图 pHash 可能遗漏子图级复用，建议并排人工核查。`,
  ],
  [
    /^Local fingerprint index hit: Hamming (\d+) \(≤(\d+)\) against paper_id=(.+?) page=([^ ]+) index=([^ ]+) source=([^\s]+?)\.(?:\s|$).*$/i,
    (_, d, maxH, pid, pg, idx, src) =>
      `本地指纹库命中：汉明距离 ${d}（≤${maxH}），对应文献 paper_id=${pid}（第 ${pg} 页图 ${idx}，来源=${src}），提示跨论文图像复用，请人工核验。`,
  ],

  // ---- Metadata & PDF structural ----
  [
    /^CreationDate='([^']*)' \(([^)]+)\) but ModDate='([^']*)' \(([^)]+)\)\s*[—–-]+\s*the file appears to have been backdated\.?$/i,
    (_, rc, ciso, rm, miso) =>
      `CreationDate='${rc}'（${ciso}）晚于 ModDate='${rm}'（${miso}）— 文件疑似被回溯篡改日期。`,
  ],
  [
    /^([A-Za-z]+)='([^']*)' matches '([^']+)', which is unusual for a research PDF\.?$/i,
    (_, field, val, tag) =>
      `${field}='${val}' 命中特征 '${tag}'，在科研论文 PDF 中属非常见工具痕迹。`,
  ],
  [
    /^Detected stealth text via (.+?) containing adversarial directive '([^']+)'\.?$/i,
    (_, mechs, ph) =>
      `通过${localizeCommaTokenList(mechs, "zh")}检出隐形文本，包含对抗性指令 '${ph}'。`,
  ],
  [
    /^Detected (\d+) alphabetic characters of hidden text via ([^.]+)\.?$/i,
    (_, n, mechs) =>
      `通过${localizeCommaTokenList(mechs, "zh")}检出 ${n} 个字母字符的隐藏文本。`,
  ],
  [
    /^Detected hidden text via (.+?) \((\d+) alphabetic chars\)\.?$/i,
    (_, mechs, n) =>
      `通过${localizeCommaTokenList(mechs, "zh")}检出隐藏文本（${n} 个字母字符）。`,
  ],
  [
    /^Detected reviewer-directive phrase '([^']+)' in visible text\.?$/i,
    (_, ph) => `在可见正文中检出审稿人指令短语 '${ph}'。`,
  ],
  [
    /^Filled near-white rectangle \(([^,]+),\s*seqno=(\d+)\) covers earlier text:\s*("[\s\S]*")\.?$/i,
    (_, dim, seq, txt) =>
      `近白色填充矩形（${dim}，seqno=${seq}）遮盖了先前绘制的文本：${txt}。`,
  ],
  [
    /^Filled near-white rectangle \(([^,]+),\s*seqno=(\d+)\) drawn after image #(\d+) \(xref=(\d+),\s*seqno=(\d+)\) conceals non-blank raster pixels \(std=([^)]+)\).*$/i,
    (_, dim, seq, idx, xref, iseq, std) =>
      `绘制于图 #${idx}（xref=${xref}，seqno=${iseq}）之后的近白色填充矩形（${dim}，seqno=${seq}）遮挡了非空白光栅像素（std=${std}）。`,
  ],
  [
    /^Embedded image #(\d+) \(xref=(\d+),\s*([^)]+)\) displays only ([^ ]+) of its full placement area while concealing non-blank raster content \(hidden pixel std=([^)]+)\).*$/i,
    (_, idx, xref, dim, pct, std) =>
      `嵌入图像 #${idx}（xref=${xref}，${dim}）仅显示完整区域的 ${pct}，其余区域隐藏了非空白光栅内容（隐藏像素 std=${std}）。`,
  ],
  [
    /^Image XObject xref=(\d+) appears in (\d+) distinct clipped windows \(e\.g\.,\s*Page (\d+) visible ([^ ]+) vs\. Page (\d+) visible ([^)]+)\)\.?$/i,
    (_, xref, n, p0, v0, p1, v1) =>
      `图像对象 xref=${xref} 出现在 ${n} 个不同裁剪窗口中（例如第 ${p0} 页可见 ${v0} 对比第 ${p1} 页可见 ${v1}）。`,
  ],
  [
    /^Two distinct vector curves \((\d+) and (\d+) vertices\) on (.+?) have near-identical normalized geometry \(RMS=([^)]+)\) and\/or detrended high-frequency residual correlation \(r=([^)]+)\).*$/i,
    (_, va, vb, loc, rms, r) =>
      `${localizeLocation(loc, "zh")} 上的两条不同矢量曲线（分别含 ${va} 与 ${vb} 个顶点）具有几乎一致的归一化几何形状（RMS=${rms}）及/或去趋势高频残差相关性（r=${r}）。`,
  ],

  // ---- Source Data & OCR ----
  [
    /^(\d+%) of Source Data numeric cells \((\d+\/\d+)\) are not present in PDF-extracted tables\..*$/i,
    (_, pct, frac) =>
      `${pct} 的原始数据数值单元格（${frac}）未出现在 PDF 提取表格中。多面板补充材料中该现象有时属正常，若正文表格声称完整报告了同一实验请复核。`,
  ],
  [
    /^(\d+%) of PDF-extracted numeric cells \((\d+\/\d+)\) have no matching value in companion xlsx\/csv \(source cells=(\d+)\)\..*$/i,
    (_, pct, frac, srcN) =>
      `${pct} 的 PDF 提取表格数值（${frac}）在配套 xlsx/csv 原始数据中无匹配项（原始数据共 ${srcN} 个数值），可能源于补充材料不全、抄录偏差或表格解析噪声。`,
  ],
  [
    /^Companion numbers for (.+?) \(n=(\d+)\) overlap PDF-extracted values at only (\d+%)\..*$/i,
    (_, fig, n, pct) =>
      `${fig} 的配套原始数据（n=${n}）与 PDF 提取数值重合率仅为 ${pct}，可能存在补充材料不全或图表映射错误。`,
  ],
  [
    /^PDF-side tables contributed (\d+) numeric cells, but no xlsx\/csv companion numbers were attached\.?$/i,
    (_, n) => `PDF 侧表格共提取 ${n} 个数值单元格，但未附带 xlsx/csv 原始数据文件。`,
  ],
  [
    /^Attached (\d+) companion table\(s\),\s*(\d+) numeric cells;\s*figure tags:\s*(.+)\.?$/i,
    (_, t, c, tags) => `已附带 ${t} 张配套原始数据表（共 ${c} 个数值单元格）；图表标签：${tags}。`,
  ],
  [
    /^PDF numeric cells=(\d+),\s*source=(\d+);\s*PDF→source missing fraction=(\d+%)\. SI figure tags aligned:\s*(\d+)\s*(.*)$/i,
    (_, pn, sn, miss, al, rest) =>
      `PDF 数值=${pn}，原始数据=${sn}；PDF→原始数据缺失率=${miss}。已对齐补充材料图标签：${al} ${rest}`,
  ],
  [
    /^Companion xlsx\/csv contributed (\d+) numeric cells across (\d+) figure-tagged SI files, but PDF-side tables only had (\d+) numbers.*$/i,
    (_, sn, files, pn) =>
      `配套 xlsx/csv 在 ${files} 个带图表标签的补充材料中贡献了 ${sn} 个数值，但 PDF 侧表格仅提取到 ${pn} 个数值，对齐范围受限于 PDF 解析。`,
  ],
  [
    /^Page (\d+) figure region \(([^)]+)\): recognised text (.+?) \(confidence ([^)]+)\) contains ([^%]+)%.*With sample size N=(\d+), the implied count is ([^ ]+) \(not an integer\)\.?$/i,
    (_, pg, mode, txt, conf, pct, n, cnt) =>
      `第 ${pg} 页图像区域（${mode}）：OCR 识别文本 ${txt}（置信度 ${conf}）含 ${pct}%；在样本量 N=${n} 下反推计数为 ${cnt}（非整数）。`,
  ],
  [
    /^Page (\d+) figure region: recognised text (.+?) \(confidence ([^)]+)\)\.?$/i,
    (_, pg, txt, conf) =>
      `第 ${pg} 页图像区域：OCR 识别文本 ${txt}（置信度 ${conf}）。`,
  ],
  [
    /^(.+?): OCR grid (\d+×\d+) with (\d+) numeric cells \(ratio=([^)]+)\)\.?$/i,
    (_, loc, grid, n, r) =>
      `${localizeLocation(loc, "zh")}：OCR 网格 ${grid}，含 ${n} 个数值单元格（数值占比=${r}）。`,
  ],
  [
    /^(.+?) column (.+?) is constant \(([^)]+)\) over n=(\d+) OCR cells\.?$/i,
    (_, loc, col, val, n) =>
      `${localizeLocation(loc, "zh")} 第 ${col} 列在 n=${n} 个 OCR 单元格中恒为常量 ${val}。`,
  ],
  [
    /^(.+?): (\d+%) of OCR values \(n=(\d+)\) not found in xlsx\/csv companions \(n=(\d+)\)\.?$/i,
    (_, loc, pct, on, sn) =>
      `${localizeLocation(loc, "zh")}：${pct} 的 OCR 数值（n=${on}）未在配套 xlsx/csv（n=${sn}）中出现。`,
  ],

  // ---- Bio-reagents ----
  [
    /^Reagent sequence '([^']+)' \(target: ([^)]+)\) contains non-IUPAC letter\(s\) \[([^\]]+)\], typical of OCR or copy-paste corruption\.?$/i,
    (_, seq, tgt, bad) =>
      `试剂序列 '${seq}'（靶点：${tgt}）包含非 IUPAC 碱基字符 [${bad}]，常见于 OCR 误识或复制粘贴损坏。`,
  ],
  [
    /^Exact (\d+)-nt sequence '([^']+)' is claimed for distinct targets (.+?)\.?$/i,
    (_, len, seq, tgts) =>
      `完全相同的 ${len}-nt 序列 '${seq}' 被同时声明用于不同靶点：${tgts}。`,
  ],
  [
    /^Target '([^']+)' lists the exact same (\d+)-nt sequence '([^']+)' for both Forward and Reverse primers\.?$/i,
    (_, tgt, len, seq) =>
      `靶点 '${tgt}' 的正向与反向引物列出了完全相同的 ${len}-nt 序列 '${seq}'。`,
  ],
  [
    /^Reagent sequence '([^']+)' \(([^)]+)\) contains a (\d+)-base homopolymer run '([^']+)', implausible for a functional primer\/oligo\.?$/i,
    (_, seq, tgt, len, run) =>
      `试剂序列 '${seq}'（${tgt}）包含 ${len} 碱基同聚物重复 '${run}'，作为有效引物/寡核苷酸极不合理。`,
  ],
  [
    /^PCR primer sequence '([^']+)' \(([^)]+)\) has GC content ([^%]+)% \(outside \[10%, 92%\]\), implausible for standard PCR amplification\.?$/i,
    (_, seq, tgt, gc) =>
      `PCR 引物序列 '${seq}'（${tgt}）的 GC 含量为 ${gc}%（超出 [10%, 92%] 合理区间），不符合常规 PCR 扩增条件。`,
  ],

  // ---- Clinical stats ----
  [
    /^Reported ([A-Za-z]+) = ([^ ]+) does not lie within its 95% CI (\[[^\]]+\])\.?$/i,
    (_, m, est, ci) => `报告的 ${m} = ${est} 不在其 95% CI ${ci} 范围内。`,
  ],
  [
    /^Fraction (\d+\/\d+) equals ([^%]+)%, differing from reported ([^%]+)% by ([^ ]+) percentage points \(exceeding rounding slack ±([^%]+)%\)\.?$/i,
    (_, frac, exp, rep, gap, slack) =>
      `分数 ${frac} 等于 ${exp}%，与报告的 ${rep}% 相差 ${gap} 个百分点（超出舍入容差 ±${slack}%）。`,
  ],
  [
    /^Table ([^ ]+) \((\d+) arms,\s*(\d+) continuous baseline rows\) yields Carlisle-Stouffer Z=([^ ]+) \(P=([^)]+)\) and Fisher similarity P=([^,]+),.*$/i,
    (_, tid, arms, k, z, p, pf) =>
      `表 ${tid}（${arms} 组，${k} 行连续基线指标）的 Carlisle-Stouffer Z=${z}（P=${p}），Fisher 相似性 P=${pf}，提示各组基线均值过于一致。`,
  ],
  [
    /^Table ([^ ]+) \((\d+) arms,\s*(\d+) continuous baseline rows\) yields Carlisle-Stouffer Z=([^ ]+) \(P=([^)]+)\) and Fisher imbalance P=([^,]+),.*$/i,
    (_, tid, arms, k, z, p, pf) =>
      `表 ${tid}（${arms} 组，${k} 行连续基线指标）的 Carlisle-Stouffer Z=${z}（P=${p}），Fisher 失衡 P=${pf}，提示随机分组可能存在严重失衡。`,
  ],
  [
    /^On the log scale,\s*([A-Za-z]+)=([^ ]+) deviates from the midpoint of 95% CI (\[[^\]]+\]) \(expected geometric mean ≈ ([^)]+)\) by ([^%]+)% of the half-width beyond rounding bounds\.?$/i,
    (_, m, est, ci, mid, pct) =>
      `在对数尺度上，${m}=${est} 偏离 95% CI ${ci} 中点（预期几何均值 ≈ ${mid}），超出舍入边界达半宽的 ${pct}%。`,
  ],
  [
    /^For ([A-Za-z]+)=([^ ]+) \(95% CI ([^)]+)\), Wald recomputation gives p ≈ ([^ ]+) \(rounding interval (\[[^\]]+\])\), contradicting reported p ([<>=≤≥]+) ([^ ]+)(.*)$/i,
    (_, m, est, ci, pw, rint, op, p, tail) =>
      `针对 ${m}=${est}（95% CI ${ci}），Wald 复算得 p ≈ ${pw}（舍入区间 ${rint}），与报告的 p ${op} ${p} 矛盾${/significance reversal/i.test(tail) ? "（且在 α=0.05 处显著性反转）" : ""}。`,
  ],
  [
    /^Participant flow reports (\d+) assessed for eligibility,\s*(\d+) excluded, and (\d+) randomized\/allocated, violating A - E = R \(([^)]+)\)\.?$/i,
    (_, a, e, r, eq) =>
      `受试者流程报告评估 ${a} 例、排除 ${e} 例、随机/分配 ${r} 例，违背 A - E = R（${eq}）。`,
  ],
  [
    /^In Table ([^ ]+) \(([^)]+)\), the (\d+) rows above 'Total' sum to (\d+) \(([^)]+)\), disagreeing with reported Total=(\d+)\.?$/i,
    (_, tid, col, k, s, list, tot) =>
      `在表 ${tid}（${col}）中，Total 上方 ${k} 行求和为 ${s}（${list}），与报告的 Total=${tot} 不一致。`,
  ],
  [
    /^In Table ([^ ]+) \(([^)]+)\),\s*([^=]+)=(\d+) and ([^=]+)=(\d+) sum to (\d+) instead of reported Total N=(\d+)\.?$/i,
    (_, tid, col, pa, ca, pb, cb, s, n) =>
      `在表 ${tid}（${col}）中，${pa}=${ca} 与 ${pb}=${cb} 之和为 ${s}，不等于报告的总样本量 N=${n}。`,
  ],

  // ---- Text patterns ----
  [
    /^Detected (\d+) occurrences across (\d+) distinct excess-LLM vocabulary markers \(([^)]+)\) in (\d+) words \(([^ ]+) per 1,000 words\)\..*$/i,
    (_, hits, dist, list, words, dens) =>
      `在 ${words} 词中检出 ${dist} 个高频 LLM 特征词（${list}），累计 ${hits} 次（${dens} 次/千词）。该项仅作为低严重度文风提示信号。`,
  ],
  [
    /^Found (\d+) block\(s\) containing '([^']+)'\.?$/i,
    (_, n, lbl) => `检出 ${n} 个包含占位符 '${lbl}' 的文本块。`,
  ],
  [
    /^Found (\d+) block\(s\) mentioning '([^']+)'\. Such phrases are not normal academic writing.*$/i,
    (_, n, ph) =>
      `检出 ${n} 个提及 '${ph}' 的文本块。此类表述非正常学术写作内容，提示文本可能由 LLM 生成或直接粘贴。`,
  ],
  [
    /^Found (\d+) block\(s\) with citation pattern '([^']+)'\.?$/i,
    (_, n, lbl) => `检出 ${n} 个含异常引文模式 '${lbl}' 的文本块。`,
  ],
  [
    /^Found (\d+) block\(s\) with ([^.]+)\. Bursts of.*$/i,
    (_, n, reason) =>
      `检出 ${n} 个含「${reason}」模式的文本块。此类模板化或非典型语气在学术写作中较为异常。`,
  ],
  [
    /^Found a cluster of (\d+) near-duplicate blocks \(>=90% token jaccard\)\.?$/i,
    (_, n) => `发现由 ${n} 个近似重复文本块组成的重复簇（词元 Jaccard 相似度 ≥90%）。`,
  ],
  [
    /^Block on page (\d+) contains the same (\d+)-gram repeated (\d+) times across a span of (\d+) tokens\..*$/i,
    (_, pg, g, reps, span) =>
      `第 ${pg} 页文本块在 ${span} 词跨度内将同一 ${g}-gram 重复了 ${reps} 次，疑似未清理的复制粘贴循环。`,
  ],

  // ---- XLSX formula forensics ----
  [
    /^Column ([A-Z]+) in '([^']+)' \(([^)]+)\) contains (\d+\/\d+) \(([^)]+)\) formula cells, but cell ([A-Z]+\d+) holds hardcoded literal ([^\s]+?)\.?$/i,
    (_, col, sh, f, frac, pct, coord, val) =>
      `工作表「${sh}」（${f}）第 ${col} 列有 ${frac}（${pct}）为公式单元格，但 ${coord} 为硬编码常量 ${val}。`,
  ],
  [
    /^Row (\d+) \('([^']*)'\) in '([^']+)' \(([^)]+)\) contains (\d+\/\d+) \(([^)]+)\) formula cells, but cell ([A-Z]+\d+) holds hardcoded literal ([^\s]+?)\.?$/i,
    (_, r, rlbl, sh, f, frac, pct, coord, val) =>
      `工作表「${sh}」（${f}）第 ${r} 行（'${rlbl}'）有 ${frac}（${pct}）为公式单元格，但 ${coord} 为硬编码常量 ${val}。`,
  ],
  [
    /^Workbook ([^ ]+) contains a '(hidden|veryHidden|very hidden)' worksheet named '([^']+)' holding (\d+) numeric data cells.*$/i,
    (_, f, st, sh, n) =>
      `工作簿 ${f} 包含名为「${sh}」的${st.toLowerCase().includes("very") ? "深度隐藏" : "隐藏"}工作表，内含 ${n} 个被隐藏的数值单元格。`,
  ],
  [
    /^Worksheet '([^']+)' \(([^)]+)\) has (\d+) hidden row\(s\) with numeric values \(rows:\s*([^)]+)\)\.?$/i,
    (_, sh, f, n, rows) =>
      `工作表「${sh}」（${f}）包含 ${n} 个含数值的隐藏行（行号：${rows}）。`,
  ],
  [
    /^Worksheet '([^']+)' \(([^)]+)\) has (\d+) hidden column\(s\) with numeric values \(columns:\s*([^)]+)\)\.?$/i,
    (_, sh, f, n, cols) =>
      `工作表「${sh}」（${f}）包含 ${n} 个含数值的隐藏列（列号：${cols}）。`,
  ],
  [
    /^Cell ([^ ]+) \(([^)]+)\) uses volatile RNG formula '([^']+)'\.?$/i,
    (_, ref, f, form) => `单元格 ${ref}（${f}）使用了易失性随机数公式 '${form}'。`,
  ],
  [
    /^Formula '([^']+)' at ([^ ]+) \(([^)]+)\) combines (an aggregation function|a cell reference) with non-standard constant ([^\s]+?)\.?$/i,
    (_, form, ref, f, kind, c) =>
      `${ref}（${f}）中的公式 '${form}' 将${kind === "an aggregation function" ? "聚合函数" : "单元格引用"}与非常规常数 ${c} 结合使用。`,
  ],
  [
    /^Cell ([^ ]+) \(([^)]+)\) stores cached XML value ([^,]+), but formula '([^']+)' evaluates to ([^ ]+) \(rel diff ([^)]+)\)\.?$/i,
    (_, ref, f, cached, form, comp, diff) =>
      `单元格 ${ref}（${f}）XML 缓存值为 ${cached}，但公式 '${form}' 实际求值为 ${comp}（相对偏差 ${diff}）。`,
  ],
  [
    /^In '([^']+)' column ([A-Z]+) \(([^)]+)\),\s*(\d+) contiguous formula cells are ([^ ]+) monotonic in xl\/calcChain\.xml, except (.+?) which jump by up to (\d+) positions.*$/i,
    (_, sh, col, f, n, pct, refs, jump) =>
      `工作表「${sh}」第 ${col} 列（${f}）的 ${n} 个连续公式单元格在 xl/calcChain.xml 中 ${pct} 单调递增，但 ${refs} 发生多达 ${jump} 位的顺序跳转。`,
  ],
  [
    /^Comment at ([^ ]+) \(([^)]+)\):\s*("[\s\S]*")$/i,
    (_, ref, f, txt) => `${ref}（${f}）单元格批注：${txt}`,
  ],
  [
    /^Threaded comment in ([^ ]+) \(([^)]+)\):\s*("[\s\S]*")$/i,
    (_, f, mem, txt) => `${f}（${mem}）线索批注：${txt}`,
  ],
  [
    /^Excel raw replicates \(([^,]+),\s*n=(\d+)\) yield Mean=([^,]+),\s*SD=([^ ]+) \(SEM=([^)]+)\),.*$/i,
    (_, loc, n, mean, sd, sem) =>
      `Excel 原始重复数据（${loc}，n=${n}）计算得 Mean=${mean}、SD=${sd}（SEM=${sem}），与 PDF 报告汇总值存在偏差。`,
  ],

  // ---- Citations, data availability & runtime errors ----
  [
    /^Local Retraction Watch index matches doi:([^ ]+)(.*)$/i,
    (_, doi, rest) => `本地 Retraction Watch 索引命中 doi:${doi}${rest}`,
  ],
  [
    /^OpenAlex reports is_retracted=true for doi:([^\s]+?)(?:\.(?=\s|$)|(?=\s|$))(.*)$/i,
    (_, doi, rest) => {
      const metaNote = /meta-science/i.test(rest)
        ? "（已降级：元科学/撤稿研究语境）"
        : "该论文引用了已被撤稿的研究成果。";
      const titleMatch = /\('([^']+)'\)/.exec(rest);
      const tPart = titleMatch ? `（'${titleMatch[1]}'）` : "";
      return `OpenAlex 报告 doi:${doi}${tPart} 已被撤稿（is_retracted=true）。${metaNote}`;
    },
  ],
  [
    /^OpenAlex lookup failed for (\d+) batch\(es\):\s*(.+?)\.\s*Transient network errors.*$/i,
    (_, n, err) =>
      `OpenAlex 查询在 ${n} 个批次上失败：${err}。瞬时网络错误不代表学术不端。`,
  ],
  [
    /^Document does not appear to contain a data-availability statement\..*$/i,
    () =>
      `文档似乎未包含数据可用性声明章节。多数生物医学期刊（如 PLOS、Nature、Frontiers）要求提供该声明。`,
  ],
  [
    /^The data-availability statement links to ([^ ]+) but the repository reports it as missing \(status=([^,]+),\s*http=([^)]+)\)\..*$/i,
    (_, url, st, code) =>
      `数据可用性声明指向 ${url}，但存储库返回缺失（status=${st}，HTTP=${code}），请人工核查链接有效性。`,
  ],
  [
    /^Could not verify ([^ ]+) \(status=([^,]+),\s*http=([^)]+)\)\..*$/i,
    (_, url, st, code) =>
      `无法核验 ${url}（status=${st}，HTTP=${code}）。网络故障或反爬拦截并不构成不端证据，可稍后重试。`,
  ],
  [
    /^'([^']+)' could not be verified via Crossref \(query='([^']*)'(?:,\s*error='([^']*)')?\)\..*$/i,
    (_, ref, q, err) =>
      `引文 '${ref}' 无法通过 Crossref 核验（查询='${q}'${err ? `，错误='${err}'` : ""}），该文献可能未被索引或 Crossref 暂不可达。`,
  ],
  [
    /^'([^']+)' looks like an institutional report \(author='([^']*)'\);\s*Crossref does not index.*$/i,
    (_, ref, auth) =>
      `引文 '${ref}' 疑似机构报告（作者='${auth}'），Crossref 通常不收录此类灰色文献。`,
  ],
  [
    /^Crossref match score:\s*(\d+\/\d+) against the top-1 retrieval.*Closest title:\s*'([^']*)'\.?$/i,
    (_, score, title) =>
      `Crossref Top-1 匹配得分：${score}。最相近题名：'${title}'。`,
  ],
  [
    /^'([^']+)' has no entry in the local Crossref cache \(query='([^']*)'\) and MANUSIFT_CROSSREF_OFFLINE=1.*$/i,
    (_, ref, q) =>
      `引文 '${ref}' 不在本地 Crossref 缓存中（查询='${q}'），且当前处于离线模式（MANUSIFT_CROSSREF_OFFLINE=1），联网后可复核。`,
  ],
  [
    /^Detector raised:\s*(.+)$/i,
    (_, exc) => `检测器抛出异常：${exc}`,
  ],
];

export function localizeFindingDetail(detail: string, lang: UiLanguage): string {
  const raw = (detail ?? "").trim();
  if (!raw) {
    return "";
  }
  // CRITICAL: Never mutate raw JSON blocks
  if (isJsonLike(raw)) {
    return raw;
  }
  if (lang === "en") {
    return raw;
  }

  const { text, suffix } = splitTrailingQuote(raw, lang);

  for (const [pattern, formatter] of ZH_FINDING_DETAIL_RULES) {
    const match = pattern.exec(text);
    if (match) {
      return `${formatter(...match)}${suffix}`;
    }
  }

  // Fallback: if whole raw string matches a rule directly (e.g. inline quote rules)
  if (suffix) {
    for (const [pattern, formatter] of ZH_FINDING_DETAIL_RULES) {
      const match = pattern.exec(raw);
      if (match) {
        return formatter(...match);
      }
    }
  }

  return raw;
}

/* -------------------------------------------------------------------------- */
/* 6. Skip reason localizer (100% of skip_rules.py)                           */
/* -------------------------------------------------------------------------- */

const SKIP_REASON_MAP: Readonly<Record<string, BilingualPair>> = {
  // Short skip codes (`HANDLED_SKIP_CODES`)
  "no eligible integer table": {
    zh: "无符合条件的整数表格",
    en: "No eligible integer table",
  },
  "no percentage column": {
    zh: "无百分比数据列",
    en: "No percentage column",
  },
  "no numeric column": {
    zh: "无数值数据列",
    en: "No numeric column",
  },
  "no tabular data": {
    zh: "未提取到表格数据",
    en: "No tabular data",
  },
  "no tabular or text data": {
    zh: "无表格或正文文本数据",
    en: "No tabular or text data",
  },
  "no cross-source numbers": {
    zh: "无跨来源可比对数值",
    en: "No cross-source numbers",
  },
  "no near-duplicate rows": {
    zh: "无可用于近似重复行检测的表格",
    en: "No near-duplicate rows",
  },
  "no cross-table copies": {
    zh: "表格不足两张，无法跨表比对",
    en: "No cross-table copies",
  },
  "no companion spreadsheet": {
    zh: "未附带电子表格原始数据",
    en: "No companion spreadsheet",
  },
  "no xlsx companion": {
    zh: "未附带 .xlsx/.xlsm 配套文件",
    en: "No XLSX companion",
  },
  "no highlighted cells": {
    zh: "电子表格无高亮填充单元格",
    en: "No highlighted cells",
  },
  "no figure ocr": {
    zh: "未识别到可用于 OCR 的图表区域",
    en: "No figure OCR",
  },
  "no ocr table grid": {
    zh: "无可用于图表 OCR 的光栅图像",
    en: "No OCR table grid",
  },
  "no chart-like image": {
    zh: "未提取到柱状图/图表类图像",
    en: "No chart-like image",
  },
  "no images extracted": {
    zh: "未提取到光栅图像",
    en: "No images extracted",
  },
  "no image or pdf source": {
    zh: "无光栅图像或可读 PDF 源文件",
    en: "No image or PDF source",
  },
  "no reference list": {
    zh: "未检测到参考文献列表",
    en: "No reference list",
  },
  "no body text": {
    zh: "未提取到正文文本",
    en: "No body text",
  },
  "no pages": {
    zh: "无可用 PDF 页面",
    en: "No pages",
  },
  "pdf not ingested": {
    zh: "PDF 未完成解析入库",
    en: "PDF not ingested",
  },
  "no pdf source": {
    zh: "无可读 PDF 源文件路径",
    en: "No PDF source",
  },

  // Full reason strings from `_SKIP_RULES` in `skip_rules.py`
  "no eligible integer / percentage table for grim test": {
    zh: "无符合 GRIM 检验条件的整数/百分比表格",
    en: "No eligible integer / percentage table for GRIM test",
  },
  "no body text or tables available for p-value consistency check": {
    zh: "无正文文本或表格可用于 p 值一致性核验",
    en: "No body text or tables available for p-value consistency check",
  },
  "no body text or tables available for p-value pileup check": {
    zh: "无正文文本或表格可用于 p 值堆积检验",
    en: "No body text or tables available for p-value pileup check",
  },
  "no body text or tables available for sprite consistency check": {
    zh: "无正文文本或表格可用于 SPRITE 一致性检验",
    en: "No body text or tables available for SPRITE consistency check",
  },
  "no table with percentage-like values to test": {
    zh: "无包含百分比数值的表格可供核验",
    en: "No table with percentage-like values to test",
  },
  "no tabular correlation matrix extracted from pdf or companion files": {
    zh: "未从 PDF 或配套文件中提取到相关矩阵表格",
    en: "No tabular correlation matrix extracted from PDF or companion files",
  },
  "no body text or tables available for clinical statistical integrity check": {
    zh: "无正文文本或表格可用于临床试验统计完整性核验",
    en: "No body text or tables available for clinical statistical integrity check",
  },
  "no raster figures extracted for figure grim ocr check": {
    zh: "未提取到光栅图像，跳过图表 GRIM OCR 核验",
    en: "No raster figures extracted for figure GRIM OCR check",
  },
  "no figure region recognised for ocr pass": {
    zh: "未识别到可用于 OCR 的图表区域",
    en: "No figure region recognised for OCR pass",
  },
  "no raster images extracted for figure table ocr": {
    zh: "未提取到光栅图像，跳过图表表格 OCR",
    en: "No raster images extracted for figure table OCR",
  },
  "no tabular data extracted to cross-check against prose percentages": {
    zh: "未提取到表格数据，无法与正文百分比交叉核对",
    en: "No tabular data extracted to cross-check against prose percentages",
  },
  "no chart-like image extracted from pdf": {
    zh: "未从 PDF 提取到图表类图像",
    en: "No chart-like image extracted from PDF",
  },
  "no body text extracted for forest-plot numeric column check": {
    zh: "未提取到正文文本，跳过森林图数值列核验",
    en: "No body text extracted for forest-plot numeric column check",
  },
  "insufficient pdf and/or companion numeric cells to compare": {
    zh: "PDF 或配套原始数据中的数值单元格不足，无法交叉比对",
    en: "Insufficient PDF and/or companion numeric cells to compare",
  },
  "no numeric column long enough for benford test": {
    zh: "无足够长度的数值列可供本福特定律检验",
    en: "No numeric column long enough for Benford test",
  },
  "no tabular data extracted from pdf or companion files": {
    zh: "未从 PDF 或配套文件中提取到表格数据",
    en: "No tabular data extracted from PDF or companion files",
  },
  "no numeric column long enough for outlier test": {
    zh: "无足够长度的数值列可供离群点检测",
    en: "No numeric column long enough for outlier test",
  },
  "no numeric column long enough for round-bias test": {
    zh: "无足够长度的数值列可供尾数舍入偏差检验",
    en: "No numeric column long enough for round-bias test",
  },
  "no tabular data available for near-duplicate row check": {
    zh: "无表格数据可用于近似重复行检测",
    en: "No tabular data available for near-duplicate row check",
  },
  "fewer than two tables available for cross-table row copy check": {
    zh: "表格少于两张，跳过跨表重复行比对",
    en: "Fewer than two tables available for cross-table row copy check",
  },
  "no xlsx/csv companion files with readable metadata": {
    zh: "未附带含可读元数据的 XLSX/CSV 配套文件",
    en: "No XLSX/CSV companion files with readable metadata",
  },
  "no tables available for table-forensics suite": {
    zh: "无可用表格数据，跳过表格综合取证套件",
    en: "No tables available for table-forensics suite",
  },
  "no tabular data available for table relationship checks": {
    zh: "无表格数据可用于跨列关系检验",
    en: "No tabular data available for table relationship checks",
  },
  "no spreadsheet cells with visible fills/highlighters": {
    zh: "电子表格中无可见高亮填充单元格",
    en: "No spreadsheet cells with visible fills/highlighters",
  },
  "no body text or companion data file (xlsx / csv) available": {
    zh: "无正文文本或配套数据文件（XLSX / CSV）",
    en: "No body text or companion data file (XLSX / CSV) available",
  },
  "no companion .xlsx/.xlsm workbook available for xml/formula forensics": {
    zh: "未附带 .xlsx/.xlsm 工作簿，跳过 XML 与公式取证",
    en: "No companion .xlsx/.xlsm workbook available for XML/formula forensics",
  },
  "no body text extracted from pdf": {
    zh: "未从 PDF 提取到正文文本",
    en: "No body text extracted from PDF",
  },
  "no reference list extracted from pdf": {
    zh: "未从 PDF 提取到参考文献列表",
    en: "No reference list extracted from PDF",
  },
  "no body text extracted for iclac cell-line screening": {
    zh: "未提取到正文文本，跳过 ICLAC 细胞系筛查",
    en: "No body text extracted for ICLAC cell-line screening",
  },
  "no body text extracted for nucleotide/primer reagent screening": {
    zh: "未提取到正文文本，跳过核酸/引物试剂核验",
    en: "No body text extracted for nucleotide/primer reagent screening",
  },
  "no raster images extracted from pdf": {
    zh: "未从 PDF 提取到光栅图像",
    en: "No raster images extracted from PDF",
  },
  "neither raster images nor pdf source available for ai-generated figure probe": {
    zh: "无光栅图像或 PDF 源文件，跳过 AI 生成图像筛查",
    en: "Neither raster images nor PDF source available for AI-generated figure probe",
  },
  "no page bitmaps rendered for raster duplicate check": {
    zh: "未渲染页面位图，跳过页面光栅重复检测",
    en: "No page bitmaps rendered for raster duplicate check",
  },
  "no pdf pages available for panel duplicate check": {
    zh: "无可用 PDF 页面，跳过子图面板重复检测",
    en: "No PDF pages available for panel duplicate check",
  },
  "pdf could not be parsed; no metadata to inspect": {
    zh: "PDF 无法解析，无元数据可供检查",
    en: "PDF could not be parsed; no metadata to inspect",
  },
  "no readable pdf source_path available for hidden/prompt-injection scan": {
    zh: "无可读 PDF 源文件，跳过隐藏文本与提示注入扫描",
    en: "No readable PDF source path available for hidden/prompt-injection scan",
  },
  "no readable pdf source_path available for occlusion/clipping scan": {
    zh: "无可读 PDF 源文件，跳过遮挡块与裁剪图像扫描",
    en: "No readable PDF source path available for occlusion/clipping scan",
  },
  "no readable pdf source_path available for vector curve duplication scan": {
    zh: "无可读 PDF 源文件，跳过矢量曲线重复扫描",
    en: "No readable PDF source path available for vector curve duplication scan",
  },
  // Tier / runtime skip reasons
  "skipped in fast tier": {
    zh: "快速档位已跳过（可在完整档位或定向探针中运行）",
    en: "Skipped in Fast tier",
  },
  "heavy detector skipped in fast tier": {
    zh: "深度检测器在快速档位已跳过",
    en: "Heavy detector skipped in Fast tier",
  },
};

export function localizeSkipReason(reason: string, lang: UiLanguage): string {
  const raw = (reason ?? "").trim();
  if (!raw) {
    return "";
  }
  const hit = SKIP_REASON_MAP[raw.toLowerCase()];
  if (hit) {
    return hit[lang];
  }
  if (lang === "en") {
    return raw.replace(/\bsource_path\b/g, "source path");
  }
  // Pattern fallbacks for dynamic skip reasons
  if (/^skipped\s*\((.+)\)$/i.test(raw)) {
    const inner = raw.replace(/^skipped\s*\((.+)\)$/i, "$1").trim();
    const innerLoc = SKIP_REASON_MAP[inner.toLowerCase()]?.zh ?? inner;
    return `已跳过（${innerLoc}）`;
  }
  if (/fast tier/i.test(raw)) {
    return "快速档位已跳过";
  }
  if (/disabled|not enabled/i.test(raw)) {
    return "当前配置未启用该检测器";
  }
  if (/dependency|not installed|missing/i.test(raw)) {
    return `缺少运行依赖，已跳过（${raw}）`;
  }
  return raw;
}

/* -------------------------------------------------------------------------- */
/* 7. Offline tool-call summary localizer (`agent_primitives.py`)             */
/* -------------------------------------------------------------------------- */

function parseVerdict(raw: string): Verdict | null {
  const v = raw.trim().toLowerCase();
  if (v === "flagged" || v === "suspect" || v === "clean") {
    return v;
  }
  return null;
}

function parseSeverity(raw: string): Severity | null {
  const s = raw.trim().toLowerCase();
  if (s === "high" || s === "medium" || s === "low" || s === "info") {
    return s;
  }
  return null;
}

export function localizeToolSummary(summary: string, lang: UiLanguage): string {
  const raw = (summary ?? "").trim();
  if (!raw) {
    return "";
  }

  // 1. `{filename}: {p}p, {imgs} imgs, {tables} tables`
  const ovMatch = /^(.+?):\s*(\d+)p,\s*(\d+)\s+imgs,\s*(\d+)\s+tables$/i.exec(raw);
  if (ovMatch) {
    const [, fname, pages, imgs, tables] = ovMatch;
    return lang === "zh"
      ? `${fname}：${pages} 页、${imgs} 张图、${tables} 张表`
      : `${fname}: ${pages} pages, ${imgs} figures, ${tables} tables`;
  }

  // 2. `{n} issues (verdict={v}, score={s}[, {e} detector error(s)])`
  const listIssMatch =
    /^(\d+)\s+issues\s+\(verdict=([a-z]+),\s*score=([^,)]+)(?:,\s*(\d+)\s+detector error\(s\))?\)$/i.exec(
      raw,
    );
  if (listIssMatch) {
    const [, n, vRaw, score, errs] = listIssMatch;
    const verdict = parseVerdict(vRaw);
    const vLabel = verdict ? getVerdictLabel(verdict, lang) : vRaw;
    if (lang === "zh") {
      const errPart = errs ? `，${errs} 项检测器错误` : "";
      return `共 ${n} 项异常（结论：${vLabel}，风险分=${score}${errPart}）`;
    }
    const errPart = errs
      ? `, ${errs} detector ${errs === "1" ? "error" : "errors"}`
      : "";
    return `${n} ${n === "1" ? "issue" : "issues"} (verdict: ${vLabel}, score=${score}${errPart})`;
  }

  // 3. `issue {iid} ({sev}, {m} findings)`
  const inspectIssMatch = /^issue\s+([^\s(]+)\s+\(([a-z]+),\s*(\d+)\s+findings\)$/i.exec(
    raw,
  );
  if (inspectIssMatch) {
    const [, iid, sRaw, m] = inspectIssMatch;
    const sev = parseSeverity(sRaw);
    const sLabel = sev ? getSeverityLabel(sev, lang) : sRaw;
    if (lang === "zh") {
      return `异常 ${iid}（${sLabel}危，${m} 项发现）`;
    }
    return `Issue ${iid} (${sLabel}, ${m} ${m === "1" ? "finding" : "findings"})`;
  }

  // 4. `{n} matching findings (showing {k} from offset {o})`
  const listFndMatch =
    /^(\d+)\s+matching findings \(showing (\d+) from offset (\d+)\)$/i.exec(raw);
  if (listFndMatch) {
    const [, n, k, o] = listFndMatch;
    if (lang === "zh") {
      return `共匹配 ${n} 项发现（自偏移 ${o} 起显示 ${k} 项）`;
    }
    return `${n} matching ${n === "1" ? "finding" : "findings"} (showing ${k} from offset ${o})`;
  }

  // 5. `table {tid}: {r}/{tot} rows`
  const tblMatch = /^table\s+(.+?):\s*(\d+)\/(\d+)\s+rows$/i.exec(raw);
  if (tblMatch) {
    const [, tid, r, tot] = tblMatch;
    return lang === "zh"
      ? `表格 ${tid}：已读取 ${r}/${tot} 行`
      : `Table ${tid}: ${r}/${tot} rows`;
  }

  // 6. `{det}: {n} findings (parse_pdf_calls={c})`
  const probeMatch = /^([a-z0-9_]+):\s*(\d+)\s+findings \(parse_pdf_calls=(\d+)\)$/i.exec(
    raw,
  );
  if (probeMatch) {
    const [, det, n, calls] = probeMatch;
    const detLabel = getDetectorLabel(det, lang);
    if (lang === "zh") {
      return `${detLabel}：${n} 项发现（PDF 重解析=${calls} 次）`;
    }
    return `${detLabel}: ${n} ${n === "1" ? "finding" : "findings"} (0 PDF re-parses)`.replace(
      "0 PDF re-parses",
      `${calls} PDF ${calls === "1" ? "re-parse" : "re-parses"}`,
    );
  }

  // 7. `rendered page {p} -> {path}`
  const renderMatch = /^rendered page (\d+)\s*->\s*(.+)$/i.exec(raw);
  if (renderMatch) {
    const [, pg, rel] = renderMatch;
    return lang === "zh"
      ? `已渲染页面 ${pg} → ${rel}`
      : `Rendered page ${pg} → ${rel}`;
  }

  // 8. `{test_type} recomputed_p={val}`
  const statMatch = /^([A-Za-z0-9_/-]+)\s+recomputed_p=(.+)$/i.exec(raw);
  if (statMatch) {
    const [, tt, val] = statMatch;
    const valZh = val === "True" ? "一致" : val === "False" ? "不一致" : val;
    return lang === "zh"
      ? `${localizeTechToken(tt, "zh")} 复算结果=${valZh}`
      : `${localizeTechToken(tt, "en")} recomputed=${val}`;
  }

  // 9. `search '{q}': {n} match(es)`
  const searchMatch = /^search '([^']*)':\s*(\d+)\s+match\(es\)$/i.exec(raw);
  if (searchMatch) {
    const [, q, n] = searchMatch;
    return lang === "zh"
      ? `检索 '${q}'：命中 ${n} 处`
      : `Search '${q}': ${n} ${n === "1" ? "match" : "matches"}`;
  }

  // 10. `error: {msg}`
  const errMatch = /^error:\s*(.+)$/i.exec(raw);
  if (errMatch) {
    return lang === "zh" ? `错误：${errMatch[1]}` : `Error: ${errMatch[1]}`;
  }

  return raw;
}

/* -------------------------------------------------------------------------- */
/* 8. Offline deterministic answer localizer (`agent_primitives.py`)          */
/* -------------------------------------------------------------------------- */

function localizeOfflineLineZh(line: string): string {
  const trimmed = line.trim();
  if (!trimmed) {
    return line;
  }

  // 1. Streaming overview line:
  // `**{fname}** ({p} pages, {i} figures, {t} tables) — Verdict: **{VERDICT}** (score `{score}`, {ic} issues from {fc} calibrated findings).`
  const ovStream =
    /^\*\*(.+?)\*\* \((\d+) pages,\s*(\d+) figures,\s*(\d+) tables\) — Verdict: \*\*([A-Z]+)\*\* \(score `([^`]+)`,\s*(\d+) issues from (\d+) calibrated findings\)\.$/.exec(
      trimmed,
    );
  if (ovStream) {
    const [, fname, p, figs, tbls, vRaw, score, ic, fc] = ovStream;
    const v = parseVerdict(vRaw);
    const vZh = v ? getVerdictLabel(v, "zh") : vRaw;
    return `**${fname}**（${p} 页、${figs} 张图、${tbls} 张表）— 排查结论：**${vZh}**（风险分 \`${score}\`，由 ${fc} 项校准发现聚合为 ${ic} 项异常）。`;
  }

  // 2. Non-streaming overview lines:
  const ovDoc = /^Document:\s*(.+?) \((\d+) pages,\s*(\d+) figures,\s*(\d+) tables\)\.$/.exec(
    trimmed,
  );
  if (ovDoc) {
    const [, fname, p, figs, tbls] = ovDoc;
    return `文档：**${fname}**（${p} 页、${figs} 张图、${tbls} 张表）。`;
  }
  const ovVerdict =
    /^Screening verdict:\s*([a-z]+) \(score=([^,]+),\s*(\d+) issues from (\d+) calibrated findings\)\.$/.exec(
      trimmed,
    );
  if (ovVerdict) {
    const [, vRaw, score, ic, fc] = ovVerdict;
    const v = parseVerdict(vRaw);
    const vZh = v ? getVerdictLabel(v, "zh") : vRaw;
    return `排查结论：**${vZh}**（风险分 \`${score}\`，由 ${fc} 项校准发现聚合为 ${ic} 项异常）。`;
  }

  // 3. Section headings:
  if (trimmed === "### Prioritized Triage Issues") {
    return "### 优先分诊异常";
  }
  if (trimmed === "### Detector Errors") {
    return "### 检测器错误";
  }
  if (trimmed === "Top prioritized issues:") {
    return "### 优先分诊异常";
  }
  const matchSigHeading = /^### Matching Signals \((\d+) total\)$/.exec(trimmed);
  if (matchSigHeading) {
    return `### 匹配取证信号（共 ${matchSigHeading[1]} 项）`;
  }
  const textSearchHeading =
    /^### Text Search for `([^`]+)` \((\d+) match\(es\)\)$/.exec(trimmed);
  if (textSearchHeading) {
    return `### 全文检索 \`${textSearchHeading[1]}\`（命中 ${textSearchHeading[2]} 处）`;
  }
  const inspectHeading =
    /^### \[([A-Z]+)\] (.+?) \((\d+) signals\)$/.exec(trimmed);
  if (inspectHeading) {
    const [, sRaw, issTitle, cnt] = inspectHeading;
    const sev = parseSeverity(sRaw);
    const sevZh = sev ? getSeverityLabel(sev, "zh") : sRaw;
    return `### [${sevZh}] ${localizeIssueTitle(issTitle, "zh")}（${cnt} 项信号）`;
  }
  const focusedHeading =
    /^Focused Issue \[([A-Z]+)\] (.+?) \((\d+) findings\):$/.exec(trimmed);
  if (focusedHeading) {
    const [, sRaw, issTitle, cnt] = focusedHeading;
    const sev = parseSeverity(sRaw);
    const sevZh = sev ? getSeverityLabel(sev, "zh") : sRaw;
    return `### [${sevZh}] ${localizeIssueTitle(issTitle, "zh")}（${cnt} 项发现）`;
  }

  // 4. Bullet: inspect_issue member line:
  // `- **{det}** (`{kind}` · {loc}): {title} — {detail}`
  // Note: `{loc}` may contain nested parentheses such as `cell (1,2) (+15 more)`
  // or `blocks: (0,0), (0,7)`.
  const inspectBullet =
    /^- \*\*([a-z0-9_]+)\*\* \(`([a-z0-9_]+)` · (.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (inspectBullet) {
    const [, det, kind, loc, title, detail = ""] = inspectBullet;
    const detZh = getDetectorLabel(det, "zh");
    const kindZh = localizeEvidenceKind(kind, "zh");
    const locZh = localizeLocation(loc, "zh");
    const titleZh = localizeFindingTitle(title, "zh");
    const detailZh = detail ? localizeFindingDetail(detail, "zh") : "";
    return `- **${detZh}**（\`${kindZh}\` · ${locZh}）：${titleZh}${detailZh ? ` — ${detailZh}` : ""}`;
  }

  // 5. Bullet: list_issues line:
  // `- **[{SEV}]** `{det}` (×{n}) — {issTitle}` (optional `{det}`)
  const issueBullet =
    /^- \*\*\[([A-Z]+)\]\*\*(?: `([^`]+)`)? \(×(\d+)\) — (.+)$/.exec(trimmed);
  if (issueBullet) {
    const [, sRaw, det, cnt, issTitle] = issueBullet;
    const sev = parseSeverity(sRaw);
    const sevZh = sev ? getSeverityLabel(sev, "zh") : sRaw;
    const detTag = det
      ? ` \`${det in DETECTOR_LABELS ? getDetectorLabel(det, "zh") : localizeTechToken(det, "zh")}\``
      : "";
    return `- **[${sevZh}]**${detTag}（×${cnt}）— ${localizeIssueTitle(issTitle, "zh")}`;
  }

  // 6. Bullet: list_findings line:
  // `- **[{SEV}]** `{det}` ({loc}): {title} — {detail}`
  const findingBullet =
    /^- \*\*\[([A-Z]+)\]\*\* `([a-z0-9_]+)` \((.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (findingBullet) {
    const [, sRaw, det, loc, title, detail = ""] = findingBullet;
    const sev = parseSeverity(sRaw);
    const sevZh = sev ? getSeverityLabel(sev, "zh") : sRaw;
    const detZh = getDetectorLabel(det, "zh");
    const locZh = localizeLocation(loc, "zh");
    const titleZh = localizeFindingTitle(title, "zh");
    const detailZh = detail ? localizeFindingDetail(detail, "zh") : "";
    return `- **[${sevZh}]** \`${detZh}\`（${locZh}）：${titleZh}${detailZh ? ` — ${detailZh}` : ""}`;
  }

  // 7. Bullet: search_document_text line:
  // `- **Page {n}**: "{snippet}"`
  const searchBullet = /^- \*\*Page (\d+)\*\*:\s*("[\s\S]*")$/.exec(trimmed);
  if (searchBullet) {
    return `- **第 ${searchBullet[1]} 页**：${searchBullet[2]}`;
  }

  // 8. Bullet: non-streaming `answer_query` lines:
  const nsMember =
    /^- \(([a-z0-9_]+) · ([a-z0-9_]+) · (.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (nsMember) {
    const [, det, kind, loc, title, detail = ""] = nsMember;
    const detailZh = detail ? localizeFindingDetail(detail, "zh") : "";
    return `-（${getDetectorLabel(det, "zh")} · ${localizeEvidenceKind(kind, "zh")} · ${localizeLocation(loc, "zh")}）：${localizeFindingTitle(title, "zh")}${detailZh ? ` — ${detailZh}` : ""}`;
  }
  const nsIssue = /^- \[([A-Z]+)\] \((?:([^,]+),\s*)?(\d+)x\) (.+)$/.exec(trimmed);
  if (nsIssue) {
    const [, sRaw, det, cnt, issTitle] = nsIssue;
    const sev = parseSeverity(sRaw);
    const sevZh = sev ? getSeverityLabel(sev, "zh") : sRaw;
    const detPart = det
      ? `${det in DETECTOR_LABELS ? getDetectorLabel(det, "zh") : localizeTechToken(det, "zh")}，`
      : "";
    return `- [${sevZh}]（${detPart}×${cnt}）${localizeIssueTitle(issTitle, "zh")}`;
  }

  // 9. Detector error bullet: `- `{det}`: {msg}`
  const detErrBullet = /^- `([a-z0-9_]+)`:\s*(.+)$/.exec(trimmed);
  if (detErrBullet) {
    return `- \`${getDetectorLabel(detErrBullet[1], "zh")}\`：${detErrBullet[2]}`;
  }

  // 10. Offline boilerplate disclaimers
  if (
    /^_Offline deterministic summary assembled strictly from read-only forensic tools\./i.test(
      trimmed,
    )
  ) {
    return "_离线确定性摘要完全由只读取证工具汇总生成。点击下方任意证据标签，即可在右侧抽屉查看原图、PDF 页面或表格数据。_";
  }
  if (
    /^Note:\s*Generated deterministically offline from calibrated screening signals/i.test(
      trimmed,
    )
  ) {
    return "_注：本摘要由已校准的离线排查信号确定性生成（无需 LLM API 密钥）。如需模型解读，请配置 `MANUSIFT_LLM_API_KEY` 并切换至 LLM 模式。_";
  }

  return line;
}

function localizeOfflineLineEn(line: string): string {
  const trimmed = line.trim();
  if (!trimmed) {
    return line;
  }

  const inspectHeading =
    /^### \[([A-Z]+)\] (.+?) \((\d+) signals\)$/.exec(trimmed);
  if (inspectHeading) {
    const [, sRaw, issTitle, cnt] = inspectHeading;
    return `### [${sRaw}] ${localizeIssueTitle(issTitle, "en")} (${cnt} signals)`;
  }

  const focusedHeading =
    /^Focused Issue \[([A-Z]+)\] (.+?) \((\d+) findings\):$/.exec(trimmed);
  if (focusedHeading) {
    const [, sRaw, issTitle, cnt] = focusedHeading;
    return `Focused Issue [${sRaw}] ${localizeIssueTitle(issTitle, "en")} (${cnt} findings):`;
  }

  // Normalize raw snake_case detector IDs and evidence kinds in English mode
  const inspectBullet =
    /^- \*\*([a-z0-9_]+)\*\* \(`([a-z0-9_]+)` · (.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (inspectBullet) {
    const [, det, kind, loc, title, detail = ""] = inspectBullet;
    const detEn = getDetectorLabel(det, "en");
    const kindEn = localizeEvidenceKind(kind, "en");
    const locEn = localizeLocation(loc, "en");
    const titleEn = localizeFindingTitle(title, "en");
    const detailEn = detail ? localizeFindingDetail(detail, "en") : "";
    return `- **${detEn}** (\`${kindEn}\` · ${locEn}): ${titleEn}${detailEn ? ` — ${detailEn}` : ""}`;
  }

  const issueBullet =
    /^- \*\*\[([A-Z]+)\]\*\*(?: `([^`]+)`)? \(×(\d+)\) — (.+)$/.exec(trimmed);
  if (issueBullet) {
    const [, sRaw, det, cnt, issTitle] = issueBullet;
    const detTag = det
      ? ` \`${det in DETECTOR_LABELS ? getDetectorLabel(det, "en") : localizeTechToken(det, "en")}\``
      : "";
    return `- **[${sRaw}]**${detTag} (×${cnt}) — ${localizeIssueTitle(issTitle, "en")}`;
  }

  const findingBullet =
    /^- \*\*\[([A-Z]+)\]\*\* `([a-z0-9_]+)` \((.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (findingBullet) {
    const [, sRaw, det, loc, title, detail = ""] = findingBullet;
    const detEn = getDetectorLabel(det, "en");
    const locEn = localizeLocation(loc, "en");
    const titleEn = localizeFindingTitle(title, "en");
    const detailEn = detail ? localizeFindingDetail(detail, "en") : "";
    return `- **[${sRaw}]** \`${detEn}\` (${locEn}): ${titleEn}${detailEn ? ` — ${detailEn}` : ""}`;
  }

  const nsMember =
    /^- \(([a-z0-9_]+) · ([a-z0-9_]+) · (.+?)\):\s*(.+?)(?:\s*—\s*(.*))?$/.exec(
      trimmed,
    );
  if (nsMember) {
    const [, det, kind, loc, title, detail = ""] = nsMember;
    const detailEn = detail ? localizeFindingDetail(detail, "en") : "";
    return `- (${getDetectorLabel(det, "en")} · ${localizeEvidenceKind(kind, "en")} · ${localizeLocation(loc, "en")}): ${localizeFindingTitle(title, "en")}${detailEn ? ` — ${detailEn}` : ""}`;
  }

  const nsIssue = /^- \[([A-Z]+)\] \((?:([^,]+),\s*)?(\d+)x\) (.+)$/.exec(trimmed);
  if (nsIssue) {
    const [, sRaw, det, cnt, issTitle] = nsIssue;
    const detPart = det
      ? `${det in DETECTOR_LABELS ? getDetectorLabel(det, "en") : localizeTechToken(det, "en")}, `
      : "";
    return `- [${sRaw}] (${detPart}${cnt}x) ${localizeIssueTitle(issTitle, "en")}`;
  }

  const detErrBullet = /^- `([a-z0-9_]+)`:\s*(.+)$/.exec(trimmed);
  if (detErrBullet) {
    return `- \`${getDetectorLabel(detErrBullet[1], "en")}\`: ${detErrBullet[2]}`;
  }

  return line;
}

export function localizeOfflineAnswer(
  answer: string,
  mode: "deterministic_offline" | "llm_assisted",
  lang: UiLanguage,
): string {
  // CRITICAL: Never touch LLM prose
  if (mode === "llm_assisted" || !answer) {
    return answer ?? "";
  }
  const mapper = lang === "zh" ? localizeOfflineLineZh : localizeOfflineLineEn;
  return answer
    .split("\n")
    .map((line) => mapper(line))
    .join("\n");
}

/* -------------------------------------------------------------------------- */
/* 9. v0.3.2 Evidence Coverage, VLM Adjudication & Enrichment localizers      */
/* -------------------------------------------------------------------------- */

const MODALITY_MAP: Readonly<Record<string, BilingualPair>> = {
  text_and_statistics: {
    zh: "文本与统计",
    en: "Text & Statistics",
  },
  text_layer: {
    zh: "PDF 文本层",
    en: "PDF Text Layer",
  },
  embedded_images: {
    zh: "嵌入图像",
    en: "Embedded Images",
  },
  pdf_tables: {
    zh: "PDF 表格",
    en: "PDF Tables",
  },
  companion_source_data: {
    zh: "配套原始数据",
    en: "Companion Source Data",
  },
  cross_paper_image_corpus: {
    zh: "跨论文图像库",
    en: "Cross-Paper Image Corpus",
  },
  online_retraction_and_pubpeer_lookup: {
    zh: "在线撤稿与 PubPeer 核查",
    en: "Online Retraction & PubPeer Lookup",
  },
  all_detectors: {
    zh: "全部检测器",
    en: "All Detectors",
  },
};

export function localizeModality(modality: string, lang: UiLanguage): string {
  const raw = (modality ?? "").trim();
  if (!raw) {
    return "";
  }
  const hit = MODALITY_MAP[raw.toLowerCase()];
  if (hit) {
    return hit[lang];
  }
  return humanizeSnakeToken(raw);
}

const TRUNCATION_FLAG_MAP: Readonly<Record<string, BilingualPair>> = {
  truncated_rows: { zh: "行截断", en: "truncated rows" },
  truncated_cols: { zh: "列截断", en: "truncated columns" },
  truncated_sheets: { zh: "工作表截断", en: "truncated worksheets" },
  deadline_hit: { zh: "触及超时上限", en: "time budget limit reached" },
  streamed_no_highlights: {
    zh: "流式解析未读取高亮样式",
    en: "streamed without highlight styles",
  },
  highlights_unavailable: {
    zh: "单元格高亮样式不可用",
    en: "cell highlight styles unavailable",
  },
  fig_split_skipped: {
    zh: "跳过按图号拆分工作表",
    en: "figure-based sheet split skipped",
  },
  cells_truncated: { zh: "单元格数截断", en: "cells truncated" },
  sheets_truncated: { zh: "工作表数截断", en: "worksheets truncated" },
  sheets_truncated_workbooks: {
    zh: "部分工作簿的工作表被截断",
    en: "workbooks with truncated worksheets",
  },
  sheets_skipped: { zh: "部分工作表被跳过", en: "worksheets skipped" },
  cells_skipped: { zh: "部分单元格被跳过", en: "cells skipped" },
  rows_capped: { zh: "行数触及上限", en: "rows capped" },
  budget_exceeded: { zh: "超出分析预算上限", en: "analysis budget exceeded" },
  budget_exceeded_workbooks: {
    zh: "部分工作簿超出分析预算",
    en: "workbooks exceeded analysis budget",
  },
  budget_capped: { zh: "触及分析预算上限", en: "analysis budget capped" },
  src_capped: {
    zh: "原始数据比对数触及上限",
    en: "source-data comparisons capped",
  },
  pdf_capped: {
    zh: "PDF 表格比对数触及上限",
    en: "PDF table comparisons capped",
  },
  truncated: { zh: "内容已截断", en: "truncated" },
};

function localizeTruncationFlags(rawFlags: string, lang: UiLanguage): string {
  const parts = rawFlags
    .split(/,\s*/)
    .map((part) => part.trim())
    .filter((part) => part.length > 0);
  if (parts.length === 0) {
    return lang === "zh" ? "内容已截断" : "truncated";
  }
  const sep = lang === "zh" ? "、" : ", ";
  return parts
    .map((flag) => {
      const hit = TRUNCATION_FLAG_MAP[flag.toLowerCase()];
      if (hit) {
        return hit[lang];
      }
      return humanizeSnakeToken(flag).toLowerCase();
    })
    .join(sep);
}

const STATIC_COVERAGE_REASON_MAP: Readonly<Record<string, BilingualPair>> = {
  low_or_missing_text_layer_possibly_scanned_pdf: {
    zh: "PDF 文本层缺失或字符过少（疑似扫描件 PDF）",
    en: "Low or missing PDF text layer (possibly a scanned PDF)",
  },
  no_substantial_embedded_raster_images: {
    zh: "未提取到有效尺寸的嵌入光栅图像",
    en: "No substantial embedded raster images extracted",
  },
  companion_tables_unextracted: {
    zh: "已附加配套原始数据文件，但未能成功提取任何表格",
    en: "Attached companion source-data files yielded no extracted tables",
  },
  no_companion_source_data_attached: {
    zh: "未附加配套原始数据文件（如 .xlsx / .csv）",
    en: "No companion source-data files attached",
  },
  offline_screening_cannot_verify_cross_paper_reuse_or_external_raw_data: {
    zh: "离线排查无法核验跨论文复图或外部在线原始数据",
    en: "Offline screening cannot verify cross-paper reuse or external online sources",
  },
  no_embedded_images_or_pdf_tables: {
    zh: "未提取到嵌入图像或 PDF 表格",
    en: "No embedded images or PDF tables extracted",
  },
  insufficient_evidence_for_reliable_screening: {
    zh: "可核查证据不足，无法形成可靠排查结论",
    en: "Insufficient evidence for reliable screening",
  },
};

export function localizeCoverageReason(
  reason: string,
  lang: UiLanguage,
): string {
  const raw = (reason ?? "").trim();
  if (!raw) {
    return "";
  }
  const lower = raw.toLowerCase();
  const exact = STATIC_COVERAGE_REASON_MAP[lower];
  if (exact) {
    return exact[lang];
  }

  // `detector_failures_present:<N>`
  const detFailMatch = /^detector_failures_present:(\d+)$/i.exec(raw);
  if (detFailMatch) {
    const count = Number.parseInt(detFailMatch[1], 10);
    if (lang === "zh") {
      return `存在 ${count} 项检测器执行失败`;
    }
    return `${count} ${count === 1 ? "detector" : "detectors"} failed during screening`;
  }

  // `sole_modality_detector_failure:<modality>`
  const soleFailMatch = /^sole_modality_detector_failure:(.+)$/i.exec(raw);
  if (soleFailMatch) {
    const modLabel = localizeModality(soleFailMatch[1], lang);
    if (lang === "zh") {
      return `唯一可用证据模态（${modLabel}）上的检测器执行失败`;
    }
    return `Detector failure on the sole available modality (${modLabel})`;
  }

  // `companion_data_truncated` / `companion_data_truncated:<flags>` / `companion_data_truncated:<detector>:<cap_key>`
  if (
    lower === "companion_data_truncated" ||
    lower.startsWith("companion_data_truncated:")
  ) {
    const parts = raw.split(":");
    if (parts.length >= 3) {
      const det = parts[1].trim();
      const capKey = parts.slice(2).join(":").trim();
      const detLabel = getDetectorLabel(det, lang);
      const flagsLabel = localizeTruncationFlags(capKey, lang);
      return lang === "zh"
        ? `配套原始数据在「${detLabel}」中触发截断或限额（${flagsLabel}）`
        : `Companion source data truncated or capped in ${detLabel} (${flagsLabel})`;
    }
    if (parts.length === 2 && parts[1].trim()) {
      const flagsLabel = localizeTruncationFlags(parts[1], lang);
      return lang === "zh"
        ? `配套原始数据存在截断或解析限额（${flagsLabel}）`
        : `Companion source data truncated or capped (${flagsLabel})`;
    }
    return lang === "zh"
      ? "配套原始数据存在截断或解析限额"
      : "Companion source data truncated or capped";
  }

  // `pdf_text_truncated` / `pdf_text_truncated:<flags>` / `pdf_text_truncated:<detector>:<cap_key>`
  if (
    lower === "pdf_text_truncated" ||
    lower.startsWith("pdf_text_truncated:")
  ) {
    const parts = raw.split(":");
    if (parts.length >= 3) {
      const det = parts[1].trim();
      const capKey = parts.slice(2).join(":").trim();
      const detLabel = getDetectorLabel(det, lang);
      const flagsLabel = localizeTruncationFlags(capKey, lang);
      return lang === "zh"
        ? `PDF 文本/表格在「${detLabel}」中触发截断或限额（${flagsLabel}）`
        : `PDF text or tables truncated or capped in ${detLabel} (${flagsLabel})`;
    }
    if (parts.length === 2 && parts[1].trim()) {
      const flagsLabel = localizeTruncationFlags(parts[1], lang);
      return lang === "zh"
        ? `PDF 文本/表格存在截断或解析限额（${flagsLabel}）`
        : `PDF text or tables truncated or capped (${flagsLabel})`;
    }
    return lang === "zh"
      ? "PDF 文本或表格存在截断或解析限额"
      : "PDF text or tables truncated or capped";
  }

  // Clean fallback: never leak raw snake_case tokens
  if (raw.includes(":")) {
    const segments = raw
      .split(":")
      .map((seg) => seg.trim())
      .filter((seg) => seg.length > 0)
      .map((seg) =>
        seg.includes(",")
          ? localizeTruncationFlags(seg, lang)
          : localizeTechToken(seg, lang),
      );
    return segments.join(lang === "zh" ? "：" : ": ");
  }
  return localizeTechToken(raw, lang);
}

const VLM_CLASSIFICATION_MAP: Readonly<
  Record<VlmClassification, BilingualPair>
> = {
  confirmed_experimental_duplication: {
    zh: "确认为实验图像重复/复用",
    en: "Confirmed Experimental Duplication",
  },
  confirmed_splicing_or_tampering: {
    zh: "确认为图像拼接或篡改",
    en: "Confirmed Splicing or Tampering",
  },
  benign_schematic_or_diagram: {
    zh: "良性示意图或流程图",
    en: "Benign Schematic or Diagram",
  },
  benign_colorbar_or_legend: {
    zh: "良性色条或图例符号",
    en: "Benign Colorbar or Legend",
  },
  benign_unrelated_similarity: {
    zh: "良性无关相似",
    en: "Benign Unrelated Similarity",
  },
  inconclusive: {
    zh: "暂无法定论",
    en: "Inconclusive",
  },
};

export function localizeVlmClassification(
  cls: VlmClassification,
  lang: UiLanguage,
): string {
  const hit = VLM_CLASSIFICATION_MAP[cls];
  if (hit) {
    return hit[lang];
  }
  return humanizeSnakeToken(String(cls));
}

const VLM_ACTION_MAP: Readonly<Record<VlmAction, BilingualPair>> = {
  promote_to_high: {
    zh: "升级为高危",
    en: "Promote to High",
  },
  keep_medium: {
    zh: "维持中危",
    en: "Keep Medium",
  },
  demote_to_info: {
    zh: "降级为提示",
    en: "Demote to Info",
  },
};

export function localizeVlmAction(
  action: VlmAction,
  lang: UiLanguage,
): string {
  const hit = VLM_ACTION_MAP[action];
  if (hit) {
    return hit[lang];
  }
  return humanizeSnakeToken(String(action));
}

const CITATION_SOURCE_MAP: Readonly<Record<string, BilingualPair>> = {
  local_rw_index: {
    zh: "本地撤稿索引",
    en: "Local Retraction Watch",
  },
  crossref_api: {
    zh: "Crossref 在线接口",
    en: "Crossref API",
  },
};

export function localizeCitationSource(
  source: string,
  lang: UiLanguage,
): string {
  const raw = (source ?? "").trim();
  if (!raw) {
    return "";
  }
  const hit = CITATION_SOURCE_MAP[raw.toLowerCase()];
  if (hit) {
    return hit[lang];
  }
  return humanizeSnakeToken(raw);
}
