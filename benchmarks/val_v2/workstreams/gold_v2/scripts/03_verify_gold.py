"""Independent verification of gold_loci_100.json + gold_stats.json (val_v2 M2 QA).

Recomputes every headline number from the output file itself and checks
schema invariants against bench_500 gold.v2 conventions:
  * 100% positive DOI coverage across S1-S4 (dict/list shard formats),
    enriched_notices coverage, cohort values;
  * every verifiable locus has non-empty 1-based target_pages within
    [1, page_count_actual] OR a verified companion match
    (companion_target_matched with non-empty companion_located);
  * external fid 88/89/93 never verifiable; refusal_slice consistency;
  * spot-checks >=10 verifiable loci against actual PDF text (companion-only
    loci are re-checked against the companion sheet/filename/cell text).
"""
from __future__ import annotations

import collections
import importlib.util
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _common import MODALITIES, load_all, norm_doi_fix  # noqa: E402
import pymupdf  # noqa: E402

# reuse the exact locator patterns from 02_localize_pdf.py
_spec = importlib.util.spec_from_file_location("localize02", HERE / "02_localize_pdf.py")
_mod02 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod02)
target_pattern = _mod02.target_pattern
companion_text = _mod02.companion_text

OUT = HERE.parent
doc = json.loads((OUT / "gold_loci_100.json").read_text(encoding="utf-8"))
stats = json.loads((OUT / "gold_stats.json").read_text(encoding="utf-8"))
records = doc["records"]
by_doi = doc["by_doi"]
positives, _notices = load_all()
errors: list[str] = []


def chk(cond, msg):
    if not cond:
        errors.append(msg)


chk(len(records) == len(positives), f"records={len(records)} positives={len(positives)}")
chk(len(by_doi) == len(positives), f"by_doi={len(by_doi)} positives={len(positives)}")
chk(set(by_doi) == set(positives), "by_doi set != positives set")
chk(all(by_doi[r["doi"]]["doi"] == r["doi"] for r in records), "by_doi mismatch")
chk(doc.get("schema") == "gold.v2", f"schema={doc.get('schema')}")
chk(doc.get("n_records") == len(records), "n_records mismatch")

# enriched coverage (cache mirror or root copy)
enr_path = OUT / "cache" / "enriched_notices.json"
if not enr_path.exists():
    enr_path = OUT / "enriched_notices.json"
if enr_path.exists():
    enr = json.loads(enr_path.read_text(encoding="utf-8"))
    chk(set((enr.get("by_doi") or {}).keys()) == set(positives), "enriched by_doi != positives")
else:
    errors.append("enriched_notices.json missing (cache/ and root)")

loci = [l for r in records for l in r["loci"]]
chk(len(loci) == stats["total_loci"], "loci total != stats")
chk(sum(1 for l in loci if l["verifiable_from_artifacts"]) == stats["verifiable_loci"], "verifiable loci != stats")
chk(sum(1 for r in records if r["verifiable_paper"]) == stats["verifiable_papers"], "verifiable papers != stats")
chk(sum(1 for r in records if r.get("refusal_slice")) == stats.get("unverifiable_papers_refusal_slice"),
    "refusal_slice papers != stats")
chk(dict(sorted(collections.Counter(r["notice_access_category"] for r in records).items()))
    == stats["papers_by_category_ABC"], "ABC papers != stats")
for coh in ("excel_paired", "multimodal_non_excel"):
    exp_tot = sum(1 for r in records if r.get("cohort") == coh)
    exp_ver = sum(1 for r in records if r.get("cohort") == coh and r.get("verifiable_paper"))
    exp_ref = sum(1 for r in records if r.get("cohort") == coh and r.get("refusal_slice"))
    chk((stats.get("papers_by_cohort") or {}).get(coh, 0) == exp_tot, f"papers_by_cohort[{coh}] != stats")
    chk((stats.get("verifiable_papers_by_cohort") or {}).get(coh, 0) == exp_ver, f"verifiable_by_cohort[{coh}] != stats")
    chk((stats.get("refusal_slice_papers_by_cohort") or {}).get(coh, 0) == exp_ref, f"refusal_by_cohort[{coh}] != stats")

chk(all(isinstance(l["fraud_method_id"], int) and 1 <= l["fraud_method_id"] <= 100 for l in loci), "fid out of range")
chk(all(l["modality"] in MODALITIES for l in loci), "bad modality")
chk(all(l.get("notice_access_category") in ("A", "B", "C") for l in loci), "locus category missing")
chk(all(r.get("notice_access_category") in ("A", "B", "C") for r in records), "record category missing")
chk(all(r.get("audit_priority") in ("must_audit_A", "quick_confirm_B", "sample_20pct_C") for r in records), "audit_priority bad")
chk(all(r.get("cohort") in ("excel_paired", "multimodal_non_excel") for r in records), "cohort bad/missing")
chk(all((l["description"] or "").strip() for l in loci), "empty description")
chk(all(l["verifiable_from_artifacts"] or l.get("unverifiable_reason") for l in loci), "unverifiable without reason")
chk(all(l["verifiable_from_artifacts"] or l.get("reason_code") for l in loci), "unverifiable without code")
chk(all(not l["verifiable_from_artifacts"] or l.get("located_figures_or_tables") or l.get("keyword_pages")
        or l.get("companion_located") for l in loci), "verifiable without located/keyword/companion")
# every verifiable locus: PDF pages OR verified companion match (task rule)
for r in records:
    for l in r["loci"]:
        if l["verifiable_from_artifacts"]:
            if not (l.get("target_pages") or l.get("companion_target_matched") is True):
                errors.append(f"verifiable locus without pages/companion match {r['doi']}")
            if l.get("companion_target_matched") and not l.get("companion_located"):
                errors.append(f"companion_target_matched without hits {r['doi']}")
        if bool(l.get("companion_target_matched")) != bool(l.get("companion_located")):
            # matched is defined as bool(companion_located) in 02; allow external
            # loci to keep factual hits, but the equivalence must still hold.
            errors.append(f"companion_target_matched != bool(companion_located) {r['doi']}")
        if l.get("refusal_slice") is not (not l["verifiable_from_artifacts"]):
            errors.append(f"locus refusal_slice inconsistent {r['doi']}")
    if r.get("refusal_slice") is not (not r.get("verifiable_paper")):
        errors.append(f"record refusal_slice inconsistent {r['doi']}")
    if r.get("companion_target_matched") != any(l.get("companion_target_matched") for l in r["loci"]):
        errors.append(f"record companion_target_matched inconsistent {r['doi']}")

for r in records:
    pc = r.get("page_count_actual") or 0
    for l in r["loci"]:
        for p in l.get("target_pages") or []:
            if not (1 <= p <= pc):
                errors.append(f"page out of range {r['doi']} p={p} pc={pc}")
        if l.get("located_figures_or_tables") and not set(l.get("located_figures_or_tables") or []) <= set(
                l.get("target_figures_or_tables") or []):
            errors.append(f"located not subset of targets {r['doi']}")
        if l["verifiable_from_artifacts"] and l["fraud_method_id"] in (88, 89, 93):
            errors.append(f"external fid marked verifiable {r['doi']}")
chk(not [e for e in errors if e.startswith("page out of range")], "page range errors present")
chk(not [e for e in errors if "external fid" in e], "external fid errors present")

pmap = {"A": "must_audit_A", "B": "quick_confirm_B", "C": "sample_20pct_C"}
chk(all(r["audit_priority"] == pmap[r["notice_access_category"]] for r in records), "priority mapping")
print("ABC papers:", dict(sorted(collections.Counter(r["notice_access_category"] for r in records).items())))
print("cohort papers:", dict(sorted(collections.Counter(r.get("cohort") for r in records).items())))
print("verifiable papers by cohort:",
      dict(sorted(collections.Counter(r.get("cohort") for r in records if r.get("verifiable_paper")).items())))
print("refusal papers by cohort:",
      dict(sorted(collections.Counter(r.get("cohort") for r in records if r.get("refusal_slice")).items())))
print("reason codes:", dict(collections.Counter(l.get("reason_code") for l in loci if not l["verifiable_from_artifacts"])))
print("fid top:", collections.Counter(l["fraud_method_id"] for l in loci).most_common(8))
print("modality loci:", dict(collections.Counter(l["modality"] for l in loci)))
print("verifiable by modality:", dict(collections.Counter(l["modality"] for l in loci if l["verifiable_from_artifacts"])))
print("companion matched loci:", sum(1 for l in loci if l.get("companion_target_matched")))
print("papers with pages:", sum(1 for r in records if any(l.get("target_pages") for l in r["loci"])))
print("papers with pubpeer:", sum(1 for r in records if r.get("pubpeer_urls")))

# companion path resolution by filename (record stores names only)
comp_by_doi_name: dict[str, dict[str, Path]] = {}
for doi, pos in positives.items():
    m: dict[str, Path] = {}
    for entry in pos.get("companion_files") or []:
        if isinstance(entry, dict):
            pth = entry.get("path") or entry.get("file") or entry.get("filename") or entry.get("name")
        else:
            pth = entry
        if isinstance(pth, str) and pth:
            pp = Path(pth)
            if pp.exists():
                m[pp.name] = pp
    comp_by_doi_name[doi] = m


def companion_hit_verified(r: dict, hit: dict) -> bool:
    pth = comp_by_doi_name.get(r["doi"], {}).get(hit.get("file") or "")
    if pth is None:
        # fall back to shard pos_companions by name
        cand = Path(r.get("pdf_path") or "").parent.parent / "pos_companions" / (hit.get("file") or "")
        pth = cand if cand.exists() else None
    if pth is None:
        return False
    txt, pages, sheets = companion_text(pth)
    pat = target_pattern(hit.get("target") or "")
    if pages:
        return bool(_mod02.locate_in_pages(pages, [hit["target"]]).get(hit["target"]))
    if sheets and pat.search(" ".join(sheets)):
        return True
    if pat.search(re.sub(r"[_.\-]+", " ", pth.name)):
        return True
    return bool(txt and pat.search(txt))


# spot-check >=10 verifiable loci against actual PDF text / companions
ver_pairs = [(r, l) for r in records for l in r["loci"] if l.get("verifiable_from_artifacts")]
random.seed(42)
sample_pairs = random.sample(ver_pairs, 12) if len(ver_pairs) >= 12 else list(ver_pairs)
ok = bad = 0
for r, l in sample_pairs:
    pages = l.get("target_pages") or []
    located = l.get("located_figures_or_tables") or []
    if pages and located:
        pth = Path(r["pdf_path"])
        try:
            docp = pymupdf.open(pth)
        except Exception:
            print(f"SPOT {r['doi']} pdf_open_failed")
            bad += 1
            continue
        tg = located[0]
        pat = target_pattern(tg)
        found = any(pat.search(docp[p - 1].get_text() or "") for p in pages if 1 <= p <= len(docp))
        print(f"SPOT {r['doi']} {tg} pages={pages} found_on_listed_page={found}")
        ok += int(found)
        bad += int(not found)
        docp.close()
    elif l.get("companion_target_matched"):
        hits = l.get("companion_located") or []
        found = any(companion_hit_verified(r, h) for h in hits)
        print(f"SPOT {r['doi']} companion_only hits={[(h.get('target'), h.get('file'), h.get('match_via')) for h in hits]} verified={found}")
        ok += int(found)
        bad += int(not found)
    else:
        print(f"SPOT {r['doi']} no pages and no companion (unexpected)")
        bad += 1
print(f"spotcheck verifiable loci: checked={ok + bad} ok={ok} bad={bad} total_verifiable_loci={len(ver_pairs)}")
chk(bad == 0, "spotcheck failures")
chk(ok + bad >= min(10, len(ver_pairs)), "spotcheck <10 verifiable loci")
if len(ver_pairs) >= 10:
    chk(ok + bad >= 10, "spotcheck fewer than 10")

print("ERRORS:", errors[:20] if errors else "none")
print("RESULT:", "FAIL" if errors else "PASS")
sys.exit(1 if errors else 0)
