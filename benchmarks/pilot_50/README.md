# ManuSift v2 — Pilot-50 benchmark (Stage 1 feasibility)

~50 retracted OA positives (stratified by 5 domains × 6 fraud modalities) +
1:1 same-journal hard negatives, harvested **only** from public APIs/archives
(OpenAlex, Crossref, Unpaywall, Europe PMC) — no paper is chosen from memory.
Downloaded PDFs live under `data/` (git-ignored); scripts, manifests, gold
truth, seals and reports are tracked.

## Pipeline (each stage resume-safe / idempotent)

```pwsh
.venv\Scripts\python.exe -X utf8 benchmarks\pilot_50\scripts\run_all.py
# or stage-by-stage:
# 01_collect_candidates.py 300      OpenAlex retracted-OA pool + Crossref notice -> modality
# 02_download_hygiene.py 85         download + pymupdf/pikepdf hygiene audit + companions
# 03_pair_negatives.py              same-journal ±1y non-retracted OA negatives
# 05_split_groups.py                union-find groups (authors/ORCID/institutions/batch/pHash) -> 60/20/20 + val seal
# 06_build_gold.py                  gold.v2.json (locus pages/figures located in PDF)
# 07_eval_core.py full 300          manusift-core baseline, subprocess per paper w/ timeout
# 08_score_compare.py               old detector-name vs new locus scoring; FPR budgets; bootstrap
# 04_shortcut_leakage.py            metadata-only LOO/5-fold leakage AUC before vs after cleaning
# 09b_make_review_packet.py         Experiment 5 human-review packet
# 09_annotation_quality.py          extractor vs manifests/manual_review.json
# 10_make_report.py                 regenerate PILOT_REPORT.md tables
# verify_seal.py                    exit 0 iff val_20 seal intact
```

## Layout
- `scripts/` — pipeline (this directory is the only code we add; core stays read-only)
- `manifests/` — candidates, funnel, hygiene, pairs, split, `gold.v2.json`, `val_sealed.lock.json`
- `results/` — measured experiment outputs + `report_narrative.md` (conclusions)
- `data/` — raw/clean/quarantine PDFs, companions, HTTP cache, core work dirs (**ignored**)
- `PILOT_REPORT.md` — Stage-1 report with the 4-item stop-point decision sheet

Notes: OpenAlex cursor paging requires an API key (observed live HTTP 401);
offset `page=` paging is used instead. `trust_env=False` everywhere (SOCKS-safe).
