# ManuSift v2 bench_500 Stage-2 M1 汇总（全局合并去重 + 快捷泄漏审计 + 防泄漏分组切分封条）

脚本：`scripts/02_merge_dedupe.py`、`03_leakage_audit.py`、`04_group_split_seal.py`、`verify_seal.py`
产物：`manifests/corpus_manifest.json`、`global_dedupe_report.json`、`leakage_audit.json`、`split_manifest.json`、`val_sealed.lock.json`、`data/repaired_neg_pdfs/`（89 个修复负样本 PDF）

## 1. 全局合并与跨分片去重（02_merge_dedupe.py）

| 指标 | 数值 |
|---|---|
| 输入正样本 | 500（s1=83, s2=67, s3=115, s4=110, s5=70, s6=55），DOI 唯一 500、SHA-256 唯一 500 |
| 输入负样本 | 500，DOI 唯一仅 **411**、SHA-256 唯一 413；重复 DOI 组 65、重复 SHA 组 63（主要撞车刊：Scientific Reports 等） |
| PDF 存在性/SHA 核验 | 1,000/1,000 存在且 SHA-256 与清单一致，0 失配、0 缺失 |
| 正负交叉撞车 | DOI 交集 0、SHA 交集 0 |
| 保留负样本 | 411（全局顺序 s1→s6 首现者保留） |
| 重配负样本 | **89/89 全部成功，全部 Tier-1 同刊重配**（OpenAlex `primary_location.source.id` + 年份 ±1→±3 扩展，`is_retracted:false, open_access.is_oa:true`，经 `shard_lib.audit_pdf` 严格审计 + 首页标题/DOI 复核），0 件 Tier-2 兜底；新 PDF 落盘 `data/repaired_neg_pdfs/NEG__<domain>__<hash>.pdf` |
| 最终语料 | **500 篇唯一正样本 + 500 篇唯一配对硬负样本 = 1,000 篇，0 撞车、0 失配**（`complete_500x500_unique=true`，六项唯一性检查全过）；负样本 tier 分布：tier1=374、tier1_same_journal=19、tier1_repaired=89、tier2=18 |

首页标题/DOI 一致性体检（pymupdf 前 2 页文本，标题 token 覆盖率 + DOI/DOI 后缀命中）：

- 负样本（原始 500）：`severe(<0.30 且无 DOI)` = 0，`moderate(<0.50 且无 DOI)` = 0；19 篇标题字段为空者以 PDF 元数据标题/OpenAlex 按 DOI 回填标题后复核，全部通过。
- 正样本：`severe` = 0，`moderate` = **2 篇，已人工核验首页确为完全无关的另一篇论文（错配预印本/误下载），如实列入 `global_dedupe_report.json:title_doi_suspects.positives_moderate` 供质检（M2）复核**：
  - `10.1038/s41598-025-22171-3`（s5，coverage=0.333；首页为《THE IMPACT OF CURRICULUM INNOVATION ASSESSMENT...》，与标题 Explainable AI/student stress 无关）
  - `10.1186/s40359-024-01548-5`（s5，coverage=0.385；首页为 2020 年 IJISRT 的 E-Learning 文献综述，与 Corona virus anxiety 标题无关）

## 2. 全局快捷泄漏审计（03_leakage_audit.py → leakage_audit.json）

方法：极简特征（`year, log_pages, log_bytes, first2_retract_hits, title_has_retracted, producer_len, creator_len, meta_title_nonempty, top15_journal_onehot`），纯 numpy L2 逻辑回归（IRLS，λ=1.0），分层 5-Fold CV 的 OOF ROC-AUC（精确 Mann-Whitney），95% Bootstrap CI（B=2000，分层重采样）。门禁：综合 AUC>0.60 或任一单特征 AUC>0.65（或<0.35）即 LEAK_SUSPECT。

| 组别 | n（正/负） | 全模型 AUC [95% CI] | 脱敏模型* AUC [95% CI] | 再去 log_bytes AUC [95% CI] | 门禁 |
|---|---|---|---|---|---|
| A 全量 | 500/500 | 0.5611 [0.5278, 0.5974] | 0.5492 [0.5145, 0.5850] | 0.5146 [0.4789, 0.5503] | **PASS** |
| B 自然无水印（stripped=false） | 247/247 | 0.5584 [0.5075, 0.6100] | 0.4782 [0.4275, 0.5333] | 0.4657 [0.4160, 0.5176] | **PASS** |
| C 无损去水印（stripped=true） | 253/253 | **0.7183 [0.6736, 0.7620]** | **0.6737 [0.6262, 0.7207]** | 0.4787 [0.4316, 0.5297] | **LEAK_SUSPECT** |

\* 脱敏模型 = 去掉 `title_has_retracted/producer_len/creator_len/meta_title_nonempty` 四个 PDF 元数据特征。

C 组根因（精确单特征分解，报告不改动任何分片 PDF）：

- `producer_len` 单特征 AUC **0.6602**（>0.65 门禁线）：C 组正样本 producer 均长 84.3 字符 vs 配对负样本 62.4；正样本头部为 Springer/iText 长串（"Adobe PDF Library 15.0; modified using iText® 5.3.5 … (SPRINGER SBM; licensed version)" 等）。**但 producer 中 pikepdf 子串计数 = 0**——不是 pikepdf 签名泄漏，而是获取渠道混杂：去水印子集的正样本只能拿到被水印的出版社 PDF（长 producer＋大文件），其配对负样本多来自干净渠道（PMC/预印本/Skia 渲染）。
- `log_bytes` 单特征 AUC **0.6566**：C 组正样本中位字节 2,891,145 vs 负样本 1,773,048（≈1.63×）。去掉元数据后脱敏模型仍 0.6737，几乎全由 log_bytes 驱动；再去掉 log_bytes 后 AUC 跌至 0.4787（≈随机），证明残余信号为零。
- 其余：`meta_title_nonempty` AUC 0.5692（次要）；`title_has_retracted` 与 `first2_retract_hits` 在三组均为常数 0（AUC=0.500，元数据脱敏/去水印已生效，无撤稿词元捷径）；期刊 one-hot 各维 ≈0.500（同刊配对有效）；`creator_len` AUC 0.487（无泄漏）。
- B 组 producer_len 甚至反向（AUC 0.3809，自然正样本多为预印本短 producer），与 C 组方向相反而相抵，故全量 A 组看起来温和（0.5611）——**这是 Simpson 式抵消，下游评测必须按 B/C 分开报告**。

处置建议（门禁结论）：C 组标记 **LEAK_SUSPECT（渠道性混杂，非造假信号本身）**。下游建模须二选一：① 全库 PDF 统一重存/元数据脱敏并去除 `producer/creator/bytes` 类渠道特征；② 特征层禁用上述特征、且 C 子集单独评测。不得直接用全模型 AUC 宣称可分性。

## 3. 防泄漏分组切分与 val 封条（04_group_split_seal.py + verify_seal.py）

Union-Find 连通图（1,000 篇）：正负配对边 500、作者（ORCID/OpenAlex ID）共享 unions 71、notice_doi 批量边 0（454 个真实 notice_doi 几乎全唯一，唯一重复的占位符 "unavailable"×2 已忽略）、跨论文 pHash 边——spec 过滤（min edge≥96px、纵横比≤4:1、低方差剔除；通过 7,544 图、剔除 min_edge 16,718 / aspect 704 / low_var 410，去重后 7,321 条 (论文,hash)，7,032 个 distinct hash）之上另加模板护栏：exact hash 出现在 >10 篇论文的 6 个出版社 Logo/模板 hash（覆盖 142 篇，最高一枚 93 篇 176×182px Logo）被剔除，避免误连巨簇；hash 级 Hamming≤4 簇 >20 篇的另有 0 簇。护栏后 genuine 跨论文 pHash 相似对（Hamming≤4）= **64 对**，unions=26。

- 连通分量：**403 个**，最大 **54 篇（27 对，位于 dev 集）**，其余 top 为 20/18/12/10…；365 个分量为单对（2 篇）。全部正负配对完整（0 对跨集拆分）。
- 贪心按 (领域×模态) 30 格理想计数均衡分配，精确命中目标：**dev 600（正 300/负 300）/ calib 200（100/100）/ val 200（100/100）**，各集领域构成与全库偏差 TV：dev 0.018、calib 0.040、val 0.034。

随机切分 vs 分组切分对比（`split_manifest.json:comparison_random_vs_grouped`）：

| 指标 | 随机 60/20/20 | 分组分层 60/20/20 |
|---|---|---|
| 跨集作者共享论文对 | 48 | **0** |
| calib+val 作者重叠率 | 9.00% | **0.00%** |
| 跨集 pHash 相似对 / 总对（64） | 31（泄漏率 48.44%） | **0（0.00%）** |
| Domain×Modality TV（dev/calib/val） | 0.0633 / 0.1170 / 0.1330（加权 0.0880） | **0.0180 / 0.0400 / 0.0340（加权 0.0256）** |

val 封条：`manifests/val_sealed.lock.json`，200 条（正 100/负 100），字段 `doi,label,pdf_sha256,split_group_id`，按 (doi,label) 排序，根哈希 `03490902b352fed6d8af2a10c1ddde99c3cfa139c2e3dcf7646ca15abd8a4549`（规范行 `"{doi}|{label}|{pdf_sha256}|{split_group_id}"` 以 `\n` 连接的 SHA-256）。独立验签 `scripts/verify_seal.py` 实测退出码 **0**（`SEAL OK: 200 val entries (pos=100, neg=100)`），并与 `split_manifest.json` 逐项交叉核对一致。

## 4. 遗留与移交

- 2 篇正样本错配（§1）待 M2/质检复核决定去留；其配对负样本本身干净。
- C 组（去水印 253 对）带渠道混杂（§2 门禁 LEAK_SUSPECT），下游须按建议脱敏或分集评测；本次按纪律未改动任何分片 PDF。
- pHash 模板护栏阈值（exact >10 篇、hash 簇 >20 篇）已写入 `split_manifest.json:method.phash_template_guards`，被剔除的 6 枚 exact hash 覆盖 142 篇；若后续扩样本，建议复核该阈值。
