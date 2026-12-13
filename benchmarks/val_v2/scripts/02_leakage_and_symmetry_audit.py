"""val_v2 Stage-2 M1 step 2: 1:1 companion-Excel symmetry + 4-group
shortcut-leakage audit.

Reads benchmarks/val_v2/manifests/corpus_manifest.json (from 01_merge...).
Writes benchmarks/val_v2/manifests/leakage_audit.json.
Never runs any ManuSift detector on val_v2; reads only manifest fields.

Symmetry: pos.has_tabular_companion == neg.has_tabular_companion per pair,
plus companion count/byte distributions (pos vs neg) in excel_paired.

Leakage classifiers (pure surface/metadata features, sklearn):
  features: log_bytes=log1p(pdf bytes), page_count, embedded_images,
    avg_chars_per_page, producer_len=len(metadata.producer),
    creator_len=len(metadata.creator), year,
    journal_freq = global corpus frequency of the record's journal
    (count/200, case-insensitive), has_tabular_companion (0/1),
    companion_count, log_companion_bytes=log1p(sum companion bytes),
    red_stamp_max_ratio, title_has_retracted (0/1, from PDF metadata
    title+subject), first_pages_retraction_keyword (0/1).
  models: Pipeline(StandardScaler, LogisticRegression(max_iter=1000))
          and RandomForestClassifier(n_estimators=300, min_samples_leaf=2,
          random_state=42, n_jobs=-1)
  CV: 5-fold StratifiedKFold(shuffle=True, random_state=42) out-of-fold AUC
      and LeaveOneOut AUC (predict on the held-out paper each fold).
Groups: A all pairs; E excel_paired only; M multimodal_non_excel only;
        C watermark_stripped positives vs their paired negatives
        (producer_len univariate AUC reported per group, incl. C).
Gate: a group/model/CV AUC >= 0.60 is LEAK_SUSPECT (target < 0.60).
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import LeaveOneOut, StratifiedKFold, cross_val_predict
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(r"D:\ManuSift")
VAL = ROOT / "benchmarks" / "val_v2"
CORPUS = VAL / "manifests" / "corpus_manifest.json"
OUT = VAL / "manifests" / "leakage_audit.json"

SEED = 42
GATE_AUC = 0.60
WM_RE = re.compile(r"\b(retracted|withdrawn)\b", re.I)

FEATURES = [
    "log_bytes", "page_count", "embedded_images", "avg_chars_per_page",
    "producer_len", "creator_len", "year", "journal_freq",
    "has_tabular_companion", "companion_count", "log_companion_bytes",
    "red_stamp_max_ratio", "title_has_retracted", "first_pages_retraction_keyword",
]


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def auc_rank(y: np.ndarray, s: np.ndarray) -> float:
    """Exact ROC-AUC via Mann-Whitney with tie correction (constant -> 0.5)."""
    y = np.asarray(y)
    s = np.asarray(s, dtype=float)
    n_pos = int((y == 1).sum())
    n_neg = int((y == 0).sum())
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    if np.all(s == s[0]):
        return 0.5
    order = np.argsort(s, kind="mergesort")
    ranks = np.empty(len(s), dtype=float)
    sorted_s = s[order]
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and sorted_s[j + 1] == sorted_s[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    rank_sum_pos = ranks[y == 1].sum()
    return float((rank_sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def safe_auc(y: np.ndarray, s: np.ndarray) -> float | None:
    if len(np.unique(y)) < 2:
        return None
    try:
        return float(roc_auc_score(y, s))
    except Exception:
        a = auc_rank(y, s)
        return round(a, 4) if a == a else None


def feature_row(rec: dict, journal_freq: dict[str, float]) -> dict[str, float]:
    meta = rec.get("metadata") or {}
    comps = rec.get("companion_files") or []
    comp_bytes = sum(int(c.get("bytes") or 0) for c in comps)
    title_str = f"{meta.get('title', '') or ''} {meta.get('subject', '') or ''}"
    if rec.get("title_has_retracted") is not None:
        thr = 1.0 if rec.get("title_has_retracted") else 0.0
    else:
        thr = 1.0 if WM_RE.search(title_str) else 0.0
    year = rec.get("year")
    return {
        "log_bytes": math.log1p(max(0, int(rec.get("bytes") or 0))),
        "page_count": float(rec.get("page_count") or 0),
        "embedded_images": float(rec.get("embedded_images") or 0),
        "avg_chars_per_page": float(rec.get("avg_chars_per_page") or 0.0),
        "producer_len": float(len(str(meta.get("producer") or ""))),
        "creator_len": float(len(str(meta.get("creator") or ""))),
        "year": float(year) if year else float("nan"),
        "journal_freq": float(journal_freq.get(str(rec.get("journal") or "").strip().lower(), 0.0)),
        "has_tabular_companion": 1.0 if rec.get("has_tabular_companion") else 0.0,
        "companion_count": float(len(comps)),
        "log_companion_bytes": math.log1p(max(0, comp_bytes)),
        "red_stamp_max_ratio": float(rec.get("red_stamp_max_ratio") or 0.0),
        "title_has_retracted": thr,
        "first_pages_retraction_keyword": 1.0 if rec.get("first_pages_retraction_keyword") else 0.0,
    }


def build_xy(records: list[dict], y: np.ndarray,
             journal_freq: dict[str, float]) -> tuple[np.ndarray, list[str]]:
    rows = [feature_row(r, journal_freq) for r in records]
    X = np.array([[row[f] for f in FEATURES] for row in rows], dtype=float)
    # median-impute NaNs (year)
    for c in range(X.shape[1]):
        col = X[:, c]
        if np.isnan(col).any():
            med = float(np.nanmedian(col)) if not np.isnan(col).all() else 0.0
            X[np.isnan(col), c] = med
    return X, list(FEATURES)


def make_models() -> dict[str, Any]:
    return {
        "logistic_regression": Pipeline([
            ("scaler", StandardScaler()),
            ("lr", LogisticRegression(max_iter=1000, C=1.0, solver="lbfgs")),
        ]),
        "random_forest": RandomForestClassifier(
            n_estimators=300, min_samples_leaf=2, random_state=SEED, n_jobs=-1),
    }


def evaluate(records: list[dict], journal_freq: dict[str, float]) -> dict[str, Any]:
    y = np.array([1 if str(r.get("label")) == "positive" or r.get("label_int") == 1 else 0
                  for r in records], dtype=int)
    X, names = build_xy(records, y, journal_freq)
    n_pos = int((y == 1).sum())
    n_neg = int((y == 0).sum())

    univariate: dict[str, Any] = {}
    for c, name in enumerate(names):
        col = X[:, c]
        a = auc_rank(y, col)
        univariate[name] = {
            "auc": round(float(a), 4) if a == a else None,
            "abs_deviation_from_0.5": round(abs(float(a) - 0.5), 4) if a == a else None,
            "flag_gt_065": bool(a == a and a > 0.65),
            "flag_lt_035_reversed": bool(a == a and a < 0.35),
            "mean_pos": round(float(col[y == 1].mean()), 4) if n_pos else None,
            "mean_neg": round(float(col[y == 0].mean()), 4) if n_neg else None,
            "median_pos": round(float(np.median(col[y == 1])), 4) if n_pos else None,
            "median_neg": round(float(np.median(col[y == 0])), 4) if n_neg else None,
        }

    results: dict[str, Any] = {}
    skf = StratifiedKFold(n_splits=5, shuffle=True, random_state=SEED)
    for model_name, model in make_models().items():
        # 5-fold OOF
        oof = np.full(len(y), np.nan)
        fold_aucs = []
        for tr_idx, te_idx in skf.split(X, y):
            m = make_models()[model_name]
            m.fit(X[tr_idx], y[tr_idx])
            if hasattr(m, "predict_proba"):
                p = m.predict_proba(X[te_idx])[:, 1]
            else:  # pragma: no cover
                p = m.predict(X[te_idx]).astype(float)
            oof[te_idx] = p
            fold_aucs.append(auc_rank(y[te_idx], p))
        auc_5fold = auc_rank(y, oof)
        # LOO
        loo_model = make_models()[model_name]
        loo_pred = cross_val_predict(loo_model, X, y, cv=LeaveOneOut(),
                                     method="predict_proba", n_jobs=-1)[:, 1]
        auc_loo = auc_rank(y, loo_pred)
        results[model_name] = {
            "cv5_oof_auc": round(float(auc_5fold), 4),
            "cv5_fold_aucs": [round(float(a), 4) for a in fold_aucs],
            "cv5_fold_auc_mean": round(float(np.mean(fold_aucs)), 4),
            "loo_auc": round(float(auc_loo), 4),
            "max_auc": round(float(max(auc_5fold, auc_loo)), 4),
            "gate_lt_060": bool(auc_5fold < GATE_AUC and auc_loo < GATE_AUC),
        }
        print(f"  {model_name}: cv5={auc_5fold:.4f} loo={auc_loo:.4f}", flush=True)

    all_aucs = [results[m][k] for m in results for k in ("cv5_oof_auc", "loo_auc")]
    worst_feature = max(
        ((abs(v["auc"] - 0.5), k, v["auc"]) for k, v in univariate.items() if v["auc"] is not None),
        default=None)
    return {
        "n_pos": n_pos, "n_neg": n_neg, "n_total": int(len(y)),
        "features": names,
        "models": results,
        "max_model_auc": round(float(max(all_aucs)), 4) if all_aucs else None,
        "gate": {
            "target": "all model AUCs (LR/RF x CV5/LOO) < 0.60",
            "pass_lt_060": bool(all_aucs and max(all_aucs) < GATE_AUC),
            "verdict": "PASS" if (all_aucs and max(all_aucs) < GATE_AUC) else "LEAK_SUSPECT",
            "worst_univariate_feature": worst_feature[1] if worst_feature else None,
            "worst_univariate_auc": worst_feature[2] if worst_feature else None,
        },
        "univariate_auc": univariate,
        "producer_len_univariate_auc": univariate.get("producer_len", {}).get("auc"),
        "creator_len_univariate_auc": univariate.get("creator_len", {}).get("auc"),
    }


def dist_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    arr = np.array(values, dtype=float)
    return {
        "count": int(len(values)),
        "total": int(arr.sum()) if float(arr.sum()).is_integer() else round(float(arr.sum()), 4),
        "mean": round(float(arr.mean()), 4),
        "median": round(float(np.median(arr)), 4),
        "min": round(float(arr.min()), 4),
        "max": round(float(arr.max()), 4),
        "std": round(float(arr.std()), 4),
        "percentiles_25_75": [round(float(np.percentile(arr, 25)), 4),
                              round(float(np.percentile(arr, 75)), 4)],
    }


def main() -> int:
    t0 = time.time()
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    positives = corpus["positives"]
    negatives = corpus["negatives"]
    pairs = corpus.get("pairs") or []
    neg_by_posdoi = {str(n.get("pos_doi") or "").lower(): n for n in negatives}

    # ---- symmetry ----
    pair_rows = []
    sym_ok = 0
    for p in positives:
        n = neg_by_posdoi.get(str(p.get("doi") or "").lower())
        if n is None:
            pair_rows.append({"pair_id": p.get("pair_id"), "pos_doi": p.get("doi"),
                              "status": "MISSING_NEGATIVE"})
            continue
        ok = bool(p.get("has_tabular_companion")) == bool(n.get("has_tabular_companion"))
        sym_ok += int(ok)
        pair_rows.append({
            "pair_id": p.get("pair_id"), "cohort": p.get("cohort"),
            "pos_doi": p.get("doi"), "neg_doi": n.get("doi"),
            "pos_has_tabular_companion": bool(p.get("has_tabular_companion")),
            "neg_has_tabular_companion": bool(n.get("has_tabular_companion")),
            "symmetric": ok,
            "pos_companion_count": len(p.get("companion_files") or []),
            "neg_companion_count": len(n.get("companion_files") or []),
            "pos_companion_bytes": sum(int(c.get("bytes") or 0) for c in (p.get("companion_files") or [])),
            "neg_companion_bytes": sum(int(c.get("bytes") or 0) for c in (n.get("companion_files") or [])),
        })
    symmetry_rate = sym_ok / len(positives) if positives else 0.0

    def cohort_dist(recs: list[dict], label: str) -> dict[str, Any]:
        counts = [len(r.get("companion_files") or []) for r in recs]
        per_paper_bytes = [sum(int(c.get("bytes") or 0) for c in (r.get("companion_files") or []))
                           for r in recs]
        file_bytes = [int(c.get("bytes") or 0) for r in recs for c in (r.get("companion_files") or [])]
        return {
            "label": label, "n_papers": len(recs),
            "papers_with_companions": sum(1 for c in counts if c > 0),
            "companion_file_count_per_paper": dist_stats([float(c) for c in counts]),
            "companion_file_count_total": int(sum(counts)),
            "companion_bytes_per_paper": dist_stats([float(b) for b in per_paper_bytes]),
            "companion_bytes_total": int(sum(per_paper_bytes)),
            "companion_bytes_per_file": dist_stats([float(b) for b in file_bytes]),
        }

    excel_pos = [p for p in positives if p.get("cohort") == "excel_paired"]
    excel_neg = [n for n in negatives if n.get("cohort") == "excel_paired"]
    mm_pos = [p for p in positives if p.get("cohort") == "multimodal_non_excel"]
    mm_neg = [n for n in negatives if n.get("cohort") == "multimodal_non_excel"]

    # ---- journal frequency (global corpus, 200 papers) ----
    journal_counter = Counter(str(r.get("journal") or "").strip().lower()
                              for r in positives + negatives)
    total_papers = len(positives) + len(negatives)
    journal_freq = {j: c / total_papers for j, c in journal_counter.items()}

    # ---- groups ----
    def paired_records(filt) -> list[dict]:
        recs = []
        for p in positives:
            if not filt(p):
                continue
            n = neg_by_posdoi.get(str(p.get("doi") or "").lower())
            if n is None:
                continue
            recs.append(p)
            recs.append(n)
        return recs

    groups: dict[str, Any] = {}
    group_defs = [
        ("A_all", "Group A: all 100 positives vs 100 paired negatives",
         paired_records(lambda p: True)),
        ("E_excel_paired", "Group E: excel_paired cohort only (60 pos vs 60 neg)",
         paired_records(lambda p: p.get("cohort") == "excel_paired")),
        ("M_multimodal_non_excel", "Group M: multimodal_non_excel cohort only (40 pos vs 40 neg)",
         paired_records(lambda p: p.get("cohort") == "multimodal_non_excel")),
        ("C_watermark_stripped", "Group C: watermark_stripped positives vs their paired negatives",
         paired_records(lambda p: bool(p.get("watermark_stripped")))),
    ]
    for key, title, recs in group_defs:
        print(f"[{key}] n={len(recs)} evaluating...", flush=True)
        res = evaluate(recs, journal_freq)
        res["title"] = title
        if key == "C_watermark_stripped":
            res["note"] = ("check whether metadata sanitization eliminated the producer_len leak: "
                           "see producer_len_univariate_auc + producer_len mean_pos/mean_neg; "
                           "final PDFs have producer/creator cleared uniformly in step 01")
            # producer/creator string detail for stripped positives vs paired negs
            spos = [r for r in recs if str(r.get("label")) == "positive"]
            sneg = [r for r in recs if str(r.get("label")) == "negative"]

            def prod_stats(rr: list[dict]) -> dict[str, Any]:
                prods = [str(((x.get("metadata") or {}).get("producer") or "")) for x in rr]
                creators = [str(((x.get("metadata") or {}).get("creator") or "")) for x in rr]
                return {"n": len(rr),
                        "producer_empty": sum(1 for x in prods if not x.strip()),
                        "creator_empty": sum(1 for x in creators if not x.strip()),
                        "producer_len_mean": round(float(np.mean([len(x) for x in prods])), 4) if prods else None,
                        "creator_len_mean": round(float(np.mean([len(x) for x in creators])), 4) if creators else None,
                        "top_producers": Counter(prods).most_common(5),
                        "top_creators": Counter(creators).most_common(5)}
            res["producer_creator_detail"] = {"positives_watermark_stripped": prod_stats(spos),
                                              "paired_negatives": prod_stats(sneg)}
        groups[key] = res

    all_pass = bool(symmetry_rate == 1.0 and all(
        g["gate"]["pass_lt_060"] for g in groups.values()))

    out = {
        "schema_version": "val_v2_leakage_audit.v1",
        "generated_by": "02_leakage_and_symmetry_audit.py (ManuSift v0.3.1 val_v2 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "counts": {"positives": len(positives), "negatives": len(negatives),
                   "pairs": len(pairs), "papers": total_papers},
        "symmetry": {
            "pair_level_companion_parity": {
                "pairs_symmetric": sym_ok, "pairs_total": len(positives),
                "rate": round(float(symmetry_rate), 4),
                "all_100pct": bool(symmetry_rate == 1.0),
                "mismatches": [r for r in pair_rows if not r.get("symmetric")],
                "pairs_detail": pair_rows,
            },
            "excel_paired_cohort": {
                "positives": cohort_dist(excel_pos, "positive"),
                "negatives": cohort_dist(excel_neg, "negative"),
            },
            "multimodal_non_excel_cohort": {
                "positives": cohort_dist(mm_pos, "positive"),
                "negatives": cohort_dist(mm_neg, "negative"),
            },
            "all_cohorts": {
                "positives": cohort_dist(positives, "positive"),
                "negatives": cohort_dist(negatives, "negative"),
            },
        },
        "leakage_method": {
            "features": FEATURES,
            "feature_definitions": {
                "log_bytes": "log1p(final PDF bytes)",
                "page_count": "final audit page_count",
                "embedded_images": "final audit embedded image count",
                "avg_chars_per_page": "final audit avg_chars_per_page",
                "producer_len": "len(final PDF metadata.producer); 0 for all after uniform hygiene (step 01)",
                "creator_len": "len(final PDF metadata.creator); 0 for all after uniform hygiene (step 01)",
                "year": "publication year (median-imputed within slice if missing)",
                "journal_freq": "global corpus (200 papers) frequency of journal, case-insensitive",
                "has_tabular_companion": "1/0 from record",
                "companion_count": "len(companion_files)",
                "log_companion_bytes": "log1p(sum companion bytes)",
                "red_stamp_max_ratio": "final audit red_stamp_max_ratio",
                "title_has_retracted": "1/0 retracted|withdrawn in final PDF metadata title+subject",
                "first_pages_retraction_keyword": "1/0 final audit flag",
            },
            "models": {
                "logistic_regression": "Pipeline(StandardScaler, LogisticRegression(max_iter=1000, C=1.0, lbfgs))",
                "random_forest": "RandomForestClassifier(n_estimators=300, min_samples_leaf=2, random_state=42, n_jobs=-1)",
            },
            "cv": "StratifiedKFold(5, shuffle=True, random_state=42) OOF AUC + LeaveOneOut AUC; "
                  "AUC via sklearn roc_auc_score on OOF/LOO probabilities (constant scores -> 0.5)",
            "seed": SEED,
            "gate": "PASS iff every model AUC (LR/RF x CV5/LOO) < 0.60; else LEAK_SUSPECT",
            "journal_freq_global_top": journal_counter.most_common(10),
        },
        "groups": groups,
        "group_summary": {
            k: {"n_pos": v["n_pos"], "n_neg": v["n_neg"],
                "logistic_regression_cv5": v["models"]["logistic_regression"]["cv5_oof_auc"],
                "logistic_regression_loo": v["models"]["logistic_regression"]["loo_auc"],
                "random_forest_cv5": v["models"]["random_forest"]["cv5_oof_auc"],
                "random_forest_loo": v["models"]["random_forest"]["loo_auc"],
                "max_model_auc": v["max_model_auc"],
                "producer_len_univariate_auc": v["producer_len_univariate_auc"],
                "verdict": v["gate"]["verdict"]}
            for k, v in groups.items()
        },
        "all_groups_pass_lt_060_and_symmetry_100pct": all_pass,
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    write_json_atomic(OUT, out)
    print(f"symmetry {sym_ok}/{len(positives)} = {symmetry_rate:.4f}", flush=True)
    for k, v in groups.items():
        print(f"{k}: pos={v['n_pos']} neg={v['n_neg']} maxAUC={v['max_model_auc']} "
              f"producer_len_auc={v['producer_len_univariate_auc']} verdict={v['gate']['verdict']}", flush=True)
    print(f"ALL_PASS={all_pass} elapsed={out['elapsed_seconds']}s", flush=True)
    # Audit completed successfully either way; the PASS/LEAK_SUSPECT verdict
    # lives in leakage_audit.json (mirrors bench_500 03_leakage_audit.py).
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
