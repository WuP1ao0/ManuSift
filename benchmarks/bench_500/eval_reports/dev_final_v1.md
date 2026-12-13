# manusift-core `dev` 评测报告（`dev_final_v1`）

- **完成状态**：`{'positive_ok': 300, 'negative_ok': 300}`（正 `300` / 负 `300`；中位耗时 **0.6s**，p90 **1.44s**）

## 1. 分组高危误报率（FPR）与固定 FPR 召回率

| 组别 | 正/负篇数 | 负高危 FPR | 正高危触发 | 负均值高危 | 正均值高危 | 连续分 AUC | Recall@FPR≤5% [95% CI] | Recall@FPR≤1% [95% CI] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A. 全量 | 300/300 | **0.0%** (0) | 4.7% (14) | 0.00 | 0.40 | 0.5735 | 8.3% [0.0533, 0.1167] | 1.7% [0.0033, 0.03] |
| B. 自然无水印 | 151/151 | **0.0%** (0) | 3.3% (5) | 0.00 | 0.27 | 0.5640 | 5.3% [0.0199, 0.0927] | 1.3% [0.0, 0.0331] |
| C. 无损去水印 | 149/149 | **0.0%** (0) | 6.0% (9) | 0.00 | 0.52 | 0.5841 | 12.1% [0.0671, 0.1678] | 4.7% [0.0201, 0.0805] |

## 2. 旧检测器名 vs 位点级召回对比
- 全部位点（n=301）：旧检测器名 **0.9037** vs 新位点级 **0.7940**
- 严格可证位点（n=106）：旧检测器名 **0.9340** vs 新位点级 **0.6226**（打对检测器打错页虚高率 **33.3%**，33 条）

## 3. Top-15 高危误报检测器（按硬负高危 FPR 降序）

| 检测器 | 硬负高危 FPR | 正样本高危率 | 高危区分度 | 硬负总触发率 | 正样本总触发率 |
|---|---:|---:|---:|---:|---:|
| `text_patterns` | **0.0%** (0) | 0.0% (0) | +0.000 | 96.3% | 92.7% |
| `image_forensics` | **0.0%** (0) | 0.0% (0) | +0.000 | 91.7% | 96.0% |
| `compliance` | **0.0%** (0) | 0.0% (0) | +0.000 | 87.3% | 90.3% |
| `table_duplicate_row` | **0.0%** (0) | 0.0% (0) | +0.000 | 81.7% | 85.3% |
| `data_availability_concern` | **0.0%** (0) | 0.0% (0) | +0.000 | 66.3% | 60.7% |
| `pdf_metadata` | **0.0%** (0) | 0.0% (0) | +0.000 | 64.3% | 82.0% |
| `chart_data_extract` | **0.0%** (0) | 0.0% (0) | +0.000 | 55.7% | 69.7% |
| `ref_format_anomaly` | **0.0%** (0) | 0.0% (0) | +0.000 | 51.3% | 45.3% |
| `image_sift_copymove` | **0.0%** (0) | 0.0% (0) | +0.000 | 42.3% | 48.7% |
| `image_noise_inconsistency` | **0.0%** (0) | 0.0% (0) | +0.000 | 41.7% | 51.0% |
| `image_dup` | **0.0%** (0) | 0.0% (0) | +0.000 | 41.0% | 49.7% |
| `forest_plot` | **0.0%** (0) | 0.0% (0) | +0.000 | 35.7% | 41.0% |
| `ref_duplicate` | **0.0%** (0) | 0.0% (0) | +0.000 | 34.0% | 26.7% |
| `table_relationships` | **0.0%** (0) | 1.7% (5) | +0.017 | 25.0% | 23.3% |
| `panel_duplicate` | **0.0%** (0) | 0.0% (0) | +0.000 | 18.0% | 20.3% |

## 4. Top-20 高危误报子检查 `(detector, raw.check)`

| 检测器 | check 子项 | 硬负高危篇数 (FPR) | 正样本高危篇数 | Lift |
|---|---|---:|---:|---:|
| `table_highlight_focus` | `highlight_column_repeated_values` | **0** (0.0%) | 1 (0.3%) | +0.003 |
| `table_relationships` | `improbable_repeated_values` | **0** (0.0%) | 1 (0.3%) | +0.003 |
| `table_relationships` | `partial_fixed_offset` | **0** (0.0%) | 1 (0.3%) | +0.003 |
| `xlsx_xml_formula_forensics` | `formula_hardcoded_override` | **0** (0.0%) | 1 (0.3%) | +0.003 |
| `source_data_consistency` | `source_data_si_align` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `table_relationships` | `cross_table_fixed_offset` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `table_relationships` | `cross_table_repeated_values` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `table_relationships` | `fixed_ratio` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `table_relationships` | `identical_parallel_replicates` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `table_relationships` | `sequence_reuse` | **0** (0.0%) | 2 (0.7%) | +0.007 |
| `bio_nucleotide_reagent_screen` | `cross_target_sequence_reuse` | **0** (0.0%) | 3 (1.0%) | +0.010 |
| `table_benford` | `table_benford` | **0** (0.0%) | 3 (1.0%) | +0.010 |
| `table_relationships` | `fixed_offset` | **0** (0.0%) | 3 (1.0%) | +0.010 |
| `text_tortured_phrases` | `(none)` | **0** (0.0%) | 4 (1.3%) | +0.013 |

## 5. Top-10 最慢检测器（平均耗时 ms）

| 检测器 | 运行次数 | 均值 ms | p95 ms | 最大 ms |
|---|---:|---:|---:|---:|
| `xlsx_xml_formula_forensics` | 9 | 744.2 | 2517.4 | 3024.2 |
| `table_file_metadata` | 9 | 271.7 | 916.1 | 1002.7 |
| `source_data_consistency` | 9 | 155.5 | 562.0 | 628.4 |
| `image_forensics` | 570 | 136.4 | 495.3 | 1672.5 |
| `pdf_hidden_prompt_injection` | 600 | 74.2 | 138.4 | 1746.3 |
| `image_dup` | 570 | 66.5 | 144.6 | 1391.9 |
| `pdf_occlusion_and_clipped_images` | 600 | 55.7 | 112.3 | 4530.8 |
| `panel_dup` | 600 | 33.6 | 108.9 | 1148.0 |
| `figure_grim` | 570 | 24.3 | 17.4 | 5767.0 |
| `image_sift_copymove` | 570 | 21.7 | 68.0 | 712.1 |
