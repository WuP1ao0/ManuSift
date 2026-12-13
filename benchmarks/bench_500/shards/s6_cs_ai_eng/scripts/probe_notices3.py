import sys
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl
import re
from pathlib import Path
from urllib.parse import quote

CACHE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng\http_cache\notices_cache")
with sl.make_client(25) as c:
    d = sl.cached_get_json(c, f"https://api.crossref.org/works?rows=6&select=DOI,title,abstract,relation,URL&query.title={quote('Retraction Enhancement of Diabetic Retinopathy Prognostication Using Deep Learning CLAHE ESRGAN')}", CACHE)
    for it in (((d or {}).get("message") or {}).get("items") or []):
        print(it.get("DOI"), "|", (it.get("title") or [""])[0][:100], "| rel=", it.get("relation"), flush=True)
    try:
        r = c.get("https://www.mdpi.com/2075-4418/13/14/2375", timeout=25)
        print("MDPI", r.status_code, len(r.content), str(r.url)[:120], flush=True)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
        for m in re.finditer(r"10\.3390/diagnostics[0-9a-z\-]+", text):
            print("  DOI_IN_PAGE", m.group(0), flush=True)
        idx = text.lower().find("retract")
        print("  RETRACT_CTX:", text[max(0, idx - 200): idx + 800] if idx >= 0 else "none", flush=True)
    except Exception as e:
        print("MDPI ERR", type(e).__name__, e, flush=True)
