"""Live subprocess MCP ``stdio`` JSON-RPC framing & protocol smoke tests.

Spawns the real ``manusift-mcp --transport stdio`` entrypoint as an external
subprocess (via ``uv run --no-sync`` when available) and verifies that EVERY
single byte emitted on ``stdout`` is strict JSON-RPC 2.0 framing with zero
stray warnings, banners, or print output (MS005).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from manusift_mcp import __version__
from manusift_mcp.resources import RESOURCE_TEMPLATE_URIS
from manusift_mcp.server import ALL_TOOL_NAMES
from manusift_primitives.path_utils import existing_file_path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _resolve_stdio_command(workspace: Path) -> list[str]:
    """Resolve the real ``manusift-mcp --transport stdio`` subprocess command."""
    uv_exe = shutil.which("uv")
    if uv_exe is not None:
        return [
            uv_exe,
            "run",
            "--no-sync",
            "manusift-mcp",
            "--transport",
            "stdio",
            "--workspace",
            str(workspace),
        ]

    script_name = "manusift-mcp.exe" if sys.platform == "win32" else "manusift-mcp"
    script_path = existing_file_path(str(Path(sys.executable).resolve().parent / script_name))
    if script_path is not None:
        return [
            str(script_path),
            "--transport",
            "stdio",
            "--workspace",
            str(workspace),
        ]

    return [
        sys.executable,
        "-m",
        "manusift_mcp.server",
        "--transport",
        "stdio",
        "--workspace",
        str(workspace),
    ]


@pytest.mark.asyncio
async def test_live_mcp_stdio_jsonrpc_handshake_tools_and_clean_framing(tmp_path: Path) -> None:
    workspace = tmp_path / "stdio_ws"
    cmd = _resolve_stdio_command(workspace)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(REPO_ROOT),
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    raw_stdout_chunks: list[bytes] = []

    async def _send(message: dict[str, Any]) -> None:
        assert proc.stdin is not None
        wire = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        proc.stdin.write(wire)
        await proc.stdin.drain()

    async def _recv(expected_id: int) -> dict[str, Any]:
        assert proc.stdout is not None
        raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=25.0)
        assert raw_line, "Unexpected EOF on MCP stdio stdout before receiving JSON-RPC response"
        raw_stdout_chunks.append(raw_line)
        decoded = raw_line.decode("utf-8")
        assert decoded.endswith("\n"), f"JSON-RPC frame missing trailing newline: {raw_line!r}"
        parsed = json.loads(decoded)
        assert isinstance(parsed, dict), f"Expected JSON-RPC object, got {type(parsed).__name__}"
        assert parsed.get("jsonrpc") == "2.0", f"Invalid jsonrpc version: {parsed!r}"
        assert parsed.get("id") == expected_id, (
            f"Unexpected JSON-RPC response id: got {parsed.get('id')!r}, expected {expected_id!r}"
        )
        assert "error" not in parsed, f"Unexpected JSON-RPC error response: {parsed['error']!r}"
        assert "result" in parsed, f"Missing JSON-RPC result field: {parsed!r}"
        return parsed["result"]

    try:
        # 1. initialize handshake
        await _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "manusift-stdio-smoke", "version": "1.0.0"},
                },
            }
        )
        init_res = await _recv(1)
        assert init_res["serverInfo"]["name"] == "manusift"
        assert init_res["serverInfo"]["version"] == __version__
        assert "tools" in init_res["capabilities"]
        assert "resources" in init_res["capabilities"]

        # 2. notifications/initialized
        await _send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # 3. tools/list — exact 15 tools (hard ceiling)
        await _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_res = await _recv(2)
        tools = tools_res["tools"]
        tool_names = [t["name"] for t in tools]
        assert len(tool_names) == 15
        assert set(tool_names) == set(ALL_TOOL_NAMES)
        for tool_entry in tools:
            assert tool_entry.get("annotations") is not None

        # 4. resources/templates/list — exact 7 canonical manusift:// templates
        await _send({"jsonrpc": "2.0", "id": 3, "method": "resources/templates/list", "params": {}})
        tmpl_res = await _recv(3)
        template_uris = {t["uriTemplate"] for t in tmpl_res["resourceTemplates"]}
        assert len(template_uris) == 7
        assert template_uris == set(RESOURCE_TEMPLATE_URIS)
        assert "manusift://graph/{graph_id}/claims" in template_uris

        # 5. tools/call: adapter_catalog
        await _send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "adapter_catalog", "arguments": {"kind": "verifier"}},
            }
        )
        cat_res = await _recv(4)
        assert not cat_res.get("isError", False)
        cat_sc = cat_res["structuredContent"]
        assert cat_sc["schema_version"] == "1.0"
        assert cat_sc["never_guessed"] is True
        assert cat_sc["status"] == "ok"
        adapter_ids = {a["adapter_id"] for a in cat_sc["payload"]["adapters"]}
        assert {"stat_recompute", "table_numeric_diff", "xlsx_eval", "log_diagnose"}.issubset(
            adapter_ids
        )

        # 6. tools/call: verify_run (adapter="stat_recompute")
        await _send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "verify_run",
                    "arguments": {
                        "adapter": "stat_recompute",
                        "params": {
                            "test_type": "t",
                            "stat_value": 2.45,
                            "df": 28,
                            "reported_p": 0.021,
                        },
                    },
                },
            }
        )
        ver_res = await _recv(5)
        assert not ver_res.get("isError", False)
        ver_sc = ver_res["structuredContent"]
        assert ver_sc["schema_version"] == "1.0"
        assert ver_sc["never_guessed"] is True
        assert ver_sc["status"] == "ok"
        assert ver_sc["payload"]["adapter"] == "stat_recompute"
        assert ver_sc["payload"]["verdict"] == "reproduced_exact"
        assert ver_sc["payload"]["result"]["consistent_with_rounding"] is True
        receipt_uri = ver_sc["payload"]["receipt_uri"]
        assert receipt_uri.startswith("manusift://cas/")

        # 7. resources/read over live stdio for the CAS verification receipt
        await _send(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "resources/read",
                "params": {"uri": receipt_uri},
            }
        )
        read_res = await _recv(6)
        contents = read_res["contents"]
        assert len(contents) == 1
        receipt_doc = json.loads(contents[0]["text"])
        assert receipt_doc["adapter"] == "stat_recompute"
        assert receipt_doc["check_id"] == ver_sc["payload"]["check_id"]

        # Clean shutdown by closing stdin
        proc.stdin.close()
        trailing_stdout = await asyncio.wait_for(proc.stdout.read(), timeout=15.0)
        stderr_bytes = await asyncio.wait_for(proc.stderr.read(), timeout=15.0)
        returncode = await asyncio.wait_for(proc.wait(), timeout=15.0)
    except Exception:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        raise

    assert returncode == 0, (
        f"manusift-mcp stdio exited with {returncode}; "
        f"stderr={stderr_bytes.decode('utf-8', errors='replace')!r}"
    )
    assert trailing_stdout == b"", (
        f"Stray trailing bytes written to MCP stdout on shutdown: {trailing_stdout!r}"
    )

    # Strict byte-for-byte stdout framing verification: every single byte on stdout
    # MUST belong to valid newline-delimited JSON-RPC 2.0 frames (zero banners/prints).
    all_stdout = b"".join(raw_stdout_chunks) + trailing_stdout
    assert all_stdout.endswith(b"\n")
    raw_lines = all_stdout.split(b"\n")[:-1]
    assert len(raw_lines) == 6
    seen_ids: list[int] = []
    for raw_line in raw_lines:
        assert raw_line.strip() == raw_line.rstrip(b"\r"), (
            f"Unexpected leading/trailing whitespace on stdout frame: {raw_line!r}"
        )
        frame = json.loads(raw_line.decode("utf-8"))
        assert isinstance(frame, dict)
        assert frame.get("jsonrpc") == "2.0"
        assert isinstance(frame.get("id"), int)
        seen_ids.append(frame["id"])
    assert seen_ids == [1, 2, 3, 4, 5, 6]
