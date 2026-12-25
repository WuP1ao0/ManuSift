"""Async Isolated Worker Pool Supervisor with Loopback TCP IPC & Process-Tree Cleanup.

Zero heavy imports (zero ``manusift_core``, zero CV/PDF/ML libraries, zero stdout
writes). Spawns isolated ``python -m manusift_runtime.worker_entry`` subprocesses
guarded by:
- ``asyncio.Semaphore(max_workers)`` bounded concurrency;
- Dedicated ephemeral loopback TCP ``127.0.0.1:0`` event channel (100% immune to
  native C/Python library stdout chatter);
- Atomic JSON request/response handoff via :func:`atomic_write_json`;
- Cross-platform process-tree termination (Win32 Job Object with
  ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` via pure-stdlib ``ctypes`` on Windows,
  process-group signal kill on POSIX, graceful fallback to ``proc.kill()``).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import signal
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import manusift_primitives
from manusift_primitives.cas import CasStore, atomic_write_json
from manusift_primitives.path_utils import existing_file_path, format_worker_stderr_tail
from pydantic import BaseModel, Field, ValidationError

from .state_db import StateDB

logger = logging.getLogger("manusift.runtime.worker_manager")


class WorkerEvent(BaseModel):
    """Structured progress/lifecycle event streamed over loopback TCP."""

    event_type: str
    job_id: str
    stage: str = ""
    progress_pct: int = 0
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)


class WorkerResult(BaseModel):
    """Structured result returned by :meth:`WorkerManager.run_command`."""

    ok: bool
    job_id: str
    cmd: str
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    exit_code: int = 0
    duration_ms: float = 0.0
    events: list[WorkerEvent] = Field(default_factory=list)
    stderr_tail: str = ""
    stdout_bytes_ignored: int = 0
    cancelled: bool = False
    timed_out: bool = False


# ---------------------------------------------------------------------------
# Pure-stdlib Win32 Job Object guardian (cross-platform safe)
# ---------------------------------------------------------------------------


class _Win32JobObject:
    """Best-effort Win32 Job Object with ``KILL_ON_JOB_CLOSE`` for zero-orphan cleanup."""

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            class _BasicLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _ExtendedLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInfo),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return
            info = _ExtendedLimitInfo()
            info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                handle,
                self._JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if ok:
                self._handle = int(handle)
            else:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError, ValueError) as exc:
            logger.debug("Win32 Job Object unavailable (%s); falling back to proc.kill()", exc)
            self._handle = None

    def assign_pid(self, pid: int) -> bool:
        if self._handle is None or sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = wintypes.BOOL

            proc_h = kernel32.OpenProcess(
                self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE,
                False,
                int(pid),
            )
            if not proc_h:
                return False
            try:
                return bool(kernel32.AssignProcessToJobObject(self._handle, proc_h))
            finally:
                kernel32.CloseHandle(proc_h)
        except (OSError, AttributeError, ValueError) as exc:
            logger.debug("AssignProcessToJobObject failed: %s", exc)
            return False

    def terminate(self, exit_code: int = 1) -> bool:
        if self._handle is None or sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, wintypes.UINT]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            return bool(kernel32.TerminateJobObject(self._handle, int(exit_code)))
        except (OSError, AttributeError, ValueError) as exc:
            logger.debug("TerminateJobObject failed: %s", exc)
            return False

    def close(self) -> None:
        if self._handle is None or sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(self._handle)
        except (OSError, AttributeError, ValueError) as exc:
            logger.debug("CloseHandle failed for job object: %s", exc)
        finally:
            self._handle = None


@dataclass
class _ActiveWorker:
    job_id: str
    cmd: str
    proc: asyncio.subprocess.Process | None = None
    job_object: _Win32JobObject | None = None
    cancelled: bool = False
    events: list[WorkerEvent] = field(default_factory=list)


def _terminate_process_tree(
    proc: asyncio.subprocess.Process | None,
    job_object: _Win32JobObject | None,
) -> None:
    """Terminate worker process and any children across Windows and POSIX."""
    if job_object is not None:
        job_object.terminate(1)

    if proc is None or proc.returncode is not None:
        return

    if sys.platform != "win32" and proc.pid:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGTERM)

    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()


def _force_kill_process_tree(
    proc: asyncio.subprocess.Process | None,
    job_object: _Win32JobObject | None,
) -> None:
    if job_object is not None:
        job_object.terminate(1)
    if proc is None or proc.returncode is not None:
        return
    if sys.platform != "win32" and proc.pid:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


def _build_worker_env(env_overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """Ensure child worker inherits required workspace ``PYTHONPATH`` entries cleanly."""
    env = dict(os.environ)
    runtime_src = str(Path(__file__).resolve().parents[1])
    prim_src = str(Path(manusift_primitives.__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    parts = [p for p in existing_pp.split(os.pathsep) if p]
    for needed in (prim_src, runtime_src):
        if needed not in parts:
            parts.insert(0, needed)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env.setdefault("PYTHONUNBUFFERED", "1")
    if env_overrides:
        env.update({str(k): str(v) for k, v in env_overrides.items()})
    return env


class WorkerManager:
    """Bounded async supervisor spawning isolated ``manusift_runtime.worker_entry`` processes."""

    def __init__(
        self,
        *,
        cas: CasStore,
        state_db: StateDB | None = None,
        worker_python: str | None = None,
        max_workers: int = 2,
        env_overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.cas = cas
        self.state_db = state_db
        self.worker_python = (
            worker_python or os.environ.get("MANUSIFT_WORKER_PYTHON") or sys.executable
        )
        self._sem = asyncio.Semaphore(max(1, int(max_workers)))
        self._env_overrides = dict(env_overrides or {})
        self._active: dict[str, _ActiveWorker] = {}
        self._tasks: dict[str, asyncio.Task[WorkerResult]] = {}

    def active_worker_count(self) -> int:
        return sum(
            1 for w in self._active.values() if w.proc is not None and w.proc.returncode is None
        )

    async def start_command(
        self,
        cmd: str,
        params: Mapping[str, Any] | None = None,
        *,
        job_id: str | None = None,
        on_event: Callable[[WorkerEvent], Any] | None = None,
        timeout_s: float = 300.0,
        inject_stdout_noise: bool = False,
        inject_delay_ms: int = 0,
    ) -> tuple[str, asyncio.Task[WorkerResult]]:
        """Spawn ``run_command`` as a tracked background task and return ``(job_id, task)``."""
        eff_job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
        task: asyncio.Task[WorkerResult] = asyncio.create_task(
            self.run_command(
                cmd,
                params=params,
                job_id=eff_job_id,
                on_event=on_event,
                timeout_s=timeout_s,
                inject_stdout_noise=inject_stdout_noise,
                inject_delay_ms=inject_delay_ms,
            )
        )
        self._tasks[eff_job_id] = task
        task.add_done_callback(lambda _t, jid=eff_job_id: self._tasks.pop(jid, None))
        return eff_job_id, task

    async def run_command(
        self,
        cmd: str,
        params: Mapping[str, Any] | None = None,
        *,
        job_id: str | None = None,
        on_event: Callable[[WorkerEvent], Any] | None = None,
        timeout_s: float = 300.0,
        inject_stdout_noise: bool = False,
        inject_delay_ms: int = 0,
    ) -> WorkerResult:
        """Execute one isolated worker RPC command over loopback TCP + atomic JSON files."""
        eff_job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
        t0 = time.perf_counter()

        active = _ActiveWorker(job_id=eff_job_id, cmd=cmd)
        self._active[eff_job_id] = active

        if self.state_db is not None:
            self.state_db.create_job(job_id=eff_job_id, kind=cmd, status="queued", stage="queued")

        req_path = self.cas.jobs_dir / f"{eff_job_id}.req.json"
        resp_path = self.cas.jobs_dir / f"{eff_job_id}.resp.json"

        try:
            async with self._sem:
                if active.cancelled:
                    return self._finalize_cancelled(active, t0)

                if self.state_db is not None:
                    self.state_db.update_job(eff_job_id, status="running", stage="starting")

                async def _dispatch_event(ev: WorkerEvent) -> None:
                    active.events.append(ev)
                    if self.state_db is not None and ev.event_type != "worker_done":
                        self.state_db.update_job(
                            eff_job_id,
                            progress_pct=ev.progress_pct,
                            stage=ev.stage or cmd,
                        )
                    if on_event is not None:
                        try:
                            maybe_awaitable = on_event(ev)
                            if inspect.isawaitable(maybe_awaitable):
                                await maybe_awaitable
                        except Exception as cb_exc:  # noqa: BLE001
                            logger.debug("on_event callback error: %s", cb_exc)

                conn_tasks: set[asyncio.Task[None]] = set()

                async def _handle_tcp_conn(
                    reader: asyncio.StreamReader,
                    writer: asyncio.StreamWriter,
                ) -> None:
                    cur_task = asyncio.current_task()
                    if cur_task is not None:
                        conn_tasks.add(cur_task)
                    try:
                        while True:
                            raw_line = await reader.readline()
                            if not raw_line:
                                break
                            decoded = raw_line.decode("utf-8", errors="replace").strip()
                            if not decoded:
                                continue
                            try:
                                ev = WorkerEvent.model_validate_json(decoded)
                            except (ValidationError, ValueError) as exc:
                                logger.debug("Ignoring malformed worker event: %s", exc)
                                continue
                            await _dispatch_event(ev)
                    finally:
                        writer.close()
                        with contextlib.suppress(Exception):
                            await writer.wait_closed()
                        if cur_task is not None:
                            conn_tasks.discard(cur_task)

                server = await asyncio.start_server(_handle_tcp_conn, "127.0.0.1", 0)
                event_port = int(server.sockets[0].getsockname()[1])

                request_payload: dict[str, Any] = {
                    "job_id": eff_job_id,
                    "cmd": cmd,
                    "params": dict(params or {}),
                    "cas_root": str(self.cas.root),
                    "inject_stdout_noise": bool(inject_stdout_noise),
                    "inject_delay_ms": max(0, int(inject_delay_ms)),
                }
                atomic_write_json(req_path, request_payload)

                argv = [
                    self.worker_python,
                    "-m",
                    "manusift_runtime.worker_entry",
                    "--request",
                    str(req_path),
                    "--response",
                    str(resp_path),
                    "--event-port",
                    str(event_port),
                ]
                popen_kwargs: dict[str, Any] = {
                    "stdout": asyncio.subprocess.PIPE,
                    "stderr": asyncio.subprocess.PIPE,
                    "env": _build_worker_env(self._env_overrides),
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True

                job_obj = _Win32JobObject()
                active.job_object = job_obj
                stdout_bytes = b""
                stderr_bytes = b""
                timed_out = False

                try:
                    proc = await asyncio.create_subprocess_exec(*argv, **popen_kwargs)
                    active.proc = proc
                    if proc.pid:
                        job_obj.assign_pid(proc.pid)

                    if active.cancelled:
                        _terminate_process_tree(proc, job_obj)
                        await self._reap_process(proc, job_obj)
                        return self._finalize_cancelled(active, t0)

                    try:
                        stdout_bytes, stderr_bytes = await asyncio.wait_for(
                            proc.communicate(),
                            timeout=max(0.05, float(timeout_s)),
                        )
                    except TimeoutError:
                        timed_out = True
                        _terminate_process_tree(proc, job_obj)
                        await self._reap_process(proc, job_obj)
                    except asyncio.CancelledError:
                        active.cancelled = True
                        _terminate_process_tree(proc, job_obj)
                        await self._reap_process(proc, job_obj)
                        self._finalize_cancelled(active, t0)
                        raise

                    # Drain any remaining loopback TCP events emitted just before worker exit
                    if conn_tasks:
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(
                                asyncio.gather(*list(conn_tasks), return_exceptions=True),
                                timeout=1.0,
                            )

                    rc = int(proc.returncode if proc.returncode is not None else -1)
                    duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    stderr_tail = format_worker_stderr_tail(stderr_bytes)

                    if active.cancelled:
                        return self._finalize_cancelled(
                            active,
                            t0,
                            exit_code=rc,
                            stderr_tail=stderr_tail,
                            stdout_bytes_ignored=len(stdout_bytes),
                        )

                    if timed_out:
                        err_msg = f"worker_timed_out after {timeout_s}s"
                        if self.state_db is not None:
                            self.state_db.update_job(
                                eff_job_id,
                                status="timed_out",
                                stage="timed_out",
                                error={"code": "WORKER_TIMEOUT", "message": err_msg},
                                telemetry={"duration_ms": duration_ms},
                                finished=True,
                            )
                        return WorkerResult(
                            ok=False,
                            job_id=eff_job_id,
                            cmd=cmd,
                            error=err_msg,
                            exit_code=rc,
                            duration_ms=duration_ms,
                            events=list(active.events),
                            stderr_tail=stderr_tail,
                            stdout_bytes_ignored=len(stdout_bytes),
                            timed_out=True,
                        )

                    verified_resp = existing_file_path(resp_path)
                    if rc == 0 and verified_resp is not None:
                        raw_resp = json.loads(verified_resp.read_text(encoding="utf-8"))
                        is_ok = bool(raw_resp.get("ok", True))
                        res_data = dict(raw_resp.get("result") or {})
                        err_str = raw_resp.get("error")
                        if is_ok:
                            if self.state_db is not None:
                                self.state_db.update_job(
                                    eff_job_id,
                                    status="succeeded",
                                    progress_pct=100,
                                    stage="done",
                                    telemetry={
                                        "duration_ms": duration_ms,
                                        "stdout_bytes_ignored": len(stdout_bytes),
                                    },
                                    finished=True,
                                )
                            return WorkerResult(
                                ok=True,
                                job_id=eff_job_id,
                                cmd=cmd,
                                result=res_data,
                                exit_code=0,
                                duration_ms=duration_ms,
                                events=list(active.events),
                                stderr_tail=stderr_tail,
                                stdout_bytes_ignored=len(stdout_bytes),
                            )
                        err_msg = str(err_str or "worker returned ok=False")
                    else:
                        err_from_resp = ""
                        if verified_resp is not None:
                            with contextlib.suppress(Exception):
                                parsed_err = json.loads(verified_resp.read_text(encoding="utf-8"))
                                err_from_resp = str(parsed_err.get("error") or "")
                        err_msg = err_from_resp or stderr_tail or f"worker_crashed(exit_code={rc})"

                    if self.state_db is not None:
                        self.state_db.update_job(
                            eff_job_id,
                            status="failed",
                            stage="failed",
                            error={"code": "WORKER_CRASHED", "message": err_msg},
                            telemetry={"duration_ms": duration_ms, "exit_code": rc},
                            finished=True,
                        )
                    return WorkerResult(
                        ok=False,
                        job_id=eff_job_id,
                        cmd=cmd,
                        error=err_msg,
                        exit_code=rc,
                        duration_ms=duration_ms,
                        events=list(active.events),
                        stderr_tail=stderr_tail,
                        stdout_bytes_ignored=len(stdout_bytes),
                    )
                finally:
                    active.proc = None
                    active.job_object = None
                    job_obj.close()
                    server.close()
                    with contextlib.suppress(Exception):
                        await server.wait_closed()
        finally:
            self._active.pop(eff_job_id, None)
            with contextlib.suppress(OSError):
                req_path.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                resp_path.unlink(missing_ok=True)

    async def _reap_process(
        self,
        proc: asyncio.subprocess.Process,
        job_object: _Win32JobObject | None,
    ) -> None:
        if proc.returncode is not None:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except TimeoutError:
            _force_kill_process_tree(proc, job_object)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)

    def _finalize_cancelled(
        self,
        active: _ActiveWorker,
        t0: float,
        *,
        exit_code: int = -1,
        stderr_tail: str = "",
        stdout_bytes_ignored: int = 0,
    ) -> WorkerResult:
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if self.state_db is not None:
            self.state_db.update_job(
                active.job_id,
                status="cancelled",
                stage="cancelled",
                error={"code": "CANCELLED", "message": "cancelled by caller"},
                telemetry={"duration_ms": duration_ms},
                finished=True,
            )
        return WorkerResult(
            ok=False,
            job_id=active.job_id,
            cmd=active.cmd,
            error="cancelled by caller",
            exit_code=exit_code,
            duration_ms=duration_ms,
            events=list(active.events),
            stderr_tail=stderr_tail,
            stdout_bytes_ignored=stdout_bytes_ignored,
            cancelled=True,
        )

    async def cancel_job(self, job_id: str) -> bool:
        """Cleanly terminate an active worker process tree and update state."""
        active = self._active.get(job_id)
        if active is None:
            return False
        active.cancelled = True
        proc = active.proc
        job_obj = active.job_object
        _terminate_process_tree(proc, job_obj)
        if proc is not None:
            await self._reap_process(proc, job_obj)
        return True

    async def shutdown(self) -> None:
        """Cancel and await all in-flight worker processes cleanly."""
        for job_id in list(self._active):
            await self.cancel_job(job_id)
        pending = list(self._tasks.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # ------------------------------------------------------------------
    # High-level typed RPC convenience wrappers
    # ------------------------------------------------------------------

    async def ping(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        on_event: Callable[[WorkerEvent], Any] | None = None,
        timeout_s: float = 30.0,
        inject_stdout_noise: bool = False,
        inject_delay_ms: int = 0,
    ) -> WorkerResult:
        return await self.run_command(
            "ping",
            params=payload or {},
            on_event=on_event,
            timeout_s=timeout_s,
            inject_stdout_noise=inject_stdout_noise,
            inject_delay_ms=inject_delay_ms,
        )

    async def ingest(
        self,
        params: Mapping[str, Any],
        *,
        on_event: Callable[[WorkerEvent], Any] | None = None,
        timeout_s: float = 300.0,
    ) -> WorkerResult:
        return await self.run_command(
            "ingest", params=params, on_event=on_event, timeout_s=timeout_s
        )

    async def repo_audit(
        self,
        params: Mapping[str, Any],
        *,
        on_event: Callable[[WorkerEvent], Any] | None = None,
        timeout_s: float = 120.0,
    ) -> WorkerResult:
        return await self.run_command(
            "repo-audit", params=params, on_event=on_event, timeout_s=timeout_s
        )


__all__ = ["WorkerEvent", "WorkerManager", "WorkerResult"]
