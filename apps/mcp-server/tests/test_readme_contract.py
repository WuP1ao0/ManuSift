"""Objective README <-> live MCP runtime parity and config-block contract tests."""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
from pathlib import Path

from manusift_mcp.adapters import list_adapters
from manusift_mcp.server import create_mcp_server

REPO_ROOT = Path(__file__).resolve().parents[3]
README_FILES: tuple[Path, Path] = (REPO_ROOT / "README.md", REPO_ROOT / "README_EN.md")

JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)
TOML_FENCE_RE = re.compile(r"```toml\s*\n(.*?)```", re.DOTALL)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
HTML_REF_RE = re.compile(r'(?:src|srcset|href)="([^"]+)"')


def _extract_local_refs(text: str) -> list[str]:
    refs: list[str] = []
    for match in MD_LINK_RE.findall(text):
        refs.append(match.strip())
    for match in HTML_REF_RE.findall(text):
        refs.append(match.strip())
    local: list[str] = []
    for ref in refs:
        if not ref or ref.startswith(("#", "http://", "https://", "mailto:")):
            continue
        path_only = ref.split("#", 1)[0].strip()
        if path_only:
            local.append(path_only)
    return sorted(set(local))


def test_readme_required_4_section_structure() -> None:
    zh_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    zh_headings = ["## 这是什么", "## 如何安装", "## 怎么使用", "## 提供了什么工具"]
    zh_positions = [zh_text.index(h) for h in zh_headings]
    assert zh_positions == sorted(zh_positions), "README.md sections out of order"

    en_text = (REPO_ROOT / "README_EN.md").read_text(encoding="utf-8")
    en_headings = ["## What It Is", "## Installation", "## Usage", "## Tools & Capabilities"]
    en_positions = [en_text.index(h) for h in en_headings]
    assert en_positions == sorted(en_positions), "README_EN.md sections out of order"


def test_readme_matches_live_mcp_tools_templates_and_adapters() -> None:
    server = create_mcp_server()
    live_tools = asyncio.run(server.list_tools())
    live_templates = asyncio.run(server.list_resource_templates())
    live_adapters = list_adapters()

    tool_names = {t.name for t in live_tools}
    template_uris = {r.model_dump(by_alias=True)["uriTemplate"] for r in live_templates}
    adapter_ids = {a["adapter_id"] for a in live_adapters}

    assert len(tool_names) == 15
    assert len(template_uris) == 7
    assert len(adapter_ids) == 26

    for readme_path in README_FILES:
        text = readme_path.read_text(encoding="utf-8")
        missing_tools = sorted(name for name in tool_names if f"`{name}`" not in text)
        missing_templates = sorted(uri for uri in template_uris if f"`{uri}`" not in text)
        missing_adapters = sorted(aid for aid in adapter_ids if f"`{aid}`" not in text)
        assert not missing_tools, f"{readme_path.name} missing tools: {missing_tools}"
        assert not missing_templates, f"{readme_path.name} missing templates: {missing_templates}"
        assert not missing_adapters, f"{readme_path.name} missing adapters: {missing_adapters}"


def test_readme_client_config_blocks_and_local_links_are_valid() -> None:
    legacy_terms = ("Tauri", "59 offline detectors", "fraud-detection", "paper-mill")

    for readme_path in README_FILES:
        text = readme_path.read_text(encoding="utf-8")

        for term in legacy_terms:
            assert term not in text, f"{readme_path.name} contains retired v0.3.2 term: {term}"

        json_blocks = JSON_FENCE_RE.findall(text)
        assert len(json_blocks) >= 2, f"{readme_path.name} should include JSON MCP client configs"
        for raw_json in json_blocks:
            parsed = json.loads(raw_json)
            srv_cfg = parsed["mcpServers"]["manusift"]
            assert srv_cfg["command"] == "uv"
            assert "manusift-mcp" in srv_cfg["args"]

        toml_blocks = TOML_FENCE_RE.findall(text)
        assert len(toml_blocks) >= 1, f"{readme_path.name} should include Codex TOML config"
        for raw_toml in toml_blocks:
            parsed = tomllib.loads(raw_toml)
            srv_cfg = parsed["mcp_servers"]["manusift"]
            assert srv_cfg["command"] == "uv"
            assert "manusift-mcp" in srv_cfg["args"]

        for rel_ref in _extract_local_refs(text):
            target = (REPO_ROOT / rel_ref).resolve()
            assert target.is_file(), f"{readme_path.name} has broken local link/asset: {rel_ref}"
