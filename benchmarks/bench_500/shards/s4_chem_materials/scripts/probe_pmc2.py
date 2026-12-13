import re
import sys

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

pmc = "PMC10561030"
with sl.make_client(20.0) as cl:
    r = cl.get(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/")
    t = r.text
    print("len", len(t))
    for needle in ["blobs/", ".pdf", "PDF", "download", "oa_package", "ftp.ncbi"]:
        idxs = [m.start() for m in re.finditer(re.escape(needle), t)][:3]
        print(needle, len(idxs))
        for i in idxs:
            print("  ", t[max(0, i - 100):i + 160].replace("\n", " "))
    # try candidate pdf url forms
    for u in [
        f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/pdf/{pmc}.pdf",
        f"https://cdn.ncbi.nlm.nih.gov/pmc/blobs/",
        f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/bin/{pmc}.pdf",
    ]:
        try:
            rr = cl.get(u)
            print(rr.status_code, (rr.headers.get("content-type") or "")[:40], len(rr.content), u)
        except Exception as e:
            print("ERR", type(e).__name__, u)
