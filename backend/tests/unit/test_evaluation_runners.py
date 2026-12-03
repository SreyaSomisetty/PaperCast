"""Tests for the baseline and PaperCast evaluation runners.

Retrieval is patched to return the document's own chunks as evidence, so the
runners exercise the real planning/generation/verification stages offline and
deterministically (no embedding model, no network).
"""
from __future__ import annotations

import pytest

from app.core.schemas import (
    Document,
    DocumentChunk,
    EvidencePassage,
    ExplanationMode,
    ListenerProfile,
    SourceLocation,
)
from app.services import retrieval
from app.services.evaluation import runners


@pytest.fixture
def document() -> Document:
    chunks = [
        DocumentChunk(
            chunk_id=f"d1-c{i}",
            text=f"Sentence {i} about self attention and transformers in this study.",
            location=SourceLocation(
                page=1 + i // 3, section=f"Section {i // 3}", paragraph=i
            ),
        )
        for i in range(9)
    ]
    return Document(document_id="d1", filename="paper.pdf", num_pages=3, chunks=chunks)


@pytest.fixture(autouse=True)
def patched_retrieval(
    document: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return the document's own chunks as evidence, ranked trivially."""

    def fake_retrieve(doc: Document, query: str, **kwargs) -> list[EvidencePassage]:
        return [
            EvidencePassage(
                document_id=doc.document_id,
                chunk_id=ch.chunk_id,
                text=ch.text,
                location=ch.location,
                score=1.0,
            )
            for ch in doc.chunks[:3]
        ]

    monkeypatch.setattr(retrieval, "retrieve", fake_retrieve)


def test_baseline_runner(document: Document) -> None:
    rec = runners.run_baseline(document, mode=ExplanationMode.QUICK_BRIEF)
    assert rec.workflow == "baseline"
    assert rec.document_id == "d1"
    assert rec.segments > 0
    assert rec.config["verification"] is False
    # Baseline does no verification, so claim metrics are empty.
    assert rec.metrics.total == 0


def test_papercast_runner(document: Document) -> None:
    rec = runners.run_papercast(
        document, profile=ListenerProfile.STUDENT, mode=ExplanationMode.QUICK_BRIEF
    )
    assert rec.workflow == "papercast"
    assert rec.document_id == "d1"
    assert rec.segments > 0
    # The stub verifier marks evidence-carrying segments SUPPORTED, so a
    # generated script with evidence ids has a measurable faithfulness.
    assert rec.metrics.total > 0
    assert 0.0 <= rec.metrics.faithfulness <= 1.0
    assert rec.retries <= 2  # bounded by MAX_RETRIES


def test_papercast_record_names_the_nli_state(document: Document) -> None:
    """Tests run with the offline scorer, so the record says NLI was unavailable."""
    rec = runners.run_papercast(document)
    assert rec.config["nli_status"] == "unavailable"
    assert rec.config["nli_model"] is None


def test_baseline_record_has_no_nli_fields(document: Document) -> None:
    rec = runners.run_baseline(document)
    assert "nli_status" not in rec.config
    assert "nli_model" not in rec.config


def test_papercast_captures_pre_remediation(document: Document) -> None:
    """Faithfulness should reflect the raw report, not the post-remediation one.

    The run record's metrics come from the pre-remediation report, so they are a
    real measurement rather than the always-all-supported post-remediation
    report that run_episode would expose.
    """
    rec = runners.run_papercast(document)
    # total equals the number of generated segments (one claim per segment in
    # the Phase 1 stubs), proving we read the report before dropping occurred.
    assert rec.metrics.total == rec.segments


def test_both_runners_share_document_id(document: Document) -> None:
    base = runners.run_baseline(document)
    pc = runners.run_papercast(document)
    assert base.document_id == pc.document_id == "d1"
    assert base.workflow != pc.workflow
