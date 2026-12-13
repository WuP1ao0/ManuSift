"""Comprehensive baseline & post-calibration analyzer for manusift-core on bench_500 splits.

Computes:
  - Throughput, timeouts, and Top-10 slowest detectors (by mean/p95 duration_ms)
  - Paper-level high-risk FPR (overall, Group B natural, Group C stripped)
  - Recall @ fixed hard-negative FPR <= 5% and <= 1% with 95% Bootstrap CI
  - Legacy detector-name recall vs Locus-level recall (all & strictly verifiable loci)
  - Top-20 false-positive detectors AND exact (detector, raw.check) high-severity FP drivers

Usage:
  python -X utf8 07_analyze_core_eval.py --split dev --cache-dir benchmarks/bench_500/eval_cache/baseline_v0 --out-prefix benchmarks/bench_500/eval_reports/dev_baseline_v0
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(r"D:\ManuSift")
GOLD_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "gold.v2.json"

MODALITY_DETECTORS: dict[str, set[str]] = {
    "image_reuse": {"image_dup", "panel_dup", "panel_duplicate", "page_raster_dup", "image_sift_copymove", "cross_paper_image", "pdf_vector_curve_duplication"},
    "image_tamper": {"image_forensics", "image_sift_copymove", "image_noise_inconsistency", "ai_generated_figure", "pdf_occlusion_and_clipped_images", "panel_dup", "panel_duplicate", "image_dup"},
    "table_source_data": {"table_relationships", "table_benford", "table_duplicate_row", "table_near_duplicate_row", "table_cross_copy", "table_outlier", "table_round_bias", "table_file_metadata", "table_highlight_focus", "source_data_consistency", "xlsx_xml_formula_forensics", "figure_table_consistency", "supplementary", "data_availability_concern"},
    "stats_inconsistency": {"stat_grim", "stat_pvalue", "stat_pvalue_pileup", "stat_sprite", "stat_percent", "stat_corr_psd", "stat_clinical_integrity", "figure_grim", "figure_stat_text", "forest_plot", "chart_data_extract"},
    "text_papermill": {"text_patterns", "text_tortured_phrases", "paper_mill_authorship", "paper_mill_template", "bio_misidentified_cell_lines", "bio_nucleotide_reagent_screen", "pdf_hidden_prompt_injection"},
    "citation_metadata": {"metadata", "pdf_metadata", "author_emails", "compliance", "data_availability_concern", "ref_duplicate", "ref_format_anomaly", "citation_network", "cited_retraction", "supplementary", "paper_mill_authorship"},
}

PAGE_RE = re.compile(r"\bp(?:age)?\.?\s*(\d+)\b", re.I)


def extract_finding_pages(f: dict) -> set[int]:
    pages: set[int] = set()
    raw = f.get("raw") or {}
    norm = f.get("normalized") or {}
    ev = norm.get("evidence") if isinstance(norm, dict) else {}
    for src in (raw, ev if isinstance(ev, dict) else {}):
        for k in ("page", "page_a", "page_b", "page_1", "page_2"):
            v = src.get(k)
            if isinstance(v, int) and v >= 0:
                # core uses 0-indexed or 1-indexed depending on detector; accept both v and v+1 tolerance
                pages.add(v)
                pages.add(v + 1)
    for m in PAGE_RE.findall(str(f.get("location") or "")):
        p = int(m)
        pages.add(p)
        pages.add(p + 1)
    return pages


def continuous_risk_score(data: dict) -> float:
    """Continuous risk score avoiding saturation so fixed-FPR operating points are measurable."""
    cal = data.get("calibrated_findings") or []
    h = sum(1 for f in cal if f.get("severity") == "high")
    m = sum(1 for f in cal if f.get("severity") == "medium")
    l = sum(1 for f in cal if f.get("severity") == "low")
    return float(10.0 * h + 1.0 * m + 0.1 * l)


def roc_auc_mw(y_true: np.ndarray, y_score: np.ndarray) -> float:
    pos = y_score[y_true == 1]
    neg = y_score[y_true == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    gt = (pos[:, None] > neg[None, :]).sum()
    eq = (pos[:, None] == neg[None, :]).sum()
    return float((gt + 0.5 * eq) / (len(pos) * len(neg)))


def operating_point(pos_scores: np.ndarray, neg_scores: np.ndarray, max_fpr: float) -> dict:
    if len(pos_scores) == 0 or len(neg_scores) == 0:
        return {"threshold": None, "fpr": None, "recall": 0.0, "recall_ci95": [0.0, 0.0]}
    uniq = sorted(set(float(x) for x in np.concatenate([pos_scores, neg_scores])), reverse=True)
    # Also include +inf so fpr=0 is always attainable
    thresholds = [uniq[0] + 1.0] + uniq
    best_rec = 0.0
    best_th = None
    best_fpr = 0.0
    for th in thresholds:
        fpr = float((neg_scores >= th).mean())
        if fpr <= max_fpr:
            rec = float((pos_scores >= th).mean())
            if rec > best_rec or (rec == best_rec and best_th is None):
                best_rec = rec
                best_th = th
                best_fpr = fpr
    # Bootstrap 95% CI on recall at best_th
    rng = np.random.default_rng(42)
    ci = [0.0, 0.0]
    if best_th is not None:
        boots = []
        n_p = len(pos_scores)
        for _ in range(1000):
            idx = rng.integers(0, n_p, size=n_p)
            boots.append(float((pos_scores[idx] >= best_th).mean()))
        ci = [round(float(np.percentile(boots, 2.5)), 4), round(float(np.percentile(boots, 97.5)), 4)]
    return {
        "threshold": best_th,
        "fpr": round(best_fpr, 4),
        "recall": round(best_rec, 4),
        "recall_ci95": ci,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "calib"], default="dev")
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--out-prefix", required=True)
    args = ap.parse_args()

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    recs = [r for r in gold["records"] if r["split"] == args.split]
    cache_dir = Path(args.cache_dir)
    if not cache_dir.is_absolute():
        cache_dir = ROOT / cache_dir

    statuses = Counter()
    ok_pos: list[tuple[dict, dict]] = []
    ok_neg: list[tuple[dict, dict]] = []
    durations: list[float] = []
    det_durs: dict[str, list[float]] = defaultdict(list)

    for rec in recs:
        cp = cache_dir / f"{rec['pdf_sha256']}.json"
        if not cp.exists():
            statuses["missing"] += 1
            continue
        data = json.loads(cp.read_text(encoding="utf-8"))
        st = data.get("status", "unknown")
        statuses[f"{rec['label']}_{st}"] += 1
        if st != "ok":
            continue
        durations.append(float(data.get("duration_s") or 0.0))
        for step in data.get("steps") or []:
            if step.get("status") == "done":
                det_durs[step["detector"]].append(float(step.get("duration_ms") or 0.0))
        if rec["label"] == "positive":
            ok_pos.append((rec, data))
        else:
            ok_neg.append((rec, data))

    def summarize_group(pos_pairs: list[tuple[dict, dict]], neg_pairs: list[tuple[dict, dict]]) -> dict:
        def grp_stats(pairs):
            n = len(pairs)
            if n == 0:
                return {"n": 0}
            hi_any = sum(1 for _, d in pairs if any(f["severity"] == "high" for f in d["calibrated_findings"]))
            med_any = sum(1 for _, d in pairs if any(f["severity"] in ("high", "medium") for f in d["calibrated_findings"]))
            hi_mean = float(np.mean([sum(1 for f in d["calibrated_findings"] if f["severity"] == "high") for _, d in pairs]))
            med_mean = float(np.mean([sum(1 for f in d["calibrated_findings"] if f["severity"] == "medium") for _, d in pairs]))
            tot_mean = float(np.mean([len(d["calibrated_findings"]) for _, d in pairs]))
            verdicts = Counter(d.get("verdict") for _, d in pairs)
            return {
                "n": n,
                "high_any_rate": round(hi_any / n, 4),
                "high_any_count": hi_any,
                "medium_plus_any_rate": round(med_any / n, 4),
                "mean_high_per_paper": round(hi_mean, 3),
                "mean_medium_per_paper": round(med_mean, 3),
                "mean_total_findings": round(tot_mean, 2),
                "verdicts": dict(verdicts),
            }

        ps = np.array([continuous_risk_score(d) for _, d in pos_pairs], dtype=float)
        ns = np.array([continuous_risk_score(d) for _, d in neg_pairs], dtype=float)
        y = np.concatenate([np.ones(len(ps)), np.zeros(len(ns))]) if len(ps) and len(ns) else np.array([])
        s = np.concatenate([ps, ns]) if len(ps) and len(ns) else np.array([])
        return {
            "positives": grp_stats(pos_pairs),
            "negatives": grp_stats(neg_pairs),
            "continuous_score_auc": round(roc_auc_mw(y, s), 4) if len(y) else None,
            "op_fpr_le_005": operating_point(ps, ns, 0.05),
            "op_fpr_le_001": operating_point(ps, ns, 0.01),
            "high_count_op_fpr_le_005": operating_point(
                np.array([sum(1 for f in d["calibrated_findings"] if f["severity"] == "high") for _, d in pos_pairs], dtype=float),
                np.array([sum(1 for f in d["calibrated_findings"] if f["severity"] == "high") for _, d in neg_pairs], dtype=float),
                0.05,
            ),
            "high_count_op_fpr_le_001": operating_point(
                np.array([sum(1 for f in d["calibrated_findings"] if f["severity"] == "high") for _, d in pos_pairs], dtype=float),
                np.array([sum(1 for f in d["calibrated_findings"] if f["severity"] == "high") for _, d in neg_pairs], dtype=float),
                0.01,
            ),
        }

    # Split into overall, Group B (natural), Group C (stripped)
    stripped_pos_dois = {r["doi"] for r, _ in ok_pos if r.get("watermark_stripped")}
    pos_b = [(r, d) for r, d in ok_pos if not r.get("watermark_stripped")]
    pos_c = [(r, d) for r, d in ok_pos if r.get("watermark_stripped")]
    neg_b = [(r, d) for r, d in ok_neg if r.get("paired_doi") not in stripped_pos_dois]
    neg_c = [(r, d) for r, d in ok_neg if r.get("paired_doi") in stripped_pos_dois]

    # Detector & (detector, check) FP spectrum
    det_pos_any: Counter = Counter()
    det_neg_any: Counter = Counter()
    det_pos_hi: Counter = Counter()
    det_neg_hi: Counter = Counter()
    det_neg_hi_total: Counter = Counter()
    det_pos_hi_total: Counter = Counter()
    chk_pos_hi: Counter = Counter()
    chk_neg_hi: Counter = Counter()
    chk_pos_med: Counter = Counter()
    chk_neg_med: Counter = Counter()

    for _, d in ok_pos:
        seen_any, seen_hi, seen_chk_hi, seen_chk_med = set(), set(), set(), set()
        for f in d["calibrated_findings"]:
            det = f["detector"]
            sev = f["severity"]
            chk = str((f.get("raw") or {}).get("check") or (f.get("raw") or {}).get("kind") or "(none)")
            seen_any.add(det)
            if sev == "high":
                seen_hi.add(det)
                det_pos_hi_total[det] += 1
                seen_chk_hi.add((det, chk))
            elif sev == "medium":
                seen_chk_med.add((det, chk))
        for k in seen_any: det_pos_any[k] += 1
        for k in seen_hi: det_pos_hi[k] += 1
        for k in seen_chk_hi: chk_pos_hi[k] += 1
        for k in seen_chk_med: chk_pos_med[k] += 1

    for _, d in ok_neg:
        seen_any, seen_hi, seen_chk_hi, seen_chk_med = set(), set(), set(), set()
        for f in d["calibrated_findings"]:
            det = f["detector"]
            sev = f["severity"]
            chk = str((f.get("raw") or {}).get("check") or (f.get("raw") or {}).get("kind") or "(none)")
            seen_any.add(det)
            if sev == "high":
                seen_hi.add(det)
                det_neg_hi_total[det] += 1
                seen_chk_hi.add((det, chk))
            elif sev == "medium":
                seen_chk_med.add((det, chk))
        for k in seen_any: det_neg_any[k] += 1
        for k in seen_hi: det_neg_hi[k] += 1
        for k in seen_chk_hi: chk_neg_hi[k] += 1
        for k in seen_chk_med: chk_neg_med[k] += 1

    n_p = max(1, len(ok_pos))
    n_n = max(1, len(ok_neg))
    all_dets = sorted(set(det_pos_any) | set(det_neg_any))
    det_rows = []
    for det in all_dets:
        nr = det_neg_any[det] / n_n
        pr = det_pos_any[det] / n_p
        nh = det_neg_hi[det] / n_n
        ph = det_pos_hi[det] / n_p
        det_rows.append({
            "detector": det,
            "neg_high_rate": round(nh, 4),
            "neg_high_papers": det_neg_hi[det],
            "neg_high_findings": det_neg_hi_total[det],
            "pos_high_rate": round(ph, 4),
            "pos_high_papers": det_pos_hi[det],
            "high_lift_pos_minus_neg": round(ph - nh, 4),
            "neg_any_rate": round(nr, 4),
            "pos_any_rate": round(pr, 4),
            "any_disc": round(pr - nr, 4),
        })
    det_rows_by_high_fp = sorted(det_rows, key=lambda x: (-x["neg_high_rate"], -x["neg_any_rate"], x["any_disc"]))

    all_chks = sorted(set(chk_pos_hi) | set(chk_neg_hi))
    chk_rows = []
    for det, chk in all_chks:
        nh = chk_neg_hi[(det, chk)] / n_n
        ph = chk_pos_hi[(det, chk)] / n_p
        chk_rows.append({
            "detector": det,
            "check": chk,
            "neg_high_papers": chk_neg_hi[(det, chk)],
            "neg_high_rate": round(nh, 4),
            "pos_high_papers": chk_pos_hi[(det, chk)],
            "pos_high_rate": round(ph, 4),
            "lift": round(ph - nh, 4),
        })
    chk_rows.sort(key=lambda x: (-x["neg_high_papers"], x["lift"]))

    # Legacy vs Locus-level recall (all & verifiable)
    old_hits = new_hits = verif_total = verif_old_hits = verif_new_hits = wrong_locus = 0
    by_mod = defaultdict(lambda: {"loci": 0, "verif": 0, "old": 0, "new": 0, "verif_old": 0, "verif_new": 0})
    for rec, d in ok_pos:
        findings = d["calibrated_findings"]
        for loc in rec.get("loci") or []:
            mod = loc.get("modality") or rec["modality"]
            allowed_dets = MODALITY_DETECTORS.get(mod, set())
            tpages = set(loc.get("target_pages") or [])
            verif = bool(loc.get("verifiable_from_artifacts"))
            matched_det_findings = [f for f in findings if f["detector"] in allowed_dets]
            old_hit = len(matched_det_findings) > 0
            if verif and tpages:
                new_hit = any(bool(extract_finding_pages(f) & tpages) for f in matched_det_findings)
            else:
                new_hit = old_hit
            by_mod[mod]["loci"] += 1
            if old_hit:
                old_hits += 1
                by_mod[mod]["old"] += 1
            if new_hit:
                new_hits += 1
                by_mod[mod]["new"] += 1
            if verif:
                verif_total += 1
                by_mod[mod]["verif"] += 1
                if old_hit:
                    verif_old_hits += 1
                    by_mod[mod]["verif_old"] += 1
                    if not new_hit:
                        wrong_locus += 1
                if new_hit:
                    verif_new_hits += 1
                    by_mod[mod]["verif_new"] += 1

    total_loci = sum(v["loci"] for v in by_mod.values())
    slowest = sorted(
        [
            {"detector": k, "runs": len(v), "mean_ms": round(float(np.mean(v)), 1), "p95_ms": round(float(np.percentile(v, 95)), 1), "max_ms": round(float(np.max(v)), 1)}
            for k, v in det_durs.items()
        ],
        key=lambda x: -x["mean_ms"],
    )[:15]

    report = {
        "split": args.split,
        "cache_dir": str(cache_dir),
        "statuses": dict(statuses),
        "ok_counts": {"positives": len(ok_pos), "negatives": len(ok_neg), "total": len(ok_pos) + len(ok_neg)},
        "duration_s": {
            "median": round(float(np.median(durations)), 2) if durations else None,
            "mean": round(float(np.mean(durations)), 2) if durations else None,
            "p90": round(float(np.percentile(durations, 90)), 2) if durations else None,
        },
        "groups": {
            "A_all": summarize_group(ok_pos, ok_neg),
            "B_natural": summarize_group(pos_b, neg_b),
            "C_stripped": summarize_group(pos_c, neg_c),
        },
        "locus_scoring": {
            "total_loci": total_loci,
            "verifiable_loci": verif_total,
            "old_detector_recall_all": round(old_hits / max(1, total_loci), 4),
            "new_locus_recall_all": round(new_hits / max(1, total_loci), 4),
            "old_detector_recall_verifiable": round(verif_old_hits / max(1, verif_total), 4),
            "new_locus_recall_verifiable": round(verif_new_hits / max(1, verif_total), 4),
            "right_detector_wrong_locus_verifiable": wrong_locus,
            "wrong_locus_inflation_rate": round(wrong_locus / max(1, verif_old_hits), 4),
            "by_modality": dict(by_mod),
        },
        "top_fp_detectors": det_rows_by_high_fp[:25],
        "top_high_fp_subchecks": chk_rows[:30],
        "slowest_detectors": slowest,
    }

    out_prefix = Path(args.out_prefix)
    if not out_prefix.is_absolute():
        out_prefix = ROOT / out_prefix
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_out = out_prefix.with_suffix(".json")
    md_out = out_prefix.with_suffix(".md")
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact Markdown summary
    ga = report["groups"]["A_all"]
    gb = report["groups"]["B_natural"]
    gc = report["groups"]["C_stripped"]
    ls = report["locus_scoring"]
    lines = [
        f"# manusift-core `{args.split}` 评测报告（`{out_prefix.name}`）",
        "",
        f"- **完成状态**：`{dict(statuses)}`（正 `{len(ok_pos)}` / 负 `{len(ok_neg)}`；中位耗时 **{report['duration_s']['median']}s**，p90 **{report['duration_s']['p90']}s**）",
        "",
        "## 1. 分组高危误报率（FPR）与固定 FPR 召回率",
        "",
        "| 组别 | 正/负篇数 | 负高危 FPR | 正高危触发 | 负均值高危 | 正均值高危 | 连续分 AUC | Recall@FPR≤5% [95% CI] | Recall@FPR≤1% [95% CI] |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, g in (("A. 全量", ga), ("B. 自然无水印", gb), ("C. 无损去水印", gc)):
        p, n = g["positives"], g["negatives"]
        if not p.get("n") or not n.get("n"):
            continue
        o5, o1 = g["op_fpr_le_005"], g["op_fpr_le_001"]
        lines.append(
            f"| {name} | {p['n']}/{n['n']} | **{n['high_any_rate']*100:.1f}%** ({n['high_any_count']}) | "
            f"{p['high_any_rate']*100:.1f}% ({p['high_any_count']}) | {n['mean_high_per_paper']:.2f} | {p['mean_high_per_paper']:.2f} | "
            f"{g['continuous_score_auc']:.4f} | {o5['recall']*100:.1f}% {o5['recall_ci95']} | {o1['recall']*100:.1f}% {o1['recall_ci95']} |"
        )

    lines += [
        "",
        "## 2. 旧检测器名 vs 位点级召回对比",
        f"- 全部位点（n={ls['total_loci']}）：旧检测器名 **{ls['old_detector_recall_all']:.4f}** vs 新位点级 **{ls['new_locus_recall_all']:.4f}**",
        f"- 严格可证位点（n={ls['verifiable_loci']}）：旧检测器名 **{ls['old_detector_recall_verifiable']:.4f}** vs 新位点级 **{ls['new_locus_recall_verifiable']:.4f}**（打对检测器打错页虚高率 **{ls['wrong_locus_inflation_rate']*100:.1f}%**，{ls['right_detector_wrong_locus_verifiable']} 条）",
        "",
        "## 3. Top-15 高危误报检测器（按硬负高危 FPR 降序）",
        "",
        "| 检测器 | 硬负高危 FPR | 正样本高危率 | 高危区分度 | 硬负总触发率 | 正样本总触发率 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in det_rows_by_high_fp[:15]:
        lines.append(
            f"| `{r['detector']}` | **{r['neg_high_rate']*100:.1f}%** ({r['neg_high_papers']}) | "
            f"{r['pos_high_rate']*100:.1f}% ({r['pos_high_papers']}) | {r['high_lift_pos_minus_neg']:+.3f} | "
            f"{r['neg_any_rate']*100:.1f}% | {r['pos_any_rate']*100:.1f}% |"
        )

    lines += [
        "",
        "## 4. Top-20 高危误报子检查 `(detector, raw.check)`",
        "",
        "| 检测器 | check 子项 | 硬负高危篇数 (FPR) | 正样本高危篇数 | Lift |",
        "|---|---|---:|---:|---:|",
    ]
    for r in chk_rows[:20]:
        lines.append(
            f"| `{r['detector']}` | `{r['check']}` | **{r['neg_high_papers']}** ({r['neg_high_rate']*100:.1f}%) | "
            f"{r['pos_high_papers']} ({r['pos_high_rate']*100:.1f}%) | {r['lift']:+.3f} |"
        )

    lines += [
        "",
        "## 5. Top-10 最慢检测器（平均耗时 ms）",
        "",
        "| 检测器 | 运行次数 | 均值 ms | p95 ms | 最大 ms |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in slowest[:10]:
        lines.append(f"| `{r['detector']}` | {r['runs']} | {r['mean_ms']} | {r['p95_ms']} | {r['max_ms']} |")

    md_out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"REPORT WRITTEN: {json_out} & {md_out}")
    print(f"A_all: neg_high_FPR={ga['negatives'].get('high_any_rate')} pos_high={ga['positives'].get('high_any_rate')} AUC={ga.get('continuous_score_auc')} R@5%={ga['op_fpr_le_005']['recall']} R@1%={ga['op_fpr_le_001']['recall']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
