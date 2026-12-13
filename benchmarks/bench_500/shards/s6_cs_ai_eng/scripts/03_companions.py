"""EuropePMC supplementary-companion enhancement for s6_cs_ai_eng positives.

Run ONLY after 01_run_shard.py has finished (shard_funnel.json exists), otherwise
manifest writes could race the shared engine. Retries positives with no
companion_files using a 90s timeout (engine used 15s), resolves PMCID by DOI
via EuropePMC search when missing, extracts tabular/SI files <=25MB, and
back-writes companion_files + companion_notes into shard_positives.json.
Writes strictly inside shards/s6_cs_ai_eng/.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SDir = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng")
POS_PATH = SDir / "shard_positives.json"
COMP_DIR = SDir / "companions"


def resolve_pmcid(client, doi: str) -> str | None:
    url = (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&pageSize=2"
        f"&query=DOI:%22{doi}%22"
    )
    data = sl.cached_get_json(client, url, SDir / "http_cache" / "companions_cache", retries=1)
    results = (((data or {}).get("resultList") or {}).get("result")) or []
    for r in results:
        if sl.norm_doi(r.get("doi")) == sl.norm_doi(doi) and r.get("pmcid"):
            return r["pmcid"]
    return results[0].get("pmcid") if results else None


def try_fetch(client, pmcid: str, tag: str) -> tuple[list[str], str]:
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles"
    try:
        r = client.get(url, timeout=90.0)
    except Exception as exc:
        return [], f"http_exception_{type(exc).__name__}"
    if r.status_code != 200 or len(r.content) < 200:
        return [], f"http_{r.status_code}_{len(r.content)}b"
    zpath = COMP_DIR / f"{tag}_suppl_tmp.zip"
    COMP_DIR.mkdir(parents=True, exist_ok=True)
    zpath.write_bytes(r.content)
    saved: list[str] = []
    note = f"ok_zip_{len(r.content)}b"
    try:
        with zipfile.ZipFile(zpath) as zf:
            for info in zf.infolist()[:20]:
                nm = Path(info.filename).name
                if not nm or info.is_dir():
                    continue
                if nm.lower().endswith((".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx", ".doc")):
                    if info.file_size > 25_000_000:
                        continue
                    dest = COMP_DIR / f"{tag}__{re.sub(r'[^A-Za-z0-9._-]+', '_', nm)[:80]}"
                    if not dest.exists():
                        dest.write_bytes(zf.read(info.filename))
                    saved.append(str(dest))
            if not saved:
                note = f"ok_zip_{len(r.content)}b_entries_no_tabular_file"
    except Exception as exc:
        note = f"zip_error_{type(exc).__name__}"
    finally:
        zpath.unlink(missing_ok=True)
    return saved, note


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-no-funnel", action="store_true")
    args = ap.parse_args()
    if not (SDir / "shard_funnel.json").exists() and not args.allow_no_funnel:
        print("REFUSE: shard_funnel.json missing -> shared engine may still be running.", file=sys.stderr)
        return 2

    doc = json.loads(POS_PATH.read_text(encoding="utf-8"))
    positives = doc.get("positives") or []
    todo = [p for p in positives if not p.get("companion_files")]
    print(f"positives={len(positives)} todo_no_companions={len(todo)}", flush=True)

    def persist():
        tmp = POS_PATH.with_suffix(".json.tmp-03")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(POS_PATH)

    with sl.make_client(90.0) as client:
        for i, pos in enumerate(todo, 1):
            tag = sl.short_hash(pos["doi"])
            pmcid = pos.get("pmcid") or resolve_pmcid(client, pos["doi"])
            if pmcid and not pos.get("pmcid"):
                pos["pmcid"] = pmcid
            if not pmcid:
                pos["companion_notes"] = "no_pmcid_found"
                print(f"[{i}/{len(todo)}] {pos['doi']} no_pmcid_found", flush=True)
                if i % 5 == 0:
                    persist()
                continue
            saved, note = try_fetch(client, pmcid, tag)
            if not saved:
                time.sleep(0.5)
                saved, note2 = try_fetch(client, pmcid, tag)
                note = f"retry_{note2}" if not saved else note2
            pos["companion_files"] = saved
            pos["companion_notes"] = note
            print(f"[{i}/{len(todo)}] {pos['doi']} pmcid={pmcid} files={len(saved)} note={note}", flush=True)
            if i % 5 == 0:
                persist()

    persist()
    with_comp = sum(1 for p in positives if p.get("companion_files"))
    n_files = sum(len(p.get("companion_files") or []) for p in positives)
    print(f"DONE with_companions={with_comp}/{len(positives)} files={n_files}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
