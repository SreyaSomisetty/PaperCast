"""Data layer: persistence for documents and episodes.

Phase 1 uses local SQLite (``data/papercast.db``) behind the same dict-like
interface the API and orchestrator already call. The schema is defined in
``db.py``. Each top-level entity is one row with its full Pydantic object stored
as JSON; a few fields are promoted to real columns for inspection and querying.

Both documents and episodes are persisted in SQLite, so uploads and generated
episodes survive a process restart.
"""
from __future__ import annotations

from contextlib import closing

from app.core.schemas import Document, Episode
from app.services import db


# --------------------------------------------------------------------------- #
# Documents (SQLite)
# --------------------------------------------------------------------------- #
def save_document(doc: Document) -> None:
    """Persist a document and its chunks. Re-saving the same id overwrites it."""
    with closing(db.connect()) as conn, conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO document (
                document_id, filename, uploaded_at, num_pages, data
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                doc.document_id,
                doc.filename,
                doc.uploaded_at.isoformat(),
                doc.num_pages,
                doc.model_dump_json(),
            ),
        )


def get_document(document_id: str) -> Document | None:
    """Load a document by id, reconstructing the full Pydantic object."""
    with closing(db.connect()) as conn:
        row = conn.execute(
            "SELECT data FROM document WHERE document_id = ?", (document_id,)
        ).fetchone()
    if row is None:
        return None
    return Document.model_validate_json(row["data"])


def list_documents() -> list[Document]:
    """Return all stored documents, newest upload first."""
    with closing(db.connect()) as conn:
        rows = conn.execute(
            "SELECT data FROM document ORDER BY uploaded_at DESC"
        ).fetchall()
    return [Document.model_validate_json(row["data"]) for row in rows]


# --------------------------------------------------------------------------- #
# Episodes (SQLite)
# --------------------------------------------------------------------------- #
def save_episode(episode: Episode) -> None:
    """Persist an episode (script, plan, segments, audio, verification).

    One episode per document; re-saving overwrites the previous one. The
    ``approved`` flag is promoted to a column so a run can be filtered without
    parsing the JSON payload.
    """
    with closing(db.connect()) as conn, conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO episode (
                document_id, approved, created_at, data
            ) VALUES (?, ?, ?, ?)
            """,
            (
                episode.document_id,
                1 if episode.script.approved else 0,
                db.utc_now_iso(),
                episode.model_dump_json(),
            ),
        )


def get_episode(document_id: str) -> Episode | None:
    """Load the episode for a document, reconstructing the full object."""
    with closing(db.connect()) as conn:
        row = conn.execute(
            "SELECT data FROM episode WHERE document_id = ?", (document_id,)
        ).fetchone()
    if row is None:
        return None
    return Episode.model_validate_json(row["data"])
