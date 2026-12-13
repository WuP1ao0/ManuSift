# ManuSift v2 `bench_500` — `val_20`（100 篇封存验证集正样本）S4 人工终审工作包

- **封条根哈希**：`ea9b8cd1c22a0044cea836b499f59ec1addcc6822c30101f5c6c0f853016d5ce`（共 200 篇：100 正 + 100 硬负，验签脚本 `scripts/verify_seal.py`）
- **`val_20` 正样本构成**：A 类（明示位点）**40** 篇 / B 类（泛化通告）**37** 篇 / C 类（反爬/缺失）**23** 篇；当前自动定位可证 **34/100** 篇。
- **预计人工终审总工时（按 Pilot 中位耗时 A 7m / B 4m / C 20%抽审 8m）**：**7.80 小时**。

## 1. 强制优先核查项（QA Flags）

| DOI | 领域 | 模态 | 类别 | QA 标记 |
|---|---|---|---|---|
| `10.1007/s12011-023-03667-3` | clinical_epi | image_reuse | A | notice_doi_same_as_article |
| `10.1038/s41598-025-95865-3` | clinical_epi | image_reuse | B | notice_doi_same_as_article |
| `10.1126/scitranslmed.abc6894` | clinical_epi | image_tamper | C | notice_doi_same_as_article |
| `10.1186/s12889-023-16615-6` | clinical_epi | stats_inconsistency | B | notice_doi_same_as_article |
| `10.1007/s00229-015-0796-9` | chem_materials | stats_inconsistency | C | notice_doi_same_as_article |

## 2. A 类全量精审清单（40 篇，金标定位核心）

| # | DOI | 领域 | 模态 | 主手法 | 目标图/表 | 定位页码 | 可证 | 证据链接 |
|---|---|---|---|---|---|---|---|---|
| 1 | `10.1038/s41419-022-04678-z` | biomedical_life | image_reuse | #3 | Figure 1D, Figure 2C, Figure 2D, Figure 4C, Figure 5D, Figure 5E | [5, 6, 7] | True | https://doi.org/10.1038/s41419-022-05464-7 |
| 2 | `10.1038/s41586-025-09727-z` | biomedical_life | image_reuse | #1 | Figure 4B, Figure 5J | [6, 7, 8] | True | https://doi.org/10.1038/s41586-026-10816-w |
| 3 | `10.1186/s10020-020-00200-3` | biomedical_life | image_reuse | #3 | Figure 3C, Figure 3F, Figure 4C | [4, 6] | True | https://doi.org/10.1186/s10020-024-00966-w |
| 4 | `10.1186/s11671-021-03477-3` | biomedical_life | image_reuse | #3 | Table 1 | [4] | True | https://doi.org/10.1186/s11671-023-03827-3 |
| 5 | `10.1186/s12929-019-0595-9` | biomedical_life | image_reuse | #3 | Figure 2E, Figure 2F, Figure 2G, Figure 5B, Figure 5C, Figure 5G, Figure 5H | [8, 10] | True | https://doi.org/10.1186/s12929-021-00761-3 |
| 6 | `10.1186/s12935-019-0860-8` | biomedical_life | image_reuse | #11 | Figure 1A, Figure 2A, Figure 2D, Figure 2G, Figure 3, Figure 3B, Figure 3E, Figure 4A, Figure 4C, Figure 7A, Supplementary Figure S1e | [4, 5, 7, 9] | True | https://doi.org/10.1186/s12935-023-02921-x |
| 7 | `10.1186/s13046-020-01602-1` | biomedical_life | image_reuse | #1 | Figure 2D, Figure 4D, Supplementary Figure S1A | [5, 10] | True | https://doi.org/10.1186/s13046-021-02112-4 |
| 8 | `10.1038/s41419-019-1610-5` | biomedical_life | image_tamper | #30 | Figure 3C, Figure 4D, Figure 4E | [5, 6] | True | https://doi.org/10.1038/s41419-021-04084-x |
| 9 | `10.1038/s41419-021-04103-x` | biomedical_life | image_tamper | #30 | Figure 5D | [3] | True | https://doi.org/10.1038/s41419-022-04643-w |
| 10 | `10.1186/s13046-019-1098-y` | biomedical_life | image_tamper | #30 | Figure 2, Figure 2H, Figure 6, Figure 6D, Figure 7, Figure 7C | [6, 7, 11, 12, 13] | True | https://doi.org/10.1186/s13046-021-01922-w |
| 11 | `10.1186/s13195-021-00769-9` | biomedical_life | image_tamper | #30 | Figure 1B, Figure 3B, Figure 3D, Figure 3E, Figure 4G, Figure 4I, Figure 5F, Figure 5X, Figure 6F, Figure 7A, Supplementary Figure S2I, Supplementary Figure S5A | [10, 11, 12, 13, 15, 16] | True | https://doi.org/10.1186/s13195-023-01313-7 |
| 12 | `10.1371/journal.pone.0150763` | biomedical_life | image_tamper | #27 | Figure 6A, Figure 9, Figure 9A, Figure 9B | [14, 17, 18, 21, 22] | True | https://doi.org/10.1371/journal.pone.0187172 |
| 13 | `10.26355/eurrev_202002_20352` | biomedical_life | image_tamper | #30 | Figure 2C, Figure 2D | [] | False | https://doi.org/10.26355/eurrev_202103_25394 |
| 14 | `10.1038/s41467-020-20506-4` | biomedical_life | stats_inconsistency | #71 | - | [] | False | https://doi.org/10.1038/s41467-022-30354-z |
| 15 | `10.1186/s13287-020-02030-w` | biomedical_life | stats_inconsistency | #74 | Figure 1D, Figure 4B | [4, 5] | True | https://doi.org/10.1186/s13287-022-03227-x |
| 16 | `10.1038/s41388-021-02103-x` | biomedical_life | table_source_data | #62 | Figure 2E, Figure 2F, Figure 3E, Figure 3I, Figure 4J, Figure 5E | [3, 4, 5] | True | https://doi.org/10.1038/s41388-023-02790-8 |
| 17 | `10.1038/s41598-017-10087-6` | biomedical_life | table_source_data | #62 | Figure 2, Figure 9A | [4, 5, 7, 8] | True | https://doi.org/10.1038/s41598-021-97265-9 |
| 18 | `10.1186/s12906-022-03629-7` | biomedical_life | table_source_data | #62 | Figure 8, Figure 13 | [9, 11, 13, 16] | True | https://doi.org/10.1186/s12906-023-03954-5 |
| 19 | `10.1186/s13046-020-01626-7` | biomedical_life | table_source_data | #62 | Figure 3F, Figure 8C | [9] | True | https://doi.org/10.1186/s13046-023-02604-5 |
| 20 | `10.1186/s13148-019-0763-5` | biomedical_life | table_source_data | #5 | Figure 5A, Figure 5B, Figure 7A, Figure 9B | [8, 9, 11, 13] | True | https://doi.org/10.1186/s13148-023-01595-6 |
| 21 | `10.1042/bsr20193484` | biomedical_life | text_papermill | #81 | Figure 2D, Figure 5F | [5] | True | https://doi.org/10.1042/bsr20193484_ret |
| 22 | `10.3892/mmr.2015.3749` | biomedical_life | text_papermill | #81 | Figure 3A | [4] | True | https://doi.org/10.3892/mmr.2023.13151 |
| 23 | `10.3892/mmr.2017.7758` | biomedical_life | text_papermill | #90 | Figure 3A, Figure 5D | [4, 5] | True | https://doi.org/10.3892/mmr.2022.12817 |
| 24 | `10.3892/ol.2020.11507` | biomedical_life | text_papermill | #81 | Figure 2B | [2] | True | https://doi.org/10.3892/ol.2025.15176 |
| 25 | `10.1002/mame.202300029` | chem_materials | image_reuse | #1 | Figure 8, Figure 9 | [15, 16, 17, 18, 19] | True | https://doi.org/10.1002/mame.202300378 |
| 26 | `10.1186/s12951-022-01520-8` | chem_materials | image_reuse | #1 | Figure 3M, Figure 4C | [8, 9] | True | https://doi.org/10.1186/s12951-024-02589-z |
| 27 | `10.1186/s12870-019-1948-y` | chem_materials | table_source_data | #62 | Figure 2A, Figure 5A, Figure 5D, Figure 6B, Figure 6C, Figure 9B | [2, 4] | True | https://doi.org/10.1186/s12870-020-02782-w |
| 28 | `10.3389/fmolb.2023.1189527` | clinical_epi | citation_metadata | #1 | Figure 8 | [13, 14] | True | https://doi.org/10.3389/fmolb.2025.1605599 |
| 29 | `10.1007/s12011-023-03667-3` | clinical_epi | image_reuse | #3 | Figure 5, Figure 6 | [] | False | https://doi.org/10.1007/s12011-026-05167-6 |
| 30 | `10.1186/s12935-020-01693-y` | clinical_epi | image_reuse | #1 | Figure 2A, Figure 2C, Figure 3, Figure 3B, Figure 3E, Figure 4C, Figure 6G | [5, 6] | True | https://doi.org/10.1186/s12935-024-03394-2 |
| 31 | `10.1186/s13223-016-0135-z` | clinical_epi | image_reuse | #1 | Figure 2A | [6] | True | https://doi.org/10.1186/s13223-024-00946-z |
| 32 | `10.3389/fphar.2019.01596` | clinical_epi | image_reuse | #1 | Figure 4E | [] | False | https://doi.org/10.3389/fphar.2021.789192 |
| 33 | `10.1038/oncsis.2017.40` | clinical_epi | image_tamper | #30 | Figure 2G, Figure 2K, Figure 3G, Figure 4F, Figure 4G, Figure 7F | [2, 4] | True | https://doi.org/10.1038/s41389-020-0211-6 |
| 34 | `10.1038/s41419-018-0931-0` | clinical_epi | image_tamper | #30 | Figure 2B | [] | False | https://doi.org/10.1038/s41419-019-1866-9 |
| 35 | `10.3892/mmr.2019.10191` | clinical_epi | image_tamper | #30 | Figure 5A | [4] | True | https://doi.org/10.3892/mmr.2021.11875 |
| 36 | `10.1088/1742-6596/1921/1/012017` | cs_ai_eng | text_papermill | #82 | - | [] | False | https://doi.org/10.1088/1742-6596/1921/1/012131 |
| 37 | `10.1371/journal.pgen.1003361` | psych_econ_social | image_tamper | #30 | Figure 5C, Figure 5D, Figure 7C | [4, 8] | True | https://doi.org/10.1371/journal.pgen.1005222 |
| 38 | `10.1186/s12889-020-09725-y` | psych_econ_social | table_source_data | #62 | Figure 3 | [13] | True | https://doi.org/10.1186/s12889-024-18629-0 |
| 39 | `10.1371/journal.pone.0040808` | psych_econ_social | table_source_data | #62 | Table 1 | [3] | True | https://doi.org/10.1371/journal.pone.0177037 |
| 40 | `10.1371/journal.pone.0202330` | psych_econ_social | table_source_data | #62 | Table 13 | [30, 31] | True | https://doi.org/10.1371/journal.pone.0214157 |

## 3. B 类快审确认清单（37 篇，约 4 分钟/篇）

| # | DOI | 领域 | 模态 | 主手法 | 证据链接 |
|---|---|---|---|---|---|
| 1 | `10.1038/s41419-018-0960-8` | biomedical_life | citation_metadata | #85 | https://doi.org/10.1038/s41419-024-07162-y |
| 2 | `10.1186/s11658-020-00229-6` | biomedical_life | citation_metadata | #85 | https://doi.org/10.1186/s11658-025-00728-4 |
| 3 | `10.3389/fimmu.2021.699746` | biomedical_life | citation_metadata | #85 | https://doi.org/10.3389/fimmu.2023.1285126 |
| 4 | `10.1038/s41598-017-10966-y` | biomedical_life | stats_inconsistency | #74 | https://doi.org/10.1038/s41598-018-31224-9 |
| 5 | `10.1371/journal.pone.0211066` | biomedical_life | stats_inconsistency | #74 | https://doi.org/10.1371/journal.pone.0258912 |
| 6 | `10.1007/s11356-020-11462-z` | chem_materials | citation_metadata | #85 | https://doi.org/10.1007/s11356-024-34253-2 |
| 7 | `10.1007/s43832-024-00183-w` | chem_materials | citation_metadata | #89 | https://doi.org/10.1007/s43832-025-00313-y |
| 8 | `10.1007/s10337-024-04357-5` | chem_materials | table_source_data | #62 | https://doi.org/10.1007/s10337-026-04490-3 |
| 9 | `10.1038/s41586-021-04376-4` | chem_materials | table_source_data | #62 | https://doi.org/10.1038/s41586-023-06605-4 |
| 10 | `10.1038/s41598-020-79851-5` | chem_materials | table_source_data | #62 | https://doi.org/10.1038/s41598-022-15749-8 |
| 11 | `10.1038/s41598-022-06049-2` | chem_materials | table_source_data | #62 | https://doi.org/10.1038/s41598-023-28023-2 |
| 12 | `10.1038/s41598-025-26506-y` | chem_materials | table_source_data | #62 | https://doi.org/10.1038/s41598-026-37310-7 |
| 13 | `10.1186/s13663-015-0342-1` | chem_materials | text_papermill | #83 | https://doi.org/10.1186/s13663-020-0671-6 |
| 14 | `10.1186/s12876-022-02562-w` | clinical_epi | citation_metadata | #93 | https://doi.org/10.1186/s12876-023-02673-y |
| 15 | `10.1038/s41598-025-95865-3` | clinical_epi | image_reuse | #5 | https://doi.org/10.1038/s41598-025-95865-3 |
| 16 | `10.1186/s12889-023-16615-6` | clinical_epi | stats_inconsistency | #80 | https://doi.org/10.1186/s12889-023-16615-6 |
| 17 | `10.1186/s13018-020-01946-6` | clinical_epi | stats_inconsistency | #74 | https://doi.org/10.1186/s13018-020-02167-7 |
| 18 | `10.1186/s40981-023-00634-8` | clinical_epi | stats_inconsistency | #74 | https://doi.org/10.1186/s40981-024-00719-y |
| 19 | `10.1371/journal.pone.0251888` | clinical_epi | stats_inconsistency | #74 | https://doi.org/10.1371/journal.pone.0279276 |
| 20 | `10.1186/s12884-021-03763-z` | clinical_epi | table_source_data | #62 | https://doi.org/10.1186/s12884-025-08159-x |
| 21 | `10.1186/s12884-023-05977-9` | clinical_epi | table_source_data | #62 | https://doi.org/10.1186/s12884-025-08158-y |
| 22 | `10.3390/ph16010130` | clinical_epi | table_source_data | #62 | https://doi.org/10.3390/ph18111645 |
| 23 | `10.1007/s11356-022-20358-z` | cs_ai_eng | citation_metadata | #85 | https://doi.org/10.1007/s11356-024-34288-5 |
| 24 | `10.1038/s41598-022-10639-5` | cs_ai_eng | citation_metadata | #85 | https://doi.org/10.1038/s41598-024-63283-6 |
| 25 | `10.1038/nature26142` | cs_ai_eng | stats_inconsistency | #74 | https://doi.org/10.1038/s41586-021-03373-x |
| 26 | `10.1186/s41601-016-0031-z` | cs_ai_eng | stats_inconsistency | #74 | https://doi.org/10.1186/s41601-017-0064-y |
| 27 | `10.1038/s41598-024-61665-4` | cs_ai_eng | table_source_data | #62 | https://doi.org/10.1038/s41598-026-47902-y |
| 28 | `10.1007/s44163-024-00161-0` | cs_ai_eng | text_papermill | #92 | https://doi.org/10.1007/s44163-026-01485-9 |
| 29 | `10.1038/s41598-025-04072-7` | cs_ai_eng | text_papermill | #92 | https://doi.org/10.1038/s41598-026-44421-8 |
| 30 | `10.1186/s12913-022-07797-7` | cs_ai_eng | text_papermill | #81 | https://doi.org/10.1186/s12913-022-08263-0 |
| 31 | `10.1007/s11356-022-20387-8` | psych_econ_social | citation_metadata | #85 | https://doi.org/10.1007/s11356-024-34290-x |
| 32 | `10.1038/s41598-025-29769-7` | psych_econ_social | citation_metadata | #85 | https://doi.org/10.1038/s41598-026-64512-w |
| 33 | `10.1007/s11192-020-03852-4` | psych_econ_social | stats_inconsistency | #74 | https://doi.org/10.1007/s11192-021-04149-w |
| 34 | `10.1038/s41586-019-1043-4` | psych_econ_social | stats_inconsistency | #74 | https://doi.org/10.1038/s41586-021-03656-3 |
| 35 | `10.1186/s12889-019-7154-x` | psych_econ_social | table_source_data | #62 | https://doi.org/10.1186/s12889-021-10263-4 |
| 36 | `10.1186/s12875-018-0713-x` | psych_econ_social | text_papermill | #90 | https://doi.org/10.1186/s12875-019-1043-3 |
| 37 | `10.1186/s41935-021-00242-6` | psych_econ_social | text_papermill | #83 | https://doi.org/10.1186/s41935-023-00330-9 |

## 4. C 类抽审 20% 候选池（共 23 篇，建议优先抽审含 PubPeer 链接者）

| # | DOI | 领域 | 模态 | PubPeer 链接数 | 推荐抽审 |
|---|---|---|---|---|---|
| 1 | `10.20964/2017.02.30` | chem_materials | image_reuse | 1 | YES |
| 2 | `10.1186/s11671-021-03640-w` | clinical_epi | image_reuse | 1 | YES |
| 3 | `10.1038/s41598-021-04594-w` | clinical_epi | table_source_data | 1 | YES |
| 4 | `10.1186/s13568-019-0934-y` | clinical_epi | text_papermill | 1 | YES |
| 5 | `10.26355/eurrev_201806_15253` | clinical_epi | text_papermill | 1 | YES |
| 6 | `10.26355/eurrev_201906_18091` | clinical_epi | text_papermill | 1 | no |
| 7 | `10.1155/2022/9621342` | cs_ai_eng | table_source_data | 1 | no |
| 8 | `10.1001/jamanetworkopen.2021.24638` | psych_econ_social | stats_inconsistency | 1 | no |
| 9 | `10.1155/2021/3529147` | psych_econ_social | table_source_data | 1 | no |
| 10 | `10.34680/2411-7951.2020.5(30).16` | psych_econ_social | text_papermill | 1 | no |
| 11 | `10.1093/evolut/qpad023` | biomedical_life | stats_inconsistency | 0 | no |
| 12 | `10.1016/j.ijbiomac.2018.10.050` | chem_materials | image_reuse | 0 | no |
| 13 | `10.1038/nature23468` | chem_materials | image_tamper | 0 | no |
| 14 | `10.3762/bjoc.11.141` | chem_materials | image_tamper | 0 | no |
| 15 | `10.1007/s00229-015-0796-9` | chem_materials | stats_inconsistency | 0 | no |
| 16 | `10.1017/jsl.2017.4` | chem_materials | stats_inconsistency | 0 | no |
| 17 | `10.1038/s41586-025-09047-2` | chem_materials | stats_inconsistency | 0 | no |
| 18 | `10.1063/1.5124502` | chem_materials | stats_inconsistency | 0 | no |
| 19 | `10.1103/physrevd.108.l031703` | chem_materials | stats_inconsistency | 0 | no |
| 20 | `10.1126/science.aaa0508` | chem_materials | stats_inconsistency | 0 | no |
| 21 | `10.3390/catal9030283` | chem_materials | text_papermill | 0 | no |
| 22 | `10.1126/scitranslmed.abc6894` | clinical_epi | image_tamper | 0 | no |
| 23 | `10.3390/diagnostics13142375` | cs_ai_eng | table_source_data | 0 | no |
