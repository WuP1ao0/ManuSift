"""Thread-safe SQLite WAL + FTS5 control-plane state store for ManuSift Layer 2.

Pure Python stdlib ``sqlite3`` (zero heavy imports, zero ``pickle``). Provides:
- WAL-mode durability and forward-compatible ``PRAGMA table_info`` migrations;
- Startup crash recovery marking orphaned ``queued``/``running`` jobs ``failed``;
- Ten canonical tables: ``bundles``, ``text_fts`` (FTS5), ``jobs``, ``runs``,
  ``ledger_checks``, deterministic idempotent ``op_cache``, Phase 2 ``env_builds``
  and TTL-aware ``registry_cache``, and Phase 3 ``provenance_nodes`` /
  ``provenance_edges``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import types
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Self

from manusift_primitives.path_utils import coerce_concrete_path

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")

_SCHEMA_MIGRATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "bundles": (
        ("title", "TEXT NOT NULL DEFAULT ''"),
        ("pub_date", "TEXT"),
        ("ir_schema_version", "TEXT NOT NULL DEFAULT '1.0.0'"),
        ("manifest_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "jobs": (
        ("kind", "TEXT NOT NULL DEFAULT 'generic'"),
        ("status", "TEXT NOT NULL DEFAULT 'queued'"),
        ("progress_pct", "INTEGER NOT NULL DEFAULT 0"),
        ("stage", "TEXT NOT NULL DEFAULT 'queued'"),
        ("ref_id", "TEXT"),
        ("telemetry_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("error_json", "TEXT"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
        ("updated_at", "REAL NOT NULL DEFAULT 0"),
        ("finished_at", "REAL"),
    ),
    "runs": (
        ("bundle_id", "TEXT NOT NULL DEFAULT ''"),
        ("command_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("exit_code", "INTEGER"),
        ("error_class", "TEXT"),
        ("error_signature", "TEXT"),
        ("telemetry_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("log_handle", "TEXT"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "ledger_checks": (
        ("bundle_id", "TEXT NOT NULL DEFAULT ''"),
        ("claim_id", "TEXT"),
        ("verifier", "TEXT NOT NULL DEFAULT ''"),
        ("status", "TEXT NOT NULL DEFAULT ''"),
        ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "op_cache": (
        ("tool_name", "TEXT NOT NULL DEFAULT ''"),
        ("result_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "env_builds": (
        ("bundle_id", "TEXT"),
        ("backend", "TEXT NOT NULL DEFAULT ''"),
        ("status", "TEXT NOT NULL DEFAULT ''"),
        ("anchor_date", "TEXT"),
        ("spec_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("uris_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "registry_cache": (
        ("etag", "TEXT"),
        ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("fetched_at", "REAL NOT NULL DEFAULT 0"),
        ("ttl_s", "REAL NOT NULL DEFAULT 0"),
    ),
    "provenance_nodes": (
        ("bundle_id", "TEXT NOT NULL DEFAULT ''"),
        ("node_kind", "TEXT NOT NULL DEFAULT ''"),
        ("label", "TEXT NOT NULL DEFAULT ''"),
        ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "provenance_edges": (
        ("bundle_id", "TEXT NOT NULL DEFAULT ''"),
        ("src_id", "TEXT NOT NULL DEFAULT ''"),
        ("dst_id", "TEXT NOT NULL DEFAULT ''"),
        ("relation", "TEXT NOT NULL DEFAULT ''"),
        ("metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
}


def escape_fts5_query(raw_query: str) -> str:
    """Convert an arbitrary user query string into a safe FTS5 ``MATCH`` expression."""
    cleaned = raw_query.strip()
    if not cleaned:
        return ""
    tokens = _FTS_TOKEN_RE.findall(cleaned)
    if not tokens:
        escaped = cleaned.replace('"', '""')
        return f'"{escaped}"'
    if len(tokens) == 1:
        return f'"{tokens[0]}"'
    return " AND ".join(f'"{tok}"' for tok in tokens)


def _make_snippet(text: str, start: int, end: int, radius: int = 80) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    snippet = re.sub(r"\s+", " ", text[lo:hi]).strip()
    if lo > 0:
        snippet = "..." + snippet
    if hi < len(text):
        snippet = snippet + "..."
    return snippet


def _json_loads_safe(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


class StateDB:
    """Thread-safe SQLite WAL + FTS5 state database for Layer 2 control plane."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        resolved = coerce_concrete_path(db_path)
        if resolved is None:
            raise ValueError(f"Invalid StateDB path: {db_path!r}")
        self.db_path: Path = resolved.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.journal_mode: str = ""
        self.recovered_job_count: int = 0
        self._init_schema()
        self.recovered_job_count = self._recover_interrupted_jobs()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            mode_row = self._conn.execute("PRAGMA journal_mode=WAL;").fetchone()
            self.journal_mode = str(mode_row[0]).lower() if mode_row else ""
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bundles (
                    bundle_id TEXT PRIMARY KEY,
                    doc_hash TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    pub_date TEXT,
                    ir_schema_version TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS text_fts USING fts5(
                    bundle_id UNINDEXED,
                    page_0idx UNINDEXED,
                    block_id UNINDEXED,
                    text,
                    tokenize='porter unicode61'
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress_pct INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    ref_id TEXT,
                    telemetry_json TEXT NOT NULL DEFAULT '{}',
                    error_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    bundle_id TEXT NOT NULL,
                    command_json TEXT NOT NULL,
                    exit_code INTEGER,
                    error_class TEXT,
                    error_signature TEXT,
                    telemetry_json TEXT NOT NULL DEFAULT '{}',
                    log_handle TEXT,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger_checks (
                    check_id TEXT PRIMARY KEY,
                    bundle_id TEXT NOT NULL,
                    claim_id TEXT,
                    verifier TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS op_cache (
                    cache_key TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS env_builds (
                    env_digest TEXT PRIMARY KEY,
                    bundle_id TEXT,
                    backend TEXT NOT NULL,
                    status TEXT NOT NULL,
                    anchor_date TEXT,
                    spec_json TEXT NOT NULL DEFAULT '{}',
                    uris_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS registry_cache (
                    provider TEXT NOT NULL,
                    identifier TEXT NOT NULL,
                    etag TEXT,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    ttl_s REAL NOT NULL,
                    PRIMARY KEY (provider, identifier)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS provenance_nodes (
                    node_id TEXT PRIMARY KEY,
                    bundle_id TEXT NOT NULL,
                    node_kind TEXT NOT NULL,
                    label TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS provenance_edges (
                    edge_id TEXT PRIMARY KEY,
                    bundle_id TEXT NOT NULL,
                    src_id TEXT NOT NULL,
                    dst_id TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

            self._apply_column_migrations()

            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_status_updated ON jobs(status, updated_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_bundle_sig "
                "ON runs(bundle_id, error_signature, created_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_checks_bundle "
                "ON ledger_checks(bundle_id, created_at ASC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_op_cache_tool ON op_cache(tool_name, created_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_env_builds_bundle "
                "ON env_builds(bundle_id, created_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_registry_cache_fetched "
                "ON registry_cache(provider, fetched_at DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_nodes_bundle "
                "ON provenance_nodes(bundle_id, node_kind, node_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_edges_bundle "
                "ON provenance_edges(bundle_id, relation, edge_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_edges_src "
                "ON provenance_edges(src_id, dst_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_provenance_edges_dst "
                "ON provenance_edges(dst_id, src_id)"
            )

    def _apply_column_migrations(self) -> None:
        """Forward-compatible column migration via ``PRAGMA table_info``."""
        for table_name, columns in _SCHEMA_MIGRATIONS.items():
            existing = {
                str(row["name"])
                for row in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()
            }
            for col_name, col_def in columns:
                if col_name not in existing:
                    self._conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")

    def _recover_interrupted_jobs(self) -> int:
        now = time.time()
        err_payload = json.dumps(
            {
                "code": "WORKER_CRASHED",
                "message": "interrupted: runtime restarted while job was active",
            },
            ensure_ascii=False,
        )
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    stage = 'interrupted',
                    error_json = COALESCE(error_json, ?),
                    updated_at = ?,
                    finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (err_payload, now, now),
            )
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Bundles & FTS5 Text Index
    # ------------------------------------------------------------------

    def upsert_bundle(
        self,
        *,
        bundle_id: str,
        doc_hash: str,
        title: str = "",
        pub_date: str | None = None,
        ir_schema_version: str = "1.0.0",
        manifest: Mapping[str, Any] | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        manifest_text = json.dumps(dict(manifest or {}), ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO bundles (
                    bundle_id, doc_hash, title, pub_date,
                    ir_schema_version, manifest_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bundle_id) DO UPDATE SET
                    doc_hash = excluded.doc_hash,
                    title = excluded.title,
                    pub_date = excluded.pub_date,
                    ir_schema_version = excluded.ir_schema_version,
                    manifest_json = excluded.manifest_json
                """,
                (bundle_id, doc_hash, title, pub_date, ir_schema_version, manifest_text, ts),
            )
        rec = self.get_bundle(bundle_id)
        assert rec is not None
        return rec

    def get_bundle(self, bundle_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM bundles WHERE bundle_id = ?", (bundle_id,)
            ).fetchone()
        return self._row_to_bundle(row) if row is not None else None

    def get_bundle_by_hash(self, doc_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM bundles WHERE doc_hash = ?", (doc_hash,)
            ).fetchone()
        return self._row_to_bundle(row) if row is not None else None

    def list_bundles(self, limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM bundles ORDER BY created_at DESC LIMIT ?", (capped,)
            ).fetchall()
        return [self._row_to_bundle(r) for r in rows]

    def index_bundle_text(self, bundle_id: str, blocks: Sequence[Mapping[str, Any]]) -> int:
        """Replace all FTS5 text rows for ``bundle_id`` atomically."""
        rows_to_insert: list[tuple[str, int, str, str]] = []
        for idx, blk in enumerate(blocks):
            text = str(blk.get("text") or "").strip()
            if not text:
                continue
            page_0idx = int(blk.get("page_0idx", blk.get("page", 0)))
            block_id = str(blk.get("block_id") or f"p{page_0idx}_b{idx}")
            rows_to_insert.append((bundle_id, page_0idx, block_id, text))

        with self._lock, self._conn:
            self._conn.execute("DELETE FROM text_fts WHERE bundle_id = ?", (bundle_id,))
            if rows_to_insert:
                self._conn.executemany(
                    "INSERT INTO text_fts (bundle_id, page_0idx, block_id, text) "
                    "VALUES (?, ?, ?, ?)",
                    rows_to_insert,
                )
        return len(rows_to_insert)

    def has_indexed_text(self, bundle_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM text_fts WHERE bundle_id = ? LIMIT 1", (bundle_id,)
            ).fetchone()
        return row is not None

    def search_fts(
        self,
        bundle_id: str,
        query: str,
        *,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Run safe FTS5 search on ``bundle_id`` with deterministic literal fallback."""
        cleaned = query.strip()
        if not cleaned:
            return []
        capped = max(1, min(int(limit), 200))
        fts_expr = escape_fts5_query(cleaned)

        rows: list[sqlite3.Row] = []
        if fts_expr:
            with self._lock:
                try:
                    rows = self._conn.execute(
                        """
                        SELECT bundle_id, page_0idx, block_id, text, bm25(text_fts) AS rank_score
                        FROM text_fts
                        WHERE bundle_id = ? AND text_fts MATCH ?
                        ORDER BY rank_score ASC, CAST(page_0idx AS INTEGER) ASC, block_id ASC
                        LIMIT ?
                        """,
                        (bundle_id, fts_expr, capped),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

        if rows:
            needle_re = re.compile(re.escape(cleaned), re.IGNORECASE)
            hits: list[dict[str, Any]] = []
            for row in rows:
                text = str(row["text"])
                page_0 = int(row["page_0idx"])
                match = needle_re.search(text)
                if match is not None:
                    snippet = _make_snippet(text, match.start(), match.end())
                    matched_str = match.group(0)
                else:
                    first_tok = _FTS_TOKEN_RE.search(cleaned)
                    tok_match = (
                        re.search(re.escape(first_tok.group(0)), text, re.IGNORECASE)
                        if first_tok
                        else None
                    )
                    if tok_match is not None:
                        snippet = _make_snippet(text, tok_match.start(), tok_match.end())
                        matched_str = tok_match.group(0)
                    else:
                        snippet = _make_snippet(text, 0, min(len(text), 80))
                        matched_str = cleaned
                hits.append(
                    {
                        "bundle_id": str(row["bundle_id"]),
                        "page_0idx": page_0,
                        "page_1based": page_0 + 1,
                        "block_id": str(row["block_id"]),
                        "match": matched_str,
                        "snippet": snippet,
                        "score": float(row["rank_score"]),
                        "mode": "fts5",
                        "parse_calls": 0,
                    }
                )
            return hits

        # Fallback for punctuation/symbol queries (e.g. "p<0.001", "1e-4") not tokenized by FTS5
        return self.search_regex(bundle_id, re.escape(cleaned), limit=capped, mode_label="literal")

    def search_regex(
        self,
        bundle_id: str,
        pattern: str,
        *,
        limit: int = 15,
        case_sensitive: bool = False,
        mode_label: str = "regex",
    ) -> list[dict[str, Any]]:
        """Deterministic regex scan over cached text blocks in ``text_fts``."""
        if not pattern:
            return []
        capped = max(1, min(int(limit), 200))
        flags = 0 if case_sensitive else re.IGNORECASE
        compiled = re.compile(pattern, flags)

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT bundle_id, page_0idx, block_id, text
                FROM text_fts
                WHERE bundle_id = ?
                ORDER BY CAST(page_0idx AS INTEGER) ASC, block_id ASC
                """,
                (bundle_id,),
            ).fetchall()

        hits: list[dict[str, Any]] = []
        for row in rows:
            text = str(row["text"])
            page_0 = int(row["page_0idx"])
            block_id = str(row["block_id"])
            for match in compiled.finditer(text):
                hits.append(
                    {
                        "bundle_id": str(row["bundle_id"]),
                        "page_0idx": page_0,
                        "page_1based": page_0 + 1,
                        "block_id": block_id,
                        "match": match.group(0),
                        "snippet": _make_snippet(text, match.start(), match.end()),
                        "char_start": match.start(),
                        "char_end": match.end(),
                        "mode": mode_label,
                        "parse_calls": 0,
                    }
                )
                if len(hits) >= capped:
                    return hits
        return hits

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------

    def create_job(
        self,
        *,
        job_id: str,
        kind: str,
        status: str = "queued",
        stage: str = "queued",
        ref_id: str | None = None,
        telemetry: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, kind, status, progress_pct, stage, ref_id,
                    telemetry_json, error_json, created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, NULL, ?, ?, NULL)
                """,
                (
                    job_id,
                    kind,
                    status,
                    stage,
                    ref_id,
                    json.dumps(dict(telemetry or {}), ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
        rec = self.get_job(job_id)
        assert rec is not None
        return rec

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress_pct: int | None = None,
        stage: str | None = None,
        ref_id: str | None = None,
        telemetry: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | str | None = None,
        finished: bool = False,
    ) -> None:
        now = time.time()
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [now]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if progress_pct is not None:
            sets.append("progress_pct = ?")
            vals.append(max(0, min(100, int(progress_pct))))
        if stage is not None:
            sets.append("stage = ?")
            vals.append(stage)
        if ref_id is not None:
            sets.append("ref_id = ?")
            vals.append(ref_id)
        if telemetry is not None:
            sets.append("telemetry_json = ?")
            vals.append(json.dumps(dict(telemetry), ensure_ascii=False, sort_keys=True))
        if error is not None:
            err_obj = {"message": error} if isinstance(error, str) else dict(error)
            sets.append("error_json = ?")
            vals.append(json.dumps(err_obj, ensure_ascii=False, sort_keys=True))
        if finished:
            sets.append("finished_at = ?")
            vals.append(now)
        vals.append(job_id)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE job_id = ?", vals)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row is not None else None

    def list_jobs(
        self,
        *,
        limit: int = 50,
        status: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(capped)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    # ------------------------------------------------------------------
    # Runs (Execution telemetry & Failure Signature history)
    # ------------------------------------------------------------------

    def record_run(
        self,
        *,
        run_id: str,
        bundle_id: str,
        command: Any,
        exit_code: int | None = None,
        error_class: str | None = None,
        error_signature: str | None = None,
        telemetry: Mapping[str, Any] | None = None,
        log_handle: str | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        cmd_json = json.dumps(command, ensure_ascii=False, sort_keys=True)
        tel_json = json.dumps(dict(telemetry or {}), ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO runs (
                    run_id, bundle_id, command_json, exit_code, error_class,
                    error_signature, telemetry_json, log_handle, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    bundle_id,
                    cmd_json,
                    exit_code,
                    error_class,
                    error_signature,
                    tel_json,
                    log_handle,
                    ts,
                ),
            )
        rec = self.get_run(run_id)
        assert rec is not None
        return rec

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row is not None else None

    def list_runs(
        self,
        *,
        bundle_id: str | None = None,
        error_signature: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if bundle_id is not None:
            clauses.append("bundle_id = ?")
            params.append(bundle_id)
        if error_signature is not None:
            clauses.append("error_signature = ?")
            params.append(error_signature)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(capped)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM runs {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def count_signature_repeats(self, bundle_id: str, error_signature: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM runs WHERE bundle_id = ? AND error_signature = ?",
                (bundle_id, error_signature),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Ledger Checks
    # ------------------------------------------------------------------

    def record_ledger_check(
        self,
        *,
        check_id: str,
        bundle_id: str,
        verifier: str,
        status: str,
        claim_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        payload_text = json.dumps(dict(payload or {}), ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO ledger_checks (
                    check_id, bundle_id, claim_id, verifier, status, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (check_id, bundle_id, claim_id, verifier, status, payload_text, ts),
            )
        rec = self.get_ledger_check(check_id)
        assert rec is not None
        return rec

    def get_ledger_check(self, check_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ledger_checks WHERE check_id = ?", (check_id,)
            ).fetchone()
        return self._row_to_ledger_check(row) if row is not None else None

    def list_ledger_checks(
        self,
        bundle_id: str,
        *,
        verifier: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 1000))
        if verifier is not None:
            query = (
                "SELECT * FROM ledger_checks WHERE bundle_id = ? AND verifier = ? "
                "ORDER BY created_at ASC LIMIT ?"
            )
            params: tuple[Any, ...] = (bundle_id, verifier, capped)
        else:
            query = (
                "SELECT * FROM ledger_checks WHERE bundle_id = ? ORDER BY created_at ASC LIMIT ?"
            )
            params = (bundle_id, capped)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_ledger_check(r) for r in rows]

    # ------------------------------------------------------------------
    # Deterministic Idempotent Op Cache
    # ------------------------------------------------------------------

    @staticmethod
    def compute_cache_key(tool_name: str, canonical_inputs: Any) -> str:
        raw = json.dumps(
            {"tool": tool_name, "inputs": canonical_inputs},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def cache_get(self, cache_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM op_cache WHERE cache_key = ?", (cache_key,)
            ).fetchone()
        if row is None:
            return None
        return {
            "cache_key": str(row["cache_key"]),
            "tool_name": str(row["tool_name"]),
            "result": _json_loads_safe(row["result_json"], {}),
            "created_at": float(row["created_at"]),
        }

    def cache_set(self, cache_key: str, tool_name: str, result: Any) -> None:
        now = time.time()
        encoded = json.dumps(result, ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO op_cache (cache_key, tool_name, result_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, tool_name, encoded, now),
            )

    def cache_delete(self, cache_key: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM op_cache WHERE cache_key = ?", (cache_key,))
            return bool(cur.rowcount)

    # ------------------------------------------------------------------
    # Phase 2: Time-Travel Environment Builds
    # ------------------------------------------------------------------

    def save_env_build(
        self,
        env_digest: str,
        bundle_id: str | None = None,
        backend: str = "",
        status: str = "planned",
        anchor_date: str | None = None,
        spec: Mapping[str, Any] | None = None,
        uris: Mapping[str, Any] | Sequence[Any] | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        spec_obj: Any = dict(spec) if isinstance(spec, Mapping) else ({} if spec is None else spec)
        if isinstance(uris, Mapping):
            uris_obj: Any = dict(uris)
        elif isinstance(uris, Sequence) and not isinstance(uris, (str, bytes)):
            uris_obj = list(uris)
        else:
            uris_obj = {} if uris is None else uris
        spec_text = json.dumps(spec_obj, ensure_ascii=False, sort_keys=True)
        uris_text = json.dumps(uris_obj, ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO env_builds (
                    env_digest, bundle_id, backend, status, anchor_date,
                    spec_json, uris_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(env_digest) DO UPDATE SET
                    bundle_id = excluded.bundle_id,
                    backend = excluded.backend,
                    status = excluded.status,
                    anchor_date = excluded.anchor_date,
                    spec_json = excluded.spec_json,
                    uris_json = excluded.uris_json
                """,
                (
                    env_digest,
                    bundle_id,
                    backend,
                    status,
                    anchor_date,
                    spec_text,
                    uris_text,
                    ts,
                ),
            )
        rec = self.get_env_build(env_digest)
        assert rec is not None
        return rec

    def get_env_build(self, env_digest: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM env_builds WHERE env_digest = ?", (env_digest,)
            ).fetchone()
        return self._row_to_env_build(row) if row is not None else None

    def list_env_builds(
        self,
        bundle_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        with self._lock:
            if bundle_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM env_builds
                    WHERE bundle_id = ?
                    ORDER BY created_at DESC, env_digest ASC
                    LIMIT ?
                    """,
                    (bundle_id, capped),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM env_builds
                    ORDER BY created_at DESC, env_digest ASC
                    LIMIT ?
                    """,
                    (capped,),
                ).fetchall()
        return [self._row_to_env_build(r) for r in rows]

    # ------------------------------------------------------------------
    # Phase 2: Polite-Pool Registry Metadata Cache (ETag + TTL)
    # ------------------------------------------------------------------

    def put_registry_cache(
        self,
        provider: str,
        identifier: str,
        payload: Any,
        etag: str | None = None,
        ttl_s: float = 86400.0,
        fetched_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(fetched_at if fetched_at is not None else time.time())
        ttl = float(ttl_s)
        payload_text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO registry_cache (
                    provider, identifier, etag, payload_json, fetched_at, ttl_s
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (provider, identifier, etag, payload_text, ts, ttl),
            )
            row = self._conn.execute(
                "SELECT * FROM registry_cache WHERE provider = ? AND identifier = ?",
                (provider, identifier),
            ).fetchone()
        assert row is not None
        return self._row_to_registry_cache(row)

    def get_registry_cache(
        self,
        provider: str,
        identifier: str,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM registry_cache WHERE provider = ? AND identifier = ?",
                (provider, identifier),
            ).fetchone()
        if row is None:
            return None
        rec = self._row_to_registry_cache(row)
        now = float(now_ts if now_ts is not None else time.time())
        if rec["ttl_s"] <= 0 or (now - rec["fetched_at"]) >= rec["ttl_s"]:
            return None
        return rec

    # ------------------------------------------------------------------
    # Phase 3: Provenance Graph Nodes & Edges (P3-01)
    # ------------------------------------------------------------------

    def upsert_provenance_node(
        self,
        node_id: str,
        bundle_id: str,
        node_kind: str,
        label: str = "",
        payload: Mapping[str, Any] | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        payload_text = json.dumps(dict(payload or {}), ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO provenance_nodes (
                    node_id, bundle_id, node_kind, label, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    bundle_id = excluded.bundle_id,
                    node_kind = excluded.node_kind,
                    label = excluded.label,
                    payload_json = excluded.payload_json
                """,
                (node_id, bundle_id, node_kind, label, payload_text, ts),
            )
            row = self._conn.execute(
                "SELECT * FROM provenance_nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to persist provenance node {node_id!r}")
        return self._row_to_provenance_node(row)

    def get_provenance_node(self, node_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM provenance_nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
        return self._row_to_provenance_node(row) if row is not None else None

    def upsert_provenance_edge(
        self,
        edge_id: str,
        bundle_id: str,
        src_id: str,
        dst_id: str,
        relation: str,
        metadata: Mapping[str, Any] | None = None,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        ts = float(created_at if created_at is not None else time.time())
        meta_text = json.dumps(dict(metadata or {}), ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO provenance_edges (
                    edge_id, bundle_id, src_id, dst_id, relation, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    bundle_id = excluded.bundle_id,
                    src_id = excluded.src_id,
                    dst_id = excluded.dst_id,
                    relation = excluded.relation,
                    metadata_json = excluded.metadata_json
                """,
                (edge_id, bundle_id, src_id, dst_id, relation, meta_text, ts),
            )
            row = self._conn.execute(
                "SELECT * FROM provenance_edges WHERE edge_id = ?", (edge_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to persist provenance edge {edge_id!r}")
        return self._row_to_provenance_edge(row)

    def get_provenance_edge(self, edge_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM provenance_edges WHERE edge_id = ?", (edge_id,)
            ).fetchone()
        return self._row_to_provenance_edge(row) if row is not None else None

    def upsert_provenance_batch(
        self,
        nodes: Sequence[Mapping[str, Any]],
        edges: Sequence[Mapping[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Atomically upsert a batch of provenance nodes and edges in one transaction."""
        now = time.time()
        saved_nodes: list[dict[str, Any]] = []
        saved_edges: list[dict[str, Any]] = []
        with self._lock, self._conn:
            for spec in nodes:
                node_id = str(spec["node_id"])
                bundle_id = str(spec["bundle_id"])
                node_kind = str(spec["node_kind"])
                label = str(spec.get("label", ""))
                payload_text = json.dumps(
                    dict(spec.get("payload") or {}), ensure_ascii=False, sort_keys=True
                )
                ts = float(spec["created_at"]) if spec.get("created_at") is not None else now
                self._conn.execute(
                    """
                    INSERT INTO provenance_nodes (
                        node_id, bundle_id, node_kind, label, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        bundle_id = excluded.bundle_id,
                        node_kind = excluded.node_kind,
                        label = excluded.label,
                        payload_json = excluded.payload_json
                    """,
                    (node_id, bundle_id, node_kind, label, payload_text, ts),
                )
                row = self._conn.execute(
                    "SELECT * FROM provenance_nodes WHERE node_id = ?", (node_id,)
                ).fetchone()
                if row is not None:
                    saved_nodes.append(self._row_to_provenance_node(row))

            for spec in edges:
                edge_id = str(spec["edge_id"])
                bundle_id = str(spec["bundle_id"])
                src_id = str(spec["src_id"])
                dst_id = str(spec["dst_id"])
                relation = str(spec["relation"])
                meta_text = json.dumps(
                    dict(spec.get("metadata") or {}), ensure_ascii=False, sort_keys=True
                )
                ts = float(spec["created_at"]) if spec.get("created_at") is not None else now
                self._conn.execute(
                    """
                    INSERT INTO provenance_edges (
                        edge_id, bundle_id, src_id, dst_id, relation, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                        bundle_id = excluded.bundle_id,
                        src_id = excluded.src_id,
                        dst_id = excluded.dst_id,
                        relation = excluded.relation,
                        metadata_json = excluded.metadata_json
                    """,
                    (edge_id, bundle_id, src_id, dst_id, relation, meta_text, ts),
                )
                row = self._conn.execute(
                    "SELECT * FROM provenance_edges WHERE edge_id = ?", (edge_id,)
                ).fetchone()
                if row is not None:
                    saved_edges.append(self._row_to_provenance_edge(row))
        return saved_nodes, saved_edges

    def list_provenance_nodes(
        self,
        bundle_id: str,
        node_kind: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if node_kind is not None:
                if limit is not None:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM provenance_nodes
                        WHERE bundle_id = ? AND node_kind = ?
                        ORDER BY node_kind ASC, node_id ASC
                        LIMIT ?
                        """,
                        (bundle_id, node_kind, max(1, int(limit))),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM provenance_nodes
                        WHERE bundle_id = ? AND node_kind = ?
                        ORDER BY node_kind ASC, node_id ASC
                        """,
                        (bundle_id, node_kind),
                    ).fetchall()
            elif limit is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM provenance_nodes
                    WHERE bundle_id = ?
                    ORDER BY node_kind ASC, node_id ASC
                    LIMIT ?
                    """,
                    (bundle_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM provenance_nodes
                    WHERE bundle_id = ?
                    ORDER BY node_kind ASC, node_id ASC
                    """,
                    (bundle_id,),
                ).fetchall()
        return [self._row_to_provenance_node(r) for r in rows]

    def list_provenance_edges(
        self,
        bundle_id: str,
        src_id: str | None = None,
        dst_id: str | None = None,
        relation: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["bundle_id = ?"]
        params: list[Any] = [bundle_id]
        if src_id is not None:
            clauses.append("src_id = ?")
            params.append(src_id)
        if dst_id is not None:
            clauses.append("dst_id = ?")
            params.append(dst_id)
        if relation is not None:
            clauses.append("relation = ?")
            params.append(relation)
        where = " AND ".join(clauses)
        order = "ORDER BY src_id ASC, relation ASC, dst_id ASC, edge_id ASC"
        if limit is not None:
            params.append(max(1, int(limit)))
            query = f"SELECT * FROM provenance_edges WHERE {where} {order} LIMIT ?"
        else:
            query = f"SELECT * FROM provenance_edges WHERE {where} {order}"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_provenance_edge(r) for r in rows]

    # ------------------------------------------------------------------
    # Row deserializers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_bundle(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "bundle_id": str(row["bundle_id"]),
            "doc_hash": str(row["doc_hash"]),
            "title": str(row["title"]),
            "pub_date": row["pub_date"],
            "ir_schema_version": str(row["ir_schema_version"]),
            "manifest": _json_loads_safe(row["manifest_json"], {}),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": str(row["job_id"]),
            "kind": str(row["kind"]),
            "status": str(row["status"]),
            "progress_pct": int(row["progress_pct"]),
            "stage": str(row["stage"]),
            "ref_id": row["ref_id"],
            "telemetry": _json_loads_safe(row["telemetry_json"], {}),
            "error": _json_loads_safe(row["error_json"], None),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "finished_at": float(row["finished_at"]) if row["finished_at"] is not None else None,
        }

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "bundle_id": str(row["bundle_id"]),
            "command": _json_loads_safe(row["command_json"], {}),
            "exit_code": int(row["exit_code"]) if row["exit_code"] is not None else None,
            "error_class": row["error_class"],
            "error_signature": row["error_signature"],
            "telemetry": _json_loads_safe(row["telemetry_json"], {}),
            "log_handle": row["log_handle"],
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_ledger_check(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "check_id": str(row["check_id"]),
            "bundle_id": str(row["bundle_id"]),
            "claim_id": row["claim_id"],
            "verifier": str(row["verifier"]),
            "status": str(row["status"]),
            "payload": _json_loads_safe(row["payload_json"], {}),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_env_build(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "env_digest": str(row["env_digest"]),
            "bundle_id": row["bundle_id"],
            "backend": str(row["backend"]),
            "status": str(row["status"]),
            "anchor_date": row["anchor_date"],
            "spec": _json_loads_safe(row["spec_json"], {}),
            "uris": _json_loads_safe(row["uris_json"], {}),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_registry_cache(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "provider": str(row["provider"]),
            "identifier": str(row["identifier"]),
            "etag": row["etag"],
            "payload": _json_loads_safe(row["payload_json"], {}),
            "fetched_at": float(row["fetched_at"]),
            "ttl_s": float(row["ttl_s"]),
        }

    @staticmethod
    def _row_to_provenance_node(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "node_id": str(row["node_id"]),
            "bundle_id": str(row["bundle_id"]),
            "node_kind": str(row["node_kind"]),
            "label": str(row["label"]),
            "payload": _json_loads_safe(row["payload_json"], {}),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_provenance_edge(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "edge_id": str(row["edge_id"]),
            "bundle_id": str(row["bundle_id"]),
            "src_id": str(row["src_id"]),
            "dst_id": str(row["dst_id"]),
            "relation": str(row["relation"]),
            "metadata": _json_loads_safe(row["metadata_json"], {}),
            "created_at": float(row["created_at"]),
        }


__all__ = ["StateDB", "escape_fts5_query"]
