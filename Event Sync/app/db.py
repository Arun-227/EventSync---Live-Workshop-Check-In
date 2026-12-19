"""Database connection, migration, and transaction helpers for EventSync."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import current_app, g

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
MIGRATION_VERSION = "001_initial_eventsync_v2"


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    """Return canonical ISO-8601 UTC timestamp string."""
    target = dt or utc_now()
    return target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str) -> datetime:
    """Parse ISO-8601 UTC timestamp string into aware datetime."""
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def create_connection(db_path: str) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL mode and foreign keys."""
    if db_path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(
        db_path,
        timeout=10.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if db_path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def get_db() -> sqlite3.Connection:
    """Return per-request SQLite connection stored on Flask `g`."""
    if "db" not in g:
        g.db = create_connection(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    """Close per-request database connection at teardown."""
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(db_path: str) -> None:
    """Apply idempotent schema and record migration version."""
    conn = create_connection(db_path)
    try:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(schema_sql)
        existing = conn.execute(
            "SELECT version FROM schema_migrations WHERE version = ?",
            (MIGRATION_VERSION,),
        ).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (MIGRATION_VERSION, utc_iso()),
            )
    finally:
        conn.close()


def next_prefixed_id(conn: sqlite3.Connection, table: str, prefix: str, pad: int = 4) -> str:
    """Generate predictable monotonic IDs such as PCD-0001 or CHK-0001."""
    rows = conn.execute(
        f"SELECT id FROM {table} WHERE id LIKE ?",
        (f"{prefix}-%",),
    ).fetchall()
    max_num = 0
    for row in rows:
        tail = row["id"].split("-")[-1]
        if tail.isdigit():
            max_num = max(max_num, int(tail))
    return f"{prefix}-{max_num + 1:0{pad}d}"


def write_audit(
    conn: sqlite3.Connection,
    *,
    actor_id: str | None,
    actor_name: str,
    actor_role: str,
    action: str,
    entity_type: str,
    entity_id: str,
    old_state: Any,
    new_state: Any,
    result: str,
    detail: str,
    created_at: str | None = None,
) -> None:
    """Insert an immutable audit entry inside the caller's connection/transaction."""
    conn.execute(
        """
        INSERT INTO audit_entries (
            actor_id, actor_name, actor_role, action,
            entity_type, entity_id, old_state, new_state,
            result, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor_id,
            actor_name,
            actor_role,
            action,
            entity_type,
            entity_id,
            json.dumps(old_state, ensure_ascii=True, sort_keys=True),
            json.dumps(new_state, ensure_ascii=True, sort_keys=True),
            result,
            detail,
            created_at or utc_iso(),
        ),
    )
