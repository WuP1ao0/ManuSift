import sys, json, re
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

pos = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text\shard_positives.json", encoding="utf-8"))["positives"]
pool = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s1_bio_visual_text_pool.json", encoding="utf-8"))
cand = {c["doi"].lower(): c for c in pool["candidates"]}
seeds = [p for p in pos if p["doi"].lower() not in cand]
print("seeds (not in pool candidates):", [p["doi"] for p in seeds])

with sl.make_client(20) as cl:
    # 1. EuropePMC search for a seed doi and a pool notice_doi
    for doi in [seeds[0]["doi"], pos[5]["doi"]]:
        r = cl.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                   params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 5})
        d = r.json()
        print("\nEPMC search", doi, r.status_code, "hits", d.get("hitCount"))
        for h in d.get("resultList", {}).get("result", []):
            print(" ", h.get("doi"), h.get("pmcid"), (h.get("title") or "")[:100])
    if pos[5]["doi"].lower() in cand:
        nd = cand[pos[5]["doi"].lower()].get("notice_doi")
        print("\npool notice_doi for", pos[5]["doi"], "=", nd)
        if nd:
            r = cl.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                       params={"query": f'DOI:"{nd}"', "format": "json", "resultType": "core", "pageSize": 5})
            d = r.json()
            print("EPMC search notice", r.status_code, d.get("hitCount"))
            for h in d.get("resultList", {}).get("result", []):
                print(" ", h.get("doi"), h.get("pmcid"), (h.get("title") or "")[:100], "abstr_len", len(h.get("abstractText") or ""))
            r2 = cl.get(f"https://api.crossref.org/works/{nd}", params={"mailto": sl.OPENALEX_MAILTO})
            print("crossref notice", r2.status_code)
            if r2.status_code == 200:
                m = r2.json()["message"]
                print(" title:", (m.get("title") or [""])[0][:120])
                print(" abstract len:", len(m.get("abstract") or ""))
    # 2. seed landing page retraction link probe
    for p in seeds:
        r = cl.get(f"https://doi.org/{p['doi']}")
        html = r.text or ""
        print("\nlanding", p["doi"], r.status_code, str(r.url)[:120], "html_len", len(html))
        for m in re.finditer(r"Retraction Note", html):
            print("  ctx:", re.sub(r"\s+", " ", html[max(0, m.start()-200): m.start()+200])[:400])
            break
        dois_found = sorted(set(re.findall(r"10\.\d{4,9}/[A-Za-z0-9._\-/%]+", html)))
        print("  dois in landing:", [d for d in dois_found if d.lower() != p["doi"].lower()][:8])
    # 3. supplementary probe for first pmcid positives
    n = 0
    for p in pos:
        if p.get("pmcid") and n < 3:
            pid = p["pmcid"].split("/")[-1]
            if not pid.upper().startswith("PMC"):
                pid = "PMC" + pid
            r = cl.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles")
            print("\nsuppl", p["doi"], pid, r.status_code, len(r.content), r.headers.get("content-type"))
            n += 1
