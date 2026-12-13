"""One-time sealed `val_v2` evaluation runner for frozen ManuSift v0.3.1.

Strictly mirrors `benchmarks/bench_500/scripts/06b_eval_core_fast.py` (same offline
CoreConfig, thread caps, calibration, aggregation, and verdict computation) so that
frozen `dev_v21` thresholds transfer apples-to-apples with zero refitting.

Guards:
  - Refuses to run unless `--allow-sealed-val-v2` is explicitly passed.
  - Verifies `benchmarks/val_v2/manifests/val_v2_sealed.lock.json` via
    `verify_val_v2_seal.py` before evaluating a single paper.
  - Symmetrically passes ALL sealed `.xlsx`/`.xls`/`.csv` companion files to
    `ingest_document(..., companion_paths=...)` for both positives and negatives.
"""
from __future__ import annotations

import os

for _env_k in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "OPENCV_FOR_THREADS_NUM",
):
    os.environ[_env_k] = "1"
os.environ["MANUSIFT_CROSSREF_OFFLINE"] = "1"
os.environ["MANUSIFT_OPENALEX_ENABLED"] = "0"
os.environ["MANUSIFT_DAS_RESOLUTION_ENABLED"] = "0"

import argparse
import concurrent.futures
import dataclasses
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\ManuSift")
VAL_V2 = ROOT / "benchmarks" / "val_v2"
GOLD_PATH = VAL_V2 / "manifests" / "gold.v2.json"
VERIFY_SEAL = VAL_V2 / "scripts" / "verify_val_v2_seal.py"
DEFAULT_CACHE = VAL_V2 / "eval_cache" / "v0_3_1_sealed"


def _init_worker() -> None:
    for k in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "OPENCV_FOR_THREADS_NUM",
    ):
        os.environ[k] = "1"
    os.environ["MANUSIFT_CROSSREF_OFFLINE"] = "1"
    os.environ["MANUSIFT_OPENALEX_ENABLED"] = "0"
    os.environ["MANUSIFT_DAS_RESOLUTION_ENABLED"] = "0"
    import cv2

    cv2.setNumThreads(1)
    from manusift_core.engine import _DETECTOR_SPECS, load_detector

    for spec in _DETECTOR_SPECS:
        try:
            load_detector(spec.name)
        except Exception:
            pass


def _safe_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _safe_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_safe_jsonable(x) for x in obj]
    if dataclasses.is_dataclass(obj):
        return _safe_jsonable(dataclasses.asdict(obj))
    return str(obj)


def _eval_one(task: tuple[dict[str, Any], str, str, bool]) -> dict[str, Any]:
    rec, cache_dir_s, tier, overwrite = task
    cache_dir = Path(cache_dir_s)
    sha = rec["pdf_sha256"]
    doi = rec["doi"]
    label = rec["label"]
    out_path = cache_dir / f"{sha}.json"

    if not overwrite and out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            if old.get("status") == "ok":
                return {
                    "doi": doi,
                    "status": "cached_ok",
                    "duration_s": float(old.get("duration_s", 0.0)),
                    "ingest_s": float(old.get("ingest_s", 0.0)),
                    "screen_s": float(old.get("screen_s", 0.0)),
                    "n_err": len(old.get("detector_errors") or {}),
                }
        except Exception:
            pass

    from manusift_core import CoreConfig, ingest_document, normalize_finding, run_screening
    from manusift_core.engine import compute_verdict
    from manusift_core.postprocess import aggregate_findings, calibrate_findings

    def _ser_f(f: Any) -> dict[str, Any]:
        nf = normalize_finding(f)
        return {
            "finding_id": f.finding_id,
            "detector": f.detector,
            "severity": f.severity,
            "title": f.title,
            "evidence_summary": f.evidence,
            "location": f.location,
            "raw": _safe_jsonable(f.raw),
            "normalized": _safe_jsonable(nf),
        }

    def _ser_i(iss: Any) -> dict[str, Any]:
        return {
            "issue_id": getattr(iss, "issue_id", ""),
            "severity": getattr(iss, "severity", ""),
            "title": getattr(iss, "title", ""),
            "detectors": list(getattr(iss, "detectors", [])),
            "finding_ids": list(getattr(iss, "finding_ids", [])),
            "location": getattr(iss, "location", ""),
        }

    pdf_path = Path(rec["pdf_path"])
    raw_comps = rec.get("companion_files") or []
    companions = [Path(c["path"] if isinstance(c, dict) else c) for c in raw_comps]
    missing_comps = [str(p) for p in companions if not p.exists()]
    if missing_comps:
        raise FileNotFoundError(f"Missing sealed companion files for {doi}: {missing_comps}")

    t0 = time.perf_counter()
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"ms_valv2_{sha[:10]}_"))
    try:
        cfg = CoreConfig(
            cache_dir=tmp_dir / "_cache",
            fingerprint_index_path=tmp_dir / "fp_isolated.sqlite",
            crossref_enabled=False,
            openalex_enabled=False,
            das_resolution_enabled=False,
            finding_calibrate=False,
        )
        doc = ingest_document(
            pdf_path,
            trace_id=sha[:12],
            work_dir=tmp_dir,
            companion_paths=companions or None,
            config=cfg,
        )
        ingest_s = round(time.perf_counter() - t0, 4)

        t1 = time.perf_counter()
        raw_outcome = run_screening(doc, tier=tier, config=cfg)
        screen_s = round(time.perf_counter() - t1, 4)

        front_text = "\n".join(
            b.text for b in getattr(doc, "text_blocks", []) if getattr(b, "page", 99) < 2
        )
        doc_meta = _safe_jsonable(getattr(doc, "metadata", None) or {})

        calibrated = calibrate_findings(
            raw_outcome.findings,
            metadata=getattr(doc, "metadata", None),
            text=front_text,
        )
        issues = aggregate_findings(calibrated)
        verdict, score = compute_verdict(issues, findings=calibrated)
        dur_s = round(time.perf_counter() - t0, 4)

        payload = {
            "pair_id": rec.get("pair_id"),
            "cohort": rec.get("cohort"),
            "shard": rec.get("shard"),
            "doi": doi,
            "label": label,
            "split": "val_v2",
            "domain": rec.get("domain"),
            "modality": rec.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped")),
            "has_tabular_companion": bool(rec.get("has_tabular_companion")),
            "verifiable_paper": bool(rec.get("verifiable_paper")),
            "refusal_slice": bool(rec.get("refusal_slice")),
            "pdf_sha256": sha,
            "tier": tier,
            "status": "ok",
            "ingest_s": ingest_s,
            "screen_s": screen_s,
            "duration_s": dur_s,
            "page_count": len(getattr(doc, "pages", []) or []),
            "image_count": len(getattr(doc, "images", []) or []),
            "table_count": len(getattr(doc, "tables", []) or []),
            "companion_count": len(companions),
            "doc_metadata": doc_meta,
            "front_text_head": front_text[:4000],
            "verdict": verdict,
            "score": score,
            "evidence_coverage": (
                raw_outcome.evidence_coverage.to_dict()
                if getattr(raw_outcome, "evidence_coverage", None) is not None
                else None
            ),
            "raw_finding_count": len(raw_outcome.findings),
            "calibrated_finding_count": len(calibrated),
            "issue_count": len(issues),
            "raw_findings": [_ser_f(f) for f in raw_outcome.findings],
            "calibrated_findings": [_ser_f(f) for f in calibrated],
            "issues": [_ser_i(i) for i in issues],
            "steps": [_safe_jsonable(s) for s in raw_outcome.steps],
            "detector_errors": _safe_jsonable(raw_outcome.detector_errors),
        }
        tmp_out = out_path.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_out.replace(out_path)
        return {
            "doi": doi,
            "status": "ok",
            "duration_s": dur_s,
            "ingest_s": ingest_s,
            "screen_s": screen_s,
            "n_err": len(raw_outcome.detector_errors or {}),
            "verdict": verdict,
            "label": label,
            "high_n": sum(1 for f in calibrated if f.severity in ("high", "critical")),
        }
    except Exception as exc:
        dur_s = round(time.perf_counter() - t0, 4)
        payload = {
            "pair_id": rec.get("pair_id"),
            "cohort": rec.get("cohort"),
            "doi": doi,
            "label": label,
            "split": "val_v2",
            "pdf_sha256": sha,
            "tier": tier,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "duration_s": dur_s,
        }
        tmp_out = out_path.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_out.replace(out_path)
        return {
            "doi": doi,
            "status": "error",
            "duration_s": dur_s,
            "ingest_s": 0.0,
            "screen_s": 0.0,
            "n_err": 1,
            "verdict": "error",
            "label": label,
            "high_n": 0,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-sealed-val-v2", action="store_true", required=True)
    ap.add_argument("--cohort", choices=["all", "excel_paired", "multimodal_non_excel"], default="all")
    ap.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--tier", default="full")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()

    # 1. Pre-flight cryptographic seal verification
    sv = subprocess.run([sys.executable, str(VERIFY_SEAL)], capture_output=True, text=True)
    if sv.returncode != 0:
        raise SystemExit(f"SEAL VERIFICATION FAILED BEFORE EVAL:\n{sv.stdout}\n{sv.stderr}")
    print(f"[val_v2-eval] PRE-FLIGHT {sv.stdout.strip()}", flush=True)

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    recs = list(gold.get("records") or [])
    if args.cohort != "all":
        recs = [r for r in recs if r.get("cohort") == args.cohort]

    args.cache_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"[val_v2-eval] cohort={args.cohort} n={len(recs)} workers={args.workers} cache={args.cache_dir}",
        flush=True,
    )

    tasks = [(r, str(args.cache_dir), args.tier, args.overwrite) for r in recs]
    t_wall = time.perf_counter()
    counts: Counter[str] = Counter()
    durs: list[float] = []
    ings: list[float] = []
    scrs: list[float] = []
    det_errs = 0
    neg_high = 0
    pos_high = 0

    with concurrent.futures.ProcessPoolExecutor(
        max_workers=args.workers, initializer=_init_worker
    ) as ex:
        for idx, res in enumerate(ex.map(_eval_one, tasks), start=1):
            counts[res["status"]] += 1
            durs.append(res["duration_s"])
            ings.append(res["ingest_s"])
            scrs.append(res["screen_s"])
            det_errs += int(res["n_err"])
            if res.get("high_n", 0) > 0:
                if res.get("label") == "negative":
                    neg_high += 1
                elif res.get("label") == "positive":
                    pos_high += 1
            if idx % 20 == 0 or idx == len(tasks):
                wall = time.perf_counter() - t_wall
                print(
                    f"[val_v2-eval:{args.cohort}] {idx}/{len(tasks)} wall={wall:.1f}s "
                    f"counts={dict(counts)} mean_ms={statistics.mean(durs)*1000:.1f} "
                    f"med_ms={statistics.median(durs)*1000:.1f} det_errs={det_errs} "
                    f"neg_high={neg_high} pos_high={pos_high}",
                    flush=True,
                )

    durs_sorted = sorted(durs)
    p90 = durs_sorted[int(0.90 * (len(durs_sorted) - 1))] if durs_sorted else 0.0
    print(
        f"[val_v2-eval:{args.cohort}] DONE n={len(recs)} wall={time.perf_counter()-t_wall:.1f}s "
        f"counts={dict(counts)} det_errs={det_errs}\n"
        f"  INGEST mean={statistics.mean(ings)*1000:.1f}ms med={statistics.median(ings)*1000:.1f}ms\n"
        f"  SCREEN mean={statistics.mean(scrs)*1000:.1f}ms med={statistics.median(scrs)*1000:.1f}ms\n"
        f"  TOTAL  mean={statistics.mean(durs)*1000:.1f}ms med={statistics.median(durs)*1000:.1f}ms "
        f"p90={p90*1000:.1f}ms max={max(durs)*1000:.1f}ms",
        flush=True,
    )


if __name__ == "__main__":
    main()
