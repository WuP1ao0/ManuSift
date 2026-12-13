"""Step 2b: (re)fetch EuropePMC supplementary companions for included positives.

Mirrors 01_run_shard.fetch_epmc_companions filter (xlsx/xls/csv/tsv/pdf/docx,
<=25MB/file, first 12) but for the final 83 positives, and links results into
shard_positives.json companion_files. Unlinked orphan files in companions/
(from engine candidates later excluded by quota/journal cap) are removed
at the end and reported.
"""
import sys, json, re, time, zipfile, io
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
COMP = BASE / "companions"
ALLOWED = (".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx")

def fetch_one(pos):
    doi = pos["doi"]
    pmcid = pos.get("pmcid")
    if not pmcid:
        return doi, [], "no_pmcid"
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    tag = sl.short_hash(doi)
    # already linked files that exist?
    existing = [f for f in (pos.get("companion_files") or []) if Path(f).exists()]
    if existing:
        return doi, existing, "already_linked"
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles"
    content = None
    with sl.make_client(120.0) as cl:
        for a in range(4):
            try:
                r = cl.get(url, timeout=120.0)
                if r.status_code == 200 and len(r.content) >= 200:
                    content = r.content
                    break
                if r.status_code == 404:
                    return doi, [], "http_404"
                if r.status_code == 503:
                    time.sleep(8.0 * (a + 1))
                    continue
            except Exception:
                time.sleep(3.0 * (a + 1))
    if content is None:
        return doi, [], "download_failed"
    saved = []
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for info in zf.infolist()[:12]:
                nm = Path(info.filename).name
                if not nm or info.is_dir():
                    continue
                if not nm.lower().endswith(ALLOWED):
                    continue
                if info.file_size > 25_000_000:
                    continue
                dest = COMP / f"{tag}__{re.sub(r'[^A-Za-z0-9._-]+', '_', nm)[:80]}"
                COMP.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(info.filename))
                saved.append(str(dest))
    except Exception as e:
        return doi, [], f"zip_error:{type(e).__name__}"
    return doi, saved, f"zip_{len(content)}b_files_{len(zf_names(content)) if False else ''}".strip()

def zf_names(b):
    return []

def main():
    data = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))
    positives = data["positives"]
    by_doi = {p["doi"]: p for p in positives}
    todo = [p for p in positives if p.get("pmcid")]
    print(f"pmcid positives: {len(todo)} / {len(positives)}")
    results = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(fetch_one, p): p["doi"] for p in todo}
        done = 0
        for fut in as_completed(futs):
            doi = futs[fut]
            try:
                d, files, status = fut.result()
            except Exception as e:
                d, files, status = doi, [], f"fatal:{type(e).__name__}"
            results[doi] = (files, status)
            done += 1
            print(f"[{done}/{len(todo)}] {doi} files={len(files)} status={status}", flush=True)
    for p in positives:
        if p["doi"] in results and results[p["doi"]][0]:
            p["companion_files"] = results[p["doi"]][0]
    (BASE / "shard_positives.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    linked = {f for p in positives for f in (p.get("companion_files") or [])}
    print("positives_with_companions:", sum(1 for p in positives if p.get("companion_files")))
    print("linked_files:", len(linked))
    # remove unlinked orphans in companions/
    orphans = []
    if COMP.exists():
        for f in COMP.glob("*"):
            if f.is_file() and str(f) not in linked:
                orphans.append(f.name)
                f.unlink()
    print("orphan_companion_files_removed:", orphans)
    # update funnel with_companions_count
    funnel_path = BASE / "shard_funnel.json"
    funnel = json.loads(funnel_path.read_text(encoding="utf-8"))
    funnel["with_companions_count"] = sum(1 for p in positives if p.get("companion_files"))
    funnel["companion_files_total"] = len(linked)
    funnel["orphan_companion_files_removed"] = len(orphans)
    funnel_path.write_text(json.dumps(funnel, ensure_ascii=False, indent=2), encoding="utf-8")
    from collections import Counter
    print("status_counter:", Counter(s for _, s in results.values()))

if __name__ == "__main__":
    main()
