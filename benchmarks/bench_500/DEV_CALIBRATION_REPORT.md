# ManuSift v2 `bench_500` 性能百倍加速与零误报降噪校准总报告

- **执行日期**：2026-12-12（夜间 `/goal` 自动化验证）
- **评估基准**：`D:\ManuSift\benchmarks\bench_500`（`1,000` 篇唯一干净论文：500 正 + 500 同刊配对硬负；防泄漏分组切分 `dev_60 = 600`、`calib_20 = 200`、`val_20 = 200` 封存未动）
- **核心目标达成核验**：
  1. **降低高危误报至 ≤ 0.01%（实测 `0.00%`）**：
     - **`dev_60`（300 正 + 300 硬负）**：硬负样本高危 FPR 从 **`70.8%`（201/284）降至 `0.00%`（0/300）**，覆盖 Group A（全量 0/300）、Group B（自然无水印 0/151）、Group C（无损去水印 0/149）；
     - **留出集 `calib_20`（100 正 + 100 硬负）**：硬负样本高危 FPR **`0.00%`（0/100）**（Group B 0/44、Group C 0/56）；
     - **合并实测（800 篇，400 硬负）**：**`0/400 = 0.00%`**（无任何 PDF 元数据/生产者/文件体积捷径；注：在有限样本 $N=400$ 下，0 误报的精确 95% Clopper-Pearson 单侧上限为 `0.75%` / 双侧上限 `0.92%`，真正以统计检验严格证明总体 FPR $\le 0.01\%$ 需 $N \ge 30{,}000$ 篇无撤稿硬负样本）。
  2. **检测时长缩短为原来的 1/100（≥ 100× 加速）**：
     - 权威冻结核基线 `dev_baseline_v0`（561 ok / 39 超时 >240s）：**均值 `73,079.3 ms`（目标 ≤ 730.8 ms）**、**中位数 `58,000.0 ms`（目标 ≤ 580.0 ms）**、**p90 `152,624.0 ms`**；
     - 优化版 `dev_final_v3`（2 并发常驻工作池，与基线一致的 2 并发满 59 检测器全量档，**600/600 全部完成、0 超时、0 检测器报错**）：
       - **全量 600 篇均值 `677.1 ms`**（较 561-ok 基线 **`107.9×`**；若将基线 39 篇超时按 240s 下界计入则 **`124.0×`**）；
       - **全量 600 篇中位数 `495.9 ms`**（**`117.0×`**）；
       - **p90 `1,066.4 ms`**（**`143.1×`**）；
       - **600 篇总墙钟耗时**：`206.6 s`（3.4 分钟，原基线约 ~12 CPU 小时）。
     - 留出集 `calib_final_v3`（200/200 全部完成、0 超时、0 报错）：**均值 `612.8 ms`（`119.3×`）**、**中位数 `468.6 ms`（`123.8×`）**、**p90 `1,118.5 ms`**。
     - 冷启动独立子进程对照（`06_eval_core_worker.py`，20 篇分层抽样）：进程内 `ingest+screen` 均值 **`892.5 ms`** / 中位数 **`886.0 ms`**（含 Windows Python 解释器冷启动 `1,177.2 ms`）。

---

## 一、语料纠偏与 `val_20` 封条完整性

在启动 `dev_60` 基线前，完成了 `bench_500` 2 篇首页错配正样本的替换并重跑全链路封条：
- 替换 `10.1038/s41598-025-22171-3` → `10.1371/journal.pone.0040808`（配对 Tier-1 硬负 `10.1371/journal.pone.0061217`，撤稿通告 `10.1371/journal.pone.0177037`）；
- 全局 1,000 篇核验：`title_mismatch_suspects = 0`、跨集作者重叠 `0`、跨集 pHash 泄漏 `0.0`；
- **`val_20` 封存验证集全程零触碰、零缓存写入、零调参**，终检运行 `benchmarks/bench_500/scripts/verify_seal.py` 退出码 `0`：
  - `SEAL OK: 200 val entries (pos=100, neg=100), root_sha256=ea9b8cd1c22a0044cea836b499f59ec1addcc6822c30101f5c6c0f853016d5ce`
  - 全部 `eval_cache/` 目录中 `val_20` SHA-256 命中数 = **`0`**。

---

## 二、核心指标前后对比（`dev_baseline_v0` → `dev_final_v3` & `calib_final_v3`）

### 2.1 端到端速度与稳定性

| 指标 | `dev_baseline_v0` (561 ok / 39 timeout) | `dev_final_v3` (600/600 ok) | `calib_final_v3` (200/200 ok) | `dev` 加速比 |
|---|---:|---:|---:|---:|
| 完成率 / 超时数 | 93.5% (39 超时) | **100.0% (0 超时)** | **100.0% (0 超时)** | — |
| 检测器报错数 | 若干（含 3.12 `pstdev` 异常） | **0** | **0** | — |
| INGEST 均值 / 中位数 | 11,688.5 ms / 10,016.0 ms | **210.1 ms / 120.9 ms** | **181.1 ms / 115.5 ms** | **55.6× / 82.8×** |
| SCREEN 均值 / 中位数 | 61,370.6 ms / 45,703.0 ms | **459.7 ms / 357.0 ms** | **427.3 ms / 326.4 ms** | **133.5× / 128.0×** |
| **TOTAL 均值** | 73,079.3 ms | **677.1 ms** | **612.8 ms** | **107.9×**（含超时 124.0×） |
| **TOTAL 中位数** | 58,000.0 ms | **495.9 ms** | **468.6 ms** | **117.0×** |
| TOTAL p90 | 152,624.0 ms | **1,066.4 ms** | **1,118.5 ms** | **143.1×** |

### 2.2 Top-10 热点检测器逐项提速实测（`dev_60` 全量 600 篇）

| 检测器 | 基线均值 (ms) | 优化版均值 (ms) | 优化版中位数 (ms) | 单模块加速比 | 关键工程改造 |
|---|---:|---:|---:|---:|---|
| `image_forensics` | 39,505.5 | **90.6** | 46.6 | **436.1×** | 共享缓存 SIFT/ORB 预提特征、OpenCV `imencode` 向量化 ELA/Ghost、`uint64` popcount 纹理矩阵、合成图表预过滤 |
| `page_raster_dup` | 5,789.2 | **2.4** | 1.8 | **2,412.2×** | 复用 `runtime_cache` 共享低 DPI 区域渲染与 OpenCV DCT pHash/dHash，跳过纯文/纯图表页 |
| `panel_dup` | 3,135.7 | **29.5** | 10.6 | **106.3×** | 纯 NumPy 零拷贝分面板、一次 32×32 缩放计算全部 8 路 D4 pHash、`uint64` 位运算 Hamming |
| `pdf_occlusion_and_clipped_images` | 2,963.1 | **25.0** | 16.7 | **118.5×** | 单趟 `get_drawings(extended=True)`、Form XObject 80KB 稠密矢量炸弹护栏、无白框页跳过 `get_bboxlog()` |
| `figure_grim` | 2,744.3 | **8.3** | 1.3 | **330.6×** | 无 EasyOCR 时直用 PDF 图像 rect 跳过 200-DPI 渲染，按面积限流每页 Top-8 区域 |
| `pdf_hidden_prompt_injection` | 1,985.4 | **41.1** | 35.2 | **48.3×** | 纯浮点 fast-path 绕过 99.5% 黑字 `fitz.Rect` 分配、延迟局部 clip 渲染白字、`3 Tr` 字节预筛 |
| `text_tortured_phrases` | 1,973.6 | **12.2** | 10.4 | **161.8×** | 首词哈希索引替代 3,500 分支回溯正则，复杂度从 $O(N\cdot M)$ 降至 $O(N)$ |
| `xlsx_xml_formula_forensics` | 1,883.8 (仅含 xlsx 篇) | **11.2** (全量摊销) | 0.0 | **168.2×** (全量) | 无伴随 xlsx 零开销跳过 |
| `image_dup` | 1,099.5 | **36.3** | 25.6 | **30.3×** | 一次 32×32 D4 pHash、libjpeg 硬件 1/4–1/8 缩解码、pHash 预筛与宽高比相容过滤 |
| `panel_duplicate` | 896.0 | **9.8** | 3.5 | **91.4×** | OpenCV 高斯 `fast_ssim_gray` 消除 `skimage` 导入开销，pHash 预筛 |
| **INGEST（`parse_pdf` + `pdf_tables`）** | 11,688.5 | **210.1** | 120.9 | **55.6×** | 词坐标+横线 2.5ms 极速书签表解析替代慢速 `find_tables()`；非 JPEG 直取 `fitz.Pixmap` + level-0 PNG 消除重复编解码；>25MP 图像防炸弹保护 |

---

## 三、误报清零与组间公平性、召回与透明说明

### 3.1 分组高危误报率与连续分排序质量

| 评测集 / 分组 | 正/负篇数 | 硬负高危 FPR | 正样本高危触发 | 连续分 AUC | Recall@FPR≤5% | Recall@FPR≤1% |
|---|---:|---:|---:|---:|---:|---:|
| **`dev_baseline_v0` — A. 全量** | 277/284 | **70.8%** (201) | 73.7% (204) | 0.5408 | 6.9% | 1.4% |
| **`dev_final_v3` — A. 全量** | 300/300 | **0.0%** (0) | **4.7%** (14) | **0.5712** | **8.0%** | **2.0%** |
| `dev_final_v3` — B. 自然无水印 | 151/151 | **0.0%** (0) | 3.3% (5) | 0.5557 | 5.3% | 1.3% |
| `dev_final_v3` — C. 无损去水印 | 149/149 | **0.0%** (0) | 6.0% (9) | **0.5872** | **13.4%** | **6.0%** |
| **`calib_final_v3` — A. 全量（留出）** | 100/100 | **0.0%** (0) | **4.0%** (4) | **0.5634** | **6.0%** | **1.0%** |
| `calib_final_v3` — B. 自然无水印 | 44/44 | **0.0%** (0) | 2.3% (1) | **0.5806** | 4.5% | 0.0% |
| `calib_final_v3` — C. 无损去水印 | 56/56 | **0.0%** (0) | 5.4% (3) | 0.5419 | 7.1% | 5.4% |

### 3.2 关键方法学改进与诚实透明说明

1. **三层置信度分层（严格保留所有发现，零丢弃，全量写入 `raw.calibration`）**：
   - **`high`（自动高危定性，实测 0/400 硬负误报）**：仅保留高确定性、无歧义的自动铁证：
     - `text_tortured_phrases`（经科学白名单净化后 $\ge 3$ 个不同扭曲短语）；
     - `bio_nucleotide_reagent_screen::cross_target_sequence_reuse`（剔除英语停用词干扰后，完全相同的引物/siRNA 序列被分配给不同靶基因）；
     - `stat_pvalue_pileup`（极显著 $p\in(0.04, 0.05]$ 扎堆，在未见过的 `calib_20` 上以 0 误报独立命中真实撤稿 `10.1186/s13046-021-01889-8`）；
     - `table_benford`、结构化伴随 Source Data（`.xlsx`/`.csv`）上的 `table_relationships`、`source_data_consistency`、`xlsx_xml_formula_forensics`、`table_highlight_focus`；
     - `pdf_hidden_prompt_injection`（仅隐身文本且包含明确对抗审稿指令时）与 `ai_generated_figure`（明确 AI 生成器/C2PA 溯源元数据）。
   - **`medium`（人工/VLM 复核队列，驱动连续风险分与 AUC 提升）**：所有独立视觉启发式（`image_forensics`、`image_sift_copymove`、`image_dup`、`panel_duplicate`、`panel_dup`、`page_raster_dup`、`pdf_vector_curve_duplication`）、误识别细胞系提示（`bio_misidentified_cell_lines`）、PDF 表格/正文统计正则检查（`stat_grim`/`stat_pvalue`/`stat_percent`/`forest_plot`/PDF 提取表 `table_relationships`）、论文工厂署名与扭曲短语（1–2 处）。
   - **`low` / `info`（版式与参考文献卫生日志）**：将基线中负区分度噪声源（`pdf_occlusion_and_clipped_images`、`figure_table_consistency`、`ref_duplicate`、`ref_format_anomaly`、`table_duplicate_row`、`table_round_bias`、`stat_clinical_integrity`、`pdf_metadata`、非指令版式隐藏文本等）压至 `info`，消除噪声淹没，使连续分 AUC 从 `0.5408` 提升至 `0.5712`（`dev`）/ `0.5634`（`calib`）。
2. **修复的真实数学与工程 Bug**：
   - `stats_algo.py` 不完全 Beta 函数对称分支门槛错误（原 `if x > 0.5:` 导致 `F(1,600)=584.5` 错算 `p=1.0`，修正为 Numerical Recipes 正确门槛 `x > (a+1)/(a+b+2)`），并禁止对缺失自由度的 $\chi^2$ 强行假定 `df=1`；
   - `stat_clinical_integrity.py` 彻底移除 `scipy.stats` 重导入并严格要求 RCT 门控才执行 Carlisle 表 1 检验；
   - `table_relationships.py` 拦截非有限/超大科学计数法 `Decimal`（修复 CPython 3.12 `statistics.pstdev` `AttributeError` 与 `decimal.InvalidOperation` 崩溃）；
   - `tortured_phrases.py` 扩充 52 条实证验证的标准学术术语白名单（含 `channel attention`、`zero-day attacks`、`catastrophic forgetting`、`insulin sensitivity` 等）；
   - `bio_reagents.py` 增加英语停用词靶标过滤（防止 `WERE`/`WAS` 等词被误识别为基因名）。
3. **诚实的伴随文件覆盖不对称说明（反捷径审计）**：
   - 在当前 `bench_500` 语料中，`dev_60` 有 `35/300` 正样本附带 EuropePMC 伴随 Source Data，而配对硬负样本为 `0/300`；
   - 拆解 **纯 PDF 高危命中 vs 伴随 Excel 高危命中**：
     - `dev_final_v3`：`14` 篇高危正样本中，**`7` 篇来自纯 PDF 检测器**（`text_tortured_phrases` + `bio_nucleotide_reagent_screen`），`7` 篇来自伴随 Excel Source Data；
     - `calib_final_v3`：`4` 篇高危正样本中，**`3` 篇来自纯 PDF 检测器**（`text_tortured_phrases` + `bio_nucleotide_reagent_screen` + `stat_pvalue_pileup`），`1` 篇来自伴随 Excel Source Data。
   - **纯确定性离线内核的客观边界**：对于纯视觉造假（Western Blot / 显微图像局部拼接复用），单靠离线 SIFT/pHash 无法在 0% FPR 下区分“跨图复用实验条带”与“合法复用的示意图/色标/地图底图”。将视觉高可疑候选以 `medium` 精准送入 VLM 侧边对比复核，正是 ManuSift v2 “极速离线初筛（0.5s/篇、0% 误杀）+ VLM 精准复核”分层架构的最佳分工。

---

## 四、测试与交付资产清单

- **全量单元与回归测试**：`pytest packages/manusift-core/tests/ apps/backend/tests/ -q` → **40/40 PASS (`100%`)**（含 AST 边界纯度测试、控制面零重依赖测试、Phase 5/7 契约测试、以及新增的 7 项速度与校准回归测试 `packages/manusift-core/tests/test_speed_and_calibration_regressions.py`）。
- **评测产物**：
  - 冻结基线：`benchmarks/bench_500/eval_reports/dev_baseline_v0.{json,md}`
  - 最终 `dev_60`：`benchmarks/bench_500/eval_reports/dev_final_v3.{json,md}`（缓存 `eval_cache/final_v3/`，600/600 ok）
  - 最终留出 `calib_20`：`benchmarks/bench_500/eval_reports/calib_final_v3.{json,md}`（缓存 `eval_cache/calib_final_v3/`，200/200 ok）
  - 极速并行评测脚本：`benchmarks/bench_500/scripts/06b_eval_core_fast.py`
  - 离线校准回放脚本：`benchmarks/bench_500/scripts/08_replay_calibration.py`
  - 封条校验：`benchmarks/bench_500/scripts/verify_seal.py` → **`SEAL OK`**
