# ManuSift bench_500 — 分片报告 s4_chem_materials（chem_materials）

- 日期：2026-12-12
- 成果：**110 篇干净正样本 + 110 篇 1:1 配对硬负样本 = 220 篇**，零 DOI / SHA-256 重复
- 清单：`shard_positives.json`、`shard_negatives.json`、`shard_funnel.json`、`shard_notices.json`
- 自检明细：`scripts/selfcheck.json`（结论 `SELFCHECK_OK`）

## 1. 配额达成情况（模态偏差见说明）

| 模态 | 配额 | 达成 | 偏差 |
|---|---:|---:|---:|
| image_reuse | 20 | 19 | -1 |
| image_tamper | 16 | 9 | -7 |
| table_source_data | 20 | 28 | +8 |
| stats_inconsistency | 30 | 30 | 0 |
| text_papermill | 12 | 12 | 0 |
| citation_metadata | 12 | 12 | 0 |
| **合计** | **110** | **110** | 0 |

偏差原因（协调方止损收口指令下如实记录）：`image_tamper` 专属候选池仅 66 篇，共享引擎
Pass 1 已全量扫描（仅得 5 篇新样本）、Pass 3 亦未补足；此后三轮补充（见 §3）穷尽
合法 OA 渠道后仅达 9/16，`image_reuse` 穷尽 281 篇剩余候选后达 19/20。合法无水印
供给上限即此，总数由 `table_source_data` 池内已验证干净样本补足 +8 至 110，
负样本按 1:1 配对同步补齐。未使用任何错配预印本充数（见 §3 的错配剔除记录）。

## 2. 共享引擎首轮（Pass 1–3）

命令（同步运行；`ALL_PROXY=socks5` 触发 socksio 缺失问题，协调方随后在共享库
`make_client()` 中修复为 `trust_env=False` + 仅 HTTP(S) 代理，本轮后续脚本均直接受益）：

```powershell
D:\ManuSift\.venv\Scripts\python.exe -X utf8 D:\ManuSift\benchmarks\bench_500\scripts\01_run_shard.py --shard s4_chem_materials --workers 6 --allow-strip 1 --max-journal-share 0.35
```

漏斗（`shard_funnel.json`）：Pilot-50 种子 12 正 / 12 负；候选扫描 1,084；非 OA 跳过 513；
下载尝试 571；失败 468；Pass 1 干净样本（open_api 47 + lossless strip 34）；Pass 3
跨模态补足 17（open_api 8 + strip 9）；负样本配对 Tier1 94 + Tier2 4。首轮即达
110 正 / 110 负，但模态分布失衡（image_reuse 12/20、image_tamper 7/16、table 33/20、
stats 34/30），故进入补充轮次纠偏。

采集方式合计：open_api 65、lossless_watermark_strip 34、pilot_50_seed 11（1 篇种子
错配见 §3 已替换）；水印剥离样本 34 篇；正样本总大小约 394 MB；前三期刊
Scientific Reports 15、Heliyon 8、Nature 5。

注：部分出版商 PDF 域名（europepmc.org 后端渲染、RSC）对自动化请求返回 Cloudflare
挑战页；按纪律不绕过验证，改走 NCBI PMC OA 云桶、仓储副本、Fatcat/OpenAIRE/CORE 等
合法公开渠道。补充附件（companions）引用数 0：引擎的 EuropePMC supplementaryFiles
抓取在本分片未产出可引用附件，清单中 `companion_files` 均为空（无缺失引用）。

## 3. 模态纠偏补充轮次与错配剔除

脚本均位于 `scripts/`，仅读写本分片目录；所有新样本均经「下载 → 严格卫生审计
（clean）→ 标题核验」三重门（核验标准：正文前两页与 DOI 标题 token 重叠 ≥0.85，
或正文含目标 DOI）。

1. **第一轮 `supplement_image.py`**：在引擎 OpenAlex/Unpaywall 之外扩展 EuropePMC
   全文链接、Semantic Scholar、Crossref TDM、出版商 PDF 模式（Springer/Nature/MDPI/
   RSC/Wiley/IOP/ACS/Elsevier PII 等）、arXiv 标题检索。穷尽两格全部候选，仅补
   image_reuse +1、image_tamper +1（均为仓储副本）。
2. **第二轮 `supplement2.py`**：PMC OA S3 云桶（`pmc-oa-opendata` 公开清单查 PDF 键）、
   Fatcat、OpenAIRE、CORE、S2/arXiv 标题检索、MDPI 落地页抓链、多副本水印剥离
   （含 UTF-16 感知的本地剥离变体）。一度补满精确配额并裁剪 table -13 / stats -4，
   配对 17 篇新负样本。
3. **错配发现与剔除（关键质控）**：复核发现第二轮中 10 篇 crossref_preprint 标题检索
   样本实为无关论文（Crossref 标题查询返回同主题异篇预印本），已全部剔除正样本及
   配对负样本并删除文件：image_reuse 3 篇（10.1371/journal.pone.0309101、
   10.1016/j.chphi.2023.100352、10.1371/journal.pone.0260556），image_tamper 7 篇
   （10.1016/j.ijbiomac.2023.127151、10.1021/jacs.3c14481、10.1021/acs.nanolett.0c01176、
   10.1016/j.envres.2022.112836、10.1088/1748-605x/aba327、10.1007/s10965-018-1574-7、
   10.1016/j.conbuildmat.2018.11.098）。最终清单中 `crossref_preprint` 残留为 0。
4. **第三轮 `supplement3.py`**：禁用标题检索直采，仅 DOI 关联渠道 + 逐篇标题核验。
   补 image_reuse +2（10.1016/j.heliyon.2022.e10602 PMC S3、10.3390/su12124871
   Unpaywall 剥离），扫完全部剩余 281 篇候选后 reuse 停在 19/20。
5. **止损收口 `merge_topup.py`**：按协调方指令合入上述 2 篇已验证样本，清理残留后
   由 table_source_data 池补 +8（均为 Scientific Reports/PLoS ONE 等 DOI 关联渠道
   样本，逐篇标题核验通过），并配对负样本，总数回到 110/110。
6. **种子错配替换 `replace_seed_mismatch.py`**：全量标题核验另发现 1 篇 Pilot-50
   种子（10.1063/5.0086638，stats_inconsistency）的 PDF 实为无关的 MPRA 论文
   （ABCD Analysis），已剔除并以同模态已验证样本 10.1038/s41598-020-62909-9
   （lossless strip）替换，配对负样本同步更新。

最终补充样本留痕：`supplement*` 来源 9 篇、`topup_final` 8 篇、`replace_seed_mismatch` 1 篇。
标题核验仍标记 4 篇低分样本，经首页人工核对均为同篇改题的 arXiv 预印本版本
（10.1103/physrevlett.126.117003、10.1103/physrevlett.115.088304、10.1002/num.22216、
10.1093/mnras/staa2867），非错配，予以保留。

## 4. 撤稿通告富化（shard_notices.json）

脚本 `scripts/fetch_notices.py`，8 并发，数据源经 `shard_lib.make_client()`（已修复
代理）与 `http_cache/` 缓存：Crossref（通知 DOI 元数据 + 正文 DOI 的 relation）、
EuropePMC 检索、OpenAlex 单例查询、候选池 RetractionWatch 元数据（含 PubPeer 链接）。

覆盖统计（110 篇）：含通知 DOI 99 篇且 Crossref 通知记录命中 99 篇；EuropePMC
命中 50 篇；含 RW 链接 22 篇；含 PubPeer 链接 24 篇；证据链接 110/110 篇齐全。
其余 11 篇为池内无 notice_doi 的 Pilot 种子样本，其条目仍含 Crossref 正文 DOI
记录、EuropePMC（按正文 DOI 检索）与 DOI 证据链接。负样本不生成通告条目。

## 5. 完整性自检（scripts/verify_shard.py → scripts/selfcheck.json）

- 正 110 / 负 110，按模态计数与 `shard_funnel.json` 一致；1:1 配对集合完全相等。
- 全部 220 篇 PDF 路径存在；重审 SHA-256 与清单一致；正/负 DOI 零重复、
  SHA-256 零重复、正负间零交集。
- 严格卫生审计：按引擎审计口径（正样本含视觉红印检查、负样本配对口径）220/220 clean。
  若对负样本同施视觉红印阈值则 214/220（6 篇负样本因图表红色元素触发启发式，
  DOI：10.20964/2016.12.50、10.1186/s12951-022-01421-w、10.3389/fsufs.2020.617009、
  10.3390/catal8020092、10.1126/science.1242072、10.1371/journal.pone.0118432；
  正样本 110/110 在最严口径下亦 clean）。负样本本身为未撤稿论文，红印启发式误报已如实记录。
- `pos_pdfs/`、`neg_pdfs/` 无 `_tmp_*` 残留、无清单外孤儿 PDF、无缺失附件引用。
- 标题错配残留 0（仅余 4 篇已人工确认的同篇改题预印本，见 §3）。

## 6. 产物清单

```
shards/s4_chem_materials/
  shard_positives.json   shard_negatives.json   shard_funnel.json
  shard_notices.json     shard_report.md
  pos_pdfs/ (110)        neg_pdfs/ (110)        companions/        http_cache/
  scripts/
    supplement_image.py  supplement2.py         supplement3.py
    merge_topup.py       replace_seed_mismatch.py
    fetch_notices.py     verify_shard.py
    verify_supplement_titles.py  verify_borderline.py  check_suspects.py
    probe_pmc*.py        supplement*_log.json   supplement_staging.json  selfcheck.json
```

## 7. 已知局限

- 模态偏差：image_tamper 9/16、image_reuse 19/20、table_source_data 28/20（见 §1）；
  这是 66 篇 tamper 候选池在三轮补充后合法无水印供给的上限，不以错配样本充数。
- companions 为 0：本分片无可引用的补充材料附件（非缺失引用）。
- 12 篇 Pilot 种子中 11 篇池内无 notice_doi，通告条目证据等级弱于其余样本（见 §4）。
