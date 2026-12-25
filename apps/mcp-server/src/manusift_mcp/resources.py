"""MCP ``manusift://`` Resource Template handlers (zero-reparse CAS & IR reads).

Exposes seven deterministic resource templates:
- ``manusift://cas/{sha256}``
- ``manusift://bundle/{bundle_id}/outline``
- ``manusift://bundle/{bundle_id}/table/{table_id}``
- ``manusift://run/{run_id}/logs/{stream}``
- ``manusift://ledger/{ledger_id}/report``
- ``manusift://ledger/{ledger_id}/rocrate``
- ``manusift://graph/{graph_id}/claims``
"""

from __future__ import annotations

import json
from typing import Any

from manusift_runtime.log_compactor import read_log_slice
from manusift_sandbox.exporter import build_ro_crate_manifest

from .context import ManuSiftContext
from .tools_sandbox import load_export_metadata

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PDF_MAGIC = b"%PDF-"


RESOURCE_TEMPLATE_URIS: tuple[str, ...] = (
    "manusift://cas/{sha256}",
    "manusift://bundle/{bundle_id}/outline",
    "manusift://bundle/{bundle_id}/table/{table_id}",
    "manusift://run/{run_id}/logs/{stream}",
    "manusift://ledger/{ledger_id}/report",
    "manusift://ledger/{ledger_id}/rocrate",
    "manusift://graph/{graph_id}/claims",
)


def read_cas_resource(ctx: ManuSiftContext, sha256: str) -> bytes | str:
    """Read an immutable CAS blob by validated 64-hex SHA-256."""
    raw = ctx.cas.get_bytes(sha256)
    if raw.startswith(_PNG_MAGIC) or raw.startswith(_PDF_MAGIC):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def read_bundle_outline_resource(ctx: ManuSiftContext, bundle_id: str) -> str:
    """Read compact zero-reparse bundle outline & inventory JSON."""
    manifest = ctx.ir_store.load_manifest(bundle_id)
    if manifest is None:
        raise KeyError(f"Bundle not found in IR store: {bundle_id}")

    meta = dict(manifest.get("metadata") or {})
    outline = {
        "bundle_id": manifest["bundle_id"],
        "doc_hash": manifest.get("doc_hash"),
        "title": manifest.get("title", ""),
        "pub_date": manifest.get("pub_date"),
        "ir_schema_version": manifest.get("ir_schema_version"),
        "parser_tier": meta.get("parser_tier", "unknown"),
        "page_count": manifest.get("page_count", 0),
        "text_block_count": manifest.get("text_block_count", 0),
        "table_count": manifest.get("table_count", 0),
        "figure_count": manifest.get("figure_count", 0),
        "tables": manifest.get("tables") or [],
        "artifact_links": manifest.get("artifact_links") or [],
        "security_preflight": meta.get("prompt_injection") or {},
        "coverage": meta.get("coverage") or {},
        "parse_calls": 0,
    }
    return json.dumps(outline, ensure_ascii=False, indent=2, sort_keys=True)


def read_bundle_table_resource(
    ctx: ManuSiftContext,
    bundle_id: str,
    table_id: str,
    *,
    offset: int = 0,
    limit: int = 50,
) -> str:
    """Read a paginated zero-reparse table slice JSON."""
    sliced = ctx.ir_store.slice_table(bundle_id, table_id, offset=offset, limit=limit)
    return json.dumps(sliced, ensure_ascii=False, indent=2, sort_keys=True)


def read_run_logs_resource(
    ctx: ManuSiftContext,
    run_id: str,
    stream: str,
    *,
    offset_lines: int = 0,
    limit_lines: int = 200,
) -> str:
    """Read a cursor-paginated log slice for ``run_id`` and ``stream`` from CAS."""
    run = ctx.state_db.get_run(run_id)
    if run is None:
        raise KeyError(f"Run not found: {run_id}")

    telemetry = dict(run.get("telemetry") or {})
    log_handles = dict(telemetry.get("log_handles") or {})
    sha = log_handles.get(stream) or log_handles.get("combined")
    if not sha:
        raw_handle = str(run.get("log_handle") or "")
        if raw_handle.startswith("manusift://cas/"):
            sha = raw_handle.removeprefix("manusift://cas/")

    if not isinstance(sha, str) or not sha:
        raise KeyError(f"No CAS log stored for run {run_id!r} stream {stream!r}")

    sliced = read_log_slice(ctx.cas, sha, offset_lines=offset_lines, limit_lines=limit_lines)
    return str(sliced["text"])


def read_ledger_report_resource(ctx: ManuSiftContext, ledger_id: str) -> str:
    """Read an immutable verification ledger receipt JSON by ``ledger_id`` or ``bundle_id``."""
    cached = ctx.cache_get_json("ledger_receipt", ledger_id)
    if cached is None:
        cached = ctx.cache_get_json("ledger_latest", ledger_id)
    if cached is None:
        raise KeyError(f"Ledger receipt not found: {ledger_id}")

    sha = cached.get("sha256")
    if isinstance(sha, str) and sha and ctx.cas.has_blob(sha):
        return ctx.cas.get_bytes(sha).decode("utf-8")
    return json.dumps(cached, ensure_ascii=False, indent=2, sort_keys=True)


def read_ledger_rocrate_resource(ctx: ManuSiftContext, ledger_id: str) -> str:
    """Build live RO-Crate 1.1 JSON-LD manifest from StateDB + CAS for ``ledger_id``/``bundle_id``."""
    bundle_meta, ledger, env_spec, artifact_entries = load_export_metadata(
        ctx,
        ledger_id=ledger_id,
    )
    if not bundle_meta and not ledger:
        raise KeyError(f"Ledger or bundle not found for RO-Crate export: {ledger_id}")
    manifest = build_ro_crate_manifest(
        bundle_meta,
        ledger,
        artifact_entries,
        env_spec=env_spec,
    )
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)


def read_graph_claims_resource(ctx: ManuSiftContext, graph_id: str) -> str:
    """Export canonical SQLite provenance graph snapshot JSON for ``graph_id`` (or ``bundle_id``)."""
    resolved_id = graph_id
    mapped = ctx.cache_get_json("graph_bundle", graph_id)
    if mapped is not None and isinstance(mapped.get("bundle_id"), str) and mapped["bundle_id"]:
        resolved_id = mapped["bundle_id"]
    snapshot = ctx.graph.export_graph_snapshot(resolved_id)
    return json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)


def register_resources(server: Any, ctx: ManuSiftContext) -> None:
    """Register all seven canonical ``manusift://`` resource templates on ``server``."""

    @server.resource(
        "manusift://cas/{sha256}",
        name="cas_blob",
        title="CAS Blob",
        description="Read an immutable content-addressed artifact blob by SHA-256.",
    )
    def _res_cas(sha256: str) -> bytes | str:
        return read_cas_resource(ctx, sha256)

    @server.resource(
        "manusift://bundle/{bundle_id}/outline",
        name="bundle_outline",
        title="Bundle Outline",
        description="Read zero-reparse bundle manifest, outline, tables, links, and coverage.",
        mime_type="application/json",
    )
    def _res_outline(bundle_id: str) -> str:
        return read_bundle_outline_resource(ctx, bundle_id)

    @server.resource(
        "manusift://bundle/{bundle_id}/table/{table_id}",
        name="bundle_table_slice",
        title="Bundle Table Slice",
        description="Read paginated zero-reparse table rows and headers for a bundle table.",
        mime_type="application/json",
    )
    def _res_table(bundle_id: str, table_id: str) -> str:
        return read_bundle_table_resource(ctx, bundle_id, table_id)

    @server.resource(
        "manusift://run/{run_id}/logs/{stream}",
        name="run_log_stream",
        title="Run Log Stream",
        description="Read paginated stdout/stderr/combined log window for an execution run.",
        mime_type="text/plain",
    )
    def _res_logs(run_id: str, stream: str) -> str:
        return read_run_logs_resource(ctx, run_id, stream)

    @server.resource(
        "manusift://ledger/{ledger_id}/report",
        name="ledger_report_receipt",
        title="Verification Ledger Receipt",
        description="Read immutable L0-L5 reproducibility ledger receipt JSON.",
        mime_type="application/json",
    )
    def _res_ledger(ledger_id: str) -> str:
        return read_ledger_report_resource(ctx, ledger_id)

    @server.resource(
        "manusift://ledger/{ledger_id}/rocrate",
        name="ledger_rocrate_manifest",
        title="RO-Crate 1.1 JSON-LD Manifest",
        description="Read live RO-Crate 1.1 JSON-LD provenance manifest for a ledger or bundle.",
        mime_type="application/ld+json",
    )
    def _res_rocrate(ledger_id: str) -> str:
        return read_ledger_rocrate_resource(ctx, ledger_id)

    @server.resource(
        "manusift://graph/{graph_id}/claims",
        name="provenance_graph_claims",
        title="Provenance Graph Claims Snapshot",
        description="Read deterministic SQLite provenance graph snapshot for a bundle or claim graph.",
        mime_type="application/json",
    )
    def _res_graph_claims(graph_id: str) -> str:
        return read_graph_claims_resource(ctx, graph_id)


__all__ = [
    "RESOURCE_TEMPLATE_URIS",
    "read_bundle_outline_resource",
    "read_bundle_table_resource",
    "read_cas_resource",
    "read_graph_claims_resource",
    "read_ledger_report_resource",
    "read_ledger_rocrate_resource",
    "read_run_logs_resource",
    "register_resources",
]
