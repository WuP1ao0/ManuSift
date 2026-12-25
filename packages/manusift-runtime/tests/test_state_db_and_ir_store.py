"""Tests for StateDB (WAL recovery, FTS5, op_cache) and zero-pickle IrStore."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from manusift_primitives.cas import CasStore
from manusift_primitives.schemas import IR_SCHEMA_VERSION

from manusift_runtime.ir_store import IrStore
from manusift_runtime.state_db import StateDB, escape_fts5_query


def _sample_bundle_payload(bundle_id: str = "bndl_demo01") -> dict[str, object]:
    return {
        "ir_schema_version": IR_SCHEMA_VERSION,
        "bundle_id": bundle_id,
        "doc_hash": "abcdef0123456789",
        "title": "Deterministic Benchmark of Transformer Scaling",
        "pub_date": "2025-05-01",
        "page_count": 3,
        "text_blocks": [
            {
                "page_0idx": 0,
                "block_id": "p0_b0",
                "text": "We evaluate AdamW with learning rate 3e-4 and report p<0.001 on CIFAR-100.",
            },
            {
                "page_0idx": 1,
                "block_id": "p1_b0",
                "text": "Table 1 summarizes top-1 accuracy and F1 across five random seeds.",
            },
            {
                "page_0idx": 2,
                "block_id": "p2_b0",
                "text": "Supplementary ablation confirms reproducibility with half-ULP bounds.",
            },
        ],
        "tables": [
            {
                "table_id": "tbl_main_1",
                "title": "Table 1 — Main Benchmark Results",
                "source_file": "paper.pdf",
                "headers": ["Model", "Accuracy", "F1", "ParamsM"],
                "rows": [
                    [f"Model_{i}", f"{80.0 + i * 0.1:.2f}", f"{0.75 + i * 0.001:.3f}", str(10 + i)]
                    for i in range(12)
                ],
                "row_source_numbers": [10 + i for i in range(12)],
                "col_source_offset": 1,
            }
        ],
        "artifact_links": [{"kind": "github", "url_or_path": "https://github.com/org/repo"}],
        "metadata": {"venue": "ICML"},
    }


def test_state_db_wal_mode_and_startup_crash_recovery(tmp_path: Path) -> None:
    db_file = tmp_path / "ir.sqlite"
    with StateDB(db_file) as db1:
        assert db1.journal_mode == "wal"
        assert db1.recovered_job_count == 0
        db1.create_job(job_id="job_queued", kind="ingest", status="queued", stage="queued")
        db1.create_job(job_id="job_running", kind="run_execute", status="running", stage="exec")
        db1.create_job(job_id="job_done", kind="ping", status="succeeded", stage="done")

    # Simulate restart — orphaned queued/running jobs MUST be marked failed
    with StateDB(db_file) as db2:
        assert db2.recovered_job_count == 2
        q_job = db2.get_job("job_queued")
        r_job = db2.get_job("job_running")
        d_job = db2.get_job("job_done")
        assert q_job is not None and q_job["status"] == "failed"
        assert q_job["stage"] == "interrupted"
        assert q_job["finished_at"] is not None
        assert r_job is not None and r_job["status"] == "failed"
        assert d_job is not None and d_job["status"] == "succeeded"


def test_state_db_forward_compatible_column_migration(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(str(db_file))
    with conn:
        conn.execute("CREATE TABLE jobs (job_id TEXT PRIMARY KEY, kind TEXT, status TEXT)")
        conn.execute("INSERT INTO jobs VALUES ('j1', 'ingest', 'succeeded')")
    conn.close()

    with StateDB(db_file) as db:
        rec = db.get_job("j1")
        assert rec is not None
        assert rec["status"] == "succeeded"
        assert rec["progress_pct"] == 0
        assert rec["telemetry"] == {}


def test_state_db_op_cache_runs_and_ledger_checks(tmp_path: Path) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        key = db.compute_cache_key("claims_extract", {"bundle_id": "b1", "filter": ["t1"]})
        assert db.cache_get(key) is None
        db.cache_set(key, "claims_extract", {"claims": [1, 2, 3]})
        cached = db.cache_get(key)
        assert cached is not None
        assert cached["tool_name"] == "claims_extract"
        assert cached["result"] == {"claims": [1, 2, 3]}

        db.record_run(
            run_id="run_1",
            bundle_id="b1",
            command=["python", "train.py"],
            exit_code=1,
            error_class="ENV_MISSING_DEP",
            error_signature="sig_abc",
            telemetry={"wall_ms": 120},
            log_handle="manusift://cas/" + "a" * 64,
        )
        assert db.count_signature_repeats("b1", "sig_abc") == 1

        db.record_ledger_check(
            check_id="chk_1",
            bundle_id="b1",
            claim_id="clm_1",
            verifier="table_numeric_diff",
            status="reproduced_exact",
            payload={"max_abs_diff": 0.0},
        )
        checks = db.list_ledger_checks("b1", verifier="table_numeric_diff")
        assert len(checks) == 1
        assert checks[0]["status"] == "reproduced_exact"


def test_ir_store_save_load_fts5_regex_and_paginated_table_slice(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    with StateDB(tmp_path / "ir.sqlite") as db:
        store = IrStore(cas=cas, state_db=db)
        payload = _sample_bundle_payload("bndl_alpha01")
        manifest = store.save_bundle("bndl_alpha01", payload)

        assert manifest["bundle_id"] == "bndl_alpha01"
        assert manifest["table_count"] == 1
        assert manifest["text_block_count"] == 3

        # Zero pickle files anywhere in CAS!
        all_files = sorted(cas.root.rglob("*"))
        assert not any(p.suffix == ".pkl" for p in all_files)

        # Roundtrip load_bundle & load_manifest
        loaded_doc = store.load_bundle("bndl_alpha01")
        loaded_man = store.load_manifest("bndl_alpha01")
        assert loaded_doc is not None and loaded_doc["title"] == payload["title"]
        assert loaded_man is not None and loaded_man["doc_hash"] == "abcdef0123456789"

        # FTS5 search with stemming & punctuation escaping
        fts_hits = store.search_text("bndl_alpha01", "learning rate AdamW", regex=False)
        assert len(fts_hits) == 1
        assert fts_hits[0]["page_0idx"] == 0
        assert fts_hits[0]["page_1based"] == 1
        assert fts_hits[0]["block_id"] == "p0_b0"
        assert fts_hits[0]["parse_calls"] == 0

        # Punctuation query safe escaping (never raises FTS5 syntax error!)
        assert escape_fts5_query('p<0.001 "unbalanced') != ""
        punct_hits = store.search_text("bndl_alpha01", "p<0.001", regex=False)
        assert len(punct_hits) >= 1
        assert "p<0.001" in punct_hits[0]["snippet"]

        # Regex search with exact page/block anchors
        rx_hits = store.search_text("bndl_alpha01", r"3e-\d+", regex=True)
        assert len(rx_hits) == 1
        assert rx_hits[0]["match"] == "3e-4"
        assert rx_hits[0]["page_0idx"] == 0
        assert rx_hits[0]["block_id"] == "p0_b0"

        # Paginated slice_table with 1-based Excel rows, col_filter, and truncation metadata
        page1 = store.slice_table(
            "bndl_alpha01",
            "tbl_main_1",
            offset=2,
            limit=4,
            col_filter=["Model", "F1"],
        )
        assert page1["parse_calls"] == 0
        assert page1["headers"] == ["Model", "F1"]
        assert page1["col_indices"] == [0, 2]
        assert page1["col_letters"] == ["B", "D"]  # col_source_offset=1 -> col 0='B', col 2='D'
        assert page1["row_source_numbers"] == [12, 13, 14, 15]
        assert len(page1["rows"]) == 4
        assert page1["rows"][0][0] == "Model_2"
        assert page1["total_rows"] == 12
        assert page1["truncated"] is True
        assert page1["next_offset"] == 6

        # Final slice has truncated=False and next_offset=None
        tail = store.slice_table("bndl_alpha01", "tbl_main_1", offset=10, limit=10)
        assert len(tail["rows"]) == 2
        assert tail["truncated"] is False
        assert tail["next_offset"] is None


def test_ir_store_schema_version_mismatch_and_corrupt_json_return_none(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    with StateDB(tmp_path / "ir.sqlite") as db:
        store_v1 = IrStore(cas=cas, state_db=db, expected_schema_version="1.0.0")
        store_v1.save_bundle("bndl_ver01", _sample_bundle_payload("bndl_ver01"))

        # Schema version mismatch cleanly returns None for re-ingest
        store_v2 = IrStore(cas=cas, state_db=db, expected_schema_version="2.0.0")
        assert store_v2.load_bundle("bndl_ver01") is None
        assert store_v2.load_manifest("bndl_ver01") is None
        with pytest.raises(KeyError):
            store_v2.slice_table("bndl_ver01", "tbl_main_1")

        # Corrupt JSON cleanly returns None (zero crash, zero pickle)
        store_v1.doc_path("bndl_ver01").write_text("{corrupt json", encoding="utf-8")
        assert store_v1.load_bundle("bndl_ver01") is None

        # Non-dict JSON also returns None
        store_v1.doc_path("bndl_ver01").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        assert store_v1.load_bundle("bndl_ver01") is None


def test_state_db_env_builds_crud_and_filtering(tmp_path: Path) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        assert db.get_env_build("env_missing") is None
        assert db.list_env_builds() == []

        saved1 = db.save_env_build(
            env_digest="env_aaa111",
            bundle_id="bndl_alpha",
            backend="uv",
            status="planned",
            anchor_date="2024-06-15",
            spec={"python": "3.11", "exclude_newer": "2024-06-15"},
            uris={"lockfile": "manusift://cas/" + "1" * 64},
            created_at=1000.0,
        )
        assert saved1["env_digest"] == "env_aaa111"
        assert saved1["bundle_id"] == "bndl_alpha"
        assert saved1["backend"] == "uv"
        assert saved1["status"] == "planned"
        assert saved1["anchor_date"] == "2024-06-15"
        assert saved1["spec"] == {"python": "3.11", "exclude_newer": "2024-06-15"}
        assert saved1["uris"] == {"lockfile": "manusift://cas/" + "1" * 64}
        assert saved1["created_at"] == 1000.0

        # Upsert updates status/uris while preserving original created_at
        updated1 = db.save_env_build(
            env_digest="env_aaa111",
            bundle_id="bndl_alpha",
            backend="uv",
            status="built",
            anchor_date="2024-06-15",
            spec={"python": "3.11", "exclude_newer": "2024-06-15"},
            uris={
                "lockfile": "manusift://cas/" + "1" * 64,
                "build_log": "manusift://cas/" + "2" * 64,
            },
            created_at=2000.0,
        )
        assert updated1["status"] == "built"
        assert updated1["created_at"] == 1000.0
        assert "build_log" in updated1["uris"]

        db.save_env_build(
            env_digest="env_bbb222",
            bundle_id="bndl_beta",
            backend="pixi",
            status="built",
            anchor_date="2025-01-10",
            spec={"channels": ["conda-forge"]},
            uris=["manusift://cas/" + "3" * 64],
            created_at=1500.0,
        )

        fetched = db.get_env_build("env_aaa111")
        assert fetched is not None and fetched["status"] == "built"

        all_builds = db.list_env_builds()
        assert [b["env_digest"] for b in all_builds] == ["env_bbb222", "env_aaa111"]

        alpha_only = db.list_env_builds("bndl_alpha")
        assert len(alpha_only) == 1
        assert alpha_only[0]["env_digest"] == "env_aaa111"

        beta_only = db.list_env_builds(bundle_id="bndl_beta")
        assert len(beta_only) == 1
        assert beta_only[0]["backend"] == "pixi"
        assert beta_only[0]["uris"] == ["manusift://cas/" + "3" * 64]


def test_state_db_registry_cache_ttl_hit_expiry_and_overwrite(tmp_path: Path) -> None:
    with StateDB(tmp_path / "ir.sqlite") as db:
        assert db.get_registry_cache("zenodo", "123456") is None

        stored = db.put_registry_cache(
            provider="zenodo",
            identifier="123456",
            payload={"doi": "10.5281/zenodo.123456", "files": ["data.tar.gz"]},
            etag='"v1-etag"',
            ttl_s=60.0,
            fetched_at=1000.0,
        )
        assert stored["provider"] == "zenodo"
        assert stored["identifier"] == "123456"
        assert stored["etag"] == '"v1-etag"'
        assert stored["ttl_s"] == 60.0
        assert stored["fetched_at"] == 1000.0

        # Fresh hit strictly inside TTL window
        hit = db.get_registry_cache("zenodo", "123456", now_ts=1059.5)
        assert hit is not None
        assert hit["etag"] == '"v1-etag"'
        assert hit["payload"]["files"] == ["data.tar.gz"]

        # Exact boundary and past TTL both expire cleanly
        assert db.get_registry_cache("zenodo", "123456", now_ts=1060.0) is None
        assert db.get_registry_cache("zenodo", "123456", now_ts=1200.0) is None

        # Zero / negative TTL never hits
        db.put_registry_cache(
            "crossref",
            "10.1000/zero",
            {"title": "Transient"},
            ttl_s=0.0,
            fetched_at=1000.0,
        )
        assert db.get_registry_cache("crossref", "10.1000/zero", now_ts=1000.0) is None

        # Refresh overwrites payload/etag/fetched_at/ttl_s and becomes fresh again
        db.put_registry_cache(
            "zenodo",
            "123456",
            {"doi": "10.5281/zenodo.123456", "files": ["data_v2.tar.gz"]},
            etag='"v2-etag"',
            ttl_s=300.0,
            fetched_at=1200.0,
        )
        refreshed = db.get_registry_cache("zenodo", "123456", now_ts=1400.0)
        assert refreshed is not None
        assert refreshed["etag"] == '"v2-etag"'
        assert refreshed["payload"]["files"] == ["data_v2.tar.gz"]
