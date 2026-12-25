"""Unit tests for Layer 0 CAS store, SHA-256 blobs, traversal blocking, and atomic writes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

import pytest

from manusift_primitives.cas import (
    CasStore,
    atomic_write_bytes,
    atomic_write_json,
    compute_bundle_hash,
    validate_archive_member_path,
)


def test_cas_sha256_blobs_and_put_file(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    payload = b"ManuSift v0.4 deterministic blob payload \x00\xff"
    expected_sha = hashlib.sha256(payload).hexdigest()

    digest, blob = cas.put_bytes(payload)
    assert digest == expected_sha
    assert (
        blob == cas.root / "blobs" / "sha256" / expected_sha[:2] / expected_sha[2:4] / expected_sha
    )
    assert cas.has_blob(digest) is True
    assert cas.get_bytes(digest) == payload

    # Idempotent second put
    digest2, blob2 = cas.put_bytes(payload)
    assert (digest2, blob2) == (digest, blob)

    # put_file streams and deduplicates identically
    src = tmp_path / "sample.bin"
    src.write_bytes(payload)
    digest3, blob3 = cas.put_file(src)
    assert digest3 == expected_sha
    assert blob3 == blob

    # put_file on new file creates blob
    src_new = tmp_path / "new.txt"
    src_new.write_text("hello utf-8 世界", encoding="utf-8")
    d_new, b_new = cas.put_file(src_new)
    assert cas.get_bytes(d_new) == "hello utf-8 世界".encode()
    assert b_new.is_file()

    # Invalid inputs
    with pytest.raises(FileNotFoundError):
        cas.put_file(tmp_path / "missing.bin")
    with pytest.raises(FileNotFoundError):
        cas.put_file(tmp_path)
    with pytest.raises(ValueError):
        cas.blob_path("not-a-sha256")
    with pytest.raises(FileNotFoundError):
        cas.get_bytes("0" * 64)


def test_cas_bundle_hash_dirs_manifests_and_zero_pickle(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    assert not hasattr(cas, "ir_path")

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\ncontent\n%%EOF\n")
    c1 = tmp_path / "table1.csv"
    c1.write_text("a,b\n1,2\n", encoding="utf-8")
    c2 = tmp_path / "table2.csv"
    c2.write_text("x,y\n3,4\n", encoding="utf-8")

    # Deterministic regardless of companion order, ignores invalid companion paths
    h1 = compute_bundle_hash(pdf, [c1, c2, tmp_path, Path(""), tmp_path / "ghost.csv"])
    h2 = cas.compute_bundle_hash(pdf, [c2, c1])
    assert h1 == h2
    assert len(h1) == 16

    with pytest.raises(FileNotFoundError):
        compute_bundle_hash(Path(""), [])
    with pytest.raises(FileNotFoundError):
        compute_bundle_hash(tmp_path, [])

    # Manifest & JSON IR paths under bundles/<bundle_id>/
    assert cas.bundle_dir(h1) == cas.root / "bundles" / h1
    assert cas.ir_json_path(h1) == cas.root / "bundles" / h1 / "bundle_ir.json"
    assert cas.read_manifest(h1) is None

    cas.write_manifest(h1, {"bundle_id": h1, "pages": 12, "title": "Test — α"})
    loaded = cas.read_manifest(h1)
    assert loaded == {"bundle_id": h1, "pages": 12, "title": "Test — α"}

    # Token validation blocks traversal and invalid chars
    for bad_tok in ("", ".", "..", "../evil", "a/b", "a\\b", "bad token", "x" * 81):
        with pytest.raises(ValueError):
            cas.bundle_dir(bad_tok)
        with pytest.raises(ValueError):
            cas.job_result_path(bad_tok)

    # Invalid CAS roots rejected
    for bad_root in ("", "   ", ".", "..", "C:", "C:."):
        with pytest.raises(ValueError):
            CasStore(bad_root)


def test_cas_resolve_safe_artifact_blocks_traversal(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    _, blob = cas.put_bytes(b"ok-content")
    rel = blob.relative_to(cas.root).as_posix()
    assert cas.resolve_safe_artifact(rel) == blob

    for attack in (
        "",
        "   ",
        "../secret.txt",
        "..\\secret.txt",
        "bundles/../../secret.txt",
        "/etc/passwd",
        "\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "C:secret.txt",
        f"{rel}\x00.png",
    ):
        with pytest.raises(ValueError):
            cas.resolve_safe_artifact(attack)

    with pytest.raises(FileNotFoundError):
        cas.resolve_safe_artifact("bundles/nonexistent/manifest.json")


def test_validate_archive_member_path_blocks_zip_slip() -> None:
    assert validate_archive_member_path("data/table1.csv") == PurePosixPath("data/table1.csv")
    assert validate_archive_member_path("nested\\sub\\fig2.xlsx") == PurePosixPath(
        "nested/sub/fig2.xlsx"
    )
    assert validate_archive_member_path("./clean/file.json") == PurePosixPath("clean/file.json")

    for bad in (
        "",
        "   ",
        ".",
        "./",
        "..",
        "../escape.csv",
        "a/../../escape.csv",
        "a\\..\\escape.csv",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "//server/share/file.csv",
        "C:/evil.csv",
        "C:\\evil.csv",
        "C:evil.csv",
        "dir/sub:stream.csv",
        "clean/bad\x00file.csv",
    ):
        with pytest.raises(ValueError, match="."):
            validate_archive_member_path(bad)


def test_atomic_write_bytes_and_json_utf8(tmp_path: Path) -> None:
    target_bin = tmp_path / "nested" / "blob.bin"
    atomic_write_bytes(target_bin, b"v1")
    assert target_bin.read_bytes() == b"v1"
    atomic_write_bytes(target_bin, b"v2-updated")
    assert target_bin.read_bytes() == b"v2-updated"

    target_json = tmp_path / "nested" / "record.json"
    obj = {"z": 1, "a": "café αβγ", "items": [1, 2, 3]}
    atomic_write_json(target_json, obj)
    raw = target_json.read_text(encoding="utf-8")
    assert json.loads(raw) == obj
    assert raw.endswith("\n")

    # No leftover .tmp files
    leftovers = sorted(target_json.parent.glob("*.tmp"))
    assert leftovers == []
