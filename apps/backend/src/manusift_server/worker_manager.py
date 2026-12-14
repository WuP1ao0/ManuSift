"""Async Isolated Forensic Worker Pool & SSE Event Broadcaster.

Zero heavy forensic imports — spawns `python -m manusift_server.worker_entry` child processes
protected by concurrency limits, dedicated loopback TCP event channels, clean cancellation,
and crash/OOM isolation.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

from .cas import CasStore
from .contracts import (
    JobCreatedResponse,
    JobProgressEvent,
    PageRenderResponse,
    ProbeResult,
    ScreenRequest,
    ScreenResult,
    TableSliceResponse,
    VlmVisualCandidate,
)
from .folder_scanner import scan_paper_folder
from .jobs_db import JobStore
from .path_utils import existing_dir_path, existing_file_path, format_worker_stderr_tail


@dataclass
class _ActiveJob:
    job_id: str
    doc_hash: str
    events: list[JobProgressEvent] = field(default_factory=list)
    subscribers: list[asyncio.Queue[JobProgressEvent | None]] = field(default_factory=list)
    proc: asyncio.subprocess.Process | None = None
    cancelled: bool = False
    finished: bool = False

    def publish(self, ev: JobProgressEvent) -> None:
        self.events.append(ev)
        for q in list(self.subscribers):
            q.put_nowait(ev)

    def close_streams(self) -> None:
        self.finished = True
        for q in list(self.subscribers):
            q.put_nowait(None)


class WorkerManager:
    """Supervises isolated forensic worker subprocesses and job streams."""

    def __init__(
        self,
        *,
        cas: CasStore,
        jobs_db: JobStore,
        worker_python: str | None = None,
        max_workers: int = 2,
    ) -> None:
        self.cas = cas
        self.jobs_db = jobs_db
        self.worker_python = worker_python or os.environ.get("MANUSIFT_WORKER_PYTHON") or sys.executable
        self._sem = asyncio.Semaphore(max(1, max_workers))
        self._active: dict[str, _ActiveJob] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._detector_cache: list[str] | None = None

    def active_worker_count(self) -> int:
        return sum(
            1
            for j in self._active.values()
            if j.proc is not None and j.proc.returncode is None
        )

    def submit_screen(self, req: ScreenRequest) -> JobCreatedResponse:
        clean_note = (req.initial_note or "").strip() or None
        raw_folder = (req.folder_path or "").strip() or None
        raw_pdf = req.pdf_path.strip()

        resolved_folder: str | None = None
        if not raw_pdf:
            if not raw_folder:
                raise ValueError("Either pdf_path or folder_path must be provided")
            scan_res = scan_paper_folder(raw_folder)
            resolved_folder = scan_res.folder_path
            if scan_res.primary_pdf is None:
                raise FileNotFoundError(f"No PDF found in folder: {raw_folder}")
            pdf_path = existing_file_path(scan_res.primary_pdf.abs_path)
            if pdf_path is None:
                raise FileNotFoundError(f"PDF not found: {scan_res.primary_pdf.abs_path}")
            if req.companion_paths:
                companions = [
                    p for raw in req.companion_paths if (p := existing_file_path(raw)) is not None
                ]
            else:
                companions = [
                    p
                    for item in scan_res.source_data_files
                    if (p := existing_file_path(item.abs_path)) is not None
                ]
        else:
            pdf_path = existing_file_path(raw_pdf)
            if pdf_path is None:
                raise FileNotFoundError(f"PDF not found: {req.pdf_path}")
            companions = [
                p for raw in req.companion_paths if (p := existing_file_path(raw)) is not None
            ]
            if raw_folder:
                fp = existing_dir_path(raw_folder)
                resolved_folder = str(fp.resolve()) if fp is not None else raw_folder

        resolved_pdf = str(pdf_path.resolve())
        resolved_companions = list(dict.fromkeys(str(p.resolve()) for p in companions))
        doc_hash = self.cas.compute_doc_hash(pdf_path, [Path(p) for p in resolved_companions])
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        result_path = self.cas.job_result_path(job_id)

        self.jobs_db.create(
            job_id=job_id,
            doc_hash=doc_hash,
            pdf_path=resolved_pdf,
            companion_paths=resolved_companions,
            folder_path=resolved_folder,
            initial_note=clean_note,
            tier=req.tier,
            result_path=result_path,
        )

        effective_req = req.model_copy(
            update={
                "pdf_path": resolved_pdf,
                "folder_path": resolved_folder,
                "companion_paths": resolved_companions,
                "initial_note": clean_note,
            }
        )

        active = _ActiveJob(job_id=job_id, doc_hash=doc_hash)
        self._active[job_id] = active

        task = asyncio.create_task(self._run_screen_worker(active, effective_req, result_path))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return JobCreatedResponse(job_id=job_id, doc_hash=doc_hash, status="queued")

    async def _run_screen_worker(self, active: _ActiveJob, req: ScreenRequest, result_path: Path) -> None:
        async with self._sem:
            if active.cancelled:
                self.jobs_db.update(active.job_id, status="cancelled", stage="cancelled", finished=True)
                active.publish(JobProgressEvent(
                    event_type="job_cancelled",
                    job_id=active.job_id,
                    stage="cancelled",
                    message="Cancelled before worker started",
                ))
                active.close_streams()
                return

            self.jobs_db.update(active.job_id, status="running", stage="starting")
            deferred_done_event: list[JobProgressEvent] = []

            async def handle_event_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        line = await reader.readline()
                        if not line:
                            break
                        try:
                            ev = JobProgressEvent.model_validate_json(line.decode("utf-8").strip())
                            if ev.event_type == "job_done":
                                # Hold terminal job_done until proc exits & SQLite commits status='done'
                                deferred_done_event.append(ev)
                                continue
                            if ev.event_type != "detector_started":
                                self.jobs_db.update(
                                    active.job_id,
                                    progress_pct=ev.progress_pct,
                                    stage=ev.stage,
                                )
                            active.publish(ev)
                        except Exception:
                            pass
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass

            server = await asyncio.start_server(handle_event_conn, "127.0.0.1", 0)
            event_port = server.sockets[0].getsockname()[1]

            cmd = [
                self.worker_python,
                "-m",
                "manusift_server.worker_entry",
                "screen",
                "--job-id", active.job_id,
                "--pdf", req.pdf_path,
                "--cas-root", str(self.cas.root),
                "--doc-hash", active.doc_hash,
                "--tier", req.tier,
                "--event-port", str(event_port),
                "--result-out", str(result_path),
            ]
            for cp in req.companion_paths:
                cmd.extend(["--companion", cp])
            if req.inject_stdout_noise:
                cmd.append("--inject-stdout-noise")
            if req.inject_crash_detector:
                cmd.extend(["--inject-crash-detector", req.inject_crash_detector])
            if req.inject_delay_ms > 0:
                cmd.extend(["--inject-delay-ms", str(req.inject_delay_ms)])

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                active.proc = proc
                _out, err = await proc.communicate()
                rc = proc.returncode
                active.proc = None

                if active.cancelled:
                    self.jobs_db.update(
                        active.job_id,
                        status="cancelled",
                        stage="cancelled",
                        error="cancelled by user",
                        finished=True,
                    )
                    active.publish(JobProgressEvent(
                        event_type="job_cancelled",
                        job_id=active.job_id,
                        stage="cancelled",
                        message="Cancelled by user; isolated worker terminated",
                    ))
                elif rc == 0 and result_path.is_file():
                    res = ScreenResult.model_validate_json(result_path.read_text(encoding="utf-8"))
                    self.jobs_db.update(
                        active.job_id,
                        status="done",
                        verdict=res.verdict,
                        score=res.score,
                        finding_count=res.finding_count,
                        issue_count=res.issue_count,
                        progress_pct=100,
                        stage="done",
                        finished=True,
                    )
                    done_ev = (
                        deferred_done_event[-1]
                        if deferred_done_event
                        else JobProgressEvent(
                            event_type="job_done",
                            job_id=active.job_id,
                            stage="done",
                            progress_pct=100,
                            duration_ms=res.total_ms,
                            finding_count=res.finding_count,
                            cumulative_findings=res.finding_count,
                            message=f"verdict={res.verdict}, score={res.score}, issues={res.issue_count}",
                        )
                    )
                    active.publish(done_ev)
                else:
                    tail = format_worker_stderr_tail(err)
                    msg = f"worker_crashed(exit_code={rc}): {tail or 'native exit / OOM'}"
                    self.jobs_db.update(
                        active.job_id,
                        status="failed",
                        stage="failed",
                        error=msg,
                        finished=True,
                    )
                    active.publish(JobProgressEvent(
                        event_type="job_failed",
                        job_id=active.job_id,
                        stage="failed",
                        message=msg,
                    ))
            finally:
                active.proc = None
                server.close()
                await server.wait_closed()
                active.close_streams()

    async def cancel_job(self, job_id: str) -> float:
        t0 = time.perf_counter()
        active = self._active.get(job_id)
        if active is not None:
            active.cancelled = True
            if active.proc is not None and active.proc.returncode is None:
                active.proc.kill()
                await active.proc.wait()
        return round((time.perf_counter() - t0) * 1000.0, 1)

    async def stream_events(self, job_id: str) -> AsyncIterator[str]:
        active = self._active.get(job_id)
        if active is None:
            job = self.jobs_db.get(job_id)
            if job is None:
                raise KeyError(job_id)
            ev_type = "job_done" if job.status == "done" else ("job_cancelled" if job.status == "cancelled" else "job_failed")
            ev = JobProgressEvent(
                event_type=ev_type,
                job_id=job_id,
                stage=job.stage,
                progress_pct=job.progress_pct,
                finding_count=job.finding_count,
                cumulative_findings=job.finding_count,
                message=job.error or f"status={job.status}",
            )
            yield f"data: {ev.model_dump_json()}\n\n"
            return

        q: asyncio.Queue[JobProgressEvent | None] = asyncio.Queue()
        for ev in list(active.events):
            yield f"data: {ev.model_dump_json()}\n\n"
        if active.finished:
            return
        active.subscribers.append(q)
        try:
            while True:
                ev = await q.get()
                if ev is None:
                    break
                yield f"data: {ev.model_dump_json()}\n\n"
        finally:
            if q in active.subscribers:
                active.subscribers.remove(q)

    async def _run_oneshot_worker(self, sub_args: list[str], out_file: Path) -> None:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.worker_python,
            "-m",
            "manusift_server.worker_entry",
            *sub_args,
            "--result-out",
            str(out_file),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0 or not out_file.is_file():
            raise RuntimeError(format_worker_stderr_tail(err) or f"worker exit {proc.returncode}")

    async def run_probe(self, doc_hash: str, detector: str) -> ProbeResult:
        out = self.cas.probes_dir / f"probe_{doc_hash}_{detector}_{uuid.uuid4().hex[:6]}.json"
        try:
            await self._run_oneshot_worker(
                ["probe", "--doc-hash", doc_hash, "--detector", detector, "--cas-root", str(self.cas.root)],
                out,
            )
            return ProbeResult.model_validate_json(out.read_text(encoding="utf-8"))
        finally:
            out.unlink(missing_ok=True)

    async def query_table_slice(self, doc_hash: str, table_id: str, offset: int = 0, limit: int = 100) -> TableSliceResponse:
        out = self.cas.probes_dir / f"tbl_{doc_hash}_{uuid.uuid4().hex[:8]}.json"
        try:
            await self._run_oneshot_worker(
                [
                    "table-slice",
                    "--doc-hash", doc_hash,
                    "--table-id", table_id,
                    "--offset", str(offset),
                    "--limit", str(limit),
                    "--cas-root", str(self.cas.root),
                ],
                out,
            )
            return TableSliceResponse.model_validate_json(out.read_text(encoding="utf-8"))
        finally:
            out.unlink(missing_ok=True)

    async def render_page(self, doc_hash: str, page: int, dpi: int = 150) -> PageRenderResponse:
        out = self.cas.probes_dir / f"page_{doc_hash}_{page}_{dpi}_{uuid.uuid4().hex[:6]}.json"
        try:
            await self._run_oneshot_worker(
                [
                    "render-page",
                    "--doc-hash", doc_hash,
                    "--page", str(page),
                    "--dpi", str(dpi),
                    "--cas-root", str(self.cas.root),
                ],
                out,
            )
            return PageRenderResponse.model_validate_json(out.read_text(encoding="utf-8"))
        finally:
            out.unlink(missing_ok=True)

    async def prepare_visual_crops(
        self,
        doc_hash: str,
        job_result_path: Path,
        *,
        max_candidates: int = 6,
    ) -> list[VlmVisualCandidate]:
        out = self.cas.probes_dir / f"vlm_crops_{doc_hash}_{uuid.uuid4().hex[:6]}.json"
        try:
            await self._run_oneshot_worker(
                [
                    "prepare-visual-crops",
                    "--doc-hash", doc_hash,
                    "--job-result", str(job_result_path),
                    "--max-candidates", str(max_candidates),
                    "--cas-root", str(self.cas.root),
                ],
                out,
            )
            raw = json.loads(out.read_text(encoding="utf-8"))
            return [VlmVisualCandidate.model_validate(item) for item in raw]
        finally:
            out.unlink(missing_ok=True)

    async def extract_phashes(self, doc_hash: str) -> list[dict[str, object]]:
        out = self.cas.probes_dir / f"phashes_{doc_hash}_{uuid.uuid4().hex[:6]}.json"
        try:
            await self._run_oneshot_worker(
                ["extract-phashes", "--doc-hash", doc_hash, "--cas-root", str(self.cas.root)],
                out,
            )
            return list(json.loads(out.read_text(encoding="utf-8")))
        finally:
            out.unlink(missing_ok=True)

    async def list_detectors(self) -> list[str]:
        if self._detector_cache is not None:
            return list(self._detector_cache)
        out = self.cas.probes_dir / f"detectors_{uuid.uuid4().hex[:6]}.json"
        try:
            await self._run_oneshot_worker(["list-detectors"], out)
            self._detector_cache = json.loads(out.read_text(encoding="utf-8"))
            return list(self._detector_cache or [])
        finally:
            out.unlink(missing_ok=True)

    async def shutdown(self) -> None:
        for active in list(self._active.values()):
            active.cancelled = True
            if active.proc is not None and active.proc.returncode is None:
                active.proc.kill()
                await active.proc.wait()
