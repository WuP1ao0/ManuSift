"""Tests for Tier-0 #1 ROI Module (M01): CAS Log Compactor & Cursor Reader."""

from __future__ import annotations

from pathlib import Path

from manusift_primitives.cas import CasStore

from manusift_runtime.log_compactor import LogCompactor, compact_log, read_log_slice


def _build_noisy_training_log() -> str:
    lines: list[str] = [
        "\x1b[32m[INFO] Starting reproduction run seed=42 dataset=cifar100\x1b[0m",
        "[INFO] Model initialized: ResNet50 params=23.5M",
    ]
    # Simulate huge tqdm + pip download spinner lines with \r overwrites and ANSI colors
    for step in range(1, 260):
        cr_frames = "\r".join(
            f"\x1b[36mEpoch {step}/260: {pct}%|{'█' * (pct // 10)}{' ' * (10 - pct // 10)}| "
            f"{pct}/100 [00:0{pct // 20}<00:01, 24.5it/s]\x1b[0m"
            for pct in range(5, 101, 5)
        )
        lines.append(cr_frames)

    # Simulate hundreds of repeated deprecation warnings with changing line/step numbers
    for idx in range(180):
        lines.append(
            f"\x1b[33mUserWarning: torch.cuda.amp.autocast(step={idx}) is deprecated; "
            f"use torch.amp.autocast instead.\x1b[0m"
        )

    # Inject crisp metric progression and NaN divergence + traceback tail
    lines.extend(
        [
            "Epoch 1 summary: train_loss=0.8421 val_acc=0.7120 f1=0.705",
            "Epoch 2 summary: train_loss=0.5110 val_acc=0.8145 f1=0.810",
            "Epoch 3 summary: train_loss=nan val_acc=0.0000",
            "RuntimeWarning: invalid value encountered in gradient norm",
            "Traceback (most recent call last):",
            '  File "src/train.py", line 88, in train_epoch',
            "    raise FloatingPointError('loss diverged to NaN')",
            "FloatingPointError: loss diverged to NaN",
        ]
    )
    return "\n".join(lines) + "\n"


def test_compact_log_achieves_high_compression_and_preserves_salient_signals(
    tmp_path: Path,
) -> None:
    cas = CasStore(tmp_path / "cas")
    raw_log = _build_noisy_training_log()
    raw_len = len(raw_log.encode("utf-8"))
    assert raw_len > 50_000

    res = compact_log(
        raw_log, cas, max_bytes=3500, head_lines=10, tail_lines=20, stream_name="stderr"
    )

    # Strict byte budget & >90% reduction
    assert res.raw_bytes == raw_len
    assert res.compacted_bytes <= 3500
    assert len(res.compacted_text.encode("utf-8")) == res.compacted_bytes
    assert res.compression_ratio > 0.90
    assert res.truncated is True
    assert res.folded_duplicate_lines > 100

    # ANSI codes and raw \r stripped cleanly
    assert "\x1b[" not in res.compacted_text
    assert "\r" not in res.compacted_text

    # Head, repeated-warning fold marker, metric/NaN, and traceback preserved
    assert "Starting reproduction run seed=42" in res.compacted_text
    assert "repeated" in res.compacted_text
    assert "FloatingPointError: loss diverged to NaN" in res.compacted_text
    assert "nan_detected" in res.anomalies
    assert res.metrics_extracted.get("train_loss") == "nan"

    # Full unmodified raw log recoverable from CAS
    assert res.cas_uri == f"manusift://cas/{res.raw_sha256}"
    assert cas.get_bytes(res.raw_sha256).decode("utf-8") == raw_log

    # Primitive schema bridge works cleanly
    prim = res.to_primitive()
    assert prim.total_bytes == raw_len
    assert prim.source_path == res.cas_uri


def test_compact_log_detects_oom_cuda_and_silent_exit_anomalies(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    compactor = LogCompactor(cas)

    oom_res = compactor.compact(
        "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 8 GiB"
    )
    assert "oom_detected" in oom_res.anomalies
    assert "cuda_error" in oom_res.anomalies

    silent_res = compactor.compact("", exit_code=137)
    assert "silent_exit" in silent_res.anomalies
    assert silent_res.compacted_bytes == 0


def test_read_log_slice_cursor_pagination(tmp_path: Path) -> None:
    cas = CasStore(tmp_path / "cas")
    raw_lines = [f"line_{i:03d}: value={i}" for i in range(45)]
    raw_log = "\n".join(raw_lines) + "\n"

    res = compact_log(raw_log, cas, max_bytes=3500)

    p1 = read_log_slice(cas, res.raw_sha256, offset_lines=0, limit_lines=20)
    assert p1["total_lines"] == 45
    assert p1["returned_lines"] == 20
    assert p1["lines"][0] == "line_000: value=0"
    assert p1["lines"][-1] == "line_019: value=19"
    assert p1["truncated"] is True
    assert p1["next_offset"] == 20

    p2 = read_log_slice(cas, res.raw_sha256, offset_lines=20, limit_lines=20)
    assert p2["returned_lines"] == 20
    assert p2["next_offset"] == 40
    assert p2["truncated"] is True

    p3 = read_log_slice(cas, res.raw_sha256, offset_lines=40, limit_lines=20)
    assert p3["returned_lines"] == 5
    assert p3["lines"][-1] == "line_044: value=44"
    assert p3["truncated"] is False
    assert p3["next_offset"] is None
