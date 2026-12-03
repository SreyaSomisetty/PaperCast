"""Hybrid ranking.

Read-only and safe to call from several threads, because verification runs a
fresh retrieval per claim. An empty list means nothing matched; an exception
means invalid input or an internal failure.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
from pydantic import ValidationError

from app.core.config import get_retrieval_settings
from app.core.schemas import Document, DocumentChunk, EvidencePassage
from app.schemas.retrieval import (
    MAX_QUERY_CHARS,
    CandidateScore,
    RetrievalError,
    RetrievalErrorCode,
    RetrievalQuery,
    RetrievalResult,
)
from app.services import store
from app.services.retrieval import fusion
from app.services.retrieval.build import ensure_index
from app.services.retrieval.embedder import get_embedder
from app.services.retrieval.fusion import Candidate, Selection
from app.services.retrieval.index_store import LoadedIndex, RowMeta
from app.services.retrieval.telemetry import counters, emit, query_hash, record_query


def _shorten(query: str) -> str:
    """Cut a long query at a word boundary.

    Verification searches on full claim text, and one long claim must not fail a
    whole run. The opening words are enough to find the passage.
    """
    if len(query) <= MAX_QUERY_CHARS:
        return query
    counters["queries_shortened"] += 1
    emit(logging.WARNING, "retrieve.query_shortened", query_length=len(query))
    cut = query[: MAX_QUERY_CHARS + 1].rpartition(" ")[0]
    return cut or query[:MAX_QUERY_CHARS]


def _validate(
    document_id: str, query: str, k: int, sections: list[str] | None
) -> RetrievalQuery:
    try:
        return RetrievalQuery(
            document_id=document_id,
            query=_shorten(" ".join(query.split())),
            k=k,
            sections=sections,
        )
    except ValidationError as e:
        emit(
            logging.WARNING,
            "retrieve.invalid_query",
            reason=e.errors()[0]["msg"],
            query_length=len(query),
            k=k,
        )
        raise RetrievalError(RetrievalErrorCode.INVALID_QUERY, str(e)) from e


def _candidates(q: RetrievalQuery, idx: LoadedIndex) -> list[Candidate]:
    """Search both indexes and score the union of their results."""
    cfg = get_retrieval_settings()
    query_vector = get_embedder().encode([cfg.embedding_query_prefix + q.query])[0]

    n = min(cfg.candidates, idx.size)
    _, dense_rows = idx.dense.search(query_vector[None, :], n)
    rows = sorted(set(dense_rows[0].tolist()) | set(idx.lexical.top(q.query, n)))

    dense = np.clip(idx.vectors[rows] @ query_vector, 0.0, 1.0)
    lex = fusion.lexical_scores(idx.lexical, q.query, rows)
    if cfg.fusion == "rrf":
        # RRF values are not calibrated, so the reported score stays the dense
        # score and the floor and the pipeline threshold still mean something.
        scores, rank_values = dense, fusion.rrf(dense, lex)
    else:
        scores = rank_values = fusion.weighted(dense, lex, w=cfg.dense_weight)

    sections = set(q.sections or ()) if cfg.section_filter else set()
    return [
        Candidate(
            row=row,
            chunk_id=idx.rows[row].chunk_id,
            page=idx.rows[row].page or 0,
            section_id=idx.rows[row].section_id,
            score=float(scores[i]),
            rank_value=float(rank_values[i]),
            dense=float(dense[i]),
            lexical=float(lex[i]),
            terms=idx.lexical.terms(row),
            # Plans name sections by title, so the filter compares titles. The
            # section id is for stable references, not for matching the plan.
            in_section=idx.rows[row].section_title in sections,
        )
        for i, row in enumerate(rows)
    ]


def _to_passage(
    document_id: str,
    chunk: DocumentChunk,
    meta: RowMeta,
    candidate: Candidate,
    rank: int,
) -> EvidencePassage:
    return EvidencePassage(
        document_id=document_id,
        chunk_id=chunk.chunk_id,
        text=chunk.text,
        location=chunk.location,
        score=round(candidate.score, 6),
        page=meta.page,
        section_id=meta.section_id,
        section_title=meta.section_title,
        paragraph=meta.paragraph,
        rank=rank,
        dense_score=round(candidate.dense, 6),
        lexical_score=round(candidate.lexical, 6),
    )


@dataclass(frozen=True)
class _Ranking:
    query: RetrievalQuery
    candidates: list[Candidate]
    selection: Selection
    passages: list[EvidencePassage]
    latency_ms: int


def _rank(
    document: Document | str,
    query: str,
    k: int | None,
    sections: list[str] | None,
) -> _Ranking:
    started = time.perf_counter()
    cfg = get_retrieval_settings()
    document_id = document if isinstance(document, str) else document.document_id
    q = _validate(document_id, query, cfg.k if k is None else k, sections)

    if isinstance(document, str):
        document = store.get_document(document)
        if document is None:
            raise RetrievalError(RetrievalErrorCode.DOCUMENT_NOT_FOUND, document_id)

    try:
        idx = ensure_index(document)
        candidates = _candidates(q, idx)
    except RetrievalError as e:
        emit(
            logging.ERROR,
            "retrieve.error",
            document_id=document_id,
            error_code=e.code.value,
            message=e.detail,
        )
        raise

    selection = fusion.select(candidates, q.k, cfg.floor, cfg.dedup_threshold)
    chunks = {c.chunk_id: c for c in document.chunks}
    passages = [
        _to_passage(document_id, chunks[c.chunk_id], idx.rows[c.row], c, rank)
        for rank, c in enumerate(selection.kept, start=1)
    ]
    return _Ranking(
        query=q,
        candidates=candidates,
        selection=selection,
        passages=passages,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


def retrieve(
    document: Document | str,
    query: str,
    k: int | None = None,
    sections: list[str] | None = None,
) -> list[EvidencePassage]:
    """Rank chunks against `query` and return the top `k` passages by score.

    `document` is a `Document` or a document id held by the store. `k` defaults
    to the configured `k`. Passages from `sections` are taken first, and other
    sections fill any remaining slots. Returns an empty list when nothing scores
    above the retrieval floor.
    """
    ranking = _rank(document, query, k, sections)
    q, passages = ranking.query, ranking.passages

    top_score = passages[0].score if passages else 0.0
    record_query(top_score, ranking.latency_ms, get_retrieval_settings().min_score)
    counters["dedup_removed"] += len(ranking.selection.duplicates)
    digest = query_hash(q.query)
    if not passages:
        emit(
            logging.WARNING,
            "retrieve.empty",
            document_id=q.document_id,
            query_hash=digest,
            best_score_below_floor=max(
                (c.score for c in ranking.candidates), default=0.0
            ),
        )
    emit(
        logging.INFO,
        "retrieve.query",
        document_id=q.document_id,
        query_hash=digest,
        k=q.k,
        sections=q.sections,
        candidates=len(ranking.candidates),
        returned=len(passages),
        top_score=top_score,
        latency_ms=ranking.latency_ms,
    )
    emit(
        logging.DEBUG,
        "retrieve.result",
        query=q.query[:80],
        passages=[
            [p.chunk_id, p.score, p.dense_score, p.lexical_score] for p in passages
        ],
    )
    return passages


def explain(
    document: Document | str,
    query: str,
    k: int | None = None,
    sections: list[str] | None = None,
) -> RetrievalResult:
    """Run a query and report how every candidate was scored, for debugging.

    Takes the same arguments as `retrieve` and returns the same passages, plus
    each candidate's dense, lexical and final scores and why it was dropped.
    Does not update the query counters.
    """
    ranking = _rank(document, query, k, sections)
    selection = ranking.selection
    kept = {c.chunk_id for c in selection.kept}

    def outcome(c: Candidate) -> str:
        if c.chunk_id in kept:
            return "kept"
        if c.chunk_id in selection.below_floor:
            return "below_floor"
        if c.chunk_id in selection.duplicates:
            return "duplicate"
        return "beyond_k"

    ordered = sorted(
        ranking.candidates,
        key=lambda c: (not c.in_section, -round(c.rank_value, 9), c.page, c.chunk_id),
    )
    breakdown = [
        CandidateScore(
            chunk_id=c.chunk_id,
            page=c.page or None,
            section_id=c.section_id,
            score=round(c.score, 6),
            dense=round(c.dense, 6),
            lexical=round(c.lexical, 6),
            in_section=c.in_section,
            outcome=outcome(c),
        )
        for c in ordered
    ]
    return RetrievalResult(
        query=ranking.query,
        passages=ranking.passages,
        candidates=len(ranking.candidates),
        latency_ms=ranking.latency_ms,
        breakdown=breakdown,
    )
