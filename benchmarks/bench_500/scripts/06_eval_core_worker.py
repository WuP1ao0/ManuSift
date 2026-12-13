"""Single-paper isolated manusift-core screening worker (thread-capped, strictly offline).

Saves BOTH raw_findings (pre-calibration) and calibrated_findings + issues + per-detector
step timings to `<out_json>`, then deletes the temporary ingest work_dir so disk stays clean.

Usage:
  python -X utf8 06_eval_core_worker.py --record-json <path> --out-json <path> [--tier full]
"""
from __future__ import annotations

import os

# Prevent OpenCV / BLAS / OpenMP thread oversubscription across parallel subprocesses!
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
import dataclasses
import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import cv2

cv2.setNumThreads(1)

from manusift_core import CoreConfig, ingest_document, normalize_finding, run_screening  # noqa: E402
from manusift_core.postprocess import aggregate_findings, calibrate_findings  # noqa: E402
from manusift_core.engine import compute_verdict  # noqa: E402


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


def _serialize_finding(f: Any) -> dict[str, Any]:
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


def _serialize_issue(iss: Any) -> dict[str, Any]:
    return {
        "issue_id": getattr(iss, "issue_id", ""),
        "severity": getattr(iss, "severity", ""),
        "title": getattr(iss, "title", ""),
        "detectors": list(getattr(iss, "detectors", [])),
        "finding_ids": list(getattr(iss, "finding_ids", [])),
        "location": getattr(iss, "location", ""),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record-json", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--tier", default="full")
    args = ap.parse_args()

    rec = json.loads(Path(args.record_json).read_text(encoding="utf-8"))
    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    pdf_path = Path(rec["pdf_path"])
    sha = rec["pdf_sha256"]
    doi = rec["doi"]
    label = rec["label"]
    companions = [Path(c) for c in (rec.get("companion_files") or []) if c and Path(c).exists()]

    t0 = time.perf_counter()
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"ms_eval_{sha[:10]}_"))
    try:
        cfg = CoreConfig(
            cache_dir=tmp_dir / "_cache",
            fingerprint_index_path=tmp_dir / "fp_isolated.sqlite",
            crossref_enabled=False,
            openalex_enabled=False,
            das_resolution_enabled=False,
            finding_calibrate=False,  # capture RAW pre-calibration findings first!
        )
        doc = ingest_document(
            pdf_path,
            trace_id=sha[:12],
            work_dir=tmp_dir,
            companion_paths=companions or None,
            config=cfg,
        )
        ingest_s = round(time.perf_counter() - t0, 3)

        t1 = time.perf_counter()
        raw_outcome = run_screening(doc, tier=args.tier, config=cfg)
        screen_s = round(time.perf_counter() - t1, 3)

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
        verdict, score = compute_verdict(issues)

        payload = {
            "doi": doi,
            "label": label,
            "split": rec.get("split"),
            "domain": rec.get("domain"),
            "modality": rec.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped")),
            "pdf_sha256": sha,
            "tier": args.tier,
            "status": "ok",
            "ingest_s": ingest_s,
            "screen_s": screen_s,
            "duration_s": round(time.perf_counter() - t0, 3),
            "page_count": len(getattr(doc, "pages", []) or []),
            "image_count": len(getattr(doc, "images", []) or []),
            "table_count": len(getattr(doc, "tables", []) or []),
            "companion_count": len(companions),
            "doc_metadata": doc_meta,
            "front_text_head": front_text[:4000],
            "verdict": verdict,
            "score": score,
            "raw_finding_count": len(raw_outcome.findings),
            "calibrated_finding_count": len(calibrated),
            "issue_count": len(issues),
            "raw_findings": [_serialize_finding(f) for f in raw_outcome.findings],
            "calibrated_findings": [_serialize_finding(f) for f in calibrated],
            "issues": [_serialize_issue(i) for i in issues],
            "steps": [_safe_jsonable(s) for s in raw_outcome.steps],
            "detector_errors": _safe_jsonable(raw_outcome.detector_errors),
        }
        tmp_out = out_path.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_out.replace(out_path)
        return 0
    except Exception as exc:
        payload = {
            "doi": doi,
            "label": label,
            "split": rec.get("split"),
            "domain": rec.get("domain"),
            "modality": rec.get("modality"),
            "watermark_stripped": bool(rec.get("watermark_stripped")),
            "pdf_sha256": sha,
            "tier": args.tier,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "duration_s": round(time.perf_counter() - t0, 3),
        }
        tmp_out = out_path.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_out.replace(out_path)
        return 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
