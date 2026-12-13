"""Read-only: classify cross-shard DOI conflicts for s5 pos/neg records."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(r"D:\ManuSift\benchmarks\bench_500\scripts")))
import shard_lib as sl  # noqa: E402

SHARD = "s5_psych_econ_social"
BENCH = Path(r"D:\ManuSift\benchmarks\bench_500")
SDir = BENCH / "shards" / SHARD

def load(p):
    return json.loads(p.read_text(encoding="utf-8"))

pos = load(SDir / "shard_positives.json")["positives"]
neg = load(SDir / "shard_negatives.json")["negatives"]
ours_pos = {sl.norm_doi(r["doi"]): r for r in pos}
ours_neg = {sl.norm_doi(r["doi"]): r for r in neg}

foreign: dict[str, list[str]] = {}
for pp in sorted((BENCH / "shard_pools").glob("*_pool.json")):
    if pp.name.startswith(SHARD):
        continue
    d = load(pp)
    for kind in ("candidates", "pilot_seeds"):
        for c in d.get(kind) or []:
            if c.get("doi"):
                foreign.setdefault(sl.norm_doi(c["doi"]), []).append(f"pool:{pp.stem}:{kind}")
for mp in sorted((BENCH / "shards").glob("*/shard_positives.json")):
    if SHARD in str(mp):
        continue
    for r in load(mp).get("positives") or []:
        foreign.setdefault(sl.norm_doi(r["doi"]), []).append(f"manifest_pos:{mp.parent.name}")
for mp in sorted((BENCH / "shards").glob("*/shard_negatives.json")):
    if SHARD in str(mp):
        continue
    for r in load(mp).get("negatives") or []:
        foreign.setdefault(sl.norm_doi(r["doi"]), []).append(f"manifest_neg:{mp.parent.name}")

for label, ours in (("POS", ours_pos), ("NEG", ours_neg)):
    hits = {d: foreign[d] for d in ours if d in foreign}
    print(f"{label}: {len(hits)} conflicts")
    for d, where in sorted(hits.items()):
        extra = ""
        if label == "NEG":
            extra = f" paired_to_pos={ours[d].get('pos_doi')}"
        print(f"  {d} -> {where}{extra}")
print("done")
