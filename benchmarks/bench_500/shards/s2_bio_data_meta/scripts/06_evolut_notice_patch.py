"""Fix evolut/qpad023 notice: Crossref updated-by (type=retraction) gives the true
notice DOI 10.1093/evolut/qpaf063. Fetch its Crossref/EuropePMC/publisher text."""
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "fixmod", r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta\scripts\03_fix_notices_and_companions.py"
)
fixmod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixmod)

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")
NDOI = "10.1093/evolut/qpaf063"
ndoc = json.loads((SHARD_DIR / "shard_notices.json").read_text(encoding="utf-8"))
rec = next(n for n in ndoc["notices"] if n["doi"] == "10.1093/evolut/qpad023")

texts = []
urls = ""
with sl.make_client(45.0) as client:
    m = fixmod.crossref_work(client, NDOI) if hasattr(fixmod, "crossref_work") else None
    if m is None:
        try:
            r = client.get(f"https://api.crossref.org/works/{NDOI}", headers={"Accept": "application/json"})
            m = r.json().get("message") or {} if r.status_code == 200 else {}
        except Exception:
            m = {}
    if m:
        urls = m.get("URL") or ""
        title = " ".join(m.get("title") or [])
        abst = fixmod.strip_html(m.get("abstract") or "")
        body = (title + "\n" + abst).strip()
        if body:
            texts.append(("crossref", body[:8000]))
    w, final_url = fixmod.publisher_window(client, NDOI)
    if w:
        texts.append(("publisher_landing_window", w[:8000]))
    if not texts:
        w2 = fixmod.crossref_tdm_window(client, NDOI)
        if w2:
            texts.append(("crossref_tdm", w2[:8000]))
    res = fixmod.epmc_search(client, f'DOI:"{NDOI}"', 3) if hasattr(fixmod, "epmc_search") else []
    for x in res:
        if sl.norm_doi(x.get("doi")) == sl.norm_doi(NDOI):
            abst = fixmod.strip_html(x.get("abstractText") or "")
            if abst:
                texts.append(("europepmc_abstract", abst[:8000]))
            rec["epmc_notice_pmcid"] = fixmod.pmcid_short(x.get("pmcid"))
            rec["epmc_notice_title"] = x.get("title") or ""
            break

texts.sort(key=lambda t: (1 if "retract" in t[1].lower() else 0, len(t[1])), reverse=True)
rec["notice_doi"] = NDOI
rec["notice_url"] = urls or f"https://doi.org/{NDOI}"
rec["self_notice_doi"] = False
if texts:
    rec["notice_text"] = texts[0][1]
    rec["notice_sources"] = [s for s, _ in texts]
print("notice_text len", len(rec.get("notice_text") or ""), "sources", rec.get("notice_sources"))
print((rec.get("notice_text") or "")[:500])

ndoc["with_notice_doi"] = sum(1 for n in ndoc["notices"] if n.get("notice_doi"))
ndoc["with_notice_text"] = sum(1 for n in ndoc["notices"] if n.get("notice_text"))
ndoc["short_notice_text_lt600"] = sum(1 for n in ndoc["notices"] if len(n.get("notice_text") or "") < 600)
tmp = (SHARD_DIR / "shard_notices.json").with_suffix(".json.tmp")
tmp.write_text(json.dumps(ndoc, ensure_ascii=False, indent=2), encoding="utf-8")
tmp.replace(SHARD_DIR / "shard_notices.json")
print("DONE evolut patch; short<600 =", ndoc["short_notice_text_lt600"])
