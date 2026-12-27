"""SQLite storage for the mini Telegram job queue.

Only Python's standard library is used. The database file (jobs.db)
is created next to this file, regardless of the current working
directory the bot/worker are launched from.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "jobs.db")

STATUSES = ("pending", "processing", "done", "failed")


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string (seconds precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL + busy_timeout let bot.py (writer) and worker.py (reader/writer)
    # share the same file without spurious "database is locked" errors.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db() -> None:
    """Create the jobs table if it does not exist yet."""
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id    INTEGER NOT NULL,
                text       TEXT    NOT NULL,
                status     TEXT    NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'processing', 'done', 'failed')),
                result     TEXT,
                created_at TEXT    NOT NULL,
                updated_at TEXT    NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_status_id ON jobs (status, id)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS news (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                title      TEXT NOT NULL,
                body       TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )


def add_job(chat_id: int, text: str) -> int:
    """Insert a new pending job and return its id."""
    ts = now_iso()
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (chat_id, text, status, created_at, updated_at) "
            "VALUES (?, ?, 'pending', ?, ?)",
            (chat_id, text, ts, ts),
        )
        return int(cur.lastrowid)


def status_counts() -> dict[str, int]:
    """Return {status: count} for every status, including zero counts."""
    counts = {status: 0 for status in STATUSES}
    with get_connection() as conn:
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        ):
            if row["status"] in counts:
                counts[row["status"]] = int(row["n"])
    return counts


def claim_next_pending() -> dict | None:
    """Atomically take the oldest pending job and mark it 'processing'.

    Returns the job as a dict, or None when the queue is empty.
    BEGIN IMMEDIATE makes the select+update safe even if more than
    one worker is running.
    """
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, chat_id, text, created_at FROM jobs "
            "WHERE status = 'pending' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return None
        conn.execute(
            "UPDATE jobs SET status = 'processing', updated_at = ? WHERE id = ?",
            (now_iso(), row["id"]),
        )
        conn.execute("COMMIT")
        return dict(row)
    finally:
        conn.close()


def finish_job(job_id: int, status: str, result: str) -> None:
    """Mark a job 'done' or 'failed' and store its result text."""
    if status not in ("done", "failed"):
        raise ValueError(f"finish_job status must be 'done' or 'failed', got {status!r}")
    with get_connection() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, result = ?, updated_at = ? WHERE id = ?",
            (status, result, now_iso(), job_id),
        )


def recent_jobs(limit: int = 5) -> list[dict]:
    """Return the most recent jobs, newest first."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, text, status, created_at, updated_at FROM jobs "
            "ORDER BY id DESC LIMIT ?",
            (max(1, min(20, limit)),),
        ).fetchall()
    return [dict(row) for row in rows]


# --- Daily news digests -------------------------------------------------

def add_news(title: str, body: str) -> int:
    """Store one daily digest, return its id."""
    init_db()
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO news (title, body, created_at) VALUES (?, ?, ?)",
            (title.strip(), body.strip(), now_iso()),
        )
        return int(cur.lastrowid)


def count_news() -> int:
    init_db()
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM news").fetchone()[0])


def list_news(limit: int = 5, offset: int = 0) -> list[dict]:
    """Newest first, for /history pagination."""
    init_db()
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, title, created_at FROM news ORDER BY id DESC LIMIT ? OFFSET ?",
            (max(1, min(20, limit)), max(0, offset)),
        ).fetchall()
    return [dict(row) for row in rows]


def get_news(news_id: int) -> dict | None:
    init_db()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, title, body, created_at FROM news WHERE id = ?",
            (news_id,),
        ).fetchone()
    return dict(row) if row else None


def latest_news() -> dict | None:
    init_db()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, title, body, created_at FROM news ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None
