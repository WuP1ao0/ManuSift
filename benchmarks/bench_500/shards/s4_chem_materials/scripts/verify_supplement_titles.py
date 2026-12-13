import json
import re
from pathlib import Path

import pymupdf

base = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
pos = json.loads((base / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
supp = [r for r in pos if str(r.get("sub_source", "")).startswith("supplement")]
print("supplement count", len(supp))


def norm(s):
    return set(re.findall(r"[a-z0-9]{4,}", (s or "").lower()))


bad = []
for r in supp:
    doc = pymupdf.open(r["pdf_path"])
    t = " ".join(doc[i].get_text() for i in range(min(2, len(doc))))
    doc.close()
    tt = norm(r.get("title"))
    pt = norm(t)
    jac = len(tt & pt) / max(1, len(tt))
    doi_in = r["doi"].lower() in t.lower()
    flag = ""
    if jac < 0.5 and not doi_in:
        flag = "  <-- SUSPECT"
        bad.append(r["doi"])
    print(f"{r['doi']} src={r.get('sub_source')} jac={jac:.2f} doi_in={doi_in}{flag}")
    print("  title:", (r.get("title") or "")[:120])
    print("  meta :", ((r.get("metadata") or {}).get("title") or "")[:120])
    if flag:
        print("  firstpage:", t[:500].replace("\n", " "))
print("SUSPECT:", bad)
