"""Tests for P2-03 time-travel env planner/builder & P2-04 cross-OS air-gapped runner + M12 smoke."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from manusift_primitives.cas import CasStore
from manusift_primitives.escalation import EscalationCode

from manusift_sandbox.runner import (
    SandboxPolicyError,
    build_sandbox_argv,
    execute_in_sandbox,
    extrapolate_compute_budget,
    plan_smoke_test,
    probe_sandbox_backends,
)
from manusift_sandbox.time_travel import (
    build_time_travel_env,
    compute_anchor_date,
    map_date_to_bioconductor_release,
    plan_time_travel_env,
)

# ---------------------------------------------------------------------------
# 1. Time-Travel Date Anchoring & All 7 Ecosystems (P2-03)
# ---------------------------------------------------------------------------


def test_compute_anchor_date_precedence_and_grace_days() -> None:
    # Commit date wins over pub_date
    anchor, src = compute_anchor_date("2023-06-01", "2023-05-01", grace_days=14)
    assert anchor == "2023-05-15"
    assert src == "commit_date"

    # Falls back to pub_date when commit date absent
    anchor2, src2 = compute_anchor_date("2024-02-01", None, grace_days=14)
    assert anchor2 == "2024-02-15"
    assert src2 == "pub_date"

    # Falls back to today when both missing
    anchor3, src3 = compute_anchor_date(None, None)
    assert len(anchor3) == 10
    assert src3 == "fallback_today"


@pytest.mark.parametrize(
    ("anchor_date", "expected_bioc"),
    [
        ("2021-11-15", "3.14"),
        ("2022-06-01", "3.15"),
        ("2022-12-10", "3.16"),
        ("2023-06-01", "3.17"),
        ("2023-12-01", "3.18"),
        ("2024-06-15", "3.19"),
        ("2024-12-01", "3.20"),
        ("2025-06-01", "3.21"),
    ],
)
def test_bioconductor_release_date_mapping(anchor_date: str, expected_bioc: str) -> None:
    assert map_date_to_bioconductor_release(anchor_date) == expected_bioc


def test_plan_and_build_time_travel_env_all_7_ecosystems(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (repo / "renv.lock").write_text("{}\n", encoding="utf-8")
    (repo / "lean-toolchain").write_text("leanprover/lean4:v4.8.0\n", encoding="utf-8")

    spec = plan_time_travel_env(
        repo,
        pub_date="2024-05-01",
        repo_commit_date="2024-05-10",
        cuda_required=True,
    )
    assert spec["time_travel_policy"]["anchor_date"] == "2024-05-24"
    assert spec["time_travel_policy"]["anchor_source"] == "commit_date"

    ecos = spec["ecosystems"]
    assert set(ecos.keys()) == {
        "python",
        "conda_bioconda",
        "r_bioconductor",
        "julia",
        "formal_proofs",
        "guix",
        "nix",
    }
    assert "--exclude-newer" in ecos["python"]["command"]
    assert "2024-05-24T23:59:59Z" in ecos["python"]["command"]
    assert (
        ecos["r_bioconductor"]["posit_pm_url"] == "https://packagemanager.posit.co/cran/2024-05-24"
    )
    assert ecos["r_bioconductor"]["bioconductor_release"] == "3.19"
    assert set(spec["active_ecosystems"]) == {"formal_proofs", "python", "r_bioconductor"}

    # Hardened Dockerfile & Apptainer.def invariants
    assert "USER 65534:65534" in spec["dockerfile"]
    assert "PYTHONHASHSEED=0" in spec["dockerfile"]
    assert "CUBLAS_WORKSPACE_CONFIG=:4096:8" in spec["dockerfile"]
    assert "nvidia/cuda" in spec["dockerfile"]
    assert "Bootstrap: docker" in spec["apptainer_def"]
    assert "export TZ=UTC" in spec["apptainer_def"]

    # Build & verify CAS persistence + deterministic env_digest
    cas = CasStore(tmp_path / "cas")
    built1 = build_time_travel_env(
        spec,
        cas,
        backend="uv",
        execute_solver=False,
        requirements_text="numpy==1.26.4\nscipy==1.13.0\n",
    )
    built2 = build_time_travel_env(
        spec,
        cas,
        backend="uv",
        execute_solver=False,
        requirements_text="numpy==1.26.4\nscipy==1.13.0\n",
    )
    assert built1["ok"] is True
    assert built1["env_digest"].startswith("env_")
    assert built1["env_digest"] == built2["env_digest"]
    assert built1["lockfile_uri"].startswith("manusift://cas/")
    assert built1["dockerfile_uri"].startswith("manusift://cas/")
    assert built1["apptainer_uri"].startswith("manusift://cas/")
    assert built1["sbom_uri"].startswith("manusift://cas/")

    # Stored blobs exist and match SBOM
    sbom = json.loads(cas.get_bytes(built1["sbom_sha256"]).decode("utf-8"))
    assert sbom["env_digest"] == built1["env_digest"]
    assert sbom["artifacts"]["dockerfile"]["sha256"] == built1["dockerfile_sha256"]
    assert cas.has_blob(built1["lockfile_sha256"])
    assert cas.has_blob(built1["apptainer_sha256"])


# ---------------------------------------------------------------------------
# 2. Cross-OS Sandbox Probe, Hardened Argv & Windows Native Refusal (P2-04)
# ---------------------------------------------------------------------------


def test_probe_sandbox_backends_across_os() -> None:
    linux = probe_sandbox_backends(
        host_os="Linux",
        host_arch="x86_64",
        which_fn=lambda b: f"/usr/bin/{b}" if b in ("podman", "runsc", "docker") else None,
    )
    assert linux["recommended_backend"] == "podman_gvisor"
    assert linux["arch_drift_warning"] is None

    win = probe_sandbox_backends(
        host_os="Windows",
        host_arch="AMD64",
        which_fn=lambda b: "C:\\Windows\\System32\\wsl.exe" if b == "wsl" else None,
    )
    assert win["recommended_backend"] == "wsl2_podman"
    assert win["windows_native_forbidden"] is True

    mac = probe_sandbox_backends(
        host_os="Darwin",
        host_arch="arm64",
        which_fn=lambda b: "/opt/homebrew/bin/limactl" if b == "limactl" else None,
    )
    assert mac["recommended_backend"] == "lima_podman"
    assert mac["arch_drift_warning"] is not None
    assert "arm64_vs_x86_64" in mac["arch_drift_warning"]


@pytest.mark.parametrize(
    "backend",
    ["podman_gvisor", "podman", "docker", "wsl2_podman", "wsl2_docker", "lima_podman"],
)
def test_build_sandbox_argv_enforces_airgap_and_hardening(backend: str) -> None:
    argv = build_sandbox_argv(
        ["python3", "train.py"],
        backend=backend,
        image_ref="ghcr.io/manusift/repro:env_1234",
        workdir="/workspace",
        mounts_ro=[("/data/paper", "/inputs/paper")],
        output_dir="/work/out",
        profile="quick_smoke",
        gpu=True,
    )
    assert "--network=none" in argv
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--user=65534:65534" in argv
    assert "--pids-limit=256" in argv
    assert "--memory=4g" in argv
    assert "--cpus=2" in argv
    assert "/data/paper:/inputs/paper:ro" in argv
    assert "/work/out:/outputs:rw" in argv
    assert "PYTHONHASHSEED=0" in argv
    assert "CUBLAS_WORKSPACE_CONFIG=:4096:8" in argv
    if backend == "podman_gvisor":
        assert "--runtime=runsc" in argv
    if "docker" in backend:
        assert "--gpus" in argv
    else:
        assert "--device" in argv


def test_build_sandbox_argv_apptainer() -> None:
    argv = build_sandbox_argv(
        ["python3", "eval.py"],
        backend="apptainer",
        image_ref="/images/repro.sif",
        workdir="/workspace",
        mounts_ro=[("/scratch/ds", "/data")],
        gpu=True,
    )
    assert argv[:2] == ["apptainer", "exec"]
    assert "--containall" in argv
    assert "--network=none" in argv
    assert "--nv" in argv
    assert "/scratch/ds:/data:ro" in argv


def test_windows_native_execution_is_hard_forbidden() -> None:
    with pytest.raises(SandboxPolicyError) as exc_info:
        build_sandbox_argv(
            ["python", "train.py"],
            backend="native_windows",
            image_ref="img:latest",
            workdir="/workspace",
        )
    assert exc_info.value.error_code == "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN"
    assert "wsl2_podman" in str(exc_info.value)

    blocked = execute_in_sandbox(
        ["python", "train.py"],
        backend="native_windows",
        image_ref="img:latest",
        workdir="/workspace",
    )
    assert blocked["ok"] is False
    assert blocked["error_code"] == "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN"
    assert blocked["blocker_certificate"]["blocker_code"] == "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN"


def test_execute_in_sandbox_never_falls_back_when_backend_missing() -> None:
    res = execute_in_sandbox(
        ["python3", "run.py"],
        backend="podman_gvisor",
        image_ref="repro:1",
        workdir="/workspace",
        which_fn=lambda _: None,
    )
    assert res["ok"] is False
    assert res["status"] == "blocked"
    assert res["error_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"
    assert res["missing_binaries"] == ["podman", "runsc"]
    assert res["blocker_certificate"]["blocker_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"

    # Mocked runner execution succeeds cleanly
    seen_argv: list[str] = []

    def _fake_run(argv: list[str], *, timeout: int) -> SimpleNamespace:
        seen_argv.extend(argv)
        return SimpleNamespace(returncode=0, stdout="acc=0.91\n", stderr="")

    ok_res = execute_in_sandbox(
        ["python3", "run.py"],
        backend="docker",
        image_ref="repro:1",
        workdir="/workspace",
        which_fn=lambda b: "/usr/bin/docker" if b == "docker" else None,
        runner_fn=_fake_run,
    )
    assert ok_res["ok"] is True
    assert ok_res["network_mode"] == "none"
    assert "--network=none" in seen_argv
    assert ok_res["stdout"] == "acc=0.91\n"


# ---------------------------------------------------------------------------
# 3. Auto-Smoke Planner & Compute Budget Extrapolator (M12)
# ---------------------------------------------------------------------------


def test_plan_smoke_test_and_extrapolate_compute_budget() -> None:
    plan = plan_smoke_test(
        ["python3", "train.py", "--epochs", "100", "--lr", "1e-4"],
        cli_flags=["--epochs", "--max_steps", "--batch_size", "--lr"],
    )
    assert "--epochs" in plan["smoke_cmd"]
    ep_idx = plan["smoke_cmd"].index("--epochs")
    assert plan["smoke_cmd"][ep_idx + 1] == "1"
    assert "--max_steps" in plan["smoke_cmd"]
    assert "--batch_size" in plan["smoke_cmd"]

    # Within budget
    ok_budget = extrapolate_compute_budget(
        smoke_wall_s=5.0,
        smoke_units=1.0,
        full_units=100.0,
        peak_vram_gb=8.0,
        max_wall_s=2700.0,
        available_vram_gb=24.0,
    )
    assert ok_budget["within_budget"] is True
    assert ok_budget["projected_wall_s"] == 500.0
    assert ok_budget["escalation"] is None

    # Exceeds wall time & VRAM -> blocking COMPUTE_BUDGET_EXCEEDED escalation
    over_budget = extrapolate_compute_budget(
        smoke_wall_s=120.0,
        smoke_units=1.0,
        full_units=100.0,
        peak_vram_gb=48.0,
        max_wall_s=2700.0,
        available_vram_gb=24.0,
    )
    assert over_budget["within_budget"] is False
    assert over_budget["never_guessed"] is True
    assert over_budget["wall_exceeded"] is True
    assert over_budget["vram_exceeded"] is True
    assert over_budget["error_code"] == "E_POLICY_BUDGET_EXCEEDED"
    esc = over_budget["escalation_item"]
    assert esc is not None
    assert esc.code == EscalationCode.COMPUTE_BUDGET_EXCEEDED
    assert esc.blocking is True
    assert over_budget["blocker_certificate"]["blocker_code"] == "E_POLICY_BUDGET_EXCEEDED"
