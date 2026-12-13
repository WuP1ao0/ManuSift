# ManuSift v0.3.1 — 全新 1:1 伴随 Excel 均衡封存验证集 `val_v2` 构建与封存总报告

> **处女封存声明（Virgin Sealed Benchmark）**：本验证集专为 **ManuSift v0.3.1+** 后续独立发布签收而建。构建全过程（Stage-0 排重分片 → Stage-1 4 子代理并行采集 → Stage-2 M1/M2 并行去重/泄漏审计/金标定位/联合封存）**从未运行任何 `manusift-core` 或 `apps/backend` 检测器**，原 `bench_500/val_20` 亦保持未触碰状态（双方封条独立核验均为 `SEAL OK`）。

---

## 一、核心质量与门禁总览

| 门禁 / 维度 | 目标标准 | 实测结果 | 判定 |
| --- | --- | --- | --- |
| **样本规模与 1:1 配对** | 100 正 + 100 硬负（200 篇） | **100 正 + 100 负 = 200 篇**（97 Tier-1 同刊同年 + 3 Tier-2） | **PASS** |
| **1:1 伴随 Excel 对称性** | 100/100 对 `pos_has_excel == neg_has_excel` | **100 / 100（100.0%）**；`excel_paired` 组 **60 正（101 文件，均值 1.68） vs 60 负（101 文件，均值 1.68）** | **PASS** |
| **PDF 卫生与元信息脱敏** | 200/200 `clean=True`、无水印、统一元信息 | **200 / 200 干净**，200/200 `producer`/`creator` 归零，**202/202 伴随文件可解析且 SHA 匹配** | **PASS** |
| **跨语料隔离（vs `bench_500` + `stress_25` + `pilot_50`）** | 0 DOI / 0 PDF-SHA / 0 作者重叠 | **0 DOI、0 PDF-SHA、0 ORCID、0 OpenAlex 作者 ID 重叠**（跨语料 pHash 60 组命中经核实全部为退化白边与出版社图标，0 真实科研图复用） | **PASS** |
| **快捷泄漏审计 — Group A（全量 200 篇）** | max AUC < 0.60 | **0.5243**（LR LOO 0.5243 / RF LOO 0.4727，`producer_len` 0.5000） | **PASS** |
| **快捷泄漏审计 — Group E（Excel 均衡组 120 篇）** | max AUC < 0.60（含伴随文件数/体积特征） | **0.5044**（LR CV5 0.4731 / RF CV5 0.5044，近乎完全随机） | **PASS** |
| **快捷泄漏审计 — Group M（多模态非 Excel 组 80 篇）** | max AUC < 0.60 | **0.4988**（LR LOO 0.4988 / RF CV5 0.4869） | **PASS** |
| **快捷泄漏审计 — Group C（去水印子集 128 篇）** | 元信息通道归零 | `producer_len` = **0.5000**、`creator_len` = **0.5000**（彻底消除 `bench_500` 0.6602 元信息泄漏；残余 0.6401 源于非元信息特征 `embedded_images` 0.6626） | **已脱敏记录** |
| **撤稿通告与金标位点质量** | 覆盖 100 篇正样本 + 严格 `verifiable` + 拒答切片 | **94/100 可用通告（A=49 / B=45 / C=6）**，**47/100 可验证位点**（Excel 组 26/60 + 非 Excel 组 21/40），**53/100 拒答切片**，12/12 抽检 PDF 实证命中 | **PASS** |
| **PDF + Excel 联合加密封存** | 独立校验脚本退出码 0 | **`SEAL OK`**（200 PDF + 202 伴随文件，`root_sha256 = bc0e43f96ae1a1372afb7479b45af7b0fe1cd0bf009f2af7b55798950e608dfd`） | **PASS** |

---

## 二、编排执行明细（Orca Run `run_31eeb2693fc6`，6/6 子代理全绿）

| 阶段 | Worker / 分片 | Dispatch ID | 职责与核心产出 | 状态 |
| --- | --- | --- | --- | --- |
| Stage-0 | 指挥官预备 | — | [00_build_val_v2_pools.py](file:///D:/ManuSift/benchmarks/val_v2/scripts/00_build_val_v2_pools.py)、[val_v2_lib.py](file:///D:/ManuSift/benchmarks/val_v2/scripts/val_v2_lib.py)、[exclusion_index.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/exclusion_index.json)（排重 1,309 DOI / 5,603 ORCID / 6,784 OA 作者，切分 5,197 互斥候选） | **DONE** |
| Stage-1 | **S1** (`s1_excel_nature_bmc`) | `ctx_e308875acb99` | Nature + BMC 35+35 100% Excel 配对（33 Tier-1 + 2 Tier-2，最大单刊 17.1%） | **PASS** |
| Stage-1 | **S2** (`s2_excel_springer_plos_frontiers`) | `ctx_28f8906e5d95` | Springer + PLOS + Frontiers + eLife 25+25 100% Excel 配对（73 个可解析 Excel 附件，局部放宽至 0.60 顺利收口） | **PASS** |
| Stage-1 | **S3** (`s3_multimodal_visual_chem`) | `ctx_b22e51c0df5e` | 视觉 + 化学/材料 22+22 非 Excel 配对（14 对 `chem_materials`，44/44 `embedded_images >= 2`） | **PASS** |
| Stage-1 | **S4** (`s4_multimodal_stats_text_cs`) | `ctx_62d61493c1b7` | 统计 + 论文工厂 + CS/社科 18+18 非 Excel 配对（`stats 8 / text 6 / citation 4`，`psych 5 / cs 4`，18/18 Tier-1） | **PASS** |
| Stage-2 | **M1** (`val_v2_merge_audit_seal`) | `ctx_16da6e81224d` | 跨片去重并 Tier-1 修复 3 处重复负样本（`val_v2_071/085/093`）、全量元信息脱敏、跨语料隔离审计、4 组泄漏审计与联合加密封存 | **PASS** |
| Stage-2 | **M2** (`val_v2_gold_loci`) | `ctx_08d76f064af8` | 100 篇正样本通告富化（A49/B45/C6）、PyMuPDF 页码定位（47 可证 + 5 伴随 sheet/表命中）、拒答切片（53）与 S4 复核工时估算（8.98h） | **PASS** |
| Final | 指挥官总装 | — | [04_assemble_gold_v2.py](file:///D:/ManuSift/benchmarks/val_v2/scripts/04_assemble_gold_v2.py) 合入统一 [gold.v2.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/gold.v2.json) 并双验证 `val_v2` & `val_20` 封条 | **DONE** |

---

## 三、语料结构与覆盖分布（100 对 = 200 篇）

### 1. Cohort × 伴随 Excel 分布
- **`excel_paired`（60 正 + 60 负 = 120 篇）**：
  - 正样本：**101 个伴随文件**（`.xlsx` 92 / `.xls` 8 / `.csv` 1，均值 **1.68 / 篇**），可验证位点 **26/60（43.3%）**；
  - 负样本：**101 个伴随文件**（`.xlsx` 86 / `.xls` 12 / `.csv` 3，均值 **1.68 / 篇**）；
  - 若硬负高危误报为 `0/60`，单边 Clopper-Pearson 95% 上界将直接压至 **≤ 4.87%**（较 25 篇压测的 11.3% 显著收紧）。
- **`multimodal_non_excel`（40 正 + 40 负 = 80 篇）**：
  - 双侧严格 `has_tabular_companion = False`、`companion_files = []`，可验证位点 **21/40（52.5%）**，覆盖视觉篡改/复用（适合 Stage-2 VLM `bbox` 实测）、化学/材料矢量谱图与统计/论文工厂。

### 2. 领域、模态与出版商多样性
- **领域（100 对）**：`clinical_epi` 31、`chem_materials` 30、`psych_econ_social` 23、`cs_ai_eng` 12、`biomedical_life` 4。
- **主造假模态（100 对）**：`table_source_data` 42、`image_reuse` 21、`stats_inconsistency` 11、`image_tamper` 9、`text_papermill` 9、`citation_metadata` 8。
- **出版商前缀（8 大开放获取出版体系）**：`10.1371` (PLOS) 29、`10.1038` (Nature) 21、`10.1186` (BMC) 14、`10.1007` (Springer) 13、`10.3390` (MDPI) 10、`10.3389` (Frontiers) 8、`10.7759` (Cureus) 4、`10.7554` (eLife) 1；全库最大单刊为 PLoS ONE（22/100 = 22.0%）。

### 3. 两项深度审计说明（透明留档）
1. **跨语料 pHash 60 组命中复核**：经逐哈希熵值与出版商前缀聚类核查，**20/60** 为 1–4 bit 极低熵白边/黑框退化哈希（`8000808080000000`、`8000000000000000`），**36/60** 为 6 个出版社固定图标/CC-BY/期刊徽标（MDPI `813b7ac4853f916b` / `853b7ac58593856b`、PLOS `e1e71e93349861dc` / `b733c8d4bc43b318` 等），**4/60** 为跨学科无关文章的 Hamming=4 巧合（如 PLoS ONE ↔ NEJM），**确认与 `bench_500` 存在 0 例真实科研图复用泄漏**。
2. **Group C（64 篇去水印正样本 vs 64 篇配对负样本）**：元信息通道已 100% 消除（`producer_len = 0.5000`、`creator_len = 0.5000`）；LR 0.6401 源于 `embedded_images` 均值差异（正 21.1 vs 负 11.0，单变量 0.6626），系多图视觉撤稿样本结构特征与 PDF 去水印后残留未引用 XObject 所致，`manusift-core` 规则本身不使用图像总数/元信息作为判据，且全量 Group A（0.5243）、Excel Group E（0.5044）、非 Excel Group M（0.4988）均接近 0.50 随机水平。

---

## 四、核心交付产物索引

- 统一金标总清单：[gold.v2.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/gold.v2.json)
- 联合加密封条与独立校验器：[val_v2_sealed.lock.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/val_v2_sealed.lock.json) / [verify_val_v2_seal.py](file:///D:/ManuSift/benchmarks/val_v2/scripts/verify_val_v2_seal.py)
- 语料合并与去重/跨语料隔离报告：[corpus_manifest.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/corpus_manifest.json) / [dedupe_and_cross_corpus_report.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/dedupe_and_cross_corpus_report.json) / [m1_seal_summary.md](file:///D:/ManuSift/benchmarks/val_v2/manifests/m1_seal_summary.md)
- 4 组快捷泄漏与 Excel 对称审计：[leakage_audit.json](file:///D:/ManuSift/benchmarks/val_v2/manifests/leakage_audit.json)
- 100 篇正样本金标位点与拒答切片报告：[m2_summary.md](file:///D:/ManuSift/benchmarks/val_v2/workstreams/gold_v2/m2_summary.md) / [gold_loci_100.json](file:///D:/ManuSift/benchmarks/val_v2/workstreams/gold_v2/gold_loci_100.json)
- 原 `bench_500/val_20` 封条二次确认：`SEAL OK`（`root_sha256 = ea9b8cd1c22a0044cea836b499f59ec1addcc6822c30101f5c6c0f853016d5ce`，全程未触碰）。

---

## 五、使用守则与下一步建议

- **严禁在 `val_v2` 上调参**：所有算法优化、阈值调整与 VLM prompt 调优继续严格限制在 `bench_500` 的 `dev_60 + calib_20` 与 `companion_neg_stress` 上完成；
- **一次性发布签收**：待 `v0.3.1`（或接入真实 VLM 后的 `v0.3.2`）后端全部冻结后，再经您显式批准对 `val_v2` 执行**唯一一次终审跑分**。
