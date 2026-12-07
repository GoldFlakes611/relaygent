"""SQLite-backed job and event storage.

A single MCP server process owns the database. WAL mode lets other local
readers inspect it without blocking the manager.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import threading
import time
import uuid

from .config import Settings


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    prompt TEXT NOT NULL,
    model TEXT NOT NULL,
    workspace TEXT NOT NULL,
    session_id TEXT,
    status TEXT NOT NULL,
    exit_code INTEGER,
    error TEXT,
    output TEXT NOT NULL DEFAULT '',
    usage TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    timeout_seconds INTEGER NOT NULL,
    continued_from TEXT,
    permissions TEXT,
    permission_changes TEXT
);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at DESC);
CREATE TABLE IF NOT EXISTS events (
    job_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    data TEXT,
    PRIMARY KEY (job_id, seq)
);
"""

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Store:
    def __init__(self, settings: Settings):
        settings.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = settings.db_path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._migrate()
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def _migrate(self) -> None:
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
        if "permissions" not in columns:
            self.db.execute("ALTER TABLE jobs ADD COLUMN permissions TEXT")
        if "permission_changes" not in columns:
            self.db.execute("ALTER TABLE jobs ADD COLUMN permission_changes TEXT")

    @contextmanager
    def _tx(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            else:
                self.db.execute("COMMIT")

    def create(self, *, label: str, prompt: str, model: str, workspace: str,
               timeout_seconds: int, continued_from: str | None = None,
               session_id: str | None = None, job_id: str | None = None,
               permissions: dict | None = None,
               permission_changes: dict | None = None) -> str:
        job_id = job_id or new_id()
        with self._tx() as db:
            db.execute(
                "INSERT INTO jobs (id, label, prompt, model, workspace, session_id, status,"
                " created_at, timeout_seconds, continued_from, permissions, permission_changes)"
                " VALUES (?,?,?,?,?,?,'queued',?,?,?,?,?)",
                (job_id, label, prompt, model, workspace, session_id,
                 time.time(), timeout_seconds, continued_from,
                 json.dumps(permissions) if permissions is not None else None,
                 json.dumps(permission_changes) if permission_changes is not None else None),
            )
        return job_id

    def started(self, job_id: str) -> None:
        with self._tx() as db:
            db.execute(
                "UPDATE jobs SET status='running', started_at=? WHERE id=? AND status='queued'",
                (time.time(), job_id),
            )

    def session(self, job_id: str, session_id: str) -> None:
        with self._tx() as db:
            db.execute("UPDATE jobs SET session_id=? WHERE id=?", (session_id, job_id))

    def finish(self, job_id: str, status: str, *, exit_code: int | None = None,
               error: str | None = None, output: str | None = None,
               usage: dict | None = None) -> None:
        with self._tx() as db:
            db.execute(
                "UPDATE jobs SET status=?, exit_code=?, error=?, ended_at=?,"
                " output=COALESCE(?, output), usage=COALESCE(?, usage) WHERE id=?",
                (status, exit_code, error, time.time(),
                 output, json.dumps(usage) if usage else None, job_id),
            )

    def append_event(self, job_id: str, kind: str, text: str | None = None,
                     data: dict | None = None, max_events: int = 500) -> None:
        with self._tx() as db:
            row = db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events WHERE job_id=?", (job_id,)
            ).fetchone()
            seq = row[0] + 1
            db.execute(
                "INSERT INTO events (job_id, seq, kind, text, data) VALUES (?,?,?,?,?)",
                (job_id, seq, kind, text, json.dumps(data) if data else None),
            )
            if seq > max_events:
                db.execute("DELETE FROM events WHERE job_id=? AND seq<=?", (job_id, seq - max_events))

    def get(self, job_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list(self, *, status: str | None = None, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        with self.lock:
            if status:
                rows = self.db.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(row) for row in rows]

    def events(self, job_id: str, limit: int = 20) -> list[dict]:
        limit = max(0, min(int(limit), 200))
        with self.lock:
            rows = self.db.execute(
                "SELECT seq, kind, text, data FROM events WHERE job_id=? ORDER BY seq DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        result = []
        for row in reversed(rows):
            item = dict(row)
            if item["data"]:
                item["data"] = json.loads(item["data"])
            result.append(item)
        return result

    def session_busy(self, session_id: str) -> bool:
        with self.lock:
            row = self.db.execute(
                "SELECT 1 FROM jobs WHERE session_id=? AND status IN ('queued','running') LIMIT 1",
                (session_id,),
            ).fetchone()
        return row is not None

    def mark_orphans(self) -> int:
        """A fresh process cannot adopt children from a previous process."""
        with self._tx() as db:
            row = db.execute(
                "UPDATE jobs SET status='interrupted', ended_at=?,"
                " error='server exited while this job was running'"
                " WHERE status IN ('queued','running')", (time.time(),),
            )
            return row.rowcount

    def close(self) -> None:
        with self.lock:
            self.db.close()
