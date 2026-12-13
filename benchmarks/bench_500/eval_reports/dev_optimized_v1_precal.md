# manusift-core `dev` 评测报告（`dev_optimized_v1_precal`）

- **完成状态**：`{'positive_ok': 300, 'negative_ok': 300}`（正 `300` / 负 `300`；中位耗时 **0.77s**，p90 **1.95s**）

## 1. 分组高危误报率（FPR）与固定 FPR 召回率

| 组别 | 正/负篇数 | 负高危 FPR | 正高危触发 | 负均值高危 | 正均值高危 | 连续分 AUC | Recall@FPR≤5% [95% CI] | Recall@FPR≤1% [95% CI] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A. 全量 | 300/300 | **43.0%** (129) | 44.7% (134) | 1.90 | 2.96 | 0.5297 | 6.3% [0.04, 0.0933] | 1.0% [0.0, 0.0233] |
| B. 自然无水印 | 151/151 | **47.0%** (71) | 41.7% (63) | 2.36 | 2.02 | 0.5066 | 2.6% [0.0066, 0.0596] | 0.7% [0.0, 0.0199] |
| C. 无损去水印 | 149/149 | **38.9%** (58) | 47.6% (71) | 1.43 | 3.91 | 0.5579 | 7.4% [0.0336, 0.1208] | 1.3% [0.0, 0.0336] |

## 2. 旧检测器名 vs 位点级召回对比
- 全部位点（n=301）：旧检测器名 **0.9037** vs 新位点级 **0.7940**
- 严格可证位点（n=106）：旧检测器名 **0.9340** vs 新位点级 **0.6226**（打对检测器打错页虚高率 **33.3%**，33 条）

## 3. Top-15 高危误报检测器（按硬负高危 FPR 降序）

| 检测器 | 硬负高危 FPR | 正样本高危率 | 高危区分度 | 硬负总触发率 | 正样本总触发率 |
|---|---:|---:|---:|---:|---:|
| `image_forensics` | **14.3%** (43) | 13.3% (40) | -0.010 | 91.7% | 96.0% |
| `pdf_occlusion_and_clipped_images` | **12.3%** (37) | 9.3% (28) | -0.030 | 12.3% | 10.0% |
| `image_sift_copymove` | **11.0%** (33) | 12.0% (36) | +0.010 | 42.7% | 49.0% |
| `image_dup` | **6.7%** (20) | 7.7% (23) | +0.010 | 41.0% | 49.7% |
| `figure_table_consistency` | **6.0%** (18) | 3.3% (10) | -0.027 | 7.0% | 4.7% |
| `stat_grim` | **3.7%** (11) | 6.0% (18) | +0.023 | 3.7% | 7.3% |
| `table_relationships` | **3.3%** (10) | 4.7% (14) | +0.013 | 25.0% | 23.3% |
| `panel_duplicate` | **3.3%** (10) | 3.0% (9) | -0.003 | 18.0% | 20.7% |
| `bio_misidentified_cell_lines` | **3.3%** (10) | 4.7% (14) | +0.013 | 3.7% | 6.0% |
| `stat_clinical_integrity` | **2.0%** (6) | 1.3% (4) | -0.007 | 3.3% | 1.3% |
| `stat_pvalue` | **1.0%** (3) | 0.7% (2) | -0.003 | 1.0% | 0.7% |
| `pdf_vector_curve_duplication` | **0.7%** (2) | 0.7% (2) | +0.000 | 0.7% | 0.7% |
| `forest_plot` | **0.3%** (1) | 0.7% (2) | +0.003 | 35.7% | 40.0% |
| `stat_percent` | **0.3%** (1) | 0.0% (0) | -0.003 | 0.3% | 0.0% |
| `text_patterns` | **0.0%** (0) | 0.0% (0) | +0.000 | 96.3% | 92.7% |

## 4. Top-20 高危误报子检查 `(detector, raw.check)`

| 检测器 | check 子项 | 硬负高危篇数 (FPR) | 正样本高危篇数 | Lift |
|---|---|---:|---:|---:|
| `pdf_occlusion_and_clipped_images` | `white_box_occlusion` | **34** (11.3%) | 27 (9.0%) | -0.023 |
| `image_sift_copymove` | `sift_copy_move` | **33** (11.0%) | 36 (12.0%) | +0.010 |
| `image_forensics` | `sift_copy_move` | **22** (7.3%) | 22 (7.3%) | +0.000 |
| `image_dup` | `(none)` | **19** (6.3%) | 22 (7.3%) | +0.010 |
| `figure_table_consistency` | `explicit_pair_mismatch` | **18** (6.0%) | 10 (3.3%) | -0.027 |
| `image_forensics` | `panel_sift_match` | **16** (5.3%) | 9 (3.0%) | -0.023 |
| `stat_grim` | `grim_sensitive` | **11** (3.7%) | 18 (6.0%) | +0.023 |
| `panel_duplicate` | `(none)` | **10** (3.3%) | 8 (2.7%) | -0.007 |
| `bio_misidentified_cell_lines` | `text_span` | **10** (3.3%) | 14 (4.7%) | +0.013 |
| `image_forensics` | `cross_image_sift` | **7** (2.3%) | 8 (2.7%) | +0.003 |
| `table_relationships` | `cross_table_repeated_values` | **5** (1.7%) | 4 (1.3%) | -0.003 |
| `table_relationships` | `fixed_offset` | **5** (1.7%) | 6 (2.0%) | +0.003 |
| `table_relationships` | `sequence_reuse` | **5** (1.7%) | 6 (2.0%) | +0.003 |
| `image_forensics` | `full_image_duplicate` | **5** (1.7%) | 8 (2.7%) | +0.010 |
| `pdf_occlusion_and_clipped_images` | `clipped_xobject` | **3** (1.0%) | 2 (0.7%) | -0.003 |
| `stat_pvalue` | `(none)` | **3** (1.0%) | 2 (0.7%) | -0.003 |
| `table_relationships` | `cross_table_fixed_offset` | **3** (1.0%) | 3 (1.0%) | +0.000 |
| `stat_clinical_integrity` | `effect_ci_bracket_violation` | **2** (0.7%) | 0 (0.0%) | -0.007 |
| `pdf_vector_curve_duplication` | `image_region` | **2** (0.7%) | 2 (0.7%) | +0.000 |
| `stat_clinical_integrity` | `effect_ci_log_asymmetry` | **2** (0.7%) | 2 (0.7%) | +0.000 |

## 5. Top-10 最慢检测器（平均耗时 ms）

| 检测器 | 运行次数 | 均值 ms | p95 ms | 最大 ms |
|---|---:|---:|---:|---:|
| `xlsx_xml_formula_forensics` | 9 | 964.9 | 3251.3 | 3871.1 |
| `table_file_metadata` | 9 | 329.2 | 1109.2 | 1239.2 |
| `pdf_occlusion_and_clipped_images` | 600 | 224.8 | 477.4 | 13235.2 |
| `source_data_consistency` | 9 | 179.7 | 608.9 | 734.1 |
| `image_forensics` | 570 | 176.4 | 639.2 | 3178.5 |
| `pdf_hidden_prompt_injection` | 600 | 98.9 | 218.5 | 2021.1 |
| `image_dup` | 570 | 82.2 | 181.9 | 1502.8 |
| `table_relationships` | 563 | 48.0 | 15.3 | 10289.6 |
| `panel_dup` | 600 | 38.8 | 122.1 | 1213.4 |
| `image_sift_copymove` | 570 | 26.6 | 83.4 | 1023.1 |
