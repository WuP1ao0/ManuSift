"""MCP Tools #13-#15: Hardened CAS fetch, time-travel env build, and path-jailed RO-Crate export.

Strictly zero heavy imports (Layer 3 -> Layer 2b ``manusift_sandbox`` + Layer 2
``manusift_runtime`` + Layer 0 ``manusift_primitives``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
from manusift_primitives.cas import atomic_write_bytes
from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.escalation import EscalationCode
from manusift_primitives.path_utils import (
    coerce_concrete_path,
    existing_dir_path,
    existing_file_path,
)
from manusift_sandbox.exporter import (
    SUPPORTED_EXPORT_FORMATS,
    PathJailError,
    build_bco_skeleton,
    export_cas_bundle,
    resolve_jailed_export_path,
)
from manusift_sandbox.fetcher import (
    FetchSecurityError,
    SandboxSecurityError,
    fetch_artifact_to_cas,
    validate_fetch_url,
)
from manusift_sandbox.registries import (
    REGISTRY_SPECS,
    classify_artifact_ref,
    resolve_registry_artifact,
)
from manusift_sandbox.time_travel import build_time_travel_env, plan_time_travel_env

from .context import ManuSiftContext
from .envelope import ManuSiftMcpResponse, build_dual_channel_result

_DATA_ARTIFACT_KINDS: frozenset[str] = frozenset(
    {
        "data_repo",
        "data_code_archive",
        "dataset",
        "model_or_data_repo",
        "model_weights",
        "bio_accession",
        "genomics_dataset",
        "structure_dataset",
        "materials_dataset",
    }
)


def _fallback_classify_extra(raw: str) -> tuple[str, str]:
    low = raw.strip().lower()
    if low.startswith("rrid:"):
        return "reagent_rrid", "rrid"
    if re.match(r"^pxd\d+$", low):
        return "bio_accession", "proteomexchange"
    if re.match(r"^nct\d+", low):
        return "trial_registry", "clinicaltrials"
    if "bitbucket.org" in low:
        return "code_repo", "bitbucket"
    if "codeocean.com" in low:
        return "code_repo", "codeocean"
    if low.startswith(("http://", "https://")):
        return "url", "url"
    return "identifier", "unknown"


def _merge_env_build_record(rec: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(rec, Mapping):
        return None
    spec = dict(rec.get("spec") or {})
    uris = dict(rec.get("uris") or {}) if isinstance(rec.get("uris"), Mapping) else {}
    merged: dict[str, Any] = {
        **spec,
        **uris,
        "env_digest": rec.get("env_digest") or spec.get("env_digest"),
        "backend": rec.get("backend") or spec.get("backend"),
        "anchor_date": rec.get("anchor_date") or spec.get("anchor_date"),
    }
    return merged


def load_export_metadata(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None = None,
    ledger_id: str | None = None,
    env_digest: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
    """Assemble bundle metadata, ledger receipt, env spec & CAS artifact entries from StateDB."""
    resolved_bundle_id = bundle_id
    ledger_receipt_ref: dict[str, Any] | None = None

    if ledger_id:
        ledger_receipt_ref = ctx.cache_get_json("ledger_receipt", ledger_id) or ctx.cache_get_json(
            "ledger_latest", ledger_id
        )
        if ledger_receipt_ref and not resolved_bundle_id:
            bid = ledger_receipt_ref.get("bundle_id")
            if isinstance(bid, str) and bid:
                resolved_bundle_id = bid
        if not resolved_bundle_id and (
            ctx.ir_store.load_manifest(ledger_id) is not None
            or ctx.state_db.get_bundle(ledger_id) is not None
        ):
            resolved_bundle_id = ledger_id
    elif resolved_bundle_id:
        ledger_receipt_ref = ctx.cache_get_json("ledger_latest", resolved_bundle_id)

    bundle_meta: dict[str, Any] = {}
    if resolved_bundle_id:
        manifest = ctx.ir_store.load_manifest(resolved_bundle_id)
        db_bundle = ctx.state_db.get_bundle(resolved_bundle_id)
        meta = dict((manifest or {}).get("metadata") or {})
        bundle_meta = {
            "bundle_id": resolved_bundle_id,
            "title": str(
                (manifest or {}).get("title")
                or (db_bundle or {}).get("title")
                or meta.get("title")
                or ""
            ),
            "pub_date": str(
                (manifest or {}).get("pub_date")
                or (db_bundle or {}).get("pub_date")
                or meta.get("pub_date")
                or ""
            ),
            "doi": str(meta.get("doi") or ""),
            "primary_path": str(meta.get("primary_path") or ""),
            "primary_sha256": str(
                (manifest or {}).get("doc_hash") or (db_bundle or {}).get("doc_hash") or ""
            ),
            "license": str(meta.get("license_url") or meta.get("license") or ""),
        }
        # Strip empty license so build_ro_crate_manifest applies its default SPDX URL cleanly.
        if not bundle_meta["license"]:
            bundle_meta.pop("license", None)

    ledger: dict[str, Any] = {}
    artifact_entries: list[dict[str, Any]] = []
    if ledger_receipt_ref is not None:
        lsha = ledger_receipt_ref.get("sha256")
        if isinstance(lsha, str) and lsha and ctx.cas.has_blob(lsha):
            raw_l = ctx.cas.get_bytes(lsha)
            loaded_l = json.loads(raw_l.decode("utf-8"))
            if isinstance(loaded_l, dict):
                ledger = loaded_l
            artifact_entries.append(
                {
                    "rel_path": "ledger.json",
                    "sha256": lsha,
                    "bytes": len(raw_l),
                    "mime_type": "application/json",
                }
            )

    if not ledger and resolved_bundle_id:
        checks = ctx.state_db.list_ledger_checks(resolved_bundle_id, limit=200)
        runs = ctx.state_db.list_runs(bundle_id=resolved_bundle_id, limit=100)
        passed = sum(
            1
            for c in checks
            if c.get("status")
            in ("reproduced_exact", "reproduced_within_tol", "completed", "static_audit_clean")
        )
        failed = sum(
            1 for c in checks if c.get("status") in ("discrepant", "failed_to_execute", "flagged")
        )
        ledger = {
            "bundle_id": resolved_bundle_id,
            "achieved_tier": (
                "L3_PROXY_DOWNSCALED"
                if any(r.get("exit_code") == 0 for r in runs)
                else "L1_INTERNAL_CONSISTENCY"
            ),
            "ceiling_tier": "L4_FULL_REPRODUCED",
            "verdict": "reproduced_exact" if (passed > 0 and failed == 0) else "recorded",
            "checks": [
                {
                    "check_id": c["check_id"],
                    "category": c["verifier"],
                    "status": c["status"],
                    "summary": f"{c['verifier']}: {c['status']}",
                }
                for c in checks
            ],
            "blockers": [],
        }

    env_spec: dict[str, Any] | None = None
    if env_digest:
        env_spec = _merge_env_build_record(ctx.state_db.get_env_build(env_digest))
    elif resolved_bundle_id:
        builds = ctx.state_db.list_env_builds(bundle_id=resolved_bundle_id, limit=1)
        if builds:
            env_spec = _merge_env_build_record(builds[0])

    if env_spec:
        for rel_name, sha_key, mime in (
            ("env/lockfile.txt", "lockfile_sha256", "text/plain"),
            ("env/Dockerfile", "dockerfile_sha256", "text/plain"),
            ("env/Apptainer.def", "apptainer_sha256", "text/plain"),
            ("env/sbom.json", "sbom_sha256", "application/json"),
        ):
            bsha = env_spec.get(sha_key)
            if isinstance(bsha, str) and bsha and ctx.cas.has_blob(bsha):
                raw_b = ctx.cas.get_bytes(bsha)
                artifact_entries.append(
                    {
                        "rel_path": rel_name,
                        "sha256": bsha,
                        "bytes": len(raw_b),
                        "mime_type": mime,
                    }
                )

    return bundle_meta, ledger, env_spec, artifact_entries


async def handle_artifacts_fetch(
    ctx: ManuSiftContext,
    *,
    url_or_ref: str,
    expected_sha256: str | None = None,
    max_bytes_budget: int = 524_288_000,
    allowed_domains: Sequence[str] | None = None,
    unpack: bool = False,
    allow_network: bool = True,
    bundle_id: str | None = None,
    http_client: Any = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #13: Security-hardened allowlisted CAS fetcher with SSRF, NDA, zip-bomb & pickle guards."""
    t0 = time.perf_counter()
    raw_ref = str(url_or_ref or "").strip()
    job_id = f"job_{uuid.uuid4().hex[:12]}"

    if not raw_ref:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status="failed_deterministic",
            summary_text="artifacts_fetch requires a non-empty url_or_ref.",
            payload={"error": {"code": "E_FETCH_INVALID_URL", "message": "url_or_ref is empty"}},
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    classified = classify_artifact_ref(raw_ref)

    # Hard fail-closed NDA/DUA gate (ICPSR, MIMIC/PhysioNet, dbGaP, request-only)
    if classified.get("access_tier") == "dua_nda_restricted":
        blocker = classified.get("blocker_certificate")
        ctx.state_db.create_job(
            job_id=job_id,
            kind="artifacts_fetch",
            status="failed",
            stage="blocked_nda",
            ref_id=str(classified.get("canonical_id") or raw_ref),
            telemetry={"url_or_ref": raw_ref, "registry": classified["registry"]},
        )
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="blocked_nda",
            error={"code": "E_POLICY_NDA_REQUIRED", "message": "Restricted/NDA dataset blocked"},
            finished=True,
        )
        esc = {
            "code": EscalationCode.EXTERNAL_DATA_BLOCKED.value,
            "severity": "blocking",
            "blocking": True,
            "question": (
                f"Artifact {classified.get('canonical_id') or raw_ref!r} ({classified['registry']}) "
                "requires explicit DUA/NDA provisioning. Supply local path or cap at L2?"
            ),
            "candidates": [
                {
                    "candidate_id": "supply_local_path",
                    "value": {"action": "provide_local_dataset"},
                    "rationale": "User downloads dataset under institutional DUA and mounts locally.",
                    "provenance_refs": [raw_ref],
                },
                {
                    "candidate_id": "cap_at_l2",
                    "value": {"ceiling_tier": "L2_HERMETIC_BUILD_DRYRUN"},
                    "rationale": "Record E_POLICY_NDA_REQUIRED BlockerCertificate and stop fetching.",
                    "provenance_refs": [raw_ref],
                },
            ],
            "evidence": [{"ref": classified["registry"], "excerpt": raw_ref[:240]}],
            "impact_scope": "artifacts_fetch restricted data acquisition",
            "next_override_param": {
                "tool": "paper_ingest",
                "arg_patch": {"companion_paths": ["<local_authorized_dataset_path>"]},
            },
        }
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status="blocked_external",
            summary_text=(
                f"Blocked fetch for restricted {classified['registry']} artifact "
                f"({classified.get('canonical_id')}): E_POLICY_NDA_REQUIRED."
            ),
            payload={
                "job_id": job_id,
                "url_or_ref": raw_ref,
                "registry": classified["registry"],
                "canonical_id": classified["canonical_id"],
                "access_tier": "dua_nda_restricted",
                "error_code": "E_POLICY_NDA_REQUIRED",
                "blocker_certificate": blocker,
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_hardened_fetcher": "0.4.0"},
            escalations=[esc],
            wall_ms=wall_ms,
        )

    target_url = (
        raw_ref
        if "://" in raw_ref
        else str(classified.get("source_url") or classified.get("api_url") or raw_ref)
    )

    try:
        validate_fetch_url(target_url, allowed_domains=allowed_domains)
    except FetchSecurityError as exc:
        ctx.state_db.create_job(
            job_id=job_id,
            kind="artifacts_fetch",
            status="failed",
            stage="blocked_security",
            ref_id=target_url,
            telemetry={"url": target_url, "registry": classified["registry"]},
        )
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="blocked_security",
            error={"code": exc.error_code, "message": str(exc)},
            finished=True,
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status="failed_deterministic",
            summary_text=f"Blocked fetch URL ({exc.error_code}): {exc}",
            payload={
                "job_id": job_id,
                "url": target_url,
                "registry": classified["registry"],
                "error": {
                    "code": exc.error_code,
                    "message": str(exc),
                    "details": exc.details,
                },
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_hardened_fetcher": "0.4.0"},
            wall_ms=wall_ms,
        )

    ctx.state_db.create_job(
        job_id=job_id,
        kind="artifacts_fetch",
        status="running",
        stage="fetching",
        ref_id=target_url,
        telemetry={"url": target_url, "registry": classified["registry"], "bundle_id": bundle_id},
    )

    try:
        if http_client is not None:
            fetch_res = fetch_artifact_to_cas(
                target_url,
                ctx.cas,
                expected_sha256=expected_sha256,
                max_bytes_budget=int(max_bytes_budget),
                allowed_domains=allowed_domains,
                allow_network=bool(allow_network),
                unpack=bool(unpack),
                http_client=http_client,
            )
        else:
            fetch_res = await asyncio.to_thread(
                fetch_artifact_to_cas,
                target_url,
                ctx.cas,
                expected_sha256=expected_sha256,
                max_bytes_budget=int(max_bytes_budget),
                allowed_domains=allowed_domains,
                allow_network=bool(allow_network),
                unpack=bool(unpack),
            )
    except SandboxSecurityError as exc:
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="security_error",
            error={"code": exc.error_code, "message": str(exc)},
            finished=True,
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status="failed_deterministic",
            summary_text=f"Artifact fetch rejected ({exc.error_code}): {exc}",
            payload={
                "job_id": job_id,
                "url": target_url,
                "registry": classified["registry"],
                "error": {"code": exc.error_code, "message": str(exc), "details": exc.details},
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_hardened_fetcher": "0.4.0"},
            wall_ms=wall_ms,
        )
    except (ValueError, httpx.HTTPError) as exc:
        err_code = "E_FETCH_HTTP_ERROR" if isinstance(exc, httpx.HTTPError) else "UNSUPPORTED_INPUT"
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="failed",
            error={"code": err_code, "message": str(exc)},
            finished=True,
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status="failed_deterministic",
            summary_text=f"Artifact fetch failed ({err_code}): {exc}",
            payload={
                "job_id": job_id,
                "url": target_url,
                "error": {"code": err_code, "message": str(exc)},
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_hardened_fetcher": "0.4.0"},
            wall_ms=wall_ms,
        )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    sec_report = dict(fetch_res.get("security_report") or {})
    handles: list[dict[str, Any]] = []
    if fetch_res.get("cas_uri") and fetch_res.get("sha256"):
        raw_h = dict(fetch_res.get("handle") or {})
        handles.append(
            {
                "uri": str(fetch_res["cas_uri"]),
                "kind": "data_profile",
                "sha256": str(fetch_res["sha256"]),
                "bytes": int(fetch_res.get("bytes", 0)),
                "summary": str(raw_h.get("title") or f"Fetched artifact ({fetch_res['bytes']} B)"),
                "media_type": str(raw_h.get("media_type") or "application/octet-stream"),
            }
        )

    if not fetch_res.get("ok"):
        err_code = str(fetch_res.get("error_code") or "E_FETCH_BLOCKED")
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="blocked",
            ref_id=str(fetch_res.get("sha256") or target_url),
            telemetry={"url": target_url, "security_report": sec_report},
            error={"code": err_code, "message": f"Fetch blocked: {err_code}"},
            finished=True,
        )
        out_status = (
            "blocked_external"
            if err_code == "E_POLICY_NETWORK_DISABLED"
            else "failed_deterministic"
        )
        return build_dual_channel_result(
            tool="artifacts_fetch",
            status=out_status,
            summary_text=f"Fetch blocked ({err_code}) for {target_url}.",
            payload={
                "job_id": job_id,
                "url": str(fetch_res.get("url") or target_url),
                "registry": classified["registry"],
                "error_code": err_code,
                "sha256": fetch_res.get("sha256"),
                "cas_uri": fetch_res.get("cas_uri"),
                "bytes": int(fetch_res.get("bytes", 0)),
                "security_report": sec_report,
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_hardened_fetcher": "0.4.0"},
            handles=handles,
            wall_ms=wall_ms,
        )

    unpacked_raw = fetch_res.get("unpacked")
    unpacked_compact: dict[str, Any] | None = None
    if isinstance(unpacked_raw, Mapping):
        members = list(unpacked_raw.get("members") or ())
        unpacked_compact = {
            "files_extracted": int(unpacked_raw.get("files_extracted", 0)),
            "total_bytes": int(unpacked_raw.get("total_bytes", 0)),
            "members_preview": members[:20],
            "truncated": len(members) > 20,
        }

    ctx.state_db.update_job(
        job_id,
        status="succeeded",
        progress_pct=100,
        stage="done",
        ref_id=str(fetch_res["sha256"]),
        telemetry={
            "url": str(fetch_res["url"]),
            "sha256": str(fetch_res["sha256"]),
            "bytes": int(fetch_res["bytes"]),
            "bundle_id": bundle_id,
            "registry": classified["registry"],
        },
        finished=True,
    )
    if bundle_id:
        art_sha = str(fetch_res["sha256"])
        ctx.graph.record_node(
            bundle_id,
            art_sha,
            "artifact",
            label=str(fetch_res["url"]),
            payload={
                "sha256": art_sha,
                "url": str(fetch_res["url"]),
                "registry": classified["registry"],
                "bytes": int(fetch_res["bytes"]),
                "cas_uri": str(fetch_res["cas_uri"]),
            },
        )
        if ctx.state_db.get_provenance_node(bundle_id) is not None:
            ctx.graph.link(bundle_id, bundle_id, art_sha, "USES_ARTIFACT")

    payload: dict[str, Any] = {
        "job_id": job_id,
        "url": str(fetch_res["url"]),
        "registry": classified["registry"],
        "canonical_id": classified["canonical_id"],
        "http_status": int(fetch_res.get("http_status", 200)),
        "sha256": str(fetch_res["sha256"]),
        "bytes": int(fetch_res["bytes"]),
        "cas_uri": str(fetch_res["cas_uri"]),
        "security_report": sec_report,
        "unpacked": unpacked_compact,
    }
    return build_dual_channel_result(
        tool="artifacts_fetch",
        status="ok",
        summary_text=(
            f"Fetched {fetch_res['bytes']} B from {classified['registry']} into "
            f"{fetch_res['cas_uri']} (sha256={fetch_res['sha256'][:12]})."
        ),
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"cas_hardened_fetcher": "0.4.0"},
        handles=handles,
        wall_ms=wall_ms,
        raw_bytes_suppressed=int(fetch_res["bytes"]),
    )


async def handle_env_build(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None = None,
    repo_path: str | None = None,
    pub_date: str | None = None,
    repo_commit_date: str | None = None,
    backend: str = "uv",
    detected_languages: Sequence[str] | None = None,
    lockfiles: Sequence[str] | None = None,
    cuda_required: bool = False,
    execute_solver: bool = False,
    timeout_s: int = 120,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #14: Build date-anchored time-travel lockfile, OCI Dockerfile, Apptainer & SBOM in CAS."""
    t0 = time.perf_counter()
    job_id = f"job_{uuid.uuid4().hex[:12]}"

    resolved_repo = None
    requirements_text: str | None = None
    if repo_path is not None:
        resolved_repo = existing_dir_path(repo_path)
        if resolved_repo is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="env_build",
                status="failed_deterministic",
                summary_text=f"Repository directory does not exist: {repo_path!r}.",
                payload={
                    "error": {"code": "INVALID_PATH", "message": f"Missing repo: {repo_path!r}"}
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        req_file = existing_file_path(resolved_repo / "requirements.txt")
        if req_file is not None:
            requirements_text = req_file.read_text(encoding="utf-8", errors="replace")

    eff_pub_date = pub_date
    if eff_pub_date is None and bundle_id is not None:
        manifest = ctx.ir_store.load_manifest(bundle_id)
        if manifest is not None:
            raw_pd = manifest.get("pub_date") or (manifest.get("metadata") or {}).get("pub_date")
            if isinstance(raw_pd, str) and raw_pd.strip():
                eff_pub_date = raw_pd.strip()

    spec = plan_time_travel_env(
        resolved_repo,
        pub_date=eff_pub_date,
        repo_commit_date=repo_commit_date,
        detected_languages=list(detected_languages) if detected_languages else None,
        lockfiles=list(lockfiles) if lockfiles else None,
        cuda_required=bool(cuda_required),
    )
    policy = dict(spec.get("time_travel_policy") or {})

    ctx.state_db.create_job(
        job_id=job_id,
        kind="env_build",
        status="running",
        stage="building",
        ref_id=str(spec["spec_id"]),
        telemetry={
            "backend": backend,
            "bundle_id": bundle_id,
            "anchor_date": policy.get("anchor_date"),
        },
    )

    built = await asyncio.to_thread(
        build_time_travel_env,
        spec,
        ctx.cas,
        backend=backend,
        execute_solver=bool(execute_solver),
        requirements_text=requirements_text,
        timeout_s=max(5, int(timeout_s)),
    )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    if not built.get("ok"):
        err_code = str(built.get("error_code") or "E_ENV_SOLVE_CONFLICT")
        ctx.state_db.save_env_build(
            env_digest=str(built["env_digest"]),
            bundle_id=bundle_id,
            backend=backend,
            status="failed",
            anchor_date=str(policy.get("anchor_date") or ""),
            spec=spec,
            uris={},
        )
        ctx.state_db.update_job(
            job_id,
            status="failed",
            stage="solve_conflict",
            ref_id=str(built["env_digest"]),
            error={"code": err_code, "message": str(built.get("stderr") or err_code)[:500]},
            finished=True,
        )
        return build_dual_channel_result(
            tool="env_build",
            status="failed_deterministic",
            summary_text=f"Environment solve failed ({err_code}) for {built['env_digest']}.",
            payload={
                "job_id": job_id,
                "env_digest": built["env_digest"],
                "backend": backend,
                "error_code": err_code,
                "stderr": str(built.get("stderr") or "")[:1500],
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"time_travel_uv_pixi": "0.4.0"},
            wall_ms=wall_ms,
        )

    uris_record = {
        "lockfile_uri": built["lockfile_uri"],
        "lockfile_sha256": built["lockfile_sha256"],
        "dockerfile_uri": built["dockerfile_uri"],
        "dockerfile_sha256": built["dockerfile_sha256"],
        "apptainer_uri": built["apptainer_uri"],
        "apptainer_sha256": built["apptainer_sha256"],
        "sbom_uri": built["sbom_uri"],
        "sbom_sha256": built["sbom_sha256"],
    }
    ctx.state_db.save_env_build(
        env_digest=str(built["env_digest"]),
        bundle_id=bundle_id,
        backend=backend,
        status="built",
        anchor_date=str(built["anchor_date"]),
        spec={**spec, "env_digest": built["env_digest"]},
        uris=uris_record,
    )
    if bundle_id:
        env_digest_str = str(built["env_digest"])
        if ctx.state_db.get_provenance_node(bundle_id) is None:
            m_rec = ctx.ir_store.load_manifest(bundle_id)
            ctx.graph.record_node(
                bundle_id,
                bundle_id,
                "paper",
                label=str((m_rec or {}).get("title") or bundle_id),
                payload={"bundle_id": bundle_id},
            )
        ctx.graph.record_node(
            bundle_id,
            env_digest_str,
            "env_build",
            label=f"{backend}:{env_digest_str}",
            payload={
                "env_digest": env_digest_str,
                "backend": backend,
                "anchor_date": str(built["anchor_date"]),
                "spec_id": spec["spec_id"],
                "lockfile_sha256": built["lockfile_sha256"],
                "dockerfile_sha256": built["dockerfile_sha256"],
                "apptainer_sha256": built["apptainer_sha256"],
                "sbom_sha256": built["sbom_sha256"],
            },
        )
        ctx.graph.link(
            bundle_id,
            bundle_id,
            env_digest_str,
            "BUILT_ENV",
            metadata={"backend": backend, "anchor_date": str(built["anchor_date"])},
        )
    ctx.state_db.update_job(
        job_id,
        status="succeeded",
        progress_pct=100,
        stage="done",
        ref_id=str(built["env_digest"]),
        telemetry={"env_digest": built["env_digest"], "backend": backend, "uris": uris_record},
        finished=True,
    )

    handles: list[dict[str, Any]] = []
    suppressed = 0
    for h in built.get("handles") or ():
        if not isinstance(h, Mapping):
            continue
        title = str(h.get("title") or "")
        kind = "receipt" if title.endswith("sbom.json") else "lockfile"
        nbytes = int(h.get("byte_size", 0))
        suppressed += nbytes
        handles.append(
            {
                "uri": str(h["uri"]),
                "kind": kind,
                "sha256": str(h.get("sha256") or ""),
                "bytes": nbytes,
                "summary": title or str(h["uri"]),
                "media_type": str(h.get("media_type") or "text/plain"),
            }
        )

    payload: dict[str, Any] = {
        "job_id": job_id,
        "env_digest": built["env_digest"],
        "spec_id": spec["spec_id"],
        "backend": backend,
        "solver_executed": bool(built["solver_executed"]),
        "anchor_date": built["anchor_date"],
        "anchor_source": policy.get("anchor_source"),
        "exclude_newer": built["exclude_newer"],
        "active_ecosystems": list(spec.get("active_ecosystems") or ()),
        "cuda_required": bool(cuda_required),
        "determinism_env": dict(spec.get("determinism_env") or {}),
        **uris_record,
    }
    return build_dual_channel_result(
        tool="env_build",
        status="ok",
        summary_text=(
            f"Built deterministic time-travel env {built['env_digest']} (backend={backend}, "
            f"anchor={built['anchor_date']}, ecosystems={','.join(spec['active_ecosystems'])})."
        ),
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"time_travel_uv_pixi": "0.4.0"},
        handles=handles,
        wall_ms=wall_ms,
        raw_bytes_suppressed=suppressed,
    )


async def handle_cas_export(
    ctx: ManuSiftContext,
    *,
    dest_rel_path: str,
    export_format: str = "artifact",
    sha256: str | None = None,
    bundle_id: str | None = None,
    env_digest: str | None = None,
    export_root: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #15: Path-jailed CAS export of blobs, lockfiles, recipes, RO-Crate 1.1 & IEEE 2791 BCO."""
    t0 = time.perf_counter()
    fmt = str(export_format or "").strip().lower()
    allowed_formats = SUPPORTED_EXPORT_FORMATS | frozenset({"bco"})
    if fmt not in allowed_formats:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="cas_export",
            status="failed_deterministic",
            summary_text=f"Unsupported export_format {export_format!r}.",
            payload={
                "error": {
                    "code": "UNSUPPORTED_INPUT",
                    "message": (
                        f"Unsupported export_format {export_format!r}; "
                        f"expected one of {sorted(allowed_formats)}"
                    ),
                }
            },
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    if export_root is not None:
        coerced_root = coerce_concrete_path(export_root)
        if coerced_root is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="cas_export",
                status="failed_deterministic",
                summary_text=f"Invalid export_root: {export_root!r}.",
                payload={
                    "error": {
                        "code": "INVALID_PATH",
                        "message": f"Invalid export_root: {export_root!r}",
                    }
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        eff_root = coerced_root.resolve()
    else:
        eff_root = (ctx.workspace_dir / "exports").resolve()
    eff_root.mkdir(parents=True, exist_ok=True)

    bundle_meta, ledger, env_spec, _entries = load_export_metadata(
        ctx,
        bundle_id=bundle_id,
        env_digest=env_digest,
    )

    try:
        if fmt == "bco":
            dest_path = resolve_jailed_export_path(eff_root, dest_rel_path)
            bco_doc = build_bco_skeleton(bundle_meta, ledger, env_spec=env_spec)
            raw_bco = (
                json.dumps(bco_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            atomic_write_bytes(dest_path, raw_bco)
            receipt: dict[str, Any] = {
                "ok": True,
                "exported_path": str(dest_path),
                "sha256": hashlib.sha256(raw_bco).hexdigest(),
                "etag": bco_doc["etag"],
                "bytes": len(raw_bco),
                "files_written": [dest_path.name],
                "format": "bco",
            }
        else:
            receipt = export_cas_bundle(
                ctx.cas,
                eff_root,
                dest_rel_path,
                export_format=fmt,
                sha256=sha256,
                bundle_meta=bundle_meta or None,
                ledger=ledger or None,
                env_spec=env_spec,
            )
    except PathJailError as exc:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="cas_export",
            status="failed_deterministic",
            summary_text=f"Export blocked by path jail ({exc.error_code}): {exc}",
            payload={
                "error": {
                    "code": exc.error_code,
                    "message": str(exc),
                },
                "dest_rel_path": dest_rel_path,
                "export_root": str(eff_root),
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_rocrate_exporter": "0.4.0"},
            wall_ms=wall_ms,
        )
    except (ValueError, FileNotFoundError, KeyError) as exc:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="cas_export",
            status="failed_deterministic",
            summary_text=f"CAS export failed: {exc}",
            payload={
                "error": {"code": "UNSUPPORTED_INPUT", "message": str(exc)},
                "dest_rel_path": dest_rel_path,
                "export_format": fmt,
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"cas_rocrate_exporter": "0.4.0"},
            wall_ms=wall_ms,
        )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    handles: list[dict[str, Any]] = []
    if bundle_id and fmt in ("offline_replay_crate", "ro_crate"):
        handles.append(
            {
                "uri": f"manusift://ledger/{bundle_id}/rocrate",
                "kind": "receipt",
                "sha256": str(receipt.get("manifest_sha256") or receipt.get("sha256") or ""),
                "bytes": int(receipt.get("bytes", 0)),
                "summary": f"RO-Crate 1.1 JSON-LD manifest for {bundle_id}",
                "media_type": "application/ld+json",
            }
        )

    payload: dict[str, Any] = {
        "export_format": fmt,
        "export_root": str(eff_root),
        "dest_rel_path": dest_rel_path,
        "exported_path": receipt["exported_path"],
        "sha256": receipt["sha256"],
        "manifest_sha256": receipt.get("manifest_sha256"),
        "etag": receipt.get("etag"),
        "bytes": int(receipt["bytes"]),
        "files_written": list(receipt.get("files_written") or ()),
        "bundle_id": bundle_id,
        "env_digest": (env_spec or {}).get("env_digest") or env_digest,
    }
    return build_dual_channel_result(
        tool="cas_export",
        status="ok",
        summary_text=(
            f"Exported {fmt} ({len(payload['files_written'])} file(s), {payload['bytes']} B) "
            f"to {dest_rel_path}."
        ),
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"cas_rocrate_exporter": "0.4.0"},
        handles=handles,
        wall_ms=wall_ms,
        raw_bytes_suppressed=int(receipt["bytes"]),
    )


async def handle_artifacts_resolve(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None = None,
    urls_or_ids: Sequence[str] | None = None,
    verify_links: bool = False,
    timeout_s: float = 5.0,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #5: 18-registry scholarly link classifier, NDA blocker gate & cached polite-pool lookup."""
    t0 = time.perf_counter()
    raw_items: list[dict[str, Any]] = []
    availability: dict[str, Any] = {}

    if bundle_id is not None:
        manifest = ctx.ir_store.load_manifest(bundle_id)
        if manifest is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="artifacts_resolve",
                status="failed_deterministic",
                summary_text=f"Bundle not found: {bundle_id}.",
                payload={
                    "error": {"code": "BUNDLE_NOT_FOUND", "message": f"Unknown bundle {bundle_id}"}
                },
                wall_ms=wall_ms,
            )
        for lk in manifest.get("artifact_links") or ():
            if isinstance(lk, Mapping) and lk.get("url_or_path"):
                raw_items.append(dict(lk))
        availability = dict((manifest.get("metadata") or {}).get("data_availability") or {})

    for raw_ref in urls_or_ids or ():
        text = str(raw_ref).strip()
        if text:
            raw_items.append({"url_or_path": text})

    resolved: list[dict[str, Any]] = []
    restricted_gates: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    seen_blocker_keys: set[tuple[str, str]] = set()
    seen_norm: set[str] = set()

    for item in raw_items:
        target = str(item.get("url_or_path") or "").strip()
        if not target:
            continue
        norm = target.lower()
        if norm in seen_norm:
            continue
        seen_norm.add(norm)

        sb = classify_artifact_ref(target)
        reg = str(sb.get("registry") or "unknown")
        sb_kind = str(sb.get("kind") or "unknown")
        access_tier = str(sb.get("access_tier") or "unknown")

        if access_tier == "dua_nda_restricted" or sb.get("error_code") == "E_POLICY_NDA_REQUIRED":
            gate_name = "request_only" if reg == "restricted_request" else "dua_nda_restricted"
            owner = "author_artifact" if gate_name == "request_only" else "policy_gate"
            restricted_gates.append(
                {
                    "gate": gate_name,
                    "registry": reg,
                    "canonical_id": sb.get("canonical_id"),
                    "source": target,
                    "label": str(REGISTRY_SPECS.get(reg, {}).get("name") or reg),
                    "error_code": str(sb.get("error_code") or "E_POLICY_NDA_REQUIRED"),
                    "owner": owner,
                }
            )
            sb_cert = sb.get("blocker_certificate")
            if isinstance(sb_cert, Mapping):
                bkey = (str(sb_cert.get("blocker_code")), str(sb.get("canonical_id") or target))
                if bkey not in seen_blocker_keys:
                    seen_blocker_keys.add(bkey)
                    blockers.append(dict(sb_cert))
            continue

        if reg == "unknown":
            fb_kind, fb_reg = _fallback_classify_extra(target)
            eff_kind = str(item.get("kind") or fb_kind)
            eff_reg = fb_reg
        else:
            eff_kind = sb_kind
            eff_reg = reg

        spec_meta = REGISTRY_SPECS.get(eff_reg) or {}
        resolved.append(
            {
                "kind": eff_kind,
                "registry": eff_reg,
                "registry_name": str(spec_meta.get("name") or item.get("label") or eff_reg),
                "canonical_id": str(sb.get("canonical_id") or target),
                "api_url": sb.get("api_url"),
                "access_tier": access_tier,
                "url_or_id": target,
                "liveness": "not_checked",
            }
        )

    if verify_links and resolved:
        eff_timeout = max(1.0, min(float(timeout_s), 20.0))
        for entry in resolved[:15]:
            reg_id = str(entry["registry"])
            ident = str(entry.get("canonical_id") or entry["url_or_id"])
            cached_reg = ctx.state_db.get_registry_cache(reg_id, ident)
            if cached_reg is not None:
                c_payload = dict(cached_reg.get("payload") or {})
                entry["liveness"] = "cached_ok"
                entry["cache_hit"] = True
                entry["etag"] = cached_reg.get("etag")
                if c_payload.get("metadata"):
                    entry["metadata"] = c_payload["metadata"]
                if c_payload.get("signposting_links"):
                    entry["signposting_links"] = c_payload["signposting_links"][:5]
                continue

            if entry.get("api_url"):
                live = await asyncio.to_thread(
                    resolve_registry_artifact,
                    str(entry["url_or_id"]),
                    allow_network=True,
                    timeout_s=eff_timeout,
                )
                entry["http_status"] = live.get("http_status")
                entry["cache_hit"] = False
                if live.get("ok"):
                    entry["liveness"] = "reachable"
                    entry["etag"] = live.get("etag")
                    if live.get("metadata"):
                        entry["metadata"] = live["metadata"]
                    if live.get("signposting_links"):
                        entry["signposting_links"] = live["signposting_links"][:5]
                    ctx.state_db.put_registry_cache(
                        reg_id,
                        ident,
                        live,
                        etag=live.get("etag"),
                        ttl_s=86400.0,
                    )
                else:
                    entry["liveness"] = str(
                        live.get("error_code") or f"http_{live.get('http_status', 'error')}"
                    )
                continue

            url = str(entry["url_or_id"])
            if not url.lower().startswith(("http://", "https://")):
                continue
            try:
                validate_fetch_url(url, allow_http=True)
            except FetchSecurityError:
                entry["liveness"] = "blocked_ssrf_policy"
                continue
            headers = {"User-Agent": "ManuSift/0.4.0 (+https://github.com/manusift)"}
            async with httpx.AsyncClient(
                follow_redirects=True, timeout=eff_timeout, headers=headers
            ) as client:
                try:
                    resp = await client.head(url)
                    entry["http_status"] = resp.status_code
                    entry["liveness"] = (
                        "reachable" if resp.status_code < 400 else f"http_{resp.status_code}"
                    )
                except httpx.HTTPError as exc:
                    entry["liveness"] = f"error:{type(exc).__name__}"

    if availability.get("available_upon_request"):
        restricted_gates.append(
            {
                "gate": "request_only",
                "registry": "restricted_request",
                "source": "data_availability_statement",
                "label": "Available upon request",
                "error_code": "E_POLICY_NDA_REQUIRED",
                "owner": "author_artifact",
            }
        )
    if availability.get("raw_data_unavailable"):
        restricted_gates.append(
            {
                "gate": "raw_data_unavailable",
                "registry": "restricted_request",
                "source": "data_availability_statement",
                "label": "Raw data unavailable",
                "error_code": "EXTERNAL_DATA_BLOCKED",
                "owner": "author_artifact",
            }
        )
    if availability.get("restricted_access"):
        restricted_gates.append(
            {
                "gate": "dua_nda_restricted",
                "registry": "restricted_request",
                "source": "data_availability_statement",
                "label": "Restricted / DUA / NDA access",
                "error_code": "E_POLICY_NDA_REQUIRED",
                "owner": "policy_gate",
            }
        )

    escalations: list[dict[str, Any]] = []
    if restricted_gates or availability.get("fast_fail_data_blocked"):
        first_gate = (
            restricted_gates[0]
            if restricted_gates
            else {"gate": "request_only", "owner": "author_artifact"}
        )
        if not blockers:
            cert = BlockerCertificate(
                blocker_code="EXTERNAL_DATA_BLOCKED",
                owner=str(first_gate.get("owner") or "author_artifact"),
                ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
                detail=(
                    f"Detected {len(restricted_gates)} restricted or request-only data gate(s): "
                    f"{first_gate.get('gate')}."
                ),
                remediation="Provision local dataset paths explicitly or record an L1 static verification ceiling.",
                evidence_refs=tuple(str(g.get("source")) for g in restricted_gates[:4]),
            )
            blockers.append(cert.to_dict())
        if availability.get("fast_fail_data_blocked") or not any(
            r["kind"] in _DATA_ARTIFACT_KINDS for r in resolved
        ):
            escalations.append(
                {
                    "code": EscalationCode.EXTERNAL_DATA_BLOCKED.value,
                    "severity": "blocking",
                    "blocking": True,
                    "question": "Data is restricted or available only upon request with no public mirror. Provide a local dataset path or cap verification at L1?",
                    "candidates": [
                        {
                            "candidate_id": "provide_local_data",
                            "value": {"action": "supply_local_companion"},
                            "rationale": "Supply author-provided local dataset path to paper_ingest/run_execute.",
                            "provenance_refs": ["data_availability_statement"],
                        },
                        {
                            "candidate_id": "cap_at_l1",
                            "value": {"ceiling_tier": "L1_INTERNAL_CONSISTENCY"},
                            "rationale": "Record BlockerCertificate and proceed with L1 internal consistency checks.",
                            "provenance_refs": ["data_availability_statement"],
                        },
                    ],
                    "evidence": [
                        {
                            "ref": str(first_gate.get("registry") or "data_availability_statement"),
                            "excerpt": str(
                                availability.get("das_excerpt") or first_gate.get("label")
                            )[:240],
                        }
                    ],
                    "impact_scope": "L2-L4 execution & ledger reproducibility ceiling",
                    "next_override_param": {
                        "tool": "paper_ingest",
                        "arg_patch": {"companion_paths": ["<local_dataset_path>"]},
                    },
                }
            )

    full_manifest = {
        "bundle_id": bundle_id,
        "resolved": resolved,
        "restricted_gates": restricted_gates,
        "blockers": blockers,
        "data_availability": availability,
        "verify_links": bool(verify_links),
    }
    manifest_handle = ctx.store_json_artifact(
        full_manifest,
        kind="receipt",
        summary=f"Resolved artifact manifest ({len(resolved)} links, {len(restricted_gates)} gates)",
    )
    manifest_id = f"mnft_{manifest_handle['sha256'][:12]}"
    if bundle_id is not None:
        ctx.cache_set_json(
            "artifacts_resolve",
            bundle_id,
            {
                "manifest_id": manifest_id,
                "resolved_count": len(resolved),
                "restricted_gates": restricted_gates,
                "blockers": blockers,
                "has_code_repo": any(r["kind"] in ("code_repo", "code_archive") for r in resolved),
                "has_data_repo": any(r["kind"] in _DATA_ARTIFACT_KINDS for r in resolved),
            },
        )

    payload = {
        "manifest_id": manifest_id,
        "bundle_id": bundle_id,
        "resolved_count": len(resolved),
        "resolved": resolved[:15],
        "restricted_gates": restricted_gates[:8],
        "blocker_certificates": blockers,
        "manifest_uri": manifest_handle["uri"],
    }
    status = "blocked_external" if (escalations and not resolved) else "ok"
    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = (
        f"Resolved {len(resolved)} artifact link(s) ({len(restricted_gates)} restricted gate(s), "
        f"{len(blockers)} blocker certificate(s))."
    )
    return build_dual_channel_result(
        tool="artifacts_resolve",
        status=status,
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"doi_links": "0.4.0"},
        handles=[manifest_handle],
        escalations=escalations,
        wall_ms=wall_ms,
        cache_hit=False,
        raw_bytes_suppressed=manifest_handle["bytes"],
        parse_calls=0,
    )


__all__ = [
    "handle_artifacts_fetch",
    "handle_artifacts_resolve",
    "handle_cas_export",
    "handle_env_build",
    "load_export_metadata",
]
