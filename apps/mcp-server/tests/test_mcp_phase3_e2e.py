"""Phase 3 end-to-end MCP tests covering P3-01, P3-02, P3-03, and P3-04.

1. P3-01: Full SQLite ProvenanceGraph lineage (`paper_ingest` -> `env_build` -> `run_execute`
   -> `verify_run` -> `ledger_report(claim_id=..., impact_node_id=..., include_graph=True)`
   & 7th MCP resource template `manusift://graph/{bundle_id}/claims`).
2. P3-02: Remote HPC/GPU runners (`hpc_slurm` & `hpc_ssh_gpu`) with fail-closed budget gate
   (`E_POLICY_BUDGET_EXCEEDED` -> `status="escalate"` + `COMPUTE_BUDGET_EXCEEDED` +
   `never_guessed=True`) and approved dry-run Apptainer `--network=none --containall --nv`.
3. P3-03: `verify_run(adapter="wetlab_protocol_lint", ...)` static pre-execution Autoprotocol
   lint (`wetlab_static_lint_only`, 96-well overflow, `rpm` without RCF, bad dilution, L5
   `BlockerCertificate`).
4. P3-04: `cas_export(export_format="offline_replay_crate")` -> live subprocess
   `manusift-mcp replay --offline --crate <dir>` exit 0 (`verified_intact`) -> 1-byte tamper
   -> exit 2 (`tampered_or_incomplete`).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from manusift_mcp import ManuSiftContext, create_mcp_server
from manusift_primitives.path_utils import existing_file_path

REPO_ROOT = Path(__file__).resolve().parents[3]

_PHASE3_JATS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
  <front>
    <article-meta>
      <article-id pub-id-type="doi">10.1000/manusift.p3.2026</article-id>
      <title-group>
        <article-title>End-to-End Provenance, Remote HPC, Wet-Lab Lint &amp; Offline Replay</article-title>
      </title-group>
      <pub-date pub-type="epub">
        <year>2025</year><month>02</month><day>10</day>
      </pub-date>
    </article-meta>
  </front>
  <body>
    <sec id="sec-results">
      <title>Results</title>
      <p>Treatment improved survival significantly, t(28) = 2.45, p = 0.021.</p>
      <table-wrap id="tbl_p3">
        <label>Table 1</label>
        <table>
          <thead><tr><th>Arm</th><th>Accuracy</th></tr></thead>
          <tbody>
            <tr><td>Control</td><td>0.810</td></tr>
            <tr><td>Treated</td><td>0.875</td></tr>
          </tbody>
        </table>
      </table-wrap>
    </sec>
  </body>
</article>
"""


def _payload_bytes(sc: dict[str, Any]) -> int:
    return len(json.dumps(sc["payload"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _resolve_replay_cli_prefix() -> list[str]:
    uv_exe = shutil.which("uv")
    if uv_exe is not None:
        return [uv_exe, "run", "--no-sync", "manusift-mcp"]
    script_name = "manusift-mcp.exe" if sys.platform == "win32" else "manusift-mcp"
    script_path = existing_file_path(str(Path(sys.executable).resolve().parent / script_name))
    if script_path is not None:
        return [str(script_path)]
    return [sys.executable, "-m", "manusift_mcp.server"]


@pytest.mark.asyncio
async def test_phase3_p3_01_provenance_graph_lineage_impact_and_7th_resource(
    tmp_path: Path,
) -> None:
    jats_file = tmp_path / "p3_study.xml"
    jats_file.write_text(_PHASE3_JATS_XML, encoding="utf-8")

    ctx = ManuSiftContext(tmp_path / "ws_p3_01")
    try:
        server = create_mcp_server(context=ctx)

        # 1. Ingest -> paper node recorded
        ing = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        ing_sc = ing.structured_content
        assert ing_sc["status"] == "ok"
        bundle_id = ing_sc["payload"]["bundle_id"]

        # 2. env_build -> env_build node + paper --BUILT_ENV--> env_digest edge
        eb = await server.call_tool(
            "env_build",
            {"bundle_id": bundle_id, "pub_date": "2025-02-10", "backend": "uv"},
        )
        eb_sc = eb.structured_content
        assert eb_sc["status"] == "ok"
        env_digest = eb_sc["payload"]["env_digest"]
        assert env_digest.startswith("env_")

        # 3. run_execute -> execution_run node + run --EXECUTED_ON--> env_digest edge
        run_res = await server.call_tool(
            "run_execute",
            {
                "command": [sys.executable, "-c", "print('acc=0.875')"],
                "bundle_id": bundle_id,
                "env_digest": env_digest,
                "decision_log_id": "dec_p3_seed42",
            },
        )
        run_sc = run_res.structured_content
        assert run_sc["status"] == "ok"
        run_id = run_sc["payload"]["run_id"]

        # 4. verify_run (with run_id + claim_id + target_ids + decision_log_id)
        v1 = await server.call_tool(
            "verify_run",
            {
                "adapter": "stat_recompute",
                "bundle_id": bundle_id,
                "run_id": run_id,
                "claim_id": "claim_main_ttest",
                "decision_log_id": "dec_p3_seed42",
                "params": {
                    "test_type": "t",
                    "stat_value": 2.45,
                    "df": 28,
                    "reported_p": 0.021,
                    "target_ids": ["tbl_p3:R1C1"],
                },
            },
        )
        v1_sc = v1.structured_content
        assert v1_sc["status"] == "ok"
        check_id_1 = v1_sc["payload"]["check_id"]

        # Second verify_run without run_id (auto-links to bundle's env_build!)
        v2 = await server.call_tool(
            "verify_run",
            {
                "adapter": "equation_symbolic_dim",
                "bundle_id": bundle_id,
                "claim_id": "claim_energy_identity",
                "params": {
                    "equations": [
                        {"id": "eq_binom", "lhs": "(x + y)^2", "rhs": "x^2 + 2*x*y + y^2"}
                    ]
                },
            },
        )
        v2_sc = v2.structured_content
        assert v2_sc["status"] == "ok"
        check_id_2 = v2_sc["payload"]["check_id"]

        # 5. ledger_report(claim_id=...) -> complete claim lineage <= 4KB
        l_claim = await server.call_tool(
            "ledger_report",
            {"bundle_id": bundle_id, "claim_id": "claim_main_ttest"},
        )
        lc_sc = l_claim.structured_content
        assert lc_sc["status"] == "ok"
        assert _payload_bytes(lc_sc) <= 4096
        lineage = lc_sc["payload"]["claim_lineage"]
        assert lineage["found"] is True
        assert lineage["complete_chain"] is True
        assert lineage["paper_id"] == bundle_id
        assert "tbl_p3:R1C1" in lineage["target_ids"]
        assert env_digest in lineage["env_build_ids"]
        assert run_id in lineage["execution_run_ids"]
        assert any(c["check_id"] == check_id_1 for c in lineage["verification_checks"])
        assert "dec_p3_seed42" in lineage["decision_override_ids"]

        # 6. ledger_report(impact_node_id=env_digest) -> downstream causal impact <= 4KB
        l_imp = await server.call_tool(
            "ledger_report",
            {"bundle_id": bundle_id, "impact_node_id": env_digest, "include_graph": True},
        )
        li_sc = l_imp.structured_content
        assert li_sc["status"] == "ok"
        assert _payload_bytes(li_sc) <= 4096
        impact = li_sc["payload"]["artifact_impact"]
        assert impact["found"] is True
        assert impact["start_node_id"] == env_digest
        assert impact["start_kind"] == "env_build"
        assert run_id in impact["execution_run_ids"]
        assert check_id_1 in impact["verification_check_ids"]
        assert check_id_2 in impact["verification_check_ids"]
        assert "claim_main_ttest" in impact["claim_ids"]
        assert "claim_energy_identity" in impact["claim_ids"]
        graph_sum = li_sc["payload"]["provenance_graph"]
        assert graph_sum["total_nodes"] >= 7
        assert graph_sum["graph_uri"] == f"manusift://graph/{bundle_id}/claims"

        # 7. Read 7th active MCP Resource Template: manusift://graph/{bundle_id}/claims
        graph_res = list(await server.read_resource(f"manusift://graph/{bundle_id}/claims"))
        snapshot = json.loads(str(graph_res[0].content))
        assert snapshot["bundle_id"] == bundle_id
        node_ids = {n["node_id"] for n in snapshot["nodes"]}
        node_kinds = {n["node_kind"] for n in snapshot["nodes"]}
        assert {bundle_id, env_digest, run_id, "claim_main_ttest", check_id_1}.issubset(node_ids)
        assert {
            "paper",
            "env_build",
            "execution_run",
            "claim",
            "target_cell",
            "verification_check",
            "decision_override",
        }.issubset(node_kinds)
        edge_rels = {e["relation"] for e in snapshot["edges"]}
        assert {"BUILT_ENV", "CONTAINS", "EXECUTED_ON", "PRODUCED", "VERIFIED_BY"}.issubset(
            edge_rels
        )
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase3_p3_02_remote_hpc_slurm_and_ssh_gpu_budget_gate(tmp_path: Path) -> None:
    ctx = ManuSiftContext(tmp_path / "ws_p3_02")
    try:
        server = create_mcp_server(context=ctx)

        base_hpc_spec: dict[str, Any] = {
            "host": "login.cluster.edu",
            "user": "repro_user",
            "sif_path": "/scratch/containers/manusift_repro.sif",
            "gpu_type": "a100_80gb",
            "gpu_count": 2,
            "cpus": 8,
            "mem_gb": 64,
            "wall_minutes": 60,
            "max_usd": 10.0,
            "max_wall_minutes": 120,
            "partition": "gpu_a100",
        }

        # 1. WITHOUT approval_token -> status="escalate" + COMPUTE_BUDGET_EXCEEDED + never_guessed=True
        esc_res = await server.call_tool(
            "run_execute",
            {
                "command": ["python3", "train.py", "--epochs", "5"],
                "sandbox_mode": "hpc_slurm",
                "profile": "heavy_gpu_offload",
                "hpc_spec": base_hpc_spec,
            },
        )
        esc_sc = esc_res.structured_content
        assert esc_sc["status"] == "escalate"
        assert esc_sc["never_guessed"] is True
        assert esc_sc["payload"]["error_code"] == "E_POLICY_BUDGET_EXCEEDED"
        assert esc_sc["payload"]["budget_gate"]["approved"] is False
        assert esc_sc["payload"]["budget_gate"]["missing_approval"] is True
        assert any(
            e["code"] == "COMPUTE_BUDGET_EXCEEDED" and e["blocking"] is True
            for e in esc_sc["escalations"]
        )

        # 2. WITH explicit approval_token & within budget -> hardened air-gapped Apptainer sbatch script
        approved_spec = {**base_hpc_spec, "approval_token": "APPROVE-HPC-2026", "execute": False}
        ok_res = await server.call_tool(
            "run_execute",
            {
                "command": ["python3", "train.py", "--epochs", "5"],
                "sandbox_mode": "hpc_slurm",
                "profile": "heavy_gpu_offload",
                "decision_log_id": "dec_hpc_approve_01",
                "hpc_spec": approved_spec,
            },
        )
        ok_sc = ok_res.structured_content
        assert ok_sc["status"] == "ok"
        assert ok_sc["never_guessed"] is True
        assert ok_sc["payload"]["dry_run"] is True
        assert ok_sc["payload"]["network_mode"] == "none"
        assert ok_sc["payload"]["budget_gate"]["approved"] is True
        assert ok_sc["payload"]["budget_gate"]["est_usd"] == pytest.approx(4.8)
        sbatch_script = ok_sc["payload"]["sbatch_script"]
        assert isinstance(sbatch_script, str)
        assert "#SBATCH --gres=gpu:a100_80gb:2" in sbatch_script
        assert "apptainer exec" in sbatch_script
        assert "--containall" in sbatch_script
        assert "--no-home" in sbatch_script
        assert "--network=none" in sbatch_script
        assert "--nv" in sbatch_script
        assert ok_sc["payload"]["sbatch_uri"].startswith("manusift://cas/")

        # 3. hpc_ssh_gpu approved dry-run -> non-interactive SSH + --network=none container argv
        ssh_res = await server.call_tool(
            "run_execute",
            {
                "command": ["python3", "eval.py"],
                "sandbox_mode": "hpc_ssh_gpu",
                "hpc_spec": {
                    "host": "gpu01.lab.edu",
                    "user": "repro_user",
                    "image_ref": "ghcr.io/repro/bench:v1",
                    "gpu_type": "l40s",
                    "gpu_count": 1,
                    "wall_minutes": 30,
                    "max_usd": 5.0,
                    "approval_token": "APPROVE-SSH-01",
                },
            },
        )
        ssh_sc = ssh_res.structured_content
        assert ssh_sc["status"] == "ok"
        assert ssh_sc["payload"]["backend"] == "ssh_gpu"
        assert "BatchMode=yes" in ssh_sc["payload"]["argv"]
        remote_cmd = ssh_sc["payload"]["argv"][-1]
        assert "--network=none" in remote_cmd
        assert "--cap-drop=ALL" in remote_cmd

        # 4. Shell-injection host rejected fail-closed with E_HPC_INVALID_TARGET
        bad_res = await server.call_tool(
            "run_execute",
            {
                "command": ["python3", "train.py"],
                "sandbox_mode": "hpc_slurm",
                "hpc_spec": {
                    **approved_spec,
                    "host": "cluster.edu;rm -rf /",
                },
            },
        )
        bad_sc = bad_res.structured_content
        assert bad_sc["status"] == "failed_deterministic"
        assert bad_sc["payload"]["error"]["code"] == "E_HPC_INVALID_TARGET"
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase3_p3_03_wetlab_protocol_lint_autoprotocol(tmp_path: Path) -> None:
    jats_file = tmp_path / "wetlab_paper.xml"
    jats_file.write_text(_PHASE3_JATS_XML, encoding="utf-8")

    autoprotocol_payload: dict[str, Any] = {
        "title": "Flawed ELISA Assay Protocol",
        "refs": {
            "assay_plate": {"new": "96-flat", "discard": True},
            "stock_tube": {"new": "micro-1.5", "discard": True},
        },
        "instructions": [
            {
                "op": "pipette",
                "groups": [
                    {
                        "transfer": [
                            {
                                "from": "stock_tube/0",
                                "to": "assay_plate/A1",
                                "volume": "450:microliter",
                            }
                        ]
                    }
                ],
            },
            {
                "op": "spin",
                "object": "assay_plate",
                "acceleration": "12000:rpm",
                "duration": "5:minute",
            },
        ],
    }

    ctx = ManuSiftContext(tmp_path / "ws_p3_03")
    try:
        server = create_mcp_server(context=ctx)
        ing = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        bundle_id = ing.structured_content["payload"]["bundle_id"]

        vres = await server.call_tool(
            "verify_run",
            {
                "adapter": "wetlab_protocol_lint",
                "bundle_id": bundle_id,
                "claim_id": "claim_elisa_protocol",
                "params": {
                    "protocol_source": autoprotocol_payload,
                    "protocol_format": "autoprotocol",
                    "dilutions": [
                        {
                            "id": "dil_primary_ab",
                            "c1": "10 mM",
                            "v1": "10 uL",
                            "c2": "5 mM",
                            "v2": "100 uL",
                        }
                    ],
                    "allow_network": False,
                },
            },
        )
        v_sc = vres.structured_content
        assert v_sc["status"] == "ok"
        assert v_sc["never_guessed"] is True
        assert _payload_bytes(v_sc) <= 4096

        p = v_sc["payload"]
        assert p["verifiability_class"] == "wetlab_static_lint_only"
        assert p["protocol_format"] == "autoprotocol"
        assert p["verdict"] == "lint_issues_found"

        finding_codes = {f["code"] for f in p["findings"]}
        assert "WETLAB_VOLUME_OVERFLOW" in finding_codes
        assert "WETLAB_RPM_WITHOUT_RCF" in finding_codes
        assert "WETLAB_DILUTION_CONSERVATION_ERROR" in finding_codes

        bc = p["blocker_certificate"]
        assert bc["blocker_code"] == "WETLAB_PHYSICAL_EXECUTION_REQUIRED"
        assert bc["owner"] == "physical_wetlab"
        assert bc["ceiling_tier"] == "L1_INTERNAL_CONSISTENCY"

        # Provenance lineage captures the wet-lab claim + physical blocker
        lr = await server.call_tool(
            "ledger_report",
            {"bundle_id": bundle_id, "claim_id": "claim_elisa_protocol"},
        )
        lr_sc = lr.structured_content
        assert lr_sc["status"] == "ok"
        assert lr_sc["payload"]["ceiling_tier"] == "L1_INTERNAL_CONSISTENCY"
        assert (
            "WETLAB_PHYSICAL_EXECUTION_REQUIRED"
            in lr_sc["payload"]["claim_lineage"]["blocker_codes"]
        )
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase3_p3_04_offline_replay_cli_intact_and_tamper_detection(
    tmp_path: Path,
) -> None:
    jats_file = tmp_path / "replay_study.xml"
    jats_file.write_text(_PHASE3_JATS_XML, encoding="utf-8")
    export_jail = tmp_path / "replay_exports"

    ctx = ManuSiftContext(tmp_path / "ws_p3_04")
    try:
        server = create_mcp_server(context=ctx)

        ing = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        bundle_id = ing.structured_content["payload"]["bundle_id"]

        eb = await server.call_tool(
            "env_build",
            {"bundle_id": bundle_id, "pub_date": "2025-02-10", "backend": "uv"},
        )
        env_digest = eb.structured_content["payload"]["env_digest"]

        await server.call_tool(
            "verify_run",
            {
                "adapter": "stat_recompute",
                "bundle_id": bundle_id,
                "claim_id": "claim_replay_stat",
                "params": {"test_type": "t", "stat_value": 2.45, "df": 28, "reported_p": 0.021},
            },
        )
        await server.call_tool("ledger_report", {"bundle_id": bundle_id})

        exp = await server.call_tool(
            "cas_export",
            {
                "dest_rel_path": "crates/offline_study",
                "export_format": "offline_replay_crate",
                "bundle_id": bundle_id,
                "env_digest": env_digest,
                "export_root": str(export_jail),
            },
        )
        exp_sc = exp.structured_content
        assert exp_sc["status"] == "ok"
        crate_dir = Path(exp_sc["payload"]["exported_path"])
        assert (crate_dir / "ro-crate-metadata.json").is_file()
        assert (crate_dir / "bco.json").is_file()
        assert (crate_dir / "env" / "Dockerfile").is_file()
    finally:
        await ctx.close()

    cli_prefix = _resolve_replay_cli_prefix()

    # 1. Intact crate -> exit 0 + status == "verified_intact"
    ok_proc = subprocess.run(
        [*cli_prefix, "replay", "--offline", "--crate", str(crate_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
        check=False,
    )
    assert ok_proc.returncode == 0, (
        f"Expected exit 0 on intact crate, got {ok_proc.returncode}; stderr={ok_proc.stderr!r}"
    )
    ok_json = json.loads(ok_proc.stdout)
    assert ok_json["ok"] is True
    assert ok_json["status"] == "verified_intact"
    assert ok_json["air_gapped"] is True
    assert ok_json["bco"]["present"] is True
    assert ok_json["bco"]["valid"] is True
    assert ok_json["counts"]["verified"] >= 3
    assert ok_json["counts"]["tampered"] == 0

    # Verify --output writes identical deterministic replay_digest
    report_out = tmp_path / "replay_report.json"
    out_proc = subprocess.run(
        [
            *cli_prefix,
            "replay",
            "--offline",
            "--crate",
            str(crate_dir),
            "--output",
            str(report_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
        check=False,
    )
    assert out_proc.returncode == 0
    assert out_proc.stdout == ""
    out_json = json.loads(report_out.read_text(encoding="utf-8"))
    assert out_json["replay_digest"] == ok_json["replay_digest"]

    # 2. Tamper 1 byte in exported env/Dockerfile -> exit 2 + status == "tampered_or_incomplete"
    target_file = crate_dir / "env" / "Dockerfile"
    raw_bytes = target_file.read_bytes()
    tampered_bytes = raw_bytes[:-1] + (b"X" if raw_bytes[-1:] != b"X" else b"Y")
    target_file.write_bytes(tampered_bytes)

    bad_proc = subprocess.run(
        [*cli_prefix, "replay", "--offline", "--crate", str(crate_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
        check=False,
    )
    assert bad_proc.returncode == 2, (
        f"Expected exit 2 on tampered crate, got {bad_proc.returncode}; stderr={bad_proc.stderr!r}"
    )
    bad_json = json.loads(bad_proc.stdout)
    assert bad_json["ok"] is False
    assert bad_json["status"] == "tampered_or_incomplete"
    assert bad_json["counts"]["tampered"] >= 1
    assert any(t["rel_path"] == "env/Dockerfile" for t in bad_json["tampered_files"])
