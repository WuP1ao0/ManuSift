import sys, json, re, time
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

def sget(cl, url, **kw):
    for a in range(4):
        try:
            r = cl.get(url, timeout=30.0, **kw)
            if r.status_code < 500:
                return r
        except Exception as e:
            print(" retry", url[:80], type(e).__name__)
            time.sleep(1.5 * (a + 1))
    return None

pos = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text\shard_positives.json", encoding="utf-8"))["positives"]
pool = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s1_bio_visual_text_pool.json", encoding="utf-8"))
cand = {c["doi"].lower(): c for c in pool["candidates"]}
seeds = [p for p in pos if p["doi"].lower() not in cand]

with sl.make_client(30) as cl:
    for doi in [seeds[0]["doi"], pos[5]["doi"]]:
        r = sget(cl, "https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 5})
        print("\nEPMC", doi, r.status_code if r else None)
        if r:
            d = r.json()
            for h in d.get("resultList", {}).get("result", []):
                print(" ", h.get("doi"), h.get("pmcid"), (h.get("title") or "")[:100])
    nd = cand.get(pos[5]["doi"].lower(), {}).get("notice_doi")
    print("\npool notice for pos5", pos[5]["doi"], nd)
    if nd:
        r = sget(cl, "https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={"query": f'DOI:"{nd}"', "format": "json", "resultType": "core", "pageSize": 5})
        print("EPMC notice", r.status_code if r else None, r.json().get("hitCount") if r else "")
        if r:
            for h in r.json().get("resultList", {}).get("result", []):
                print(" ", h.get("doi"), h.get("pmcid"), (h.get("title") or "")[:100], "abstr", len(h.get("abstractText") or ""))
        r2 = sget(cl, f"https://api.crossref.org/works/{nd}", params={"mailto": sl.OPENALEX_MAILTO})
        print("crossref notice", r2.status_code if r2 else None)
        if r2 and r2.status_code == 200:
            m = r2.json()["message"]
            print(" title:", (m.get("title") or [""])[0][:150])
            print(" abstract len:", len(m.get("abstract") or ""), (m.get("abstract") or "")[:300])
    for p in seeds:
        r = sget(cl, f"https://doi.org/{p['doi']}")
        if not r:
            print("\nlanding fail", p["doi"]); continue
        html = r.text or ""
        print("\nlanding", p["doi"], r.status_code, str(r.url)[:130], len(html))
        idx = html.lower().find("retraction note")
        if idx >= 0:
            print("  ctx:", re.sub(r"\s+", " ", html[max(0, idx-250): idx+250])[:500])
        dois_found = sorted(set(re.findall(r"10\.\d{4,9}/[A-Za-z0-9._\-/%]+", html)))
        print("  other dois:", [d.rstrip(".,)") for d in dois_found if d.lower().rstrip(".,)") != p["doi"].lower()][:10])
    n = 0
    for p in pos:
        if p.get("pmcid") and n < 3:
            pid = p["pmcid"].split("/")[-1]
            if not pid.upper().startswith("PMC"):
                pid = "PMC" + pid
            r = sget(cl, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles")
            print("\nsuppl", p["doi"], pid, r.status_code if r else None, len(r.content) if r else 0, r.headers.get("content-type") if r else "")
            n += 1
