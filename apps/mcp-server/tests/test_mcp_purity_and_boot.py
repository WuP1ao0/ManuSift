"""Layer 3 control-plane purity, zero-heavy-import, and cold-boot (<250ms) tests."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tomllib
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_ROOT / "src" / "manusift_mcp"

FORBIDDEN_COLD_BOOT_MODULES: frozenset[str] = frozenset(
    {
        "manusift_core",
        "manusift_runtime.worker_entry",
        "cv2",
        "scipy",
        "skimage",
        "pymupdf",
        "fitz",
        "openpyxl",
        "pdfplumber",
        "pikepdf",
        "torch",
        "easyocr",
        "numpy",
        "PIL",
        "imagehash",
        "sympy",
        "pint",
        "lxml",
        "fastapi",
        "uvicorn",
        "pickle",
        "cPickle",
        "_pickle",
        "shelve",
        "openai",
        "anthropic",
        "litellm",
        "langchain",
        "ollama",
    }
)

FORBIDDEN_SERVER_HEAVY_MODULES: frozenset[str] = FORBIDDEN_COLD_BOOT_MODULES - frozenset(
    {"uvicorn", "pickle", "_pickle", "cPickle"}
)


def test_pyproject_metadata_and_dependencies() -> None:
    pyproject = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject["project"]
    assert proj["name"] == "manusift-mcp"
    assert proj["version"] == "0.4.0"
    deps = set(proj["dependencies"])
    for req in ("manusift-primitives", "manusift-runtime", "manusift-sandbox"):
        assert req in deps
    assert any(d.startswith("mcp") for d in deps)
    assert any(d.startswith("pydantic") for d in deps)
    assert any(d.startswith("httpx") for d in deps)
    assert proj["scripts"]["manusift-mcp"] == "manusift_mcp.server:main"


def test_fresh_subprocess_import_purity_and_cold_boot() -> None:
    probe = (
        "import json, sys, time\n"
        "t0 = time.perf_counter()\n"
        "import manusift_mcp\n"
        "boot_ms = (time.perf_counter() - t0) * 1000.0\n"
        "loaded = sorted(sys.modules)\n"
        "print(json.dumps({\n"
        "    'version': manusift_mcp.__version__,\n"
        "    'boot_ms': round(boot_ms, 2),\n"
        "    'loaded_roots': sorted({m.split('.', 1)[0] for m in loaded}),\n"
        "    'worker_entry_loaded': 'manusift_runtime.worker_entry' in sys.modules,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    data = json.loads(proc.stdout.strip())
    assert data["version"] == "0.4.0"
    assert data["worker_entry_loaded"] is False
    assert data["boot_ms"] < 100.0, f"Cold-boot exceeded 100ms budget: {data['boot_ms']}ms"

    loaded_roots = set(data["loaded_roots"])
    leaked = sorted(loaded_roots & FORBIDDEN_COLD_BOOT_MODULES)
    assert leaked == [], f"import manusift_mcp eagerly loaded forbidden modules: {leaked}"


def test_fresh_subprocess_server_creation_never_imports_core_or_heavy_libs(tmp_path: Path) -> None:
    probe = (
        "import json, sys\n"
        "from manusift_mcp import ManuSiftContext, create_mcp_server\n"
        f"ctx = ManuSiftContext({str(tmp_path)!r})\n"
        "srv = create_mcp_server(context=ctx)\n"
        "ctx.state_db.close()\n"
        "print(json.dumps({\n"
        "    'server_name': srv.name,\n"
        "    'loaded_roots': sorted({m.split('.', 1)[0] for m in sys.modules}),\n"
        "    'worker_entry_loaded': 'manusift_runtime.worker_entry' in sys.modules,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    data = json.loads(proc.stdout.strip())
    assert data["server_name"] == "manusift"
    assert data["worker_entry_loaded"] is False
    leaked = sorted(set(data["loaded_roots"]) & FORBIDDEN_SERVER_HEAVY_MODULES)
    assert leaked == [], f"Server creation imported forbidden heavy/core modules: {leaked}"


def test_init_does_not_import_typing() -> None:
    """Keep manusift_mcp.__init__ free of eager typing imports for sub-5ms cold boot."""
    init_path = SRC_DIR / "__init__.py"
    tree = ast.parse(init_path.read_text(encoding="utf-8"), filename="__init__.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "typing", "__init__.py must not import typing"
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "typing", "__init__.py must not import from typing"


def test_static_ast_guards_across_mcp_src() -> None:
    py_files = sorted(SRC_DIR.rglob("*.py"))
    assert len(py_files) >= 10

    for py_file in py_files:
        rel = py_file.relative_to(SRC_DIR).as_posix()
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)

        has_future = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in tree.body[:4]
        )
        assert has_future, f"{rel} missing `from __future__ import annotations`"

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id == "print":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden print() in MCP src")
                if isinstance(node.func, ast.Attribute) and node.func.attr == "exists":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden raw .exists() call")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in FORBIDDEN_COLD_BOOT_MODULES, (
                        f"{rel}: forbidden import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in FORBIDDEN_COLD_BOOT_MODULES, (
                    f"{rel}: forbidden import from {node.module}"
                )
                assert node.module != "manusift_runtime.worker_entry", (
                    f"{rel}: forbidden worker_entry import"
                )
