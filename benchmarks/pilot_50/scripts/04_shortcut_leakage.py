"""Experiment 2: shortcut-leakage audit.

A deliberately weak classifier sees ONLY: PDF metadata strings (producer/creator/
title), journal name, publication year, page count, file size, and retraction-keyword
features from the first two pages + title. Logistic regression (numpy, L2) with
Leave-One-Out and stratified 5-fold CV. Exact ROC-AUC via Mann-Whitney U.

Run twice: BEFORE hygiene (all raw downloads, incl. watermarked positives)
and AFTER hygiene (clean subset only). Target after-cleaning AUC ~= 0.50.

Output: results/shortcut.json
"""
from __future__ import annotations

import hashlib
import re
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pymupdf

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, RESULTS, read_json, write_json  # noqa: E402

RET_RE = re.compile(r"retract|withdrawn", re.I)
FAIL = []


def features(pdf_path: Path, journal: str, year: int | None) -> dict:
    """Metadata-only feature dict (no body-content features beyond first-2-page keywords)."""
    f = {"journal": (journal or "").strip().lower(), "year": year or 0,
         "log_pages": 0.0, "log_bytes": 0.0, "first2_retract_hits": 0,
         "title_has_retracted": 0, "producer_len": 0, "creator_len": 0,
         "meta_title_nonempty": 0, "meta_title_has_retracted": 0}
    try:
        doc = pymupdf.open(pdf_path)
        f["log_pages"] = float(np.log1p(doc.page_count))
        md = doc.metadata or {}
        f["producer_len"] = len(md.get("producer") or "")
        f["creator_len"] = len(md.get("creator") or "")
        title = md.get("title") or ""
        f["meta_title_nonempty"] = int(bool(title.strip()))
        f["meta_title_has_retracted"] = int(bool(RET_RE.search(title)))
        hits = 0
        for i in range(min(2, doc.page_count)):
            hits += len(RET_RE.findall(doc[i].get_text() or ""))
        f["first2_retract_hits"] = hits
        doc.close()
    except Exception:
        pass
    try:
        f["log_bytes"] = float(np.log1p(pdf_path.stat().st_size))
    except Exception:
        pass
    f["title_has_retracted"] = f["meta_title_has_retracted"]
    return f


def auc_exact(y: np.ndarray, s: np.ndarray) -> float:
    pos, neg = s[y == 1], s[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    wins = 0.0
    for p in pos:
        wins += float(np.sum(p > neg) + 0.5 * np.sum(p == neg))
    return wins / (len(pos) * len(neg))


def fit_logreg(X: np.ndarray, y: np.ndarray, l2: float = 1.0, epochs: int = 300, lr: float = 0.15) -> tuple[np.ndarray, np.ndarray]:
    mu, sd = X.mean(0), X.std(0) + 1e-9
    Xs = (X - mu) / sd
    Xs = np.hstack([Xs, np.ones((len(Xs), 1))])
    w = np.zeros(Xs.shape[1])
    for _ in range(epochs):
        z = Xs @ w
        p = 1 / (1 + np.exp(-np.clip(z, -30, 30)))
        g = Xs.T @ (p - y) / len(y) + l2 * np.r_[w[:-1], 0.0] / len(y)
        w -= lr * g
    return w, np.vstack([mu, sd]).T


def predict(X: np.ndarray, w: np.ndarray, stats: np.ndarray) -> np.ndarray:
    mu, sd = stats[:, 0], stats[:, 1]
    Xs = (X - mu) / sd
    Xs = np.hstack([Xs, np.ones((len(Xs), 1))])
    return 1 / (1 + np.exp(-np.clip(Xs @ w, -30, 30)))


def build_matrix(rows: list[dict]) -> tuple[np.ndarray, np.ndarray, list[str]]:
    journals = sorted({r["feat"]["journal"] for r in rows})
    top = Counter(r["feat"]["journal"] for r in rows).most_common(12)
    keep = [j for j, _ in top]
    names = ["year", "log_pages", "log_bytes", "first2_retract_hits", "title_has_retracted",
             "producer_len", "creator_len", "meta_title_nonempty"] + [f"journal::{j}" for j in keep]
    X, y = [], []
    for r in rows:
        f = r["feat"]
        row = [f["year"], f["log_pages"], f["log_bytes"], f["first2_retract_hits"],
               f["title_has_retracted"], f["producer_len"], f["creator_len"], f["meta_title_nonempty"]]
        row += [1.0 if f["journal"] == j else 0.0 for j in keep]
        X.append(row)
        y.append(r["label"])
    return np.asarray(X, float), np.asarray(y, int), names


def loo_auc(X: np.ndarray, y: np.ndarray) -> tuple[float, np.ndarray]:
    preds = np.zeros(len(y))
    for i in range(len(y)):
        mask = np.ones(len(y), bool)
        mask[i] = False
        if len(np.unique(y[mask])) < 2:
            preds[i] = y.mean()
            continue
        w, st = fit_logreg(X[mask], y[mask].astype(float))
        preds[i] = predict(X[i:i+1], w, st)[0]
    return auc_exact(y, preds), preds


def kfold_auc(X: np.ndarray, y: np.ndarray, seed: int = 7, k: int = 5) -> float:
    rng = np.random.default_rng(seed)
    idx = np.arange(len(y))
    folds: list[np.ndarray] = [[] for _ in range(k)]
    for cls in (0, 1):
        ii = idx[y == cls].copy()
        rng.shuffle(ii)
        for j, part in enumerate(np.array_split(ii, k)):
            folds[j].extend(part.tolist())
    preds = np.zeros(len(y))
    for f in folds:
        f = np.asarray(f)
        mask = np.ones(len(y), bool)
        mask[f] = False
        w, st = fit_logreg(X[mask], y[mask].astype(float))
        preds[f] = predict(X[f], w, st)
    return auc_exact(y, preds)


def bootstrap_auc_ci(y: np.ndarray, s: np.ndarray, reps: int = 2000, seed: int = 11) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    vals = []
    n = len(y)
    for _ in range(reps):
        ii = rng.integers(0, n, n)
        if len(np.unique(y[ii])) < 2:
            continue
        vals.append(auc_exact(y[ii], s[ii]))
    return float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def run_block(name: str, rows: list[dict]) -> dict:
    X, y, names = build_matrix(rows)
    loo, preds = loo_auc(X, y)
    kf = kfold_auc(X, y)
    ci = bootstrap_auc_ci(y, preds)
    single = {}
    for j, nm in enumerate(names):
        if nm.startswith("journal::"):
            continue
        single[nm] = round(auc_exact(y, X[:, j]), 4)
    return {"n": len(rows), "n_pos": int(y.sum()), "n_neg": int((1 - y).sum()),
            "loo_auc": round(loo, 4), "loo_auc_95ci": [round(ci[0], 4), round(ci[1], 4)],
            "stratified5fold_auc": round(kf, 4),
            "single_feature_auc": single, "feature_names": names}


def main() -> int:
    dl = read_json(MANIFESTS / "download_hygiene.json", {"records": []})
    pairs_m = read_json(MANIFESTS / "pairs.json", {"pairs": [], "negative_audits": {}})
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    neg_audits = pairs_m.get("negative_audits") or {}
    rows_before, rows_after = [], []
    for r in dl["records"]:
        raw = r.get("raw_path")
        if not raw or not Path(raw).exists():
            continue
        c = cands.get(r.get("doi"), {})
        feat = features(Path(raw), c.get("journal") or "", c.get("publication_year"))
        rows_before.append({"label": 1, "doi": r.get("doi"), "feat": feat, "clean": bool(r.get("clean"))})
        if r.get("clean"):
            rows_after.append({"label": 1, "doi": r.get("doi"), "feat": feat})
    neg_journal = {}
    for p in pairs_m.get("pairs", []):
        if p.get("negative_doi"):
            neg_journal[p["negative_doi"]] = p.get("journal") or ""
    for doi, a in neg_audits.items():
        neg_journal.setdefault(doi, a.get("journal") or "")
    for doi, a in neg_audits.items():
        raw = a.get("raw_path")
        if not raw or not Path(raw).exists():
            continue
        feat = features(Path(raw), neg_journal.get(doi, ""), None)
        # year feature for negatives: recover from pairs mapping
        rows_before.append({"label": 0, "doi": doi, "feat": feat, "clean": True})
        rows_after.append({"label": 0, "doi": doi, "feat": feat})
    # fill negative years
    year_by_neg = {p["negative_doi"]: p.get("negative_year") for p in pairs_m.get("pairs", []) if p.get("negative_doi")}
    for r in rows_before + rows_after:
        if r["label"] == 0 and not r["feat"]["year"]:
            r["feat"]["year"] = year_by_neg.get(r["doi"]) or 0
    out = {"notes": "Features: year, log_pages, log_bytes, first2_retract_hits, title_has_retracted, producer/creator len, meta title nonempty, top-12 journal one-hot. LOO + stratified 5-fold logistic regression (numpy).",
           "before_cleaning": run_block("before", rows_before) if rows_before else {},
           "after_cleaning": run_block("after", rows_after) if rows_after else {}}
    write_json(RESULTS / "shortcut.json", out)
    print(out["notes"])
    for k in ("before_cleaning", "after_cleaning"):
        b = out[k]
        if b:
            print(k, {kk: b[kk] for kk in ("n", "n_pos", "n_neg", "loo_auc", "loo_auc_95ci", "stratified5fold_auc")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
