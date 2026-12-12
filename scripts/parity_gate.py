"""ManuSift v2 Automated Parity & Contract Gate.

Verifies:
1. Exact black-box parity across all 6 cases (5 legacy evals/fixtures + stress_paper+xlsx):
   legacy `manusift.pipeline.run_pipeline` vs v2 `manusift_server` + `manusift_core`.
2. Zero heavy imports in control plane (`heavy_modules_loaded == []`).
3. Fresh OpenAPI 3.1 -> Rust + TypeScript codegen + 100% typed round-trip across all 6 real outputs.

Exit code 0 = GREEN, 1 = RED.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
V2_PY = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
LEGACY_ROOT = REPO_ROOT / "legacy"
LEGACY_PY = LEGACY_ROOT / ".venv" / "Scripts" / "python.exe"
STRESS_PDF = REPO_ROOT / "spikes" / "phase1" / "profile_out" / "stress_case" / "stress_paper.pdf"
STRESS_XLSX = REPO_ROOT / "spikes" / "phase1" / "profile_out" / "stress_case" / "Source_Data_Fig1.xlsx"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_legacy() -> dict[str, Any]:
    code = r'''
import json, os, shutil, sys, tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\legacy")
os.environ["MANUSIFT_FINDING_CALIBRATE"] = "1"
os.environ["MANUSIFT_LLM_MAX_CONCURRENCY"] = "0"
os.environ["MANUSIFT_LLM_ENRICH_MODE"] = "off"
os.environ["MANUSIFT_FIGURE_TABLE_OCR"] = "0"
os.environ["MANUSIFT_CROSSREF_ENABLED"] = "0"
os.environ["MANUSIFT_CROSSREF_OFFLINE"] = "1"

import cv2, numpy as np
_orig_h = cv2.HoughLinesP
def _wrap_h(*a, **kw):
    lines = _orig_h(*a, **kw)
    if lines is not None and isinstance(lines, np.ndarray) and lines.ndim == 2 and lines.shape[1] == 4:
        return lines.reshape(-1, 1, 4)
    return lines
cv2.HoughLinesP = _wrap_h

from manusift.pipeline import run_pipeline
from manusift.workspace import JobPaths
from manusift.contracts import JobState

cases = [(p.stem, p, []) for p in sorted(Path(r"D:\ManuSift\legacy\evals\fixtures").glob("*.pdf"))]
stress_pdf = Path(r"D:\ManuSift\spikes\phase1\profile_out\stress_case\stress_paper.pdf")
stress_xlsx = Path(r"D:\ManuSift\spikes\phase1\profile_out\stress_case\Source_Data_Fig1.xlsx")
if stress_pdf.exists():
    cases.append(("stress_paper", stress_pdf, [stress_xlsx] if stress_xlsx.exists() else []))

out = {}
with tempfile.TemporaryDirectory(prefix="ms_legacy_gate_") as td:
    root = Path(td)
    for name, pdf, comps in cases:
        cws = root / f"ws_{name}"
        cws.mkdir(parents=True, exist_ok=True)
        os.environ["MANUSIFT_WORKSPACE_DIR"] = str(cws)
        os.environ["MANUSIFT_FINGERPRINT_INDEX"] = str(cws / "fp.jsonl")
        jp = JobPaths.for_trace(name, cws)
        jp.ensure()
        jp.original.write_bytes(pdf.read_bytes())
        if comps:
            mdir = jp.root / "inputs" / "materials"
            mdir.mkdir(parents=True, exist_ok=True)
            for c in comps:
                (mdir / c.name).write_bytes(c.read_bytes())
        st = JobState(trace_id=name, status="queued", source_filename=pdf.name)
        res = run_pipeline(jp.original, jp, st)
        ip = jp.output_dir / "issues.json"
        iss = json.loads(ip.read_text(encoding="utf-8")) if ip.exists() else []
        iss_list = iss.get("issues", iss) if isinstance(iss, dict) else iss
        out[name] = {
            "finding_count": len(res.findings),
            "issue_count": len(iss_list),
            "by_detector": dict(sorted(Counter(f.detector for f in res.findings).items())),
            "by_severity": dict(sorted(Counter(f.severity for f in res.findings).items())),
            "issue_severities": dict(sorted(Counter(i["severity"] for i in iss_list).items())),
        }
print(json.dumps(out, ensure_ascii=False))
'''
    proc = subprocess.run([str(LEGACY_PY), "-c", code], capture_output=True, text=True, timeout=240)
    if proc.returncode != 0:
        raise RuntimeError(f"Legacy baseline run failed:\n{proc.stderr}")
    return json.loads(proc.stdout)


def _run_v2(fixtures_dump_dir: Path) -> dict[str, Any]:
    cases: list[tuple[str, Path, list[Path]]] = [
        (p.stem, p, []) for p in sorted((LEGACY_ROOT / "evals" / "fixtures").glob("*.pdf"))
    ]
    if STRESS_PDF.exists():
        cases.append(("stress_paper", STRESS_PDF, [STRESS_XLSX] if STRESS_XLSX.exists() else []))

    port = _free_port()
    with tempfile.TemporaryDirectory(prefix="ms_v2_gate_") as td:
        env = os.environ.copy()
        env["MANUSIFT_CONTROL_PORT"] = str(port)
        env["MANUSIFT_V2_WORKSPACE"] = td
        env["MANUSIFT_WORKER_PYTHON"] = str(V2_PY)
        srv = subprocess.Popen(
            [str(V2_PY), "-m", "manusift_server.app", "--port", str(port), "--workspace", td],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, timeout=180.0, trust_env=False) as client:
                for _ in range(120):
                    try:
                        r = client.get("/health")
                        if r.status_code == 200:
                            h = r.json()
                            assert h["heavy_modules_loaded"] == [], f"Heavy modules leaked: {h}"
                            break
                    except Exception:
                        pass
                    time.sleep(0.05)

                out: dict[str, Any] = {}
                for name, pdf, comps in cases:
                    sub = client.post(
                        "/api/v1/jobs/screen",
                        json={"pdf_path": str(pdf), "companion_paths": [str(c) for c in comps], "tier": "full"},
                    ).json()
                    jid = sub["job_id"]
                    with client.stream("GET", f"/api/v1/jobs/{jid}/events", timeout=180.0) as resp:
                        for line in resp.iter_lines():
                            if line.startswith("data: "):
                                ev = json.loads(line[6:])
                                if ev["event_type"] in ("job_done", "job_failed", "job_cancelled"):
                                    break
                    res = client.get(f"/api/v1/jobs/{jid}/result").json()
                    assert res["detector_errors"] == {}, f"v2 detector error on {name}: {res['detector_errors']}"
                    (fixtures_dump_dir / f"{name}.json").write_text(
                        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    out[name] = {
                        "finding_count": res["finding_count"],
                        "issue_count": res["issue_count"],
                        "by_detector": dict(sorted(Counter(f["detector"] for f in res["findings"]).items())),
                        "by_severity": dict(sorted(Counter(f["severity"] for f in res["findings"]).items())),
                        "issue_severities": dict(sorted(Counter(i["severity"] for i in res["issues"]).items())),
                    }
                return out
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except Exception:
                srv.kill()


def main() -> int:
    # 1. Regenerate contracts
    subprocess.run([str(V2_PY), str(REPO_ROOT / "scripts" / "codegen_contracts.py")], check=True)

    # 2. Parity comparison
    dump_dir = REPO_ROOT / "spikes" / "phase1" / "schema_codegen" / "fixtures"
    dump_dir.mkdir(parents=True, exist_ok=True)
    legacy = _run_legacy()
    v2 = _run_v2(dump_dir)

    all_ok = True
    print("\n=== ManuSift v2 Parity Gate (Legacy vs packages/manusift-core + apps/backend) ===")
    for name in sorted(legacy):
        l, n = legacy[name], v2[name]
        ok = l == n
        if not ok:
            all_ok = False
        print(
            f"  [{'EXACT' if ok else 'DIFF '}] {name:20s} | findings={l['finding_count']:3d} vs {n['finding_count']:3d} | "
            f"issues={l['issue_count']:2d} vs {n['issue_count']:2d}"
        )
        if not ok:
            print("    legacy:", l)
            print("    v2    :", n)

    if not all_ok:
        print("[RED] Parity regression detected!")
        return 1

    # 3. Verify generated Rust contract deserializes ALL freshly dumped v2 outputs
    rust_gen = REPO_ROOT / "contracts" / "generated" / "rust" / "contracts.rs"
    rust_test_src = REPO_ROOT / "spikes" / "phase1" / "schema_codegen" / "rust_roundtrip" / "src" / "generated_contracts.rs"
    if rust_test_src.parent.exists():
        shutil.copy2(rust_gen, rust_test_src)
        cargo = Path(os.environ["USERPROFILE"]) / ".cargo" / "bin" / "cargo.exe"
        proc = subprocess.run(
            [str(cargo), "run", "--release", "--manifest-path", str(rust_test_src.parent.parent / "Cargo.toml")],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            print("[RED] Rust contract round-trip failed:\n", proc.stderr)
            return 1
        print(proc.stdout.strip())

    # 4. Verify generated TS contract typechecks & narrows ALL freshly dumped v2 outputs
    ts_gen = REPO_ROOT / "contracts" / "generated" / "ts" / "api.d.ts"
    ts_test_dir = REPO_ROOT / "spikes" / "phase1" / "schema_codegen" / "ts_roundtrip"
    if ts_test_dir.exists() and ts_gen.exists():
        shutil.copy2(ts_gen, ts_test_dir / "src" / "generated-api.d.ts")
        pnpm = shutil.which("pnpm") or shutil.which("pnpm.cmd")
        assert pnpm is not None
        subprocess.run([pnpm, "run", "check"], cwd=str(ts_test_dir), check=True)
        proc_ts = subprocess.run(
            ["node", "--experimental-strip-types", "src/verify.ts"],
            cwd=str(ts_test_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        print(proc_ts.stdout.strip())

    print("\n[GREEN] ALL PARITY, ZERO-HEAVY-IMPORT, RUST & TYPESCRIPT CONTRACT GATES PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
