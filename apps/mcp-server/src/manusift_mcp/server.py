"""Layer 3 thin MCP server shell exposing 12 MVP v1 tools & 5 ``manusift://`` resource templates.

Supports ``--transport stdio`` (default) and ``--transport streamable-http``.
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
    """Create and wire the ManuSift v0.4 MCP server with all 12 MVP v1 tools and resources."""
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
            "Deterministic paper-reproduction MCP server. Never guesses on ambiguity "
            "(never_guessed=true); fetch bulk artifacts via manusift:// resource URIs."
        ),
        **server_kwargs,
    )
    server._manusift_context = ctx

    # 1. paper_ingest
    @server.tool(
        name="paper_ingest",
        description="Ingest a local PDF, LaTeX file, or paper folder into zero-pickle CAS IR with prompt-injection preflight.",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
            openWorldHint=False,
            destructiveHint=False,
        ),
    )
    async def paper_ingest(
        path: str,
        companion_paths: list[str] | None = None,
        figure_mode: str = "reproduction",
        check_prompt_injection: bool = True,
        force_reparse: bool = False,
    ) -> Any:
        text, resp = await handle_paper_ingest(
            ctx,
            path=path,
            companion_paths=companion_paths,
            figure_mode=figure_mode,
            check_prompt_injection=check_prompt_injection,
            force_reparse=force_reparse,
        )
        return to_mcp_call_tool_result(text, resp)

    # 2. bundle_inspect
    @server.tool(
        name="bundle_inspect",
        description="Return zero-reparse bundle manifest, tables/figures/links inventory, security preflight, and coverage.",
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
        description="Query cached bundle via fts, regex, table_slice, equation_ast, page_render, panel_crop, or curve_series.",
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
        )
        return to_mcp_call_tool_result(text, resp)

    # 4. claims_extract
    @server.tool(
        name="claims_extract",
        description="Extract anchored target table cells (half-ULP decimals), stat triples, equations, and chart targets.",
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
        description="Classify scholarly code/data links, flag restricted/request-only DAS blockers, optional HEAD liveness check.",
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
        description="Static repo_audit (undeclared imports, hardcoded paths, notebooks, SpecVsCodeDiff) and host capability probe.",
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
    ) -> Any:
        text, resp = await handle_env_plan(
            ctx,
            repo_path=repo_path,
            bundle_id=bundle_id,
            paper_params=paper_params,
            include_workspace_scan=include_workspace_scan,
        )
        return to_mcp_call_tool_result(text, resp)

    # 7. run_execute
    @server.tool(
        name="run_execute",
        description="Run a bounded command with CAS log compaction, 14-class failure diagnosis, and retry circuit breaker.",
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
        )
        return to_mcp_call_tool_result(text, resp)

    # 8. job_inspect
    @server.tool(
        name="job_inspect",
        description="Inspect job status, telemetry, paginated CAS log slice, 14-class failure diagnosis, and loop breaker.",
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
        description="Cleanly terminate an active worker or managed command process tree and update job state.",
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
        description="Run deterministic verifiers (stat_recompute, log_diagnose, table_numeric_diff, xlsx_eval, bio_reagents, pdf_security, doc_stats).",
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
        description="Compute L0-L5 reproducibility tier, L_max ceiling, BlockerCertificates, ACM badges, and immutable CAS receipt.",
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
    ) -> Any:
        text, resp = await handle_ledger_report(ctx, bundle_id=bundle_id, format=format)
        return to_mcp_call_tool_result(text, resp)

    # 12. adapter_catalog
    @server.tool(
        name="adapter_catalog",
        description="List registered deterministic adapters by kind or return the full JSON Schema for a single adapter_id.",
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


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``manusift-mcp``."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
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
    "MVP_V1_TOOL_NAMES",
    "configure_stderr_logging",
    "create_mcp_server",
    "main",
]
