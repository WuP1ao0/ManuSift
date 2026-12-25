"""MCP Tools #1-#5: Source-first ingest, zero-reparse inspection/query, claims & artifact resolution."""

from __future__ import annotations

import ipaddress
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from manusift_primitives.cas import compute_bundle_hash
from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.escalation import EscalationCode
from manusift_primitives.path_utils import existing_dir_path, existing_file_path

from .context import ManuSiftContext
from .envelope import (
    ManuSiftMcpResponse,
    build_dual_channel_result,
)

_RESTRICTED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "request_only",
        re.compile(
            r"\b(?:available (?:upon|on) (?:reasonable )?request|contact (?:the )?corresponding author)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "dua_nda_restricted",
        re.compile(
            r"\b(?:icpsr|dbgap|mimic|physionet|restricted[- ]access|data use agreement|\bdua\b|\bnda\b|controlled[- ]access)\b",
            re.IGNORECASE,
        ),
    ),
)


def _classify_artifact_ref(raw: str) -> tuple[str, str]:
    cleaned = raw.strip()
    low = cleaned.lower()
    if low.startswith("swh:1:"):
        return "code_archive", "SoftwareHeritage"
    if low.startswith("rrid:"):
        return "reagent_rrid", "RRID"
    if low.startswith("arxiv:") or "arxiv.org" in low:
        return "preprint", "arXiv"
    if re.match(r"^(?:gse|gsm|gpl)\d+$", low):
        return "bio_accession", "GEO"
    if re.match(r"^(?:prjna|prjeb|prjdb|srp|srr|erp|drp|err|drr)\d+$", low):
        return "bio_accession", "SRA/BioProject"
    if re.match(r"^pxd\d+$", low):
        return "bio_accession", "ProteomeXchange"
    if low.startswith("pdb:") or "rcsb.org" in low:
        return "bio_accession", "PDB"
    if re.match(r"^nct\d+", low):
        return "trial_registry", "ClinicalTrials.gov"
    if "github.com" in low:
        return "code_repo", "GitHub"
    if "gitlab.com" in low or "gitlab." in low:
        return "code_repo", "GitLab"
    if "bitbucket.org" in low:
        return "code_repo", "Bitbucket"
    if "codeocean.com" in low:
        return "code_repo", "CodeOcean"
    if "huggingface.co" in low:
        return "model_or_data_repo", "HuggingFace"
    if "zenodo.org" in low or "10.5281/zenodo" in low:
        return "data_repo", "Zenodo"
    if "dataverse" in low:
        return "data_repo", "Dataverse"
    if "osf.io" in low or "10.17605/osf.io" in low:
        return "data_repo", "OSF"
    if "datadryad.org" in low or "10.5061/dryad" in low:
        return "data_repo", "Dryad"
    if "figshare.com" in low or "10.6084/m9.figshare" in low:
        return "data_repo", "Figshare"
    if "icpsr.umich.edu" in low:
        return "restricted_data_repo", "ICPSR"
    if "physionet.org" in low:
        return "restricted_data_repo", "PhysioNet"
    if "softwareheritage.org" in low:
        return "code_archive", "SoftwareHeritage"
    if "doi.org/" in low or re.match(r"^10\.\d{4,9}/", cleaned):
        return "doi", "DOI"
    if low.startswith(("http://", "https://")):
        return "url", "URL"
    return "identifier", "Identifier"


def _is_safe_public_http_url(url: str) -> bool:
    """Block SSRF targets (loopback, RFC1918, link-local, non-http/https)."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass
    return True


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
    path: str,
    companion_paths: Sequence[str] | None = None,
    figure_mode: str = "reproduction",
    check_prompt_injection: bool = True,
    force_reparse: bool = False,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #1: Source-first ingest with zero-pickle IR caching and prompt-injection preflight."""
    t0 = time.perf_counter()
    eff_mode = "fast" if figure_mode == "fast" else "reproduction"
    escalations: list[dict[str, Any]] = []

    file_p = existing_file_path(path)
    dir_p = existing_dir_path(path) if file_p is None else None
    if file_p is None and dir_p is None:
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

    if dir_p is not None:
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
        if primary_file is not None and primary_file.suffix.lower() == ".tex":
            parser_tier = "latex_source"

    if primary_file is None:
        wall_ms = int((time.perf_counter() - t0) * 1000)
        return build_dual_channel_result(
            tool="paper_ingest",
            status="failed_deterministic",
            summary_text=f"No manuscript PDF or LaTeX source found at {path!r}.",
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
            "figure_mode": eff_mode,
            "check_prompt_injection": bool(check_prompt_injection),
        },
    )

    if not force_reparse:
        existing_manifest = ctx.ir_store.load_manifest(bundle_id)
        cached_entry = ctx.state_db.cache_get(cache_key)
        if existing_manifest is not None and cached_entry is not None:
            cached_payload = dict(cached_entry.get("result") or {})
            wall_ms = int((time.perf_counter() - t0) * 1000)
            return build_dual_channel_result(
                tool="paper_ingest",
                status="ok",
                summary_text=(
                    f"Cache hit for {bundle_id} ({existing_manifest.get('page_count', 0)} pages, "
                    f"{existing_manifest.get('table_count', 0)} tables, parse_calls=0)."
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
                        "summary": f"Bundle outline for {bundle_id}",
                        "media_type": "application/json",
                    }
                ],
                escalations=escalations,
                wall_ms=wall_ms,
                cache_hit=True,
                parse_calls=0,
            )

    worker_params: dict[str, Any] = {
        "companion_paths": resolved_companions or None,
        "figure_mode": eff_mode,
        "check_prompt_injection": bool(check_prompt_injection),
    }
    if parser_tier == "latex_source":
        worker_params["latex_path"] = str(resolved_primary)
    else:
        worker_params["pdf_path"] = str(resolved_primary)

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

    merged_meta = {
        **dict(doc_dict.get("metadata") or {}),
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
        "primary_path": str(resolved_primary),
        "companion_paths": resolved_companions,
        "artifact_links": artifact_links,
        "metadata": merged_meta,
    }
    manifest = ctx.ir_store.save_bundle(bundle_id, doc_to_save)

    if prompt_injection.get("flagged"):
        ctx.state_db.record_ledger_check(
            check_id=f"chk_sec_{doc_hash[:10]}",
            bundle_id=bundle_id,
            verifier="pdf_security",
            status="flagged",
            payload=prompt_injection,
        )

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
        "truncation_flags": trunc_flags,
        "coverage_status": str(coverage.get("sufficiency_status", "sufficient")),
        "ceiling_tier": str(coverage.get("ceiling_tier", "L1_INTERNAL_CONSISTENCY")),
    }
    ctx.state_db.cache_set(cache_key, "paper_ingest", payload)

    wall_ms = int((time.perf_counter() - t0) * 1000)
    sec_note = " [PROMPT_INJECTION_FLAGGED]" if prompt_injection.get("flagged") else ""
    summary = (
        f"Ingested {bundle_id} ({parser_tier}): {manifest.get('page_count', 0)} pages, "
        f"{manifest.get('table_count', 0)} tables, {manifest.get('figure_count', 0)} figures, "
        f"{len(artifact_links)} links{sec_note}."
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
                "summary": f"Zero-reparse outline for {bundle_id}",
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

    payload: dict[str, Any] = {
        "bundle_id": bundle_id,
        "doc_hash": manifest.get("doc_hash"),
        "title": manifest.get("title", ""),
        "pub_date": manifest.get("pub_date"),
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
        "truncation_flags": trunc_flags,
        "coverage": coverage,
    }

    wall_ms = int((time.perf_counter() - t0) * 1000)
    summary = (
        f"Bundle {bundle_id}: {manifest.get('page_count', 0)} pages, "
        f"{manifest.get('table_count', 0)} tables, {manifest.get('figure_count', 0)} figures, "
        f"{len(links)} artifact links (coverage={coverage.get('sufficiency_status', 'unknown')})."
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
                "summary": f"Full outline JSON for {bundle_id}",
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
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #3: Zero-reparse FTS/regex/table/equation queries + worker render/panel/curve CAS handles."""
    t0 = time.perf_counter()
    manifest = ctx.ir_store.load_manifest(bundle_id)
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

    eff_mode = mode.strip().lower()
    capped_limit = max(1, min(int(limit), 50))
    safe_offset = max(0, int(offset))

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
                "message": f"Supported modes: fts, regex, table_slice, equation_ast, page_render, panel_crop, curve_series (got {mode!r})",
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


async def handle_artifacts_resolve(
    ctx: ManuSiftContext,
    *,
    bundle_id: str | None = None,
    urls_or_ids: Sequence[str] | None = None,
    verify_links: bool = False,
    timeout_s: float = 5.0,
) -> tuple[str, ManuSiftMcpResponse]:
    """Tool #5: Classify scholarly code/data links, flag DAS blockers, optional polite HEAD check."""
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
        if not text:
            continue
        kind, label = _classify_artifact_ref(text)
        raw_items.append({"kind": kind, "label": label, "url_or_path": text, "resolved": False})

    resolved: list[dict[str, Any]] = []
    restricted_gates: list[dict[str, Any]] = []
    seen_norm: set[str] = set()

    for item in raw_items:
        target = str(item.get("url_or_path") or "").strip()
        if not target:
            continue
        norm = target.lower()
        if norm in seen_norm:
            continue
        seen_norm.add(norm)

        kind, label = _classify_artifact_ref(target)
        eff_kind = str(item.get("kind") or kind)
        eff_label = str(item.get("label") or label)

        gate_kind: str | None = None
        for g_name, pat in _RESTRICTED_PATTERNS:
            if pat.search(target):
                gate_kind = g_name
                break
        if eff_kind == "restricted_data_repo":
            gate_kind = "dua_nda_restricted"

        if gate_kind is not None:
            restricted_gates.append(
                {
                    "gate": gate_kind,
                    "source": target,
                    "label": eff_label,
                    "owner": "policy_gate"
                    if gate_kind == "dua_nda_restricted"
                    else "author_artifact",
                }
            )
            continue

        resolved.append(
            {
                "kind": eff_kind,
                "registry": eff_label,
                "url_or_id": target,
                "liveness": "not_checked",
            }
        )

    if verify_links and resolved:
        import httpx

        headers = {"User-Agent": "ManuSift/0.4.0 (+https://github.com/manusift)"}
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=max(1.0, min(float(timeout_s), 20.0)),
            headers=headers,
        ) as client:
            for entry in resolved[:15]:
                url = str(entry["url_or_id"])
                if not url.lower().startswith(("http://", "https://")):
                    continue
                if not _is_safe_public_http_url(url):
                    entry["liveness"] = "blocked_ssrf_policy"
                    continue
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
                "source": "data_availability_statement",
                "label": "Available upon request",
                "owner": "author_artifact",
            }
        )
    if availability.get("raw_data_unavailable"):
        restricted_gates.append(
            {
                "gate": "raw_data_unavailable",
                "source": "data_availability_statement",
                "label": "Raw data unavailable",
                "owner": "author_artifact",
            }
        )
    if availability.get("restricted_access"):
        restricted_gates.append(
            {
                "gate": "dua_nda_restricted",
                "source": "data_availability_statement",
                "label": "Restricted / DUA / NDA access",
                "owner": "policy_gate",
            }
        )

    blockers: list[dict[str, Any]] = []
    escalations: list[dict[str, Any]] = []
    if restricted_gates or availability.get("fast_fail_data_blocked"):
        first_gate = (
            restricted_gates[0]
            if restricted_gates
            else {"gate": "request_only", "owner": "author_artifact"}
        )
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
            r["kind"] in ("data_repo", "model_or_data_repo", "bio_accession") for r in resolved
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
                            "ref": "data_availability_statement",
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
                "has_data_repo": any(
                    r["kind"] in ("data_repo", "model_or_data_repo", "bio_accession")
                    for r in resolved
                ),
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
    "handle_artifacts_resolve",
    "handle_bundle_inspect",
    "handle_bundle_query",
    "handle_claims_extract",
    "handle_paper_ingest",
]
