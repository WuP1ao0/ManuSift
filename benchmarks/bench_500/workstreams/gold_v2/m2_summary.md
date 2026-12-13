# ManuSift v2 bench_500 — M2 gold 位点抽取与 PDF 定位汇总（500 篇正样本）

> 工作流：M2 专员（Stage 2 并行收口）。脚本 `scripts/01_enrich_loci.py`（通告补抓）+ `scripts/02_localize_pdf.py`（位点抽取与 pymupdf 定位）；规则与词表见 `scripts/_common.py`。输出：`gold_loci_500.json`、`gold_stats.json`、本文件。输入只读：6 分片 `shard_positives.json` / `shard_notices.json` / `pos_pdfs`、PubPeer-100 手法表、Pilot-50 `audited_gold_20.json`（18 篇命中继承）、`shard_lib.make_client()`。

## 核心数字

| 指标 | 数值 |
|---|---|
| 正样本论文 | 500（6 分片全覆盖，doi 索引见 `gold_loci_500.json:by_doi`） |
| 位点 loci 总数 | 501（每篇 1 条主位点；Pilot 继承的 1 篇双位点论文使总数 = 501） |
| `verifiable_from_artifacts=true` 位点 | 165（32.9%） |
| `verifiable_paper=true` 论文 | 165（33.0%） |
| 不可证拒答切片（论文级，无可证位点） | 335（67.0%） |
| 有具体图/表号点名（target）的论文 | 179 |
| pymupdf 实证定位到图/表（located）的论文 | 164 |
| 有真实 `target_pages` 的论文 | 165 |
| 含 PubPeer 链接的论文 | 301 |
| Pilot 人工核验继承 | 17 篇 / 18 条（`provenance=pilot_w3_human_audited`，在其 bench PDF 上复定位） |
| PDF 实际打开 | 500/500，共 8282 页 |

## 通告可得性 A/B/C（与 Pilot gold_audit 同定义）

| 类别 | 定义 | 论文数 | 占比 |
|---|---|---|---|
| A | 通告/证据点名具体图/表/子图/统计 artefact | 183 | 36.6% |
| B | 通告可读但表述泛化、无具体 artefact | 194 | 38.8% |
| C | 反爬/缺失，仅 RW Token（补抓后仍无可用正文） | 123 | 24.6% |

补抓轮（01）：目标 166 篇（初始 `notice_text<120` 或短且不可用或 self-notice），并发真实回新可用正文 68 篇；来源覆盖 Crossref + EuropePMC（含 PMC fullTextXML）+ 开放出版商 HTML（Springer/Nature/PLOS/BMC/Frontiers/PubPeer）+ PubPeer 页，403/反爬快速跳过并记 `fetch_summary`。Elsevier/Wiley/LWW/AIP 等未做任何绕过，归 C。

## `verifiable_from_artifacts` 实测分布（严格 4B，绝不虚标）

判定：点名具体 artefact **且** pymupdf 在本地干净 PDF（或已下载 companion）中真实定位到，才标 true；伦理审批缺失（#93）、署名纠纷（#88）、同行评审操纵（#89）等外部 artefact 一律 false。不可证拒答切片构成（按位点）：

| reason_code | 位点数 |
|---|---|
| `B_generic_no_concrete_artefact` | 176 |
| `C_blocked_or_missing_notice_token_only` | 120 |
| `external_editorial_artefact` | 16 |
| `target_named_not_in_pdf` | 14 |
| `pilot_audited_unverifiable` | 7 |
| `no_located_artefact` | 3 |

领域 × 模态位点分布（papers 为该域-模态主位点论文数）：

| domain | modality（主位点） | papers | loci | verifiable loci |
|---|---|---|---|---|
| psych_econ_social | citation_metadata | 9 | 9 | 0 |
| psych_econ_social | image_reuse | 1 | 1 | 1 |
| psych_econ_social | image_tamper | 4 | 4 | 3 |
| psych_econ_social | stats_inconsistency | 14 | 14 | 2 |
| psych_econ_social | table_source_data | 26 | 26 | 5 |
| psych_econ_social | text_papermill | 16 | 16 | 0 |
| chem_materials | citation_metadata | 12 | 12 | 0 |
| chem_materials | image_reuse | 19 | 19 | 5 |
| chem_materials | image_tamper | 9 | 9 | 1 |
| chem_materials | stats_inconsistency | 30 | 30 | 3 |
| chem_materials | table_source_data | 28 | 28 | 9 |
| chem_materials | text_papermill | 12 | 12 | 0 |
| clinical_epi | citation_metadata | 11 | 11 | 0 |
| clinical_epi | image_reuse | 30 | 30 | 16 |
| clinical_epi | image_tamper | 20 | 20 | 11 |
| clinical_epi | stats_inconsistency | 20 | 20 | 5 |
| clinical_epi | table_source_data | 19 | 19 | 2 |
| clinical_epi | text_papermill | 15 | 15 | 4 |
| biomedical_life | citation_metadata | 16 | 16 | 1 |
| biomedical_life | image_reuse | 38 | 38 | 29 |
| biomedical_life | image_tamper | 27 | 27 | 24 |
| biomedical_life | stats_inconsistency | 25 | 25 | 5 |
| biomedical_life | table_source_data | 24 | 24 | 17 |
| biomedical_life | text_papermill | 20 | 20 | 15 |
| cs_ai_eng | citation_metadata | 7 | 8 | 0 |
| cs_ai_eng | image_reuse | 3 | 3 | 2 |
| cs_ai_eng | image_tamper | 3 | 3 | 1 |
| cs_ai_eng | stats_inconsistency | 10 | 10 | 0 |
| cs_ai_eng | table_source_data | 12 | 12 | 4 |
| cs_ai_eng | text_papermill | 20 | 20 | 0 |

模态汇总（loci）：{"citation_metadata": 56, "image_reuse": 91, "image_tamper": 63, "stats_inconsistency": 99, "table_source_data": 109, "text_papermill": 83}；可证位点按模态：{"citation_metadata": 1, "image_reuse": 53, "image_tamper": 40, "stats_inconsistency": 15, "table_source_data": 37, "text_papermill": 19}。

PubPeer-100 手法 Top-10（位点数）：

- #62: 101 条
- #74: 95 条
- #1: 54 条
- #30: 50 条
- #85: 36 条
- #81: 30 条
- #83: 24 条
- #3: 22 条
- #92: 15 条
- #90: 12 条

## S4 分层抽审（`audit_priority`）与工作量测算

| 层 | 规则 | 论文数 |
|---|---|---|
| `must_audit_A` | 类别 A 全部（点名 artefact，须逐一复核页码/图号/fid） | 183 |
| `quick_confirm_B` | 类别 B 快速确认（泛化通告 + fid/token 复核） | 194 |
| `sample_20pct_C` | 类别 C 抽 20% 深审（ego-browser 出版商页 + PubPeer 原文），其余 token 跳读 | 123（抽 25） |

工时按 Pilot-20 人工核验中位分钟（A 7.0 / B 4.0 / C 8.0 分钟，源 `audited_gold_20.json`）：抽审方案约 **37.62 小时**（2257.0 分钟）；若 C 全部深审约 50.68 小时。分端建议：A-verifiable 论文优先全审（直接决定 Agent 定位评分集），A-named-not-located 差异论文逐一裁决（可能是 PDF 版本/OCR/图号写法差异），C 抽样必须按域×模态分层而非纯随机。

## 对 `val_20`（100 篇封存验证集）人工终审的精确工作包建议

按本 500 篇实测比例缩放（100 篇约 A 37 / B 39 / C 25，以 val_20 实际构成替换计数）：

1. **A 类全量包（约 37 篇）**：逐篇复核 `target_pages/target_figures_or_tables` 是否与 PDF caption 对齐、`fraud_method_id` 是否应细化（如整图复制 #1 vs 跨图 #3 vs 跨论文 #4）、`verifiable` 是否应升降级；这是验证集定位评分的金标核心，须双人或一人全审 + 抽 20% 复核。
2. **B 类快审包（约 39 篇）**：只核通告泛化表述与主 token/fid 的对应关系（约 4.0 分钟/篇），重点纠正 fid 默认值（如泛化图像错误默认 #30、泛化数据问题默认 #62）是否贴合通告原话。
3. **C 类深审抽样包（约 5 篇 = C 的 20%）**：用 ego-browser 拉开放出版商通告全文 + PubPeer 原帖，尝试把 C 升级为 A/B 并回填 artefact；抽样须覆盖每个出现的 domain×模态格至少 1 篇，且纳入全部含 PubPeer 链接的 C 论文（最可能升级）。未抽中的 C 仅作 token 级拒答切片金标。
4. **强制单列清单（不计入抽样比例）**：① fid∈{88,89,93} 的外部 artefact 论文全部快审确认不可证理由；② 点名图/表但未定位的论文全部复核 PDF 版本与图号写法（`Fig. 2A`/`Figure 2 (a)` 等变体）；③ `notice_doi_same_as_article` 的 self-abstract 论文全部复核（其 shard 通告文本为文章摘要、非撤稿正文，本管线已剔除不用，仅能靠出版商页/PubPeer 升级）；④ 与 Pilot-20 的同 DOI 交叉核对（本 500 中 18 篇 Pilot 锚点已直继，val_20 若与 Pilot 20 重合须同等直继并标 provenance）。
5. **终审产出要求**：逐篇给出 A/B/C 复核结论、`verifiable` 升降级及理由、fid 修订（如有）；终审后重算 A/B/C 与可证比例，并冻结为 val_20 金标（不再回改 500 篇训练/基准集口径）。

## 方法与陷阱记录（供 M1 合入与 S4 复核）

- **主位点口径**：与 Pilot `gold.v2.json` 一致，每篇 1 条主位点（`target_figures_or_tables` 可含多个图/表）；RW 第二模态 token 不另立 locus，原文存于记录级 `rw_reason_all` 供审计，避免 token-only 伪位点膨胀。`fraud_method_id` 选择顺序：Pilot 直继 > 通告/RW 强关键词细则（见 `_common.choose_fraud_method`）> RW token 映射 > 模态代表值；全部规则名存于 locus `rule` 字段可回溯。
- **图号抽取**：长通告中图/表提及须落在 concern/retraction 语境窗口（±350 字符）才计 target，避免出版商页眉/参考文献中的顺带图号误标；短通告整篇计。S2 分片的 canonical `figure_mentions` 字段可信并入，S1/S5 的 CSS 垃圾字段（`fig.mustardcut` 类）已由 canonical 过滤剔除。
- **self-notice 陷阱**：14 篇 `notice_doi==doi`，其 EuropePMC/Crossref abstract 是文章摘要而非撤稿正文，已剔除不用（`notice_doi_same_as_article=true`）；其中 Pilot 命中的按人工锚点直继，其余补抓不到正文者诚实归 C。
- **S4 分片初始无 `notice_text`**（110 篇）：全靠本轮补抓与 RW/evidence_links，补抓增益见上；仍不可得者归 C，不以标题冒充通告正文。
- **companion**：仅对本地已下载 companion（PDF/docx/xlsx 文本）做定位，未下载的 Supplementary 材料不臆测；`companion_located` 有命中者才计可证。
- **未修改任何只读输入**；`manifests/` 合入由协调者/M1 在 M1+M2 完成后统一执行。

## 产物与复现

- `gold_loci_500.json`：`records`（gold.v2 兼容列表）+ `by_doi`（doi 索引），500 条全覆盖。
- `gold_stats.json`：本文件全部数字的机读版（领域×模态、A/B/C×模态交叉、reason_code、fid 分布、S4 工时）。
- `cache/enriched_notices_500.json` + `cache/enrich/*.json`：每篇补抓原始结果与选定正文来源，可逐篇审计。
- 复现：`.venv\Scripts\python.exe benchmarks\bench_500\workstreams\gold_v2\scripts\01_enrich_loci.py` 然后 `...\02_localize_pdf.py`（01 有逐 DOI 缓存，重跑不刷网络）。
