"""Tests for P2-06: Path-jailed CAS exporter, RO-Crate 1.1 JSON-LD & IEEE 2791 BCO packager."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from manusift_primitives.cas import CasStore

from manusift_sandbox.exporter import (
    BCO_SPEC_VERSION,
    RO_CRATE_CONTEXT,
    PathJailError,
    build_bco_skeleton,
    build_ro_crate_manifest,
    export_cas_bundle,
    resolve_jailed_export_path,
)
from manusift_sandbox.time_travel import build_time_travel_env, plan_time_travel_env

# ---------------------------------------------------------------------------
# 1. Path Jail Security Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_rel",
    [
        "",
        "   ",
        ".",
        "..",
        "../outside.txt",
        "sub/../../outside.txt",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:\\temp\\escape.txt",
        "C:drive_rel.txt",
        "good/dir\x00evil.txt",
        "dir:stream/file.txt",
    ],
)
def test_resolve_jailed_export_path_blocks_escapes(tmp_path: Path, bad_rel: str) -> None:
    jail = tmp_path / "export_jail"
    jail.mkdir()
    with pytest.raises(PathJailError) as exc_info:
        resolve_jailed_export_path(jail, bad_rel)
    assert exc_info.value.error_code == "PATH_TRAVERSAL_BLOCKED"


def test_resolve_jailed_export_path_blocks_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jail = tmp_path / "export_jail"
    outside = tmp_path / "outside_secret"
    jail.mkdir()
    outside.mkdir()
    link_dir = jail / "escape_link"

    created_real_symlink = False
    try:
        os.symlink(outside, link_dir, target_is_directory=True)
        created_real_symlink = True
    except OSError:
        created_real_symlink = False

    if created_real_symlink:
        with pytest.raises(PathJailError) as exc_info:
            resolve_jailed_export_path(jail, "escape_link/stolen.txt")
        assert exc_info.value.error_code == "PATH_TRAVERSAL_BLOCKED"
    else:
        # Always verify symlink guard deterministically even on unprivileged Windows hosts
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self.name == "escape_link":
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)
        with pytest.raises(PathJailError) as exc_info:
            resolve_jailed_export_path(jail, "escape_link/stolen.txt")
        assert exc_info.value.error_code == "PATH_TRAVERSAL_BLOCKED"


def test_resolve_jailed_export_path_accepts_nested_safe_path(tmp_path: Path) -> None:
    jail = tmp_path / "export_jail"
    jail.mkdir()
    resolved = resolve_jailed_export_path(jail, "crates/paper_01/ro-crate-metadata.json")
    assert (
        resolved.relative_to(jail.resolve()).as_posix() == "crates/paper_01/ro-crate-metadata.json"
    )


# ---------------------------------------------------------------------------
# 2. Artifact, Lockfile, Container Recipe & Full RO-Crate 1.1 + BCO Export
# ---------------------------------------------------------------------------


def test_export_artifact_lockfile_and_container_recipes(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    jail = tmp_path / "exports"
    jail.mkdir()

    # Artifact export
    raw_csv = b"metric,value\nf1,0.923\n"
    csv_sha, _ = cas.put_bytes(raw_csv)
    art_res = export_cas_bundle(
        cas,
        jail,
        "tables/table1.csv",
        export_format="artifact",
        sha256=csv_sha,
    )
    assert art_res["ok"] is True
    assert art_res["sha256"] == csv_sha
    assert art_res["bytes"] == len(raw_csv)
    assert (jail / "tables" / "table1.csv").read_bytes() == raw_csv

    # Plan & build time-travel env, then export lockfile & container recipes
    plan = plan_time_travel_env(pub_date="2024-03-01", detected_languages=["python"])
    built = build_time_travel_env(plan, cas, backend="uv", requirements_text="numpy==1.26.4\n")
    combined_env = {**plan, **built}

    lock_res = export_cas_bundle(
        cas,
        jail,
        "envs/requirements.lock",
        export_format="lockfile",
        env_spec=combined_env,
    )
    assert lock_res["ok"] is True
    assert lock_res["sha256"] == built["lockfile_sha256"]
    assert "numpy==1.26.4" in (jail / "envs" / "requirements.lock").read_text(encoding="utf-8")

    recipe_res = export_cas_bundle(
        cas,
        jail,
        "recipes",
        export_format="container_recipe",
        env_spec=combined_env,
    )
    assert recipe_res["ok"] is True
    assert recipe_res["files_written"] == ["Apptainer.def", "Dockerfile"]
    assert "USER 65534:65534" in (jail / "recipes" / "Dockerfile").read_text(encoding="utf-8")
    assert "Bootstrap: docker" in (jail / "recipes" / "Apptainer.def").read_text(encoding="utf-8")


def test_full_ro_crate_1_1_and_bco_export_roundtrip(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    jail = tmp_path / "exports"
    jail.mkdir()

    table_bytes = b"method,score\nbaseline,81.2\nours,86.4\n"
    table_sha, _ = cas.put_bytes(table_bytes)

    plan = plan_time_travel_env(pub_date="2024-06-01", detected_languages=["python", "r"])
    built = build_time_travel_env(plan, cas, backend="uv", requirements_text="scipy==1.13.1\n")
    env_spec = {**plan, **built}

    bundle_meta = {
        "bundle_id": "bndl_abcdef0123456789",
        "title": "Deterministic Benchmark Reproduction Study",
        "doi": "10.1000/repro.2024.001",
        "pub_date": "2024-06-01",
        "primary_path": "paper.pdf",
    }
    ledger = {
        "bundle_id": "bndl_abcdef0123456789",
        "achieved_tier": "L4_FULL_REPRODUCED",
        "ceiling_tier": "L4_FULL_REPRODUCED",
        "verdict": "reproduced_exact",
        "checks": [
            {
                "check_id": "chk_table1",
                "category": "table_numeric_diff",
                "status": "reproduced_exact",
                "summary": "All Table 1 cells within half-ULP tolerance",
            }
        ],
        "blockers": [],
    }

    exported = export_cas_bundle(
        cas,
        jail,
        "crates/study_01",
        export_format="offline_replay_crate",
        bundle_meta=bundle_meta,
        ledger=ledger,
        env_spec=env_spec,
        extra_blobs=[
            {"rel_path": "outputs/table1.csv", "sha256": table_sha, "mime_type": "text/csv"}
        ],
    )
    assert exported["ok"] is True
    assert exported["format"] == "offline_replay_crate"
    crate_dir = Path(exported["exported_path"])
    expected_files = {
        "bco.json",
        "env/Apptainer.def",
        "env/Dockerfile",
        "env/lockfile.txt",
        "env_spec.json",
        "ledger.json",
        "outputs/table1.csv",
        "ro-crate-metadata.json",
    }
    assert expected_files.issubset(set(exported["files_written"]))

    # Validate RO-Crate 1.1 JSON-LD structure & every file's SHA-256 + contentSize
    manifest = json.loads((crate_dir / "ro-crate-metadata.json").read_text(encoding="utf-8"))
    assert manifest["@context"] == RO_CRATE_CONTEXT
    graph_by_id = {node["@id"]: node for node in manifest["@graph"]}
    assert (
        graph_by_id["ro-crate-metadata.json"]["conformsTo"]["@id"]
        == "https://w3id.org/ro/crate/1.1"
    )
    assert graph_by_id["./"]["@type"] == "Dataset"
    assert graph_by_id["#paper"]["@type"] == "ScholarlyArticle"
    assert graph_by_id["#environment"]["@type"] == "SoftwareApplication"
    assert graph_by_id["#reproduction-action"]["@type"] == "CreateAction"

    file_nodes = [node for node in manifest["@graph"] if node.get("@type") == "File"]
    assert len(file_nodes) == 7
    for fnode in file_nodes:
        disk_file = crate_dir / fnode["@id"]
        raw = disk_file.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == fnode["sha256"]
        assert str(len(raw)) == fnode["contentSize"]

    # Validate IEEE 2791-2020 BCO skeleton
    bco = json.loads((crate_dir / "bco.json").read_text(encoding="utf-8"))
    assert bco["spec_version"] == BCO_SPEC_VERSION
    assert len(bco["etag"]) == 64
    for domain in (
        "provenance_domain",
        "usability_domain",
        "execution_domain",
        "io_domain",
        "error_domain",
    ):
        assert domain in bco
    assert bco["error_domain"]["empirical_error"]["achieved_tier"] == "L4_FULL_REPRODUCED"
    assert bco["error_domain"]["algorithmic_error"]["never_guessed"] is True

    # Direct helper unit checks
    direct_manifest = build_ro_crate_manifest(bundle_meta, ledger, [], env_spec=env_spec)
    assert direct_manifest["@context"] == RO_CRATE_CONTEXT
    direct_bco = build_bco_skeleton(bundle_meta, ledger, env_spec=env_spec)
    assert direct_bco["etag"] == bco["etag"]
