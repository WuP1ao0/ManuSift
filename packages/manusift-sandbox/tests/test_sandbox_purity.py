"""Layer 2b import purity, zero-heavy-import isolation, and MS001-MS010 AST checks."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tomllib
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
PRIMITIVES_SRC = REPO_ROOT / "packages" / "manusift-primitives" / "src"
SANDBOX_SRC = PKG_ROOT / "src" / "manusift_sandbox"

FORBIDDEN_SANDBOX_IMPORTS: frozenset[str] = frozenset(
    {
        # Higher / sibling layers
        "manusift_core",
        "manusift_runtime",
        "manusift_mcp",
        "mcp",
        "fastapi",
        "uvicorn",
        # Unsafe deserialization (MS004)
        "pickle",
        "cPickle",
        "_pickle",
        "shelve",
        "marshal",
        # Hidden LLMs (MS006)
        "openai",
        "anthropic",
        "litellm",
        "langchain",
        "ollama",
        # Heavy scientific / PDF / CV / XML deps (MS002)
        "cv2",
        "numpy",
        "scipy",
        "skimage",
        "pymupdf",
        "fitz",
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
    }
)


def test_pyproject_metadata_and_minimal_dependencies() -> None:
    pyproject = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject["project"]
    assert proj["name"] == "manusift-sandbox"
    assert proj["version"] == "0.4.0"
    deps = proj["dependencies"]
    assert "manusift-primitives" in deps
    assert any(d.startswith("pydantic") for d in deps)
    assert any(d.startswith("httpx") for d in deps)
    assert len(deps) == 3


def test_fresh_subprocess_import_loads_zero_forbidden_modules() -> None:
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(PRIMITIVES_SRC)!r})\n"
        f"sys.path.insert(0, {str(PKG_ROOT / 'src')!r})\n"
        "before = set(sys.modules)\n"
        "import manusift_sandbox\n"
        "import manusift_sandbox.registries\n"
        "import manusift_sandbox.fetcher\n"
        "import manusift_sandbox.time_travel\n"
        "import manusift_sandbox.runner\n"
        "import manusift_sandbox.exporter\n"
        "import manusift_sandbox.hpc\n"
        "import manusift_sandbox.replay\n"
        "added = set(sys.modules) - before\n"
        f"forbidden = {sorted(FORBIDDEN_SANDBOX_IMPORTS)!r}\n"
        "added_tops = {m.split('.', 1)[0] for m in added}\n"
        "hits = sorted(set(forbidden) & added_tops)\n"
        "print(json.dumps({'version': manusift_sandbox.__version__, 'hits': hits}))\n"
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
    assert data["hits"] == [], f"Forbidden modules loaded on import: {data['hits']}"


def test_static_ast_compliance_ms001_to_ms010() -> None:
    py_files = sorted(SANDBOX_SRC.rglob("*.py"))
    assert len(py_files) == 8

    for py_file in py_files:
        rel = py_file.relative_to(SANDBOX_SRC).as_posix()
        source = py_file.read_text(encoding="utf-8")
        lines = source.splitlines()
        assert len(lines) < 1500, f"{rel} exceeds MS010 1500-line ceiling ({len(lines)} lines)"

        tree = ast.parse(source, filename=rel)
        has_future = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in tree.body[:3]
        )
        assert has_future, f"{rel} missing `from __future__ import annotations` (MS010)"

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in FORBIDDEN_SANDBOX_IMPORTS, (
                        f"{rel}:{node.lineno}: forbidden import `{alias.name}`"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in FORBIDDEN_SANDBOX_IMPORTS, (
                    f"{rel}:{node.lineno}: forbidden from-import `{node.module}`"
                )
                assert not node.module.startswith("google.genai"), (
                    f"{rel}:{node.lineno}: forbidden LLM import `{node.module}`"
                )

            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id == "print":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden print() (MS005)")
                if isinstance(node.func, ast.Attribute) and node.func.attr == "exists":
                    raise AssertionError(f"{rel}:{node.lineno}: forbidden raw .exists() (MS001)")
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("is_file", "is_dir")
                    and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "info")
                ):
                    raise AssertionError(
                        f"{rel}:{node.lineno}: forbidden raw .{node.func.attr}() (MS001)"
                    )
                if isinstance(node.func, ast.Name) and node.func.id == "Path":
                    assert node.args, f"{rel}:{node.lineno}: forbidden bare Path() (MS001)"
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            assert arg.value.strip() not in ("", ".", ".."), (
                                f"{rel}:{node.lineno}: forbidden Path({arg.value!r}) (MS001)"
                            )
