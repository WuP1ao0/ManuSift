"""Diagnose why gap-modality supplement acquisitions fail (sample)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SDir = BENCH / "shards" / "s5_psych_econ_social"
SCRIPTS = BENCH / "scripts"
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location("shard_engine", SCRIPTS / "01_run_shard.py")
eng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eng)

SAMPLE = [
    "10.3390/brainsci11020148",   # image_reuse, MDPI
    "10.1371/journal.pone.0057816",  # image_reuse, PLoS
    "10.1186/s40163-020-00118-5",  # stats, BMC
    "10.1007/s11064-021-03396-w",  # image_tamper, Springer
    "10.1038/sdata.2016.120",     # stats, Scientific Data
    "10.3390/pediatric14040053",  # stats, MDPI
]

pool = json.loads((BENCH / "shard_pools" / "s5_psych_econ_social_pool.json").read_text(encoding="utf-8"))
by_doi = {c["doi"]: c for c in pool["candidates"]}
pos_dir = SDir / "pos_pdfs"
tmp_dir = SDir / "scripts" / "_diag_tmp"
tmp_dir.mkdir(parents=True, exist_ok=True)

with sl.make_client(15.0) as client:
    oa_map = sl.openalex_batch_by_dois(client, SAMPLE, SDir / "http_cache")

for doi in SAMPLE:
    cand = by_doi.get(doi)
    w = oa_map.get(doi)
    oa = (w or {}).get("open_access") or {}
    urls = sl.ranked_pdf_urls(doi, w) if w else []
    print(f"\n== {doi} mod={cand and cand.get('modality')} is_oa={oa.get('is_oa')} oa_url={oa.get('oa_url')}")
    print(f"   ranked urls ({len(urls)}): {[u[:120] for _, u in urls[:3]]}")
    if cand and w:
        r = eng.acquire_one_positive(cand, w, tmp_dir, SDir / "companions", SDir / "http_cache", True)
        print(f"   clean={r.get('clean')}")
        for a in r.get("attempts", [])[:4]:
            print(f"   attempt {a.get('src')} status={a.get('status')} reasons={a.get('reasons')} url={a.get('url', '')[:120]}")
        if r.get("clean"):
            Path(r["pdf_path"]).unlink(missing_ok=True)
            print("   (diagnostic copy deleted)")
