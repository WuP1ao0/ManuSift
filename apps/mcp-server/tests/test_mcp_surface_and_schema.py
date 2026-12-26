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
        assert approx_tokens <= 2000.0, (
            f"Tool schema token estimate exceeded 2000-token target: {approx_tokens:.1f} tokens"
        )

        # Compacted wire inputSchema must drop redundant anyOf:[T, null] and additionalProperties:true
        def _assert_no_redundant_additional_props(node: object, ctx_name: str) -> None:
            if isinstance(node, dict):
                assert node.get("additionalProperties") is not True, (
                    f"{ctx_name}: redundant additionalProperties=true in compacted wire schema"
                )
                for k, v in node.items():
                    _assert_no_redundant_additional_props(v, f"{ctx_name}.{k}")
            elif isinstance(node, list):
                for idx, item in enumerate(node):
                    _assert_no_redundant_additional_props(item, f"{ctx_name}[{idx}]")

        for tool in tools:
            schema = tool.input_schema
            assert isinstance(schema, dict)
            _assert_no_redundant_additional_props(schema, tool.name)
            required = set(schema.get("required") or ())
            props = schema.get("properties") or {}
            for pname, prop in props.items():
                if pname in required or not isinstance(prop, dict):
                    continue
                variants = prop.get("anyOf")
                if isinstance(variants, list):
                    assert not any(
                        isinstance(v, dict) and v.get("type") == "null" for v in variants
                    ), f"{tool.name}.{pname}: redundant null branch in compacted anyOf"
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_runtime_accepts_explicit_null_optional_params(tmp_path: Path) -> None:
    """Compacted wire inputSchema must NOT reject explicit JSON null for optional args."""
    ctx = ManuSiftContext(tmp_path)
    try:
        server = create_mcp_server(context=ctx)

        # paper_ingest with explicit null optional fields (reaches validation, not schema error)
        ing_res = await server.call_tool(
            "paper_ingest",
            {"path": None, "companion_paths": None, "jats_path": None},
        )
        assert ing_res.structured_content["tool"] == "paper_ingest"
        assert ing_res.structured_content["status"] == "failed_deterministic"
        assert ing_res.structured_content["payload"]["error"]["code"] == "INVALID_PATH"

        # bundle_query with explicit null optional fields
        q_res = await server.call_tool(
            "bundle_query",
            {
                "bundle_id": "bndl_missing",
                "mode": "fts",
                "query": None,
                "table_id": None,
                "page_0idx": None,
                "bbox": None,
                "col_filter": None,
                "file_path": None,
                "key": None,
            },
        )
        assert q_res.structured_content["tool"] == "bundle_query"
        assert q_res.structured_content["payload"]["error"]["code"] == "BUNDLE_NOT_FOUND"

        # env_plan with explicit null optional fields
        ep_res = await server.call_tool(
            "env_plan",
            {
                "repo_path": str(tmp_path / "does_not_exist"),
                "bundle_id": None,
                "paper_params": None,
                "pub_date": None,
                "repo_commit_date": None,
            },
        )
        assert ep_res.structured_content["tool"] == "env_plan"
        assert ep_res.structured_content["payload"]["error"]["code"] == "INVALID_PATH"
    finally:
        await ctx.close()


def test_to_mcp_call_tool_result_contract_and_excludes_media_type(tmp_path: Path) -> None:
    """Verify docs/MCP_CONTRACT.md §4.1 required fields and media_type exclusion."""
    from manusift_mcp.envelope import build_dual_channel_result, to_mcp_call_tool_result
    from manusift_primitives.cas import CasStore

    cas = CasStore(tmp_path / "cas")
    summary, resp = build_dual_channel_result(
        tool="bundle_inspect",
        status="ok",
        summary_text="bundle ok",
        payload={"bundle_id": "bndl_test"},
        cas=cas,
        adapter_versions={"ir_store": "0.4.0"},
        handles=[
            {
                "uri": "manusift://bundle/bndl_test/outline",
                "kind": "pdf_section",
                "sha256": "abc123",
                "bytes": 42,
                "summary": "outline bndl_test",
                "media_type": "application/json",
            }
        ],
    )
    result = to_mcp_call_tool_result(summary, resp)
    sc = result.structured_content
    assert isinstance(sc, dict)
    for req_key in (
        "schema_version",
        "tool",
        "status",
        "run_id",
        "never_guessed",
        "provenance",
        "payload",
        "escalations",
        "budget_telemetry",
    ):
        assert req_key in sc, f"Missing required §4.1 field: {req_key}"
    assert sc["schema_version"] == "1.0"
    assert sc["never_guessed"] is True
    assert "ir_schema_version" in sc["provenance"]
    assert "adapter_versions" in sc["provenance"]
    assert "decision_log_ids" not in sc["provenance"]
    assert sc["run_id"].startswith("run_")
    assert "bundle_id" not in sc["provenance"]
    for tel_key in ("wall_ms", "cache_hit", "raw_bytes_suppressed", "parse_calls"):
        assert tel_key in sc["budget_telemetry"]
    assert len(sc["handles"]) == 1
    assert "media_type" not in sc["handles"][0]

    # ResourceLink still receives mimeType from excluded media_type
    links = [b for b in result.content if getattr(b, "type", None) == "resource_link"]
    assert len(links) == 1
    assert links[0].mime_type == "application/json"

    # Empty handles are omitted from structuredContent
    s2, r2 = build_dual_channel_result(
        tool="adapter_catalog",
        status="ok",
        summary_text="catalog ok",
        payload={"count": 0},
    )
    sc2 = to_mcp_call_tool_result(s2, r2).structured_content
    assert "handles" not in sc2

    # provenance.bundle_id is retained when absent from payload or different
    s3, r3 = build_dual_channel_result(
        tool="bundle_query",
        status="ok",
        summary_text="query ok",
        payload={"mode": "fts", "returned": 0},
        bundle_id="bndl_keep",
        adapter_versions={"ir_store": "0.4.0"},
    )
    sc3 = to_mcp_call_tool_result(s3, r3).structured_content
    assert sc3["run_id"].startswith("run_")
    assert sc3["provenance"]["bundle_id"] == "bndl_keep"

    s4, r4 = build_dual_channel_result(
        tool="bundle_query",
        status="ok",
        summary_text="query diff",
        payload={"bundle_id": "bndl_other"},
        bundle_id="bndl_keep",
        adapter_versions={"ir_store": "0.4.0"},
    )
    sc4 = to_mcp_call_tool_result(s4, r4).structured_content
    assert sc4["provenance"]["bundle_id"] == "bndl_keep"


@pytest.mark.asyncio
async def test_ledger_report_emits_single_canonical_ledger_handle(tmp_path: Path) -> None:
    """ledger_report avoids duplicating receipt blob handle while retaining URIs in payload."""
    ctx = ManuSiftContext(tmp_path)
    try:
        bundle_id = "bndl_dedup_test"
        ctx.ir_store.save_bundle(
            bundle_id,
            {
                "bundle_id": bundle_id,
                "doc_hash": "deadbeef" * 2,
                "title": "Dedup Handle Test",
                "pages": [],
                "text_blocks": [{"page": 0, "text": "hello world"}],
                "tables": [],
                "figures": [],
                "artifact_links": [],
                "metadata": {"parser_tier": "latex_source", "coverage": {}},
            },
        )
        server = create_mcp_server(context=ctx)
        res = await server.call_tool("ledger_report", {"bundle_id": bundle_id})
        sc = res.structured_content
        assert sc["status"] == "ok"
        payload = sc["payload"]
        assert payload["receipt_uri"].startswith("manusift://cas/")
        assert payload["ledger_uri"].startswith("manusift://ledger/")
        assert payload["graph_uri"] == f"manusift://graph/{bundle_id}/claims"
        handle_uris = [h["uri"] for h in sc["handles"]]
        assert handle_uris == [payload["ledger_uri"]]
        assert payload["receipt_uri"] not in handle_uris

        res_g = await server.call_tool(
            "ledger_report", {"bundle_id": bundle_id, "include_graph": True}
        )
        sc_g = res_g.structured_content
        assert [h["uri"] for h in sc_g["handles"]] == [
            sc_g["payload"]["ledger_uri"],
            sc_g["payload"]["graph_uri"],
        ]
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


@pytest.mark.asyncio
async def test_compact_schema_budget_preserves_surface_and_annotations(tmp_path: Path) -> None:
    """Compact tool schemas stay under 1750 tokens with all 15 tools, annotations & 7 templates."""
    ctx = ManuSiftContext(tmp_path / "ws_schema_budget")
    try:
        server = create_mcp_server(context=ctx)
        tools = await server.list_tools()
        assert len(tools) == 15

        serialized_tools = []
        for tool in tools:
            assert tool.description and len(tool.description) <= 36
            ann = tool.annotations
            assert ann is not None
            for attr in (
                "read_only_hint",
                "idempotent_hint",
                "destructive_hint",
                "open_world_hint",
            ):
                assert getattr(ann, attr) is not None
            serialized_tools.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                }
            )

        schema_json = json.dumps(serialized_tools, ensure_ascii=False, separators=(",", ":"))
        schema_tokens = (len(schema_json) + 3) // 4
        assert schema_tokens < 1750, f"schema_tokens={schema_tokens} exceeded 1750"

        templates = await server.list_resource_templates()
        assert len(templates) == 7
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_cas_first_lossless_wire_pruning_preserves_full_resources(tmp_path: Path) -> None:
    """Pruned inline defaults omit zero/empty bloat while full CAS/outline/ledger data remains intact."""
    repo_dir = tmp_path / "mini_repo"
    repo_dir.mkdir()
    (repo_dir / "train.py").write_text("import math\nprint(math.pi)\n", encoding="utf-8")

    ctx = ManuSiftContext(tmp_path / "ws_prune")
    try:
        bundle_id = "bndl_prune0001"
        ctx.ir_store.save_bundle(
            bundle_id,
            {
                "bundle_id": bundle_id,
                "doc_hash": "0123456789abcdef",
                "title": "mini_paper",
                "pages": [],
                "text_blocks": [{"page_0idx": 0, "block_id": "b0", "text": "Accuracy table row"}],
                "tables": [],
                "figures": [],
                "artifact_links": [],
                "metadata": {
                    "primary_path": str(tmp_path / "mini_paper.pdf"),
                    "parser_tier": "pdf_pymupdf",
                    "prompt_injection": {"flagged": False, "risk_level": "none"},
                    "coverage": {
                        "sufficiency_status": "sufficient",
                        "achieved_tier": "L1_INTERNAL_CONSISTENCY",
                        "ceiling_tier": "L1_INTERNAL_CONSISTENCY",
                        "abstention_recommended": False,
                    },
                },
            },
        )
        server = create_mcp_server(context=ctx)

        # 1. bundle_inspect omits empty tables/links, doc_hash & redundant outline handle inline; outline resource keeps full coverage
        insp = (
            await server.call_tool("bundle_inspect", {"bundle_id": bundle_id})
        ).structured_content
        assert insp["run_id"].startswith("run_") and len(insp["run_id"]) == 12
        assert "doc_hash" not in insp["payload"]
        assert "tables" not in insp["payload"]
        assert "artifact_links_preview" not in insp["payload"]
        assert "handles" not in insp
        assert "bundle_id" not in insp["provenance"]
        outline = json.loads(
            str(
                next(
                    iter(await server.read_resource(f"manusift://bundle/{bundle_id}/outline"))
                ).content
            )
        )
        assert outline["doc_hash"] == "0123456789abcdef"
        assert outline["tables"] == []
        assert outline["coverage"]["achieved_tier"] == "L1_INTERNAL_CONSISTENCY"
        assert outline["coverage"]["sufficiency_status"] == "sufficient"

        # 2. bundle_query(fts): miss omits offset=0/truncated=false/hits=[]; hit projects anchor+snippet
        miss_q = (
            await server.call_tool(
                "bundle_query", {"bundle_id": bundle_id, "mode": "fts", "query": "nonexistent_xyz"}
            )
        ).structured_content
        assert miss_q["payload"]["returned"] == 0
        assert "offset" not in miss_q["payload"]
        assert "truncated" not in miss_q["payload"]
        assert "hits" not in miss_q["payload"]

        hit_q = (
            await server.call_tool(
                "bundle_query", {"bundle_id": bundle_id, "mode": "fts", "query": "Accuracy"}
            )
        ).structured_content
        assert hit_q["payload"]["returned"] == 1
        assert set(hit_q["payload"]["hits"][0]) == {"page_0idx", "block_id", "snippet"}

        # 3. ledger_report omits zero/false defaults inline; full receipt resource keeps all
        ldgr = (
            await server.call_tool("ledger_report", {"bundle_id": bundle_id})
        ).structured_content
        for omitted in (
            "blockers",
            "blocker_count",
            "gap_attribution",
            "acm_badges",
            "decision_log_ids",
            "check_counts",
            "run_counts",
        ):
            assert omitted not in ldgr["payload"]
        assert "bundle_id" not in ldgr["provenance"]
        full_ldgr = json.loads(
            str(next(iter(await server.read_resource(ldgr["payload"]["ledger_uri"]))).content)
        )
        for req_key in ("acm_badges", "gap_attribution", "blockers", "coverage", "check_counts"):
            assert req_key in full_ldgr

        # 4. env_plan spills host_capabilities/workspace_scan/repo_path to CAS plan handle
        plan = (await server.call_tool("env_plan", {"repo_path": str(repo_dir)})).structured_content
        for spilled in ("host_capabilities", "workspace_scan", "repo_path", "plan_uri"):
            assert spilled not in plan["payload"]
        for req_h in ("uri", "kind", "sha256", "bytes", "summary"):
            assert req_h in plan["handles"][0]
        full_plan = json.loads(
            str(next(iter(await server.read_resource(plan["handles"][0]["uri"]))).content)
        )
        assert full_plan["repo_path"] == str(repo_dir.resolve())
        for req_key in (
            "host_capabilities",
            "workspace_scan",
            "repo_path",
            "time_travel_plan",
            "sandbox_backends",
        ):
            assert req_key in full_plan

        # 5. paper_ingest cache hit returns lean payload without re-emitting outline handle
        tex_path = tmp_path / "mini.tex"
        tex_path.write_text(
            "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n",
            encoding="utf-8",
        )
        ing_miss = (
            await server.call_tool("paper_ingest", {"path": str(tex_path)})
        ).structured_content
        assert ing_miss["budget_telemetry"]["cache_hit"] is False
        assert ing_miss["handles"][0]["summary"] == "outline"
        ing_bid = ing_miss["payload"]["bundle_id"]

        ing_hit = (
            await server.call_tool("paper_ingest", {"path": str(tex_path)})
        ).structured_content
        assert ing_hit["budget_telemetry"]["cache_hit"] is True
        assert ing_hit["budget_telemetry"]["parse_calls"] == 0
        assert ing_hit["payload"] == {"bundle_id": ing_bid}
        assert "handles" not in ing_hit
        assert "bundle_id" not in ing_hit["provenance"]
    finally:
        await ctx.close()
