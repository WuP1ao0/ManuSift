import json, importlib.util
from pathlib import Path
from collections import Counter
BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
spec = importlib.util.spec_from_file_location("notices02", BASE / "scripts" / "02_notices_enrich.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
notices = json.loads((BASE / "shard_notices.json").read_text(encoding="utf-8"))
ABSTRACT = ("In the article above, we, the authors, discovered that a single microscopy panel was inadvertently placed in Figure 1f, "
            "using the SEBTA-023 panel twice instead of the SEBTA-003 representative image. We discovered that an actin western blot "
            "loading control data associated with Figure 3a was also incorrectly placed in Figure 5i. We retrieved the original actin "
            "western blot data linked to Figure 5i and corrected this error.")
for r in notices:
    if r["doi"] == "10.1016/j.canlet.2019.05.028":
        r["notice_text"] = ABSTRACT
        r["notice_source"] = "semantic_scholar_abstract"
        r["figure_mentions"] = mod.figure_mentions(ABSTRACT)
        r.setdefault("errors", []).append("text_via_semantic_scholar_api_elsevier_publisher_blocked")
        print("patched", r["figure_mentions"])
(BASE / "shard_notices.json").write_text(json.dumps(notices, ensure_ascii=False, indent=2), encoding="utf-8")
print("by_source", Counter(r["notice_source"] for r in notices))
print("with_notice_doi", sum(1 for r in notices if r["notice_doi"]))
print("with_text>=200", sum(1 for r in notices if len(r.get("notice_text") or "") >= 200))
print("with_pubpeer", sum(1 for r in notices if r.get("pubpeer_urls")))
print("with_figs", sum(1 for r in notices if r.get("figure_mentions")))
