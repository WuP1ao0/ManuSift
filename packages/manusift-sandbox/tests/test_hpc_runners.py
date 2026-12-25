"""Tests for P3-02: Remote HPC/GPU runners (Slurm+Apptainer, SSH GPU) & fail-closed budget gates."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from manusift_primitives.escalation import EscalationCode, EscalationItem

from manusift_sandbox import (
    GPU_HOURLY_RATE_USD,
    BudgetPolicy,
    HpcJobSpec,
    HpcSecurityError,
    build_rsync_stage_argv,
    build_scancel_argv,
    build_ssh_gpu_argv,
    evaluate_compute_budget_gate,
    parse_sacct_output,
    parse_squeue_output,
    render_slurm_sbatch_script,
    submit_hpc_job,
    validate_remote_target,
)

# ---------------------------------------------------------------------------
# 1. Pricing Reference & Fail-Closed Budget Approval Gate
# ---------------------------------------------------------------------------


def _make_approval(label: str) -> str:
    return f"grant-{label}"


def test_gpu_hourly_rate_table_contains_all_reference_tiers() -> None:
    for key in ("a100_80gb", "h100_80gb", "l40s", "rtx_4090", "v100", "cpu_node", "default"):
        assert key in GPU_HOURLY_RATE_USD
        assert GPU_HOURLY_RATE_USD[key] > 0.0


def test_budget_gate_blocks_over_usd_cap_with_escalation_and_override() -> None:
    spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login01.cluster.edu",
        user="researcher",
        command=("python3", "train.py"),
        sif_path="/images/repro.sif",
        gpu_type="h100_80gb",
        gpu_count=4,
        wall_minutes=120,
        approval_token=_make_approval("001"),
    )
    policy = BudgetPolicy(max_usd=10.0, max_wall_minutes=240, require_explicit_approval=True)
    gate = evaluate_compute_budget_gate(spec, policy)

    assert gate["approved"] is False
    assert gate["never_guessed"] is True
    assert gate["error_code"] == "E_POLICY_BUDGET_EXCEEDED"
    assert gate["usd_exceeded"] is True
    assert gate["wall_exceeded"] is False
    assert gate["est_gpu_hours"] == 8.0
    assert gate["est_usd"] == round(8.0 * GPU_HOURLY_RATE_USD["h100_80gb"], 4)

    esc_item = gate["escalation_item"]
    assert isinstance(esc_item, EscalationItem)
    assert esc_item.code == EscalationCode.COMPUTE_BUDGET_EXCEEDED
    assert esc_item.blocking is True

    esc_dict = gate["escalation"]
    assert esc_dict["code"] == "COMPUTE_BUDGET_EXCEEDED"
    assert esc_dict["never_guessed"] is True
    assert "approval_token" in esc_dict["next_override_param"]["arg_patch"]
    assert "max_usd" in esc_dict["next_override_param"]["arg_patch"]
    assert esc_dict["next_override_param"]["arg_patch"]["max_usd"] >= gate["est_usd"]
    assert gate["blocker_certificate"]["blocker_code"] == "E_POLICY_BUDGET_EXCEEDED"


def test_budget_gate_blocks_missing_approval_token_and_wall_cap() -> None:
    spec = HpcJobSpec(
        backend="ssh_gpu",
        host="gpu01.lab.internal",
        user="alice",
        command=("python3", "eval.py"),
        image_ref="ghcr.io/manusift/repro:v1",
        gpu_type="rtx_4090",
        gpu_count=1,
        wall_minutes=30,
        approval_token=None,
    )
    policy = BudgetPolicy(max_usd=25.0, max_wall_minutes=60, require_explicit_approval=True)
    blocked = evaluate_compute_budget_gate(spec, policy)
    assert blocked["approved"] is False
    assert blocked["missing_approval"] is True
    assert blocked["error_code"] == "E_POLICY_BUDGET_EXCEEDED"
    assert blocked["escalation"]["code"] == "COMPUTE_BUDGET_EXCEEDED"

    # Exceeding wall_minutes even with approval token is also blocked
    over_wall_spec = HpcJobSpec(
        backend="ssh_gpu",
        host="gpu01.lab.internal",
        user="alice",
        command=("python3", "eval.py"),
        image_ref="ghcr.io/manusift/repro:v1",
        gpu_type="rtx_4090",
        gpu_count=1,
        wall_minutes=90,
        approval_token=_make_approval("wall-test"),
    )
    wall_blocked = evaluate_compute_budget_gate(over_wall_spec, policy)
    assert wall_blocked["approved"] is False
    assert wall_blocked["wall_exceeded"] is True
    assert wall_blocked["error_code"] == "E_POLICY_BUDGET_EXCEEDED"


def test_budget_gate_passes_when_approved_within_caps() -> None:
    approved_code = _make_approval("2026")
    spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login01.cluster.edu",
        user="researcher",
        command=("python3", "train.py"),
        sif_path="/images/repro.sif",
        gpu_type="a100_80gb",
        gpu_count=1,
        wall_minutes=60,
        approval_token=approved_code,
    )
    policy = BudgetPolicy(
        max_usd=5.0,
        max_wall_minutes=120,
        require_explicit_approval=True,
        allowed_approval_tokens=(approved_code,),
    )
    gate = evaluate_compute_budget_gate(spec, policy)
    assert gate["approved"] is True
    assert gate["never_guessed"] is True
    assert gate["error_code"] is None
    assert gate["est_gpu_hours"] == 1.0
    assert gate["est_usd"] == GPU_HOURLY_RATE_USD["a100_80gb"]
    assert gate["escalation"] is None
    assert gate["blocker_certificate"] is None


# ---------------------------------------------------------------------------
# 2. Shell-Injection & Path-Traversal Sanitization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_host",
    [
        "cluster.edu; rm -rf /",
        "cluster.edu | id",
        "cluster.edu && whoami",
        "$(evil).cluster.edu",
        "`id`.cluster.edu",
        "cluster.edu\nid",
        "cluster edu",
        "../cluster.edu",
        "-oProxyCommand=sh",
        "",
    ],
)
def test_validate_remote_target_rejects_bad_host(bad_host: str) -> None:
    with pytest.raises(HpcSecurityError):
        validate_remote_target(bad_host, "researcher")


@pytest.mark.parametrize(
    "bad_user",
    [
        "alice;id",
        "alice|cat",
        "alice&bg",
        "alice$HOME",
        "alice`id`",
        "alice\nbob",
        "alice bob",
        "../root",
        "-root",
    ],
)
def test_validate_remote_target_rejects_bad_user(bad_user: str) -> None:
    with pytest.raises(HpcSecurityError):
        validate_remote_target("login.hpc.edu", bad_user)


@pytest.mark.parametrize(
    "bad_partition",
    [
        "gpu;scancel",
        "gpu|id",
        "gpu&",
        "gpu$x",
        "gpu`id`",
        "gpu\n#SBATCH --partition=all",
        "gpu main",
        "../gpu",
        "-p",
    ],
)
def test_validate_remote_target_rejects_bad_partition(bad_partition: str) -> None:
    with pytest.raises(HpcSecurityError):
        validate_remote_target("login.hpc.edu", "alice", partition=bad_partition)


@pytest.mark.parametrize(
    "bad_path",
    [
        "/scratch/../etc/passwd",
        "/work/dir;rm -rf /",
        "/work/dir|cat",
        "/work/dir&",
        "/work/$HOME",
        "/work/`id`",
        "/work/a\nb",
        "/work/has space",
        "-f",
    ],
)
def test_validate_remote_target_rejects_bad_remote_paths(bad_path: str) -> None:
    with pytest.raises(HpcSecurityError):
        validate_remote_target("login.hpc.edu", "alice", remote_path=bad_path)


# ---------------------------------------------------------------------------
# 3. Slurm + Apptainer .sif Rendering, Telemetry Parsers & scancel Guard
# ---------------------------------------------------------------------------


def test_render_slurm_sbatch_script_is_airgapped_deterministic_and_zero_root() -> None:
    spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login.hpc.edu",
        user="alice",
        command=("python3", "train.py", "--seed", "42"),
        sif_path="/scratch/images/repro.sif",
        gpu_type="a100_80gb",
        gpu_count=2,
        cpus=8,
        mem_gb=64,
        wall_minutes=90,
        partition="gpu_a100",
        account="proj_repro",
        job_name="paper_tbl1",
    )
    script = render_slurm_sbatch_script(
        spec,
        workdir_remote="/scratch/alice/run01",
        mounts_ro=[("/scratch/datasets/cifar", "/inputs/cifar")],
        output_dir_remote="/scratch/alice/outputs",
    )
    assert script.startswith("#!/usr/bin/env bash\n")
    assert "#SBATCH --job-name=paper_tbl1" in script
    assert "#SBATCH --cpus-per-task=8" in script
    assert "#SBATCH --mem=64G" in script
    assert "#SBATCH --time=01:30:00" in script
    assert "#SBATCH --partition=gpu_a100" in script
    assert "#SBATCH --account=proj_repro" in script
    assert "#SBATCH --gres=gpu:a100_80gb:2" in script
    assert "apptainer exec" in script
    assert "--containall" in script
    assert "--no-home" in script
    assert "--net" in script
    assert "--network=none" in script
    assert "--nv" in script
    assert "PYTHONHASHSEED=0" in script
    assert "CUBLAS_WORKSPACE_CONFIG=:4096:8" in script
    assert "TZ=UTC" in script
    assert "LC_ALL=C" in script
    assert "/scratch/datasets/cifar:/inputs/cifar:ro" in script
    assert "/scratch/alice/outputs:/outputs:rw" in script
    assert "sudo" not in script
    assert "--fakeroot" not in script

    # CPU-only job omits --nv and --gres
    cpu_spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login.hpc.edu",
        user="alice",
        command=("python3", "verify.py"),
        sif_path="/scratch/images/cpu.sif",
        gpu_type="cpu_node",
        gpu_count=0,
        wall_minutes=15,
    )
    cpu_script = render_slurm_sbatch_script(cpu_spec, workdir_remote="/scratch/alice/cpu")
    assert "--nv" not in cpu_script
    assert "--gres=" not in cpu_script


def test_parse_squeue_and_sacct_output() -> None:
    squeue_text = (
        "JOBID|STATE|TIME|MAXRSS|EXITCODE\n10421|RUNNING|00:12:34||\n10422|PENDING|00:00:00||\n"
    )
    sq_rows = parse_squeue_output(squeue_text)
    assert len(sq_rows) == 2
    assert sq_rows[0]["job_id"] == "10421"
    assert sq_rows[0]["state"] == "RUNNING"
    assert sq_rows[0]["elapsed"] == "00:12:34"
    assert sq_rows[0]["max_rss"] is None
    assert sq_rows[0]["exit_code"] is None

    sacct_text = (
        "10421|COMPLETED|00:45:10|4096K|0:0|\n"
        "10421.batch|COMPLETED|00:45:10|2.5G|0:0|\n"
        "10423|OUT_OF_MEMORY|00:03:11|65536M|0:9|\n"
    )
    sa_rows = parse_sacct_output(sacct_text)
    assert len(sa_rows) == 3
    assert sa_rows[0]["job_id"] == "10421"
    assert sa_rows[0]["state"] == "COMPLETED"
    assert sa_rows[0]["max_rss"] == "4096K"
    assert sa_rows[0]["max_rss_bytes"] == 4096 * 1024
    assert sa_rows[0]["exit_code"] == "0:0"
    assert sa_rows[0]["exit_status"] == 0
    assert sa_rows[0]["signal"] == 0
    assert sa_rows[2]["state"] == "OUT_OF_MEMORY"
    assert sa_rows[2]["signal"] == 9


def test_build_scancel_argv_strict_numeric_validation() -> None:
    assert build_scancel_argv("987654") == ["scancel", "987654"]
    remote_argv = build_scancel_argv("987654", ssh_target="alice@login.hpc.edu")
    assert remote_argv == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "--",
        "alice@login.hpc.edu",
        "scancel",
        "987654",
    ]

    for bad_id in ("", "0", "-12", "123; rm -rf /", "123.batch", "abc", "123 456"):
        with pytest.raises(HpcSecurityError):
            build_scancel_argv(bad_id)

    with pytest.raises(HpcSecurityError):
        build_scancel_argv("12345", ssh_target="alice@bad;host")


# ---------------------------------------------------------------------------
# 4. SSH GPU Runner, Rsync Staging & Unified submit_hpc_job Gate
# ---------------------------------------------------------------------------


def test_build_ssh_gpu_argv_and_rsync_stage_argv(tmp_path: Path) -> None:
    spec = HpcJobSpec(
        backend="ssh_gpu",
        host="gpu-node-02.lab.org",
        user="bob",
        command=("python3", "repro.py", "--epochs", "5"),
        image_ref="ghcr.io/manusift/repro:env_abcd1234",
        gpu_type="l40s",
        gpu_count=1,
        cpus=4,
        mem_gb=24,
        wall_minutes=30,
        mounts_ro=(("/data/paper", "/inputs/paper"),),
    )

    podman_argv = build_ssh_gpu_argv(spec, remote_workdir="/work/run1", runtime="podman")
    assert podman_argv[:5] == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    assert "bob@gpu-node-02.lab.org" in podman_argv
    remote_cmd = podman_argv[-1]
    assert "--network=none" in remote_cmd
    assert "--read-only" in remote_cmd
    assert "--cap-drop=ALL" in remote_cmd
    assert "--security-opt=no-new-privileges" in remote_cmd
    assert "--user=65534:65534" in remote_cmd
    assert "--device nvidia.com/gpu=all" in remote_cmd
    assert "PYTHONHASHSEED=0" in remote_cmd
    assert "/data/paper:/inputs/paper:ro" in remote_cmd

    docker_argv = build_ssh_gpu_argv(spec, remote_workdir="/work/run1", runtime="docker")
    assert "--gpus all" in docker_argv[-1]

    local_bundle = tmp_path / "local_bundle"
    rsync_argv = build_rsync_stage_argv(
        local_bundle, "bob@gpu-node-02.lab.org", "/work/run1/bundle"
    )
    assert rsync_argv[0] == "rsync"
    assert "--protect-args" in rsync_argv
    assert "BatchMode=yes" in rsync_argv[4]
    assert rsync_argv[-1] == "bob@gpu-node-02.lab.org:/work/run1/bundle"

    with pytest.raises(HpcSecurityError):
        build_rsync_stage_argv("", "bob@gpu-node-02.lab.org", "/work/run1")
    with pytest.raises(HpcSecurityError):
        build_rsync_stage_argv(local_bundle, "bob@gpu-node-02.lab.org", "/work/../escape")


def test_submit_hpc_job_never_bypasses_budget_gate_and_handles_missing_binary() -> None:
    unapproved_spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login.hpc.edu",
        user="alice",
        command=("python3", "train.py"),
        sif_path="/images/repro.sif",
        gpu_type="h100_80gb",
        gpu_count=2,
        wall_minutes=60,
        approval_token=None,
    )
    policy = BudgetPolicy(max_usd=50.0, max_wall_minutes=120, require_explicit_approval=True)

    # Even with execute=True, unapproved spend is hard-blocked BEFORE touching binaries
    blocked = submit_hpc_job(
        unapproved_spec,
        policy,
        dry_run=False,
        execute=True,
        which_fn=lambda _: "/usr/bin/ssh",
    )
    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"
    assert blocked["executed"] is False
    assert blocked["error_code"] == "E_POLICY_BUDGET_EXCEEDED"
    assert blocked["escalation"]["code"] == "COMPUTE_BUDGET_EXCEEDED"
    assert blocked["sbatch_script"] is None

    approved_spec = HpcJobSpec(
        backend="slurm_apptainer",
        host="login.hpc.edu",
        user="alice",
        command=("python3", "train.py"),
        sif_path="/images/repro.sif",
        gpu_type="a100_80gb",
        gpu_count=1,
        wall_minutes=30,
        approval_token=_make_approval("run-42"),
    )

    # Dry-run succeeds with generated sbatch script and argv
    dry = submit_hpc_job(approved_spec, policy, dry_run=True, execute=False)
    assert dry["ok"] is True
    assert dry["status"] == "dry_run"
    assert dry["executed"] is False
    assert dry["sbatch_script"] is not None
    assert "--network=none" in dry["sbatch_script"]

    # Execute with missing binary returns E_SANDBOX_BACKEND_UNAVAILABLE + BlockerCertificate
    missing_bin = submit_hpc_job(
        approved_spec,
        policy,
        dry_run=False,
        execute=True,
        which_fn=lambda _: None,
    )
    assert missing_bin["ok"] is False
    assert missing_bin["status"] == "blocked"
    assert missing_bin["error_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"
    assert missing_bin["blocker_certificate"]["blocker_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"
    assert missing_bin["missing_binaries"] == ["ssh"]

    # Mocked execution captures submitted Slurm job ID
    def _fake_runner(argv: list[str], *, input: str | None, timeout: int) -> SimpleNamespace:
        assert "sbatch" in argv
        assert input is not None and "#SBATCH" in input
        assert timeout > 0
        return SimpleNamespace(returncode=0, stdout="Submitted batch job 551234\n", stderr="")

    ok_exec = submit_hpc_job(
        approved_spec,
        policy,
        dry_run=False,
        execute=True,
        which_fn=lambda b: f"/usr/bin/{b}",
        runner_fn=_fake_runner,
    )
    assert ok_exec["ok"] is True
    assert ok_exec["executed"] is True
    assert ok_exec["submitted_job_id"] == "551234"


def test_submit_hpc_job_localhost_slurm_and_ssh_gpu_and_zero_cost_queue() -> None:
    # Localhost Slurm checks `sbatch` binary directly
    local_slurm = HpcJobSpec(
        backend="slurm_apptainer",
        host="localhost",
        user="alice",
        command=["python3", "train.py"],  # type: ignore[arg-type]
        sif_path="/images/repro.sif",
        gpu_type="cpu_node",
        gpu_count=0,
        wall_minutes=30,
    )
    free_policy = BudgetPolicy(
        max_usd=0.0,
        max_wall_minutes=60,
        require_explicit_approval=True,
        hourly_rates_usd={"cpu_node": 0.0},
    )
    missing_sbatch = submit_hpc_job(
        local_slurm,
        free_policy,
        dry_run=False,
        execute=True,
        which_fn=lambda _: None,
    )
    assert missing_sbatch["ok"] is False
    assert missing_sbatch["error_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"
    assert missing_sbatch["missing_binaries"] == ["sbatch"]

    # SSH GPU backend dry-run and missing ssh binary check
    ssh_spec = HpcJobSpec(
        backend="ssh_gpu",
        host="gpu02.lab.org",
        user="alice",
        command=("python3", "eval.py"),
        image_ref="ghcr.io/manusift/repro:v1",
        gpu_type="rtx_4090",
        gpu_count=1,
        wall_minutes=30,
        approval_token=_make_approval("ssh-01"),
    )
    ssh_policy = BudgetPolicy(max_usd=5.0, max_wall_minutes=60, require_explicit_approval=True)
    ssh_dry = submit_hpc_job(ssh_spec, ssh_policy, dry_run=True, execute=False)
    assert ssh_dry["ok"] is True
    assert ssh_dry["status"] == "dry_run"
    assert ssh_dry["sbatch_script"] is None
    assert "--network=none" in ssh_dry["argv"][-1]

    ssh_missing = submit_hpc_job(
        ssh_spec,
        ssh_policy,
        dry_run=False,
        execute=True,
        which_fn=lambda _: None,
    )
    assert ssh_missing["ok"] is False
    assert ssh_missing["error_code"] == "E_SANDBOX_BACKEND_UNAVAILABLE"
    assert ssh_missing["missing_binaries"] == ["ssh"]
