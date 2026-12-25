"""Fast offline unit tests for the ManuSift eval harness, loop gate, and corpus manifests."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_SCRIPTS_DIR = REPO_ROOT / "scripts" / "eval"
if str(EVAL_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_SCRIPTS_DIR))

import check_loop_gate  # noqa: E402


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

    # Active lock blocks gate and second acquire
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

    # Stale lock is detected and reclaimed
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

    acq3 = check_loop_gate.acquire_lock(lock_path, owner="w3", stale_after_s=100, now=t0 + 150)
    assert acq3["acquired"] is True
    assert acq3["reclaimed_stale"] is True

    rel = check_loop_gate.release_lock(lock_path)
    assert rel["released"] is True
    assert not lock_path.is_file()


def test_loop_gate_ignores_cache_and_lock_paths() -> None:
    assert check_loop_gate._is_ignored_status_path("evals/cache/1706.03762.tar.gz") is True
    assert check_loop_gate._is_ignored_status_path("evals/.sealed_holdout/1412.6980.tar.gz") is True
    assert check_loop_gate._is_ignored_status_path("experiments/.loop.lock") is True
    assert check_loop_gate._is_ignored_status_path("packages/manusift-core/src/a.py") is False


def test_manifests_schema_counts_and_disjoint_splits() -> None:
    dev_path = REPO_ROOT / "evals" / "dev_manifest.json"
    holdout_path = REPO_ROOT / "evals" / "holdout_manifest.json"
    dev = json.loads(dev_path.read_text(encoding="utf-8"))
    holdout = json.loads(holdout_path.read_text(encoding="utf-8"))

    assert dev["split"] == "dev"
    assert holdout["split"] == "holdout"
    assert len(dev["artifacts"]) == 8
    assert len(holdout["artifacts"]) == 5

    def _counts(data: dict) -> dict[str, int]:
        out: dict[str, int] = {}
        for art in data["artifacts"]:
            assert len(art["sha256"]) == 64
            assert int(art["size_bytes"]) > 0
            assert art["url"].startswith("https://")
            out[art["kind"]] = out.get(art["kind"], 0) + 1
        return out

    assert _counts(dev) == {"arxiv_latex": 4, "pmc_jats": 2, "github_repo": 2}
    assert _counts(holdout) == {"arxiv_latex": 3, "pmc_jats": 1, "github_repo": 1}

    dev_ids = {a["id"] for a in dev["artifacts"]}
    holdout_ids = {a["id"] for a in holdout["artifacts"]}
    assert dev_ids.isdisjoint(holdout_ids)

    dev_shas = {a["sha256"] for a in dev["artifacts"]}
    holdout_shas = {a["sha256"] for a in holdout["artifacts"]}
    assert dev_shas.isdisjoint(holdout_shas)


def test_holdout_summary_only_redacts_details() -> None:
    import run_benchmark  # noqa: E402

    raw_report = {
        "split": "holdout",
        "gates_ok": True,
        "composite_score": 81.25,
        "subscores": {
            "ingest_score": 80.0,
            "repo_and_env_score": 85.0,
            "verify_score": 90.0,
            "efficiency_score": 73.33,
        },
        "efficiency_metrics": {
            "token_reduction_pct": 55.0,
            "cold_boot_ms": 24.5,
            "schema_tokens": 2900,
            "tool_count": 15,
            "stdio_clean_framing": True,
            "cache_hit_parse_calls_zero_rate": 1.0,
        },
        "top_failure_clusters": [
            {"cluster": "secret_leak", "paper_ids": ["arxiv_1412_6980"], "detail": "raw snippet"}
        ],
        "per_artifact": [{"id": "arxiv_1412_6980", "error": "sensitive"}],
    }
    sanitized = run_benchmark.sanitize_holdout_report(raw_report)
    assert sanitized["summary_only"] is True
    assert sanitized["composite_score"] == 81.25
    assert "top_failure_clusters" not in sanitized
    assert "per_artifact" not in sanitized
    assert "arxiv_1412_6980" not in json.dumps(sanitized)
    assert "raw snippet" not in json.dumps(sanitized)
