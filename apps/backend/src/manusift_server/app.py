from __future__ import annotations

import argparse
import mimetypes
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

_T_BOOT0 = time.perf_counter()

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
import uvicorn

from . import __version__
from .agent_primitives import ForensicAgentService
from .cas import CasStore
from .contracts import (
    AgentQueryRequest,
    AgentQueryResponse,
    AgentStreamEvent,
    AgentToolSpec,
    AgentTurnRecord,
    CancelResponse,
    CitationCheckRequest,
    CitationCheckResponse,
    CrossPaperCheckRequest,
    CrossPaperCheckResponse,
    DocumentOverview,
    FolderScanRequest,
    FolderScanResponse,
    HealthResponse,
    JobCreatedResponse,
    JobSummary,
    PageRenderResponse,
    ProbeRequest,
    ProbeResult,
    ScreenRequest,
    ScreenResult,
    TableSliceResponse,
    VlmVerifyRequest,
    VlmVerifyResponse,
)
from .folder_scanner import scan_paper_folder
from .jobs_db import JobStore
from .online_enrichment import CrossPaperPhashIndex, OnlineEnrichmentService
from .vlm_verifier import VlmVisualVerifier
from .worker_manager import WorkerManager

HEAVY_FORBIDDEN_MODULES: tuple[str, ...] = (
    "manusift_core",
    "cv2",
    "scipy",
    "skimage",
    "pymupdf",
    "fitz",
    "torch",
    "easyocr",
    "openpyxl",
    "pdfplumber",
    "pikepdf",
)

BOOT_MS = round((time.perf_counter() - _T_BOOT0) * 1000.0, 1)


def create_app(
    *,
    workspace_root: Path | None = None,
    worker_python: str | None = None,
    max_workers: int | None = None,
    auth_token: str | None = None,
) -> FastAPI:
    ws_root = Path(
        workspace_root or os.environ.get("MANUSIFT_V2_WORKSPACE") or (Path.cwd() / ".manusift_cas")
    ).resolve()
    cas = CasStore(ws_root / "cas")
    jobs_db = JobStore(ws_root / "jobs.db")
    workers = WorkerManager(
        cas=cas,
        jobs_db=jobs_db,
        worker_python=worker_python,
        max_workers=max_workers or int(os.environ.get("MANUSIFT_MAX_WORKERS", "2")),
    )
    agent = ForensicAgentService(cas=cas, jobs_db=jobs_db, workers=workers)
    vlm_verifier = VlmVisualVerifier(cas=cas, jobs_db=jobs_db, workers=workers)
    phash_index = CrossPaperPhashIndex(ws_root / "cross_paper_phash.db")
    online_enrichment = OnlineEnrichmentService(cas=cas, workers=workers, phash_index=phash_index)
    expected_token = auth_token if auth_token is not None else os.environ.get("MANUSIFT_AUTH_TOKEN", "")

    async def verify_auth(authorization: str | None = Header(default=None)) -> None:
        if not expected_token:
            return
        if authorization != f"Bearer {expected_token}":
            raise HTTPException(status_code=401, detail="unauthorized")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await workers.shutdown()
            phash_index.close()
            jobs_db.close()

    app = FastAPI(
        title="ManuSift v2 Control Plane",
        description="Local-first academic-integrity screening control plane, CAS artifact server, and read-only forensic agent API.",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.jobs_db = jobs_db
    app.state.cas = cas
    app.state.workers = workers
    app.state.phash_index = phash_index
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:1420",
            "http://127.0.0.1:1420",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        loaded = [m for m in HEAVY_FORBIDDEN_MODULES if m in sys.modules]
        return HealthResponse(
            ok=True,
            version=__version__,
            pid=os.getpid(),
            boot_ms=BOOT_MS,
            cas_root=str(cas.root),
            heavy_modules_loaded=loaded,
            active_workers=workers.active_worker_count(),
        )

    @app.get("/api/v1/detectors", response_model=list[str], dependencies=[Depends(verify_auth)])
    async def list_detectors() -> list[str]:
        return await workers.list_detectors()

    @app.post("/api/v1/folders/scan", response_model=FolderScanResponse, dependencies=[Depends(verify_auth)])
    async def scan_folder(req: FolderScanRequest) -> FolderScanResponse:
        raw_path = req.folder_path.strip()
        if not raw_path:
            raise HTTPException(status_code=400, detail="folder_path_required")
        try:
            res = scan_paper_folder(
                raw_path,
                max_depth=req.max_depth,
                max_entries=req.max_entries,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"folder_not_found: {exc}") from exc
        except NotADirectoryError as exc:
            raise HTTPException(status_code=400, detail=f"not_a_directory: {exc}") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        payload = res.to_dict()
        payload["folder_name"] = Path(res.folder_path).name or res.folder_path
        return FolderScanResponse.model_validate(payload)

    @app.post("/api/v1/jobs/screen", response_model=JobCreatedResponse, dependencies=[Depends(verify_auth)])
    async def submit_screen(req: ScreenRequest) -> JobCreatedResponse:
        try:
            return workers.submit_screen(req)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/v1/jobs", response_model=list[JobSummary], dependencies=[Depends(verify_auth)])
    async def list_jobs(limit: int = Query(default=50, ge=1, le=500)) -> list[JobSummary]:
        return jobs_db.list_recent(limit=limit)

    @app.get("/api/v1/jobs/{job_id}", response_model=JobSummary, dependencies=[Depends(verify_auth)])
    async def get_job(job_id: str) -> JobSummary:
        job = jobs_db.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return job

    @app.get("/api/v1/jobs/{job_id}/events", dependencies=[Depends(verify_auth)])
    async def stream_job_events(job_id: str) -> StreamingResponse:
        if jobs_db.get(job_id) is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return StreamingResponse(workers.stream_events(job_id), media_type="text/event-stream")

    @app.post("/api/v1/jobs/{job_id}/cancel", response_model=CancelResponse, dependencies=[Depends(verify_auth)])
    async def cancel_job(job_id: str) -> CancelResponse:
        if jobs_db.get(job_id) is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        ms = await workers.cancel_job(job_id)
        return CancelResponse(job_id=job_id, cancelled=True, cancel_ms=ms)

    @app.get("/api/v1/jobs/{job_id}/result", response_model=ScreenResult, dependencies=[Depends(verify_auth)])
    async def get_job_result(job_id: str) -> ScreenResult:
        job = jobs_db.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        if job.status == "failed":
            raise HTTPException(status_code=500, detail=job.error or "job_failed")
        if job.status == "cancelled":
            raise HTTPException(status_code=409, detail="job_cancelled")
        res_path = jobs_db.get_result_path(job_id)
        if res_path is None or not res_path.is_file():
            raise HTTPException(status_code=202, detail=f"job_status={job.status}")
        return ScreenResult.model_validate_json(res_path.read_text(encoding="utf-8"))

    @app.get("/api/v1/docs/{doc_hash}/overview", response_model=DocumentOverview, dependencies=[Depends(verify_auth)])
    async def get_doc_overview(doc_hash: str) -> DocumentOverview:
        try:
            mf = cas.read_manifest(doc_hash)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if mf is None:
            raise HTTPException(status_code=404, detail="document_not_cached")
        return DocumentOverview.model_validate(mf)

    @app.post("/api/v1/docs/{doc_hash}/probe", response_model=ProbeResult, dependencies=[Depends(verify_auth)])
    async def probe_document(doc_hash: str, req: ProbeRequest) -> ProbeResult:
        try:
            return await workers.run_probe(doc_hash, req.detector)
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/v1/docs/{doc_hash}/tables/{table_id}", response_model=TableSliceResponse, dependencies=[Depends(verify_auth)])
    async def get_table_slice(
        doc_hash: str,
        table_id: str,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> TableSliceResponse:
        try:
            return await workers.query_table_slice(doc_hash, table_id, offset=offset, limit=limit)
        except RuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/docs/{doc_hash}/pages/{page}/render", response_model=PageRenderResponse, dependencies=[Depends(verify_auth)])
    async def render_pdf_page(
        doc_hash: str,
        page: int,
        dpi: int = Query(default=150, ge=72, le=300),
    ) -> PageRenderResponse:
        try:
            return await workers.render_page(doc_hash, page, dpi=dpi)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/artifacts/{rel_path:path}", dependencies=[Depends(verify_auth)])
    async def get_artifact(rel_path: str) -> FileResponse:
        try:
            path = cas.resolve_safe_artifact(rel_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        media_type, _ = mimetypes.guess_type(str(path))
        return FileResponse(path, media_type=media_type or "application/octet-stream")

    @app.get("/api/v1/agent/tools", response_model=list[AgentToolSpec], dependencies=[Depends(verify_auth)])
    async def list_agent_tools() -> list[AgentToolSpec]:
        return agent.list_tools()

    @app.post("/api/v1/agent/query", response_model=AgentQueryResponse, dependencies=[Depends(verify_auth)])
    async def agent_query(req: AgentQueryRequest) -> AgentQueryResponse:
        try:
            return await agent.answer_query(req)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post(
        "/api/v1/agent/stream",
        responses={200: {"content": {"text/event-stream": {"schema": AgentStreamEvent.model_json_schema()}}}},
        dependencies=[Depends(verify_auth)],
    )
    async def agent_stream(req: AgentQueryRequest) -> StreamingResponse:
        if jobs_db.get(req.job_id) is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return StreamingResponse(agent.stream_query(req), media_type="text/event-stream")

    @app.post("/api/v1/agent/turns/{turn_id}/cancel", dependencies=[Depends(verify_auth)])
    async def cancel_agent_turn(turn_id: str) -> dict[str, bool | str]:
        return {"turn_id": turn_id, "cancelled": agent.cancel_turn(turn_id)}

    @app.get("/api/v1/jobs/{job_id}/turns", response_model=list[AgentTurnRecord], dependencies=[Depends(verify_auth)])
    async def list_job_turns(job_id: str) -> list[AgentTurnRecord]:
        if jobs_db.get(job_id) is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return agent.list_turns(job_id)

    @app.post(
        "/api/v1/jobs/{job_id}/vlm-verify",
        response_model=VlmVerifyResponse,
        dependencies=[Depends(verify_auth)],
    )
    async def vlm_verify_job(job_id: str, req: VlmVerifyRequest) -> VlmVerifyResponse:
        try:
            return await vlm_verifier.verify_job(job_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=202, detail=str(exc)) from exc

    @app.post(
        "/api/v1/docs/{doc_hash}/cross-paper-check",
        response_model=CrossPaperCheckResponse,
        dependencies=[Depends(verify_auth)],
    )
    async def cross_paper_check(doc_hash: str, req: CrossPaperCheckRequest) -> CrossPaperCheckResponse:
        try:
            return await online_enrichment.check_cross_paper(doc_hash, req)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post(
        "/api/v1/docs/{doc_hash}/citation-check",
        response_model=CitationCheckResponse,
        dependencies=[Depends(verify_auth)],
    )
    async def citation_check(doc_hash: str, req: CitationCheckRequest) -> CitationCheckResponse:
        try:
            return await online_enrichment.check_citations(doc_hash, req)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return app


def export_openapi_schema() -> dict:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="manusift_openapi_") as td:
        tmp_app = create_app(workspace_root=Path(td))
        try:
            return tmp_app.openapi()
        finally:
            tmp_app.state.phash_index.close()
            tmp_app.state.jobs_db.close()


def main() -> None:
    p = argparse.ArgumentParser(prog="manusift-server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("MANUSIFT_CONTROL_PORT", "18765")))
    p.add_argument("--workspace", default=os.environ.get("MANUSIFT_V2_WORKSPACE", ""))
    args = p.parse_args()
    ws_arg = (args.workspace or "").strip()
    if ws_arg:
        os.environ["MANUSIFT_V2_WORKSPACE"] = ws_arg
    application = create_app(workspace_root=Path(ws_arg) if ws_arg else None)
    uvicorn.run(application, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
