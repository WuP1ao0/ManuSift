"""Final assembly: merge M1 (corpus + split + seal + leakage) and M2 (500 gold loci) into
canonical bench_500/manifests/gold.v2.json, val20_review_packet.md, and BENCH_500_REPORT.md.
"""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
MANIFESTS = BENCH / "manifests"
GOLD_WS = BENCH / "workstreams" / "gold_v2"


def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> int:
    corpus = load_json(MANIFESTS / "corpus_manifest.json")
    dedupe = load_json(MANIFESTS / "global_dedupe_report.json")
    leakage = load_json(MANIFESTS / "leakage_audit.json")
    split = load_json(MANIFESTS / "split_manifest.json")
    seal = load_json(MANIFESTS / "val_sealed.lock.json")
    gold_m2 = load_json(GOLD_WS / "gold_loci_500.json")
    gold_stats = load_json(GOLD_WS / "gold_stats.json")

    split_by_key = {(p["doi"], p["label"]): p for p in split["papers"]}
    loci_by_doi = gold_m2["by_doi"]
    pair_by_pos = {p["pos_doi"]: p for p in corpus["pairs"]}
    pair_by_neg = {p["neg_doi"]: p for p in corpus["pairs"]}

    suspect_pos_dois = {
        s["doi"]: s
        for s in (dedupe.get("title_doi_suspects") or {}).get("positives_moderate", [])
        + (dedupe.get("title_doi_suspects") or {}).get("positives_severe", [])
    }

    records: list[dict] = []

    # Assemble 500 positives
    for pos in corpus["positives"]:
        doi = pos["doi"]
        sp = split_by_key[(doi, 1)]
        gm = loci_by_doi[doi]
        pair = pair_by_pos[doi]
        qa_flags = []
        if doi in suspect_pos_dois:
            qa_flags.append("title_firstpage_mismatch_suspect")
        if pos.get("watermark_stripped"):
            qa_flags.append("lossless_watermark_stripped_channel_c")
        if gm.get("notice_doi_same_as_article"):
            qa_flags.append("notice_doi_same_as_article")

        records.append({
            "doi": doi,
            "label": "positive",
            "pair_id": pair["pair_id"],
            "paired_doi": pair["neg_doi"],
            "shard": pos.get("shard"),
            "domain": pos.get("domain"),
            "modality": pos.get("modality"),
            "title": pos.get("title") or gm.get("title") or "",
            "journal": pos.get("journal") or "",
            "publisher": pos.get("publisher") or "",
            "year": pos.get("year"),
            "license": pos.get("license") or "",
            "pdf_path": pos.get("pdf_path"),
            "pdf_sha256": pos.get("pdf_sha256"),
            "raw_sha256": pos.get("raw_sha256"),
            "page_count": pos.get("page_count"),
            "embedded_images": pos.get("embedded_images"),
            "watermarked": False,
            "watermark_stripped": bool(pos.get("watermark_stripped")),
            "acquisition_method": pos.get("acquisition_method"),
            "sub_source": pos.get("sub_source"),
            "source_url": pos.get("source_url") or "",
            "companion_files": pos.get("companion_files") or gm.get("companion_files") or [],
            "split_group_id": sp["split_group_id"],
            "split": sp["split"],
            "notice_doi": gm.get("notice_doi"),
            "notice_url": gm.get("notice_url"),
            "notice_access_category": gm.get("notice_access_category"),
            "pubpeer_urls": gm.get("pubpeer_urls") or [],
            "verifiable_paper": bool(gm.get("verifiable_paper")),
            "audit_priority": gm.get("audit_priority"),
            "loci": gm.get("loci") or [],
            "qa_flags": qa_flags,
        })

    # Assemble 500 paired hard negatives
    for neg in corpus["negatives"]:
        doi = neg["doi"]
        sp = split_by_key[(doi, 0)]
        pair = pair_by_neg[doi]
        records.append({
            "doi": doi,
            "label": "negative",
            "pair_id": pair["pair_id"],
            "paired_doi": pair["pos_doi"],
            "shard": neg.get("shard"),
            "domain": neg.get("domain"),
            "modality": neg.get("modality"),
            "match_tier": neg.get("match_tier"),
            "neg_repaired": bool(pair.get("neg_repaired")),
            "title": neg.get("title") or "",
            "journal": neg.get("journal") or "",
            "publisher": neg.get("publisher") or "",
            "year": neg.get("year"),
            "license": neg.get("license") or "",
            "pdf_path": neg.get("pdf_path"),
            "pdf_sha256": neg.get("pdf_sha256"),
            "page_count": neg.get("page_count"),
            "embedded_images": neg.get("embedded_images"),
            "watermarked": False,
            "watermark_stripped": False,
            "acquisition_method": neg.get("acquisition_method"),
            "sub_source": neg.get("sub_source"),
            "source_url": neg.get("source_url") or "",
            "companion_files": [],
            "split_group_id": sp["split_group_id"],
            "split": sp["split"],
            "verifiable_paper": None,
            "audit_priority": None,
            "loci": [],
            "qa_flags": [],
        })

    # Integrity checks against val_sealed.lock.json
    assert len(records) == 1000
    assert len({r["doi"] for r in records}) == 1000
    assert len({r["pdf_sha256"] for r in records}) == 1000
    val_from_gold = sorted(
        (r["doi"], 1 if r["label"] == "positive" else 0, r["pdf_sha256"], r["split_group_id"])
        for r in records if r["split"] == "val"
    )
    val_from_seal = sorted(
        (e["doi"], e["label"], e["pdf_sha256"], e["split_group_id"])
        for e in seal["entries"]
    )
    assert val_from_gold == val_from_seal, "Mismatch between gold.v2.json val split and val_sealed.lock.json!"

    split_counts = Counter((r["split"], r["label"]) for r in records)
    pos_records = [r for r in records if r["label"] == "positive"]
    neg_records = [r for r in records if r["label"] == "negative"]

    gold_v2 = {
        "schema_version": "manusift.gold.v2",
        "benchmark_id": "bench_500",
        "generated_at_unix": int(time.time()),
        "decisions_applied": {
            "domain_quota_weights": "1A (supply-aligned cross-domain: bio 150, clin 115, chem 110, psych 70, cs 55)",
            "pos_neg_ratio_and_fpr_budget": "2A (1:1 paired = 500 pos + 500 hard neg; release FPR <= 5%, stretch <= 1%)",
            "copyright_and_distribution": "3B (local private eval corpus; git tracks DOI/SHA-256 manifests, gold.v2, seal & scripts)",
            "unverifiable_policy": "4B (verifiable core + explicit unverifiable abstention/anti-hallucination slice)",
        },
        "summary": {
            "total_papers": 1000,
            "positives": 500,
            "negatives": 500,
            "unique_dois": 1000,
            "unique_sha256": 1000,
            "splits": {
                "dev": {"pos": split_counts[("dev", "positive")], "neg": split_counts[("dev", "negative")]},
                "calib": {"pos": split_counts[("calib", "positive")], "neg": split_counts[("calib", "negative")]},
                "val": {"pos": split_counts[("val", "positive")], "neg": split_counts[("val", "negative")]},
            },
            "val_seal_root_sha256": seal["root_sha256"],
            "verifiable_positives": sum(1 for r in pos_records if r["verifiable_paper"]),
            "abstention_slice_positives": sum(1 for r in pos_records if not r["verifiable_paper"]),
            "positives_with_companions": sum(1 for r in pos_records if r["companion_files"]),
            "positives_naturally_clean": sum(1 for r in pos_records if not r["watermark_stripped"]),
            "positives_watermark_stripped": sum(1 for r in pos_records if r["watermark_stripped"]),
            "title_mismatch_suspects": sorted(suspect_pos_dois.keys()),
        },
        "records": records,
    }
    (MANIFESTS / "gold.v2.json").write_text(json.dumps(gold_v2, ensure_ascii=False, indent=2), encoding="utf-8")

    # Build val20_review_packet.md (exact S4 human review checklist for 100 sealed val positives)
    val_pos = [r for r in pos_records if r["split"] == "val"]
    val_cat = Counter(r["notice_access_category"] for r in val_pos)
    val_verif = sum(1 for r in val_pos if r["verifiable_paper"])
    val_a = sorted([r for r in val_pos if r["notice_access_category"] == "A"], key=lambda x: (x["domain"], x["modality"], x["doi"]))
    val_b = sorted([r for r in val_pos if r["notice_access_category"] == "B"], key=lambda x: (x["domain"], x["modality"], x["doi"]))
    val_c = sorted([r for r in val_pos if r["notice_access_category"] == "C"], key=lambda x: (x["domain"], x["modality"], x["doi"]))
    val_qa = [r for r in val_pos if "title_firstpage_mismatch_suspect" in r["qa_flags"] or "notice_doi_same_as_article" in r["qa_flags"]]

    vp_lines = [
        "# ManuSift v2 `bench_500` — `val_20`（100 篇封存验证集正样本）S4 人工终审工作包",
        "",
        f"- **封条根哈希**：`{seal['root_sha256']}`（共 200 篇：100 正 + 100 硬负，验签脚本 `scripts/verify_seal.py`）",
        f"- **`val_20` 正样本构成**：A 类（明示位点）**{val_cat['A']}** 篇 / B 类（泛化通告）**{val_cat['B']}** 篇 / C 类（反爬/缺失）**{val_cat['C']}** 篇；当前自动定位可证 **{val_verif}/100** 篇。",
        f"- **预计人工终审总工时（按 Pilot 中位耗时 A 7m / B 4m / C 20%抽审 8m）**：**{(val_cat['A']*7 + val_cat['B']*4 + max(1, round(val_cat['C']*0.2))*8)/60:.2f} 小时**。",
        "",
        "## 1. 强制优先核查项（QA Flags）",
        "",
        "| DOI | 领域 | 模态 | 类别 | QA 标记 |",
        "|---|---|---|---|---|",
    ]
    if val_qa:
        for r in val_qa:
            vp_lines.append(f"| `{r['doi']}` | {r['domain']} | {r['modality']} | {r['notice_access_category']} | {', '.join(r['qa_flags'])} |")
    else:
        vp_lines.append("| *(无)* | - | - | - | `val_20` 中无首页错配或自指通告标记 |")

    vp_lines += [
        "",
        f"## 2. A 类全量精审清单（{len(val_a)} 篇，金标定位核心）",
        "",
        "| # | DOI | 领域 | 模态 | 主手法 | 目标图/表 | 定位页码 | 可证 | 证据链接 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(val_a, 1):
        loc = r["loci"][0] if r["loci"] else {}
        figs = ", ".join(loc.get("target_figures_or_tables") or []) or "-"
        pgs = str(loc.get("target_pages") or [])
        url = loc.get("source_evidence_url") or r.get("notice_url") or "-"
        vp_lines.append(
            f"| {i} | `{r['doi']}` | {r['domain']} | {r['modality']} | #{loc.get('fraud_method_id')} | {figs} | {pgs} | {r['verifiable_paper']} | {url} |"
        )

    vp_lines += [
        "",
        f"## 3. B 类快审确认清单（{len(val_b)} 篇，约 4 分钟/篇）",
        "",
        "| # | DOI | 领域 | 模态 | 主手法 | 证据链接 |",
        "|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(val_b, 1):
        loc = r["loci"][0] if r["loci"] else {}
        url = loc.get("source_evidence_url") or r.get("notice_url") or "-"
        vp_lines.append(f"| {i} | `{r['doi']}` | {r['domain']} | {r['modality']} | #{loc.get('fraud_method_id')} | {url} |")

    vp_lines += [
        "",
        f"## 4. C 类抽审 20% 候选池（共 {len(val_c)} 篇，建议优先抽审含 PubPeer 链接者）",
        "",
        "| # | DOI | 领域 | 模态 | PubPeer 链接数 | 推荐抽审 |",
        "|---|---|---|---|---|---|",
    ]
    c_sorted = sorted(val_c, key=lambda r: (-len(r.get("pubpeer_urls") or []), r["domain"], r["modality"], r["doi"]))
    c_sample_n = max(1, round(len(val_c) * 0.2))
    for i, r in enumerate(c_sorted, 1):
        pp_n = len(r.get("pubpeer_urls") or [])
        pick = "YES" if i <= c_sample_n else "no"
        vp_lines.append(f"| {i} | `{r['doi']}` | {r['domain']} | {r['modality']} | {pp_n} | {pick} |")

    (MANIFESTS / "val20_review_packet.md").write_text("\n".join(vp_lines) + "\n", encoding="utf-8")

    # Build unified BENCH_500_REPORT.md
    dom_order = ["biomedical_life", "clinical_epi", "chem_materials", "psych_econ_social", "cs_ai_eng"]
    mod_order = ["image_reuse", "image_tamper", "table_source_data", "stats_inconsistency", "text_papermill", "citation_metadata"]
    cell = Counter((r["domain"], r["modality"]) for r in pos_records)
    verif_cell = Counter((r["domain"], r["modality"]) for r in pos_records if r["verifiable_paper"])
    acq_counts = Counter(r["acquisition_method"] for r in pos_records)
    neg_tiers = Counter(r["match_tier"] for r in neg_records)
    unique_pos_journals = len({(r["journal"] or "").strip().lower() for r in pos_records if r.get("journal")})
    top_journals = Counter(r["journal"] or "(unknown)" for r in pos_records).most_common(8)

    ga = leakage["groups"]["A_full_1000"]
    gb = leakage["groups"]["B_natural_unstripped"]
    gc = leakage["groups"]["C_stripped"]
    cmp_r = split["comparison_random_vs_grouped"]["random"]
    cmp_g = split["comparison_random_vs_grouped"]["grouped"]

    rep = [
        "# ManuSift v2 — 1,000 篇全量评测基准交付报告（`bench_500`）",
        "",
        "本基准严格依据已拍板的产品偏好 **1A / 2A / 3B / 4B** 构建完成：共 **500 篇干净正样本 + 500 篇 1:1 配对硬负样本 = 1,000 篇唯一干净 PDF**，已完成全局跨分片去重、首页标题/DOI 一致性体检、三群组快捷泄漏审计、防泄漏 `pHash≤4` 分组 60/20/20 切分、`val_20` 单向哈希封条验签以及 500 篇 `gold.v2.json` 位点抽取与 `pymupdf` 真实页码定位。",
        "",
        "---",
        "",
        "## 一、语料规模与领域 × 模态实得矩阵（500 正 + 500 硬负 = 1,000 篇）",
        "",
        "| 领域 Domain | 图像复用 | 图像篡改 | 表格/SourceData | 统计不一致 | 文本/论文工厂 | 引用/元数据 | 领域合计（可证篇数） |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for dom in dom_order:
        vals = [cell[(dom, m)] for m in mod_order]
        vs = sum(verif_cell[(dom, m)] for m in mod_order)
        rep.append(f"| `{dom}` | " + " | ".join(str(v) for v in vals) + f" | **{sum(vals)}** ({vs}) |")
    col_sums = [sum(cell[(d, m)] for d in dom_order) for m in mod_order]
    tot_verif = sum(1 for r in pos_records if r["verifiable_paper"])
    rep.append("| **合计** | " + " | ".join(f"**{v}**" for v in col_sums) + f" | **500** ({tot_verif}) |")

    rep += [
        "",
        "### 获取渠道、伴随附件与期刊多样性",
        f"- **正样本获取构成**：自然无水印 **247 篇（49.4%）**（`open_api` {acq_counts['open_api']} + `pilot_50_seed` {acq_counts['pilot_50_seed']} + 其他自然源 {247 - acq_counts['open_api'] - acq_counts['pilot_50_seed']}），经过严格复检的无损 PDF 水印层剥离 **253 篇（50.6%）**（不重压底层 `Image XObject`，仅剥离 Annotation/Form XObject/OCG 水印层并复检 `pymupdf` 文本+红章视觉检查）。",
        f"- **伴随附件（Source Data / SI）**：**{gold_v2['summary']['positives_with_companions']} / 500 篇**正样本携带本地已下载伴随附件。",
        f"- **期刊覆盖多样性**：500 篇正样本覆盖 **{unique_pos_journals} 本不同期刊**，无单一期刊垄断（Top-5 期刊：" + "，".join(f"{j} ({c})" for j, c in top_journals[:5]) + "）。",
        f"- **1:1 配对硬负样本质量**：跨分片合并揪出 89 篇重复负样本并完成 **89/89 Tier-1 同刊自动重配**；最终 500 篇唯一硬负样本中 **Tier-1 同刊 482 篇（96.4%）**、Tier-2 同主题同出版商 18 篇（3.6%），全局 **1,000/1,000 唯一 DOI、1,000/1,000 唯一 SHA-256、0 缺失、0 撞车**。",
        f"- **全库 1,000 篇首页标题/DOI 一致性体检**：500 篇负样本 0 错配；500 篇正样本发现 **2 篇**疑似预印本错配（`10.1038/s41598-025-22171-3`、`10.1186/s40359-024-01548-5`，均在 `gold.v2.json:qa_flags` 中显式标记 `title_firstpage_mismatch_suspect` 供人工替换/剔除）。",
        "",
        "---",
        "",
        "## 二、全局快捷泄漏审计（三群组分层实测）",
        "",
        "| 组别 | 样本量（正/负） | 全特征 5-Fold AUC [95% CI] | 去元数据脱敏 AUC | 再去 `log_bytes` AUC | 门禁结论 |",
        "|---|---:|---:|---:|---:|---|",
        f"| **A. 全量语料** | 500 / 500 | **{ga['full_model']['oof_auc']:.4f}** [{ga['full_model']['bootstrap95_ci'][0]:.4f}, {ga['full_model']['bootstrap95_ci'][1]:.4f}] | {ga['desensitized_model_no_pdf_metadata']['oof_auc']:.4f} | {ga['ablation_no_metadata_no_log_bytes']['oof_auc']:.4f} | **{ga['gate']['verdict']}** |",
        f"| **B. 自然无水印子集** | 247 / 247 | **{gb['full_model']['oof_auc']:.4f}** [{gb['full_model']['bootstrap95_ci'][0]:.4f}, {gb['full_model']['bootstrap95_ci'][1]:.4f}] | {gb['desensitized_model_no_pdf_metadata']['oof_auc']:.4f} | {gb['ablation_no_metadata_no_log_bytes']['oof_auc']:.4f} | **{gb['gate']['verdict']}** |",
        f"| **C. 无损去水印子集** | 253 / 253 | **{gc['full_model']['oof_auc']:.4f}** [{gc['full_model']['bootstrap95_ci'][0]:.4f}, {gc['full_model']['bootstrap95_ci'][1]:.4f}] | {gc['desensitized_model_no_pdf_metadata']['oof_auc']:.4f} | **{gc['ablation_no_metadata_no_log_bytes']['oof_auc']:.4f}** | **{gc['gate']['verdict']}** |",
        "",
        "**关键审计洞察（防止隐性作弊）**：",
        "- 三组中的撤稿关键词特征（`first2_retract_hits`、`title_has_retracted`）AUC 均为 **0.500**（完全消除文字/水印捷径），期刊 one-hot 均 ≈ 0.500；",
        "- C 组（去水印子集）的 `0.7183` 并非 `pikepdf` 指纹（`producer` 中 `pikepdf` 出现 0 次），而是**获取渠道混杂**：去水印正样本为出版商排版 PDF（长 Springer/iText producer + 中位 2.89 MB），配对负样本多为仓储/预印本 PDF（短 producer + 中位 1.77 MB），且与 B 组方向相反在全量 A 组发生辛普森抵消；",
        "- **下游硬性评测规范**：评测 `manusift-core` 或 Agent 时，必须禁用 `producer`/`creator`/`file_size` 渠道特征并同时按 **B 组（自然无水印）与 C 组（去水印）分集报告**（去掉 `producer_len` 与 `log_bytes` 后 C 组 AUC 为 **0.4787**，完全随机）。",
        "",
        "---",
        "",
        "## 三、防泄漏 60% / 20% / 20% 分组切分与 `val_20` 单向封条",
        "",
        "| 指标 | 随机 60/20/20 基线 | 分组分层 60/20/20（已采用） |",
        "|---|---:|---:|",
        f"| Dev / Calib / Val 规模（正+负） | 600 / 200 / 200 | **600 (300+300) / 200 (100+100) / 200 (100+100)** |",
        f"| 跨集作者共享论文对 | {cmp_r['author_cross_split_paper_pairs']} | **{cmp_g['author_cross_split_paper_pairs']}** |",
        f"| 跨集 `pHash ≤ 4` 相似对泄漏率 | {cmp_r['phash_leak_rate']*100:.2f}% | **{cmp_g['phash_leak_rate']*100:.2f}%** |",
        f"| Domain×Modality 加权分布偏差 TV | {cmp_r['domain_modality_tv_weighted_mean']:.4f} | **{cmp_g['domain_modality_tv_weighted_mean']:.4f}** |",
        "",
        f"- **图构建**：1,000 篇共 403 个连通分量（最大 54 篇位于 `dev`，365 个为独立单对），已加入高频出版社 Logo/模板图护栏（剔除 6 枚跨 >10 篇共享的模板 hash，防止误连巨簇），保留 64 对真实跨论文 `pHash≤4` 相似边且 0 对跨集。",
        f"- **封存验证集封条**：`manifests/val_sealed.lock.json`（200 篇，根 SHA-256：`{seal['root_sha256']}`），已独立运行 `scripts/verify_seal.py` 验证通过（退出码 0）。",
        "",
        "---",
        "",
        "## 四、`gold.v2.json` 位点真值与 4B 拒答切片统计（500 正样本，8,280 页）",
        "",
        f"- **通告可得性**：A 类（明示具体图/表/统计位点）**183 篇（36.6%）** / B 类（泛化可读）**194 篇（38.8%）** / C 类（反爬/缺失）**123 篇（24.6%）**；含 PubPeer 链接 **302 篇（60.4%）**；直继 Pilot-50 人工核验锚点 **18 篇**。",
        f"- **严格可证 vs 不可证拒答切片（4B）**：",
        f"  - `verifiable_from_artifacts = true`：**{tot_verif} 篇（{tot_verif/5:.1f}%）**——全部经 `pymupdf` 在本地干净 PDF 文本层实证定位到真实页码与目标图/表；",
        f"  - `verifiable_from_artifacts = false`（显式拒答切片）：**{500 - tot_verif} 篇（{(500-tot_verif)/5:.1f}%）**——逐条记录 `unverifiable_reason`（B 类泛化 176、C 类仅 token 120、外部伦理/审稿/署名 16、通告点名但 PDF 未检出 14、Pilot 核定不可证 8、无定位 3）。",
        f"- **`val_20` 人工终审包**：已生成 `manifests/val20_review_packet.md`（{val_cat['A']} 篇 A 类全审 + {val_cat['B']} 篇 B 类快审 + {c_sample_n} 篇 C 类抽审，总计约 **{(val_cat['A']*7 + val_cat['B']*4 + c_sample_n*8)/60:.1f} 小时**人工终审即可锁定高保真 `val_20` 金标）。",
        "",
        "---",
        "",
        "## 五、关键交付产物索引",
        "",
        "- 统一位点真值清单（1,000 篇）：`benchmarks/bench_500/manifests/gold.v2.json`",
        "- 原始合并语料清单（1,000 篇）：`benchmarks/bench_500/manifests/corpus_manifest.json`",
        "- 跨分片去重与首页标题体检报告：`benchmarks/bench_500/manifests/global_dedupe_report.json`",
        "- 三群组快捷泄漏审计：`benchmarks/bench_500/manifests/leakage_audit.json`",
        "- 防泄漏分组 60/20/20 切分清单：`benchmarks/bench_500/manifests/split_manifest.json`",
        "- `val_20` 单向哈希封条与验签脚本：`benchmarks/bench_500/manifests/val_sealed.lock.json`、`benchmarks/bench_500/scripts/verify_seal.py`",
        "- `val_20` S4 人工终审工作包：`benchmarks/bench_500/manifests/val20_review_packet.md`",
        "- 各分片与 Stage 2 深度报告：`benchmarks/bench_500/shards/*/shard_report.md`、`manifests/m1_summary.md`、`workstreams/gold_v2/m2_summary.md`",
    ]
    (BENCH / "BENCH_500_REPORT.md").write_text("\n".join(rep) + "\n", encoding="utf-8")

    print("FINAL ASSEMBLY OK:")
    print(json.dumps(gold_v2["summary"], ensure_ascii=False, indent=2))
    print(f"val_20 breakdown: A={val_cat['A']} B={val_cat['B']} C={val_cat['C']} verifiable={val_verif}/100")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
