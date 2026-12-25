"""Pure-stdlib AST architecture guardrail linter (MS001-MS010) for ManuSift v0.4.

Enforces layer isolation, path safety, deterministic traversal, UTF-8 / PyMuPDF
hygiene, MCP stdio framing safety, zero hidden LLM imports, unsafe
deserialization bans, single-source primitive definitions, and module hygiene.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MAX_LINES = 1500

PATH_UTILS_REL_POSIX = "packages/manusift-primitives/src/manusift_primitives/path_utils.py"
WORKER_ENTRY_REL_POSIX = "packages/manusift-runtime/src/manusift_runtime/worker_entry.py"
CORE_INIT_REL_POSIX = "packages/manusift-core/src/manusift_core/__init__.py"

STDLIB_MODULES: frozenset[str] = (
    frozenset(sys.stdlib_module_names) | frozenset(sys.builtin_module_names) | {"__future__"}
)

WORKSPACE_PACKAGES: frozenset[str] = frozenset(
    {
        "manusift_primitives",
        "manusift_core",
        "manusift_runtime",
        "manusift_sandbox",
        "manusift_mcp",
    }
)

HEAVY_CORE_INIT_MODULES: frozenset[str] = frozenset(
    {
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
    }
)

HEAVY_FORBIDDEN_MODULES: frozenset[str] = HEAVY_CORE_INIT_MODULES | frozenset(
    {
        "fastapi",
        "uvicorn",
    }
)

CORE_FORBIDDEN_FRAMEWORKS: frozenset[str] = frozenset({"mcp", "fastapi", "uvicorn"})

UNSAFE_DESER_MODULES: frozenset[str] = frozenset(
    {
        "pickle",
        "cPickle",
        "_pickle",
        "shelve",
        "marshal",
    }
)

LLM_FORBIDDEN_ROOTS: frozenset[str] = frozenset(
    {
        "openai",
        "anthropic",
        "litellm",
        "langchain",
        "langchain_core",
        "langchain_community",
        "langchain_openai",
        "langchain_anthropic",
        "ollama",
    }
)

LLM_FORBIDDEN_QUALIFIED: frozenset[str] = frozenset(
    {
        "google.genai",
        "google.generativeai",
    }
)

PATH_CTORS: frozenset[str] = frozenset(
    {
        "Path",
        "PurePath",
        "PosixPath",
        "WindowsPath",
        "PurePosixPath",
        "PureWindowsPath",
    }
)

OS_PATH_MODULES: frozenset[str] = frozenset({"os.path", "posixpath", "ntpath"})
BANNED_OS_PATH_FUNCS: frozenset[str] = frozenset({"exists", "isfile", "isdir"})

SINGLE_SOURCE_SYMBOLS: frozenset[str] = frozenset(
    {
        "existing_file_path",
        "existing_dir_path",
        "_reg_gamma_q",
        "_reg_inc_beta",
        "resolve_a1_to_table_coord",
    }
)

NON_TEXT_OPEN_MODULES: frozenset[str] = frozenset(
    {
        "PIL",
        "pymupdf",
        "fitz",
        "pikepdf",
        "tarfile",
        "zipfile",
        "gzip",
        "bz2",
        "lzma",
        "webbrowser",
        "shelve",
        "dbm",
        "wave",
        "aifc",
        "sunau",
        "codecs",
        "urllib",
        "pdfplumber",
        "imageio",
        "cv2",
        "sqlite3",
        "openpyxl",
        "httpx",
        "aiohttp",
    }
)

NON_TEXT_OPEN_RECEIVERS: frozenset[str] = NON_TEXT_OPEN_MODULES | frozenset(
    {
        "Image",
        "ZipFile",
        "TarFile",
        "opener",
    }
)

ARCHIVE_CTOR_NAMES: frozenset[str] = frozenset({"ZipFile", "TarFile"})

ALLOW_EXISTS_RE = re.compile(r"#\s*manusift:\s*allow-exists(?:\s*:\s*\S.*|\s*\(\s*[^)\s][^)]*\))")
ALLOW_STDOUT_RE = re.compile(r"#\s*manusift:\s*allow-stdout\b")


@dataclass(frozen=True, order=True)
class Violation:
    """Single deterministic architecture lint violation."""

    file: str
    line: int
    rule: str
    message: str

    def format_line(self) -> str:
        return f"{self.file}:{self.line} [{self.rule}] {self.message}"

    def to_dict(self) -> dict[str, object]:
        return {
            "file": self.file,
            "line": self.line,
            "rule": self.rule,
            "message": self.message,
        }


@dataclass
class _ModuleSymbols:
    pathlib_aliases: set[str] = field(default_factory=set)
    path_ctor_names: set[str] = field(default_factory=lambda: set(PATH_CTORS))
    fspath_names: set[str] = field(default_factory=lambda: {"fspath"})
    os_aliases: set[str] = field(default_factory=set)
    os_path_aliases: set[str] = field(default_factory=set)
    banned_os_path_funcs: dict[str, str] = field(default_factory=dict)
    listdir_names: set[str] = field(default_factory=set)
    yaml_aliases: set[str] = field(default_factory=set)
    yaml_load_names: dict[str, str] = field(default_factory=dict)
    yaml_unsafe_names: dict[str, str] = field(default_factory=dict)
    yaml_safe_loader_names: set[str] = field(default_factory=lambda: {"SafeLoader", "CSafeLoader"})
    sys_aliases: set[str] = field(default_factory=set)
    stdout_names: set[str] = field(default_factory=set)
    builtins_aliases: set[str] = field(default_factory=set)
    print_names: set[str] = field(default_factory=lambda: {"print"})
    io_aliases: set[str] = field(default_factory=set)
    io_open_names: set[str] = field(default_factory=lambda: {"open"})
    importlib_aliases: set[str] = field(default_factory=set)
    import_module_names: set[str] = field(default_factory=set)
    importlib_util_aliases: set[str] = field(default_factory=set)
    find_spec_names: set[str] = field(default_factory=lambda: {"find_spec"})
    typing_aliases: set[str] = field(default_factory=set)
    type_checking_names: set[str] = field(default_factory=lambda: {"TYPE_CHECKING"})
    non_text_open_names: set[str] = field(default_factory=lambda: set(NON_TEXT_OPEN_RECEIVERS))


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def discover_python_files(root: Path) -> list[Path]:
    """Deterministically discover all .py files under packages/*/src and apps/*/src."""
    discovered: list[Path] = []
    seen: set[Path] = set()
    for top_dir_name in ("packages", "apps"):
        top_dir = root / top_dir_name
        if not top_dir.is_dir():
            continue
        for child in sorted(top_dir.iterdir()):
            src_dir = child / "src"
            if not src_dir.is_dir():
                continue
            for py_file in sorted(src_dir.rglob("*.py")):
                if not py_file.is_file() or "__pycache__" in py_file.parts:
                    continue
                if py_file not in seen:
                    seen.add(py_file)
                    discovered.append(py_file)
    discovered.sort(key=lambda p: p.relative_to(root).as_posix())
    return discovered


def _layer_package_for_rel(rel_posix: str) -> str | None:
    if rel_posix.startswith("packages/manusift-primitives/src/"):
        return "manusift_primitives"
    if rel_posix.startswith("packages/manusift-core/src/"):
        return "manusift_core"
    if rel_posix.startswith("packages/manusift-runtime/src/"):
        return "manusift_runtime"
    if rel_posix.startswith("packages/manusift-sandbox/src/"):
        return "manusift_sandbox"
    if rel_posix.startswith("apps/mcp-server/src/"):
        return "manusift_mcp"
    return None


def _extract_comments_by_line(source: str) -> dict[int, list[str]]:
    comments: dict[int, list[str]] = {}
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                comments.setdefault(tok.start[0], []).append(tok.string)
    except tokenize.TokenError:
        pass
    return comments


def _build_parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


def _is_archive_ctor_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Name) and fn.id in ARCHIVE_CTOR_NAMES:
        return True
    if isinstance(fn, ast.Attribute):
        if fn.attr in ARCHIVE_CTOR_NAMES:
            return True
        if fn.attr == "open" and isinstance(fn.value, ast.Name) and fn.value.id == "tarfile":
            return True
    return False


def _annotation_mentions_archive(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    text = ast.unparse(ann)
    return "ZipFile" in text or "TarFile" in text


def _collect_symbols(tree: ast.AST) -> _ModuleSymbols:
    sym = _ModuleSymbols()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                asname = alias.asname
                root = name.split(".")[0]
                bound = asname or root

                if root in NON_TEXT_OPEN_MODULES:
                    sym.non_text_open_names.add(bound)

                if name == "pathlib":
                    sym.pathlib_aliases.add(bound)
                elif name == "os":
                    sym.os_aliases.add(bound)
                elif name == "os.path":
                    if asname:
                        sym.os_path_aliases.add(asname)
                    else:
                        sym.os_aliases.add("os")
                elif name in ("posixpath", "ntpath"):
                    sym.os_path_aliases.add(bound)
                elif name == "yaml":
                    sym.yaml_aliases.add(bound)
                elif name == "sys":
                    sym.sys_aliases.add(bound)
                elif name == "builtins":
                    sym.builtins_aliases.add(bound)
                elif name == "io":
                    sym.io_aliases.add(bound)
                elif name == "importlib":
                    sym.importlib_aliases.add(bound)
                elif name == "importlib.util":
                    if asname:
                        sym.importlib_util_aliases.add(asname)
                    else:
                        sym.importlib_aliases.add("importlib")
                elif name in ("typing", "typing_extensions"):
                    sym.typing_aliases.add(bound)

        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mod = node.module
            root = mod.split(".")[0]
            for alias in node.names:
                orig = alias.name
                bound = alias.asname or orig

                if root in NON_TEXT_OPEN_MODULES and orig != "*":
                    sym.non_text_open_names.add(bound)

                if mod == "pathlib":
                    if orig in PATH_CTORS:
                        sym.path_ctor_names.add(bound)
                elif mod == "os":
                    if orig == "path":
                        sym.os_path_aliases.add(bound)
                    elif orig == "listdir":
                        sym.listdir_names.add(bound)
                    elif orig == "fspath":
                        sym.fspath_names.add(bound)
                    elif orig == "*":
                        sym.os_path_aliases.add("path")
                        sym.listdir_names.add("listdir")
                        sym.fspath_names.add("fspath")
                elif mod in OS_PATH_MODULES:
                    if orig in BANNED_OS_PATH_FUNCS:
                        sym.banned_os_path_funcs[bound] = orig
                    elif orig == "*":
                        for fn_name in BANNED_OS_PATH_FUNCS:
                            sym.banned_os_path_funcs[fn_name] = fn_name
                elif mod == "yaml":
                    if orig in ("load", "load_all"):
                        sym.yaml_load_names[bound] = orig
                    elif orig in ("unsafe_load", "unsafe_load_all", "full_load", "full_load_all"):
                        sym.yaml_unsafe_names[bound] = orig
                    elif orig in ("SafeLoader", "CSafeLoader"):
                        sym.yaml_safe_loader_names.add(bound)
                elif mod in ("yaml.loader", "yaml.cyaml"):
                    if orig in ("SafeLoader", "CSafeLoader"):
                        sym.yaml_safe_loader_names.add(bound)
                elif mod == "sys":
                    if orig in ("stdout", "__stdout__"):
                        sym.stdout_names.add(bound)
                elif mod == "builtins":
                    if orig == "print":
                        sym.print_names.add(bound)
                    elif orig == "open":
                        sym.io_open_names.add(bound)
                elif mod == "io":
                    if orig == "open":
                        sym.io_open_names.add(bound)
                elif mod == "importlib":
                    if orig == "import_module":
                        sym.import_module_names.add(bound)
                    elif orig == "util":
                        sym.importlib_util_aliases.add(bound)
                elif mod == "importlib.util":
                    if orig == "find_spec":
                        sym.find_spec_names.add(bound)
                elif mod in ("typing", "typing_extensions") and orig == "TYPE_CHECKING":
                    sym.type_checking_names.add(bound)

        # Track ZipFile/TarFile instances so MS008 does not false-positive on zf.open(...)
        elif isinstance(node, ast.With):
            for item in node.items:
                if _is_archive_ctor_call(item.context_expr) and isinstance(
                    item.optional_vars, ast.Name
                ):
                    sym.non_text_open_names.add(item.optional_vars.id)
        elif isinstance(node, ast.Assign):
            if _is_archive_ctor_call(node.value):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        sym.non_text_open_names.add(tgt.id)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and (
                _annotation_mentions_archive(node.annotation)
                or (node.value is not None and _is_archive_ctor_call(node.value))
            ):
                sym.non_text_open_names.add(node.target.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_args = (
                list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
            )
            for arg in all_args:
                if _annotation_mentions_archive(arg.annotation):
                    sym.non_text_open_names.add(arg.arg)

    return sym


def _is_type_checking_test(test: ast.AST, sym: _ModuleSymbols) -> bool:
    return (isinstance(test, ast.Name) and test.id in sym.type_checking_names) or (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
        and test.value.id in sym.typing_aliases
    )


def _is_top_level_eager(
    node: ast.AST,
    parent_map: dict[ast.AST, ast.AST],
    sym: _ModuleSymbols,
) -> bool:
    """Return True if `node` executes eagerly at module import time."""
    cur: ast.AST = node
    while cur in parent_map:
        parent = parent_map[cur]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return False
        if (
            isinstance(parent, ast.If)
            and _is_type_checking_test(parent.test, sym)
            and cur in parent.body
        ):
            return False
        cur = parent
    return True


def _extract_string_arg(call: ast.Call, pos: int, kw_name: str) -> str | None:
    if len(call.args) > pos:
        arg = call.args[pos]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    for kw in call.keywords:
        if (
            kw.arg == kw_name
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return None


def _is_import_module_call(call: ast.Call, sym: _ModuleSymbols) -> bool:
    fn = call.func
    if isinstance(fn, ast.Name):
        return fn.id in sym.import_module_names or fn.id == "__import__"
    if (
        isinstance(fn, ast.Attribute)
        and fn.attr == "import_module"
        and isinstance(fn.value, ast.Name)
        and fn.value.id in sym.importlib_aliases
    ):
        return True
    return (
        isinstance(fn, ast.Attribute)
        and fn.attr == "__import__"
        and isinstance(fn.value, ast.Name)
        and fn.value.id in sym.builtins_aliases
    )


def _is_find_spec_call(call: ast.Call, sym: _ModuleSymbols) -> bool:
    fn = call.func
    if isinstance(fn, ast.Name) and fn.id in sym.find_spec_names:
        return True
    if isinstance(fn, ast.Attribute) and fn.attr == "find_spec":
        dotted = _dotted_name(fn.value)
        if dotted in sym.importlib_util_aliases:
            return True
        if (
            isinstance(fn.value, ast.Attribute)
            and fn.value.attr == "util"
            and isinstance(fn.value.value, ast.Name)
            and fn.value.value.id in sym.importlib_aliases
        ):
            return True
    return False


def _iter_imported_targets(
    tree: ast.AST,
    sym: _ModuleSymbols,
) -> list[tuple[int, str, ast.AST, bool]]:
    """Return `(lineno, module_name, node, is_relative)` for static and dynamic imports."""
    results: list[tuple[int, str, ast.AST, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((node.lineno, alias.name, node, False))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                results.append((node.lineno, node.module or "", node, True))
                continue
            if node.module:
                results.append((node.lineno, node.module, node, False))
                for alias in node.names:
                    if alias.name != "*":
                        results.append((node.lineno, f"{node.module}.{alias.name}", node, False))
        elif isinstance(node, ast.Call) and _is_import_module_call(node, sym):
            mod_name = _extract_string_arg(node, 0, "name")
            pkg_name = _extract_string_arg(node, 1, "package")
            if mod_name is not None:
                if mod_name.startswith("."):
                    if pkg_name:
                        results.append((node.lineno, pkg_name, node, False))
                    else:
                        results.append((node.lineno, mod_name, node, True))
                else:
                    results.append((node.lineno, mod_name, node, False))
    return results


def _line_has_comment_match(
    comments_by_line: dict[int, list[str]],
    node: ast.AST,
    pattern: re.Pattern[str],
) -> bool:
    start = getattr(node, "lineno", 0)
    end = getattr(node, "end_lineno", start) or start
    for lineno in range(start, end + 1):
        for comment in comments_by_line.get(lineno, ()):
            if pattern.search(comment):
                return True
    return False


# ---------------------------------------------------------------------------
# MS001: Path safety
# ---------------------------------------------------------------------------
def _is_forbidden_path_str(val: str) -> bool:
    s = val.strip()
    if s in ("", ".", "..", "./", ".\\", "../", "..\\"):
        return True
    return (
        len(s) >= 2 and s[0].isalpha() and s[1] == ":" and (len(s) == 2 or s[2] not in ("/", "\\"))
    )


def _is_path_ctor_call(call: ast.Call, sym: _ModuleSymbols) -> bool:
    fn = call.func
    if isinstance(fn, ast.Name) and fn.id in sym.path_ctor_names:
        return True
    return (
        isinstance(fn, ast.Attribute)
        and fn.attr in PATH_CTORS
        and isinstance(fn.value, ast.Name)
        and fn.value.id in sym.pathlib_aliases
    )


def _is_path_wrapper_call(call: ast.Call, sym: _ModuleSymbols) -> bool:
    if _is_path_ctor_call(call, sym):
        return True
    fn = call.func
    if isinstance(fn, ast.Name) and (fn.id == "str" or fn.id in sym.fspath_names):
        return True
    return (
        isinstance(fn, ast.Attribute)
        and fn.attr == "fspath"
        and isinstance(fn.value, ast.Name)
        and fn.value.id in sym.os_aliases
    )


def _contains_forbidden_path_expr(node: ast.AST, sym: _ModuleSymbols) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _is_forbidden_path_str(node.value)
    if isinstance(node, ast.JoinedStr):
        if all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.values):
            joined = "".join(
                v.value
                for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            return _is_forbidden_path_str(joined)
        return False
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return any(_contains_forbidden_path_expr(v, sym) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _contains_forbidden_path_expr(node.body, sym) or _contains_forbidden_path_expr(
            node.orelse, sym
        )
    if isinstance(node, ast.NamedExpr):
        return _contains_forbidden_path_expr(node.value, sym)
    if isinstance(node, ast.Call) and _is_path_wrapper_call(node, sym):
        if not node.args and not node.keywords:
            return True
        return any(_contains_forbidden_path_expr(a, sym) for a in node.args)
    return False


def _is_os_path_expr(node: ast.AST, sym: _ModuleSymbols) -> bool:
    if isinstance(node, ast.Name) and node.id in sym.os_path_aliases:
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and isinstance(node.value, ast.Name)
        and node.value.id in sym.os_aliases
    )


def _check_ms001(
    rel_posix: str,
    tree: ast.AST,
    sym: _ModuleSymbols,
    comments_by_line: dict[int, list[str]],
) -> list[Violation]:
    if rel_posix == PATH_UTILS_REL_POSIX:
        return []

    violations: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        # 1A: Unsafe Path(...) constructors (no escape hatch allowed)
        if _is_path_ctor_call(node, sym):
            if not node.args and not node.keywords:
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS001",
                        message=(
                            f"forbidden zero-arg `{ast.unparse(node)}` silently resolves to CWD; "
                            "use explicit non-empty path or existing_file_path()/existing_dir_path()"
                        ),
                    )
                )
            else:
                for arg in node.args:
                    if _contains_forbidden_path_expr(arg, sym):
                        violations.append(
                            Violation(
                                file=rel_posix,
                                line=node.lineno,
                                rule="MS001",
                                message=(
                                    f"forbidden blank/dot/drive-relative path expression in "
                                    f"`{ast.unparse(node)}`"
                                ),
                            )
                        )
                        break

        # 1B: .exists(), os.path.exists/isfile/isdir (with reasoned escape hatch)
        fn = node.func
        banned_exists_desc: str | None = None
        if isinstance(fn, ast.Attribute) and (
            fn.attr == "exists"
            or (fn.attr in ("isfile", "isdir") and _is_os_path_expr(fn.value, sym))
        ):
            banned_exists_desc = f"`{ast.unparse(node)}`"
        elif isinstance(fn, ast.Name) and fn.id in sym.banned_os_path_funcs:
            banned_exists_desc = (
                f"`{ast.unparse(node)}` (os.path.{sym.banned_os_path_funcs[fn.id]})"
            )

        if banned_exists_desc is not None and not _line_has_comment_match(
            comments_by_line, node, ALLOW_EXISTS_RE
        ):
            violations.append(
                Violation(
                    file=rel_posix,
                    line=node.lineno,
                    rule="MS001",
                    message=(
                        f"forbidden path-existence probe {banned_exists_desc}; use "
                        "existing_file_path()/existing_dir_path() or document justification "
                        "with `# manusift: allow-exists: <reason>`"
                    ),
                )
            )

    return violations


# ---------------------------------------------------------------------------
# MS002: Zero heavy imports & stdlib purity
# ---------------------------------------------------------------------------
def _check_ms002(
    rel_posix: str,
    layer: str | None,
    tree: ast.AST,
    parent_map: dict[ast.AST, ast.AST],
    sym: _ModuleSymbols,
    imports: list[tuple[int, str, ast.AST, bool]],
) -> list[Violation]:
    violations: list[Violation] = []
    seen_keys: set[tuple[int, str]] = set()

    def _emit(line: int, mod: str, msg: str) -> None:
        key = (line, mod)
        if key not in seen_keys:
            seen_keys.add(key)
            violations.append(Violation(file=rel_posix, line=line, rule="MS002", message=msg))

    if layer == "manusift_primitives":
        for line, target, _node, is_rel in imports:
            if is_rel:
                continue
            root = target.split(".")[0]
            if root not in STDLIB_MODULES and root != "manusift_primitives":
                _emit(
                    line,
                    root,
                    f"`manusift_primitives` must remain 100% pure stdlib; forbidden import `{root}`",
                )

    elif (layer == "manusift_runtime" and rel_posix != WORKER_ENTRY_REL_POSIX) or layer in (
        "manusift_sandbox",
        "manusift_mcp",
    ):
        for line, target, _node, is_rel in imports:
            if is_rel:
                continue
            root = target.split(".")[0]
            if root == "manusift_core" or root in HEAVY_FORBIDDEN_MODULES:
                suffix = (
                    " (outside worker_entry.py)"
                    if layer == "manusift_runtime"
                    else " (breaks cold-boot isolation)"
                    if layer == "manusift_mcp"
                    else ""
                )
                _emit(line, root, f"`{layer}`{suffix} must not import `{root}`")

    elif rel_posix == CORE_INIT_REL_POSIX:
        for line, target, node, is_rel in imports:
            if is_rel:
                continue
            root = target.split(".")[0]
            if root in HEAVY_CORE_INIT_MODULES and _is_top_level_eager(node, parent_map, sym):
                _emit(
                    line,
                    root,
                    f"`manusift_core/__init__.py` must not eagerly import heavy library `{root}` "
                    "at module top level",
                )

    return violations


# ---------------------------------------------------------------------------
# MS003: Strict acyclic layer DAG
# ---------------------------------------------------------------------------
def _check_ms003(
    rel_posix: str,
    layer: str | None,
    imports: list[tuple[int, str, ast.AST, bool]],
) -> list[Violation]:
    if layer is None:
        return []

    if layer == "manusift_primitives":
        allowed_ws: frozenset[str] = frozenset({"manusift_primitives"})
    elif layer == "manusift_core":
        allowed_ws = frozenset({"manusift_core", "manusift_primitives"})
    elif layer == "manusift_runtime":
        if rel_posix == WORKER_ENTRY_REL_POSIX:
            allowed_ws = frozenset({"manusift_runtime", "manusift_primitives", "manusift_core"})
        else:
            allowed_ws = frozenset({"manusift_runtime", "manusift_primitives"})
    elif layer == "manusift_sandbox":
        allowed_ws = frozenset({"manusift_sandbox", "manusift_primitives"})
    elif layer == "manusift_mcp":
        allowed_ws = frozenset(
            {"manusift_mcp", "manusift_primitives", "manusift_runtime", "manusift_sandbox"}
        )
    else:
        return []

    violations: list[Violation] = []
    seen_keys: set[tuple[int, str]] = set()

    for line, target, _node, is_rel in imports:
        if is_rel:
            continue
        root = target.split(".")[0]
        if root in WORKSPACE_PACKAGES and root not in allowed_ws:
            key = (line, root)
            if key not in seen_keys:
                seen_keys.add(key)
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=line,
                        rule="MS003",
                        message=f"layer DAG violation: `{layer}` must not import `{root}`",
                    )
                )
        elif layer in ("manusift_core", "manusift_sandbox") and root in CORE_FORBIDDEN_FRAMEWORKS:
            key = (line, root)
            if key not in seen_keys:
                seen_keys.add(key)
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=line,
                        rule="MS003",
                        message=(
                            f"layer DAG violation: `{layer}` must remain transport-agnostic "
                            f"and not import `{root}`"
                        ),
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# MS004: Unsafe deserialization ban
# ---------------------------------------------------------------------------
def _is_safe_yaml_loader(expr: ast.AST, sym: _ModuleSymbols) -> bool:
    if isinstance(expr, ast.Name) and expr.id in sym.yaml_safe_loader_names:
        return True
    return isinstance(expr, ast.Attribute) and expr.attr in ("SafeLoader", "CSafeLoader")


def _check_ms004(
    rel_posix: str,
    tree: ast.AST,
    sym: _ModuleSymbols,
    imports: list[tuple[int, str, ast.AST, bool]],
) -> list[Violation]:
    violations: list[Violation] = []
    seen_imports: set[tuple[int, str]] = set()

    for line, target, _node, is_rel in imports:
        if is_rel:
            continue
        root = target.split(".")[0]
        if root in UNSAFE_DESER_MODULES:
            key = (line, root)
            if key not in seen_imports:
                seen_imports.add(key)
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=line,
                        rule="MS004",
                        message=f"forbidden unsafe deserialization module `{root}`",
                    )
                )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func

        # yaml.unsafe_load / yaml.full_load (and *_all)
        is_yaml_unsafe = False
        is_yaml_load = False
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            if fn.value.id in sym.yaml_aliases:
                if fn.attr in ("unsafe_load", "unsafe_load_all", "full_load", "full_load_all"):
                    is_yaml_unsafe = True
                elif fn.attr in ("load", "load_all"):
                    is_yaml_load = True
        elif isinstance(fn, ast.Name):
            if fn.id in sym.yaml_unsafe_names:
                is_yaml_unsafe = True
            elif fn.id in sym.yaml_load_names:
                is_yaml_load = True

        if is_yaml_unsafe:
            violations.append(
                Violation(
                    file=rel_posix,
                    line=node.lineno,
                    rule="MS004",
                    message=(
                        f"forbidden unsafe YAML deserialization `{ast.unparse(node)}`; "
                        "use `yaml.safe_load()`"
                    ),
                )
            )
        elif is_yaml_load:
            loader_kw = next((kw.value for kw in node.keywords if kw.arg == "Loader"), None)
            if loader_kw is None or not _is_safe_yaml_loader(loader_kw, sym):
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS004",
                        message=(
                            f"unsafe YAML call `{ast.unparse(node)}`; pass "
                            "`Loader=yaml.SafeLoader` (or `CSafeLoader`) or use `yaml.safe_load()`"
                        ),
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# MS005: MCP stdio framing safety
# ---------------------------------------------------------------------------
def _is_stdout_target(expr: ast.AST, sym: _ModuleSymbols) -> bool:
    # sys.stdout / sys.__stdout__ / sys.stdout.buffer / sys.__stdout__.buffer
    if isinstance(expr, ast.Name) and expr.id in sym.stdout_names:
        return True
    if isinstance(expr, ast.Attribute):
        if (
            expr.attr in ("stdout", "__stdout__")
            and isinstance(expr.value, ast.Name)
            and expr.value.id in sym.sys_aliases
        ):
            return True
        if expr.attr == "buffer":
            return _is_stdout_target(expr.value, sym)
    return False


def _check_ms005(
    rel_posix: str,
    file_name: str,
    layer: str | None,
    tree: ast.AST,
    sym: _ModuleSymbols,
    comments_by_line: dict[int, list[str]],
) -> list[Violation]:
    if layer not in ("manusift_mcp", "manusift_runtime", "manusift_sandbox"):
        return []

    escape_allowed = layer == "manusift_runtime" and file_name in ("cli.py", "__main__.py")
    violations: list[Violation] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        offending: str | None = None

        if (
            (isinstance(fn, ast.Name) and fn.id in sym.print_names)
            or (
                isinstance(fn, ast.Attribute)
                and fn.attr == "print"
                and isinstance(fn.value, ast.Name)
                and fn.value.id in sym.builtins_aliases
            )
            or (
                isinstance(fn, ast.Attribute)
                and fn.attr in ("write", "writelines")
                and _is_stdout_target(fn.value, sym)
            )
        ):
            offending = f"`{ast.unparse(node)}`"

        if offending is not None:
            if escape_allowed and _line_has_comment_match(comments_by_line, node, ALLOW_STDOUT_RE):
                continue
            violations.append(
                Violation(
                    file=rel_posix,
                    line=node.lineno,
                    rule="MS005",
                    message=(
                        f"forbidden stdout write {offending} risks corrupting MCP JSON-RPC "
                        "stdio framing; log to sys.stderr instead"
                    ),
                )
            )

    return violations


# ---------------------------------------------------------------------------
# MS006: Zero hidden LLM ban
# ---------------------------------------------------------------------------
def _forbidden_llm_canonical(target: str) -> str | None:
    root = target.split(".")[0]
    if root in LLM_FORBIDDEN_ROOTS or root.startswith("langchain_"):
        return root
    for qual in LLM_FORBIDDEN_QUALIFIED:
        if target == qual or target.startswith(f"{qual}."):
            return qual
    return None


def _check_ms006(
    rel_posix: str,
    imports: list[tuple[int, str, ast.AST, bool]],
) -> list[Violation]:
    violations: list[Violation] = []
    seen_keys: set[tuple[int, str]] = set()

    for line, target, _node, is_rel in imports:
        if is_rel:
            continue
        canonical = _forbidden_llm_canonical(target)
        if canonical is not None:
            key = (line, canonical)
            if key not in seen_keys:
                seen_keys.add(key)
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=line,
                        rule="MS006",
                        message=(
                            f"zero-hidden-LLM invariant violation: forbidden LLM SDK import "
                            f"`{canonical}`"
                        ),
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# MS007: Deterministic filesystem traversal
# ---------------------------------------------------------------------------
def _is_directly_wrapped_in_sorted(
    call: ast.Call,
    parent_map: dict[ast.AST, ast.AST],
    sym: _ModuleSymbols,
) -> bool:
    parent = parent_map.get(call)
    if not isinstance(parent, ast.Call) or not parent.args or parent.args[0] is not call:
        return False
    pfn = parent.func
    if isinstance(pfn, ast.Name) and pfn.id == "sorted":
        return True
    return (
        isinstance(pfn, ast.Attribute)
        and pfn.attr == "sorted"
        and isinstance(pfn.value, ast.Name)
        and pfn.value.id in sym.builtins_aliases
    )


def _check_ms007(
    rel_posix: str,
    tree: ast.AST,
    parent_map: dict[ast.AST, ast.AST],
    sym: _ModuleSymbols,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        is_traversal = (
            isinstance(fn, ast.Attribute)
            and (
                fn.attr in ("iterdir", "glob", "rglob")
                or (
                    fn.attr == "listdir"
                    and isinstance(fn.value, ast.Name)
                    and fn.value.id in sym.os_aliases
                )
            )
        ) or (isinstance(fn, ast.Name) and fn.id in sym.listdir_names)

        if is_traversal and not _is_directly_wrapped_in_sorted(node, parent_map, sym):
            violations.append(
                Violation(
                    file=rel_posix,
                    line=node.lineno,
                    rule="MS007",
                    message=(
                        f"nondeterministic filesystem traversal `{ast.unparse(node)}`; "
                        "wrap directly as the first argument to `sorted(...)`"
                    ),
                )
            )

    return violations


# ---------------------------------------------------------------------------
# MS008: Cross-platform UTF-8 & PyMuPDF hygiene
# ---------------------------------------------------------------------------
def _has_encoding_kwarg(call: ast.Call) -> bool:
    return any(kw.arg == "encoding" for kw in call.keywords)


def _is_binary_mode_call(call: ast.Call, mode_pos: int) -> bool:
    mode_node: ast.AST | None = next(
        (kw.value for kw in call.keywords if kw.arg == "mode"),
        None,
    )
    if mode_node is None and len(call.args) > mode_pos:
        mode_node = call.args[mode_pos]
    return (
        isinstance(mode_node, ast.Constant)
        and isinstance(mode_node.value, str)
        and "b" in mode_node.value
    )


def _is_non_text_open_receiver(expr: ast.AST, sym: _ModuleSymbols) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in sym.non_text_open_names
    dotted = _dotted_name(expr)
    if dotted is not None:
        parts = dotted.split(".")
        if parts[0] in sym.non_text_open_names or parts[-1] in sym.non_text_open_names:
            return True
    return False


def _check_ms008(
    rel_posix: str,
    tree: ast.AST,
    sym: _ModuleSymbols,
    imports: list[tuple[int, str, ast.AST, bool]],
) -> list[Violation]:
    violations: list[Violation] = []
    seen_fitz: set[int] = set()

    # 8C: Ban `fitz` imports and dynamic `import_module("fitz")`
    for line, target, _node, is_rel in imports:
        if is_rel:
            continue
        if (target == "fitz" or target.startswith("fitz.")) and line not in seen_fitz:
            seen_fitz.add(line)
            violations.append(
                Violation(
                    file=rel_posix,
                    line=line,
                    rule="MS008",
                    message="forbidden legacy `fitz` import; import `pymupdf` instead",
                )
            )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func

        # 8C: Ban find_spec("fitz")
        if _is_find_spec_call(node, sym):
            spec_arg = _extract_string_arg(node, 0, "name")
            if spec_arg is not None and (spec_arg == "fitz" or spec_arg.startswith("fitz.")):
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS008",
                        message=(f"forbidden `find_spec({spec_arg!r})`; probe `'pymupdf'` instead"),
                    )
                )
            continue

        # 8A: read_text / write_text require explicit encoding=
        if isinstance(fn, ast.Attribute) and fn.attr in ("read_text", "write_text"):
            if not _has_encoding_kwarg(node):
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS008",
                        message=(
                            f"`{ast.unparse(node)}` must pass explicit `encoding='utf-8'` "
                            "for Windows/Linux parity"
                        ),
                    )
                )
            continue

        # 8B: builtin open / io.open / builtins.open
        if isinstance(fn, ast.Name) and fn.id in sym.io_open_names:
            if not _is_binary_mode_call(node, mode_pos=1) and not _has_encoding_kwarg(node):
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS008",
                        message=(
                            f"text `{ast.unparse(node)}` must pass explicit `encoding='utf-8'`"
                        ),
                    )
                )
            continue

        if isinstance(fn, ast.Attribute) and fn.attr == "open":
            # io.open(...) / builtins.open(...)
            if isinstance(fn.value, ast.Name) and (
                fn.value.id in sym.io_aliases or fn.value.id in sym.builtins_aliases
            ):
                if not _is_binary_mode_call(node, mode_pos=1) and not _has_encoding_kwarg(node):
                    violations.append(
                        Violation(
                            file=rel_posix,
                            line=node.lineno,
                            rule="MS008",
                            message=(
                                f"text `{ast.unparse(node)}` must pass explicit `encoding='utf-8'`"
                            ),
                        )
                    )
                continue

            # Skip non-text receivers like Image.open / pymupdf.open / pikepdf.open / zf.open
            if _is_non_text_open_receiver(fn.value, sym):
                continue

            if not _is_binary_mode_call(node, mode_pos=0) and not _has_encoding_kwarg(node):
                violations.append(
                    Violation(
                        file=rel_posix,
                        line=node.lineno,
                        rule="MS008",
                        message=(
                            f"text `{ast.unparse(node)}` must pass explicit `encoding='utf-8'`"
                        ),
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# MS009: Single-source anti-duplication
# ---------------------------------------------------------------------------
def _check_ms009(rel_posix: str, layer: str | None, tree: ast.AST) -> list[Violation]:
    if layer == "manusift_primitives":
        return []

    violations: list[Violation] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in SINGLE_SOURCE_SYMBOLS
        ):
            violations.append(
                Violation(
                    file=rel_posix,
                    line=node.lineno,
                    rule="MS009",
                    message=(
                        f"duplicate definition of single-source primitive `{node.name}`; "
                        "import it from `manusift_primitives` instead"
                    ),
                )
            )
    return violations


# ---------------------------------------------------------------------------
# MS010: Module hygiene & line ceiling
# ---------------------------------------------------------------------------
def _has_future_annotations(tree: ast.Module) -> bool:
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.ImportFrom)
            and stmt.level == 0
            and stmt.module == "__future__"
            and any(alias.name == "annotations" for alias in stmt.names)
        ):
            return True
    return False


def _check_ms010(
    rel_posix: str,
    tree: ast.Module,
    source: str,
    max_lines: int,
) -> list[Violation]:
    if not tree.body:
        return []

    violations: list[Violation] = []
    if not _has_future_annotations(tree):
        violations.append(
            Violation(
                file=rel_posix,
                line=1,
                rule="MS010",
                message="non-empty module must declare `from __future__ import annotations`",
            )
        )

    line_count = len(source.splitlines())
    if line_count > max_lines:
        violations.append(
            Violation(
                file=rel_posix,
                line=line_count,
                rule="MS010",
                message=f"module exceeds line ceiling ({line_count} > {max_lines} lines)",
            )
        )

    return violations


# ---------------------------------------------------------------------------
# Public scanning API & CLI
# ---------------------------------------------------------------------------
def check_file(
    file_path: Path,
    root: Path,
    *,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[Violation]:
    """Run MS001-MS010 checks on a single Python source file."""
    rel_posix = file_path.relative_to(root).as_posix()
    source = file_path.read_text(encoding="utf-8")

    try:
        tree = ast.parse(source, filename=rel_posix)
    except SyntaxError as exc:
        return [
            Violation(
                file=rel_posix,
                line=exc.lineno or 1,
                rule="MS010",
                message=f"syntax error preventing AST inspection: {exc.msg}",
            )
        ]

    layer = _layer_package_for_rel(rel_posix)
    comments_by_line = _extract_comments_by_line(source)
    parent_map = _build_parent_map(tree)
    sym = _collect_symbols(tree)
    imports = _iter_imported_targets(tree, sym)

    violations: list[Violation] = []
    violations.extend(_check_ms001(rel_posix, tree, sym, comments_by_line))
    violations.extend(_check_ms002(rel_posix, layer, tree, parent_map, sym, imports))
    violations.extend(_check_ms003(rel_posix, layer, imports))
    violations.extend(_check_ms004(rel_posix, tree, sym, imports))
    violations.extend(_check_ms005(rel_posix, file_path.name, layer, tree, sym, comments_by_line))
    violations.extend(_check_ms006(rel_posix, imports))
    violations.extend(_check_ms007(rel_posix, tree, parent_map, sym))
    violations.extend(_check_ms008(rel_posix, tree, sym, imports))
    violations.extend(_check_ms009(rel_posix, layer, tree))
    violations.extend(_check_ms010(rel_posix, tree, source, max_lines))

    violations.sort()
    return violations


def scan_repository(
    root: Path,
    *,
    max_lines: int = DEFAULT_MAX_LINES,
) -> tuple[int, list[Violation]]:
    """Scan all source modules under `root` and return `(files_scanned, violations)`."""
    resolved_root = root.resolve()
    py_files = discover_python_files(resolved_root)
    all_violations: list[Violation] = []
    for py_file in py_files:
        all_violations.extend(check_file(py_file, resolved_root, max_lines=max_lines))
    all_violations.sort()
    return len(py_files), all_violations


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ManuSift v0.4 pure-stdlib AST architecture guardrail linter (MS001-MS010)."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=_default_repo_root(),
        help="Repository root directory (defaults to repo root containing scripts/lint).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit structured JSON report to stdout.",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help=f"Maximum allowed line count per module for MS010 (default: {DEFAULT_MAX_LINES}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    resolved_root = args.root.resolve()
    files_scanned, violations = scan_repository(resolved_root, max_lines=args.max_lines)

    if args.emit_json:
        payload = {
            "root": resolved_root.as_posix(),
            "files_scanned": files_scanned,
            "violation_count": len(violations),
            "violations": [v.to_dict() for v in violations],
        }
        print(json.dumps(payload, indent=2))
    elif violations:
        for violation in violations:
            print(violation.format_line())
    else:
        print(f"OK: scanned {files_scanned} files, 0 architecture violations.")

    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
