"""Experiment 4 (scoring stage): OLD detector-name scoring vs NEW locus-level scoring.

OLD: a paper scores if any expected detector (modality map) fired anywhere.
NEW locus hit: a finding matches a gold locus iff
  * its detector is in the locus modality's detector family, AND
  * (page alignment) the finding's evidence page (if extractable) is in
    target_pages OR the finding text mentions a target figure/table token, OR
    target_pages is empty (not_locatable -> counted separately as 'unverifiable locus').
"Right detector, wrong locus" = OLD hit but NEW miss on a verifiable locus.

Also: negative-paper FPR at severity thresholds; recall at fixed FPR<=1%/5%
by sweeping a paper score (3*high+1*medium+0.3*low capped) with bootstrap CIs.

Output: results/score_compare.json
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, RESULTS, read_json, slug, write_json  # noqa: E402
from importlib import import_module
m06 = import_module("06_build_gold")
DETECTOR_MAP = m06.DETECTOR_MAP

SEV_W = {"high": 3.0, "medium": 1.0, "low": 0.3, "info": 0.05}


def finding_pages(f: dict) -> list[int]:
    ev = f.get("evidence") or {}
    pages = []
    for k in ("page", "page_a", "page_b"):
        v = ev.get(k)
        if isinstance(v, int):
            pages.append(v)
    raw = f.get("raw") or {}
    for k in ("page", "page_a", "page_b", "target_page"):
        v = raw.get(k)
        if isinstance(v, int):
            pages.append(v)
    m = re.findall(r"page\s+(\d+)", (f.get("location") or "") + " " + (f.get("title") or ""), re.I)
    pages += [int(x) for x in m]
    return pages


def finding_mentions(f: dict, targets: list[str]) -> bool:
    text = (f.get("location") or "") + " " + (f.get("title") or "") + " " + (f.get("evidence_summary") or "")
    for t in targets:
        num = t.split()[-1]
        kind = t.split()[0].lower()
        if re.search(rf"{kind}\.?\s*{re.escape(num)}\b", text, re.I):
            return True
    return False


def paper_score(findings: list[dict]) -> float:
    return min(10.0, sum(SEV_W.get(f.get("severity"), 0.05) for f in findings))


def main() -> int:
    gold = read_json(MANIFESTS / "gold.v2.json", {"records": []})["records"]
    per_paper = []
    for g in gold:
        run = read_json(RESULTS / "eval" / f"{slug(g['doi'])}.json", {})
        findings = run.get("findings") or []
        raw_findings = run.get("raw_findings") or []
        # enrich normalized with raw concatenated text fields missing in normalize output
        merged = []
        for nf, rf in zip(findings, raw_findings):
            m = dict(nf)
            m["raw"] = rf.get("raw") or {}
            m["title"] = rf.get("title") or nf.get("title")
            m["location"] = rf.get("location") or nf.get("location")
            m["evidence_summary"] = rf.get("evidence") or nf.get("evidence_summary")
            merged.append(m)
        fired = {f.get("detector") for f in merged}
        expected = set(g.get("expected_manusift_detectors") or [])
        loci = g.get("loci") or []
        locus_results = []
        for loc in loci:
            fam = set(DETECTOR_MAP.get(loc.get("modality"), []))
            fam_hits = [f for f in merged if f.get("detector") in fam]
            verifiable = bool(loc.get("verifiable_from_artifacts"))
            new_hit = False
            if verifiable:
                for f in fam_hits:
                    if finding_mentions(f, loc.get("target_figures_or_tables") or []) or \
                       (loc.get("target_pages") and set(finding_pages(f)) & set(loc["target_pages"])):
                        new_hit = True
                        break
            else:
                new_hit = bool(fam_hits)
            locus_results.append({"modality": loc.get("modality"), "verifiable": verifiable,
                                  "old_hit": bool(fam_hits), "new_hit": new_hit,
                                  "n_family_findings": len(fam_hits)})
        per_paper.append({"doi": g["doi"], "label": g["label"], "domain": g.get("domain"),
                          "modality": (loci[0]["modality"] if loci else None),
                          "status": run.get("status"), "n_findings": len(merged),
                          "score": round(paper_score(merged), 3),
                          "by_severity": dict(Counter(f.get("severity") for f in merged)),
                          "fired_detectors": sorted(x for x in fired if x),
                          "old_paper_hit": bool(expected & fired) if expected else False,
                          "loci": locus_results})

    pos = [p for p in per_paper if p["label"] == "positive"]
    neg = [p for p in per_paper if p["label"] == "negative"]
    ok_pos = [p for p in pos if p["status"] == "ok"]
    all_loci = [lr for p in ok_pos for lr in p["loci"]]
    ver_loci = [lr for lr in all_loci if lr["verifiable"]]
    old_recall_locus = (sum(1 for lr in all_loci if lr["old_hit"]) / len(all_loci)) if all_loci else None
    new_recall_all = (sum(1 for lr in all_loci if lr["new_hit"]) / len(all_loci)) if all_loci else None
    new_recall_ver = (sum(1 for lr in ver_loci if lr["new_hit"]) / len(ver_loci)) if ver_loci else None
    old_only = [lr for lr in ver_loci if lr["old_hit"] and not lr["new_hit"]]
    inflation = (len(old_only) / max(1, sum(1 for lr in ver_loci if lr["old_hit"]))) if ver_loci else None

    fpr = {}
    for minsev in ("high", "medium", "low"):
        rank = {"low": 0, "medium": 1, "high": 2}
        def has(p, ms=minsev):
            return any(rank.get(s, -1) >= rank[ms] for s, c in p["by_severity"].items() if c)
        fpr[f"any_{minsev}+"] = round(sum(1 for p in neg if has(p)) / max(1, len(neg)), 4)
    fpr["any_finding"] = round(sum(1 for p in neg if p["n_findings"] > 0) / max(1, len(neg)), 4)

    # fixed-FPR recall sweep on paper score; locus recall (all loci, ok papers)
    glob = [(p["score"], p) for p in neg]
    best = {}
    for budget in (0.01, 0.05):
        cand_scores = sorted({p["score"] for p in per_paper}, reverse=True)
        chosen_t, chosen_recall = None, 0.0
        for t in cand_scores:
            fpr_t = sum(1 for s, _ in glob if s >= t) / max(1, len(glob))
            if fpr_t > budget:
                continue
            hits = sum(1 for p in ok_pos if p["score"] >= t and any(lr["new_hit"] for lr in p["loci"]))
            rec = hits / max(1, len(ok_pos))
            if rec >= chosen_recall:
                chosen_t, chosen_recall = t, rec
            # thresholds descend: recall is non-decreasing as t falls while FPR<=budget;
            # the last feasible t kept is the lowest feasible threshold (max recall).
        best[f"fpr<={budget}"] = {"threshold_score": chosen_t, "paper_level_new_recall": round(chosen_recall, 4)}

    # bootstrap CI for (new locus recall on verifiable loci) resampling papers
    rng = np.random.default_rng(13)
    if ver_loci:
        paper_loci = [(sum(1 for lr in p["loci"] if lr["verifiable"]),
                       sum(1 for lr in p["loci"] if lr["verifiable"] and lr["new_hit"])) for p in ok_pos]
        vals = []
        for _ in range(2000):
            ii = rng.integers(0, len(paper_loci), len(paper_loci))
            den = sum(paper_loci[i][0] for i in ii)
            num = sum(paper_loci[i][1] for i in ii)
            if den:
                vals.append(num / den)
        boot = [round(float(np.percentile(vals, 2.5)), 4), round(float(np.percentile(vals, 97.5)), 4)]
    else:
        boot = None

    by_modality = {}
    for mod in sorted({p["modality"] for p in ok_pos if p["modality"]}):
        ls = [lr for p in ok_pos if p["modality"] == mod for lr in p["loci"]]
        by_modality[mod] = {"n_papers": sum(1 for p in ok_pos if p["modality"] == mod),
                            "n_loci": len(ls),
                            "old_recall": round(sum(1 for x in ls if x["old_hit"]) / max(1, len(ls)), 4),
                            "new_recall": round(sum(1 for x in ls if x["new_hit"]) / max(1, len(ls)), 4)}

    out = {
        "n_positive_ok": len(ok_pos), "n_positive_total": len(pos), "n_negative": len(neg),
        "old_detectorname_locus_recall": None if old_recall_locus is None else round(old_recall_locus, 4),
        "new_locus_recall_all": None if new_recall_all is None else round(new_recall_all, 4),
        "new_locus_recall_verifiable_only": None if new_recall_ver is None else round(new_recall_ver, 4),
        "new_recall_verifiable_bootstrap95": boot,
        "n_loci_total": len(all_loci), "n_loci_verifiable": len(ver_loci),
        "right_detector_wrong_locus_n": len(old_only),
        "score_inflation_ratio_old_vs_new_verifiable": None if inflation is None else round(1 - inflation, 4),
        "old_hit_but_new_miss_fraction_of_old_hits": None if inflation is None else round(inflation, 4),
        "negative_fpr_by_severity": fpr,
        "fixed_fpr": best,
        "by_modality": by_modality,
        "per_paper": per_paper,
    }
    write_json(RESULTS / "score_compare.json", out)
    print({k: out[k] for k in ("n_positive_ok", "old_detectorname_locus_recall", "new_locus_recall_all",
                               "new_locus_recall_verifiable_only", "right_detector_wrong_locus_n",
                               "negative_fpr_by_severity", "fixed_fpr")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
