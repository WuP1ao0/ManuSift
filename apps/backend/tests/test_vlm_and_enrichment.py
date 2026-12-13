"""End-to-end backend tests for P1.3 Stage-2 VLM verification & P2.2/P2.3 enrichment."""
from __future__ import annotations

import io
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
import numpy as np
import pymupdf as fitz
from PIL import Image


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


def _make_pdf_with_dup_figure_and_cited_doi(
    pdf_path: Path,
    *,
    img_bytes: bytes,
    dup_twice: bool = True,
    cited_doi: str = "10.9999/retracted.demo.2022",
) -> Path:
    with fitz.open() as pdf:
        p0 = pdf.new_page(width=600, height=800)
        body_lines = "\n".join(
            f"Line {k}: Experimental biomedical microscopy results and western blot quantitative analysis."
            for k in range(12)
        )
        p0.insert_text(
            (50, 48),
            f"10.1234/own.paper.2025\n{body_lines}",
            fontsize=9,
        )
        p0.insert_image(fitz.Rect(50, 260, 250, 460), stream=img_bytes)
        if dup_twice:
            p0.insert_image(fitz.Rect(300, 260, 500, 460), stream=img_bytes)
        p1 = pdf.new_page(width=600, height=800)
        p1.insert_text(
            (50, 80),
            f"References\n1. Prior study with suspicious result. https://doi.org/{cited_doi}",
            fontsize=10,
        )
        pdf.save(pdf_path)
    return pdf_path


def test_vlm_verify_cross_paper_and_citation_enrichment(tmp_path: Path) -> None:
    """Verify P1.3 VLM visual adjudication, P2.2 evidence coverage, and P2.3 cross-paper + citation checks."""
    state: dict[str, Any] = {"vlm_calls": 0, "saw_base64_png": False, "crossref_calls": 0}

    class _MockApiHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/chat/completions":
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads((self.rfile.read(length) if length > 0 else b"{}").decode("utf-8"))
            state["vlm_calls"] += 1
            for m in body.get("messages", []):
                if isinstance(m.get("content"), list):
                    for part in m["content"]:
                        if part.get("type") == "image_url" and str(part.get("image_url", {}).get("url", "")).startswith("data:image/png;base64,"):
                            state["saw_base64_png"] = True
            # First candidate -> confirm experimental duplication (promote to high); rest -> benign schematic (demote)
            if state["vlm_calls"] == 1:
                verdict_json = {
                    "classification": "confirmed_experimental_duplication",
                    "confidence": 0.94,
                    "rationale": "Identical microscopy field texture duplicated across both panels.",
                }
            else:
                verdict_json = {
                    "classification": "benign_schematic_or_diagram",
                    "confidence": 0.90,
                    "rationale": "Routine repeated icon.",
                }
            resp_obj = {
                "id": f"vlm-{state['vlm_calls']}",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(verdict_json)}}],
            }
            encoded = json.dumps(resp_obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/works/"):
                state["crossref_calls"] += 1
                obj = {
                    "message": {
                        "title": ["Retracted Mock Study"],
                        "updated-by": [
                            {
                                "type": "retraction",
                                "label": "Retraction",
                                "DOI": "10.9999/retraction.notice.2024",
                                "updated": {"date-time": "2024-05-01T00:00:00Z"},
                            }
                        ],
                    }
                }
                encoded = json.dumps(obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return
            self.send_response(404)
            self.end_headers()

    mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockApiHandler)
    mock_port = mock_srv.server_address[1]
    mock_t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    mock_t.start()

    # Build rich non-chart microscopy-like texture image so image_dup fires cleanly
    rng = np.random.default_rng(99)
    base = rng.integers(30, 225, (200, 200, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(base).save(buf, format="PNG")
    img_bytes = buf.getvalue()

    pdf1 = _make_pdf_with_dup_figure_and_cited_doi(
        tmp_path / "paper_one.pdf",
        img_bytes=img_bytes,
        dup_twice=True,
        cited_doi="10.9999/local.rw.hit",
    )
    pdf2 = _make_pdf_with_dup_figure_and_cited_doi(
        tmp_path / "paper_two.pdf",
        img_bytes=img_bytes,
        dup_twice=False,
        cited_doi="10.9999/crossref.retracted.2023",
    )

    rw_csv = tmp_path / "rw_mini.csv"
    rw_csv.write_text(
        "OriginalPaperDOI,Title,Reason,RetractionDate,RetractionDOI\n"
        "10.9999/local.rw.hit,Local RW Retracted Paper,Duplication of Image,2023-02-01,10.9999/rw.notice\n",
        encoding="utf-8",
    )

    port = _free_port()
    token = "test-p1p2-token"
    ws_dir = tmp_path / "ws"
    env = os.environ.copy()
    env["MANUSIFT_CONTROL_PORT"] = str(port)
    env["MANUSIFT_V2_WORKSPACE"] = str(ws_dir)
    env["MANUSIFT_AUTH_TOKEN"] = token
    env["MANUSIFT_WORKER_PYTHON"] = sys.executable
    env["MANUSIFT_VLM_API_KEY"] = "mock-vlm-key"
    env["MANUSIFT_VLM_BASE_URL"] = f"http://127.0.0.1:{mock_port}/v1"
    env["MANUSIFT_CROSSREF_BASE_URL"] = f"http://127.0.0.1:{mock_port}"
    env["MANUSIFT_RW_CSV"] = str(rw_csv)

    proc = subprocess.Popen(
        [sys.executable, "-m", "manusift_server.app", "--port", str(port), "--workspace", str(ws_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base_url = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client(base_url=base_url, timeout=10.0, trust_env=False) as c:
            ready = False
            for _ in range(120):
                try:
                    if c.get("/health").status_code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.05)
            assert ready

        with httpx.Client(base_url=base_url, headers=headers, timeout=120.0, trust_env=False) as client:
            # 1. Screen paper 1
            s1 = client.post("/api/v1/jobs/screen", json={"pdf_path": str(pdf1), "tier": "full"}).json()
            j1, d1 = s1["job_id"], s1["doc_hash"]
            ev1 = _collect_sse(client, f"/api/v1/jobs/{j1}/events")
            assert ev1[-1]["event_type"] == "job_done"
            r1 = client.get(f"/api/v1/jobs/{j1}/result").json()
            assert r1["evidence_coverage"] is not None
            assert r1["evidence_coverage"]["sufficiency_status"] == "partial_coverage"
            assert "no_companion_source_data_attached" in r1["evidence_coverage"]["unverifiable_reasons"]

            # 2. P1.3 VLM visual verification on paper 1
            vlm = client.post(
                f"/api/v1/jobs/{j1}/vlm-verify",
                json={"max_candidates": 4, "apply_verdict": True},
            ).json()
            assert vlm["mode"] == "vlm_verified"
            assert vlm["candidates_prepared"] >= 1
            assert vlm["promoted_count"] == 1
            assert vlm["new_verdict"] == "flagged"
            assert state["saw_base64_png"] is True
            # Verify montage PNG is served cleanly from CAS
            m_rel = vlm["candidates"][0]["montage_artifact"]["rel_path"]
            m_resp = client.get(f"/api/v1/artifacts/{m_rel}")
            assert m_resp.status_code == 200 and m_resp.content[:4] == b"\x89PNG"

            # 3. P2.3 Local RW citation check on paper 1
            cit1 = client.post(f"/api/v1/docs/{d1}/citation-check", json={"allow_network": False}).json()
            assert cit1["retracted_citation_count"] == 1
            assert cit1["hits"][0]["cited_doi"] == "10.9999/local.rw.hit"
            assert cit1["hits"][0]["source"] == "local_rw_index"

            # 4. P2.3 Cross-paper pHash index: index paper 1, then screen & query paper 2
            cp1 = client.post(f"/api/v1/docs/{d1}/cross-paper-check", json={"max_hamming": 4, "index_document": True}).json()
            assert cp1["newly_indexed_count"] >= 1 and cp1["match_count"] == 0

            s2 = client.post("/api/v1/jobs/screen", json={"pdf_path": str(pdf2), "tier": "fast"}).json()
            j2, d2 = s2["job_id"], s2["doc_hash"]
            assert _collect_sse(client, f"/api/v1/jobs/{j2}/events")[-1]["event_type"] == "job_done"

            cp2 = client.post(f"/api/v1/docs/{d2}/cross-paper-check", json={"max_hamming": 4, "index_document": True}).json()
            assert cp2["match_count"] >= 1
            assert cp2["matches"][0]["matched_doc_hash"] == d1
            assert cp2["matches"][0]["hamming_distance"] == 0

            # 5. P2.3 Crossref API citation check on paper 2 (mock server)
            cit2 = client.post(f"/api/v1/docs/{d2}/citation-check", json={"allow_network": True}).json()
            assert cit2["retracted_citation_count"] == 1
            assert cit2["hits"][0]["source"] == "crossref_api"
            assert state["crossref_calls"] == 1

            # 6. Control-plane heavy-module purity MUST remain 100% intact
            assert client.get("/health").json()["heavy_modules_loaded"] == []
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock_srv.shutdown()
        mock_srv.server_close()
        mock_t.join(timeout=5)
