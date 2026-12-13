import re
import sys

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

pmc = "PMC10561030"
urls = [
    f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/",
    f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/pdf/",
    f"https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_xml/{pmc}/unicode",
    f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/fullTextXML",
]
with sl.make_client(20.0) as cl:
    for u in urls:
        try:
            r = cl.get(u)
            print(r.status_code, (r.headers.get("content-type") or "")[:50], len(r.content), u)
            if u.endswith("/pdf/"):
                print(r.content[:200])
            elif "pmcoa" in u or "fullTextXML" in u:
                print(r.text[:300].replace("\n", " "))
            else:
                links = re.findall(r'href="([^"]*\.pdf[^"]*)"', r.text[:300000])
                print(" pdf links:", links[:5])
                for m in re.finditer(r"pdf", r.text[:300000]):
                    s = max(0, m.start() - 120)
                    print("  CTX:", r.text[s:m.start() + 120].replace("\n", " ")[:260])
                    break
                hits = re.findall(r'(https?://[^\s"<>]+)', r.text[:300000])
                print(" blobs:", [h for h in hits if "blob" in h or "cdn" in h][:5])
        except Exception as e:
            print("ERR", type(e).__name__, u)
