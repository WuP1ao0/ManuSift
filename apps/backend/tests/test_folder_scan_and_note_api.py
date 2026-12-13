"""Live HTTP E2E tests for Stage-1 F2: POST /api/v1/folders/scan, persisted initial_note,
server-side folder_path resolution, SQLite auto-migration, and OpenAPI/control-plane invariants.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _collect_sse(client: httpx.Client, url: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.stream("GET", url, timeout=120.0) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _write_minimal_pdf(
    pdf_path: Path,
    *,
    text: str = (
        "Correspondence: sample.author@gmail.com. "
        "Across n = 10 patients, mean = 5.14, t(18) = 1.12, p = 0.001. "
        "Data availability: available upon reasonable request."
    ),
    pad_bytes: int = 0,
) -> Path:
    """Create a self-contained single-page PDF using only pure Python bytes."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream_body = f"BT /F1 11 Tf 50 750 Td ({safe_text}) Tj ET\n"
    if pad_bytes > 0:
        stream_body += "% " + ("P" * pad_bytes) + "\n"
    stream_bytes = stream_body.encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin-1")
    )
    pdf_path.write_bytes(bytes(out))
    return pdf_path


def _write_xlsx(path: Path, sheet_name: str = "Fig2_Data") -> Path:
    import openpyxl

    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name
    ws.append(["Sample", "Control", "Treated"])
    ws.append(["S1", 10.2, 14.8])
    ws.append(["S2", 11.4, 15.1])
    ws.append(["S3", 9.8, 13.9])
    ws.append(["S4", 10.5, 14.2])
    wb.save(path)
    wb.close()
    return path


def _write_csv(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "Sample,GroupA,GroupB\nS1,1.2,3.4\nS2,2.1,4.2\nS3,1.8,3.9\n",
        encoding="utf-8",
    )
    return path


def _write_source_zip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Fig3_panelA.csv", "Sample,Val\nA1,12.3\nA2,14.5\nA3,13.1\n")
        zf.writestr("Fig3_panelB.tsv", "Sample\tVal\nB1\t5.1\nB2\t6.2\nB3\t5.8\n")
        zf.writestr("__MACOSX/._Fig3_panelA.csv", b"junk")
    return path


def _build_realistic_paper_folder(root: Path) -> Path:
    """Create a realistic multi-PDF + nested xlsx/csv/zip + junk folder."""
    folder = root / "Nature_2025_Paper"
    folder.mkdir(parents=True, exist_ok=True)

    # Primary manuscript PDF
    _write_minimal_pdf(folder / "Main_Manuscript_2025.pdf", pad_bytes=8192)
    # Supplementary & admin PDFs
    _write_minimal_pdf(folder / "Supplementary_Information.pdf", text="Supplementary figures", pad_bytes=2048)
    _write_minimal_pdf(folder / "Reporting_Summary.pdf", text="Reporting summary checklist", pad_bytes=1024)

    # Nested Source Data files (.xlsx, .csv, .zip)
    _write_xlsx(folder / "SourceData" / "Source_Data_Fig2.xlsx")
    _write_csv(folder / "SourceData" / "nested" / "Fig2_replicates.csv")
    _write_source_zip(folder / "SourceData" / "Fig3_Source_Data.zip")

    # Junk & ignored files
    (folder / "__MACOSX").mkdir(parents=True, exist_ok=True)
    (folder / "__MACOSX" / "._Main_Manuscript_2025.pdf").write_bytes(b"mac junk")
    (folder / "~$Source_Data_Fig2.xlsx").write_bytes(b"office lock")
    (folder / "Thumbs.db").write_bytes(b"thumbs")
    (folder / "notes.txt").write_text("reviewer notes", encoding="utf-8")

    return folder


@pytest.fixture()
def live_server(tmp_path: Path):
    port = _free_port()
    token = "test-f2-token-789"
    ws_dir = tmp_path / "ws"
    env = os.environ.copy()
    env["MANUSIFT_CONTROL_PORT"] = str(port)
    env["MANUSIFT_V2_WORKSPACE"] = str(ws_dir)
    env["MANUSIFT_AUTH_TOKEN"] = token
    env["MANUSIFT_WORKER_PYTHON"] = sys.executable

    proc = subprocess.Popen(
        [sys.executable, "-m", "manusift_server.app", "--port", str(port), "--workspace", str(ws_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=base, timeout=10.0, trust_env=False) as c:
            ready = False
            for _ in range(120):
                try:
                    if c.get("/health").status_code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.05)
            assert ready, "manusift_server failed to start in 6s"
        yield base, token, ws_dir
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def test_folder_scan_api_success_errors_and_auth(live_server, tmp_path: Path) -> None:
    """Verify POST /api/v1/folders/scan on a realistic multi-PDF folder, plus 404/400/401 guards."""
    base, token, _ws_dir = live_server
    headers = {"Authorization": f"Bearer {token}"}
    folder = _build_realistic_paper_folder(tmp_path)

    # 1. Auth guards: missing or wrong bearer token -> 401
    with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as anon:
        r_missing = anon.post("/api/v1/folders/scan", json={"folder_path": str(folder)})
        assert r_missing.status_code in (401, 403)
        r_wrong = anon.post(
            "/api/v1/folders/scan",
            headers={"Authorization": "Bearer wrong-token"},
            json={"folder_path": str(folder)},
        )
        assert r_wrong.status_code in (401, 403)

    with httpx.Client(base_url=base, headers=headers, timeout=30.0, trust_env=False) as client:
        # 2. Realistic multi-PDF + nested xlsx/csv/zip + junk scan
        resp = client.post("/api/v1/folders/scan", json={"folder_path": str(folder)})
        assert resp.status_code == 200
        data = resp.json()

        assert data["folder_path"] == str(folder.resolve())
        assert data["folder_name"] == "Nature_2025_Paper"
        assert data["primary_pdf"] is not None
        assert data["primary_pdf"]["name"] == "Main_Manuscript_2025.pdf"
        assert data["primary_pdf"]["role_hint"] == "primary_manuscript"

        assert len(data["candidate_pdfs"]) == 3
        assert {c["name"] for c in data["candidate_pdfs"]} == {
            "Main_Manuscript_2025.pdf",
            "Supplementary_Information.pdf",
            "Reporting_Summary.pdf",
        }
        assert len(data["supplementary_pdfs"]) == 1
        assert data["supplementary_pdfs"][0]["name"] == "Supplementary_Information.pdf"
        assert data["supplementary_pdfs"][0]["role_hint"] == "supplementary_pdf"

        assert data["total_source_data_count"] == 3
        assert data["effective_tabular_file_count"] == 4  # 1 xlsx + 1 csv + 2 valid zip members
        assert len(data["source_data_files"]) == 3
        by_name = {item["name"]: item for item in data["source_data_files"]}
        assert by_name["Source_Data_Fig2.xlsx"]["kind"] == "spreadsheet"
        assert by_name["Source_Data_Fig2.xlsx"]["ext"] == ".xlsx"
        assert by_name["Fig2_replicates.csv"]["kind"] == "delimited"
        assert by_name["Fig2_replicates.csv"]["ext"] == ".csv"
        assert by_name["Fig3_Source_Data.zip"]["kind"] == "archive"
        assert by_name["Fig3_Source_Data.zip"]["ext"] == ".zip"
        assert by_name["Fig3_Source_Data.zip"]["archive_member_count"] == 2
        assert set(by_name["Fig3_Source_Data.zip"]["archive_members_preview"]) == {
            "Fig3_panelA.csv",
            "Fig3_panelB.tsv",
        }

        assert "supplementary_pdfs_detected" in data["warnings"]
        assert data["ignored_summary"].get("junk", 0) >= 3
        assert data["truncated"] is False
        assert data["scan_ms"] < 200.0

        # 3. Non-existent path -> 404
        r_404 = client.post("/api/v1/folders/scan", json={"folder_path": str(tmp_path / "does_not_exist")})
        assert r_404.status_code == 404

        # 4. File path instead of directory -> 400
        r_file = client.post(
            "/api/v1/folders/scan",
            json={"folder_path": str(folder / "Main_Manuscript_2025.pdf")},
        )
        assert r_file.status_code == 400

        # 5. Blank folder_path -> 400
        r_blank = client.post("/api/v1/folders/scan", json={"folder_path": "   "})
        assert r_blank.status_code == 400


def test_screen_with_folder_note_and_agent_turn1_e2e(live_server, tmp_path: Path) -> None:
    """Verify full E2E: scan -> screen with initial_note -> job summary -> result -> agent Turn 1."""
    base, token, _ws_dir = live_server
    headers = {"Authorization": f"Bearer {token}"}
    folder = _build_realistic_paper_folder(tmp_path)
    note_text = "重点核查 Fig 2 和 Source Data"

    with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
        scan = client.post("/api/v1/folders/scan", json={"folder_path": str(folder)}).json()
        companion_paths = [item["abs_path"] for item in scan["source_data_files"]]
        assert len(companion_paths) == 3

        sub = client.post(
            "/api/v1/jobs/screen",
            json={
                "folder_path": str(folder),
                "pdf_path": scan["primary_pdf"]["abs_path"],
                "companion_paths": companion_paths,
                "initial_note": f"  {note_text}  ",
                "tier": "fast",
            },
        )
        assert sub.status_code == 200
        created = sub.json()
        job_id = created["job_id"]
        doc_hash = created["doc_hash"]

        events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
        assert events[-1]["event_type"] == "job_done"

        # Job summary persists stripped initial_note, resolved folder_path, and exact companion_count
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        assert job["status"] == "done"
        assert job["initial_note"] == note_text
        assert job["folder_path"] == str(folder.resolve())
        assert job["companion_count"] == 3

        # Job list also includes the new fields
        jobs = client.get("/api/v1/jobs").json()
        listed = next(j for j in jobs if j["job_id"] == job_id)
        assert listed["initial_note"] == note_text
        assert listed["folder_path"] == str(folder.resolve())
        assert listed["companion_count"] == 3

        # Result & document overview confirm exact ingested companions
        res = client.get(f"/api/v1/jobs/{job_id}/result").json()
        assert res["status"] == "done"
        assert res["finding_count"] > 0
        assert res["evidence_coverage"] is not None
        assert res["evidence_coverage"]["companion_table_count"] >= 3

        overview = client.get(f"/api/v1/docs/{doc_hash}/overview").json()
        assert set(overview["companion_files"]) == {
            "Source_Data_Fig2.xlsx",
            "Fig2_replicates.csv",
            "Fig3_Source_Data.zip",
        }

        # Agent Turn 1 using persisted initial_note succeeds with grounded findings
        aq_resp = client.post(
            "/api/v1/agent/query",
            json={
                "job_id": job_id,
                "question": job["initial_note"],
                "use_llm": False,
            },
        )
        assert aq_resp.status_code == 200
        aq = aq_resp.json()
        assert aq["mode"] == "deterministic_offline"
        assert aq["answer"].strip()
        assert len(aq["tool_calls"]) >= 2
        assert len(aq["referenced_finding_ids"]) >= 1

        # Control plane invariants stay intact
        health = client.get("/health").json()
        assert health["heavy_modules_loaded"] == []
        tools = client.get("/api/v1/agent/tools").json()
        assert len(tools) == 9


def test_screen_folder_only_resolution_override_and_validation(live_server, tmp_path: Path) -> None:
    """Verify POST /api/v1/jobs/screen with ONLY folder_path (empty pdf_path), PDF override, and error codes."""
    base, token, _ws_dir = live_server
    headers = {"Authorization": f"Bearer {token}"}
    folder = _build_realistic_paper_folder(tmp_path)

    with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
        # 1. Folder-only submission (empty pdf_path) resolves primary_pdf and companions server-side
        sub = client.post(
            "/api/v1/jobs/screen",
            json={
                "folder_path": str(folder),
                "initial_note": "   ",  # whitespace-only should normalize to None
                "tier": "fast",
            },
        )
        assert sub.status_code == 200
        job_id = sub.json()["job_id"]
        doc_hash = sub.json()["doc_hash"]

        events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
        assert events[-1]["event_type"] == "job_done"

        job = client.get(f"/api/v1/jobs/{job_id}").json()
        assert job["status"] == "done"
        assert Path(job["pdf_path"]).name == "Main_Manuscript_2025.pdf"
        assert job["folder_path"] == str(folder.resolve())
        assert job["initial_note"] is None
        assert job["companion_count"] == 3

        overview = client.get(f"/api/v1/docs/{doc_hash}/overview").json()
        assert overview["source_filename"] == "Main_Manuscript_2025.pdf"
        assert len(overview["companion_files"]) == 3

        # 2. Explicit PDF override respects user's chosen pdf_path & companion_paths (Decision 2A)
        sup_pdf = folder / "Supplementary_Information.pdf"
        override_sub = client.post(
            "/api/v1/jobs/screen",
            json={
                "folder_path": str(folder),
                "pdf_path": str(sup_pdf),
                "companion_paths": [],
                "tier": "fast",
            },
        )
        assert override_sub.status_code == 200
        ov_job_id = override_sub.json()["job_id"]
        assert _collect_sse(client, f"/api/v1/jobs/{ov_job_id}/events")[-1]["event_type"] == "job_done"
        ov_job = client.get(f"/api/v1/jobs/{ov_job_id}").json()
        assert Path(ov_job["pdf_path"]).name == "Supplementary_Information.pdf"
        assert ov_job["companion_count"] == 0

        # 3. Neither pdf_path nor folder_path -> 400
        assert client.post("/api/v1/jobs/screen", json={"tier": "fast"}).status_code == 400

        # 4. folder_path pointing to a file -> 400
        assert (
            client.post("/api/v1/jobs/screen", json={"folder_path": str(sup_pdf), "tier": "fast"}).status_code
            == 400
        )

        # 5. Folder with no PDFs -> 404
        empty_dir = tmp_path / "empty_folder"
        empty_dir.mkdir()
        assert (
            client.post("/api/v1/jobs/screen", json={"folder_path": str(empty_dir), "tier": "fast"}).status_code
            == 404
        )


def test_sqlite_legacy_jobs_table_auto_migration(tmp_path: Path) -> None:
    """Verify JobStore auto-migrates legacy jobs tables missing folder_path and initial_note."""
    from manusift_server.jobs_db import JobStore

    legacy_db = tmp_path / "legacy_v031_jobs.db"
    conn = sqlite3.connect(str(legacy_db))
    with conn:
        conn.execute(
            """
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                doc_hash TEXT NOT NULL,
                pdf_path TEXT NOT NULL,
                companion_paths_json TEXT NOT NULL,
                tier TEXT NOT NULL,
                status TEXT NOT NULL,
                verdict TEXT,
                score REAL,
                finding_count INTEGER NOT NULL DEFAULT 0,
                issue_count INTEGER NOT NULL DEFAULT 0,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT 'queued',
                error TEXT,
                result_path TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                finished_at REAL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, doc_hash, pdf_path, companion_paths_json, tier,
                status, result_path, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "job_old_001",
                "abcdef0123456789",
                "/tmp/old.pdf",
                json.dumps(["/tmp/a.xlsx", "/tmp/b.csv"]),
                "full",
                "done",
                "/tmp/res.json",
                1.0,
                2.0,
            ),
        )
    conn.close()

    store = JobStore(legacy_db)
    try:
        old_job = store.get("job_old_001")
        assert old_job is not None
        assert old_job.folder_path is None
        assert old_job.initial_note is None
        assert old_job.companion_count == 2

        new_job = store.create(
            job_id="job_new_002",
            doc_hash="fedcba9876543210",
            pdf_path="/tmp/new.pdf",
            companion_paths=["/tmp/c.xlsx"],
            folder_path="  /tmp/paper_dir  ",
            initial_note="  Check Fig 2  ",
            tier="fast",
            result_path=tmp_path / "res2.json",
        )
        assert new_job.folder_path == "/tmp/paper_dir"
        assert new_job.initial_note == "Check Fig 2"
        assert new_job.companion_count == 1
    finally:
        store.close()


def test_openapi_schema_version_paths_tools_and_heavy_module_purity() -> None:
    """Verify in a fresh Python process: 22 OpenAPI paths, /api/v1/folders/scan, v0.3.2, 9 tools, heavy_modules_loaded == []."""
    probe_code = """
import json, sys, tempfile
from pathlib import Path
from manusift_server.app import HEAVY_FORBIDDEN_MODULES, create_app, export_openapi_schema

schema = export_openapi_schema()
with tempfile.TemporaryDirectory(prefix="manusift_tools_") as td:
    app = create_app(workspace_root=Path(td))
    try:
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            health = client.get("/health").json()
            tools = client.get("/api/v1/agent/tools").json()
    finally:
        pass

heavy_now = [m for m in HEAVY_FORBIDDEN_MODULES if m in sys.modules]
print(json.dumps({
    "version": schema["info"]["version"],
    "path_count": len(schema["paths"]),
    "has_folder_scan": "/api/v1/folders/scan" in schema["paths"],
    "health_heavy": health["heavy_modules_loaded"],
    "heavy_now": heavy_now,
    "tool_count": len(tools),
    "screen_props": sorted(schema["components"]["schemas"]["ScreenRequest"]["properties"].keys()),
    "job_summary_props": sorted(schema["components"]["schemas"]["JobSummary"]["properties"].keys()),
    "source_kind_enum": schema["components"]["schemas"]["ScannedSourceDataItem"]["properties"]["kind"]["enum"],
}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(proc.stdout.strip())
    assert info["version"] == "0.3.2"
    assert info["path_count"] == 22
    assert info["has_folder_scan"] is True
    assert info["health_heavy"] == []
    assert info["heavy_now"] == []
    assert info["tool_count"] == 9
    assert "folder_path" in info["screen_props"]
    assert "initial_note" in info["screen_props"]
    assert "folder_path" in info["job_summary_props"]
    assert "initial_note" in info["job_summary_props"]
    assert "companion_count" in info["job_summary_props"]
    assert info["source_kind_enum"] == ["spreadsheet", "delimited", "json", "archive"]
