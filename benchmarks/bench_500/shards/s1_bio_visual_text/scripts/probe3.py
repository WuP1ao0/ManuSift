import sys, json, re, time, zipfile, io
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

def sget(cl, url, **kw):
    for a in range(4):
        try:
            r = cl.get(url, timeout=30.0, **kw)
            if r.status_code < 500:
                return r
        except Exception as e:
            print(" retry", url[:80], type(e).__name__); time.sleep(1.5*(a+1))
    return None

pos = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text\shard_positives.json", encoding="utf-8"))["positives"]
pool = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s1_bio_visual_text_pool.json", encoding="utf-8"))
cand = {c["doi"].lower(): c for c in pool["candidates"]}
seeds = [p for p in pos if p["doi"].lower() not in cand]

with sl.make_client(30) as cl:
    # crossref title query for seeds
    for p in seeds:
        title = re.sub(r"^\s*RETRACTED ARTICLE:\s*", "", p.get("title") or "", flags=re.I)
        r = sget(cl, "https://api.crossref.org/works", params={"query.title": title, "rows": 8, "select": "DOI,title,published,container-title", "mailto": sl.OPENALEX_MAILTO})
        print("\nCR query", p["doi"], r.status_code if r else None)
        if r and r.status_code == 200:
            for it in r.json()["message"]["items"]:
                t = (it.get("title") or [""])[0]
                print(" ", it.get("DOI"), t[:110])
    # springer landing retract contexts for seed0
    r = sget(cl, f"https://doi.org/{seeds[0]['doi']}")
    html = r.text or ""
    for m in list(re.finditer(r"retract", html, flags=re.I))[:6]:
        print("\nCTX", re.sub(r"<[^>]+>", " ", html[max(0,m.start()-180):m.start()+220])[:420].replace("\n"," "))
    # suppl content for 3 included non-seed stripped positives with pmcid
    cnt = 0
    for p in pos:
        if p.get("pmcid") and p.get("acquisition_method") == "lossless_watermark_strip" and cnt < 3:
            pid = p["pmcid"].split("/")[-1]
            if not pid.upper().startswith("PMC"): pid = "PMC" + pid
            r = sget(cl, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles")
            print("\nsuppl stripped", p["doi"], pid, r.status_code if r else None, len(r.content) if r else 0)
            if r and r.status_code == 200 and len(r.content) > 200:
                try:
                    zf = zipfile.ZipFile(io.BytesIO(r.content))
                    print(" zip names:", [i.filename for i in zf.infolist()][:8])
                except Exception as e:
                    print(" zip err", e, r.content[:80])
            cnt += 1
    # fullTextXML for a notice pmcid
    r = sget(cl, "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC11582533/fullTextXML")
    print("\nnotice fullTextXML", r.status_code if r else None, len(r.text) if r else 0)
    if r:
        txt = re.sub(r"<[^>]+>", " ", r.text); txt = re.sub(r"\s+", " ", txt)
        print(txt[:1500])
