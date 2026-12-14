"""Live HTTP E2E, v0.3.1 backward-compatibility, and fresh-subprocess control-plane tests."""
from __future__ import annotations

import json
import os
import pickle
import socket
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import openpyxl
import pymupdf
import pytest

from manusift_server.contracts import ScreenResult, TableRelationEvidence, TableSliceResponse


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _col_index_to_excel_letter(col_0based: int) -> str:
    n = col_0based + 1
    letters: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _collect_sse(client: httpx.Client, url: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.stream("GET", url, timeout=120.0) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _build_minimal_pdf(pdf_path: Path) -> Path:
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (50, 72),
        "Synthetic Manuscript for Annotation Contract E2E\n"
        "Abstract: Experimental source data are provided in Source_Data_Fig2.xlsx.\n"
        "Data availability: Source data are provided with this paper.\n",
        fontsize=11,
    )
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _build_companion_xlsx_row80(xlsx_path: Path) -> Path:
    """Banner row + blank row + duplicate 'Control' headers + fixed-offset anomaly starting at row_idx=80."""
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Fig2a"

    # Row 1: Banner row; Row 2: Blank row; Row 3: Duplicate "Control" headers
    ws.cell(1, 1, "Source Data Fig. 2a")
    ws.cell(3, 1, "Sample")
    ws.cell(3, 2, "Control")  # col_idx=1 (B)
    ws.cell(3, 3, "Control")  # col_idx=2 (C) - independent decoy
    ws.cell(3, 4, "Control")  # col_idx=3 (D) - col 1 + 3.5 starting at data row_idx=80

    # Data rows 0..79 (Excel rows 4..83): non-numeric placeholders so anomaly starts at row_idx=80
    for idx in range(80):
        excel_r = 4 + idx
        ws.cell(excel_r, 1, f"Pre_{idx + 1}")
        ws.cell(excel_r, 2, "n.d.")
        ws.cell(excel_r, 3, "n.d.")
        ws.cell(excel_r, 4, "n.d.")

    # Extra blank Excel row at row 84 -> data row_idx=80..91 live at Excel rows 85..96!
    base_vals = [
        Decimal("10.17"), Decimal("14.83"), Decimal("11.42"), Decimal("19.65"),
        Decimal("13.29"), Decimal("16.54"), Decimal("12.91"), Decimal("18.08"),
        Decimal("15.36"), Decimal("21.74"), Decimal("17.12"), Decimal("20.49"),
    ]
    decoy_vals = [
        Decimal("51.03"), Decimal("28.76"), Decimal("63.41"), Decimal("17.88"),
        Decimal("52.19"), Decimal("34.62"), Decimal("79.05"), Decimal("23.47"),
        Decimal("68.92"), Decimal("45.14"), Decimal("31.83"), Decimal("57.26"),
    ]
    for k, bv in enumerate(base_vals):
        excel_r = 85 + k
        ws.cell(excel_r, 1, f"Anom_{k + 1}")
        ws.cell(excel_r, 2, float(bv))
        ws.cell(excel_r, 3, float(decoy_vals[k]))
        ws.cell(excel_r, 4, float(bv + Decimal("3.5")))

    wb.save(xlsx_path)
    wb.close()
    return xlsx_path


@pytest.fixture()
def live_server(tmp_path: Path):
    port = _free_port()
    token = "test-annotation-token-123"
    env = os.environ.copy()
    env["MANUSIFT_CONTROL_PORT"] = str(port)
    env["MANUSIFT_V2_WORKSPACE"] = str(tmp_path / "ws")
    env["MANUSIFT_AUTH_TOKEN"] = token
    env["MANUSIFT_WORKER_PYTHON"] = sys.executable

    proc = subprocess.Popen(
        [sys.executable, "-m", "manusift_server.app", "--port", str(port), "--workspace", str(tmp_path / "ws")],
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
        yield base, token, tmp_path / "ws"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def test_live_http_screen_and_paginated_table_slice_annotation_e2e(
    live_server: tuple[str, str, Path], tmp_path: Path
) -> None:
    base, token, _ws_root = live_server
    headers = {"Authorization": f"Bearer {token}"}

    pdf_path = _build_minimal_pdf(tmp_path / "paper.pdf")
    xlsx_path = _build_companion_xlsx_row80(tmp_path / "Source_Data_Fig2.xlsx")

    with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
        sub = client.post(
            "/api/v1/jobs/screen",
            json={
                "pdf_path": str(pdf_path),
                "companion_paths": [str(xlsx_path)],
                "tier": "fast",
            },
        )
        assert sub.status_code == 200
        created = sub.json()
        job_id = created["job_id"]
        doc_hash = created["doc_hash"]

        events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
        assert events[-1]["event_type"] == "job_done"

        res_raw = client.get(f"/api/v1/jobs/{job_id}/result").json()
        screen_result = ScreenResult.model_validate(res_raw)
        assert screen_result.status == "done"
        assert screen_result.detector_errors == {}

        tr_findings = [
            f
            for f in screen_result.findings
            if f.detector == "table_relationships"
            and isinstance(f.evidence, TableRelationEvidence)
            and f.evidence.check == "fixed_offset"
            and f.evidence.left_col_idx == 1
            and f.evidence.right_col_idx == 3
        ]
        assert len(tr_findings) == 1
        ev = tr_findings[0].evidence
        assert isinstance(ev, TableRelationEvidence)
        assert ev.left_table_id is not None
        assert ev.left_col_idx == 1
        assert ev.right_col_idx == 3
        assert ev.first_row_idx == 80
        assert ev.total_matched_rows == 12
        assert len(ev.aligned_pairs) == 12
        # Paired findings deduplicate cell_highlights (derived from aligned_pairs on frontend)
        assert len(ev.cell_highlights) <= 30

        # Exercise pagination offset > 0 (first_row_idx=80 -> page_offset=50, limit=50)
        page_offset = (ev.first_row_idx // 50) * 50
        assert page_offset == 50

        slice_resp_raw = client.get(
            f"/api/v1/docs/{doc_hash}/tables/{ev.left_table_id}",
            params={"offset": page_offset, "limit": 50},
        )
        assert slice_resp_raw.status_code == 200
        tbl_slice = TableSliceResponse.model_validate(slice_resp_raw.json())
        assert tbl_slice.offset == page_offset
        assert tbl_slice.col_source_offset == 0
        assert len(tbl_slice.row_source_numbers) == len(tbl_slice.rows)
        # row_idx 80 is at local index 30 inside offset=50 slice, and corresponds to Excel row 85
        assert tbl_slice.row_source_numbers[80 - page_offset] == 85

        for hl in ev.cell_highlights:
            local_r = hl.row_idx - page_offset
            assert 0 <= local_r < len(tbl_slice.rows)
            expected_excel_row = tbl_slice.row_source_numbers[local_r]
            expected_ref = (
                f"{_col_index_to_excel_letter(tbl_slice.col_source_offset + hl.col_idx)}"
                f"{expected_excel_row}"
            )
            assert hl.excel_row == expected_excel_row
            assert hl.cell_ref == expected_ref
            assert tbl_slice.rows[local_r][hl.col_idx] == hl.value

        for pair in ev.aligned_pairs:
            assert pair.left_col_idx is not None
            assert pair.right_row_idx is not None and pair.right_col_idx is not None
            l_local = pair.left_row_idx - page_offset
            r_local = pair.right_row_idx - page_offset
            expected_l_excel = tbl_slice.row_source_numbers[l_local]
            expected_r_excel = tbl_slice.row_source_numbers[r_local]
            assert expected_l_excel == pair.left_excel_row
            assert expected_r_excel == pair.right_excel_row
            assert pair.left_cell_ref == (
                f"{_col_index_to_excel_letter(tbl_slice.col_source_offset + pair.left_col_idx)}"
                f"{expected_l_excel}"
            )
            assert pair.right_cell_ref == (
                f"{_col_index_to_excel_letter(tbl_slice.col_source_offset + pair.right_col_idx)}"
                f"{expected_r_excel}"
            )
            assert tbl_slice.rows[l_local][pair.left_col_idx] == pair.left_value
            assert tbl_slice.rows[r_local][pair.right_col_idx] == pair.right_value
            assert Decimal(pair.right_value or "0") - Decimal(pair.left_value or "0") == Decimal("3.5")


def test_backward_compat_v031_screen_result_and_table_slice_validation() -> None:
    """Old v0.3.1-style cached JSON (without new annotation fields) validates cleanly."""
    legacy_screen_json: dict[str, Any] = {
        "schema_version": "manusift.v2.result",
        "job_id": "job_legacy_031",
        "doc_hash": "abcdef0123456789",
        "status": "done",
        "verdict": "suspect",
        "score": 0.65,
        "parse_ms": 120.5,
        "total_ms": 480.2,
        "cache_hit": False,
        "finding_count": 3,
        "issue_count": 1,
        "findings": [
            {
                "finding_id": "f_tbl",
                "detector": "table_relationships",
                "severity": "high",
                "title": "Fixed offset",
                "evidence_summary": "Col A and B offset +2",
                "location": "Fig1.xlsx",
                "evidence": {
                    "kind": "table_relation",
                    "check": "fixed_offset",
                    "left_table": "Fig1.xlsx::Sheet1",
                    "left_column": "Control",
                    "right_table": "Fig1.xlsx::Sheet1",
                    "right_column": "Treated",
                    "sample_size": 10,
                    "offset": 2.0,
                },
            },
            {
                "finding_id": "f_stat",
                "detector": "stat_pvalue",
                "severity": "medium",
                "title": "P-value mismatch",
                "evidence_summary": "reported p=0.01 vs 0.08",
                "location": "Page 2",
                "evidence": {
                    "kind": "stat_check",
                    "test_type": "stat_pvalue",
                    "page": 2,
                    "reported_text": "t(18) = 1.85, p = 0.01",
                    "reported_value": 0.01,
                    "recomputed_value": 0.08,
                    "sample_n": 20,
                },
            },
            {
                "finding_id": "f_txt",
                "detector": "text_tortured_phrases",
                "severity": "low",
                "title": "Tortured phrase",
                "evidence_summary": "counterfeit consciousness",
                "location": "Page 1",
                "evidence": {
                    "kind": "text_span",
                    "check": "tortured_phrase",
                    "page": 1,
                    "phrase": "counterfeit consciousness",
                    "count": 2,
                },
            },
        ],
        "issues": [
            {
                "issue_id": "iss_1",
                "kind": "table_relationships",
                "severity": "high",
                "title": "Table offset",
                "member_count": 1,
                "finding_ids": ["f_tbl"],
                "primary_detector": "table_relationships",
            }
        ],
    }
    sr = ScreenResult.model_validate(legacy_screen_json)
    assert sr.finding_count == 3

    ev_tbl = sr.findings[0].evidence
    assert isinstance(ev_tbl, TableRelationEvidence)
    assert ev_tbl.left_table_id is None
    assert ev_tbl.row_indices == []
    assert ev_tbl.cell_highlights == []
    assert ev_tbl.aligned_pairs == []
    assert ev_tbl.first_row_idx is None
    assert ev_tbl.formula_detail is None

    ev_stat = sr.findings[1].evidence
    assert ev_stat.kind == "stat_check"
    assert ev_stat.test_statistic is None
    assert ev_stat.df is None
    assert ev_stat.decision_error is None
    assert ev_stat.context_snippet is None
    assert ev_stat.bbox is None

    ev_txt = sr.findings[2].evidence
    assert ev_txt.kind == "text_span"
    assert ev_txt.context_snippet is None
    assert ev_txt.matched_items == []

    legacy_slice = TableSliceResponse.model_validate(
        {
            "doc_hash": "abcdef0123456789",
            "table_id": "t_0",
            "title": "Sheet1",
            "source_file": "Fig1.xlsx",
            "headers": ["A", "B"],
            "rows": [["1", "2"]],
            "total_rows": 1,
            "offset": 0,
            "limit": 50,
        }
    )
    assert legacy_slice.row_source_numbers == []
    assert legacy_slice.col_source_offset == 0


def test_fresh_subprocess_control_plane_isolation_and_surface(tmp_path: Path) -> None:
    """Verify in a fresh Python process: zero heavy imports, version 0.3.2, 22 OpenAPI paths, 9 agent tools."""
    ws_dir = tmp_path / "fresh_ws"
    probe_code = (
        "import json\n"
        "from pathlib import Path\n"
        "from fastapi.testclient import TestClient\n"
        "from manusift_server.app import create_app\n"
        f"app = create_app(workspace_root=Path({str(ws_dir)!r}), auth_token='')\n"
        "try:\n"
        "    with TestClient(app) as client:\n"
        "        health = client.get('/health').json()\n"
        "        tools = client.get('/api/v1/agent/tools').json()\n"
        "        spec = app.openapi()\n"
        "        print(json.dumps({\n"
        "            'heavy_modules_loaded': health['heavy_modules_loaded'],\n"
        "            'version': spec['info']['version'],\n"
        "            'openapi_paths': len(spec['paths']),\n"
        "            'agent_tools': len(tools),\n"
        "        }))\n"
        "finally:\n"
        "    app.state.phash_index.close()\n"
        "    app.state.jobs_db.close()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    data = json.loads(proc.stdout.strip())
    assert data["heavy_modules_loaded"] == []
    assert data["version"] == "0.3.2"
    assert data["openapi_paths"] == 22
    assert data["agent_tools"] == 9


def test_stale_ir_pickle_missing_row_source_numbers_triggers_reingest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """B2: Legacy cached ParsedDoc lacking row_source_numbers on xlsx/csv tables must re-ingest cleanly."""
    from manusift_core import CoreConfig
    from manusift_server import worker_entry
    from manusift_server.cas import CasStore

    pdf_path = _build_minimal_pdf(tmp_path / "legacy_cache_paper.pdf")
    xlsx_path = _build_companion_xlsx_row80(tmp_path / "Source_Data_Legacy.xlsx")
    cas = CasStore(tmp_path / "cas")
    doc_hash = cas.compute_doc_hash(pdf_path, [xlsx_path])
    cfg = CoreConfig(cache_dir=cas.root / "_net_cache", fingerprint_index_path=None)

    # 1. Fresh ingest populates valid CAS cache with row_source_numbers
    doc1, _, hit1, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_path, companion_paths=[xlsx_path], doc_hash=doc_hash, config=cfg
    )
    assert hit1 is False
    xlsx_tables1 = [t for t in doc1.tables if t.source_kind == "xlsx" and t.rows]
    assert len(xlsx_tables1) == 1
    assert len(xlsx_tables1[0].row_source_numbers) == len(xlsx_tables1[0].rows)

    # 2. Normal cached load hits CAS cleanly
    _, _, hit2, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_path, companion_paths=[xlsx_path], doc_hash=doc_hash, config=cfg
    )
    assert hit2 is True

    # 3. Simulate legacy pre-change pickle where ExtractedTable lacks row_source_numbers attribute
    stale_doc = pickle.loads(cas.ir_path(doc_hash).read_bytes())
    for tbl in stale_doc.tables:
        if tbl.source_kind == "xlsx" and tbl.rows:
            object.__delattr__(tbl, "row_source_numbers")
    cas.ir_path(doc_hash).write_bytes(pickle.dumps(stale_doc, protocol=pickle.HIGHEST_PROTOCOL))

    doc3, _, hit3, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_path, companion_paths=[xlsx_path], doc_hash=doc_hash, config=cfg
    )
    err3 = capsys.readouterr().err
    assert hit3 is False
    assert "stale_ir_missing_row_source_numbers" in err3
    xlsx_tables3 = [t for t in doc3.tables if t.source_kind == "xlsx" and t.rows]
    assert len(xlsx_tables3) == 1
    assert len(xlsx_tables3[0].row_source_numbers) == len(xlsx_tables3[0].rows)
    assert xlsx_tables3[0].row_source_numbers[80] == 85

    # 4. Also reject pickle where row_source_numbers is empty while rows is non-empty
    empty_nums_doc = pickle.loads(cas.ir_path(doc_hash).read_bytes())
    for tbl in empty_nums_doc.tables:
        if tbl.source_kind == "xlsx" and tbl.rows:
            object.__setattr__(tbl, "row_source_numbers", [])
    cas.ir_path(doc_hash).write_bytes(pickle.dumps(empty_nums_doc, protocol=pickle.HIGHEST_PROTOCOL))

    doc4, _, hit4, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_path, companion_paths=[xlsx_path], doc_hash=doc_hash, config=cfg
    )
    err4 = capsys.readouterr().err
    assert hit4 is False
    assert "stale_ir_missing_row_source_numbers" in err4
    xlsx_tables4 = [t for t in doc4.tables if t.source_kind == "xlsx" and t.rows]
    assert len(xlsx_tables4[0].row_source_numbers) == len(xlsx_tables4[0].rows)

    # 5. Subsequent load hits the freshly repaired CAS cache
    _, _, hit5, _ = worker_entry._ingest_or_load_cas(
        cas, pdf_path=pdf_path, companion_paths=[xlsx_path], doc_hash=doc_hash, config=cfg
    )
    assert hit5 is True
