"""MCP Tools #6-#9: Static repo/env planning, managed execution, job inspection & cancellation."""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import shutil
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from manusift_primitives.path_utils import existing_dir_path
from manusift_runtime.log_compactor import read_log_slice
from manusift_sandbox.runner import (
    SandboxPolicyError,
    build_sandbox_argv,
    execute_in_sandbox,
    extrapolate_compute_budget,
    plan_smoke_test,
    probe_sandbox_backends,
)
from manusift_sandbox.time_travel import plan_time_travel_env

from ._hpc_exec import handle_hpc_run_execute
from .context import ManuSiftContext, _kill_proc_tree, _terminate_proc_tree
from .envelope import ManuSiftMcpResponse, build_dual_channel_result

_HOST_TOOLS_TO_PROBE: tuple[str, ...] = (
    "uv",
    "git",
    "python",
    "Rscript",
    "julia",
    "lean",
    "docker",
    "podman",
    "nvidia-smi",
)


def _probe_host_capabilities() -> dict[str, Any]:
    """Pure-stdlib host OS, CPU, Python, and toolchain capability probe."""
    available_tools = {name: bool(shutil.which(name)) for name in _HOST_TOOLS_TO_PROBE}
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count() or 1,
        "has_gpu_cli": bool(available_tools.get("nvidia-smi")),
        "tools": available_tools,
    }


def _deterministic_subprocess_env(
    param_overrides: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("PYTHONHASHSEED", "0")
    env.setdefault("TZ", "UTC")
    env.setdefault("LC_ALL", "C")
    env.setdefault("PYTHONUNBUFFERED", "1")
    if param_overrides:
        for k, v in sorted(param_overrides.items()):
            safe_key = "".join(ch if ch.isalnum() else "_" for ch in str(k)).upper()
            if safe_key:
                env[f"MANUSIFT_PARAM_{safe_key}"] = str(v)
    return env


def _entrypoint_to_cmd(entrypoint: str) -> list[str]:
    low = entrypoint.lower()
    if low.endswith(".py"):
        return ["python3", entrypoint]
    if low.endswith((".r", ".rmd")):
        return ["Rscript", entrypoint]
    if low.endswith(".jl"):
        return ["julia", entrypoint]
    return [entrypoint]


async def handle_env_plan(
    ctx: ManuSiftContext,
    *,
    repo_path: str,
    bundle_id: str | None = None,
    paper_params: Mapping[str, Any] | None = None,
    include_workspace_scan: bool = True,
    include_time_travel: bool = True,
    pub_date: str | None = None,
    repo_commit_date: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #6: Static repo_audit + host/sandbox probe + time-travel policy + smoke planner."""
    t0 = time.perf_counter()
    resolved_repo = existing_dir_path(repo_path)
    if resolved_repo is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="env_plan",
            status="failed_deterministic",
            summary_text=f"Repository directory does not exist: {repo_path!r}.",
            payload={
                "error": {"code": "INVALID_PATH", "message": f"Missing directory: {repo_path!r}"}
            },
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    host_caps = _probe_host_capabilities()
    sandbox_probe = probe_sandbox_backends()
    audit_res = await ctx.worker_manager.repo_audit(
        {
            "repo_path": str(resolved_repo),
            "paper_params": dict(paper_params) if paper_params else None,
        },
        timeout_s=120.0,
    )
    if not audit_res.ok:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="env_plan",
            status="failed_deterministic",
            summary_text=f"Static repo_audit failed: {audit_res.error}",
            payload={"error": {"code": "WORKER_CRASHED", "message": audit_res.error}},
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    audit = dict(audit_res.result)
    ws_summary: dict[str, Any] | None = None
    if include_workspace_scan:
        scan_res = await ctx.worker_manager.run_command(
            "scan-workspace",
            {"folder_path": str(resolved_repo)},
            timeout_s=60.0,
        )
        if scan_res.ok:
            s = scan_res.result
            ws_summary = {
                "code_file_count": len(s.get("code_files") or ()),
                "env_manifest_count": len(s.get("env_manifests") or ()),
                "companion_table_count": int(s.get("total_source_data_count", 0)),
                "scientific_data_count": len(s.get("scientific_data") or ()),
                "warnings": list(s.get("warnings") or ()),
            }

    eff_pub_date = pub_date
    if eff_pub_date is None and bundle_id is not None:
        manifest = ctx.ir_store.load_manifest(bundle_id)
        if manifest is not None:
            raw_pd = manifest.get("pub_date") or (manifest.get("metadata") or {}).get("pub_date")
            if isinstance(raw_pd, str) and raw_pd.strip():
                eff_pub_date = raw_pd.strip()

    tt_full: dict[str, Any] | None = None
    tt_compact: dict[str, Any] | None = None
    if include_time_travel:
        tt_full = plan_time_travel_env(
            resolved_repo,
            pub_date=eff_pub_date,
            repo_commit_date=repo_commit_date,
            detected_languages=list(audit.get("languages") or ()),
            lockfiles=list(audit.get("dependency_files") or ()),
            cuda_required=bool(audit.get("gpu_required")),
        )
        pol = dict(tt_full.get("time_travel_policy") or {})
        tt_compact = {
            "spec_id": tt_full["spec_id"],
            "anchor_date": pol.get("anchor_date"),
            "anchor_source": pol.get("anchor_source"),
            "exclude_newer": pol.get("exclude_newer"),
            "active_ecosystems": list(tt_full.get("active_ecosystems") or ()),
        }

    entrypoints = list(audit.get("entrypoints") or ())
    smoke_plan: dict[str, Any] | None = None
    if entrypoints:
        raw_flags = audit.get("cli_flags")
        cli_flags: list[str] | None = None
        if isinstance(raw_flags, list):
            cli_flags = [str(f) for f in raw_flags if isinstance(f, str)]
        elif isinstance(raw_flags, Mapping):
            cli_flags = sorted(str(k) for k in raw_flags)
        smoke_plan = plan_smoke_test(
            _entrypoint_to_cmd(str(entrypoints[0])),
            cli_flags=cli_flags,
        )

    sandbox_compact: dict[str, Any] = {
        "host_os": sandbox_probe["host_os"],
        "host_arch": sandbox_probe["host_arch"],
        "available_backends": list(sandbox_probe["available_backends"]),
        "recommended_backend": sandbox_probe["recommended_backend"],
        "windows_native_forbidden": sandbox_probe["windows_native_forbidden"],
        "hpc_slurm_available": sandbox_probe["hpc_slurm_available"],
    }
    if sandbox_probe.get("arch_drift_warning") is not None:
        sandbox_compact["arch_drift_warning"] = sandbox_probe["arch_drift_warning"]

    full_plan = {
        "bundle_id": bundle_id,
        "repo_path": str(resolved_repo),
        "host_capabilities": host_caps,
        "sandbox_backends": sandbox_probe,
        "time_travel_plan": tt_full,
        "smoke_plan": smoke_plan,
        "repo_audit": audit,
        "workspace_scan": ws_summary,
    }
    plan_handle = ctx.store_json_artifact(
        full_plan,
        kind="receipt",
        summary=f"env_plan {resolved_repo.name}",
    )
    spec_id = f"spec_{plan_handle['sha256'][:12]}"

    ctx.cache_set_json("env_plan", spec_id, {"spec_id": spec_id, "sha256": plan_handle["sha256"]})
    if bundle_id:
        ctx.cache_set_json(
            "env_plan_bundle",
            bundle_id,
            {
                "spec_id": spec_id,
                "repo_path": str(resolved_repo),
                "has_lockfile": bool(audit.get("has_lockfile")),
                "risk_flags": list(audit.get("risk_flags") or ()),
                "escalation_count": len(audit.get("escalations") or ()),
            },
        )

    host_caps_compact: dict[str, Any] = {
        "os": host_caps["os"],
        "os_release": host_caps["os_release"],
        "machine": host_caps["machine"],
        "python_version": host_caps["python_version"],
        "cpu_count": host_caps["cpu_count"],
        "has_gpu_cli": host_caps["has_gpu_cli"],
        "available_tools": sorted(k for k, v in host_caps["tools"].items() if v),
    }

    smoke_compact: dict[str, Any] | None = None
    if smoke_plan is not None:
        smoke_compact = dict(smoke_plan)
        if smoke_compact.get("original_cmd") == smoke_compact.get("smoke_cmd"):
            smoke_compact.pop("original_cmd", None)
        if not smoke_compact.get("applied_overrides"):
            smoke_compact.pop("applied_overrides", None)

    ws_compact: dict[str, Any] | None = None
    if ws_summary is not None:
        ws_compact = {k: v for k, v in ws_summary.items() if k != "warnings" or v}

    spec_diff = dict(audit.get("spec_vs_code_diff") or {})
    raw_escalations = list(audit.get("escalations") or ())
    payload: dict[str, Any] = {
        "spec_id": spec_id,
        "repo_path": str(resolved_repo),
        "languages": list(audit.get("languages") or ()),
        "entrypoints": entrypoints[:10],
        "dependency_files": list(audit.get("dependency_files") or ())[:10],
        "has_lockfile": bool(audit.get("has_lockfile")),
        "has_container_spec": bool(audit.get("has_container_spec")),
        "undeclared_imports": list(audit.get("undeclared_imports") or ())[:20],
        "hardcoded_paths": list(audit.get("hardcoded_path_details") or ())[:8],
        "notebook_hazard_count": len(audit.get("notebook_audit") or ()),
        "gpu_required": bool(audit.get("gpu_required")),
        "risk_flags": list(audit.get("risk_flags") or ()),
        "spec_vs_code_summary": {
            "matched_params": len(spec_diff.get("matched_params") or ()),
            "conflicting_params": len(spec_diff.get("conflicting_params") or ()),
            "unspecified_in_code": len(spec_diff.get("unspecified_in_code") or ()),
        },
        "time_travel_policy": tt_compact,
        "sandbox_backends": sandbox_compact,
        "smoke_plan": smoke_compact,
        "host_capabilities": host_caps_compact,
        "workspace_scan": ws_compact,
        "plan_uri": plan_handle["uri"],
    }
    if audit.get("commit_sha") is not None:
        payload["commit_sha"] = audit.get("commit_sha")

    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = (
        f"env_plan {resolved_repo.name} ({spec_id}) "
        f"undeclared={len(audit.get('undeclared_imports') or ())} "
        f"hardcoded={len(audit.get('hardcoded_path_details') or ())} "
        f"esc={len(raw_escalations)}"
    )
    return build_dual_channel_result(
        tool="env_plan",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"python_repo_audit": "0.4.0", "time_travel_uv_pixi": "0.4.0"},
        handles=[plan_handle],
        escalations=raw_escalations,
        wall_ms=wall_ms,
        cache_hit=False,
        raw_bytes_suppressed=plan_handle["bytes"],
        parse_calls=0,
        default_override_tool="run_execute",
        default_impact_scope="run_execute hyperparameters & environment config",
    )


async def _execute_subprocess_lifecycle(
    ctx: ManuSiftContext,
    *,
    job_id: str,
    run_id: str,
    bundle_id: str,
    spec_id: str | None,
    command: list[str],
    resolved_cwd: str | None,
    profile: str,
    param_overrides: dict[str, Any],
    decision_log_id: str | None,
    timeout_s: float,
    env_digest: str | None,
    code_hash: str | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    env = _deterministic_subprocess_env(param_overrides)
    popen_kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": resolved_cwd,
        "env": env,
    }
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True

    timed_out = False
    cancelled = False
    stdout_bytes = b""
    stderr_bytes = b""
    exit_code = -1

    try:
        proc = await asyncio.create_subprocess_exec(*command, **popen_kwargs)
        ctx.register_exec_process(job_id, proc)
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=max(0.1, float(timeout_s)),
            )
            exit_code = int(proc.returncode if proc.returncode is not None else -1)
        except TimeoutError:
            timed_out = True
            exit_code = 124
            _terminate_proc_tree(proc)
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            except TimeoutError:
                _kill_proc_tree(proc)
                with contextlib.suppress(TimeoutError, Exception):
                    stdout_bytes, stderr_bytes = await asyncio.wait_for(
                        proc.communicate(), timeout=2.0
                    )
        except asyncio.CancelledError:
            cancelled = True
            exit_code = -15
            _terminate_proc_tree(proc)
            with contextlib.suppress(TimeoutError, Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
        finally:
            ctx.unregister_exec_process(job_id)
    except OSError as exc:
        stderr_bytes = f"{type(exc).__name__}: {exc}\n".encode()
        exit_code = 127

    if ctx.is_exec_cancelled(job_id):
        cancelled = True
        ctx.clear_exec_cancelled(job_id)

    wall_ms = int((time.perf_counter() - t0) * 1000)
    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    stderr_text = stderr_bytes.decode("utf-8", errors="replace")
    if timed_out:
        stderr_text = f"{stderr_text}\nEXEC_TIMEOUT: command timed out after {timeout_s}s\n".strip()

    combined_text = "\n".join(part for part in (stdout_text.rstrip(), stderr_text.rstrip()) if part)

    comp_stdout = ctx.log_compactor.compact(stdout_bytes, stream_name="stdout", exit_code=exit_code)
    comp_stderr = ctx.log_compactor.compact(stderr_bytes, stream_name="stderr", exit_code=exit_code)
    comp_combined = ctx.log_compactor.compact(
        combined_text.encode("utf-8"),
        stream_name="combined",
        exit_code=exit_code,
    )

    log_handles = {
        "combined": comp_combined.raw_sha256,
        "stdout": comp_stdout.raw_sha256,
        "stderr": comp_stderr.raw_sha256,
    }
    sandbox_receipt = {
        "backend": "local_managed_subprocess",
        "network_mode": "host_mvp_v1",
        "profile": profile,
        "determinism_env": {"PYTHONHASHSEED": "0", "TZ": "UTC", "LC_ALL": "C"},
    }

    diagnosis_dict: dict[str, Any] | None = None
    breaker_dict: dict[str, Any] | None = None
    escalations: list[dict[str, Any]] = []
    err_class: str | None = None
    err_sig: str | None = None

    if exit_code != 0 and not cancelled:
        diagnosis = ctx.failure_classifier.classify(
            stderr_text,
            stdout_text=stdout_text,
            exit_code=exit_code,
            repo_root=resolved_cwd,
        )
        err_class = diagnosis.failure_class.value
        err_sig = diagnosis.error_signature
        diagnosis_dict = {
            "failure_class": err_class,
            "error_code": diagnosis.error_code.value,
            "error_signature": err_sig,
            "summary": diagnosis.summary,
            "root_cause_line": diagnosis.root_cause_line,
            "top_user_frame": (
                diagnosis.top_user_frame.model_dump(mode="json")
                if diagnosis.top_user_frame is not None
                else None
            ),
            "remediation_steps": list(diagnosis.remediation_steps),
            "retryable": diagnosis.retryable,
        }
        decision = ctx.circuit_breaker.record_and_check(
            bundle_id,
            diagnosis,
            command=command,
            env_digest=env_digest,
            code_hash=code_hash,
            param_overrides=param_overrides,
            metrics=comp_combined.metrics_extracted,
            run_id=run_id,
            log_handle=comp_combined.cas_uri,
        )
        breaker_dict = {
            "tripped": decision.tripped,
            "repeat_count": decision.repeat_count,
            "causative_change_detected": decision.causative_change_detected,
            "error_signature": decision.error_signature,
        }
        if decision.tripped and decision.escalation_dict is not None:
            esc = dict(decision.escalation_dict)
            if decision.next_override_param is not None:
                esc["next_override_param"] = decision.next_override_param
            escalations.append(esc)

        prior_run = ctx.state_db.get_run(run_id)
        merged_tel = {
            **dict((prior_run or {}).get("telemetry") or {}),
            "job_id": job_id,
            "spec_id": spec_id,
            "profile": profile,
            "wall_ms": wall_ms,
            "log_handles": log_handles,
            "compacted_bytes": comp_combined.compacted_bytes,
            "raw_bytes": comp_combined.raw_bytes,
            "anomalies": list(comp_combined.anomalies),
            "metrics": dict(comp_combined.metrics_extracted),
            "diagnosis": diagnosis_dict,
            "circuit_breaker": breaker_dict,
            "escalations": escalations,
            "decision_log_id": decision_log_id,
            "sandbox_receipt": sandbox_receipt,
            "timed_out": timed_out,
            "cancelled": cancelled,
        }
        ctx.state_db.record_run(
            run_id=run_id,
            bundle_id=bundle_id,
            command=command,
            exit_code=exit_code,
            error_class=err_class,
            error_signature=err_sig,
            telemetry=merged_tel,
            log_handle=comp_combined.cas_uri,
        )
    else:
        ctx.state_db.record_run(
            run_id=run_id,
            bundle_id=bundle_id,
            command=command,
            exit_code=exit_code,
            error_class=None,
            error_signature=None,
            telemetry={
                "job_id": job_id,
                "spec_id": spec_id,
                "profile": profile,
                "wall_ms": wall_ms,
                "env_digest": env_digest,
                "code_hash": code_hash,
                "param_overrides": param_overrides,
                "log_handles": log_handles,
                "compacted_bytes": comp_combined.compacted_bytes,
                "raw_bytes": comp_combined.raw_bytes,
                "anomalies": list(comp_combined.anomalies),
                "metrics": dict(comp_combined.metrics_extracted),
                "decision_log_id": decision_log_id,
                "sandbox_receipt": sandbox_receipt,
                "timed_out": timed_out,
                "cancelled": cancelled,
            },
            log_handle=comp_combined.cas_uri,
        )

    final_job_status = (
        "cancelled"
        if cancelled
        else ("timed_out" if timed_out else ("succeeded" if exit_code == 0 else "failed"))
    )
    _record_local_run_provenance(
        ctx,
        bundle_id=bundle_id,
        run_id=run_id,
        job_id=job_id,
        backend="local_managed_subprocess",
        profile=profile,
        exit_code=exit_code,
        env_digest=env_digest,
        decision_log_id=decision_log_id,
    )
    ctx.state_db.update_job(
        job_id,
        status=final_job_status,
        progress_pct=100,
        stage=final_job_status,
        ref_id=run_id,
        telemetry={
            "run_id": run_id,
            "exit_code": exit_code,
            "wall_ms": wall_ms,
            "log_handles": log_handles,
            "raw_bytes_suppressed": comp_combined.raw_bytes_suppressed,
        },
        error=diagnosis_dict,
        finished=True,
    )

    return {
        "run_id": run_id,
        "job_id": job_id,
        "job_status": final_job_status,
        "exit_code": exit_code,
        "wall_ms": wall_ms,
        "timed_out": timed_out,
        "cancelled": cancelled,
        "compacted_log": comp_combined.compacted_text,
        "raw_bytes": comp_combined.raw_bytes,
        "compacted_bytes": comp_combined.compacted_bytes,
        "raw_bytes_suppressed": comp_combined.raw_bytes_suppressed,
        "anomalies": list(comp_combined.anomalies),
        "metrics_extracted": dict(comp_combined.metrics_extracted),
        "error_diagnosis": diagnosis_dict,
        "circuit_breaker": breaker_dict,
        "escalations": escalations,
        "log_handles": log_handles,
        "combined_cas_uri": comp_combined.cas_uri,
        "combined_sha256": comp_combined.raw_sha256,
        "sandbox_receipt": sandbox_receipt,
    }


def _record_local_run_provenance(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None,
    run_id: str,
    job_id: str,
    backend: str,
    profile: str,
    exit_code: int,
    env_digest: str | None,
    decision_log_id: str | None,
) -> None:
    if not bundle_id or bundle_id == "unbound":
        return
    ctx.graph.record_node(
        bundle_id,
        run_id,
        "execution_run",
        label=f"{profile}:{run_id}",
        payload={
            "run_id": run_id,
            "job_id": job_id,
            "backend": backend,
            "profile": profile,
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


def _compact_budget_report(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "within_budget": bool(raw.get("within_budget", True)),
        "scale_factor": raw.get("scale_factor"),
        "smoke_wall_s": raw.get("smoke_wall_s"),
        "projected_wall_s": raw.get("projected_wall_s"),
        "max_wall_s": raw.get("max_wall_s"),
        "wall_exceeded": bool(raw.get("wall_exceeded", False)),
        "vram_exceeded": bool(raw.get("vram_exceeded", False)),
        "error_code": raw.get("error_code"),
        "blocker_certificate": raw.get("blocker_certificate"),
    }


async def handle_run_execute(
    ctx: ManuSiftContext,
    *,
    command: Sequence[str],
    cwd: str | None = None,
    bundle_id: str = "unbound",
    spec_id: str | None = None,
    profile: str = "quick_smoke",
    param_overrides: Mapping[str, Any] | None = None,
    decision_log_id: str | None = None,
    timeout_s: float = 60.0,
    env_digest: str | None = None,
    code_hash: str | None = None,
    dry_run: bool = False,
    background: bool = False,
    sandbox_mode: str = "trusted_local",
    sandbox_backend: str | None = None,
    image_ref: str | None = None,
    smoke_units: float | None = None,
    full_units: float | None = None,
    max_wall_s: float | None = None,
    hpc_spec: Mapping[str, Any] | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #7: Managed, --network=none sandbox, or budget-gated remote HPC/GPU runner."""
    t0 = time.perf_counter()
    argv = [str(part) for part in command if str(part)]
    if not argv:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="failed_deterministic",
            summary_text="run_execute requires a non-empty command argv list.",
            payload={
                "error": {"code": "UNSUPPORTED_INPUT", "message": "command must be non-empty"}
            },
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    eff_sandbox_mode = str(sandbox_mode or "trusted_local").strip().lower()
    if eff_sandbox_mode not in (
        "trusted_local",
        "sandbox_only",
        "dry_run_sandbox",
        "hpc_slurm",
        "hpc_ssh_gpu",
    ):
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="failed_deterministic",
            summary_text=f"Unsupported sandbox_mode {sandbox_mode!r}.",
            payload={
                "error": {
                    "code": "UNSUPPORTED_INPUT",
                    "message": (
                        "sandbox_mode must be 'trusted_local', 'sandbox_only', "
                        "'dry_run_sandbox', 'hpc_slurm', or 'hpc_ssh_gpu'"
                    ),
                }
            },
            bundle_id=bundle_id if bundle_id != "unbound" else None,
            wall_ms=wall_ms,
        )

    resolved_cwd: str | None = None
    if cwd is not None:
        cwd_p = existing_dir_path(cwd)
        if cwd_p is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="run_execute",
                status="failed_deterministic",
                summary_text=f"Working directory does not exist: {cwd!r}.",
                payload={"error": {"code": "INVALID_PATH", "message": f"Missing cwd: {cwd!r}"}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        resolved_cwd = str(cwd_p.resolve())

    run_id = f"run_{uuid.uuid4().hex[:12]}"
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    eff_overrides = dict(param_overrides or {})
    decisions = [decision_log_id] if decision_log_id else []
    eff_bundle_opt = bundle_id if bundle_id != "unbound" else None

    if eff_sandbox_mode in ("hpc_slurm", "hpc_ssh_gpu"):
        return await handle_hpc_run_execute(
            ctx,
            sandbox_mode=eff_sandbox_mode,
            argv=argv,
            run_id=run_id,
            job_id=job_id,
            bundle_id=bundle_id,
            eff_bundle_opt=eff_bundle_opt,
            spec_id=spec_id,
            profile=profile,
            decision_log_id=decision_log_id,
            decisions=decisions,
            timeout_s=timeout_s,
            env_digest=env_digest,
            image_ref=image_ref,
            dry_run=dry_run,
            hpc_spec=hpc_spec,
            t0=t0,
        )

    if eff_sandbox_mode in ("dry_run_sandbox", "sandbox_only"):
        probe = probe_sandbox_backends()
        eff_backend = (
            sandbox_backend
            or probe.get("recommended_backend")
            or ("native_windows" if sys.platform == "win32" else "podman")
        )
        eff_image = image_ref or f"manusift/repro:{env_digest or 'latest'}"
        eff_workdir = "/workspace"
        mounts_ro = [(resolved_cwd, "/workspace")] if resolved_cwd else None
        use_gpu = profile == "heavy_gpu_offload"

        if eff_sandbox_mode == "dry_run_sandbox":
            try:
                sb_argv = build_sandbox_argv(
                    argv,
                    backend=str(eff_backend),
                    image_ref=eff_image,
                    workdir=eff_workdir,
                    mounts_ro=mounts_ro,
                    profile=profile,
                    gpu=use_gpu,
                )
            except SandboxPolicyError as exc:
                wall_ms = int((time.perf_counter() - t0) * 1000)
                return build_dual_channel_result(
                    tool="run_execute",
                    status="blocked_external",
                    summary_text=f"Sandbox dry-run blocked ({exc.error_code}): {exc}",
                    payload={
                        "run_id": run_id,
                        "sandbox_mode": eff_sandbox_mode,
                        "error_code": exc.error_code,
                        "message": str(exc),
                        "remediation": exc.remediation,
                        "blocker_certificate": (
                            exc.blocker_certificate.to_dict() if exc.blocker_certificate else None
                        ),
                    },
                    cas=ctx.cas,
                    bundle_id=eff_bundle_opt,
                    adapter_versions={"airgapped_container_runner": "0.4.0"},
                    decision_log_ids=decisions,
                    wall_ms=wall_ms,
                    run_id=run_id,
                )
            except ValueError as exc:
                wall_ms = int((time.perf_counter() - t0) * 1000)
                return build_dual_channel_result(
                    tool="run_execute",
                    status="failed_deterministic",
                    summary_text=f"Sandbox dry-run configuration invalid: {exc}",
                    payload={"error": {"code": "UNSUPPORTED_INPUT", "message": str(exc)}},
                    bundle_id=eff_bundle_opt,
                    wall_ms=wall_ms,
                    run_id=run_id,
                )
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="run_execute",
                status="ok",
                summary_text=f"Air-gapped sandbox dry-run planned for {run_id} (backend={eff_backend}, --network=none).",
                payload={
                    "dry_run": True,
                    "sandbox_mode": eff_sandbox_mode,
                    "run_id": run_id,
                    "job_id": job_id,
                    "command": argv,
                    "sandbox_argv": sb_argv,
                    "profile": profile,
                    "decision_log_id": decision_log_id,
                    "sandbox_receipt": {
                        "backend": str(eff_backend),
                        "network_mode": "none",
                        "profile": profile,
                        "image_ref": eff_image,
                    },
                },
                cas=ctx.cas,
                bundle_id=eff_bundle_opt,
                adapter_versions={"airgapped_container_runner": "0.4.0"},
                decision_log_ids=decisions,
                wall_ms=wall_ms,
                run_id=run_id,
            )

        # sandbox_mode == "sandbox_only": strict --network=none execution, NEVER native Windows!
        ctx.state_db.create_job(
            job_id=job_id,
            kind="run_execute",
            status="running",
            stage="sandbox_exec",
            ref_id=run_id,
            telemetry={
                "run_id": run_id,
                "bundle_id": bundle_id,
                "profile": profile,
                "sandbox_backend": str(eff_backend),
            },
        )
        sb_res = await asyncio.to_thread(
            execute_in_sandbox,
            argv,
            backend=str(eff_backend),
            image_ref=eff_image,
            workdir=eff_workdir,
            mounts_ro=mounts_ro,
            profile=profile,
            gpu=use_gpu,
            timeout_s=max(1, int(timeout_s)),
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        if sb_res.get("status") == "blocked":
            err_code = str(sb_res.get("error_code") or "E_SANDBOX_BACKEND_UNAVAILABLE")
            ctx.state_db.update_job(
                job_id,
                status="failed",
                stage="blocked_sandbox",
                ref_id=run_id,
                error={"code": err_code, "message": str(sb_res.get("message") or err_code)},
                finished=True,
            )
            return build_dual_channel_result(
                tool="run_execute",
                status="blocked_external",
                summary_text=f"Sandbox execution blocked ({err_code}) for backend={eff_backend}.",
                payload={
                    "run_id": run_id,
                    "job_id": job_id,
                    "sandbox_mode": eff_sandbox_mode,
                    "backend": str(eff_backend),
                    "network_mode": "none",
                    "error_code": err_code,
                    "missing_binaries": sb_res.get("missing_binaries"),
                    "blocker_certificate": sb_res.get("blocker_certificate"),
                    "remediation": sb_res.get("remediation"),
                },
                cas=ctx.cas,
                bundle_id=eff_bundle_opt,
                adapter_versions={"airgapped_container_runner": "0.4.0"},
                decision_log_ids=decisions,
                wall_ms=wall_ms,
                run_id=run_id,
            )

        sb_exit = sb_res.get("exit_code")
        eff_exit = int(sb_exit) if sb_exit is not None else 124
        sb_stdout = str(sb_res.get("stdout") or "")
        sb_stderr = str(sb_res.get("stderr") or "")
        sb_combined = "\n".join(p for p in (sb_stdout.rstrip(), sb_stderr.rstrip()) if p)
        comp = ctx.log_compactor.compact(
            sb_combined.encode("utf-8"), stream_name="combined", exit_code=eff_exit
        )
        diag_dict: dict[str, Any] | None = None
        if eff_exit != 0:
            diag = ctx.failure_classifier.classify(
                sb_stderr, stdout_text=sb_stdout, exit_code=eff_exit, repo_root=resolved_cwd
            )
            diag_dict = {
                "failure_class": diag.failure_class.value,
                "error_code": diag.error_code.value,
                "error_signature": diag.error_signature,
                "summary": diag.summary,
                "root_cause_line": diag.root_cause_line,
                "retryable": diag.retryable,
            }
        sb_receipt = {
            "backend": str(sb_res.get("backend") or eff_backend),
            "network_mode": "none",
            "profile": profile,
            "image_ref": eff_image,
            "determinism_env": dict(sb_res.get("determinism_env") or {}),
        }
        sb_escalations: list[dict[str, Any]] = []
        budget_compact: dict[str, Any] | None = None
        if smoke_units is not None and full_units is not None:
            raw_budget = extrapolate_compute_budget(
                smoke_wall_s=max(float(sb_res.get("wall_ms", wall_ms)) / 1000.0, 1e-3),
                smoke_units=float(smoke_units),
                full_units=float(full_units),
                max_wall_s=float(max_wall_s if max_wall_s is not None else 2700.0),
            )
            budget_compact = _compact_budget_report(raw_budget)
            if not raw_budget["within_budget"] and raw_budget.get("escalation"):
                sb_escalations.append(dict(raw_budget["escalation"]))

        ctx.state_db.record_run(
            run_id=run_id,
            bundle_id=bundle_id,
            command=argv,
            exit_code=eff_exit,
            error_class=diag_dict["failure_class"] if diag_dict else None,
            error_signature=diag_dict["error_signature"] if diag_dict else None,
            telemetry={
                "job_id": job_id,
                "spec_id": spec_id,
                "profile": profile,
                "env_digest": env_digest,
                "wall_ms": int(sb_res.get("wall_ms", wall_ms)),
                "log_handles": {"combined": comp.raw_sha256},
                "raw_bytes": comp.raw_bytes,
                "decision_log_id": decision_log_id,
                "sandbox_receipt": sb_receipt,
                "compute_budget": budget_compact,
                "diagnosis": diag_dict,
                "escalations": sb_escalations,
            },
            log_handle=comp.cas_uri,
        )
        _record_local_run_provenance(
            ctx,
            bundle_id=eff_bundle_opt,
            run_id=run_id,
            job_id=job_id,
            backend=str(sb_receipt["backend"]),
            profile=profile,
            exit_code=eff_exit,
            env_digest=env_digest,
            decision_log_id=decision_log_id,
        )
        ctx.state_db.update_job(
            job_id,
            status="succeeded" if eff_exit == 0 else "failed",
            progress_pct=100,
            stage="done" if eff_exit == 0 else "failed",
            ref_id=run_id,
            telemetry={"run_id": run_id, "exit_code": eff_exit, "wall_ms": wall_ms},
            error=diag_dict,
            finished=True,
        )
        return build_dual_channel_result(
            tool="run_execute",
            status="ok",
            summary_text=(
                f"Air-gapped sandbox run {run_id} ({sb_receipt['backend']}, --network=none) "
                f"exited {eff_exit} in {sb_res.get('wall_ms', wall_ms)}ms."
            ),
            payload={
                "run_id": run_id,
                "job_id": job_id,
                "sandbox_mode": eff_sandbox_mode,
                "job_status": "succeeded" if eff_exit == 0 else "failed",
                "exit_code": eff_exit,
                "wall_ms": int(sb_res.get("wall_ms", wall_ms)),
                "compacted_log": comp.compacted_text,
                "raw_bytes": comp.raw_bytes,
                "compacted_bytes": comp.compacted_bytes,
                "error_diagnosis": diag_dict,
                "compute_budget": budget_compact,
                "decision_log_id": decision_log_id,
                "sandbox_receipt": sb_receipt,
            },
            cas=ctx.cas,
            bundle_id=eff_bundle_opt,
            adapter_versions={"airgapped_container_runner": "0.4.0"},
            decision_log_ids=decisions,
            handles=[
                {
                    "uri": comp.cas_uri,
                    "kind": "log_full",
                    "sha256": comp.raw_sha256,
                    "bytes": comp.raw_bytes,
                    "summary": f"Full sandbox combined log for {run_id}",
                    "media_type": "text/plain",
                }
            ],
            escalations=sb_escalations,
            wall_ms=wall_ms,
            raw_bytes_suppressed=comp.raw_bytes_suppressed,
            run_id=run_id,
        )

    if dry_run:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        payload = {
            "dry_run": True,
            "sandbox_mode": eff_sandbox_mode,
            "run_id": run_id,
            "job_id": job_id,
            "command": argv,
            "cwd": resolved_cwd,
            "profile": profile,
            "param_overrides": eff_overrides,
            "decision_log_id": decision_log_id,
            "sandbox_receipt": {
                "backend": "local_managed_subprocess",
                "network_mode": "host_mvp_v1",
                "profile": profile,
            },
        }
        return build_dual_channel_result(
            tool="run_execute",
            status="ok",
            summary_text=f"Dry-run planned for {run_id}: {' '.join(argv[:4])}.",
            payload=payload,
            cas=ctx.cas,
            bundle_id=eff_bundle_opt,
            adapter_versions={"local_managed_subprocess": "0.4.0"},
            decision_log_ids=decisions,
            wall_ms=wall_ms,
            run_id=run_id,
        )

    ctx.state_db.create_job(
        job_id=job_id,
        kind="run_execute",
        status="running",
        stage="executing",
        ref_id=run_id,
        telemetry={"run_id": run_id, "bundle_id": bundle_id, "profile": profile},
    )

    coro = _execute_subprocess_lifecycle(
        ctx,
        job_id=job_id,
        run_id=run_id,
        bundle_id=bundle_id,
        spec_id=spec_id,
        command=argv,
        resolved_cwd=resolved_cwd,
        profile=profile,
        param_overrides=eff_overrides,
        decision_log_id=decision_log_id,
        timeout_s=timeout_s,
        env_digest=env_digest,
        code_hash=code_hash,
    )

    if background:
        task = asyncio.create_task(coro)
        ctx.register_exec_task(job_id, task)
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="run_execute",
            status="ok",
            summary_text=f"Started background run {run_id} (job_id={job_id}). Poll via job_inspect.",
            payload={
                "run_id": run_id,
                "job_id": job_id,
                "job_status": "running",
                "profile": profile,
                "decision_log_id": decision_log_id,
            },
            cas=ctx.cas,
            bundle_id=eff_bundle_opt,
            adapter_versions={"local_managed_subprocess": "0.4.0"},
            decision_log_ids=decisions,
            wall_ms=wall_ms,
            run_id=run_id,
        )

    outcome = await coro
    escalations = list(outcome["escalations"])
    budget_compact = None
    if smoke_units is not None and full_units is not None:
        raw_budget = extrapolate_compute_budget(
            smoke_wall_s=max(float(outcome["wall_ms"]) / 1000.0, 1e-3),
            smoke_units=float(smoke_units),
            full_units=float(full_units),
            max_wall_s=float(max_wall_s if max_wall_s is not None else 2700.0),
        )
        budget_compact = _compact_budget_report(raw_budget)
        if not raw_budget["within_budget"] and raw_budget.get("escalation"):
            escalations.append(dict(raw_budget["escalation"]))

    handles = [
        {
            "uri": outcome["combined_cas_uri"],
            "kind": "log_full",
            "sha256": outcome["combined_sha256"],
            "bytes": outcome["raw_bytes"],
            "summary": f"Full raw combined log for {run_id} ({outcome['raw_bytes']} B)",
            "media_type": "text/plain",
        },
        {
            "uri": f"manusift://run/{run_id}/logs/combined",
            "kind": "log_full",
            "sha256": outcome["combined_sha256"],
            "bytes": outcome["raw_bytes"],
            "summary": f"Paginated log stream for {run_id}",
            "media_type": "text/plain",
        },
    ]

    payload = {
        "run_id": run_id,
        "job_id": job_id,
        "sandbox_mode": eff_sandbox_mode,
        "job_status": outcome["job_status"],
        "exit_code": outcome["exit_code"],
        "wall_ms": outcome["wall_ms"],
        "timed_out": outcome["timed_out"],
        "cancelled": outcome["cancelled"],
        "compacted_log": outcome["compacted_log"],
        "raw_bytes": outcome["raw_bytes"],
        "compacted_bytes": outcome["compacted_bytes"],
        "anomalies": outcome["anomalies"],
        "metrics_extracted": outcome["metrics_extracted"],
        "error_diagnosis": outcome["error_diagnosis"],
        "circuit_breaker": outcome["circuit_breaker"],
        "compute_budget": budget_compact,
        "decision_log_id": decision_log_id,
        "sandbox_receipt": outcome["sandbox_receipt"],
    }

    diag = outcome["error_diagnosis"]
    summary = (
        f"Run {run_id} finished exit={outcome['exit_code']} ({outcome['job_status']}) in "
        f"{outcome['wall_ms']}ms; log compacted {outcome['raw_bytes']}B->{outcome['compacted_bytes']}B."
    )
    if isinstance(diag, Mapping):
        summary += f" Diagnosis: {diag.get('failure_class')}."
    cb = outcome["circuit_breaker"]
    if isinstance(cb, Mapping) and cb.get("tripped"):
        summary += f" CIRCUIT BREAKER TRIPPED (repeat_count={cb.get('repeat_count')})."
    if budget_compact is not None and not budget_compact["within_budget"]:
        summary += f" COMPUTE_BUDGET_EXCEEDED (projected={budget_compact['projected_wall_s']}s)."

    return build_dual_channel_result(
        tool="run_execute",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=eff_bundle_opt,
        adapter_versions={"local_managed_subprocess": "0.4.0", "failure_classifier": "0.4.0"},
        decision_log_ids=decisions,
        handles=handles,
        escalations=escalations,
        wall_ms=int((time.perf_counter() - t0) * 1000),
        cache_hit=False,
        raw_bytes_suppressed=outcome["raw_bytes_suppressed"],
        parse_calls=0,
        run_id=run_id,
        default_override_tool="run_execute",
        default_impact_scope="run_execute retry strategy",
    )


async def handle_job_inspect(
    ctx: ManuSiftContext,
    *,
    job_id: str,
    stream: str = "combined",
    cursor: int = 0,
    tail_lines: int = 50,
    wait_ms: int = 0,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #8: Inspect job status, telemetry, CAS log slice, 14-class diagnosis & circuit breaker."""
    t0 = time.perf_counter()
    bounded_wait_s = max(0.0, min(int(wait_ms), 30000) / 1000.0)
    if bounded_wait_s > 0:
        in_flight = ctx.get_exec_task(job_id)
        if in_flight is not None and not in_flight.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(in_flight), timeout=bounded_wait_s)

    job = ctx.state_db.get_job(job_id)
    if job is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="job_inspect",
            status="failed_deterministic",
            summary_text=f"Job not found: {job_id}.",
            payload={"error": {"code": "JOB_NOT_FOUND", "message": f"Unknown job_id {job_id}"}},
            wall_ms=wall_ms,
        )

    run_id = job.get("ref_id")
    run = ctx.state_db.get_run(str(run_id)) if run_id else None
    run_tel = dict((run or {}).get("telemetry") or {})
    job_tel = dict(job.get("telemetry") or {})
    log_handles = dict(run_tel.get("log_handles") or job_tel.get("log_handles") or {})

    sha = log_handles.get(stream) or log_handles.get("combined")
    if not sha and run is not None:
        raw_h = str(run.get("log_handle") or "")
        if raw_h.startswith("manusift://cas/"):
            sha = raw_h.removeprefix("manusift://cas/")

    log_slice: dict[str, Any] | None = None
    handles: list[dict[str, Any]] = []
    if isinstance(sha, str) and sha and ctx.cas.has_blob(sha):
        log_slice = read_log_slice(
            ctx.cas,
            sha,
            offset_lines=max(0, int(cursor)),
            limit_lines=max(1, min(int(tail_lines), 200)),
        )
        handles.append(
            {
                "uri": f"manusift://cas/{sha}",
                "kind": "log_full",
                "sha256": sha,
                "bytes": int(run_tel.get("raw_bytes", 0)),
                "summary": f"CAS raw log ({stream}) for {job_id}",
                "media_type": "text/plain",
            }
        )
        if run_id:
            handles.append(
                {
                    "uri": f"manusift://run/{run_id}/logs/{stream}",
                    "kind": "log_full",
                    "sha256": sha,
                    "bytes": int(run_tel.get("raw_bytes", 0)),
                    "summary": f"Stream {stream} for run {run_id}",
                    "media_type": "text/plain",
                }
            )

    diagnosis = run_tel.get("diagnosis") or job.get("error")
    circuit_breaker = run_tel.get("circuit_breaker")
    escalations = list(run_tel.get("escalations") or ())

    payload = {
        "job_id": job_id,
        "kind": job["kind"],
        "job_status": job["status"],
        "progress_pct": job["progress_pct"],
        "stage": job["stage"],
        "run_id": run_id,
        "exit_code": run.get("exit_code") if run else job_tel.get("exit_code"),
        "wall_ms": run_tel.get("wall_ms", job_tel.get("wall_ms")),
        "error_diagnosis": diagnosis,
        "circuit_breaker": circuit_breaker,
        "log_slice": (
            {
                "stream": stream,
                "offset_lines": log_slice["offset_lines"],
                "returned_lines": log_slice["returned_lines"],
                "total_lines": log_slice["total_lines"],
                "truncated": log_slice["truncated"],
                "next_cursor": log_slice["next_offset"],
                "text": log_slice["text"][:1600],
            }
            if log_slice is not None
            else None
        ),
    }

    wall_ms = int((time.perf_counter() - t0) * 1000)
    bundle_id = run.get("bundle_id") if run and run.get("bundle_id") != "unbound" else None
    summary = (
        f"Job {job_id} ({job['kind']}): status={job['status']} progress={job['progress_pct']}%."
    )
    if isinstance(circuit_breaker, Mapping) and circuit_breaker.get("tripped"):
        summary += f" Circuit breaker tripped (repeat_count={circuit_breaker.get('repeat_count')})."

    return build_dual_channel_result(
        tool="job_inspect",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=str(bundle_id) if bundle_id else None,
        adapter_versions={"log_compactor": "0.4.0", "failure_classifier": "0.4.0"},
        handles=handles,
        escalations=escalations,
        wall_ms=wall_ms,
        cache_hit=True,
        parse_calls=0,
        run_id=str(run_id) if run_id else None,
    )


async def handle_job_cancel(
    ctx: ManuSiftContext,
    *,
    job_id: str,
    reason: str = "cancelled by caller",
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #9: Cleanly terminate an active worker or managed execution process tree."""
    t0 = time.perf_counter()
    job = ctx.state_db.get_job(job_id)
    prev_status = str(job["status"]) if job is not None else "unknown"

    worker_cancelled = await ctx.worker_manager.cancel_job(job_id)
    exec_cancelled = await ctx.cancel_exec_job(job_id, reason=reason)
    terminated_live = worker_cancelled or exec_cancelled

    if job is None and not terminated_live:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="job_cancel",
            status="failed_deterministic",
            summary_text=f"Job not found: {job_id}.",
            payload={"error": {"code": "JOB_NOT_FOUND", "message": f"Unknown job_id {job_id}"}},
            wall_ms=wall_ms,
        )

    if job is not None and job["status"] in ("queued", "running") and not terminated_live:
        ctx.state_db.update_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            error={"code": "CANCELLED", "message": reason},
            finished=True,
        )

    updated = ctx.state_db.get_job(job_id)
    cur_status = str(updated["status"]) if updated is not None else "cancelled"

    wall_ms = int((time.perf_counter() - t0) * 1000)
    return build_dual_channel_result(
        tool="job_cancel",
        status="ok",
        summary_text=f"Job {job_id} cancellation processed ({prev_status} -> {cur_status}).",
        payload={
            "job_id": job_id,
            "terminated_live_process": terminated_live,
            "previous_status": prev_status,
            "current_status": cur_status,
            "reason": reason,
        },
        cas=ctx.cas,
        adapter_versions={"worker_manager": "0.4.0"},
        wall_ms=wall_ms,
        cache_hit=False,
        parse_calls=0,
    )


__all__ = [
    "handle_env_plan",
    "handle_job_cancel",
    "handle_job_inspect",
    "handle_run_execute",
]
