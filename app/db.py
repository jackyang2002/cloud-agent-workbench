"""SQLite 持久化。单用户，短连接，重启后会话还在。"""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    workspace TEXT NOT NULL,
    agent_session_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_error TEXT,
    current_run_id TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, path)
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id, started_at);
"""

PUBLIC_FIELDS = (
    "id",
    "title",
    "status",
    "agent_session_id",
    "created_at",
    "updated_at",
    "last_error",
    "current_run_id",
)


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db_path():
    return config.data_dir() / "workbench.db"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    config.data_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    root = config.data_dir()
    (root / "workspaces").mkdir(parents=True, exist_ok=True)
    (root / "runs").mkdir(parents=True, exist_ok=True)
    (root / "claude-home").mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
    fail_interrupted()


def fail_interrupted() -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE sessions
               SET status = 'failed',
                   last_error = '服务重启，当次执行已中断',
                   current_run_id = NULL,
                   updated_at = ?
             WHERE status = 'running'
            """,
            (now(),),
        )
        conn.execute(
            """
            UPDATE runs
               SET status = 'failed',
                   error = '服务重启，当次执行已中断',
                   finished_at = ?
             WHERE status = 'running'
            """,
            (now(),),
        )


def public_session(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    return {key: data.get(key) for key in PUBLIC_FIELDS}


def create_session(title: str = "") -> dict:
    sid = str(uuid.uuid4())
    workspace = config.data_dir() / "workspaces" / sid
    workspace.mkdir(parents=True, exist_ok=True)
    ts = now()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO sessions
                (id, title, status, workspace, created_at, updated_at)
            VALUES (?, ?, 'idle', ?, ?, ?)
            """,
            (sid, title.strip(), str(workspace), ts, ts),
        )
    return get_session(sid)


def get_session(session_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def list_sessions() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
    return [public_session(row) for row in rows]


def update_session(session_id: str, **fields) -> None:
    if not fields:
        return
    if "updated_at" not in fields:
        fields["updated_at"] = now()
    keys = list(fields)
    assignments = ", ".join(f"{key} = ?" for key in keys)
    values = [fields[key] for key in keys]
    values.append(session_id)
    with connect() as conn:
        conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", values)


def list_run_ids(session_id: str) -> list[str]:
    with connect() as conn:
        rows = conn.execute("SELECT id FROM runs WHERE session_id = ?", (session_id,)).fetchall()
    return [row["id"] for row in rows]


def delete_session(session_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM runs WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM uploads WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def add_message(session_id: str, role: str, content: str) -> dict:
    mid = str(uuid.uuid4())
    ts = now()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, session_id, role, content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (mid, session_id, role, content, ts),
        )
    return {"id": mid, "session_id": session_id, "role": role, "content": content, "created_at": ts}


def list_messages(session_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, session_id, role, content, created_at
              FROM messages
             WHERE session_id = ?
             ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_run(session_id: str) -> str:
    rid = str(uuid.uuid4())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO runs (id, session_id, status, started_at)
            VALUES (?, ?, 'running', ?)
            """,
            (rid, session_id, now()),
        )
    return rid


def get_run(run_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


def finish_run(run_id: str, status: str, error: str | None) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE runs
               SET status = ?, error = ?, finished_at = ?
             WHERE id = ?
            """,
            (status, error, now(), run_id),
        )


def add_upload(session_id: str, path: str) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO uploads (id, session_id, path, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), session_id, path, now()),
        )


def upload_paths(session_id: str) -> set[str]:
    with connect() as conn:
        rows = conn.execute("SELECT path FROM uploads WHERE session_id = ?", (session_id,)).fetchall()
    return {row["path"] for row in rows}


def remember_agent_session(session_id: str, agent_session_id: str) -> None:
    if not agent_session_id:
        return
    current = get_session(session_id)
    if not current or current.get("agent_session_id") == agent_session_id:
        return
    update_session(session_id, agent_session_id=agent_session_id)
