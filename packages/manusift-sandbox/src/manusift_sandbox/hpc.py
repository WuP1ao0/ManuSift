"""P3-02: Remote HPC / GPU Offload Runners with Fail-Closed Budget Approval Gates.

Provides deterministic cost estimation and fail-closed budget approval gating
(``E_POLICY_BUDGET_EXCEEDED`` + blocking ``COMPUTE_BUDGET_EXCEEDED`` escalation),
strict host/user/partition/path shell-injection sanitization, zero-root-compliant
Slurm + Apptainer ``.sif`` ``#SBATCH`` rendering & telemetry parsers
(``squeue``/``sacct``/``scancel``), and hardened ``--network=none`` SSH GPU +
``rsync`` staging builders.
"""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.escalation import (
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
)
from manusift_primitives.path_utils import coerce_concrete_path

from .time_travel import DETERMINISM_ENV_VARS

logger = logging.getLogger("manusift.sandbox.hpc")

HpcBackend = Literal["slurm_apptainer", "ssh_gpu"]

SUPPORTED_HPC_BACKENDS: frozenset[str] = frozenset({"slurm_apptainer", "ssh_gpu"})
SUPPORTED_SSH_RUNTIMES: frozenset[str] = frozenset({"podman", "docker"})

GPU_HOURLY_RATE_USD: dict[str, float] = {
    "a100_80gb": 2.40,
    "h100_80gb": 4.20,
    "l40s": 1.40,
    "rtx_4090": 0.65,
    "v100": 0.90,
    "cpu_node": 0.15,
    "default": 1.50,
}

_SHELL_METACHAR_RE = re.compile(r"[;|&$`\n\r\t\x00()<>?*[\]{}!'\"\\#~ ]")
_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,63}$")
_SLURM_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REMOTE_PATH_RE = re.compile(r"^[A-Za-z0-9_./+-]+$")
_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
_SLURM_JOB_ID_RE = re.compile(r"^[0-9]{1,20}$")
_RSS_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)(?:i?B)?\s*$", re.IGNORECASE)

_RSS_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "K": 1024,
    "M": 1024**2,
    "G": 1024**3,
    "T": 1024**4,
    "P": 1024**5,
}

_LOCALHOST_NAMES: frozenset[str] = frozenset({"localhost", "127.0.0.1"})


class HpcSecurityError(ValueError):
    """Raised when remote target fields contain unsafe characters or path escapes."""

    def __init__(self, message: str, *, error_code: str = "E_HPC_INVALID_TARGET") -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class HpcJobSpec:
    """Immutable specification for a remote Slurm+Apptainer or SSH GPU job."""

    backend: HpcBackend
    host: str
    user: str
    command: tuple[str, ...]
    sif_path: str | None = None
    image_ref: str | None = None
    gpu_type: str = "default"
    gpu_count: int = 0
    cpus: int = 4
    mem_gb: int = 16
    wall_minutes: int = 60
    partition: str | None = None
    account: str | None = None
    job_name: str = "manusift_repro"
    port: int = 22
    workdir_remote: str = "/workspace"
    output_dir_remote: str = "/outputs"
    mounts_ro: tuple[tuple[str, str], ...] = ()
    approval_token: str | None = None

    def __post_init__(self) -> None:
        norm_backend = str(self.backend).strip().lower()
        if norm_backend not in SUPPORTED_HPC_BACKENDS:
            raise ValueError(
                f"Unsupported HPC backend {self.backend!r}; "
                f"expected one of {sorted(SUPPORTED_HPC_BACKENDS)}"
            )
        object.__setattr__(self, "backend", norm_backend)

        if isinstance(self.command, str) or not self.command:
            raise ValueError("command must be a non-empty sequence of non-empty strings")
        cmd_tuple = tuple(self.command)
        if not all(isinstance(tok, str) and tok for tok in cmd_tuple):
            raise ValueError("command entries must all be non-empty strings")
        object.__setattr__(self, "command", cmd_tuple)

        norm_mounts: list[tuple[str, str]] = []
        for entry in self.mounts_ro:
            if len(entry) != 2:
                raise ValueError(f"Each mounts_ro entry must be a (src, dst) pair: {entry!r}")
            norm_mounts.append((str(entry[0]), str(entry[1])))
        object.__setattr__(self, "mounts_ro", tuple(norm_mounts))

        if self.gpu_count < 0:
            raise ValueError(f"gpu_count must be >= 0, got {self.gpu_count}")
        if self.cpus < 1:
            raise ValueError(f"cpus must be >= 1, got {self.cpus}")
        if self.mem_gb < 1:
            raise ValueError(f"mem_gb must be >= 1, got {self.mem_gb}")
        if self.wall_minutes <= 0:
            raise ValueError(f"wall_minutes must be > 0, got {self.wall_minutes}")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be in [1, 65535], got {self.port}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "host": self.host,
            "user": self.user,
            "command": list(self.command),
            "sif_path": self.sif_path,
            "image_ref": self.image_ref,
            "gpu_type": self.gpu_type,
            "gpu_count": self.gpu_count,
            "cpus": self.cpus,
            "mem_gb": self.mem_gb,
            "wall_minutes": self.wall_minutes,
            "partition": self.partition,
            "account": self.account,
            "job_name": self.job_name,
            "port": self.port,
            "workdir_remote": self.workdir_remote,
            "output_dir_remote": self.output_dir_remote,
            "mounts_ro": [list(pair) for pair in self.mounts_ro],
            "approval_token_provided": bool((self.approval_token or "").strip()),
        }


@dataclass(frozen=True)
class BudgetPolicy:
    """Fail-closed cost and wall-time governance policy for remote HPC/GPU jobs."""

    max_usd: float = 10.0
    max_wall_minutes: int = 120
    require_explicit_approval: bool = True
    max_gpu_count: int | None = None
    allowed_approval_tokens: tuple[str, ...] | None = None
    hourly_rates_usd: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        if self.max_usd < 0:
            raise ValueError(f"max_usd must be >= 0, got {self.max_usd}")
        if self.max_wall_minutes <= 0:
            raise ValueError(f"max_wall_minutes must be > 0, got {self.max_wall_minutes}")
        if self.max_gpu_count is not None and self.max_gpu_count < 0:
            raise ValueError(f"max_gpu_count must be >= 0, got {self.max_gpu_count}")
        if self.allowed_approval_tokens is not None:
            object.__setattr__(
                self,
                "allowed_approval_tokens",
                tuple(str(tok) for tok in self.allowed_approval_tokens),
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_usd": self.max_usd,
            "max_wall_minutes": self.max_wall_minutes,
            "require_explicit_approval": self.require_explicit_approval,
            "max_gpu_count": self.max_gpu_count,
        }


# ---------------------------------------------------------------------------
# 1. Fail-Closed Compute Budget Approval Gate
# ---------------------------------------------------------------------------


def evaluate_compute_budget_gate(
    spec: HpcJobSpec,
    policy: BudgetPolicy,
) -> dict[str, Any]:
    """Deterministically estimate GPU-hours & USD spend and enforce fail-closed budget gate."""
    rates = dict(GPU_HOURLY_RATE_USD)
    if policy.hourly_rates_usd:
        for key, val in policy.hourly_rates_usd.items():
            rates[str(key).strip().lower()] = float(val)

    wall_hours = spec.wall_minutes / 60.0
    norm_gpu_type = (spec.gpu_type or "default").strip().lower()

    if spec.gpu_count > 0:
        pricing_key = norm_gpu_type if norm_gpu_type in rates else "default"
        hourly_rate_usd = float(rates[pricing_key])
        est_gpu_hours = round(spec.gpu_count * wall_hours, 4)
        est_usd = round(est_gpu_hours * hourly_rate_usd, 4)
    else:
        pricing_key = "cpu_node"
        hourly_rate_usd = float(rates.get("cpu_node", GPU_HOURLY_RATE_USD["cpu_node"]))
        est_gpu_hours = 0.0
        est_usd = round(wall_hours * hourly_rate_usd, 4)

    usd_exceeded = est_usd > policy.max_usd
    wall_exceeded = spec.wall_minutes > policy.max_wall_minutes
    gpu_count_exceeded = policy.max_gpu_count is not None and spec.gpu_count > policy.max_gpu_count

    token_clean = (spec.approval_token or "").strip()
    missing_approval = (est_usd > 0.0) and policy.require_explicit_approval and not token_clean
    invalid_approval = (
        bool(token_clean)
        and policy.allowed_approval_tokens is not None
        and token_clean not in policy.allowed_approval_tokens
    )

    reasons: list[str] = []
    if usd_exceeded:
        reasons.append(
            f"estimated spend ${est_usd:.2f} exceeds policy max_usd=${policy.max_usd:.2f}"
        )
    if wall_exceeded:
        reasons.append(
            f"requested wall_minutes={spec.wall_minutes} exceeds "
            f"policy max_wall_minutes={policy.max_wall_minutes}"
        )
    if gpu_count_exceeded:
        reasons.append(
            f"requested gpu_count={spec.gpu_count} exceeds "
            f"policy max_gpu_count={policy.max_gpu_count}"
        )
    if missing_approval:
        reasons.append(
            f"paid remote compute (${est_usd:.2f}) requires an explicit approval_token "
            "under require_explicit_approval=True"
        )
    if invalid_approval:
        reasons.append("provided approval_token is not in policy.allowed_approval_tokens")

    approved = not reasons
    if approved:
        return {
            "approved": True,
            "never_guessed": True,
            "error_code": None,
            "est_gpu_hours": est_gpu_hours,
            "est_usd": est_usd,
            "hourly_rate_usd": hourly_rate_usd,
            "pricing_key": pricing_key,
            "wall_minutes": spec.wall_minutes,
            "max_usd": policy.max_usd,
            "max_wall_minutes": policy.max_wall_minutes,
            "usd_exceeded": False,
            "wall_exceeded": False,
            "gpu_count_exceeded": False,
            "missing_approval": False,
            "reasons": [],
            "next_override_param": None,
            "escalation": None,
            "escalation_item": None,
            "escalations": [],
            "blocker_certificate": None,
        }

    detail = "; ".join(reasons)
    suggested_max_usd = round(max(policy.max_usd, est_usd * 1.15), 2)
    suggested_max_wall = max(policy.max_wall_minutes, spec.wall_minutes)
    next_override_param: dict[str, Any] = {
        "tool": "run_execute",
        "arg_patch": {
            "approval_token": "<explicit_approval_token>",
            "max_usd": suggested_max_usd,
            "max_wall_minutes": suggested_max_wall,
            "decision_log_id": "<decision_log_id>",
        },
    }

    escalation_item = EscalationItem(
        code=EscalationCode.COMPUTE_BUDGET_EXCEEDED,
        question=(
            f"Remote HPC/GPU job ({spec.backend} on {spec.host}, {spec.gpu_count}x {pricing_key}, "
            f"{spec.wall_minutes} min, est. ${est_usd:.2f}) blocked by budget gate ({detail}). "
            "Provide an explicit approval_token and budget override or downgrade to an L3 proxy smoke run."
        ),
        blocking=True,
        candidates=(
            EscalationCandidate(
                candidate_id="approve_remote_hpc_budget",
                label="Approve remote HPC/GPU spend with explicit approval_token",
                description=(
                    f"Authorize up to ${suggested_max_usd:.2f} / {suggested_max_wall} min "
                    "and attach an explicit approval_token."
                ),
                value=next_override_param["arg_patch"],
            ),
            EscalationCandidate(
                candidate_id="downgrade_l3_proxy_smoke",
                label="Downgrade to local L3 proxy smoke verification",
                description=(
                    "Skip remote spend and certify L3 proxy reproduction with a "
                    "policy_gate BlockerCertificate."
                ),
                value={"profile": "quick_smoke", "target_tier": "L3_PROXY_DOWNSCALED"},
            ),
        ),
        evidence=(
            EscalationEvidence(
                source="hpc_budget_gate",
                excerpt=detail,
            ),
        ),
        recommended_default="downgrade_l3_proxy_smoke",
        remediation=(
            f"Re-submit with explicit approval_token, max_usd>={suggested_max_usd:.2f}, "
            f"and max_wall_minutes>={suggested_max_wall}, or downgrade to L3 proxy smoke."
        ),
    )

    escalation_dict: dict[str, Any] = {
        **escalation_item.to_dict(),
        "never_guessed": True,
        "next_override_param": next_override_param,
    }

    blocker = BlockerCertificate(
        blocker_code="E_POLICY_BUDGET_EXCEEDED",
        owner="policy_gate",
        ceiling_tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
        detail=detail,
        remediation=escalation_item.remediation,
        evidence_refs=("hpc_budget_gate",),
    )

    return {
        "approved": False,
        "never_guessed": True,
        "error_code": "E_POLICY_BUDGET_EXCEEDED",
        "est_gpu_hours": est_gpu_hours,
        "est_usd": est_usd,
        "hourly_rate_usd": hourly_rate_usd,
        "pricing_key": pricing_key,
        "wall_minutes": spec.wall_minutes,
        "max_usd": policy.max_usd,
        "max_wall_minutes": policy.max_wall_minutes,
        "usd_exceeded": usd_exceeded,
        "wall_exceeded": wall_exceeded,
        "gpu_count_exceeded": gpu_count_exceeded,
        "missing_approval": missing_approval,
        "reasons": reasons,
        "next_override_param": next_override_param,
        "escalation": escalation_dict,
        "escalation_item": escalation_item,
        "escalations": [escalation_dict],
        "blocker_certificate": blocker.to_dict(),
    }


# ---------------------------------------------------------------------------
# 2. Strict Host / User / Partition / Path Sanitization
# ---------------------------------------------------------------------------


def _assert_no_metachars_or_traversal(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise HpcSecurityError(f"{field_name} must be a non-empty string")
    if value.startswith("-"):
        raise HpcSecurityError(f"{field_name} must not start with '-': {value!r}")
    if _SHELL_METACHAR_RE.search(value):
        raise HpcSecurityError(
            f"{field_name} contains forbidden shell metacharacters or whitespace: {value!r}"
        )
    if ".." in value:
        raise HpcSecurityError(f"{field_name} contains forbidden '..' traversal token: {value!r}")
    return value


def _validate_host(host: str) -> str:
    val = _assert_no_metachars_or_traversal(host, "host")
    if len(val) > 253 or not _HOST_RE.match(val):
        raise HpcSecurityError(f"Invalid SSH host: {host!r}")
    return val


def _validate_user(user: str) -> str:
    val = _assert_no_metachars_or_traversal(user, "user")
    if not _USER_RE.match(val):
        raise HpcSecurityError(f"Invalid SSH username: {user!r}")
    return val


def _validate_slurm_ident(value: str, field_name: str) -> str:
    val = _assert_no_metachars_or_traversal(value, field_name)
    if not _SLURM_IDENT_RE.match(val):
        raise HpcSecurityError(f"Invalid Slurm {field_name}: {value!r}")
    return val


def _validate_remote_path(remote_path: str, field_name: str = "remote_path") -> str:
    val = _assert_no_metachars_or_traversal(remote_path, field_name)
    if val in (".", "./"):
        raise HpcSecurityError(f"Trivial {field_name} rejected: {remote_path!r}")
    if not _REMOTE_PATH_RE.match(val):
        raise HpcSecurityError(f"Invalid characters in {field_name}: {remote_path!r}")
    return val


def _validate_image_ref(image_ref: str) -> str:
    val = _assert_no_metachars_or_traversal(image_ref, "image_ref")
    if not _IMAGE_REF_RE.match(val):
        raise HpcSecurityError(f"Invalid container image_ref: {image_ref!r}")
    return val


def _validate_ssh_target(ssh_target: str) -> tuple[str | None, str, str]:
    if not isinstance(ssh_target, str) or not ssh_target:
        raise HpcSecurityError("ssh_target must be a non-empty string")
    if "@" in ssh_target:
        parts = ssh_target.split("@")
        if len(parts) != 2:
            raise HpcSecurityError(f"Invalid ssh_target format: {ssh_target!r}")
        user = _validate_user(parts[0])
        host = _validate_host(parts[1])
        return user, host, f"{user}@{host}"
    host = _validate_host(ssh_target)
    return None, host, host


def validate_remote_target(
    host: str,
    user: str,
    *,
    partition: str | None = None,
    account: str | None = None,
    job_name: str | None = None,
    remote_path: str | None = None,
    remote_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Strictly validate SSH host, username, Slurm identifiers, and remote paths."""
    clean_host = _validate_host(host)
    clean_user = _validate_user(user)
    clean_partition = (
        _validate_slurm_ident(partition, "partition") if partition is not None else None
    )
    clean_account = _validate_slurm_ident(account, "account") if account is not None else None
    clean_job_name = _validate_slurm_ident(job_name, "job_name") if job_name is not None else None

    all_paths: list[str] = []
    if remote_path is not None:
        all_paths.append(_validate_remote_path(remote_path, "remote_path"))
    for idx, rp in enumerate(remote_paths):
        all_paths.append(_validate_remote_path(rp, f"remote_paths[{idx}]"))

    return {
        "valid": True,
        "host": clean_host,
        "user": clean_user,
        "ssh_target": f"{clean_user}@{clean_host}",
        "partition": clean_partition,
        "account": clean_account,
        "job_name": clean_job_name,
        "remote_paths": all_paths,
    }


# ---------------------------------------------------------------------------
# 3. Slurm + Apptainer .sif Backend
# ---------------------------------------------------------------------------


def _format_slurm_walltime(wall_minutes: int) -> str:
    hours, minutes = divmod(wall_minutes, 60)
    return f"{hours:02d}:{minutes:02d}:00"


def render_slurm_sbatch_script(
    spec: HpcJobSpec,
    *,
    workdir_remote: str = "/workspace",
    mounts_ro: Sequence[tuple[str, str]] | None = None,
    output_dir_remote: str = "/outputs",
) -> str:
    """Render a zero-root-compliant Slurm ``#SBATCH`` script running air-gapped Apptainer."""
    effective_mounts = list(spec.mounts_ro if mounts_ro is None else mounts_ro)
    sif_path = spec.sif_path or spec.image_ref
    if not sif_path:
        raise ValueError("Slurm+Apptainer spec requires sif_path (or image_ref)")

    paths_to_check: list[str] = [workdir_remote, output_dir_remote, sif_path]
    for src, dst in effective_mounts:
        paths_to_check.extend([src, dst])

    validate_remote_target(
        spec.host,
        spec.user,
        partition=spec.partition,
        account=spec.account,
        job_name=spec.job_name,
        remote_paths=paths_to_check,
    )

    gpu_type_norm = (spec.gpu_type or "default").strip().lower()
    if spec.gpu_count > 0 and gpu_type_norm not in ("default", "cpu_node"):
        _validate_slurm_ident(gpu_type_norm, "gpu_type")

    sbatch_lines: list[str] = [
        "#!/usr/bin/env bash",
        f"#SBATCH --job-name={spec.job_name}",
        "#SBATCH --ntasks=1",
        f"#SBATCH --cpus-per-task={spec.cpus}",
        f"#SBATCH --mem={spec.mem_gb}G",
        f"#SBATCH --time={_format_slurm_walltime(spec.wall_minutes)}",
        f"#SBATCH --output={output_dir_remote}/slurm-%j.out",
        f"#SBATCH --error={output_dir_remote}/slurm-%j.err",
    ]
    if spec.partition:
        sbatch_lines.append(f"#SBATCH --partition={spec.partition}")
    if spec.account:
        sbatch_lines.append(f"#SBATCH --account={spec.account}")
    if spec.gpu_count > 0:
        if gpu_type_norm in ("default", "cpu_node"):
            sbatch_lines.append(f"#SBATCH --gres=gpu:{spec.gpu_count}")
        else:
            sbatch_lines.append(f"#SBATCH --gres=gpu:{gpu_type_norm}:{spec.gpu_count}")

    apptainer_argv: list[str] = [
        "apptainer",
        "exec",
        "--containall",
        "--no-home",
        "--cleanenv",
        "--net",
        "--network=none",
    ]
    if spec.gpu_count > 0:
        apptainer_argv.append("--nv")
    apptainer_argv.extend(["--pwd", workdir_remote])
    for env_key, env_val in sorted(DETERMINISM_ENV_VARS.items()):
        apptainer_argv.extend(["--env", f"{env_key}={env_val}"])
    for src, dst in effective_mounts:
        apptainer_argv.extend(["--bind", f"{src}:{dst}:ro"])
    apptainer_argv.extend(["--bind", f"{output_dir_remote}:/outputs:rw"])
    apptainer_argv.append(sif_path)
    apptainer_argv.extend(spec.command)

    body_lines: list[str] = [
        "",
        "set -euo pipefail",
        "umask 077",
        "",
        "# Deterministic environment pinning (ManuSift P3-02)",
        *(
            f"export {env_key}={shlex.quote(env_val)}"
            for env_key, env_val in sorted(DETERMINISM_ENV_VARS.items())
        ),
        "",
        f"mkdir -p {shlex.quote(output_dir_remote)}",
        shlex.join(apptainer_argv),
    ]
    return "\n".join([*sbatch_lines, *body_lines]) + "\n"


def _parse_rss_bytes(raw: str | None) -> int | None:
    if not raw or not raw.strip():
        return None
    match = _RSS_RE.match(raw)
    if not match:
        return None
    qty = float(match.group(1))
    unit = match.group(2).upper()
    return int(qty * _RSS_MULTIPLIERS[unit])


def _parse_exit_code_parts(raw: str | None) -> tuple[int | None, int | None]:
    if not raw or not raw.strip():
        return None, None
    cleaned = raw.strip()
    if ":" in cleaned:
        left, right = cleaned.split(":", 1)
        try:
            return int(left), int(right)
        except ValueError:
            return None, None
    try:
        return int(cleaned), 0
    except ValueError:
        return None, None


_SLURM_HEADER_ALIASES: dict[str, str] = {
    "jobid": "job_id",
    "job_id": "job_id",
    "state": "state",
    "st": "state",
    "elapsed": "elapsed",
    "time": "elapsed",
    "maxrss": "max_rss",
    "max_rss": "max_rss",
    "exitcode": "exit_code",
    "exit_code": "exit_code",
    "partition": "partition",
    "name": "job_name",
    "jobname": "job_name",
    "nodelist": "nodelist",
    "reason": "reason",
}


def _parse_pipe_slurm_table(
    text: str,
    *,
    default_columns: tuple[str, ...],
) -> list[dict[str, Any]]:
    if not text or not text.strip():
        return []

    rows: list[dict[str, Any]] = []
    columns: list[str] = list(default_columns)
    header_checked = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "|" not in line:
            continue
        # Strip a single trailing pipe emitted by `sacct --parsable`
        line = line.removesuffix("|")
        parts = [part.strip() for part in line.split("|")]
        if not parts or all(not p or set(p) <= {"-"} for p in parts):
            continue

        if not header_checked:
            header_checked = True
            first_norm = parts[0].lower().replace("-", "_")
            if first_norm in ("jobid", "job_id"):
                columns = [
                    _SLURM_HEADER_ALIASES.get(
                        p.lower().replace("-", "_"),
                        p.lower().replace("-", "_"),
                    )
                    for p in parts
                ]
                continue

        mapped: dict[str, Any] = {}
        for idx, val in enumerate(parts):
            col_name = columns[idx] if idx < len(columns) else f"col_{idx}"
            mapped[col_name] = val

        job_id = str(mapped.get("job_id") or "")
        if not job_id:
            continue
        state = str(mapped.get("state") or "")
        elapsed = str(mapped.get("elapsed") or "")
        raw_max_rss = mapped.get("max_rss")
        max_rss = str(raw_max_rss) if raw_max_rss else None
        raw_exit = mapped.get("exit_code")
        exit_code = str(raw_exit) if raw_exit else None
        exit_status, signal_num = _parse_exit_code_parts(exit_code)

        record: dict[str, Any] = {
            "job_id": job_id,
            "state": state,
            "elapsed": elapsed,
            "max_rss": max_rss,
            "max_rss_bytes": _parse_rss_bytes(max_rss),
            "exit_code": exit_code,
            "exit_status": exit_status,
            "signal": signal_num,
        }
        for extra_key, extra_val in mapped.items():
            if extra_key not in record and extra_val != "":
                record[extra_key] = extra_val
        rows.append(record)

    return rows


def parse_squeue_output(text: str) -> list[dict[str, Any]]:
    """Parse pipe-delimited ``squeue`` telemetry into structured job records."""
    return _parse_pipe_slurm_table(
        text,
        default_columns=("job_id", "state", "elapsed", "max_rss", "exit_code"),
    )


def parse_sacct_output(text: str) -> list[dict[str, Any]]:
    """Parse pipe-delimited ``sacct`` telemetry into structured job records."""
    return _parse_pipe_slurm_table(
        text,
        default_columns=("job_id", "state", "elapsed", "max_rss", "exit_code"),
    )


def build_scancel_argv(
    job_id: str,
    *,
    ssh_target: str | None = None,
    port: int = 22,
) -> list[str]:
    """Build a hardened ``scancel`` command argv with strict numeric job ID validation."""
    if isinstance(job_id, bool) or not isinstance(job_id, str):
        raise HpcSecurityError(f"Slurm job_id must be a numeric string, got {job_id!r}")
    cleaned_id = job_id.strip()
    if not _SLURM_JOB_ID_RE.match(cleaned_id) or int(cleaned_id) <= 0:
        raise HpcSecurityError(
            f"Invalid Slurm job_id {job_id!r}: must be a strictly positive numeric ID"
        )
    if not (1 <= port <= 65535):
        raise ValueError(f"port must be in [1, 65535], got {port}")

    if ssh_target is None:
        return ["scancel", cleaned_id]

    _, _, validated_target = _validate_ssh_target(ssh_target)
    argv = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if port != 22:
        argv.extend(["-p", str(port)])
    argv.extend(["--", validated_target, "scancel", cleaned_id])
    return argv


# ---------------------------------------------------------------------------
# 4. SSH GPU Runner & Rsync Staging
# ---------------------------------------------------------------------------


def build_ssh_gpu_argv(
    spec: HpcJobSpec,
    *,
    remote_workdir: str = "/workspace",
    runtime: str = "podman",
    mounts_ro: Sequence[tuple[str, str]] | None = None,
    output_dir_remote: str | None = None,
) -> list[str]:
    """Build hardened non-interactive SSH invocation for an air-gapped GPU container."""
    norm_runtime = runtime.strip().lower()
    if norm_runtime not in SUPPORTED_SSH_RUNTIMES:
        raise ValueError(
            f"Unsupported SSH container runtime {runtime!r}; "
            f"expected one of {sorted(SUPPORTED_SSH_RUNTIMES)}"
        )

    image_ref = spec.image_ref or spec.sif_path
    if not image_ref:
        raise ValueError("SSH GPU spec requires image_ref (or sif_path)")
    clean_image = _validate_image_ref(image_ref)

    effective_out = output_dir_remote if output_dir_remote is not None else spec.output_dir_remote
    effective_mounts = list(spec.mounts_ro if mounts_ro is None else mounts_ro)

    paths_to_check: list[str] = [remote_workdir, effective_out]
    for src, dst in effective_mounts:
        paths_to_check.extend([src, dst])

    target = validate_remote_target(
        spec.host,
        spec.user,
        remote_paths=paths_to_check,
    )

    container_argv: list[str] = [
        norm_runtime,
        "run",
        "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--pids-limit=256",
        f"--memory={spec.mem_gb}g",
        f"--cpus={spec.cpus}",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=512m",
    ]
    if spec.gpu_count > 0:
        if norm_runtime == "docker":
            container_argv.extend(["--gpus", "all"])
        else:
            container_argv.extend(["--device", "nvidia.com/gpu=all"])

    for env_key, env_val in sorted(DETERMINISM_ENV_VARS.items()):
        container_argv.extend(["-e", f"{env_key}={env_val}"])
    container_argv.extend(["-w", remote_workdir])
    for src, dst in effective_mounts:
        container_argv.extend(["-v", f"{src}:{dst}:ro"])
    container_argv.extend(["-v", f"{effective_out}:/outputs:rw"])
    container_argv.append(clean_image)
    container_argv.extend(spec.command)

    ssh_argv: list[str] = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=15",
    ]
    if spec.port != 22:
        ssh_argv.extend(["-p", str(spec.port)])
    ssh_argv.extend(["--", target["ssh_target"], shlex.join(container_argv)])
    return ssh_argv


def build_rsync_stage_argv(
    local_path: str | Path,
    ssh_target: str,
    remote_path: str,
    *,
    port: int = 22,
) -> list[str]:
    """Build hardened ``rsync`` staging argv over non-interactive SSH."""
    coerced = coerce_concrete_path(local_path)
    if coerced is None:
        raise HpcSecurityError(f"Invalid local_path for rsync staging: {local_path!r}")
    local_str = str(coerced)
    if local_str.startswith("-"):
        raise HpcSecurityError(f"local_path must not start with '-': {local_path!r}")

    _, _, validated_target = _validate_ssh_target(ssh_target)
    clean_remote = _validate_remote_path(remote_path, "remote_path")
    if not (1 <= port <= 65535):
        raise ValueError(f"port must be in [1, 65535], got {port}")

    ssh_transport = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    if port != 22:
        ssh_transport += f" -p {port}"

    return [
        "rsync",
        "-az",
        "--protect-args",
        "-e",
        ssh_transport,
        "--",
        local_str,
        f"{validated_target}:{clean_remote}",
    ]


# ---------------------------------------------------------------------------
# 5. Unified Fail-Closed HPC Job Submission Entrypoint
# ---------------------------------------------------------------------------


def submit_hpc_job(
    spec: HpcJobSpec,
    policy: BudgetPolicy,
    *,
    dry_run: bool = True,
    execute: bool = False,
    workdir_remote: str | None = None,
    mounts_ro: Sequence[tuple[str, str]] | None = None,
    output_dir_remote: str | None = None,
    ssh_runtime: str = "podman",
    timeout_s: int = 120,
    which_fn: Callable[[str], str | None] | None = None,
    runner_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Submit (or dry-run) a remote HPC/GPU job behind the fail-closed budget approval gate.

    Budget gating ALWAYS runs first — unapproved spend is never executed or rendered.
    """
    # 1. Fail-closed budget gate FIRST
    budget_gate = evaluate_compute_budget_gate(spec, policy)
    if not budget_gate["approved"]:
        return {
            "ok": False,
            "status": "blocked",
            "executed": False,
            "dry_run": dry_run and not execute,
            "backend": spec.backend,
            "error_code": "E_POLICY_BUDGET_EXCEEDED",
            "budget_gate": budget_gate,
            "escalation": budget_gate["escalation"],
            "escalation_item": budget_gate["escalation_item"],
            "escalations": budget_gate["escalations"],
            "blocker_certificate": budget_gate["blocker_certificate"],
            "sbatch_script": None,
            "argv": None,
            "network_mode": "none",
            "never_guessed": True,
        }

    # 2. Target validation & artifact rendering
    eff_workdir = workdir_remote if workdir_remote is not None else spec.workdir_remote
    eff_output = output_dir_remote if output_dir_remote is not None else spec.output_dir_remote
    eff_mounts = list(spec.mounts_ro if mounts_ro is None else mounts_ro)

    sbatch_script: str | None = None
    argv: list[str]
    required_binary: str

    if spec.backend == "slurm_apptainer":
        sbatch_script = render_slurm_sbatch_script(
            spec,
            workdir_remote=eff_workdir,
            mounts_ro=eff_mounts,
            output_dir_remote=eff_output,
        )
        if spec.host in _LOCALHOST_NAMES:
            required_binary = "sbatch"
            argv = ["sbatch"]
        else:
            required_binary = "ssh"
            argv = [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=accept-new",
            ]
            if spec.port != 22:
                argv.extend(["-p", str(spec.port)])
            argv.extend(["--", f"{spec.user}@{spec.host}", "sbatch"])
    else:
        required_binary = "ssh"
        argv = build_ssh_gpu_argv(
            spec,
            remote_workdir=eff_workdir,
            runtime=ssh_runtime,
            mounts_ro=eff_mounts,
            output_dir_remote=eff_output,
        )

    # 3. Dry-run returns complete auditable plan without touching binaries
    if not execute:
        return {
            "ok": True,
            "status": "dry_run",
            "executed": False,
            "dry_run": True,
            "backend": spec.backend,
            "error_code": None,
            "budget_gate": budget_gate,
            "sbatch_script": sbatch_script,
            "argv": argv,
            "network_mode": "none",
            "determinism_env": dict(DETERMINISM_ENV_VARS),
            "blocker_certificate": None,
            "never_guessed": True,
        }

    # 4. Execute mode: check binary availability first (fail-closed)
    resolver = which_fn if which_fn is not None else shutil.which
    resolved_bin = resolver(required_binary)
    if resolved_bin is None and runner_fn is None:
        blocker = BlockerCertificate(
            blocker_code="E_SANDBOX_BACKEND_UNAVAILABLE",
            owner="environment",
            ceiling_tier=ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN,
            detail=(
                f"Required remote HPC binary '{required_binary}' is unavailable on host "
                f"for backend={spec.backend!r}."
            ),
            remediation=(
                f"Install '{required_binary}' on the control host or run in dry_run=True mode "
                "to export the generated script/command for manual cluster submission."
            ),
            evidence_refs=(f"hpc:{spec.backend}",),
        )
        return {
            "ok": False,
            "status": "blocked",
            "executed": False,
            "dry_run": False,
            "backend": spec.backend,
            "error_code": "E_SANDBOX_BACKEND_UNAVAILABLE",
            "missing_binaries": [required_binary],
            "budget_gate": budget_gate,
            "sbatch_script": sbatch_script,
            "argv": argv,
            "network_mode": "none",
            "blocker_certificate": blocker.to_dict(),
            "never_guessed": True,
        }

    exec_argv = list(argv)
    if resolved_bin is not None:
        exec_argv[0] = resolved_bin

    t0 = time.monotonic()
    try:
        if runner_fn is not None:
            proc = runner_fn(exec_argv, input=sbatch_script, timeout=timeout_s)
        else:
            proc = subprocess.run(
                exec_argv,
                input=sbatch_script,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        wall_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": False,
            "status": "error",
            "executed": True,
            "dry_run": False,
            "backend": spec.backend,
            "error_code": "E_SANDBOX_TIMEOUT",
            "budget_gate": budget_gate,
            "sbatch_script": sbatch_script,
            "argv": argv,
            "wall_ms": wall_ms,
            "exit_code": None,
            "stdout": str(exc.stdout or ""),
            "stderr": str(exc.stderr or ""),
            "network_mode": "none",
            "never_guessed": True,
        }

    wall_ms = int((time.monotonic() - t0) * 1000)
    exit_code = int(getattr(proc, "returncode", 1))
    stdout = str(getattr(proc, "stdout", ""))
    stderr = str(getattr(proc, "stderr", ""))

    submitted_job_id: str | None = None
    if spec.backend == "slurm_apptainer" and exit_code == 0:
        m_job = re.search(r"Submitted batch job\s+(\d+)", stdout)
        if m_job:
            submitted_job_id = m_job.group(1)

    return {
        "ok": exit_code == 0,
        "status": "ok" if exit_code == 0 else "error",
        "executed": True,
        "dry_run": False,
        "backend": spec.backend,
        "error_code": None if exit_code == 0 else "E_HPC_SUBMISSION_FAILED",
        "budget_gate": budget_gate,
        "submitted_job_id": submitted_job_id,
        "sbatch_script": sbatch_script,
        "argv": argv,
        "wall_ms": wall_ms,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "network_mode": "none",
        "determinism_env": dict(DETERMINISM_ENV_VARS),
        "never_guessed": True,
    }


__all__ = [
    "GPU_HOURLY_RATE_USD",
    "SUPPORTED_HPC_BACKENDS",
    "SUPPORTED_SSH_RUNTIMES",
    "BudgetPolicy",
    "HpcBackend",
    "HpcJobSpec",
    "HpcSecurityError",
    "build_rsync_stage_argv",
    "build_scancel_argv",
    "build_ssh_gpu_argv",
    "evaluate_compute_budget_gate",
    "parse_sacct_output",
    "parse_squeue_output",
    "render_slurm_sbatch_script",
    "submit_hpc_job",
    "validate_remote_target",
]
