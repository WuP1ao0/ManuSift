# ManuSift bench_500 — Shard `s2_bio_data_meta` 采集报告

- 分片：`s2_bio_data_meta`（领域 `biomedical_life`；模态 `table_source_data` / `stats_inconsistency` / `citation_metadata`）
- 引擎：`benchmarks/bench_500/scripts/01_run_shard.py --shard s2_bio_data_meta --workers 6 --allow-strip 1 --max-journal-share 0.35`（同步运行，日志 `run_log.txt`）
- 增强脚本：`scripts/02_companions_and_notices.py`、`scripts/03_fix_notices_and_companions.py`、`scripts/04_verify_and_report.py`（均仅写入本分片目录）

## 1. 配额实测（目标 67 正 + 67 负 = 134）

- 正样本：**67/67**；硬负样本：**67/67**；合计清单 PDF：**134**。
  - 按模态（正）：`table_source_data` 25/25，`stats_inconsistency` 25/25，`citation_metadata` 17/17。
  - 按模态（负，与正样本同模态配对）：`table_source_data` 25，`stats_inconsistency` 25，`citation_metadata` 17。
- 负样本匹配层级：{'tier1_same_journal': 4, 'tier1': 62, 'tier2': 1}（Tier-1 同刊同年优先）。
  - 已配对正样本：67；未配对正样本：0 
- 采集方式（正样本）： `lossless_watermark_strip` 39，`open_api` 24，`pilot_50_seed` 4。
- 水印剥离（无损 pikepdf，仅当无天然干净副本时）：39 篇。
- 期刊最大占比：9.0%（上限参数 0.35 的熔断在 Pass 1 生效，Pass 2 放宽补足）；Top 期刊：Nature Communications 6; PLoS ONE 6; Scientific Reports 4; Stem Cell Research & Therapy 4; Journal of Experimental & Clinical Cancer Research 4; Cancer Cell International 3; BMC Cancer 2; Frontiers in Oncology 2。
- 漏斗（`shard_funnel.json`）：种子正样本 4，扫描候选 360，非 OA 跳过 65，下载尝试 295，失败 219。

## 2. 伴随 Source Data 增强（EuropePMC supplementaryFiles）

- 方法：对每篇正样本按 PMCID 拉取 `https://www.ebi.ac.uk/europepmc/webservices/rest/{PMCID}/supplementaryFiles` 官方补充包（90–120 秒长超时；共享引擎原 15 秒超时故初轮为 0），仅提取 `.xlsx/.xls/.csv/.tsv/.pdf/.docx/.doc` 且 ≤25 MB 的文件至 `companions/`，并回写 `shard_positives.json` 的 `companion_files` 字段；无 PMCID 者经 EuropePMC 按 DOI 检索补 PMCID，仍无者记录原因。未发现可公开获取的 OSF/Zenodo/Figshare 独立伴随包（相关补充文件已包含在 EuropePMC 官方包内）。
- 含伴随文件：**32/67** 篇，共 **94** 个文件（磁盘 `companions/` 共 94 个文件）。
  - `table_source_data`：13/25 篇有伴随，共 27 个文件。此模态 12 篇无伴随文件的原因见下。
  - `stats_inconsistency`：11/25 篇有伴随，共 47 个文件。
  - `citation_metadata`：8/17 篇有伴随，共 20 个文件。
- `table_source_data` 无伴随的 12 篇明细（DOI + 原因注记）：
  - `10.1038/s41598-017-10087-6` — `ok_zip_2667363b`
  - `10.3389/fbioe.2022.1013541` — `ok_zip_1057798b`
  - `10.3389/fonc.2021.775418` — `ok_zip_14155681b`
  - `10.3390/pr8030337` — `no_pmcid_found`
  - `10.1186/s12935-020-01737-3` — `ok_zip_1073409b`
  - `10.1186/s13287-020-01908-z` — `ok_zip_1643459b`
  - `10.1186/s13046-020-01626-7` — `ok_zip_2044802b`
  - `10.1186/s12935-020-1154-x` — `ok_zip_487492b`
  - `10.3389/fphar.2019.01700` — `retry_ok_zip_1381979b_entries_scanned_no_tabular_file`
  - `10.1186/s12885-020-07056-0` — `ok_zip_989486b`
  - `10.1186/s13148-019-0763-5` — `ok_zip_717716b`
  - `10.1186/s13287-019-1149-5` — `retry_ok_zip_1345262b_entries_scanned_no_tabular_file`
  - 其中 `ok_zip_*` 表示 EuropePMC 补充包成功下载但内含仅图片（Fig*.jpg/gif）或无 xlsx/csv/SI-PDF 类文件，属源站无公开表格伴随，非抓取失败；`retry_http_fail*`/`no_pmcid*` 表示无 PMC 全文包可取。

## 3. 撤稿通告富化（`shard_notices.json`）

- 方法：Crossref `works/{notice_doi}`（标题/摘要/URL/TDM link）+ EuropePMC 按 DOI 检索（`abstractText`、PMCID、`fullTextXML` 撤稿窗口截取）+ 出版商落地页（`doi.org` 重定向后 HTML 的 retract/withdraw 窗口）三源合并，取最长含撤稿语义文本为 `notice_text`，并记录 `notice_sources`；`pubpeer_urls` 由 RW 字段与通告文本中 PubPeer 链接正则提取；`figure_mentions` 由通告文本中 Figure/Table/Panel 提及正则提取。
- 覆盖：共 67 条；含 `notice_doi` 的 67 条，含 `notice_text` 的 67 条，含 PubPeer 链接的 36 条，含图表提及的 27 条。
- 仅标题级短文本（<600 字符，出版商页面无公开全文且无 PMC 通告全文）：6 条。
- 自引用通告 DOI（RW 原始数据即以原文 DOI 登记通告，如 bioRxiv 撤稿/PeerJ 撤稿的通告同页更新）：`10.7717/peerj.4622`, `10.1101/2021.08.12.454141`；已以 `self_notice_doi=true` 标记，`notice_text` 为撤稿窗口文本。

## 4. 完整性自检（`04_verify_and_report.py` 复审，明细 `shard_audit.json`）

- PDF 复审（`shard_lib.audit_pdf`，正样本含视觉红色水印检查、负样本不含）：通过 **134/134**。
- 复审失败：0。
- 磁盘存在：`pos_pdfs/` 67 个 PDF，`neg_pdfs/` 67 个 PDF；缺失清单 0。
- 清单 `clean` 字段：正样本全为 True = True，负样本全为 True = True（复审独立验证见上）。
- DOI 重复（正+负全集）：0 ；SHA-256 重复：0 。
- 记录 SHA 与磁盘文件 SHA 不一致：0。
- `_tmp_*` 残留：0 。
- `companion_files` 引用但文件缺失：0 。

## 5. 产物清单

- `pos_pdfs/`、`neg_pdfs/`、`companions/`、`http_cache/`（引擎缓存）、`scripts/`（02–07）、`shard_positives.json`、`shard_negatives.json`、`shard_funnel.json`、`shard_notices.json`、`shard_audit.json`、`shard_report.md`、`run_log.txt`、`companions_notices_log.txt`、`fix_log.txt`、`verify_log.txt`。
