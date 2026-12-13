import sys, json, re, time
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

def sget(cl, url, **kw):
    for a in range(3):
        try:
            r = cl.get(url, timeout=30.0, **kw)
            if r.status_code < 500:
                return r
        except Exception as e:
            print("retry", type(e).__name__); time.sleep(1.5*(a+1))
    return None

DOI = "10.1016/j.canlet.2019.05.028"
NDOI = "10.1016/j.canlet.2019.10.002"
with sl.make_client(30) as cl:
    # Semantic Scholar
    r = sget(cl, f"https://api.semanticscholar.org/graph/v1/paper/DOI:{NDOI}", params={"fields": "title,abstract,externalIds,openAccessPdf"})
    print("S2", r.status_code if r else None)
    if r and r.status_code == 200:
        print(json.dumps(r.json(), ensure_ascii=False)[:2000])
    # EPMC title search
    r = sget(cl, "https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={"query": 'TITLE:"IP1867B suppresses the insulin-like growth factor 1 receptor"', "format": "json", "resultType": "core", "pageSize": 10})
    print("EPMC title", r.status_code if r else None, r.json().get("hitCount") if r and r.status_code==200 else "")
    if r and r.status_code == 200:
        for h in r.json().get("resultList", {}).get("result", []):
            print(" ", h.get("doi"), h.get("pmcid"), h.get("pmid"), (h.get("title") or "")[:110], "abs_len", len(h.get("abstractText") or ""))
    # Elsevier API no key
    r = sget(cl, f"https://api.elsevier.com/content/article/doi/{NDOI}", headers={"Accept": "application/json"})
    print("Elsevier", r.status_code if r else None)
    if r and r.status_code == 200:
        print(r.text[:2000])
    # Crossref link field for notice
    r = sget(cl, f"https://api.crossref.org/works/{NDOI}", params={"mailto": sl.OPENALEX_MAILTO})
    if r and r.status_code == 200:
        m = r.json()["message"]
        print("CR title", (m.get("title") or [""])[0])
        print("CR abstract", (m.get("abstract") or "")[:500])
        print("CR link", m.get("link"))
        print("CR relation", m.get("relation"))
