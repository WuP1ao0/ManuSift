# ManuSift v2 bench_500 — Shard s5_psych_econ_social 执行报告

- 分片：`s5_psych_econ_social`（领域 `psych_econ_social`）
- 目标：70 篇干净正样本 + 70 篇 1:1 配对硬负样本 = 140 篇
- **最终结果：70 正 + 70 负，全部完整性自检 PASS（见 §5）；模态配额有结构性缺口（见 §2），已按任务条款以总量补足并如实记录上限。**

## 1. 执行过程

1. **共享引擎第一步**：`01_run_shard.py --shard s5_psych_econ_social --workers 6 --allow-strip 1 --max-journal-share 0.35`
   - 首次运行因环境 `ALL_PROXY=socks5://` 触发 `socksio` 缺包错误中止（未改共享脚本）。
   - Coordinator 修复 `shard_lib.make_client()`（`trust_env=False` + 仅 HTTP(S)_PROXY）后，旧直连进程在 pass3 补录阶段（54/70）被安全终止，以 `--workers 10` + 默认代理断点续传重启，同步跑完：`DONE: pos=70/70 neg=70/70`。
2. **稀缺格补充（§2）**：两轮补充脚本穷尽池内未用候选 + 扩展源，0 新增（原因见 §2）。
3. **撤稿通告富化（§3）**：`scripts/05_notices.py` + `06_fix_notices.py` → `shard_notices.json`（70 条）。
4. **负样本跨片去重（§4）** + **完整性自检（§5）**：`scripts/09_repair_negatives.py`、`07_verify.py`。

全部写入仅限 `benchmarks/bench_500/shards/s5_psych_econ_social/`；共享引擎/脚本只读复用，未修改任何其他分片与受保护文件。

## 2. 模态配额：达成与结构性上限

| 模态 | 配额 | 达成 | 差额 |
|---|---:|---:|---:|
| image_reuse | 8 | **1** | −7 |
| image_tamper | 8 | **4** | −4 |
| table_source_data | 18 | 26 | +8 |
| stats_inconsistency | 18 | **14** | −4 |
| text_papermill | 9 | 16 | +7 |
| citation_metadata | 9 | 9 | 0 |
| **合计** | **70** | **70** | 0 |

采集方式：`pilot_50_seed` 10、`open_api` 35、`lossless_watermark_strip` 25；带伴随数据 2 篇（3 个文件）；最高期刊占比 PLoS ONE 6 篇（8.6%，远低于 0.35 上限）。

### 补充尝试与上限证据

池内候选：image_reuse 11、image_tamper 11、stats_inconsistency 99（其余模态各 450）。引擎 pass1/pass2 已扫 image 两格全部候选，stats 仅部分扫描即被 pass3 总量补足跳过。补充脚本 `02_supplement.py`（引擎 ranked URLs ≤7，OA 预筛后 61 个候选并发重试）与 `04_supplement2.py`（全部 ranked URLs + Unpaywall 全部 OA 位置、跳过恒 403 的 EuropePMC、按 SHA 去重后审计）两轮结果均为 **0 清洁新增**（明细：`scripts/supplement2_attempts.json`，漏斗计数 `supp_*`/`supp2_*` 已写入 `shard_funnel.json`）。

`03_diagnose.py` 抽样诊断确认失败为结构性而非下载问题：撤稿 OA PDF 普遍被出版商盖入 **RETRACTED 红章/水印横幅**（`red_visual_stamp_ratio`、`watermark_text_detected`、`retraction_keyword_first2_pages`），无损剥离后仍污染（`still_contaminated`）；EuropePMC 渲染端点恒 403。两轮扩展源逐项原因计数：no_urls 23、http_403 18、retraction_keyword 17、水印文本 14、剥离失败 11、红章超限 12 等。

**ego-browser 说明**：失败模式是烙入 PDF 内容的水印印章，浏览器合法取回的将是同一份带戳字节，无法通过清洁审计；故未用浏览器做无意义重复抓取，全程未绕过付费墙、未破解 CAPTCHA/Cloudflare。

结论（按任务条款）：心理/社科 image_reuse 在合法 OA + 清洁标准下上限为 1、image_tamper 为 4、stats_inconsistency 为 14；缺口由 table_source_data/text_papermill 超额补足总量至 70，未伪造任何样本。

## 3. 撤稿通告富化（shard_notices.json，70 条）

Schema 与兄弟分片对齐（doi/modality/title/journal/pmcid/notice_doi/notice_title/notice_url/notice_pmcid/notice_text/notice_source/figure_mentions/pubpeer_urls/rw_*/errors，另加 retraction_date、crossref_verified、evidence_links）。

- 有 notice DOI：**63/70**（Crossref 验证 63）
- 有通告全文：**58/70**（publisher_page 41 + europepmc_fulltext 17）；有 notice PMCID 44
- 有 RW 原因字段：60/70
- 证据链接：每条含 notice DOI、Retraction Watch 记录/搜索、Data Colada 搜索、PubPeer 搜索（PubPeer 站内检索页对脚本返回空，`pubpeer_urls` 均为其搜索链接兜底，未虚构具体帖文）
- 7 条无 notice DOI：Crossref 标题检索未发现独立通告 DOI（`10.1080/02699931.2020.1804329`、`10.1111/rode.12304`、`10.1126/science.adq1814`、`10.1371/journal.pone.0316823` 等）；2 条池内占位 `unavailable` 与 1 条自指 DOI 已按 `06_fix_notices.py` 规范化为 null 并留痕

## 4. 负样本跨片重复修复

初检发现 15 个我方负样本 DOI 与其他分片负样本重复（同刊高引论文被各片 tier1 独立同选，系统性现象；正样本与各池零冲突）。已用 `09_repair_negatives.py` 在禁用全部他片 DOI/SHA-256 的集合下重配：14→tier1、1→tier2，0 失败，旧文件删除（日志 `scripts/repair_log.json`）。修复后正/负样本与他片池及清单的 DOI 交集为 0。

## 5. 完整性自检（07_verify.py，结果 scripts/verify_result.json）

全部 PASS：

- pos=70、neg=70；1:1 配对（每正样本恰一负样本对应）
- 140 个引用 PDF 全部存在；目录内恰 70+70 个 PDF，无 `_tmp_*` 残留（清理了 8 个首跑遗留的未引用 NEG 孤儿文件及诊断临时目录）
- 全部 `clean == True`
- DOI 唯一（正/负内、跨正负均零重复）；SHA-256 唯一（同上）；140 个文件重算 SHA-256 与清单记录全等
- 伴随文件全部存在；与他 5 分片池/清单零 DOI 冲突
- notices 恰覆盖 70 个正样本 DOI

## 6. 产物清单

```
shards/s5_psych_econ_social/
  pos_pdfs/ (70)  neg_pdfs/ (70)  companions/ (3 files)  http_cache/
  shard_positives.json  shard_negatives.json  shard_funnel.json
  shard_notices.json    shard_report.md (this file)
  scripts/
    02_supplement.py  03_diagnose.py  04_supplement2.py
    05_notices.py     06_fix_notices.py  07_verify.py
    08_conflicts.py   09_repair_negatives.py
    supplement2_attempts.json  repair_log.json  verify_result.json
```

## 7. 遗留事项

- 模态结构缺口（image_reuse −7、image_tamper −4、stats_inconsistency −4）：合法 OA 清洁池已穷尽（§2 证据），待全网出现无戳版本或审查标准调整时再补；总量与 1:1 配对已达标。
- 7 条正样本无独立 notice DOI、12 条无通告全文（出版商页付费墙/机器人检查，未绕过留空记录）。
- 他片之间负样本互撞（含本片修复前的 15 例同型）建议 Coordinator 合并时在全量层面统一用禁用集复核。
