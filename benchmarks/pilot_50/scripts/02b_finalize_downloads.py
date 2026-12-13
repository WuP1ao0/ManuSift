"""Finalize download_hygiene.json from checkpoint partials (idempotent).

Merges manifests/download_hygiene.json + download_hygiene_partial.json
(prefer clean, else latest), materializes clean/quarantine copies,
applies duplicate-SHA rejection, recomputes the stage funnel.
"""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, read_json, write_json  # noqa: E402

RAW = DATA / "raw_pdfs"
CLEAN = DATA / "clean_pdfs"
QUAR = DATA / "quarantine"


def main() -> int:
    recs: dict[str, dict] = {}
    for name in ("download_hygiene.json", "download_hygiene_partial.json"):
        data = read_json(MANIFESTS / name, {"records": []})
        for r in data.get("records") or []:
            if not r.get("doi"):
                continue
            old = recs.get(r["doi"])
            if old is None or r.get("clean") or not old.get("clean"):
                recs[r["doi"]] = r
    funnel: Counter = Counter()
    stage: dict[str, Counter] = defaultdict(Counter)
    seen_sha: dict[str, str] = {}
    out_records = []
    for doi in sorted(recs):
        r = recs[doi]
        dom, mod = r.get("domain") or r.get("pilot_domain"), r.get("modality") or r.get("provisional_modality")
        r.setdefault("domain", dom)
        r.setdefault("modality", mod)
        key = f"{dom}|{mod}"
        stage[key]["candidates"] += 1
        funnel["candidates_considered"] += 1
        if r.get("status") in ("download_failed", "error"):
            funnel["download_failed"] += 1
            stage[key]["download_failed"] += 1
            out_records.append(r)
            continue
        raw_path = Path(r["raw_path"]) if r.get("raw_path") else None
        if not raw_path or not raw_path.exists():
            r["status"] = "download_failed"
            r.setdefault("last_error", "raw_missing_at_finalize")
            funnel["download_failed"] += 1
            stage[key]["download_failed"] += 1
            out_records.append(r)
            continue
        funnel["download_success"] += 1
        stage[key]["download_success"] += 1
        dup = bool(r.get("sha256")) and r["sha256"] in seen_sha
        if r.get("sha256"):
            seen_sha.setdefault(r["sha256"], doi)
        r["duplicate_sha256"] = dup
        if dup:
            r["clean"] = False
            reasons = r.setdefault("reject_reasons", [])
            if "duplicate_sha256" not in reasons:
                reasons.append("duplicate_sha256")
        if r.get("clean"):
            clean_dest = CLEAN / raw_path.name
            if not clean_dest.exists():
                clean_dest.write_bytes(raw_path.read_bytes())
            r["clean_path"] = str(clean_dest)
            funnel["hygiene_pass"] += 1
            stage[key]["hygiene_pass"] += 1
            if r.get("companion_files"):
                funnel["with_companions"] += 1
                stage[key]["with_companions"] += 1
        else:
            qdest = QUAR / raw_path.name
            if not qdest.exists():
                qdest.write_bytes(raw_path.read_bytes())
            r["quarantine_path"] = str(qdest)
            funnel["hygiene_fail"] += 1
            stage[key]["hygiene_fail"] += 1
        out_records.append(r)
    write_json(MANIFESTS / "download_hygiene.json",
               {"funnel_total": dict(funnel),
                "funnel_by_domain_modality": {k: dict(v) for k, v in sorted(stage.items())},
                "records": out_records,
                "note": "finalized from checkpoints by 02b_finalize_downloads.py"})
    print(dict(funnel))
    clean_by_cell = Counter((r.get("domain"), r.get("modality")) for r in out_records if r.get("clean"))
    for k, v in sorted(clean_by_cell.items(), key=lambda x: str(x[0])):
        print(f"[clean] {k}: {v}")
    print(f"[clean] total={sum(clean_by_cell.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
