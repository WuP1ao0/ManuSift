"""P2-04: Cross-OS ``--network=none`` Sandbox Runner & Auto-Smoke Extrapolator (M12).

Enforces two-phase air-gapped execution across Linux (Podman+gVisor/Docker/bwrap),
Windows (WSL2-only — native host execution of untrusted paper code is hard-blocked
with ``E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN``), macOS (Lima/Colima with Apple Silicon
``arch_drift_warning``), and HPC Apptainer, plus automatic smoke-test planning and
compute budget extrapolation emitting blocking ``COMPUTE_BUDGET_EXCEEDED`` escalations.
"""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.escalation import (
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
)

from .time_travel import DETERMINISM_ENV_VARS

logger = logging.getLogger("manusift.sandbox.runner")

PROBED_BINARIES: tuple[str, ...] = (
    "podman",
    "runsc",
    "docker",
    "bwrap",
    "wsl",
    "limactl",
    "colima",
    "apptainer",
    "sbatch",
)

SANDBOX_PROFILES: dict[str, dict[str, Any]] = {
    "quick_smoke": {
        "memory": "4g",
        "cpus": "2",
        "pids_limit": 256,
        "wall_timeout_s": 300,
    },
    "standard_repro": {
        "memory": "16g",
        "cpus": "4",
        "pids_limit": 256,
        "wall_timeout_s": 2700,
    },
    "formal_proof": {
        "memory": "8g",
        "cpus": "4",
        "pids_limit": 256,
        "wall_timeout_s": 1800,
    },
    "heavy_gpu_offload": {
        "memory": "32g",
        "cpus": "8",
        "pids_limit": 512,
        "wall_timeout_s": 7200,
    },
}

OCI_BACKENDS: frozenset[str] = frozenset(
    {
        "podman_gvisor",
        "podman",
        "docker",
        "wsl2_podman",
        "wsl2_docker",
        "lima_podman",
    }
)

SUPPORTED_BACKENDS: frozenset[str] = OCI_BACKENDS | frozenset({"apptainer"})

_WINDOWS_NATIVE_ALIASES: frozenset[str] = frozenset(
    {
        "native_windows",
        "windows_native",
        "host_windows",
        "win32_native",
        "windows",
    }
)

_SMOKE_FLAG_TARGETS: dict[str, tuple[str, str]] = {
    "--epochs": ("epochs", "1"),
    "--num_epochs": ("epochs", "1"),
    "--num-epochs": ("epochs", "1"),
    "--n_epochs": ("epochs", "1"),
    "--max_epochs": ("epochs", "1"),
    "--max-epochs": ("epochs", "1"),
    "--max_steps": ("steps", "5"),
    "--max-steps": ("steps", "5"),
    "--steps": ("steps", "5"),
    "--num_steps": ("steps", "5"),
    "--iters": ("steps", "5"),
    "--max_iters": ("steps", "5"),
    "--batch_size": ("batch_size", "2"),
    "--batch-size": ("batch_size", "2"),
    "--bs": ("batch_size", "2"),
    "--per_device_train_batch_size": ("batch_size", "2"),
    "--max_samples": ("samples", "16"),
    "--n_samples": ("samples", "16"),
}


class SandboxPolicyError(ValueError):
    """Structured fail-closed sandbox policy violation (never falls back to host exec)."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        blocker_certificate: BlockerCertificate | None = None,
        remediation: str = "",
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.blocker_certificate = blocker_certificate
        self.remediation = remediation

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "blocked",
            "error_code": self.error_code,
            "message": str(self),
            "remediation": self.remediation,
            "blocker_certificate": (
                self.blocker_certificate.to_dict() if self.blocker_certificate is not None else None
            ),
            "never_guessed": True,
        }


def _normalize_os(raw_os: str | None) -> str:
    val = (raw_os if raw_os is not None else platform.system()).strip().lower()
    if val.startswith("win"):
        return "windows"
    if val in ("darwin", "macos", "osx"):
        return "darwin"
    if val.startswith("linux"):
        return "linux"
    return val or "unknown"


def _normalize_arch(raw_arch: str | None) -> str:
    val = (raw_arch if raw_arch is not None else platform.machine()).strip().lower()
    if val in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if val in ("arm64", "aarch64"):
        return "arm64"
    return val or "unknown"


def probe_sandbox_backends(
    *,
    host_os: str | None = None,
    host_arch: str | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Deterministically probe host OS, CPU arch, and available isolation binaries."""
    norm_os = _normalize_os(host_os)
    norm_arch = _normalize_arch(host_arch)
    resolver = which_fn if which_fn is not None else shutil.which

    binaries: dict[str, str | None] = {name: resolver(name) for name in PROBED_BINARIES}
    has = {name: path is not None for name, path in binaries.items()}

    available_backends: list[str] = []
    if norm_os == "linux":
        if has["podman"] and has["runsc"]:
            available_backends.append("podman_gvisor")
        if has["podman"]:
            available_backends.append("podman")
        if has["docker"]:
            available_backends.append("docker")
        if has["apptainer"]:
            available_backends.append("apptainer")
        if has["bwrap"]:
            available_backends.append("bwrap")
    elif norm_os == "windows":
        # Untrusted paper code NEVER executes natively on Windows; require WSL2 container runtime
        if has["wsl"]:
            available_backends.append("wsl2_podman")
            available_backends.append("wsl2_docker")
    elif norm_os == "darwin":
        if has["limactl"] or has["colima"]:
            available_backends.append("lima_podman")
        if has["docker"]:
            available_backends.append("docker")

    recommended = available_backends[0] if available_backends else None

    arch_drift_warning: str | None = None
    if norm_os == "darwin" and norm_arch == "arm64":
        arch_drift_warning = (
            "arm64_vs_x86_64: Apple Silicon macOS host running Linux VM/emulation or CPU-only "
            "may differ from x86_64/CUDA paper reference hardware."
        )
    elif norm_arch == "arm64":
        arch_drift_warning = (
            "arm64_vs_x86_64: ARM64 host may require x86_64 emulation for legacy binary wheels."
        )

    return {
        "host_os": norm_os,
        "host_arch": norm_arch,
        "available_binaries": binaries,
        "available_backends": available_backends,
        "recommended_backend": recommended,
        "arch_drift_warning": arch_drift_warning,
        "windows_native_forbidden": True,
        "hpc_slurm_available": has["sbatch"] and has["apptainer"],
    }


def _windows_native_policy_error() -> SandboxPolicyError:
    blocker = BlockerCertificate(
        blocker_code="E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN",
        owner="policy_gate",
        ceiling_tier=ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN,
        detail=(
            "Native Windows host execution of untrusted paper code is strictly forbidden "
            "under ManuSift v0.4 security policy."
        ),
        remediation=(
            "Route untrusted execution through WSL2 Linux container isolation using "
            "backend='wsl2_podman' or backend='wsl2_docker' with --network=none."
        ),
    )
    return SandboxPolicyError(
        "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN: untrusted paper code must never run natively "
        "on Windows; use backend='wsl2_podman' or backend='wsl2_docker'.",
        error_code="E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN",
        blocker_certificate=blocker,
        remediation=blocker.remediation,
    )


def build_sandbox_argv(
    command: list[str],
    *,
    backend: str,
    image_ref: str,
    workdir: str,
    mounts_ro: list[tuple[str, str]] | None = None,
    output_dir: str | None = None,
    profile: str = "quick_smoke",
    gpu: bool = False,
) -> list[str]:
    """Build hardened air-gapped ``--network=none`` sandbox invocation argv."""
    if not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError("command must be a non-empty list of non-empty strings")
    if not image_ref or not image_ref.strip():
        raise ValueError("image_ref must be a non-empty container image reference")
    if not workdir or not workdir.strip():
        raise ValueError("workdir must be a non-empty container working directory")

    norm_backend = backend.strip().lower()
    if norm_backend in _WINDOWS_NATIVE_ALIASES:
        raise _windows_native_policy_error()

    if norm_backend not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unsupported sandbox backend {backend!r}; expected one of {sorted(SUPPORTED_BACKENDS)}"
        )
    if profile not in SANDBOX_PROFILES:
        raise ValueError(
            f"Unsupported sandbox profile {profile!r}; expected one of {sorted(SANDBOX_PROFILES)}"
        )

    prof = SANDBOX_PROFILES[profile]
    ro_mounts = list(mounts_ro or [])

    if norm_backend == "apptainer":
        argv = [
            "apptainer",
            "exec",
            "--containall",
            "--no-home",
            "--cleanenv",
            "--net",
            "--network=none",
            "--pwd",
            workdir,
        ]
        if gpu:
            argv.append("--nv")
        for env_key, env_val in sorted(DETERMINISM_ENV_VARS.items()):
            argv.extend(["--env", f"{env_key}={env_val}"])
        for host_src, container_dst in ro_mounts:
            argv.extend(["--bind", f"{host_src}:{container_dst}:ro"])
        if output_dir:
            argv.extend(["--bind", f"{output_dir}:/outputs:rw"])
        argv.append(image_ref)
        argv.extend(command)
        return argv

    prefixes: dict[str, list[str]] = {
        "podman_gvisor": ["podman", "run", "--rm", "--runtime=runsc"],
        "podman": ["podman", "run", "--rm"],
        "docker": ["docker", "run", "--rm"],
        "wsl2_podman": ["wsl", "--exec", "podman", "run", "--rm"],
        "wsl2_docker": ["wsl", "--exec", "docker", "run", "--rm"],
        "lima_podman": ["limactl", "shell", "default", "--", "podman", "run", "--rm"],
    }
    argv = list(prefixes[norm_backend])
    argv.extend(
        [
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            f"--pids-limit={prof['pids_limit']}",
            f"--memory={prof['memory']}",
            f"--cpus={prof['cpus']}",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=512m",
        ]
    )
    if gpu:
        if "docker" in norm_backend:
            argv.extend(["--gpus", "all"])
        else:
            argv.extend(["--device", "nvidia.com/gpu=all"])

    for env_key, env_val in sorted(DETERMINISM_ENV_VARS.items()):
        argv.extend(["-e", f"{env_key}={env_val}"])
    argv.extend(["-w", workdir])

    for host_src, container_dst in ro_mounts:
        argv.extend(["-v", f"{host_src}:{container_dst}:ro"])
    if output_dir:
        argv.extend(["-v", f"{output_dir}:/outputs:rw"])

    argv.append(image_ref)
    argv.extend(command)
    return argv


def plan_smoke_test(
    entrypoint_cmd: list[str],
    cli_flags: list[str] | None = None,
) -> dict[str, Any]:
    """Rewrite or append minimal smoke-test CLI overrides (``M12``)."""
    if not entrypoint_cmd:
        raise ValueError("entrypoint_cmd must be non-empty")

    smoke_cmd = list(entrypoint_cmd)
    applied: dict[str, str] = {}
    covered_categories: set[str] = set()

    # Pass 1: rewrite recognized smoke flags already present in entrypoint_cmd
    idx = 0
    while idx < len(smoke_cmd):
        token = smoke_cmd[idx]
        flag_name = token
        inline_eq = False
        if "=" in token and token.startswith("--"):
            flag_name = token.split("=", 1)[0]
            inline_eq = True

        target = _SMOKE_FLAG_TARGETS.get(flag_name)
        if target is not None:
            category, smoke_val = target
            if inline_eq:
                smoke_cmd[idx] = f"{flag_name}={smoke_val}"
            elif idx + 1 < len(smoke_cmd) and not smoke_cmd[idx + 1].startswith("--"):
                smoke_cmd[idx + 1] = smoke_val
                idx += 1
            else:
                smoke_cmd.insert(idx + 1, smoke_val)
                idx += 1
            applied[flag_name] = smoke_val
            covered_categories.add(category)
        idx += 1

    # Pass 2: append minimal overrides for recognized discovered cli_flags not yet covered
    overrides_inferred = False
    if cli_flags is not None:
        for raw_flag in cli_flags:
            flag_clean = raw_flag.strip().split("=", 1)[0]
            target = _SMOKE_FLAG_TARGETS.get(flag_clean)
            if target is None:
                continue
            category, smoke_val = target
            if category in covered_categories:
                continue
            smoke_cmd.extend([flag_clean, smoke_val])
            applied[flag_clean] = smoke_val
            covered_categories.add(category)
    elif not applied:
        # No flags found in command and no cli_flags catalog given -> suggest default smoke flags
        overrides_inferred = True
        for default_flag, default_val in (
            ("--epochs", "1"),
            ("--max_steps", "5"),
            ("--batch_size", "2"),
        ):
            smoke_cmd.extend([default_flag, default_val])
            applied[default_flag] = default_val

    smoke_units = 1.0
    if "--max_steps" in applied or "--max-steps" in applied or "--steps" in applied:
        for k in ("--max_steps", "--max-steps", "--steps"):
            if k in applied:
                smoke_units = float(applied[k])
                break

    return {
        "original_cmd": list(entrypoint_cmd),
        "smoke_cmd": smoke_cmd,
        "applied_overrides": applied,
        "smoke_units": smoke_units,
        "overrides_inferred": overrides_inferred,
    }


def extrapolate_compute_budget(
    smoke_wall_s: float,
    smoke_units: float,
    full_units: float,
    *,
    peak_vram_gb: float = 0.0,
    max_wall_s: float = 2700.0,
    available_vram_gb: float = 0.0,
) -> dict[str, Any]:
    """Project full-run wall time & VRAM from a smoke run; escalate on budget breach (``M12``)."""
    if smoke_wall_s < 0:
        raise ValueError(f"smoke_wall_s must be >= 0, got {smoke_wall_s}")
    if smoke_units <= 0:
        raise ValueError(f"smoke_units must be > 0, got {smoke_units}")
    if full_units < 0:
        raise ValueError(f"full_units must be >= 0, got {full_units}")
    if max_wall_s <= 0:
        raise ValueError(f"max_wall_s must be > 0, got {max_wall_s}")

    scale_factor = full_units / smoke_units
    projected_wall_s = round(smoke_wall_s * scale_factor, 3)
    wall_exceeded = projected_wall_s > max_wall_s
    vram_exceeded = available_vram_gb > 0.0 and peak_vram_gb > available_vram_gb
    within_budget = not (wall_exceeded or vram_exceeded)

    escalation_item: EscalationItem | None = None
    blocker: BlockerCertificate | None = None

    if not within_budget:
        breach_parts: list[str] = []
        if wall_exceeded:
            breach_parts.append(
                f"projected wall time {projected_wall_s:.1f}s exceeds cap {max_wall_s:.1f}s "
                f"(scale {scale_factor:.1f}x from {smoke_wall_s:.1f}s smoke)"
            )
        if vram_exceeded:
            breach_parts.append(
                f"peak VRAM {peak_vram_gb:.2f}GB exceeds available {available_vram_gb:.2f}GB"
            )
        detail = "; ".join(breach_parts)

        escalation_item = EscalationItem(
            code=EscalationCode.COMPUTE_BUDGET_EXCEEDED,
            question=(
                f"Projected full reproduction exceeds host compute limits ({detail}). "
                "Should ManuSift cap at L3 proxy smoke reproduction, raise the policy cap, "
                "or offload to a heavy GPU runner?"
            ),
            blocking=True,
            candidates=(
                EscalationCandidate(
                    candidate_id="downgrade_l3_proxy_smoke",
                    label="Downgrade to L3 proxy/downscaled verification",
                    description="Certify L3 proxy reproduction with explicit compute blocker certificate.",
                    value={"profile": "quick_smoke", "target_tier": "L3_PROXY_DOWNSCALED"},
                ),
                EscalationCandidate(
                    candidate_id="raise_wall_budget",
                    label="Approve extended compute wall budget",
                    description="Explicitly approve longer execution budget on current host.",
                    value={"max_wall_s": int(projected_wall_s * 1.25) + 60},
                ),
                EscalationCandidate(
                    candidate_id="heavy_gpu_offload",
                    label="Offload to remote GPU / Slurm runner",
                    description="Schedule full run on heavy_gpu_offload profile.",
                    value={"profile": "heavy_gpu_offload"},
                ),
            ),
            evidence=(
                EscalationEvidence(
                    source="auto_smoke_extrapolator",
                    excerpt=detail,
                ),
            ),
            recommended_default="downgrade_l3_proxy_smoke",
            remediation=(
                "Pass an explicit decision_log_id selecting L3 proxy downgrade, extended budget, "
                "or heavy_gpu_offload."
            ),
        )
        blocker = BlockerCertificate(
            blocker_code="E_POLICY_BUDGET_EXCEEDED",
            owner="policy_gate",
            ceiling_tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
            detail=detail,
            remediation=escalation_item.remediation,
            evidence_refs=("auto_smoke_extrapolator",),
        )

    return {
        "within_budget": within_budget,
        "never_guessed": True,
        "scale_factor": round(scale_factor, 4),
        "smoke_wall_s": smoke_wall_s,
        "projected_wall_s": projected_wall_s,
        "max_wall_s": max_wall_s,
        "peak_vram_gb": peak_vram_gb,
        "available_vram_gb": available_vram_gb,
        "wall_exceeded": wall_exceeded,
        "vram_exceeded": vram_exceeded,
        "error_code": None if within_budget else "E_POLICY_BUDGET_EXCEEDED",
        "escalation": escalation_item.to_dict() if escalation_item is not None else None,
        "escalation_item": escalation_item,
        "blocker_certificate": blocker.to_dict() if blocker is not None else None,
    }


def _required_binaries_for_backend(backend: str) -> tuple[str, ...]:
    if backend == "podman_gvisor":
        return ("podman", "runsc")
    if backend == "podman":
        return ("podman",)
    if backend == "docker":
        return ("docker",)
    if backend in ("wsl2_podman", "wsl2_docker"):
        return ("wsl",)
    if backend == "lima_podman":
        return ("limactl",)
    if backend == "apptainer":
        return ("apptainer",)
    return ()


def execute_in_sandbox(
    command: list[str],
    *,
    backend: str,
    image_ref: str,
    workdir: str,
    mounts_ro: list[tuple[str, str]] | None = None,
    output_dir: str | None = None,
    profile: str = "quick_smoke",
    gpu: bool = False,
    timeout_s: int | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    runner_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute ``command`` strictly inside a hardened ``--network=none`` container backend.

    NEVER falls back silently to unsandboxed host execution when a backend is missing.
    """
    try:
        argv = build_sandbox_argv(
            command,
            backend=backend,
            image_ref=image_ref,
            workdir=workdir,
            mounts_ro=mounts_ro,
            output_dir=output_dir,
            profile=profile,
            gpu=gpu,
        )
    except SandboxPolicyError as exc:
        return exc.to_dict()

    norm_backend = backend.strip().lower()
    resolver = which_fn if which_fn is not None else shutil.which
    required_bins = _required_binaries_for_backend(norm_backend)
    missing_bins = [b for b in required_bins if resolver(b) is None]

    if missing_bins and runner_fn is None:
        blocker = BlockerCertificate(
            blocker_code="E_SANDBOX_BACKEND_UNAVAILABLE",
            owner="environment",
            ceiling_tier=ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN,
            detail=(
                f"Required sandbox runtime binaries missing for backend={norm_backend!r}: "
                f"{', '.join(missing_bins)}"
            ),
            remediation=(
                "Install the required container isolation backend (Podman+gVisor/Docker on Linux, "
                "WSL2+Podman/Docker on Windows, Lima on macOS, or Apptainer on HPC). "
                "ManuSift never falls back silently to unsandboxed host execution."
            ),
            evidence_refs=(f"sandbox:{norm_backend}",),
        )
        return {
            "ok": False,
            "status": "blocked",
            "error_code": "E_SANDBOX_BACKEND_UNAVAILABLE",
            "backend": norm_backend,
            "missing_binaries": missing_bins,
            "argv": argv,
            "network_mode": "none",
            "blocker_certificate": blocker.to_dict(),
            "never_guessed": True,
        }

    # Resolve primary executable path when running natively via subprocess
    exec_argv = list(argv)
    if runner_fn is None and exec_argv:
        resolved_exe = resolver(exec_argv[0])
        if resolved_exe is not None:
            exec_argv[0] = resolved_exe

    effective_timeout = (
        timeout_s if timeout_s is not None else int(SANDBOX_PROFILES[profile]["wall_timeout_s"])
    )
    t0 = time.monotonic()
    try:
        if runner_fn is not None:
            proc = runner_fn(exec_argv, timeout=effective_timeout)
        else:
            proc = subprocess.run(
                exec_argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        wall_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": False,
            "status": "error",
            "error_code": "E_SANDBOX_TIMEOUT",
            "backend": norm_backend,
            "network_mode": "none",
            "argv": argv,
            "wall_ms": wall_ms,
            "exit_code": None,
            "stdout": str(exc.stdout or ""),
            "stderr": str(exc.stderr or ""),
            "never_guessed": True,
        }

    wall_ms = int((time.monotonic() - t0) * 1000)
    exit_code = int(getattr(proc, "returncode", 1))
    return {
        "ok": exit_code == 0,
        "status": "ok" if exit_code == 0 else "error",
        "error_code": None if exit_code == 0 else "E_SANDBOX_NONZERO_EXIT",
        "backend": norm_backend,
        "network_mode": "none",
        "profile": profile,
        "argv": argv,
        "wall_ms": wall_ms,
        "exit_code": exit_code,
        "stdout": str(getattr(proc, "stdout", "")),
        "stderr": str(getattr(proc, "stderr", "")),
        "determinism_env": dict(DETERMINISM_ENV_VARS),
        "never_guessed": True,
    }


__all__ = [
    "OCI_BACKENDS",
    "PROBED_BINARIES",
    "SANDBOX_PROFILES",
    "SUPPORTED_BACKENDS",
    "SandboxPolicyError",
    "build_sandbox_argv",
    "execute_in_sandbox",
    "extrapolate_compute_budget",
    "plan_smoke_test",
    "probe_sandbox_backends",
]
