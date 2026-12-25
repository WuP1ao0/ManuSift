"""Zero-pickle Canonical IR persistence & zero-reparse query engine.

Replaces legacy ``parsed_doc.pkl`` with schema-versioned JSON persisted via
:class:`manusift_primitives.cas.CasStore` plus SQLite FTS5 indexing in
:class:`manusift_runtime.state_db.StateDB`.

On-disk layout under ``<cas_root>/bundles/<bundle_id>/``:
- ``doc.json`` — full schema-versioned bundle IR
- ``manifest.json`` — compact metadata & table/figure inventory
- ``tables/<safe_table_id>.json`` — per-table payloads for O(1) paginated slicing
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from manusift_primitives.cas import CasStore, atomic_write_json
from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.schemas import IR_SCHEMA_VERSION
from manusift_primitives.table_coords import col_index_to_letters

from .state_db import StateDB

logger = logging.getLogger("manusift.runtime.ir_store")

_SAFE_TABLE_CHARS_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_table_filename(table_id: str) -> str:
    """Produce a traversal-proof deterministic JSON filename for ``table_id``."""
    cleaned = _SAFE_TABLE_CHARS_RE.sub("_", table_id.strip()).strip("._")
    digest = hashlib.sha256(table_id.encode("utf-8")).hexdigest()[:10]
    prefix = cleaned[:48] if cleaned else "table"
    return f"{prefix}_{digest}.json"


class IrStore:
    """Schema-versioned JSON CAS IR store with FTS5 search and paginated table slicing."""

    def __init__(
        self,
        *,
        cas: CasStore,
        state_db: StateDB,
        expected_schema_version: str = IR_SCHEMA_VERSION,
    ) -> None:
        self.cas = cas
        self.state_db = state_db
        self.expected_schema_version = expected_schema_version

    def _bundle_dir(self, bundle_id: str) -> Path:
        return self.cas.bundle_dir(bundle_id)

    def doc_path(self, bundle_id: str) -> Path:
        return self._bundle_dir(bundle_id) / "doc.json"

    def manifest_path(self, bundle_id: str) -> Path:
        return self._bundle_dir(bundle_id) / "manifest.json"

    def tables_dir(self, bundle_id: str) -> Path:
        return self._bundle_dir(bundle_id) / "tables"

    def save_bundle(self, bundle_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate schema version, atomically persist JSON IR + tables, and index FTS5."""
        bundle_dir = self._bundle_dir(bundle_id)
        bundle_dir.mkdir(parents=True, exist_ok=True)
        tables_dir = self.tables_dir(bundle_id)
        tables_dir.mkdir(parents=True, exist_ok=True)

        doc_data: dict[str, Any] = dict(payload)
        raw_version = doc_data.get("ir_schema_version")
        if raw_version is None:
            doc_data["ir_schema_version"] = self.expected_schema_version
        elif str(raw_version) != self.expected_schema_version:
            raise ValueError(
                f"Incompatible ir_schema_version {raw_version!r}; "
                f"expected {self.expected_schema_version!r}"
            )

        doc_data["bundle_id"] = bundle_id
        doc_hash = str(
            doc_data.get("doc_hash")
            or doc_data.get("primary_sha256")
            or hashlib.sha256(bundle_id.encode("utf-8")).hexdigest()[:16]
        )
        doc_data["doc_hash"] = doc_hash
        title = str(doc_data.get("title") or "")
        pub_date_raw = doc_data.get("pub_date")
        pub_date = str(pub_date_raw) if pub_date_raw is not None else None

        raw_tables = doc_data.get("tables") or []
        table_summaries: list[dict[str, Any]] = []
        table_file_index: dict[str, str] = {}

        for idx, raw_tbl in enumerate(raw_tables):
            if not isinstance(raw_tbl, Mapping):
                continue
            tid = str(raw_tbl.get("table_id") or f"table_{idx}")
            headers = [str(h) for h in (raw_tbl.get("headers") or ())]
            raw_rows = raw_tbl.get("rows") or []
            rows = [
                ["" if cell is None else str(cell) for cell in row]
                for row in raw_rows
                if isinstance(row, (list, tuple))
            ]
            col_count = len(headers) if headers else max((len(r) for r in rows), default=0)
            col_offset = int(raw_tbl.get("col_source_offset", 0) or 0)

            raw_row_nums = raw_tbl.get("row_source_numbers")
            if isinstance(raw_row_nums, (list, tuple)) and len(raw_row_nums) == len(rows):
                row_source_numbers = [int(n) for n in raw_row_nums]
            else:
                start_row = 2 if headers else 1
                row_source_numbers = [start_row + i for i in range(len(rows))]

            tbl_record: dict[str, Any] = {
                "ir_schema_version": self.expected_schema_version,
                "bundle_id": bundle_id,
                "table_id": tid,
                "title": str(raw_tbl.get("title") or raw_tbl.get("caption") or tid),
                "source_file": str(raw_tbl.get("source_file") or raw_tbl.get("source_path") or ""),
                "sheet_name": raw_tbl.get("sheet_name"),
                "headers": headers,
                "rows": rows,
                "row_source_numbers": row_source_numbers,
                "col_source_offset": col_offset,
                "metadata": dict(raw_tbl.get("metadata") or {}),
            }

            fname = _safe_table_filename(tid)
            atomic_write_json(tables_dir / fname, tbl_record)
            table_file_index[tid] = fname
            table_summaries.append(
                {
                    "table_id": tid,
                    "title": tbl_record["title"],
                    "source_file": tbl_record["source_file"],
                    "sheet_name": tbl_record["sheet_name"],
                    "row_count": len(rows),
                    "col_count": col_count,
                    "headers": headers[:50],
                    "file": fname,
                }
            )

        raw_blocks = doc_data.get("text_blocks") or []
        indexed_blocks = self.state_db.index_bundle_text(bundle_id, raw_blocks)

        pages_seen = {
            int(b.get("page_0idx", b.get("page", 0))) for b in raw_blocks if isinstance(b, Mapping)
        }
        page_count = int(doc_data.get("page_count") or ((max(pages_seen) + 1) if pages_seen else 0))

        created_at = float(doc_data.get("created_at") or time.time())
        manifest: dict[str, Any] = {
            "ir_schema_version": self.expected_schema_version,
            "bundle_id": bundle_id,
            "doc_hash": doc_hash,
            "title": title,
            "pub_date": pub_date,
            "page_count": page_count,
            "text_block_count": indexed_blocks,
            "table_count": len(table_summaries),
            "figure_count": len(doc_data.get("figures") or doc_data.get("images") or ()),
            "tables": table_summaries,
            "table_files": table_file_index,
            "artifact_links": list(doc_data.get("artifact_links") or ()),
            "metadata": dict(doc_data.get("metadata") or {}),
            "created_at": created_at,
        }

        atomic_write_json(self.doc_path(bundle_id), doc_data)
        atomic_write_json(self.manifest_path(bundle_id), manifest)
        self.state_db.upsert_bundle(
            bundle_id=bundle_id,
            doc_hash=doc_hash,
            title=title,
            pub_date=pub_date,
            ir_schema_version=self.expected_schema_version,
            manifest=manifest,
            created_at=created_at,
        )
        return manifest

    def load_bundle(self, bundle_id: str) -> dict[str, Any] | None:
        """Load cached JSON IR bundle, returning ``None`` cleanly on missing/corrupt/mismatch."""
        try:
            dp = existing_file_path(self.doc_path(bundle_id))
        except ValueError:
            return None
        if dp is None:
            return None
        try:
            loaded = json.loads(dp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning(
                "Corrupt bundle IR for %s (%s); returning None for re-ingest", bundle_id, exc
            )
            return None
        if not isinstance(loaded, dict):
            logger.warning("Non-object bundle IR for %s; returning None", bundle_id)
            return None
        version = loaded.get("ir_schema_version")
        if str(version) != self.expected_schema_version:
            logger.info(
                "Schema version mismatch for %s: found %r, expected %r",
                bundle_id,
                version,
                self.expected_schema_version,
            )
            return None
        return loaded

    def load_manifest(self, bundle_id: str) -> dict[str, Any] | None:
        """Load compact bundle manifest, returning ``None`` on missing/corrupt/mismatch."""
        try:
            mp = existing_file_path(self.manifest_path(bundle_id))
        except ValueError:
            return None
        if mp is None:
            return None
        try:
            loaded = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Corrupt manifest for %s (%s); returning None", bundle_id, exc)
            return None
        if not isinstance(loaded, dict):
            return None
        if str(loaded.get("ir_schema_version")) != self.expected_schema_version:
            return None
        return loaded

    def _load_table_record(self, bundle_id: str, table_id: str) -> dict[str, Any]:
        manifest = self.load_manifest(bundle_id)
        if manifest is None:
            raise KeyError(f"Bundle not found or schema mismatch: {bundle_id}")

        table_files = manifest.get("table_files") or {}
        fname = table_files.get(table_id)
        if not isinstance(fname, str) or not fname:
            fname = _safe_table_filename(table_id)

        tbl_path = existing_file_path(self.tables_dir(bundle_id) / fname)
        if tbl_path is not None:
            loaded = json.loads(tbl_path.read_text(encoding="utf-8"))
            if (
                isinstance(loaded, dict)
                and str(loaded.get("ir_schema_version")) == self.expected_schema_version
            ):
                return loaded

        raise KeyError(f"Table not found in bundle {bundle_id}: {table_id}")

    def slice_table(
        self,
        bundle_id: str,
        table_id: str,
        offset: int = 0,
        limit: int = 50,
        col_filter: Sequence[str | int] | None = None,
    ) -> dict[str, Any]:
        """Return a paginated, zero-reparse slice of ``table_id`` with 1-based Excel rows."""
        tbl = self._load_table_record(bundle_id, table_id)
        headers: list[str] = [str(h) for h in (tbl.get("headers") or ())]
        all_rows: list[list[str]] = [
            ["" if c is None else str(c) for c in row] for row in (tbl.get("rows") or ())
        ]
        col_offset = int(tbl.get("col_source_offset", 0) or 0)
        total_rows = len(all_rows)
        total_cols = len(headers) if headers else max((len(r) for r in all_rows), default=0)

        raw_row_nums = tbl.get("row_source_numbers")
        if isinstance(raw_row_nums, list) and len(raw_row_nums) == total_rows:
            row_nums = [int(x) for x in raw_row_nums]
        else:
            start_row = 2 if headers else 1
            row_nums = [start_row + i for i in range(total_rows)]

        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(int(limit), 500))

        selected_cols = self._resolve_col_filter(headers, total_cols, col_filter)
        filtered_headers = [headers[i] if i < len(headers) else "" for i in selected_cols]
        col_letters = [col_index_to_letters(col_offset + i) for i in selected_cols]

        end = min(total_rows, safe_offset + safe_limit)
        raw_slice = all_rows[safe_offset:end]
        sliced_rows = [[row[i] if i < len(row) else "" for i in selected_cols] for row in raw_slice]
        sliced_row_nums = row_nums[safe_offset:end]
        truncated = end < total_rows

        return {
            "bundle_id": bundle_id,
            "table_id": table_id,
            "title": str(tbl.get("title") or table_id),
            "source_file": str(tbl.get("source_file") or ""),
            "sheet_name": tbl.get("sheet_name"),
            "headers": filtered_headers,
            "col_indices": selected_cols,
            "col_letters": col_letters,
            "col_source_offset": col_offset,
            "rows": sliced_rows,
            "row_source_numbers": sliced_row_nums,
            "total_rows": total_rows,
            "total_cols": total_cols,
            "offset": safe_offset,
            "limit": safe_limit,
            "returned_rows": len(sliced_rows),
            "truncated": truncated,
            "next_offset": end if truncated else None,
            "parse_calls": 0,
        }

    @staticmethod
    def _resolve_col_filter(
        headers: Sequence[str],
        total_cols: int,
        col_filter: Sequence[str | int] | None,
    ) -> list[int]:
        if col_filter is None:
            return list(range(total_cols))

        header_exact = {h: idx for idx, h in enumerate(headers)}
        header_lower = {h.strip().lower(): idx for idx, h in enumerate(headers)}
        chosen: list[int] = []
        seen: set[int] = set()

        for spec in col_filter:
            idx: int | None = None
            if isinstance(spec, int) and not isinstance(spec, bool):
                if 0 <= spec < total_cols:
                    idx = spec
            elif isinstance(spec, str):
                if spec in header_exact:
                    idx = header_exact[spec]
                else:
                    idx = header_lower.get(spec.strip().lower())
            if idx is not None and idx not in seen:
                seen.add(idx)
                chosen.append(idx)
        return chosen

    def search_text(
        self,
        bundle_id: str,
        query: str,
        *,
        regex: bool = False,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Sub-5ms FTS5 literal search or cached regex scan with exact page/block anchors."""
        if not self.state_db.has_indexed_text(bundle_id):
            bundle = self.load_bundle(bundle_id)
            if bundle is None:
                return []
            self.state_db.index_bundle_text(bundle_id, bundle.get("text_blocks") or ())

        if regex:
            return self.state_db.search_regex(bundle_id, query, limit=limit)
        return self.state_db.search_fts(bundle_id, query, limit=limit)


__all__ = ["IrStore"]
