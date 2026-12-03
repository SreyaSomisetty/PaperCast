"""Retrieval quality on the gold set (spec: Retrieval Quality Evaluation).

Each gold query lists relevant chunks with a grade: 2 if the passage directly
supports the topic or claim, 1 if it is related context. Unlisted chunks count
as 0.

- Recall@k: share of grade-2 chunks found in the top k.
- MRR@10: 1 divided by the rank of the first grade-2 chunk, or 0 if none in 10.
- nDCG@10: discounted gain over both grades, divided by the best possible.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Literal

from pydantic import BaseModel, Field

from app.core.schemas import Document
from app.services.retrieval.retrieve import retrieve

DIRECT = 2  # grade for a passage that directly supports the query
RANKED_DEPTH = 10  # MRR and nDCG look at the top 10


class GoldQuery(BaseModel):
    qid: str
    document_id: str
    type: Literal["topic", "claim"]
    query: str
    sections: list[str] | None = None
    relevant: dict[str, Literal[1, 2]] = Field(min_length=1)
    # Drafted labels stay unverified until a person has read every passage.
    verified: bool = False
    note: str | None = None


def load_gold(path: Path) -> list[GoldQuery]:
    queries = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                queries.append(GoldQuery.model_validate_json(line))
            except ValueError as e:
                raise ValueError(f"{path}:{number}: {e}") from e
    qids = [q.qid for q in queries]
    duplicates = {q for q in qids if qids.count(q) > 1}
    if duplicates:
        raise ValueError(f"duplicate qids in {path}: {sorted(duplicates)}")
    return queries


def recall_at_k(ranked: list[str], relevant: dict[str, int], k: int) -> float | None:
    """None when the query has no grade-2 chunk, so it cannot be scored."""
    direct = {chunk for chunk, grade in relevant.items() if grade == DIRECT}
    if not direct:
        return None
    return len(direct & set(ranked[:k])) / len(direct)


def mrr_at_k(ranked: list[str], relevant: dict[str, int], k: int = RANKED_DEPTH) -> float:
    for position, chunk in enumerate(ranked[:k], start=1):
        if relevant.get(chunk) == DIRECT:
            return 1 / position
    return 0.0


def ndcg_at_k(ranked: list[str], relevant: dict[str, int], k: int = RANKED_DEPTH) -> float:
    def dcg(grades: list[int]) -> float:
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))

    ideal = dcg(sorted(relevant.values(), reverse=True)[:k])
    if ideal == 0:
        return 0.0
    return dcg([relevant.get(chunk, 0) for chunk in ranked[:k]]) / ideal


@dataclass(frozen=True)
class QueryResult:
    query: GoldQuery
    ranked: list[str]  # the top k chunk ids, best first
    recall: float | None
    mrr: float
    ndcg: float


def _ranked(q: GoldQuery, document: Document, k: int) -> list[str]:
    passages = retrieve(document, q.query, k=k, sections=q.sections)
    return [p.chunk_id for p in passages]


def evaluate(
    queries: list[GoldQuery], documents: dict[str, Document], k: int = 5
) -> list[QueryResult]:
    """Score each query, retrieving exactly as the pipeline would.

    Recall@k comes from a retrieval with that k, not from cutting a longer list:
    the section filter guarantees section passages a place among the k returned,
    and a longer list can push them below position k.
    """
    results = []
    for q in queries:
        document = documents[q.document_id]
        top_k = _ranked(q, document, k)
        deep = top_k if k == RANKED_DEPTH else _ranked(q, document, RANKED_DEPTH)
        results.append(
            QueryResult(
                query=q,
                ranked=top_k,
                recall=recall_at_k(top_k, q.relevant, k),
                mrr=mrr_at_k(deep, q.relevant),
                ndcg=ndcg_at_k(deep, q.relevant),
            )
        )
    return results


@dataclass(frozen=True)
class Summary:
    group: str
    queries: int
    recall: float | None
    mrr: float
    ndcg: float


def _summarize(group: str, results: list[QueryResult]) -> Summary:
    recalls = [r.recall for r in results if r.recall is not None]
    return Summary(
        group=group,
        queries=len(results),
        recall=mean(recalls) if recalls else None,
        mrr=mean(r.mrr for r in results),
        ndcg=mean(r.ndcg for r in results),
    )


def summarize(results: list[QueryResult]) -> list[Summary]:
    """Overall, then per paper, then per query type."""
    rows = [_summarize("overall", results)]
    for key in ("document_id", "type"):
        for value in sorted({getattr(r.query, key) for r in results}):
            group = [r for r in results if getattr(r.query, key) == value]
            rows.append(_summarize(f"{key.split('_')[0]}={value}", group))
    return rows


def to_json(label: str, k: int, results: list[QueryResult]) -> dict:
    return {
        "config": label,
        "k": k,
        "summary": [s.__dict__ for s in summarize(results)],
        "queries": [
            {
                "qid": r.query.qid,
                "recall": r.recall,
                "mrr": r.mrr,
                "ndcg": r.ndcg,
                "ranked": r.ranked,
            }
            for r in results
        ],
    }


def write_json(path: Path, reports: list[dict]) -> None:
    path.write_text(json.dumps(reports, indent=2), encoding="utf-8")
