"""Independent verification of gold_loci_500.json + gold_stats.json (M2 QA).
Recomputes every headline number from the output file itself and checks
schema invariants; spot-checks that verifiable target_pages really contain
the named figure/table in the bench PDF text.
"""
from __future__ import annotations

import collections
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import MODALITIES, load_all, norm_doi_fix  # noqa: E402
import pymupdf  # noqa: E402

OUT = Path(__file__).resolve().parents[1]
doc = json.loads((OUT / "gold_loci_500.json").read_text(encoding="utf-8"))
stats = json.loads((OUT / "gold_stats.json").read_text(encoding="utf-8"))
records = doc["records"]
by_doi = doc["by_doi"]
positives, _ = load_all()
errors: list[str] = []
def chk(cond, msg):
    if not cond:
        errors.append(msg)

chk(len(records) == 500, f"records={len(records)}")
chk(len(by_doi) == 500, f"by_doi={len(by_doi)}")
chk(set(by_doi) == set(positives), "by_doi set != positives set")
chk(all(by_doi[r["doi"]] is not None and by_doi[r["doi"]]["doi"] == r["doi"] for r in records), "by_doi mismatch")
loci = [l for r in records for l in r["loci"]]
chk(len(loci) == stats["total_loci"], "loci total != stats")
chk(sum(1 for l in loci if l["verifiable_from_artifacts"]) == stats["verifiable_loci"], "verifiable loci != stats")
chk(sum(1 for r in records if r["verifiable_paper"]) == stats["verifiable_papers"], "verifiable papers != stats")
chk(all(isinstance(l["fraud_method_id"], int) and 1 <= l["fraud_method_id"] <= 100 for l in loci),
    "fid out of range")
chk(all(l["modality"] in MODALITIES for l in loci), "bad modality")
chk(all(l.get("notice_access_category") in ("A", "B", "C") for l in loci), "locus category missing")
chk(all(r.get("notice_access_category") in ("A", "B", "C") for r in records), "record category missing")
chk(all(r.get("audit_priority") in ("must_audit_A", "quick_confirm_B", "sample_20pct_C") for r in records),
    "audit_priority bad")
chk(all((l["description"] or "").strip() for l in loci), "empty description")
chk(all(l["verifiable_from_artifacts"] or l.get("unverifiable_reason") for l in loci),
    "unverifiable without reason")
chk(all(l["verifiable_from_artifacts"] or l.get("reason_code") for l in loci), "unverifiable without code")
chk(all(not l["verifiable_from_artifacts"] or l.get("located_figures_or_tables") or l.get("keyword_pages")
        or l.get("companion_located") for l in loci), "verifiable without located/keyword/companion")
# pages within actual page count
for r in records:
    pc = r.get("page_count_actual") or 0
    for l in r["loci"]:
        for p in l.get("target_pages") or []:
            if not (1 <= p <= pc):
                errors.append(f"page out of range {r['doi']} p={p} pc={pc}")
        if not set(l.get("located_figures_or_tables") or []) <= set(l.get("target_figures_or_tables") or []):
            # pilot keyword locus: located may be [] while targets [] - fine; superset is error
            if l.get("located_figures_or_tables"):
                errors.append(f"located not subset of targets {r['doi']}")
        if l["verifiable_from_artifacts"] and l["fraud_method_id"] in (88, 89, 93):
            errors.append(f"external fid marked verifiable {r['doi']}")
chk(not [e for e in errors if e.startswith("page out of range")], "page range errors present")
# category <-> priority mapping
pmap = {"A": "must_audit_A", "B": "quick_confirm_B", "C": "sample_20pct_C"}
chk(all(r["audit_priority"] == pmap[r["notice_access_category"]] for r in records), "priority mapping")
print("ABC papers:", collections.Counter(r["notice_access_category"] for r in records))
print("ABC stats match:", dict(sorted(collections.Counter(r["notice_access_category"] for r in records).items())) == stats["papers_by_category_ABC"])
print("reason codes:", collections.Counter(l.get("reason_code") for l in loci if not l["verifiable_from_artifacts"]))
print("fid top:", collections.Counter(l["fraud_method_id"] for l in loci).most_common(8))
print("modality loci:", collections.Counter(l["modality"] for l in loci))
print("verifiable by modality:", collections.Counter(l["modality"] for l in loci if l["verifiable_from_artifacts"]))
print("pilot papers:", sum(1 for r in records if r["provenance"] == "pilot_w3_human_audited"))
print("modality overrides vs shard (non-pilot):",
      sum(1 for r in records if r["provenance"] != "pilot_w3_human_audited" and r["loci"][0]["modality"] != r["modality"]))
print("papers with pages:", sum(1 for r in records if any(l.get("target_pages") for l in r["loci"])))
print("papers with pubpeer:", sum(1 for r in records if r.get("pubpeer_urls")))

# spot-check: verifiable pages really mention the figure/table
ver_recs = [r for r in records if r["verifiable_paper"]]
random.seed(42)
sample = random.sample(ver_recs, 12)
ok = bad = 0
for r in sample:
    pth = Path(r["pdf_path"])
    docp = pymupdf.open(pth)
    for l in r["loci"]:
        if not l["verifiable_from_artifacts"]:
            continue
        for tg in (l.get("located_figures_or_tables") or [])[:1]:
            token = tg.split()[-1]
            kind = tg.split()[0].lower()
            if tg.lower().startswith("supplementary"):
                pat = re.compile(rf"(?i)(supplementary\s+{kind}\s*\S*{re.escape(token.lstrip('Ss'))}\b|fig(?:ure)?\.?\s*{re.escape(token)}\b|table\s*{re.escape(token)}\b)")
            elif kind.startswith("fig"):
                pat = re.compile(rf"(?i)\bfig(?:ure)?\.?\s*{re.escape(token)}\b")
            else:
                pat = re.compile(rf"(?i)\btable\.?\s*{re.escape(token)}\b")
            pages = l["target_pages"]
            found = any(pat.search(docp[p - 1].get_text() or "") for p in pages if 1 <= p <= len(docp))
            print(f"SPOT {r['doi']} {tg} pages={pages} found_on_listed_page={found}")
            ok += int(found); bad += int(not found)
    docp.close()
print(f"spotcheck verifiable located: ok={ok} bad={bad}")
chk(bad == 0, "spotcheck failures")

# pilot inheritance fidelity
from _common import PILOT_AUDITED
aud = {norm_doi_fix(x["doi"]): x for x in json.loads(PILOT_AUDITED.read_text(encoding="utf-8"))["records"]}
pil_n = 0
for doi, arec in aud.items():
    if doi in by_doi:
        pil_n += 1
        got = by_doi[doi]["loci"]
        exp = arec["loci"]
        chk(len(got) == len(exp), f"pilot loci count {doi}")
        for g, e in zip(got, exp):
            chk(g["fraud_method_id"] == e["fraud_method_id"] and g["modality"] == e["modality"]
                and g["description"] == e["description"], f"pilot fidelity {doi}")
            chk(g["provenance"] == "pilot_w3_human_audited", f"pilot provenance {doi}")
print("pilot overlap checked:", pil_n)

print("ERRORS:", errors[:20] if errors else "none")
print("RESULT:", "FAIL" if errors else "PASS")
sys.exit(1 if errors else 0)
