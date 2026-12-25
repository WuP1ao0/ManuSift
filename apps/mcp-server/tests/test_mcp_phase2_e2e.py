"""Phase 2 end-to-end MCP tests across JATS, sci_data, 18 registries, fetch, env_build, verifiers & RO-Crate export."""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
from pathlib import Path

import httpx
import numpy as np
import pytest
from manusift_mcp import ManuSiftContext, create_mcp_server
from manusift_sandbox.exporter import BCO_SPEC_VERSION, RO_CRATE_CONTEXT
from PIL import Image, ImageDraw

_SAMPLE_JATS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
  <front>
    <journal-meta>
      <journal-title>Journal of Deterministic Reproduction</journal-title>
    </journal-meta>
    <article-meta>
      <article-id pub-id-type="doi">10.1000/jdr.2024.0042</article-id>
      <article-id pub-id-type="pmc">PMC9988776</article-id>
      <title-group>
        <article-title>Lossless JATS Benchmark for Symbolic and Visual Reproduction</article-title>
      </title-group>
      <pub-date pub-type="epub">
        <year>2024</year><month>05</month><day>01</day>
      </pub-date>
      <abstract>
        <p>We evaluate deterministic verification pipelines using antibody RRID:AB_123456.</p>
      </abstract>
    </article-meta>
  </front>
  <body>
    <sec id="sec-methods">
      <title>Methods</title>
      <p>Conservation follows Newton's law and kinetic energy balance.</p>
      <disp-formula id="eq1">
        <label>(1)</label>
        <tex-math>E = 0.5 * m * v^2</tex-math>
      </disp-formula>
    </sec>
    <sec id="sec-results">
      <title>Results</title>
      <table-wrap id="tbl1">
        <label>Table 1</label>
        <caption><p>Primary benchmark metrics.</p></caption>
        <table>
          <thead>
            <tr><th rowspan="2">Model</th><th colspan="2">Benchmark</th></tr>
            <tr><th>Accuracy</th><th>F1</th></tr>
          </thead>
          <tbody>
            <tr><td>Baseline</td><td>0.812</td><td>0.790</td></tr>
            <tr><td>Ours</td><td>0.864</td><td>0.841</td></tr>
          </tbody>
        </table>
      </table-wrap>
      <p>Code: <ext-link xlink:href="https://github.com/repro-lab/jats-bench">GitHub</ext-link></p>
    </sec>
  </body>
</article>
"""


def _build_synthetic_figure_png(dest: Path, *, shift_px: int = 0) -> Path:
    img = Image.new("RGB", (128, 96), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([12, 10, 116, 84], outline=(30, 30, 30), width=2)
    pts = [
        (16, 76 - shift_px),
        (46, 56 - shift_px),
        (78, 38 - shift_px),
        (110, 22 - shift_px),
    ]
    draw.line(pts, fill=(20, 80, 220), width=3)
    img.save(dest, format="PNG")
    return dest


@pytest.mark.asyncio
async def test_phase2_jats_ingest_and_sci_data_query(tmp_path: Path) -> None:
    jats_file = tmp_path / "article.xml"
    jats_file.write_text(_SAMPLE_JATS_XML, encoding="utf-8")

    # Synthetic .npz and .csv.gz scientific datasets
    npz_file = tmp_path / "embeddings.npz"
    np.savez(
        npz_file,
        scores=np.array([[0.81, 0.79], [0.86, 0.84]], dtype=np.float64),
        labels=np.array([0, 1], dtype=np.int64),
    )
    csv_gz_file = tmp_path / "metrics.csv.gz"
    csv_lines = ["step,loss,acc"] + [
        f"{i},{1.0 / (i + 1):.4f},{0.5 + 0.01 * i:.4f}" for i in range(25)
    ]
    with gzip.open(csv_gz_file, "wt", encoding="utf-8") as gz:
        gz.write("\n".join(csv_lines) + "\n")

    ctx = ManuSiftContext(tmp_path / "ws_jats")
    try:
        server = create_mcp_server(context=ctx)

        # 1. JATS XML paper_ingest (jats_path only) + cache hit
        ing1 = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        sc1 = ing1.structured_content
        assert sc1["status"] == "ok"
        assert sc1["never_guessed"] is True
        assert sc1["payload"]["parser_tier"] == "jats_xml_lossless"
        assert sc1["payload"]["pub_date"] == "2024-05-01"
        assert sc1["payload"]["doi"] == "10.1000/jdr.2024.0042"
        assert sc1["payload"]["structure_counts"]["tables"] == 1
        assert sc1["budget_telemetry"]["parse_calls"] == 1
        bundle_id = sc1["payload"]["bundle_id"]

        ing2 = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        assert ing2.structured_content["budget_telemetry"]["cache_hit"] is True
        assert ing2.structured_content["budget_telemetry"]["parse_calls"] == 0

        # 2. bundle_inspect on JATS bundle
        insp = await server.call_tool("bundle_inspect", {"bundle_id": bundle_id})
        insp_sc = insp.structured_content
        assert insp_sc["status"] == "ok"
        assert insp_sc["payload"]["parser_tier"] == "jats_xml_lossless"
        assert insp_sc["payload"]["pub_date"] == "2024-05-01"
        assert insp_sc["payload"]["counts"]["tables"] == 1

        # 3. bundle_query(mode="sci_data") on .npz & .csv.gz (with truncation honesty!)
        npz_q = await server.call_tool(
            "bundle_query",
            {
                "bundle_id": bundle_id,
                "mode": "sci_data",
                "file_path": str(npz_file),
                "key": "scores",
            },
        )
        npz_sc = npz_q.structured_content
        assert npz_sc["status"] == "ok"
        assert npz_sc["payload"]["format"] == "npz"
        assert npz_sc["payload"]["allow_pickle"] is False
        assert npz_sc["payload"]["selected_key"] == "scores"
        assert set(npz_sc["payload"]["schema"]["keys"]) == {"labels", "scores"}
        assert npz_sc["payload"]["cas_uri"].startswith("manusift://cas/")

        csv_q = await server.call_tool(
            "bundle_query",
            {
                "bundle_id": bundle_id,
                "mode": "sci_data",
                "file_path": str(csv_gz_file),
                "limit": 5,
            },
        )
        csv_sc = csv_q.structured_content
        assert csv_sc["status"] == "ok"
        assert csv_sc["payload"]["format"] == "csv.gz"
        assert csv_sc["payload"]["truncated"] is True
        assert "truncated_rows" in csv_sc["payload"]["truncation_reasons"]
        assert len(csv_sc["payload"]["preview_rows"]) == 5
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase2_artifacts_resolve_18_registries_and_icpsr_nda_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = ManuSiftContext(tmp_path / "ws_reg")
    try:
        server = create_mcp_server(context=ctx)

        all_open_refs = [
            "10.1038/s41586-021-03819-2",
            "https://openalex.org/W2741809807",
            "CorpusID:215416146",
            "https://arxiv.org/abs/2301.12345v2",
            "PMC9876543",
            "https://openreview.net/forum?id=AbCdEf1234",
            "https://zenodo.org/records/1234567",
            "10.6084/m9.figshare.9988776",
            "10.5061/dryad.abc123def",
            "10.7910/DVN/XYZ123",
            "https://osf.io/abc12/",
            "swh:1:dir:94a9ed024d3859793618152ea559a168bbcbb5e2",
            "https://github.com/org-name/paper-repro",
            "https://gitlab.com/lab/group/project",
            "https://huggingface.co/datasets/allenai/c4",
            "GSE123456",
            "https://www.rcsb.org/structure/1UBQ",
            "mp-149",
        ]
        # Resolve in two batches of <=15 to verify full 18-registry coverage inline
        res1 = await server.call_tool("artifacts_resolve", {"urls_or_ids": all_open_refs[:10]})
        res2 = await server.call_tool("artifacts_resolve", {"urls_or_ids": all_open_refs[10:]})
        seen_regs = {r["registry"] for r in res1.structured_content["payload"]["resolved"]} | {
            r["registry"] for r in res2.structured_content["payload"]["resolved"]
        }
        expected_18_open = {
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
            "software_heritage",
            "github",
            "gitlab",
            "huggingface",
            "geo_sra_ena",
            "rcsb_pdb",
            "materials_project",
        }
        assert seen_regs == expected_18_open

        # ICPSR NDA hard block -> E_POLICY_NDA_REQUIRED + EXTERNAL_DATA_BLOCKED escalation
        icpsr = await server.call_tool(
            "artifacts_resolve",
            {"urls_or_ids": ["https://www.icpsr.umich.edu/web/ICPSR/studies/34567"]},
        )
        icpsr_sc = icpsr.structured_content
        assert icpsr_sc["status"] == "blocked_external"
        assert icpsr_sc["never_guessed"] is True
        assert icpsr_sc["payload"]["restricted_gates"][0]["registry"] == "icpsr"
        assert icpsr_sc["payload"]["restricted_gates"][0]["error_code"] == "E_POLICY_NDA_REQUIRED"
        assert (
            icpsr_sc["payload"]["blocker_certificates"][0]["blocker_code"]
            == "E_POLICY_NDA_REQUIRED"
        )
        assert any(e["code"] == "EXTERNAL_DATA_BLOCKED" for e in icpsr_sc["escalations"])

        # verify_links=True caches polite-pool lookup in StateDB.registry_cache
        http_calls = 0

        def _mock_handler(request: httpx.Request) -> httpx.Response:
            nonlocal http_calls
            http_calls += 1
            return httpx.Response(
                200,
                json={"metadata": {"title": "Cached Study", "license": {"id": "cc-by-4.0"}}},
                headers={"ETag": '"v42"'},
            )

        real_client_cls = httpx.Client

        def _fake_client(*args: object, **kwargs: object) -> httpx.Client:
            return real_client_cls(transport=httpx.MockTransport(_mock_handler))

        monkeypatch.setattr("manusift_sandbox.registries.httpx.Client", _fake_client)

        live1 = await server.call_tool(
            "artifacts_resolve",
            {"urls_or_ids": ["https://zenodo.org/records/1234567"], "verify_links": True},
        )
        e1 = live1.structured_content["payload"]["resolved"][0]
        assert e1["liveness"] == "reachable"
        assert e1["cache_hit"] is False
        assert http_calls == 1

        live2 = await server.call_tool(
            "artifacts_resolve",
            {"urls_or_ids": ["https://zenodo.org/records/1234567"], "verify_links": True},
        )
        e2 = live2.structured_content["payload"]["resolved"][0]
        assert e2["liveness"] == "cached_ok"
        assert e2["cache_hit"] is True
        assert http_calls == 1
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase2_artifacts_fetch_ssrf_nda_and_mocked_safe_cas_fetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = ManuSiftContext(tmp_path / "ws_fetch")
    try:
        server = create_mcp_server(context=ctx)

        # 1. SSRF private/metadata IP block
        ssrf = await server.call_tool(
            "artifacts_fetch",
            {"url_or_ref": "https://169.254.169.254/latest/meta-data/"},
        )
        ssrf_sc = ssrf.structured_content
        assert ssrf_sc["status"] == "failed_deterministic"
        assert ssrf.is_error is True
        assert ssrf_sc["payload"]["error"]["code"] == "E_FETCH_SSRF_BLOCKED"

        loopback = await server.call_tool(
            "artifacts_fetch",
            {"url_or_ref": "https://127.0.0.1/secret.csv"},
        )
        assert loopback.structured_content["payload"]["error"]["code"] == "E_FETCH_SSRF_BLOCKED"

        # 2. ICPSR NDA hard block (never fetches!)
        nda = await server.call_tool(
            "artifacts_fetch",
            {"url_or_ref": "https://www.icpsr.umich.edu/web/ICPSR/studies/38123"},
        )
        nda_sc = nda.structured_content
        assert nda_sc["status"] == "blocked_external"
        assert nda_sc["payload"]["error_code"] == "E_POLICY_NDA_REQUIRED"
        assert nda_sc["payload"]["blocker_certificate"]["blocker_code"] == "E_POLICY_NDA_REQUIRED"

        # 3. Mocked safe HTTPS streaming fetch into CAS with SHA-256 verification
        csv_bytes = b"model,accuracy\nours,0.864\n"
        csv_sha = hashlib.sha256(csv_bytes).hexdigest()

        real_client_cls = httpx.Client

        def _mock_fetch_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=csv_bytes, headers={"content-type": "text/csv"})

        def _fake_client(*args: object, **kwargs: object) -> httpx.Client:
            return real_client_cls(transport=httpx.MockTransport(_mock_fetch_handler))

        monkeypatch.setattr("manusift_sandbox.fetcher.httpx.Client", _fake_client)

        fetched = await server.call_tool(
            "artifacts_fetch",
            {
                "url_or_ref": "https://zenodo.org/records/1234567/files/results.csv",
                "expected_sha256": csv_sha,
            },
        )
        f_sc = fetched.structured_content
        assert f_sc["status"] == "ok"
        assert f_sc["payload"]["sha256"] == csv_sha
        assert f_sc["payload"]["cas_uri"] == f"manusift://cas/{csv_sha}"
        assert f_sc["payload"]["security_report"]["checksum_verified"] is True
        assert f_sc["payload"]["security_report"]["quarantined"] is False
        assert ctx.state_db.get_job(f_sc["payload"]["job_id"])["status"] == "succeeded"

        # Read back fetched artifact through manusift://cas/{sha256}
        cas_res = list(await server.read_resource(f_sc["payload"]["cas_uri"]))
        assert str(cas_res[0].content) == csv_bytes.decode("utf-8")
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase2_env_plan_time_travel_env_build_and_sandbox_execute(tmp_path: Path) -> None:
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    (repo / "requirements.txt").write_text("numpy==1.26.4\nscipy==1.13.0\n", encoding="utf-8")
    (repo / "train.py").write_text(
        "import argparse\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--epochs', type=int, default=100)\n"
        "if __name__ == '__main__':\n"
        "    print('ok')\n",
        encoding="utf-8",
    )

    ctx = ManuSiftContext(tmp_path / "ws_env")
    try:
        server = create_mcp_server(context=ctx)

        # 1. env_plan(include_time_travel=True) attaches time_travel_policy, sandbox_backends, smoke_plan
        plan = await server.call_tool(
            "env_plan",
            {
                "repo_path": str(repo),
                "include_time_travel": True,
                "pub_date": "2024-05-01",
            },
        )
        plan_sc = plan.structured_content
        assert plan_sc["status"] == "ok"
        tt = plan_sc["payload"]["time_travel_policy"]
        assert tt["anchor_date"] == "2024-05-15"
        assert tt["anchor_source"] == "pub_date"
        assert tt["exclude_newer"] == "2024-05-15T23:59:59Z"
        sb = plan_sc["payload"]["sandbox_backends"]
        assert sb["windows_native_forbidden"] is True
        assert plan_sc["payload"]["smoke_plan"] is not None

        # 2. env_build creates deterministic env_digest + CAS Dockerfile/Apptainer/lockfile/SBOM handles
        b1 = await server.call_tool(
            "env_build",
            {
                "repo_path": str(repo),
                "pub_date": "2024-05-01",
                "backend": "uv",
                "execute_solver": False,
            },
        )
        b2 = await server.call_tool(
            "env_build",
            {
                "repo_path": str(repo),
                "pub_date": "2024-05-01",
                "backend": "uv",
                "execute_solver": False,
            },
        )
        b1_sc = b1.structured_content
        b2_sc = b2.structured_content
        assert b1_sc["status"] == "ok"
        assert b1_sc["payload"]["env_digest"].startswith("env_")
        assert b1_sc["payload"]["env_digest"] == b2_sc["payload"]["env_digest"]
        assert b1_sc["payload"]["dockerfile_uri"].startswith("manusift://cas/")
        assert b1_sc["payload"]["apptainer_uri"].startswith("manusift://cas/")
        assert b1_sc["payload"]["lockfile_uri"].startswith("manusift://cas/")
        assert b1_sc["payload"]["sbom_uri"].startswith("manusift://cas/")
        assert ctx.state_db.get_env_build(b1_sc["payload"]["env_digest"]) is not None

        df_text = str(
            next(iter(await server.read_resource(b1_sc["payload"]["dockerfile_uri"]))).content
        )
        assert "USER 65534:65534" in df_text
        assert "UV_EXCLUDE_NEWER=2024-05-15T23:59:59Z" in df_text

        # 3. run_execute sandbox_mode="sandbox_only" refuses native_windows strictly!
        win_block = await server.call_tool(
            "run_execute",
            {
                "command": ["python", "train.py"],
                "sandbox_mode": "sandbox_only",
                "sandbox_backend": "native_windows",
            },
        )
        wb_sc = win_block.structured_content
        assert wb_sc["status"] == "blocked_external"
        assert wb_sc["payload"]["error_code"] == "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN"
        assert (
            wb_sc["payload"]["blocker_certificate"]["blocker_code"]
            == "E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN"
        )

        # 4. run_execute dry_run_sandbox generates air-gapped --network=none command
        dry_sb = await server.call_tool(
            "run_execute",
            {
                "command": ["python3", "train.py"],
                "sandbox_mode": "dry_run_sandbox",
                "sandbox_backend": "podman_gvisor",
                "env_digest": b1_sc["payload"]["env_digest"],
            },
        )
        dry_sc = dry_sb.structured_content
        assert dry_sc["status"] == "ok"
        assert "--network=none" in dry_sc["payload"]["sandbox_argv"]
        assert "--runtime=runsc" in dry_sc["payload"]["sandbox_argv"]

        # 5. run_execute compute extrapolation -> COMPUTE_BUDGET_EXCEEDED escalation
        over = await server.call_tool(
            "run_execute",
            {
                "command": [sys.executable, "-c", "import time; time.sleep(0.05); print('smoke')"],
                "smoke_units": 1.0,
                "full_units": 100000.0,
                "max_wall_s": 1.0,
            },
        )
        over_sc = over.structured_content
        assert over_sc["never_guessed"] is True
        assert over_sc["status"] == "partial_with_escalations"
        assert over_sc["payload"]["compute_budget"]["within_budget"] is False
        assert any(
            e["code"] == "COMPUTE_BUDGET_EXCEEDED" and e["blocking"] is True
            for e in over_sc["escalations"]
        )
    finally:
        await ctx.close()


@pytest.mark.asyncio
async def test_phase2_verifiers_and_jailed_rocrate_export(tmp_path: Path) -> None:
    jats_file = tmp_path / "study.xml"
    jats_file.write_text(_SAMPLE_JATS_XML, encoding="utf-8")

    lean_bad_dir = tmp_path / "lean_bad"
    lean_bad_dir.mkdir()
    (lean_bad_dir / "lakefile.toml").write_text('name = "bad"\n', encoding="utf-8")
    (lean_bad_dir / "Proof.lean").write_text(
        "axiom unverified_oracle : False\ntheorem main_bound : True := by\n  sorry\n",
        encoding="utf-8",
    )

    img_target = _build_synthetic_figure_png(tmp_path / "target_fig.png", shift_px=0)
    img_repro = _build_synthetic_figure_png(tmp_path / "repro_fig.png", shift_px=2)

    ctx = ManuSiftContext(tmp_path / "ws_verify")
    try:
        server = create_mcp_server(context=ctx)

        ing = await server.call_tool("paper_ingest", {"jats_path": str(jats_file)})
        bundle_id = ing.structured_content["payload"]["bundle_id"]

        env_res = await server.call_tool(
            "env_build",
            {"bundle_id": bundle_id, "pub_date": "2024-05-01", "backend": "uv"},
        )
        env_digest = env_res.structured_content["payload"]["env_digest"]

        # 1. equation_symbolic_dim using live SymPy + Pint in isolated worker!
        eq_res = await server.call_tool(
            "verify_run",
            {
                "adapter": "equation_symbolic_dim",
                "bundle_id": bundle_id,
                "params": {
                    "equations": [
                        {"id": "binom", "lhs": "(a + b)^2", "rhs": "a^2 + 2*a*b + b^2"},
                        {"id": "newton", "lhs": "F", "rhs": "m * a"},
                    ],
                    "symbol_units": {"a": "m/s**2", "b": "m/s**2", "F": "N", "m": "kg"},
                },
            },
        )
        eq_sc = eq_res.structured_content
        assert eq_sc["status"] == "ok"
        assert eq_sc["payload"]["backend"] == "sympy+pint"
        assert eq_sc["payload"]["verdict"] == "reproduced_exact"
        assert eq_sc["payload"]["summary"]["passed"] == 2

        # 2. formal_proof_check detecting Lean 4 sorry + custom axiom -> E_VERIFY_PROOF_SORRY_OR_AXIOM
        fp_res = await server.call_tool(
            "verify_run",
            {
                "adapter": "formal_proof_check",
                "bundle_id": bundle_id,
                "params": {
                    "project_path": str(lean_bad_dir),
                    "prover": "auto",
                    "target_theorems": ["main_bound"],
                    "run_kernel": False,
                },
            },
        )
        fp_sc = fp_res.structured_content
        assert fp_sc["status"] == "ok"
        assert fp_sc["payload"]["prover"] == "lean4"
        assert fp_sc["payload"]["verdict"] == "discrepant"
        assert fp_sc["payload"]["error_code"] == "E_VERIFY_PROOF_SORRY_OR_AXIOM"
        assert len(fp_sc["payload"]["incomplete_proofs"]) == 1
        assert len(fp_sc["payload"]["non_standard_axioms"]) == 1

        # 3a. curve_visual_diff (mode="series": DTW/RMSE/R2)
        series_res = await server.call_tool(
            "verify_run",
            {
                "adapter": "curve_visual_diff",
                "bundle_id": bundle_id,
                "params": {
                    "mode": "series",
                    "target_points": [[0.0, 0.0], [1.0, 1.0], [2.0, 4.0], [3.0, 9.0]],
                    "reproduced_points": [[0.0, 0.01], [1.0, 1.01], [2.0, 3.99], [3.0, 9.01]],
                },
            },
        )
        s_sc = series_res.structured_content
        assert s_sc["status"] == "ok"
        assert s_sc["payload"]["verdict"] in ("reproduced_exact", "reproduced_within_tol")
        assert s_sc["payload"]["metrics"]["rmse"] < 0.05
        assert s_sc["payload"]["metrics"]["r2"] > 0.99

        # 3b. curve_visual_diff (mode="image": SSIM + pHash + CAS overlay heatmap PNG!)
        img_res = await server.call_tool(
            "verify_run",
            {
                "adapter": "curve_visual_diff",
                "bundle_id": bundle_id,
                "params": {
                    "mode": "image",
                    "target_img_path": str(img_target),
                    "reproduced_img_path": str(img_repro),
                },
            },
        )
        i_sc = img_res.structured_content
        assert i_sc["status"] == "ok"
        assert i_sc["payload"]["metrics"]["ssim"] > 0.8
        overlay_uri = i_sc["payload"]["overlay_uri"]
        assert overlay_uri.startswith("manusift://cas/")
        assert any(h["uri"] == overlay_uri for h in i_sc["handles"])
        ov_bytes = next(iter(await server.read_resource(overlay_uri))).content
        assert isinstance(ov_bytes, bytes)
        assert ov_bytes.startswith(b"\x89PNG\r\n\x1a\n")

        # Generate ledger report so RO-Crate includes full ledger receipt
        ledger_res = await server.call_tool("ledger_report", {"bundle_id": bundle_id})
        assert ledger_res.structured_content["status"] == "ok"

        # 4. cas_export RO-Crate 1.1 safely inside jail + BCO export + path-traversal rejection!
        export_jail = tmp_path / "safe_exports"
        crate_res = await server.call_tool(
            "cas_export",
            {
                "dest_rel_path": "crates/study_01",
                "export_format": "offline_replay_crate",
                "bundle_id": bundle_id,
                "env_digest": env_digest,
                "export_root": str(export_jail),
            },
        )
        c_sc = crate_res.structured_content
        assert c_sc["status"] == "ok"
        assert "ro-crate-metadata.json" in c_sc["payload"]["files_written"]
        assert "bco.json" in c_sc["payload"]["files_written"]
        assert "env/Dockerfile" in c_sc["payload"]["files_written"]
        crate_dir = Path(c_sc["payload"]["exported_path"])
        crate_meta = json.loads((crate_dir / "ro-crate-metadata.json").read_text(encoding="utf-8"))
        assert crate_meta["@context"] == RO_CRATE_CONTEXT

        # Direct BCO export
        bco_res = await server.call_tool(
            "cas_export",
            {
                "dest_rel_path": "bco/study.bco.json",
                "export_format": "bco",
                "bundle_id": bundle_id,
                "env_digest": env_digest,
                "export_root": str(export_jail),
            },
        )
        bco_sc = bco_res.structured_content
        assert bco_sc["status"] == "ok"
        bco_doc = json.loads(Path(bco_sc["payload"]["exported_path"]).read_text(encoding="utf-8"))
        assert bco_doc["spec_version"] == BCO_SPEC_VERSION

        # Path traversal ../escape MUST be rejected cleanly!
        esc_res = await server.call_tool(
            "cas_export",
            {
                "dest_rel_path": "../escape.txt",
                "export_format": "artifact",
                "sha256": i_sc["payload"]["overlay_sha256"],
                "export_root": str(export_jail),
            },
        )
        esc_sc = esc_res.structured_content
        assert esc_sc["status"] == "failed_deterministic"
        assert esc_res.is_error is True
        assert esc_sc["payload"]["error"]["code"] == "PATH_TRAVERSAL_BLOCKED"

        # 5. Live 6th MCP Resource Template: manusift://ledger/{bundle_id}/rocrate
        rocrate_res = list(await server.read_resource(f"manusift://ledger/{bundle_id}/rocrate"))
        rocrate_json = json.loads(str(rocrate_res[0].content))
        assert rocrate_json["@context"] == RO_CRATE_CONTEXT
        graph_ids = {node["@id"] for node in rocrate_json["@graph"]}
        assert {
            "ro-crate-metadata.json",
            "./",
            "#paper",
            "#environment",
            "#reproduction-action",
        }.issubset(graph_ids)
    finally:
        await ctx.close()
