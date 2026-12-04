"""SQLite connection management, transaction helpers, and crash recovery."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from job_radar.config import get_db_path
from job_radar.database.migrations import apply_migrations


def open_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL mode, foreign keys, and busy timeout."""
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Execute a block inside an explicit IMMEDIATE SQLite transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def init_db(db_path: Path | None = None) -> Path:
    """Initialize SQLite database, run pending migrations, and recover interrupted scans."""
    path = db_path or get_db_path()
    conn = open_connection(path)
    try:
        apply_migrations(conn)
        recover_interrupted_scans(conn)
    finally:
        conn.close()
    return path


def recover_interrupted_scans(conn: sqlite3.Connection) -> int:
    """Mark any scan_runs still in 'running' state from an interrupted process as 'interrupted'."""
    now = dt.datetime.now(dt.UTC).isoformat()
    with transaction(conn):
        cur = conn.execute(
            """
            UPDATE scan_runs
            SET status = 'interrupted',
                finished_at = COALESCE(finished_at, ?),
                error_summary = COALESCE(error_summary, 'Recovered after interrupted run')
            WHERE status = 'running'
            """,
            (now,),
        )
        return cur.rowcount
