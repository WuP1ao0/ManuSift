"""MCP Tools #10-#12: Deterministic verification dispatch, L0-L5 ledger reporting & adapter catalog."""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import (
    BlockerCertificate,
    ReproducibilityTier,
    TruncationEvent,
    evaluate_coverage,
    min_tier,
)
from manusift_primitives.path_utils import existing_dir_path, existing_file_path
from manusift_primitives.stats_math import recompute_stat

from .adapters import get_adapter_spec, list_adapters
from .context import ManuSiftContext
from .envelope import ManuSiftMcpResponse, build_dual_channel_result

_AVAILABLE_VERIFIERS: frozenset[str] = frozenset(
    {
        "stat_recompute",
        "log_diagnose",
        "table_numeric_diff",
        "xlsx_eval",
        "bio_reagents",
        "pdf_security",
        "doc_stats",
        "equation_symbolic_dim",
        "formal_proof_check",
        "curve_visual_diff",
        "wetlab_protocol_lint",
    }
)


def _resolve_paper_table_from_bundle(
    ctx: ManuSiftContext,
    bundle_id: str,
    table_id: str,
) -> dict[str, Any] | None:
    doc = ctx.ir_store.load_bundle(bundle_id)
    if doc is None:
        return None
    for tbl in doc.get("tables") or ():
        if isinstance(tbl, Mapping) and str(tbl.get("table_id")) == table_id:
            return dict(tbl)
    return None


def _auto_find_companion_xlsx(manifest: Mapping[str, Any]) -> str | None:
    meta = dict(manifest.get("metadata") or {})
    for cp in meta.get("companion_paths") or ():
        p = existing_file_path(str(cp))
        if p is not None and p.suffix.lower() in (".xlsx", ".xlsm"):
            return str(p)
    return None


async def handle_verify_run(
    ctx: ManuSiftContext,
    *,
    adapter: str,
    bundle_id: str | None = None,
    run_id: str | None = None,
    claim_id: str | None = None,
    params: Mapping[str, Any] | None = None,
    decision_log_id: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #10: Dispatch deterministic verifiers and append immutable VerificationRecords."""
    t0 = time.perf_counter()
    eff_adapter = adapter.strip()
    p = dict(params or {})
    prov_target_ids = p.pop("target_ids", None)
    prov_artifact_ids = p.pop("artifact_ids", None)
    prov_env_digest = p.pop("env_digest", None)
    check_id = f"chk_{uuid.uuid4().hex[:12]}"
    decisions = [decision_log_id] if decision_log_id else []

    if eff_adapter not in _AVAILABLE_VERIFIERS:
        spec = get_adapter_spec(eff_adapter)
        msg = (
            f"Adapter {eff_adapter!r} is planned ({spec['status']}), not available in MVP v1."
            if spec is not None
            else f"Unknown verifier adapter {eff_adapter!r}; available: {sorted(_AVAILABLE_VERIFIERS)}"
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="verify_run",
            status="failed_deterministic",
            summary_text=msg,
            payload={"error": {"code": "UNSUPPORTED_INPUT", "message": msg}},
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    eff_bundle = bundle_id or "unbound"
    escalations: list[dict[str, Any]] = []
    handles: list[dict[str, Any]] = []
    suppressed = 0
    verdict_status = "completed"
    compact_payload: dict[str, Any] = {}
    full_result: dict[str, Any] = {}

    # 1. In-process <1ms pure-stdlib stat_recompute
    if eff_adapter == "stat_recompute":
        test_type = str(p.pop("test_type", "")).strip()
        if not test_type:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text="need test_type",
                payload={"error": {"code": "UNSUPPORTED_INPUT", "message": "test_type required"}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = recompute_stat(test_type, **p)
        consistent = full_result.get("consistent")
        if consistent is None:
            consistent = full_result.get("consistent_with_rounding")
        if consistent is None and "bracket_valid" in full_result:
            consistent = bool(full_result["bracket_valid"]) and (
                full_result.get("p_consistent") is not False
            )
        if full_result.get("valid") is False:
            verdict_status = "failed_to_execute"
        elif consistent is True:
            verdict_status = "reproduced_exact"
        elif consistent is False:
            verdict_status = "discrepant"
        else:
            verdict_status = "completed"
        compact_payload = {
            "check_id": check_id,
            "adapter": "stat_recompute",
            "verdict": verdict_status,
            "result": full_result,
        }

    # 2. In-process CAS log compaction + 14-class failure diagnosis
    elif eff_adapter == "log_diagnose":
        stderr_text = str(p.get("stderr_text") or p.get("raw_log") or "")
        stdout_text = str(p.get("stdout_text") or "")
        exit_code = int(p.get("exit_code", 1))
        repo_root = p.get("repo_root")
        max_bytes = int(p.get("max_bytes", 3500))

        if not stderr_text and not stdout_text and run_id is not None:
            run_rec = ctx.state_db.get_run(run_id)
            if run_rec is not None:
                raw_h = str(run_rec.get("log_handle") or "")
                if raw_h.startswith("manusift://cas/"):
                    sha = raw_h.removeprefix("manusift://cas/")
                    if ctx.cas.has_blob(sha):
                        stderr_text = ctx.cas.get_bytes(sha).decode("utf-8", errors="replace")
                        if run_rec.get("exit_code") is not None:
                            exit_code = int(run_rec["exit_code"])

        combined_raw = "\n".join(
            part for part in (stdout_text.rstrip(), stderr_text.rstrip()) if part
        )
        compacted = ctx.log_compactor.compact(
            combined_raw,
            max_bytes=max_bytes,
            stream_name="diagnosed_log",
            exit_code=exit_code,
        )
        diag = ctx.failure_classifier.classify(
            stderr_text or combined_raw,
            stdout_text=stdout_text,
            exit_code=exit_code,
            repo_root=str(repo_root) if repo_root else None,
        )
        handles.append(
            {
                "uri": compacted.cas_uri,
                "kind": "log_full",
                "sha256": compacted.raw_sha256,
                "bytes": compacted.raw_bytes,
                "summary": "log",
                "media_type": "text/plain",
            }
        )
        suppressed += compacted.raw_bytes_suppressed
        verdict_status = "reproduced_exact" if exit_code == 0 else "failed_to_execute"
        full_result = {
            "failure_class": diag.failure_class.value,
            "error_code": diag.error_code.value,
            "error_signature": diag.error_signature,
            "summary": diag.summary,
            "root_cause_line": diag.root_cause_line,
            "top_user_frame": (
                diag.top_user_frame.model_dump(mode="json") if diag.top_user_frame else None
            ),
            "remediation_steps": list(diag.remediation_steps),
            "retryable": diag.retryable,
            "compaction": {
                "cas_uri": compacted.cas_uri,
                "raw_bytes": compacted.raw_bytes,
                "compacted_bytes": compacted.compacted_bytes,
                "compression_ratio": compacted.compression_ratio,
                "anomalies": list(compacted.anomalies),
                "metrics_extracted": dict(compacted.metrics_extracted),
                "compacted_text": compacted.compacted_text[:1500],
            },
        }
        compact_payload = {
            "check_id": check_id,
            "adapter": "log_diagnose",
            "verdict": verdict_status,
            "diagnosis": full_result,
        }

    # 3. Worker-delegated table_numeric_diff
    elif eff_adapter == "table_numeric_diff":
        paper_table = p.get("paper_table")
        if paper_table is None and p.get("table_id") and bundle_id is not None:
            paper_table = _resolve_paper_table_from_bundle(ctx, bundle_id, str(p["table_id"]))
        reproduced_source = p.get("reproduced_source")
        if paper_table is None or reproduced_source is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text="table_numeric_diff requires paper_table (or bundle_id + table_id) and reproduced_source.",
                payload={
                    "error": {
                        "code": "UNSUPPORTED_INPUT",
                        "message": "paper_table/table_id and reproduced_source are required",
                    }
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )

        worker_params: dict[str, Any] = {
            "paper_table": paper_table,
            "reproduced_source": reproduced_source,
            "key_cols": p.get("key_cols"),
            "rtol": float(p.get("rtol", 1e-3)),
            "atol": float(p.get("atol", 1e-6)),
            "allow_transpose": bool(p.get("allow_transpose", True)),
            "allow_pct_scale": bool(p.get("allow_pct_scale", True)),
        }
        wres = await ctx.worker_manager.run_command("diff-tables", worker_params, timeout_s=120.0)
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"table_numeric_diff failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        escalations = list(full_result.get("escalations") or ())
        if escalations:
            verdict_status = "escalated"
        elif (
            int(full_result.get("total_cells", 0)) > 0
            and int(full_result.get("mismatched_cells", 0)) == 0
            and int(full_result.get("unaligned_cells", 0)) == 0
        ):
            verdict_status = (
                "reproduced_exact"
                if int(full_result.get("borderline_cells", 0)) == 0
                else "reproduced_within_tol"
            )
        else:
            verdict_status = "discrepant"

        compact_payload = {
            "check_id": check_id,
            "adapter": "table_numeric_diff",
            "verdict": verdict_status,
            "table_id": full_result.get("table_id"),
            "total_cells": full_result.get("total_cells", 0),
            "matched_cells": full_result.get("matched_cells", 0),
            "mismatched_cells": full_result.get("mismatched_cells", 0),
            "borderline_cells": full_result.get("borderline_cells", 0),
            "unaligned_cells": full_result.get("unaligned_cells", 0),
            "pass_rate": full_result.get("pass_rate", 0.0),
            "max_abs_diff": full_result.get("max_abs_diff"),
            "transposed": full_result.get("transposed", False),
            "cells_preview": list(full_result.get("cells") or ())[:10],
        }

    # 4. Worker-delegated xlsx_eval
    elif eff_adapter == "xlsx_eval":
        xlsx_path = p.get("xlsx_path")
        text_blocks: list[dict[str, Any]] | None = None
        if bundle_id is not None:
            manifest = ctx.ir_store.load_manifest(bundle_id)
            if xlsx_path is None and manifest is not None:
                xlsx_path = _auto_find_companion_xlsx(manifest)
            if p.get("use_bundle_text", True):
                doc = ctx.ir_store.load_bundle(bundle_id)
                if doc is not None:
                    text_blocks = list(doc.get("text_blocks") or ())

        if not xlsx_path or existing_file_path(str(xlsx_path)) is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"xlsx_eval could not locate spreadsheet: {xlsx_path!r}.",
                payload={"error": {"code": "INVALID_PATH", "message": "Valid xlsx_path required"}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )

        wres = await ctx.worker_manager.run_command(
            "verify-spreadsheet",
            {"xlsx_path": str(xlsx_path), "paper_text_blocks": text_blocks},
            timeout_s=120.0,
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"xlsx_eval failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = "reproduced_exact" if full_result.get("consistent") else "discrepant"
        compact_payload = {
            "check_id": check_id,
            "adapter": "xlsx_eval",
            "verdict": verdict_status,
            "workbook": Path(str(full_result.get("workbook") or xlsx_path)).name,
            "consistent": bool(full_result.get("consistent")),
            "formula_checks": full_result.get("formula_checks") or {},
            "formula_mismatches": list(full_result.get("formula_mismatches") or ())[:8],
            "pdf_comparison_count": len(full_result.get("pdf_comparisons") or ()),
            "truncation_flags": full_result.get("truncation_flags") or {},
        }

    # 5. Worker-delegated bio_reagents
    elif eff_adapter == "bio_reagents":
        doc_dict = p.get("doc_dict")
        if doc_dict is None and bundle_id is not None:
            doc_dict = ctx.ir_store.load_bundle(bundle_id)
        if doc_dict is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text="bio_reagents requires bundle_id or params.doc_dict.",
                payload={
                    "error": {"code": "BUNDLE_NOT_FOUND", "message": "Missing bundle document"}
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        wres = await ctx.worker_manager.run_command(
            "bio-reagents", {"doc_dict": doc_dict}, timeout_s=120.0
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"bio_reagents failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = "flagged" if full_result.get("flagged") else "reproduced_exact"
        compact_payload = {
            "check_id": check_id,
            "adapter": "bio_reagents",
            "verdict": verdict_status,
            "flagged": bool(full_result.get("flagged")),
            "stats": full_result.get("stats") or {},
            "cell_line_alerts": list(full_result.get("cell_line_alerts") or ())[:5],
            "nucleotide_alerts": list(full_result.get("nucleotide_alerts") or ())[:5],
        }

    # 6. Worker-delegated pdf_security
    elif eff_adapter == "pdf_security":
        pdf_path = p.get("pdf_path")
        if pdf_path is None and bundle_id is not None:
            manifest = ctx.ir_store.load_manifest(bundle_id)
            if manifest is not None:
                pdf_path = (manifest.get("metadata") or {}).get("primary_path")
        if not pdf_path or existing_file_path(str(pdf_path)) is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"pdf_security requires a valid PDF path (got {pdf_path!r}).",
                payload={"error": {"code": "INVALID_PATH", "message": "Valid pdf_path required"}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        wres = await ctx.worker_manager.run_command(
            "pdf-security", {"pdf_path": str(pdf_path)}, timeout_s=90.0
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"pdf_security failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = "flagged" if full_result.get("flagged") else "reproduced_exact"
        compact_payload = {
            "check_id": check_id,
            "adapter": "pdf_security",
            "verdict": verdict_status,
            "flagged": bool(full_result.get("flagged")),
            "risk_level": full_result.get("risk_level", "none"),
            "pages_scanned": full_result.get("pages_scanned", 0),
            "stealth_spans_found": full_result.get("stealth_spans_found", 0),
            "alerts": list(full_result.get("alerts") or ())[:5],
        }

    # 7. Worker-delegated doc_stats
    elif eff_adapter == "doc_stats":
        doc_dict = p.get("doc_dict")
        if doc_dict is None and bundle_id is not None:
            doc_dict = ctx.ir_store.load_bundle(bundle_id)
        if doc_dict is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text="doc_stats requires bundle_id or params.doc_dict.",
                payload={
                    "error": {"code": "BUNDLE_NOT_FOUND", "message": "Missing bundle document"}
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        wres = await ctx.worker_manager.run_command(
            "verify-doc-stats", {"doc_dict": doc_dict}, timeout_s=120.0
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"doc_stats failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        issue_count = len(full_result.get("issues") or ())
        verdict_status = "reproduced_exact" if issue_count == 0 else "discrepant"
        compact_payload = {
            "check_id": check_id,
            "adapter": "doc_stats",
            "verdict": verdict_status,
            "issue_count": issue_count,
            "issues_preview": list(full_result.get("issues") or ())[:8],
            "summary": full_result.get("summary") or {},
        }

    # 8. Phase 2 worker-delegated equation_symbolic_dim (SymPy + Pint)
    elif eff_adapter == "equation_symbolic_dim":
        equations = p.get("equations")
        if equations is None and bundle_id is not None:
            doc = ctx.ir_store.load_bundle(bundle_id)
            if doc is not None:
                equations = list((doc.get("metadata") or {}).get("equations") or ())
        if not isinstance(equations, list) or not equations:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text="equation_symbolic_dim requires non-empty params.equations (or bundle with equations).",
                payload={
                    "error": {
                        "code": "UNSUPPORTED_INPUT",
                        "message": "params.equations list is required",
                    }
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        wres = await ctx.worker_manager.run_command(
            "verify-equations",
            {
                "equations": equations,
                "checks": p.get("checks"),
                "symbol_units": p.get("symbol_units"),
            },
            timeout_s=120.0,
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"equation_symbolic_dim failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = str(full_result.get("status") or "completed")
        compact_payload = {
            "check_id": check_id,
            "adapter": "equation_symbolic_dim",
            "verdict": verdict_status,
            "backend": full_result.get("backend"),
            "backends": full_result.get("backends") or {},
            "optional_dependencies": full_result.get("optional_dependencies") or {},
            "summary": full_result.get("summary") or {},
            "results_preview": list(full_result.get("results") or ())[:6],
        }

    # 9. Phase 2 worker-delegated formal_proof_check (Lean 4 / Coq / Isabelle)
    elif eff_adapter == "formal_proof_check":
        raw_proj = p.get("project_path")
        resolved_proj = (
            existing_dir_path(str(raw_proj)) or existing_file_path(str(raw_proj))
            if raw_proj
            else None
        )
        if resolved_proj is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"formal_proof_check requires a valid project_path (got {raw_proj!r}).",
                payload={
                    "error": {
                        "code": "INVALID_PATH" if raw_proj else "UNSUPPORTED_INPUT",
                        "message": "Valid params.project_path is required",
                    }
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        proof_timeout = int(p.get("timeout_s", 120))
        wres = await ctx.worker_manager.run_command(
            "verify-formal-proof",
            {
                "project_path": str(resolved_proj.resolve()),
                "prover": str(p.get("prover", "auto")),
                "target_theorems": p.get("target_theorems"),
                "run_kernel": bool(p.get("run_kernel", False)),
                "timeout_s": proof_timeout,
            },
            timeout_s=max(120.0, float(proof_timeout) + 30.0),
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"formal_proof_check failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = str(full_result.get("status") or "completed")
        compact_payload = {
            "check_id": check_id,
            "adapter": "formal_proof_check",
            "verdict": verdict_status,
            "prover": full_result.get("prover"),
            "error_code": full_result.get("error_code"),
            "files_scanned": int(full_result.get("files_scanned", 0)),
            "incomplete_proofs": list(full_result.get("incomplete_proofs") or ())[:8],
            "non_standard_axioms": list(full_result.get("non_standard_axioms") or ())[:8],
            "matched_theorems": list(full_result.get("matched_theorems") or ())[:15],
            "missing_theorems": list(full_result.get("missing_theorems") or ())[:15],
            "kernel": full_result.get("kernel") or {},
            "blockers": list(full_result.get("blockers") or ())[:4],
        }

    # 10. Phase 2 worker-delegated curve_visual_diff (series DTW/RMSE, image SSIM/heatmap, pdf_vector)
    elif eff_adapter == "curve_visual_diff":
        diff_mode = str(p.get("mode", "series")).strip().lower()
        pdf_path = p.get("pdf_path")
        if diff_mode in ("pdf_vector", "calibrate_pdf") and not pdf_path and bundle_id is not None:
            manifest = ctx.ir_store.load_manifest(bundle_id)
            if manifest is not None:
                pdf_path = (manifest.get("metadata") or {}).get("primary_path")
        worker_params = {
            "mode": diff_mode,
            "target_points": p.get("target_points"),
            "reproduced_points": p.get("reproduced_points"),
            "target_img_path": p.get("target_img_path"),
            "reproduced_img_path": p.get("reproduced_img_path"),
            "pdf_path": pdf_path,
            "page_0idx": int(p.get("page_0idx", 0)),
            "rmse_max": float(p.get("rmse_max", 0.05)),
            "dtw_max": float(p.get("dtw_max", 0.1)),
            "r2_min": float(p.get("r2_min", 0.95)),
            "ssim_min": float(p.get("ssim_min", 0.85)),
        }
        wres = await ctx.worker_manager.run_command("diff-curves", worker_params, timeout_s=120.0)
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"curve_visual_diff failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = str(full_result.get("status") or "completed")
        overlay_uri = full_result.get("overlay_uri")
        if isinstance(overlay_uri, str) and overlay_uri.startswith("manusift://"):
            ov_bytes = int(full_result.get("overlay_byte_size", 0))
            suppressed += ov_bytes
            handles.append(
                {
                    "uri": overlay_uri,
                    "kind": "image_crop",
                    "sha256": str(full_result.get("overlay_sha256") or ""),
                    "bytes": ov_bytes,
                    "summary": "overlay",
                    "media_type": "image/png",
                }
            )
        compact_payload = {
            "check_id": check_id,
            "adapter": "curve_visual_diff",
            "mode": full_result.get("mode", diff_mode),
            "verdict": verdict_status,
            "metrics": full_result.get("metrics") or {},
            "tolerances": full_result.get("tolerances") or {},
            "dimensions": full_result.get("dimensions"),
            "calibration": full_result.get("calibration"),
            "overlay_uri": overlay_uri,
            "overlay_sha256": full_result.get("overlay_sha256"),
        }

    # 11. Phase 3 worker-delegated wetlab_protocol_lint (wetlab_static_lint_only)
    elif eff_adapter == "wetlab_protocol_lint":
        protocol_source = p.get("protocol_source")
        if protocol_source is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=(
                    "wetlab_protocol_lint requires params.protocol_source "
                    "(Autoprotocol/LabOP/Protocols.io dict, prose text, or file path)."
                ),
                payload={
                    "error": {
                        "code": "UNSUPPORTED_INPUT",
                        "message": "params.protocol_source is required",
                    }
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        worker_params = {
            "protocol_source": protocol_source,
            "protocol_format": str(p.get("protocol_format", "auto")),
            "dilutions": p.get("dilutions"),
            "molarity_recipes": p.get("molarity_recipes"),
            "allow_network": bool(p.get("allow_network", False)),
        }
        wres = await ctx.worker_manager.run_command("lint-wetlab", worker_params, timeout_s=120.0)
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="verify_run",
                status="failed_deterministic",
                summary_text=f"wetlab_protocol_lint failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        full_result = dict(wres.result)
        verdict_status = str(full_result.get("status") or "completed")
        escalations = list(full_result.get("escalations") or ())
        stoich = dict(full_result.get("stoichiometry") or {})
        chklist = dict(full_result.get("reporting_checklist") or {})
        compact_payload = {
            "check_id": check_id,
            "adapter": "wetlab_protocol_lint",
            "verifiability_class": str(
                full_result.get("verifiability_class") or "wetlab_static_lint_only"
            ),
            "protocol_format": full_result.get("protocol_format"),
            "verdict": verdict_status,
            "summary": full_result.get("summary") or {},
            "findings": [
                {
                    "code": f.get("code"),
                    "severity": f.get("severity"),
                    "anchor": f.get("anchor"),
                    "message": str(f.get("message") or "")[:160],
                }
                for f in (full_result.get("findings") or ())[:10]
                if isinstance(f, Mapping)
            ],
            "stoichiometry": {
                "backend": stoich.get("backend"),
                "dilutions": list(stoich.get("dilutions") or ())[:5],
                "molarity_recipes": list(stoich.get("molarity_recipes") or ())[:5],
            },
            "reporting_checklist": {
                "checklist_score": chklist.get("checklist_score"),
                "present_items": list(chklist.get("present_items") or ()),
                "missing_items": list(chklist.get("missing_items") or ()),
            },
            "blocker_certificate": full_result.get("blocker_certificate"),
            "blockers": list(full_result.get("blockers") or ())[:2],
        }

    receipt_handle = ctx.store_json_artifact(
        {
            "check_id": check_id,
            "bundle_id": eff_bundle,
            "run_id": run_id,
            "claim_id": claim_id,
            "adapter": eff_adapter,
            "verdict": verdict_status,
            "decision_log_id": decision_log_id,
            "result": full_result,
        },
        kind="receipt",
        summary="receipt",
    )
    handles.append(receipt_handle)
    suppressed += receipt_handle["bytes"]
    compact_payload["receipt_uri"] = receipt_handle["uri"]

    eff_claim_id = (
        claim_id.strip() if isinstance(claim_id, str) and claim_id.strip() else f"claim:{check_id}"
    )
    ctx.state_db.record_ledger_check(
        check_id=check_id,
        bundle_id=eff_bundle,
        claim_id=claim_id,
        verifier=eff_adapter,
        status=verdict_status,
        payload={
            "run_id": run_id,
            "decision_log_id": decision_log_id,
            "receipt_sha256": receipt_handle["sha256"],
            "receipt_uri": receipt_handle["uri"],
            "escalations": escalations,
            "summary": compact_payload,
        },
    )

    if bundle_id is not None and bundle_id.strip() and bundle_id != "unbound":
        target_ids: list[str] = []
        if isinstance(prov_target_ids, list):
            target_ids.extend(str(t) for t in prov_target_ids if str(t).strip())
        if p.get("table_id"):
            target_ids.append(str(p["table_id"]))
        elif compact_payload.get("table_id"):
            target_ids.append(str(compact_payload["table_id"]))
        if eff_adapter == "equation_symbolic_dim":
            for eq in p.get("equations") or ():
                if isinstance(eq, Mapping) and eq.get("id"):
                    target_ids.append(str(eq["id"]))

        eff_env_digest: str | None = (
            str(prov_env_digest).strip()
            if isinstance(prov_env_digest, str) and prov_env_digest.strip()
            else None
        )
        if eff_env_digest is None and run_id is not None:
            run_rec = ctx.state_db.get_run(run_id)
            if run_rec is not None:
                raw_ed = (run_rec.get("telemetry") or {}).get("env_digest")
                if isinstance(raw_ed, str) and raw_ed.strip():
                    eff_env_digest = raw_ed.strip()
        if eff_env_digest is None:
            builds = ctx.state_db.list_env_builds(bundle_id=bundle_id, limit=1)
            if builds:
                eff_env_digest = str(builds[0]["env_digest"])

        artifact_ids = (
            [str(a) for a in prov_artifact_ids if str(a).strip()]
            if isinstance(prov_artifact_ids, list)
            else []
        )
        blocker_codes: list[str] = []
        bc = full_result.get("blocker_certificate")
        if isinstance(bc, Mapping) and bc.get("blocker_code"):
            blocker_codes.append(str(bc["blocker_code"]))
        for b_item in full_result.get("blockers") or ():
            if isinstance(b_item, Mapping) and b_item.get("blocker_code"):
                blocker_codes.append(str(b_item["blocker_code"]))

        ctx.graph.record_claim_verification(
            bundle_id,
            claim_id=eff_claim_id,
            target_ids=target_ids,
            run_id=run_id,
            env_digest=eff_env_digest,
            artifact_ids=artifact_ids,
            check_id=check_id,
            verifier=eff_adapter,
            status=verdict_status,
            decision_log_ids=decisions,
            blocker_codes=blocker_codes,
        )
        compact_payload["claim_id"] = eff_claim_id

    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = f"{eff_adapter} {verdict_status}"
    if escalations:
        summary += f" esc={len(escalations)}"

    return build_dual_channel_result(
        tool="verify_run",
        status="ok",
        summary_text=summary,
        payload=compact_payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={eff_adapter: "0.4.0"},
        decision_log_ids=decisions,
        handles=handles,
        escalations=escalations,
        wall_ms=wall_ms,
        cache_hit=False,
        raw_bytes_suppressed=suppressed,
        parse_calls=0,
        default_override_tool="verify_run",
        default_impact_scope=f"verify_run({eff_adapter}) tolerance/unit interpretation",
    )


async def handle_ledger_report(
    ctx: ManuSiftContext,
    *,
    bundle_id: str,
    format: str = "summary",
    claim_id: str | None = None,
    impact_node_id: str | None = None,
    include_graph: bool = False,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #11: Compute L0-L5 tier, BlockerCertificates, ACM badges, provenance lineage & CAS receipt."""
    t0 = time.perf_counter()
    manifest = ctx.ir_store.load_manifest(bundle_id)
    if manifest is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="ledger_report",
            status="failed_deterministic",
            summary_text=f"Bundle not found: {bundle_id}.",
            payload={
                "error": {"code": "BUNDLE_NOT_FOUND", "message": f"Unknown bundle {bundle_id}"}
            },
            wall_ms=wall_ms,
        )

    checks = ctx.state_db.list_ledger_checks(bundle_id, limit=500)
    runs = ctx.state_db.list_runs(bundle_id=bundle_id, limit=200)
    resolve_meta = ctx.cache_get_json("artifacts_resolve", bundle_id) or {}
    env_meta = ctx.cache_get_json("env_plan_bundle", bundle_id) or {}

    meta = dict(manifest.get("metadata") or {})
    ingest_cov = dict(meta.get("coverage") or {})

    blockers: list[BlockerCertificate] = []
    seen_blocker_codes: set[str] = set()
    for raw_b in [*(ingest_cov.get("blockers") or ()), *(resolve_meta.get("blockers") or ())]:
        if isinstance(raw_b, Mapping) and raw_b.get("blocker_code"):
            code = str(raw_b["blocker_code"])
            if code not in seen_blocker_codes:
                seen_blocker_codes.add(code)
                blockers.append(BlockerCertificate.from_dict(raw_b))

    trunc_events: list[TruncationEvent] = [
        TruncationEvent.from_dict(ev)
        for ev in (ingest_cov.get("truncation_events") or ())
        if isinstance(ev, Mapping)
    ]

    decision_ids: set[str] = set()
    check_counts = {"total": len(checks), "passed": 0, "failed": 0, "escalated": 0, "flagged": 0}
    verifiers_run: set[str] = set()
    has_l1_check = False
    has_l4_table_match = False

    for chk in checks:
        verifiers_run.add(chk["verifier"])
        st = chk["status"]
        chk_payload = dict(chk.get("payload") or {})
        if chk_payload.get("decision_log_id"):
            decision_ids.add(str(chk_payload["decision_log_id"]))

        if st in (
            "reproduced_exact",
            "reproduced_within_tol",
            "completed",
            "static_audit_clean",
            "static_lint_clean",
            "directionally_consistent",
        ):
            check_counts["passed"] += 1
        elif st == "escalated":
            check_counts["escalated"] += 1
        elif st == "flagged":
            check_counts["flagged"] += 1
        else:
            check_counts["failed"] += 1

        if chk["verifier"] == "wetlab_protocol_lint":
            chk_summary = dict(chk_payload.get("summary") or {})
            raw_bc = chk_summary.get("blocker_certificate")
            if isinstance(raw_bc, Mapping) and raw_bc.get("blocker_code"):
                bcode = str(raw_bc["blocker_code"])
                if bcode not in seen_blocker_codes:
                    seen_blocker_codes.add(bcode)
                    blockers.append(BlockerCertificate.from_dict(raw_bc))

        if chk["verifier"] in (
            "stat_recompute",
            "doc_stats",
            "xlsx_eval",
            "bio_reagents",
            "pdf_security",
            "equation_symbolic_dim",
            "formal_proof_check",
            "wetlab_protocol_lint",
        ):
            has_l1_check = True
        if chk["verifier"] in (
            "table_numeric_diff",
            "curve_visual_diff",
            "formal_proof_check",
        ) and st in (
            "reproduced_exact",
            "reproduced_within_tol",
        ):
            has_l4_table_match = True

    successful_runs = 0
    failed_runs = 0
    has_full_run = False
    for r in runs:
        tel = dict(r.get("telemetry") or {})
        if tel.get("decision_log_id"):
            decision_ids.add(str(tel["decision_log_id"]))
        if r.get("exit_code") == 0:
            successful_runs += 1
            if tel.get("profile") in ("standard_repro", "formal_proof", "heavy_gpu_offload"):
                has_full_run = True
        elif r.get("exit_code") is not None:
            failed_runs += 1

    # Compute L_max ceiling & achieved tier deterministically.
    ceiling = ReproducibilityTier.L4_FULL_REPRODUCED
    for b in blockers:
        ceiling = min_tier(ceiling, b.ceiling_tier)

    achieved = ReproducibilityTier.L0_EPISTEMIC_AUDIT
    if has_l1_check or manifest.get("text_block_count", 0) > 0:
        achieved = ReproducibilityTier.L1_INTERNAL_CONSISTENCY
    if env_meta:
        achieved = ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN
    if successful_runs > 0:
        achieved = ReproducibilityTier.L3_PROXY_DOWNSCALED
    if (
        check_counts["failed"] == 0
        and check_counts["escalated"] == 0
        and (has_l4_table_match or (has_full_run and check_counts["passed"] > 0))
    ):
        achieved = ReproducibilityTier.L4_FULL_REPRODUCED
    achieved = min_tier(achieved, ceiling)

    checked_modalities = sorted(
        {*(ingest_cov.get("checked_modalities") or ()), *verifiers_run}
        | ({"env_plan"} if env_meta else set())
        | ({"run_execute"} if runs else set())
    )
    missing_modalities: list[str] = []
    if check_counts["escalated"] > 0:
        missing_modalities.append("unresolved_escalations")
    if failed_runs > 0 and successful_runs == 0:
        missing_modalities.append("successful_execution_run")

    coverage = evaluate_coverage(
        checked_modalities=checked_modalities,
        missing_modalities=missing_modalities,
        requested_tier=ceiling,
        achieved_tier=achieved,
        truncation_events=trunc_events,
        blockers=blockers,
        checks_executed=check_counts["total"] + len(runs),
        checks_failed=check_counts["failed"] + check_counts["flagged"],
    )

    gap_attribution = {
        "author_artifact": sum(1 for b in blockers if b.owner == "author_artifact"),
        "environment": sum(1 for b in blockers if b.owner == "environment")
        + (1 if failed_runs and not successful_runs else 0),
        "policy_gate": sum(1 for b in blockers if b.owner == "policy_gate"),
        "compute_budget": sum(1 for b in blockers if b.owner == "compute_budget"),
    }

    acm_badges = {
        "artifacts_available": bool(
            resolve_meta.get("has_code_repo") or resolve_meta.get("has_data_repo")
        ),
        "artifacts_evaluated_functional": bool(
            successful_runs > 0 and check_counts["flagged"] == 0
        ),
        "results_reproduced": bool(
            achieved == ReproducibilityTier.L4_FULL_REPRODUCED and coverage.can_claim_verified_match
        ),
    }

    full_claim_lineage: dict[str, Any] | None = None
    compact_claim_lineage: dict[str, Any] | None = None
    if claim_id is not None and claim_id.strip():
        full_claim_lineage = ctx.graph.trace_claim_lineage(bundle_id, claim_id.strip())
        compact_claim_lineage = {
            "claim_id": full_claim_lineage["claim_id"],
            "found": full_claim_lineage["found"],
            "complete_chain": full_claim_lineage["complete_chain"],
            "paper_id": (
                full_claim_lineage["paper"]["node_id"] if full_claim_lineage["paper"] else None
            ),
            "target_ids": [n["node_id"] for n in full_claim_lineage["targets"][:8]],
            "artifact_ids": [n["node_id"] for n in full_claim_lineage["artifacts"][:8]],
            "env_build_ids": [n["node_id"] for n in full_claim_lineage["env_builds"][:8]],
            "execution_run_ids": [n["node_id"] for n in full_claim_lineage["execution_runs"][:8]],
            "verification_checks": [
                {
                    "check_id": n["node_id"],
                    "verifier": (n.get("payload") or {}).get("verifier"),
                    "status": (n.get("payload") or {}).get("status"),
                }
                for n in full_claim_lineage["verification_checks"][:8]
            ],
            "decision_override_ids": [
                n["node_id"] for n in full_claim_lineage["decision_overrides"][:8]
            ],
            "blocker_codes": [n["label"] for n in full_claim_lineage["blockers"][:8]],
            "node_count": len(full_claim_lineage["nodes"]),
            "edge_count": len(full_claim_lineage["edges"]),
        }

    full_artifact_impact: dict[str, Any] | None = None
    compact_artifact_impact: dict[str, Any] | None = None
    if impact_node_id is not None and impact_node_id.strip():
        full_artifact_impact = ctx.graph.trace_artifact_impact(bundle_id, impact_node_id.strip())
        compact_artifact_impact = {
            "start_node_id": full_artifact_impact["start_node_id"],
            "found": full_artifact_impact["found"],
            "start_kind": (
                full_artifact_impact["start_node"]["node_kind"]
                if full_artifact_impact["start_node"]
                else None
            ),
            "affected_count": full_artifact_impact["affected_count"],
            "affected_node_ids": full_artifact_impact["affected_node_ids"][:16],
            "claim_ids": [n["node_id"] for n in full_artifact_impact["claims"][:8]],
            "target_ids": [n["node_id"] for n in full_artifact_impact["targets"][:8]],
            "env_build_ids": [n["node_id"] for n in full_artifact_impact["env_builds"][:8]],
            "execution_run_ids": [n["node_id"] for n in full_artifact_impact["execution_runs"][:8]],
            "verification_check_ids": [
                n["node_id"] for n in full_artifact_impact["verification_checks"][:8]
            ],
            "edge_count": len(full_artifact_impact["edges"]),
        }

    graph_uri = f"manusift://graph/{bundle_id}/claims"
    full_graph_snapshot: dict[str, Any] | None = None
    compact_graph_summary: dict[str, Any] | None = None
    if include_graph:
        full_graph_snapshot = ctx.graph.export_graph_snapshot(bundle_id, limit=200)
        kind_counts: dict[str, int] = {}
        for node in full_graph_snapshot["nodes"]:
            nk = str(node.get("node_kind") or "unknown")
            kind_counts[nk] = kind_counts.get(nk, 0) + 1
        compact_graph_summary = {
            "bundle_id": bundle_id,
            "node_count": full_graph_snapshot["node_count"],
            "edge_count": full_graph_snapshot["edge_count"],
            "total_nodes": full_graph_snapshot["total_nodes"],
            "total_edges": full_graph_snapshot["total_edges"],
            "truncated": full_graph_snapshot["truncated"],
            "node_counts_by_kind": dict(sorted(kind_counts.items())),
            "graph_uri": graph_uri,
        }

    full_receipt: dict[str, Any] = {
        "bundle_id": bundle_id,
        "title": manifest.get("title", ""),
        "achieved_tier": achieved.value,
        "ceiling_tier": ceiling.value,
        "coverage": coverage.to_dict(),
        "acm_badges": acm_badges,
        "gap_attribution": gap_attribution,
        "blockers": [b.to_dict() for b in blockers],
        "decision_log_ids": sorted(decision_ids),
        "check_counts": check_counts,
        "run_counts": {"total": len(runs), "succeeded": successful_runs, "failed": failed_runs},
        "verifiers_executed": sorted(verifiers_run),
        "checks": checks
        if format == "full_links"
        else [
            {"check_id": c["check_id"], "verifier": c["verifier"], "status": c["status"]}
            for c in checks
        ],
    }
    if full_claim_lineage is not None:
        full_receipt["claim_lineage"] = full_claim_lineage
    if full_artifact_impact is not None:
        full_receipt["artifact_impact"] = full_artifact_impact
    if full_graph_snapshot is not None:
        full_receipt["provenance_graph"] = full_graph_snapshot

    receipt_handle = ctx.store_json_artifact(
        full_receipt,
        kind="receipt",
        summary="receipt",
    )
    ledger_id = f"ldgr_{receipt_handle['sha256'][:12]}"
    receipt_ref = {
        "ledger_id": ledger_id,
        "bundle_id": bundle_id,
        "sha256": receipt_handle["sha256"],
    }
    ctx.cache_set_json("ledger_receipt", ledger_id, receipt_ref)
    ctx.cache_set_json("ledger_latest", bundle_id, receipt_ref)

    ledger_uri = f"manusift://ledger/{ledger_id}/report"
    chk_compact: dict[str, int] = {"total": check_counts["total"]}
    for ck in ("passed", "failed", "escalated", "flagged"):
        if check_counts[ck] > 0:
            chk_compact[ck] = check_counts[ck]
    run_compact: dict[str, int] = {"total": len(runs)}
    if successful_runs > 0:
        run_compact["succeeded"] = successful_runs
    if failed_runs > 0:
        run_compact["failed"] = failed_runs

    payload: dict[str, Any] = {
        "ledger_id": ledger_id,
        "bundle_id": bundle_id,
        "achieved_tier": achieved.value,
        "ceiling_tier": ceiling.value,
        "receipt_uri": receipt_handle["uri"],
        "ledger_uri": ledger_uri,
        "graph_uri": graph_uri,
    }
    if check_counts["total"] > 0:
        payload["check_counts"] = chk_compact
    if runs:
        payload["run_counts"] = run_compact
    if coverage.can_claim_verified_match:
        payload["can_claim_verified_match"] = True
    earned_badges = {k: True for k, v in acm_badges.items() if v}
    if earned_badges:
        payload["acm_badges"] = earned_badges
    nonzero_gaps = {k: v for k, v in gap_attribution.items() if v > 0}
    if nonzero_gaps:
        payload["gap_attribution"] = nonzero_gaps
    if blockers:
        payload["blocker_count"] = len(blockers)
        payload["blockers"] = [b.to_dict() for b in blockers[:4]]
    if decision_ids:
        payload["decision_log_ids"] = sorted(decision_ids)
    if compact_claim_lineage is not None:
        payload["claim_lineage"] = compact_claim_lineage
    if compact_artifact_impact is not None:
        payload["artifact_impact"] = compact_artifact_impact
    if compact_graph_summary is not None:
        payload["provenance_graph"] = compact_graph_summary

    ledger_handles: list[dict[str, Any]] = [
        {
            "uri": ledger_uri,
            "kind": "receipt",
            "sha256": receipt_handle["sha256"],
            "bytes": receipt_handle["bytes"],
            "summary": "ledger",
            "media_type": "application/json",
        },
    ]
    has_graph_query = (
        compact_claim_lineage is not None
        or compact_artifact_impact is not None
        or compact_graph_summary is not None
    )
    if has_graph_query:
        ledger_handles.append(
            {
                "uri": graph_uri,
                "kind": "receipt",
                "sha256": "",
                "bytes": 0,
                "summary": "graph",
                "media_type": "application/json",
            }
        )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    ledger_adapters = {"ledger_report": "0.4.0"}
    if has_graph_query:
        ledger_adapters["provenance_graph"] = "0.4.0"
    return build_dual_channel_result(
        tool="ledger_report",
        status="ok",
        summary_text=f"{ledger_id} {achieved.value[:2]}/{ceiling.value[:2]}",
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions=ledger_adapters,
        decision_log_ids=sorted(decision_ids),
        handles=ledger_handles,
        wall_ms=wall_ms,
        cache_hit=False,
        raw_bytes_suppressed=receipt_handle["bytes"],
        parse_calls=0,
    )


async def handle_adapter_catalog(
    ctx: ManuSiftContext,
    *,
    kind: str | None = None,
    adapter_id: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #12: Progressive discovery of domain adapters (<5ms, zero schema bloat)."""
    t0 = time.perf_counter()
    if adapter_id is not None and adapter_id.strip():
        spec = get_adapter_spec(adapter_id.strip())
        wall_ms = int((time.perf_counter() - t0) * 1000)
        if spec is None:
            return build_dual_channel_result(
                tool="adapter_catalog",
                status="failed_deterministic",
                summary_text=f"Adapter not found: {adapter_id!r}.",
                payload={
                    "error": {
                        "code": "UNSUPPORTED_INPUT",
                        "message": f"Unknown adapter {adapter_id!r}",
                    }
                },
                wall_ms=wall_ms,
            )
        return build_dual_channel_result(
            tool="adapter_catalog",
            status="ok",
            summary_text=f"adapter {spec['adapter_id']} ({spec['status']})",
            payload={"mode": "detail", "adapter": spec},
            cas=ctx.cas,
            adapter_versions={"adapter_catalog": "0.4.0"},
            wall_ms=wall_ms,
            cache_hit=True,
            parse_calls=0,
        )

    items = list_adapters(kind=kind.strip() if kind else None)
    wall_ms = int((time.perf_counter() - t0) * 1000)
    return build_dual_channel_result(
        tool="adapter_catalog",
        status="ok",
        summary_text=f"adapters {len(items)}",
        payload={"mode": "index", "kind_filter": kind, "count": len(items), "adapters": items},
        cas=ctx.cas,
        adapter_versions={"adapter_catalog": "0.4.0"},
        wall_ms=wall_ms,
        cache_hit=True,
        parse_calls=0,
    )


__all__ = [
    "handle_adapter_catalog",
    "handle_ledger_report",
    "handle_verify_run",
]
