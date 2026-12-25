"""End-to-end Layer 3 MCP workflow integration tests across all 12 tools & 5 resources."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from manusift_mcp import ManuSiftContext, create_mcp_server


def _build_synthetic_pdf(dest: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    lines = [
        "Deterministic Evaluation of Reproducible Vision Models",
        "1. Methods",
        "Models were trained with AdamW at learning rate lr = 0.0001 for 50 epochs.",
        "2. Results",
        "Our method outperforms Baseline with t(28) = 2.45, p = 0.021 across benchmarks.",
        "Table 1 reports Accuracy and F1 metrics exported in the companion spreadsheet.",
        "3. Code and Data Availability",
        "Code is available at https://github.com/example/repro-demo and data at",
        "https://doi.org/10.5281/zenodo.1234567 (accession GSE123456).",
    ]
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 22
    # Draw a small vector line curve so page_render & curve_series have visual ink
    shape = page.new_shape()
    shape.draw_polyline([(80, 350), (160, 310), (240, 290), (320, 275)])
    shape.finish(color=(0, 0, 1), width=1.5)
    shape.commit()
    doc.save(str(dest))
    doc.close()
    return dest


def _build_synthetic_xlsx(dest: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Table1"
    ws.append(["Method", "Accuracy", "F1"])
    ws.append(["Baseline", 0.812, 0.790])
    ws.append(["Ours", 0.842, 0.825])
    ws["A4"] = "Mean"
    ws["B4"] = "=AVERAGE(B2:B3)"
    ws["C4"] = "=AVERAGE(C2:C3)"
    wb.save(str(dest))
    return dest


def _build_synthetic_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "requirements.txt").write_text("numpy==1.26.4\n", encoding="utf-8")
    (repo_dir / "configs").mkdir(exist_ok=True)
    (repo_dir / "configs" / "base.yaml").write_text(
        "lr: 0.0005\nepochs: 50\n",
        encoding="utf-8",
    )
    (repo_dir / "train.py").write_text(
        (
            "import argparse\n"
            "import einops\n"
            "import numpy as np\n"
            "DATA_DIR = '/home/author/datasets/cifar100'\n"
            "def main():\n"
            "    parser = argparse.ArgumentParser()\n"
            "    parser.add_argument('--lr', type=float, default=0.0005)\n"
            "    parser.parse_args()\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        ),
        encoding="utf-8",
    )
    (repo_dir / "fail_noisy.py").write_text(
        (
            "import sys\n"
            "for i in range(180):\n"
            "    sys.stdout.write(f'\\x1b[32m{i % 100}%|##########| {i}/180 [00:01<00:01]\\r\\n')\n"
            "    sys.stdout.write('WARNING: retrying connection step ' + str(i) + '\\n')\n"
            "sys.stdout.flush()\n"
            "import missing_dep_xyz  # noqa: F401\n"
        ),
        encoding="utf-8",
    )
    (repo_dir / "ok_smoke.py").write_text(
        (
            "import os\n"
            "lr = os.environ.get('MANUSIFT_PARAM_LR', 'unset')\n"
            "print(f'smoke_run lr={lr} loss=0.123 acc=0.842')\n"
        ),
        encoding="utf-8",
    )
    return repo_dir


def _payload_bytes(structured_content: dict[str, object]) -> int:
    return len(
        json.dumps(structured_content["payload"], ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    )


@pytest.mark.asyncio
async def test_full_mcp_end_to_end_reproduction_workflow(tmp_path: Path) -> None:
    workspace = tmp_path / "mcp_ws"
    pdf_path = _build_synthetic_pdf(tmp_path / "paper.pdf")
    xlsx_path = _build_synthetic_xlsx(tmp_path / "table1.xlsx")
    repo_dir = _build_synthetic_repo(tmp_path / "repo")

    ctx = ManuSiftContext(workspace)
    try:
        server = create_mcp_server(context=ctx)

        # 1. paper_ingest: first parse -> cache miss; second call -> cache hit (parse_calls=0)
        ing1 = await server.call_tool(
            "paper_ingest",
            {
                "path": str(pdf_path),
                "companion_paths": [str(xlsx_path)],
                "figure_mode": "reproduction",
                "check_prompt_injection": True,
            },
        )
        sc1 = ing1.structured_content
        assert sc1["schema_version"] == "1.0"
        assert sc1["status"] == "ok"
        assert sc1["never_guessed"] is True
        assert sc1["budget_telemetry"]["cache_hit"] is False
        assert sc1["budget_telemetry"]["parse_calls"] == 1
        assert _payload_bytes(sc1) <= 4096
        bundle_id = sc1["payload"]["bundle_id"]
        assert bundle_id.startswith("bndl_")
        assert sc1["payload"]["structure_counts"]["tables"] >= 1
        assert sc1["payload"]["security_preflight"]["flagged"] is False

        ing2 = await server.call_tool(
            "paper_ingest",
            {
                "path": str(pdf_path),
                "companion_paths": [str(xlsx_path)],
                "figure_mode": "reproduction",
                "check_prompt_injection": True,
            },
        )
        sc2 = ing2.structured_content
        assert sc2["status"] == "ok"
        assert sc2["budget_telemetry"]["cache_hit"] is True
        assert sc2["budget_telemetry"]["parse_calls"] == 0
        assert sc2["payload"]["bundle_id"] == bundle_id

        # 2. bundle_inspect + manusift://bundle/{bundle_id}/outline resource read
        insp = await server.call_tool("bundle_inspect", {"bundle_id": bundle_id})
        insp_sc = insp.structured_content
        assert insp_sc["status"] == "ok"
        assert insp_sc["budget_telemetry"]["parse_calls"] == 0
        assert insp_sc["payload"]["counts"]["tables"] >= 1
        table_id = insp_sc["payload"]["tables"][0]["table_id"]

        outline_res = list(await server.read_resource(f"manusift://bundle/{bundle_id}/outline"))
        outline_data = json.loads(str(outline_res[0].content))
        assert outline_data["bundle_id"] == bundle_id
        assert outline_data["parse_calls"] == 0

        # 3. bundle_query: fts + table_slice + page_render -> manusift://cas/{sha256}
        fts = await server.call_tool(
            "bundle_query",
            {"bundle_id": bundle_id, "mode": "fts", "query": "AdamW"},
        )
        fts_sc = fts.structured_content
        assert fts_sc["status"] == "ok"
        assert fts_sc["budget_telemetry"]["parse_calls"] == 0
        assert fts_sc["payload"]["returned"] >= 1

        tslice = await server.call_tool(
            "bundle_query",
            {"bundle_id": bundle_id, "mode": "table_slice", "table_id": table_id},
        )
        tslice_sc = tslice.structured_content
        assert tslice_sc["status"] == "ok"
        assert tslice_sc["payload"]["returned_rows"] >= 2

        table_res = list(
            await server.read_resource(f"manusift://bundle/{bundle_id}/table/{table_id}")
        )
        table_res_data = json.loads(str(table_res[0].content))
        assert table_res_data["table_id"] == table_id

        rendered = await server.call_tool(
            "bundle_query",
            {"bundle_id": bundle_id, "mode": "page_render", "page_0idx": 0, "dpi": 96},
        )
        rend_sc = rendered.structured_content
        assert rend_sc["status"] == "ok"
        png_uri = rend_sc["payload"]["uri"]
        assert png_uri.startswith("manusift://cas/")
        png_res = list(await server.read_resource(png_uri))
        assert isinstance(png_res[0].content, bytes)
        assert png_res[0].content.startswith(b"\x89PNG\r\n\x1a\n")

        # 4. claims_extract
        claims = await server.call_tool("claims_extract", {"bundle_id": bundle_id})
        claims_sc = claims.structured_content
        assert claims_sc["status"] == "ok"
        assert claims_sc["payload"]["claim_counts_by_type"]["table_cells"] >= 4
        assert claims_sc["payload"]["claim_counts_by_type"]["stat_claims"] >= 1

        # 5. artifacts_resolve (normal bundle + restricted request-only blocker test)
        art = await server.call_tool(
            "artifacts_resolve",
            {"bundle_id": bundle_id, "verify_links": False},
        )
        art_sc = art.structured_content
        assert art_sc["status"] == "ok"
        registries = {r["registry"] for r in art_sc["payload"]["resolved"]}
        assert "github" in registries
        assert "zenodo" in registries

        blocked_art = await server.call_tool(
            "artifacts_resolve",
            {"urls_or_ids": ["Data available upon reasonable request from corresponding author"]},
        )
        blocked_sc = blocked_art.structured_content
        assert blocked_sc["never_guessed"] is True
        assert any(e["code"] == "EXTERNAL_DATA_BLOCKED" for e in blocked_sc["escalations"])
        assert len(blocked_sc["payload"]["blocker_certificates"]) == 1

        # 6. env_plan: undeclared import + hardcoded path + CONFLICTING_HYPERPARAM_SPEC
        plan = await server.call_tool(
            "env_plan",
            {
                "repo_path": str(repo_dir),
                "bundle_id": bundle_id,
                "paper_params": {"lr": 0.0001},
            },
        )
        plan_sc = plan.structured_content
        assert plan_sc["never_guessed"] is True
        assert plan_sc["status"] == "partial_with_escalations"
        assert "einops" in plan_sc["payload"]["undeclared_imports"]
        assert len(plan_sc["payload"]["hardcoded_paths"]) >= 1
        assert any(
            e["code"] == "CONFLICTING_HYPERPARAM_SPEC" and e["blocking"] is True
            for e in plan_sc["escalations"]
        )
        esc_id = plan_sc["escalations"][0]["escalation_id"]

        # 7. verify_run: stat_recompute + table_numeric_diff (match + 100x ambiguity) + xlsx_eval + log_diagnose
        stat_v = await server.call_tool(
            "verify_run",
            {
                "adapter": "stat_recompute",
                "bundle_id": bundle_id,
                "params": {"test_type": "t", "stat_value": 2.45, "df": 28, "reported_p": 0.021},
            },
        )
        stat_sc = stat_v.structured_content
        assert stat_sc["status"] == "ok"
        assert stat_sc["payload"]["verdict"] == "reproduced_exact"
        assert stat_sc["payload"]["result"]["consistent_with_rounding"] is True

        # Exact/ULP table diff
        paper_tbl = {
            "table_id": "tbl_demo",
            "headers": ["Method", "Accuracy", "F1"],
            "rows": [["Baseline", "0.812", "0.790"], ["Ours", "0.842", "0.825"]],
        }
        repro_match = {
            "headers": ["Method", "Accuracy", "F1"],
            "rows": [["Baseline", "0.8121", "0.7901"], ["Ours", "0.8422", "0.8249"]],
        }
        td_ok = await server.call_tool(
            "verify_run",
            {
                "adapter": "table_numeric_diff",
                "bundle_id": bundle_id,
                "params": {"paper_table": paper_tbl, "reproduced_source": repro_match},
            },
        )
        td_ok_sc = td_ok.structured_content
        assert td_ok_sc["status"] == "ok"
        assert td_ok_sc["payload"]["verdict"] == "reproduced_exact"
        assert td_ok_sc["payload"]["pass_rate"] == 1.0

        # Unit ambiguity (0.842 vs 84.2 without explicit %) -> AMBIGUOUS_TABLE_UNIT escalation!
        repro_100x = {
            "headers": ["Method", "Accuracy", "F1"],
            "rows": [["Baseline", "81.2", "79.0"], ["Ours", "84.2", "82.5"]],
        }
        td_ambig = await server.call_tool(
            "verify_run",
            {
                "adapter": "table_numeric_diff",
                "bundle_id": bundle_id,
                "params": {"paper_table": paper_tbl, "reproduced_source": repro_100x},
            },
        )
        td_ambig_sc = td_ambig.structured_content
        assert td_ambig_sc["never_guessed"] is True
        assert td_ambig_sc["status"] == "partial_with_escalations"
        assert any(e["code"] == "AMBIGUOUS_TABLE_UNIT" for e in td_ambig_sc["escalations"])

        # xlsx_eval
        xlsx_v = await server.call_tool(
            "verify_run",
            {
                "adapter": "xlsx_eval",
                "bundle_id": bundle_id,
                "params": {"xlsx_path": str(xlsx_path)},
            },
        )
        xlsx_sc = xlsx_v.structured_content
        assert xlsx_sc["status"] == "ok"
        assert xlsx_sc["payload"]["formula_checks"]["total_formulas"] == 2

        # log_diagnose
        log_v = await server.call_tool(
            "verify_run",
            {
                "adapter": "log_diagnose",
                "bundle_id": bundle_id,
                "params": {
                    "stderr_text": "Traceback (most recent call last):\n  File \"train.py\", line 2, in <module>\n    import missing_dep_xyz\nModuleNotFoundError: No module named 'missing_dep_xyz'\n",
                    "exit_code": 1,
                },
            },
        )
        log_sc = log_v.structured_content
        assert log_sc["status"] == "ok"
        assert log_sc["payload"]["diagnosis"]["failure_class"] == "ENV_MISSING_DEP"

        # 8. run_execute + job_inspect + RetryCircuitBreaker + job_cancel
        fail_cmd = [sys.executable, str(repo_dir / "fail_noisy.py")]
        r1 = await server.call_tool(
            "run_execute",
            {"command": fail_cmd, "cwd": str(repo_dir), "bundle_id": bundle_id},
        )
        r1_sc = r1.structured_content
        assert r1_sc["status"] == "ok"
        assert _payload_bytes(r1_sc) <= 4096
        assert r1_sc["payload"]["exit_code"] != 0
        assert r1_sc["payload"]["error_diagnosis"]["failure_class"] == "ENV_MISSING_DEP"
        assert r1_sc["payload"]["circuit_breaker"]["tripped"] is False
        assert r1_sc["payload"]["circuit_breaker"]["repeat_count"] == 1
        assert r1_sc["budget_telemetry"]["raw_bytes_suppressed"] > 0

        # job_inspect + run log resource read
        j_insp = await server.call_tool(
            "job_inspect",
            {
                "job_id": r1_sc["payload"]["job_id"],
                "stream": "combined",
                "cursor": 0,
                "tail_lines": 20,
            },
        )
        j_sc = j_insp.structured_content
        assert j_sc["status"] == "ok"
        assert j_sc["payload"]["log_slice"]["total_lines"] > 20
        assert j_sc["payload"]["log_slice"]["truncated"] is True

        run_log_res = list(
            await server.read_resource(f"manusift://run/{r1_sc['payload']['run_id']}/logs/combined")
        )
        assert "missing_dep_xyz" in str(run_log_res[0].content) or "WARNING" in str(
            run_log_res[0].content
        )

        # Second identical failing run -> RetryCircuitBreaker trips REPEATED_FAILURE_LOOP!
        r2 = await server.call_tool(
            "run_execute",
            {"command": fail_cmd, "cwd": str(repo_dir), "bundle_id": bundle_id},
        )
        r2_sc = r2.structured_content
        assert r2_sc["never_guessed"] is True
        assert r2_sc["status"] == "partial_with_escalations"
        assert r2_sc["payload"]["circuit_breaker"]["tripped"] is True
        assert r2_sc["payload"]["circuit_breaker"]["repeat_count"] == 2
        assert any(e["code"] == "REPEATED_FAILURE_LOOP" for e in r2_sc["escalations"])

        # Successful smoke run passing decision_log_id & param_overrides from env_plan escalation
        r_ok = await server.call_tool(
            "run_execute",
            {
                "command": [sys.executable, str(repo_dir / "ok_smoke.py")],
                "cwd": str(repo_dir),
                "bundle_id": bundle_id,
                "param_overrides": {"lr": 0.0001},
                "decision_log_id": esc_id,
            },
        )
        r_ok_sc = r_ok.structured_content
        assert r_ok_sc["status"] == "ok"
        assert r_ok_sc["payload"]["exit_code"] == 0
        assert esc_id in r_ok_sc["provenance"]["decision_log_ids"]
        assert r_ok_sc["payload"]["metrics_extracted"]["acc"] == pytest.approx(0.842)

        # Background job + job_cancel
        bg = await server.call_tool(
            "run_execute",
            {
                "command": [sys.executable, "-c", "import time; time.sleep(30)"],
                "bundle_id": bundle_id,
                "background": True,
            },
        )
        bg_job_id = bg.structured_content["payload"]["job_id"]
        cancel_res = await server.call_tool(
            "job_cancel",
            {"job_id": bg_job_id, "reason": "test cancellation"},
        )
        cancel_sc = cancel_res.structured_content
        assert cancel_sc["status"] == "ok"
        assert cancel_sc["payload"]["current_status"] == "cancelled"

        # 9. ledger_report + manusift://ledger/{ledger_id}/report resource read
        ledger = await server.call_tool("ledger_report", {"bundle_id": bundle_id})
        ledger_sc = ledger.structured_content
        assert ledger_sc["status"] == "ok"
        assert _payload_bytes(ledger_sc) <= 4096
        assert esc_id in ledger_sc["payload"]["decision_log_ids"]
        assert ledger_sc["payload"]["check_counts"]["total"] >= 4
        assert ledger_sc["payload"]["run_counts"]["succeeded"] >= 1
        ledger_uri = ledger_sc["payload"]["ledger_uri"]
        assert ledger_uri.startswith("manusift://ledger/")

        ledger_res = list(await server.read_resource(ledger_uri))
        ledger_receipt = json.loads(str(ledger_res[0].content))
        assert ledger_receipt["bundle_id"] == bundle_id
        assert esc_id in ledger_receipt["decision_log_ids"]
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_directory_ingest_extra_verifiers_and_timeout_handling(tmp_path: Path) -> None:
    paper_dir = tmp_path / "submission_folder"
    paper_dir.mkdir()
    _build_synthetic_pdf(paper_dir / "manuscript.pdf")
    _build_synthetic_xlsx(paper_dir / "source_data.xlsx")

    ctx = ManuSiftContext(tmp_path / "ws2")
    try:
        server = create_mcp_server(context=ctx)

        # Folder ingest auto-discovers PDF + companion XLSX via scan-workspace
        ing = await server.call_tool("paper_ingest", {"path": str(paper_dir)})
        ing_sc = ing.structured_content
        assert ing_sc["status"] == "ok"
        bundle_id = ing_sc["payload"]["bundle_id"]
        assert ing_sc["payload"]["structure_counts"]["tables"] >= 1

        # regex & curve_series query modes
        rx = await server.call_tool(
            "bundle_query",
            {"bundle_id": bundle_id, "mode": "regex", "query": r"t\(28\)\s*=\s*2\.45"},
        )
        assert rx.structured_content["status"] == "ok"
        assert rx.structured_content["payload"]["returned"] >= 1

        curves = await server.call_tool(
            "bundle_query",
            {"bundle_id": bundle_id, "mode": "curve_series", "page_0idx": 0},
        )
        assert curves.structured_content["status"] == "ok"
        assert curves.structured_content["payload"]["cas_uri"].startswith("manusift://cas/")

        # bio_reagents, pdf_security, doc_stats, and planned Phase 2 verifier refusal
        for adapter_name in ("bio_reagents", "pdf_security", "doc_stats"):
            vres = await server.call_tool(
                "verify_run", {"adapter": adapter_name, "bundle_id": bundle_id}
            )
            assert vres.structured_content["status"] == "ok"

        planned = await server.call_tool(
            "verify_run", {"adapter": "wetlab_protocol_lint", "bundle_id": bundle_id}
        )
        assert planned.structured_content["status"] == "failed_deterministic"
        assert planned.is_error is True

        # dry_run & timeout classification
        dry = await server.call_tool(
            "run_execute",
            {"command": [sys.executable, "-c", "print('noop')"], "dry_run": True},
        )
        assert dry.structured_content["status"] == "ok"
        assert dry.structured_content["payload"]["dry_run"] is True

        timed = await server.call_tool(
            "run_execute",
            {
                "command": [sys.executable, "-c", "import time; time.sleep(10)"],
                "bundle_id": bundle_id,
                "timeout_s": 0.3,
            },
        )
        timed_sc = timed.structured_content
        assert timed_sc["payload"]["timed_out"] is True
        assert timed_sc["payload"]["error_diagnosis"]["failure_class"] == "EXEC_TIMEOUT"
    finally:
        await ctx.close()
