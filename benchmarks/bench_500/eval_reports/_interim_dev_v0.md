# manusift-core `dev` 评测报告（`_interim_dev_v0`）

- **完成状态**：`{'positive_ok': 121, 'positive_timeout': 11, 'missing': 284, 'negative_ok': 178, 'negative_timeout': 6}`（正 `121` / 负 `178`；中位耗时 **67.79s**，p90 **158.35s**）

## 1. 分组高危误报率（FPR）与固定 FPR 召回率

| 组别 | 正/负篇数 | 负高危 FPR | 正高危触发 | 负均值高危 | 正均值高危 | 连续分 AUC | Recall@FPR≤5% [95% CI] | Recall@FPR≤1% [95% CI] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A. 全量 | 121/178 | **69.7%** (124) | 90.1% (109) | 5.86 | 10.10 | 0.6437 | 9.1% [0.0413, 0.1488] | 0.8% [0.0, 0.0248] |
| B. 自然无水印 | 48/107 | **69.2%** (74) | 89.6% (43) | 6.48 | 7.06 | 0.6475 | 2.1% [0.0, 0.0625] | 0.0% [0.0, 0.0] |
| C. 无损去水印 | 73/71 | **70.4%** (50) | 90.4% (66) | 4.93 | 12.10 | 0.6382 | 15.1% [0.0822, 0.2329] | 6.9% [0.0137, 0.137] |

## 2. 旧检测器名 vs 位点级召回对比
- 全部位点（n=121）：旧检测器名 **0.9917** vs 新位点级 **0.8843**
- 严格可证位点（n=73）：旧检测器名 **1.0000** vs 新位点级 **0.8219**（打对检测器打错页虚高率 **17.8%**，13 条）

## 3. Top-15 高危误报检测器（按硬负高危 FPR 降序）

| 检测器 | 硬负高危 FPR | 正样本高危率 | 高危区分度 | 硬负总触发率 | 正样本总触发率 |
|---|---:|---:|---:|---:|---:|
| `image_forensics` | **50.0%** (89) | 71.9% (87) | +0.219 | 91.6% | 100.0% |
| `image_sift_copymove` | **33.7%** (60) | 57.0% (69) | +0.233 | 42.1% | 68.6% |
| `panel_duplicate` | **19.7%** (35) | 35.5% (43) | +0.159 | 29.8% | 55.4% |
| `image_dup` | **15.2%** (27) | 25.6% (31) | +0.104 | 73.0% | 92.6% |
| `pdf_occlusion_and_clipped_images` | **12.9%** (23) | 11.6% (14) | -0.013 | 12.9% | 11.6% |
| `forest_plot` | **5.6%** (10) | 4.1% (5) | -0.015 | 59.0% | 68.6% |
| `bio_misidentified_cell_lines` | **5.1%** (9) | 10.7% (13) | +0.057 | 5.6% | 14.1% |
| `table_relationships` | **3.9%** (7) | 3.3% (4) | -0.006 | 24.2% | 19.8% |
| `stat_clinical_integrity` | **3.9%** (7) | 0.8% (1) | -0.031 | 5.6% | 0.8% |
| `figure_table_consistency` | **3.4%** (6) | 0.8% (1) | -0.025 | 5.1% | 0.8% |
| `stat_grim` | **3.4%** (6) | 6.6% (8) | +0.032 | 3.9% | 7.4% |
| `panel_dup` | **2.8%** (5) | 0.0% (0) | -0.028 | 7.9% | 1.7% |
| `text_tortured_phrases` | **2.2%** (4) | 0.8% (1) | -0.014 | 15.7% | 7.4% |
| `stat_pvalue` | **2.2%** (4) | 0.0% (0) | -0.022 | 2.2% | 0.0% |
| `page_raster_dup` | **1.1%** (2) | 0.8% (1) | -0.003 | 98.9% | 99.2% |

## 4. Top-20 高危误报子检查 `(detector, raw.check)`

| 检测器 | check 子项 | 硬负高危篇数 (FPR) | 正样本高危篇数 | Lift |
|---|---|---:|---:|---:|
| `image_forensics` | `sift_copy_move` | **60** (33.7%) | 69 (57.0%) | +0.233 |
| `image_sift_copymove` | `sift_copy_move` | **60** (33.7%) | 69 (57.0%) | +0.233 |
| `image_forensics` | `cross_image_sift` | **42** (23.6%) | 39 (32.2%) | +0.086 |
| `image_forensics` | `panel_sift_match` | **35** (19.7%) | 38 (31.4%) | +0.117 |
| `image_dup` | `(none)` | **27** (15.2%) | 31 (25.6%) | +0.104 |
| `panel_duplicate` | `(none)` | **27** (15.2%) | 36 (29.8%) | +0.146 |
| `pdf_occlusion_and_clipped_images` | `white_box_occlusion` | **23** (12.9%) | 14 (11.6%) | -0.013 |
| `panel_duplicate` | `panel_duplicate` | **15** (8.4%) | 12 (9.9%) | +0.015 |
| `forest_plot` | `ci_order_violation` | **10** (5.6%) | 5 (4.1%) | -0.015 |
| `bio_misidentified_cell_lines` | `text_span` | **9** (5.1%) | 13 (10.7%) | +0.057 |
| `figure_table_consistency` | `explicit_pair_mismatch` | **6** (3.4%) | 1 (0.8%) | -0.025 |
| `stat_grim` | `grim_sensitive` | **6** (3.4%) | 8 (6.6%) | +0.032 |
| `panel_dup` | `(none)` | **5** (2.8%) | 0 (0.0%) | -0.028 |
| `stat_pvalue` | `(none)` | **4** (2.2%) | 0 (0.0%) | -0.022 |
| `text_tortured_phrases` | `(none)` | **4** (2.2%) | 1 (0.8%) | -0.014 |
| `table_relationships` | `fixed_offset` | **4** (2.2%) | 2 (1.7%) | -0.006 |
| `table_relationships` | `cross_table_repeated_values` | **4** (2.2%) | 3 (2.5%) | +0.002 |
| `stat_clinical_integrity` | `carlisle_table1_imbalanced` | **2** (1.1%) | 0 (0.0%) | -0.011 |
| `page_raster_dup` | `(none)` | **2** (1.1%) | 1 (0.8%) | -0.003 |
| `table_relationships` | `identical_parallel_replicates` | **2** (1.1%) | 2 (1.7%) | +0.005 |

## 5. Top-10 最慢检测器（平均耗时 ms）

| 检测器 | 运行次数 | 均值 ms | p95 ms | 最大 ms |
|---|---:|---:|---:|---:|
| `image_forensics` | 288 | 45008.5 | 131201.3 | 190972.1 |
| `page_raster_dup` | 299 | 5989.1 | 11543.1 | 31330.5 |
| `panel_dup` | 299 | 3273.9 | 6377.2 | 15213.7 |
| `figure_grim` | 288 | 2919.3 | 5822.6 | 11830.2 |
| `pdf_occlusion_and_clipped_images` | 299 | 2796.3 | 6768.8 | 66058.0 |
| `pdf_hidden_prompt_injection` | 299 | 2152.5 | 4235.6 | 9655.9 |
| `text_tortured_phrases` | 299 | 1976.6 | 3367.1 | 6784.0 |
| `xlsx_xml_formula_forensics` | 6 | 1883.8 | 5141.6 | 5521.1 |
| `image_dup` | 288 | 1276.1 | 3482.3 | 10166.8 |
| `panel_duplicate` | 288 | 1126.0 | 4038.6 | 12392.2 |
