"""Normalize pool placeholder/self-referential notice DOIs in shard_notices.json."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(r"D:\ManuSift\benchmarks\bench_500\scripts")))
import shard_lib as sl  # noqa: E402

p = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s5_psych_econ_social\shard_notices.json")
items = json.loads(p.read_text(encoding="utf-8"))
fixed = []
for it in items:
    nd = it.get("notice_doi")
    if nd and str(nd).strip().lower() in ("unavailable", "none", "n/a", ""):
        it["errors"] = list(it.get("errors") or []) + ["notice_doi_unavailable_in_pool"]
        it["notice_doi"] = None
        it["notice_url"] = None
        it["notice_title"] = None
        it["crossref_verified"] = False
        fixed.append((it["doi"], "unavailable->None"))
    elif nd and sl.norm_doi(str(nd)) == sl.norm_doi(it["doi"]):
        it["errors"] = list(it.get("errors") or []) + [
            "notice_doi_equals_article_doi_in_pool; notice_text_fetched_from_article_page"]
        it["notice_doi"] = None
        it["notice_url"] = None
        it["notice_title"] = None
        it["crossref_verified"] = False
        fixed.append((it["doi"], "self-reference->None"))
p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
print("fixed:", fixed)
print("with_notice_doi now:", sum(1 for x in items if x.get("notice_doi")), "/", len(items))
