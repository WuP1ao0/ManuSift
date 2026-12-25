"""Comprehensive tests for P3-01 ProvenanceGraph, lint-wetlab bridge, and CLI JSON output."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from manusift_primitives.cas import CasStore

import manusift_runtime
from manusift_runtime import (
    PROVENANCE_NODE_KINDS,
    PROVENANCE_RELATIONS,
    ProvenanceGraph,
    StateDB,
    worker_entry,
)
from manusift_runtime.cli import emit_cli_json
from manusift_runtime.provenance_graph import compute_edge_id

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
PRIM_SRC = REPO_ROOT / "packages" / "manusift-primitives" / "src"
RUNTIME_SRC = PKG_ROOT / "src"


def test_state_db_provenance_tables_indexes_and_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "ir.sqlite"
    with StateDB(db_path) as db:
        assert db.journal_mode == "wal"

        # Verify tables & indexes on bundle_id, src_id, dst_id exist in sqlite_master
        with sqlite3.connect(str(db_path)) as conn:
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
        assert "idx_provenance_nodes_bundle" in indexes
        assert "idx_provenance_edges_bundle" in indexes
        assert "idx_provenance_edges_src" in indexes
        assert "idx_provenance_edges_dst" in indexes

        n1 = db.upsert_provenance_node(
            "clm_1",
            "bndl_1",
            "claim",
            "Main accuracy claim",
            {"metric": "top1"},
            created_at=1000.0,
        )
        assert n1["node_id"] == "clm_1"
        assert n1["bundle_id"] == "bndl_1"
        assert n1["node_kind"] == "claim"
        assert n1["payload"] == {"metric": "top1"}
        assert n1["created_at"] == 1000.0

        # Idempotent upsert preserves original created_at while updating label/payload
        n1_upd = db.upsert_provenance_node(
            "clm_1",
            "bndl_1",
            "claim",
            "Main accuracy claim (revised)",
            {"metric": "top1", "value": 92.4},
            created_at=2000.0,
        )
        assert n1_upd["created_at"] == 1000.0
        assert n1_upd["label"] == "Main accuracy claim (revised)"
        assert n1_upd["payload"]["value"] == 92.4

        db.upsert_provenance_node("tgt_1", "bndl_1", "target_cell", "Table 1 R1C2")
        db.upsert_provenance_node("clm_other", "bndl_other", "claim", "Other bundle claim")

        assert len(db.list_provenance_nodes("bndl_1")) == 2
        assert [n["node_id"] for n in db.list_provenance_nodes("bndl_1", node_kind="claim")] == [
            "clm_1"
        ]

        eid = compute_edge_id("bndl_1", "clm_1", "tgt_1", "TARGETS")
        e1 = db.upsert_provenance_edge(
            eid,
            "bndl_1",
            "clm_1",
            "tgt_1",
            "TARGETS",
            {"weight": 1},
            created_at=1500.0,
        )
        assert e1["edge_id"] == eid
        assert e1["metadata"] == {"weight": 1}
        assert e1["created_at"] == 1500.0

        # Re-upsert preserves created_at and updates metadata
        e1_upd = db.upsert_provenance_edge(
            eid,
            "bndl_1",
            "clm_1",
            "tgt_1",
            "TARGETS",
            {"weight": 2},
            created_at=3000.0,
        )
        assert e1_upd["created_at"] == 1500.0
        assert e1_upd["metadata"] == {"weight": 2}

        assert len(db.list_provenance_edges("bndl_1", src_id="clm_1")) == 1
        assert len(db.list_provenance_edges("bndl_1", dst_id="tgt_1")) == 1
        assert len(db.list_provenance_edges("bndl_1", relation="TARGETS")) == 1
        assert db.list_provenance_edges("bndl_1", relation="PRODUCED") == []


def test_provenance_graph_full_chain_idempotency_and_lineage(tmp_path: Path) -> None:
    assert "paper" in PROVENANCE_NODE_KINDS
    assert "blocker" in PROVENANCE_NODE_KINDS
    assert len(PROVENANCE_NODE_KINDS) == 10
    assert "CONTAINS" in PROVENANCE_RELATIONS
    assert "BLOCKED_BY" in PROVENANCE_RELATIONS
    assert len(PROVENANCE_RELATIONS) == 9

    with StateDB(tmp_path / "ir.sqlite") as db:
        db.upsert_bundle(
            bundle_id="bndl_paper1",
            doc_hash="0123456789abcdef",
            title="Reproducible Vision Transformer",
            pub_date="2025-03-01",
        )
        db.save_env_build(
            env_digest="env_uv_001",
            bundle_id="bndl_paper1",
            backend="uv",
            status="built",
            anchor_date="2025-03-01",
        )
        db.record_run(
            run_id="run_train_01",
            bundle_id="bndl_paper1",
            command=["python", "train.py"],
            exit_code=0,
        )

        graph = ProvenanceGraph(db)
        # Pre-record an equation node to confirm record_claim_verification preserves node_kind
        graph.record_node(
            "bndl_paper1",
            "eq_loss_1",
            "equation",
            "Cross-Entropy Loss",
            {"latex": r"\mathcal{L} = -\sum y \log \hat{y}"},
        )

        summary1 = graph.record_claim_verification(
            "bndl_paper1",
            claim_id="clm_acc_table1",
            target_ids=("tbl1:R2C3", "eq_loss_1"),
            run_id="run_train_01",
            env_digest="env_uv_001",
            artifact_ids=("art_repo_git", "art_cifar100"),
            check_id="chk_tbl1_diff",
            verifier="table_numeric_diff",
            status="reproduced_within_tol",
            decision_log_ids=("esc_lr_override",),
            blocker_codes=("E_POLICY_BUDGET_EXCEEDED",),
        )
        assert summary1["bundle_id"] == "bndl_paper1"
        assert summary1["claim_id"] == "clm_acc_table1"
        assert summary1["check_id"] == "chk_tbl1_diff"

        nodes_after_first = db.list_provenance_nodes("bndl_paper1")
        edges_after_first = db.list_provenance_edges("bndl_paper1")

        # Idempotent re-recording with shuffled input order produces identical counts & IDs
        summary2 = graph.record_claim_verification(
            "bndl_paper1",
            claim_id="clm_acc_table1",
            target_ids=("eq_loss_1", "tbl1:R2C3", "tbl1:R2C3"),
            run_id="run_train_01",
            env_digest="env_uv_001",
            artifact_ids=("art_cifar100", "art_repo_git"),
            check_id="chk_tbl1_diff",
            verifier="table_numeric_diff",
            status="reproduced_within_tol",
            decision_log_ids=("esc_lr_override",),
            blocker_codes=("E_POLICY_BUDGET_EXCEEDED",),
        )
        assert summary2["node_ids"] == summary1["node_ids"]
        assert summary2["edge_ids"] == summary1["edge_ids"]
        assert len(db.list_provenance_nodes("bndl_paper1")) == len(nodes_after_first)
        assert len(db.list_provenance_edges("bndl_paper1")) == len(edges_after_first)

        lineage = graph.trace_claim_lineage("bndl_paper1", "clm_acc_table1")
        assert lineage["found"] is True
        assert lineage["complete_chain"] is True
        assert lineage["paper"] is not None
        assert lineage["paper"]["node_id"] == "bndl_paper1"
        assert lineage["paper"]["label"] == "Reproducible Vision Transformer"
        assert lineage["claim"]["node_id"] == "clm_acc_table1"
        assert [t["node_id"] for t in lineage["targets"]] == ["eq_loss_1", "tbl1:R2C3"]
        assert lineage["targets"][0]["node_kind"] == "equation"
        assert lineage["targets"][1]["node_kind"] == "target_cell"
        assert [a["node_id"] for a in lineage["artifacts"]] == ["art_cifar100", "art_repo_git"]
        assert [e["node_id"] for e in lineage["env_builds"]] == ["env_uv_001"]
        assert lineage["env_builds"][0]["payload"]["backend"] == "uv"
        assert [r["node_id"] for r in lineage["execution_runs"]] == ["run_train_01"]
        assert lineage["execution_runs"][0]["payload"]["exit_code"] == 0
        assert [c["node_id"] for c in lineage["verification_checks"]] == ["chk_tbl1_diff"]
        assert [d["node_id"] for d in lineage["decision_overrides"]] == ["esc_lr_override"]
        assert len(lineage["blockers"]) == 1
        assert lineage["blockers"][0]["label"] == "E_POLICY_BUDGET_EXCEEDED"
        assert lineage["blockers"][0]["payload"]["code"] == "E_POLICY_BUDGET_EXCEEDED"

        # Missing claim returns clean empty lineage
        missing = graph.trace_claim_lineage("bndl_paper1", "clm_does_not_exist")
        assert missing["found"] is False
        assert missing["complete_chain"] is False
        assert missing["paper"] is None
        assert missing["nodes"] == []


def test_provenance_graph_partial_chain_and_multi_claim_isolation(tmp_path: Path) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        graph = ProvenanceGraph(db)

        # Two claims share the same paper, artifact, env, and execution run,
        # but have separate targets, checks, overrides, and blockers.
        graph.record_claim_verification(
            "bndl_multi",
            claim_id="clm_1",
            target_ids=("tgt_1",),
            run_id="run_shared",
            env_digest="env_shared",
            artifact_ids=("art_shared",),
            check_id="chk_1",
            verifier="table_numeric_diff",
            status="reproduced_exact",
            decision_log_ids=("dec_1",),
        )
        graph.record_claim_verification(
            "bndl_multi",
            claim_id="clm_2",
            target_ids=("tgt_2",),
            run_id="run_shared",
            env_digest="env_shared",
            artifact_ids=("art_shared",),
            check_id="chk_2",
            verifier="curve_visual_diff",
            status="discrepant",
            blocker_codes=("E_VERIFY_DECISION_DISCREPANCY",),
        )
        # Third claim is static-only (no execution_run) on a separate artifact
        graph.record_claim_verification(
            "bndl_multi",
            claim_id="clm_static",
            target_ids=("tgt_static",),
            run_id=None,
            env_digest=None,
            artifact_ids=("art_supp_xlsx",),
            check_id="chk_static",
            verifier="xlsx_eval",
            status="reproduced_exact",
        )

        lin1 = graph.trace_claim_lineage("bndl_multi", "clm_1")
        assert lin1["complete_chain"] is True
        assert [t["node_id"] for t in lin1["targets"]] == ["tgt_1"]
        assert [c["node_id"] for c in lin1["verification_checks"]] == ["chk_1"]
        assert [r["node_id"] for r in lin1["execution_runs"]] == ["run_shared"]
        assert [d["node_id"] for d in lin1["decision_overrides"]] == ["dec_1"]
        assert lin1["blockers"] == []

        lin2 = graph.trace_claim_lineage("bndl_multi", "clm_2")
        assert lin2["complete_chain"] is True
        assert [t["node_id"] for t in lin2["targets"]] == ["tgt_2"]
        assert [c["node_id"] for c in lin2["verification_checks"]] == ["chk_2"]
        assert lin2["decision_overrides"] == []
        assert [b["label"] for b in lin2["blockers"]] == ["E_VERIFY_DECISION_DISCREPANCY"]

        lin_static = graph.trace_claim_lineage("bndl_multi", "clm_static")
        assert lin_static["found"] is True
        assert lin_static["complete_chain"] is False
        assert lin_static["execution_runs"] == []
        assert [a["node_id"] for a in lin_static["artifacts"]] == ["art_supp_xlsx"]

        # Impact of changing art_shared reaches clm_1 & clm_2, NOT clm_static!
        shared_impact = graph.trace_artifact_impact("bndl_multi", "art_shared")
        assert shared_impact["found"] is True
        assert [c["node_id"] for c in shared_impact["claims"]] == ["clm_1", "clm_2"]
        assert [r["node_id"] for r in shared_impact["execution_runs"]] == ["run_shared"]
        assert [c["node_id"] for c in shared_impact["verification_checks"]] == ["chk_1", "chk_2"]
        assert [e["node_id"] for e in shared_impact["env_builds"]] == ["env_shared"]
        assert "clm_static" not in shared_impact["affected_node_ids"]

        # Impact of changing env_shared reaches run_shared, chk_1, chk_2, clm_1, clm_2
        env_impact = graph.trace_artifact_impact("bndl_multi", "env_shared")
        assert [c["node_id"] for c in env_impact["claims"]] == ["clm_1", "clm_2"]
        assert [r["node_id"] for r in env_impact["execution_runs"]] == ["run_shared"]
        assert [c["node_id"] for c in env_impact["verification_checks"]] == ["chk_1", "chk_2"]

        # Impact of changing art_supp_xlsx reaches ONLY clm_static & chk_static
        supp_impact = graph.trace_artifact_impact("bndl_multi", "art_supp_xlsx")
        assert [c["node_id"] for c in supp_impact["claims"]] == ["clm_static"]
        assert supp_impact["execution_runs"] == []
        assert [c["node_id"] for c in supp_impact["verification_checks"]] == ["chk_static"]

        # Unknown start node returns empty impact cleanly
        miss_impact = graph.trace_artifact_impact("bndl_multi", "art_nonexistent")
        assert miss_impact["found"] is False
        assert miss_impact["affected_count"] == 0
        assert miss_impact["claims"] == []


def test_provenance_graph_multihop_impact_and_cycle_resistance(tmp_path: Path) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        graph = ProvenanceGraph(db)
        b = "bndl_cycle"

        # Multi-hop pipeline with intentional cycles:
        # art_raw <-USES_ARTIFACT- run_prep -PRODUCED-> art_clean <-USES_ARTIFACT- run_train
        # plus mutual artifact cycle art_raw <-> art_clean and claim <-> target cycle
        graph.record_node(b, b, "paper", "Cycle Paper")
        graph.record_node(b, "clm_c", "claim", "Cyclic Claim")
        graph.record_node(b, "tgt_c", "target_cell", "Cyclic Target")
        graph.record_node(b, "art_raw", "artifact", "Raw Dataset")
        graph.record_node(b, "art_clean", "artifact", "Cleaned Dataset")
        graph.record_node(b, "run_prep", "execution_run", "Preprocess Run")
        graph.record_node(b, "run_train", "execution_run", "Train Run")
        graph.record_node(b, "chk_c", "verification_check", "Check C")

        graph.link(b, b, "clm_c", "CONTAINS")
        graph.link(b, "clm_c", "tgt_c", "TARGETS")
        graph.link(b, "tgt_c", "clm_c", "TARGETS")  # cycle!
        graph.link(b, "clm_c", "chk_c", "VERIFIED_BY")
        graph.link(b, "run_prep", "art_raw", "USES_ARTIFACT")
        graph.link(b, "run_prep", "art_clean", "PRODUCED")
        graph.link(b, "art_raw", "art_clean", "USES_ARTIFACT")  # cycle with reverse!
        graph.link(b, "art_clean", "art_raw", "USES_ARTIFACT")  # mutual cycle!
        graph.link(b, "run_train", "art_clean", "USES_ARTIFACT")
        graph.link(b, "run_train", "chk_c", "PRODUCED")

        lineage = graph.trace_claim_lineage(b, "clm_c")
        assert lineage["found"] is True
        assert lineage["complete_chain"] is True
        assert [r["node_id"] for r in lineage["execution_runs"]] == ["run_prep", "run_train"]
        assert [a["node_id"] for a in lineage["artifacts"]] == ["art_clean", "art_raw"]

        impact = graph.trace_artifact_impact(b, "art_raw")
        assert impact["found"] is True
        assert [r["node_id"] for r in impact["execution_runs"]] == ["run_prep", "run_train"]
        assert [c["node_id"] for c in impact["verification_checks"]] == ["chk_c"]
        assert [c["node_id"] for c in impact["claims"]] == ["clm_c"]


def test_provenance_graph_export_snapshot_pagination_determinism_and_validation(
    tmp_path: Path,
) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        graph = ProvenanceGraph(db)
        for idx in (3, 1, 2):
            graph.record_claim_verification(
                "bndl_snap",
                claim_id=f"clm_{idx}",
                target_ids=(f"tgt_{idx}",),
                run_id=f"run_{idx}",
                env_digest="env_1",
                artifact_ids=("art_1",),
                check_id=f"chk_{idx}",
                verifier="stat_recompute",
                status="reproduced_exact",
            )

        full_a = graph.export_graph_snapshot("bndl_snap", limit=200)
        full_b = graph.export_graph_snapshot("bndl_snap", limit=200)
        assert full_a["truncated"] is False
        assert full_a["node_count"] == len(full_a["nodes"]) == full_a["total_nodes"]
        assert full_a["edge_count"] == len(full_a["edges"]) == full_a["total_edges"]
        assert json.dumps(full_a, sort_keys=True) == json.dumps(full_b, sort_keys=True)

        # Deterministic sorted node order (by node_kind, node_id)
        node_keys = [(n["node_kind"], n["node_id"]) for n in full_a["nodes"]]
        assert node_keys == sorted(node_keys)
        edge_keys = [
            (e["src_id"], e["relation"], e["dst_id"], e["edge_id"]) for e in full_a["edges"]
        ]
        assert edge_keys == sorted(edge_keys)

        # Filtered snapshot by node_kind
        claims_only = graph.export_graph_snapshot("bndl_snap", node_kind="claim", limit=50)
        assert claims_only["truncated"] is False
        assert [n["node_id"] for n in claims_only["nodes"]] == ["clm_1", "clm_2", "clm_3"]
        assert claims_only["edge_count"] > 0

        # Truncated pagination
        paged = graph.export_graph_snapshot("bndl_snap", limit=3)
        assert paged["truncated"] is True
        assert paged["node_count"] == 3
        assert len(paged["nodes"]) == 3
        assert paged["edge_count"] == 3
        assert len(paged["edges"]) == 3
        assert paged["total_nodes"] > 3
        assert paged["total_edges"] > 3

        # Invalid kinds / relations raise ValueError
        with pytest.raises(ValueError, match="node_kind"):
            graph.record_node("bndl_snap", "bad_1", "not_a_kind", "bad")
        with pytest.raises(ValueError, match="relation"):
            graph.link("bndl_snap", "clm_1", "tgt_1", "BOGUS_REL")
        with pytest.raises(ValueError, match="node_kind"):
            graph.export_graph_snapshot("bndl_snap", node_kind="not_a_kind")


def test_worker_entry_lint_wetlab_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cas = CasStore(tmp_path / "cas")
    ch = worker_entry._EventChannel(0)
    captured_kwargs: dict[str, object] = {}

    def _fake_lint_wetlab_protocol(**kwargs: object) -> dict[str, object]:
        captured_kwargs.update(kwargs)
        return {
            "adapter": "wetlab_protocol_lint",
            "scope": "wetlab_static_lint_only",
            "protocol_path": kwargs["protocol_path"],
            "issues": [],
            "passed": True,
        }

    fake_api = SimpleNamespace(lint_wetlab_protocol=_fake_lint_wetlab_protocol)
    monkeypatch.setattr(worker_entry, "_load_core_api", lambda: fake_api)

    result = worker_entry.dispatch_command(
        "lint-wetlab",
        {"protocol_path": "/protocols/pcr.json", "strict": True},
        cas,
        ch,
        "job_wetlab_1",
    )
    assert captured_kwargs == {"protocol_path": "/protocols/pcr.json", "strict": True}
    assert result["adapter"] == "wetlab_protocol_lint"
    assert result["scope"] == "wetlab_static_lint_only"
    assert result["passed"] is True


def test_cli_emit_cli_json_stdout_and_atomic_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    payload = {
        "z_key": 2,
        "a_key": "café",
        "nested": {"b": True, "a": [1, 2]},
    }

    # Stdout mode writes deterministic sorted indented UTF-8 JSON with trailing newline
    emit_cli_json(payload)
    captured = capsys.readouterr()
    assert captured.err == ""
    expected_text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert captured.out == expected_text
    assert json.loads(captured.out) == payload

    # File mode writes atomically as UTF-8 JSON and emits nothing to stdout
    out_file = tmp_path / "nested" / "replay_report.json"
    emit_cli_json(payload, output_path=out_file)
    captured_file_mode = capsys.readouterr()
    assert captured_file_mode.out == ""
    assert out_file.read_text(encoding="utf-8") == expected_text

    # Unsafe blank / dot paths are rejected cleanly (MS001)
    for bad_path in ("", "   ", ".", ".."):
        with pytest.raises(ValueError, match="Invalid CLI JSON output path"):
            emit_cli_json(payload, output_path=bad_path)


def test_runtime_init_exports_provenance_without_eager_cli_or_worker_entry() -> None:
    assert manusift_runtime.ProvenanceGraph is ProvenanceGraph
    assert manusift_runtime.PROVENANCE_NODE_KINDS == PROVENANCE_NODE_KINDS
    assert manusift_runtime.PROVENANCE_RELATIONS == PROVENANCE_RELATIONS

    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(PRIM_SRC)!r})\n"
        f"sys.path.insert(0, {str(RUNTIME_SRC)!r})\n"
        "import manusift_runtime\n"
        "print(json.dumps({\n"
        "    'has_graph': hasattr(manusift_runtime, 'ProvenanceGraph'),\n"
        "    'worker_entry_loaded': 'manusift_runtime.worker_entry' in sys.modules,\n"
        "    'cli_loaded': 'manusift_runtime.cli' in sys.modules,\n"
        "    'core_loaded': 'manusift_core' in sys.modules,\n"
        "}))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(PRIM_SRC), str(RUNTIME_SRC)])
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
        timeout=20,
    )
    data = json.loads(proc.stdout.strip())
    assert data == {
        "has_graph": True,
        "worker_entry_loaded": False,
        "cli_loaded": False,
        "core_loaded": False,
    }
