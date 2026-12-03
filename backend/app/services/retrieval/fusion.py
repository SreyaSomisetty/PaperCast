"""Score calibration, fusion, and candidate selection.

The orchestration loop filters by an absolute threshold, so a fused score must
mean the same thing for every query. These functions take plain arrays and
dataclasses so the rules can be unit-tested without an index.
"""
from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass

import numpy as np

from app.services.retrieval.lexical import BM25Index, tokenize

# Below this best raw BM25 score, the lexical signal is treated as absent.
_MIN_BM25 = 0.5

# The usual reciprocal rank fusion constant (Cormack et al., 2009).
_RRF_K = 60


def lexical_scores(bm25: BM25Index, query: str, rows: list[int]) -> np.ndarray:
    """Return BM25 normalized over `rows`, multiplied by query-term coverage.

    Coverage stops the best of a set of weak matches from receiving a full 1.0.
    """
    terms = set(tokenize(query))
    raw = bm25.scores(query)[rows]
    if not terms or raw.max(initial=0.0) < _MIN_BM25:
        return np.zeros(len(rows))
    coverage = np.array([len(terms & bm25.terms(r)) / len(terms) for r in rows])
    return (raw / raw.max()) * coverage


def weighted(dense: np.ndarray, lex: np.ndarray, w: float = 0.7) -> np.ndarray:
    return np.minimum(1.0, w * dense + (1 - w) * lex)


def rrf(dense: np.ndarray, lex: np.ndarray) -> np.ndarray:
    """Reciprocal rank fusion, kept only to compare against weighted fusion.

    It ranks by position alone, so the top passage of an unrelated query still
    gets the top value. That is why it is not the default.
    """

    def ranks(scores: np.ndarray) -> np.ndarray:
        # Stable sort, so equal scores keep candidate order between runs.
        order = np.argsort(-scores, kind="stable")
        out = np.empty(len(scores))
        out[order] = np.arange(1, len(scores) + 1)
        return out

    fused = 1.0 / (_RRF_K + ranks(dense))
    lexical_rank = ranks(lex)
    # A candidate with no lexical match gets no lexical contribution.
    return fused + np.where(lex > 0, 1.0 / (_RRF_K + lexical_rank), 0.0)


def jaccard(a: Set[str], b: Set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


@dataclass(frozen=True)
class Candidate:
    row: int
    chunk_id: str
    page: int
    section_id: str | None
    score: float  # reported to callers and compared with the floor
    rank_value: float  # orders candidates; equals `score` for weighted fusion
    dense: float
    lexical: float
    terms: frozenset[str]
    in_section: bool


def _order_key(c: Candidate) -> tuple[float, int, str]:
    # Rounded so float noise cannot reorder equal values between runs.
    return (-round(c.rank_value, 9), c.page, c.chunk_id)


@dataclass(frozen=True)
class Selection:
    kept: list[Candidate]  # final order
    below_floor: set[str]
    duplicates: set[str]


def select(
    candidates: list[Candidate],
    k: int,
    floor: float,
    dedup_threshold: float,
) -> Selection:
    """Pick the top `k` candidates, recording why each other one was dropped.

    Candidates in the requested sections are taken first and the others only fill
    the remaining slots, so a wrong section in the plan cannot hide the only
    supporting passage. Output order is by rank value, then page, then chunk_id,
    whichever section a passage came from.
    """
    visit = sorted(candidates, key=lambda c: (not c.in_section, *_order_key(c)))
    kept: list[Candidate] = []
    below_floor: set[str] = set()
    duplicates: set[str] = set()
    for candidate in visit:
        if len(kept) == k:
            break
        if candidate.score < floor:
            below_floor.add(candidate.chunk_id)
            continue
        if any(
            jaccard(candidate.terms, other.terms) >= dedup_threshold for other in kept
        ):
            duplicates.add(candidate.chunk_id)
            continue
        kept.append(candidate)
    return Selection(
        kept=sorted(kept, key=_order_key),
        below_floor=below_floor,
        duplicates=duplicates,
    )
