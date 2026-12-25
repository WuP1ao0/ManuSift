"""Phase 3 P3-02 helper: remote Slurm+Apptainer and SSH GPU runner wiring for ``run_execute``.

Kept in a dedicated private module to preserve MS010 (<1500 LOC) in ``tools_exec.py``
while maintaining strict Layer 3 purity (zero heavy imports, zero stdout writes).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

from manusift_sandbox.hpc import (
    BudgetPolicy,
    HpcBackend,
    HpcJobSpec,
    HpcSecurityError,
    submit_hpc_job,
)

from .context import ManuSiftContext
from .envelope import ManuSiftMcpResponse, build_dual_channel_result

_MODE_TO_BACKEND: dict[str, HpcBackend] = {
    "hpc_slurm": "slurm_apptainer",
    "hpc_ssh_gpu": "ssh_gpu",
}

_MODE_TO_ADAPTER: dict[str, str] = {
    "hpc_slurm": "hpc_slurm_apptainer",
    "hpc_ssh_gpu": "hpc_ssh_gpu",
}


def _compact_hpc_budget_gate(raw_gate: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "approved": bool(raw_gate.get("approved", False)),
        "error_code": raw_gate.get("error_code"),
        "est_gpu_hours": raw_gate.get("est_gpu_hours"),
        "est_usd": raw_gate.get("est_usd"),
        "hourly_rate_usd": raw_gate.get("hourly_rate_usd"),
        "pricing_key": raw_gate.get("pricing_key"),
        "wall_minutes": raw_gate.get("wall_minutes"),
        "max_usd": raw_gate.get("max_usd"),
        "max_wall_minutes": raw_gate.get("max_wall_minutes"),
        "missing_approval": bool(raw_gate.get("missing_approval", False)),
        "usd_exceeded": bool(raw_gate.get("usd_exceeded", False)),
        "wall_exceeded": bool(raw_gate.get("wall_exceeded", False)),
        "gpu_count_exceeded": bool(raw_gate.get("gpu_count_exceeded", False)),
        "reasons": list(raw_gate.get("reasons") or ()),
    }


def _record_hpc_run_provenance(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None,
    run_id: str,
    job_id: str,
    backend: str,
    profile: str,
    env_digest: str | None,
    decision_log_id: str | None,
    status: str,
    exit_code: int | None,
) -> None:
    if not bundle_id or bundle_id == "unbound":
        return
    ctx.graph.record_node(
        bundle_id,
        run_id,
        "execution_run",
        label=f"{backend}:{run_id}",
        payload={
            "run_id": run_id,
            "job_id": job_id,
            "backend": backend,
            "profile": profile,
            "status": status,
            "exit_code": exit_code,
            "env_digest": env_digest,
        },
    )
    eff_env = env_digest
    if not eff_env:
        builds = ctx.state_db.list_env_builds(bundle_id=bundle_id, limit=1)
        if builds:
            eff_env = str(builds[0]["env_digest"])
    if eff_env:
        if ctx.state_db.get_provenance_node(eff_env) is None:
            ctx.graph.record_node(
                bundle_id,
                eff_env,
                "env_build",
                label=eff_env,
                payload={"env_digest": eff_env},
            )
        ctx.graph.link(bundle_id, run_id, eff_env, "EXECUTED_ON", metadata={"backend": backend})
    if decision_log_id:
        ctx.graph.record_node(
            bundle_id,
            decision_log_id,
            "decision_override",
            label=decision_log_id,
            payload={"decision_log_id": decision_log_id},
        )
        ctx.graph.link(bundle_id, run_id, decision_log_id, "OVERRIDDEN_BY")


async def handle_hpc_run_execute(
    ctx: ManuSiftContext,
    *,
    sandbox_mode: str,
    argv: list[str],
    run_id: str,
    job_id: str,
    bundle_id: str,
    eff_bundle_opt: str | None,
    spec_id: str | None,
    profile: str,
    decision_log_id: str | None,
    decisions: list[str],
    timeout_s: float,
    env_digest: str | None,
    image_ref: str | None,
    dry_run: bool,
    hpc_spec: Mapping[str, Any] | None,
    t0: float,
) -> tuple[str, ManuSiftMcpResponse]:
    """Execute or dry-run a remote Slurm+Apptainer or SSH GPU job with fail-closed budget gating."""
    backend = _MODE_TO_BACKEND[sandbox_mode]
    adapter_name = _MODE_TO_ADAPTER[sandbox_mode]
    hs = dict(hpc_spec or {})

    host = str(hs.get("host") or "").strip()
    user = str(hs.get("user") or "").strip()
    if not host or not user:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="failed_deterministic",
            summary_text=f"sandbox_mode={sandbox_mode!r} requires hpc_spec.host and hpc_spec.user.",
            payload={
                "error": {
                    "code": "E_HPC_INVALID_TARGET",
                    "message": "hpc_spec must provide non-empty 'host' and 'user'",
                }
            },
            bundle_id=eff_bundle_opt,
            adapter_versions={adapter_name: "0.4.0"},
            decision_log_ids=decisions,
            wall_ms=wall_ms,
            run_id=run_id,
        )

    raw_mounts = hs.get("mounts_ro") or ()
    mounts_ro: list[tuple[str, str]] = []
    try:
        for pair in raw_mounts:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"Invalid mounts_ro entry: {pair!r}")
            mounts_ro.append((str(pair[0]), str(pair[1])))

        eff_sif = str(hs["sif_path"]) if hs.get("sif_path") else None
        eff_image = str(hs["image_ref"]) if hs.get("image_ref") else image_ref
        if backend == "slurm_apptainer" and not eff_sif and not eff_image:
            eff_sif = f"/containers/manusift_{env_digest or 'repro'}.sif"
        elif backend == "ssh_gpu" and not eff_image and not eff_sif:
            eff_image = f"manusift/repro:{env_digest or 'latest'}"

        job_spec = HpcJobSpec(
            backend=backend,
            host=host,
            user=user,
            command=tuple(argv),
            sif_path=eff_sif,
            image_ref=eff_image,
            gpu_type=str(hs.get("gpu_type") or "default"),
            gpu_count=int(hs.get("gpu_count", 0)),
            cpus=int(hs.get("cpus", 4)),
            mem_gb=int(hs.get("mem_gb", 16)),
            wall_minutes=int(hs.get("wall_minutes", 60)),
            partition=str(hs["partition"]) if hs.get("partition") else None,
            account=str(hs["account"]) if hs.get("account") else None,
            job_name=str(hs.get("job_name") or "manusift_repro"),
            port=int(hs.get("port", 22)),
            workdir_remote=str(hs.get("workdir_remote") or "/workspace"),
            output_dir_remote=str(hs.get("output_dir_remote") or "/outputs"),
            mounts_ro=tuple(mounts_ro),
            approval_token=(
                str(hs["approval_token"]) if hs.get("approval_token") is not None else None
            ),
        )
        raw_allowed = hs.get("allowed_approval_tokens")
        policy = BudgetPolicy(
            max_usd=float(hs.get("max_usd", 10.0)),
            max_wall_minutes=int(hs.get("max_wall_minutes", 120)),
            require_explicit_approval=bool(hs.get("require_explicit_approval", True)),
            max_gpu_count=(
                int(hs["max_gpu_count"]) if hs.get("max_gpu_count") is not None else None
            ),
            allowed_approval_tokens=(
                tuple(str(tok) for tok in raw_allowed) if raw_allowed is not None else None
            ),
        )
    except (HpcSecurityError, ValueError, TypeError) as exc:
        err_code = exc.error_code if isinstance(exc, HpcSecurityError) else "UNSUPPORTED_INPUT"
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="failed_deterministic",
            summary_text=f"Invalid HPC job specification ({err_code}): {exc}",
            payload={"error": {"code": err_code, "message": str(exc)}},
            bundle_id=eff_bundle_opt,
            adapter_versions={adapter_name: "0.4.0"},
            decision_log_ids=decisions,
            wall_ms=wall_ms,
            run_id=run_id,
        )

    eff_execute = False if dry_run else bool(hs.get("execute", False))
    ssh_runtime = str(hs.get("ssh_runtime") or "podman")

    try:
        hpc_res = await asyncio.to_thread(
            submit_hpc_job,
            job_spec,
            policy,
            dry_run=not eff_execute,
            execute=eff_execute,
            ssh_runtime=ssh_runtime,
            timeout_s=max(1, int(timeout_s)),
        )
    except (HpcSecurityError, ValueError) as exc:
        err_code = exc.error_code if isinstance(exc, HpcSecurityError) else "UNSUPPORTED_INPUT"
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="failed_deterministic",
            summary_text=f"HPC target validation failed ({err_code}): {exc}",
            payload={"error": {"code": err_code, "message": str(exc)}},
            bundle_id=eff_bundle_opt,
            adapter_versions={adapter_name: "0.4.0"},
            decision_log_ids=decisions,
            wall_ms=wall_ms,
            run_id=run_id,
        )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    compact_gate = _compact_hpc_budget_gate(hpc_res.get("budget_gate") or {})

    # 1. Fail-closed budget gate rejection -> status="escalate" + COMPUTE_BUDGET_EXCEEDED
    if hpc_res.get("error_code") == "E_POLICY_BUDGET_EXCEEDED":
        ctx.state_db.create_job(
            job_id=job_id,
            kind="run_execute",
            status="failed",
            stage="budget_gate_blocked",
            ref_id=run_id,
            telemetry={"run_id": run_id, "backend": backend, "budget_gate": compact_gate},
        )
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="budget_gate_blocked",
            ref_id=run_id,
            error={"code": "E_POLICY_BUDGET_EXCEEDED", "reasons": compact_gate["reasons"]},
            finished=True,
        )
        return build_dual_channel_result(
            tool="run_execute",
            status="escalate",
            summary_text=(
                f"Remote HPC job ({backend} on {host}, est. ${compact_gate['est_usd']:.2f}) "
                "escalated: E_POLICY_BUDGET_EXCEEDED — explicit approval_token and budget override required."
            ),
            payload={
                "run_id": run_id,
                "job_id": job_id,
                "sandbox_mode": sandbox_mode,
                "backend": backend,
                "network_mode": "none",
                "error_code": "E_POLICY_BUDGET_EXCEEDED",
                "budget_gate": compact_gate,
                "blocker_certificate": hpc_res.get("blocker_certificate"),
                "decision_log_id": decision_log_id,
            },
            cas=ctx.cas,
            bundle_id=eff_bundle_opt,
            adapter_versions={adapter_name: "0.4.0"},
            decision_log_ids=decisions,
            escalations=list(hpc_res.get("escalations") or ()),
            wall_ms=wall_ms,
            run_id=run_id,
            default_override_tool="run_execute",
            default_impact_scope="remote HPC/GPU compute spend approval",
        )

    handles: list[dict[str, Any]] = []
    suppressed = 0
    sbatch_script = hpc_res.get("sbatch_script")
    sbatch_uri: str | None = None
    if isinstance(sbatch_script, str) and sbatch_script:
        raw_sb = sbatch_script.encode("utf-8")
        sb_sha, _ = ctx.cas.put_bytes(raw_sb)
        sbatch_uri = f"manusift://cas/{sb_sha}"
        handles.append(
            {
                "uri": sbatch_uri,
                "kind": "receipt",
                "sha256": sb_sha,
                "bytes": len(raw_sb),
                "summary": f"Rendered Slurm Apptainer sbatch script for {run_id}",
                "media_type": "text/plain",
            }
        )
        suppressed += len(raw_sb)

    # 2. Missing host ssh/sbatch binary during execute=True -> blocked_external
    if hpc_res.get("status") == "blocked":
        err_code = str(hpc_res.get("error_code") or "E_SANDBOX_BACKEND_UNAVAILABLE")
        ctx.state_db.create_job(
            job_id=job_id,
            kind="run_execute",
            status="failed",
            stage="blocked_hpc",
            ref_id=run_id,
            telemetry={"run_id": run_id, "backend": backend, "budget_gate": compact_gate},
        )
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="blocked_hpc",
            ref_id=run_id,
            error={"code": err_code, "missing_binaries": hpc_res.get("missing_binaries")},
            finished=True,
        )
        return build_dual_channel_result(
            tool="run_execute",
            status="blocked_external",
            summary_text=f"Remote HPC submission blocked ({err_code}) for backend={backend}.",
            payload={
                "run_id": run_id,
                "job_id": job_id,
                "sandbox_mode": sandbox_mode,
                "backend": backend,
                "network_mode": "none",
                "error_code": err_code,
                "missing_binaries": hpc_res.get("missing_binaries"),
                "budget_gate": compact_gate,
                "argv": hpc_res.get("argv"),
                "sbatch_script": sbatch_script,
                "sbatch_uri": sbatch_uri,
                "blocker_certificate": hpc_res.get("blocker_certificate"),
            },
            cas=ctx.cas,
            bundle_id=eff_bundle_opt,
            adapter_versions={adapter_name: "0.4.0"},
            decision_log_ids=decisions,
            handles=handles,
            wall_ms=wall_ms,
            raw_bytes_suppressed=suppressed,
            run_id=run_id,
        )

    # 3. Approved dry_run or executed remote HPC job
    is_dry = bool(hpc_res.get("dry_run", not eff_execute))
    eff_exit = 0 if is_dry else hpc_res.get("exit_code")
    sandbox_receipt = {
        "backend": backend,
        "host": host,
        "user": user,
        "network_mode": "none",
        "profile": profile,
        "dry_run": is_dry,
        "gpu_type": job_spec.gpu_type,
        "gpu_count": job_spec.gpu_count,
        "determinism_env": dict(hpc_res.get("determinism_env") or {}),
    }

    if eff_execute:
        stdout_text = str(hpc_res.get("stdout") or "")
        stderr_text = str(hpc_res.get("stderr") or "")
        combined = "\n".join(p for p in (stdout_text.rstrip(), stderr_text.rstrip()) if p)
        comp = ctx.log_compactor.compact(
            combined.encode("utf-8"),
            stream_name="combined",
            exit_code=int(eff_exit) if eff_exit is not None else 124,
        )
        suppressed += comp.raw_bytes_suppressed
        handles.append(
            {
                "uri": comp.cas_uri,
                "kind": "log_full",
                "sha256": comp.raw_sha256,
                "bytes": comp.raw_bytes,
                "summary": f"Full remote HPC output log for {run_id}",
                "media_type": "text/plain",
            }
        )
        ctx.state_db.create_job(
            job_id=job_id,
            kind="run_execute",
            status="running",
            stage="hpc_submit",
            ref_id=run_id,
            telemetry={"run_id": run_id, "backend": backend, "bundle_id": bundle_id},
        )
        ctx.state_db.record_run(
            run_id=run_id,
            bundle_id=bundle_id,
            command=argv,
            exit_code=int(eff_exit) if eff_exit is not None else 124,
            error_class=None if hpc_res.get("ok") else str(hpc_res.get("error_code") or "HPC_ERR"),
            error_signature=None,
            telemetry={
                "job_id": job_id,
                "spec_id": spec_id,
                "profile": profile,
                "env_digest": env_digest,
                "wall_ms": int(hpc_res.get("wall_ms", wall_ms)),
                "log_handles": {"combined": comp.raw_sha256},
                "submitted_job_id": hpc_res.get("submitted_job_id"),
                "budget_gate": compact_gate,
                "decision_log_id": decision_log_id,
                "sandbox_receipt": sandbox_receipt,
            },
            log_handle=comp.cas_uri,
        )
        ctx.state_db.update_job(
            job_id,
            status="succeeded" if hpc_res.get("ok") else "failed",
            progress_pct=100,
            stage="done" if hpc_res.get("ok") else "failed",
            ref_id=run_id,
            telemetry={
                "run_id": run_id,
                "submitted_job_id": hpc_res.get("submitted_job_id"),
                "exit_code": eff_exit,
            },
            finished=True,
        )

    _record_hpc_run_provenance(
        ctx,
        bundle_id=eff_bundle_opt,
        run_id=run_id,
        job_id=job_id,
        backend=backend,
        profile=profile,
        env_digest=env_digest,
        decision_log_id=decision_log_id,
        status=str(hpc_res.get("status") or ("dry_run" if is_dry else "ok")),
        exit_code=int(eff_exit) if isinstance(eff_exit, int) else None,
    )

    payload: dict[str, Any] = {
        "run_id": run_id,
        "job_id": job_id,
        "sandbox_mode": sandbox_mode,
        "backend": backend,
        "dry_run": is_dry,
        "executed": bool(hpc_res.get("executed", False)),
        "network_mode": "none",
        "budget_gate": compact_gate,
        "argv": hpc_res.get("argv"),
        "sbatch_script": sbatch_script,
        "sbatch_uri": sbatch_uri,
        "submitted_job_id": hpc_res.get("submitted_job_id"),
        "exit_code": eff_exit,
        "decision_log_id": decision_log_id,
        "sandbox_receipt": sandbox_receipt,
    }
    summary = (
        f"Approved remote HPC dry-run {run_id} ({backend} on {host}, --network=none, "
        f"est. ${compact_gate['est_usd']:.2f})."
        if is_dry
        else f"Remote HPC job {run_id} ({backend} on {host}) finished status={hpc_res.get('status')} "
        f"exit={eff_exit}."
    )
    return build_dual_channel_result(
        tool="run_execute",
        status="ok" if hpc_res.get("ok") else "failed_deterministic",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=eff_bundle_opt,
        adapter_versions={adapter_name: "0.4.0"},
        decision_log_ids=decisions,
        handles=handles,
        wall_ms=wall_ms,
        raw_bytes_suppressed=suppressed,
        run_id=run_id,
    )


__all__ = ["handle_hpc_run_execute"]
