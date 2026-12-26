"""Deterministic real-paper benchmark & paired A/B harness scorer for ManuSift v0.4.

Measures 4 non-saturating objective sub-scores (0.0-100.0) over pinned public OA splits:
- ``ingest_score`` (25%): real arXiv LaTeX, arXiv PDF, and PMC JATS XML ingest + table
  hygiene (raw LaTeX leakage + numeric TargetTableCell parse yield) + target recall
- ``repo_and_env_score`` (25%): real pinned GitHub repo static audit (imports, risk flags,
  notebook hazards) + real synthesized-requirement time-travel ``uv pip compile`` solve
- ``verify_score`` (20%): 5 core verifiers (table diff, stat recompute, SymPy/Pint,
  Lean 4, RO-Crate tamper) + real corpus equation SymPy parse yield (up to 20 equations)
- ``efficiency_score`` (30%): continuous non-saturating paired A/B bare-vs-MCP stdio wire
  token compression (toward 95%), schema compactness (<=2000 tok full marks), cold-boot
  speed (<=15 ms full marks), cache hit (``parse_calls == 0``), cached RPC latency
  (<=50 ms full marks), and clean stdio JSON-RPC framing

Hard CI gates (unless ``--skip-ci-gates``), ``tool_count <= 15``, and ``cold_boot_ms < 250``
gate ``gates_ok``; any failure forces ``composite_score = 0.0``.
Holdout splits ALWAYS enforce ``--summary-only`` redacting all per-artifact details.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import fetch_corpus  # noqa: E402

WEIGHTS: dict[str, float] = {
    "ingest_score": 0.25,
    "repo_and_env_score": 0.25,
    "verify_score": 0.20,
    "efficiency_score": 0.30,
}

COLD_BOOT_HARD_CAP_MS = 250.0
COLD_BOOT_FULL_MARKS_MS = 15.0
CACHED_RPC_FULL_MARKS_MS = 50.0
CACHED_RPC_ZERO_MARKS_MS = 500.0
SCHEMA_TOKEN_FULL_MARKS = 2000
SCHEMA_TOKEN_TAPER_CAP = 3500
SCHEMA_TOKEN_HARD_CAP = 4500
TOKEN_REDUCTION_TARGET_PCT = 95.0
TOOL_COUNT_CEILING = 15
CORPUS_EQUATION_SAMPLE_CAP = 20

LATEX_TABLE_LEAK_RE = re.compile(
    r"\\(?:textbf|multirow|multicolumn|cmidrule|cline|textit|emph|color|scalebox|resizebox|"
    r"toprule|midrule|bottomrule|hline|documentclass|usepackage|begin|end|mathrm|mathbf|mathit|text)\b"
    r"|\\\\|\$|\\\s*$"
)
NUMERIC_CELL_RE = re.compile(
    r"^\s*[\$\(\[\+\-~]?\s*\d+(?:[.,]\d+)?"
    r"(?:\s*(?:%|±|\\pm|\+-)\s*(?:\d+(?:[.,]\d+)?|\.\d+))?\s*[\)\]\$%]?\s*$"
)

IMPORT_TO_PYPI: dict[str, str] = {
    "sklearn": "scikit-learn",
    "cv2": "opencv-python-headless",
    "pil": "Pillow",
    "PIL": "Pillow",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "bio": "biopython",
    "Bio": "biopython",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "fitz": "pymupdf",
    "attr": "attrs",
    "jwt": "PyJWT",
    "git": "GitPython",
    "serial": "pyserial",
    "docx": "python-docx",
    "pptx": "python-pptx",
}
_BUILD_ONLY_IMPORTS: frozenset[str] = frozenset(
    {"setuptools", "distutils", "pip", "wheel", "pkg_resources"}
)
_PY_STDLIB: frozenset[str] = (
    frozenset(sys.stdlib_module_names) | frozenset(sys.builtin_module_names) | {"__future__"}
)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _est_tokens(data: str | bytes) -> int:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return math.ceil(len(raw) / 4.0)


def _clamp100(val: float) -> float:
    return round(max(0.0, min(100.0, float(val))), 2)


def _norm_num_str(val: str) -> str:
    return str(val).strip().replace(",", "").replace("%", "")


def _collect_all_table_strings(doc_dict: dict[str, Any], targets: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for tbl in doc_dict.get("tables") or ():
        for h in tbl.get("headers") or ():
            found.add(str(h).strip())
        for row in tbl.get("rows") or ():
            for cell in row:
                txt = str(cell).strip()
                found.add(txt)
                found.add(_norm_num_str(txt))
    for tc in targets.get("target_cells") or ():
        found.add(str(tc.get("raw_text") or "").strip())
        nv = tc.get("numeric_value")
        if nv is not None:
            found.add(str(nv))
            found.add(f"{nv:g}")
    return found


def compute_clean_table_rate(
    doc_dict: dict[str, Any],
    targets: dict[str, Any],
) -> dict[str, Any]:
    """Measure extracted table hygiene (zero raw LaTeX leakage + numeric cell parse yield)."""
    parsed_coords: set[tuple[str, int, int]] = set()
    for tc in targets.get("target_cells") or ():
        if tc.get("numeric_value") is not None:
            parsed_coords.add(
                (
                    str(tc.get("table_id") or ""),
                    int(tc.get("row_idx", -1)),
                    int(tc.get("col_idx", -1)),
                )
            )

    total_nonempty = 0
    dirty_cells = 0
    numeric_like_total = 0
    numeric_like_parsed = 0
    dirty_samples: list[str] = []
    unparsed_numeric_samples: list[str] = []

    for tbl in doc_dict.get("tables") or ():
        tid = str(tbl.get("table_id") or "")
        for h in tbl.get("headers") or ():
            s = str(h or "").strip()
            if not s:
                continue
            total_nonempty += 1
            if LATEX_TABLE_LEAK_RE.search(s):
                dirty_cells += 1
                if len(dirty_samples) < 3:
                    dirty_samples.append(s[:80])
        for r_idx, row in enumerate(tbl.get("rows") or ()):
            for c_idx, cell in enumerate(row):
                s = str(cell or "").strip()
                if not s:
                    continue
                total_nonempty += 1
                if LATEX_TABLE_LEAK_RE.search(s):
                    dirty_cells += 1
                    if len(dirty_samples) < 3:
                        dirty_samples.append(s[:80])
                if NUMERIC_CELL_RE.match(s):
                    numeric_like_total += 1
                    if (tid, r_idx, c_idx) in parsed_coords:
                        numeric_like_parsed += 1
                    elif len(unparsed_numeric_samples) < 3:
                        unparsed_numeric_samples.append(s[:40])

    markup_clean_rate = 1.0 - (dirty_cells / float(total_nonempty)) if total_nonempty > 0 else 1.0
    numeric_parse_rate = (
        numeric_like_parsed / float(numeric_like_total) if numeric_like_total > 0 else 1.0
    )
    clean_table_rate = 0.60 * markup_clean_rate + 0.40 * numeric_parse_rate
    return {
        "clean_table_rate": round(clean_table_rate, 4),
        "markup_clean_rate": round(markup_clean_rate, 4),
        "numeric_parse_rate": round(numeric_parse_rate, 4),
        "total_nonempty": total_nonempty,
        "dirty_cells": dirty_cells,
        "numeric_like_total": numeric_like_total,
        "numeric_like_parsed": numeric_like_parsed,
        "dirty_samples": dirty_samples,
        "unparsed_numeric_samples": unparsed_numeric_samples,
    }


def _read_bare_artifact_bytes(path: Path, kind: str, max_bytes: int = 2_000_000) -> int:
    """Measure raw UTF-8 text size an agent without MCP would need to read."""
    if kind == "pmc_jats":
        return path.stat().st_size
    if kind == "arxiv_pdf":
        return min(path.stat().st_size, max_bytes)
    total = 0
    try:
        with tarfile.open(path, "r:*") as tf:
            for member in sorted(tf.getmembers(), key=lambda m: m.name):
                if not member.isfile():
                    continue
                if (kind == "arxiv_latex" and member.name.endswith((".tex", ".ltx"))) or (
                    kind == "github_repo"
                    and member.name.endswith((".py", ".md", ".toml", ".txt", ".yml", ".yaml"))
                ):
                    total += member.size
    except tarfile.TarError:
        return min(path.stat().st_size, max_bytes)
    return max(total, 1)


def _evaluate_ingest(
    artifacts: list[dict[str, Any]],
    cache_dir: Path,
    failures: list[dict[str, Any]],
) -> tuple[float, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Run real ``ingest_bundle`` + ``extract_targets`` on arXiv LaTeX, arXiv PDF & PMC JATS."""
    from manusift_core.api import extract_targets, ingest_bundle

    paper_arts = [a for a in artifacts if a["kind"] in ("arxiv_latex", "arxiv_pdf", "pmc_jats")]
    if not paper_arts:
        return 0.0, [], [], []

    scores: list[float] = []
    details: list[dict[str, Any]] = []
    sample_tables: list[dict[str, Any]] = []
    sample_equations: list[dict[str, Any]] = []
    per_paper_pts = 25.0 / float(len(paper_arts))

    for art in paper_arts:
        art_id = str(art["id"])
        kind = str(art["kind"])
        path = cache_dir / str(art["filename"])
        gt = dict(art.get("ground_truth") or {})
        try:
            if kind == "arxiv_latex":
                ing = ingest_bundle(latex_path=str(path), check_prompt_injection=False)
            elif kind == "arxiv_pdf":
                ing = ingest_bundle(pdf_path=str(path), check_prompt_injection=True)
            else:
                ing = ingest_bundle(jats_path=str(path), check_prompt_injection=False)
            doc_dict = ing["doc"]
            targets = extract_targets(doc_dict)
            summary = targets["summary"]
            actual_tables = int(summary.get("table_count", 0))
            actual_eqs = int(summary.get("equation_count", 0))

            for tbl in doc_dict.get("tables") or ():
                if len(tbl.get("rows") or ()) >= 2 and len(tbl.get("headers") or ()) >= 2:
                    sample_tables.append(tbl)
            for eq in targets.get("equations") or ():
                if eq.get("clean_latex") or eq.get("raw_latex") or eq.get("latex"):
                    sample_equations.append({"paper_id": art_id, **eq})

            min_tables = int(gt.get("min_tables", 0))
            table_recall = 1.0 if min_tables == 0 else min(1.0, actual_tables / float(min_tables))
            if table_recall < 1.0:
                cluster_name = (
                    "ingest_pdf_table_recall_gap"
                    if kind == "arxiv_pdf"
                    else "ingest_table_recall_gap"
                )
                failures.append(
                    {
                        "cluster": cluster_name,
                        "paper_id": art_id,
                        "root_cause": (
                            f"{kind} extracted {actual_tables} tables < expected min {min_tables}"
                        ),
                        "weight": (1.0 - table_recall) * 0.20 * per_paper_pts,
                    }
                )

            min_eqs = int(gt.get("min_equations", 0))
            eq_recall = 1.0 if min_eqs == 0 else min(1.0, actual_eqs / float(min_eqs))
            if eq_recall < 1.0:
                failures.append(
                    {
                        "cluster": "ingest_equation_recall_gap",
                        "paper_id": art_id,
                        "root_cause": (
                            f"{kind} extracted {actual_eqs} equations < expected min {min_eqs}"
                        ),
                        "weight": (1.0 - eq_recall) * 0.15 * per_paper_pts,
                    }
                )

            expected_cells = [str(c).strip() for c in gt.get("expected_cells") or ()]
            if expected_cells:
                all_cells = _collect_all_table_strings(doc_dict, targets)
                matched = [c for c in expected_cells if any(c in cell for cell in all_cells)]
                cell_recall = len(matched) / float(len(expected_cells))
                missed = [c for c in expected_cells if c not in matched]
                if missed:
                    failures.append(
                        {
                            "cluster": "ingest_cell_recall_gap",
                            "paper_id": art_id,
                            "root_cause": f"missed expected table cells: {missed}",
                            "weight": (1.0 - cell_recall) * 0.25 * per_paper_pts,
                        }
                    )
            else:
                cell_recall = 1.0

            expected_urls = [str(u).lower() for u in gt.get("expected_urls_contain") or ()]
            if expected_urls:
                extracted_urls = [
                    str(lk.get("url_or_path") or lk.get("url") or "").lower()
                    for lk in ing.get("artifact_links") or ()
                ]
                matched_u = [u for u in expected_urls if any(u in eu for eu in extracted_urls)]
                url_recall = len(matched_u) / float(len(expected_urls))
                missed_u = [u for u in expected_urls if u not in matched_u]
                if missed_u:
                    failures.append(
                        {
                            "cluster": "ingest_artifact_link_gap",
                            "paper_id": art_id,
                            "root_cause": f"missed expected artifact URLs: {missed_u}",
                            "weight": (1.0 - url_recall) * 0.10 * per_paper_pts,
                        }
                    )
            else:
                url_recall = 1.0

            hygiene = compute_clean_table_rate(doc_dict, targets)
            clean_table_rate = float(hygiene["clean_table_rate"])
            markup_clean_rate = float(hygiene["markup_clean_rate"])
            numeric_parse_rate = float(hygiene["numeric_parse_rate"])
            if int(hygiene["dirty_cells"]) > 0:
                failures.append(
                    {
                        "cluster": "ingest_latex_table_leakage",
                        "paper_id": art_id,
                        "root_cause": (
                            f"{hygiene['dirty_cells']}/{hygiene['total_nonempty']} table cells "
                            f"leaked raw LaTeX/TeX markup (samples={hygiene['dirty_samples'][:2]})"
                        ),
                        "weight": (1.0 - markup_clean_rate) * 0.60 * 0.20 * per_paper_pts,
                    }
                )
            if numeric_parse_rate < 1.0:
                failures.append(
                    {
                        "cluster": "ingest_numeric_cell_parse_gap",
                        "paper_id": art_id,
                        "root_cause": (
                            f"TargetTableCell parsed {hygiene['numeric_like_parsed']}/"
                            f"{hygiene['numeric_like_total']} numeric cells "
                            f"(missed={hygiene['unparsed_numeric_samples'][:3]})"
                        ),
                        "weight": (1.0 - numeric_parse_rate) * 0.40 * 0.20 * per_paper_pts,
                    }
                )

            art_score = 100.0 * (
                0.10 * 1.0  # zero crash
                + 0.20 * table_recall
                + 0.25 * cell_recall
                + 0.15 * eq_recall
                + 0.10 * url_recall
                + 0.20 * clean_table_rate
            )
            scores.append(art_score)
            details.append(
                {
                    "id": art_id,
                    "kind": kind,
                    "ok": True,
                    "score": round(art_score, 2),
                    "tables": actual_tables,
                    "equations": actual_eqs,
                    "table_recall": round(table_recall, 3),
                    "cell_recall": round(cell_recall, 3),
                    "eq_recall": round(eq_recall, 3),
                    "url_recall": round(url_recall, 3),
                    "clean_table_rate": round(clean_table_rate, 3),
                    "markup_clean_rate": round(markup_clean_rate, 3),
                    "numeric_parse_rate": round(numeric_parse_rate, 3),
                }
            )
        except Exception as exc:  # noqa: BLE001
            scores.append(0.0)
            failures.append(
                {
                    "cluster": "ingest_crash",
                    "paper_id": art_id,
                    "root_cause": f"{type(exc).__name__}: {exc}",
                    "weight": per_paper_pts,
                }
            )
            details.append(
                {"id": art_id, "kind": kind, "ok": False, "score": 0.0, "error": str(exc)}
            )

    avg = sum(scores) / float(len(scores))
    return _clamp100(avg), details, sample_tables, sample_equations


def _extract_repo_root(unpack_dir: Path) -> Path:
    entries = sorted(p for p in unpack_dir.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return unpack_dir


def _collect_audit_imports(audit: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in (
        "imports",
        "undeclared_imports",
        "undeclared_python_imports",
        "declared_python_deps",
        "third_party_imports",
        "detected_imports",
    ):
        raw = audit.get(key)
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str):
                    names.add(item.split(".")[0].split("=")[0].split(">")[0].split("<")[0].strip())
                elif isinstance(item, dict) and item.get("module"):
                    names.add(str(item["module"]).split(".")[0].strip())
    dep_info = audit.get("dependencies")
    if isinstance(dep_info, dict):
        for v in dep_info.values():
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        names.add(item.split(".")[0].strip())
    return names


def _extract_setup_py_install_requires(setup_py: Path) -> list[str]:
    """Statically parse ``install_requires=[...]`` literals from ``setup.py`` via AST."""
    try:
        tree = ast.parse(setup_py.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    reqs: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "install_requires":
                    try:
                        val = ast.literal_eval(kw.value)
                    except (ValueError, SyntaxError):
                        val = None
                    if isinstance(val, (list, tuple)):
                        for item in val:
                            s = str(item).strip()
                            if s:
                                reqs.append(s)
    return reqs


def synthesize_repo_requirements(repo_dir: Path, audit: dict[str, Any]) -> tuple[str, str]:
    """Synthesize real requirements strictly from repo manifests or AST-detected imports."""
    # 1. requirements.txt if present and non-empty
    req_file = repo_dir / "requirements.txt"
    if req_file.is_file():
        lines = [
            ln.split("#", 1)[0].strip()
            for ln in req_file.read_text(encoding="utf-8", errors="replace").splitlines()
        ]
        cleaned = [ln for ln in lines if ln and not ln.startswith(("-", "--"))]
        if cleaned:
            return "\n".join(cleaned) + "\n", "requirements.txt"

    # 2. pyproject.toml dependencies if present and non-empty
    pyproject = repo_dir / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
        except (OSError, tomllib.TOMLDecodeError, ValueError):
            data = {}
        deps: list[str] = []
        for dep in (data.get("project") or {}).get("dependencies") or ():
            s = str(dep).strip()
            if s:
                deps.append(s)
        if not deps:
            poetry_deps = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
            if isinstance(poetry_deps, dict):
                for pkg in sorted(poetry_deps):
                    if str(pkg).lower() != "python":
                        deps.append(str(pkg))
        if deps:
            return "\n".join(deps) + "\n", "pyproject.toml"

    # 3. setup.py install_requires if present and non-empty
    setup_py = repo_dir / "setup.py"
    if setup_py.is_file():
        setup_reqs = _extract_setup_py_install_requires(setup_py)
        if setup_reqs:
            return "\n".join(setup_reqs) + "\n", "setup.py"

    # 4. Fallback: audit_repository detected third-party Python imports mapped to real PyPI names
    detected_raw = sorted(
        set(audit.get("declared_python_deps") or ())
        | set(audit.get("undeclared_python_imports") or ())
    )
    mapped: list[str] = []
    seen: set[str] = set()
    for mod in detected_raw:
        root = str(mod).split(".")[0].strip()
        if not root or root in _PY_STDLIB or root.lower() in _BUILD_ONLY_IMPORTS:
            continue
        pypi_name = IMPORT_TO_PYPI.get(root) or IMPORT_TO_PYPI.get(root.lower()) or root
        key = pypi_name.lower()
        if key not in seen:
            seen.add(key)
            mapped.append(pypi_name)
    return ("\n".join(mapped) + "\n" if mapped else ""), "audit_ast_imports"


def _evaluate_repo_and_env(
    artifacts: list[dict[str, Any]],
    cache_dir: Path,
    failures: list[dict[str, Any]],
) -> tuple[float, list[dict[str, Any]], Path | None]:
    """Audit real pinned GitHub repos and run real synthesized-req time-travel ``uv`` solves."""
    from manusift_core.api import audit_repository
    from manusift_primitives.cas import CasStore
    from manusift_sandbox import build_time_travel_env, plan_time_travel_env, safe_unpack_archive

    repo_arts = [a for a in artifacts if a["kind"] == "github_repo"]
    if not repo_arts:
        return 0.0, [], None

    scores: list[float] = []
    details: list[dict[str, Any]] = []
    first_repo_archive: Path | None = None
    per_repo_pts = 25.0 / float(len(repo_arts))

    with tempfile.TemporaryDirectory(prefix="ms_eval_repo_") as tmp_s:
        tmp_root = Path(tmp_s)
        cas = CasStore(tmp_root / "cas")
        for art in repo_arts:
            art_id = str(art["id"])
            archive_path = cache_dir / str(art["filename"])
            if first_repo_archive is None:
                first_repo_archive = archive_path
            gt = dict(art.get("ground_truth") or {})
            unpack_dir = tmp_root / f"unpack_{art_id}"
            unpack_dir.mkdir(parents=True, exist_ok=True)
            try:
                safe_unpack_archive(archive_path, unpack_dir)
                repo_dir = _extract_repo_root(unpack_dir)

                audit = audit_repository(str(repo_dir))
                found_imports = _collect_audit_imports(audit)
                expected_imports = [str(i) for i in gt.get("expected_imports") or ()]
                if expected_imports:
                    matched_imp = [i for i in expected_imports if i in found_imports]
                    import_recall = len(matched_imp) / float(len(expected_imports))
                    missed_imp = [i for i in expected_imports if i not in matched_imp]
                    if missed_imp:
                        failures.append(
                            {
                                "cluster": "repo_audit_import_gap",
                                "paper_id": art_id,
                                "root_cause": (
                                    f"audit_repository missed expected imports {missed_imp}"
                                ),
                                "weight": (1.0 - import_recall) * 0.25 * per_repo_pts,
                            }
                        )
                else:
                    import_recall = 1.0

                expected_files = [str(f) for f in gt.get("expected_files") or ()]
                if expected_files:
                    present_ok = sum(1 for f in expected_files if (repo_dir / f).is_file())
                    file_recall = present_ok / float(len(expected_files))
                else:
                    file_recall = 1.0

                # Static risk-flag & notebook-audit signal accuracy
                signal_checks: list[bool] = []
                found_flags = {str(f) for f in (audit.get("risk_flags") or ())}
                expected_flags = [str(f) for f in gt.get("expected_risk_flags") or ()]
                missed_flags: list[str] = []
                for flg in expected_flags:
                    hit = flg in found_flags
                    signal_checks.append(hit)
                    if not hit:
                        missed_flags.append(flg)
                has_ipynb = any(p.suffix.lower() == ".ipynb" for p in sorted(repo_dir.rglob("*")))
                if has_ipynb:
                    nb_audited = len(audit.get("notebook_audit") or ()) > 0
                    signal_checks.append(nb_audited)
                    if not nb_audited:
                        missed_flags.append("notebook_audit_missing")
                signal_recall = (
                    sum(1 for ok in signal_checks if ok) / float(len(signal_checks))
                    if signal_checks
                    else 1.0
                )
                if signal_recall < 1.0:
                    failures.append(
                        {
                            "cluster": "repo_audit_signal_gap",
                            "paper_id": art_id,
                            "root_cause": f"audit_repository missed expected signals: {missed_flags}",
                            "weight": (1.0 - signal_recall) * 0.20 * per_repo_pts,
                        }
                    )

                commit_date = str(art.get("commit_date") or "2024-01-01")
                plan = plan_time_travel_env(
                    repo_dir,
                    repo_commit_date=commit_date,
                    detected_languages=["python"],
                )
                req_text, req_source = synthesize_repo_requirements(repo_dir, audit)
                if not req_text.strip():
                    solver_ok = False
                    solver_status = "empty_requirements"
                    solver_executed = False
                    anchor_date = (plan.get("time_travel_policy") or {}).get("anchor_date")
                else:
                    build_res = build_time_travel_env(
                        plan,
                        cas,
                        backend="uv",
                        execute_solver=True,
                        requirements_text=req_text,
                        timeout_s=45,
                    )
                    solver_status = str(
                        build_res.get("solver_status") or build_res.get("status") or ""
                    ).lower()
                    solver_executed = bool(build_res.get("solver_executed"))
                    solver_ok = bool(
                        build_res.get("ok")
                        and (
                            solver_executed
                            or solver_status in ("solved", "ok", "succeeded", "built")
                        )
                    )
                    anchor_date = build_res.get("anchor_date") or (
                        plan.get("time_travel_policy") or {}
                    ).get("anchor_date")

                if not solver_ok:
                    failures.append(
                        {
                            "cluster": "env_time_travel_solve_gap",
                            "paper_id": art_id,
                            "root_cause": (
                                f"uv time-travel solve status={solver_status or 'unknown'} "
                                f"for anchor={anchor_date} req_source={req_source} "
                                f"pkgs={req_text.splitlines()[:6]}"
                            ),
                            "weight": 0.25 * per_repo_pts,
                        }
                    )

                art_score = 100.0 * (
                    0.15 * 1.0  # audit zero crash
                    + 0.25 * import_recall
                    + 0.15 * file_recall
                    + 0.20 * signal_recall
                    + 0.25 * (1.0 if solver_ok else 0.0)
                )
                scores.append(art_score)
                details.append(
                    {
                        "id": art_id,
                        "ok": True,
                        "score": round(art_score, 2),
                        "import_recall": round(import_recall, 3),
                        "file_recall": round(file_recall, 3),
                        "signal_recall": round(signal_recall, 3),
                        "req_source": req_source,
                        "req_count": len([ln for ln in req_text.splitlines() if ln.strip()]),
                        "solver_ok": solver_ok,
                        "solver_status": solver_status,
                        "solver_executed": solver_executed,
                        "anchor_date": anchor_date,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                scores.append(0.0)
                failures.append(
                    {
                        "cluster": "repo_env_crash",
                        "paper_id": art_id,
                        "root_cause": f"{type(exc).__name__}: {exc}",
                        "weight": per_repo_pts,
                    }
                )
                details.append({"id": art_id, "ok": False, "score": 0.0, "error": str(exc)})

    avg = sum(scores) / float(len(scores))
    return _clamp100(avg), details, first_repo_archive


def _evaluate_verify(
    sample_tables: list[dict[str, Any]],
    sample_equations: list[dict[str, Any]],
    failures: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    """Run 5 core verifiers + real corpus equation SymPy parse yield (up to 20 equations)."""
    from manusift_core.api import (
        diff_paper_vs_reproduced_table,
        verify_equations,
        verify_formal_proof,
    )
    from manusift_primitives.cas import CasStore
    from manusift_primitives.stats_math import t_sf_two_tailed
    from manusift_sandbox import export_cas_bundle, verify_offline_replay_crate

    checks: dict[str, Any] = {}
    core_weight_pts = 0.12 * 20.0  # 2.4 composite pts per core check (5 * 12% = 60% of verify)

    # 1. Table diff (exact match + perturbed negative detection) on a real extracted table
    table_diff_ok = False
    try:
        if sample_tables:
            tbl = sample_tables[0]
            headers = list(tbl.get("headers") or ())
            rows = [list(r) for r in (tbl.get("rows") or ())[:5]]
            exact = diff_paper_vs_reproduced_table(
                {"headers": headers, "rows": rows},
                {"headers": headers, "rows": rows},
            )
            exact_pass = (
                int(exact.get("mismatched_cells", 1)) == 0
                and float(exact.get("pass_rate", 0.0)) >= 0.999
            )

            pert_rows = [list(r) for r in rows]
            perturbed = False
            for r in pert_rows:
                for idx, cell in enumerate(r):
                    try:
                        val = float(str(cell).strip().replace("%", ""))
                        r[idx] = f"{val + 5.0:.4f}"
                        perturbed = True
                        break
                    except ValueError:
                        continue
                if perturbed:
                    break
            if perturbed:
                neg = diff_paper_vs_reproduced_table(
                    {"headers": headers, "rows": rows},
                    {"headers": headers, "rows": pert_rows},
                )
                neg_caught = (
                    int(neg.get("mismatched_cells", 0)) > 0
                    or float(neg.get("pass_rate", 1.0)) < 1.0
                )
                table_diff_ok = exact_pass and neg_caught
            else:
                table_diff_ok = exact_pass
    except Exception as exc:  # noqa: BLE001
        failures.append(
            {
                "cluster": "verify_table_diff_failure",
                "paper_id": "verify_suite",
                "root_cause": f"{type(exc).__name__}: {exc}",
                "weight": core_weight_pts,
            }
        )
    checks["table_numeric_diff"] = table_diff_ok
    if not table_diff_ok:
        failures.append(
            {
                "cluster": "verify_table_diff_failure",
                "paper_id": "verify_suite",
                "root_cause": "table_numeric_diff failed exact-match or perturbed detection on real table",
                "weight": core_weight_pts,
            }
        )

    # 2. Statistical recomputation (pure-stdlib exact t-test p-value)
    stat_ok = False
    try:
        p_val = t_sf_two_tailed(2.0, 20.0)
        stat_ok = 0.055 < p_val < 0.062
    except Exception:  # noqa: BLE001
        stat_ok = False
    checks["stat_recompute"] = stat_ok
    if not stat_ok:
        failures.append(
            {
                "cluster": "verify_stat_recompute_failure",
                "paper_id": "verify_suite",
                "root_cause": "t_sf_two_tailed(2.0, 20.0) outside expected bounds",
                "weight": core_weight_pts,
            }
        )

    # 3. Symbolic/dimensional equation verification (SymPy + Pint)
    eq_ok = False
    try:
        eq_res = verify_equations(
            [{"id": "eq_eval_newton", "lhs": "F", "rhs": "m * a"}],
            checks=[{"kind": "dimensional", "lhs": "F", "rhs": "m * a"}],
            symbol_units={"F": "N", "m": "kg", "a": "m / s**2"},
        )
        summary_eq = eq_res.get("summary") or {}
        eq_ok = (
            str(eq_res.get("status") or "") == "reproduced_exact"
            and int(summary_eq.get("passed", 0)) >= 1
            and int(summary_eq.get("discrepant", 1)) == 0
        )
    except Exception as exc:  # noqa: BLE001
        failures.append(
            {
                "cluster": "verify_equation_sympy_pint_failure",
                "paper_id": "verify_suite",
                "root_cause": f"{type(exc).__name__}: {exc}",
                "weight": core_weight_pts,
            }
        )
    checks["equation_symbolic_dim"] = eq_ok
    if not eq_ok:
        failures.append(
            {
                "cluster": "verify_equation_sympy_pint_failure",
                "paper_id": "verify_suite",
                "root_cause": "verify_equations dimensional check failed or returned error",
                "weight": core_weight_pts,
            }
        )

    # 4. Formal proof static audit (Lean 4 clean vs sorry)
    formal_ok = False
    try:
        with tempfile.TemporaryDirectory(prefix="ms_eval_lean_") as tmp_s:
            clean_dir = Path(tmp_s) / "clean"
            sorry_dir = Path(tmp_s) / "sorry"
            clean_dir.mkdir()
            sorry_dir.mkdir()
            (clean_dir / "Proof.lean").write_text(
                "theorem add_zero_r (n : Nat) : n + 0 = n := rfl\n",
                encoding="utf-8",
            )
            (sorry_dir / "Proof.lean").write_text(
                "theorem bad_thm (n : Nat) : n = n + 1 := by sorry\n",
                encoding="utf-8",
            )
            clean_res = verify_formal_proof(str(clean_dir), prover="lean4", run_kernel=False)
            sorry_res = verify_formal_proof(str(sorry_dir), prover="lean4", run_kernel=False)
            clean_pass = not bool(clean_res.get("sorries") or clean_res.get("sorry_count"))
            sorry_caught = bool(
                sorry_res.get("sorry_count", 0) > 0
                or sorry_res.get("sorries")
                or sorry_res.get("error_code") == "E_VERIFY_PROOF_SORRY_OR_AXIOM"
                or not sorry_res.get("ok", True)
            )
            formal_ok = clean_pass and sorry_caught
    except Exception as exc:  # noqa: BLE001
        failures.append(
            {
                "cluster": "verify_formal_proof_failure",
                "paper_id": "verify_suite",
                "root_cause": f"{type(exc).__name__}: {exc}",
                "weight": core_weight_pts,
            }
        )
    checks["formal_proof_check"] = formal_ok
    if not formal_ok:
        failures.append(
            {
                "cluster": "verify_formal_proof_failure",
                "paper_id": "verify_suite",
                "root_cause": "verify_formal_proof did not distinguish clean Lean 4 vs sorry",
                "weight": core_weight_pts,
            }
        )

    # 5. RO-Crate export + offline cryptographic tamper detection
    replay_ok = False
    try:
        with tempfile.TemporaryDirectory(prefix="ms_eval_crate_") as tmp_s:
            tmp_root = Path(tmp_s)
            cas = CasStore(tmp_root / "cas")
            export_root = tmp_root / "exports"
            export_root.mkdir()
            blob_res = cas.put_bytes(b"deterministic replay payload\n")
            blob_sha = str(blob_res[0] if isinstance(blob_res, tuple) else blob_res.sha256)
            exp = export_cas_bundle(
                cas,
                export_root,
                "crate_001",
                export_format="ro_crate",
                sha256=blob_sha,
                bundle_meta={"bundle_id": "bndl_eval", "title": "Eval Bundle"},
                ledger={"ledger_id": "ledg_eval", "achieved_tier": "L1"},
            )
            crate_dir = Path(exp.get("export_path") or (export_root / "crate_001"))
            intact = verify_offline_replay_crate(crate_dir, verify_bco=False)
            intact_pass = bool(intact.get("ok") or intact.get("valid"))

            target_file = next(
                (p for p in sorted(crate_dir.rglob("*")) if p.is_file() and p.name != "bco.json"),
                None,
            )
            tamper_caught = False
            if target_file is not None:
                orig = target_file.read_bytes()
                target_file.write_bytes(orig + b"\x00")
                tampered = verify_offline_replay_crate(crate_dir, verify_bco=False)
                tamper_caught = not bool(tampered.get("ok") or tampered.get("valid"))
            replay_ok = intact_pass and tamper_caught
    except Exception as exc:  # noqa: BLE001
        failures.append(
            {
                "cluster": "verify_offline_replay_failure",
                "paper_id": "verify_suite",
                "root_cause": f"{type(exc).__name__}: {exc}",
                "weight": core_weight_pts,
            }
        )
    checks["offline_replay_crate"] = replay_ok
    if not replay_ok:
        failures.append(
            {
                "cluster": "verify_offline_replay_failure",
                "paper_id": "verify_suite",
                "root_cause": "RO-Crate export or offline tamper detection failed",
                "weight": core_weight_pts,
            }
        )

    # 6. Real Corpus Equation SymPy Parse Yield (40% of verify_score = 8.0 composite pts)
    eq_with_equals = [
        eq
        for eq in sample_equations
        if "=" in str(eq.get("clean_latex") or eq.get("raw_latex") or eq.get("latex") or "")
    ]
    eq_batch = (eq_with_equals if eq_with_equals else sample_equations)[:CORPUS_EQUATION_SAMPLE_CAP]
    corpus_eq_parsed = 0
    corpus_eq_total = len(eq_batch)
    unparseable_statuses = {
        "unverifiable_parse_error",
        "unverifiable_missing_equation",
        "unverifiable_missing_dep",
    }
    sample_eq_errors: list[str] = []
    failing_paper_ids: list[str] = []
    if eq_batch:
        try:
            corpus_res = verify_equations(eq_batch)
            for src_eq, res_item in zip(eq_batch, corpus_res.get("results") or (), strict=False):
                st = str(res_item.get("status") or "")
                if st and st not in unparseable_statuses:
                    corpus_eq_parsed += 1
                else:
                    pid = str(src_eq.get("paper_id") or "corpus")
                    if pid not in failing_paper_ids:
                        failing_paper_ids.append(pid)
                    eq_chk = (res_item.get("checks") or {}).get("equivalence") or {}
                    err_txt = str(eq_chk.get("error") or st)[:100]
                    if err_txt and len(sample_eq_errors) < 3 and err_txt not in sample_eq_errors:
                        sample_eq_errors.append(err_txt)
        except Exception as exc:  # noqa: BLE001
            sample_eq_errors.append(f"{type(exc).__name__}: {exc}")

    corpus_eq_yield = corpus_eq_parsed / float(corpus_eq_total) if corpus_eq_total > 0 else 0.0
    checks["corpus_equation_parse_yield"] = {
        "parsed": corpus_eq_parsed,
        "total": corpus_eq_total,
        "rate": round(corpus_eq_yield, 4),
    }
    if corpus_eq_yield < 1.0:
        failures.append(
            {
                "cluster": "verify_corpus_equation_parse_gap",
                "paper_id": ",".join(sorted(failing_paper_ids)[:3]) or "verify_suite",
                "root_cause": (
                    f"verify_equations parsed {corpus_eq_parsed}/{corpus_eq_total} "
                    f"({corpus_eq_yield * 100:.1f}%) real corpus equations "
                    f"(sample_errors={sample_eq_errors[:2]})"
                ),
                "weight": (1.0 - corpus_eq_yield) * 0.40 * 20.0,
            }
        )

    core_passed = sum(
        1
        for k in (
            "table_numeric_diff",
            "stat_recompute",
            "equation_symbolic_dim",
            "formal_proof_check",
            "offline_replay_crate",
        )
        if checks[k]
    )
    score = _clamp100(100.0 * (0.60 * (core_passed / 5.0) + 0.40 * corpus_eq_yield))
    return score, checks


def compute_efficiency_score(
    *,
    token_reduction_pct: float,
    schema_tokens: int,
    cold_boot_ms: float,
    cache_hit_rate: float,
    cached_rpc_ms: float,
    stdio_clean_framing: bool,
    tool_count: int,
) -> tuple[float, dict[str, float]]:
    """Continuous non-saturating efficiency scorer (0.0-100.0)."""
    tok_score = (
        max(0.0, min(1.0, float(token_reduction_pct) / TOKEN_REDUCTION_TARGET_PCT))
        if token_reduction_pct > 0
        else 0.0
    )

    if schema_tokens <= SCHEMA_TOKEN_FULL_MARKS:
        schema_score = 1.0
    elif schema_tokens <= SCHEMA_TOKEN_TAPER_CAP:
        schema_score = 1.0 - 0.5 * (
            (schema_tokens - SCHEMA_TOKEN_FULL_MARKS)
            / float(SCHEMA_TOKEN_TAPER_CAP - SCHEMA_TOKEN_FULL_MARKS)
        )
    elif schema_tokens < SCHEMA_TOKEN_HARD_CAP:
        schema_score = 0.5 * (
            1.0
            - (schema_tokens - SCHEMA_TOKEN_TAPER_CAP)
            / float(SCHEMA_TOKEN_HARD_CAP - SCHEMA_TOKEN_TAPER_CAP)
        )
    else:
        schema_score = 0.0

    if cold_boot_ms <= COLD_BOOT_FULL_MARKS_MS:
        boot_score = 1.0
    elif cold_boot_ms >= COLD_BOOT_HARD_CAP_MS:
        boot_score = 0.0
    else:
        boot_score = 1.0 - (cold_boot_ms - COLD_BOOT_FULL_MARKS_MS) / (
            COLD_BOOT_HARD_CAP_MS - COLD_BOOT_FULL_MARKS_MS
        )

    if cached_rpc_ms <= CACHED_RPC_FULL_MARKS_MS:
        rpc_latency_score = 1.0
    elif cached_rpc_ms >= CACHED_RPC_ZERO_MARKS_MS:
        rpc_latency_score = 0.0
    else:
        rpc_latency_score = 1.0 - (cached_rpc_ms - CACHED_RPC_FULL_MARKS_MS) / (
            CACHED_RPC_ZERO_MARKS_MS - CACHED_RPC_FULL_MARKS_MS
        )

    cache_score = max(0.0, min(1.0, float(cache_hit_rate)))
    framing_score = 1.0 if stdio_clean_framing else 0.0
    ceil_score = 1.0 if tool_count <= TOOL_COUNT_CEILING else 0.0

    score = _clamp100(
        100.0
        * (
            0.35 * tok_score
            + 0.15 * schema_score
            + 0.15 * boot_score
            + 0.15 * cache_score
            + 0.10 * rpc_latency_score
            + 0.06 * framing_score
            + 0.04 * ceil_score
        )
    )
    breakdown = {
        "token_reduction_component": round(100.0 * tok_score, 2),
        "schema_compactness_component": round(100.0 * schema_score, 2),
        "cold_boot_component": round(100.0 * boot_score, 2),
        "cache_hit_component": round(100.0 * cache_score, 2),
        "cached_rpc_latency_component": round(100.0 * rpc_latency_score, 2),
        "framing_component": round(100.0 * framing_score, 2),
        "ceiling_component": round(100.0 * ceil_score, 2),
    }
    return score, breakdown


def _measure_cold_boot_ms(repo_root: Path, trials: int = 3) -> float:
    """Measure median fresh-subprocess cold-boot import time of L3 ``manusift_mcp``."""
    samples: list[float] = []
    for _ in range(trials):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import time; t0=time.perf_counter(); import manusift_mcp; print((time.perf_counter()-t0)*1000.0)",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        try:
            samples.append(float(proc.stdout.strip().splitlines()[-1]))
        except (ValueError, IndexError):
            samples.append(999.0)
    return round(float(statistics.median(samples)), 2)


async def _measure_mcp_efficiency_async(
    repo_root: Path,
    paper_art: dict[str, Any],
    paper_path: Path,
    repo_archive: Path | None,
    failures: list[dict[str, Any]],
) -> dict[str, Any]:
    """Spawn real ``manusift-mcp --transport stdio`` and run paired A/B workflow."""
    from manusift_sandbox import safe_unpack_archive

    with tempfile.TemporaryDirectory(prefix="ms_eval_mcp_") as tmp_s:
        tmp_root = Path(tmp_s)
        workspace = tmp_root / "ws"
        repo_dir: Path | None = None
        if repo_archive is not None and repo_archive.is_file():
            unpack_dir = tmp_root / "repo"
            unpack_dir.mkdir()
            safe_unpack_archive(repo_archive, unpack_dir)
            repo_dir = _extract_repo_root(unpack_dir)

        uv_exe = shutil.which("uv")
        if uv_exe is not None:
            cmd = [
                uv_exe,
                "run",
                "--no-sync",
                "manusift-mcp",
                "--transport",
                "stdio",
                "--workspace",
                str(workspace),
            ]
        else:
            cmd = [
                sys.executable,
                "-m",
                "manusift_mcp.server",
                "--transport",
                "stdio",
                "--workspace",
                str(workspace),
            ]

        cold_boot_ms = _measure_cold_boot_ms(repo_root, trials=3)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(repo_root),
        )
        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            raise RuntimeError("MCP stdio subprocess failed to open standard pipes")

        stdio_clean_framing = True
        mcp_wire_bytes = 0
        schema_tokens = 0
        tool_count = 0
        cache_hits = 0
        cache_trials = 0
        cached_rpc_latencies_ms: list[float] = []
        req_id = 0

        async def _rpc(
            method: str,
            params: dict[str, Any] | None = None,
            *,
            record_cached_latency: bool = False,
        ) -> dict[str, Any]:
            nonlocal req_id, mcp_wire_bytes, stdio_clean_framing
            req_id += 1
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            wire = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
                "utf-8"
            )
            if proc.stdin is None or proc.stdout is None:
                raise RuntimeError("MCP stdio pipes closed unexpectedly")
            t0 = time.perf_counter()
            proc.stdin.write(wire)
            await proc.stdin.drain()
            raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=45.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if record_cached_latency:
                cached_rpc_latencies_ms.append(elapsed_ms)
            if not raw_line:
                stdio_clean_framing = False
                raise RuntimeError(f"EOF waiting for RPC response to {method}")
            try:
                parsed = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                stdio_clean_framing = False
                raise
            if parsed.get("jsonrpc") != "2.0" or parsed.get("id") != req_id:
                stdio_clean_framing = False
            mcp_wire_bytes += len(raw_line)
            return parsed

        try:
            await _rpc(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "manusift-eval-harness", "version": "1.0.0"},
                },
            )
            proc.stdin.write(
                (
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
                ).encode("utf-8")
            )
            await proc.stdin.drain()

            tools_resp = await _rpc("tools/list")
            tools = (tools_resp.get("result") or {}).get("tools") or []
            tool_count = len(tools)
            schema_tokens = _est_tokens(
                json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
            )

            ingest_arg_key = "jats_path" if paper_art["kind"] == "pmc_jats" else "path"
            r1 = await _rpc(
                "tools/call",
                {
                    "name": "paper_ingest",
                    "arguments": {
                        ingest_arg_key: str(paper_path),
                        "check_prompt_injection": False,
                    },
                },
            )
            s1 = ((r1.get("result") or {}).get("structuredContent") or {}).get("payload") or {}
            bundle_id = str(s1.get("bundle_id") or "")

            r2 = await _rpc(
                "tools/call",
                {
                    "name": "paper_ingest",
                    "arguments": {
                        ingest_arg_key: str(paper_path),
                        "check_prompt_injection": False,
                    },
                },
                record_cached_latency=True,
            )
            cache_trials += 1
            sc2 = (r2.get("result") or {}).get("structuredContent") or {}
            s2 = sc2.get("payload") or {}
            bt2 = sc2.get("budget_telemetry") or {}
            if (
                s2.get("parse_calls") == 0
                or bt2.get("parse_calls") == 0
                or bool(s2.get("cache_hit"))
                or bool(sc2.get("cache_hit"))
                or s2.get("cache_status") == "hit"
            ):
                cache_hits += 1

            if bundle_id:
                await _rpc(
                    "tools/call",
                    {"name": "bundle_inspect", "arguments": {"bundle_id": bundle_id}},
                    record_cached_latency=True,
                )
                await _rpc(
                    "tools/call",
                    {
                        "name": "bundle_query",
                        "arguments": {
                            "bundle_id": bundle_id,
                            "mode": "fts",
                            "query": "table",
                            "limit": 5,
                        },
                    },
                    record_cached_latency=True,
                )
                await _rpc(
                    "tools/call",
                    {"name": "ledger_report", "arguments": {"bundle_id": bundle_id}},
                    record_cached_latency=True,
                )

            if repo_dir is not None:
                await _rpc(
                    "tools/call",
                    {"name": "env_plan", "arguments": {"repo_path": str(repo_dir)}},
                )

            await _rpc(
                "tools/call",
                {
                    "name": "verify_run",
                    "arguments": {
                        "adapter": "stat_recompute",
                        "params": {"test": "t", "stat": 2.0, "df": 20.0, "reported_p": 0.059},
                    },
                },
            )
        finally:
            with contextlib.suppress(Exception):
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()

        bare_bytes = _read_bare_artifact_bytes(paper_path, str(paper_art["kind"]))
        if repo_archive is not None and repo_archive.is_file():
            bare_bytes += _read_bare_artifact_bytes(repo_archive, "github_repo")
        bare_wire_tokens = _est_tokens(b"x" * bare_bytes)
        mcp_wire_tokens = _est_tokens(b"x" * mcp_wire_bytes)
        token_reduction_pct = (
            round(100.0 * (1.0 - (mcp_wire_tokens / float(bare_wire_tokens))), 2)
            if bare_wire_tokens > 0
            else 0.0
        )
        cache_rate = cache_hits / float(cache_trials) if cache_trials > 0 else 0.0
        cached_rpc_ms = (
            round(float(statistics.median(cached_rpc_latencies_ms)), 2)
            if cached_rpc_latencies_ms
            else 999.0
        )

        eff_score, breakdown = compute_efficiency_score(
            token_reduction_pct=token_reduction_pct,
            schema_tokens=schema_tokens,
            cold_boot_ms=cold_boot_ms,
            cache_hit_rate=cache_rate,
            cached_rpc_ms=cached_rpc_ms,
            stdio_clean_framing=stdio_clean_framing,
            tool_count=tool_count,
        )

        # Emit concrete recoverable efficiency headroom clusters
        tok_gap = (1.0 - breakdown["token_reduction_component"] / 100.0) * 0.35 * 30.0
        if tok_gap >= 0.25:
            failures.append(
                {
                    "cluster": "efficiency_token_compression_headroom",
                    "paper_id": str(paper_art["id"]),
                    "root_cause": (
                        f"MCP wire token reduction {token_reduction_pct:.2f}% < "
                        f"{TOKEN_REDUCTION_TARGET_PCT:.0f}% target "
                        f"(mcp={mcp_wire_tokens} vs bare={bare_wire_tokens} tokens)"
                    ),
                    "weight": tok_gap,
                }
            )
        schema_gap = (1.0 - breakdown["schema_compactness_component"] / 100.0) * 0.15 * 30.0
        if schema_gap >= 0.25:
            failures.append(
                {
                    "cluster": "efficiency_schema_bloat",
                    "paper_id": "mcp_server",
                    "root_cause": (
                        f"MCP tool schema is {schema_tokens} tokens "
                        f"(> {SCHEMA_TOKEN_FULL_MARKS} full-marks target)"
                    ),
                    "weight": schema_gap,
                }
            )
        boot_gap = (1.0 - breakdown["cold_boot_component"] / 100.0) * 0.15 * 30.0
        if boot_gap >= 0.25:
            failures.append(
                {
                    "cluster": "efficiency_cold_boot_latency",
                    "paper_id": "mcp_server",
                    "root_cause": (
                        f"L3 cold boot {cold_boot_ms:.2f} ms > {COLD_BOOT_FULL_MARKS_MS:.0f} ms target"
                    ),
                    "weight": boot_gap,
                }
            )
        rpc_gap = (1.0 - breakdown["cached_rpc_latency_component"] / 100.0) * 0.10 * 30.0
        if rpc_gap >= 0.25:
            failures.append(
                {
                    "cluster": "efficiency_cached_rpc_latency",
                    "paper_id": "mcp_server",
                    "root_cause": (
                        f"Median cached RPC latency {cached_rpc_ms:.2f} ms > "
                        f"{CACHED_RPC_FULL_MARKS_MS:.0f} ms target"
                    ),
                    "weight": rpc_gap,
                }
            )

        return {
            "efficiency_score": eff_score,
            "bare_wire_tokens": bare_wire_tokens,
            "mcp_wire_tokens": mcp_wire_tokens,
            "token_reduction_pct": token_reduction_pct,
            "cache_hit_parse_calls_zero_rate": round(cache_rate, 3),
            "cold_boot_ms": cold_boot_ms,
            "cached_rpc_ms": cached_rpc_ms,
            "schema_tokens": schema_tokens,
            "tool_count": tool_count,
            "stdio_clean_framing": stdio_clean_framing,
            "component_scores": breakdown,
        }


def _run_ci_gates(repo_root: Path) -> tuple[bool, list[dict[str, Any]]]:
    uv_exe = shutil.which("uv") or "uv"
    commands = [
        ("uv_lock_check", [uv_exe, "lock", "--check"]),
        ("ruff_check", [uv_exe, "run", "--no-sync", "ruff", "check", "."]),
        ("ruff_format", [uv_exe, "run", "--no-sync", "ruff", "format", "--check", "."]),
        (
            "check_architecture",
            [uv_exe, "run", "--no-sync", "python", "scripts/lint/check_architecture.py"],
        ),
        (
            "check_docs_sync",
            [uv_exe, "run", "--no-sync", "python", "scripts/lint/check_docs_sync.py"],
        ),
        ("pytest", [uv_exe, "run", "--no-sync", "pytest", "-q"]),
    ]
    results: list[dict[str, Any]] = []
    all_ok = True
    for name, argv in commands:
        proc = subprocess.run(
            argv,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        ok = proc.returncode == 0
        if not ok:
            all_ok = False
        results.append(
            {
                "gate": name,
                "ok": ok,
                "returncode": proc.returncode,
            }
        )
    return all_ok, results


def _aggregate_failure_clusters(failures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "cluster": "",
            "count": 0,
            "recoverable_points": 0.0,
            "paper_ids": [],
            "sample_causes": [],
        }
    )
    for item in failures:
        cname = str(item["cluster"])
        bucket = grouped[cname]
        bucket["cluster"] = cname
        bucket["count"] += 1
        bucket["recoverable_points"] += float(item.get("weight", 0.0))
        pid = str(item.get("paper_id") or "")
        if pid and pid not in bucket["paper_ids"]:
            bucket["paper_ids"].append(pid)
        cause = str(item.get("root_cause") or "")
        if cause and len(bucket["sample_causes"]) < 3 and cause not in bucket["sample_causes"]:
            bucket["sample_causes"].append(cause)
    out = []
    for bucket in grouped.values():
        bucket["recoverable_points"] = round(bucket["recoverable_points"], 2)
        bucket["paper_ids"].sort()
        out.append(bucket)
    out.sort(key=lambda b: (-b["recoverable_points"], b["cluster"]))
    return out


def sanitize_holdout_report(report: dict[str, Any]) -> dict[str, Any]:
    """Strip all per-artifact identifiers, failures, and raw snippets for holdout output."""
    eff = dict(report.get("efficiency_metrics") or {})
    return {
        "split": "holdout",
        "summary_only": True,
        "gates_ok": bool(report.get("gates_ok", False)),
        "composite_score": float(report.get("composite_score", 0.0)),
        "subscores": dict(report.get("subscores") or {}),
        "efficiency_metrics": {
            "token_reduction_pct": eff.get("token_reduction_pct"),
            "cache_hit_parse_calls_zero_rate": eff.get("cache_hit_parse_calls_zero_rate"),
            "cold_boot_ms": eff.get("cold_boot_ms"),
            "cached_rpc_ms": eff.get("cached_rpc_ms"),
            "schema_tokens": eff.get("schema_tokens"),
            "tool_count": eff.get("tool_count"),
            "stdio_clean_framing": eff.get("stdio_clean_framing"),
        },
        "gate_results": list(report.get("gate_results") or ()),
    }


def run_benchmark(
    repo_root: Path,
    *,
    split: str,
    summary_only: bool = False,
    skip_ci_gates: bool = False,
) -> dict[str, Any]:
    # 1. Auto-verify / auto-fetch corpus SHA-256 presence
    verify = fetch_corpus.fetch_or_verify_split(repo_root, split, verify_only=True)
    if not verify["ok"]:
        fetch_res = fetch_corpus.fetch_or_verify_split(repo_root, split, verify_only=False)
        if not fetch_res["ok"]:
            raise RuntimeError(f"Corpus verification/fetch failed for split={split}")

    manifest_path, cache_dir = fetch_corpus._manifest_and_cache(repo_root, split)
    manifest = fetch_corpus.load_manifest(manifest_path)
    artifacts: list[dict[str, Any]] = list(manifest["artifacts"])

    failures: list[dict[str, Any]] = []
    ingest_score, ingest_details, sample_tables, sample_equations = _evaluate_ingest(
        artifacts, cache_dir, failures
    )
    repo_env_score, repo_details, first_repo_archive = _evaluate_repo_and_env(
        artifacts, cache_dir, failures
    )
    verify_score, verify_checks = _evaluate_verify(sample_tables, sample_equations, failures)

    paper_arts = [a for a in artifacts if a["kind"] in ("arxiv_latex", "pmc_jats", "arxiv_pdf")]
    primary_paper = paper_arts[0]
    primary_paper_path = cache_dir / str(primary_paper["filename"])
    eff_metrics = asyncio.run(
        _measure_mcp_efficiency_async(
            repo_root, primary_paper, primary_paper_path, first_repo_archive, failures
        )
    )
    efficiency_score = float(eff_metrics["efficiency_score"])

    # Hard CI gates
    if skip_ci_gates:
        ci_ok, gate_results = True, [{"gate": "ci_gates", "ok": True, "skipped": True}]
    else:
        ci_ok, gate_results = _run_ci_gates(repo_root)

    ceiling_ok = int(eff_metrics["tool_count"]) <= TOOL_COUNT_CEILING
    boot_ok = float(eff_metrics["cold_boot_ms"]) < COLD_BOOT_HARD_CAP_MS
    gates_ok = ci_ok and ceiling_ok and boot_ok

    raw_composite = (
        WEIGHTS["ingest_score"] * ingest_score
        + WEIGHTS["repo_and_env_score"] * repo_env_score
        + WEIGHTS["verify_score"] * verify_score
        + WEIGHTS["efficiency_score"] * efficiency_score
    )
    composite_score = round(raw_composite, 2) if gates_ok else 0.0

    report: dict[str, Any] = {
        "split": split,
        "summary_only": bool(summary_only or split == "holdout"),
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "gates_ok": gates_ok,
        "composite_score": composite_score,
        "raw_composite_score": round(raw_composite, 2),
        "subscores": {
            "ingest_score": ingest_score,
            "repo_and_env_score": repo_env_score,
            "verify_score": verify_score,
            "efficiency_score": efficiency_score,
        },
        "verify_checks": verify_checks,
        "efficiency_metrics": eff_metrics,
        "gate_results": gate_results,
        "top_failure_clusters": _aggregate_failure_clusters(failures),
        "per_artifact": ingest_details + repo_details,
    }
    if split == "holdout" or summary_only:
        return sanitize_holdout_report(report)
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic real-paper benchmark & paired A/B harness scorer for ManuSift."
    )
    parser.add_argument("--repo-root", type=Path, default=_default_repo_root())
    parser.add_argument("--split", choices=("dev", "holdout"), required=True)
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--skip-ci-gates", action="store_true")
    parser.add_argument("--json", action="store_true", dest="emit_json")
    parser.add_argument("--output", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    report = run_benchmark(
        args.repo_root.resolve(),
        split=args.split,
        summary_only=bool(args.summary_only or args.split == "holdout"),
        skip_ci_gates=args.skip_ci_gates,
    )
    rendered = json.dumps(report, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    if args.emit_json:
        print(rendered)
    else:
        sub = report["subscores"]
        print(
            f"split={report['split']} gates_ok={report['gates_ok']} "
            f"composite={report['composite_score']:.2f} "
            f"(ingest={sub['ingest_score']:.2f}, repo_env={sub['repo_and_env_score']:.2f}, "
            f"verify={sub['verify_score']:.2f}, efficiency={sub['efficiency_score']:.2f})"
        )
        clusters = report.get("top_failure_clusters") or []
        if clusters:
            print("Top failure clusters:")
            for cl in clusters[:5]:
                print(
                    f"  - {cl['cluster']} (count={cl['count']}, "
                    f"recoverable={cl['recoverable_points']:.2f} pts, papers={cl['paper_ids']})"
                )
    return 0 if report["gates_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
