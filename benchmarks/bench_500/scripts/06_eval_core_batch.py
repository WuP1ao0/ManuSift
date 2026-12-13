"""Sharded, resumable subprocess driver for manusift-core evaluation on bench_500 splits.

Strictly refuses `--split val` unless `--allow-sealed-val` is explicitly passed.

Usage:
  python -X utf8 06_eval_core_batch.py --split dev --shard-index 0 --num-shards 4 --workers 2 --timeout 240 --cache-dir benchmarks/bench_500/eval_cache/baseline_v0
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
GOLD_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "gold.v2.json"
WORKER_SCRIPT = Path(__file__).parent / "06_eval_core_worker.py"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"


def run_one(rec: dict, cache_dir: Path, tier: str, timeout_s: int, retry_timeouts: bool) -> dict:
    sha = rec["pdf_sha256"]
    out_json = cache_dir / f"{sha}.json"
    if out_json.exists():
        try:
            old = json.loads(out_json.read_text(encoding="utf-8"))
            st = old.get("status")
            if st == "ok" or (st == "timeout" and not retry_timeouts):
                return {"doi": rec["doi"], "sha": sha, "status": f"cached_{st}", "duration_s": old.get("duration_s", 0)}
        except Exception:
            pass

    t0 = time.perf_counter()
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(rec, tf, ensure_ascii=False)
        rec_path = Path(tf.name)

    try:
        proc = subprocess.run(
            [str(PYTHON), "-X", "utf8", str(WORKER_SCRIPT), "--record-json", str(rec_path), "--out-json", str(out_json), "--tier", tier],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=str(ROOT),
        )
        dur = round(time.perf_counter() - t0, 2)
        if out_json.exists():
            data = json.loads(out_json.read_text(encoding="utf-8"))
            return {"doi": rec["doi"], "sha": sha, "status": data.get("status", "unknown"), "duration_s": dur}
        err_payload = {
            "doi": rec["doi"],
            "label": rec["label"],
            "split": rec.get("split"),
            "domain": rec.get("domain"),
            "modality": rec.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped")),
            "pdf_sha256": sha,
            "tier": tier,
            "status": "error",
            "error": f"exit={proc.returncode} stderr={proc.stderr[-400:]}",
            "duration_s": dur,
        }
        out_json.write_text(json.dumps(err_payload, ensure_ascii=False), encoding="utf-8")
        return {"doi": rec["doi"], "sha": sha, "status": "error", "duration_s": dur}
    except subprocess.TimeoutExpired:
        dur = round(time.perf_counter() - t0, 2)
        to_payload = {
            "doi": rec["doi"],
            "label": rec["label"],
            "split": rec.get("split"),
            "domain": rec.get("domain"),
            "modality": rec.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped")),
            "pdf_sha256": sha,
            "tier": tier,
            "status": "timeout",
            "error": f"timeout_after_{timeout_s}s",
            "duration_s": dur,
        }
        tmp_out = out_json.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(to_payload, ensure_ascii=False), encoding="utf-8")
        tmp_out.replace(out_json)
        return {"doi": rec["doi"], "sha": sha, "status": "timeout", "duration_s": dur}
    finally:
        rec_path.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "calib", "val"], default="dev")
    ap.add_argument("--allow-sealed-val", action="store_true")
    ap.add_argument("--shard-index", type=int, default=0)
    ap.add_argument("--num-shards", type=int, default=1)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--tier", default="full")
    ap.add_argument("--retry-timeouts", action="store_true")
    ap.add_argument("--cache-dir", required=True)
    args = ap.parse_args()

    if args.split == "val" and not args.allow_sealed_val:
        print("REFUSED: val split is sealed! Never tune or screen val without explicit authorization.", file=sys.stderr)
        return 2

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    recs = [r for r in gold["records"] if r["split"] == args.split]
    # Sort deterministically by (pair_id, label, doi) then stride-shard so each shard gets balanced pos/neg & domains
    recs.sort(key=lambda r: (r["pair_id"], r["label"], r["doi"]))
    my_recs = [r for idx, r in enumerate(recs) if idx % args.num_shards == args.shard_index]

    cache_dir = Path(args.cache_dir)
    if not cache_dir.is_absolute():
        cache_dir = ROOT / cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"[eval-batch] split={args.split} shard={args.shard_index}/{args.num_shards} "
        f"n={len(my_recs)} workers={args.workers} timeout={args.timeout}s cache={cache_dir}",
        flush=True,
    )

    counts: Counter = Counter()
    t_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(run_one, r, cache_dir, args.tier, args.timeout, args.retry_timeouts) for r in my_recs]
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            res = fut.result()
            counts[res["status"]] += 1
            if done % 10 == 0 or done == len(my_recs):
                elapsed = time.perf_counter() - t_start
                print(
                    f"[eval-batch s{args.shard_index}] {done}/{len(my_recs)} "
                    f"elapsed={elapsed/60:.1f}m counts={dict(counts)}",
                    flush=True,
                )
    print(f"[eval-batch s{args.shard_index}] DONE total={len(my_recs)} counts={dict(counts)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
