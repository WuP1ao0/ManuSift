"""Single-Source-of-Truth Contract Codegen for ManuSift v2.

Exports FastAPI OpenAPI 3.1 schema from `manusift_server.app` and generates:
  1. `contracts/openapi.json`
  2. `contracts/generated/rust/contracts.rs` (serde structs + tagged `EvidencePayload` enum)
  3. `contracts/generated/ts/api.d.ts` (via `openapi-typescript`, if available / requested)

Optionally mirrors outputs directly into `apps/desktop` when `--sync-desktop` is set.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from manusift_server.app import export_openapi_schema

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACTS_DIR = REPO_ROOT / "contracts"

RUST_KEYWORDS = {
    "as", "break", "const", "continue", "crate", "else", "enum", "extern",
    "false", "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod",
    "move", "mut", "pub", "ref", "return", "self", "Self", "static", "struct",
    "super", "trait", "true", "type", "unsafe", "use", "where", "while",
    "async", "await", "dyn",
}


def _rust_type(schema: dict[str, Any], defs: dict[str, Any], required: bool = True) -> str:
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        return name if required else f"Option<{name}>"

    if "anyOf" in schema:
        variants = schema["anyOf"]
        non_null = [v for v in variants if v.get("type") != "null"]
        has_null = len(non_null) < len(variants)
        if len(non_null) == 1:
            inner = _rust_type(non_null[0], defs, required=True)
            return f"Option<{inner}>" if (has_null or not required) else inner
        if "discriminator" in schema:
            return "EvidencePayload" if (not has_null and required) else "Option<EvidencePayload>"
        return "serde_json::Value" if (not has_null and required) else "Option<serde_json::Value>"

    if "oneOf" in schema and "discriminator" in schema:
        return "EvidencePayload" if required else "Option<EvidencePayload>"

    if "const" in schema or "enum" in schema:
        return "String" if required else "Option<String>"

    t = schema.get("type")
    if t == "string":
        base = "String"
    elif t == "integer":
        base = "i64"
    elif t == "number":
        base = "f64"
    elif t == "boolean":
        base = "bool"
    elif t == "array":
        item_ty = _rust_type(schema.get("items", {}), defs, required=True)
        base = f"Vec<{item_ty}>"
    elif t == "object":
        addl = schema.get("additionalProperties")
        if isinstance(addl, dict):
            val_ty = _rust_type(addl, defs, required=True)
            base = f"std::collections::BTreeMap<String, {val_ty}>"
        else:
            base = "serde_json::Value"
    else:
        base = "serde_json::Value"

    return base if required else f"Option<{base}>"


def generate_rust_contracts(openapi: dict[str, Any], out_rs: Path) -> None:
    schemas = openapi.get("components", {}).get("schemas", {})
    lines = [
        "// @generated from contracts/openapi.json (Pydantic v2 Single Source of Truth).",
        "// Run `python scripts/codegen_contracts.py` to regenerate — DO NOT EDIT BY HAND.",
        "#![allow(dead_code)]",
        "use serde::{Deserialize, Serialize};",
        "",
    ]

    ev_prop = schemas["CalibratedFinding"]["properties"]["evidence"]
    union_variants = [
        v["$ref"].split("/")[-1]
        for v in ev_prop.get("oneOf", ev_prop.get("anyOf", []))
        if "$ref" in v
    ]

    lines.append("#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]")
    lines.append('#[serde(tag = "kind")]')
    lines.append("pub enum EvidencePayload {")
    for vname in union_variants:
        vschema = schemas[vname]
        tag_val = vschema["properties"]["kind"].get("const") or vschema["properties"]["kind"].get("default")
        lines.append(f'    #[serde(rename = "{tag_val}")]')
        lines.append(f"    {vname}({vname}),")
    lines.append("}")
    lines.append("")

    tagged_set = set(union_variants)
    for name, sc in sorted(schemas.items()):
        if sc.get("type") != "object":
            continue
        req = set(sc.get("required", []))
        props = sc.get("properties", {})
        lines.append("#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]")
        lines.append(f"pub struct {name} {{")
        for pname, psc in props.items():
            if name in tagged_set and pname == "kind":
                continue
            is_req = pname in req
            ty = _rust_type(psc, schemas, required=is_req)
            if name == "CalibratedFinding" and pname == "evidence":
                ty = "EvidencePayload"
            if ty.startswith("Option<") or (
                not is_req and (ty.startswith("Vec<") or ty.startswith("std::collections::BTreeMap<"))
            ):
                lines.append("    #[serde(default)]")
            if pname in RUST_KEYWORDS:
                lines.append(f'    #[serde(rename = "{pname}")]')
                ident = f"r#{pname}"
            else:
                ident = pname
            lines.append(f"    pub {ident}: {ty},")
        lines.append("}")
        lines.append("")

    out_rs.parent.mkdir(parents=True, exist_ok=True)
    out_rs.write_text("\n".join(lines), encoding="utf-8")


def generate_ts_contracts(openapi_path: Path, out_ts: Path) -> bool:
    out_ts.parent.mkdir(parents=True, exist_ok=True)
    # Prefer local openapi-typescript binary if installed in desktop or phase1 spike, else pnpm dlx
    candidates = [
        REPO_ROOT / "apps" / "desktop" / "node_modules" / ".bin" / "openapi-typescript.cmd",
        REPO_ROOT / "apps" / "desktop" / "node_modules" / ".bin" / "openapi-typescript",
        REPO_ROOT / "spikes" / "phase1" / "schema_codegen" / "ts_roundtrip" / "node_modules" / ".bin" / "openapi-typescript.cmd",
    ]
    exe = next((str(c) for c in candidates if c.exists()), None)
    if exe:
        cmd = [exe, str(openapi_path), "-o", str(out_ts)]
    else:
        pnpm = shutil.which("pnpm") or shutil.which("pnpm.cmd")
        if not pnpm:
            return False
        cmd = [pnpm, "dlx", "openapi-typescript", str(openapi_path), "-o", str(out_ts)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"openapi-typescript failed:\n{proc.stderr}")
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync-desktop", action="store_true", help="Copy generated files into apps/desktop")
    args = ap.parse_args()

    openapi = export_openapi_schema()
    openapi_path = CONTRACTS_DIR / "openapi.json"
    openapi_path.parent.mkdir(parents=True, exist_ok=True)
    openapi_path.write_text(json.dumps(openapi, indent=2), encoding="utf-8")

    rust_out = CONTRACTS_DIR / "generated" / "rust" / "contracts.rs"
    generate_rust_contracts(openapi, rust_out)

    ts_out = CONTRACTS_DIR / "generated" / "ts" / "api.d.ts"
    ts_ok = generate_ts_contracts(openapi_path, ts_out)

    if args.sync_desktop:
        desktop_rust = REPO_ROOT / "apps" / "desktop" / "src-tauri" / "src" / "generated_contracts.rs"
        desktop_ts = REPO_ROOT / "apps" / "desktop" / "src" / "generated" / "api.d.ts"
        if desktop_rust.parent.exists():
            shutil.copy2(rust_out, desktop_rust)
        if ts_ok and desktop_ts.parent.exists():
            shutil.copy2(ts_out, desktop_ts)

    print(f"[CODEGEN OK] OpenAPI -> {openapi_path}")
    print(f"[CODEGEN OK] Rust    -> {rust_out} ({len(openapi['components']['schemas'])} schemas)")
    if ts_ok:
        print(f"[CODEGEN OK] TS      -> {ts_out}")


if __name__ == "__main__":
    main()
