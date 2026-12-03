"""SQLite connection and schema for the data layer.

Owns the `document` and `episode` tables in `papercast.db`. The database lives
beside the retrieval index root (``data/papercast.db``), the same file the
retrieval service already uses for its ``document_index`` table, so all local
state is in one place.

Design (hybrid): one row per top-level entity, with the full nested Pydantic
object stored as JSON in a ``data`` column. A few top-level fields are pulled
out as real columns so they are queryable and inspectable without parsing JSON.
Fully normalized per-segment/per-claim tables are a Phase 2 concern.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import get_settings


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string, for created/updated columns."""
    return datetime.now(timezone.utc).isoformat()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS document (
    document_id  TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    uploaded_at  TEXT NOT NULL,
    num_pages    INTEGER,
    data         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episode (
    document_id  TEXT PRIMARY KEY REFERENCES document(document_id),
    approved     INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    data         TEXT NOT NULL
);
"""


def db_path() -> Path:
    """Absolute path to the SQLite file (``data/papercast.db``).

    Matches the location the retrieval index store uses, so the data layer and
    the retrieval metadata share one database file.
    """
    path = Path(get_settings().data_dir) / "papercast.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect() -> sqlite3.Connection:
    """Open a connection with row access by name and the schema ensured."""
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA)
    return conn


def init_db() -> None:
    """Create the data-layer tables if they do not exist."""
    with closing(connect()):
        pass
