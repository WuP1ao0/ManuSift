"""Tests for P3-04 Core: 100% air-gapped cryptographic RO-Crate 1.1 & IEEE 2791 BCO replay verifier."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from manusift_primitives.cas import CasStore

from manusift_sandbox import (
    BCO_SPEC_VERSION,
    build_time_travel_env,
    export_cas_bundle,
    plan_time_travel_env,
    verify_offline_replay_crate,
)

REPLAY_SRC_FILE = Path(__file__).resolve().parents[1] / "src" / "manusift_sandbox" / "replay.py"

FORBIDDEN_NETWORK_MODULES: frozenset[str] = frozenset(
    {
        "httpx",
        "urllib",
        "http",
        "socket",
        "ssl",
        "requests",
        "aiohttp",
        "ftplib",
        "smtplib",
        "xmlrpc",
    }
)


def _build_real_offline_crate(tmp_path: Path, rel_name: str = "crates/study_replay") -> Path:
    cas = CasStore(tmp_path / "cas")
    jail = tmp_path / "exports"
    jail.mkdir(exist_ok=True)

    table_bytes = b"method,f1\nbaseline,0.812\nours,0.864\n"
    table_sha, _ = cas.put_bytes(table_bytes)

    plan = plan_time_travel_env(pub_date="2024-06-01", detected_languages=["python"])
    built = build_time_travel_env(plan, cas, backend="uv", requirements_text="numpy==1.26.4\n")
    env_spec = {**plan, **built}

    bundle_meta = {
        "bundle_id": "bndl_1234567890abcdef",
        "title": "Air-Gapped Replay Verification Benchmark",
        "doi": "10.1000/repro.2024.042",
        "pub_date": "2024-06-01",
        "primary_path": "paper.pdf",
    }
    ledger = {
        "bundle_id": "bndl_1234567890abcdef",
        "achieved_tier": "L4_FULL_REPRODUCED",
        "ceiling_tier": "L4_FULL_REPRODUCED",
        "verdict": "reproduced_exact",
        "checks": [
            {
                "check_id": "chk_tbl1",
                "category": "table_numeric_diff",
                "status": "reproduced_exact",
                "summary": "All cells matched within half-ULP tolerance",
            }
        ],
        "blockers": [],
    }

    exported = export_cas_bundle(
        cas,
        jail,
        rel_name,
        export_format="offline_replay_crate",
        bundle_meta=bundle_meta,
        ledger=ledger,
        env_spec=env_spec,
        extra_blobs=[
            {"rel_path": "outputs/table1.csv", "sha256": table_sha, "mime_type": "text/csv"}
        ],
    )
    assert exported["ok"] is True
    return Path(exported["exported_path"])


def test_replay_module_has_zero_network_imports() -> None:
    tree = ast.parse(REPLAY_SRC_FILE.read_text(encoding="utf-8"), filename="replay.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".", 1)[0] not in FORBIDDEN_NETWORK_MODULES
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".", 1)[0] not in FORBIDDEN_NETWORK_MODULES


def test_roundtrip_export_and_verify_intact_plus_deterministic_replay_digest(
    tmp_path: Path,
) -> None:
    crate_dir = _build_real_offline_crate(tmp_path)
    report = verify_offline_replay_crate(crate_dir)

    assert report["ok"] is True
    assert report["status"] == "verified_intact"
    assert report["air_gapped"] is True
    assert report["never_guessed"] is True
    assert report["ro_crate"]["valid"] is True
    assert report["ro_crate"]["context_valid"] is True
    assert report["ro_crate"]["descriptor_valid"] is True
    assert report["ro_crate"]["root_dataset_valid"] is True
    assert report["ro_crate"]["has_create_action"] is True
    assert report["ro_crate"]["bundle_id"] == "bndl_1234567890abcdef"
    assert report["ro_crate"]["achieved_tier"] == "L4_FULL_REPRODUCED"

    assert report["counts"]["verified"] == 7
    assert report["missing_files"] == []
    assert report["tampered_files"] == []
    assert report["path_escape_attempts"] == []
    assert report["extra_files"] == []

    # IEEE 2791-2020 BCO validation
    assert report["bco"]["present"] is True
    assert report["bco"]["valid"] is True
    assert report["bco"]["spec_version"] == BCO_SPEC_VERSION
    assert report["bco"]["etag_verified"] is True
    assert report["bco"]["missing_domains"] == []

    # Copying the crate to another host directory produces the exact same replay_digest
    moved_dir = tmp_path / "relocated_enclave_copy"
    shutil.copytree(crate_dir, moved_dir)
    moved_report = verify_offline_replay_crate(moved_dir)
    assert moved_report["status"] == "verified_intact"
    assert moved_report["replay_digest"] == report["replay_digest"]
    assert len(report["replay_digest"]) == 64


def test_one_byte_mutation_detected_as_tampered(tmp_path: Path) -> None:
    crate_dir = _build_real_offline_crate(tmp_path)
    target_csv = crate_dir / "outputs" / "table1.csv"
    raw = bytearray(target_csv.read_bytes())
    raw[-2] = ord("5") if raw[-2] != ord("5") else ord("6")
    target_csv.write_bytes(bytes(raw))

    report = verify_offline_replay_crate(crate_dir)
    assert report["ok"] is False
    assert report["status"] == "tampered_or_incomplete"
    assert len(report["tampered_files"]) == 1
    tampered = report["tampered_files"][0]
    assert tampered["rel_path"] == "outputs/table1.csv"
    assert tampered["actual_sha256"] == hashlib.sha256(bytes(raw)).hexdigest()
    assert tampered["expected_sha256"] != tampered["actual_sha256"]
    assert report["missing_files"] == []
    assert report["path_escape_attempts"] == []


def test_deleted_file_detected_as_missing(tmp_path: Path) -> None:
    crate_dir = _build_real_offline_crate(tmp_path)
    (crate_dir / "outputs" / "table1.csv").unlink()

    report = verify_offline_replay_crate(crate_dir)
    assert report["ok"] is False
    assert report["status"] == "tampered_or_incomplete"
    assert [m["rel_path"] for m in report["missing_files"]] == ["outputs/table1.csv"]
    assert report["tampered_files"] == []


def test_injected_path_escape_in_graph_is_blocked_and_reported(tmp_path: Path) -> None:
    crate_dir = _build_real_offline_crate(tmp_path)
    manifest_path = crate_dir / "ro-crate-metadata.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["@graph"].append(
        {
            "@id": "../escape.txt",
            "@type": "File",
            "name": "escape.txt",
            "encodingFormat": "text/plain",
            "contentSize": "12",
            "sha256": "0" * 64,
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    report = verify_offline_replay_crate(crate_dir)
    assert report["ok"] is False
    assert report["status"] == "tampered_or_incomplete"
    assert any(item["ref"] == "../escape.txt" for item in report["path_escape_attempts"])


def test_symlink_escape_inside_crate_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crate_dir = _build_real_offline_crate(tmp_path)
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("top-secret", encoding="utf-8")
    link_path = crate_dir / "outputs" / "escape_link.txt"

    created_real_symlink = False
    try:
        os.symlink(outside_secret, link_path)
        created_real_symlink = True
    except OSError:
        created_real_symlink = False

    if not created_real_symlink:
        link_path.write_text("placeholder", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self.name == "escape_link.txt":
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    report = verify_offline_replay_crate(crate_dir)
    assert report["ok"] is False
    assert report["status"] == "tampered_or_incomplete"
    assert any("escape_link.txt" in item["ref"] for item in report["path_escape_attempts"])


def test_invalid_crate_and_invalid_bco_and_strict_extra_files(tmp_path: Path) -> None:
    # Missing crate dir -> invalid_crate
    missing_report = verify_offline_replay_crate(tmp_path / "does_not_exist")
    assert missing_report["ok"] is False
    assert missing_report["status"] == "invalid_crate"

    # Empty dir missing ro-crate-metadata.json -> invalid_crate
    empty_dir = tmp_path / "empty_crate"
    empty_dir.mkdir()
    empty_report = verify_offline_replay_crate(empty_dir)
    assert empty_report["status"] == "invalid_crate"

    # Malformed JSON -> invalid_crate
    bad_json_dir = tmp_path / "bad_json_crate"
    bad_json_dir.mkdir()
    (bad_json_dir / "ro-crate-metadata.json").write_text("{not valid json", encoding="utf-8")
    bad_json_report = verify_offline_replay_crate(bad_json_dir)
    assert bad_json_report["status"] == "invalid_crate"

    # Extra unindexed file allowed by default, rejected under strict_extra_files=True
    crate_dir = _build_real_offline_crate(tmp_path, rel_name="crates/extra_test")
    (crate_dir / "stray_notes.txt").write_text("untracked", encoding="utf-8")
    relaxed = verify_offline_replay_crate(crate_dir, strict_extra_files=False)
    assert relaxed["status"] == "verified_intact"
    assert relaxed["extra_files"] == ["stray_notes.txt"]
    strict = verify_offline_replay_crate(crate_dir, strict_extra_files=True)
    assert strict["ok"] is False
    assert strict["status"] == "tampered_or_incomplete"
    assert strict["extra_files"] == ["stray_notes.txt"]

    # Corrupt BCO (missing required IEEE 2791 domain) even if manifest hash updated -> rejected
    (crate_dir / "stray_notes.txt").unlink()
    bco_path = crate_dir / "bco.json"
    bco_doc = json.loads(bco_path.read_text(encoding="utf-8"))
    del bco_doc["execution_domain"]
    bco_bytes = (json.dumps(bco_doc, indent=2) + "\n").encode("utf-8")
    bco_path.write_bytes(bco_bytes)
    new_bco_sha = hashlib.sha256(bco_bytes).hexdigest()

    manifest_path = crate_dir / "ro-crate-metadata.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for node in manifest["@graph"]:
        if node.get("@id") == "bco.json":
            node["sha256"] = new_bco_sha
            node["contentSize"] = str(len(bco_bytes))
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    bad_bco_report = verify_offline_replay_crate(crate_dir, verify_bco=True)
    assert bad_bco_report["ok"] is False
    assert bad_bco_report["status"] == "tampered_or_incomplete"
    assert bad_bco_report["bco"]["present"] is True
    assert bad_bco_report["bco"]["valid"] is False
    assert "execution_domain" in bad_bco_report["bco"]["missing_domains"]


def test_auxiliary_manifest_and_receipt_hashes_are_verified(tmp_path: Path) -> None:
    crate_dir = _build_real_offline_crate(tmp_path, rel_name="crates/aux_test")
    table_bytes = (crate_dir / "outputs" / "table1.csv").read_bytes()
    good_sha = hashlib.sha256(table_bytes).hexdigest()

    # Valid receipt.json passes
    receipt_path = crate_dir / "receipt.json"
    receipt_path.write_text(
        json.dumps({"files": [{"rel_path": "outputs/table1.csv", "sha256": good_sha}]}),
        encoding="utf-8",
    )
    ok_rep = verify_offline_replay_crate(crate_dir)
    assert ok_rep["status"] == "verified_intact"

    # Tampered hash inside manifest.json is caught
    (crate_dir / "manifest.json").write_text(
        json.dumps({"files": {"outputs/table1.csv": "f" * 64}}),
        encoding="utf-8",
    )
    bad_rep = verify_offline_replay_crate(crate_dir)
    assert bad_rep["ok"] is False
    assert bad_rep["status"] == "tampered_or_incomplete"
    assert any(
        t["rel_path"] == "outputs/table1.csv" and t["source"] == "manifest.json"
        for t in bad_rep["tampered_files"]
    )


def test_absolute_path_and_url_escape_and_missing_create_action_and_optional_bco(
    tmp_path: Path,
) -> None:
    # Absolute paths and external URLs injected into @graph are blocked as path escapes
    crate_dir = _build_real_offline_crate(tmp_path, rel_name="crates/abs_escape")
    manifest_path = crate_dir / "ro-crate-metadata.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for bad_ref in ("/etc/passwd", "C:\\Windows\\win.ini", "https://evil.example/data.bin"):
        manifest["@graph"].append(
            {
                "@id": bad_ref,
                "@type": "File",
                "name": "evil",
                "sha256": "0" * 64,
            }
        )
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    escape_rep = verify_offline_replay_crate(crate_dir)
    assert escape_rep["ok"] is False
    assert escape_rep["status"] == "tampered_or_incomplete"
    caught_refs = {item["ref"] for item in escape_rep["path_escape_attempts"]}
    assert {"/etc/passwd", "C:\\Windows\\win.ini", "https://evil.example/data.bin"} <= caught_refs

    # Missing CreateAction -> invalid_crate
    no_action_dir = _build_real_offline_crate(tmp_path, rel_name="crates/no_create_action")
    no_action_manifest_path = no_action_dir / "ro-crate-metadata.json"
    no_action_manifest = json.loads(no_action_manifest_path.read_text(encoding="utf-8"))
    no_action_manifest["@graph"] = [
        node for node in no_action_manifest["@graph"] if node.get("@type") != "CreateAction"
    ]
    no_action_manifest_path.write_text(json.dumps(no_action_manifest, indent=2), encoding="utf-8")
    no_action_rep = verify_offline_replay_crate(no_action_dir)
    assert no_action_rep["ok"] is False
    assert no_action_rep["status"] == "invalid_crate"
    assert no_action_rep["ro_crate"]["has_create_action"] is False

    # Optional bco.json omitted from crate still validates as verified_intact
    no_bco_dir = _build_real_offline_crate(tmp_path, rel_name="crates/no_bco")
    (no_bco_dir / "bco.json").unlink()
    no_bco_manifest_path = no_bco_dir / "ro-crate-metadata.json"
    no_bco_manifest = json.loads(no_bco_manifest_path.read_text(encoding="utf-8"))
    no_bco_manifest["@graph"] = [
        node for node in no_bco_manifest["@graph"] if node.get("@id") != "bco.json"
    ]
    for node in no_bco_manifest["@graph"]:
        if node.get("@id") == "./" and isinstance(node.get("hasPart"), list):
            node["hasPart"] = [p for p in node["hasPart"] if p.get("@id") != "bco.json"]
    no_bco_manifest_path.write_text(json.dumps(no_bco_manifest, indent=2), encoding="utf-8")
    no_bco_rep = verify_offline_replay_crate(no_bco_dir, verify_bco=True)
    assert no_bco_rep["ok"] is True
    assert no_bco_rep["status"] == "verified_intact"
    assert no_bco_rep["bco"]["present"] is False
    assert no_bco_rep["bco"]["valid"] is None
