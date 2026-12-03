"""SQLite connection + schema bootstrap for the desktop agent."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def default_data_dir() -> Path:
    """Writable per-user data dir — never next to the executable."""
    import os
    import sys

    override = os.environ.get("NETSYNC_DATA_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "NetSyncAI"
    if os.name != "nt":
        return Path.home() / ".local" / "share" / "netsyncai"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "NetSyncAI"


def db_path(data_dir: Path) -> Path:
    return data_dir / "netsync.db"


def connect(data_dir: Path) -> sqlite3.Connection:
    """Open (creating if needed) the agent database and apply the schema.

    WAL + a generous busy timeout: the indexer runs on its own connection
    in a thread, so concurrent list/add/remove ops must not hit
    "database is locked" while a scan is in flight."""
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path(data_dir), timeout=30, detect_types=0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    _apply_schema(conn)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotent column additions for DBs created by earlier versions."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(indexed_folders)")}
    if "access" not in cols:
        conn.execute(
            "ALTER TABLE indexed_folders ADD COLUMN access TEXT NOT NULL DEFAULT 'read'"
        )
        conn.commit()
    if "last_indexed_at" not in cols:
        conn.execute("ALTER TABLE indexed_folders ADD COLUMN last_indexed_at TEXT")
        conn.commit()
    # sync_state added in Phase 4 — CREATE IF NOT EXISTS covers it via
    # _apply_schema, nothing else needed
    _rebuild_fts_if_stale(conn)


def _rebuild_fts_if_stale(conn: sqlite3.Connection) -> None:
    """Backfill files_fts for rows indexed before the FTS table existed.

    External-content FTS tables only track writes made after their triggers
    exist, so databases created by an older agent have `files` rows that can
    never be searched. counts must stay 1:1 (insert/update/delete triggers
    keep them in sync) — any drift means a rebuild is needed."""
    try:
        # docsize is the FTS-internal table with one row per indexed doc —
        # count(*) on files_fts itself would just read the content table.
        fts_count = conn.execute("SELECT count(*) FROM files_fts_docsize").fetchone()[0]
        file_count = conn.execute("SELECT count(*) FROM files").fetchone()[0]
        if fts_count != file_count:
            conn.execute("INSERT INTO files_fts(files_fts) VALUES('rebuild')")
            conn.commit()
    except sqlite3.OperationalError:
        pass  # FTS missing entirely — schema apply runs before this, be safe


def _apply_schema(conn: sqlite3.Connection) -> None:
    sql = SCHEMA_PATH.read_text("utf-8")
    conn.executescript(sql)


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM agent_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO agent_settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
