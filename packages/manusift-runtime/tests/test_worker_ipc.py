"""End-to-end async WorkerManager IPC, stdout-noise immunity, timeout & cancellation tests."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from manusift_primitives.cas import CasStore

from manusift_runtime.state_db import StateDB
from manusift_runtime.worker_manager import WorkerEvent, WorkerManager


@pytest.mark.asyncio
async def test_worker_ping_tcp_event_streaming_and_db_lifecycle(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    with StateDB(tmp_path / "ir.sqlite") as db:
        mgr = WorkerManager(cas=cas, state_db=db, max_workers=2)
        streamed: list[WorkerEvent] = []

        res = await mgr.run_command(
            "ping",
            params={"hello": "manusift", "step": 42},
            on_event=streamed.append,
            timeout_s=20.0,
        )

        assert res.ok is True
        assert res.exit_code == 0
        assert res.result["pong"] is True
        assert res.result["echo"] == {"hello": "manusift", "step": 42}
        assert isinstance(res.result["pid"], int)

        event_types = [ev.event_type for ev in streamed]
        assert "worker_started" in event_types
        assert "ping_progress" in event_types
        assert "worker_done" in event_types

        job = db.get_job(res.job_id)
        assert job is not None
        assert job["status"] == "succeeded"
        assert job["progress_pct"] == 100
        assert mgr.active_worker_count() == 0


@pytest.mark.asyncio
async def test_worker_stdout_noise_immunity(tmp_path: Path) -> None:
    """Native C/Python stdout spam MUST NOT corrupt TCP events or atomic JSON IPC."""
    cas = CasStore(tmp_path / "cas")
    mgr = WorkerManager(cas=cas, max_workers=2)
    events: list[WorkerEvent] = []

    res = await mgr.run_command(
        "ping",
        params={"payload": "clean"},
        on_event=events.append,
        timeout_s=20.0,
        inject_stdout_noise=True,
    )

    assert res.ok is True
    assert res.stdout_bytes_ignored > 0
    assert res.result["pong"] is True
    assert res.result["echo"] == {"payload": "clean"}
    assert any(ev.event_type == "worker_done" for ev in events)


@pytest.mark.asyncio
async def test_worker_timeout_handling(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    with StateDB(tmp_path / "ir.sqlite") as db:
        mgr = WorkerManager(cas=cas, state_db=db, max_workers=2)

        res = await mgr.run_command(
            "ping",
            params={"slow": True},
            timeout_s=0.45,
            inject_delay_ms=4000,
        )

        assert res.ok is False
        assert res.timed_out is True
        assert res.cancelled is False
        assert res.error is not None and "timed_out" in res.error

        job = db.get_job(res.job_id)
        assert job is not None
        assert job["status"] == "timed_out"
        assert mgr.active_worker_count() == 0


@pytest.mark.asyncio
async def test_worker_cancellation_cleans_up_process(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    with StateDB(tmp_path / "ir.sqlite") as db:
        mgr = WorkerManager(cas=cas, state_db=db, max_workers=2)
        started = asyncio.Event()

        def _on_ev(ev: WorkerEvent) -> None:
            if ev.event_type in ("worker_started", "ping_progress", "ping_delay_tick"):
                started.set()

        job_id, task = await mgr.start_command(
            "ping",
            params={"cancel_me": True},
            on_event=_on_ev,
            timeout_s=20.0,
            inject_delay_ms=5000,
        )

        await asyncio.wait_for(started.wait(), timeout=10.0)
        cancelled_ok = await mgr.cancel_job(job_id)
        assert cancelled_ok is True

        res = await asyncio.wait_for(task, timeout=10.0)
        assert res.ok is False
        assert res.cancelled is True

        job = db.get_job(job_id)
        assert job is not None
        assert job["status"] == "cancelled"
        assert mgr.active_worker_count() == 0


def test_worker_entry_render_page_and_segment_panels_offload_pngs_to_cas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from manusift_runtime import worker_entry

    cas = CasStore(tmp_path / "cas")
    ch = worker_entry._EventChannel(0)
    fake_png = b"\x89PNG\r\n\x1a\nfakepngbytes"
    crop_a = b"\x89PNG\r\n\x1a\ncropA"
    crop_b = b"\x89PNG\r\n\x1a\ncropB"

    fake_api = SimpleNamespace(
        render_page_png=lambda **kw: {
            "page": kw["page_0idx"],
            "width": 800,
            "height": 600,
            "png_bytes": fake_png,
        },
        segment_page_panels=lambda **kw: [
            {"panel_id": "pA", "label": "A", "bbox": [0, 0, 100, 100], "png_bytes": crop_a},
            {"panel_id": "pB", "label": "B", "bbox": [100, 0, 200, 100], "png_bytes": crop_b},
        ],
        audit_repository=lambda **kw: {"repo_path": kw["repo_path"], "entrypoints": ["train.py"]},
    )
    monkeypatch.setattr(worker_entry, "_load_core_api", lambda: fake_api)

    rendered = worker_entry.dispatch_command("render-page", {"page_0idx": 2}, cas, ch, "job_render")
    assert rendered["uri"].startswith("manusift://cas/")
    assert "png_bytes" not in rendered
    assert cas.get_bytes(rendered["sha256"]) == fake_png

    seg = worker_entry.dispatch_command("segment-panels", {"page_0idx": 2}, cas, ch, "job_seg")
    assert seg["panel_count"] == 2
    assert len(seg["panels"]) == 2
    assert cas.get_bytes(seg["panels"][0]["sha256"]) == crop_a
    assert cas.get_bytes(seg["panels"][1]["sha256"]) == crop_b
    assert seg["panels"][0]["bbox"] == [0, 0, 100, 100]

    audited = worker_entry.dispatch_command(
        "repo-audit", {"repo_path": "/repo"}, cas, ch, "job_audit"
    )
    assert audited == {"repo_path": "/repo", "entrypoints": ["train.py"]}
