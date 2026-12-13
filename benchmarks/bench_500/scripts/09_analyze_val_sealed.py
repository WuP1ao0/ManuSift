"""One-time final audit analyzer for the sealed val_20 split of bench_500.

Strictly READ-ONLY against manifests, PDFs, and caches. Mirrors 07_analyze_core_eval.py
metric definitions verbatim and adds:
  - Exact Clopper-Pearson 95% CIs (two-sided & one-sided upper) for hard-negative FPR
  - Bootstrap 95% CIs (2,000 resamples) for ROC-AUC and Recall@FPR<=5% / <=1%
  - Zero-leakage frozen-threshold transfer from dev_final_v3 -> val_20
  - Pure-PDF vs Companion-Excel high-risk hit disaggregation (exact DOI + detector + check)
  - Domain x Modality & Verifiable vs Refusal slice breakdown
  - Latency percentile & outlier autopsy (mean/med/p90/p95/p99/max + top-5 slowest PDFs)
  - Full 1,000-paper corpus rollup across dev_final_v3 + calib_final_v3 + val_final_v3
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(r"D:\ManuSift")
GOLD_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "gold.v2.json"
SEAL_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "val_sealed.lock.json"

MODALITY_DETECTORS: dict[str, set[str]] = {
    "image_reuse": {"image_dup", "panel_dup", "panel_duplicate", "page_raster_dup", "image_sift_copymove", "cross_paper_image", "pdf_vector_curve_duplication"},
    "image_tamper": {"image_forensics", "image_sift_copymove", "image_noise_inconsistency", "ai_generated_figure", "pdf_occlusion_and_clipped_images", "panel_dup", "panel_duplicate", "image_dup"},
    "table_source_data": {"table_relationships", "table_benford", "table_duplicate_row", "table_near_duplicate_row", "table_cross_copy", "table_outlier", "table_round_bias", "table_file_metadata", "table_highlight_focus", "source_data_consistency", "xlsx_xml_formula_forensics", "figure_table_consistency", "supplementary", "data_availability_concern"},
    "stats_inconsistency": {"stat_grim", "stat_pvalue", "stat_pvalue_pileup", "stat_sprite", "stat_percent", "stat_corr_psd", "stat_clinical_integrity", "figure_grim", "figure_stat_text", "forest_plot", "chart_data_extract"},
    "text_papermill": {"text_patterns", "text_tortured_phrases", "paper_mill_authorship", "paper_mill_template", "bio_misidentified_cell_lines", "bio_nucleotide_reagent_screen", "pdf_hidden_prompt_injection"},
    "citation_metadata": {"metadata", "pdf_metadata", "author_emails", "compliance", "data_availability_concern", "ref_duplicate", "ref_format_anomaly", "citation_network", "cited_retraction", "supplementary", "paper_mill_authorship"},
}

COMPANION_ONLY_DETECTORS = {
    "xlsx_xml_formula_forensics",
    "source_data_consistency",
    "table_highlight_focus",
    "table_file_metadata",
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
                pages.add(v)
                pages.add(v + 1)
    for m in PAGE_RE.findall(str(f.get("location") or "")):
        p = int(m)
        pages.add(p)
        pages.add(p + 1)
    return pages


def continuous_risk_score(data: dict) -> float:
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


def bootstrap_auc_ci(pos_scores: np.ndarray, neg_scores: np.ndarray, n_boot: int = 2000) -> list[float]:
    if len(pos_scores) == 0 or len(neg_scores) == 0:
        return [0.0, 0.0]
    rng = np.random.default_rng(42)
    n_p, n_n = len(pos_scores), len(neg_scores)
    aucs = np.empty(n_boot, dtype=float)
    for i in range(n_boot):
        ps = pos_scores[rng.integers(0, n_p, size=n_p)]
        ns = neg_scores[rng.integers(0, n_n, size=n_n)]
        gt = (ps[:, None] > ns[None, :]).sum()
        eq = (ps[:, None] == ns[None, :]).sum()
        aucs[i] = (gt + 0.5 * eq) / (n_p * n_n)
    return [round(float(np.percentile(aucs, 2.5)), 4), round(float(np.percentile(aucs, 97.5)), 4)]


def clopper_pearson_ci(k: int, n: int, alpha: float = 0.05) -> dict[str, float]:
    """Exact Clopper-Pearson binomial CI using Beta quantiles via scipy or exact bisection."""
    if n <= 0:
        return {"rate": 0.0, "ci95_low": 0.0, "ci95_high": 1.0, "one_sided_95_upper": 1.0}
    rate = k / n
    if k == 0:
        lo = 0.0
        hi_two = 1.0 - (alpha / 2.0) ** (1.0 / n)
        hi_one = 1.0 - alpha ** (1.0 / n)
        return {
            "rate": round(rate, 6),
            "ci95_low": round(lo, 6),
            "ci95_high": round(hi_two, 6),
            "one_sided_95_upper": round(hi_one, 6),
        }
    if k == n:
        lo = (alpha / 2.0) ** (1.0 / n)
        return {
            "rate": round(rate, 6),
            "ci95_low": round(lo, 6),
            "ci95_high": 1.0,
            "one_sided_95_upper": 1.0,
        }

    # Exact binomial tail probabilities via log-gamma (stdlib only)
    def binom_cdf(x_k: int, p: float) -> float:
        s = 0.0
        log_p = math.log(p)
        log_q = math.log(1.0 - p)
        lg_n = math.lgamma(n + 1)
        for j in range(x_k + 1):
            lp = lg_n - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * log_p + (n - j) * log_q
            s += math.exp(lp)
        return s

    def binom_sf(x_k: int, p: float) -> float:
        # P(X >= x_k)
        s = 0.0
        log_p = math.log(p)
        log_q = math.log(1.0 - p)
        lg_n = math.lgamma(n + 1)
        for j in range(x_k, n + 1):
            lp = lg_n - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * log_p + (n - j) * log_q
            s += math.exp(lp)
        return s

    def solve_lo(target: float) -> float:
        lo_p, hi_p = 1e-12, rate
        for _ in range(80):
            mid = 0.5 * (lo_p + hi_p)
            if binom_sf(k, mid) < target:
                lo_p = mid
            else:
                hi_p = mid
        return 0.5 * (lo_p + hi_p)

    def solve_hi(target: float) -> float:
        lo_p, hi_p = rate, 1.0 - 1e-12
        for _ in range(80):
            mid = 0.5 * (lo_p + hi_p)
            if binom_cdf(k, mid) > target:
                lo_p = mid
            else:
                hi_p = mid
        return 0.5 * (lo_p + hi_p)

    return {
        "rate": round(rate, 6),
        "ci95_low": round(solve_lo(alpha / 2.0), 6),
        "ci95_high": round(solve_hi(alpha / 2.0), 6),
        "one_sided_95_upper": round(solve_hi(alpha), 6),
    }


def operating_point(pos_scores: np.ndarray, neg_scores: np.ndarray, max_fpr: float) -> dict:
    if len(pos_scores) == 0 or len(neg_scores) == 0:
        return {"threshold": None, "fpr": None, "recall": 0.0, "recall_ci95": [0.0, 0.0]}
    uniq = sorted(set(float(x) for x in np.concatenate([pos_scores, neg_scores])), reverse=True)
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
    rng = np.random.default_rng(42)
    ci = [0.0, 0.0]
    if best_th is not None:
        boots = []
        n_p = len(pos_scores)
        for _ in range(2000):
            idx = rng.integers(0, n_p, size=n_p)
            boots.append(float((pos_scores[idx] >= best_th).mean()))
        ci = [round(float(np.percentile(boots, 2.5)), 4), round(float(np.percentile(boots, 97.5)), 4)]
    return {
        "threshold": best_th,
        "fpr": round(best_fpr, 4),
        "recall": round(best_rec, 4),
        "recall_ci95": ci,
    }


def eval_frozen_threshold(pos_scores: np.ndarray, neg_scores: np.ndarray, threshold: float) -> dict:
    rng = np.random.default_rng(42)
    fpr = float((neg_scores >= threshold).mean())
    rec = float((pos_scores >= threshold).mean())
    rec_boots = [float((pos_scores[rng.integers(0, len(pos_scores), size=len(pos_scores))] >= threshold).mean()) for _ in range(2000)]
    fpr_boots = [float((neg_scores[rng.integers(0, len(neg_scores), size=len(neg_scores))] >= threshold).mean()) for _ in range(2000)]
    return {
        "threshold": threshold,
        "val_fpr": round(fpr, 4),
        "val_fpr_count": int((neg_scores >= threshold).sum()),
        "val_fpr_ci95": [round(float(np.percentile(fpr_boots, 2.5)), 4), round(float(np.percentile(fpr_boots, 97.5)), 4)],
        "val_recall": round(rec, 4),
        "val_recall_count": int((pos_scores >= threshold).sum()),
        "val_recall_ci95": [round(float(np.percentile(rec_boots, 2.5)), 4), round(float(np.percentile(rec_boots, 97.5)), 4)],
    }


def is_companion_finding(f: dict) -> bool:
    det = str(f.get("detector") or "")
    if det in COMPANION_ONLY_DETECTORS:
        return True
    raw = f.get("raw") or {}
    loc = str(f.get("location") or "")
    loc_l = loc.lower()
    src = str(raw.get("source") or raw.get("file") or raw.get("table_source") or "").lower()
    if any(ext in loc_l or ext in src for ext in (".xlsx", ".xls", ".csv", ".tsv", "companion")):
        return True
    if det in ("table_relationships", "table_benford"):
        if raw.get("origin") == "companion" or "sheet" in loc_l:
            return True
        # PDF-extracted tables always carry table IDs like "pdf{page}-t{idx}" (e.g. "Table pdf2-t0");
        # companion Excel/CSV sheets carry sheet/figure captions without "pdf\d+-t\d+".
        if not re.search(r"\bpdf\d+-t\d+\b", loc_l):
            return True
    return False


def core_tree_sha256() -> tuple[int, str]:
    files = sorted((ROOT / "packages" / "manusift-core" / "src").rglob("*.py"))
    h = hashlib.sha256()
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        h.update(f"{rel}:{hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode("utf-8"))
    return len(files), h.hexdigest()


def load_split_pairs(gold_records: list[dict], split: str, cache_dir: Path) -> tuple[Counter, list[tuple[dict, dict]], list[tuple[dict, dict]]]:
    recs = [r for r in gold_records if r["split"] == split]
    statuses: Counter = Counter()
    ok_pos: list[tuple[dict, dict]] = []
    ok_neg: list[tuple[dict, dict]] = []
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
        if rec["label"] == "positive":
            ok_pos.append((rec, data))
        else:
            ok_neg.append((rec, data))
    return statuses, ok_pos, ok_neg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", default="benchmarks/bench_500/eval_cache/val_final_v3")
    ap.add_argument("--dev-report", default="benchmarks/bench_500/eval_reports/dev_final_v3.json")
    ap.add_argument("--baseline-report", default="benchmarks/bench_500/eval_reports/dev_baseline_v0.json")
    ap.add_argument("--out-prefix", default="benchmarks/bench_500/eval_reports/val_final_v3")
    args = ap.parse_args()

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    seal = json.loads(SEAL_PATH.read_text(encoding="utf-8"))
    dev_rep = json.loads((ROOT / args.dev_report).read_text(encoding="utf-8"))
    base_rep = json.loads((ROOT / args.baseline_report).read_text(encoding="utf-8"))

    cache_dir = Path(args.cache_dir)
    if not cache_dir.is_absolute():
        cache_dir = ROOT / cache_dir

    statuses, ok_pos, ok_neg = load_split_pairs(gold["records"], "val", cache_dir)
    all_pairs = ok_pos + ok_neg

    # Latency & detector timings
    durs_ms = [float(d.get("duration_s") or 0.0) * 1000.0 for _, d in all_pairs]
    ings_ms = [float(d.get("ingest_s") or 0.0) * 1000.0 for _, d in all_pairs]
    scrs_ms = [float(d.get("screen_s") or 0.0) * 1000.0 for _, d in all_pairs]
    det_errors_total = sum(len(d.get("detector_errors") or {}) for _, d in all_pairs)

    det_durs: dict[str, list[float]] = defaultdict(list)
    for _, d in all_pairs:
        for step in d.get("steps") or []:
            if step.get("status") == "done":
                det_durs[step["detector"]].append(float(step.get("duration_ms") or 0.0))

    slowest_papers = []
    for rec, d in sorted(all_pairs, key=lambda x: -float(x[1].get("duration_s") or 0.0))[:8]:
        top_steps = sorted(
            [
                {"detector": s["detector"], "ms": round(float(s.get("duration_ms") or 0.0), 1)}
                for s in (d.get("steps") or [])
                if s.get("status") == "done"
            ],
            key=lambda x: -x["ms"],
        )[:4]
        slowest_papers.append({
            "doi": rec["doi"],
            "label": rec["label"],
            "domain": rec.get("domain"),
            "pages": d.get("page_count"),
            "images": d.get("image_count"),
            "tables": d.get("table_count"),
            "companions": d.get("companion_count"),
            "total_ms": round(float(d.get("duration_s") or 0.0) * 1000.0, 1),
            "ingest_ms": round(float(d.get("ingest_s") or 0.0) * 1000.0, 1),
            "screen_ms": round(float(d.get("screen_s") or 0.0) * 1000.0, 1),
            "top_steps": top_steps,
        })

    # Group summaries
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
                "high_any_cp95": clopper_pearson_ci(hi_any, n),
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
            "continuous_score_auc_ci95": bootstrap_auc_ci(ps, ns) if len(y) else None,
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

    stripped_pos_dois = {r["doi"] for r, _ in ok_pos if r.get("watermark_stripped")}
    pos_b = [(r, d) for r, d in ok_pos if not r.get("watermark_stripped")]
    pos_c = [(r, d) for r, d in ok_pos if r.get("watermark_stripped")]
    neg_b = [(r, d) for r, d in ok_neg if r.get("paired_doi") not in stripped_pos_dois]
    neg_c = [(r, d) for r, d in ok_neg if r.get("paired_doi") in stripped_pos_dois]

    # Frozen dev threshold transfer (strict out-of-sample)
    ps_all = np.array([continuous_risk_score(d) for _, d in ok_pos], dtype=float)
    ns_all = np.array([continuous_risk_score(d) for _, d in ok_neg], dtype=float)
    dev_th_005 = dev_rep["groups"]["A_all"]["op_fpr_le_005"]["threshold"]
    dev_th_001 = dev_rep["groups"]["A_all"]["op_fpr_le_001"]["threshold"]
    frozen_transfer = {
        "from_dev_fpr_le_005": eval_frozen_threshold(ps_all, ns_all, float(dev_th_005)),
        "from_dev_fpr_le_001": eval_frozen_threshold(ps_all, ns_all, float(dev_th_001)),
    }

    # Exact high-risk hit details (pos & neg, pure-PDF vs companion)
    def collect_high_hits(pairs: list[tuple[dict, dict]]) -> list[dict]:
        rows = []
        for rec, d in pairs:
            hfs = [f for f in d["calibrated_findings"] if f.get("severity") == "high"]
            if not hfs:
                continue
            pure_hfs = [f for f in hfs if not is_companion_finding(f)]
            comp_hfs = [f for f in hfs if is_companion_finding(f)]
            rows.append({
                "doi": rec["doi"],
                "label": rec["label"],
                "domain": rec.get("domain"),
                "modality": rec.get("modality"),
                "watermark_stripped": bool(rec.get("watermark_stripped")),
                "companion_count": d.get("companion_count", 0),
                "source_channel": "pure_pdf" if pure_hfs and not comp_hfs else ("both" if pure_hfs and comp_hfs else "companion_only"),
                "high_count": len(hfs),
                "findings": [
                    {
                        "detector": f["detector"],
                        "check": str((f.get("raw") or {}).get("check") or (f.get("raw") or {}).get("kind") or "(none)"),
                        "is_companion": is_companion_finding(f),
                        "title": f.get("title"),
                        "location": f.get("location"),
                        "evidence": str(f.get("evidence_summary") or "")[:180],
                    }
                    for f in hfs
                ],
            })
        return rows

    pos_high_hits = collect_high_hits(ok_pos)
    neg_high_hits = collect_high_hits(ok_neg)
    pos_with_companions = sum(1 for _, d in ok_pos if (d.get("companion_count") or 0) > 0)
    neg_with_companions = sum(1 for _, d in ok_neg if (d.get("companion_count") or 0) > 0)

    # Pure-PDF-only score (excluding companion-only findings)
    def pure_pdf_high_count(d: dict) -> int:
        return sum(1 for f in d["calibrated_findings"] if f.get("severity") == "high" and not is_companion_finding(f))

    pure_pdf_pos_hi = sum(1 for _, d in ok_pos if pure_pdf_high_count(d) > 0)
    pure_pdf_neg_hi = sum(1 for _, d in ok_neg if pure_pdf_high_count(d) > 0)

    # Domain & Modality breakdown + Verifiable vs Refusal slice
    by_domain: dict[str, dict[str, int]] = defaultdict(lambda: {"pos": 0, "neg": 0, "pos_high": 0, "neg_high": 0, "pos_med_plus": 0, "neg_med_plus": 0})
    by_modality_paper: dict[str, dict[str, int]] = defaultdict(lambda: {"pos": 0, "pos_high": 0, "pos_pure_pdf_high": 0, "pos_med_plus": 0})
    verif_slice = {"verifiable_papers": 0, "verif_high": 0, "verif_med_plus": 0, "refusal_papers": 0, "refusal_high": 0, "refusal_med_plus": 0}

    for rec, d in ok_pos:
        dom = rec.get("domain") or "unknown"
        mod = rec.get("modality") or "unknown"
        has_hi = any(f["severity"] == "high" for f in d["calibrated_findings"])
        has_pure_hi = pure_pdf_high_count(d) > 0
        has_mp = any(f["severity"] in ("high", "medium") for f in d["calibrated_findings"])
        by_domain[dom]["pos"] += 1
        by_domain[dom]["pos_high"] += int(has_hi)
        by_domain[dom]["pos_med_plus"] += int(has_mp)
        by_modality_paper[mod]["pos"] += 1
        by_modality_paper[mod]["pos_high"] += int(has_hi)
        by_modality_paper[mod]["pos_pure_pdf_high"] += int(has_pure_hi)
        by_modality_paper[mod]["pos_med_plus"] += int(has_mp)
        is_verif_paper = any(bool(loc.get("verifiable_from_artifacts")) for loc in (rec.get("loci") or []))
        if is_verif_paper:
            verif_slice["verifiable_papers"] += 1
            verif_slice["verif_high"] += int(has_hi)
            verif_slice["verif_med_plus"] += int(has_mp)
        else:
            verif_slice["refusal_papers"] += 1
            verif_slice["refusal_high"] += int(has_hi)
            verif_slice["refusal_med_plus"] += int(has_mp)

    for rec, d in ok_neg:
        dom = rec.get("domain") or "unknown"
        has_hi = any(f["severity"] == "high" for f in d["calibrated_findings"])
        has_mp = any(f["severity"] in ("high", "medium") for f in d["calibrated_findings"])
        by_domain[dom]["neg"] += 1
        by_domain[dom]["neg_high"] += int(has_hi)
        by_domain[dom]["neg_med_plus"] += int(has_mp)

    # Detector spectrum
    det_pos_any, det_neg_any = Counter(), Counter()
    det_pos_hi, det_neg_hi = Counter(), Counter()
    det_pos_med, det_neg_med = Counter(), Counter()
    for _, d in ok_pos:
        s_any, s_hi, s_med = set(), set(), set()
        for f in d["calibrated_findings"]:
            det, sev = f["detector"], f["severity"]
            s_any.add(det)
            if sev == "high": s_hi.add(det)
            elif sev == "medium": s_med.add(det)
        for k in s_any: det_pos_any[k] += 1
        for k in s_hi: det_pos_hi[k] += 1
        for k in s_med: det_pos_med[k] += 1
    for _, d in ok_neg:
        s_any, s_hi, s_med = set(), set(), set()
        for f in d["calibrated_findings"]:
            det, sev = f["detector"], f["severity"]
            s_any.add(det)
            if sev == "high": s_hi.add(det)
            elif sev == "medium": s_med.add(det)
        for k in s_any: det_neg_any[k] += 1
        for k in s_hi: det_neg_hi[k] += 1
        for k in s_med: det_neg_med[k] += 1

    n_p, n_n = max(1, len(ok_pos)), max(1, len(ok_neg))
    det_rows = []
    for det in sorted(set(det_pos_any) | set(det_neg_any)):
        det_rows.append({
            "detector": det,
            "neg_high_papers": det_neg_hi[det],
            "neg_high_rate": round(det_neg_hi[det] / n_n, 4),
            "pos_high_papers": det_pos_hi[det],
            "pos_high_rate": round(det_pos_hi[det] / n_p, 4),
            "neg_med_papers": det_neg_med[det],
            "pos_med_papers": det_pos_med[det],
            "neg_any_rate": round(det_neg_any[det] / n_n, 4),
            "pos_any_rate": round(det_pos_any[det] / n_p, 4),
            "any_disc": round(det_pos_any[det] / n_p - det_neg_any[det] / n_n, 4),
        })
    det_rows.sort(key=lambda x: (-x["neg_high_papers"], -x["pos_high_papers"], -x["any_disc"]))

    # Legacy vs Locus-level recall (exact match to 07_analyze_core_eval.py)
    old_hits = new_hits = verif_total = verif_old_hits = verif_new_hits = wrong_locus = 0
    by_mod_locus = defaultdict(lambda: {"loci": 0, "verif": 0, "old": 0, "new": 0, "verif_old": 0, "verif_new": 0})
    for rec, d in ok_pos:
        findings = d["calibrated_findings"]
        for loc in rec.get("loci") or []:
            mod = loc.get("modality") or rec["modality"]
            allowed_dets = MODALITY_DETECTORS.get(mod, set())
            tpages = set(loc.get("target_pages") or [])
            verif = bool(loc.get("verifiable_from_artifacts"))
            matched = [f for f in findings if f["detector"] in allowed_dets]
            old_hit = len(matched) > 0
            new_hit = any(bool(extract_finding_pages(f) & tpages) for f in matched) if (verif and tpages) else old_hit
            by_mod_locus[mod]["loci"] += 1
            if old_hit:
                old_hits += 1
                by_mod_locus[mod]["old"] += 1
            if new_hit:
                new_hits += 1
                by_mod_locus[mod]["new"] += 1
            if verif:
                verif_total += 1
                by_mod_locus[mod]["verif"] += 1
                if old_hit:
                    verif_old_hits += 1
                    by_mod_locus[mod]["verif_old"] += 1
                    if not new_hit:
                        wrong_locus += 1
                if new_hit:
                    verif_new_hits += 1
                    by_mod_locus[mod]["verif_new"] += 1

    total_loci = sum(v["loci"] for v in by_mod_locus.values())
    slowest_dets = sorted(
        [
            {
                "detector": k,
                "runs": len(v),
                "mean_ms": round(float(np.mean(v)), 1),
                "median_ms": round(float(np.median(v)), 1),
                "p95_ms": round(float(np.percentile(v, 95)), 1),
                "max_ms": round(float(np.max(v)), 1),
            }
            for k, v in det_durs.items()
        ],
        key=lambda x: -x["mean_ms"],
    )[:15]

    # Full 1,000-paper corpus rollup (dev_final_v3 + calib_final_v3 + val_final_v3)
    _, dev_pos, dev_neg = load_split_pairs(gold["records"], "dev", ROOT / "benchmarks/bench_500/eval_cache/final_v3")
    _, cal_pos, cal_neg = load_split_pairs(gold["records"], "calib", ROOT / "benchmarks/bench_500/eval_cache/calib_final_v3")
    all_1000_pos = dev_pos + cal_pos + ok_pos
    all_1000_neg = dev_neg + cal_neg + ok_neg
    all_1000_durs_ms = [float(d.get("duration_s") or 0.0) * 1000.0 for _, d in (all_1000_pos + all_1000_neg)]
    all_1000_neg_hi = sum(1 for _, d in all_1000_neg if any(f["severity"] == "high" for f in d["calibrated_findings"]))
    all_1000_pos_hi = sum(1 for _, d in all_1000_pos if any(f["severity"] == "high" for f in d["calibrated_findings"]))
    all_1000_pure_pos_hi = sum(1 for _, d in all_1000_pos if pure_pdf_high_count(d) > 0)
    all_1000_ps = np.array([continuous_risk_score(d) for _, d in all_1000_pos], dtype=float)
    all_1000_ns = np.array([continuous_risk_score(d) for _, d in all_1000_neg], dtype=float)
    all_1000_y = np.concatenate([np.ones(len(all_1000_ps)), np.zeros(len(all_1000_ns))])
    all_1000_s = np.concatenate([all_1000_ps, all_1000_ns])

    base_mean_ms = 73079.3
    base_med_ms = 58000.0
    base_p90_ms = 152624.0
    base_incl_timeout_mean_ms = (561 * 73079.3 + 39 * 240000.0) / 600.0

    n_src_files, src_sha = core_tree_sha256()

    report = {
        "audit_type": "ONE_TIME_SEALED_VAL_20_FINAL_AUDIT",
        "split": "val",
        "cache_dir": str(cache_dir),
        "seal_root_sha256": seal.get("root_sha256"),
        "core_src_files": n_src_files,
        "core_src_tree_sha256": src_sha,
        "statuses": dict(statuses),
        "detector_errors_total": det_errors_total,
        "ok_counts": {"positives": len(ok_pos), "negatives": len(ok_neg), "total": len(all_pairs)},
        "latency_ms": {
            "ingest_mean": round(float(np.mean(ings_ms)), 1),
            "ingest_median": round(float(np.median(ings_ms)), 1),
            "screen_mean": round(float(np.mean(scrs_ms)), 1),
            "screen_median": round(float(np.median(scrs_ms)), 1),
            "total_mean": round(float(np.mean(durs_ms)), 1),
            "total_trimmed_mean_95": round(float(np.mean(sorted(durs_ms)[: int(0.95 * len(durs_ms))])), 1),
            "total_median": round(float(np.median(durs_ms)), 1),
            "total_p75": round(float(np.percentile(durs_ms, 75)), 1),
            "total_p90": round(float(np.percentile(durs_ms, 90)), 1),
            "total_p95": round(float(np.percentile(durs_ms, 95)), 1),
            "total_p99": round(float(np.percentile(durs_ms, 99)), 1),
            "total_max": round(float(np.max(durs_ms)), 1),
            "speedup_mean_vs_base_ok": round(base_mean_ms / float(np.mean(durs_ms)), 1),
            "speedup_mean_vs_base_all": round(base_incl_timeout_mean_ms / float(np.mean(durs_ms)), 1),
            "speedup_median_vs_base_ok": round(base_med_ms / float(np.median(durs_ms)), 1),
            "speedup_p90_vs_base_ok": round(base_p90_ms / float(np.percentile(durs_ms, 90)), 1),
        },
        "groups": {
            "A_all": summarize_group(ok_pos, ok_neg),
            "B_natural": summarize_group(pos_b, neg_b),
            "C_stripped": summarize_group(pos_c, neg_c),
        },
        "frozen_dev_threshold_transfer": frozen_transfer,
        "companion_disaggregation": {
            "pos_with_companions": pos_with_companions,
            "neg_with_companions": neg_with_companions,
            "pure_pdf_pos_high_papers": pure_pdf_pos_hi,
            "pure_pdf_neg_high_papers": pure_pdf_neg_hi,
            "pos_high_hits": pos_high_hits,
            "neg_high_hits": neg_high_hits,
        },
        "by_domain": dict(by_domain),
        "by_modality_paper": dict(by_modality_paper),
        "verifiable_vs_refusal_slice": verif_slice,
        "locus_scoring": {
            "total_loci": total_loci,
            "verifiable_loci": verif_total,
            "old_detector_recall_all": round(old_hits / max(1, total_loci), 4),
            "new_locus_recall_all": round(new_hits / max(1, total_loci), 4),
            "old_detector_recall_verifiable": round(verif_old_hits / max(1, verif_total), 4),
            "new_locus_recall_verifiable": round(verif_new_hits / max(1, verif_total), 4),
            "right_detector_wrong_locus_verifiable": wrong_locus,
            "wrong_locus_inflation_rate": round(wrong_locus / max(1, verif_old_hits), 4),
            "by_modality": dict(by_mod_locus),
        },
        "detector_spectrum": det_rows,
        "slowest_detectors": slowest_dets,
        "slowest_papers": slowest_papers,
        "full_1000_rollup": {
            "n_pos": len(all_1000_pos),
            "n_neg": len(all_1000_neg),
            "neg_high_count": all_1000_neg_hi,
            "neg_high_cp95": clopper_pearson_ci(all_1000_neg_hi, len(all_1000_neg)),
            "pos_high_count": all_1000_pos_hi,
            "pos_pure_pdf_high_count": all_1000_pure_pos_hi,
            "continuous_score_auc": round(roc_auc_mw(all_1000_y, all_1000_s), 4),
            "continuous_score_auc_ci95": bootstrap_auc_ci(all_1000_ps, all_1000_ns),
            "total_mean_ms": round(float(np.mean(all_1000_durs_ms)), 1),
            "total_median_ms": round(float(np.median(all_1000_durs_ms)), 1),
            "total_p90_ms": round(float(np.percentile(all_1000_durs_ms, 90)), 1),
            "speedup_mean_vs_base_ok": round(base_mean_ms / float(np.mean(all_1000_durs_ms)), 1),
            "speedup_mean_vs_base_all": round(base_incl_timeout_mean_ms / float(np.mean(all_1000_durs_ms)), 1),
            "speedup_median_vs_base_ok": round(base_med_ms / float(np.median(all_1000_durs_ms)), 1),
        },
    }

    out_prefix = Path(args.out_prefix)
    if not out_prefix.is_absolute():
        out_prefix = ROOT / out_prefix
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_out = out_prefix.with_suffix(".json")
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Console digest
    ga = report["groups"]["A_all"]
    gb = report["groups"]["B_natural"]
    gc = report["groups"]["C_stripped"]
    lat = report["latency_ms"]
    r1000 = report["full_1000_rollup"]
    print(f"WRITTEN: {json_out}")
    print(f"VAL_20 OK={len(all_pairs)}/200 det_errs={det_errors_total}")
    print(f"LATENCY: mean={lat['total_mean']}ms ({lat['speedup_mean_vs_base_ok']}x ok / {lat['speedup_mean_vs_base_all']}x all) "
          f"med={lat['total_median']}ms ({lat['speedup_median_vs_base_ok']}x) p90={lat['total_p90']}ms p95={lat['total_p95']}ms max={lat['total_max']}ms")
    print(f"GROUP A (all):  neg_high={ga['negatives']['high_any_count']}/{ga['negatives']['n']} ({ga['negatives']['high_any_rate']*100:.2f}%, CP95<={ga['negatives']['high_any_cp95']['ci95_high']*100:.2f}%) | "
          f"pos_high={ga['positives']['high_any_count']}/{ga['positives']['n']} (pure_pdf={pure_pdf_pos_hi}) | "
          f"AUC={ga['continuous_score_auc']} {ga['continuous_score_auc_ci95']} | R@5%={ga['op_fpr_le_005']['recall']} {ga['op_fpr_le_005']['recall_ci95']} | R@1%={ga['op_fpr_le_001']['recall']} {ga['op_fpr_le_001']['recall_ci95']}")
    print(f"GROUP B (nat):  neg_high={gb['negatives']['high_any_count']}/{gb['negatives']['n']} | pos_high={gb['positives']['high_any_count']}/{gb['positives']['n']} | AUC={gb['continuous_score_auc']}")
    print(f"GROUP C (strp): neg_high={gc['negatives']['high_any_count']}/{gc['negatives']['n']} | pos_high={gc['positives']['high_any_count']}/{gc['positives']['n']} | AUC={gc['continuous_score_auc']}")
    print(f"FROZEN DEV TH -> VAL: R@5%(th={dev_th_005}) -> val_fpr={frozen_transfer['from_dev_fpr_le_005']['val_fpr']} val_rec={frozen_transfer['from_dev_fpr_le_005']['val_recall']} | "
          f"R@1%(th={dev_th_001}) -> val_fpr={frozen_transfer['from_dev_fpr_le_001']['val_fpr']} val_rec={frozen_transfer['from_dev_fpr_le_001']['val_recall']}")
    print(f"NEG HIGH HITS: {len(neg_high_hits)} -> {[x['doi'] for x in neg_high_hits]}")
    print(f"POS HIGH HITS: {len(pos_high_hits)} -> {[(x['doi'], x['source_channel'], [f['detector'] for f in x['findings']]) for x in pos_high_hits]}")
    print(f"FULL 1000 ROLLUP: neg_high={r1000['neg_high_count']}/{r1000['n_neg']} (CP95<={r1000['neg_high_cp95']['ci95_high']*100:.2f}%, 1s<={r1000['neg_high_cp95']['one_sided_95_upper']*100:.2f}%) | "
          f"pos_high={r1000['pos_high_count']}/{r1000['n_pos']} (pure={r1000['pos_pure_pdf_high_count']}) | "
          f"AUC={r1000['continuous_score_auc']} {r1000['continuous_score_auc_ci95']} | mean={r1000['total_mean_ms']}ms ({r1000['speedup_mean_vs_base_ok']}x) med={r1000['total_median_ms']}ms ({r1000['speedup_median_vs_base_ok']}x)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
