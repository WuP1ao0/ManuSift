import sys

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

pmc = "PMC10561030"
urls = [
    f"https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix={pmc}",
    f"https://pmc-oa-opendata.s3.amazonaws.com/{pmc}.1/{pmc}.1.pdf",
    f"https://pmc-oa-opendata.s3.amazonaws.com/{pmc}.2/{pmc}.2.pdf",
    f"https://s3.amazonaws.com/pmc-oa-opendata/{pmc}.1/{pmc}.1.pdf",
]
with sl.make_client(20.0) as cl:
    for u in urls:
        try:
            r = cl.get(u)
            print(r.status_code, (r.headers.get("content-type") or "")[:40], len(r.content), u)
            if "list" in u or r.status_code == 200 and len(r.content) < 3000:
                print(r.text[:2000])
            elif r.status_code == 200:
                print(r.content[:8])
        except Exception as e:
            print("ERR", type(e).__name__, u)
