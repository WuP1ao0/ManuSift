import sys
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl
import json
from pathlib import Path
from urllib.parse import quote

CACHE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng\http_cache\notices_cache")
pos = json.loads(Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng\shard_positives.json").read_text(encoding="utf-8"))["positives"]
by = {p["doi"]: p for p in pos}
DOIS = [
    "10.3390/diagnostics13142375",
    "10.1155/2021/5546790",
    "10.1155/2022/9042553",
    "10.1155/2022/8409459",
    "10.1155/2022/9621342",
]
with sl.make_client(20) as c:
    for doi in DOIS:
        t = by[doi]["title"]
        print("==", doi, "|", t[:80], flush=True)
        d = sl.cached_get_json(c, f"https://api.crossref.org/works?rows=6&select=DOI,title,abstract,relation,URL&query.title={quote(t)}", CACHE)
        for it in (((d or {}).get("message") or {}).get("items") or []):
            print("  ", it.get("DOI"), "|", (it.get("title") or [""])[0][:90], "| rel=", it.get("relation"), "| abs_len=", len(it.get("abstract") or ""), flush=True)
        d2 = sl.cached_get_json(c, f"https://api.crossref.org/works/{quote(doi, safe='')}", CACHE)
        m = (d2 or {}).get("message") or {}
        print("   ORIG rel=", m.get("relation"), "abs_len=", len(m.get("abstract") or ""), flush=True)
        # Wiley fallback probe for Hindawi notice DOIs
        nd = by[doi].get("notice_doi")
        if nd:
            for u in [f"https://onlinelibrary.wiley.com/doi/{nd}", f"https://onlinelibrary.wiley.com/doi/full/{nd}"]:
                try:
                    r = c.get(u, timeout=20)
                    print("   WILEY", u, r.status_code, len(r.content), str(r.url)[:110], flush=True)
                except Exception as e:
                    print("   WILEY ERR", u, type(e).__name__, flush=True)
