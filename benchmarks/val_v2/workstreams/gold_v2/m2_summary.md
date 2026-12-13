# ManuSift val_v2 — M2 gold 位点抽取与 PDF 定位汇总（100 篇正样本）

> 工作流：M2 专员（Stage-2）。脚本 `scripts/01_enrich_notices.py`（通告补抓：Crossref `is-retracted-by` 关系 + notice DOI 记录、EuropePMC、开放出版商页、显式 PubPeer 链接）+ `scripts/02_localize_pdf.py`（位点抽取与 pymupdf 定位）；规则与词表与 bench_500 M2 完全一致（`scripts/_common.py`，含 pool `rw_fid_hint` tie-break）。输出：`gold_loci_100.json`、`gold_stats.json`、`enriched_notices.json`、本文件。输入只读：4 分片 `shard_positives.json`（S1/S2 为 dict 的 `positives` 键、S3/S4 为裸 list，本管线统一处理）、`pools/*_pool.json`、Pilot-50 `retraction_watch.csv`、`pos_pdfs`/`pos_companions`；网络客户端统一走 `val_v2_lib.make_client()`。未运行任何 manusift screening（val_v2 保持 virgin），未修改只读输入，`manifests/` 合入留待协调者与 M1 统一执行。

## 核心数字

| 指标 | 数值 |
|---|---|
| 正样本论文 | 100（S1 35 + S2 25 + S3 22 + S4 18 全覆盖，doi 索引见 `gold_loci_100.json:by_doi`） |
| 位点 loci 总数 | 100（每篇 1 条主位点） |
| `verifiable_from_artifacts=true` 位点 | 47（47.0%） |
| `verifiable_paper=true` 论文 | 47（47.0%） |
| 拒答切片（论文级 `refusal_slice=true`，无可证位点） | 53（53.0%） |
| 有具体图/表号点名（target）的论文 | 49 |
| pymupdf 实证定位到图/表（located）的论文 | 47 |
| 有真实 `target_pages`（1-based，bench_500 schema）的论文 | 47 |
| `companion_target_matched=true` 论文 / 位点 | 5 / 5 |
| 含显式 PubPeer 链接的论文 | 12 |
| PDF 实际打开 | 100/100，共 1746 页 |

按 cohort（`excel_paired` 60 = S1+S2；`multimodal_non_excel` 40 = S3+S4）：

| cohort | 论文 | 可证论文 | 拒答切片论文 |
|---|---|---|---|
| excel_paired | 60 | 26 | 34 |
| multimodal_non_excel | 40 | 21 | 19 |

## 通告可得性 A/B/C（与 bench_500 / Pilot gold_audit 同定义）

| 类别 | 定义 | 论文数 | 占比 |
|---|---|---|---|
| A | 通告/证据点名具体图/表/子图/统计 artefact（含 Supplementary 与 Source Data 提及） | 49 | 49.0% |
| B | 通告可读但表述泛化、无具体 artefact | 45 | 45.0% |
| C | 反爬/缺失，仅 RW Token（补抓后仍无可用正文） | 6 | 6.0% |

补抓轮（01）：目标 100 篇（val 分片无初始 `notice_text`，全量补抓），并发真实回新可用正文 94 篇；来源覆盖 Crossref（article 的 `is-retracted-by` 关系 + notice DOI 摘要）+ EuropePMC（含 PMC fullTextXML）+ 开放出版商 HTML（Springer/Nature/PLOS/BMC/Frontiers/MDPI/Cureus/eLife/PubPeer）+ 显式 PubPeer 页，403/反爬快速跳过并记 `fetch_summary`，无任何 CAPTCHA/paywall 绕过。

## `verifiable_from_artifacts` 实测分布（严格口径，绝不虚标）

判定：通告点名具体 artefact **且** 该 locus 可从本地 PDF 与/或已附 companion 文件核验并被定位（PDF 页码、companion sheet 名/文件名/单元格文本命中），才标 true；伦理（#93）、署名（#88）、同行评审（#89）等外部 artefact 一律 false 并归入拒答切片。不可证构成（按位点）：

| reason_code | 位点数 |
|---|---|
| `B_generic_no_concrete_artefact` | 43 |
| `C_blocked_or_missing_notice_token_only` | 6 |
| `external_editorial_artefact` | 2 |
| `target_named_not_in_pdf` | 2 |

companion 命中方式（命中条数，按位点内 hits 计）：

| match_via | 命中数 |
|---|---|
| `cell_text` | 3 |
| `sheet_name` | 17 |

cohort × modality 位点分布（papers 为该格主位点论文数）：

| cohort | modality（主位点） | papers | loci | verifiable loci |
|---|---|---|---|---|
| excel_paired | citation_metadata | 4 | 4 | 0 |
| excel_paired | image_reuse | 10 | 10 | 8 |
| excel_paired | stats_inconsistency | 3 | 3 | 0 |
| excel_paired | table_source_data | 40 | 40 | 16 |
| excel_paired | text_papermill | 3 | 3 | 2 |
| multimodal_non_excel | citation_metadata | 4 | 4 | 0 |
| multimodal_non_excel | image_reuse | 13 | 13 | 12 |
| multimodal_non_excel | image_tamper | 9 | 9 | 7 |
| multimodal_non_excel | stats_inconsistency | 8 | 8 | 2 |
| multimodal_non_excel | text_papermill | 6 | 6 | 0 |

模态汇总（loci）：{"citation_metadata": 8, "image_reuse": 23, "image_tamper": 9, "stats_inconsistency": 11, "table_source_data": 40, "text_papermill": 9}；可证位点按模态：{"image_reuse": 20, "image_tamper": 7, "stats_inconsistency": 2, "table_source_data": 16, "text_papermill": 2}。

PubPeer-100 手法 Top-10（位点数）：

- #62: 31 条
- #74: 11 条
- #3: 10 条
- #1: 8 条
- #85: 6 条
- #90: 6 条
- #21: 4 条
- #48: 3 条
- #59: 3 条
- #81: 3 条

## S4 审核队列估算（`audit_priority`）

| 层 | 规则 | 论文数 |
|---|---|---|
| `must_audit_A` | 类别 A 全部（点名 artefact，须逐一复核页码/图号/fid 与 companion 命中） | 49 |
| `quick_confirm_B` | 类别 B 快速确认（泛化通告 + fid/token 复核） | 45 |
| `sample_20pct_C` | 类别 C 抽 20% 深审（开放出版商页 + PubPeer 原文），其余 token 跳读 | 6（抽 2） |

工时按 Pilot-20 人工核验中位分钟（A 7.0 / B 4.0 / C 8.0 分钟，bench_500 M2 实测口径）：抽审方案约 **8.98 小时**（539.0 分钟）；若 C 全部深审约 9.52 小时。队列优先级建议：① A 类中 `verifiable=true` 论文全审（直接决定定位评分集，含 companion-only 可证者须核 sheet/文件名命中）；② A 类点名未定位者逐一裁决（PDF 版本/OCR/图号写法差异）；③ fid 88/89/93 外部 artefact 论文快审确认不可证理由（记录级 `refusal_slice=true`）；④ C 类抽样按 cohort×modality 分层且纳入全部含 PubPeer 链接的 C 论文。

## 方法与陷阱记录（供 M1 合入与 S4 复核）

- **主位点口径**：每篇 1 条主位点（`target_figures_or_tables` 可含多个图/表，含 Figure/Table/Supplementary Figure/Table/Source Data 提及）；RW 第二模态 token 不另立 locus，原文存于记录级 `rw_reason_all`。`fraud_method_id` 选择顺序与 bench_500 一致：通告/RW 强关键词细则（`_common.choose_fraud_method`）> pool `rw_fid_hint`（与 present token fid 一致时）> RW token 映射 > 模态代表值；规则名存于 locus `rule`。
- **schema 兼容**：`gold_loci_100.json` 顶层 `schema/records/by_doi` 与 bench_500 `gold.v2` 一致（字段为其超集，新增 `cohort`、`refusal_slice`、`companion_target_matched`、`rw_fid_hint`、`notice_doi_candidates` 及 companion hit 的 `match_via`）；`target_pages` 为 1-based（与 bench_500 相同）。companion-only 可证时 `target_pages` 可为空，此时以 `companion_target_matched=true` 与 `companion_located` 命中为准（见 03_verify_gold.py）。
- **companion 匹配**：xlsx 按 workbook.xml sheet 名（如 `Supplementary Table S1`）优先、文件名 token 次之、单元格文本兜底；legacy `.xls` 用字符串解码兜底。仅对本地已附 companion 判定，未附材料不臆测；MOESM 编号不映射表号（避免伪命中）。
- **self-notice**：`notice_doi==doi` 共 0 篇，其 article abstract 已剔除不用（`notice_doi_same_as_article=true`），补抓不到正文者诚实归 C 并进拒答切片。
- **PubPeer 覆盖口径**：仅计 RW Notes/URLS、分片 `rw_urls` 与 pool 中显式出现的 pubpeer.com 链接，不以搜索页 URL 充数；显式链接页才尝试抓取。
- **无 pilot 继承**：val_v2 排除索引保证与 pilot_50/bench_500 不交叠，全部位点由本管线规则生成（`provenance=m2_auto_notice_rw_pymupdf_v1`）；S4 队列工时沿用 pilot 中位分钟仅作估算，不引入 pilot 内容。

## 产物与复现

- `gold_loci_100.json`：`records`（gold.v2 兼容列表）+ `by_doi`（doi 索引），100 条全覆盖。
- `gold_stats.json`：本文件全部数字的机读版（cohort×modality、A/B/C、可证/拒答切片、reason_code、fid 分布、companion 命中、S4 工时）。
- `enriched_notices.json`（根目录与 `cache/` 镜像）+ `cache/enrich/*.json`：每篇补抓原始结果与选定正文来源，可逐篇审计。
- 复现：`.venv\Scripts\python.exe benchmarks\val_v2\workstreams\gold_v2\scripts\01_enrich_notices.py` 然后 `...\02_localize_pdf.py` 再 `...\03_verify_gold.py`（01 有逐 DOI 缓存，重跑不刷网络）。
