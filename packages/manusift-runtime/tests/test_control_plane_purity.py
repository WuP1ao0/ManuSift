"""Layer 2 control-plane zero-heavy-import & zero-pickle purity tests."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
SRC_DIR = PKG_ROOT / "src" / "manusift_runtime"
PRIM_SRC = REPO_ROOT / "packages" / "manusift-primitives" / "src"
RUNTIME_SRC = PKG_ROOT / "src"

FORBIDDEN_RUNTIME_LOADED: frozenset[str] = frozenset(
    {
        "manusift_core",
        "cv2",
        "numpy",
        "pymupdf",
        "fitz",
        "scipy",
        "skimage",
        "openpyxl",
        "pdfplumber",
        "pikepdf",
        "torch",
        "easyocr",
        "PIL",
        "imagehash",
        "sympy",
        "pint",
        "lxml",
        "manusift_sandbox",
        "fastapi",
        "uvicorn",
        "mcp",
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

FORBIDDEN_RUNTIME_AST_IMPORTS: frozenset[str] = FORBIDDEN_RUNTIME_LOADED | frozenset({"marshal"})


def test_pyproject_dependencies_strictly_minimal() -> None:
    pyproject = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject["project"]
    assert proj["name"] == "manusift-runtime"
    assert proj["version"] == "0.4.0"
    assert proj["dependencies"] == ["manusift-primitives", "pydantic>=2.9"]
    dev_deps = proj["optional-dependencies"]["dev"]
    for needed in ("pytest", "pytest-asyncio", "ruff", "psutil"):
        assert any(dep.startswith(needed) for dep in dev_deps), f"missing dev dep {needed}"


def test_fresh_subprocess_import_loads_zero_heavy_or_core_or_pickle_modules() -> None:
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(PRIM_SRC)!r})\n"
        f"sys.path.insert(0, {str(RUNTIME_SRC)!r})\n"
        "before = set(sys.modules)\n"
        "import manusift_runtime\n"
        "import manusift_runtime.state_db\n"
        "import manusift_runtime.ir_store\n"
        "import manusift_runtime.worker_manager\n"
        "import manusift_runtime.log_compactor\n"
        "import manusift_runtime.failure_classifier\n"
        "after = set(sys.modules)\n"
        "added = sorted(after - before)\n"
        "worker_entry_loaded = 'manusift_runtime.worker_entry' in after\n"
        "print(json.dumps({\n"
        "    'version': manusift_runtime.__version__,\n"
        "    'loaded_roots': sorted({m.split('.', 1)[0] for m in after}),\n"
        "    'added_roots': sorted({m.split('.', 1)[0] for m in added}),\n"
        "    'worker_entry_loaded': worker_entry_loaded,\n"
        "}))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(PRIM_SRC), str(RUNTIME_SRC)])
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
        timeout=20,
    )
    data = json.loads(proc.stdout.strip())
    assert data["version"] == "0.4.0"
    assert data["worker_entry_loaded"] is False
    loaded_roots = set(data["loaded_roots"])
    added_roots = set(data["added_roots"])
    leaked = sorted(loaded_roots & FORBIDDEN_RUNTIME_LOADED)
    assert leaked == [], f"Forbidden heavy/core/unsafe modules loaded: {leaked}"
    added_leaked = sorted(added_roots & FORBIDDEN_RUNTIME_AST_IMPORTS)
    assert added_leaked == [], f"Runtime import newly loaded forbidden modules: {added_leaked}"


def test_static_ast_guards_across_runtime_src() -> None:
    py_files = sorted(SRC_DIR.rglob("*.py"))
    assert len(py_files) >= 7

    for py_file in py_files:
        rel = py_file.relative_to(SRC_DIR).as_posix()
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)

        # Future annotations required on every module (MS010)
        has_future = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in tree.body[:4]
        )
        assert has_future, f"{rel} missing `from __future__ import annotations`"

        for node in ast.walk(tree):
            # Zero print() calls anywhere in runtime src (MS005)
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id == "print":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden print()")
                if isinstance(node.func, ast.Attribute) and node.func.attr == "exists":
                    raise AssertionError(f"{rel}:{node.lineno}: raw .exists() call")

            # Outside worker_entry.py, zero manusift_core or heavy imports (MS002/MS003)
            if rel != "worker_entry.py":
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        assert top not in FORBIDDEN_RUNTIME_AST_IMPORTS, (
                            f"{rel}: forbidden import {alias.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".", 1)[0]
                    assert top not in FORBIDDEN_RUNTIME_AST_IMPORTS, (
                        f"{rel}: forbidden from-import {node.module}"
                    )
