"""Comprehensive pytest suite for MS001-MS010 architecture linter and docs-sync verifier."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCH_SCRIPT = REPO_ROOT / "scripts" / "lint" / "check_architecture.py"
DOCS_SCRIPT = REPO_ROOT / "scripts" / "lint" / "check_docs_sync.py"


def _load_script_module(module_name: str, script_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


arch_lint = _load_script_module("manusift_check_architecture", ARCH_SCRIPT)
docs_sync = _load_script_module("manusift_check_docs_sync", DOCS_SCRIPT)


def _write_module(root: Path, rel_path: str, body: str, *, include_future: bool = True) -> Path:
    full_path = root / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "from __future__ import annotations\n\n" if include_future else ""
    full_path.write_text(prefix + body, encoding="utf-8")
    return full_path


def _rules_for(
    root: Path, *, max_lines: int = arch_lint.DEFAULT_MAX_LINES
) -> list[tuple[str, str]]:
    _, violations = arch_lint.scan_repository(root, max_lines=max_lines)
    return [(v.rule, v.message) for v in violations]


def _make_clean_docs_repo(root: Path) -> None:
    for rel_path in docs_sync.REQUIRED_DOCS:
        p = root / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel_path}\n", encoding="utf-8")

    (root / "docs" / "adr" / "0001-layer-dag.md").write_text("# ADR 0001\n", encoding="utf-8")
    (root / "docs" / "adr" / "0002-mcp-stdio.md").write_text("# ADR 0002\n", encoding="utf-8")
    (root / "docs" / "adr" / "README.md").write_text(
        "# ADRs\n\n- [0001](0001-layer-dag.md)\n- [0002](./0002-mcp-stdio.md)\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        "[project]\n"
        'name = "manusift-test"\n'
        'version = "0.4.0"\n\n'
        "[tool.uv.workspace]\n"
        "members = [\n"
        '    "packages/manusift-primitives",\n'
        '    "packages/manusift-core",\n'
        '    "packages/manusift-runtime",\n'
        '    "apps/mcp-server",\n'
        "]\n",
        encoding="utf-8",
    )
    (root / "docs" / "ARCHITECTURE.md").write_text(
        "# Architecture\n\n"
        "- `packages/manusift-primitives`\n"
        "- `packages/manusift-core`\n"
        "- `packages/manusift-runtime`\n"
        "- `apps/mcp-server`\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# MS001: Path safety
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "snippet"),
    [
        ("zero_arg_path", "from pathlib import Path\np = Path()\n"),
        ("empty_str", "from pathlib import Path\np = Path('')\n"),
        ("whitespace_str", "from pathlib import Path\np = Path('   ')\n"),
        ("dot_str", "from pathlib import Path\np = Path('.')\n"),
        ("dotdot_str", "from pathlib import Path\np = Path('..')\n"),
        ("drive_bare", "from pathlib import Path\np = Path('C:')\n"),
        ("drive_dot", "from pathlib import Path\np = Path('C:.')\n"),
        ("drive_relative", "from pathlib import Path\np = Path('C:relative.txt')\n"),
        (
            "boolop_empty",
            "from pathlib import Path\ndef f(x: str | None) -> Path:\n    return Path(x or '')\n",
        ),
        (
            "boolop_dot",
            "from pathlib import Path\ndef f(x: str | None) -> Path:\n    return Path(x or '.')\n",
        ),
        (
            "ifexp_empty",
            "from pathlib import Path\ndef f(x: str, c: bool) -> Path:\n    return Path(x if c else '')\n",
        ),
        (
            "nested_str_wrapper",
            "from pathlib import Path\ndef f(x: str | None) -> Path:\n    return Path(str(x or ''))\n",
        ),
        (
            "nested_fspath_purepath",
            "import os\nfrom pathlib import Path, PurePath\np = Path(os.fspath(PurePath('')))\n",
        ),
        ("module_attr_path", "import pathlib\np = pathlib.Path('')\n"),
        ("aliased_path_ctor", "from pathlib import Path as P\np = P('.')\n"),
        ("pure_windows_drive", "from pathlib import PureWindowsPath\np = PureWindowsPath('D:.')\n"),
        (
            "path_ctor_ignores_escape_hatch",
            "from pathlib import Path\np = Path('')  # manusift: allow-exists: must still fail\n",
        ),
        (
            "dot_exists",
            "from pathlib import Path\ndef f(p: Path) -> bool:\n    return p.exists()\n",
        ),
        (
            "dot_exists_kwarg",
            "from pathlib import Path\ndef f(p: Path) -> bool:\n    return p.exists(follow_symlinks=False)\n",
        ),
        ("os_path_exists", "import os\ndef f(p: str) -> bool:\n    return os.path.exists(p)\n"),
        ("os_path_isfile", "import os\ndef f(p: str) -> bool:\n    return os.path.isfile(p)\n"),
        ("os_path_isdir", "import os\ndef f(p: str) -> bool:\n    return os.path.isdir(p)\n"),
        (
            "posixpath_isfile",
            "import posixpath\ndef f(p: str) -> bool:\n    return posixpath.isfile(p)\n",
        ),
        (
            "ntpath_isdir",
            "import ntpath\ndef f(p: str) -> bool:\n    return ntpath.isdir(p)\n",
        ),
        (
            "aliased_os_path_module",
            "import os.path as osp\ndef f(p: str) -> bool:\n    return osp.exists(p)\n",
        ),
        (
            "aliased_exists_import",
            "from os.path import exists as ex\ndef f(p: str) -> bool:\n    return ex(p)\n",
        ),
        (
            "aliased_isfile_import",
            "from os.path import isfile as isf\ndef f(p: str) -> bool:\n    return isf(p)\n",
        ),
        (
            "aliased_isdir_import",
            "from os.path import isdir as isd\ndef f(p: str) -> bool:\n    return isd(p)\n",
        ),
        (
            "bare_allow_exists_rejected",
            "from pathlib import Path\ndef f(p: Path) -> bool:\n    return p.exists()  # manusift: allow-exists\n",
        ),
        (
            "empty_colon_reason_rejected",
            "from pathlib import Path\ndef f(p: Path) -> bool:\n    return p.exists()  # manusift: allow-exists:   \n",
        ),
        (
            "empty_paren_reason_rejected",
            "from pathlib import Path\ndef f(p: Path) -> bool:\n    return p.exists()  # manusift: allow-exists ()\n",
        ),
        (
            "string_literal_not_comment",
            'from pathlib import Path\ndef f(p: Path) -> bool:\n    _ = "# manusift: allow-exists: fake"; return p.exists()\n',
        ),
    ],
)
def test_ms001_detects_path_safety_violations(tmp_path: Path, case_id: str, snippet: str) -> None:
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/sample.py", snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS001" for rule, _ in rules), f"{case_id} missed MS001: {rules}"


def test_ms001_allows_clean_code_reasoned_escape_and_path_utils(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/clean.py",
        (
            "import os\n"
            "from pathlib import Path\n\n"
            "def ok(raw: str) -> bool:\n"
            "    p = Path('data/sample.pdf')\n"
            "    win = Path('C:/data/sample.pdf')\n"
            "    if p.is_file() or win.is_dir():\n"
            "        return True\n"
            "    if p.exists():  # manusift: allow-exists: checking atomic lock sentinel\n"
            "        return True\n"
            "    return os.path.isfile(raw)  # manusift: allow-exists (legacy stat probe)\n"
        ),
    )
    # path_utils.py inside manusift-primitives is explicitly exempt from MS001
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/path_utils.py",
        (
            "import os\n"
            "from pathlib import Path\n\n"
            "def existing_file_path(raw: str) -> Path | None:\n"
            "    if not raw.strip():\n"
            "        return None\n"
            "    p = Path(raw)\n"
            "    return p if os.path.exists(str(p)) and p.is_file() else None\n"
        ),
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS002: Zero heavy imports & stdlib purity
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("rel_path", "snippet"),
    [
        (
            "packages/manusift-primitives/src/manusift_primitives/models.py",
            "import pydantic\n",
        ),
        (
            "packages/manusift-primitives/src/manusift_primitives/dyn.py",
            "import importlib\nmod = importlib.import_module('numpy')\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/manager.py",
            "import manusift_core\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/lazy_bad.py",
            "def run() -> None:\n    import cv2\n    _ = cv2\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/dyn_bad.py",
            "import importlib\ndef run() -> None:\n    importlib.import_module('manusift_core.engine')\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "from manusift_core import engine\n_ = engine\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/heavy.py",
            "def tool() -> None:\n    from PIL import Image\n    _ = Image\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "import cv2\n_ = cv2\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "try:\n    import numpy\nexcept ImportError:\n    numpy = None\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    pass\nelse:\n    import scipy\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "import importlib\n_m = importlib.import_module('pymupdf')\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "import sympy\n_ = sympy\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "import pint\n_ = pint\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/__init__.py",
            "from lxml import etree\n_ = etree\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_core.py",
            "import manusift_core\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_cv2.py",
            "import cv2\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_sympy.py",
            "import sympy\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_pint.py",
            "import pint\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_lxml.py",
            "import lxml\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/bad_sympy.py",
            "import sympy\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/bad_lxml.py",
            "from lxml import etree\n_ = etree\n",
        ),
    ],
)
def test_ms002_detects_heavy_and_non_stdlib_imports(
    tmp_path: Path, rel_path: str, snippet: str
) -> None:
    _write_module(tmp_path, rel_path, snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS002" for rule, _ in rules), f"Missed MS002 for {rel_path}: {rules}"


def test_ms002_allows_clean_layer_imports_and_lazy_core_init(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/stats.py",
        "import json\nimport math\nfrom pathlib import Path\nfrom . import path_utils\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-runtime/src/manusift_runtime/worker_entry.py",
        "import manusift_primitives\nimport manusift_core\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/__init__.py",
        (
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n"
            "    import cv2\n"
            "    import numpy as np\n\n"
            "def load_vision() -> object:\n"
            "    import cv2\n"
            "    return cv2\n"
        ),
    )
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/detectors/vision.py",
        "import cv2\nimport numpy as np\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-sandbox/src/manusift_sandbox/builder.py",
        "import httpx\nimport pydantic\nimport manusift_primitives\n",
    )
    _write_module(
        tmp_path,
        "apps/mcp-server/src/manusift_mcp/server.py",
        "import mcp\nimport manusift_primitives\nimport manusift_runtime\nimport manusift_sandbox\n",
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS003: Strict acyclic layer DAG
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("rel_path", "snippet"),
    [
        (
            "packages/manusift-primitives/src/manusift_primitives/bad.py",
            "import manusift_core\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_rt.py",
            "import manusift_runtime\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_sandbox.py",
            "import manusift_sandbox\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_mcp_pkg.py",
            "import manusift_mcp\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_mcp_sdk.py",
            "import mcp\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_fastapi.py",
            "from fastapi import FastAPI\n",
        ),
        (
            "packages/manusift-core/src/manusift_core/bad_uvicorn.py",
            "import uvicorn\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/manager.py",
            "import manusift_core\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/bad_sandbox.py",
            "import manusift_sandbox\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/worker_entry.py",
            "import manusift_mcp\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_core.py",
            "import manusift_core\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_rt.py",
            "import manusift_runtime\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_mcp_pkg.py",
            "import manusift_mcp\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_mcp_sdk.py",
            "import mcp\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_fastapi.py",
            "import fastapi\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/bad_uvicorn.py",
            "import uvicorn\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/bad_core.py",
            "import importlib\nimportlib.import_module('manusift_core.engine')\n",
        ),
    ],
)
def test_ms003_detects_dag_violations(tmp_path: Path, rel_path: str, snippet: str) -> None:
    _write_module(tmp_path, rel_path, snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS003" for rule, _ in rules), f"Missed MS003 for {rel_path}: {rules}"


def test_ms003_allows_valid_dag_edges(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/a.py",
        "from manusift_primitives import b\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/a.py",
        "import manusift_primitives\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-runtime/src/manusift_runtime/manager.py",
        "import manusift_primitives\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-runtime/src/manusift_runtime/worker_entry.py",
        "import manusift_primitives\nimport manusift_core\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-sandbox/src/manusift_sandbox/runner.py",
        "import httpx\nimport pydantic\nimport manusift_primitives\nfrom manusift_sandbox import helper\n",
    )
    _write_module(
        tmp_path,
        "apps/mcp-server/src/manusift_mcp/server.py",
        "import manusift_primitives\nimport manusift_runtime\nimport manusift_sandbox\n",
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS004: Unsafe deserialization ban
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "snippet"),
    [
        ("pickle", "import pickle\n"),
        ("from_pickle", "from pickle import loads\n"),
        ("cpickle", "import cPickle\n"),
        ("_pickle", "import _pickle\n"),
        ("shelve", "import shelve\n"),
        ("marshal", "import marshal\n"),
        ("dynamic_pickle", "import importlib\nimportlib.import_module('pickle')\n"),
        ("yaml_load_no_loader", "import yaml\nyaml.load('a: 1')\n"),
        ("yaml_load_full_loader", "import yaml\nyaml.load('a: 1', Loader=yaml.FullLoader)\n"),
        ("yaml_load_unsafe_loader", "import yaml\nyaml.load('a: 1', Loader=yaml.UnsafeLoader)\n"),
        ("yaml_unsafe_load", "import yaml\nyaml.unsafe_load('a: 1')\n"),
        ("yaml_full_load", "import yaml\nyaml.full_load('a: 1')\n"),
        ("yaml_aliased_load", "from yaml import load as yload\nyload('a: 1')\n"),
        ("yaml_aliased_full_load", "from yaml import full_load as fl\nfl('a: 1')\n"),
    ],
)
def test_ms004_detects_unsafe_deserialization(tmp_path: Path, case_id: str, snippet: str) -> None:
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/deser.py", snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS004" for rule, _ in rules), f"{case_id} missed MS004: {rules}"


def test_ms004_detects_pickle_in_sandbox(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-sandbox/src/manusift_sandbox/bad_pickle.py",
        "import pickle\n",
    )
    rules = _rules_for(tmp_path)
    assert any(rule == "MS004" for rule, _ in rules), f"sandbox pickle missed MS004: {rules}"


def test_ms004_allows_safe_yaml_and_json(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/safe_deser.py",
        (
            "import json\n"
            "import yaml\n"
            "from yaml import CSafeLoader as CSL, SafeLoader, load as yload\n\n"
            "def parse(raw: str) -> object:\n"
            "    _ = json.loads('{}')\n"
            "    _ = yaml.safe_load(raw)\n"
            "    _ = yaml.safe_load_all(raw)\n"
            "    _ = yaml.load(raw, Loader=yaml.SafeLoader)\n"
            "    _ = yaml.load(raw, Loader=yaml.CSafeLoader)\n"
            "    _ = yload(raw, Loader=SafeLoader)\n"
            "    return yload(raw, Loader=CSL)\n"
        ),
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS005: MCP stdio framing safety
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("rel_path", "snippet"),
    [
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "print('framing broken')\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "print('cannot escape in mcp-server')  # manusift: allow-stdout\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "import sys\nsys.stdout.write('bad')\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "import sys\nsys.stdout.writelines(['bad'])\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "import sys\nsys.__stdout__.write('bad')\n",
        ),
        (
            "apps/mcp-server/src/manusift_mcp/server.py",
            "import sys\nsys.stdout.buffer.write(b'bad')\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/manager.py",
            "from sys import stdout as out\nout.write('bad')\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/manager.py",
            "print('escape forbidden outside cli')  # manusift: allow-stdout\n",
        ),
        (
            "packages/manusift-runtime/src/manusift_runtime/cli.py",
            "print('missing escape hatch in cli')\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/runner.py",
            "print('sandbox stdout corrupts mcp stdio')\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/runner.py",
            "import sys\nsys.stdout.write('bad')\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/runner.py",
            "import sys\nsys.stdout.writelines(['bad'])\n",
        ),
        (
            "packages/manusift-sandbox/src/manusift_sandbox/cli.py",
            "print('no allow-stdout escape in sandbox')  # manusift: allow-stdout\n",
        ),
    ],
)
def test_ms005_detects_stdio_violations(tmp_path: Path, rel_path: str, snippet: str) -> None:
    _write_module(tmp_path, rel_path, snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS005" for rule, _ in rules), f"Missed MS005 for {rel_path}: {rules}"


def test_ms005_allows_stderr_logging_and_cli_escape_hatch(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "apps/mcp-server/src/manusift_mcp/server.py",
        (
            "import logging\n"
            "import sys\n\n"
            "def log_ok() -> None:\n"
            "    sys.stderr.write('ok\\n')\n"
            "    logging.getLogger(__name__).info('started')\n"
        ),
    )
    _write_module(
        tmp_path,
        "packages/manusift-runtime/src/manusift_runtime/cli.py",
        "print('human cli output')  # manusift: allow-stdout\n",
    )
    _write_module(
        tmp_path,
        "packages/manusift-runtime/src/manusift_runtime/__main__.py",
        "import sys\nsys.stdout.write('ok\\n')  # manusift: allow-stdout\n",
    )
    # MS005 does not apply to manusift-core
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/diag.py",
        "def show() -> None:\n    print('core cli diagnostic')\n",
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS006: Zero hidden LLM ban
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "snippet"),
    [
        ("openai", "import openai\n"),
        ("from_openai", "from openai import OpenAI\n"),
        ("anthropic", "from anthropic import Anthropic\n"),
        ("litellm", "import litellm\n"),
        ("langchain", "import langchain\n"),
        ("langchain_core", "from langchain_core import runnables\n"),
        ("langchain_openai", "import langchain_openai\n"),
        ("import_google_genai", "import google.genai\n"),
        ("from_google_import_genai", "from google import genai\n"),
        ("from_google_genai", "from google.genai import Client\n"),
        ("ollama", "import ollama\n"),
        ("dynamic_openai", "import importlib\nimportlib.import_module('openai')\n"),
        ("dynamic_google_genai", "import importlib\nimportlib.import_module('google.genai')\n"),
    ],
)
def test_ms006_detects_hidden_llm_imports(tmp_path: Path, case_id: str, snippet: str) -> None:
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/llm.py", snippet)
    _, violations = arch_lint.scan_repository(tmp_path)
    ms006 = [v for v in violations if v.rule == "MS006"]
    assert len(ms006) == 1, f"{case_id} expected exactly 1 MS006 violation, got: {violations}"


def test_ms006_allows_non_llm_google_packages(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/proto.py",
        "import google.protobuf\nfrom google import protobuf\n",
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS007: Deterministic filesystem traversal
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "snippet"),
    [
        (
            "list_glob",
            "from pathlib import Path\ndef f(p: Path) -> list[Path]:\n    return list(p.glob('*.py'))\n",
        ),
        (
            "list_rglob",
            "from pathlib import Path\ndef f(p: Path) -> list[Path]:\n    return list(p.rglob('*.py'))\n",
        ),
        (
            "for_iterdir",
            "from pathlib import Path\ndef f(p: Path) -> None:\n    for _ in p.iterdir():\n        pass\n",
        ),
        ("os_listdir", "import os\ndef f(d: str) -> list[str]:\n    return os.listdir(d)\n"),
        (
            "aliased_listdir",
            "from os import listdir as ld\ndef f(d: str) -> list[str]:\n    return ld(d)\n",
        ),
        (
            "indirect_sorted_list",
            "from pathlib import Path\ndef f(p: Path) -> list[Path]:\n    return sorted(list(p.glob('*.py')))\n",
        ),
    ],
)
def test_ms007_detects_unsorted_traversals(tmp_path: Path, case_id: str, snippet: str) -> None:
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/walk.py", snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS007" for rule, _ in rules), f"{case_id} missed MS007: {rules}"


def test_ms007_allows_directly_sorted_traversals(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/walk_ok.py",
        (
            "import os\n"
            "from os import listdir as ld\n"
            "from pathlib import Path\n\n"
            "def scan(p: Path, d: str) -> tuple[list[Path], list[Path], list[Path], list[str], list[str]]:\n"
            "    return (\n"
            "        sorted(p.glob('*.py')),\n"
            "        sorted(p.rglob('*.py'), key=lambda x: x.name),\n"
            "        sorted(p.iterdir()),\n"
            "        sorted(os.listdir(d), reverse=True),\n"
            "        sorted(ld(d)),\n"
            "    )\n"
        ),
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS008: Cross-platform UTF-8 & PyMuPDF hygiene
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "snippet"),
    [
        (
            "read_text_no_enc",
            "from pathlib import Path\ndef f(p: Path) -> str:\n    return p.read_text()\n",
        ),
        (
            "write_text_no_enc",
            "from pathlib import Path\ndef f(p: Path) -> int:\n    return p.write_text('hi')\n",
        ),
        ("open_default", "def f(p: str) -> object:\n    return open(p)\n"),
        ("open_text_r", "def f(p: str) -> object:\n    return open(p, 'r')\n"),
        ("open_mode_kw", "def f(p: str) -> object:\n    return open(p, mode='w')\n"),
        ("io_open_text", "import io\ndef f(p: str) -> object:\n    return io.open(p, 'r')\n"),
        (
            "path_open_default",
            "from pathlib import Path\ndef f(p: Path) -> object:\n    return p.open()\n",
        ),
        (
            "path_open_r",
            "from pathlib import Path\ndef f(p: Path) -> object:\n    return p.open('r')\n",
        ),
        ("import_fitz", "import fitz\n"),
        ("from_fitz", "from fitz import Document\n"),
        ("find_spec_fitz", "from importlib.util import find_spec\nHAS = find_spec('fitz')\n"),
        (
            "importlib_util_find_spec_fitz",
            "import importlib.util\nHAS = importlib.util.find_spec('fitz')\n",
        ),
        ("import_module_fitz", "import importlib\nimportlib.import_module('fitz')\n"),
    ],
)
def test_ms008_detects_encoding_and_fitz_violations(
    tmp_path: Path, case_id: str, snippet: str
) -> None:
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/io_bad.py", snippet)
    rules = _rules_for(tmp_path)
    assert any(rule == "MS008" for rule, _ in rules), f"{case_id} missed MS008: {rules}"


def test_ms008_allows_utf8_binary_non_text_open_and_pymupdf(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/io_ok.py",
        (
            "import gzip\n"
            "from importlib.util import find_spec\n"
            "import io\n"
            "from pathlib import Path\n"
            "import pikepdf\n"
            "from PIL import Image\n"
            "import pymupdf\n"
            "import tarfile\n"
            "import zipfile\n\n"
            "HAS_PYMUPDF = find_spec('pymupdf') is not None\n\n"
            "def ok(p: Path) -> str:\n"
            "    _ = open(p, 'rb')\n"
            "    _ = open(p, mode='w+b')\n"
            "    _ = open(p, 'r', encoding='utf-8')\n"
            "    _ = io.open(p, 'rb')\n"
            "    _ = io.open(p, 'r', encoding='utf-8')\n"
            "    _ = p.open('rb')\n"
            "    _ = p.open('r', encoding='utf-8')\n"
            "    _ = Image.open(p)\n"
            "    _ = pymupdf.open(p)\n"
            "    _ = pikepdf.open(p)\n"
            "    _ = tarfile.open(p)\n"
            "    _ = gzip.open(p)\n"
            "    with zipfile.ZipFile(p) as zf:\n"
            "        _ = zf.open('xl/workbook.xml', 'r')\n"
            "    p.write_text('ok', encoding='utf-8')\n"
            "    return p.read_text(encoding='utf-8')\n"
        ),
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS009: Single-source anti-duplication
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "symbol",
    [
        "existing_file_path",
        "existing_dir_path",
        "_reg_gamma_q",
        "_reg_inc_beta",
        "resolve_a1_to_table_coord",
    ],
)
def test_ms009_detects_duplicate_primitive_definitions(tmp_path: Path, symbol: str) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/dup.py",
        f"def {symbol}() -> None:\n    return None\n",
    )
    rules = _rules_for(tmp_path)
    assert any(rule == "MS009" for rule, _ in rules), f"Missed MS009 for {symbol}: {rules}"


def test_ms009_allows_definition_in_primitives_and_reexport_elsewhere(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/all_prims.py",
        (
            "def existing_file_path() -> None:\n    return None\n\n"
            "def existing_dir_path() -> None:\n    return None\n\n"
            "def _reg_gamma_q() -> None:\n    return None\n\n"
            "def _reg_inc_beta() -> None:\n    return None\n\n"
            "def resolve_a1_to_table_coord() -> None:\n    return None\n"
        ),
    )
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/reexport.py",
        (
            "from manusift_primitives.all_prims import (\n"
            "    _reg_gamma_q,\n"
            "    _reg_inc_beta,\n"
            "    existing_dir_path,\n"
            "    existing_file_path,\n"
            "    resolve_a1_to_table_coord,\n"
            ")\n\n"
            "__all__ = [\n"
            "    '_reg_gamma_q',\n"
            "    '_reg_inc_beta',\n"
            "    'existing_dir_path',\n"
            "    'existing_file_path',\n"
            "    'resolve_a1_to_table_coord',\n"
            "]\n"
        ),
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# MS010: Module hygiene & line ceiling
# ---------------------------------------------------------------------------
def test_ms010_detects_missing_future_annotations(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/no_future.py",
        "X: int = 1\n",
        include_future=False,
    )
    rules = _rules_for(tmp_path)
    assert any(rule == "MS010" and "annotations" in msg for rule, msg in rules)


def test_ms010_detects_line_ceiling_violation(tmp_path: Path) -> None:
    body = "\n".join(f"V_{i} = {i}" for i in range(25)) + "\n"
    _write_module(tmp_path, "packages/manusift-core/src/manusift_core/big.py", body)
    rules = _rules_for(tmp_path, max_lines=20)
    assert any(rule == "MS010" and "ceiling" in msg for rule, msg in rules)


def test_ms010_allows_empty_and_comment_only_modules(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-core/src/manusift_core/__init__.py",
        "",
        include_future=False,
    )
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/__init__.py",
        "# Pure marker module\n",
        include_future=False,
    )
    assert _rules_for(tmp_path) == []


# ---------------------------------------------------------------------------
# CLI & JSON contract tests for check_architecture.py
# ---------------------------------------------------------------------------
def test_architecture_cli_json_and_exit_codes(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "packages/manusift-primitives/src/manusift_primitives/ok.py",
        "VALUE = 42\n",
    )
    clean_proc = subprocess.run(
        [sys.executable, str(ARCH_SCRIPT), "--root", str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert clean_proc.returncode == 0, clean_proc.stderr
    clean_payload = json.loads(clean_proc.stdout)
    assert clean_payload["files_scanned"] == 1
    assert clean_payload["violation_count"] == 0
    assert clean_payload["violations"] == []

    # Add a violating module and verify CLI exit code 1 + JSON schema + --max-lines
    _write_module(
        tmp_path,
        "apps/mcp-server/src/manusift_mcp/bad.py",
        "import openai\nprint('oops')\n",
    )
    dirty_proc = subprocess.run(
        [
            sys.executable,
            str(ARCH_SCRIPT),
            "--root",
            str(tmp_path),
            "--json",
            "--max-lines",
            "3",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert dirty_proc.returncode == 1
    dirty_payload = json.loads(dirty_proc.stdout)
    assert dirty_payload["files_scanned"] == 2
    assert dirty_payload["violation_count"] >= 3
    found_rules = {item["rule"] for item in dirty_payload["violations"]}
    assert {"MS005", "MS006", "MS010"} <= found_rules

    # Verify main() text formatting exit code
    assert arch_lint.main(["--root", str(tmp_path)]) == 1


# ---------------------------------------------------------------------------
# check_docs_sync.py tests
# ---------------------------------------------------------------------------
def test_docs_sync_passes_on_clean_synthetic_repo(tmp_path: Path) -> None:
    _make_clean_docs_repo(tmp_path)
    assert docs_sync.check_docs_sync(tmp_path) == []

    proc = subprocess.run(
        [sys.executable, str(DOCS_SCRIPT), "--root", str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["issue_count"] == 0
    assert payload["issues"] == []


def test_docs_sync_detects_missing_required_doc(tmp_path: Path) -> None:
    _make_clean_docs_repo(tmp_path)
    (tmp_path / "docs" / "MCP_CONTRACT.md").unlink()

    issues = docs_sync.check_docs_sync(tmp_path)
    assert any(
        issue.check == "required_doc" and issue.path == "docs/MCP_CONTRACT.md" for issue in issues
    )
    assert docs_sync.main(["--root", str(tmp_path)]) == 1


def test_docs_sync_detects_unindexed_adr(tmp_path: Path) -> None:
    _make_clean_docs_repo(tmp_path)
    (tmp_path / "docs" / "adr" / "0003-orphan-decision.md").write_text(
        "# ADR 3\n", encoding="utf-8"
    )

    issues = docs_sync.check_docs_sync(tmp_path)
    assert any(
        issue.check == "adr_unindexed" and issue.path == "docs/adr/0003-orphan-decision.md"
        for issue in issues
    )


def test_docs_sync_detects_broken_adr_link(tmp_path: Path) -> None:
    _make_clean_docs_repo(tmp_path)
    adr_readme = tmp_path / "docs" / "adr" / "README.md"
    adr_readme.write_text(
        adr_readme.read_text(encoding="utf-8") + "- [0099](0099-nonexistent-adr.md)\n",
        encoding="utf-8",
    )

    issues = docs_sync.check_docs_sync(tmp_path)
    assert any(
        issue.check == "adr_broken_link" and issue.path == "docs/adr/0099-nonexistent-adr.md"
        for issue in issues
    )


def test_docs_sync_detects_undocumented_workspace_member(tmp_path: Path) -> None:
    _make_clean_docs_repo(tmp_path)
    (tmp_path / "docs" / "ARCHITECTURE.md").write_text(
        "# Architecture\n\n"
        "- `packages/manusift-primitives`\n"
        "- `packages/manusift-core`\n"
        "- `apps/mcp-server`\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(DOCS_SCRIPT), "--root", str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert any(
        item["check"] == "workspace_undocumented" and "packages/manusift-runtime" in item["message"]
        for item in payload["issues"]
    )
