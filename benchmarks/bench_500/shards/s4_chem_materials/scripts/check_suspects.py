import json
from pathlib import Path

import pymupdf

base = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
pos = json.loads((base / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
targets = ["10.1063/5.0086638", "10.1103/physrevlett.126.117003", "10.1103/physrevlett.115.088304",
           "10.1002/num.22216", "10.1093/mnras/staa2867"]
bydoi = {r["doi"]: r for r in pos}
for doi in targets:
    r = bydoi[doi]
    doc = pymupdf.open(r["pdf_path"])
    t = doc[0].get_text()
    doc.close()
    print("DOI:", doi, "| src:", r.get("sub_source"), "| url:", (r.get("source_url") or "")[:100])
    print("EXPECTED:", r.get("title", "")[:180])
    print("FIRSTPAGE:", t[:350].replace("\n", " | "))
    print("---")
# negatives failing visual-true audit
sc = json.loads((base / "scripts" / "selfcheck.json").read_text(encoding="utf-8"))
print("NEG visual-true failures:")
for a in sc["audits"]:
    if a["kind"] == "neg" and not a["clean_visual_true"]:
        print(" ", a["doi"], a["reject_reasons"])
pos_fail = [a for a in sc["audits"] if a["kind"] == "pos" and not a["clean_visual_true"]]
print("POS visual-true failures:", [(a["doi"], a["reject_reasons"]) for a in pos_fail])
