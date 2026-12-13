import sys, json, time
sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl
pos = json.load(open(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text\shard_positives.json", encoding="utf-8"))["positives"]
targets = ["10.1038/s41419-022-04678-z", "10.3389/fonc.2021.616390", "10.3892/etm.2021.10708"]
by = {p["doi"]: p for p in pos}
with sl.make_client(120) as cl:
    for doi in targets:
        p = by[doi]; pid = p["pmcid"].split("/")[-1]
        if not pid.upper().startswith("PMC"): pid = "PMC" + pid
        t0 = time.time()
        try:
            r = cl.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles", timeout=120.0)
            print(doi, pid, r.status_code, len(r.content), f"{time.time()-t0:.1f}s", r.headers.get("content-type"))
        except Exception as e:
            print(doi, pid, "ERR", type(e).__name__, str(e)[:200], f"{time.time()-t0:.1f}s")
