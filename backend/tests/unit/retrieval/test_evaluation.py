"""Evaluation metrics, the gold-set file, `explain`, rrf, and the debug endpoint."""
from __future__ import annotations

import importlib
import math
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_retrieval_settings, get_settings
from app.core.schemas import Document, DocumentChunk, SourceLocation
from app.services import retrieval, store
from app.services.retrieval import evaluation, fusion
from app.services.retrieval.telemetry import counters, query_stats


def _chunk(chunk_id: str, text: str, section: str = "Results", page: int = 1):
    return DocumentChunk(
        chunk_id=chunk_id,
        text=text,
        location=SourceLocation(page=page, section=section, paragraph=1),
    )


@pytest.fixture
def paper() -> Document:
    return Document(
        document_id="doc-eval",
        filename="paper.pdf",
        chunks=[
            _chunk("c-1", "Self-attention relates positions of a sequence.", "Model"),
            _chunk("c-2", "The model reached 28.4 BLEU on English-to-German.", "Results", 8),
            _chunk("c-3", "Training cost fell to one quarter.", "Results", 8),
            _chunk("c-4", "Recurrent layers process tokens one at a time.", "Intro", 2),
            _chunk("c-5", "Recurrent layers process tokens one at a time.", "Conclusion", 9),
        ],
    )


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def test_recall_counts_only_direct_support() -> None:
    relevant = {"a": 2, "b": 2, "c": 1}

    assert evaluation.recall_at_k(["a", "c", "x"], relevant, k=5) == 0.5
    assert evaluation.recall_at_k(["x", "x", "a", "b"], relevant, k=2) == 0.0
    assert evaluation.recall_at_k(["a"], {"c": 1}, k=5) is None


def test_mrr_uses_the_first_direct_hit() -> None:
    relevant = {"a": 2, "c": 1}

    assert evaluation.mrr_at_k(["c", "x", "a"], relevant) == pytest.approx(1 / 3)
    assert evaluation.mrr_at_k(["c", "x"], relevant) == 0.0


def test_ndcg_is_one_for_the_ideal_order_and_lower_otherwise() -> None:
    relevant = {"a": 2, "b": 1}

    assert evaluation.ndcg_at_k(["a", "b"], relevant) == pytest.approx(1.0)
    swapped = (1 + 3 / math.log2(3)) / (3 + 1 / math.log2(3))
    assert evaluation.ndcg_at_k(["b", "a"], relevant) == pytest.approx(swapped)
    assert evaluation.ndcg_at_k(["x"], relevant) == 0.0


def test_gold_file_rejects_bad_lines_and_duplicate_ids(tmp_path: Path) -> None:
    good = '{"qid": "q1", "document_id": "d", "type": "topic", "query": "attention", "relevant": {"c-1": 2}}'
    path = tmp_path / "gold.jsonl"

    path.write_text(good + "\n\n")
    assert evaluation.load_gold(path)[0].verified is False

    path.write_text(good.replace('"c-1": 2', '"c-1": 3') + "\n")
    with pytest.raises(ValueError, match="gold.jsonl:1"):
        evaluation.load_gold(path)

    path.write_text(good + "\n" + good + "\n")
    with pytest.raises(ValueError, match="duplicate qids"):
        evaluation.load_gold(path)


def test_evaluate_and_summarize(paper: Document) -> None:
    queries = [
        evaluation.GoldQuery(
            qid="q1", document_id="doc-eval", type="claim",
            query="28.4 BLEU English-to-German", relevant={"c-2": 2},
        ),
        evaluation.GoldQuery(
            qid="q2", document_id="doc-eval", type="topic",
            query="banana bread recipe", relevant={"c-3": 2},
        ),
    ]

    results = evaluation.evaluate(queries, {"doc-eval": paper}, k=5)
    summary = {s.group: s for s in evaluation.summarize(results)}

    assert results[0].ranked[0] == "c-2"
    assert results[0].recall == 1.0
    assert results[1].recall == 0.0
    assert summary["overall"].recall == 0.5
    assert summary["type=claim"].mrr == 1.0
    assert summary["document=doc-eval"].queries == 2


def test_recall_uses_a_retrieval_with_that_k() -> None:
    """A k=10 list sorted by score can push section passages below position k."""
    chunks = [_chunk(f"c-{i}", f"attention heads compute weighted values {i} " * 3, "Other")
              for i in range(8)]
    # Relevant but a weaker match than the eight others, and above the floor.
    chunks.append(_chunk("c-target", "attention heads in the decoder", "Target"))
    document = Document(document_id="doc-k", filename="p.pdf", chunks=chunks)
    query = evaluation.GoldQuery(
        qid="k1", document_id="doc-k", type="topic",
        query="attention heads compute weighted values",
        sections=["Target"], relevant={"c-target": 2},
    )

    in_top_5 = retrieval.retrieve(document, query.query, k=5, sections=["Target"])
    in_top_10 = retrieval.retrieve(document, query.query, k=10, sections=["Target"])
    result = evaluation.evaluate([query], {"doc-k": document}, k=5)[0]

    assert "c-target" in [p.chunk_id for p in in_top_5]
    assert "c-target" not in [p.chunk_id for p in in_top_10][:5]
    assert result.recall == 1.0


# --------------------------------------------------------------------------- #
# Ranking options
# --------------------------------------------------------------------------- #
def test_rrf_ranks_by_position_and_skips_missing_lexical_matches() -> None:
    dense = np.array([0.9, 0.5, 0.1])
    lex = np.array([0.0, 1.0, 0.5])

    values = fusion.rrf(dense, lex)

    assert values[0] == pytest.approx(1 / 61)  # dense rank 1, no lexical match
    assert values[1] == pytest.approx(1 / 62 + 1 / 61)
    assert values[2] == pytest.approx(1 / 63 + 1 / 62)


def test_rrf_mode_reports_the_dense_score(
    paper: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAPERCAST_RETRIEVAL_FUSION", "rrf")
    get_retrieval_settings.cache_clear()

    out = retrieval.retrieve(paper, "28.4 BLEU English-to-German")

    assert out[0].chunk_id == "c-2"
    assert all(p.score == p.dense_score for p in out)


def test_turning_off_section_titles_rebuilds_the_index(
    paper: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = retrieval.build_index(paper).content_hash
    monkeypatch.setenv("PAPERCAST_RETRIEVAL_EMBED_SECTION_TITLE", "false")
    get_retrieval_settings.cache_clear()

    retrieval.retrieve(paper, "attention sequence")

    assert counters["index_rebuilds_stale"] == 1
    assert retrieval.get_index_info(paper.document_id).content_hash != before


def test_a_changed_section_title_rebuilds_the_index(paper: Document) -> None:
    retrieval.build_index(paper)
    renamed = paper.model_copy(deep=True)
    renamed.chunks[0].location.section = "3 Model Architecture"

    retrieval.retrieve(renamed, "attention sequence")

    assert counters["index_rebuilds_stale"] == 1


# --------------------------------------------------------------------------- #
# explain and counters
# --------------------------------------------------------------------------- #
def test_explain_matches_retrieve_and_explains_every_candidate(paper: Document) -> None:
    query = "recurrent layers process tokens"

    result = retrieval.explain(paper, query, k=2)

    assert result.passages == retrieval.retrieve(paper, query, k=2)
    outcomes = {c.chunk_id: c.outcome for c in result.breakdown}
    assert result.candidates == len(result.breakdown)
    assert sum(o == "kept" for o in outcomes.values()) == len(result.passages)
    assert "duplicate" in outcomes.values()  # c-4 and c-5 hold the same sentence
    assert all(c.section_id for c in result.breakdown)


def test_explain_does_not_count_as_a_query(paper: Document) -> None:
    retrieval.explain(paper, "attention sequence")

    assert counters["queries_total"] == 0


def test_query_stats_track_the_spec_counters(paper: Document) -> None:
    retrieval.retrieve(paper, "28.4 BLEU English-to-German")
    retrieval.retrieve(paper, "banana bread recipe")

    stats = query_stats()

    assert stats["queries_total"] == 2
    assert stats["queries_empty"] == 1
    assert stats["queries_below_min_score"] >= 1
    assert stats["retrieve_latency_ms_p95"] >= 0
    assert 0 < stats["top_score_mean"] <= 1


# --------------------------------------------------------------------------- #
# Debug endpoint
# --------------------------------------------------------------------------- #
def _fresh_app(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> TestClient:
    monkeypatch.setenv("PAPERCAST_DEBUG_API", "true" if enabled else "false")
    get_settings.cache_clear()
    import app.main

    try:
        return TestClient(importlib.reload(app.main).app)
    finally:
        get_settings.cache_clear()


def test_debug_search_is_off_by_default(
    paper: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_document(paper)
    client = _fresh_app(monkeypatch, enabled=False)

    response = client.get(f"/api/documents/{paper.document_id}/search", params={"q": "attention"})

    assert response.status_code == 404


def test_debug_search_explains_a_query(
    paper: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_document(paper)
    client = _fresh_app(monkeypatch, enabled=True)

    response = client.get(
        f"/api/documents/{paper.document_id}/search",
        params={"q": "28.4 BLEU English-to-German", "k": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["passages"][0]["chunk_id"] == "c-2"
    assert {"dense", "lexical", "outcome"} <= set(body["breakdown"][0])
    assert client.get(
        "/api/documents/unknown/search", params={"q": "attention"}
    ).json()["code"] == "DOCUMENT_NOT_FOUND"
