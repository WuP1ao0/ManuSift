# ManuSift v2 — 1,000 篇全量评测基准交付报告（`bench_500`）

本基准严格依据已拍板的产品偏好 **1A / 2A / 3B / 4B** 构建完成：共 **500 篇干净正样本 + 500 篇 1:1 配对硬负样本 = 1,000 篇唯一干净 PDF**，已完成全局跨分片去重、首页标题/DOI 一致性体检、三群组快捷泄漏审计、防泄漏 `pHash≤4` 分组 60/20/20 切分、`val_20` 单向哈希封条验签以及 500 篇 `gold.v2.json` 位点抽取与 `pymupdf` 真实页码定位。

---

## 一、语料规模与领域 × 模态实得矩阵（500 正 + 500 硬负 = 1,000 篇）

| 领域 Domain | 图像复用 | 图像篡改 | 表格/SourceData | 统计不一致 | 文本/论文工厂 | 引用/元数据 | 领域合计（可证篇数） |
|---|---:|---:|---:|---:|---:|---:|---:|
| `biomedical_life` | 35 | 28 | 25 | 25 | 20 | 17 | **150** (91) |
| `clinical_epi` | 28 | 20 | 20 | 20 | 15 | 12 | **115** (38) |
| `chem_materials` | 19 | 9 | 28 | 30 | 12 | 12 | **110** (18) |
| `psych_econ_social` | 1 | 4 | 26 | 14 | 16 | 9 | **70** (11) |
| `cs_ai_eng` | 3 | 3 | 12 | 10 | 20 | 7 | **55** (7) |
| **合计** | **86** | **64** | **111** | **99** | **83** | **57** | **500** (165) |

### 获取渠道、伴随附件与期刊多样性
- **正样本获取构成**：自然无水印 **247 篇（49.4%）**（`open_api` 206 + `pilot_50_seed` 40 + 其他自然源 1），经过严格复检的无损 PDF 水印层剥离 **253 篇（50.6%）**（不重压底层 `Image XObject`，仅剥离 Annotation/Form XObject/OCG 水印层并复检 `pymupdf` 文本+红章视觉检查）。
- **伴随附件（Source Data / SI）**：**59 / 500 篇**正样本携带本地已下载伴随附件。
- **期刊覆盖多样性**：500 篇正样本覆盖 **229 本不同期刊**，无单一期刊垄断（Top-5 期刊：Scientific Reports (54)，PLoS ONE (23)，Cell Death and Disease (14)，Journal of Experimental & Clinical Cancer Research (14)，European review for medical and pharmacological sciences (12)）。
- **1:1 配对硬负样本质量**：跨分片合并揪出 89 篇重复负样本并完成 **89/89 Tier-1 同刊自动重配**；最终 500 篇唯一硬负样本中 **Tier-1 同刊 482 篇（96.4%）**、Tier-2 同主题同出版商 18 篇（3.6%），全局 **1,000/1,000 唯一 DOI、1,000/1,000 唯一 SHA-256、0 缺失、0 撞车**。
- **全库 1,000 篇首页标题/DOI 一致性体检**：500 篇负样本 0 错配；500 篇正样本发现 **2 篇**疑似预印本错配（`10.1038/s41598-025-22171-3`、`10.1186/s40359-024-01548-5`，均在 `gold.v2.json:qa_flags` 中显式标记 `title_firstpage_mismatch_suspect` 供人工替换/剔除）。

---

## 二、全局快捷泄漏审计（三群组分层实测）

| 组别 | 样本量（正/负） | 全特征 5-Fold AUC [95% CI] | 去元数据脱敏 AUC | 再去 `log_bytes` AUC | 门禁结论 |
|---|---:|---:|---:|---:|---|
| **A. 全量语料** | 500 / 500 | **0.5597** [0.5263, 0.5966] | 0.5481 | 0.5133 | **PASS** |
| **B. 自然无水印子集** | 247 / 247 | **0.5315** [0.4802, 0.5845] | 0.4350 | 0.4248 | **PASS** |
| **C. 无损去水印子集** | 253 / 253 | **0.7169** [0.6725, 0.7597] | 0.6808 | **0.4890** | **LEAK_SUSPECT** |

**关键审计洞察（防止隐性作弊）**：
- 三组中的撤稿关键词特征（`first2_retract_hits`、`title_has_retracted`）AUC 均为 **0.500**（完全消除文字/水印捷径），期刊 one-hot 均 ≈ 0.500；
- C 组（去水印子集）的 `0.7183` 并非 `pikepdf` 指纹（`producer` 中 `pikepdf` 出现 0 次），而是**获取渠道混杂**：去水印正样本为出版商排版 PDF（长 Springer/iText producer + 中位 2.89 MB），配对负样本多为仓储/预印本 PDF（短 producer + 中位 1.77 MB），且与 B 组方向相反在全量 A 组发生辛普森抵消；
- **下游硬性评测规范**：评测 `manusift-core` 或 Agent 时，必须禁用 `producer`/`creator`/`file_size` 渠道特征并同时按 **B 组（自然无水印）与 C 组（去水印）分集报告**（去掉 `producer_len` 与 `log_bytes` 后 C 组 AUC 为 **0.4787**，完全随机）。

---

## 三、防泄漏 60% / 20% / 20% 分组切分与 `val_20` 单向封条

| 指标 | 随机 60/20/20 基线 | 分组分层 60/20/20（已采用） |
|---|---:|---:|
| Dev / Calib / Val 规模（正+负） | 600 / 200 / 200 | **600 (300+300) / 200 (100+100) / 200 (100+100)** |
| 跨集作者共享论文对 | 48 | **0** |
| 跨集 `pHash ≤ 4` 相似对泄漏率 | 48.44% | **0.00%** |
| Domain×Modality 加权分布偏差 TV | 0.0880 | **0.0256** |

- **图构建**：1,000 篇共 403 个连通分量（最大 54 篇位于 `dev`，365 个为独立单对），已加入高频出版社 Logo/模板图护栏（剔除 6 枚跨 >10 篇共享的模板 hash，防止误连巨簇），保留 64 对真实跨论文 `pHash≤4` 相似边且 0 对跨集。
- **封存验证集封条**：`manifests/val_sealed.lock.json`（200 篇，根 SHA-256：`ea9b8cd1c22a0044cea836b499f59ec1addcc6822c30101f5c6c0f853016d5ce`），已独立运行 `scripts/verify_seal.py` 验证通过（退出码 0）。

---

## 四、`gold.v2.json` 位点真值与 4B 拒答切片统计（500 正样本，8,280 页）

- **通告可得性**：A 类（明示具体图/表/统计位点）**183 篇（36.6%）** / B 类（泛化可读）**194 篇（38.8%）** / C 类（反爬/缺失）**123 篇（24.6%）**；含 PubPeer 链接 **302 篇（60.4%）**；直继 Pilot-50 人工核验锚点 **18 篇**。
- **严格可证 vs 不可证拒答切片（4B）**：
  - `verifiable_from_artifacts = true`：**165 篇（33.0%）**——全部经 `pymupdf` 在本地干净 PDF 文本层实证定位到真实页码与目标图/表；
  - `verifiable_from_artifacts = false`（显式拒答切片）：**335 篇（67.0%）**——逐条记录 `unverifiable_reason`（B 类泛化 176、C 类仅 token 120、外部伦理/审稿/署名 16、通告点名但 PDF 未检出 14、Pilot 核定不可证 8、无定位 3）。
- **`val_20` 人工终审包**：已生成 `manifests/val20_review_packet.md`（40 篇 A 类全审 + 37 篇 B 类快审 + 5 篇 C 类抽审，总计约 **7.8 小时**人工终审即可锁定高保真 `val_20` 金标）。

---

## 五、关键交付产物索引

- 统一位点真值清单（1,000 篇）：`benchmarks/bench_500/manifests/gold.v2.json`
- 原始合并语料清单（1,000 篇）：`benchmarks/bench_500/manifests/corpus_manifest.json`
- 跨分片去重与首页标题体检报告：`benchmarks/bench_500/manifests/global_dedupe_report.json`
- 三群组快捷泄漏审计：`benchmarks/bench_500/manifests/leakage_audit.json`
- 防泄漏分组 60/20/20 切分清单：`benchmarks/bench_500/manifests/split_manifest.json`
- `val_20` 单向哈希封条与验签脚本：`benchmarks/bench_500/manifests/val_sealed.lock.json`、`benchmarks/bench_500/scripts/verify_seal.py`
- `val_20` S4 人工终审工作包：`benchmarks/bench_500/manifests/val20_review_packet.md`
- 各分片与 Stage 2 深度报告：`benchmarks/bench_500/shards/*/shard_report.md`、`manifests/m1_summary.md`、`workstreams/gold_v2/m2_summary.md`
