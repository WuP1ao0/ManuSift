"""After coordinator-ordered stop of 03 retry at 48/69: link every companion
file on disk to its positive by short_hash(doi) tag prefix, update funnel."""
import sys, json
from pathlib import Path
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl
BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
COMP = BASE / "companions"
data = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))
positives = data["positives"]
tag2doi = {sl.short_hash(p["doi"]): p["doi"] for p in positives}
by_doi = {p["doi"]: p for p in positives}
files_by_doi = {}
unmapped = []
for f in sorted(COMP.glob("*")):
    if not f.is_file():
        continue
    tag = f.name.split("__")[0]
    doi = tag2doi.get(tag)
    if doi:
        files_by_doi.setdefault(doi, []).append(str(f))
    else:
        unmapped.append(f.name)
for doi, files in files_by_doi.items():
    cur = by_doi[doi].get("companion_files") or []
    merged = sorted(set(cur) | set(files))
    by_doi[doi]["companion_files"] = merged
(BASE / "shard_positives.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
linked = [f for p in positives for f in (p.get("companion_files") or [])]
print("positives_with_companions:", sum(1 for p in positives if p.get("companion_files")))
print("linked_files:", len(linked))
print("unmapped_on_disk:", unmapped)
funnel = json.loads((BASE / "shard_funnel.json").read_text(encoding="utf-8"))
funnel["with_companions_count"] = sum(1 for p in positives if p.get("companion_files"))
funnel["companion_files_total"] = len(linked)
funnel["companion_retry_stopped_at"] = "48/69 coordinator_ordered_closeout_files_linked_by_tag"
(BASE / "shard_funnel.json").write_text(json.dumps(funnel, ensure_ascii=False, indent=2), encoding="utf-8")
print("funnel updated")
