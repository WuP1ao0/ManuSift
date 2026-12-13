import json, importlib.util
from pathlib import Path
from collections import Counter

BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
spec = importlib.util.spec_from_file_location("notices02", BASE / "scripts" / "02_notices_enrich.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

positives = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))["positives"]
pool = json.loads(Path(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s1_bio_visual_text_pool.json").read_text(encoding="utf-8"))
cand = {c["doi"].lower(): c for c in pool["candidates"]}
pos_by_doi = {p["doi"]: p for p in positives}
notices = json.loads((BASE / "shard_notices.json").read_text(encoding="utf-8"))

targets = [r for r in notices if (not r.get("notice_doi")) or len(r.get("notice_text") or "") < 200 or r.get("notice_source") == "publisher_page"]
print("targets:", [(r["doi"], r.get("notice_doi"), r.get("notice_source"), len(r.get("notice_text") or "")) for r in targets])

by_doi = {r["doi"]: r for r in notices}
for old in targets:
    doi = old["doi"]
    new = mod.enrich_one(pos_by_doi[doi], cand.get(doi.lower()))
    print(f"retry {doi}: old_doi={old.get('notice_doi')} old_src={old.get('notice_source')} old_len={len(old.get('notice_text') or '')} -> new_doi={new.get('notice_doi')} new_src={new.get('notice_source')} new_len={len(new.get('notice_text') or '')} title={new.get('notice_title')}")
    # Replace if it gains a notice_doi, or gains real fulltext/abstract text, or is longer
    better = False
    if not old.get("notice_doi") and new.get("notice_doi"):
        better = True
    elif new.get("notice_source") in ("europepmc_fulltext", "crossref_abstract", "europepmc_abstract") and old.get("notice_source") == "publisher_page":
        better = True
    elif len(new.get("notice_text") or "") > len(old.get("notice_text") or "") + 200:
        better = True
    if better:
        new["errors"] = (new.get("errors") or []) + ["recovered_in_02b_retry"]
        by_doi[doi] = new
        print("  REPLACED")
    else:
        print("  kept old")

ordered = [by_doi[p["doi"]] for p in positives]
(BASE / "shard_notices.json").write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
print("by_source", Counter(r["notice_source"] for r in ordered))
print("with_notice_doi", sum(1 for r in ordered if r["notice_doi"]))
print("with_notice_text>=200", sum(1 for r in ordered if len(r.get("notice_text") or "") >= 200))
print("with_pubpeer", sum(1 for r in ordered if r.get("pubpeer_urls")))
print("with_fig_mentions", sum(1 for r in ordered if r.get("figure_mentions")))
print("remaining_problems:", [(r["doi"], r.get("notice_doi"), r.get("notice_source"), len(r.get("notice_text") or "")) for r in ordered if (not r.get("notice_doi")) or len(r.get("notice_text") or "") < 200])
