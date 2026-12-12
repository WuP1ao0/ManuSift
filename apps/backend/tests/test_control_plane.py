"""End-to-end integration & fault-injection tests for apps/backend (manusift_server)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
STRESS_PDF = REPO_ROOT / "spikes/phase1/profile_out/stress_case/stress_paper.pdf"
STRESS_XLSX = REPO_ROOT / "spikes/phase1/profile_out/stress_case/Source_Data_Fig1.xlsx"
CLEAN_PDF = REPO_ROOT / "legacy/evals/fixtures/clean_academic.pdf"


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


@pytest.fixture()
def live_server(tmp_path: Path):
    port = _free_port()
    token = "test-local-token-xyz"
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


@pytest.mark.skipif(
    not (STRESS_PDF.exists() and STRESS_XLSX.exists() and CLEAN_PDF.exists()),
    reason="Local Phase 1 reference fixtures are not checked into git",
)
def test_full_backend_lifecycle_faults_and_agent(live_server) -> None:
    base, token, ws_root = live_server
    headers = {"Authorization": f"Bearer {token}"}

    with httpx.Client(base_url=base, timeout=120.0, trust_env=False) as anon:
        # 1. Health is public and confirms zero heavy forensic imports in control plane
        h = anon.get("/health").json()
        assert h["ok"] is True
        assert h["heavy_modules_loaded"] == []
        ctrl_pid = h["pid"]

        # Protected endpoints reject missing auth token
        assert anon.get("/api/v1/jobs").status_code == 401

    with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
        # 2. Agent tool surface is converged to exactly 9 read-only forensic tools
        tools = client.get("/api/v1/agent/tools").json()
        assert len(tools) == 9
        assert {t["name"] for t in tools} >= {
            "get_document_overview",
            "list_issues",
            "inspect_issue",
            "list_findings",
            "query_table_slice",
            "run_targeted_detector",
            "render_page_image",
            "verify_stat_recompute",
            "search_document_text",
        }

        # 3. Full screen with stdout-noise injection
        assert STRESS_PDF.exists() and STRESS_XLSX.exists()
        sub = client.post(
            "/api/v1/jobs/screen",
            json={
                "pdf_path": str(STRESS_PDF),
                "companion_paths": [str(STRESS_XLSX)],
                "tier": "full",
                "inject_stdout_noise": True,
            },
        )
        assert sub.status_code == 200
        job_id = sub.json()["job_id"]
        doc_hash = sub.json()["doc_hash"]

        events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
        assert events[-1]["event_type"] == "job_done"

        res = client.get(f"/api/v1/jobs/{job_id}/result").json()
        assert res["status"] == "done"
        assert res["detector_errors"] == {}
        assert res["finding_count"] > 0 and res["issue_count"] > 0

        # 4. SQLite persistence & job list
        jobs = client.get("/api/v1/jobs").json()
        assert any(j["job_id"] == job_id and j["status"] == "done" for j in jobs)

        # 5. Document overview, paginated table slice, page render, artifact serving + traversal guard
        overview = client.get(f"/api/v1/docs/{doc_hash}/overview").json()
        assert overview["page_count"] >= 1
        assert overview["image_count"] >= 3
        assert overview["table_count"] >= 1

        first_table_id = overview["tables"][0]["table_id"]
        tbl = client.get(f"/api/v1/docs/{doc_hash}/tables/{first_table_id}", params={"offset": 0, "limit": 5}).json()
        assert len(tbl["rows"]) <= 5 and tbl["total_rows"] >= 1

        pg = client.post(f"/api/v1/docs/{doc_hash}/pages/0/render", params={"dpi": 96}).json()
        art_rel = pg["artifact"]["rel_path"]
        art_resp = client.get(f"/api/v1/artifacts/{art_rel}")
        assert art_resp.status_code == 200 and art_resp.content[:4] == b"\x89PNG"

        # Path traversal must be blocked
        assert client.get("/api/v1/artifacts/..%2F..%2Fjobs.db").status_code in (400, 404)

        # 6. Zero-reparse targeted probe
        probe = client.post(f"/api/v1/docs/{doc_hash}/probe", json={"detector": "stat_pvalue"}).json()
        assert probe["cache_hit"] is True and probe["parse_pdf_calls"] == 0

        # 7. Grounded offline agent query (both unary & true SSE streaming with SQLite persistence)
        first_issue_id = res["issues"][0]["issue_id"]
        aq = client.post(
            "/api/v1/agent/query",
            json={"job_id": job_id, "issue_id": first_issue_id, "question": "Explain this issue"},
        ).json()
        assert aq["mode"] == "deterministic_offline"
        assert len(aq["tool_calls"]) >= 2
        assert len(aq["referenced_finding_ids"]) >= 1

        # True SSE stream in offline mode: MUST stream tool calls BEFORE answer and emit ZERO thinking_delta
        stream_events: list[dict[str, Any]] = []
        with client.stream(
            "POST",
            "/api/v1/agent/stream",
            json={"job_id": job_id, "issue_id": first_issue_id, "question": "Explain this issue", "use_llm": False},
            timeout=60.0,
        ) as sresp:
            assert sresp.status_code == 200
            for line in sresp.iter_lines():
                if line.startswith("data: "):
                    stream_events.append(json.loads(line[6:]))
        ev_types = [e["event_type"] for e in stream_events]
        assert ev_types[0] == "turn_started"
        assert ev_types[-1] == "turn_done"
        assert "thinking_delta" not in ev_types, "Offline mode must not fabricate thinking blocks"
        assert "tool_call_started" in ev_types and "tool_call_finished" in ev_types
        assert ev_types.index("tool_call_finished") < ev_types.index("answer_delta")

        # Persisted turns in SQLite
        turns = client.get(f"/api/v1/jobs/{job_id}/turns").json()
        assert len(turns) == 1
        assert turns[0]["mode"] == "deterministic_offline"
        assert turns[0]["thinking_text"] == ""
        assert len(turns[0]["tool_calls"]) >= 2
        assert len(turns[0]["referenced_finding_ids"]) >= 1

        # 8. Hard worker crash / OOM isolation + clean recovery
        crash_job = client.post(
            "/api/v1/jobs/screen",
            json={"pdf_path": str(CLEAN_PDF), "tier": "fast", "inject_crash_detector": "__before_screen__"},
        ).json()["job_id"]
        crash_events = _collect_sse(client, f"/api/v1/jobs/{crash_job}/events")
        assert crash_events[-1]["event_type"] == "job_failed"
        assert "137" in crash_events[-1]["message"]
        assert client.get("/health").json()["pid"] == ctrl_pid

        # 9. Mid-run cancellation (<500ms, active_workers=0)
        cancel_job = client.post(
            "/api/v1/jobs/screen",
            json={"pdf_path": str(CLEAN_PDF), "tier": "full", "inject_delay_ms": 150},
        ).json()["job_id"]
        seen = 0
        cancel_resp: dict[str, Any] = {}
        with client.stream("GET", f"/api/v1/jobs/{cancel_job}/events", timeout=30.0) as resp:
            for line in resp.iter_lines():
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                seen += 1
                if seen == 3:
                    cancel_resp = client.post(f"/api/v1/jobs/{cancel_job}/cancel").json()
                if ev["event_type"] == "job_cancelled":
                    break
        assert cancel_resp.get("cancelled") is True
        assert cancel_resp.get("cancel_ms", 9999) < 500.0
        assert client.get("/health").json()["active_workers"] == 0
        assert client.get("/health").json()["heavy_modules_loaded"] == []


@pytest.mark.skipif(
    not CLEAN_PDF.exists(),
    reason="Local reference fixture (clean_academic.pdf) is not checked into git",
)
def test_agent_stream_llm_mode_reasoning_and_tools(tmp_path: Path) -> None:
    """Verify LLM-assisted SSE streaming emits genuine thinking_delta + tool calls + answer and persists in SQLite."""
    state: dict[str, Any] = {"doc_hash": "", "requests": []}

    class _MockOpenAIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/chat/completions":
                self.send_response(404)
                self.end_headers()
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw_body.decode("utf-8"))
            state["requests"].append({
                "auth": self.headers.get("Authorization"),
                "messages": body.get("messages", []),
            })

            has_tool_result = any(m.get("role") == "tool" for m in body.get("messages", []))
            if not has_tool_result:
                chunks = [
                    {
                        "id": "chatcmpl-mock-1",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "reasoning_content": "Checking high-severity findings first.",
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-mock-1",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_overview_1",
                                            "type": "function",
                                            "function": {
                                                "name": "get_document_overview",
                                                "arguments": json.dumps({"doc_hash": state["doc_hash"]}),
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-mock-1",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                    },
                ]
            else:
                chunks = [
                    {
                        "id": "chatcmpl-mock-2",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "reasoning_content": "Overview confirmed.",
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-mock-2",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "Grounded LLM answer."},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-mock-2",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    },
                ]

            payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            encoded = payload.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(encoded)
            self.wfile.flush()

    mock_server = ThreadingHTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
    mock_port = mock_server.server_address[1]
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    port = _free_port()
    token = "test-llm-token-abc"
    ws_dir = tmp_path / "ws_llm"
    env = os.environ.copy()
    env["MANUSIFT_CONTROL_PORT"] = str(port)
    env["MANUSIFT_V2_WORKSPACE"] = str(ws_dir)
    env["MANUSIFT_AUTH_TOKEN"] = token
    env["MANUSIFT_WORKER_PYTHON"] = sys.executable
    env["MANUSIFT_LLM_API_KEY"] = "test-key"
    env["MANUSIFT_LLM_BASE_URL"] = f"http://127.0.0.1:{mock_port}/v1"

    proc = subprocess.Popen(
        [sys.executable, "-m", "manusift_server.app", "--port", str(port), "--workspace", str(ws_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}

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

        with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
            assert CLEAN_PDF.exists()
            sub = client.post(
                "/api/v1/jobs/screen",
                json={"pdf_path": str(CLEAN_PDF), "tier": "fast"},
            )
            assert sub.status_code == 200
            job_id = sub.json()["job_id"]
            doc_hash = sub.json()["doc_hash"]
            state["doc_hash"] = doc_hash

            events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
            assert events[-1]["event_type"] == "job_done"

            stream_events: list[dict[str, Any]] = []
            with client.stream(
                "POST",
                "/api/v1/agent/stream",
                json={
                    "job_id": job_id,
                    "question": "Check the document overview and summarize findings.",
                    "use_llm": True,
                },
                timeout=60.0,
            ) as sresp:
                assert sresp.status_code == 200
                for line in sresp.iter_lines():
                    if line.startswith("data: "):
                        stream_events.append(json.loads(line[6:]))

            ev_types = [e["event_type"] for e in stream_events]
            assert ev_types == [
                "turn_started",
                "thinking_delta",
                "tool_call_started",
                "tool_call_finished",
                "thinking_delta",
                "answer_delta",
                "turn_done",
            ]
            assert stream_events[0]["mode"] == "llm_assisted"
            assert stream_events[1]["delta"] == "Checking high-severity findings first."
            assert stream_events[1]["round_index"] == 0
            assert stream_events[2]["tool"] == "get_document_overview"
            assert stream_events[2]["round_index"] == 0
            assert stream_events[3]["tool"] == "get_document_overview"
            assert stream_events[3]["round_index"] == 0
            assert stream_events[4]["delta"] == "Overview confirmed."
            assert stream_events[4]["round_index"] == 1
            assert stream_events[5]["delta"] == "Grounded LLM answer."
            assert stream_events[5]["round_index"] == 1
            assert stream_events[6]["mode"] == "llm_assisted"

            assert len(state["requests"]) == 2
            assert all(r["auth"] == "Bearer test-key" for r in state["requests"])

            turns = client.get(f"/api/v1/jobs/{job_id}/turns").json()
            assert len(turns) == 1
            assert turns[0]["mode"] == "llm_assisted"
            assert turns[0]["thinking_text"] == "Checking high-severity findings first.\n\nOverview confirmed."
            assert len(turns[0]["tool_calls"]) >= 1
            assert turns[0]["tool_calls"][0]["tool"] == "get_document_overview"
            assert turns[0]["answer"] == "Grounded LLM answer."
            tl = turns[0]["timeline"]
            assert [(item["kind"], item["round_index"], item["seq"]) for item in tl] == [
                ("reasoning", 0, 0),
                ("tool_call", 0, 1),
                ("reasoning", 1, 2),
            ]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock_server.shutdown()
        mock_server.server_close()
        mock_thread.join(timeout=5)


def _write_minimal_test_pdf(pdf_path: Path) -> Path:
    """Create a self-contained single-page PDF using only pure Python bytes (no heavy imports)."""
    text = (
        "Correspondence: sample.author@gmail.com. "
        "Across n = 10 patients, mean = 5.14, t(18) = 1.12, p = 0.001. "
        "Data availability: available upon reasonable request."
    )
    stream_body = f"BT /F1 11 Tf 50 750 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_body)} >>\nstream\n".encode("latin-1")
            + stream_body
            + b"\nendstream\nendobj\n"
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


def test_phase7_screen_sse_steps_and_legacy_compat(live_server, tmp_path: Path) -> None:
    """Verify detector_started pre-events, module_file/category/tier, monotonic cumulative_findings, and persisted steps."""
    from manusift_server.contracts import ScreenResult

    base, token, _ws_root = live_server
    headers = {"Authorization": f"Bearer {token}"}
    pdf_path = _write_minimal_test_pdf(tmp_path / "phase7_screen.pdf")

    with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
        health = client.get("/health").json()
        assert health["heavy_modules_loaded"] == []

        sub = client.post(
            "/api/v1/jobs/screen",
            json={"pdf_path": str(pdf_path), "tier": "fast"},
        )
        assert sub.status_code == 200
        job_id = sub.json()["job_id"]

        events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
        assert events[0]["event_type"] == "job_started"
        assert events[-1]["event_type"] == "job_done"

        started_events = [e for e in events if e["event_type"] == "detector_started"]
        terminal_det_events = [
            e for e in events if e["event_type"] in ("detector_done", "detector_skipped", "detector_failed")
        ]
        assert len(started_events) > 0
        assert len(terminal_det_events) > 0

        # Non-skipped detectors must emit detector_started strictly before detector_done/failed; skipped must not
        done_or_failed = [e for e in terminal_det_events if e["event_type"] != "detector_skipped"]
        skipped = [e for e in terminal_det_events if e["event_type"] == "detector_skipped"]
        started_names = [e["detector"] for e in started_events]
        assert set(started_names) == {e["detector"] for e in done_or_failed}
        for sk in skipped:
            assert sk["detector"] not in started_names

        for ev in started_events + terminal_det_events:
            assert ev["detector"]
            assert ev["module_file"].endswith(".py")
            assert ev["category"] in {"image", "stat", "table", "pdf", "bio", "text"}
            assert ev["tier"] in {"fast", "heavy"}

        det_stream = [
            e
            for e in events
            if e["event_type"] in ("detector_started", "detector_done", "detector_skipped", "detector_failed")
        ]
        cum_series = [e["cumulative_findings"] for e in det_stream]
        assert cum_series == sorted(cum_series)
        assert cum_series[-1] == sum(e["finding_count"] for e in terminal_det_events)

        res = client.get(f"/api/v1/jobs/{job_id}/result").json()
        assert res["status"] == "done"
        assert events[-1]["cumulative_findings"] == res["finding_count"]
        assert len(res["steps"]) == len(terminal_det_events)
        for st in res["steps"]:
            assert st["detector"]
            assert st["module_file"].endswith(".py")
            assert st["category"] in {"image", "stat", "table", "pdf", "bio", "text"}
            assert st["tier"] in {"fast", "heavy"}
            assert st["status"] in {"done", "skipped", "failed"}

        # Backward compatibility: legacy ScreenResult JSON lacking `steps` must still parse cleanly
        legacy_payload = dict(res)
        legacy_payload.pop("steps", None)
        parsed_legacy = ScreenResult.model_validate_json(json.dumps(legacy_payload))
        assert parsed_legacy.steps == []
        assert parsed_legacy.job_id == job_id

        # Offline agent stream persists timeline with ONLY tool_call items (zero reasoning)
        offline_events: list[dict[str, Any]] = []
        with client.stream(
            "POST",
            "/api/v1/agent/stream",
            json={"job_id": job_id, "question": "Summarize the statistical signals.", "use_llm": False},
            timeout=60.0,
        ) as sresp:
            assert sresp.status_code == 200
            for line in sresp.iter_lines():
                if line.startswith("data: "):
                    offline_events.append(json.loads(line[6:]))

        assert "thinking_delta" not in [e["event_type"] for e in offline_events]
        turns = client.get(f"/api/v1/jobs/{job_id}/turns").json()
        assert len(turns) == 1
        assert turns[0]["mode"] == "deterministic_offline"
        assert turns[0]["thinking_text"] == ""
        tl = turns[0]["timeline"]
        assert len(tl) >= 2
        assert all(item["kind"] == "tool_call" for item in tl)
        assert [item["seq"] for item in tl] == list(range(len(tl)))
        assert all(item["call_id"] for item in tl)


def test_phase7_two_round_llm_interleaved_timeline_and_sqlite_migration(tmp_path: Path) -> None:
    """Verify 2-round LLM emits round_index 0 & 1 and persists interleaved timeline, plus legacy SQLite migration."""
    import sqlite3
    from manusift_server.jobs_db import JobStore

    # Verify SQLite migration on a legacy DB missing timeline_json
    legacy_db_path = tmp_path / "legacy_jobs.db"
    conn = sqlite3.connect(str(legacy_db_path))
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
            CREATE TABLE agent_turns (
                turn_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                question TEXT NOT NULL,
                issue_id TEXT,
                mode TEXT NOT NULL,
                thinking_text TEXT NOT NULL DEFAULT '',
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                answer TEXT NOT NULL DEFAULT '',
                referenced_finding_ids_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'done',
                created_at REAL NOT NULL,
                finished_at REAL
            )
            """
        )
        tc_json = json.dumps([
            {"tool": "get_document_overview", "arguments": {"doc_hash": "abc"}, "duration_ms": 1.2, "summary": "ok"}
        ])
        conn.execute(
            """
            INSERT INTO agent_turns (
                turn_id, job_id, question, issue_id, mode, thinking_text,
                tool_calls_json, answer, referenced_finding_ids_json, status, created_at, finished_at
            ) VALUES
            ('t_llm', 'job_legacy', 'Q1', NULL, 'llm_assisted', 'Legacy thought', ?, 'A1', '[]', 'done', 1.0, 2.0),
            ('t_off', 'job_legacy', 'Q2', NULL, 'deterministic_offline', 'Should be ignored', ?, 'A2', '[]', 'done', 3.0, 4.0)
            """,
            (tc_json, tc_json),
        )
    conn.close()

    store = JobStore(legacy_db_path)
    try:
        migrated_turns = store.list_turns("job_legacy")
        assert len(migrated_turns) == 2
        llm_legacy, off_legacy = migrated_turns[0], migrated_turns[1]
        assert [i.kind for i in llm_legacy.timeline] == ["reasoning", "tool_call"]
        assert llm_legacy.timeline[0].text == "Legacy thought"
        assert llm_legacy.timeline[1].tool == "get_document_overview"
        # Offline legacy turn MUST NEVER synthesize a reasoning item
        assert [i.kind for i in off_legacy.timeline] == ["tool_call"]
        assert off_legacy.timeline[0].tool == "get_document_overview"
    finally:
        store.close()

    # Verify live 2-round LLM SSE stream persists interleaved reasoning/tool_call timeline
    state: dict[str, Any] = {"doc_hash": "", "job_id": "", "call_count": 0}

    class _TwoRoundMockOpenAI(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length) if length > 0 else b"{}"
            req_idx = state["call_count"]
            state["call_count"] += 1

            if req_idx == 0:
                chunks = [
                    {
                        "id": "r0",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "Round 0 reasoning."}, "finish_reason": None}],
                    },
                    {
                        "id": "r0",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_r0",
                                            "type": "function",
                                            "function": {
                                                "name": "get_document_overview",
                                                "arguments": json.dumps({"doc_hash": state["doc_hash"]}),
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {"id": "r0", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                ]
            elif req_idx == 1:
                chunks = [
                    {
                        "id": "r1",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "Round 1 reasoning."}, "finish_reason": None}],
                    },
                    {
                        "id": "r1",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_r1",
                                            "type": "function",
                                            "function": {
                                                "name": "list_issues",
                                                "arguments": json.dumps({"job_id": state["job_id"]}),
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {"id": "r1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                ]
            else:
                chunks = [
                    {
                        "id": "r2",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Two-round verified answer."}, "finish_reason": None}],
                    },
                    {"id": "r2", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                ]

            payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            encoded = payload.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(encoded)
            self.wfile.flush()

    mock_server = ThreadingHTTPServer(("127.0.0.1", 0), _TwoRoundMockOpenAI)
    mock_port = mock_server.server_address[1]
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    port = _free_port()
    token = "test-2round-token"
    ws_dir = tmp_path / "ws_2round"
    pdf_path = _write_minimal_test_pdf(tmp_path / "two_round.pdf")

    env = os.environ.copy()
    env["MANUSIFT_CONTROL_PORT"] = str(port)
    env["MANUSIFT_V2_WORKSPACE"] = str(ws_dir)
    env["MANUSIFT_AUTH_TOKEN"] = token
    env["MANUSIFT_WORKER_PYTHON"] = sys.executable
    env["MANUSIFT_LLM_API_KEY"] = "test-2round-key"
    env["MANUSIFT_LLM_BASE_URL"] = f"http://127.0.0.1:{mock_port}/v1"

    proc = subprocess.Popen(
        [sys.executable, "-m", "manusift_server.app", "--port", str(port), "--workspace", str(ws_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}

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

        with httpx.Client(base_url=base, headers=headers, timeout=120.0, trust_env=False) as client:
            assert client.get("/health").json()["heavy_modules_loaded"] == []

            sub = client.post("/api/v1/jobs/screen", json={"pdf_path": str(pdf_path), "tier": "fast"})
            assert sub.status_code == 200
            job_id = sub.json()["job_id"]
            doc_hash = sub.json()["doc_hash"]
            state["job_id"] = job_id
            state["doc_hash"] = doc_hash

            events = _collect_sse(client, f"/api/v1/jobs/{job_id}/events")
            assert events[-1]["event_type"] == "job_done"

            stream_events: list[dict[str, Any]] = []
            with client.stream(
                "POST",
                "/api/v1/agent/stream",
                json={"job_id": job_id, "question": "Inspect overview and list issues.", "use_llm": True},
                timeout=60.0,
            ) as sresp:
                assert sresp.status_code == 200
                for line in sresp.iter_lines():
                    if line.startswith("data: "):
                        stream_events.append(json.loads(line[6:]))

            summary_seq = [(e["event_type"], e.get("round_index")) for e in stream_events]
            assert summary_seq == [
                ("turn_started", None),
                ("thinking_delta", 0),
                ("tool_call_started", 0),
                ("tool_call_finished", 0),
                ("thinking_delta", 1),
                ("tool_call_started", 1),
                ("tool_call_finished", 1),
                ("answer_delta", 2),
                ("turn_done", None),
            ]

            turns = client.get(f"/api/v1/jobs/{job_id}/turns").json()
            assert len(turns) == 1
            turn = turns[0]
            assert turn["mode"] == "llm_assisted"
            assert turn["thinking_text"] == "Round 0 reasoning.\n\nRound 1 reasoning."
            assert turn["answer"] == "Two-round verified answer."

            tl = turn["timeline"]
            assert [(item["kind"], item["round_index"], item["seq"]) for item in tl] == [
                ("reasoning", 0, 0),
                ("tool_call", 0, 1),
                ("reasoning", 1, 2),
                ("tool_call", 1, 3),
            ]
            assert tl[0]["text"] == "Round 0 reasoning."
            assert tl[1]["call_id"] == "call_r0" and tl[1]["tool"] == "get_document_overview"
            assert tl[2]["text"] == "Round 1 reasoning."
            assert tl[3]["call_id"] == "call_r1" and tl[3]["tool"] == "list_issues"

            assert client.get("/health").json()["heavy_modules_loaded"] == []
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock_server.shutdown()
        mock_server.server_close()
        mock_thread.join(timeout=5)


def test_control_plane_import_has_zero_heavy_modules() -> None:
    """Importing manusift_server.app in a fresh interpreter must load zero heavy forensic modules."""
    code = (
        "import json, sys; "
        "import manusift_server.app as app_mod; "
        "loaded = [m for m in app_mod.HEAVY_FORBIDDEN_MODULES if m in sys.modules]; "
        "print(json.dumps(loaded))"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout.strip()) == []
