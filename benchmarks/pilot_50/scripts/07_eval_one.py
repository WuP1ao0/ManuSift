"""Single-paper manusift-core screening worker (invoked by 07_eval_core.py).

Usage: 07_eval_one.py DOI PDFPATH SLUG TIER [companion...]
Writes results/eval/<slug>.json with normalized findings.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS, write_json  # noqa: E402


def main() -> int:
    doi, pdf_s, slug_, tier = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
    companions = [Path(p) for p in sys.argv[5:] if Path(p).exists()]
    t0 = time.time()
    out = {"doi": doi, "status": "ok", "findings": [], "steps": [], "detector_errors": {}}
    try:
        from manusift_core import ingest_document, normalize_finding, run_screening
        work = RESULTS.parent / "data" / "work" / slug_
        doc = ingest_document(Path(pdf_s), trace_id=slug_, work_dir=work, companion_paths=companions or None)
        outcome = run_screening(doc, tier=tier)
        out["findings"] = [normalize_finding(f) for f in outcome.findings]
        out["raw_findings"] = [{"detector": f.detector, "severity": f.severity, "title": f.title,
                                "evidence": (f.evidence or "")[:400], "location": f.location,
                                "raw": {k: v for k, v in (f.raw or {}).items()
                                        if isinstance(v, (str, int, float, bool)) or v is None}} for f in outcome.findings]
        out["steps"] = [{"detector": s.detector, "status": s.status, "duration_ms": s.duration_ms,
                         "finding_count": s.finding_count, "reason": s.reason} for s in outcome.steps]
        out["detector_errors"] = outcome.detector_errors
        out["verdict"] = outcome.verdict
        out["score"] = outcome.score
        out["issues"] = [{"detector": i.detector if hasattr(i, "detector") else None,
                          "severity": getattr(i, "severity", None),
                          "title": getattr(i, "title", "")} for i in (outcome.issues or [])]
    except Exception as exc:  # noqa: BLE001
        out["status"] = "error"
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["duration_s"] = round(time.time() - t0, 1)
    dest = RESULTS / "eval" / f"{slug_}.json"
    write_json(dest, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
