"""Layer 3 MCP surface, exact 15-tool contract, ToolAnnotations, schema budget & 7 resources tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from manusift_mcp import ManuSiftContext, create_mcp_server
from manusift_mcp.resources import RESOURCE_TEMPLATE_URIS
from manusift_mcp.server import ALL_TOOL_NAMES, MVP_V1_TOOL_NAMES, PHASE2_TOOL_NAMES

EXPECTED_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "paper_ingest": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "bundle_inspect": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "bundle_query": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "claims_extract": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "artifacts_resolve": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
    "env_plan": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "run_execute": {
        "readOnlyHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "job_inspect": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "job_cancel": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": True,
    },
    "verify_run": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "ledger_report": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "adapter_catalog": {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
    "artifacts_fetch": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
    "env_build": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
    "cas_export": {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    },
}


@pytest.mark.asyncio
async def test_exact_15_tools_annotations_and_schema_budget(tmp_path: Path) -> None:
    ctx = ManuSiftContext(tmp_path)
    try:
        server = create_mcp_server(context=ctx)
        tools = await server.list_tools()

        tool_names = [t.name for t in tools]
        assert len(tool_names) == 15
        assert len(MVP_V1_TOOL_NAMES) == 12
        assert len(PHASE2_TOOL_NAMES) == 3
        assert set(tool_names) == set(ALL_TOOL_NAMES)
        assert set(tool_names) == set(EXPECTED_ANNOTATIONS)

        dumped_schemas: list[dict[str, object]] = []
        for tool in tools:
            ann = tool.annotations
            assert ann is not None, f"Missing ToolAnnotations on {tool.name}"
            ann_wire = ann.model_dump(by_alias=True)
            expected = EXPECTED_ANNOTATIONS[tool.name]
            for hint_key, expected_val in expected.items():
                assert ann_wire.get(hint_key) is expected_val, (
                    f"{tool.name}.{hint_key} mismatch: got {ann_wire.get(hint_key)!r}, "
                    f"expected {expected_val!r}"
                )
            assert tool.description and len(tool.description) <= 220
            dumped_schemas.append(tool.model_dump(by_alias=True, exclude_none=True))

        raw_schema_json = json.dumps(dumped_schemas, ensure_ascii=False)
        approx_tokens = len(raw_schema_json) / 4.0
        assert approx_tokens < 4500.0, (
            f"Tool schema token estimate exceeded 4500-token cap: {approx_tokens:.1f} tokens"
        )
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_resource_templates_registered(tmp_path: Path) -> None:
    ctx = ManuSiftContext(tmp_path)
    try:
        server = create_mcp_server(context=ctx)
        templates = await server.list_resource_templates()
        uris = {t.uri_template for t in templates}
        assert set(RESOURCE_TEMPLATE_URIS) == uris
        assert len(templates) == 7
        assert "manusift://ledger/{ledger_id}/rocrate" in uris
        assert "manusift://graph/{graph_id}/claims" in uris
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_adapter_catalog_progressive_discovery(tmp_path: Path) -> None:
    ctx = ManuSiftContext(tmp_path)
    try:
        server = create_mcp_server(context=ctx)

        idx_res = await server.call_tool("adapter_catalog", {"kind": "verifier"})
        idx_sc = idx_res.structured_content
        assert idx_sc["schema_version"] == "1.0"
        assert idx_sc["never_guessed"] is True
        assert idx_sc["status"] == "ok"
        adapters = {a["adapter_id"]: a for a in idx_sc["payload"]["adapters"]}
        for required_v1 in (
            "table_numeric_diff",
            "stat_recompute",
            "xlsx_eval",
            "bio_reagents",
            "pdf_security",
            "log_diagnose",
        ):
            assert required_v1 in adapters
            assert adapters[required_v1]["status"] == "available"
            assert "param_schema" not in adapters[required_v1]
        for phase2_active in (
            "equation_symbolic_dim",
            "formal_proof_check",
            "curve_visual_diff",
            "wetlab_protocol_lint",
            "offline_replay",
        ):
            assert phase2_active in adapters
            assert adapters[phase2_active]["status"] == "active"
            assert "param_schema" not in adapters[phase2_active]

        for active_detail_id in (
            "table_numeric_diff",
            "equation_symbolic_dim",
            "formal_proof_check",
            "curve_visual_diff",
            "wetlab_protocol_lint",
            "offline_replay",
            "provenance_graph",
            "time_travel_uv_pixi",
            "airgapped_container_runner",
            "hpc_slurm_apptainer",
            "hpc_ssh_gpu",
            "cas_rocrate_exporter",
        ):
            detail_res = await server.call_tool("adapter_catalog", {"adapter_id": active_detail_id})
            detail_sc = detail_res.structured_content
            assert detail_sc["status"] == "ok"
            assert detail_sc["payload"]["mode"] == "detail"
            assert detail_sc["payload"]["adapter"]["status"] in ("available", "active")
            assert "param_schema" in detail_sc["payload"]["adapter"]
            assert detail_sc["payload"]["adapter"]["param_schema"].get("properties")
    finally:
        await ctx.close()


def test_envelope_spills_oversized_payload_to_cas_and_caps_4kb(tmp_path: Path) -> None:
    from manusift_mcp.envelope import build_dual_channel_result
    from manusift_primitives.cas import CasStore

    cas = CasStore(tmp_path / "cas")
    huge_payload = {
        "rows": [{"idx": i, "text": "x" * 120} for i in range(120)],
        "description": "y" * 5000,
    }
    summary, resp = build_dual_channel_result(
        tool="bundle_query",
        status="ok",
        summary_text="word " * 500,
        payload=huge_payload,
        cas=cas,
    )
    assert len(summary.split()) <= 325
    assert len(summary) <= 1400
    encoded_payload = json.dumps(resp.payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    assert len(encoded_payload) <= 4096
    assert resp.payload.get("truncated") is True
    assert resp.budget_telemetry.raw_bytes_suppressed > 0
    assert any(h.uri.startswith("manusift://cas/") for h in resp.handles)
    spill_sha = resp.handles[0].sha256
    restored = json.loads(cas.get_bytes(spill_sha).decode("utf-8"))
    assert len(restored["rows"]) == 120


def test_cli_arg_parser_and_console_script_help() -> None:
    import subprocess
    import sys

    from manusift_mcp.server import _build_arg_parser

    parser = _build_arg_parser()
    defaults = parser.parse_args([])
    assert defaults.transport == "stdio"
    assert defaults.host == "127.0.0.1"
    assert defaults.port == 18765

    http_args = parser.parse_args(
        ["--transport", "streamable-http", "--host", "127.0.0.2", "--port", "19000"]
    )
    assert http_args.transport == "streamable-http"
    assert http_args.host == "127.0.0.2"
    assert http_args.port == 19000

    proc = subprocess.run(
        [sys.executable, "-m", "manusift_mcp.server", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    assert "--transport" in proc.stdout
    assert "streamable-http" in proc.stdout

    replay_help = subprocess.run(
        [sys.executable, "-m", "manusift_mcp.server", "replay", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    assert "--offline" in replay_help.stdout
    assert "--crate" in replay_help.stdout
