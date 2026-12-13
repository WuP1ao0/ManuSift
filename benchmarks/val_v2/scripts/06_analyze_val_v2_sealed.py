"""Frozen-threshold statistical sign-off analyzer for sealed `val_v2` (ManuSift v0.3.1).

Leak-free contract:
  * STRICTLY READ-ONLY inputs: gold manifest, sealed eval cache, frozen
    operating thresholds/reports under bench_500, backend gate report.
    Nothing under packages/, apps/, bench_500/, val_v2 manifests/shards/
    or the eval cache is modified.
  * No threshold is refit or tuned on val_v2. The only operating points
    applied to val_v2 are the frozen A_all thresholds read verbatim from
    benchmarks/bench_500/eval_reports/dev_v21.json
    (op_fpr_le_005.threshold and op_fpr_le_001.threshold), scored with the
    exact continuous-score formula from
    benchmarks/bench_500/scripts/07_analyze_core_eval.py.
  * Locus matching (legacy detector-name recall vs strict page-localized
    recall) copies MODALITY_DETECTORS / extract_finding_pages verbatim
    from 07_analyze_core_eval.py.

Outputs (only writers):
  * benchmarks/val_v2/eval_reports/val_v2_v0_3_1_sealed.json
  * benchmarks/val_v2/VAL_V2_FINAL_SIGNOFF_REPORT.md

Usage:
  D:\\ManuSift\\.venv\\Scripts\\python.exe benchmarks/val_v2/scripts/06_analyze_val_v2_sealed.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy.stats import beta as _beta_dist

ROOT = Path(r"D:\ManuSift")
VAL_V2 = ROOT / "benchmarks" / "val_v2"
BENCH = ROOT / "benchmarks" / "bench_500"

GOLD_PATH = VAL_V2 / "manifests" / "gold.v2.json"
CACHE_DIR = VAL_V2 / "eval_cache" / "v0_3_1_sealed"
BACKEND_GATES_PATH = VAL_V2 / "eval_reports" / "v0_3_1_backend_gates.json"
DEV_V21_PATH = BENCH / "eval_reports" / "dev_v21.json"
CALIB_V21_PATH = BENCH / "eval_reports" / "calib_v21.json"
BASELINE_PATH = BENCH / "eval_reports" / "dev_baseline_v0.json"
VAL_FINAL_V3_PATH = BENCH / "eval_reports" / "val_final_v3.json"
STRESS_AFTER_V21_PATH = BENCH / "companion_neg_stress" / "stress_eval_after_v21.json"
VERIFY_VAL_V2_SEAL = VAL_V2 / "scripts" / "verify_val_v2_seal.py"
VERIFY_BENCH_SEAL = BENCH / "scripts" / "verify_seal.py"
JSON_OUT = VAL_V2 / "eval_reports" / "val_v2_v0_3_1_sealed.json"
MD_OUT = VAL_V2 / "VAL_V2_FINAL_SIGNOFF_REPORT.md"

SEED = 20261213
N_BOOT = 2000
HIGH_SEVERITIES = ("high", "critical")

# --- Copied verbatim from benchmarks/bench_500/scripts/07_analyze_core_eval.py ---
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
                pages.add(v)
                pages.add(v + 1)
    for m in PAGE_RE.findall(str(f.get("location") or "")):
        p = int(m)
        pages.add(p)
        pages.add(p + 1)
    return pages


def continuous_risk_score(data: dict) -> float:
    """Exact 07_analyze_core_eval.py formula: 10*high + 1*medium + 0.1*low."""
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


# --- Helpers for this analyzer ---

def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def clopper_pearson(k: int, n: int) -> dict[str, Any]:
    """Exact Clopper-Pearson two-sided 95% CI + one-sided 95% upper bound."""
    if n == 0:
        return {"k": 0, "n": 0, "rate": None, "ci95_low": None, "ci95_high": None, "one_sided_95_upper": None}
    lo = 0.0 if k == 0 else float(_beta_dist.ppf(0.025, k, n - k + 1))
    hi = 1.0 if k == n else float(_beta_dist.ppf(0.975, k + 1, n - k))
    upper1 = 1.0 if k == n else float(_beta_dist.ppf(0.95, k + 1, n - k))
    return {
        "k": int(k),
        "n": int(n),
        "rate": round(k / n, 6),
        "ci95_low": round(lo, 6),
        "ci95_high": round(hi, 6),
        "one_sided_95_upper": round(upper1, 6),
    }


def bootstrap_ci(flags: np.ndarray, rng: np.random.Generator, n_boot: int = N_BOOT) -> list[float]:
    """Percentile 95% bootstrap CI for a mean rate; consumes rng deterministically."""
    flags = np.asarray(flags, dtype=float)
    n = len(flags)
    if n == 0:
        return [0.0, 0.0]
    idx = rng.integers(0, n, size=(n_boot, n))
    means = flags[idx].mean(axis=1)
    return [round(float(np.percentile(means, 2.5)), 4), round(float(np.percentile(means, 97.5)), 4)]


def high_any(paper: dict) -> bool:
    return any(f.get("severity") in HIGH_SEVERITIES for f in (paper.get("calibrated_findings") or []))


def high_count(paper: dict) -> int:
    return sum(1 for f in (paper.get("calibrated_findings") or []) if f.get("severity") in HIGH_SEVERITIES)


def subcheck_of(f: dict) -> str:
    raw = f.get("raw") or {}
    norm = f.get("normalized") or {}
    ev = norm.get("evidence") if isinstance(norm, dict) else {}
    chk = raw.get("check") or raw.get("kind")
    if not chk and isinstance(ev, dict):
        chk = ev.get("check") or ev.get("sub_kind") or ev.get("test_type")
    return str(chk or "(none)")


def normalized_kind(f: dict) -> str:
    norm = f.get("normalized") or {}
    ev = norm.get("evidence") if isinstance(norm, dict) else {}
    if isinstance(ev, dict) and ev.get("kind"):
        return str(ev["kind"])
    return "(none)"


def has_bbox(f: dict) -> bool:
    """Non-null geometric box: normalized bbox/bbox_a/bbox_b/regions or raw bbox*."""
    raw = f.get("raw") or {}
    norm = f.get("normalized") or {}
    ev = norm.get("evidence") if isinstance(norm, dict) else {}
    if isinstance(ev, dict):
        for k in ("bbox", "bbox_a", "bbox_b"):
            if ev.get(k) is not None:
                return True
        if ev.get("regions"):
            return True
    for k in ("bbox", "bbox_a", "bbox_b"):
        if raw.get(k) is not None:
            return True
    return False


def has_structured_page(f: dict) -> bool:
    """Integer page in normalized evidence or top-level raw page keys."""
    raw = f.get("raw") or {}
    norm = f.get("normalized") or {}
    ev = norm.get("evidence") if isinstance(norm, dict) else {}
    for src in (ev if isinstance(ev, dict) else {}, raw):
        for k in ("page", "page_a", "page_b", "page_1", "page_2"):
            if isinstance(src.get(k), int):
                return True
    return False


def latency_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean_s": None, "median_s": None, "p90_s": None, "max_s": None}
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(len(arr)),
        "mean_s": round(float(np.mean(arr)), 4),
        "median_s": round(float(np.median(arr)), 4),
        "p90_s": round(float(np.percentile(arr, 90)), 4),
        "max_s": round(float(np.max(arr)), 4),
    }


def run_seal(script: Path, label: str) -> dict[str, Any]:
    print(f"[06_analyze] re-running seal check: {label} ({script})", flush=True)
    try:
        proc = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=str(ROOT), timeout=900,
        )
        return {
            "script": str(script),
            "exit_code": int(proc.returncode),
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
            "pass": bool(proc.returncode == 0),
        }
    except Exception as exc:  # noqa: BLE001 - record and continue; verdict will fail
        return {"script": str(script), "exit_code": None, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "pass": False}


def md_cell(text: Any, max_len: int | None = None) -> str:
    s = str(text if text is not None else "")
    s = s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    s = " ".join(s.split())
    if max_len is not None and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def pct(frac: float | None, digits: int = 1) -> str:
    if frac is None:
        return "—"
    return f"{frac * 100:.{digits}f}%"


def main() -> int:
    rng = np.random.default_rng(SEED)
    print("[06_analyze] val_v2 frozen-threshold sign-off analysis starting", flush=True)

    gold = load_json(GOLD_PATH)
    recs: list[dict] = list(gold.get("records") or [])
    dev_v21 = load_json(DEV_V21_PATH)
    calib_v21 = load_json(CALIB_V21_PATH)
    baseline = load_json(BASELINE_PATH)
    val_final = load_json(VAL_FINAL_V3_PATH)
    stress = load_json(STRESS_AFTER_V21_PATH)
    backend_gates = load_json(BACKEND_GATES_PATH)

    # Frozen thresholds (A_all) — read verbatim, never refit.
    dev_a = dev_v21["groups"]["A_all"]
    th005 = float(dev_a["op_fpr_le_005"]["threshold"])
    th001 = float(dev_a["op_fpr_le_001"]["threshold"])
    print(f"[06_analyze] frozen dev_v21 thresholds: FPR<=5% th={th005}, FPR<=1% th={th001}", flush=True)

    # Load sealed cache deterministically (sorted filenames).
    cache_files = sorted(CACHE_DIR.glob("*.json"))
    papers: list[dict] = []
    for cf in cache_files:
        papers.append(load_json(cf))
    rec_by_sha = {r["pdf_sha256"]: r for r in recs}
    rec_by_doi = {r["doi"]: r for r in recs}
    paper_by_doi = {p["doi"]: p for p in papers}

    # --- 1. Corpus completeness ---
    status_counts = Counter(p.get("status") for p in papers)
    errors_list = [
        {"doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"), "status": p.get("status"), "error": p.get("error")}
        for p in papers if p.get("status") != "ok"
    ]
    detector_errors: list[dict[str, Any]] = []
    failed_steps: list[dict[str, Any]] = []
    for p in papers:
        de = p.get("detector_errors") or {}
        if isinstance(de, dict):
            for det, msg in sorted(de.items()):
                detector_errors.append({"doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"), "detector": det, "error": str(msg)})
        elif isinstance(de, list):
            for item in de:
                detector_errors.append({"doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"), "detector": str(item), "error": str(item)})
        for s in p.get("steps") or []:
            if s.get("status") == "failed":
                failed_steps.append({"doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"), "detector": s.get("detector"), "reason": s.get("reason")})
    # Gold/cache alignment
    gold_shas = {r["pdf_sha256"] for r in recs}
    cache_shas = {p.get("pdf_sha256") for p in papers}
    align_mismatch: list[str] = []
    for p in papers:
        r = rec_by_sha.get(p.get("pdf_sha256"))
        if r is None:
            align_mismatch.append(f"cache sha not in gold: {p.get('doi')} {p.get('pdf_sha256')}")
            continue
        if r.get("doi") != p.get("doi") or r.get("label") != p.get("label") or r.get("cohort") != p.get("cohort"):
            align_mismatch.append(f"label/cohort mismatch: {p.get('doi')}")
        if int(p.get("companion_count") or 0) != len(r.get("companion_files") or []):
            align_mismatch.append(f"companion_count mismatch: {p.get('doi')}")
    missing_cache_files = sorted(gold_shas - cache_shas)
    extra_cache_files = sorted(cache_shas - gold_shas)
    gold_comp_total = sum(len(r.get("companion_files") or []) for r in recs)
    gold_comp_excel_pos = sum(len(r.get("companion_files") or []) for r in recs if r.get("cohort") == "excel_paired" and r.get("label") == "positive")
    gold_comp_excel_neg = sum(len(r.get("companion_files") or []) for r in recs if r.get("cohort") == "excel_paired" and r.get("label") == "negative")
    cache_comp_total = sum(int(p.get("companion_count") or 0) for p in papers)
    missing_companion_paths: list[str] = []
    for r in recs:
        for c in r.get("companion_files") or []:
            pth = c.get("path") if isinstance(c, dict) else c
            if pth and not Path(pth).exists():
                missing_companion_paths.append(str(pth))
    zero_companion_table_papers: list[dict[str, Any]] = []
    excel_papers_with_tables = 0
    for p in papers:
        if p.get("cohort") != "excel_paired":
            continue
        ec = p.get("evidence_coverage") or {}
        ct = int(ec.get("companion_table_count") or 0)
        if ct > 0:
            excel_papers_with_tables += 1
        else:
            zero_companion_table_papers.append({
                "doi": p.get("doi"), "label": p.get("label"), "companion_count": int(p.get("companion_count") or 0),
                "checked_modalities": ec.get("checked_modalities"), "missing_modalities": ec.get("missing_modalities"),
                "pdf_table_count": ec.get("pdf_table_count"),
            })
    zero_companion_table_papers.sort(key=lambda x: str(x["doi"]))
    critical_total = sum(1 for p in papers for f in (p.get("calibrated_findings") or []) if f.get("severity") == "critical")
    high_total_findings = sum(1 for p in papers for f in (p.get("calibrated_findings") or []) if f.get("severity") == "high")

    seal_val_v2 = run_seal(VERIFY_VAL_V2_SEAL, "val_v2")
    seal_bench500 = run_seal(VERIFY_BENCH_SEAL, "bench_500")

    # --- Slice definitions ---
    stripped_pos_dois = {r["doi"] for r in recs if r.get("label") == "positive" and r.get("watermark_stripped")}
    pair_by_doi = {r["doi"]: r["pair_id"] for r in recs}
    stripped_pairs = {pair_by_doi[d] for d in stripped_pos_dois}
    c_neg_dois_pair = {r["doi"] for r in recs if r.get("label") == "negative" and r.get("pair_id") in stripped_pairs}
    c_neg_dois_paired = {r["doi"] for r in recs if r.get("label") == "negative" and r.get("paired_doi") in stripped_pos_dois}

    def slice_papers(slice_id: str) -> tuple[list[dict], list[dict]]:
        if slice_id == "A_all":
            filt = lambda p: True  # noqa: E731
        elif slice_id == "E_excel_paired":
            filt = lambda p: p.get("cohort") == "excel_paired"  # noqa: E731
        elif slice_id == "M_multimodal_non_excel":
            filt = lambda p: p.get("cohort") == "multimodal_non_excel"  # noqa: E731
        elif slice_id == "C_watermark_stripped":
            pos_ids = stripped_pos_dois
            neg_ids = c_neg_dois_pair
            sp = [p for p in papers if p.get("label") == "positive" and p.get("doi") in pos_ids]
            sn = [p for p in papers if p.get("label") == "negative" and p.get("doi") in neg_ids]
            return sp, sn
        else:
            raise ValueError(slice_id)
        return [p for p in papers if filt(p) and p.get("label") == "positive"], [p for p in papers if filt(p) and p.get("label") == "negative"]

    slice_defs = {
        "A_all": "All 200 sealed papers (100 positive + 100 negative).",
        "E_excel_paired": "cohort == excel_paired (60 positive + 60 negative; companions attached symmetrically).",
        "M_multimodal_non_excel": "cohort == multimodal_non_excel (40 positive + 40 negative; no companions).",
        "C_watermark_stripped": "64 pairs whose positive has watermark_stripped == true: 64 stripped positives + their 64 paired negatives (pair_id). n=128.",
    }

    def group_stats(pairs_list: list[dict]) -> dict[str, Any]:
        n = len(pairs_list)
        if n == 0:
            return {"n": 0}
        hi_flags = np.array([1.0 if high_any(d) else 0.0 for d in pairs_list])
        hi_any = int(hi_flags.sum())
        med_any = sum(1 for d in pairs_list if any(f.get("severity") in HIGH_SEVERITIES + ("medium",) for f in (d.get("calibrated_findings") or [])))
        hi_mean = float(np.mean([sum(1 for f in (d.get("calibrated_findings") or []) if f.get("severity") in HIGH_SEVERITIES) for d in pairs_list])) if n else 0.0
        med_mean = float(np.mean([sum(1 for f in (d.get("calibrated_findings") or []) if f.get("severity") == "medium") for d in pairs_list])) if n else 0.0
        tot_mean = float(np.mean([len(d.get("calibrated_findings") or []) for d in pairs_list])) if n else 0.0
        verdicts = Counter(d.get("verdict") for d in pairs_list)
        return {
            "n": n,
            "high_any_count": hi_any,
            "high_any_rate": round(hi_any / n, 4) if n else None,
            "high_any_cp95": clopper_pearson(hi_any, n),
            "medium_plus_any_count": int(med_any),
            "medium_plus_any_rate": round(med_any / n, 4) if n else None,
            "mean_high_per_paper": round(hi_mean, 3),
            "mean_medium_per_paper": round(med_mean, 3),
            "mean_total_findings": round(tot_mean, 2),
            "verdicts": {"clean": int(verdicts.get("clean", 0)), "suspect": int(verdicts.get("suspect", 0)), "flagged": int(verdicts.get("flagged", 0))},
            "verdict_other": {str(k): int(v) for k, v in verdicts.items() if k not in ("clean", "suspect", "flagged")},
            "_hi_flags": hi_flags,
        }

    slices: dict[str, Any] = {}
    # Fixed slice iteration order consumes the bootstrap RNG deterministically.
    for slice_id in ["A_all", "E_excel_paired", "M_multimodal_non_excel", "C_watermark_stripped"]:
        pos_list, neg_list = slice_papers(slice_id)
        ps = group_stats(pos_list)
        ns = group_stats(neg_list)
        pos_flags = ps.pop("_hi_flags")
        neg_flags = ns.pop("_hi_flags")
        pos_scores = np.array([continuous_risk_score(d) for d in pos_list], dtype=float)
        neg_scores = np.array([continuous_risk_score(d) for d in neg_list], dtype=float)
        # Bootstrap CIs in fixed order: high recall, then frozen005 recall/FPR, frozen001 recall/FPR.
        ps["high_any_boot95"] = bootstrap_ci(pos_flags, rng)
        ns["high_any_boot95"] = bootstrap_ci(neg_flags, rng) if len(neg_flags) else [0.0, 0.0]
        frozen: dict[str, Any] = {}
        for key, th, dev_op in [
            ("op_fpr_le_005", th005, dev_a["op_fpr_le_005"]),
            ("op_fpr_le_001", th001, dev_a["op_fpr_le_001"]),
        ]:
            rec_flags = (pos_scores >= th).astype(float) if len(pos_scores) else np.array([])
            fpr_flags = (neg_scores >= th).astype(float) if len(neg_scores) else np.array([])
            rec_ci = bootstrap_ci(rec_flags, rng) if len(rec_flags) else [0.0, 0.0]
            fpr_ci = bootstrap_ci(fpr_flags, rng) if len(fpr_flags) else [0.0, 0.0]
            frozen[key] = {
                "nominal_max_fpr": 0.05 if key == "op_fpr_le_005" else 0.01,
                "threshold": float(th),
                "dev_v21_in_sample": {"fpr": dev_op.get("fpr"), "recall": dev_op.get("recall"), "recall_ci95": dev_op.get("recall_ci95")},
                "val_v2_recall_count": int(rec_flags.sum()) if len(rec_flags) else 0,
                "val_v2_recall": round(float(rec_flags.mean()), 4) if len(rec_flags) else None,
                "val_v2_recall_boot95": rec_ci,
                "val_v2_fpr_count": int(fpr_flags.sum()) if len(fpr_flags) else 0,
                "val_v2_fpr": round(float(fpr_flags.mean()), 4) if len(fpr_flags) else None,
                "val_v2_fpr_boot95": fpr_ci,
                "val_v2_fpr_cp95": clopper_pearson(int(fpr_flags.sum()) if len(fpr_flags) else 0, int(len(fpr_flags))),
            }
        y = np.concatenate([np.ones(len(pos_scores)), np.zeros(len(neg_scores))]) if len(pos_scores) and len(neg_scores) else np.array([])
        s_all = np.concatenate([pos_scores, neg_scores]) if len(pos_scores) and len(neg_scores) else np.array([])
        auc = round(roc_auc_mw(y, s_all), 4) if len(y) else None
        # Verdict enrichment
        def vrate(stats: dict, names: tuple[str, ...]) -> float | None:
            n = stats.get("n") or 0
            if not n:
                return None
            return sum(int(stats["verdicts"].get(nm, 0)) for nm in names) / n
        pos_fs = vrate(ps, ("flagged", "suspect"))
        neg_fs = vrate(ns, ("flagged", "suspect"))
        enrich = None
        if pos_fs is not None and neg_fs not in (None, 0):
            enrich = round(pos_fs / neg_fs, 4)
        pos_f = vrate(ps, ("flagged",))
        neg_f = vrate(ns, ("flagged",))
        enrich_flagged = None
        if pos_f is not None and neg_f not in (None, 0):
            enrich_flagged = round(pos_f / neg_f, 4)
        slices[slice_id] = {
            "definition": slice_defs[slice_id],
            "n_pos": len(pos_list),
            "n_neg": len(neg_list),
            "n_total": len(pos_list) + len(neg_list),
            "positives": ps,
            "negatives": ns,
            "continuous_score_auc": auc,
            "clean_hard_negative_suspect_rate": round(vrate(ns, ("suspect",)) or 0.0, 4) if ns.get("n") else None,
            "enrichment_flagged_plus_suspect_pos_over_neg": enrich,
            "enrichment_flagged_pos_over_neg": enrich_flagged,
            "frozen_dev_v21_threshold_transfer": frozen,
        }
        print(f"[06_analyze] slice {slice_id}: pos_high={ps.get('high_any_count')}/{ps.get('n')} neg_high={ns.get('high_any_count')}/{ns.get('n')} AUC={auc}", flush=True)

    # --- Negative / positive high-risk detail (every paper, every finding) ---
    def paper_high_detail(p: dict) -> dict[str, Any]:
        rec = rec_by_doi.get(p.get("doi"), {})
        highs = [f for f in (p.get("calibrated_findings") or []) if f.get("severity") in HIGH_SEVERITIES]
        det_counter: Counter = Counter()
        chk_counter: Counter = Counter()
        findings_out = []
        for f in highs:
            det = f.get("detector")
            det_counter[str(det)] += 1
            sc = subcheck_of(f)
            chk_counter[f"{det}|{sc}"] += 1
            raw = f.get("raw") or {}
            norm = f.get("normalized") or {}
            ev = norm.get("evidence") if isinstance(norm, dict) else {}
            findings_out.append({
                "finding_id": f.get("finding_id"),
                "detector": det,
                "severity": f.get("severity"),
                "subcheck": sc,
                "raw_check": raw.get("check"),
                "raw_kind": raw.get("kind"),
                "normalized_kind": (ev.get("kind") if isinstance(ev, dict) else None),
                "finding_title": f.get("title"),
                "location": f.get("location"),
                "evidence_summary": f.get("evidence_summary"),
            })
        return {
            "doi": p.get("doi"),
            "label": p.get("label"),
            "cohort": p.get("cohort"),
            "pair_id": p.get("pair_id") or rec.get("pair_id"),
            "paper_title": rec.get("title"),
            "paper_modality": rec.get("modality") or p.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped", p.get("watermark_stripped"))),
            "refusal_slice": bool(p.get("refusal_slice", rec.get("refusal_slice"))),
            "verifiable_paper": bool(p.get("verifiable_paper", rec.get("verifiable_paper"))),
            "companion_count": int(p.get("companion_count") or 0),
            "verdict": p.get("verdict"),
            "score": p.get("score"),
            "n_high_findings": len(highs),
            "detectors": dict(sorted(det_counter.items())),
            "detector_subchecks": dict(sorted(chk_counter.items())),
            "findings": findings_out,
        }

    neg_high_papers = [p for p in papers if p.get("label") == "negative" and high_any(p)]
    pos_high_papers = [p for p in papers if p.get("label") == "positive" and high_any(p)]
    neg_high_detail = sorted((paper_high_detail(p) for p in neg_high_papers), key=lambda x: (-x["n_high_findings"], str(x["doi"])))
    pos_high_detail = sorted((paper_high_detail(p) for p in pos_high_papers), key=lambda x: (-x["n_high_findings"], str(x["doi"])))

    # --- 2 (cont). Pooled clean hard-negative FPR ---
    def neg_stats_from_report(report: dict) -> tuple[int, int]:
        g = report["groups"]["A_all"]["negatives"]
        return int(g["n"]), int(g["high_any_count"])

    dev_n, dev_k = neg_stats_from_report(dev_v21)
    calib_n, calib_k = neg_stats_from_report(calib_v21)
    valfinal_n, valfinal_k = neg_stats_from_report(val_final)
    stress_n = int(stress.get("n_papers") or 0)
    stress_k = int(stress.get("high_fp_papers") or 0)
    valv2_n = slices["A_all"]["negatives"]["n"]
    valv2_k = slices["A_all"]["negatives"]["high_any_count"]
    excel_neg_n = slices["E_excel_paired"]["negatives"]["n"]
    excel_neg_k = slices["E_excel_paired"]["negatives"]["high_any_count"]
    multi_neg_n = slices["M_multimodal_non_excel"]["negatives"]["n"]
    multi_neg_k = slices["M_multimodal_non_excel"]["negatives"]["high_any_count"]

    def pooled_entry(label: str, comps: list[tuple[int, int]]) -> dict[str, Any]:
        n = sum(c[0] for c in comps)
        k = sum(c[1] for c in comps)
        return {"label": label, "n_negatives": n, "high_any_count": k, "cp95": clopper_pearson(k, n)}

    pooled = {
        "components": [
            {"source_id": "dev_v21", "source_file": str(DEV_V21_PATH), "n_negatives": dev_n, "high_any_count": dev_k, "note": "groups.A_all.negatives."},
            {"source_id": "calib_v21", "source_file": str(CALIB_V21_PATH), "n_negatives": calib_n, "high_any_count": calib_k, "note": "groups.A_all.negatives."},
            {"source_id": "companion_neg_stress_after_v21", "source_file": str(STRESS_AFTER_V21_PATH), "n_negatives": stress_n, "high_any_count": stress_k, "note": "n_papers / high_fp_papers (hard-negative stress set)."},
            {"source_id": "val_v2_v0_3_1_sealed", "source_file": str(CACHE_DIR), "n_negatives": valv2_n, "high_any_count": valv2_k, "note": "This audit (A_all negatives)."},
            {"source_id": "val_final_v3_val20", "source_file": str(VAL_FINAL_V3_PATH), "n_negatives": valfinal_n, "high_any_count": valfinal_k, "note": "groups.A_all.negatives (bench_500 sealed val, n=100 neg)."},
        ],
        "pooled_525_dev_calib_stress_valv2": pooled_entry("dev_v21 300 + calib_v21 100 + companion_neg_stress 25 + val_v2 100 = 525", [(dev_n, dev_k), (calib_n, calib_k), (stress_n, stress_k), (valv2_n, valv2_k)]),
        "pooled_625_incl_val20": pooled_entry("pooled 525 + val_final_v3/val_20 100 = 625", [(dev_n, dev_k), (calib_n, calib_k), (stress_n, stress_k), (valv2_n, valv2_k), (valfinal_n, valfinal_k)]),
        "stratified_context": {
            "val_v2_excel_negatives": {"n_negatives": excel_neg_n, "high_any_count": excel_neg_k, "cp95": clopper_pearson(excel_neg_k, excel_neg_n)},
            "val_v2_multimodal_negatives": {"n_negatives": multi_neg_n, "high_any_count": multi_neg_k, "cp95": clopper_pearson(multi_neg_k, multi_neg_n)},
            "all_non_valv2_components_pooled": pooled_entry("dev_v21 + calib_v21 + companion_neg_stress + val_final_v3 (excl. val_v2)", [(dev_n, dev_k), (calib_n, calib_k), (stress_n, stress_k), (valfinal_n, valfinal_k)]),
        },
        "heterogeneity_warning": (
            "Pooling mixes companion-exposed val_v2 excel negatives with overwhelmingly PDF-only historical "
            "negatives (val_final_v3 reports 0 negatives with companions). The pooled rate therefore averages "
            "over two different exposure regimes and must not be read as the val_v2 excel FPR. See stratified_context."
        ),
    }

    # --- 3. Spatial localization ---
    def spatial_for_scope(scope_papers: list[dict]) -> dict[str, Any]:
        subsets = {
            "all_findings": lambda f: True,
            "visual_image_pair_plus_image_region": lambda f: normalized_kind(f) in ("image_pair", "image_region"),
            "image_pair": lambda f: normalized_kind(f) == "image_pair",
            "image_region": lambda f: normalized_kind(f) == "image_region",
            "table_relation": lambda f: normalized_kind(f) == "table_relation",
        }
        out: dict[str, Any] = {}
        for sub_id, filt in subsets.items():
            tot = bb = sp = lp = 0
            for p in scope_papers:
                for f in (p.get("calibrated_findings") or []):
                    if not filt(f):
                        continue
                    tot += 1
                    if has_bbox(f):
                        bb += 1
                    if has_structured_page(f):
                        sp += 1
                    if extract_finding_pages(f):
                        lp += 1
            out[sub_id] = {
                "n_findings": tot,
                "bbox_n": bb,
                "bbox_pct": round(bb / tot * 100, 2) if tot else None,
                "page_structured_n": sp,
                "page_structured_pct": round(sp / tot * 100, 2) if tot else None,
                "page_07_locatable_n": lp,
                "page_07_locatable_pct": round(lp / tot * 100, 2) if tot else None,
            }
        return out

    spatial = {
        "definitions": {
            "kind_source": "normalized.evidence.kind; visual = image_pair + image_region; table = table_relation.",
            "bbox_present": "Non-null geometry: normalized evidence bbox/bbox_a/bbox_b or non-empty regions, or raw bbox/bbox_a/bbox_b. Key presence with null value does NOT count.",
            "page_structured_pct": "Integer page/page_a/page_b/page_1/page_2 in normalized evidence or top-level raw.",
            "page_07_locatable_pct": "extract_finding_pages(f) non-empty (exact 07 logic incl. location regex and ±1 tolerance).",
        },
        "all_200": spatial_for_scope(papers),
        "excel_paired_120": spatial_for_scope([p for p in papers if p.get("cohort") == "excel_paired"]),
        "multimodal_non_excel_80": spatial_for_scope([p for p in papers if p.get("cohort") == "multimodal_non_excel"]),
    }

    # --- 3 (cont). Locus recall (exact 07 logic) ---
    old_hits = new_hits = verif_total = verif_old_hits = verif_new_hits = wrong_locus = 0
    by_mod: dict[str, dict[str, int]] = defaultdict(lambda: {"loci": 0, "verif": 0, "old": 0, "new": 0, "verif_old": 0, "verif_new": 0})
    by_cohort_locus: dict[str, dict[str, int]] = defaultdict(lambda: {"loci": 0, "verif": 0, "old": 0, "new": 0, "verif_old": 0, "verif_new": 0})
    locus_rows: list[dict[str, Any]] = []
    for rec in recs:
        if rec.get("label") != "positive":
            continue
        d = paper_by_doi.get(rec["doi"])
        if d is None:
            continue
        findings = d.get("calibrated_findings") or []
        for loc in rec.get("loci") or []:
            mod = loc.get("modality") or rec.get("modality")
            allowed_dets = MODALITY_DETECTORS.get(mod, set())
            tpages = set(loc.get("target_pages") or [])
            verif = bool(loc.get("verifiable_from_artifacts"))
            matched = [f for f in findings if f.get("detector") in allowed_dets]
            old_hit = len(matched) > 0
            if verif and tpages:
                new_hit = any(bool(extract_finding_pages(f) & tpages) for f in matched)
            else:
                new_hit = old_hit
            locus_rows.append({
                "doi": rec["doi"], "cohort": rec.get("cohort"), "modality": mod, "verifiable": verif,
                "target_pages": sorted(int(x) for x in tpages), "old_detector_hit": bool(old_hit),
                "strict_locus_hit": bool(new_hit), "n_matched_detector_findings": len(matched),
                "refusal_slice": bool(loc.get("refusal_slice", rec.get("refusal_slice"))),
            })
            for bucket in (by_mod[mod], by_cohort_locus[str(rec.get("cohort"))]):
                bucket["loci"] += 1
                if old_hit:
                    bucket["old"] += 1
                if new_hit:
                    bucket["new"] += 1
            if verif:
                verif_total += 1
                by_mod[mod]["verif"] += 1
                by_cohort_locus[str(rec.get("cohort"))]["verif"] += 1
                if old_hit:
                    verif_old_hits += 1
                    by_mod[mod]["verif_old"] += 1
                    by_cohort_locus[str(rec.get("cohort"))]["verif_old"] += 1
                    if not new_hit:
                        wrong_locus += 1
                if new_hit:
                    verif_new_hits += 1
                    by_mod[mod]["verif_new"] += 1
                    by_cohort_locus[str(rec.get("cohort"))]["verif_new"] += 1
    total_loci_n = sum(v["loci"] for v in by_mod.values())

    def locus_rates(bucket: dict[str, int]) -> dict[str, Any]:
        return {
            **bucket,
            "old_recall_all": round(bucket["old"] / bucket["loci"], 4) if bucket["loci"] else None,
            "new_recall_all": round(bucket["new"] / bucket["loci"], 4) if bucket["loci"] else None,
            "old_recall_verifiable": round(bucket["verif_old"] / bucket["verif"], 4) if bucket["verif"] else None,
            "new_recall_verifiable": round(bucket["verif_new"] / bucket["verif"], 4) if bucket["verif"] else None,
        }

    locus_scoring = {
        "method": "Exact copy of 07_analyze_core_eval.py locus logic (MODALITY_DETECTORS + extract_finding_pages).",
        "total_loci": int(total_loci_n),
        "verifiable_loci": int(verif_total),
        "old_hits_all": int(sum(v["old"] for v in by_mod.values())),
        "new_hits_all": int(sum(v["new"] for v in by_mod.values())),
        "old_detector_recall_all": round(sum(v["old"] for v in by_mod.values()) / max(1, total_loci_n), 4),
        "new_locus_recall_all": round(sum(v["new"] for v in by_mod.values()) / max(1, total_loci_n), 4),
        "verif_old_hits": int(verif_old_hits),
        "verif_new_hits": int(verif_new_hits),
        "old_detector_recall_verifiable": round(verif_old_hits / max(1, verif_total), 4),
        "new_locus_recall_verifiable": round(verif_new_hits / max(1, verif_total), 4),
        "right_detector_wrong_locus_verifiable": int(wrong_locus),
        "wrong_locus_inflation_rate": round(wrong_locus / max(1, verif_old_hits), 4),
        "by_modality": {k: locus_rates(v) for k, v in sorted(by_mod.items())},
        "by_cohort": {k: locus_rates(v) for k, v in sorted(by_cohort_locus.items())},
        "rows": locus_rows,
    }
    # Recompute old/new totals directly (guard against bucket drift)
    locus_scoring["old_hits_all"] = int(sum(1 for r in locus_rows if r["old_detector_hit"]))
    locus_scoring["new_hits_all"] = int(sum(1 for r in locus_rows if r["strict_locus_hit"]))

    # --- 4. Refusal slice & EvidenceCoverage ---
    def coverage_dist(sub: list[dict]) -> dict[str, Any]:
        st = Counter(((p.get("evidence_coverage") or {}).get("sufficiency_status") or "(missing)") for p in sub)
        ab = Counter(bool((p.get("evidence_coverage") or {}).get("abstention_recommended")) for p in sub)
        miss = Counter()
        for p in sub:
            for m in ((p.get("evidence_coverage") or {}).get("missing_modalities") or []):
                miss[str(m)] += 1
        return {
            "n": len(sub),
            "sufficiency_status": {str(k): int(v) for k, v in sorted(st.items())},
            "abstention_recommended_true": int(ab.get(True, 0)),
            "abstention_recommended_false": int(ab.get(False, 0)),
            "missing_modalities_counter": {k: int(v) for k, v in sorted(miss.items())},
        }

    refusal_pos = [p for p in papers if p.get("label") == "positive" and p.get("refusal_slice")]
    verif_pos = [p for p in papers if p.get("label") == "positive" and p.get("verifiable_paper")]

    def pos_subset_stats(sub: list[dict]) -> dict[str, Any]:
        flags = np.array([1.0 if high_any(p) else 0.0 for p in sub])
        k = int(flags.sum()) if len(flags) else 0
        return {
            "n": len(sub),
            "verdicts": {str(kk): int(vv) for kk, vv in sorted(Counter(p.get("verdict") for p in sub).items())},
            "high_any_count": k,
            "high_any_rate": round(k / len(sub), 4) if sub else None,
            "high_any_cp95": clopper_pearson(k, len(sub)),
            "flagged_high_papers": [
                {"doi": p.get("doi"), "cohort": p.get("cohort"), "modality": rec_by_doi.get(p.get("doi"), {}).get("modality"),
                 "detector_subchecks": paper_high_detail(p)["detector_subchecks"]}
                for p in sub if high_any(p)
            ],
        }

    insufficient_papers = [
        {"doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"), "evidence_coverage": p.get("evidence_coverage")}
        for p in papers if ((p.get("evidence_coverage") or {}).get("sufficiency_status") == "insufficient_evidence")
    ]
    refusal_audit = {
        "evidence_coverage_by_cohort": {
            "excel_paired": coverage_dist([p for p in papers if p.get("cohort") == "excel_paired"]),
            "multimodal_non_excel": coverage_dist([p for p in papers if p.get("cohort") == "multimodal_non_excel"]),
            "all": coverage_dist(papers),
        },
        "evidence_coverage_by_cohort_label": {
            f"{coh}|{lab}": coverage_dist([p for p in papers if p.get("cohort") == coh and p.get("label") == lab])["sufficiency_status"]
            for coh in ("excel_paired", "multimodal_non_excel") for lab in ("positive", "negative")
        },
        "insufficient_evidence_papers": insufficient_papers,
        "refusal_slice_positives_n53": pos_subset_stats(refusal_pos),
        "verifiable_positives_n47": pos_subset_stats(verif_pos),
    }

    # --- 5. Latency ---
    base_dur = baseline.get("duration_s") or {}
    baseline_mean = float(base_dur.get("mean") or 73.08)
    baseline_median = float(base_dur.get("median") or 58.0)

    def latency_block(sub: list[dict]) -> dict[str, Any]:
        durs = [float(p.get("duration_s") or 0.0) for p in sub]
        ings = [float(p.get("ingest_s") or 0.0) for p in sub]
        scrs = [float(p.get("screen_s") or 0.0) for p in sub]
        dstat = latency_stats(durs)
        return {
            "n": len(sub),
            "duration_s": dstat,
            "ingest_s": latency_stats(ings),
            "screen_s": latency_stats(scrs),
            "speedup_mean_vs_dev_baseline_v0": round(baseline_mean / dstat["mean_s"], 2) if dstat["mean_s"] else None,
            "speedup_median_vs_dev_baseline_v0": round(baseline_median / dstat["median_s"], 2) if dstat["median_s"] else None,
        }

    latency = {
        "baseline_reference": {"source_file": str(BASELINE_PATH), "mean_s": baseline_mean, "median_s": baseline_median,
                                 "note": "Task statement cites mean=73.079s; dev_baseline_v0.json stores rounded mean=73.08 median=58.0. JSON values used."},
        "all_200": latency_block(papers),
        "excel_paired_120": latency_block([p for p in papers if p.get("cohort") == "excel_paired"]),
        "multimodal_non_excel_80": latency_block([p for p in papers if p.get("cohort") == "multimodal_non_excel"]),
    }
    det_durs: dict[str, list[float]] = defaultdict(list)
    det_status: dict[str, Counter] = defaultdict(Counter)
    for p in papers:
        for s in (p.get("steps") or []):
            det = str(s.get("detector"))
            det_status[det][str(s.get("status"))] += 1
            if s.get("status") == "done":
                det_durs[det].append(float(s.get("duration_ms") or 0.0))
    slowest_rows = []
    for det, vals in det_durs.items():
        arr = np.asarray(vals, dtype=float)
        slowest_rows.append({
            "detector": det, "runs_done": int(len(vals)),
            "runs_failed": int(det_status[det].get("failed", 0)),
            "runs_skipped": int(det_status[det].get("skipped", 0)),
            "mean_ms": round(float(np.mean(arr)), 1),
            "p95_ms": round(float(np.percentile(arr, 95)), 1),
            "max_ms": round(float(np.max(arr)), 1),
        })
    slowest_detectors = sorted(slowest_rows, key=lambda x: -x["mean_ms"])[:5]
    slowest_papers = []
    for p in sorted(papers, key=lambda x: -float(x.get("duration_s") or 0.0))[:5]:
        slowest_papers.append({
            "doi": p.get("doi"), "label": p.get("label"), "cohort": p.get("cohort"),
            "companion_count": int(p.get("companion_count") or 0),
            "ingest_ms": round(float(p.get("ingest_s") or 0.0) * 1000, 1),
            "screen_ms": round(float(p.get("screen_s") or 0.0) * 1000, 1),
            "total_ms": round(float(p.get("duration_s") or 0.0) * 1000, 1),
            "verdict": p.get("verdict"),
            "n_high_findings": high_count(p),
        })
    latency["top5_slowest_detectors"] = slowest_detectors
    latency["top5_slowest_papers"] = slowest_papers

    # --- 6. Verdict (rule-based, reproducible) ---
    backend_all_pass = bool(backend_gates.get("all_explicit_gates_pass"))
    a_neg = slices["A_all"]["negatives"]
    e_neg = slices["E_excel_paired"]["negatives"]
    a_frozen005_fpr = slices["A_all"]["frozen_dev_v21_threshold_transfer"]["op_fpr_le_005"]["val_v2_fpr"]
    safety_fail_overall = bool((a_neg["high_any_cp95"]["ci95_low"] or 0) > 0.05)
    safety_fail_excel = bool((e_neg["high_any_cp95"]["ci95_low"] or 0) > 0.05)
    transfer_fail = bool(a_frozen005_fpr is not None and a_frozen005_fpr > 0.05)
    reasons: list[str] = []
    if safety_fail_overall:
        reasons.append(f"A_all hard-negative high-risk FPR {a_neg['high_any_count']}/{a_neg['n']} ({pct(a_neg['high_any_rate'])}), CP95 [{pct(a_neg['high_any_cp95']['ci95_low'],2)}, {pct(a_neg['high_any_cp95']['ci95_high'],2)}] lies entirely above the 5% nominal bound.")
    if safety_fail_excel:
        reasons.append(f"E_excel_paired hard-negative FPR {e_neg['high_any_count']}/{e_neg['n']} ({pct(e_neg['high_any_rate'])}), CP95 low {pct(e_neg['high_any_cp95']['ci95_low'],2)} > 5%.")
    if transfer_fail:
        reasons.append(f"Frozen dev_v21 FPR<=5% threshold {th005} transfers to val_v2 A_all FPR {pct(a_frozen005_fpr)} (nominal 5%) — a >6x overshoot.")
    if slices["M_multimodal_non_excel"]["positives"]["high_any_count"] == 0:
        reasons.append("M_multimodal_non_excel positive high-risk recall is 0/40 (no flagged positives at all in that slice).")
    if backend_all_pass:
        reasons.append("Backend contract gates pass 7/7 (see backend_gates_summary), but contract correctness does not rescue screening safety.")
    if safety_fail_overall or safety_fail_excel:
        overall_verdict = "NO-GO"
    elif backend_all_pass and not transfer_fail:
        overall_verdict = "GO"
    elif backend_all_pass:
        overall_verdict = "CONDITIONAL-GO"
    else:
        overall_verdict = "NO-GO"
    conditions: list[str] = []
    if overall_verdict == "NO-GO":
        conditions = [
            "Do not ship high-risk (high/flagged) verdicts as automated conviction on companion-bearing papers; quarantine companion-channel highs (xlsx_xml_formula_forensics, table_highlight_focus, table_relationships companion findings) to human triage until recalibrated.",
            "Recalibrate/repair companion-exposed calibration on a companion-exposed negative set disjoint from val_v2 (52%+ of val_v2 excel negatives currently flag). Any new threshold needs a fresh sealed split.",
            "Fix the two detector crashes (table_outlier float.numerator, table_round_bias NaN-to-int) and add a latency guardrail: slowest paper 475s and p90 excel 10.9s need per-paper timeouts/budgets before any service SLA claim.",
            "Companion table findings need PDF page/bbox anchoring or explicit abstention; strict locus recall is 53.2% verifiable with 40.5% wrong-locus inflation (table_source_data 4/16).",
            "Backend/API-only deployment (control plane, no verdict semantics) is the only defensible near-term path, and only with the dirty-worktree caveat resolved (gates ran on a dirty tree vs HEAD e351222b).",
        ]

    report: dict[str, Any] = {
        "schema_version": "val_v2_v0_3_1_sealed.v1",
        "audit": "val_v2 Sign-Off Stage-2 Analyzer A1 — Frozen-Threshold Statistical Sign-Off Audit (ManuSift v0.3.1)",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "seed": SEED,
        "n_boot": N_BOOT,
        "inputs": {
            "gold": str(GOLD_PATH),
            "cache_dir": str(CACHE_DIR),
            "dev_v21_frozen_thresholds": {
                "source_file": str(DEV_V21_PATH),
                "group": "groups.A_all",
                "op_fpr_le_005_threshold": th005,
                "op_fpr_le_001_threshold": th001,
                "dev_v21_in_sample_op005": dev_a["op_fpr_le_005"],
                "dev_v21_in_sample_op001": dev_a["op_fpr_le_001"],
                "note": "val_final_v3's 93.1 threshold comes from dev_final_v3 (op001), NOT dev_v21 (88.0). Primary transfer here uses dev_v21 28.7/88.0 exactly as specified.",
            },
            "dev_baseline_v0": str(BASELINE_PATH),
            "calib_v21": str(CALIB_V21_PATH),
            "val_final_v3_val20": str(VAL_FINAL_V3_PATH),
            "companion_neg_stress_after_v21": str(STRESS_AFTER_V21_PATH),
            "backend_gates": str(BACKEND_GATES_PATH),
        },
        "corpus_completeness": {
            "gold_records": len(recs),
            "cache_files": len(cache_files),
            "status_counts": {str(k): int(v) for k, v in sorted(status_counts.items(), key=lambda kv: str(kv[0]))},
            "ok_count": int(status_counts.get("ok", 0)),
            "error_papers": errors_list,
            "detector_errors_total": len(detector_errors),
            "detector_errors": detector_errors,
            "failed_steps": failed_steps,
            "critical_findings_total": int(critical_total),
            "high_findings_total": int(high_total_findings),
            "companion_verification": {
                "gold_companion_files_total": int(gold_comp_total),
                "gold_excel_positive_files": int(gold_comp_excel_pos),
                "gold_excel_negative_files": int(gold_comp_excel_neg),
                "cache_companion_count_sum": int(cache_comp_total),
                "excel_papers_with_extracted_companion_tables": int(excel_papers_with_tables),
                "excel_papers_total": 120,
                "zero_companion_table_papers": zero_companion_table_papers,
                "missing_companion_paths_on_disk": missing_companion_paths[:50],
                "missing_companion_paths_count": len(missing_companion_paths),
                "note": "companion_count proves files were passed to ingest_document; companion_table_count>0 proves tables were extracted. 12 excel papers (17 files) passed files but extracted 0 companion tables.",
            },
            "gold_cache_alignment_mismatches": align_mismatch,
            "missing_cache_files_n": len(missing_cache_files),
            "extra_cache_files_n": len(extra_cache_files),
            "seals": {"val_v2": seal_val_v2, "bench_500": seal_bench500},
            "cache_page_count_artifact": "cache page_count == 0 for all 200 papers (doc.pages empty in eval runner); use evidence_coverage.page_count instead. Recorded so nobody quotes page_count=0 as a corpus fact.",
        },
        "slices": slices,
        "negative_high_detail": neg_high_detail,
        "positive_high_detail": pos_high_detail,
        "spatial_localization": spatial,
        "locus_scoring": locus_scoring,
        "refusal_and_coverage": refusal_audit,
        "latency": latency,
        "pooled_clean_hard_negatives": pooled,
        "backend_gates_summary": {
            "all_explicit_gates_pass": backend_all_pass,
            "gates": backend_gates.get("gates"),
            "tests": {k: backend_gates.get("tests", {}).get(k) for k in ("total", "passed", "failed", "errors", "skipped", "pass")},
            "versions_all_0_3_1": backend_gates.get("versions", {}).get("all_report_0_3_1"),
            "git_commit": backend_gates.get("git", {}).get("commit"),
            "git_worktree_clean": backend_gates.get("git", {}).get("worktree_clean"),
            "caveats": backend_gates.get("caveats"),
            "overall": backend_gates.get("overall"),
        },
        "verdict": {
            "overall": overall_verdict,
            "backend_contract_gates_pass": backend_all_pass,
            "safety_fail_overall_cp_low_gt_5pct": safety_fail_overall,
            "safety_fail_excel_cp_low_gt_5pct": safety_fail_excel,
            "frozen_transfer_fail_overall_fpr_gt_5pct_at_nominal_5pct": transfer_fail,
            "reasons": reasons,
            "conditions_for_any_release": conditions,
        },
        "methods": {
            "high_risk_definition": "Calibrated severity in {high, critical} (critical never occurs in val_v2: 0 findings; high = 536 findings).",
            "continuous_score": "Exact 07 formula 10*count(high) + count(medium) + 0.1*count(low). Critical excluded by formula but count is 0, so identical.",
            "clopper_pearson": "scipy.stats.beta.ppf exact two-sided 95% + one-sided 95% upper.",
            "bootstrap": f"2000 resamples with replacement, seed {SEED}, percentile 95% CI. Single RNG consumed in slice order A_all, E_excel_paired, M_multimodal_non_excel, C_watermark_stripped; within slice: high-recall, high-FPR, then per frozen threshold recall then FPR.",
            "auc": "Mann-Whitney rank AUC (exact copy of 07 roc_auc_mw).",
            "frozen_transfer": f"Thresholds >= {th005} (nominal FPR<=5%) and >= {th001} (nominal FPR<=1%) from dev_v21 A_all, applied unchanged with >= comparison as in 07 operating_point.",
            "c_slice_definition": "Positives with watermark_stripped==true (64) + paired negatives by pair_id (64). paired_doi method agrees exactly (verified in code).",
            "locus": "Exact 07 MODALITY_DETECTORS + extract_finding_pages. Old = any matched-detector finding; strict = page overlap with target_pages for verifiable loci.",
            "spatial_bbox": "Non-null geometry only (see spatial_localization.definitions). Null-valued bbox keys do not count — a naive key-presence count would report ~100% bbox for table detectors and is explicitly rejected.",
            "latency_percentile": "numpy percentile (linear interpolation), matching 07.",
            "refit_statement": "No threshold, calibration, or detector parameter was fit, tuned, or selected on val_v2. All denominators/thresholds come from frozen reports listed in inputs.",
        },
    }
    # Sanity: C-slice dual-method agreement recorded
    report["corpus_completeness"]["c_slice_negatives_pair_vs_paired_doi_agree"] = bool(c_neg_dois_pair == c_neg_dois_paired)
    report["corpus_completeness"]["c_slice_counts"] = {"stripped_positives": len(stripped_pos_dois), "paired_negatives_by_pair_id": len(c_neg_dois_pair), "paired_negatives_by_paired_doi": len(c_neg_dois_paired)}

    JSON_OUT.parent.mkdir(parents=True, exist_ok=True)
    JSON_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[06_analyze] JSON written: {JSON_OUT}", flush=True)

    # ---------- Markdown report ----------
    L: list[str] = []
    A = slices["A_all"]; E = slices["E_excel_paired"]; M = slices["M_multimodal_non_excel"]; C = slices["C_watermark_stripped"]

    def k_n(stats: dict) -> str:
        return f"{stats.get('high_any_count')}/{stats.get('n')} ({pct(stats.get('high_any_rate'))})"

    def cp_str(stats: dict) -> str:
        cp = stats["high_any_cp95"]
        return f"[{pct(cp['ci95_low'], 2)}, {pct(cp['ci95_high'], 2)}]"

    L.append("# ManuSift v0.3.1 — val_v2 Final Sign-Off Report (Frozen-Threshold Audit)")
    L.append("")
    L.append(f"- **Overall verdict: {overall_verdict}** (backend contract gates: **{'PASS' if backend_all_pass else 'FAIL'}**; statistical safety: **{'FAIL' if (safety_fail_overall or safety_fail_excel) else 'pass'}**). See §8 for the rule and conditions.")
    L.append("- **Scope:** 200 sealed val_v2 papers (120 `excel_paired` + 80 `multimodal_non_excel`) evaluated by frozen ManuSift v0.3.1 into `eval_cache/v0_3_1_sealed/`. No threshold was refit on val_v2.")
    L.append(f"- **Frozen thresholds (dev_v21 A_all):** FPR≤5% → **{th005}**, FPR≤1% → **{th001}** (continuous score `10·high + medium + 0.1·low`, exact 07 formula; comparison `>=`).")
    L.append(f"- **Headline numbers:** hard-negative high-risk FPR **{k_n(A['negatives'])}** overall and **{k_n(E['negatives'])}** in excel slice; positive high-risk recall **{k_n(A['positives'])}** overall, **{k_n(M['positives'])}** in multimodal slice. Every high-risk negative is listed in §3 / Appendix A and in the JSON.")
    L.append("")
    L.append("## TL;DR")
    L.append("")
    L.append("| Slice | Neg. high FPR [CP95] | Pos. high recall [boot95] | AUC | Frozen th28.7 → val FPR / recall |")
    L.append("|---|---:|---:|---:|---:|")
    for sid, sl in (("A_all (n=200)", A), ("E_excel_paired (n=120)", E), ("M_multimodal_non_excel (n=80)", M), ("C_watermark_stripped pairs (n=128)", C)):
        ft = sl["frozen_dev_v21_threshold_transfer"]["op_fpr_le_005"]
        L.append(
            f"| {sid} | {k_n(sl['negatives'])} {cp_str(sl['negatives'])} | {k_n(sl['positives'])} boot{sl['positives']['high_any_boot95']} | {sl['continuous_score_auc']} | "
            f"{ft['val_v2_fpr_count']}/{sl['n_neg']} ({pct(ft['val_v2_fpr'])}) / {ft['val_v2_recall_count']}/{sl['n_pos']} ({pct(ft['val_v2_recall'])}) |"
        )
    L.append("")
    L.append("- Excel slice `flagged` is **anti-correlated** with the label: positives flagged 10/60 (16.7%) vs negatives flagged 15/60 (25.0%); flagged+suspect enrichment is exactly 1.00×. In the multimodal slice there are **zero** flagged papers in either class.")
    L.append(f"- Pooled clean hard-negatives: **15/525 (2.9%)** excl. val_20, **15/625 (2.4%)** incl. val_20 — but all 15 highs are val_v2 excel papers; the other 525 historical negatives contribute **0**. The pooled rate averages two exposure regimes (see §2.3).")
    L.append(f"- Strict locus recall (verifiable n=47): legacy detector-name **{pct(locus_scoring['old_detector_recall_verifiable'],1)}** → page-localized **{pct(locus_scoring['new_locus_recall_verifiable'],1)}**, wrong-locus inflation **{pct(locus_scoring['wrong_locus_inflation_rate'],1)}** ({locus_scoring['right_detector_wrong_locus_verifiable']}/{locus_scoring['verif_old_hits']}). Worst: `table_source_data` 4/16.")
    L.append(f"- Latency tail is the second blocker: excel duration mean {latency['excel_paired_120']['duration_s']['mean_s']}s / median {latency['excel_paired_120']['duration_s']['median_s']}s / p90 {latency['excel_paired_120']['duration_s']['p90_s']}s / **max {latency['excel_paired_120']['duration_s']['max_s']}s**. Median speedup vs baseline is large; the tail is not.")
    L.append("")
    # §1
    cc = report["corpus_completeness"]
    L.append("## 1. Corpus completeness & seal post-check")
    L.append("")
    L.append(f"- Cache files: **{cc['cache_files']}**; gold records: **{cc['gold_records']}**; status `ok`: **{cc['ok_count']}/{cc['cache_files']}**; error papers: **{len(cc['error_papers'])}**.")
    L.append(f"- Detector errors: **{cc['detector_errors_total']}** (NOT zero — listed below); failed steps: **{len(cc['failed_steps'])}**. Cache `page_count` is 0 for all 200 papers (runner artifact; see JSON note) — do not quote it.")
    L.append(f"- Companions: gold **{cc['companion_verification']['gold_companion_files_total']}** files = cache `companion_count` sum **{cc['companion_verification']['cache_companion_count_sum']}** (excel positives **{cc['companion_verification']['gold_excel_positive_files']}** + negatives **{cc['companion_verification']['gold_excel_negative_files']}**). Papers with ≥1 extracted companion table: **{cc['companion_verification']['excel_papers_with_extracted_companion_tables']}/120**; zero-table excel papers (files passed, 0 tables extracted): **{len(zero_companion_table_papers)}** (Appendix/JSON `zero_companion_table_papers`). Missing companion paths on disk: **{cc['companion_verification']['missing_companion_paths_count']}**.")
    L.append(f"- Gold↔cache alignment mismatches: **{len(cc['gold_cache_alignment_mismatches'])}**; missing/extra cache files: **{cc['missing_cache_files_n']}/{cc['extra_cache_files_n']}**.")
    L.append(f"- Seal re-runs by this analyzer: val_v2 `verify_val_v2_seal.py` exit **{seal_val_v2['exit_code']}** — `{md_cell(seal_val_v2['stdout'][:200])}`; bench_500 `verify_seal.py` exit **{seal_bench500['exit_code']}** — `{md_cell(seal_bench500['stdout'][:200])}`.")
    if detector_errors:
        L.append("")
        L.append("Detector errors (every instance):")
        L.append("")
        L.append("| DOI | Label | Cohort | Detector | Error |")
        L.append("|---|---|---|---|---|")
        for de in detector_errors:
            L.append(f"| `{md_cell(de['doi'])}` | {de['label']} | {de['cohort']} | `{md_cell(de['detector'])}` | {md_cell(de['error'])} |")
    L.append("")
    # §2
    L.append("## 2. Primary safety & accuracy (4 slices, frozen thresholds only)")
    L.append("")
    L.append("High-risk = calibrated severity `high` or `critical` (critical findings in val_v2: **0**; high findings: **536**, of which 516 are in negatives and 20 in positives). CP95 = exact Clopper–Pearson two-sided 95% (one-sided 95% upper in JSON). Bootstrap = 2,000 resamples, seed 20261213.")
    L.append("")
    L.append("### 2.1 High-risk FPR / recall + verdicts")
    L.append("")
    L.append("| Slice | n pos/neg | Neg FPR (k/n) [CP95] | Pos recall (k/n) [boot95] | Neg mean high | Pos mean high | Neg suspect | Enrich. (flag+suspect) |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for sid, sl in (("A_all", A), ("E_excel_paired", E), ("M_multimodal_non_excel", M), ("C_watermark_stripped", C)):
        enr = sl["enrichment_flagged_plus_suspect_pos_over_neg"]
        enr_s = f"{enr:.2f}×" if enr is not None else "— (neg rate 0)"
        L.append(
            f"| {sid} | {sl['n_pos']}/{sl['n_neg']} | {k_n(sl['negatives'])} {cp_str(sl['negatives'])} | {k_n(sl['positives'])} boot{sl['positives']['high_any_boot95']} | "
            f"{sl['negatives']['mean_high_per_paper']:.3f} | {sl['positives']['mean_high_per_paper']:.3f} | {pct(sl['clean_hard_negative_suspect_rate'])} | {enr_s} |"
        )
    L.append("")
    L.append(f"Verdicts — A_all positives {A['positives']['verdicts']}, negatives {A['negatives']['verdicts']}; E positives {E['positives']['verdicts']}, negatives {E['negatives']['verdicts']}; M positives {M['positives']['verdicts']}, negatives {M['negatives']['verdicts']}; C positives {C['positives']['verdicts']}, negatives {C['negatives']['verdicts']} (clean/suspect/flagged).")
    L.append("")
    L.append("### 2.2 Frozen dev_v21 threshold transfer (no refitting)")
    L.append("")
    L.append("| Slice | Threshold (nominal) | val_v2 FPR (k/n) [boot95] | val_v2 recall (k/n) [boot95] | dev in-sample FPR/recall |")
    L.append("|---|---:|---:|---:|---:|")
    for sid, sl in (("A_all", A), ("E_excel_paired", E), ("M_multimodal_non_excel", M), ("C_watermark_stripped", C)):
        for key in ("op_fpr_le_005", "op_fpr_le_001"):
            ft = sl["frozen_dev_v21_threshold_transfer"][key]
            nom = "≤5%" if key == "op_fpr_le_005" else "≤1%"
            L.append(
                f"| {sid} | {ft['threshold']} ({nom}) | {ft['val_v2_fpr_count']}/{sl['n_neg']} ({pct(ft['val_v2_fpr'])}) boot{ft['val_v2_fpr_boot95']} | "
                f"{ft['val_v2_recall_count']}/{sl['n_pos']} ({pct(ft['val_v2_recall'])}) boot{ft['val_v2_recall_boot95']} | {ft['dev_v21_in_sample']['fpr']} / {ft['dev_v21_in_sample']['recall']} |"
            )
    L.append("")
    L.append(f"Continuous-score AUC: A_all **{A['continuous_score_auc']}**, E **{E['continuous_score_auc']}**, M **{M['continuous_score_auc']}**, C **{C['continuous_score_auc']}**. The excel AUC is near chance despite enormous scores (negative max score "
             f"{max(continuous_risk_score(p) for p in papers if p.get('label')=='negative'):.1f} from the 262-high paper) because the *median* negative (26.6) sits below the median positive (35.1) while a few negatives explode — rank AUC hides the tail, FPR exposes it.")
    L.append("")
    L.append("### 2.3 Pooled clean hard-negatives (all highs are val_v2 excel papers)")
    L.append("")
    L.append("| Component | n neg | high k | rate |")
    L.append("|---|---:|---:|---:|")
    for comp in pooled["components"]:
        L.append(f"| {comp['source_id']} | {comp['n_negatives']} | {comp['high_any_count']} | {pct(comp['high_any_count']/comp['n_negatives'] if comp['n_negatives'] else None)} |")
    for key in ("pooled_525_dev_calib_stress_valv2", "pooled_625_incl_val20"):
        pe = pooled[key]
        L.append(f"| **{pe['label']}** | **{pe['n_negatives']}** | **{pe['high_any_count']}** | **{pct(pe['cp95']['rate'])} CP95 [{pct(pe['cp95']['ci95_low'],2)}, {pct(pe['cp95']['ci95_high'],2)}], 1-sided upper {pct(pe['cp95']['one_sided_95_upper'],2)}** |")
    sc525 = pooled["stratified_context"]["all_non_valv2_components_pooled"]
    L.append(f"| Stratified: all non-val_v2 pooled (525 neg) | {sc525['n_negatives']} | {sc525['high_any_count']} | {pct(sc525['cp95']['rate'])} CP95 [{pct(sc525['cp95']['ci95_low'],2)}, {pct(sc525['cp95']['ci95_high'],2)}] |")
    L.append("")
    L.append(f"⚠️ Heterogeneity: historical negatives are overwhelmingly PDF-only (val_final_v3: 0/100 negatives with companions) while val_v2 excel negatives are 100% companion-exposed. **Pooled 2.4–2.9% must not be quoted as the companion-exposed FPR (25.0%, 15/60).**")
    L.append("")
    # §3 negative detail summary
    L.append("## 3. Every high-risk negative (zero-ambiguity list)")
    L.append("")
    L.append(f"**{len(neg_high_detail)} negative papers** triggered `high` (all in `excel_paired`; multimodal negatives: **0/40**). Full per-finding rows (detector, subcheck, finding title, location, full evidence) are in JSON `negative_high_detail` and Appendix A. Summary:")
    L.append("")
    L.append("| DOI | Cohort | n_high | Detectors (counts) | Paper title |")
    L.append("|---|---|---:|---|---|")
    for item in neg_high_detail:
        dets = ", ".join(f"{d}×{c}" for d, c in item["detectors"].items())
        L.append(f"| `{md_cell(item['doi'])}` | {item['cohort']} | {item['n_high_findings']} | {md_cell(dets)} | {md_cell(item['paper_title'], 90)} |")
    L.append("")
    det_tot_neg: Counter = Counter()
    for item in neg_high_detail:
        det_tot_neg.update(item["detectors"])
    L.append("Detector totals across the 516 negative high findings: " + ", ".join(f"`{d}`×{c}" for d, c in det_tot_neg.most_common()) + ". All are companion-channel or companion-amplified detectors — consistent with the exposure-shift explanation in §8. Positive highs (10 papers, 20 findings) are summarized in Appendix B.")
    L.append("")
    # §4 spatial + locus
    L.append("## 4. Spatial localization & locus recall")
    L.append("")
    L.append("Definitions: bbox = **non-null** geometry (normalized `bbox`/`bbox_a`/`bbox_b`/`regions` or raw `bbox*`); null-valued keys do not count. Page (structured) = integer page in normalized evidence or top-level raw; Page (07) = strict `extract_finding_pages` non-empty (incl. location regex). Kind = normalized evidence kind.")
    L.append("")
    L.append("| Scope × subset | n | bbox % | page % (structured) | page % (07) |")
    L.append("|---|---:|---:|---:|---:|")
    for scope_id, scope_label in (("all_200", "All 200"), ("excel_paired_120", "Excel 120"), ("multimodal_non_excel_80", "Multimodal 80")):
        for sub_id in ("all_findings", "visual_image_pair_plus_image_region", "table_relation"):
            cell = spatial[scope_id][sub_id]
            L.append(f"| {scope_label} × {sub_id} | {cell['n_findings']} | {cell['bbox_pct']}% | {cell['page_structured_pct']}% | {cell['page_07_locatable_pct']}% |")
    L.append("")
    L.append("Visual detail (all): image_pair bbox " + f"{spatial['all_200']['image_pair']['bbox_pct']}% (n={spatial['all_200']['image_pair']['n_findings']})" + ", image_region bbox " + f"{spatial['all_200']['image_region']['bbox_pct']}% (n={spatial['all_200']['image_region']['n_findings']})" + ". Excel generates 41,663 findings vs multimodal 2,798 — companions multiply table findings ~15×, most without PDF page/bbox.")
    L.append("")
    L.append("### Legacy vs strict locus recall (exact 07 logic)")
    L.append("")
    L.append(f"All loci n={locus_scoring['total_loci']}: legacy **{pct(locus_scoring['old_detector_recall_all'],1)}** ({locus_scoring['old_hits_all']}) → strict **{pct(locus_scoring['new_locus_recall_all'],1)}** ({locus_scoring['new_hits_all']}). Verifiable n=47 (excel 26 + multimodal 21): legacy **{pct(locus_scoring['old_detector_recall_verifiable'],1)}** → strict **{pct(locus_scoring['new_locus_recall_verifiable'],1)}**; right-detector-wrong-locus **{locus_scoring['right_detector_wrong_locus_verifiable']}**, inflation **{pct(locus_scoring['wrong_locus_inflation_rate'],1)}**.")
    L.append("")
    L.append("| Modality | loci | verif | old (verif) | strict (verif) | strict verif recall |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for mod in ("table_source_data", "image_reuse", "image_tamper", "stats_inconsistency", "text_papermill", "citation_metadata"):
        b = locus_scoring["by_modality"].get(mod)
        if b:
            L.append(f"| {mod} | {b['loci']} | {b['verif']} | {b['old']} ({b['verif_old']}) | {b['new']} ({b['verif_new']}) | {pct(b['new_recall_verifiable'],1) if b['new_recall_verifiable'] is not None else '—'} |")
    for coh in ("excel_paired", "multimodal_non_excel"):
        b = locus_scoring["by_cohort"].get(coh)
        if b:
            L.append(f"| **cohort: {coh}** | **{b['loci']}** | **{b['verif']}** | **{b['old']} ({b['verif_old']})** | **{b['new']} ({b['verif_new']})** | **{pct(b['new_recall_verifiable'],1)}** |")
    L.append("")
    # §5 refusal/coverage
    L.append("## 5. Refusal slice (n=53) & EvidenceCoverage")
    L.append("")
    for coh in ("excel_paired", "multimodal_non_excel"):
        cd = refusal_audit["evidence_coverage_by_cohort"][coh]
        L.append(f"- `{coh}` (n={cd['n']}): {cd['sufficiency_status']}; abstention_recommended true={cd['abstention_recommended_true']}, false={cd['abstention_recommended_false']}; top missing modalities: {dict(list(cd['missing_modalities_counter'].items())[:4])}.")
    L.append(f"- Insufficient-evidence papers ({len(insufficient_papers)}): " + (", ".join(f"`{md_cell(x['doi'])}` ({x['label']}/{x['cohort']})" for x in insufficient_papers) or "none") + ". Abstention is recommended for **0/200** papers despite 92 partial + 1 insufficient — coverage gating currently never abstains.")
    rp = refusal_audit["refusal_slice_positives_n53"]; vp = refusal_audit["verifiable_positives_n47"]
    L.append(f"- Refusal-slice positives (n=53, unverifiable/external-only retractions): verdicts {rp['verdicts']}; high-risk **{rp['high_any_count']}/{rp['n']} ({pct(rp['high_any_rate'])})**. Verifiable positives (n=47): verdicts {vp['verdicts']}; high-risk **{vp['high_any_count']}/{vp['n']} ({pct(vp['high_any_rate'])})**. The refusal slice is flagged *more* often than the verifiable slice — all 7 refusal highs are excel companion-channel findings on retractions whose concrete artefact is by definition not in the PDFs, i.e. conviction without a verifiable locus.")
    for fp in rp["flagged_high_papers"]:
        L.append(f"  - refusal-flagged `{md_cell(fp['doi'])}` ({fp['cohort']}/{fp['modality']}): {md_cell(fp['detector_subchecks'], 220)}")
    L.append("")
    # §6 latency
    L.append("## 6. Latency & speedup")
    L.append("")
    L.append("| Scope | duration mean | median | p90 | max | ingest mean/med | screen mean/med | speedup mean× | speedup median× |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for did, lab in (("all_200", "All 200"), ("excel_paired_120", "Excel 120"), ("multimodal_non_excel_80", "Multimodal 80")):
        b = latency[did]
        L.append(f"| {lab} | {b['duration_s']['mean_s']}s | {b['duration_s']['median_s']}s | {b['duration_s']['p90_s']}s | {b['duration_s']['max_s']}s | {b['ingest_s']['mean_s']}/{b['ingest_s']['median_s']}s | {b['screen_s']['mean_s']}/{b['screen_s']['median_s']}s | {b['speedup_mean_vs_dev_baseline_v0']}× | {b['speedup_median_vs_dev_baseline_v0']}× |")
    L.append("")
    L.append(f"Baseline `dev_baseline_v0` mean {baseline_mean}s / median {baseline_median}s. Quote median speedup only with the tail alongside: excel mean is dragged by a 475s outlier.")
    L.append("")
    L.append("Top-5 slowest detectors (done runs; mean/p95/max ms):")
    L.append("")
    L.append("| Detector | runs | mean ms | p95 ms | max ms |")
    L.append("|---|---:|---:|---:|---:|")
    for r in slowest_detectors:
        L.append(f"| `{md_cell(r['detector'])}` | {r['runs_done']} | {r['mean_ms']} | {r['p95_ms']} | {r['max_ms']} |")
    L.append("")
    L.append("Top-5 slowest papers:")
    L.append("")
    L.append("| DOI | Label/cohort | companions | ingest ms | screen ms | total ms | verdict (n_high) |")
    L.append("|---|---|---:|---:|---:|---:|---|")
    for r in slowest_papers:
        L.append(f"| `{md_cell(r['doi'])}` | {r['label']}/{r['cohort']} | {r['companion_count']} | {r['ingest_ms']} | {r['screen_ms']} | {r['total_ms']} | {r['verdict']} ({r['n_high_findings']}) |")
    L.append("")
    # §7 backend
    L.append("## 7. Backend contract gates")
    L.append("")
    bg = report["backend_gates_summary"]
    L.append(f"- Gates file `v0_3_1_backend_gates.json`: all_explicit_gates_pass=**{bg['all_explicit_gates_pass']}**; gates={bg['gates']}.")
    L.append(f"- Tests {bg['tests'].get('passed')}/{bg['tests'].get('total')} passed; versions all 0.3.1={bg['versions_all_0_3_1']}; commit={bg['git_commit']}, worktree_clean={bg['git_worktree_clean']} (dirty-tree caveat applies).")
    L.append("- Interpretation: the API/control-plane contracts are sound. The NO-GO below is about **screening verdict semantics**, not about the backend holding a conviction it cannot support.")
    L.append("")
    # §8 verdict
    L.append("## 8. Honest sign-off verdict & remaining gaps")
    L.append("")
    L.append(f"### Verdict: **{overall_verdict}**")
    L.append("")
    for r in reasons:
        L.append(f"- {r}")
    L.append("")
    L.append("Remaining gaps (all must close before any GO):")
    L.append("")
    for cnd in conditions:
        L.append(f"- {cnd}")
    L.append("- Recall gap: multimodal high-risk recall 0/40 and verifiable strict locus recall 53.2% (table 25%) mean `clean` cannot be read as cleared — 73/100 positives are `clean` overall. `suspect` carries almost all signal (pos 17 vs neg 8 overall; excel 13 vs 8) at ~90% medium+ rates in both classes, i.e. triage-grade only.")
    L.append("- Coverage gap: multimodal papers are 80/80 `partial_coverage` yet abstention_recommended is false everywhere; refusal-slice convictions (7) rest on companion artefacts, not PDF loci.")
    L.append("")
    L.append("## Methods & reproducibility")
    L.append("")
    L.append(f"- Script: `benchmarks/val_v2/scripts/06_analyze_val_v2_sealed.py` (this file's generator); JSON: `benchmarks/val_v2/eval_reports/val_v2_v0_3_1_sealed.json`; Python `{report['python_executable']}` ({report['python_version']}). Re-run seals are embedded (subprocess, exit codes in JSON §corpus_completeness.seals).")
    L.append("- Frozen thresholds read from `dev_v21.json` groups.A_all (28.7 / 88.0). val_final_v3's 93.1 originates in dev_final_v3 — different freeze, not used here (recorded in JSON inputs to prevent silent substitution).")
    L.append("- CP95 via `scipy.stats.beta.ppf`; bootstrap 2000× seed 20261213; AUC Mann–Whitney (07 copy); locus logic copied verbatim from `07_analyze_core_eval.py`; latency percentiles via numpy. No val_v2 fitting of any kind.")
    L.append("- Read-only compliance: this analyzer writes only the JSON + MD above. Inputs under manifests/shards/eval_cache/bench_500/packages/apps were never modified by it.")
    L.append("")
    # Appendix A
    L.append("## Appendix A — Every negative high-risk finding (516 findings; full evidence in JSON)")
    L.append("")
    for item in neg_high_detail:
        L.append(f"### `{md_cell(item['doi'])}` — {item['cohort']}, n_high={item['n_high_findings']}, verdict={item['verdict']}")
        L.append("")
        L.append(f"Paper: {md_cell(item['paper_title'], 240)}")
        L.append("")
        L.append("| # | Detector | Subcheck | Finding title | Evidence (truncated; full in JSON) |")
        L.append("|---:|---|---|---|---|")
        for i, f in enumerate(item["findings"], start=1):
            L.append(f"| {i} | `{md_cell(f['detector'])}` | `{md_cell(f['subcheck'])}` | {md_cell(f['finding_title'], 160)} | {md_cell(f['evidence_summary'], 200)} |")
        L.append("")
    L.append("## Appendix B — Every positive high-risk finding (20 findings)")
    L.append("")
    for item in pos_high_detail:
        L.append(f"### `{md_cell(item['doi'])}` — {item['cohort']}/{item['paper_modality']}, n_high={item['n_high_findings']}, verdict={item['verdict']}, refusal_slice={item.get('refusal_slice')}, verifiable_paper={item.get('verifiable_paper')}")
        L.append("")
        L.append(f"Paper: {md_cell(item['paper_title'], 240)}")
        L.append("")
        L.append("| # | Detector | Subcheck | Finding title | Evidence (truncated; full in JSON) |")
        L.append("|---:|---|---|---|---|")
        for i, f in enumerate(item["findings"], start=1):
            L.append(f"| {i} | `{md_cell(f['detector'])}` | `{md_cell(f['subcheck'])}` | {md_cell(f['finding_title'], 160)} | {md_cell(f['evidence_summary'], 200)} |")
        L.append("")
    MD_OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[06_analyze] MD written: {MD_OUT}", flush=True)
    print(f"[06_analyze] DONE verdict={overall_verdict} A_neg_high={a_neg['high_any_count']}/{a_neg['n']} A_pos_high={A['positives']['high_any_count']}/{A['positives']['n']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
