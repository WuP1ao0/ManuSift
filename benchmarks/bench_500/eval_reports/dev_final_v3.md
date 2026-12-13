# manusift-core `dev` 评测报告（`dev_final_v3`）

- **完成状态**：`{'positive_ok': 300, 'negative_ok': 300}`（正 `300` / 负 `300`；中位耗时 **0.5s**，p90 **1.06s**）

## 1. 分组高危误报率（FPR）与固定 FPR 召回率

| 组别 | 正/负篇数 | 负高危 FPR | 正高危触发 | 负均值高危 | 正均值高危 | 连续分 AUC | Recall@FPR≤5% [95% CI] | Recall@FPR≤1% [95% CI] |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A. 全量 | 300/300 | **0.0%** (0) | 4.7% (14) | 0.00 | 0.40 | 0.5712 | 8.0% [0.05, 0.1101] | 2.0% [0.0067, 0.0367] |
| B. 自然无水印 | 151/151 | **0.0%** (0) | 3.3% (5) | 0.00 | 0.27 | 0.5557 | 5.3% [0.0199, 0.0927] | 1.3% [0.0, 0.0331] |
| C. 无损去水印 | 149/149 | **0.0%** (0) | 6.0% (9) | 0.00 | 0.52 | 0.5872 | 13.4% [0.0805, 0.1879] | 6.0% [0.0268, 0.1007] |

## 2. 旧检测器名 vs 位点级召回对比
- 全部位点（n=301）：旧检测器名 **0.8671** vs 新位点级 **0.7508**
- 严格可证位点（n=106）：旧检测器名 **0.8962** vs 新位点级 **0.5660**（打对检测器打错页虚高率 **36.8%**，35 条）

## 3. Top-15 高危误报检测器（按硬负高危 FPR 降序）

| 检测器 | 硬负高危 FPR | 正样本高危率 | 高危区分度 | 硬负总触发率 | 正样本总触发率 |
|---|---:|---:|---:|---:|---:|
| `text_patterns` | **0.0%** (0) | 0.0% (0) | +0.000 | 96.3% | 92.7% |
| `image_forensics` | **0.0%** (0) | 0.0% (0) | +0.000 | 91.7% | 96.0% |
| `compliance` | **0.0%** (0) | 0.0% (0) | +0.000 | 87.3% | 90.3% |
| `table_duplicate_row` | **0.0%** (0) | 0.0% (0) | +0.000 | 81.7% | 85.3% |
| `data_availability_concern` | **0.0%** (0) | 0.0% (0) | +0.000 | 66.3% | 60.7% |
| `pdf_metadata` | **0.0%** (0) | 0.0% (0) | +0.000 | 61.7% | 79.3% |
| `ref_format_anomaly` | **0.0%** (0) | 0.0% (0) | +0.000 | 51.3% | 45.3% |
| `chart_data_extract` | **0.0%** (0) | 0.0% (0) | +0.000 | 51.0% | 61.3% |
| `image_noise_inconsistency` | **0.0%** (0) | 0.0% (0) | +0.000 | 39.3% | 50.0% |
| `image_dup` | **0.0%** (0) | 0.0% (0) | +0.000 | 37.7% | 43.0% |
| `forest_plot` | **0.0%** (0) | 0.0% (0) | +0.000 | 35.3% | 39.0% |
| `ref_duplicate` | **0.0%** (0) | 0.0% (0) | +0.000 | 34.0% | 26.7% |
| `image_sift_copymove` | **0.0%** (0) | 0.0% (0) | +0.000 | 33.0% | 42.0% |
| `table_relationships` | **0.0%** (0) | 1.7% (5) | +0.017 | 25.0% | 23.3% |
| `table_round_bias` | **0.0%** (0) | 0.0% (0) | +0.000 | 15.0% | 13.0% |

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
| `xlsx_xml_formula_forensics` | 9 | 745.0 | 2490.9 | 2859.9 |
| `table_file_metadata` | 9 | 277.5 | 939.5 | 1067.9 |
| `source_data_consistency` | 9 | 141.8 | 507.2 | 612.5 |
| `image_forensics` | 570 | 95.4 | 300.1 | 1503.5 |
| `pdf_hidden_prompt_injection` | 600 | 41.1 | 66.9 | 457.4 |
| `image_dup` | 570 | 38.2 | 78.9 | 1206.1 |
| `panel_dup` | 600 | 29.5 | 96.1 | 1144.3 |
| `pdf_occlusion_and_clipped_images` | 600 | 25.0 | 63.4 | 990.1 |
| `pdf_vector_curve_duplication` | 600 | 16.8 | 58.4 | 602.4 |
| `text_patterns` | 600 | 15.9 | 33.2 | 126.9 |
