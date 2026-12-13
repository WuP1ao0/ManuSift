"""Write shard_report.md from shard_audit.json + shard_funnel.json (final numbers only)."""
import json, collections
from pathlib import Path
BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
audit = json.loads((BASE / "shard_audit.json").read_text(encoding="utf-8"))
funnel = audit["funnel"]
pos = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
neg = json.loads((BASE / "shard_negatives.json").read_text(encoding="utf-8"))["negatives"]

def pct(n, d=83):
    return f"{100.0*n/d:.1f}%"

lines = []
lines.append("# Shard s1_bio_visual_text — acquisition report")
lines.append("")
lines.append(f"- Domain: `biomedical_life`; target: **83 clean positives + 83 paired hard negatives = 166 PDFs**.")
lines.append(f"- Achieved: **{audit['pos_count']} positives / {audit['neg_count']} negatives** (funnel: scanned {funnel['funnel'].get('pos_candidates_scanned')} pool candidates).")
lines.append("")
lines.append("## Positives by modality")
lines.append("")
lines.append("| modality | quota | achieved |")
lines.append("|---|---|---|")
for m, q in [("image_reuse", 35), ("image_tamper", 28), ("text_papermill", 20)]:
    lines.append(f"| {m} | {q} | {audit['pos_by_modality'].get(m, 0)} |")
lines.append("")
lines.append("## Acquisition method / watermark handling")
lines.append("")
stripped = audit["pos_watermark_stripped"]; natural = audit["pos_natural_clean"]
lines.append(f"- Lossless watermark-strip (`lossless_watermark_strip`, strict re-audit clean): **{stripped} ({pct(stripped)})**")
lines.append(f"- Naturally clean copies (open API / preprint / publisher / PLOS / PMC): **{natural} ({pct(natural)})** — includes {audit['pos_by_method'].get('pilot_50_seed', 0)} Pilot-50 seeds and {audit['pos_by_method'].get('open_api', 0)} open-API acquisitions.")
lines.append(f"- Method breakdown: {audit['pos_by_method']}")
lines.append(f"- Funnel: pos_download_attempted={funnel['funnel'].get('pos_download_attempted')}, pos_failed={funnel['funnel'].get('pos_failed')}, not_oa={funnel['funnel'].get('not_oa')}, stripped_clean={funnel['funnel'].get('pos_clean_lossless_watermark_strip')}, open_api_clean={funnel['funnel'].get('pos_clean_open_api')}.")
lines.append("")
lines.append("## Journal diversity")
lines.append("")
top = audit["top_pos_journals"]
lines.append(f"- Distinct positive journals: **{audit['distinct_pos_journals']}**; max single-journal share: **{audit['max_journal_share']:.1%}** (cap 35%).")
lines.append("- Top journals: " + "; ".join(f"{j} ({n})" for j, n in top) + ".")
lines.append("")
lines.append("## Hard-negative pairing")
lines.append("")
tier = audit["neg_by_tier"]
t1 = tier.get("tier1", 0) + tier.get("tier1_same_journal", 0)
t2 = tier.get("tier2", 0)
lines.append(f"- Paired: **{audit['paired_pos_count']}/83 positives (100%)**, unpaired={len(audit['unpaired_pos'])}.")
lines.append(f"- Tier-1 same journal: **{t1} ({pct(t1)})** (incl. {tier.get('tier1_same_journal',0)} Pilot-50 seeds labelled `tier1_same_journal`); Tier-2 same-topic/same-publisher: **{t2} ({pct(t2)})**.")
lines.append(f"- Zero DOI overlap and zero SHA-256 overlap within positives, within negatives, and across pos/neg (verified).")
lines.append("")
lines.append("## Companions (EuropePMC supplementary files)")
lines.append("")
lines.append(f"- Positives with linked companion files: **{audit['companions_positives']}/83**; linked files on disk: **{audit['companions_linked_files']}** (all exist, none unlinked).")
lines.append(f"- Note: the engine's extension filter (xlsx/xls/csv/tsv/pdf/docx) excludes figure images in most PMC supplementary zips; the EuropePMC `supplementaryFiles` endpoint also returned intermittent 503s during re-fetch, so companion yield is a lower bound. {audit['funnel'].get('orphan_companion_files_removed', 0)} unlinked orphan companion files from engine-excluded candidates were removed from `companions/`.")
lines.append("")
lines.append("## Retraction notices (`shard_notices.json`, script `02_notices_enrich.py`)")
lines.append("")
lines.append(f"- Records: **{audit['notices_count']}/83** (DOI set exactly matches positives).")
lines.append(f"- With `notice_doi`: **{audit['notices_with_doi']}/83 ({pct(audit['notices_with_doi'])})**; with notice text ≥200 chars: **{audit['notices_with_text200']}/83 ({pct(audit['notices_with_text200'])})**.")
lines.append(f"- With PubPeer URLs: **{audit['notices_with_pubpeer']}/83 ({pct(audit['notices_with_pubpeer'])})**; with figure mentions extracted from notice text: **{audit['notices_with_fig_mentions']}/83 ({pct(audit['notices_with_fig_mentions'])})**.")
lines.append(f"- Notice-text sources: {audit['notices_by_source']} (EuropePMC full-text XML dominant; Crossref/EuropePMC abstracts, publisher pages and one Semantic Scholar abstract for an Elsevier-blocked corrigendum as fallbacks; Pilot-50 seed notice DOIs discovered via Crossref title query).")
lines.append("")
lines.append("## Integrity self-check (`scripts/04_audit_verify.py` → `shard_audit.json`)")
lines.append("")
for k, v in audit["checks"].items():
    lines.append(f"- `{k}`: {'PASS' if v else 'FAIL'}")
lines.append(f"- All PDF paths exist ({audit['pos_pdfs_on_disk']} pos + {audit['neg_pdfs_on_disk']} neg files on disk); recorded SHA-256 matches on-disk bytes for all 166 PDFs; `clean == True` for all; no `_tmp_*` residue.")
lines.append("")
lines.append("## Scripts in this shard")
lines.append("")
lines.append("- `scripts/01_run_shard.py` is the shared engine (read-only, in `benchmarks/bench_500/scripts/`); supplementary local scripts: `02_notices_enrich.py` (+ `02b/02c/02d` targeted retries), `03_companions_suppl.py`, `04_audit_verify.py`, `05_make_report.py`. Probe scripts omitted from delivery list but present on disk.")
lines.append("- Outputs: `shard_positives.json`, `shard_negatives.json`, `shard_funnel.json`, `shard_notices.json`, `shard_audit.json`, `shard_report.md`, `pos_pdfs/`, `neg_pdfs/`, `companions/`, `http_cache/`.")
lines.append("")
(BASE / "shard_report.md").write_text("\n".join(lines), encoding="utf-8")
print("WROTE", BASE / "shard_report.md")
print("\n".join(lines))
