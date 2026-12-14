from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .contracts import AgentTimelineItem, AgentToolCallTrace, AgentTurnRecord, JobStatus, JobSummary, Verdict


class JobStore:
    """Thread-safe SQLite store persisting job lifecycle across server restarts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._recover_interrupted_jobs()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    doc_hash TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    companion_paths_json TEXT NOT NULL,
                    folder_path TEXT,
                    initial_note TEXT,
                    tier TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verdict TEXT,
                    score REAL,
                    finding_count INTEGER NOT NULL DEFAULT 0,
                    issue_count INTEGER NOT NULL DEFAULT 0,
                    progress_pct INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    error TEXT,
                    result_path TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                )
                """
            )
            job_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "folder_path" not in job_cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN folder_path TEXT")
            if "initial_note" not in job_cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN initial_note TEXT")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_turns (
                    turn_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    issue_id TEXT,
                    mode TEXT NOT NULL,
                    thinking_text TEXT NOT NULL DEFAULT '',
                    tool_calls_json TEXT NOT NULL DEFAULT '[]',
                    timeline_json TEXT NOT NULL DEFAULT '[]',
                    answer TEXT NOT NULL DEFAULT '',
                    referenced_finding_ids_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'done',
                    created_at REAL NOT NULL,
                    finished_at REAL
                )
                """
            )
            turn_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(agent_turns)").fetchall()
            }
            if "timeline_json" not in turn_cols:
                self._conn.execute(
                    "ALTER TABLE agent_turns ADD COLUMN timeline_json TEXT NOT NULL DEFAULT '[]'"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_turns_job ON agent_turns(job_id, created_at)"
            )

    def _recover_interrupted_jobs(self) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    stage = 'interrupted',
                    error = 'interrupted: server restarted',
                    updated_at = ?,
                    finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (now, now),
            )

    def create(
        self,
        *,
        job_id: str,
        doc_hash: str,
        pdf_path: str,
        companion_paths: list[str],
        tier: str,
        result_path: Path,
        folder_path: str | None = None,
        initial_note: str | None = None,
    ) -> JobSummary:
        now = time.time()
        clean_folder = (folder_path or "").strip() or None
        clean_note = (initial_note or "").strip() or None
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, doc_hash, pdf_path, companion_paths_json, folder_path, initial_note,
                    tier, status, progress_pct, stage, result_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 0, 'queued', ?, ?, ?)
                """,
                (
                    job_id,
                    doc_hash,
                    pdf_path,
                    json.dumps(companion_paths, ensure_ascii=False),
                    clean_folder,
                    clean_note,
                    tier,
                    str(result_path),
                    now,
                    now,
                ),
            )
        row = self.get(job_id)
        assert row is not None
        return row

    def update(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        verdict: Verdict | None = None,
        score: float | None = None,
        finding_count: int | None = None,
        issue_count: int | None = None,
        progress_pct: int | None = None,
        stage: str | None = None,
        error: str | None = None,
        finished: bool = False,
    ) -> None:
        now = time.time()
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [now]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if verdict is not None:
            sets.append("verdict = ?")
            vals.append(verdict)
        if score is not None:
            sets.append("score = ?")
            vals.append(score)
        if finding_count is not None:
            sets.append("finding_count = ?")
            vals.append(finding_count)
        if issue_count is not None:
            sets.append("issue_count = ?")
            vals.append(issue_count)
        if progress_pct is not None:
            sets.append("progress_pct = ?")
            vals.append(progress_pct)
        if stage is not None:
            sets.append("stage = ?")
            vals.append(stage)
        if error is not None:
            sets.append("error = ?")
            vals.append(error)
        if finished:
            sets.append("finished_at = ?")
            vals.append(now)
        vals.append(job_id)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE job_id = ?", vals)

    def get(self, job_id: str) -> JobSummary | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_summary(row) if row else None

    def get_result_path(self, job_id: str) -> Path | None:
        with self._lock:
            row = self._conn.execute("SELECT result_path FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        raw = str(row["result_path"] or "").strip()
        if not raw or raw in (".", ".."):
            return None
        return Path(raw)

    def list_recent(self, limit: int = 50) -> list[JobSummary]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),)
            ).fetchall()
        return [self._row_to_summary(r) for r in rows]

    def save_turn(self, turn: AgentTurnRecord) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO agent_turns (
                    turn_id, job_id, question, issue_id, mode, thinking_text,
                    tool_calls_json, timeline_json, answer, referenced_finding_ids_json,
                    status, created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn.turn_id,
                    turn.job_id,
                    turn.question,
                    turn.issue_id,
                    turn.mode,
                    turn.thinking_text,
                    json.dumps([tc.model_dump() for tc in turn.tool_calls], ensure_ascii=False),
                    json.dumps([item.model_dump() for item in turn.timeline], ensure_ascii=False),
                    turn.answer,
                    json.dumps(turn.referenced_finding_ids, ensure_ascii=False),
                    turn.status,
                    turn.created_at,
                    turn.finished_at,
                ),
            )

    def list_turns(self, job_id: str, limit: int = 100) -> list[AgentTurnRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM agent_turns WHERE job_id = ? ORDER BY created_at ASC LIMIT ?",
                (job_id, max(1, min(limit, 500))),
            ).fetchall()
        out: list[AgentTurnRecord] = []
        for r in rows:
            raw_calls = json.loads(r["tool_calls_json"] or "[]")
            raw_refs = json.loads(r["referenced_finding_ids_json"] or "[]")
            tool_calls = [AgentToolCallTrace.model_validate(c) for c in raw_calls]
            thinking_text = r["thinking_text"] or ""
            raw_timeline = json.loads(r["timeline_json"] or "[]")
            if raw_timeline:
                timeline = [AgentTimelineItem.model_validate(item) for item in raw_timeline]
            else:
                timeline = []
                seq = 0
                if r["mode"] == "llm_assisted" and thinking_text.strip():
                    timeline.append(
                        AgentTimelineItem(
                            kind="reasoning",
                            seq=seq,
                            round_index=0,
                            text=thinking_text,
                        )
                    )
                    seq += 1
                for tc in tool_calls:
                    timeline.append(
                        AgentTimelineItem(
                            kind="tool_call",
                            seq=seq,
                            round_index=0,
                            tool=tc.tool,
                            arguments=tc.arguments,
                            duration_ms=tc.duration_ms,
                            summary=tc.summary,
                        )
                    )
                    seq += 1
            out.append(
                AgentTurnRecord(
                    turn_id=r["turn_id"],
                    job_id=r["job_id"],
                    question=r["question"],
                    issue_id=r["issue_id"],
                    mode=r["mode"],
                    thinking_text=thinking_text,
                    tool_calls=tool_calls,
                    timeline=timeline,
                    answer=r["answer"] or "",
                    referenced_finding_ids=[str(x) for x in raw_refs],
                    status=r["status"],
                    created_at=r["created_at"],
                    finished_at=r["finished_at"],
                )
            )
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_summary(row: sqlite3.Row) -> JobSummary:
        raw_companions = json.loads(row["companion_paths_json"] or "[]")
        companion_count = len(raw_companions) if isinstance(raw_companions, list) else 0
        return JobSummary(
            job_id=row["job_id"],
            doc_hash=row["doc_hash"],
            pdf_path=row["pdf_path"],
            folder_path=row["folder_path"],
            initial_note=row["initial_note"],
            companion_count=companion_count,
            tier=row["tier"],
            status=row["status"],
            verdict=row["verdict"],
            score=row["score"],
            finding_count=row["finding_count"],
            issue_count=row["issue_count"],
            progress_pct=row["progress_pct"],
            stage=row["stage"],
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            finished_at=row["finished_at"],
        )
