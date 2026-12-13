import json
import re
import sys
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

base = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
pos = json.loads((base / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
pmcids = [r["pmcid"] for r in pos if r.get("pmcid")][:6]
print("sample pmcids from positives:", pmcids)
targets = ["PMC10561030"] + [p.split("/")[-1] if not p.startswith("PMC") else p for p in pmcids]
with sl.make_client(20.0) as cl:
    r = cl.get("https://pmc-oa-opendata.s3.amazonaws.com/PMC10561030.1/PMC10561030.1.json")
    print("json:", r.status_code, r.text[:1200])
    for pmc in targets:
        if not pmc.upper().startswith("PMC"):
            pmc = "PMC" + pmc
        u = f"https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix={pmc}"
        rr = cl.get(u)
        keys = re.findall(r"<Key>([^<]+)</Key>", rr.text)
        print(pmc, rr.status_code, keys)
