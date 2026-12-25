"""Layer 0 stdlib purity & static architectural compliance tests."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tomllib
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_ROOT / "src" / "manusift_primitives"

FORBIDDEN_TOP_LEVEL_IMPORTS: frozenset[str] = frozenset(
    {
        # Unsafe deserialization
        "pickle",
        "shelve",
        "marshal",
        # Hidden LLM SDKs
        "openai",
        "anthropic",
        "litellm",
        "langchain",
        "google",
        "ollama",
        # Heavy / higher-layer deps
        "pydantic",
        "mcp",
        "fastapi",
        "uvicorn",
        "httpx",
        "numpy",
        "scipy",
        "cv2",
        "pymupdf",
        "fitz",
        "torch",
        "easyocr",
        "openpyxl",
        "pdfplumber",
        "pikepdf",
        "PIL",
        "manusift_core",
        "manusift_runtime",
        "manusift_mcp",
    }
)


def test_pyproject_has_strictly_empty_dependencies() -> None:
    pyproject = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["name"] == "manusift-primitives"
    assert pyproject["project"]["version"] == "0.4.0"
    assert pyproject["project"]["dependencies"] == []


def test_fresh_subprocess_import_loads_zero_non_stdlib_modules() -> None:
    src_parent = str(PKG_ROOT / "src")
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {src_parent!r})\n"
        "before = set(sys.modules)\n"
        "import manusift_primitives\n"
        "import manusift_primitives.path_utils\n"
        "import manusift_primitives.cas\n"
        "import manusift_primitives.table_coords\n"
        "import manusift_primitives.stats_math\n"
        "import manusift_primitives.coverage\n"
        "import manusift_primitives.escalation\n"
        "import manusift_primitives.schemas\n"
        "after = set(sys.modules)\n"
        "added = sorted(after - before)\n"
        "allowed = set(sys.stdlib_module_names) | set(sys.builtin_module_names) | {'manusift_primitives'}\n"
        "non_stdlib = []\n"
        "for mod_name in added:\n"
        "    top = mod_name.split('.', 1)[0]\n"
        "    if top not in allowed:\n"
        "        non_stdlib.append(mod_name)\n"
        "print(json.dumps({'version': manusift_primitives.__version__, 'non_stdlib': non_stdlib, 'added_count': len(added)}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-S", "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    data = json.loads(proc.stdout.strip())
    assert data["version"] == "0.4.0"
    assert data["non_stdlib"] == [], f"Non-stdlib modules loaded: {data['non_stdlib']}"
    assert data["added_count"] > 0


def test_static_ast_compliance_across_all_src_modules() -> None:
    py_files = sorted(SRC_DIR.rglob("*.py"))
    assert len(py_files) >= 8

    for py_file in py_files:
        rel = py_file.relative_to(SRC_DIR).as_posix()
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)

        # 1. Every module starts with `from __future__ import annotations`
        has_future = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in tree.body[:3]
        )
        assert has_future, f"{rel} missing `from __future__ import annotations`"

        for node in ast.walk(tree):
            # 2. Zero forbidden imports
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in FORBIDDEN_TOP_LEVEL_IMPORTS, (
                        f"{rel}: forbidden import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in FORBIDDEN_TOP_LEVEL_IMPORTS, (
                    f"{rel}: forbidden from-import {node.module}"
                )

            # 3. Zero print() in src/
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id == "print":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden print() in Layer 0")

                # 4. Zero .exists() / .is_file() / .is_dir() outside path_utils.py
                if (
                    rel != "path_utils.py"
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("exists", "is_file", "is_dir")
                ):
                    raise AssertionError(
                        f"{rel}:{node.lineno}: raw .{node.func.attr}() outside path_utils.py"
                    )

                # 5. Zero Path(""), Path("."), Path("..")
                if isinstance(node.func, ast.Name) and node.func.id == "Path":
                    assert node.args, f"{rel}:{node.lineno}: bare Path() call"
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            assert arg.value.strip() not in ("", ".", ".."), (
                                f"{rel}:{node.lineno}: forbidden Path({arg.value!r})"
                            )
