"""Control-plane runtime context for ManuSift Layer 3 MCP server.

Manages the workspace directory (``MANUSIFT_WORKSPACE`` or ``.manusift_cas``),
CAS blob store, SQLite WAL + FTS5 state database, zero-pickle IR store,
stdout-immune worker pool, CAS log compactor, 14-class failure classifier,
retry circuit breaker, and tracked execution subprocesses.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from manusift_primitives.cas import CasStore
from manusift_primitives.path_utils import coerce_concrete_path
from manusift_runtime.failure_classifier import FailureClassifier, RetryCircuitBreaker
from manusift_runtime.ir_store import IrStore
from manusift_runtime.log_compactor import LogCompactor
from manusift_runtime.provenance_graph import ProvenanceGraph
from manusift_runtime.state_db import StateDB
from manusift_runtime.worker_manager import WorkerManager

DEFAULT_WORKSPACE_DIRNAME = ".manusift_cas"


def resolve_workspace_dir(workspace_dir: str | os.PathLike[str] | None = None) -> Path:
    """Resolve a concrete workspace root without ever calling raw ``Path('.')``."""
    raw = workspace_dir if workspace_dir is not None else os.environ.get("MANUSIFT_WORKSPACE")
    if raw is not None:
        coerced = coerce_concrete_path(raw)
        if coerced is not None:
            return coerced.resolve()
    return (Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()


def _terminate_proc_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if sys.platform != "win32" and proc.pid:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()


def _kill_proc_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if sys.platform != "win32" and proc.pid:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


class ManuSiftContext:
    """Lifecycle-managed Layer 3 handle wiring Layer 0 + Layer 2 components."""

    def __init__(
        self,
        workspace_dir: str | os.PathLike[str] | None = None,
        *,
        max_workers: int = 2,
        worker_python: str | None = None,
        repeat_threshold: int = 2,
    ) -> None:
        self.workspace_dir: Path = resolve_workspace_dir(workspace_dir)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.cas: CasStore = CasStore(self.workspace_dir)
        self.state_db: StateDB = StateDB(self.workspace_dir / "ir.sqlite")
        self.graph: ProvenanceGraph = ProvenanceGraph(self.state_db)
        self.ir_store: IrStore = IrStore(cas=self.cas, state_db=self.state_db)
        self.worker_manager: WorkerManager = WorkerManager(
            cas=self.cas,
            state_db=self.state_db,
            worker_python=worker_python,
            max_workers=max_workers,
        )
        self.log_compactor: LogCompactor = LogCompactor(self.cas)
        self.failure_classifier: FailureClassifier = FailureClassifier()
        self.circuit_breaker: RetryCircuitBreaker = RetryCircuitBreaker(
            state_db=self.state_db,
            repeat_threshold=repeat_threshold,
        )
        self._exec_procs: dict[str, asyncio.subprocess.Process] = {}
        self._exec_tasks: dict[str, asyncio.Task[Any]] = {}
        self._exec_cancelled: set[str] = set()
        self._closed: bool = False

    def store_json_artifact(
        self,
        payload: Any,
        *,
        kind: str = "receipt",
        summary: str = "JSON artifact",
    ) -> dict[str, Any]:
        """Persist canonical UTF-8 JSON to CAS and return a ``manusift://`` handle dict."""
        raw = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        ).encode("utf-8")
        sha256, _ = self.cas.put_bytes(raw)
        return {
            "uri": f"manusift://cas/{sha256}",
            "kind": kind,
            "sha256": sha256,
            "bytes": len(raw),
            "summary": summary,
            "media_type": "application/json",
        }

    def register_exec_process(self, job_id: str, proc: asyncio.subprocess.Process) -> None:
        self._exec_procs[job_id] = proc

    def unregister_exec_process(self, job_id: str) -> None:
        self._exec_procs.pop(job_id, None)

    def register_exec_task(self, job_id: str, task: asyncio.Task[Any]) -> None:
        self._exec_tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._exec_tasks.pop(jid, None))

    def get_exec_task(self, job_id: str) -> asyncio.Task[Any] | None:
        return self._exec_tasks.get(job_id)

    def is_exec_cancelled(self, job_id: str) -> bool:
        return job_id in self._exec_cancelled

    def clear_exec_cancelled(self, job_id: str) -> None:
        self._exec_cancelled.discard(job_id)

    async def cancel_exec_job(self, job_id: str, *, reason: str = "cancelled by caller") -> bool:
        """Terminate an active managed execution subprocess cleanly."""
        proc = self._exec_procs.get(job_id)
        task = self._exec_tasks.get(job_id)
        if proc is None and task is None:
            return False

        self._exec_cancelled.add(job_id)
        if proc is not None:
            _terminate_proc_tree(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                _kill_proc_tree(proc)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)

        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

        self.state_db.update_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            error={"code": "CANCELLED", "message": reason},
            finished=True,
        )
        return True

    def cache_get_json(self, namespace: str, key: str) -> dict[str, Any] | None:
        cache_key = self.state_db.compute_cache_key(namespace, key)
        hit = self.state_db.cache_get(cache_key)
        if hit is None:
            return None
        res = hit.get("result")
        return res if isinstance(res, dict) else None

    def cache_set_json(self, namespace: str, key: str, value: Mapping[str, Any]) -> None:
        cache_key = self.state_db.compute_cache_key(namespace, key)
        self.state_db.cache_set(cache_key, namespace, dict(value))

    async def close(self) -> None:
        """Cleanly cancel all active subprocesses/workers and close SQLite WAL."""
        if self._closed:
            return
        self._closed = True
        for jid in list(self._exec_procs) + list(self._exec_tasks):
            await self.cancel_exec_job(jid, reason="server shutdown")
        await self.worker_manager.shutdown()
        self.state_db.close()


__all__ = ["DEFAULT_WORKSPACE_DIRNAME", "ManuSiftContext", "resolve_workspace_dir"]
