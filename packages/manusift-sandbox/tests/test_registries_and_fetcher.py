"""Tests for P2-02: 18-registry resolver, polite-pool governor, SSRF/zip-bomb/pickle guards & CAS fetch."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import tarfile
import zipfile
from pathlib import Path

import httpx
import pytest
from manusift_primitives.cas import CasStore

from manusift_sandbox.fetcher import (
    ArchiveBombError,
    ChecksumMismatchError,
    FetchBudgetError,
    FetchSecurityError,
    fetch_artifact_to_cas,
    safe_unpack_archive,
    scan_pickle_bytes,
    validate_fetch_url,
)
from manusift_sandbox.registries import (
    REGISTRY_SPECS,
    TokenBucketGovernor,
    classify_artifact_ref,
    parse_fair_signposting_links,
    resolve_registry_artifact,
)

# ---------------------------------------------------------------------------
# 1. Registry Specs & All 18+ Classifiers
# ---------------------------------------------------------------------------


def test_registry_specs_contains_all_required_registries() -> None:
    required = {
        "crossref",
        "openalex",
        "semantic_scholar",
        "arxiv",
        "pubmed_pmc",
        "openreview",
        "zenodo",
        "figshare",
        "dryad",
        "harvard_dataverse",
        "osf",
        "icpsr",
        "software_heritage",
        "github",
        "gitlab",
        "huggingface",
        "geo_sra_ena",
        "rcsb_pdb",
        "materials_project",
    }
    assert required.issubset(set(REGISTRY_SPECS.keys()))
    assert REGISTRY_SPECS["arxiv"]["min_interval_s"] == 3.0
    assert REGISTRY_SPECS["arxiv"]["concurrency"] == 1
    assert REGISTRY_SPECS["pubmed_pmc"]["rate_limit_rps"] == 3.0
    assert REGISTRY_SPECS["crossref"]["rate_limit_rps"] == 10.0
    assert REGISTRY_SPECS["semantic_scholar"]["rate_limit_rps"] == 1.0


@pytest.mark.parametrize(
    ("ref", "expected_registry", "expected_id_substr", "expected_tier"),
    [
        ("10.1038/s41586-021-03819-2", "crossref", "10.1038/s41586-021-03819-2", "open"),
        ("https://openalex.org/W2741809807", "openalex", "W2741809807", "open"),
        ("CorpusID:215416146", "semantic_scholar", "CorpusID:215416146", "open"),
        ("https://arxiv.org/abs/2301.12345v2", "arxiv", "2301.12345v2", "open"),
        ("PMC9876543", "pubmed_pmc", "PMC9876543", "open"),
        ("PMID:34567890", "pubmed_pmc", "PMID:34567890", "open"),
        ("https://openreview.net/forum?id=AbCdEf1234", "openreview", "AbCdEf1234", "open"),
        ("https://zenodo.org/records/1234567", "zenodo", "zenodo:1234567", "open"),
        ("10.6084/m9.figshare.9988776", "figshare", "figshare:9988776", "open"),
        ("10.5061/dryad.abc123def", "dryad", "10.5061/dryad.abc123def", "open"),
        ("10.7910/DVN/XYZ123", "harvard_dataverse", "10.7910/DVN/XYZ123", "open"),
        ("https://osf.io/abc12/", "osf", "abc12", "open"),
        (
            "https://www.icpsr.umich.edu/web/ICPSR/studies/34567",
            "icpsr",
            "ICPSR-34567",
            "dua_nda_restricted",
        ),
        (
            "swh:1:dir:94a9ed024d3859793618152ea559a168bbcbb5e2",
            "software_heritage",
            "swh:1:dir:94a9ed024d3859793618152ea559a168bbcbb5e2",
            "open",
        ),
        ("https://github.com/org-name/paper-repro.git", "github", "org-name/paper-repro", "open"),
        ("https://gitlab.com/lab/group/project", "gitlab", "lab/group/project", "open"),
        ("https://huggingface.co/datasets/allenai/c4", "huggingface", "allenai/c4", "open"),
        (
            "https://huggingface.co/meta-llama/Llama-3-8B",
            "huggingface",
            "meta-llama/Llama-3-8B",
            "open",
        ),
        ("GSE123456", "geo_sra_ena", "GSE123456", "open"),
        ("SRR12345678", "geo_sra_ena", "SRR12345678", "open"),
        ("https://www.rcsb.org/structure/1UBQ", "rcsb_pdb", "1UBQ", "open"),
        ("mp-149", "materials_project", "mp-149", "open"),
    ],
)
def test_classify_artifact_ref_all_registries(
    ref: str,
    expected_registry: str,
    expected_id_substr: str,
    expected_tier: str,
) -> None:
    res = classify_artifact_ref(ref)
    assert res["registry"] == expected_registry
    assert expected_id_substr in res["canonical_id"]
    assert res["access_tier"] == expected_tier


@pytest.mark.parametrize(
    "restricted_ref",
    [
        "https://www.icpsr.umich.edu/web/ICPSR/studies/38123",
        "10.3886/ICPSR04567.v2",
        "https://physionet.org/content/mimiciv/2.2/",
        "phs000424.v8.p2",
        "Individual participant data are available upon reasonable request from the authors.",
    ],
)
def test_restricted_data_hard_gate_never_fetches(restricted_ref: str) -> None:
    called = False

    def _fail_handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(_fail_handler))
    try:
        res = resolve_registry_artifact(restricted_ref, allow_network=True, http_client=client)
    finally:
        client.close()

    assert called is False, "Restricted dataset MUST never initiate network calls"
    assert res["access_tier"] == "dua_nda_restricted"
    assert res["error_code"] == "E_POLICY_NDA_REQUIRED"
    assert res["blocker_certificate"] is not None
    assert res["blocker_certificate"]["blocker_code"] == "E_POLICY_NDA_REQUIRED"
    assert res["never_guessed"] is True


def test_parse_fair_signposting_links() -> None:
    header = (
        '<https://doi.org/10.5281/zenodo.1234567> ; rel="cite-as", '
        '<https://zenodo.org/api/records/1234567> ; rel="describedby" ; type="application/json", '
        '<https://zenodo.org/records/1234567/files/data.csv> ; rel="item" ; type="text/csv" ; title="Table 1, raw", '
        '<https://creativecommons.org/licenses/by/4.0/> ; rel="license"'
    )
    links = parse_fair_signposting_links(header)
    rels = [item["rel"] for item in links]
    assert rels == ["cite-as", "describedby", "item", "license"]
    assert all(item["fair_signposting"] == "true" for item in links)
    assert links[2]["title"] == "Table 1, raw"
    assert links[2]["type"] == "text/csv"


def test_token_bucket_governor_deterministic_clock() -> None:
    now = [100.0]
    slept: list[float] = []

    def _clock() -> float:
        return now[0]

    def _sleep(sec: float) -> None:
        slept.append(sec)
        now[0] += sec

    gov = TokenBucketGovernor(clock=_clock, sleep_fn=_sleep)

    # arXiv: 1 req / 3s, concurrency=1
    first = gov.acquire("arxiv", block=False)
    assert first["allowed"] is True
    assert first["concurrency"] == 1

    second = gov.acquire("arxiv", block=False)
    assert second["allowed"] is False
    assert second["wait_seconds"] == pytest.approx(3.0, abs=1e-3)

    # Blocking acquire advances fake clock cleanly
    third = gov.acquire("arxiv", block=True)
    assert third["allowed"] is True
    assert slept == [pytest.approx(3.0, abs=1e-3)]

    # GitHub auth vs unauth rates differ cleanly
    unauth = gov.get_policy("github", authenticated=False)
    auth = gov.get_policy("github", authenticated=True)
    assert auth["rate_limit_rps"] > unauth["rate_limit_rps"] * 50

    headers = gov.polite_headers("crossref", mailto="researcher@example.edu")
    assert "mailto:researcher@example.edu" in headers["User-Agent"]


def test_resolve_registry_artifact_mock_network_and_cache(tmp_path: Path) -> None:
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if "zenodo.org/api/records/1234567" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "metadata": {"title": "Repro Study", "license": {"id": "cc-by-4.0"}},
                    "files": [{"key": "results.csv", "size": 512, "checksum": "md5:abc123"}],
                },
                headers={
                    "Link": '<https://doi.org/10.5281/zenodo.1234567>; rel="cite-as"',
                    "ETag": '"v1"',
                },
            )
        if "dataverse.harvard.edu" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "latestVersion": {
                            "UNF": "UNF:6:abcd1234==",
                            "license": {"name": "CC0 1.0"},
                            "files": [
                                {
                                    "dataFile": {
                                        "filename": "panel.tab",
                                        "filesize": 1024,
                                        "unf": "UNF:6:file5678==",
                                        "checksum": {"type": "SHA-256", "value": "deadbeef"},
                                    }
                                }
                            ],
                        }
                    }
                },
            )
        return httpx.Response(429, headers={"Retry-After": "12"})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        r1 = resolve_registry_artifact(
            "https://zenodo.org/records/1234567",
            allow_network=True,
            mailto="ops@example.org",
            cache_dir=tmp_path,
            http_client=client,
        )
        assert r1["ok"] is True
        assert r1["cache_hit"] is False
        assert r1["metadata"]["license"] == "cc-by-4.0"
        assert r1["metadata"]["checksums"][0]["checksum"] == "md5:abc123"
        assert r1["signposting_links"][0]["rel"] == "cite-as"

        # Second call hits disk cache without HTTP call
        r2 = resolve_registry_artifact(
            "https://zenodo.org/records/1234567",
            allow_network=True,
            cache_dir=tmp_path,
            http_client=client,
        )
        assert r2["cache_hit"] is True
        assert call_count == 1

        # Harvard Dataverse UNF resolution
        dv = resolve_registry_artifact(
            "10.7910/DVN/ABC123",
            allow_network=True,
            http_client=client,
        )
        assert dv["ok"] is True
        assert dv["metadata"]["unf"] == "UNF:6:abcd1234=="

        # Rate-limited 429 response
        rl = resolve_registry_artifact(
            "https://osf.io/abc12/",
            allow_network=True,
            http_client=client,
        )
        assert rl["ok"] is False
        assert rl["error_code"] == "E_RESOLVE_RATE_LIMITED"
        assert rl["retry_after_s"] == 12.0
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 2. SSRF & Domain Allowlist Guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://zenodo.org/records/1",
        "file:///etc/passwd",
        "https://user:pass@zenodo.org/records/1",
        "https://127.0.0.1/secret",
        "https://10.0.0.5/internal",
        "https://172.16.1.2/internal",
        "https://192.168.1.10/router",
        "https://169.254.169.254/latest/meta-data/",
        "https://0.0.0.0/",
        "https://[::1]/local",
        "https://[fe80::1]/link",
        "https://[fc00::1]/ula",
        "https://[::ffff:127.0.0.1]/mapped",
        "https://2130706433/int-loopback",
        "https://localhost/admin",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://evil-untrusted-host.example/payload.bin",
    ],
)
def test_validate_fetch_url_blocks_ssrf_and_unlisted_domains(bad_url: str) -> None:
    with pytest.raises(FetchSecurityError):
        validate_fetch_url(bad_url)


def test_validate_fetch_url_accepts_allowlisted_https() -> None:
    res = validate_fetch_url("https://zenodo.org/records/12345/files/model.safetensors")
    assert res["allowed"] is True
    assert res["hostname"] == "zenodo.org"


# ---------------------------------------------------------------------------
# 3. Pure-Bytes Static Pickle Opcode Scanner (ZERO `import pickle`)
# ---------------------------------------------------------------------------


def _build_proto4_stack_global_payload(module: str, name: str, arg: str = "id") -> bytes:
    """Construct raw pickle protocol 4 bytes manually without importing pickle."""
    mod_b = module.encode("utf-8")
    name_b = name.encode("utf-8")
    arg_b = arg.encode("utf-8")
    body = (
        bytes([0x8C, len(mod_b)])
        + mod_b
        + bytes([0x94])  # MEMOIZE
        + bytes([0x8C, len(name_b)])
        + name_b
        + bytes([0x94])  # MEMOIZE
        + bytes([0x93])  # STACK_GLOBAL
        + bytes([0x8C, len(arg_b)])
        + arg_b
        + bytes([0x85])  # TUPLE1
        + b"R."  # REDUCE, STOP
    )
    return b"\x80\x04\x95" + struct.pack("<Q", len(body)) + body


def test_scan_pickle_bytes_catches_malicious_payloads_across_protocols() -> None:
    # Protocol 0 GLOBAL + REDUCE calling os.system
    proto0 = b"cos\nsystem\n(S'echo pwned'\ntR."
    res0 = scan_pickle_bytes(proto0)
    assert res0["safe"] is False
    assert any(f["module"] == "os" and f["name"] == "system" for f in res0["findings"])

    # Protocol 0 INST calling subprocess.Popen
    proto0_inst = b"(S'ls'\ni" + b"subprocess\nPopen\n."
    res_inst = scan_pickle_bytes(proto0_inst)
    assert res_inst["safe"] is False
    assert any(f["opcode"] == "INST" and f["module"] == "subprocess" for f in res_inst["findings"])

    # Protocol 4 FRAME + SHORT_BINUNICODE + STACK_GLOBAL calling builtins.eval
    proto4 = _build_proto4_stack_global_payload("builtins", "eval", "1+1")
    res4 = scan_pickle_bytes(proto4)
    assert res4["safe"] is False
    assert res4["protocol"] == 4
    assert any(f["module"] == "builtins" and f["name"] == "eval" for f in res4["findings"])

    # ZIP-wrapped PyTorch .pt checkpoint containing malicious data.pkl
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("archive/data.pkl", _build_proto4_stack_global_payload("posix", "system", "sh"))
    res_pt = scan_pickle_bytes(zip_buf.getvalue())
    assert res_pt["safe"] is False
    assert "archive/data.pkl" in res_pt["scanned_members"]
    assert any(f["module"] == "posix" for f in res_pt["findings"])


def test_scan_pickle_bytes_passes_benign_payloads() -> None:
    # Benign protocol 4 dict: {"acc": 95}
    body = b"}\x94\x8c\x03acc\x94K_s."
    benign_dict = b"\x80\x04\x95" + struct.pack("<Q", len(body)) + body
    res_dict = scan_pickle_bytes(benign_dict)
    assert res_dict["safe"] is True
    assert res_dict["findings"] == []

    # Benign OrderedDict global in protocol 4
    benign_od = _build_proto4_stack_global_payload("collections", "OrderedDict", "")
    res_od = scan_pickle_bytes(benign_od)
    assert res_od["safe"] is True
    assert "collections.OrderedDict" in res_od["globals_found"]


# ---------------------------------------------------------------------------
# 4. Bomb-Safe Archive Unpacker & Streaming CAS Fetcher
# ---------------------------------------------------------------------------


def test_safe_unpack_archive_valid_and_rejections(tmp_path: Path) -> None:
    # Valid ZIP
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data/table.csv", "a,b\n1,2\n")
    out_good = safe_unpack_archive(good_zip, tmp_path / "out_good")
    assert out_good["ok"] is True
    assert out_good["members"] == ["data/table.csv"]
    assert (tmp_path / "out_good" / "data" / "table.csv").read_text(
        encoding="utf-8"
    ) == "a,b\n1,2\n"

    # Zip-slip traversal
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with pytest.raises(ArchiveBombError) as slip_exc:
        safe_unpack_archive(slip_zip, tmp_path / "out_slip")
    assert slip_exc.value.error_code == "E_INGEST_ARCHIVE_BOMB"

    # Zip symlink rejection
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("link.txt")
        zi.create_system = 3
        zi.external_attr = 0o120777 << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ArchiveBombError) as sym_exc:
        safe_unpack_archive(sym_zip, tmp_path / "out_sym")
    assert sym_exc.value.error_code == "E_INGEST_ARCHIVE_BOMB"

    # Compression ratio bomb (512KB of zeroes compresses > 500:1)
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", b"\x00" * (512 * 1024))
    with pytest.raises(ArchiveBombError) as bomb_exc:
        safe_unpack_archive(bomb_zip, tmp_path / "out_bomb", max_compression_ratio=100.0)
    assert bomb_exc.value.error_code == "E_INGEST_ARCHIVE_BOMB"

    # Tar symlink rejection
    sym_tar = tmp_path / "sym.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("badlink")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/shadow"
        tf.addfile(ti)
    with pytest.raises(ArchiveBombError) as tar_exc:
        safe_unpack_archive(sym_tar, tmp_path / "out_tar")
    assert tar_exc.value.error_code == "E_INGEST_ARCHIVE_BOMB"


def test_fetch_artifact_to_cas_streaming_checksum_budget_and_pickle_quarantine(
    tmp_path: Path,
) -> None:
    cas = CasStore(tmp_path / "cas")
    csv_bytes = b"model,acc\nours,94.2\n"
    csv_sha = hashlib.sha256(csv_bytes).hexdigest()
    evil_pkl = b"cos\nsystem\n(S'rm -rf /'\ntR."

    def _handler(request: httpx.Request) -> httpx.Response:
        url_s = str(request.url)
        if url_s.endswith("results.csv"):
            return httpx.Response(200, content=csv_bytes, headers={"content-type": "text/csv"})
        if url_s.endswith("evil.pkl"):
            return httpx.Response(
                200, content=evil_pkl, headers={"content-type": "application/octet-stream"}
            )
        if url_s.endswith("redirect-ssrf"):
            return httpx.Response(
                302, headers={"Location": "https://169.254.169.254/latest/meta-data/"}
            )
        return httpx.Response(200, content=b"x" * 2048)

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        # 1. Valid streaming CAS fetch + SHA-256 verification
        res = fetch_artifact_to_cas(
            "https://zenodo.org/records/1/files/results.csv",
            cas,
            expected_sha256=csv_sha,
            http_client=client,
        )
        assert res["ok"] is True
        assert res["sha256"] == csv_sha
        assert res["cas_uri"] == f"manusift://cas/{csv_sha}"
        assert res["resource_handle"].uri == f"manusift://cas/{csv_sha}"
        assert cas.get_bytes(csv_sha) == csv_bytes

        # 2. Checksum mismatch rejected
        with pytest.raises(ChecksumMismatchError):
            fetch_artifact_to_cas(
                "https://zenodo.org/records/1/files/results.csv",
                cas,
                expected_sha256="0" * 64,
                http_client=client,
            )

        # 3. Byte budget exceeded rejected
        with pytest.raises(FetchBudgetError) as b_exc:
            fetch_artifact_to_cas(
                "https://zenodo.org/records/1/files/large.bin",
                cas,
                max_bytes_budget=1024,
                http_client=client,
            )
        assert b_exc.value.error_code == "E_POLICY_BUDGET_EXCEEDED"

        # 4. SSRF redirect target blocked
        with pytest.raises(FetchSecurityError) as r_exc:
            fetch_artifact_to_cas(
                "https://zenodo.org/records/1/files/redirect-ssrf",
                cas,
                http_client=client,
            )
        assert r_exc.value.error_code == "E_FETCH_SSRF_BLOCKED"

        # 5. Malicious pickle payload quarantined
        q_res = fetch_artifact_to_cas(
            "https://huggingface.co/org/repo/resolve/main/evil.pkl",
            cas,
            http_client=client,
        )
        assert q_res["ok"] is False
        assert q_res["error_code"] == "E_FETCH_UNSAFE_PICKLE"
        assert q_res["security_report"]["quarantined"] is True
        assert q_res["security_report"]["pickle_scan"]["safe"] is False
        assert json.loads(json.dumps(q_res["handle"]))["sha256"] == q_res["sha256"]
    finally:
        client.close()
