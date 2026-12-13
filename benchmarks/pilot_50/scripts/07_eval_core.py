"""Experiment 4 (run stage): run manusift-core screening per paper in a subprocess
with a hard timeout, up to 4 concurrent workers (resume-safe; read-only reuse of
W4 core_cache keyed by pdf_sha256 when present).

07_eval_one.py does the actual ingest+screening for a single record and writes
results/eval/<slug>.json. Output: results/eval_core_summary.json
"""
from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, RESULTS, ROOT, read_json, slug, write_json  # noqa: E402

TIMEOUT_S = int(sys.argv[2]) if len(sys.argv) > 2 else 300
TIER = sys.argv[1] if len(sys.argv) > 1 else "full"
WORKERS = 8


def process_one(g: dict, rec: dict, out_dir: Path) -> dict:
    slug_ = slug(g["doi"])
    done = out_dir / f"{slug_}.json"
    pdf = rec.get("pdf_path")
    companions = [str(ROOT / "data" / "companions" / slug_ / f) for f in (g.get("companion_files") or [])]
    companions = [c for c in companions if Path(c).exists() and not c.lower().endswith(".pdf")]
    ws4_cache = ROOT / "workstreams" / "negatives_eval" / "core_cache" / f"{g.get('pdf_sha256')}.json"
    if not done.exists() and g.get("pdf_sha256") and ws4_cache.exists():
        cached4 = read_json(ws4_cache, {})
        if cached4.get("findings") is not None and cached4.get("status") == "ok":
            write_json(done, cached4)
    if done.exists():
        status, data = "cached", read_json(done, {})
        dur = data.get("duration_s")
    else:
        t0 = time.time()
        cmd = [sys.executable, "-X", "utf8", str(Path(__file__).parent / "07_eval_one.py"),
               g["doi"], str(pdf or ""), slug_, TIER] + companions
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
            dur = round(time.time() - t0, 1)
            if proc.returncode == 0 and done.exists():
                status = "ok"
            else:
                status = "failed"
                (out_dir / f"{slug_}.stderr.txt").write_text((proc.stderr or proc.stdout or "")[-4000:], encoding="utf-8")
        except subprocess.TimeoutExpired:
            dur = round(time.time() - t0, 1)
            status = "timeout"
            write_json(done, {"doi": g["doi"], "status": "timeout", "duration_s": dur,
                              "findings": [], "error": f"exceeded {TIMEOUT_S}s"})
        data = read_json(done, {})
    return {"doi": g["doi"], "label": g["label"], "status": status,
            "duration_s": dur, "n_findings": len(data.get("findings") or []),
            "verdict": data.get("verdict"), "score": data.get("score")}


def main() -> int:
    gold = read_json(MANIFESTS / "gold.v2.json", {"records": []})["records"]
    split = {r["doi"]: r for r in read_json(MANIFESTS / "split.json", {"records": []}).get("records", [])}
    out_dir = RESULTS / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: list[dict] = []
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(process_one, g, split.get(g["doi"], {}), out_dir): g for g in gold}
        done_n = 0
        for fut in as_completed(futs):
            g = futs[fut]
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001
                row = {"doi": g["doi"], "label": g["label"], "status": "failed",
                       "duration_s": None, "n_findings": 0, "verdict": None, "score": None,
                       "error": f"{type(exc).__name__}: {exc}"}
            summary.append(row)
            done_n += 1
            print(f"[eval] {done_n}/{len(gold)} {row['status']} {g['doi'][:45]} findings={row['n_findings']} {row.get('duration_s')}s", flush=True)
            write_json(RESULTS / "eval_core_summary.json",
                       {"tier": TIER, "timeout_s": TIMEOUT_S, "records": summary})
    write_json(RESULTS / "eval_core_summary.json", {"tier": TIER, "timeout_s": TIMEOUT_S, "records": summary})
    ok = sum(1 for s in summary if s["status"] in ("ok", "cached"))
    print(f"[eval] done ok/cached={ok}/{len(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
