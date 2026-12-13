"""Stage-2 M1 step 2: shortcut-leakage audit with minimal metadata features.

Reads benchmarks/bench_500/manifests/corpus_manifest.json (from 02_merge_dedupe.py).
Writes benchmarks/bench_500/manifests/leakage_audit.json. Stdlib + numpy only.

Features (exactly the minimal set):
  year, log_pages, log_bytes, first2_retract_hits, title_has_retracted,
  producer_len, creator_len, meta_title_nonempty, top15_journal_onehot

Model: L2-logistic regression implemented in pure numpy (IRLS/Newton,
lambda=1.0 on weights, intercept unpenalized, features standardized on the
training fold). Evaluation: stratified 5-fold CV (seed 20261212), out-of-fold
(OOF) ROC-AUC (exact Mann-Whitney with tie correction), plus 95% bootstrap
CI (B=2000, stratified-by-label resampling of OOF predictions).

Groups:
  A: all 500 positives vs their 500 paired negatives
  B: watermark_stripped==False positives (natural, no pikepdf strip) vs paired negs
  C: watermark_stripped==True positives (lossless pikepdf strip) vs paired negs

Gates (per task): a group is LEAK_SUSPECT if full-model AUC > 0.60 OR any
single-feature AUC > 0.65 or < 0.35 (reversed shortcut). For every group a
"desensitized" model dropping the four PDF-metadata features
(title_has_retracted, producer_len, creator_len, meta_title_nonempty) is
re-run so the metadata contribution can be quantified. The script NEVER
modifies any PDF.
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
CORPUS = BENCH / "manifests" / "corpus_manifest.json"
OUT = BENCH / "manifests" / "leakage_audit.json"

SEED = 20261212
LAMBDA = 1.0
N_FOLDS = 5
N_BOOT = 2000
META_FEATURES = ["title_has_retracted", "producer_len", "creator_len",
                 "meta_title_nonempty"]
BASE_FEATURES = ["year", "log_pages", "log_bytes", "first2_retract_hits"]
WM_RE = re.compile(r"\b(retracted|withdrawn)\b", re.I)


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def auc_rank(y: np.ndarray, s: np.ndarray) -> float:
    """Exact ROC-AUC via Mann-Whitney U with average ranks for ties."""
    y = np.asarray(y)
    s = np.asarray(s, dtype=float)
    n_pos = int((y == 1).sum())
    n_neg = int((y == 0).sum())
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    order = np.argsort(s, kind="mergesort")
    ranks = np.empty(len(s), dtype=float)
    sorted_s = s[order]
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and sorted_s[j + 1] == sorted_s[i]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0  # 1-based average rank
        ranks[order[i:j + 1]] = avg_rank
        i = j + 1
    rank_sum_pos = ranks[y == 1].sum()
    return float((rank_sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def fit_logistic(X: np.ndarray, y: np.ndarray, lam: float = LAMBDA,
                 max_iter: int = 100) -> tuple[np.ndarray, float]:
    """Newton/IRLS logistic regression with L2 on weights (not intercept)."""
    n, d = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    beta = np.zeros(d + 1)
    pen = np.diag([0.0] + [lam] * d)
    for _ in range(max_iter):
        z = Xb @ beta
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))
        W = p * (1.0 - p)
        grad = Xb.T @ (y - p) - pen @ beta
        hess = (Xb * W[:, None]).T @ Xb + pen
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(hess, grad, rcond=None)[0]
        beta = beta + step
        if np.max(np.abs(step)) < 1e-8:
            break
    return beta[1:], float(beta[0])


def predict(X: np.ndarray, w: np.ndarray, b: float) -> np.ndarray:
    z = X @ w + b
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def stratified_folds(y: np.ndarray, k: int, seed: int) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    folds: list[list[int]] = [[] for _ in range(k)]
    for cls in (0, 1):
        idx = np.where(y == cls)[0].tolist()
        rng.shuffle(idx)
        for i, ix in enumerate(idx):
            folds[i % k].append(ix)
    return [np.array(sorted(f)) for f in folds]


def cv_oof_auc(X: np.ndarray, y: np.ndarray) -> tuple[float, np.ndarray, list[float]]:
    folds = stratified_folds(y, N_FOLDS, SEED)
    oof = np.full(len(y), np.nan)
    fold_aucs = []
    all_idx = np.arange(len(y))
    for f in range(N_FOLDS):
        te = folds[f]
        tr = np.setdiff1d(all_idx, te)
        mu = X[tr].mean(axis=0)
        sd = X[tr].std(axis=0)
        sd = np.where(sd < 1e-12, 1.0, sd)
        Xtr = (X[tr] - mu) / sd
        Xte = (X[te] - mu) / sd
        w, b = fit_logistic(Xtr, y[tr].astype(float))
        pred = predict(Xte, w, b)
        oof[te] = pred
        fold_aucs.append(auc_rank(y[te], pred))
    return auc_rank(y, oof), oof, fold_aucs


def bootstrap_ci(y: np.ndarray, scores: np.ndarray, seed: int = SEED,
                 n_boot: int = N_BOOT) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    pos_idx = np.where(y == 1)[0]
    neg_idx = np.where(y == 0)[0]
    aucs = []
    for _ in range(n_boot):
        samp = np.concatenate([
            rng.choice(pos_idx, size=len(pos_idx), replace=True),
            rng.choice(neg_idx, size=len(neg_idx), replace=True),
        ])
        aucs.append(auc_rank(y[samp], scores[samp]))
    lo, hi = np.percentile(aucs, [2.5, 97.5])
    return float(lo), float(hi)


def build_features(records: list[dict], top15: list[str]) -> tuple[np.ndarray, list[str]]:
    names = list(BASE_FEATURES) + list(META_FEATURES) + [f"journal::{j}" for j in top15]
    X = np.zeros((len(records), len(names)), dtype=float)
    jpos = {j: i for i, j in enumerate(top15)}
    off = len(BASE_FEATURES) + len(META_FEATURES)
    for r_i, rec in enumerate(records):
        meta = rec.get("metadata") or {}
        year = rec.get("year")
        X[r_i, 0] = float(year) if year else np.nan
        X[r_i, 1] = float(np.log1p(max(0, int(rec.get("page_count") or 0))))
        X[r_i, 2] = float(np.log1p(max(0, int(rec.get("bytes") or 0))))
        X[r_i, 3] = float(rec.get("first2_retract_hits") or 0)
        title_str = f"{meta.get('title', '') or ''} {meta.get('subject', '') or ''}"
        X[r_i, 4] = 1.0 if WM_RE.search(title_str) else 0.0
        X[r_i, 5] = float(len(meta.get("producer") or ""))
        X[r_i, 6] = float(len(meta.get("creator") or ""))
        X[r_i, 7] = 1.0 if (meta.get("title") or "").strip() else 0.0
        j = rec.get("journal") or ""
        if j in jpos:
            X[r_i, off + jpos[j]] = 1.0
    # median-impute NaNs (year)
    for c in range(X.shape[1]):
        col = X[:, c]
        if np.isnan(col).any():
            med = float(np.nanmedian(col)) if not np.isnan(col).all() else 0.0
            X[np.isnan(col), c] = med
    return X, names


def evaluate_group(label: str, records: list[dict], y: np.ndarray,
                   top15: list[str]) -> dict[str, Any]:
    X, names = build_features(records, top15)
    auc_full, oof_full, fold_aucs = cv_oof_auc(X, y)
    lo_full, hi_full = bootstrap_ci(y, oof_full)

    keep_idx = [i for i, n in enumerate(names)
                if n in BASE_FEATURES or n.startswith("journal::")]
    Xd = X[:, keep_idx]
    auc_des, oof_des, fold_aucs_des = cv_oof_auc(Xd, y)
    lo_des, hi_des = bootstrap_ci(y, oof_des, seed=SEED + 1)

    # Extra ablation: also drop log_bytes (acquisition-channel/file-size artifact).
    keep2_idx = [i for i in keep_idx if names[i] != "log_bytes"]
    auc_nb, oof_nb, fold_aucs_nb = cv_oof_auc(X[:, keep2_idx], y)
    lo_nb, hi_nb = bootstrap_ci(y, oof_nb, seed=SEED + 2)

    single: dict[str, Any] = {}
    for c, name in enumerate(names):
        col = X[:, c]
        a = auc_rank(y, col)
        single[name] = {
            "auc": round(float(a), 4) if a == a else None,
            "flag_gt_065": bool(a == a and a > 0.65),
            "flag_lt_035_reversed": bool(a == a and a < 0.35),
            "mean_pos": round(float(col[y == 1].mean()), 4) if (y == 1).any() else None,
            "mean_neg": round(float(col[y == 0].mean()), 4) if (y == 0).any() else None,
        }
    worst_single = max(
        (v["auc"] for v in single.values() if v["auc"] is not None
         and (v["auc"] > 0.65 or v["auc"] < 0.35)),
        key=lambda a: abs(a - 0.5), default=None)
    leak = bool(auc_full > 0.60 or worst_single is not None)
    return {
        "group": label,
        "n_pos": int((y == 1).sum()), "n_neg": int((y == 0).sum()),
        "features": names,
        "full_model": {
            "oof_auc": round(float(auc_full), 4),
            "bootstrap95_ci": [round(lo_full, 4), round(hi_full, 4)],
            "fold_aucs": [round(float(a), 4) for a in fold_aucs],
            "fold_auc_mean": round(float(np.mean(fold_aucs)), 4),
            "fold_auc_std": round(float(np.std(fold_aucs)), 4),
        },
        "desensitized_model_no_pdf_metadata": {
            "dropped_features": META_FEATURES,
            "kept_features": [names[i] for i in keep_idx],
            "oof_auc": round(float(auc_des), 4),
            "bootstrap95_ci": [round(lo_des, 4), round(hi_des, 4)],
            "fold_aucs": [round(float(a), 4) for a in fold_aucs_des],
        },
        "ablation_no_metadata_no_log_bytes": {
            "dropped_features": META_FEATURES + ["log_bytes"],
            "kept_features": [names[i] for i in keep2_idx],
            "oof_auc": round(float(auc_nb), 4),
            "bootstrap95_ci": [round(lo_nb, 4), round(hi_nb, 4)],
            "fold_aucs": [round(float(a), 4) for a in fold_aucs_nb],
            "note": "isolates the residual (year/pages/journal) signal once both the PDF-metadata channel and the file-size channel are removed",
        },
        "bytes_pages_detail": {
            "median_bytes_pos": int(np.median([r.get("bytes") or 0 for r, yy in zip(records, y) if yy == 1])),
            "median_bytes_neg": int(np.median([r.get("bytes") or 0 for r, yy in zip(records, y) if yy == 0])),
            "median_pages_pos": float(np.median([r.get("page_count") or 0 for r, yy in zip(records, y) if yy == 1])),
            "median_pages_neg": float(np.median([r.get("page_count") or 0 for r, yy in zip(records, y) if yy == 0])),
        },
        "single_feature_auc": single,
        "gate": {
            "full_auc_gt_060": bool(auc_full > 0.60),
            "any_single_auc_gt_065_or_lt_035": worst_single is not None,
            "worst_single_auc": worst_single,
            "verdict": "LEAK_SUSPECT" if leak else "PASS",
        },
    }


def main() -> int:
    t0 = time.time()
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    positives = corpus["positives"]
    negatives = corpus["negatives"]
    neg_by_pos = {re.sub(r"\s+", "", (n.get("pos_doi") or "").lower()): n
                  for n in negatives}

    all_records = positives + negatives
    top15 = [j for j, _ in Counter(r.get("journal") or "" for r in all_records)
             .most_common(15)]

    def group_records(filt) -> tuple[list[dict], np.ndarray]:
        recs, labels = [], []
        for p in positives:
            if not filt(p):
                continue
            n = neg_by_pos[re.sub(r"\s+", "", (p["doi"] or "").lower())]
            recs.append(p); labels.append(1)
            recs.append(n); labels.append(0)
        return recs, np.array(labels)

    groups: dict[str, Any] = {}
    recs_a, y_a = group_records(lambda p: True)
    groups["A_full_1000"] = evaluate_group(
        "A. all 500 positives vs 500 paired negatives", recs_a, y_a, top15)
    recs_b, y_b = group_records(lambda p: not p.get("watermark_stripped"))
    groups["B_natural_unstripped"] = evaluate_group(
        "B. watermark_stripped==False positives vs paired negatives",
        recs_b, y_b, top15)
    recs_c, y_c = group_records(lambda p: bool(p.get("watermark_stripped")))
    groups["C_stripped"] = evaluate_group(
        "C. watermark_stripped==True positives vs paired negatives",
        recs_c, y_c, top15)

    # Producer/creator root-cause detail for group C (and B for contrast).
    def producer_detail(filt) -> dict[str, Any]:
        stripped_pos = [p for p in positives if filt(p)]
        paired_negs = [neg_by_pos[re.sub(r"\s+", "", (p["doi"] or "").lower())]
                       for p in stripped_pos]
        def stats(recs):
            prods = [((r.get("metadata") or {}).get("producer") or "") for r in recs]
            creators = [((r.get("metadata") or {}).get("creator") or "") for r in recs]
            return {
                "n": len(recs),
                "producer_empty": sum(1 for x in prods if not x.strip()),
                "producer_pikepdf_substring": sum(1 for x in prods if "pikepdf" in x.lower()),
                "creator_empty": sum(1 for x in creators if not x.strip()),
                "producer_len_mean": round(float(np.mean([len(x) for x in prods])), 2) if prods else None,
                "creator_len_mean": round(float(np.mean([len(x) for x in creators])), 2) if creators else None,
                "top_producers": Counter(prods).most_common(8),
                "top_creators": Counter(creators).most_common(8),
            }
        return {"positives": stats(stripped_pos), "paired_negatives": stats(paired_negs)}

    producer_detail_all = {
        "C_stripped": producer_detail(lambda p: bool(p.get("watermark_stripped"))),
        "B_unstripped": producer_detail(lambda p: not p.get("watermark_stripped")),
    }

    out = {
        "generated_by": "03_leakage_audit.py (ManuSift v2 bench_500 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "method": {
            "model": "L2 logistic regression, pure numpy IRLS, lambda=1.0 (weights only)",
            "evaluation": "stratified 5-fold CV (seed 20261212), OOF ROC-AUC exact Mann-Whitney",
            "ci": "95% bootstrap (B=2000, stratified-by-label resampling of OOF predictions)",
            "features": BASE_FEATURES + META_FEATURES + ["top15_journal_onehot(15)"],
            "feature_definitions": {
                "year": "publication_year (median-imputed if missing)",
                "log_pages": "log1p(page_count)",
                "log_bytes": "log1p(bytes)",
                "first2_retract_hits": "count of first 2 pages matching retraction regex (audit_pdf logic, computed in 02)",
                "title_has_retracted": "PDF metadata title/subject contains retracted|withdrawn (1/0)",
                "producer_len": "len(metadata.producer)",
                "creator_len": "len(metadata.creator)",
                "meta_title_nonempty": "metadata.title non-empty (1/0)",
                "top15_journal_onehot": "one-hot over 15 most frequent journals in the 1,000-paper corpus",
            },
            "top15_journals": top15,
            "desensitized_model": "drops title_has_retracted/producer_len/creator_len/meta_title_nonempty",
            "gates": "LEAK_SUSPECT if full AUC>0.60 or any single-feature AUC>0.65 or <0.35",
        },
        "groups": groups,
        "producer_creator_detail": producer_detail_all,
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    write_json_atomic(OUT, out)
    for gkey, g in groups.items():
        fm = g["full_model"]; dm = g["desensitized_model_no_pdf_metadata"]
        print(f"{gkey}: n_pos={g['n_pos']} n_neg={g['n_neg']} "
              f"full AUC={fm['oof_auc']} CI={fm['bootstrap95_ci']} "
              f"desensitized AUC={dm['oof_auc']} CI={dm['bootstrap95_ci']} "
              f"verdict={g['gate']['verdict']}", flush=True)
        worst = sorted(((abs(v['auc'] - 0.5), k, v['auc'])
                        for k, v in g['single_feature_auc'].items() if v['auc'] is not None),
                       reverse=True)[:5]
        print("  worst single features:", [(k, a) for _d, k, a in worst], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
