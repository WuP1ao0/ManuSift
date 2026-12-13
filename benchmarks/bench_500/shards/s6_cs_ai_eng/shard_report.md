# ManuSift bench_500 — Shard `s6_cs_ai_eng` 采集报告

- 分片：`s6_cs_ai_eng`（领域 `cs_ai_eng`；模态配额 `image_reuse` 3 + `image_tamper` 3 + `table_source_data` 12 + `stats_inconsistency` 10 + `text_papermill` 20 + `citation_metadata` 7）
- 共享引擎：`benchmarks/bench_500/scripts/01_run_shard.py --shard s6_cs_ai_eng --workers 10 --allow-strip 1 --max-journal-share 0.35`（`shard_lib.make_client` 已修复 `trust_env=False` + HTTP 代理、忽略 SOCKS `ALL_PROXY`；首轮直连 6 workers 中止后断点续传）
- 本分片脚本：`scripts/02_notices.py`、`scripts/03_companions.py`、`scripts/04_verify_and_report.py`、`scripts/05_supplement.py`、`scripts/06_patch_notices.py`（均仅写入本分片目录）

## 1. 配额实测（目标 55 正 + 55 负 = 110）

- 正样本：**55/55**；硬负样本：**55/55**；磁盘 PDF：正 55、负 55。
  - `image_reuse`：正 3/3；负（同模态配对）3。
  - `image_tamper`：正 3/3；负（同模态配对）3。
  - `table_source_data`：正 12/12；负（同模态配对）12。
  - `stats_inconsistency`：正 10/10；负（同模态配对）10。
  - `text_papermill`：正 20/20；负（同模态配对）20。
  - `citation_metadata`：正 7/7；负（同模态配对）7。
- 负样本匹配层级：{'tier1': 51, 'tier2': 4}。
- 采集方式（正样本）：{'pilot_50_seed': 3, 'lossless_watermark_strip': 22, 'open_api': 30}；无损水印剥离：22 篇。
- 期刊集中度：Top 期刊 `Scientific Reports` 14 篇（占比 25.5%）；Top 列表：Scientific Reports 14; Multimedia Tools and Applications 3; Environmental Science and Pollution Research 3; npj Digital Medicine 2; Nature 2; Journal of Physics Conference Series 2; Ocean Engineering 1; Frontiers in Plant Science 1; Journal of Nanobiotechnology 1; Nature Communications 1; Security and Communication Networks 1; Scientific Programming 1。
- 引擎漏斗（`shard_funnel.json`）：{"pos_candidates_scanned": 1118, "not_oa": 338, "pos_download_attempted": 780, "pos_failed": 767, "pos_clean_open_api": 4, "pos_clean_lossless_watermark_strip": 6, "pos_clean_topup_open_api": 1, "pos_clean_topup_lossless_watermark_strip": 3, "neg_paired_tier1": 51, "neg_paired_tier2": 4}

## 2. 伴随 Source Data（EuropePMC supplementaryFiles）

- 含伴随文件正样本：**2/55**，清单引用 2 个文件，磁盘 `companions/` 共 2 个文件。
  - `image_reuse`：0/3 篇有伴随。
  - `image_tamper`：0/3 篇有伴随。
  - `table_source_data`：1/12 篇有伴随。
  - `stats_inconsistency`：0/10 篇有伴随。
  - `text_papermill`：0/20 篇有伴随。
  - `citation_metadata`：1/7 篇有伴随。
- 方法：`scripts/03_companions.py` 以 90 秒超时重试 EuropePMC 官方补充包（引擎原 15 秒），仅提取 `.xlsx/.xls/.csv/.tsv/.pdf/.docx/.doc` 且 ≤25 MB 文件；无 PMCID 者按 DOI 检索补齐，仍无者 `companion_notes=no_pmcid_found`；补充包内无表格类文件者记 `ok_zip_*_entries_no_tabular_file`。
- 止损注记：该脚本实跑 9/54 后因 EuropePMC supplementaryFiles 端点极慢/反复 `RemoteProtocolError`（90 秒超时×重试）按协调员指示止损，增量落盘保留前 5 篇结果（新增伴随 1 篇）；其余篇目在下表记为 `not_attempted`（其中第 6–9 篇实际已尝试但注记未落盘）。伴随文件非本分片硬配额，55+55 PDF 与通告富化不受影响。
- 无伴随文件正样本明细（DOI — companion_notes）：
  - `10.1016/j.oceaneng.2025.123045` — `no_pmcid_found`（模态 `citation_metadata`，PMCID `None`）
  - `10.1038/s41598-025-00873-y` — `retry_http_exception_RemoteProtocolError`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/12098799`）
  - `10.1038/s41598-024-72250-0` — `retry_ok_zip_808915b_entries_no_tabular_file`（模态 `image_reuse`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/11390931`）
  - `10.3389/fpls.2023.1239594` — `retry_http_exception_RemoteProtocolError`（模态 `image_reuse`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10477787`）
  - `10.1038/s41598-022-15980-3` — `not_attempted`（模态 `image_reuse`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9279321`）
  - `10.1038/srep04571` — `not_attempted`（模态 `image_tamper`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/3972689`）
  - `10.1038/s41598-018-21331-y` — `not_attempted`（模态 `image_tamper`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/5811504`）
  - `10.1038/s41598-024-61665-4` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/11106277`）
  - `10.1038/s41598-023-48556-w` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10687265`）
  - `10.1038/s41598-023-38091-z` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10322887`）
  - `10.1186/s12951-020-00723-1` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/7648289`）
  - `10.1155/2022/9042553` — `not_attempted`（模态 `table_source_data`，PMCID `None`）
  - `10.1155/2022/8409459` — `not_attempted`（模态 `table_source_data`，PMCID `None`）
  - `10.1038/nature26142` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.1038/s41562-017-0132` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.1038/nature17620` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.3390/rs14205231` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.1038/s41598-021-94450-8` — `not_attempted`（模态 `stats_inconsistency`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/8322152`）
  - `10.1186/s11671-017-2314-3` — `not_attempted`（模态 `stats_inconsistency`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/5615084`）
  - `10.1007/s11244-020-01372-2` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.1038/s41746-021-00502-8` — `not_attempted`（模态 `stats_inconsistency`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/8417264`）
  - `10.1186/s41601-016-0031-z` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.3390/en10101643` — `not_attempted`（模态 `stats_inconsistency`，PMCID `None`）
  - `10.1038/s41598-025-94339-w` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/11971245`）
  - `10.1038/s41598-023-41303-1` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10469209`）
  - `10.1038/s41598-025-04072-7` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/12219324`）
  - `10.1371/journal.pone.0278236` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9778568`）
  - `10.3390/pr8091185` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s11042-023-15640-2` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10199285`）
  - `10.1007/s11277-021-08932-z` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/8413115`）
  - `10.1007/s44196-025-00747-1` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s44163-024-00161-0` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s11042-023-14838-8` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s11042-023-17098-8` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s11356-023-30683-6` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s11082-023-05704-w` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1088/1742-6596/1921/1/012017` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1007/s13132-021-00821-x` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1088/1742-6596/1964/4/042102` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1155/2022/9621342` — `not_attempted`（模态 `table_source_data`，PMCID `None`）
  - `10.1088/1757-899x/983/1/012017` — `not_attempted`（模态 `text_papermill`，PMCID `None`）
  - `10.1186/s12913-022-07797-7` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9037583`）
  - `10.1038/s41598-025-96541-2` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/11971470`）
  - `10.3389/fneur.2024.1391439` — `not_attempted`（模态 `text_papermill`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/11079211`）
  - `10.1186/s13662-025-03871-6` — `not_attempted`（模态 `citation_metadata`，PMCID `None`）
  - `10.1038/s41598-022-10639-5` — `not_attempted`（模态 `citation_metadata`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9042922`）
  - `10.3390/coatings11121452` — `not_attempted`（模态 `citation_metadata`，PMCID `None`）
  - `10.1007/s11356-023-25406-w` — `not_attempted`（模态 `citation_metadata`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9926458`）
  - `10.1007/s11356-022-20358-z` — `not_attempted`（模态 `citation_metadata`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/9050179`）
  - `10.1016/j.irfa.2018.09.003` — `not_attempted`（模态 `image_tamper`，PMCID `None`）
  - `10.1007/s00500-020-05424-3` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/7679792`）
  - `10.3390/diagnostics13142375` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/10378524`）
  - `10.1155/2021/5546790` — `not_attempted`（模态 `table_source_data`，PMCID `https://www.ncbi.nlm.nih.gov/pmc/articles/8434904`）

## 3. 撤稿通告富化（`shard_notices.json`）

- 方法：Crossref 通告 DOI 记录 + EuropePMC（含 fullTextXML 撤稿窗口）+ 出版商落地页（doi.org/Wiley 兜底）+ Crossref 标题检索兜底 三/四源合并（`scripts/02_notices.py`）；PubPeer 链接与图表提及由通告文本正则提取。
- 覆盖：共 55 条；含 `notice_doi` 52 条，含通告文本 51 条，≥600 字符 50 条，含 PubPeer 链接 34 条，含图表提及 25 条。
- 短通告文本（<600 字符，多为出版商页面无公开全文/403）：10.1155/2022/9042553, 10.1155/2022/8409459, 10.1155/2022/9621342, 10.3390/diagnostics13142375, 10.1155/2021/5546790

## 4. 完整性自检（`scripts/04_verify_and_report.py` 复审）

- [PASS] `no_tmp_residue`
- [PASS] `pos_count_55`：manifest=55 disk=55
- [PASS] `neg_count_55`：manifest=55 disk=55
- [PASS] `pos_disk_eq_manifest`：disk=55 manifest=55
- [PASS] `neg_disk_eq_manifest`：disk=55 manifest=55
- [PASS] `doi_unique_all`
- [PASS] `sha_unique_all`
- [PASS] `pairing_1to1`：paired=55 unique_paired=55 pos=55
- [PASS] `neg_not_retracted_pos_doi_overlap`
- [PASS] `modality_quotas_exact`：{}
- [PASS] `pdf_audit_all_clean_sha_match`
- [PASS] `manifest_clean_flags`

## 5. 剩余缺口与已知问题

- 无硬性完整性问题：110 篇 PDF 全部存在、`clean == True`、零 DOI/SHA-256 重复、1:1 配对与模态配额全部达标。
- 模态标签沿用共享候选池的 RW provisional 分类（`provisional_fraud_method_id` / `rw_primary_token`）；补充样本的逐篇来源与归因记录于 `shard_funnel.json` 的 `supplement` 字段及 `scripts/supplement_log.json`。
- 稀缺格补全（`scripts/05_supplement.py`）：引擎终局模态为 `image_tamper` 2/3、`table_source_data` 9/12、`image_reuse` 7/3（Pass 3 补仓超额 4 篇），其余模态达标。Phase A 池内增强重试（OpenAlex+Unpaywall 强制定位+arXiv 标题匹配）中 tamper 池 75 篇全部失败、table 池 50 余篇全部失败后止损切换；Phase B 以 OpenAlex `is_retracted:true` OA 检索（模态搜索词 + CS 关键词过滤，新 DOI 已校验不在其他 5 个分片池及全库清单中）新增 4 篇并逐篇成功配对硬负样本：`10.1016/j.irfa.2018.09.003`（tamper，搜索词 "image manipulation"）、`10.1007/s00500-020-05424-3`、`10.3390/diagnostics13142375`、`10.1155/2021/5546790`（table，搜索词 "raw data unavailable"）。随后按模态精确配额修剪 Pass 3 超额的 4 篇 `image_reuse`（`10.3390/pharmaceutics14061133`、`10.1186/s12951-022-01331-x`、`10.1186/s40360-022-00625-y`、`10.1007/s11227-021-03935-w`，含其配对负样本与 PDF 一并移除，清单见漏斗 `supplement.trimmed`）。
- 补充样本的模态标签为搜索词匹配的暂定归因（补充记录 `supplement_basis` 字段），非 RW 分类；尤其加密货币论文（tamper 补充篇）通告页仅取到 ScienceDirect JS 受限文本（641 字符，含 "Retraction notice to ..." 标识），其图像操纵归因未能从通告全文复核，benchmark 消费时应以该注记为准。其余 3 篇 table 补充篇的通告覆盖见 §3（`10.3390/diagnostics13142375` 无公开通告 DOI，`10.1155/2021/5546790` 通告 DOI 已由 `scripts/06_patch_notices.py` 修正）。
- 通告短文本 5 篇已在 `shard_notices.json` 逐条加注原因（Hindawi 通告 Crossref 无摘要且 Wiley/Hindawi 页面 403；MDPI 篇无公开通告 DOI）。
- 水印剥离均为 `pikepdf` 无损层剥离（仅当无天然干净副本时，剥离后重跑严格卫生复检）；未做任何图像重编码，未绕过付费墙/CAPTCHA（仅合法 OA/预印本/OpenAlex/Unpaywall/EuropePMC/Crossref 通道）。
