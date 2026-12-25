"""Tier-0 #1 ROI Module (M01): Deterministic CAS Log Compactor & Cursor Reader.

Persists raw unmodified execution logs into :class:`manusift_primitives.cas.CasStore`
(`manusift://cas/<sha256>`) and deterministically compacts ANSI codes, ``\\r``
progress/spinner frames (``tqdm``, ``pip``, epoch bars), and repeated warning
lines into a strict ``<= max_bytes`` UTF-8 view while preserving head lines,
tracebacks/errors, metrics, anomalies, and tail lines.
"""

from __future__ import annotations

import re
from typing import Any

from manusift_primitives.cas import CasStore
from manusift_primitives.escalation import ResourceHandle
from manusift_primitives.schemas import IR_SCHEMA_VERSION
from manusift_primitives.schemas import LogCompactionResult as PrimitiveLogCompactionResult
from pydantic import BaseModel, Field

# ANSI CSI / OSC / single-ESC sequences
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")

# Progress-bar / spinner noise patterns (tqdm, pip, Keras/PyTorch epoch bars)
_PROGRESS_BAR_RE = re.compile(
    r"(?:"
    r"\d{1,3}%\|[^|]{1,60}\|\s*\d+/\d+"  # tqdm bar
    r"|\[[=>.\-\s#█▓▒░━╸]{4,}\]\s*\d{1,3}%"  # bracket bar
    r"|[━╸█▓▒░]{4,}\s*\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?\s*(?:kB|MB|GB|B|it/s)?"  # pip/rich bar
    r"|\bDownloading\b.*\b\d+(?:\.\d+)?\s*(?:kB|MB|GB)/s\b"
    r"|\bETA\s+\d+:\d+"
    r")",
    re.IGNORECASE,
)

_ERROR_LINE_RE = re.compile(
    r"(?:"
    r"^Traceback \(most recent call last\):"
    r"|^\s*File \"[^\"]+\", line \d+"
    r"|\b[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\b\s*:"
    r"|\b(?:FATAL|CRITICAL|Segmentation fault|core dumped|Aborted|Killed)\b"
    r"|\bCUDA\b.*\b(?:error|out of memory|insufficient|failed)\b"
    r"|\bOOM(?:Killed)?\b"
    r")",
    re.IGNORECASE,
)

_METRIC_LINE_RE = re.compile(
    r"\b(?:loss|val_loss|train_loss|acc|accuracy|val_acc|f1|rmse|mae|mse|auc|auroc|"
    r"r2|p[-_ ]?value|p\s*[=<>]\s*0?\.\d+|bleu|rouge|perplexity|ppl|epoch\s*\d+|"
    r"nan|inf|-inf|oom)\b",
    re.IGNORECASE,
)

_METRIC_KV_RE = re.compile(
    r"\b(?P<name>val_loss|train_loss|loss|val_acc|accuracy|acc|f1|rmse|mae|auc|p_value|p-value)"
    r"\s*[:=]\s*(?P<val>[-+]?(?:\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|nan|inf|-inf))\b",
    re.IGNORECASE,
)

_NAN_ANOMALY_RE = re.compile(
    r"(?:"
    r"\b(?:loss|grad|gradient|val_loss|train_loss|metric|output|tensor|logits?)\s*[:=]\s*[-+]?(?:nan|inf|infinity)\b"
    r"|\b(?:detected|found|encountered|is|are|became|diverged to)\s+(?:nan|inf|-inf)\b"
    r"|\bRuntimeWarning:.*invalid value encountered\b"
    r"|\bNaN\b.*\b(?:detected|loss|gradient|divergence)\b"
    r")",
    re.IGNORECASE,
)

_OOM_ANOMALY_RE = re.compile(
    r"(?:"
    r"OutOfMemoryError"
    r"|CUDA out of memory"
    r"|CUDNN_STATUS_ALLOC_FAILED"
    r"|MemoryError"
    r"|Cannot allocate memory"
    r"|OOMKilled"
    r"|oom_kill"
    r"|RESOURCE_EXHAUSTED"
    r"|std::bad_alloc"
    r")",
    re.IGNORECASE,
)

_CUDA_ANOMALY_RE = re.compile(
    r"(?:"
    r"CUDA error"
    r"|CUDA out of memory"
    r"|CUDA driver version is insufficient"
    r"|CUDNN_STATUS_"
    r"|CUBLAS_STATUS_"
    r"|NCCL error"
    r"|no kernel image is available"
    r"|torch\.cuda\.OutOfMemoryError"
    r")",
    re.IGNORECASE,
)

_FOLD_DIGIT_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|\b\d+(?:\.\d+)?\b")
_WARN_OR_REPEAT_RE = re.compile(
    r"\b(?:warning|warn|deprecated|futurewarning|userwarning|info)\b",
    re.IGNORECASE,
)


class LogCompactionResult(BaseModel):
    """Structured result of deterministic CAS log compaction."""

    stream_name: str = "combined"
    raw_sha256: str
    cas_uri: str
    compacted_text: str
    raw_bytes: int
    compacted_bytes: int
    compression_ratio: float
    raw_bytes_suppressed: int
    total_lines: int
    kept_lines: int
    omitted_lines: int
    folded_duplicate_lines: int = 0
    anomalies: list[str] = Field(default_factory=list)
    metrics_extracted: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False
    handle: dict[str, Any] = Field(default_factory=dict)
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_primitive(self) -> PrimitiveLogCompactionResult:
        """Convert to Layer 0 ``manusift_primitives.schemas.LogCompactionResult``."""
        return PrimitiveLogCompactionResult(
            source_path=self.cas_uri,
            total_lines=self.total_lines,
            total_bytes=self.raw_bytes,
            kept_lines=self.kept_lines,
            omitted_lines=self.omitted_lines,
            compacted_text=self.compacted_text,
            error_signatures=tuple(self.anomalies),
            metrics_extracted=dict(self.metrics_extracted),
            truncated=self.truncated,
            ir_schema_version=self.ir_schema_version,
        )


def _strip_ansi_and_cr(raw_text: str) -> list[str]:
    """Strip ANSI codes and collapse ``\\r`` spinner overwrites into clean lines."""
    normalized = raw_text.replace("\r\n", "\n")
    out_lines: list[str] = []
    for raw_line in normalized.split("\n"):
        if "\r" in raw_line:
            frames = [part for part in raw_line.split("\r") if part.strip()]
            line = frames[-1] if frames else ""
        else:
            line = raw_line
        cleaned = _ANSI_RE.sub("", line).rstrip()
        out_lines.append(cleaned)
    while out_lines and out_lines[-1] == "":
        out_lines.pop()
    return out_lines


def _drop_intermediate_progress_bars(lines: list[str]) -> tuple[list[str], int]:
    """Collapse runs of progress-bar lines into a single summary marker."""
    result: list[str] = []
    dropped = 0
    bar_run = 0
    last_bar = ""

    def _flush_bar_run() -> None:
        nonlocal bar_run, last_bar, dropped
        if bar_run == 0:
            return
        if bar_run == 1:
            result.append(last_bar)
        else:
            dropped += bar_run - 1
            result.append(f"[... collapsed {bar_run} progress frames; last: {last_bar[:100]} ...]")
        bar_run = 0
        last_bar = ""

    for line in lines:
        if _PROGRESS_BAR_RE.search(line) and not _ERROR_LINE_RE.search(line):
            bar_run += 1
            last_bar = line.strip()
        else:
            _flush_bar_run()
            result.append(line)
    _flush_bar_run()
    return result, dropped


def _line_fingerprint(line: str) -> str:
    stripped = line.strip()
    if not stripped:
        return ""
    if _WARN_OR_REPEAT_RE.search(stripped):
        return _FOLD_DIGIT_RE.sub("<N>", stripped)
    return stripped


def _fold_consecutive_lines(lines: list[str]) -> tuple[list[str], int]:
    """Fold consecutive identical or near-identical warning lines."""
    if not lines:
        return [], 0
    out: list[str] = []
    folded_total = 0
    idx = 0
    n = len(lines)
    while idx < n:
        cur = lines[idx]
        fp = _line_fingerprint(cur)
        run_end = idx + 1
        if fp:
            while run_end < n and _line_fingerprint(lines[run_end]) == fp:
                run_end += 1
        run_len = run_end - idx
        out.append(cur)
        if run_len >= 2:
            repeats = run_len - 1
            folded_total += repeats
            out.append(f"[... repeated {repeats} times ...]")
        idx = run_end
    return out, folded_total


def _detect_anomalies(lines: list[str], exit_code: int | None = None) -> list[str]:
    anomalies: set[str] = set()
    non_empty = 0
    for line in lines:
        if line.strip():
            non_empty += 1
        if _NAN_ANOMALY_RE.search(line):
            anomalies.add("nan_detected")
        if _OOM_ANOMALY_RE.search(line):
            anomalies.add("oom_detected")
        if _CUDA_ANOMALY_RE.search(line):
            anomalies.add("cuda_error")
    if exit_code is not None and exit_code != 0 and non_empty == 0:
        anomalies.add("silent_exit")
    return sorted(anomalies)


def _extract_metrics(lines: list[str]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for line in lines:
        for m in _METRIC_KV_RE.finditer(line):
            key = m.group("name").lower().replace("-", "_")
            raw_val = m.group("val").lower()
            if raw_val in ("nan", "inf", "-inf"):
                metrics[key] = raw_val
            else:
                try:
                    metrics[key] = float(raw_val)
                except ValueError:
                    metrics[key] = raw_val
    return metrics


def _truncate_line_utf8(line: str, max_bytes: int) -> str:
    encoded = line.encode("utf-8")
    if len(encoded) <= max_bytes:
        return line
    if max_bytes <= 3:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    return encoded[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."


def _render_selected(lines: list[str], keep_indices: set[int]) -> str:
    ordered = sorted(keep_indices)
    parts: list[str] = []
    prev: int | None = None
    for idx in ordered:
        if prev is not None and idx > prev + 1:
            omitted = idx - prev - 1
            parts.append(f"[... {omitted} lines omitted ...]")
        parts.append(lines[idx])
        prev = idx
    return "\n".join(parts)


def _fit_within_byte_budget(
    lines: list[str],
    *,
    head_indices: list[int],
    salient_indices: list[int],
    tail_indices: list[int],
    max_bytes: int,
) -> tuple[str, int]:
    """Assemble selected indices and progressively trim to guarantee ``<= max_bytes``."""
    selected = set(head_indices) | set(salient_indices) | set(tail_indices)
    candidate = _render_selected(lines, selected)
    if len(candidate.encode("utf-8")) <= max_bytes:
        return candidate, len(selected)

    # Cap individual lines first to stop one huge minified line from blowing the budget
    capped_lines = [_truncate_line_utf8(ln, max(120, max_bytes // 6)) for ln in lines]
    candidate = _render_selected(capped_lines, selected)
    if len(candidate.encode("utf-8")) <= max_bytes:
        return candidate, len(selected)

    # Split salient into critical (errors/anomalies) vs metric lines
    critical_set = {
        idx
        for idx in salient_indices
        if _ERROR_LINE_RE.search(lines[idx])
        or _NAN_ANOMALY_RE.search(lines[idx])
        or _OOM_ANOMALY_RE.search(lines[idx])
        or _CUDA_ANOMALY_RE.search(lines[idx])
    }
    metric_only = [idx for idx in salient_indices if idx not in critical_set]

    # Step 1: thin non-critical metric middle lines (keep first & last few)
    head_keep = list(head_indices)
    tail_keep = list(tail_indices)
    crit_keep = sorted(critical_set)
    metric_keep = list(metric_only)

    while len(metric_keep) > 6:
        # Keep evenly sampled metrics including earliest and latest
        half = max(4, len(metric_keep) // 2)
        step = max(1, len(metric_keep) // half)
        sampled = metric_keep[::step]
        if metric_keep[-1] not in sampled:
            sampled.append(metric_keep[-1])
        metric_keep = sampled[:half]
        selected = set(head_keep) | set(crit_keep) | set(metric_keep) | set(tail_keep)
        candidate = _render_selected(capped_lines, selected)
        if len(candidate.encode("utf-8")) <= max_bytes:
            return candidate, len(selected)

    # Step 2: trim head and tail progressively while preserving critical errors & tail end
    while (head_keep or len(tail_keep) > 8) and len(candidate.encode("utf-8")) > max_bytes:
        if len(head_keep) > 3:
            head_keep = head_keep[: max(3, len(head_keep) // 2)]
        elif head_keep:
            head_keep = head_keep[:-1]
        if len(tail_keep) > 8:
            tail_keep = tail_keep[len(tail_keep) // 3 :]
        if len(metric_keep) > 2:
            metric_keep = [metric_keep[0], metric_keep[-1]]
        selected = set(head_keep) | set(crit_keep) | set(metric_keep) | set(tail_keep)
        candidate = _render_selected(capped_lines, selected)
        if len(candidate.encode("utf-8")) <= max_bytes:
            return candidate, len(selected)

    # Step 3: trim critical/tail from the front (keeping innermost errors & final lines)
    priority_list = sorted(set(crit_keep) | set(metric_keep) | set(tail_keep))
    while len(priority_list) > 1 and len(candidate.encode("utf-8")) > max_bytes:
        priority_list = priority_list[max(1, len(priority_list) // 4) :]
        selected = set(head_keep[:2]) | set(priority_list)
        candidate = _render_selected(capped_lines, selected)

    # Step 4: final hard UTF-8 byte ceiling guarantee
    if len(candidate.encode("utf-8")) > max_bytes:
        candidate = _truncate_line_utf8(candidate, max_bytes)
        kept = max(1, candidate.count("\n") + 1)
        return candidate, kept

    return candidate, len(selected)


def compact_log(
    raw_text: str | bytes,
    cas_store: CasStore,
    max_bytes: int = 3500,
    head_lines: int = 20,
    tail_lines: int = 40,
    stream_name: str = "combined",
    *,
    exit_code: int | None = None,
) -> LogCompactionResult:
    """Persist full raw log in CAS and produce a deterministic ``<= max_bytes`` summary."""
    if max_bytes < 64:
        raise ValueError(f"max_bytes must be >= 64, got {max_bytes}")

    if isinstance(raw_text, bytes):
        raw_bytes_data = raw_text
        decoded_text = raw_text.decode("utf-8", errors="replace")
    else:
        decoded_text = raw_text
        raw_bytes_data = raw_text.encode("utf-8")

    raw_sha256, _ = cas_store.put_bytes(raw_bytes_data)
    cas_uri = f"manusift://cas/{raw_sha256}"
    raw_byte_len = len(raw_bytes_data)

    cleaned_lines = _strip_ansi_and_cr(decoded_text)
    total_lines = len(cleaned_lines)
    anomalies = _detect_anomalies(cleaned_lines, exit_code=exit_code)
    metrics = _extract_metrics(cleaned_lines)

    no_bars, bar_dropped = _drop_intermediate_progress_bars(cleaned_lines)
    folded_lines, dup_folded = _fold_consecutive_lines(no_bars)

    n = len(folded_lines)
    h_count = max(0, int(head_lines))
    t_count = max(0, int(tail_lines))

    head_indices = list(range(min(h_count, n)))
    tail_indices = list(range(max(0, n - t_count), n))
    salient_indices = [
        idx
        for idx, line in enumerate(folded_lines)
        if _ERROR_LINE_RE.search(line)
        or _METRIC_LINE_RE.search(line)
        or _NAN_ANOMALY_RE.search(line)
        or _OOM_ANOMALY_RE.search(line)
        or _CUDA_ANOMALY_RE.search(line)
    ]

    if n == 0:
        compacted_text = ""
        kept_lines = 0
    else:
        compacted_text, kept_lines = _fit_within_byte_budget(
            folded_lines,
            head_indices=head_indices,
            salient_indices=salient_indices,
            tail_indices=tail_indices,
            max_bytes=max_bytes,
        )

    compacted_bytes = len(compacted_text.encode("utf-8"))
    if raw_byte_len > 0:
        compression_ratio = round(max(0.0, 1.0 - (compacted_bytes / raw_byte_len)), 4)
    else:
        compression_ratio = 0.0

    omitted_lines = max(0, total_lines - kept_lines)
    truncated = (
        compacted_bytes < raw_byte_len or omitted_lines > 0 or (bar_dropped + dup_folded) > 0
    )

    handle = ResourceHandle(
        uri=cas_uri,
        media_type="text/plain",
        title=f"{stream_name} full raw log ({total_lines} lines)",
        byte_size=raw_byte_len,
        sha256=raw_sha256,
    ).to_dict()

    return LogCompactionResult(
        stream_name=stream_name,
        raw_sha256=raw_sha256,
        cas_uri=cas_uri,
        compacted_text=compacted_text,
        raw_bytes=raw_byte_len,
        compacted_bytes=compacted_bytes,
        compression_ratio=compression_ratio,
        raw_bytes_suppressed=max(0, raw_byte_len - compacted_bytes),
        total_lines=total_lines,
        kept_lines=kept_lines,
        omitted_lines=omitted_lines,
        folded_duplicate_lines=bar_dropped + dup_folded,
        anomalies=anomalies,
        metrics_extracted=metrics,
        truncated=truncated,
        handle=handle,
    )


def read_log_slice(
    cas_store: CasStore,
    sha256: str,
    offset_lines: int = 0,
    limit_lines: int = 100,
) -> dict[str, Any]:
    """Read a cursor-paginated line window from a CAS-persisted full raw log."""
    raw_bytes = cas_store.get_bytes(sha256)
    text = raw_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
    all_lines = text.split("\n")
    if all_lines and all_lines[-1] == "":
        all_lines.pop()

    safe_offset = max(0, int(offset_lines))
    safe_limit = max(1, min(int(limit_lines), 2000))
    total = len(all_lines)
    end = min(total, safe_offset + safe_limit)
    sliced = all_lines[safe_offset:end]
    truncated = end < total

    return {
        "sha256": sha256,
        "cas_uri": f"manusift://cas/{sha256}",
        "offset_lines": safe_offset,
        "limit_lines": safe_limit,
        "total_lines": total,
        "returned_lines": len(sliced),
        "lines": sliced,
        "text": "\n".join(sliced),
        "truncated": truncated,
        "next_offset": end if truncated else None,
    }


class LogCompactor:
    """Object-oriented facade over :func:`compact_log` and :func:`read_log_slice`."""

    def __init__(self, cas_store: CasStore, *, default_max_bytes: int = 3500) -> None:
        self.cas_store = cas_store
        self.default_max_bytes = default_max_bytes

    def compact(
        self,
        raw_text: str | bytes,
        *,
        max_bytes: int | None = None,
        head_lines: int = 20,
        tail_lines: int = 40,
        stream_name: str = "combined",
        exit_code: int | None = None,
    ) -> LogCompactionResult:
        return compact_log(
            raw_text,
            self.cas_store,
            max_bytes=self.default_max_bytes if max_bytes is None else max_bytes,
            head_lines=head_lines,
            tail_lines=tail_lines,
            stream_name=stream_name,
            exit_code=exit_code,
        )

    def read_slice(
        self,
        sha256: str,
        *,
        offset_lines: int = 0,
        limit_lines: int = 100,
    ) -> dict[str, Any]:
        return read_log_slice(
            self.cas_store,
            sha256,
            offset_lines=offset_lines,
            limit_lines=limit_lines,
        )


__all__ = [
    "LogCompactionResult",
    "LogCompactor",
    "compact_log",
    "read_log_slice",
]
