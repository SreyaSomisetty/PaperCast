"""Data-layer tests: document persistence and restart durability.

Each test points the SQLite file at a temporary path, so the store writes to a
throwaway database and leaves nothing behind.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.schemas import (
    AudioSegment,
    ClaimCheck,
    ClaimStatus,
    Document,
    DocumentChunk,
    EpisodePlan,
    Episode,
    ExplanationMode,
    ListenerProfile,
    PlanItem,
    Script,
    ScriptSegment,
    SourceLocation,
    VerificationReport,
)
from app.services import db, store


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Bind db.db_path() to a temporary file for the duration of a test."""
    path = tmp_path / "papercast.db"
    monkeypatch.setattr(db, "db_path", lambda: path)
    yield path


def _sample_document(doc_id: str = "doc-1") -> Document:
    return Document(
        document_id=doc_id,
        filename="paper.pdf",
        num_pages=3,
        chunks=[
            DocumentChunk(
                chunk_id=f"{doc_id}-c0",
                text="Self-attention relates every position to every other position.",
                location=SourceLocation(page=1, section="Introduction", paragraph=2),
            ),
            DocumentChunk(
                chunk_id=f"{doc_id}-c1",
                text="The model avoids recurrence entirely.",
                location=SourceLocation(page=2, section="Method", paragraph=1),
            ),
        ],
    )


def test_document_roundtrip(temp_db: Path) -> None:
    doc = _sample_document()
    store.save_document(doc)

    loaded = store.get_document("doc-1")
    assert loaded is not None
    assert loaded.model_dump() == doc.model_dump()
    assert len(loaded.chunks) == 2
    assert loaded.chunks[0].location.page == 1
    assert loaded.chunks[0].location.section == "Introduction"


def test_get_unknown_document_returns_none(temp_db: Path) -> None:
    assert store.get_document("missing") is None


def test_document_survives_reconnect(temp_db: Path) -> None:
    """Saving, then reading through a fresh connection, still returns the
    document (simulates a process restart against the same file)."""
    store.save_document(_sample_document("doc-restart"))

    # get_document opens a brand-new connection each call, so a successful read
    # here proves the data is on disk, not held in process memory.
    loaded = store.get_document("doc-restart")
    assert loaded is not None
    assert loaded.document_id == "doc-restart"
    assert loaded.chunks[1].location.section == "Method"


def test_resave_overwrites(temp_db: Path) -> None:
    doc = _sample_document("doc-x")
    store.save_document(doc)

    doc.num_pages = 99
    store.save_document(doc)

    loaded = store.get_document("doc-x")
    assert loaded is not None
    assert loaded.num_pages == 99


# --------------------------------------------------------------------------- #
# Episodes
# --------------------------------------------------------------------------- #
def _sample_episode(doc_id: str = "doc-1", approved: bool = True) -> Episode:
    plan = EpisodePlan(
        document_id=doc_id,
        profile=ListenerProfile.STUDENT,
        mode=ExplanationMode.QUICK_BRIEF,
        items=[PlanItem(topic="Attention", objective="Explain it", target_seconds=45)],
    )
    script = Script(
        document_id=doc_id,
        plan=plan,
        segments=[
            ScriptSegment(
                segment_id="seg-0-0",
                speaker="host_a",
                text="Self-attention connects every position to every other.",
                evidence_ids=[f"{doc_id}-c0"],
            )
        ],
        approved=approved,
    )
    verification = VerificationReport(
        document_id=doc_id,
        checks=[
            ClaimCheck(
                segment_id="seg-0-0",
                claim="Self-attention connects every position to every other.",
                status=ClaimStatus.SUPPORTED,
                explanation="matches source",
                evidence_ids=[f"{doc_id}-c0"],
            )
        ],
    )
    return Episode(
        document_id=doc_id,
        script=script,
        audio_segments=[
            AudioSegment(segment_id="seg-0-0", audio_url="/a/seg-0-0.wav", duration_seconds=4.2)
        ],
        verification=verification,
    )


def test_episode_roundtrip(temp_db: Path) -> None:
    store.save_document(_sample_document("doc-1"))  # episode FK requires the document
    ep = _sample_episode()
    store.save_episode(ep)

    loaded = store.get_episode("doc-1")
    assert loaded is not None
    assert loaded.model_dump() == ep.model_dump()
    assert loaded.script.approved is True
    assert loaded.audio_segments[0].duration_seconds == 4.2
    assert loaded.verification.checks[0].status == ClaimStatus.SUPPORTED


def test_get_unknown_episode_returns_none(temp_db: Path) -> None:
    assert store.get_episode("missing") is None


def test_episode_survives_reconnect(temp_db: Path) -> None:
    """A fresh connection still returns the episode (simulates a restart)."""
    store.save_document(_sample_document("doc-ep-restart"))
    store.save_episode(_sample_episode("doc-ep-restart"))

    loaded = store.get_episode("doc-ep-restart")
    assert loaded is not None
    assert loaded.document_id == "doc-ep-restart"
    assert loaded.script.segments[0].evidence_ids == ["doc-ep-restart-c0"]


def test_episode_approved_column_tracks_script(temp_db: Path) -> None:
    """The promoted `approved` column reflects script.approved."""
    store.save_document(_sample_document("doc-approved"))
    store.save_document(_sample_document("doc-unapproved"))
    store.save_episode(_sample_episode("doc-approved", approved=True))
    store.save_episode(_sample_episode("doc-unapproved", approved=False))

    import sqlite3

    conn = sqlite3.connect(temp_db)
    conn.row_factory = sqlite3.Row
    rows = {
        r["document_id"]: r["approved"]
        for r in conn.execute("SELECT document_id, approved FROM episode")
    }
    conn.close()
    assert rows["doc-approved"] == 1
    assert rows["doc-unapproved"] == 0
