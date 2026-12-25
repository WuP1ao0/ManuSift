"""Deterministic real-paper benchmark & paired A/B harness scorer for ManuSift v0.4.

Measures 4 objective sub-scores (0.0-100.0) over pinned public OA Dev or Holdout splits:
- ``ingest_score`` (25%): real arXiv LaTeX & PMC JATS XML ingest + target extraction recall
- ``repo_and_env_score`` (25%): real pinned GitHub repo audit + time-travel env solve
- ``verify_score`` (20%): real table diff, stat recompute, SymPy/Pint, Lean 4, RO-Crate replay
- ``efficiency_score`` (30%): paired A/B bare-vs-MCP stdio wire tokens, cache hit, cold boot, schema

Hard CI gates (unless ``--skip-ci-gates``), ``tool_count <= 15``, and ``cold_boot_ms < 250``
gate ``gates_ok``; any failure forces ``composite_score = 0.0``.
Holdout splits ALWAYS default to ``--summary-only`` redacting per-artifact details.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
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
COLD_BOOT_FULL_MARKS_MS = 50.0
SCHEMA_TOKEN_HARD_CAP = 3500
TOOL_COUNT_CEILING = 15


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _est_tokens(data: str | bytes) -> int:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return math.ceil(len(raw) / 4.0)


def _clamp100(val: float) -> float:
    return round(max(0.0, min(100.0, float(val))), 2)


def _norm_num_str(val: str) -> str:
    s = str(val).strip().replace(",", "").replace("%", "")
    return s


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


def _read_bare_artifact_bytes(path: Path, kind: str, max_bytes: int = 2_000_000) -> int:
    """Measure raw UTF-8 text size an agent without MCP would need to read."""
    if kind == "pmc_jats":
        return path.stat().st_size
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
    """Run real ``ingest_bundle`` + ``extract_targets`` on arXiv & PMC papers."""
    from manusift_core.api import extract_targets, ingest_bundle

    paper_arts = [a for a in artifacts if a["kind"] in ("arxiv_latex", "pmc_jats")]
    if not paper_arts:
        return 0.0, [], [], []

    scores: list[float] = []
    details: list[dict[str, Any]] = []
    sample_tables: list[dict[str, Any]] = []
    sample_equations: list[dict[str, Any]] = []

    for art in paper_arts:
        art_id = str(art["id"])
        kind = str(art["kind"])
        path = cache_dir / str(art["filename"])
        gt = dict(art.get("ground_truth") or {})
        try:
            if kind == "arxiv_latex":
                ing = ingest_bundle(latex_path=str(path), check_prompt_injection=False)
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
                if eq.get("latex") or eq.get("raw_text"):
                    sample_equations.append(eq)

            min_tables = int(gt.get("min_tables", 0))
            table_recall = 1.0 if min_tables == 0 else min(1.0, actual_tables / float(min_tables))
            if table_recall < 1.0:
                failures.append(
                    {
                        "cluster": "ingest_table_recall_gap",
                        "paper_id": art_id,
                        "root_cause": (
                            f"{kind} extracted {actual_tables} tables < expected min {min_tables}"
                        ),
                        "weight": (1.0 - table_recall) * (0.25 * 25.0 / len(paper_arts)),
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
                        "weight": (1.0 - eq_recall) * (0.20 * 25.0 / len(paper_arts)),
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
                            "weight": (1.0 - cell_recall) * (0.30 * 25.0 / len(paper_arts)),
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
                            "weight": (1.0 - url_recall) * (0.10 * 25.0 / len(paper_arts)),
                        }
                    )
            else:
                url_recall = 1.0

            art_score = 100.0 * (
                0.15 * 1.0  # zero crash
                + 0.25 * table_recall
                + 0.30 * cell_recall
                + 0.20 * eq_recall
                + 0.10 * url_recall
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
                }
            )
        except Exception as exc:  # noqa: BLE001
            scores.append(0.0)
            failures.append(
                {
                    "cluster": "ingest_crash",
                    "paper_id": art_id,
                    "root_cause": f"{type(exc).__name__}: {exc}",
                    "weight": 25.0 / len(paper_arts),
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


def _evaluate_repo_and_env(
    artifacts: list[dict[str, Any]],
    cache_dir: Path,
    failures: list[dict[str, Any]],
) -> tuple[float, list[dict[str, Any]], Path | None]:
    """Audit real pinned GitHub repos and test time-travel ``uv pip compile``."""
    from manusift_core.api import audit_repository
    from manusift_primitives.cas import CasStore
    from manusift_sandbox import build_time_travel_env, plan_time_travel_env, safe_unpack_archive

    repo_arts = [a for a in artifacts if a["kind"] == "github_repo"]
    if not repo_arts:
        return 0.0, [], None

    scores: list[float] = []
    details: list[dict[str, Any]] = []
    first_repo_archive: Path | None = None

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
                                    f"audit_repository missed expected imports {missed_imp} "
                                    f"(found keys={sorted(audit.keys())[:8]})"
                                ),
                                "weight": (1.0 - import_recall) * (0.30 * 25.0 / len(repo_arts)),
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

                commit_date = str(art.get("commit_date") or "2024-01-01")
                plan = plan_time_travel_env(
                    repo_dir,
                    repo_commit_date=commit_date,
                    detected_languages=["python"],
                )
                req_text = "numpy\n"
                build_res = build_time_travel_env(
                    plan,
                    cas,
                    backend="uv",
                    execute_solver=True,
                    requirements_text=req_text,
                    timeout_s=30,
                )
                solver_status = str(
                    build_res.get("solver_status") or build_res.get("status") or ""
                ).lower()
                solver_ok = bool(
                    build_res.get("ok")
                    and (
                        build_res.get("solver_executed")
                        or solver_status in ("solved", "ok", "succeeded", "built")
                    )
                )
                if not solver_ok:
                    failures.append(
                        {
                            "cluster": "env_time_travel_solve_gap",
                            "paper_id": art_id,
                            "root_cause": (
                                f"uv time-travel solve status={solver_status or 'unknown'} "
                                f"for anchor={plan.get('anchor_date')}"
                            ),
                            "weight": 0.25 * 25.0 / len(repo_arts),
                        }
                    )

                art_score = 100.0 * (
                    0.25 * 1.0  # audit zero crash
                    + 0.30 * import_recall
                    + 0.20 * file_recall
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
                        "solver_ok": solver_ok,
                        "solver_status": solver_status,
                        "solver_executed": bool(build_res.get("solver_executed")),
                        "anchor_date": build_res.get("anchor_date")
                        or (plan.get("time_travel_policy") or {}).get("anchor_date"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                scores.append(0.0)
                failures.append(
                    {
                        "cluster": "repo_env_crash",
                        "paper_id": art_id,
                        "root_cause": f"{type(exc).__name__}: {exc}",
                        "weight": 25.0 / len(repo_arts),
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
    """Run real table diff, stat recompute, SymPy+Pint, Lean 4, and RO-Crate tamper checks."""
    from manusift_core.api import (
        diff_paper_vs_reproduced_table,
        verify_equations,
        verify_formal_proof,
    )
    from manusift_primitives.cas import CasStore
    from manusift_primitives.stats_math import t_sf_two_tailed
    from manusift_sandbox import export_cas_bundle, verify_offline_replay_crate

    checks: dict[str, bool] = {}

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

            # Perturb the first numeric cell we find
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
                "weight": 4.0,
            }
        )
    checks["table_numeric_diff"] = table_diff_ok
    if not table_diff_ok:
        failures.append(
            {
                "cluster": "verify_table_diff_failure",
                "paper_id": "verify_suite",
                "root_cause": "table_numeric_diff failed exact-match or perturbed detection on real table",
                "weight": 4.0,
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
                "weight": 4.0,
            }
        )

    # 3. Symbolic/dimensional equation verification (SymPy + Pint)
    eq_ok = False
    try:
        eq_inputs = [
            {
                "id": "eq_eval_newton",
                "lhs": "F",
                "rhs": "m * a",
                "latex": str(sample_equations[0].get("latex") or "F = m * a")
                if sample_equations
                else "F = m * a",
            }
        ]
        eq_res = verify_equations(
            eq_inputs,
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
                "weight": 4.0,
            }
        )
    checks["equation_symbolic_dim"] = eq_ok
    if not eq_ok:
        failures.append(
            {
                "cluster": "verify_equation_sympy_pint_failure",
                "paper_id": "verify_suite",
                "root_cause": "verify_equations dimensional check failed or returned error",
                "weight": 4.0,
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
                "weight": 4.0,
            }
        )
    checks["formal_proof_check"] = formal_ok
    if not formal_ok:
        failures.append(
            {
                "cluster": "verify_formal_proof_failure",
                "paper_id": "verify_suite",
                "root_cause": "verify_formal_proof did not distinguish clean Lean 4 vs sorry",
                "weight": 4.0,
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

            # Tamper with the exported metadata file (or first data file)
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
                "weight": 4.0,
            }
        )
    checks["offline_replay_crate"] = replay_ok
    if not replay_ok:
        failures.append(
            {
                "cluster": "verify_offline_replay_failure",
                "paper_id": "verify_suite",
                "root_cause": "RO-Crate export or offline tamper detection failed",
                "weight": 4.0,
            }
        )

    passed = sum(1 for v in checks.values() if v)
    score = _clamp100(100.0 * passed / float(len(checks)))
    return score, checks


async def _measure_mcp_efficiency_async(
    repo_root: Path,
    paper_art: dict[str, Any],
    paper_path: Path,
    repo_archive: Path | None,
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

        # Measure fresh cold-boot import latency of L3 manusift_mcp separately
        boot_proc = subprocess.run(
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
            cold_boot_ms = round(float(boot_proc.stdout.strip().splitlines()[-1]), 2)
        except (ValueError, IndexError):
            cold_boot_ms = 999.0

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
        req_id = 0

        async def _rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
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
            proc.stdin.write(wire)
            await proc.stdin.drain()
            raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=45.0)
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
            # Send initialized notification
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
                )
                await _rpc(
                    "tools/call",
                    {"name": "ledger_report", "arguments": {"bundle_id": bundle_id}},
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

        # Score efficiency (0..100)
        tok_score = (
            max(0.0, min(1.0, token_reduction_pct / 75.0)) if token_reduction_pct > 0 else 0.0
        )
        if cold_boot_ms <= COLD_BOOT_FULL_MARKS_MS:
            boot_score = 1.0
        elif cold_boot_ms >= COLD_BOOT_HARD_CAP_MS:
            boot_score = 0.0
        else:
            boot_score = 1.0 - (cold_boot_ms - COLD_BOOT_FULL_MARKS_MS) / (
                COLD_BOOT_HARD_CAP_MS - COLD_BOOT_FULL_MARKS_MS
            )
        schema_score = 1.0 if schema_tokens < SCHEMA_TOKEN_HARD_CAP else 0.0
        framing_score = 1.0 if stdio_clean_framing else 0.0
        ceil_score = 1.0 if tool_count <= TOOL_COUNT_CEILING else 0.0

        eff_score = _clamp100(
            100.0
            * (
                0.35 * tok_score
                + 0.25 * cache_rate
                + 0.15 * boot_score
                + 0.10 * schema_score
                + 0.10 * framing_score
                + 0.05 * ceil_score
            )
        )
        return {
            "efficiency_score": eff_score,
            "bare_wire_tokens": bare_wire_tokens,
            "mcp_wire_tokens": mcp_wire_tokens,
            "token_reduction_pct": token_reduction_pct,
            "cache_hit_parse_calls_zero_rate": round(cache_rate, 3),
            "cold_boot_ms": cold_boot_ms,
            "schema_tokens": schema_tokens,
            "tool_count": tool_count,
            "stdio_clean_framing": stdio_clean_framing,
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

    paper_arts = [a for a in artifacts if a["kind"] in ("arxiv_latex", "pmc_jats")]
    primary_paper = paper_arts[0]
    primary_paper_path = cache_dir / str(primary_paper["filename"])
    eff_metrics = asyncio.run(
        _measure_mcp_efficiency_async(
            repo_root, primary_paper, primary_paper_path, first_repo_archive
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
