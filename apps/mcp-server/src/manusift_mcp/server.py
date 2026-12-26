"""Layer 3 thin MCP server shell exposing 15 composable tools & 7 ``manusift://`` resource templates.

Supports ``--transport stdio`` (default), ``--transport streamable-http``, and the
air-gapped offline replay CLI subcommand ``manusift-mcp replay --offline --crate <dir>``.
Strictly forbids any writes to ``stdout`` (all logging routed to ``sys.stderr``)
and lazily imports the MCP transport framework inside ``create_mcp_server()`` so
``import manusift_mcp`` stays fast and free of optional HTTP dependencies.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any

from .context import ManuSiftContext
from .envelope import to_mcp_call_tool_result
from .resources import register_resources
from .tools_exec import (
    handle_env_plan,
    handle_job_cancel,
    handle_job_inspect,
    handle_run_execute,
)
from .tools_ingest import (
    handle_artifacts_resolve,
    handle_bundle_inspect,
    handle_bundle_query,
    handle_claims_extract,
    handle_paper_ingest,
)
from .tools_sandbox import (
    handle_artifacts_fetch,
    handle_cas_export,
    handle_env_build,
)
from .tools_verify import (
    handle_adapter_catalog,
    handle_ledger_report,
    handle_verify_run,
)

MVP_V1_TOOL_NAMES: tuple[str, ...] = (
    "paper_ingest",
    "bundle_inspect",
    "bundle_query",
    "claims_extract",
    "artifacts_resolve",
    "env_plan",
    "run_execute",
    "job_inspect",
    "job_cancel",
    "verify_run",
    "ledger_report",
    "adapter_catalog",
)

PHASE2_TOOL_NAMES: tuple[str, ...] = (
    "artifacts_fetch",
    "env_build",
    "cas_export",
)

ALL_TOOL_NAMES: tuple[str, ...] = MVP_V1_TOOL_NAMES + PHASE2_TOOL_NAMES


def _compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip JSON Schema redundancies for lean ``tools/list`` without changing call semantics.

    Pydantic ``fn_metadata.arg_model`` still validates and accepts ``null`` for optional
    arguments; only the advertised wire schema drops redundant ``anyOf: [T, null]``,
    ``default``/``title``/``description`` hints, and JSON Schema default
    ``additionalProperties: true``.
    """

    def _clean(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: _clean(v)
                for k, v in node.items()
                if k not in ("default", "title", "description")
                and not (k == "additionalProperties" and v is True)
            }
        if isinstance(node, list):
            return [_clean(item) for item in node]
        return node

    compacted = _clean(schema)
    required = set(compacted.get("required") or ())
    props = compacted.get("properties")
    if isinstance(props, dict):
        for pname, prop in list(props.items()):
            if pname in required or not isinstance(prop, dict):
                continue
            variants = prop.get("anyOf")
            if (
                isinstance(variants, list)
                and len(variants) == 2
                and any(isinstance(v, dict) and v.get("type") == "null" for v in variants)
            ):
                non_null = [
                    v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")
                ]
                if len(non_null) == 1:
                    props[pname] = _clean(non_null[0])
    return compacted


def _compact_registered_tools(server: Any) -> None:
    """Apply wire-only schema compaction to every registered MCP tool."""
    tool_manager = getattr(server, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", None)
    if not isinstance(tools, dict):
        return
    for tool in tools.values():
        params = getattr(tool, "parameters", None)
        if isinstance(params, dict):
            tool.parameters = _compact_input_schema(params)


def configure_stderr_logging(level_name: str = "WARNING") -> None:
    """Route all ManuSift MCP logging strictly to ``sys.stderr`` (MS005 stdio safety)."""
    level = getattr(logging, level_name.upper(), logging.WARNING)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)


def create_mcp_server(
    workspace_dir: str | os.PathLike[str] | None = None,
    *,
    context: ManuSiftContext | None = None,
) -> Any:
    """Create and wire the ManuSift v0.4 MCP server with all 15 tools and 7 resource templates."""
    from . import __version__

    try:
        from mcp.server.mcpserver import MCPServer as ServerCls

        server_kwargs: dict[str, Any] = {"version": __version__}
    except ModuleNotFoundError:  # pragma: no cover - mcp 1.x fallback
        from mcp.server.fastmcp import FastMCP as ServerCls  # type: ignore[no-redef]

        server_kwargs = {}
    from mcp.types import ToolAnnotations

    ctx = context if context is not None else ManuSiftContext(workspace_dir)
    server = ServerCls(
        name="manusift",
        instructions=(
            "Deterministic reproduction MCP; never guesses (never_guessed=true), "
            "bulk data via manusift:// URIs."
        ),
        **server_kwargs,
    )
    server._manusift_context = ctx

    # 1. paper_ingest
    @server.tool(
        name="paper_ingest",
        description="Ingest PDF/LaTeX/JATS into CAS IR with injection preflight.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def paper_ingest(
        path: str | None = None,
        companion_paths: list[str] | None = None,
        figure_mode: str = "reproduction",
        check_prompt_injection: bool = True,
        force_reparse: bool = False,
        jats_path: str | None = None,
    ) -> Any:
        text, resp = await handle_paper_ingest(
            ctx,
            path=path,
            companion_paths=companion_paths,
            figure_mode=figure_mode,
            check_prompt_injection=check_prompt_injection,
            force_reparse=force_reparse,
            jats_path=jats_path,
        )
        return to_mcp_call_tool_result(text, resp)

    # 2. bundle_inspect
    @server.tool(
        name="bundle_inspect",
        description="Zero-reparse bundle manifest, inventory & coverage.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def bundle_inspect(bundle_id: str) -> Any:
        text, resp = await handle_bundle_inspect(ctx, bundle_id=bundle_id)
        return to_mcp_call_tool_result(text, resp)

    # 3. bundle_query
    @server.tool(
        name="bundle_query",
        description="Query cached bundle: fts, table, equation, render, sci_data.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def bundle_query(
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
    ) -> Any:
        text, resp = await handle_bundle_query(
            ctx,
            bundle_id=bundle_id,
            mode=mode,
            query=query,
            table_id=table_id,
            page_0idx=page_0idx,
            bbox=bbox,
            dpi=dpi,
            offset=offset,
            limit=limit,
            col_filter=col_filter,
            file_path=file_path,
            key=key,
        )
        return to_mcp_call_tool_result(text, resp)

    # 4. claims_extract
    @server.tool(
        name="claims_extract",
        description="Extract anchored table cells, stats, equations & charts.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def claims_extract(
        bundle_id: str,
        table_ids: list[str] | None = None,
        claim_types: list[str] | None = None,
    ) -> Any:
        text, resp = await handle_claims_extract(
            ctx,
            bundle_id=bundle_id,
            table_ids=table_ids,
            claim_types=claim_types,
        )
        return to_mcp_call_tool_result(text, resp)

    # 5. artifacts_resolve
    @server.tool(
        name="artifacts_resolve",
        description="Classify scholarly links across 18 registries; gate NDA data.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=True,
            destructiveHint=False,
        ),
    )
    async def artifacts_resolve(
        bundle_id: str | None = None,
        urls_or_ids: list[str] | None = None,
        verify_links: bool = False,
        timeout_s: float = 5.0,
    ) -> Any:
        text, resp = await handle_artifacts_resolve(
            ctx,
            bundle_id=bundle_id,
            urls_or_ids=urls_or_ids,
            verify_links=verify_links,
            timeout_s=timeout_s,
        )
        return to_mcp_call_tool_result(text, resp)

    # 6. env_plan
    @server.tool(
        name="env_plan",
        description="Static repo audit, time-travel policy & smoke plan.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def env_plan(
        repo_path: str,
        bundle_id: str | None = None,
        paper_params: dict[str, Any] | None = None,
        include_workspace_scan: bool = True,
        include_time_travel: bool = True,
        pub_date: str | None = None,
        repo_commit_date: str | None = None,
    ) -> Any:
        text, resp = await handle_env_plan(
            ctx,
            repo_path=repo_path,
            bundle_id=bundle_id,
            paper_params=paper_params,
            include_workspace_scan=include_workspace_scan,
            include_time_travel=include_time_travel,
            pub_date=pub_date,
            repo_commit_date=repo_commit_date,
        )
        return to_mcp_call_tool_result(text, resp)

    # 7. run_execute
    @server.tool(
        name="run_execute",
        description="Run managed, air-gapped sandbox or gated HPC/GPU command.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=False,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def run_execute(
        command: list[str],
        cwd: str | None = None,
        bundle_id: str = "unbound",
        spec_id: str | None = None,
        profile: str = "quick_smoke",
        param_overrides: dict[str, Any] | None = None,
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
        hpc_spec: dict[str, Any] | None = None,
    ) -> Any:
        text, resp = await handle_run_execute(
            ctx,
            command=command,
            cwd=cwd,
            bundle_id=bundle_id,
            spec_id=spec_id,
            profile=profile,
            param_overrides=param_overrides,
            decision_log_id=decision_log_id,
            timeout_s=timeout_s,
            env_digest=env_digest,
            code_hash=code_hash,
            dry_run=dry_run,
            background=background,
            sandbox_mode=sandbox_mode,
            sandbox_backend=sandbox_backend,
            image_ref=image_ref,
            smoke_units=smoke_units,
            full_units=full_units,
            max_wall_s=max_wall_s,
            hpc_spec=hpc_spec,
        )
        return to_mcp_call_tool_result(text, resp)

    # 8. job_inspect
    @server.tool(
        name="job_inspect",
        description="Inspect job status, telemetry, logs & failure diagnosis.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def job_inspect(
        job_id: str,
        stream: str = "combined",
        cursor: int = 0,
        tail_lines: int = 50,
        wait_ms: int = 0,
    ) -> Any:
        text, resp = await handle_job_inspect(
            ctx,
            job_id=job_id,
            stream=stream,
            cursor=cursor,
            tail_lines=tail_lines,
            wait_ms=wait_ms,
        )
        return to_mcp_call_tool_result(text, resp)

    # 9. job_cancel
    @server.tool(
        name="job_cancel",
        description="Terminate an active job process tree.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=True,
        ),
    )
    async def job_cancel(
        job_id: str,
        reason: str = "cancelled by caller",
    ) -> Any:
        text, resp = await handle_job_cancel(ctx, job_id=job_id, reason=reason)
        return to_mcp_call_tool_result(text, resp)

    # 10. verify_run
    @server.tool(
        name="verify_run",
        description="Dispatch deterministic verifiers & record receipts.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def verify_run(
        adapter: str,
        bundle_id: str | None = None,
        run_id: str | None = None,
        claim_id: str | None = None,
        params: dict[str, Any] | None = None,
        decision_log_id: str | None = None,
    ) -> Any:
        text, resp = await handle_verify_run(
            ctx,
            adapter=adapter,
            bundle_id=bundle_id,
            run_id=run_id,
            claim_id=claim_id,
            params=params,
            decision_log_id=decision_log_id,
        )
        return to_mcp_call_tool_result(text, resp)

    # 11. ledger_report
    @server.tool(
        name="ledger_report",
        description="Compute L0-L5 tier, blockers, badges & provenance.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def ledger_report(
        bundle_id: str,
        format: str = "summary",
        claim_id: str | None = None,
        impact_node_id: str | None = None,
        include_graph: bool = False,
    ) -> Any:
        text, resp = await handle_ledger_report(
            ctx,
            bundle_id=bundle_id,
            format=format,
            claim_id=claim_id,
            impact_node_id=impact_node_id,
            include_graph=include_graph,
        )
        return to_mcp_call_tool_result(text, resp)

    # 12. adapter_catalog
    @server.tool(
        name="adapter_catalog",
        description="List adapters or get one adapter's JSON Schema.",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def adapter_catalog(
        kind: str | None = None,
        adapter_id: str | None = None,
    ) -> Any:
        text, resp = await handle_adapter_catalog(ctx, kind=kind, adapter_id=adapter_id)
        return to_mcp_call_tool_result(text, resp)

    # 13. artifacts_fetch
    @server.tool(
        name="artifacts_fetch",
        description="Fetch allowlisted artifact to CAS with security guards.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=True,
            destructiveHint=False,
        ),
    )
    async def artifacts_fetch(
        url_or_ref: str,
        expected_sha256: str | None = None,
        max_bytes_budget: int = 524_288_000,
        allowed_domains: list[str] | None = None,
        unpack: bool = False,
        allow_network: bool = True,
        bundle_id: str | None = None,
    ) -> Any:
        text, resp = await handle_artifacts_fetch(
            ctx,
            url_or_ref=url_or_ref,
            expected_sha256=expected_sha256,
            max_bytes_budget=max_bytes_budget,
            allowed_domains=allowed_domains,
            unpack=unpack,
            allow_network=allow_network,
            bundle_id=bundle_id,
        )
        return to_mcp_call_tool_result(text, resp)

    # 14. env_build
    @server.tool(
        name="env_build",
        description="Build date-anchored lockfile, OCI/Apptainer & SBOM.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=True,
            destructiveHint=False,
        ),
    )
    async def env_build(
        bundle_id: str | None = None,
        repo_path: str | None = None,
        pub_date: str | None = None,
        repo_commit_date: str | None = None,
        backend: str = "uv",
        detected_languages: list[str] | None = None,
        lockfiles: list[str] | None = None,
        cuda_required: bool = False,
        execute_solver: bool = False,
        timeout_s: int = 120,
    ) -> Any:
        text, resp = await handle_env_build(
            ctx,
            bundle_id=bundle_id,
            repo_path=repo_path,
            pub_date=pub_date,
            repo_commit_date=repo_commit_date,
            backend=backend,
            detected_languages=detected_languages,
            lockfiles=lockfiles,
            cuda_required=cuda_required,
            execute_solver=execute_solver,
            timeout_s=timeout_s,
        )
        return to_mcp_call_tool_result(text, resp)

    # 15. cas_export
    @server.tool(
        name="cas_export",
        description="Path-jailed CAS/RO-Crate/BCO export.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def cas_export(
        dest_rel_path: str,
        export_format: str = "artifact",
        sha256: str | None = None,
        bundle_id: str | None = None,
        env_digest: str | None = None,
        export_root: str | None = None,
    ) -> Any:
        text, resp = await handle_cas_export(
            ctx,
            dest_rel_path=dest_rel_path,
            export_format=export_format,
            sha256=sha256,
            bundle_id=bundle_id,
            env_digest=env_digest,
            export_root=export_root,
        )
        return to_mcp_call_tool_result(text, resp)

    _compact_registered_tools(server)
    register_resources(server, ctx)
    return server


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manusift-mcp",
        description="ManuSift v0.4 Deterministic Paper-Reproduction MCP Server.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http transport (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=18765,
        help="Bind port for streamable-http transport (default: 18765).",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="CAS + SQLite workspace directory (defaults to MANUSIFT_WORKSPACE or .manusift_cas).",
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        help="Stderr logging verbosity (default: WARNING).",
    )
    return parser


def _build_replay_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manusift-mcp replay",
        description="Air-gapped cryptographic verification of RO-Crate 1.1 & IEEE 2791 BCO replay crates.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        required=True,
        help="Enforce strictly air-gapped offline replay verification (required).",
    )
    parser.add_argument(
        "--crate",
        required=True,
        help="Path to exported RO-Crate 1.1 replay directory.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional output path for deterministic verification JSON (defaults to stdout).",
    )
    parser.add_argument(
        "--no-verify-bco",
        action="store_true",
        default=False,
        help="Skip optional IEEE 2791 BCO (bco.json) validation.",
    )
    parser.add_argument(
        "--strict-extra",
        action="store_true",
        default=False,
        help="Fail verification if unexpected unindexed files exist inside the crate.",
    )
    return parser


def _run_replay_cli(replay_argv: list[str]) -> int:
    parser = _build_replay_arg_parser()
    args = parser.parse_args(replay_argv)

    from manusift_runtime.cli import emit_cli_json
    from manusift_sandbox import verify_offline_replay_crate

    result = verify_offline_replay_crate(
        args.crate,
        verify_bco=not args.no_verify_bco,
        strict_extra_files=bool(args.strict_extra),
    )
    emit_cli_json(result, output_path=args.output)
    return 0 if result.get("status") == "verified_intact" else 2


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``manusift-mcp`` (server or ``replay --offline`` subcommand)."""
    eff_argv = list(sys.argv[1:] if argv is None else argv)
    if eff_argv and eff_argv[0] == "replay":
        return _run_replay_cli(eff_argv[1:])

    parser = _build_arg_parser()
    args = parser.parse_args(eff_argv)
    configure_stderr_logging(args.log_level)

    server = create_mcp_server(workspace_dir=args.workspace)
    if args.transport == "streamable-http":
        server.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ALL_TOOL_NAMES",
    "MVP_V1_TOOL_NAMES",
    "PHASE2_TOOL_NAMES",
    "configure_stderr_logging",
    "create_mcp_server",
    "main",
]
