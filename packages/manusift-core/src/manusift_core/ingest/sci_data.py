"""Bounded scientific data readers with explicit ``TruncationEvent`` honesty.

Supports deterministic inspection of scientific data files without memory
explosion or unsafe ``pickle`` execution (MS004):
- ``.csv.gz`` / ``.tsv.gz`` / ``.jsonl.gz`` (stdlib ``gzip`` + 50 MB bomb guard)
- ``.npy`` / ``.npz`` (lazy ``numpy.load(..., allow_pickle=False)`` STRICT)
- ``.mat`` (lazy ``scipy.io.loadmat``)
- ``.parquet`` (lazy ``pyarrow.parquet`` with clean ``missing_optional_dep``)
- ``.h5`` / ``.hdf5`` (lazy ``h5py`` with clean ``missing_optional_dep``)
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import TruncationEvent
from manusift_primitives.path_utils import existing_file_path

MAX_DECOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB gzip bomb cap
MAX_KEYS_INSPECTED = 64
_GZIP_CHUNK_BYTES = 65_536


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    try:
        s = str(val).strip()
        if not s or s.lower() in ("na", "n/a", "null", "none", "-", ""):
            return None
        f = float(s)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _is_nan_token(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float):
        return math.isnan(val)
    s = str(val).strip().lower()
    return s in ("", "nan", "na", "n/a", "null", "none")


def _json_safe_scalar(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        if math.isnan(val):
            return None
        if math.isinf(val):
            return "inf" if val > 0 else "-inf"
        return val
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    # Convert numpy scalar types cleanly without eagerly importing numpy
    if hasattr(val, "item") and callable(val.item):
        return _json_safe_scalar(val.item())
    return str(val)


def _detect_format(path: Path) -> str:
    low = path.name.lower()
    if low.endswith(".csv.gz"):
        return "csv.gz"
    if low.endswith(".tsv.gz"):
        return "tsv.gz"
    if low.endswith((".jsonl.gz", ".ndjson.gz")):
        return "jsonl.gz"
    sfx = path.suffix.lower()
    if sfx == ".npy":
        return "npy"
    if sfx == ".npz":
        return "npz"
    if sfx == ".mat":
        return "mat"
    if sfx in (".parquet", ".pq"):
        return "parquet"
    if sfx in (".h5", ".hdf5"):
        return "hdf5"
    raise ValueError(f"Unsupported scientific data format: {path.name!r}")


def _read_gzip_bounded_lines(
    path: Path,
    *,
    max_lines: int,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BYTES,
) -> tuple[list[str], bool, int]:
    """Stream lines from a ``.gz`` file with strict decompressed-byte bomb cap.

    Returns ``(lines, has_more_lines, bytes_read)``.
    Raises ``ValueError`` if decompressed payload exceeds ``max_decompressed_bytes``
    before ``max_lines`` lines are collected.
    """
    lines: list[str] = []
    has_more = False
    total_bytes = 0
    buf = b""

    with gzip.open(path, "rb") as gz:
        while True:
            chunk = gz.read(_GZIP_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_decompressed_bytes:
                raise ValueError(
                    f"Gzip bomb guard triggered: decompressed bytes ({total_bytes}) "
                    f"exceeded cap ({max_decompressed_bytes})"
                )
            buf += chunk
            while b"\n" in buf:
                raw_line, buf = buf.split(b"\n", 1)
                if len(lines) < max_lines:
                    lines.append(raw_line.decode("utf-8", errors="replace").rstrip("\r"))
                else:
                    has_more = True
                    return lines, has_more, total_bytes

    if buf:
        if len(lines) < max_lines:
            lines.append(buf.decode("utf-8", errors="replace").rstrip("\r"))
        else:
            has_more = True
    return lines, has_more, total_bytes


def _tabular_column_stats(
    headers: list[str],
    rows: list[list[Any]],
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    dtypes: dict[str, str] = {}
    stats: dict[str, dict[str, Any]] = {}
    for c_idx, col in enumerate(headers):
        vals = [row[c_idx] if c_idx < len(row) else None for row in rows]
        nums: list[float] = []
        nan_count = 0
        non_empty_non_num = 0
        all_int = True
        for v in vals:
            if _is_nan_token(v):
                nan_count += 1
                continue
            f = _safe_float(v)
            if f is not None:
                nums.append(f)
                if not float(f).is_integer() or ("." in str(v) or "e" in str(v).lower()):
                    all_int = False
            else:
                non_empty_non_num += 1
        if nums and non_empty_non_num == 0:
            dtypes[col] = "int" if all_int else "float"
            stats[col] = {
                "count": len(nums),
                "nan_count": nan_count,
                "min": min(nums),
                "max": max(nums),
                "mean": sum(nums) / len(nums),
            }
        elif not nums and non_empty_non_num == 0:
            dtypes[col] = "null"
        else:
            dtypes[col] = "str"
    return dtypes, stats


def _read_delimited_gz(
    path: Path,
    fmt: str,
    *,
    max_rows: int,
    max_cols: int,
    max_decompressed_bytes: int,
) -> dict[str, Any]:
    delimiter = "\t" if fmt == "tsv.gz" else ","
    # Read header + max_rows data rows (+ 1 peek line to know whether truncated)
    lines, has_more_lines, bytes_read = _read_gzip_bounded_lines(
        path,
        max_lines=max_rows + 2,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    parsed = list(reader)

    trunc_events: list[TruncationEvent] = []
    trunc_reasons: list[str] = []

    if not parsed:
        return {
            "status": "ok",
            "format": fmt,
            "file_path": str(path),
            "selected_key": None,
            "schema": {"columns": [], "dtypes": {}, "decompressed_bytes_read": bytes_read},
            "preview_rows": [],
            "summary_stats": {},
            "truncated": False,
            "truncation_reasons": [],
            "truncation_events": [],
        }

    raw_headers = parsed[0]
    raw_data = parsed[1:]
    truncated_cols = len(raw_headers) > max_cols or any(len(r) > max_cols for r in raw_data)
    truncated_rows = has_more_lines or len(raw_data) > max_rows

    headers = [str(h) for h in raw_headers[:max_cols]]
    preview_rows: list[list[Any]] = [
        [_json_safe_scalar(c) for c in (r[:max_cols] + [""] * max(0, len(headers) - len(r)))]
        for r in raw_data[:max_rows]
    ]

    if truncated_rows:
        trunc_reasons.append("truncated_rows")
        trunc_events.append(
            TruncationEvent(
                source_kind=fmt,
                scope=path.name,
                reason="truncated_rows",
                observed_count=len(raw_data),
                limit=max_rows,
            )
        )
    if truncated_cols:
        trunc_reasons.append("truncated_cols")
        trunc_events.append(
            TruncationEvent(
                source_kind=fmt,
                scope=path.name,
                reason="truncated_cols",
                observed_count=len(raw_headers),
                limit=max_cols,
            )
        )

    dtypes, stats = _tabular_column_stats(headers, preview_rows)
    return {
        "status": "ok",
        "format": fmt,
        "file_path": str(path),
        "selected_key": None,
        "schema": {
            "columns": headers,
            "dtypes": dtypes,
            "preview_row_count": len(preview_rows),
            "total_col_count": len(raw_headers),
            "decompressed_bytes_read": bytes_read,
        },
        "preview_rows": preview_rows,
        "summary_stats": stats,
        "truncated": bool(trunc_reasons),
        "truncation_reasons": trunc_reasons,
        "truncation_events": [e.to_dict() for e in trunc_events],
    }


def _read_jsonl_gz(
    path: Path,
    *,
    max_rows: int,
    max_cols: int,
    max_decompressed_bytes: int,
) -> dict[str, Any]:
    lines, has_more_lines, bytes_read = _read_gzip_bounded_lines(
        path,
        max_lines=max_rows + 1,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    non_empty = [ln for ln in lines if ln.strip()]
    truncated_rows = has_more_lines or len(non_empty) > max_rows

    records: list[dict[str, Any]] = []
    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for ln in non_empty[:max_rows]:
        obj = json.loads(ln)
        if isinstance(obj, dict):
            records.append(obj)
            for k in obj:
                ks = str(k)
                if ks not in seen_keys:
                    seen_keys.add(ks)
                    all_keys.append(ks)
        else:
            records.append({"value": obj})
            if "value" not in seen_keys:
                seen_keys.add("value")
                all_keys.append("value")

    truncated_cols = len(all_keys) > max_cols
    headers = all_keys[:max_cols]
    preview_rows = [[_json_safe_scalar(rec.get(h)) for h in headers] for rec in records]

    trunc_events: list[TruncationEvent] = []
    trunc_reasons: list[str] = []
    if truncated_rows:
        trunc_reasons.append("truncated_rows")
        trunc_events.append(
            TruncationEvent(
                source_kind="jsonl.gz",
                scope=path.name,
                reason="truncated_rows",
                limit=max_rows,
            )
        )
    if truncated_cols:
        trunc_reasons.append("truncated_cols")
        trunc_events.append(
            TruncationEvent(
                source_kind="jsonl.gz",
                scope=path.name,
                reason="truncated_cols",
                observed_count=len(all_keys),
                limit=max_cols,
            )
        )

    dtypes, stats = _tabular_column_stats(headers, preview_rows)
    return {
        "status": "ok",
        "format": "jsonl.gz",
        "file_path": str(path),
        "selected_key": None,
        "schema": {
            "columns": headers,
            "dtypes": dtypes,
            "preview_row_count": len(preview_rows),
            "total_col_count": len(all_keys),
            "decompressed_bytes_read": bytes_read,
        },
        "preview_rows": preview_rows,
        "summary_stats": stats,
        "truncated": bool(trunc_reasons),
        "truncation_reasons": trunc_reasons,
        "truncation_events": [e.to_dict() for e in trunc_events],
    }


def _summarize_ndarray(
    arr: Any,
    *,
    scope: str,
    source_kind: str,
    max_rows: int,
    max_cols: int,
) -> tuple[dict[str, Any], list[list[Any]], dict[str, Any], list[TruncationEvent]]:
    """Produce bounded schema, preview_rows, numeric summary_stats, and TruncationEvents."""
    import numpy as np

    shape = [int(d) for d in arr.shape]
    dtype_str = str(arr.dtype)
    trunc_events: list[TruncationEvent] = []

    summary: dict[str, Any] = {
        "size": int(arr.size),
        "shape": shape,
        "dtype": dtype_str,
    }
    if np.issubdtype(arr.dtype, np.number) and arr.size > 0:
        flat = np.asarray(arr, dtype=np.float64).ravel()
        nan_mask = np.isnan(flat)
        inf_mask = np.isinf(flat)
        finite = flat[~(nan_mask | inf_mask)]
        summary["nan_count"] = int(nan_mask.sum())
        summary["inf_count"] = int(inf_mask.sum())
        summary["finite_count"] = int(finite.size)
        if finite.size > 0:
            summary["min"] = float(np.min(finite))
            summary["max"] = float(np.max(finite))
            summary["mean"] = float(np.mean(finite))
            summary["std"] = float(np.std(finite))
        else:
            summary["min"] = None
            summary["max"] = None
            summary["mean"] = None

    preview_rows: list[list[Any]] = []
    if arr.ndim == 0:
        preview_rows = [[_json_safe_scalar(arr.item())]]
    elif arr.ndim == 1:
        if arr.shape[0] > max_rows:
            trunc_events.append(
                TruncationEvent(
                    source_kind=source_kind,
                    scope=scope,
                    reason="truncated_rows",
                    observed_count=int(arr.shape[0]),
                    limit=max_rows,
                )
            )
        sliced = arr[:max_rows]
        preview_rows = [[_json_safe_scalar(x)] for x in sliced.tolist()]
    elif arr.ndim == 2:
        if arr.shape[0] > max_rows:
            trunc_events.append(
                TruncationEvent(
                    source_kind=source_kind,
                    scope=scope,
                    reason="truncated_rows",
                    observed_count=int(arr.shape[0]),
                    limit=max_rows,
                )
            )
        if arr.shape[1] > max_cols:
            trunc_events.append(
                TruncationEvent(
                    source_kind=source_kind,
                    scope=scope,
                    reason="truncated_cols",
                    observed_count=int(arr.shape[1]),
                    limit=max_cols,
                )
            )
        sliced = arr[:max_rows, :max_cols]
        preview_rows = [[_json_safe_scalar(x) for x in row] for row in sliced.tolist()]
    else:
        # Higher-dimensional array: slice leading 2 axes along index 0 of trailing axes
        idx = (slice(0, max_rows), slice(0, max_cols)) + (0,) * (arr.ndim - 2)
        trunc_events.append(
            TruncationEvent(
                source_kind=source_kind,
                scope=scope,
                reason="truncated",
                detail=f"higher_dim_slice ndim={arr.ndim} shape={shape}",
            )
        )
        if arr.shape[0] > max_rows:
            trunc_events.append(
                TruncationEvent(
                    source_kind=source_kind,
                    scope=scope,
                    reason="truncated_rows",
                    observed_count=int(arr.shape[0]),
                    limit=max_rows,
                )
            )
        if arr.shape[1] > max_cols:
            trunc_events.append(
                TruncationEvent(
                    source_kind=source_kind,
                    scope=scope,
                    reason="truncated_cols",
                    observed_count=int(arr.shape[1]),
                    limit=max_cols,
                )
            )
        sliced = arr[idx]
        preview_rows = [[_json_safe_scalar(x) for x in row] for row in sliced.tolist()]

    arr_schema = {"shape": shape, "dtype": dtype_str, "ndim": int(arr.ndim), "size": int(arr.size)}
    return arr_schema, preview_rows, summary, trunc_events


def _read_numpy_file(
    path: Path,
    fmt: str,
    *,
    max_rows: int,
    max_cols: int,
    key: str | None,
) -> dict[str, Any]:
    import numpy as np

    try:
        loaded = np.load(path, allow_pickle=False)
    except ValueError as exc:
        if "pickle" in str(exc).lower():
            return {
                "status": "error",
                "error_code": "UNSAFE_PICKLE_REJECTED",
                "format": fmt,
                "file_path": str(path),
                "allow_pickle": False,
                "message": str(exc),
                "schema": {},
                "preview_rows": [],
                "summary_stats": {},
                "truncated": False,
                "truncation_reasons": [],
                "truncation_events": [],
            }
        raise

    if fmt == "npy":
        arr_schema, preview_rows, summary, events = _summarize_ndarray(
            loaded,
            scope=path.name,
            source_kind="npy",
            max_rows=max_rows,
            max_cols=max_cols,
        )
        reasons = list(dict.fromkeys(e.reason for e in events))
        return {
            "status": "ok",
            "format": "npy",
            "file_path": str(path),
            "selected_key": None,
            "allow_pickle": False,
            "schema": arr_schema,
            "preview_rows": preview_rows,
            "summary_stats": {"array": summary},
            "truncated": bool(events),
            "truncation_reasons": reasons,
            "truncation_events": [e.to_dict() for e in events],
        }

    # .npz archive
    with loaded as zf:
        all_keys = sorted(zf.files)
        events: list[TruncationEvent] = []
        if len(all_keys) > MAX_KEYS_INSPECTED:
            events.append(
                TruncationEvent(
                    source_kind="npz",
                    scope=path.name,
                    reason="truncated",
                    observed_count=len(all_keys),
                    limit=MAX_KEYS_INSPECTED,
                    detail="npz_keys_capped",
                )
            )
        inspected_keys = all_keys[:MAX_KEYS_INSPECTED]
        if key is not None and key not in all_keys:
            raise KeyError(f"Key {key!r} not found in {path.name}; available={all_keys[:20]}")
        selected_key = key if key is not None else (inspected_keys[0] if inspected_keys else None)

        keys_schema: dict[str, Any] = {}
        summary_stats: dict[str, Any] = {}
        preview_rows: list[list[Any]] = []

        for k in inspected_keys:
            try:
                arr = zf[k]
            except ValueError as exc:
                if "pickle" in str(exc).lower():
                    return {
                        "status": "error",
                        "error_code": "UNSAFE_PICKLE_REJECTED",
                        "format": "npz",
                        "file_path": str(path),
                        "selected_key": k,
                        "allow_pickle": False,
                        "message": str(exc),
                        "schema": {"keys": all_keys},
                        "preview_rows": [],
                        "summary_stats": {},
                        "truncated": False,
                        "truncation_reasons": [],
                        "truncation_events": [],
                    }
                raise
            arr_s, p_rows, arr_stat, arr_events = _summarize_ndarray(
                arr,
                scope=f"{path.name}:{k}",
                source_kind="npz",
                max_rows=max_rows,
                max_cols=max_cols,
            )
            keys_schema[k] = arr_s
            summary_stats[k] = arr_stat
            if k == selected_key:
                preview_rows = p_rows
                events.extend(arr_events)

        reasons = list(dict.fromkeys(e.reason for e in events))
        return {
            "status": "ok",
            "format": "npz",
            "file_path": str(path),
            "selected_key": selected_key,
            "allow_pickle": False,
            "schema": {"keys": all_keys, "arrays": keys_schema},
            "preview_rows": preview_rows,
            "summary_stats": summary_stats,
            "truncated": bool(events),
            "truncation_reasons": reasons,
            "truncation_events": [e.to_dict() for e in events],
        }


def _read_mat_file(
    path: Path,
    *,
    max_rows: int,
    max_cols: int,
    key: str | None,
) -> dict[str, Any]:
    import numpy as np
    from scipy.io import loadmat

    raw = loadmat(path, squeeze_me=False)
    var_names = sorted(k for k in raw if not k.startswith("__"))
    events: list[TruncationEvent] = []
    if len(var_names) > MAX_KEYS_INSPECTED:
        events.append(
            TruncationEvent(
                source_kind="mat",
                scope=path.name,
                reason="truncated",
                observed_count=len(var_names),
                limit=MAX_KEYS_INSPECTED,
                detail="mat_variables_capped",
            )
        )
    inspected = var_names[:MAX_KEYS_INSPECTED]
    if key is not None and key not in var_names:
        raise KeyError(f"Variable {key!r} not found in {path.name}; available={var_names[:20]}")
    selected_key = key if key is not None else (inspected[0] if inspected else None)

    vars_schema: dict[str, Any] = {}
    summary_stats: dict[str, Any] = {}
    preview_rows: list[list[Any]] = []

    for var_name in inspected:
        val = raw[var_name]
        arr = np.asarray(val)
        arr_s, p_rows, arr_stat, arr_events = _summarize_ndarray(
            arr,
            scope=f"{path.name}:{var_name}",
            source_kind="mat",
            max_rows=max_rows,
            max_cols=max_cols,
        )
        vars_schema[var_name] = arr_s
        summary_stats[var_name] = arr_stat
        if var_name == selected_key:
            preview_rows = p_rows
            events.extend(arr_events)

    reasons = list(dict.fromkeys(e.reason for e in events))
    return {
        "status": "ok",
        "format": "mat",
        "file_path": str(path),
        "selected_key": selected_key,
        "schema": {"variables": var_names, "arrays": vars_schema},
        "preview_rows": preview_rows,
        "summary_stats": summary_stats,
        "truncated": bool(events),
        "truncation_reasons": reasons,
        "truncation_events": [e.to_dict() for e in events],
    }


def _read_parquet_file(
    path: Path,
    *,
    max_rows: int,
    max_cols: int,
) -> dict[str, Any]:
    try:
        import pyarrow.parquet as pq
    except ImportError:
        return {
            "status": "missing_optional_dep",
            "format": "parquet",
            "file_path": str(path),
            "selected_key": None,
            "missing_dependency": "pyarrow",
            "install_hint": "manusift-core[sci]",
            "schema": {},
            "preview_rows": [],
            "summary_stats": {},
            "truncated": False,
            "truncation_reasons": [],
            "truncation_events": [],
        }

    pf = pq.ParquetFile(path)
    meta = pf.metadata
    schema = pf.schema_arrow
    all_cols = list(schema.names)
    total_rows = int(meta.num_rows) if meta is not None else 0

    events: list[TruncationEvent] = []
    if total_rows > max_rows:
        events.append(
            TruncationEvent(
                source_kind="parquet",
                scope=path.name,
                reason="truncated_rows",
                observed_count=total_rows,
                limit=max_rows,
            )
        )
    if len(all_cols) > max_cols:
        events.append(
            TruncationEvent(
                source_kind="parquet",
                scope=path.name,
                reason="truncated_cols",
                observed_count=len(all_cols),
                limit=max_cols,
            )
        )

    keep_cols = all_cols[:max_cols]
    batch_iter = pf.iter_batches(batch_size=max_rows, columns=keep_cols)
    first_batch = next(batch_iter, None)
    preview_rows: list[list[Any]] = []
    if first_batch is not None:
        col_lists = [first_batch.column(i).to_pylist()[:max_rows] for i in range(len(keep_cols))]
        n_rows = len(col_lists[0]) if col_lists else 0
        preview_rows = [
            [_json_safe_scalar(col_lists[c][r]) for c in range(len(keep_cols))]
            for r in range(n_rows)
        ]

    dtypes = {field.name: str(field.type) for field in schema}
    _, stats = _tabular_column_stats(keep_cols, preview_rows)
    reasons = list(dict.fromkeys(e.reason for e in events))
    return {
        "status": "ok",
        "format": "parquet",
        "file_path": str(path),
        "selected_key": None,
        "schema": {
            "columns": keep_cols,
            "total_col_count": len(all_cols),
            "total_row_count": total_rows,
            "dtypes": dtypes,
        },
        "preview_rows": preview_rows,
        "summary_stats": stats,
        "truncated": bool(events),
        "truncation_reasons": reasons,
        "truncation_events": [e.to_dict() for e in events],
    }


def _read_hdf5_file(
    path: Path,
    *,
    max_rows: int,
    max_cols: int,
    key: str | None,
) -> dict[str, Any]:
    try:
        import h5py
    except ImportError:
        return {
            "status": "missing_optional_dep",
            "format": "hdf5",
            "file_path": str(path),
            "selected_key": key,
            "missing_dependency": "h5py",
            "install_hint": "manusift-core[sci]",
            "schema": {},
            "preview_rows": [],
            "summary_stats": {},
            "truncated": False,
            "truncation_reasons": [],
            "truncation_events": [],
        }

    import numpy as np

    dataset_paths: list[str] = []
    with h5py.File(path, "r") as hf:

        def _visit(name: str, obj: Any) -> None:
            if isinstance(obj, h5py.Dataset):
                dataset_paths.append(name)

        hf.visititems(_visit)
        dataset_paths.sort()

        events: list[TruncationEvent] = []
        if len(dataset_paths) > MAX_KEYS_INSPECTED:
            events.append(
                TruncationEvent(
                    source_kind="hdf5",
                    scope=path.name,
                    reason="truncated",
                    observed_count=len(dataset_paths),
                    limit=MAX_KEYS_INSPECTED,
                    detail="hdf5_datasets_capped",
                )
            )
        inspected = dataset_paths[:MAX_KEYS_INSPECTED]
        if key is not None and key not in dataset_paths:
            raise KeyError(
                f"Dataset {key!r} not found in {path.name}; available={dataset_paths[:20]}"
            )
        selected_key = key if key is not None else (inspected[0] if inspected else None)

        ds_schema: dict[str, Any] = {}
        summary_stats: dict[str, Any] = {}
        preview_rows: list[list[Any]] = []
        for ds_path in inspected:
            ds = hf[ds_path]
            ds_schema[ds_path] = {
                "shape": [int(d) for d in ds.shape],
                "dtype": str(ds.dtype),
                "ndim": int(ds.ndim),
                "size": int(ds.size),
            }
            if ds_path == selected_key:
                # Read only a bounded slice to avoid OOM on multi-GB HDF5 datasets
                if ds.ndim == 0:
                    arr = np.asarray(ds[()])
                elif ds.ndim == 1:
                    arr = np.asarray(ds[:max_rows])
                    if ds.shape[0] > max_rows:
                        events.append(
                            TruncationEvent(
                                source_kind="hdf5",
                                scope=f"{path.name}:{ds_path}",
                                reason="truncated_rows",
                                observed_count=int(ds.shape[0]),
                                limit=max_rows,
                            )
                        )
                else:
                    idx = (slice(0, max_rows), slice(0, max_cols)) + (0,) * (ds.ndim - 2)
                    arr = np.asarray(ds[idx])
                    if ds.shape[0] > max_rows:
                        events.append(
                            TruncationEvent(
                                source_kind="hdf5",
                                scope=f"{path.name}:{ds_path}",
                                reason="truncated_rows",
                                observed_count=int(ds.shape[0]),
                                limit=max_rows,
                            )
                        )
                    if ds.shape[1] > max_cols:
                        events.append(
                            TruncationEvent(
                                source_kind="hdf5",
                                scope=f"{path.name}:{ds_path}",
                                reason="truncated_cols",
                                observed_count=int(ds.shape[1]),
                                limit=max_cols,
                            )
                        )
                _, preview_rows, arr_stat, _ = _summarize_ndarray(
                    arr,
                    scope=f"{path.name}:{ds_path}",
                    source_kind="hdf5",
                    max_rows=max_rows,
                    max_cols=max_cols,
                )
                summary_stats[ds_path] = arr_stat

    reasons = list(dict.fromkeys(e.reason for e in events))
    return {
        "status": "ok",
        "format": "hdf5",
        "file_path": str(path),
        "selected_key": selected_key,
        "schema": {"datasets": dataset_paths, "arrays": ds_schema},
        "preview_rows": preview_rows,
        "summary_stats": summary_stats,
        "truncated": bool(events),
        "truncation_reasons": reasons,
        "truncation_events": [e.to_dict() for e in events],
    }


def read_scientific_data(
    file_path: str | Path,
    *,
    max_rows: int = 200,
    max_cols: int = 64,
    key: str | None = None,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BYTES,
) -> dict[str, Any]:
    """Read bounded schema, preview rows, and summary stats from scientific data files."""
    resolved = existing_file_path(file_path)
    if resolved is None:
        raise FileNotFoundError(str(file_path))

    safe_rows = max(1, int(max_rows))
    safe_cols = max(1, int(max_cols))
    fmt = _detect_format(resolved)

    if fmt in ("csv.gz", "tsv.gz"):
        return _read_delimited_gz(
            resolved,
            fmt,
            max_rows=safe_rows,
            max_cols=safe_cols,
            max_decompressed_bytes=max_decompressed_bytes,
        )
    if fmt == "jsonl.gz":
        return _read_jsonl_gz(
            resolved,
            max_rows=safe_rows,
            max_cols=safe_cols,
            max_decompressed_bytes=max_decompressed_bytes,
        )
    if fmt in ("npy", "npz"):
        return _read_numpy_file(
            resolved,
            fmt,
            max_rows=safe_rows,
            max_cols=safe_cols,
            key=key,
        )
    if fmt == "mat":
        return _read_mat_file(
            resolved,
            max_rows=safe_rows,
            max_cols=safe_cols,
            key=key,
        )
    if fmt == "parquet":
        return _read_parquet_file(resolved, max_rows=safe_rows, max_cols=safe_cols)
    if fmt == "hdf5":
        return _read_hdf5_file(resolved, max_rows=safe_rows, max_cols=safe_cols, key=key)
    raise ValueError(f"Unsupported scientific data format: {fmt!r}")


__all__ = [
    "MAX_DECOMPRESSED_BYTES",
    "read_scientific_data",
]
