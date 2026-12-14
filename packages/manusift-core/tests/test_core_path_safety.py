"""Path-safety hardening, adversarial all-detector fuzz, and AST guardrail tests."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
import pytest
from PIL import Image

import manusift_core
from manusift_core import (
    CoreConfig,
    ExtractedImage,
    ExtractedTable,
    ParsedDoc,
    TextBlock,
    ingest_document,
    list_registered_detectors,
    run_screening,
    run_single_detector,
)
from manusift_core.detectors import image_forensics, pdf_metadata
from manusift_core.path_utils import existing_dir_path, existing_file_path
from manusift_core.postprocess import visual_evidence
from manusift_core.runtime_cache import (
    get_pdf_raw_bytes,
    read_image_bgr_cached,
    read_image_gray_cached,
    read_scaled_gray_cached,
)

CORE_SRC = Path(manusift_core.__file__).resolve().parent


# ---------------------------------------------------------------------------
# 1. path_utils unit tests
# ---------------------------------------------------------------------------


def test_existing_file_and_dir_path_defensive_cases(tmp_path: Path) -> None:
    real_file = tmp_path / "sample.png"
    real_file.write_bytes(b"abc")
    real_subdir = tmp_path / "nested_dir"
    real_subdir.mkdir()
    missing_path = tmp_path / "does_not_exist.png"

    invalid_inputs: list[Any] = [
        None,
        "",
        "   ",
        "\t\n",
        ".",
        " . ",
        "..",
        " .. ",
        "./",
        "../",
        Path(""),
        Path("."),
        Path(".."),
        Path("   "),
        "C:",
        "C:.",
        "D:..",
        Path("C:"),
        Path("C:."),
        Path("D:.."),
        "\x00",
        f"{real_file}\x00",
        missing_path,
        str(missing_path),
    ]

    for raw in invalid_inputs:
        assert existing_file_path(raw) is None, f"existing_file_path({raw!r}) should be None"
        assert existing_dir_path(raw) is None, f"existing_dir_path({raw!r}) should be None"

    # Directory vs file discrimination + whitespace-padded str alignment with backend
    assert existing_file_path(tmp_path) is None
    assert existing_file_path(str(tmp_path)) is None
    assert existing_file_path(real_subdir) is None
    assert existing_file_path(real_file) == real_file
    assert existing_file_path(str(real_file)) == real_file
    assert existing_file_path(f"  {real_file}  ") == real_file

    assert existing_dir_path(real_file) is None
    assert existing_dir_path(str(real_file)) is None
    assert existing_dir_path(tmp_path) == tmp_path
    assert existing_dir_path(str(tmp_path)) == tmp_path
    assert existing_dir_path(real_subdir) == real_subdir
    assert existing_dir_path(str(real_subdir)) == real_subdir
    assert existing_dir_path(f"  {real_subdir}\t") == real_subdir

    # Raw Path objects are not stripped/mutated
    assert existing_file_path(Path(f"  {real_file}  ")) is None
    assert existing_dir_path(Path(f"  {real_subdir}  ")) is None


# ---------------------------------------------------------------------------
# 2. Direct unit tests for previously vulnerable helpers
# ---------------------------------------------------------------------------


def _make_minimal_pdf(pdf_path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (50, 72),
        (
            "Adversarial Path Safety Screening Test\n"
            "Abstract: Across n = 20 samples, mean = 4.12 (SD = 0.85), t(18) = 2.15, p = 0.045.\n"
            "Data availability: Data are provided in supplementary tables.\n"
            "References\n"
            "1. Smith J (2024) Example Study. Journal of Testing 1:1-10. doi:10.1234/example.2024\n"
        ),
        fontsize=11,
    )
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _make_textured_png(path: Path, *, seed: int) -> Path:
    rng = np.random.default_rng(seed)
    arr = rng.integers(20, 235, size=(128, 128, 3), dtype=np.uint8)
    Image.fromarray(arr).save(path)
    return path


def test_direct_helpers_reject_adversarial_paths_cleanly(tmp_path: Path) -> None:
    cfg = CoreConfig(cache_dir=tmp_path / "_cache")
    adversarial_strs: list[str | None] = [
        None,
        "",
        "   ",
        ".",
        "..",
        str(tmp_path),
        str(tmp_path / "missing.png"),
        "bad\x00path.png",
    ]

    for bad in adversarial_strs:
        img = ExtractedImage(
            page=0,
            index=0,
            xref=1,
            phash=None,
            width=128,
            height=128,
            bytes_size=4096,
            image_path=bad,
        )
        assert image_forensics._ela_check(img, cfg) is None
        assert image_forensics._copy_move_pairs(img, cfg) == []
        assert image_forensics._copy_move_check(img, cfg) is None
        assert image_forensics._sift_copy_move_check(img) is None
        assert image_forensics._jpeg_ghost_check(img) is None
        assert image_forensics._image_geometry(img) == (128, 128, 4096)

        # Also check zero-dimension fallback path in _image_geometry
        img_zero = ExtractedImage(
            page=0,
            index=1,
            xref=2,
            phash=None,
            width=0,
            height=0,
            bytes_size=0,
            image_path=bad,
        )
        assert image_forensics._image_geometry(img_zero) == (0, 0, 0)

        # visual_evidence helpers
        assert visual_evidence._safe_open(bad) is None
        if bad is not None:
            assert visual_evidence._re_extract_panel(bad, 1, 0, 0) is None

        # runtime_cache helpers
        assert read_image_bgr_cached(bad) is None
        assert read_image_gray_cached(bad) is None
        assert read_scaled_gray_cached(bad) is None

        bad_doc = ParsedDoc(
            trace_id="direct-bad-path",
            source_path=bad or "",
            text_blocks=[],
            images=[],
            metadata={},
        )
        assert get_pdf_raw_bytes(bad_doc) == b""

        # pdf_metadata helper
        assert pdf_metadata._read_pdf_structure(bad) == {}

    # Also test Path("") directly on path-accepting helpers
    assert visual_evidence._safe_open(Path("")) is None
    assert visual_evidence._re_extract_panel(Path(""), 1, 0, 0) is None
    assert read_image_bgr_cached(Path("")) is None
    assert read_image_gray_cached(Path("")) is None
    assert read_scaled_gray_cached(Path("")) is None


def test_ingest_document_skips_directory_and_empty_companion_paths(tmp_path: Path) -> None:
    pdf_path = _make_minimal_pdf(tmp_path / "paper.pdf")
    work_dir = tmp_path / "work"
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("group,val\nctrl,1.2\ntreat,2.4\n", encoding="utf-8")

    doc = ingest_document(
        pdf_path,
        trace_id="trace-companion-dir",
        work_dir=work_dir,
        companion_paths=[tmp_path, Path(""), Path("."), tmp_path / "missing.xlsx", csv_path],
        config=CoreConfig(cache_dir=tmp_path / "_cache"),
    )
    assert doc.trace_id == "trace-companion-dir"
    assert Path(doc.source_path).is_file()
    staged_materials = work_dir / "trace-companion-dir" / "inputs" / "materials"
    assert (staged_materials / "data.csv").is_file()


# ---------------------------------------------------------------------------
# 3. All-detector adversarial path fuzz test
# ---------------------------------------------------------------------------


def _build_adversarial_doc(tmp_path: Path, source_path: str) -> ParsedDoc:
    png_a = _make_textured_png(tmp_path / "real_a.png", seed=101)
    png_b = _make_textured_png(tmp_path / "real_b.png", seed=202)
    fake_xlsx_dir = tmp_path / "dir_named.xlsx"
    fake_xlsx_dir.mkdir(exist_ok=True)

    images = [
        ExtractedImage(page=0, index=0, xref=10, phash=None, width=128, height=128, bytes_size=2048, image_path=None),
        ExtractedImage(page=0, index=1, xref=11, phash="", width=128, height=128, bytes_size=2048, image_path=""),
        ExtractedImage(page=0, index=2, xref=12, phash=None, width=128, height=128, bytes_size=2048, image_path="   "),
        ExtractedImage(page=0, index=3, xref=13, phash=None, width=128, height=128, bytes_size=2048, image_path="."),
        ExtractedImage(page=0, index=4, xref=14, phash=None, width=128, height=128, bytes_size=2048, image_path=str(tmp_path)),
        ExtractedImage(
            page=0,
            index=5,
            xref=15,
            phash=None,
            width=128,
            height=128,
            bytes_size=2048,
            image_path=str(tmp_path / "missing.png"),
        ),
        ExtractedImage(
            page=0,
            index=6,
            xref=16,
            phash="0f0f0f0f0f0f0f0f",
            width=128,
            height=128,
            bytes_size=png_a.stat().st_size,
            image_path=str(png_a),
        ),
        ExtractedImage(
            page=1,
            index=7,
            xref=17,
            phash="f0f0f0f0f0f0f0f0",
            width=128,
            height=128,
            bytes_size=png_b.stat().st_size,
            image_path=str(png_b),
        ),
    ]

    tables = [
        ExtractedTable(
            table_id="tbl_empty",
            source_kind="xlsx",
            source_path="",
            sheet_name="Sheet1",
            source_index=0,
            headers=["Sample", "Val"],
            rows=[["S1", "10.1"], ["S2", "12.4"], ["S3", "15.7"]],
        ),
        ExtractedTable(
            table_id="tbl_ws",
            source_kind="xlsx",
            source_path="   ",
            sheet_name="Sheet2",
            source_index=1,
            headers=["Sample", "Val"],
            rows=[["S1", "20.2"], ["S2", "22.5"], ["S3", "25.8"]],
        ),
        ExtractedTable(
            table_id="tbl_dir",
            source_kind="xlsx",
            source_path=str(tmp_path),
            sheet_name="Sheet3",
            source_index=2,
            headers=["Sample", "Val"],
            rows=[["S1", "30.3"], ["S2", "32.6"], ["S3", "35.9"]],
        ),
        ExtractedTable(
            table_id="tbl_dir_xlsx",
            source_kind="xlsx",
            source_path=str(fake_xlsx_dir),
            sheet_name="Sheet4",
            source_index=3,
            headers=["Sample", "Val"],
            rows=[["S1", "40.4"], ["S2", "42.7"], ["S3", "45.0"]],
        ),
        ExtractedTable(
            table_id="tbl_missing",
            source_kind="xlsx",
            source_path=str(tmp_path / "missing.xlsx"),
            sheet_name="Sheet5",
            source_index=4,
            headers=["Sample", "Val"],
            rows=[["S1", "50.5"], ["S2", "52.8"], ["S3", "55.1"]],
        ),
    ]

    text_blocks = [
        TextBlock(
            page=0,
            bbox=(50.0, 50.0, 500.0, 200.0),
            text=(
                "Figure 1 shows representative blots. Across n = 12 mice, mean = 5.10 (SD = 1.2), "
                "t(22) = 2.41, p = 0.025. Supplementary data are referenced in Table 1.\n"
                "Data availability: available upon request.\n"
                "References\n"
                "1. Doe J (2023) Test paper. Nature 100:1-5. doi:10.1038/s41586-023-00001-1"
            ),
        ),
    ]

    return ParsedDoc(
        trace_id="fuzz-adversarial-paths",
        source_path=source_path,
        text_blocks=text_blocks,
        images=images,
        metadata={"title": "Adversarial Fuzz Manuscript"},
        tables=tables,
    )


@pytest.mark.parametrize("source_mode", ["real_pdf", "empty", "whitespace", "dot", "directory"])
def test_all_detectors_adversarial_path_fuzz(tmp_path: Path, source_mode: str) -> None:
    if source_mode == "real_pdf":
        src = str(_make_minimal_pdf(tmp_path / "minimal.pdf"))
    elif source_mode == "empty":
        src = ""
    elif source_mode == "whitespace":
        src = "   "
    elif source_mode == "dot":
        src = "."
    else:
        src = str(tmp_path)

    doc = _build_adversarial_doc(tmp_path, src)
    cfg = CoreConfig(cache_dir=tmp_path / "_cache")

    # Full tiered screening pipeline
    outcome = run_screening(doc, tier="full", config=cfg)
    assert outcome.detector_errors == {}, (
        f"run_screening(tier='full') failed for source_mode={source_mode}: {outcome.detector_errors}"
    )

    # Also force-run EVERY registered detector (respect_skip_rules=False) to verify zero crashes
    # even when a detector is invoked directly outside skip rules.
    registered = list_registered_detectors()
    assert len(registered) >= 35
    direct_errors: dict[str, str] = {}
    for det_name in registered:
        res = run_single_detector(doc, det_name, config=cfg, respect_skip_rules=False)
        if not res.ok:
            direct_errors[det_name] = res.error or "unknown error"
    assert direct_errors == {}, (
        f"Direct all-detector fuzz failed for source_mode={source_mode}: {direct_errors}"
    )


# ---------------------------------------------------------------------------
# 4. Static AST invariant guardrail scanning EVERY .py under manusift_core
# ---------------------------------------------------------------------------

_ALLOWED_EXISTS_SITES: dict[str, frozenset[str]] = {
    "detectors/citation_network.py": frozenset({"_save_cache"}),
    "detectors/cited_retraction.py": frozenset({"_save_cache"}),
    "detectors/data_availability_concern.py": frozenset({"_save_link_cache"}),
    "engine.py": frozenset({"ingest_document"}),
}

_PATH_WRAPPER_NAMES: frozenset[str] = frozenset(
    {"str", "Path", "PurePath", "PurePosixPath", "PureWindowsPath", "fspath"}
)
_FORBIDDEN_PATH_LITERALS: frozenset[str] = frozenset({"", ".", ".."})
_EXTERNAL_OPEN_ATTR_SINKS: frozenset[tuple[str, str]] = frozenset(
    {
        ("Image", "open"),
        ("fitz", "open"),
        ("pymupdf", "open"),
        ("pikepdf", "open"),
        ("openpyxl", "load_workbook"),
        ("zipfile", "ZipFile"),
        ("cv2", "imread"),
        ("_cv2", "imread"),
    }
)
_DIRECT_OPEN_NAME_SINKS: frozenset[str] = frozenset({"open", "load_workbook", "ZipFile"})
_PATH_METHOD_READ_SINKS: frozenset[str] = frozenset({"read_bytes", "read_text", "open"})


def _callee_parts(func: ast.AST) -> tuple[str | None, str]:
    """Return ``(owner_tail, attr_or_name)`` for simple calls like ``Name`` or ``a.b``."""
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        if isinstance(func.value, ast.Name):
            return func.value.id, func.attr
        if isinstance(func.value, ast.Attribute):
            return func.value.attr, func.attr
        return None, func.attr
    return None, ""


def _is_path_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    _, name = _callee_parts(node.func)
    return name == "Path"


def _is_wrapper_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    owner, name = _callee_parts(node.func)
    if name == "fspath":
        return owner in (None, "os")
    return name in _PATH_WRAPPER_NAMES


def _is_forbidden_path_literal(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.strip() in _FORBIDDEN_PATH_LITERALS
    )


def _expr_contains_forbidden_path_arg(node: ast.AST) -> bool:
    if _is_forbidden_path_literal(node):
        return True
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return any(_expr_contains_forbidden_path_arg(v) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _expr_contains_forbidden_path_arg(node.body) or _expr_contains_forbidden_path_arg(
            node.orelse
        )
    if _is_wrapper_call(node):
        _, name = _callee_parts(node.func)
        if not node.args and name in {"Path", "PurePath", "PurePosixPath", "PureWindowsPath"}:
            return True
        return any(_expr_contains_forbidden_path_arg(a) for a in node.args)
    return False


def _is_os_path_call(node: ast.AST, attr: str) -> bool:
    """Match ``os.path.<attr>(...)``, ``path.<attr>(...)``, or bare ``<attr>(...)``."""
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name) and node.func.id == attr:
        return True
    if not isinstance(node.func, ast.Attribute) or node.func.attr != attr:
        return False
    val = node.func.value
    if isinstance(val, ast.Attribute) and val.attr == "path" and isinstance(val.value, ast.Name) and val.value.id == "os":
        return True
    if isinstance(val, ast.Name) and val.id == "path":
        return True
    return False


def _is_method_call(node: ast.AST, method_name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == method_name
    )


def _canonical_target(expr: ast.AST) -> str | None:
    """Unwrap Path/PurePath/str/os.fspath wrappers to a canonical target key."""
    cur = expr
    while _is_wrapper_call(cur) and len(cur.args) == 1:
        cur = cur.args[0]
    if isinstance(cur, (ast.Name, ast.Attribute, ast.Subscript)):
        try:
            return ast.unparse(cur)
        except Exception:  # noqa: BLE001
            return None
    return None


def _is_write_only_open_call(call: ast.Call, *, is_method: bool) -> bool:
    """True only when an ``open()`` call explicitly passes a write/append/create mode."""
    mode_node: ast.AST | None = None
    mode_arg_idx = 0 if is_method else 1
    if len(call.args) > mode_arg_idx:
        mode_node = call.args[mode_arg_idx]
    for kw in call.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
        m = mode_node.value
        if any(ch in m for ch in ("w", "a", "x")) and "+" not in m and "r" not in m:
            return True
    return False


def _resolve_alias(target: str, aliases: dict[str, str]) -> str:
    seen: set[str] = set()
    cur = target
    while cur in aliases and cur not in seen:
        seen.add(cur)
        cur = aliases[cur]
    return cur


def _walk_scope_excluding_nested_funcs(scope: ast.AST) -> list[ast.AST]:
    """Yield AST nodes belonging directly to ``scope`` (not nested def/async def)."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop(0)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _scan_scope_rule_c(scope: ast.AST, rel_path: str, scope_label: str) -> list[str]:
    """Rule C: per-variable / per-target tracking of .exists() / os.path.exists() -> open/read."""
    nodes = _walk_scope_excluding_nested_funcs(scope)
    aliases: dict[str, str] = {}
    safe_targets: set[str] = set()

    # Pass 1: collect simple path aliases and safe existing_file_path / is_file / isfile guards.
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            val = node.value
            if val is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            lhs_keys = [k for t in targets if (k := _canonical_target(t)) is not None]
            # Check `p = existing_file_path(raw)`
            if isinstance(val, ast.Call):
                _, cname = _callee_parts(val.func)
                if cname in {"existing_file_path", "existing_dir_path"}:
                    for lk in lhs_keys:
                        safe_targets.add(lk)
                    if val.args:
                        arg_key = _canonical_target(val.args[0])
                        if arg_key is not None:
                            safe_targets.add(arg_key)
                    continue
            rhs_key = _canonical_target(val)
            if rhs_key is not None:
                for lk in lhs_keys:
                    if lk != rhs_key:
                        aliases[lk] = rhs_key

    def _root(expr: ast.AST) -> str | None:
        key = _canonical_target(expr)
        return _resolve_alias(key, aliases) if key is not None else None

    # Expand safe_targets through aliases
    resolved_safe: set[str] = {_resolve_alias(t, aliases) for t in safe_targets}
    exists_targets: dict[str, int] = {}
    read_sites: list[tuple[str, int, str]] = []

    for node in nodes:
        if not isinstance(node, ast.Call):
            continue

        # Safe guards: `.is_file()`, `os.path.isfile(...)`, `existing_file_path(...)`
        if _is_method_call(node, "is_file") and isinstance(node.func, ast.Attribute):
            rt = _root(node.func.value)
            if rt is not None:
                resolved_safe.add(rt)
            continue
        if _is_os_path_call(node, "isfile") and node.args:
            rt = _root(node.args[0])
            if rt is not None:
                resolved_safe.add(rt)
            continue
        _, cname = _callee_parts(node.func)
        if cname == "existing_file_path" and node.args:
            rt = _root(node.args[0])
            if rt is not None:
                resolved_safe.add(rt)
            continue

        # Unsafe `.exists()` / `os.path.exists(...)`
        if _is_os_path_call(node, "exists") and node.args:
            rt = _root(node.args[0])
            if rt is not None:
                exists_targets.setdefault(rt, node.lineno)
            continue
        if _is_method_call(node, "exists") and isinstance(node.func, ast.Attribute):
            rt = _root(node.func.value)
            if rt is not None:
                exists_targets.setdefault(rt, node.lineno)
            continue

        # Read / open sinks
        owner, attr = _callee_parts(node.func)
        if isinstance(node.func, ast.Attribute) and (owner, attr) in _EXTERNAL_OPEN_ATTR_SINKS:
            if node.args:
                rt = _root(node.args[0])
                if rt is not None:
                    read_sites.append((rt, node.lineno, f"{owner}.{attr}"))
            continue
        if isinstance(node.func, ast.Name) and attr in _DIRECT_OPEN_NAME_SINKS:
            if attr == "open" and _is_write_only_open_call(node, is_method=False):
                continue
            if node.args:
                rt = _root(node.args[0])
                if rt is not None:
                    read_sites.append((rt, node.lineno, attr))
            continue
        if isinstance(node.func, ast.Attribute) and attr in _PATH_METHOD_READ_SINKS:
            if attr == "open" and _is_write_only_open_call(node, is_method=True):
                continue
            rt = _root(node.func.value)
            if rt is not None:
                read_sites.append((rt, node.lineno, f".{attr}()"))

    violations: list[str] = []
    for target, lineno, op_name in read_sites:
        if target in exists_targets and target not in resolved_safe:
            violations.append(
                f"[Rule C] {rel_path}:{lineno} in `{scope_label}`: `{op_name}` on `{target}` "
                f"is guarded by `.exists()` (line {exists_targets[target]}) without `.is_file()` "
                "or `existing_file_path()` on that same target"
            )
    return violations


def _scan_ast_path_safety_violations(source: str, rel_path: str) -> list[str]:
    tree = ast.parse(source, filename=rel_path)
    violations: list[str] = []

    # Rule A: Path() / Path("") / Path(" ") / Path(".") / Path("..") / Path(x or "") / Path(x or ".")
    # recursively unwrapping str(...), PurePath(...), Path(...), os.fspath(...).
    for node in ast.walk(tree):
        if _is_path_call(node):
            if (not node.args and not node.keywords) or any(
                _expr_contains_forbidden_path_arg(a) for a in node.args
            ):
                violations.append(
                    f"[Rule A] {rel_path}:{node.lineno} forbidden Path() with empty/whitespace/dot "
                    "string or `or ''`/`or '.'` fallback"
                )

    # Rule B: Strict ban on `.exists()` and `os.path.exists(...)` outside the 4 audited allowlist sites.
    allowed_funcs = _ALLOWED_EXISTS_SITES.get(rel_path, frozenset())

    def _visit_rule_b(node: ast.AST, enclosing_fn: str | None) -> None:
        if isinstance(node, ast.Call):
            if _is_os_path_call(node, "exists"):
                violations.append(
                    f"[Rule B] {rel_path}:{node.lineno} forbidden `os.path.exists()` "
                    "(use `existing_file_path` / `existing_dir_path`)"
                )
            elif _is_method_call(node, "exists"):
                if enclosing_fn not in allowed_funcs:
                    violations.append(
                        f"[Rule B] {rel_path}:{node.lineno} forbidden `.exists()` in "
                        f"`{enclosing_fn or '<module>'}` (use `existing_file_path` / `.is_file()` / `.is_dir()`)"
                    )
        next_fn = (
            node.name
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            else enclosing_fn
        )
        for child in ast.iter_child_nodes(node):
            _visit_rule_b(child, next_fn)

    _visit_rule_b(tree, None)

    # Rule C: per-variable / per-target `.exists()` / `os.path.exists()` -> open/read tracking.
    violations.extend(_scan_scope_rule_c(tree, rel_path, "<module>"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            violations.extend(_scan_scope_rule_c(node, rel_path, node.name))

    return violations


def test_ast_path_safety_guardrail_self_test() -> None:
    """Verify the AST guardrail catches ALL 12+ Opus 5.5 M-1 bypass patterns."""
    # Rule A bypass patterns (all must trigger [Rule A])
    rule_a_cases = [
        ("path_empty", "from pathlib import Path\ndef f(): return Path('')\n"),
        ("path_ws", "from pathlib import Path\ndef f(): return Path('   ')\n"),
        ("path_dot", "from pathlib import Path\ndef f(): return Path('.')\n"),
        ("path_dotdot", "from pathlib import Path\ndef f(): return Path('..')\n"),
        ("path_or_empty", "from pathlib import Path\ndef f(x): return Path(x or '')\n"),
        ("path_or_dot", "from pathlib import Path\ndef f(x): return Path(x or '.')\n"),
        (
            "path_getattr_or_empty",
            "from pathlib import Path\ndef f(img): return Path(getattr(img, 'image_path', '') or '')\n",
        ),
        ("path_str_or_empty", "from pathlib import Path\ndef f(x): return Path(str(x or ''))\n"),
        (
            "path_purepath_or_empty",
            "from pathlib import Path, PurePath\ndef f(x): return Path(PurePath(x or ''))\n",
        ),
        (
            "path_fspath_or_empty",
            "import os\nfrom pathlib import Path\ndef f(x): return Path(os.fspath(x or ''))\n",
        ),
    ]
    for label, snippet in rule_a_cases:
        hits = _scan_ast_path_safety_violations(snippet, f"{label}.py")
        assert any("[Rule A]" in h for h in hits), f"Rule A missed bypass `{label}`: {hits}"

    # Rule B + Rule C bypass patterns (all must trigger BOTH [Rule B] and [Rule C])
    rule_c_cases = [
        (
            "exists_to_open",
            "def f(p):\n    if p.exists():\n        return open(p, 'rb').read()\n",
        ),
        (
            "exists_to_path_open",
            "def f(ip):\n    if ip.exists():\n        return ip.open('rb').read()\n",
        ),
        (
            "exists_to_pil_open",
            "from PIL import Image\ndef f(p):\n    if p.exists():\n        return Image.open(p)\n",
        ),
        (
            "exists_to_fitz_open",
            "import fitz\ndef f(p):\n    if p.exists():\n        return fitz.open(p)\n",
        ),
        (
            "exists_to_pikepdf_open",
            "import pikepdf\ndef f(p):\n    if p.exists():\n        return pikepdf.open(p)\n",
        ),
        (
            "exists_to_cv2_imread",
            "import cv2\ndef f(p):\n    if p.exists():\n        return cv2.imread(str(p))\n",
        ),
        (
            "exists_to_load_workbook",
            "import openpyxl\ndef f(p):\n    if p.exists():\n        return openpyxl.load_workbook(p)\n",
        ),
        (
            "exists_to_zipfile",
            "import zipfile\ndef f(p):\n    if p.exists():\n        return zipfile.ZipFile(p)\n",
        ),
        (
            "os_path_exists_to_open",
            "import os\ndef f(p):\n    if os.path.exists(p):\n        return open(p).read()\n",
        ),
        (
            "attr_owner_self_p",
            "class C:\n    def f(self):\n        if self.p.exists():\n            return self.p.read_bytes()\n",
        ),
        (
            "chained_path_exists_to_read_bytes",
            "from pathlib import Path\ndef f(x):\n    if Path(x).exists():\n        return Path(x).read_bytes()\n",
        ),
        (
            "unrelated_other_is_file_must_not_suppress",
            "def f(p, other):\n    if other.is_file():\n        pass\n    if p.exists():\n        return p.read_bytes()\n",
        ),
    ]
    for label, snippet in rule_c_cases:
        hits = _scan_ast_path_safety_violations(snippet, f"{label}.py")
        assert any("[Rule B]" in h for h in hits), f"Rule B missed bypass `{label}`: {hits}"
        assert any("[Rule C]" in h for h in hits), f"Rule C missed bypass `{label}`: {hits}"

    # Negative self-tests: safe code must produce ZERO violations
    safe_existing_helper = (
        "from manusift_core.path_utils import existing_file_path\n"
        "def f(raw):\n"
        "    p = existing_file_path(raw)\n"
        "    return p.read_bytes() if p is not None else b''\n"
    )
    assert _scan_ast_path_safety_violations(safe_existing_helper, "safe_a.py") == []

    safe_is_file = (
        "def f(p):\n"
        "    if not p.is_file():\n"
        "        return ''\n"
        "    return p.read_text()\n"
    )
    assert _scan_ast_path_safety_violations(safe_is_file, "safe_b.py") == []

    safe_allowlisted_cleanup = (
        "def _save_cache(tmp):\n"
        "    if tmp.exists():\n"
        "        tmp.unlink()\n"
    )
    assert (
        _scan_ast_path_safety_violations(safe_allowlisted_cleanup, "detectors/citation_network.py")
        == []
    )


def test_ast_path_safety_invariants_across_all_core_modules() -> None:
    """Scan EVERY .py file under packages/manusift-core/src/manusift_core/."""
    py_files = sorted(CORE_SRC.rglob("*.py"))
    assert len(py_files) >= 70, f"Expected >= 70 core .py files, found {len(py_files)}"
    violations: list[str] = []
    for py_file in py_files:
        rel = py_file.relative_to(CORE_SRC).as_posix()
        source = py_file.read_text(encoding="utf-8")
        violations.extend(_scan_ast_path_safety_violations(source, rel))
    assert violations == [], "AST path-safety invariant violations:\n" + "\n".join(violations)
