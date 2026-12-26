"""Fast offline unit tests for the ManuSift eval harness, loop gate, and corpus manifests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_SCRIPTS_DIR = REPO_ROOT / "scripts" / "eval"
if str(EVAL_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_SCRIPTS_DIR))

import check_loop_gate  # noqa: E402
import fetch_corpus  # noqa: E402
import run_benchmark  # noqa: E402


def _write_state(path: Path, overrides: dict | None = None) -> Path:
    state = {
        "enabled": True,
        "paused_for_human": False,
        "cycle_count": 0,
        "max_cycles": 48,
        "consecutive_no_gain": 0,
        "plateau_limit": 4,
        "holdout_every_k": 3,
        "baseline_dev_score": 50.0,
        "best_dev_score": 50.0,
        "baseline_holdout_score": 50.0,
        "best_holdout_score": 50.0,
    }
    if overrides:
        state.update(overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return path


def test_loop_gate_ready_when_clean(tmp_path: Path) -> None:
    state_path = _write_state(tmp_path / "experiments" / "loop_state.json")
    lock_path = tmp_path / "experiments" / ".loop.lock"
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        skip_git_check=True,
    )
    assert res["ready"] is True
    assert res["reason"] == "ok"


def test_loop_gate_pure_stdlib_isolated_mode(tmp_path: Path) -> None:
    state_path = _write_state(tmp_path / "loop_state.json")
    lock_path = tmp_path / ".loop.lock"
    proc = subprocess.run(
        [
            sys.executable,
            "-S",
            str(REPO_ROOT / "scripts" / "eval" / "check_loop_gate.py"),
            "--repo-root",
            str(tmp_path),
            "--state-path",
            str(state_path),
            "--lock-path",
            str(lock_path),
            "--skip-git-check",
            "--check",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ready"] is True


def test_loop_gate_blocks_disabled(tmp_path: Path) -> None:
    state_path = _write_state(tmp_path / "loop_state.json", {"enabled": False})
    lock_path = tmp_path / ".loop.lock"
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        skip_git_check=True,
    )
    assert res["ready"] is False
    assert res["reason"] == "loop_disabled"


def test_loop_gate_blocks_paused_for_human(tmp_path: Path) -> None:
    state_path = _write_state(
        tmp_path / "loop_state.json",
        {"paused_for_human": True, "pause_reason": "breaking_schema"},
    )
    lock_path = tmp_path / ".loop.lock"
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        skip_git_check=True,
    )
    assert res["ready"] is False
    assert res["reason"] == "paused_for_human"
    assert res["pause_reason"] == "breaking_schema"


def test_loop_gate_blocks_max_cycles(tmp_path: Path) -> None:
    state_path = _write_state(
        tmp_path / "loop_state.json",
        {"cycle_count": 48, "max_cycles": 48},
    )
    lock_path = tmp_path / ".loop.lock"
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        skip_git_check=True,
    )
    assert res["ready"] is False
    assert res["reason"] == "max_cycles_reached"


def test_loop_gate_blocks_plateau_limit(tmp_path: Path) -> None:
    state_path = _write_state(
        tmp_path / "loop_state.json",
        {"consecutive_no_gain": 4, "plateau_limit": 4},
    )
    lock_path = tmp_path / ".loop.lock"
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        skip_git_check=True,
    )
    assert res["ready"] is False
    assert res["reason"] == "plateau_limit_reached"


def test_loop_gate_lock_acquire_block_stale_recover_and_release(tmp_path: Path) -> None:
    state_path = _write_state(tmp_path / "loop_state.json")
    lock_path = tmp_path / ".loop.lock"
    t0 = time.time()

    acq = check_loop_gate.acquire_lock(lock_path, owner="w1", stale_after_s=100, now=t0)
    assert acq["acquired"] is True
    assert lock_path.is_file()

    # Active lock (alive current PID + fresh timestamp) blocks gate and second acquire
    res_active = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        stale_after_s=100,
        skip_git_check=True,
        now=t0 + 10,
    )
    assert res_active["ready"] is False
    assert res_active["reason"] == "lock_active"

    acq2 = check_loop_gate.acquire_lock(lock_path, owner="w2", stale_after_s=100, now=t0 + 10)
    assert acq2["acquired"] is False
    assert acq2["reason"] == "lock_active"

    # Expired lock is detected and reclaimed
    res_stale = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        stale_after_s=100,
        skip_git_check=True,
        now=t0 + 150,
    )
    assert res_stale["ready"] is True
    assert res_stale["stale_lock_detected"] is True
    assert res_stale["stale_lock_reason"] == "expired"

    acq3 = check_loop_gate.acquire_lock(lock_path, owner="w3", stale_after_s=100, now=t0 + 150)
    assert acq3["acquired"] is True
    assert acq3["reclaimed_stale"] is True

    rel = check_loop_gate.release_lock(lock_path)
    assert rel["released"] is True
    assert not lock_path.is_file()


def test_loop_gate_pid_liveness_reclaims_dead_pid_lock(tmp_path: Path) -> None:
    assert check_loop_gate.is_pid_alive(os.getpid()) is True
    assert check_loop_gate.is_pid_alive(0) is False
    assert check_loop_gate.is_pid_alive(-1) is False

    # Spawn and reap a short-lived child process so we have a guaranteed dead PID
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = child.pid
    child.wait(timeout=10)
    assert check_loop_gate.is_pid_alive(dead_pid) is False

    state_path = _write_state(tmp_path / "loop_state.json")
    lock_path = tmp_path / ".loop.lock"
    t0 = time.time()
    acq = check_loop_gate.acquire_lock(
        lock_path, owner="crashed-worker", stale_after_s=2400, now=t0, pid=dead_pid
    )
    assert acq["acquired"] is True

    # Even 1 second later, dead PID is immediately recognized as stale and reclaimable
    res = check_loop_gate.evaluate_gate(
        repo_root=tmp_path,
        state_path=state_path,
        lock_path=lock_path,
        stale_after_s=2400,
        skip_git_check=True,
        now=t0 + 1,
    )
    assert res["ready"] is True
    assert res["stale_lock_detected"] is True
    assert res["stale_lock_reason"] == "dead_pid"

    acq2 = check_loop_gate.acquire_lock(
        lock_path, owner="recovery-worker", stale_after_s=2400, now=t0 + 1
    )
    assert acq2["acquired"] is True
    assert acq2["reclaimed_stale"] is True
    assert acq2["reclaimed_reason"] == "dead_pid"


def test_loop_gate_ignores_cache_and_lock_paths() -> None:
    assert check_loop_gate._is_ignored_status_path("evals/cache/1706.03762.tar.gz") is True
    assert check_loop_gate._is_ignored_status_path("evals/.sealed_holdout/1412.6980.pdf") is True
    assert check_loop_gate._is_ignored_status_path("experiments/.loop.lock") is True
    assert check_loop_gate._is_ignored_status_path("packages/manusift-core/src/a.py") is False


def test_manifests_schema_counts_and_disjoint_splits() -> None:
    dev_path = REPO_ROOT / "evals" / "dev_manifest.json"
    holdout_path = REPO_ROOT / "evals" / "holdout_manifest.json"
    dev = json.loads(dev_path.read_text(encoding="utf-8"))
    holdout = json.loads(holdout_path.read_text(encoding="utf-8"))

    assert dev["split"] == "dev"
    assert holdout["split"] == "holdout"
    assert len(dev["artifacts"]) == 9
    assert len(holdout["artifacts"]) == 6

    def _counts(data: dict) -> dict[str, int]:
        out: dict[str, int] = {}
        for art in data["artifacts"]:
            assert len(art["sha256"]) == 64
            assert int(art["size_bytes"]) > 0
            assert art["url"].startswith("https://")
            out[art["kind"]] = out.get(art["kind"], 0) + 1
        return out

    assert _counts(dev) == {"arxiv_latex": 4, "arxiv_pdf": 1, "pmc_jats": 2, "github_repo": 2}
    assert _counts(holdout) == {"arxiv_latex": 3, "arxiv_pdf": 1, "pmc_jats": 1, "github_repo": 1}

    dev_ids = {a["id"] for a in dev["artifacts"]}
    holdout_ids = {a["id"] for a in holdout["artifacts"]}
    assert dev_ids.isdisjoint(holdout_ids)

    dev_shas = {a["sha256"] for a in dev["artifacts"]}
    holdout_shas = {a["sha256"] for a in holdout["artifacts"]}
    assert dev_shas.isdisjoint(holdout_shas)


def test_fetch_corpus_rate_limits_arxiv_pdf_as_arxiv(monkeypatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(fetch_corpus.time, "sleep", lambda dt: slept.append(dt))
    last: dict[str, float] = {"arxiv": fetch_corpus.time.monotonic()}
    fetch_corpus._rate_limit_sleep(last, "arxiv_pdf")
    assert len(slept) == 1
    assert slept[0] > 2.5


def test_clean_table_rate_penalizes_latex_leakage_and_unparsed_numbers() -> None:
    clean_doc = {
        "tables": [
            {
                "table_id": "t1",
                "headers": ["Model", "BLEU", "F1"],
                "rows": [["Base", "27.3", "91.4"], ["Big", "28.4", "92.7"]],
            }
        ]
    }
    clean_targets = {
        "target_cells": [
            {"table_id": "t1", "row_idx": 0, "col_idx": 1, "numeric_value": 27.3},
            {"table_id": "t1", "row_idx": 0, "col_idx": 2, "numeric_value": 91.4},
            {"table_id": "t1", "row_idx": 1, "col_idx": 1, "numeric_value": 28.4},
            {"table_id": "t1", "row_idx": 1, "col_idx": 2, "numeric_value": 92.7},
        ]
    }
    res_clean = run_benchmark.compute_clean_table_rate(clean_doc, clean_targets)
    assert res_clean["clean_table_rate"] == 1.0
    assert res_clean["dirty_cells"] == 0

    leaky_doc = {
        "tables": [
            {
                "table_id": "t1",
                "headers": [r"\textbf{Model}", r"\multicolumn{2}{c}{BLEU}"],
                "rows": [
                    [r"\multirow{2}{*}{LoRA} \\", "87.1±.0"],
                    [r"\cmidrule{1-2} Base", "28.4"],
                ],
            }
        ]
    }
    partial_targets = {
        "target_cells": [
            {"table_id": "t1", "row_idx": 1, "col_idx": 1, "numeric_value": 28.4},
        ]
    }
    res_leaky = run_benchmark.compute_clean_table_rate(leaky_doc, partial_targets)
    assert res_leaky["dirty_cells"] == 4
    assert res_leaky["markup_clean_rate"] < 0.5
    assert res_leaky["numeric_parse_rate"] == 0.5
    assert res_leaky["clean_table_rate"] < 0.5


def test_non_saturating_efficiency_scoring_curves() -> None:
    # Previous v0.4.0 numbers (84.35% token reduction, 2711 schema tokens, 25ms boot) MUST NOT saturate at 100
    s_cur, b_cur = run_benchmark.compute_efficiency_score(
        token_reduction_pct=84.35,
        schema_tokens=2711,
        cold_boot_ms=25.0,
        cache_hit_rate=1.0,
        cached_rpc_ms=15.0,
        stdio_clean_framing=True,
        tool_count=15,
    )
    assert s_cur < 95.0
    assert b_cur["token_reduction_component"] < 90.0
    assert 70.0 < b_cur["schema_compactness_component"] < 80.0
    assert b_cur["cold_boot_component"] < 100.0

    # Strict monotonicity: improving token reduction, schema tokens, cold boot, and cached RPC raises score
    s_better, _ = run_benchmark.compute_efficiency_score(
        token_reduction_pct=95.0,
        schema_tokens=2000,
        cold_boot_ms=15.0,
        cache_hit_rate=1.0,
        cached_rpc_ms=15.0,
        stdio_clean_framing=True,
        tool_count=15,
    )
    assert s_better == 100.0
    assert s_better > s_cur

    s_slow_rpc, b_slow = run_benchmark.compute_efficiency_score(
        token_reduction_pct=95.0,
        schema_tokens=2000,
        cold_boot_ms=15.0,
        cache_hit_rate=1.0,
        cached_rpc_ms=275.0,
        stdio_clean_framing=True,
        tool_count=15,
    )
    assert b_slow["cached_rpc_latency_component"] == 50.0
    assert s_slow_rpc < 100.0

    # Schema boundary check: 3500 tokens gives exactly 50% schema compactness component
    _, b_3500 = run_benchmark.compute_efficiency_score(
        token_reduction_pct=95.0,
        schema_tokens=3500,
        cold_boot_ms=15.0,
        cache_hit_rate=1.0,
        cached_rpc_ms=10.0,
        stdio_clean_framing=True,
        tool_count=15,
    )
    assert b_3500["schema_compactness_component"] == 50.0


def test_synthesize_repo_requirements_priority_and_pypi_mapping(tmp_path: Path) -> None:
    # 1. AST fallback maps import aliases and filters build-only/stdlib modules
    r_ast = tmp_path / "repo_ast"
    r_ast.mkdir()
    req_text, src = run_benchmark.synthesize_repo_requirements(
        r_ast,
        {
            "declared_python_deps": [],
            "undeclared_python_imports": ["sklearn", "cv2", "yaml", "torch", "setuptools", "json"],
        },
    )
    assert src == "audit_ast_imports"
    pkgs = req_text.splitlines()
    assert "scikit-learn" in pkgs
    assert "opencv-python-headless" in pkgs
    assert "PyYAML" in pkgs
    assert "torch" in pkgs
    assert "setuptools" not in pkgs
    assert "json" not in pkgs

    # 2. setup.py install_requires takes precedence over AST fallback
    r_setup = tmp_path / "repo_setup"
    r_setup.mkdir()
    (r_setup / "setup.py").write_text(
        'from setuptools import setup\nsetup(name="x", install_requires=["torch>=2.0", "numpy"])\n',
        encoding="utf-8",
    )
    req_setup, src_setup = run_benchmark.synthesize_repo_requirements(r_setup, {})
    assert src_setup == "setup.py"
    assert req_setup.splitlines() == ["torch>=2.0", "numpy"]

    # 3. pyproject.toml takes precedence over setup.py
    (r_setup / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["scipy>=1.10"]\n',
        encoding="utf-8",
    )
    req_pp, src_pp = run_benchmark.synthesize_repo_requirements(r_setup, {})
    assert src_pp == "pyproject.toml"
    assert req_pp.splitlines() == ["scipy>=1.10"]

    # 4. requirements.txt takes highest precedence
    (r_setup / "requirements.txt").write_text("# comment\npandas==2.2.0\n", encoding="utf-8")
    req_txt, src_txt = run_benchmark.synthesize_repo_requirements(r_setup, {})
    assert src_txt == "requirements.txt"
    assert req_txt.splitlines() == ["pandas==2.2.0"]


def test_holdout_summary_only_redacts_details() -> None:
    raw_report = {
        "split": "holdout",
        "gates_ok": True,
        "composite_score": 81.25,
        "subscores": {
            "ingest_score": 80.0,
            "repo_and_env_score": 85.0,
            "verify_score": 60.0,
            "efficiency_score": 91.2,
        },
        "verify_checks": {
            "corpus_equation_parse_yield": {"parsed": 0, "total": 20, "rate": 0.0},
        },
        "efficiency_metrics": {
            "token_reduction_pct": 85.0,
            "cold_boot_ms": 24.5,
            "cached_rpc_ms": 12.4,
            "schema_tokens": 2711,
            "tool_count": 15,
            "stdio_clean_framing": True,
            "cache_hit_parse_calls_zero_rate": 1.0,
        },
        "top_failure_clusters": [
            {
                "cluster": "secret_leak",
                "paper_ids": ["arxiv_1412_6980_pdf"],
                "detail": "raw snippet",
            }
        ],
        "per_artifact": [{"id": "arxiv_1412_6980_pdf", "error": "sensitive"}],
    }
    sanitized = run_benchmark.sanitize_holdout_report(raw_report)
    assert sanitized["summary_only"] is True
    assert sanitized["composite_score"] == 81.25
    assert sanitized["efficiency_metrics"]["cached_rpc_ms"] == 12.4
    assert "top_failure_clusters" not in sanitized
    assert "per_artifact" not in sanitized
    assert "verify_checks" not in sanitized
    assert "arxiv_1412_6980_pdf" not in json.dumps(sanitized)
    assert "raw snippet" not in json.dumps(sanitized)
