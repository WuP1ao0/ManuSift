import json
from pathlib import Path

import pymupdf

base = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
pos = json.loads((base / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
targets = [
    "10.1371/journal.pone.0260556",
    "10.1016/j.ijbiomac.2023.127151",
    "10.1021/jacs.3c14481",
    "10.1016/j.envres.2022.112836",
    "10.1371/journal.pone.0309101",
]
bydoi = {r["doi"]: r for r in pos}
for doi in targets:
    r = bydoi[doi]
    doc = pymupdf.open(r["pdf_path"])
    t = doc[0].get_text()
    doc.close()
    print("DOI:", doi)
    print("EXPECTED:", r.get("title", "")[:200])
    print("FIRSTPAGE:", t[:600].replace("\n", " | "))
    print("---")
