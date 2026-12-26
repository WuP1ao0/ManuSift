"""MCP Tools #1-#4: Source-first ingest, zero-reparse inspection/query & claim extraction."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from manusift_primitives.cas import compute_bundle_hash
from manusift_primitives.escalation import EscalationCode
from manusift_primitives.path_utils import existing_dir_path, existing_file_path

from .context import ManuSiftContext
from .envelope import (
    ManuSiftMcpResponse,
    build_dual_channel_result,
)
from .tools_sandbox import handle_artifacts_resolve

_SCI_DATA_SUFFIXES: tuple[str, ...] = (
    ".csv.gz",
    ".tsv.gz",
    ".jsonl.gz",
    ".ndjson.gz",
    ".npy",
    ".npz",
    ".mat",
    ".parquet",
    ".pq",
    ".h5",
    ".hdf5",
)


def _infer_title(doc_dict: Mapping[str, Any], primary_path: Path) -> str:
    meta = dict(doc_dict.get("metadata") or {})
    for key in ("title", "pdf_title"):
        val = str(meta.get(key) or "").strip()
        if val:
            return val[:200]
    for blk in doc_dict.get("text_blocks") or ():
        if not isinstance(blk, Mapping):
            continue
        for line in str(blk.get("text") or "").splitlines():
            cleaned = line.strip()
            if 6 <= len(cleaned) <= 180:
                return cleaned
    return primary_path.stem


def _collect_truncation_flags(
    doc_dict: Mapping[str, Any], coverage: Mapping[str, Any]
) -> list[str]:
    flags: list[str] = []
    for ev in coverage.get("truncation_events") or ():
        if isinstance(ev, Mapping):
            flags.append(f"{ev.get('source_kind')}:{ev.get('scope')}:{ev.get('reason')}")
    meta = dict(doc_dict.get("metadata") or {})
    if meta.get("rasters_capped_count"):
        flags.append(f"rasters_capped:{meta['rasters_capped_count']}")
    return sorted(set(flags))


async def handle_paper_ingest(
    ctx: ManuSiftContext,
    *,
    path: str | None = None,
    companion_paths: Sequence[str] | None = None,
    figure_mode: str = "reproduction",
    check_prompt_injection: bool = True,
    force_reparse: bool = False,
    jats_path: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #1: Source-first ingest (LaTeX/JATS XML/PDF) with zero-pickle IR caching."""
    t0 = time.perf_counter()
    eff_mode = "fast" if figure_mode == "fast" else "reproduction"
    escalations: list[dict[str, Any]] = []

    raw_path = path.strip() if isinstance(path, str) and path.strip() else None
    raw_jats = jats_path.strip() if isinstance(jats_path, str) and jats_path.strip() else None

    if raw_path is None and raw_jats is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="paper_ingest",
            status="failed_deterministic",
            summary_text="paper_ingest requires either path or jats_path.",
            payload={
                "error": {
                    "code": "INVALID_PATH",
                    "message": "Provide at least one of path or jats_path",
                }
            },
            wall_ms=wall_ms,
        )

    resolved_jats: Path | None = None
    if raw_jats is not None:
        resolved_jats = existing_file_path(raw_jats)
        if resolved_jats is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="paper_ingest",
                status="failed_deterministic",
                summary_text=f"JATS XML file does not exist or is invalid: {jats_path!r}.",
                payload={
                    "error": {
                        "code": "INVALID_PATH",
                        "message": f"Invalid jats_path: {jats_path!r}",
                    }
                },
                wall_ms=wall_ms,
            )

    file_p = existing_file_path(raw_path) if raw_path is not None else None
    dir_p = existing_dir_path(raw_path) if (raw_path is not None and file_p is None) else None
    if raw_path is not None and file_p is None and dir_p is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="paper_ingest",
            status="failed_deterministic",
            summary_text=f"Path does not exist or is invalid: {path!r}.",
            payload={"error": {"code": "INVALID_PATH", "message": f"Invalid path: {path!r}"}},
            wall_ms=wall_ms,
        )

    resolved_companions: list[str] = []
    for raw_cp in companion_paths or ():
        cp = existing_file_path(raw_cp)
        if cp is not None:
            resolved_companions.append(str(cp.resolve()))

    primary_file: Path | None = None
    parser_tier = "pdf_pymupdf"

    if raw_path is None and resolved_jats is not None:
        primary_file = resolved_jats
        parser_tier = "jats_xml_lossless"
    elif dir_p is not None:
        scan_res = await ctx.worker_manager.run_command(
            "scan-workspace",
            {"folder_path": str(dir_p.resolve())},
            timeout_s=60.0,
        )
        if not scan_res.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="paper_ingest",
                status="failed_deterministic",
                summary_text=f"Workspace scan failed: {scan_res.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": scan_res.error}},
                wall_ms=wall_ms,
            )
        scan_data = scan_res.result
        prim_pdf = scan_data.get("primary_pdf")
        latex_srcs = scan_data.get("latex_sources") or []
        if isinstance(prim_pdf, Mapping) and prim_pdf.get("abs_path"):
            primary_file = existing_file_path(str(prim_pdf["abs_path"]))
            parser_tier = "pdf_pymupdf"
        elif latex_srcs and isinstance(latex_srcs[0], Mapping) and latex_srcs[0].get("abs_path"):
            primary_file = existing_file_path(str(latex_srcs[0]["abs_path"]))
            parser_tier = "latex_source"
        elif resolved_jats is not None:
            primary_file = resolved_jats
            parser_tier = "jats_xml_lossless"

        for comp in scan_data.get("companion_tables") or ():
            if isinstance(comp, Mapping) and comp.get("abs_path"):
                c_path = existing_file_path(str(comp["abs_path"]))
                if c_path is not None and str(c_path.resolve()) not in resolved_companions:
                    resolved_companions.append(str(c_path.resolve()))

        if "multiple_pdfs_ambiguous" in (scan_data.get("warnings") or ()):
            cands = scan_data.get("candidate_pdfs") or []
            escalations.append(
                {
                    "code": EscalationCode.AMBIGUOUS_ARTIFACT_SOURCE.value,
                    "severity": "warning",
                    "blocking": False,
                    "question": "Multiple primary PDF candidates found in workspace; confirm selected primary manuscript.",
                    "candidates": [
                        {
                            "candidate_id": f"pdf_{idx}",
                            "value": c.get("abs_path"),
                            "rationale": f"score={c.get('score')} role={c.get('role_hint')}",
                            "provenance_refs": [str(c.get("relative_path") or c.get("name"))],
                        }
                        for idx, c in enumerate(cands[:4])
                        if isinstance(c, Mapping)
                    ],
                    "evidence": [
                        {"ref": str(dir_p.resolve()), "excerpt": "multiple_pdfs_ambiguous"}
                    ],
                    "impact_scope": "paper_ingest primary manuscript selection",
                    "next_override_param": {
                        "tool": "paper_ingest",
                        "arg_patch": {"path": "<chosen_pdf_abs_path>"},
                    },
                }
            )
    else:
        primary_file = file_p
        if primary_file is not None:
            sfx = primary_file.suffix.lower()
            if sfx == ".tex":
                parser_tier = "latex_source"
            elif sfx in (".xml", ".nxml"):
                parser_tier = "jats_xml_lossless"

    if primary_file is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="paper_ingest",
            status="failed_deterministic",
            summary_text=f"No manuscript PDF, JATS XML, or LaTeX source found at {path!r}.",
            payload={
                "error": {
                    "code": "INGEST_PARSE_FAILED",
                    "message": f"No manuscript found under {path!r}",
                }
            },
            wall_ms=wall_ms,
        )

    resolved_primary = primary_file.resolve()
    resolved_companions = sorted(set(resolved_companions))
    doc_hash = compute_bundle_hash(resolved_primary, resolved_companions, digest_len=16)
    bundle_id = f"bndl_{doc_hash}"
    outline_uri = f"manusift://bundle/{bundle_id}/outline"

    cache_key = ctx.state_db.compute_cache_key(
        "paper_ingest",
        {
            "bundle_id": bundle_id,
            "parser_tier": parser_tier,
            "figure_mode": eff_mode,
            "check_prompt_injection": bool(check_prompt_injection),
        },
    )

    if not force_reparse:
        existing_manifest = ctx.ir_store.load_manifest(bundle_id)
        cached_entry = ctx.state_db.cache_get(cache_key)
        if existing_manifest is not None and cached_entry is not None:
            if ctx.state_db.get_provenance_node(bundle_id) is None:
                ctx.graph.record_node(
                    bundle_id,
                    bundle_id,
                    "paper",
                    label=str(existing_manifest.get("title") or bundle_id),
                    payload={
                        "bundle_id": bundle_id,
                        "doc_hash": doc_hash,
                        "pub_date": existing_manifest.get("pub_date"),
                        "parser_tier": parser_tier,
                    },
                )
            cached_payload = dict(cached_entry.get("result") or {})
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="paper_ingest",
                status="ok",
                summary_text=(
                    f"hit {bundle_id} p={existing_manifest.get('page_count', 0)} "
                    f"t={existing_manifest.get('table_count', 0)} parse=0"
                ),
                payload=cached_payload,
                cas=ctx.cas,
                bundle_id=bundle_id,
                adapter_versions={"paper_ingest": "0.4.0"},
                handles=[
                    {
                        "uri": outline_uri,
                        "kind": "pdf_section",
                        "sha256": doc_hash,
                        "bytes": 0,
                        "summary": f"outline {bundle_id}",
                        "media_type": "application/json",
                    }
                ],
                escalations=escalations,
                wall_ms=wall_ms,
                cache_hit=True,
                parse_calls=0,
            )

    if parser_tier == "jats_xml_lossless":
        ingest_res = await ctx.worker_manager.run_command(
            "ingest-jats",
            {
                "jats_path": str(resolved_primary),
                "companion_paths": resolved_companions or None,
            },
            timeout_s=300.0,
        )
    else:
        worker_params: dict[str, Any] = {
            "companion_paths": resolved_companions or None,
            "figure_mode": eff_mode,
            "check_prompt_injection": bool(check_prompt_injection),
        }
        if parser_tier == "latex_source":
            worker_params["latex_path"] = str(resolved_primary)
        else:
            worker_params["pdf_path"] = str(resolved_primary)
        if resolved_jats is not None:
            worker_params["jats_path"] = str(resolved_jats.resolve())
        ingest_res = await ctx.worker_manager.ingest(worker_params, timeout_s=300.0)
    if not ingest_res.ok:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="paper_ingest",
            status="failed_deterministic",
            summary_text=f"Paper ingest failed: {ingest_res.error}",
            payload={
                "error": {
                    "code": "INGEST_PARSE_FAILED",
                    "message": ingest_res.error or "worker ingest failed",
                }
            },
            wall_ms=wall_ms,
            parse_calls=1,
        )

    raw_out = ingest_res.result
    doc_dict = dict(raw_out.get("doc") or {})
    artifact_links = list(raw_out.get("artifact_links") or ())
    prompt_injection = dict(raw_out.get("prompt_injection") or {})
    coverage = dict(raw_out.get("coverage") or {})
    trunc_flags = _collect_truncation_flags(doc_dict, coverage)
    title = _infer_title(doc_dict, resolved_primary)
    doc_meta_raw = dict(doc_dict.get("metadata") or {})
    pub_date_val = str(doc_meta_raw.get("pub_date") or "").strip() or None

    merged_meta = {
        **doc_meta_raw,
        "primary_path": str(resolved_primary),
        "companion_paths": resolved_companions,
        "parser_tier": parser_tier,
        "figure_mode": eff_mode,
        "prompt_injection": prompt_injection,
        "coverage": coverage,
        "truncation_flags": trunc_flags,
    }
    doc_to_save: dict[str, Any] = {
        **doc_dict,
        "bundle_id": bundle_id,
        "doc_hash": doc_hash,
        "title": title,
        "pub_date": pub_date_val,
        "primary_path": str(resolved_primary),
        "companion_paths": resolved_companions,
        "artifact_links": artifact_links,
        "metadata": merged_meta,
    }
    manifest = ctx.ir_store.save_bundle(bundle_id, doc_to_save)
    ctx.graph.record_node(
        bundle_id,
        bundle_id,
        "paper",
        label=title,
        payload={
            "bundle_id": bundle_id,
            "doc_hash": doc_hash,
            "title": title,
            "pub_date": pub_date_val,
            "doi": str(doc_meta_raw.get("doi") or "") or None,
            "parser_tier": parser_tier,
            "primary_path": str(resolved_primary),
        },
    )

    if prompt_injection.get("flagged"):
        ctx.state_db.record_ledger_check(
            check_id=f"chk_sec_{doc_hash[:10]}",
            bundle_id=bundle_id,
            verifier="pdf_security",
            status="flagged",
            payload=prompt_injection,
        )

    doi_val = str(doc_meta_raw.get("doi") or "").strip() or None
    payload: dict[str, Any] = {
        "bundle_id": bundle_id,
        "doc_hash": doc_hash,
        "title": title,
        "parser_tier": parser_tier,
        "figure_mode": eff_mode,
        "structure_counts": {
            "pages": int(manifest.get("page_count", 0)),
            "text_blocks": int(manifest.get("text_block_count", 0)),
            "tables": int(manifest.get("table_count", 0)),
            "figures": int(manifest.get("figure_count", 0)),
            "artifact_links": len(artifact_links),
        },
        "security_preflight": {
            "flagged": bool(prompt_injection.get("flagged", False)),
            "risk_level": str(prompt_injection.get("risk_level", "none")),
            "stealth_spans_found": int(prompt_injection.get("stealth_spans_found", 0)),
            "alert_count": len(prompt_injection.get("alerts") or ()),
        },
        "coverage_status": str(coverage.get("sufficiency_status", "sufficient")),
        "ceiling_tier": str(coverage.get("ceiling_tier", "L1_INTERNAL_CONSISTENCY")),
    }
    if pub_date_val is not None:
        payload["pub_date"] = pub_date_val
    if doi_val is not None:
        payload["doi"] = doi_val
    if trunc_flags:
        payload["truncation_flags"] = trunc_flags
    ctx.state_db.cache_set(cache_key, "paper_ingest", payload)

    wall_ms = int((time.perf_counter() - t0) * 1000)
    sec_note = " INJECTION_FLAGGED" if prompt_injection.get("flagged") else ""
    summary = (
        f"ingested {bundle_id} ({parser_tier}) p={manifest.get('page_count', 0)} "
        f"t={manifest.get('table_count', 0)} f={manifest.get('figure_count', 0)} "
        f"links={len(artifact_links)}{sec_note}"
    )
    return build_dual_channel_result(
        tool="paper_ingest",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"paper_ingest": "0.4.0", "pdf_security": "0.4.0"},
        handles=[
            {
                "uri": outline_uri,
                "kind": "pdf_section",
                "sha256": doc_hash,
                "bytes": 0,
                "summary": f"outline {bundle_id}",
                "media_type": "application/json",
            }
        ],
        escalations=escalations,
        wall_ms=wall_ms,
        cache_hit=False,
        parse_calls=1,
    )


async def handle_bundle_inspect(
    ctx: ManuSiftContext,
    *,
    bundle_id: str,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #2: Instant (<20ms) zero-reparse bundle manifest, inventory, and coverage inspection."""
    t0 = time.perf_counter()
    manifest = ctx.ir_store.load_manifest(bundle_id)
    if manifest is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_inspect",
            status="failed_deterministic",
            summary_text=f"Bundle not found: {bundle_id}. Run paper_ingest first.",
            payload={
                "error": {"code": "BUNDLE_NOT_FOUND", "message": f"Unknown bundle {bundle_id}"}
            },
            wall_ms=wall_ms,
        )

    meta = dict(manifest.get("metadata") or {})
    tables_compact = [
        {
            "table_id": t.get("table_id"),
            "title": str(t.get("title") or "")[:80],
            "row_count": int(t.get("row_count", 0)),
            "col_count": int(t.get("col_count", 0)),
            "headers": list(t.get("headers") or ())[:8],
        }
        for t in (manifest.get("tables") or ())[:15]
        if isinstance(t, Mapping)
    ]
    links = list(manifest.get("artifact_links") or ())
    links_preview = [
        {
            "kind": lk.get("kind"),
            "label": lk.get("label"),
            "url_or_path": lk.get("url_or_path"),
        }
        for lk in links[:10]
        if isinstance(lk, Mapping)
    ]
    prompt_inj = dict(meta.get("prompt_injection") or {})
    coverage = dict(meta.get("coverage") or {})
    trunc_flags = list(meta.get("truncation_flags") or ())

    cov_compact: dict[str, Any] = {
        k: coverage[k]
        for k in (
            "sufficiency_status",
            "achieved_tier",
            "ceiling_tier",
            "can_claim_verified_match",
            "abstention_recommended",
        )
        if k in coverage and coverage[k] is not None
    }
    for list_key in ("blockers", "abstention_reasons"):
        val = coverage.get(list_key)
        if val:
            cov_compact[list_key] = list(val)

    payload: dict[str, Any] = {
        "bundle_id": bundle_id,
        "doc_hash": manifest.get("doc_hash"),
        "title": manifest.get("title", ""),
        "parser_tier": meta.get("parser_tier", "unknown"),
        "counts": {
            "pages": int(manifest.get("page_count", 0)),
            "text_blocks": int(manifest.get("text_block_count", 0)),
            "tables": int(manifest.get("table_count", 0)),
            "figures": int(manifest.get("figure_count", 0)),
            "artifact_links": len(links),
        },
        "tables": tables_compact,
        "artifact_links_preview": links_preview,
        "security_preflight": {
            "flagged": bool(prompt_inj.get("flagged", False)),
            "risk_level": str(prompt_inj.get("risk_level", "none")),
        },
        "coverage": cov_compact,
    }
    if manifest.get("pub_date") is not None:
        payload["pub_date"] = manifest.get("pub_date")
    if trunc_flags:
        payload["truncation_flags"] = trunc_flags

    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = (
        f"bundle {bundle_id} p={manifest.get('page_count', 0)} "
        f"t={manifest.get('table_count', 0)} f={manifest.get('figure_count', 0)} "
        f"links={len(links)} cov={cov_compact.get('sufficiency_status', 'unknown')}"
    )
    return build_dual_channel_result(
        tool="bundle_inspect",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"ir_store": "0.4.0"},
        handles=[
            {
                "uri": f"manusift://bundle/{bundle_id}/outline",
                "kind": "pdf_section",
                "sha256": str(manifest.get("doc_hash") or ""),
                "bytes": 0,
                "summary": f"outline {bundle_id}",
                "media_type": "application/json",
            }
        ],
        wall_ms=wall_ms,
        cache_hit=True,
        parse_calls=0,
    )


async def handle_bundle_query(
    ctx: ManuSiftContext,
    *,
    bundle_id: str,
    mode: str,
    query: str | None = None,
    table_id: str | None = None,
    page_0idx: int | None = None,
    bbox: list[float] | None = None,
    dpi: int = 150,
    offset: int = 0,
    limit: int = 50,
    col_filter: list[str] | None = None,
    file_path: str | None = None,
    key: str | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #3: Zero-reparse FTS/regex/table/equation queries + worker render/panel/curve/sci_data."""
    t0 = time.perf_counter()
    eff_mode = mode.strip().lower()
    capped_limit = max(1, min(int(limit), 50))
    safe_offset = max(0, int(offset))
    manifest = ctx.ir_store.load_manifest(bundle_id)

    if eff_mode == "sci_data":
        eff_file = file_path
        if not eff_file and manifest is not None:
            for cp in (manifest.get("metadata") or {}).get("companion_paths") or ():
                if str(cp).lower().endswith(_SCI_DATA_SUFFIXES):
                    eff_file = str(cp)
                    break
        data_file = existing_file_path(eff_file) if eff_file else None
        if data_file is None:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"mode='sci_data' requires a valid file_path (got {eff_file!r}).",
                payload={
                    "error": {"code": "INVALID_PATH", "message": f"Missing file: {eff_file!r}"}
                },
                bundle_id=bundle_id if manifest is not None else None,
                wall_ms=wall_ms,
            )
        wres = await ctx.worker_manager.run_command(
            "read-sci-data",
            {
                "file_path": str(data_file.resolve()),
                "max_rows": max(1, min(int(limit), 200)),
                "max_cols": 64,
                "key": key,
            },
            timeout_s=60.0,
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"sci_data read failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id if manifest is not None else None,
                wall_ms=wall_ms,
            )
        sci_data = dict(wres.result)
        if sci_data.get("status") == "error":
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"sci_data rejected ({sci_data.get('error_code')}): {sci_data.get('message')}",
                payload={"mode": "sci_data", **sci_data},
                bundle_id=bundle_id if manifest is not None else None,
                adapter_versions={"sci_data_reader": "0.4.0"},
                wall_ms=wall_ms,
            )
        sci_handle = ctx.store_json_artifact(
            sci_data,
            kind="data_profile",
            summary=f"Scientific data profile for {data_file.name}",
        )
        preview_rows = list(sci_data.get("preview_rows") or ())[:20]
        payload = {
            "mode": "sci_data",
            "status": sci_data.get("status", "ok"),
            "format": sci_data.get("format"),
            "file_name": data_file.name,
            "selected_key": sci_data.get("selected_key"),
            "allow_pickle": sci_data.get("allow_pickle"),
            "schema": sci_data.get("schema") or {},
            "preview_rows": preview_rows,
            "summary_stats": sci_data.get("summary_stats") or {},
            "truncated": bool(sci_data.get("truncated", False)),
            "truncation_reasons": list(sci_data.get("truncation_reasons") or ()),
            "truncation_events": list(sci_data.get("truncation_events") or ()),
            "missing_dependency": sci_data.get("missing_dependency"),
            "cas_uri": sci_handle["uri"],
        }
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="ok",
            summary_text=(
                f"Inspected {data_file.name} ({sci_data.get('format')}): "
                f"{len(preview_rows)} preview row(s), truncated={payload['truncated']}."
            ),
            payload=payload,
            cas=ctx.cas,
            bundle_id=bundle_id if manifest is not None else None,
            adapter_versions={"sci_data_reader": "0.4.0"},
            handles=[sci_handle],
            wall_ms=wall_ms,
            cache_hit=False,
            raw_bytes_suppressed=sci_handle["bytes"],
            parse_calls=0,
        )

    if manifest is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="failed_deterministic",
            summary_text=f"Bundle not found: {bundle_id}.",
            payload={
                "error": {"code": "BUNDLE_NOT_FOUND", "message": f"Unknown bundle {bundle_id}"}
            },
            wall_ms=wall_ms,
        )

    if eff_mode in ("fts", "regex"):
        if not query or not query.strip():
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"bundle_query(mode={eff_mode!r}) requires a non-empty query string.",
                payload={"error": {"code": "UNSUPPORTED_INPUT", "message": "query is required"}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        hits = ctx.ir_store.search_text(
            bundle_id,
            query,
            regex=(eff_mode == "regex"),
            limit=safe_offset + capped_limit,
        )
        window = hits[safe_offset : safe_offset + capped_limit]
        truncated = len(hits) > safe_offset + capped_limit
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="ok",
            summary_text=f"{eff_mode.upper()} query {query!r} on {bundle_id}: {len(window)} hit(s).",
            payload={
                "mode": eff_mode,
                "query": query,
                "offset": safe_offset,
                "limit": capped_limit,
                "returned": len(window),
                "truncated": truncated,
                "hits": window,
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"ir_store": "0.4.0"},
            wall_ms=wall_ms,
            cache_hit=True,
            parse_calls=0,
        )

    if eff_mode == "table_slice":
        tables_list = [
            t.get("table_id") for t in (manifest.get("tables") or ()) if isinstance(t, Mapping)
        ]
        eff_tid = table_id
        if not eff_tid and len(tables_list) == 1 and isinstance(tables_list[0], str):
            eff_tid = tables_list[0]
        if not eff_tid:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"table_id required for table_slice; available: {tables_list[:10]}",
                payload={
                    "error": {"code": "UNSUPPORTED_INPUT", "message": "table_id required"},
                    "available_table_ids": tables_list[:20],
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        try:
            sliced = ctx.ir_store.slice_table(
                bundle_id,
                eff_tid,
                offset=safe_offset,
                limit=capped_limit,
                col_filter=col_filter,
            )
        except KeyError as exc:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"Table {eff_tid!r} not found in {bundle_id}.",
                payload={
                    "error": {"code": "UNSUPPORTED_INPUT", "message": str(exc)},
                    "available_table_ids": tables_list[:20],
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="ok",
            summary_text=(
                f"Table {eff_tid} slice [{safe_offset}:{safe_offset + sliced['returned_rows']}] "
                f"of {sliced['total_rows']} rows ({sliced['total_cols']} cols)."
            ),
            payload={"mode": "table_slice", **sliced},
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"ir_store": "0.4.0"},
            handles=[
                {
                    "uri": f"manusift://bundle/{bundle_id}/table/{eff_tid}",
                    "kind": "table_slice",
                    "sha256": str(manifest.get("doc_hash") or ""),
                    "bytes": 0,
                    "summary": f"Table {eff_tid} ({sliced['total_rows']} rows)",
                    "media_type": "application/json",
                }
            ],
            wall_ms=wall_ms,
            cache_hit=True,
            parse_calls=0,
        )

    if eff_mode == "equation_ast":
        doc = ctx.ir_store.load_bundle(bundle_id) or {}
        equations = list((doc.get("metadata") or {}).get("equations") or ())
        window = equations[safe_offset : safe_offset + capped_limit]
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="ok",
            summary_text=f"Equations for {bundle_id}: {len(window)} of {len(equations)}.",
            payload={
                "mode": "equation_ast",
                "total": len(equations),
                "offset": safe_offset,
                "limit": capped_limit,
                "truncated": len(equations) > safe_offset + capped_limit,
                "equations": window,
            },
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"ir_store": "0.4.0"},
            wall_ms=wall_ms,
            cache_hit=True,
            parse_calls=0,
        )

    meta = dict(manifest.get("metadata") or {})
    primary_path = str(meta.get("primary_path") or "")
    pdf_file = existing_file_path(primary_path)
    if eff_mode in ("page_render", "panel_crop", "curve_series"):
        if pdf_file is None or pdf_file.suffix.lower() != ".pdf":
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"mode={eff_mode!r} requires a PDF primary source for {bundle_id}.",
                payload={
                    "error": {"code": "UNSUPPORTED_INPUT", "message": "Primary file is not a PDF"}
                },
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )

        target_page = int(page_0idx or 0)
        cache_key = ctx.state_db.compute_cache_key(
            f"bundle_query:{eff_mode}",
            {
                "bundle_id": bundle_id,
                "page_0idx": target_page if eff_mode != "curve_series" else page_0idx,
                "dpi": int(dpi),
                "bbox": bbox,
            },
        )
        cached = ctx.state_db.cache_get(cache_key)
        if cached is not None and isinstance(cached.get("result"), Mapping):
            c_res = dict(cached["result"])
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="ok",
                summary_text=f"Cache hit for {eff_mode} on {bundle_id} page {target_page}.",
                payload=dict(c_res.get("payload") or {}),
                cas=ctx.cas,
                bundle_id=bundle_id,
                adapter_versions={eff_mode: "0.4.0"},
                handles=list(c_res.get("handles") or ()),
                wall_ms=wall_ms,
                cache_hit=True,
                parse_calls=0,
            )

        if eff_mode == "page_render":
            wres = await ctx.worker_manager.run_command(
                "render-page",
                {
                    "pdf_path": str(pdf_file),
                    "page_0idx": target_page,
                    "dpi": int(dpi),
                    "bbox": bbox,
                },
                timeout_s=60.0,
            )
            if not wres.ok:
                wall_ms = int((time.perf_counter() - t0) * 1000)
                return build_dual_channel_result(
                    tool="bundle_query",
                    status="failed_deterministic",
                    summary_text=f"page_render failed: {wres.error}",
                    payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                    bundle_id=bundle_id,
                    wall_ms=wall_ms,
                )
            data = wres.result
            sha = str(data.get("sha256") or "")
            uri = str(data.get("uri") or f"manusift://cas/{sha}")
            nbytes = int(data.get("byte_size", 0))
            handle = {
                "uri": uri,
                "kind": "image_crop",
                "sha256": sha,
                "bytes": nbytes,
                "summary": f"Rendered page {target_page} PNG at {dpi} DPI",
                "media_type": "image/png",
            }
            payload = {
                "mode": "page_render",
                "page_0idx": target_page,
                "dpi": int(dpi),
                "sha256": sha,
                "uri": uri,
                "bytes": nbytes,
            }
            ctx.state_db.cache_set(
                cache_key, f"bundle_query:{eff_mode}", {"payload": payload, "handles": [handle]}
            )
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="ok",
                summary_text=f"Rendered {bundle_id} page {target_page} ({nbytes} B) to {uri}.",
                payload=payload,
                cas=ctx.cas,
                bundle_id=bundle_id,
                adapter_versions={"page_render": "0.4.0"},
                handles=[handle],
                wall_ms=wall_ms,
                cache_hit=False,
                raw_bytes_suppressed=nbytes,
                parse_calls=0,
            )

        if eff_mode == "panel_crop":
            wres = await ctx.worker_manager.run_command(
                "segment-panels",
                {"pdf_path": str(pdf_file), "page_0idx": target_page, "dpi": int(dpi)},
                timeout_s=90.0,
            )
            if not wres.ok:
                wall_ms = int((time.perf_counter() - t0) * 1000)
                return build_dual_channel_result(
                    tool="bundle_query",
                    status="failed_deterministic",
                    summary_text=f"panel_crop failed: {wres.error}",
                    payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                    bundle_id=bundle_id,
                    wall_ms=wall_ms,
                )
            panels_raw = list(wres.result.get("panels") or ())
            panel_handles: list[dict[str, Any]] = []
            panels_compact: list[dict[str, Any]] = []
            suppressed = 0
            for idx, panel in enumerate(panels_raw):
                if not isinstance(panel, Mapping):
                    continue
                p_clean = {k: v for k, v in panel.items() if k not in ("png_b64", "image_b64")}
                panels_compact.append(p_clean)
                uri = str(panel.get("uri") or "")
                if uri.startswith("manusift://"):
                    nbytes = int(panel.get("byte_size", 0))
                    suppressed += nbytes
                    panel_handles.append(
                        {
                            "uri": uri,
                            "kind": "image_crop",
                            "sha256": str(panel.get("sha256") or ""),
                            "bytes": nbytes,
                            "summary": f"Panel {idx} on page {target_page}",
                            "media_type": "image/png",
                        }
                    )
            payload = {
                "mode": "panel_crop",
                "page_0idx": target_page,
                "panel_count": len(panels_compact),
                "panels": panels_compact[:12],
            }
            ctx.state_db.cache_set(
                cache_key,
                f"bundle_query:{eff_mode}",
                {"payload": payload, "handles": panel_handles},
            )
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="ok",
                summary_text=f"Segmented {len(panels_compact)} panel(s) on {bundle_id} page {target_page}.",
                payload=payload,
                cas=ctx.cas,
                bundle_id=bundle_id,
                adapter_versions={"panel_crop": "0.4.0"},
                handles=panel_handles,
                wall_ms=wall_ms,
                cache_hit=False,
                raw_bytes_suppressed=suppressed,
                parse_calls=0,
            )

        wres = await ctx.worker_manager.run_command(
            "vector-curves",
            {"pdf_path": str(pdf_file), "page_0idx": page_0idx},
            timeout_s=90.0,
        )
        if not wres.ok:
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="bundle_query",
                status="failed_deterministic",
                summary_text=f"curve_series failed: {wres.error}",
                payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
                bundle_id=bundle_id,
                wall_ms=wall_ms,
            )
        curve_handle = ctx.store_json_artifact(
            wres.result,
            kind="data_profile",
            summary=f"Extracted vector curves for {bundle_id}",
        )
        polylines = list(wres.result.get("polylines") or wres.result.get("curves") or ())
        payload = {
            "mode": "curve_series",
            "page_0idx": page_0idx,
            "curve_count": len(polylines),
            "cas_uri": curve_handle["uri"],
        }
        ctx.state_db.cache_set(
            cache_key, f"bundle_query:{eff_mode}", {"payload": payload, "handles": [curve_handle]}
        )
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="bundle_query",
            status="ok",
            summary_text=f"Extracted {len(polylines)} vector curve(s) from {bundle_id}.",
            payload=payload,
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"curve_series": "0.4.0"},
            handles=[curve_handle],
            wall_ms=wall_ms,
            cache_hit=False,
            raw_bytes_suppressed=curve_handle["bytes"],
            parse_calls=0,
        )

    wall_ms = int((time.perf_counter() - t0) * 1000)
    return build_dual_channel_result(
        tool="bundle_query",
        status="failed_deterministic",
        summary_text=f"Unsupported bundle_query mode: {mode!r}.",
        payload={
            "error": {
                "code": "UNSUPPORTED_INPUT",
                "message": (
                    "Supported modes: fts, regex, table_slice, equation_ast, page_render, "
                    f"panel_crop, curve_series, sci_data (got {mode!r})"
                ),
            }
        },
        bundle_id=bundle_id,
        wall_ms=wall_ms,
    )


async def handle_claims_extract(
    ctx: ManuSiftContext,
    *,
    bundle_id: str,
    table_ids: Sequence[str] | None = None,
    claim_types: Sequence[str] | None = None,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #4: Extract anchored target table cells (half-ULP decimals), stat triples, equations, charts."""
    t0 = time.perf_counter()
    doc = ctx.ir_store.load_bundle(bundle_id)
    if doc is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="claims_extract",
            status="failed_deterministic",
            summary_text=f"Bundle not found: {bundle_id}.",
            payload={
                "error": {"code": "BUNDLE_NOT_FOUND", "message": f"Unknown bundle {bundle_id}"}
            },
            wall_ms=wall_ms,
        )

    norm_tids = sorted({str(t) for t in (table_ids or ()) if str(t).strip()})
    norm_types = sorted({str(c) for c in (claim_types or ()) if str(c).strip()})
    cache_key = ctx.state_db.compute_cache_key(
        "claims_extract",
        {"bundle_id": bundle_id, "table_ids": norm_tids, "claim_types": norm_types},
    )
    cached = ctx.state_db.cache_get(cache_key)
    if cached is not None and isinstance(cached.get("result"), Mapping):
        c_data = dict(cached["result"])
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="claims_extract",
            status="ok",
            summary_text=f"Cache hit for claims_extract on {bundle_id} ({c_data.get('graph_id')}).",
            payload=dict(c_data.get("payload") or {}),
            cas=ctx.cas,
            bundle_id=bundle_id,
            adapter_versions={"extract_targets": "0.4.0"},
            handles=list(c_data.get("handles") or ()),
            wall_ms=wall_ms,
            cache_hit=True,
            parse_calls=0,
        )

    wres = await ctx.worker_manager.run_command(
        "extract-targets", {"doc_dict": doc}, timeout_s=120.0
    )
    if not wres.ok:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="claims_extract",
            status="failed_deterministic",
            summary_text=f"claims_extract worker failed: {wres.error}",
            payload={"error": {"code": "WORKER_CRASHED", "message": wres.error}},
            bundle_id=bundle_id,
            wall_ms=wall_ms,
        )

    raw_targets = dict(wres.result)
    cells = list(raw_targets.get("target_cells") or ())
    if norm_tids:
        tid_set = set(norm_tids)
        cells = [c for c in cells if isinstance(c, Mapping) and c.get("table_id") in tid_set]

    stat_claims = list(raw_targets.get("stat_claims") or ())
    equations = list(raw_targets.get("equations") or ())
    chart_targets = dict(raw_targets.get("chart_targets") or {})
    if norm_types:
        type_set = set(norm_types)
        if "table_cells" not in type_set:
            cells = []
        if "stat_claims" not in type_set:
            stat_claims = []
        if "equations" not in type_set:
            equations = []
        if "chart_targets" not in type_set:
            chart_targets = {"bar_charts": [], "forest_plots": []}

    full_graph = {
        "bundle_id": bundle_id,
        "table_inventory": raw_targets.get("table_inventory") or [],
        "target_cells": cells,
        "stat_claims": stat_claims,
        "equations": equations,
        "chart_targets": chart_targets,
    }
    graph_handle = ctx.store_json_artifact(
        full_graph,
        kind="receipt",
        summary=f"Full ClaimAndTargetGraph for {bundle_id}",
    )
    graph_id = f"grph_{graph_handle['sha256'][:12]}"

    counts = {
        "table_cells": len(cells),
        "stat_claims": len(stat_claims),
        "equations": len(equations),
        "bar_charts": len(chart_targets.get("bar_charts") or ()),
        "forest_plots": len(chart_targets.get("forest_plots") or ()),
    }
    payload = {
        "graph_id": graph_id,
        "bundle_id": bundle_id,
        "claim_counts_by_type": counts,
        "target_cells_preview": [
            {
                "table_id": c.get("table_id"),
                "cell_ref": c.get("cell_ref"),
                "row_label": c.get("row_label"),
                "col_label": c.get("col_label"),
                "numeric_value": c.get("numeric_value"),
                "decimals": c.get("decimals"),
                "unit": c.get("unit"),
            }
            for c in cells[:10]
            if isinstance(c, Mapping)
        ],
        "stat_claims_preview": stat_claims[:8],
        "equations_preview": equations[:6],
        "full_graph_uri": graph_handle["uri"],
    }
    ctx.state_db.cache_set(
        cache_key,
        "claims_extract",
        {"graph_id": graph_id, "payload": payload, "handles": [graph_handle]},
    )
    ctx.cache_set_json("graph_bundle", graph_id, {"bundle_id": bundle_id})

    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = (
        f"Extracted {graph_id} for {bundle_id}: {counts['table_cells']} target cells, "
        f"{counts['stat_claims']} stat claims, {counts['equations']} equations."
    )
    return build_dual_channel_result(
        tool="claims_extract",
        status="ok",
        summary_text=summary,
        payload=payload,
        cas=ctx.cas,
        bundle_id=bundle_id,
        adapter_versions={"extract_targets": "0.4.0"},
        handles=[graph_handle],
        wall_ms=wall_ms,
        cache_hit=False,
        raw_bytes_suppressed=graph_handle["bytes"],
        parse_calls=0,
    )


__all__ = [
    "handle_artifacts_resolve",
    "handle_bundle_inspect",
    "handle_bundle_query",
    "handle_claims_extract",
    "handle_paper_ingest",
]
