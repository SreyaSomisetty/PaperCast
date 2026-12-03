"""Retrieval functional tests on a real paper with the real model (FT-R1 to R5).

Skipped unless PAPERCAST_FUNCTIONAL=1, because they load the embedding model and
need the corpus. Fetch it first:

    python -m app.services.retrieval.cli fetch
    PAPERCAST_FUNCTIONAL=1 python -m pytest tests/functional
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from app.core.schemas import ExplanationMode, ListenerProfile
from app.orchestration import pipeline
from app.services import retrieval
from app.services.retrieval import embedder, evaluation
from app.services.retrieval.corpus import (
    DEFAULT_CORPUS_DIR,
    DEFAULT_MANIFEST,
    load_document,
    load_manifest,
    pdf_path,
)

PAPER = "attention"

pytestmark = pytest.mark.skipif(
    os.environ.get("PAPERCAST_FUNCTIONAL") != "1"
    or not pdf_path(load_manifest(DEFAULT_MANIFEST).get(PAPER), DEFAULT_CORPUS_DIR).exists(),
    reason="set PAPERCAST_FUNCTIONAL=1 and run `cli fetch` first",
)


@pytest.fixture
def real_model(fake_embedder):
    """Replace the suite's fake embedder with the configured model."""
    embedder.set_embedder(None)


@pytest.fixture
def paper(real_model):
    return load_document(load_manifest().get(PAPER))


def test_ft_r1_gold_queries_return_located_sorted_passages(paper) -> None:
    gold = Path(DEFAULT_MANIFEST).parent / "retrieval_gold.jsonl"
    queries = [q for q in evaluation.load_gold(gold) if q.document_id == PAPER]
    chunks = {c.chunk_id: c for c in paper.chunks}
    assert len(queries) == 15

    for q in queries:
        out = retrieval.retrieve(paper, q.query, sections=q.sections)
        assert 0 < len(out) <= 5, q.qid
        assert [p.score for p in out] == sorted((p.score for p in out), reverse=True)
        for p in out:
            assert 0.0 <= p.score <= 1.0
            assert p.text == chunks[p.chunk_id].text
            assert p.page == chunks[p.chunk_id].location.page
            assert p.section_id == chunks[p.chunk_id].location.section_id
            assert p.section_title == chunks[p.chunk_id].location.section


def test_ft_r2_unrelated_query_is_empty_or_below_min_score(paper) -> None:
    out = retrieval.retrieve(paper, "recipe for banana bread")

    assert not out or out[0].score < 0.25


def test_ft_r3_number_in_claim_ranks_its_passage_first(paper) -> None:
    out = retrieval.retrieve(paper, "28.4 BLEU English-to-German")

    assert "28.4" in out[0].text


def test_ft_r4_every_cited_evidence_id_resolves(paper) -> None:
    episode = pipeline.run_episode(
        paper, ListenerProfile.STUDENT, ExplanationMode.QUICK_BRIEF
    )
    chunk_ids = {c.chunk_id for c in paper.chunks}

    cited = [cid for seg in episode.script.segments for cid in seg.evidence_ids]
    assert cited, "the script should cite evidence"
    assert set(cited) <= chunk_ids


def test_ft_r5_changed_text_is_rebuilt_once(paper, caplog) -> None:
    retrieval.build_index(paper)
    changed = paper.model_copy(deep=True)
    target = next(c for c in changed.chunks if "28.4" in c.text)
    target.text = "The big model reached 31.7 BLEU on English-to-German translation."

    with caplog.at_level(logging.WARNING, logger="papercast.retrieval"):
        first = retrieval.retrieve(changed, "31.7 BLEU English-to-German")
        retrieval.retrieve(changed, "31.7 BLEU English-to-German")

    stale = [r for r in caplog.records if '"index.stale"' in r.getMessage()]
    assert len(stale) == 1
    assert first[0].text == target.text
