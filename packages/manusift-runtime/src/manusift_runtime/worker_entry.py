"""Isolated Worker Subprocess Entrypoint for ManuSift Layer 2.

This is the ONLY module in ``packages/manusift-runtime`` permitted to import
``manusift_core`` (lazy-imported inside command handlers so ``ping`` loads zero
heavy libraries). Communicates progress exclusively over a loopback TCP
``127.0.0.1`` event socket and writes responses atomically via
:func:`manusift_primitives.cas.atomic_write_json` — NEVER writes to ``stdout``.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import logging
import os
import socket
import sys
import time
import traceback
from collections.abc import Callable, Mapping
from enum import Enum
from pathlib import Path
from typing import Any

from manusift_primitives.cas import CasStore, atomic_write_json
from manusift_primitives.escalation import ResourceHandle
from manusift_primitives.path_utils import coerce_concrete_path, existing_file_path

logger = logging.getLogger("manusift.runtime.worker_entry")


class _EventChannel:
    """Loopback TCP newline-delimited JSON event emitter (stdout-immune)."""

    def __init__(self, port: int) -> None:
        self._sock: socket.socket | None = None
        if port > 0:
            try:
                self._sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
            except OSError as exc:
                logger.debug("Could not connect to event port %s: %s", port, exc)
                self._sock = None

    def emit(
        self,
        *,
        event_type: str,
        job_id: str,
        stage: str = "",
        progress_pct: int = 0,
        message: str = "",
        data: Mapping[str, Any] | None = None,
    ) -> None:
        if self._sock is None:
            return
        payload = {
            "event_type": event_type,
            "job_id": job_id,
            "stage": stage,
            "progress_pct": max(0, min(100, int(progress_pct))),
            "message": message,
            "data": dict(data or {}),
            "ts": time.time(),
        }
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        try:
            self._sock.sendall(line)
        except OSError:
            self.close()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            finally:
                self._sock = None


def _store_png_in_cas(
    cas: CasStore,
    raw_bytes: bytes,
    *,
    title: str = "rendered image",
) -> dict[str, Any]:
    sha256, _ = cas.put_bytes(raw_bytes)
    uri = f"manusift://cas/{sha256}"
    handle = ResourceHandle(
        uri=uri,
        media_type="image/png",
        title=title,
        byte_size=len(raw_bytes),
        sha256=sha256,
    )
    return {
        "sha256": sha256,
        "uri": uri,
        "byte_size": len(raw_bytes),
        "media_type": "image/png",
        "handle": handle.to_dict(),
    }


def _to_jsonable(obj: Any, cas: CasStore | None = None) -> Any:
    """Convert dataclasses, Pydantic models, Enums, Paths, and bytes cleanly to JSON types."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, bytes):
        if cas is not None:
            return _store_png_in_cas(cas, obj, title="binary blob")
        return {"byte_size": len(obj)}
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return _to_jsonable(obj.model_dump(mode="json"), cas=cas)
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return _to_jsonable(obj.to_dict(), cas=cas)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _to_jsonable(dataclasses.asdict(obj), cas=cas)
    if isinstance(obj, Mapping):
        return {str(k): _to_jsonable(v, cas=cas) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_to_jsonable(v, cas=cas) for v in obj]
    return str(obj)


def _load_core_api() -> Any:
    """Lazy-import ``manusift_core.api`` strictly inside worker command handlers."""
    return importlib.import_module("manusift_core.api")


def _extract_png_bytes(item: Any) -> bytes | None:
    if isinstance(item, bytes):
        return item
    if isinstance(item, (str, Path)):
        p = existing_file_path(item)
        return p.read_bytes() if p is not None else None
    if isinstance(item, Mapping):
        for key in ("png_bytes", "image_bytes", "bytes", "data"):
            val = item.get(key)
            if isinstance(val, bytes):
                return val
        for key in ("png_path", "image_path", "crop_path", "path"):
            val = item.get(key)
            if isinstance(val, (str, Path)):
                p = existing_file_path(val)
                if p is not None:
                    return p.read_bytes()
    return None


def _cmd_ping(
    params: dict[str, Any],
    _cas: CasStore,
    ch: _EventChannel,
    job_id: str,
    *,
    inject_delay_ms: int = 0,
) -> dict[str, Any]:
    """Deterministic built-in echo (NEVER imports ``manusift_core``)."""
    ch.emit(
        event_type="ping_progress",
        job_id=job_id,
        stage="ping",
        progress_pct=25,
        message="worker alive",
    )
    if inject_delay_ms > 0:
        remaining = inject_delay_ms / 1000.0
        step = 0.025
        steps_total = max(1, int(remaining / step))
        done = 0
        while remaining > 0:
            nap = min(step, remaining)
            time.sleep(nap)
            remaining -= nap
            done += 1
            pct = min(90, 25 + int(65 * done / steps_total))
            ch.emit(
                event_type="ping_delay_tick",
                job_id=job_id,
                stage="ping",
                progress_pct=pct,
                message=f"tick {done}/{steps_total}",
            )
    return {
        "pong": True,
        "echo": params,
        "pid": os.getpid(),
    }


def _cmd_render_page(
    params: dict[str, Any],
    cas: CasStore,
    ch: _EventChannel,
    job_id: str,
) -> dict[str, Any]:
    api = _load_core_api()
    ch.emit(
        event_type="stage_progress",
        job_id=job_id,
        stage="render-page",
        progress_pct=30,
        message="rendering PDF page",
    )
    raw = api.render_page_png(**params)
    png_bytes = _extract_png_bytes(raw)
    if png_bytes is None:
        return _to_jsonable(raw, cas=cas)

    cas_info = _store_png_in_cas(
        cas,
        png_bytes,
        title=f"rendered page {params.get('page_0idx', params.get('page', 0))}",
    )
    out: dict[str, Any] = dict(cas_info)
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if k not in ("png_bytes", "image_bytes", "bytes", "data"):
                out[str(k)] = _to_jsonable(v, cas=cas)
    return out


def _cmd_segment_panels(
    params: dict[str, Any],
    cas: CasStore,
    ch: _EventChannel,
    job_id: str,
) -> dict[str, Any]:
    api = _load_core_api()
    ch.emit(
        event_type="stage_progress",
        job_id=job_id,
        stage="segment-panels",
        progress_pct=30,
        message="segmenting figure panels",
    )
    raw = api.segment_page_panels(**params)
    if isinstance(raw, Mapping) and isinstance(raw.get("panels"), list):
        raw_panels = raw["panels"]
        extra_meta = {str(k): _to_jsonable(v, cas=cas) for k, v in raw.items() if k != "panels"}
    elif isinstance(raw, (list, tuple)):
        raw_panels = list(raw)
        extra_meta = {}
    else:
        return _to_jsonable(raw, cas=cas)

    saved_panels: list[dict[str, Any]] = []
    for idx, panel in enumerate(raw_panels):
        p_dict = dict(panel) if isinstance(panel, Mapping) else _to_jsonable(panel, cas=cas)
        if not isinstance(p_dict, dict):
            continue
        png_bytes = _extract_png_bytes(panel)
        cleaned: dict[str, Any] = {
            str(k): _to_jsonable(v, cas=cas)
            for k, v in p_dict.items()
            if k not in ("png_bytes", "image_bytes", "bytes", "data")
        }
        if png_bytes is not None:
            cas_info = _store_png_in_cas(
                cas,
                png_bytes,
                title=f"panel {cleaned.get('label') or cleaned.get('panel_id') or idx}",
            )
            cleaned.update(cas_info)
        saved_panels.append(cleaned)

    return {
        **extra_meta,
        "panel_count": len(saved_panels),
        "panels": saved_panels,
    }


def _cmd_diff_curves(
    params: dict[str, Any],
    cas: CasStore,
    ch: _EventChannel,
    job_id: str,
) -> dict[str, Any]:
    api = _load_core_api()
    ch.emit(
        event_type="stage_progress",
        job_id=job_id,
        stage="diff-curves",
        progress_pct=30,
        message="comparing curves or figure visuals",
    )
    raw = api.diff_curves_or_figures(**params)

    raw_dict: dict[str, Any] | None = None
    if isinstance(raw, Mapping):
        raw_dict = dict(raw)
    elif hasattr(raw, "model_dump") and callable(raw.model_dump):
        dumped = raw.model_dump()
        if isinstance(dumped, Mapping):
            raw_dict = dict(dumped)
    elif hasattr(raw, "to_dict") and callable(raw.to_dict):
        dumped = raw.to_dict()
        if isinstance(dumped, Mapping):
            raw_dict = dict(dumped)
    elif dataclasses.is_dataclass(raw) and not isinstance(raw, type):
        raw_dict = dataclasses.asdict(raw)

    if raw_dict is None:
        if isinstance(raw, (bytes, bytearray)) and len(raw) > 0:
            return _store_png_in_cas(cas, bytes(raw), title="curve visual diff overlay")
        converted = _to_jsonable(raw, cas=cas)
        return converted if isinstance(converted, dict) else {"value": converted}

    overlay_bytes = raw_dict.pop("overlay_png_bytes", None)
    out: dict[str, Any] = {str(k): _to_jsonable(v, cas=cas) for k, v in raw_dict.items()}
    if isinstance(overlay_bytes, (bytes, bytearray)) and len(overlay_bytes) > 0:
        cas_info = _store_png_in_cas(
            cas,
            bytes(overlay_bytes),
            title=str(out.get("overlay_title") or "curve visual diff overlay"),
        )
        out["overlay_uri"] = cas_info["uri"]
        out["overlay_sha256"] = cas_info["sha256"]
        out["overlay_byte_size"] = cas_info["byte_size"]
        out["overlay_handle"] = cas_info["handle"]
    return out


_CORE_COMMAND_MAP: dict[str, str] = {
    "ingest": "ingest_bundle",
    "ingest-jats": "ingest_jats",
    "read-sci-data": "read_scientific_data",
    "scan-workspace": "scan_workspace",
    "repo-audit": "audit_repository",
    "extract-targets": "extract_targets",
    "diff-tables": "diff_paper_vs_reproduced_table",
    "verify-spreadsheet": "verify_spreadsheet",
    "verify-doc-stats": "verify_document_statistics",
    "verify-equations": "verify_equations",
    "verify-formal-proof": "verify_formal_proof",
    "vector-curves": "extract_vector_curves",
    "bio-reagents": "check_bio_reagents",
    "lint-wetlab": "lint_wetlab_protocol",
    "pdf-security": "scan_pdf_security",
}


def dispatch_command(
    cmd: str,
    params: dict[str, Any],
    cas: CasStore,
    ch: _EventChannel,
    job_id: str,
    *,
    inject_delay_ms: int = 0,
) -> dict[str, Any]:
    """Dispatch a single worker RPC command and return a JSON-serializable dict."""
    if cmd == "ping":
        return _cmd_ping(params, cas, ch, job_id, inject_delay_ms=inject_delay_ms)
    if cmd == "render-page":
        return _cmd_render_page(params, cas, ch, job_id)
    if cmd == "segment-panels":
        return _cmd_segment_panels(params, cas, ch, job_id)
    if cmd == "diff-curves":
        return _cmd_diff_curves(params, cas, ch, job_id)

    func_name = _CORE_COMMAND_MAP.get(cmd)
    if func_name is None:
        raise ValueError(f"Unsupported worker command: {cmd!r}")

    api = _load_core_api()
    fn: Callable[..., Any] = getattr(api, func_name)
    ch.emit(
        event_type="stage_progress",
        job_id=job_id,
        stage=cmd,
        progress_pct=25,
        message=f"invoking manusift_core.api.{func_name}",
    )
    raw_result = fn(**params)
    converted = _to_jsonable(raw_result, cas=cas)
    if isinstance(converted, dict):
        return converted
    return {"value": converted}


def _emit_fd1_noise() -> None:
    """Fault-injection hook simulating raw native C-extension stdout chatter on OS fd 1."""
    noise = (
        b"NOISY C LIBRARY STDOUT BANNER {{{ invalid json\n"
        b"[native-lib] warning: unbuffered stdout spam on fd 1\n"
    )
    try:
        os.write(1, noise)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="manusift-worker-entry")
    parser.add_argument("--request", required=True, help="Path to atomic JSON request file")
    parser.add_argument("--response", required=True, help="Path to atomic JSON response file")
    parser.add_argument("--event-port", type=int, default=0, help="Loopback TCP event port")
    args = parser.parse_args(argv)

    req_file = existing_file_path(args.request)
    if req_file is None:
        sys.stderr.write(f"Worker request file missing: {args.request!r}\n")
        return 2

    resp_path = coerce_concrete_path(args.response)
    if resp_path is None:
        sys.stderr.write(f"Invalid worker response path: {args.response!r}\n")
        return 2

    request = json.loads(req_file.read_text(encoding="utf-8"))
    job_id = str(request.get("job_id") or "job_unknown")
    cmd = str(request.get("cmd") or "")
    params = dict(request.get("params") or {})
    cas_root = str(request.get("cas_root") or "")
    inject_stdout_noise = bool(request.get("inject_stdout_noise", False))
    inject_delay_ms = int(request.get("inject_delay_ms", 0) or 0)

    cas = CasStore(cas_root)
    ch = _EventChannel(int(args.event_port))
    t0 = time.perf_counter()

    try:
        if inject_stdout_noise:
            _emit_fd1_noise()

        ch.emit(
            event_type="worker_started",
            job_id=job_id,
            stage=cmd,
            progress_pct=5,
            message=f"starting worker command {cmd}",
        )

        result = dispatch_command(
            cmd,
            params,
            cas,
            ch,
            job_id,
            inject_delay_ms=inject_delay_ms,
        )

        if inject_stdout_noise:
            _emit_fd1_noise()

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        atomic_write_json(
            resp_path,
            {
                "ok": True,
                "job_id": job_id,
                "cmd": cmd,
                "duration_ms": duration_ms,
                "result": result,
            },
        )
        ch.emit(
            event_type="worker_done",
            job_id=job_id,
            stage="done",
            progress_pct=100,
            message=f"completed {cmd} in {duration_ms}ms",
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        sys.stderr.write(tb)
        err_payload = {
            "ok": False,
            "job_id": job_id,
            "cmd": cmd,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": tb,
        }
        atomic_write_json(resp_path, err_payload)
        ch.emit(
            event_type="worker_failed",
            job_id=job_id,
            stage="failed",
            progress_pct=100,
            message=f"{type(exc).__name__}: {exc}",
        )
        return 1
    finally:
        ch.close()


if __name__ == "__main__":
    raise SystemExit(main())
