"""Fast offline calibration & aggregation replay on cached raw_findings.

Reconstructs Finding objects from `raw_findings` stored by `06_eval_core_worker.py`,
re-runs the current `manusift_core.postprocess.calibrate_findings`, `aggregate_findings`,
and `manusift_core.engine.compute_verdict`, and writes updated cache files to `--dst-cache`
so `07_analyze_core_eval.py` can compare baseline vs calibrated versions in ~2 seconds.

Usage:
  python -X utf8 08_replay_calibration.py --split dev --src-cache benchmarks/bench_500/eval_cache/baseline_v0 --dst-cache benchmarks/bench_500/eval_cache/replay_v1
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

from manusift_core import normalize_finding
from manusift_core.contracts import Finding
from manusift_core.engine import compute_verdict
from manusift_core.postprocess import aggregate_findings, calibrate_findings

ROOT = Path(r"D:\ManuSift")
GOLD_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "gold.v2.json"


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


def _reconstruct_finding(fd: dict[str, Any], trace_id: str) -> Finding:
    return Finding(
        finding_id=str(fd.get("finding_id") or ""),
        trace_id=trace_id,
        detector=str(fd.get("detector") or ""),
        severity=str(fd.get("severity") or "info"),  # type: ignore[arg-type]
        title=str(fd.get("title") or ""),
        evidence=str(fd.get("evidence_summary") or fd.get("evidence") or ""),
        location=str(fd.get("location") or ""),
        raw=dict(fd.get("raw") or {}),
    )


def _serialize_finding(f: Finding) -> dict[str, Any]:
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
    ap.add_argument("--split", choices=["dev", "calib"], default="dev")
    ap.add_argument("--src-cache", required=True)
    ap.add_argument("--dst-cache", required=True)
    args = ap.parse_args()

    src_dir = Path(args.src_cache)
    if not src_dir.is_absolute():
        src_dir = ROOT / src_dir
    dst_dir = Path(args.dst_cache)
    if not dst_dir.is_absolute():
        dst_dir = ROOT / dst_dir
    dst_dir.mkdir(parents=True, exist_ok=True)

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    recs = [r for r in gold["records"] if r["split"] == args.split]

    t0 = time.perf_counter()
    replayed = copied_non_ok = missing = 0
    for rec in recs:
        sha = rec["pdf_sha256"]
        src_p = src_dir / f"{sha}.json"
        dst_p = dst_dir / f"{sha}.json"
        if not src_p.exists():
            missing += 1
            continue
        data = json.loads(src_p.read_text(encoding="utf-8"))
        if data.get("status") != "ok":
            dst_p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            copied_non_ok += 1
            continue

        trace_id = sha[:12]
        raw_findings = [_reconstruct_finding(fd, trace_id) for fd in (data.get("raw_findings") or [])]
        calibrated = calibrate_findings(
            raw_findings,
            metadata=data.get("doc_metadata") or None,
            text=data.get("front_text_head") or None,
        )
        issues = aggregate_findings(calibrated)
        verdict, score = compute_verdict(issues)

        out = dict(data)
        out["verdict"] = verdict
        out["score"] = score
        out["calibrated_finding_count"] = len(calibrated)
        out["issue_count"] = len(issues)
        out["calibrated_findings"] = [_serialize_finding(f) for f in calibrated]
        out["issues"] = [_serialize_issue(i) for i in issues]

        tmp_p = dst_p.with_suffix(".json.tmp")
        tmp_p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        tmp_p.replace(dst_p)
        replayed += 1

    elapsed = round(time.perf_counter() - t0, 2)
    print(f"REPLAY DONE split={args.split} replayed={replayed} non_ok={copied_non_ok} missing={missing} elapsed={elapsed}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
