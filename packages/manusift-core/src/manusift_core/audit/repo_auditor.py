"""Static paper-reproduction repository auditor (Tier-0 ROI M04, 100% pure stdlib).

Inspects a research code repository without executing untrusted code:
- Extracts Python AST imports & R ``library()``/``require()`` calls and diffs
  them against declared manifests (``pyproject.toml``, ``requirements*.txt``,
  ``environment.yml``, ``DESCRIPTION``, ``renv.lock``) -> ``undeclared_imports[]``.
- Detects portability hazards with exact ``file:line`` coordinates: hardcoded
  local paths (``/Users/...``, ``/home/...``, ``C:\\Users\\...``), ``setwd()``,
  hardcoded ``cuda:N`` (``N >= 1``), and unseeded RNG patterns.
- Audits Jupyter ``.ipynb`` notebooks: out-of-order ``execution_count``,
  unexecuted code cells, and static undefined-variable (``NameError``) hints
  across top-to-bottom cell order.
- Extracts ``argparse`` CLI flags & config keys (``.json``, ``.toml``, safe
  pure-stdlib ``.yaml``/``.yml``) and diffs them against ``paper_params`` ->
  emits Fail-Closed ``CONFLICTING_HYPERPARAM_SPEC`` escalations when conflicts
  are found (``never_guessed = True``).
"""

from __future__ import annotations

import ast
import builtins
import json
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import ReproducibilityTier, TruncationEvent, evaluate_coverage
from manusift_primitives.escalation import (
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
)
from manusift_primitives.path_utils import existing_dir_path, existing_file_path
from manusift_primitives.schemas import RepoAuditReport

MAX_REPO_FILES = 5_000
MAX_SOURCE_BYTES = 1_000_000

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".tox",
        "dist",
        "build",
        ".eggs",
    }
)

_PY_STDLIB: frozenset[str] = (
    frozenset(sys.stdlib_module_names) | frozenset(sys.builtin_module_names) | {"__future__"}
)
_PY_BUILTINS: frozenset[str] = frozenset(dir(builtins)) | {
    "__file__",
    "__name__",
    "__doc__",
    "__package__",
    "display",
    "get_ipython",
    "In",
    "Out",
}

# Canonical import root -> PyPI/conda distribution name aliases (lowercase, hyphens normalized to _)
_IMPORT_TO_DIST_ALIASES: dict[str, frozenset[str]] = {
    "cv2": frozenset(
        {"opencv_python", "opencv_python_headless", "opencv_contrib_python", "opencv"}
    ),
    "pil": frozenset({"pillow", "pil"}),
    "sklearn": frozenset({"scikit_learn", "sklearn"}),
    "skimage": frozenset({"scikit_image", "skimage"}),
    "yaml": frozenset({"pyyaml", "yaml"}),
    "bs4": frozenset({"beautifulsoup4", "bs4"}),
    "bio": frozenset({"biopython", "bio"}),
    "dotenv": frozenset({"python_dotenv", "dotenv"}),
    "dateutil": frozenset({"python_dateutil", "dateutil"}),
    "fitz": frozenset({"pymupdf", "fitz"}),
    "pymupdf": frozenset({"pymupdf"}),
    "attr": frozenset({"attrs", "attr"}),
    "jwt": frozenset({"pyjwt", "jwt"}),
    "crypto": frozenset({"pycryptodome", "pycryptodomex"}),
    "git": frozenset({"gitpython"}),
    "google": frozenset({"protobuf", "google_api_python_client", "google_cloud_storage"}),
    "pkg_resources": frozenset({"setuptools"}),
    "wx": frozenset({"wxpython"}),
    "serial": frozenset({"pyserial"}),
    "usb": frozenset({"pyusb"}),
    "magic": frozenset({"python_magic"}),
    "docx": frozenset({"python_docx"}),
    "pptx": frozenset({"python_pptx"}),
}

_R_BASE_PACKAGES: frozenset[str] = frozenset(
    {
        "base",
        "compiler",
        "datasets",
        "graphics",
        "grDevices",
        "grid",
        "methods",
        "parallel",
        "splines",
        "stats",
        "stats4",
        "tcltk",
        "tools",
        "translations",
        "utils",
    }
)

_HARDCODED_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])/(?:Users|home|scratch|mnt|Volumes)/[^\s\"'`,;)]+)"
    r"|(?:[A-Za-z]:(?:\\|/)Users(?:\\|/)[^\s\"'`,;)]+)"
)
_R_LIB_RE = re.compile(r"\b(?:library|require)\s*\(\s*['\"]?([A-Za-z][A-Za-z0-9._]*)['\"]?")
_R_SETWD_RE = re.compile(r"\bsetwd\s*\(([^)]*)\)")
_R_SEED_RE = re.compile(r"\bset\.seed\s*\(")
_CUDA_INDEX_RE = re.compile(r"cuda\s*:\s*([1-9]\d*)", re.IGNORECASE)
_CUDA_GPU_HINT_RE = re.compile(
    r"\b(?:torch\.cuda|cuda:\d+|nccl|cupy|triton|deepspeed|nvidia|jax\.devices|cudnn)\b",
    re.IGNORECASE,
)
_LOCKFILE_NAMES: frozenset[str] = frozenset(
    {
        "uv.lock",
        "poetry.lock",
        "pipfile.lock",
        "pdm.lock",
        "conda-lock.yml",
        "renv.lock",
        "manifest.toml",
        "flake.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
    }
)
_CONTAINER_NAMES: frozenset[str] = frozenset(
    {
        "dockerfile",
        "containerfile",
        "singularity",
        "apptainer.def",
        "docker-compose.yml",
        "docker-compose.yaml",
    }
)
_MANIFEST_NAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "environment.yml",
        "environment.yaml",
        "description",
        "renv.lock",
        "setup.py",
        "setup.cfg",
        "project.toml",
        "manifest.toml",
        "lean-toolchain",
        "flake.nix",
    }
)
_REQ_FILE_RE = re.compile(r"^requirements.*\.txt$", re.IGNORECASE)
_ENTRYPOINT_STEMS: frozenset[str] = frozenset(
    {"main", "train", "run", "reproduce", "eval", "evaluate", "experiment", "pipeline", "cli"}
)


def _norm_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name.strip().lower())


def _norm_param_key(key: str) -> str:
    cleaned = key.strip().lstrip("-")
    return re.sub(r"[-.\s]+", "_", cleaned).lower()


def _read_git_head_sha(repo_root: Path) -> str | None:
    head_file = existing_file_path(repo_root / ".git" / "HEAD")
    if head_file is None:
        return None
    try:
        content = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if content.startswith("ref:"):
        ref_rel = content[4:].strip()
        ref_file = existing_file_path(repo_root / ".git" / ref_rel)
        if ref_file is not None:
            try:
                sha = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                return sha[:40] if sha else None
            except OSError:
                return None
        return None
    return content[:40] if re.fullmatch(r"[0-9a-fA-F]{7,40}", content) else None


def _parse_req_line_pkg(line: str) -> str | None:
    s = line.split("#", 1)[0].strip()
    if not s or s.startswith(("-", "--", "git+", "http://", "https://")):
        return None
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", s)
    return _norm_pkg(m.group(1)) if m else None


def _parse_declared_python_deps(repo_root: Path, rel_files: list[str]) -> set[str]:
    declared: set[str] = set()
    for rel in rel_files:
        p = repo_root / rel
        name_low = p.name.lower()
        if name_low == "pyproject.toml":
            try:
                data = tomllib.loads(p.read_text(encoding="utf-8", errors="replace"))
            except (OSError, tomllib.TOMLDecodeError, ValueError):
                continue
            proj = data.get("project") or {}
            for dep in proj.get("dependencies") or ():
                pkg = _parse_req_line_pkg(str(dep))
                if pkg:
                    declared.add(pkg)
            opt = proj.get("optional-dependencies") or {}
            if isinstance(opt, dict):
                for deps in opt.values():
                    for dep in deps or ():
                        pkg = _parse_req_line_pkg(str(dep))
                        if pkg:
                            declared.add(pkg)
            poetry_deps = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
            if isinstance(poetry_deps, dict):
                for k in poetry_deps:
                    if str(k).lower() != "python":
                        declared.add(_norm_pkg(str(k)))
        elif _REQ_FILE_RE.match(p.name):
            try:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    pkg = _parse_req_line_pkg(line)
                    if pkg:
                        declared.add(pkg)
            except OSError:
                continue
        elif name_low in ("environment.yml", "environment.yaml"):
            try:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.match(r"^\s*-\s+([A-Za-z0-9][A-Za-z0-9._-]*)", line)
                    if m:
                        tok = _norm_pkg(m.group(1))
                        if tok not in ("python", "pip"):
                            declared.add(tok)
            except OSError:
                continue
    return declared


def _parse_declared_r_deps(repo_root: Path, rel_files: list[str]) -> set[str]:
    declared: set[str] = set()
    for rel in rel_files:
        p = repo_root / rel
        if p.name.lower() == "renv.lock":
            try:
                data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                pkgs = data.get("Packages") or {}
                if isinstance(pkgs, dict):
                    declared.update(str(k) for k in pkgs)
            except (OSError, ValueError, TypeError):
                continue
        elif p.name == "DESCRIPTION":
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            in_dep_section = False
            for line in text.splitlines():
                if re.match(r"^(?:Imports|Depends|Suggests|LinkingTo)\s*:", line):
                    in_dep_section = True
                    body = line.split(":", 1)[1]
                elif in_dep_section and (line.startswith((" ", "\t"))):
                    body = line
                else:
                    in_dep_section = False
                    continue
                for tok in body.split(","):
                    m = re.match(r"^\s*([A-Za-z][A-Za-z0-9.]*)", tok)
                    if m and m.group(1) != "R":
                        declared.add(m.group(1))
    return declared


def _collect_local_python_modules(rel_files: list[str]) -> set[str]:
    local_mods: set[str] = set()
    for rel in rel_files:
        parts = Path(rel).parts
        if not parts:
            continue
        if parts[0] == "src" and len(parts) >= 2:
            top = parts[1]
            local_mods.add(Path(top).stem if top.endswith(".py") else top)
        top0 = parts[0]
        if top0.endswith(".py"):
            local_mods.add(Path(top0).stem)
        elif len(parts) >= 2 and rel.endswith(".py"):
            local_mods.add(top0)
            local_mods.add(Path(parts[-1]).stem)
    return local_mods


def _is_declared_python_import(root: str, declared: set[str]) -> bool:
    norm = _norm_pkg(root)
    if norm in declared:
        return True
    aliases = _IMPORT_TO_DIST_ALIASES.get(norm)
    return bool(aliases and (aliases & declared))


def _literal_value(node: ast.AST | None) -> Any:
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except Exception:  # noqa: BLE001
        return None


def _analyze_python_ast(
    source: str,
    rel_path: str,
) -> dict[str, Any]:
    imports: set[str] = set()
    hardcoded_paths: list[dict[str, Any]] = []
    cuda_hazards: list[dict[str, Any]] = []
    cli_flags: list[dict[str, Any]] = []
    seed_controls: list[str] = []
    uses_rng = False
    has_main_guard = False
    gpu_hint = bool(_CUDA_GPU_HINT_RE.search(source))

    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return {
            "parse_error": f"{rel_path}:{exc.lineno or 1}: {exc.msg}",
            "imports": imports,
            "hardcoded_paths": hardcoded_paths,
            "cuda_hazards": cuda_hazards,
            "cli_flags": cli_flags,
            "seed_controls": seed_controls,
            "uses_rng": uses_rng,
            "has_main_guard": has_main_guard,
            "gpu_hint": gpu_hint,
        }

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imports.add(node.module.split(".")[0])
        elif isinstance(node, ast.If):
            test_src = ast.unparse(node.test) if hasattr(ast, "unparse") else ""
            if "__name__" in test_src and "__main__" in test_src:
                has_main_guard = True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if not val.startswith(("http://", "https://")):
                m_path = _HARDCODED_PATH_RE.search(val)
                if m_path:
                    hardcoded_paths.append(
                        {"file": rel_path, "line": int(node.lineno), "raw": m_path.group(0)}
                    )
            m_cuda = _CUDA_INDEX_RE.search(val)
            if m_cuda:
                gpu_hint = True
                cuda_hazards.append(
                    {"file": rel_path, "line": int(node.lineno), "device": m_cuda.group(0)}
                )
        elif isinstance(node, ast.Call):
            fn = node.func
            dotted = ""
            if isinstance(fn, ast.Attribute):
                attr = fn.attr
                if isinstance(fn.value, ast.Name):
                    dotted = f"{fn.value.id}.{attr}"
                elif isinstance(fn.value, ast.Attribute) and isinstance(fn.value.value, ast.Name):
                    dotted = f"{fn.value.value.id}.{fn.value.attr}.{attr}"
                else:
                    dotted = attr
            elif isinstance(fn, ast.Name):
                dotted = fn.id

            low = dotted.lower()
            if any(
                tok in low
                for tok in (
                    "manual_seed",
                    "seed_everything",
                    "random.seed",
                    "np.random.seed",
                    "numpy.random.seed",
                    "set_seed",
                    "default_rng",
                )
            ):
                if "default_rng" in low:
                    if node.args or any(kw.arg == "seed" for kw in node.keywords):
                        seed_controls.append(f"{rel_path}:{node.lineno}:{dotted}")
                    else:
                        uses_rng = True
                else:
                    seed_controls.append(f"{rel_path}:{node.lineno}:{dotted}")
            elif any(
                tok in low
                for tok in (
                    "random.random",
                    "random.randint",
                    "random.choice",
                    "random.shuffle",
                    "random.uniform",
                    "np.random.",
                    "numpy.random.",
                    "torch.rand",
                    "torch.randn",
                    "torch.randint",
                )
            ):
                uses_rng = True

            if isinstance(fn, ast.Attribute) and fn.attr == "add_argument":
                names = [
                    str(arg.value)
                    for arg in node.args
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                ]
                default_node = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
                dest_node = next((kw.value for kw in node.keywords if kw.arg == "dest"), None)
                type_node = next((kw.value for kw in node.keywords if kw.arg == "type"), None)
                flag_name = (
                    str(_literal_value(dest_node))
                    if dest_node is not None and _literal_value(dest_node)
                    else (max(names, key=len).lstrip("-") if names else "")
                )
                if flag_name:
                    cli_flags.append(
                        {
                            "file": rel_path,
                            "line": int(node.lineno),
                            "flags": names,
                            "name": flag_name,
                            "default": _literal_value(default_node),
                            "has_default": default_node is not None,
                            "type": ast.unparse(type_node) if type_node is not None else None,
                        }
                    )

    return {
        "parse_error": None,
        "imports": imports,
        "hardcoded_paths": hardcoded_paths,
        "cuda_hazards": cuda_hazards,
        "cli_flags": cli_flags,
        "seed_controls": seed_controls,
        "uses_rng": uses_rng,
        "has_main_guard": has_main_guard,
        "gpu_hint": gpu_hint,
    }


def _collect_ast_defs_and_loads(source: str) -> tuple[set[str], set[str], list[str]]:
    """Collect top-level defined names and free loaded names in one notebook code cell."""
    # Strip IPython line/cell magics (!cmd, %magic) cleanly before AST parse
    cleaned_lines = ["" if ln.lstrip().startswith(("%", "!")) else ln for ln in source.splitlines()]
    cleaned = "\n".join(cleaned_lines)
    try:
        tree = ast.parse(cleaned)
    except SyntaxError:
        return set(), set(), []

    imports: list[str] = []
    defined: set[str] = set()
    loaded: set[str] = set()

    def _collect_target(t: ast.AST, bucket: set[str]) -> None:
        if isinstance(t, ast.Name):
            bucket.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for elt in t.elts:
                _collect_target(elt, bucket)
        elif isinstance(t, ast.Starred):
            _collect_target(t.value, bucket)

    def _walk_scope(stmts: list[ast.stmt], local_bound: set[str], is_module: bool) -> None:
        bound = set(local_bound)
        for stmt in stmts:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    imports.append(alias.name.split(".")[0])
                    bound.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(stmt, ast.ImportFrom):
                if stmt.level == 0 and stmt.module:
                    imports.append(stmt.module.split(".")[0])
                for alias in stmt.names:
                    if alias.name != "*":
                        bound.add(alias.asname or alias.name)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound.add(stmt.name)
                fn_bound = set(bound)
                for arg in (
                    list(stmt.args.posonlyargs) + list(stmt.args.args) + list(stmt.args.kwonlyargs)
                ):
                    fn_bound.add(arg.arg)
                if stmt.args.vararg:
                    fn_bound.add(stmt.args.vararg.arg)
                if stmt.args.kwarg:
                    fn_bound.add(stmt.args.kwarg.arg)
                _walk_scope(stmt.body, fn_bound, is_module=False)
            elif isinstance(stmt, ast.ClassDef):
                bound.add(stmt.name)
                for base in stmt.bases:
                    _scan_expr(base, bound)
                _walk_scope(stmt.body, set(bound), is_module=False)
            elif isinstance(stmt, ast.Assign):
                _scan_expr(stmt.value, bound)
                for tgt in stmt.targets:
                    _collect_target(tgt, bound)
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    _scan_expr(stmt.value, bound)
                _collect_target(stmt.target, bound)
            elif isinstance(stmt, ast.AugAssign):
                _scan_expr(stmt.target, bound)
                _scan_expr(stmt.value, bound)
                _collect_target(stmt.target, bound)
            elif isinstance(stmt, ast.For):
                _scan_expr(stmt.iter, bound)
                _collect_target(stmt.target, bound)
                _walk_scope(stmt.body, bound, is_module=is_module)
                _walk_scope(stmt.orelse, bound, is_module=is_module)
            elif isinstance(stmt, ast.With):
                for item in stmt.items:
                    _scan_expr(item.context_expr, bound)
                    if item.optional_vars is not None:
                        _collect_target(item.optional_vars, bound)
                _walk_scope(stmt.body, bound, is_module=is_module)
            elif isinstance(stmt, ast.Try):
                _walk_scope(stmt.body, bound, is_module=is_module)
                for handler in stmt.handlers:
                    h_bound = set(bound)
                    if handler.name:
                        h_bound.add(handler.name)
                    _walk_scope(handler.body, h_bound, is_module=is_module)
                _walk_scope(stmt.orelse, bound, is_module=is_module)
                _walk_scope(stmt.finalbody, bound, is_module=is_module)
            elif isinstance(stmt, ast.If):
                _scan_expr(stmt.test, bound)
                _walk_scope(stmt.body, bound, is_module=is_module)
                _walk_scope(stmt.orelse, bound, is_module=is_module)
            else:
                _scan_expr(stmt, bound)
        if is_module:
            defined.update(bound)

    def _scan_expr(node: ast.AST, bound: set[str]) -> None:
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            comp_bound = set(bound)
            for gen in node.generators:
                _scan_expr(gen.iter, comp_bound)
                _collect_target(gen.target, comp_bound)
                for cond in gen.ifs:
                    _scan_expr(cond, comp_bound)
            if isinstance(node, ast.DictComp):
                _scan_expr(node.key, comp_bound)
                _scan_expr(node.value, comp_bound)
            else:
                _scan_expr(node.elt, comp_bound)
            return
        if isinstance(node, ast.Lambda):
            l_bound = set(bound)
            for arg in (
                list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
            ):
                l_bound.add(arg.arg)
            if node.args.vararg:
                l_bound.add(node.args.vararg.arg)
            if node.args.kwarg:
                l_bound.add(node.args.kwarg.arg)
            _scan_expr(node.body, l_bound)
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in bound and node.id not in _PY_BUILTINS:
                loaded.add(node.id)
            return
        for child in ast.iter_child_nodes(node):
            _scan_expr(child, bound)

    _walk_scope(tree.body, set(), is_module=True)
    return defined, loaded, imports


def _audit_notebook(
    path: Path, rel_path: str
) -> tuple[dict[str, Any], set[str], list[dict[str, Any]]]:
    try:
        nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return {"file": rel_path, "parse_error": True}, set(), []

    cells = nb.get("cells") or []
    code_cells: list[tuple[int, int | None, str]] = []
    for idx, cell in enumerate(cells):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        raw_src = cell.get("source") or ""
        src = "".join(raw_src) if isinstance(raw_src, list) else str(raw_src)
        if not src.strip():
            continue
        ec = cell.get("execution_count")
        code_cells.append((idx, int(ec) if isinstance(ec, int) else None, src))

    out_of_order_cells: list[dict[str, Any]] = []
    unexecuted_cells: list[int] = []
    last_ec: int | None = None
    for idx, ec, _src in code_cells:
        if ec is None:
            unexecuted_cells.append(idx)
        else:
            if last_ec is not None and ec <= last_ec:
                out_of_order_cells.append(
                    {"cell_index": idx, "execution_count": ec, "prev_execution_count": last_ec}
                )
            last_ec = ec

    cell_defs: list[tuple[int, set[str], set[str]]] = []
    nb_imports: set[str] = set()
    nb_hardcoded: list[dict[str, Any]] = []
    for idx, _ec, src in code_cells:
        defs, loads, imps = _collect_ast_defs_and_loads(src)
        cell_defs.append((idx, defs, loads))
        nb_imports.update(imps)
        for line_i, line in enumerate(src.splitlines(), start=1):
            m = _HARDCODED_PATH_RE.search(line)
            if m and "http://" not in line and "https://" not in line:
                nb_hardcoded.append(
                    {"file": f"{rel_path}#cell{idx}", "line": line_i, "raw": m.group(0)}
                )

    all_later_defs: dict[str, list[int]] = {}
    for idx, defs, _loads in cell_defs:
        for name in defs:
            all_later_defs.setdefault(name, []).append(idx)

    seen_defs: set[str] = set()
    undefined_hints: list[dict[str, Any]] = []
    for idx, defs, loads in cell_defs:
        for name in sorted(loads):
            if name not in seen_defs:
                later = [ci for ci in all_later_defs.get(name, ()) if ci > idx]
                undefined_hints.append(
                    {
                        "cell_index": idx,
                        "name": name,
                        "defined_in_later_cells": later,
                    }
                )
        seen_defs.update(defs)

    report = {
        "file": rel_path,
        "code_cell_count": len(code_cells),
        "out_of_order_cells": out_of_order_cells,
        "unexecuted_cells": unexecuted_cells,
        "undefined_variable_hints": undefined_hints,
        "has_hazards": bool(out_of_order_cells or unexecuted_cells or undefined_hints),
    }
    return report, nb_imports, nb_hardcoded


def _flatten_mapping(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for k, v in data.items():
        full_key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, Mapping):
            flat.update(_flatten_mapping(v, prefix=full_key))
        else:
            flat[full_key] = v
    return flat


def _parse_scalar_yaml_value(raw: str) -> Any:
    s = raw.strip()
    if not s or s.lower() in ("null", "none", "~"):
        return None
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    try:
        if "." in s or "e" in s.lower():
            return float(s)
        return int(s)
    except ValueError:
        return s


def _parse_simple_yaml_safe(text: str) -> dict[str, tuple[Any, int]]:
    """Pure-stdlib safe indentation-aware ``key: value`` YAML config parser (zero PyYAML)."""
    out: dict[str, tuple[Any, int]] = {}
    stack: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.split("#", 1)[0].rstrip()
        if not stripped.strip() or stripped.lstrip().startswith("-"):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*:\s*(.*)$", stripped)
        if not m:
            continue
        key, rest = m.group(1), m.group(2).strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        full_key = ".".join([*(k for _, k in stack), key])
        if rest == "":
            stack.append((indent, key))
        else:
            out[full_key] = (_parse_scalar_yaml_value(rest), line_no)
    return out


def _extract_config_keys(repo_root: Path, rel_files: list[str]) -> list[dict[str, Any]]:
    extracted: list[dict[str, Any]] = []
    for rel in rel_files:
        p = repo_root / rel
        ext = p.suffix.lower()
        name_low = p.name.lower()
        if name_low in ("renv.lock", "package-lock.json", "tsconfig.json") or name_low.endswith(
            ".lock"
        ):
            continue
        if ext not in (".json", ".toml", ".yaml", ".yml"):
            continue
        try:
            if p.stat().st_size > 256_000:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if ext == ".json":
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict):
                for k, v in _flatten_mapping(data).items():
                    if not isinstance(v, list) or len(v) <= 8:
                        extracted.append({"file": rel, "line": 1, "key": k, "value": v})
        elif ext == ".toml":
            try:
                data = tomllib.loads(text)
            except (tomllib.TOMLDecodeError, ValueError):
                continue
            if isinstance(data, dict):
                for k, v in _flatten_mapping(data).items():
                    if not isinstance(v, list) or len(v) <= 8:
                        extracted.append({"file": rel, "line": 1, "key": k, "value": v})
        else:
            for k, (v, line_no) in _parse_simple_yaml_safe(text).items():
                extracted.append({"file": rel, "line": line_no, "key": k, "value": v})
    return extracted


def _values_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) is bool(b) if (isinstance(a, bool) and isinstance(b, bool)) else False
    try:
        fa, fb = float(a), float(b)
        return abs(fa - fb) <= max(1e-9, 1e-6 * max(abs(fa), abs(fb)))
    except (TypeError, ValueError):
        return str(a).strip().lower() == str(b).strip().lower()


def _diff_paper_params(
    paper_params: Mapping[str, Any],
    cli_flags: list[dict[str, Any]],
    config_keys: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[EscalationItem]]:
    code_entries: list[tuple[str, str, Any, str, int, str]] = []
    for fl in cli_flags:
        if fl.get("has_default"):
            nm = str(fl["name"])
            code_entries.append(
                (
                    _norm_param_key(nm),
                    nm,
                    fl["default"],
                    str(fl["file"]),
                    int(fl["line"]),
                    "cli_default",
                )
            )
    for cfg in config_keys:
        nm = str(cfg["key"])
        code_entries.append(
            (_norm_param_key(nm), nm, cfg["value"], str(cfg["file"]), int(cfg["line"]), "config")
        )

    matched: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    unspecified: list[str] = []
    escalations: list[EscalationItem] = []

    for p_key, p_val in sorted(paper_params.items(), key=lambda kv: str(kv[0])):
        norm_p = _norm_param_key(str(p_key))
        leaf_p = norm_p.rsplit("_", 1)[-1] if "." in str(p_key) else norm_p
        hits = [
            e
            for e in code_entries
            if e[0] == norm_p
            or e[0].endswith(f"_{norm_p}")
            or (leaf_p == e[0] and len(leaf_p) >= 2)
        ]
        if not hits:
            unspecified.append(str(p_key))
            continue

        distinct_conflicts = [
            e for e in hits if e[2] is not None and not _values_equal(p_val, e[2])
        ]
        if not distinct_conflicts:
            h0 = hits[0]
            matched.append(
                {
                    "param": str(p_key),
                    "paper_value": p_val,
                    "code_value": h0[2],
                    "source": f"{h0[3]}:{h0[4]}",
                }
            )
            continue

        h0 = distinct_conflicts[0]
        conflicts.append(
            {
                "param": str(p_key),
                "paper_value": p_val,
                "code_value": h0[2],
                "code_key": h0[1],
                "source": f"{h0[3]}:{h0[4]}",
                "source_kind": h0[5],
            }
        )
        candidates = (
            EscalationCandidate(
                candidate_id="paper_spec",
                label=f"Paper specification ({p_key}={p_val})",
                description="Value explicitly reported in paper specification",
                value=p_val,
                source_ref=f"paper_params:{p_key}",
            ),
            EscalationCandidate(
                candidate_id="repo_default",
                label=f"Repo {h0[5]} ({h0[1]}={h0[2]})",
                description=f"Default found at {h0[3]}:{h0[4]}",
                value=h0[2],
                source_ref=f"repo:{h0[3]}:{h0[4]}",
            ),
        )
        evidence = (
            EscalationEvidence(source="paper_params", excerpt=f"{p_key} = {p_val}"),
            EscalationEvidence(
                source=h0[3],
                line=h0[4],
                excerpt=f"{h0[1]} = {h0[2]} ({h0[5]})",
            ),
        )
        escalations.append(
            EscalationItem(
                code=EscalationCode.CONFLICTING_HYPERPARAM_SPEC,
                question=(
                    f"Hyperparameter '{p_key}' conflicts between paper spec ({p_val!r}) "
                    f"and repository {h0[5]} at {h0[3]}:{h0[4]} ({h0[2]!r}). Which value should be used?"
                ),
                blocking=True,
                candidates=candidates,
                evidence=evidence,
                remediation="Pass explicit param_overrides and decision_log_id to run_execute.",
            )
        )

    return (
        {
            "matched_params": matched,
            "conflicting_params": conflicts,
            "unspecified_in_code": unspecified,
        },
        escalations,
    )


def audit_repository(
    repo_path: str | Path,
    paper_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Statically audit a research repository for dependencies, portability, notebooks, and params."""
    root = existing_dir_path(repo_path)
    if root is None:
        raise FileNotFoundError(f"Repository directory does not exist: {repo_path}")
    resolved_root = root.resolve()

    rel_files: list[str] = []
    truncated_scan = False
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            full = Path(dirpath) / fname
            rel_files.append(full.relative_to(resolved_root).as_posix())
            if len(rel_files) >= MAX_REPO_FILES:
                truncated_scan = True
                break
        if truncated_scan:
            break

    rel_files.sort()
    commit_sha = _read_git_head_sha(resolved_root)

    languages_set: set[str] = set()
    entrypoints: list[str] = []
    dependency_files: list[str] = []
    has_lockfile = False
    has_container_spec = False

    py_imports: set[str] = set()
    r_imports: set[str] = set()
    hardcoded_path_details: list[dict[str, Any]] = []
    portability_hazards: list[dict[str, Any]] = []
    notebook_audit: list[dict[str, Any]] = []
    cli_flags: list[dict[str, Any]] = []
    seed_controls: list[str] = []
    uses_rng = False
    gpu_required = False
    risk_flags: set[str] = set()

    ext_to_lang = {
        ".py": "python",
        ".ipynb": "jupyter",
        ".r": "r",
        ".jl": "julia",
        ".lean": "lean",
        ".sh": "shell",
        ".do": "stata",
    }

    for rel in rel_files:
        p = resolved_root / rel
        name_low = p.name.lower()
        ext = p.suffix.lower()
        if ext in ext_to_lang:
            languages_set.add(ext_to_lang[ext])
        if name_low in _LOCKFILE_NAMES:
            has_lockfile = True
        if name_low in _CONTAINER_NAMES or ext == ".dockerfile":
            has_container_spec = True
        if name_low in _MANIFEST_NAMES or _REQ_FILE_RE.match(p.name):
            dependency_files.append(rel)

        try:
            if p.stat().st_size > MAX_SOURCE_BYTES:
                continue
        except OSError:
            continue

        if ext == ".py":
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            info = _analyze_python_ast(src, rel)
            py_imports.update(info["imports"])
            hardcoded_path_details.extend(info["hardcoded_paths"])
            for hp in info["hardcoded_paths"]:
                portability_hazards.append({"kind": "hardcoded_path", **hp})
            for ch in info["cuda_hazards"]:
                portability_hazards.append({"kind": "hardcoded_cuda_device", **ch})
                risk_flags.add("hardcoded_cuda_device")
            cli_flags.extend(info["cli_flags"])
            seed_controls.extend(info["seed_controls"])
            if info["uses_rng"]:
                uses_rng = True
            if info["gpu_hint"]:
                gpu_required = True
            if info["has_main_guard"] or info["cli_flags"] or p.stem.lower() in _ENTRYPOINT_STEMS:
                entrypoints.append(rel)
        elif ext == ".ipynb":
            nb_report, nb_imps, nb_hp = _audit_notebook(p, rel)
            notebook_audit.append(nb_report)
            py_imports.update(nb_imps)
            hardcoded_path_details.extend(nb_hp)
            for hp in nb_hp:
                portability_hazards.append({"kind": "hardcoded_path", **hp})
            if nb_report.get("has_hazards"):
                risk_flags.add("notebook_state_hazard")
            entrypoints.append(rel)
        elif ext == ".r":
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line_no, line in enumerate(src.splitlines(), start=1):
                for m_lib in _R_LIB_RE.finditer(line):
                    r_imports.add(m_lib.group(1))
                m_wd = _R_SETWD_RE.search(line)
                if m_wd:
                    raw_wd = m_wd.group(1).strip().strip("\"'")
                    hardcoded_path_details.append(
                        {"file": rel, "line": line_no, "raw": raw_wd or "setwd()"}
                    )
                    portability_hazards.append(
                        {
                            "kind": "r_setwd",
                            "file": rel,
                            "line": line_no,
                            "raw": raw_wd or "setwd()",
                        }
                    )
                    risk_flags.add("hardcoded_setwd")
                m_hp = _HARDCODED_PATH_RE.search(line)
                if m_hp and "http://" not in line and "https://" not in line:
                    hardcoded_path_details.append(
                        {"file": rel, "line": line_no, "raw": m_hp.group(0)}
                    )
                    portability_hazards.append(
                        {
                            "kind": "hardcoded_path",
                            "file": rel,
                            "line": line_no,
                            "raw": m_hp.group(0),
                        }
                    )
                if _R_SEED_RE.search(line):
                    seed_controls.append(f"{rel}:{line_no}:set.seed")
            if p.stem.lower() in _ENTRYPOINT_STEMS:
                entrypoints.append(rel)
        elif ext == ".sh":
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line_no, line in enumerate(src.splitlines(), start=1):
                m_hp = _HARDCODED_PATH_RE.search(line)
                if m_hp and "http://" not in line and "https://" not in line:
                    hardcoded_path_details.append(
                        {"file": rel, "line": line_no, "raw": m_hp.group(0)}
                    )
                    portability_hazards.append(
                        {
                            "kind": "hardcoded_path",
                            "file": rel,
                            "line": line_no,
                            "raw": m_hp.group(0),
                        }
                    )
                m_cuda = _CUDA_INDEX_RE.search(line)
                if m_cuda:
                    gpu_required = True
                    portability_hazards.append(
                        {
                            "kind": "hardcoded_cuda_device",
                            "file": rel,
                            "line": line_no,
                            "device": m_cuda.group(0),
                        }
                    )
            if p.stem.lower() in _ENTRYPOINT_STEMS:
                entrypoints.append(rel)

    declared_py = _parse_declared_python_deps(resolved_root, rel_files)
    declared_r = _parse_declared_r_deps(resolved_root, rel_files)
    local_py = _collect_local_python_modules(rel_files)

    undeclared_py = sorted(
        imp
        for imp in py_imports
        if imp not in _PY_STDLIB
        and imp not in local_py
        and not _is_declared_python_import(imp, declared_py)
    )
    undeclared_r = sorted(
        pkg for pkg in r_imports if pkg not in _R_BASE_PACKAGES and pkg not in declared_r
    )
    undeclared_imports = sorted(set(undeclared_py) | set(undeclared_r))

    if undeclared_imports:
        risk_flags.add("undeclared_imports")
    if hardcoded_path_details:
        risk_flags.add("hardcoded_paths")
    if uses_rng and not seed_controls:
        risk_flags.add("unseeded_rng")
        portability_hazards.append(
            {
                "kind": "unseeded_rng",
                "file": "",
                "line": 0,
                "detail": "RNG calls detected without any explicit seed control in repository",
            }
        )
    if not dependency_files:
        risk_flags.add("missing_dependency_manifest")
    if not has_lockfile:
        risk_flags.add("no_lockfile")

    config_keys = _extract_config_keys(resolved_root, rel_files)
    spec_diff: dict[str, Any] = {
        "matched_params": [],
        "conflicting_params": [],
        "unspecified_in_code": [],
    }
    escalations: list[EscalationItem] = []
    if paper_params:
        spec_diff, escalations = _diff_paper_params(paper_params, cli_flags, config_keys)
        if escalations:
            risk_flags.add("conflicting_hyperparam_spec")

    trunc_events = (
        (
            TruncationEvent(
                source_kind="repo_audit",
                scope=str(resolved_root),
                reason="repo_scan_capped",
                observed_count=len(rel_files),
                limit=MAX_REPO_FILES,
            ),
        )
        if truncated_scan
        else ()
    )
    coverage = evaluate_coverage(
        checked_modalities=("repo_static_audit",),
        requested_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        truncation_events=trunc_events,
        checks_executed=1,
    )

    hardcoded_strings = tuple(
        f"{item['file']}:{item['line']}:{item['raw']}" for item in hardcoded_path_details
    )
    report = RepoAuditReport(
        repo_path=str(resolved_root),
        commit_sha=commit_sha,
        languages=tuple(sorted(languages_set)),
        entrypoints=tuple(sorted(set(entrypoints))),
        dependency_files=tuple(sorted(set(dependency_files))),
        has_lockfile=has_lockfile,
        has_container_spec=has_container_spec,
        hardcoded_paths=hardcoded_strings,
        missing_data_refs=(),
        random_seed_controls=tuple(sorted(set(seed_controls))),
        gpu_required=gpu_required,
        risk_flags=tuple(sorted(risk_flags)),
    )

    out = report.to_dict()
    out.update(
        {
            "never_guessed": True,
            "files_scanned": len(rel_files),
            "declared_python_deps": sorted(declared_py),
            "declared_r_deps": sorted(declared_r),
            "undeclared_imports": undeclared_imports,
            "undeclared_python_imports": undeclared_py,
            "undeclared_r_imports": undeclared_r,
            "hardcoded_path_details": hardcoded_path_details,
            "portability_hazards": portability_hazards,
            "notebook_audit": notebook_audit,
            "cli_flags": cli_flags,
            "config_keys": config_keys[:200],
            "spec_vs_code_diff": spec_diff,
            "escalations": [esc.to_dict() for esc in escalations],
            "coverage": coverage.to_dict(),
        }
    )
    return out


__all__ = ["audit_repository"]
