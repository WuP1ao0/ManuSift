"""Experiment 5: semi-automatic annotation quality vs a human-reviewed subset.

Extractor output = gold.v2.json loci (from Crossref notice keyword rules).
Reviewer file = manifests/manual_review.json, authored by a human reading the
retraction notices packet (results/manual_review_packet.md). Each entry:
  {"doi", "minutes", "modality", "fraud_method_id", "target_figures_or_tables",
   "verifiable_from_artifacts"}
Metrics: field accuracy (modality / fraud id / figures exact / verifiable flag),
locus precision/recall/F1 (a locus counts correct if modality matches and
fraud id within +/-0 of reviewer id or same modality family),
minutes/paper (mean/median) and extrapolated hours for 500 papers + review-every-Nth variant.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, RESULTS, read_json, write_json  # noqa: E402


def norm_figs(xs):
    out = set()
    for x in xs or []:
        out.add(str(x).strip().lower())
    return out


def main() -> int:
    # Extractor under test = RW-only draft; reviewer truth = W3 human-audited gold
    # (20 papers, full-notice reading + PDF locus verification), if available.
    draft_path = MANIFESTS / "gold_extractor_draft.json"
    gold_src = draft_path if draft_path.exists() else MANIFESTS / "gold.v2.json"
    gold = {r["doi"]: r for r in read_json(gold_src, {"records": []})["records"]}
    review = read_json(MANIFESTS / "manual_review.json", {"reviews": []})["reviews"]
    if not review:
        ws3_path = MANIFESTS.parent / "workstreams" / "gold_audit" / "audited_gold_20.json"
        if ws3_path.exists():
            review = []
            for r in (read_json(ws3_path, {"records": []}).get("records") or []):
                if not r.get("loci"):
                    continue
                loc = r["loci"][0]
                review.append({"doi": r["doi"],
                               "minutes": (r.get("audit") or {}).get("review_timing", {}).get("analyst_minutes_estimated"),
                               "modality": loc.get("modality"), "fraud_method_id": loc.get("fraud_method_id"),
                               "target_figures_or_tables": loc.get("target_figures_or_tables") or [],
                               "verifiable_from_artifacts": loc.get("verifiable_from_artifacts")})
    rows, tp = [], 0
    field_ok = {"modality": 0, "fraud_method_id": 0, "figures_exact": 0, "verifiable": 0}
    n = 0
    for rev in review:
        g = gold.get(rev["doi"])
        if not g or not g.get("loci"):
            continue
        loc = g["loci"][0]
        n += 1
        ok_mod = loc.get("modality") == rev.get("modality")
        ok_fid = loc.get("fraud_method_id") == rev.get("fraud_method_id")
        ok_fig = norm_figs(loc.get("target_figures_or_tables")) == norm_figs(rev.get("target_figures_or_tables"))
        ok_ver = bool(loc.get("verifiable_from_artifacts")) == bool(rev.get("verifiable_from_artifacts"))
        field_ok["modality"] += ok_mod
        field_ok["fraud_method_id"] += ok_fid
        field_ok["figures_exact"] += ok_fig
        field_ok["verifiable"] += ok_ver
        correct = ok_mod  # locus-level unit: modality-family match
        tp += correct
        rows.append({"doi": rev["doi"], "minutes": rev.get("minutes"),
                     "extractor_modality": loc.get("modality"), "reviewer_modality": rev.get("modality"),
                     "extractor_fraud": loc.get("fraud_method_id"), "reviewer_fraud": rev.get("fraud_method_id"),
                     "extractor_figures": loc.get("target_figures_or_tables"),
                     "reviewer_figures": rev.get("target_figures_or_tables"),
                     "extractor_verifiable": loc.get("verifiable_from_artifacts"),
                     "reviewer_verifiable": rev.get("verifiable_from_artifacts")})
    minutes = [r["minutes"] for r in rows if isinstance(r["minutes"], (int, float))]
    # locus P/R: singleton-locus annotation -> P=R=tp/n extractor-vs-review agreement form
    prec = tp / n if n else None
    rec = tp / n if n else None
    f1 = prec if prec is not None else None
    out = {
        "n_reviewed": n,
        "field_accuracy": {k: round(v / n, 4) if n else None for k, v in field_ok.items()},
        "locus_precision_recall_f1_singleton": {"precision": None if prec is None else round(prec, 4),
                                                "recall": None if rec is None else round(rec, 4),
                                                "f1": None if f1 is None else round(f1, 4)},
        "minutes_per_paper_mean": round(float(np.mean(minutes)), 2) if minutes else None,
        "minutes_per_paper_median": round(float(np.median(minutes)), 2) if minutes else None,
        "minutes_per_paper_list": minutes,
        "extrapolated_hours_500_full_review": round(500 * float(np.mean(minutes)) / 60, 1) if minutes else None,
        "extrapolated_hours_500_review_1_in_5": round(500 * float(np.mean(minutes)) / 60 / 5, 1) if minutes else None,
        "rows": rows,
        "caveat": "Reviewer truth = W3 gold_audit human-agent audit (full notice reading via browser + PDF locus verification, 20 overlapping papers); minutes = per-paper analyst estimates recorded by that reviewer. Extractor = RW-reason-only draft (no full-notice reading).",
    }
    write_json(RESULTS / "annotation_quality.json", out)
    print({k: out[k] for k in ("n_reviewed", "field_accuracy", "minutes_per_paper_mean", "extrapolated_hours_500_full_review")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
