"""Debug-only retrieval search, for checking evidence without a Python shell.

Included only when PAPERCAST_DEBUG_API is true, because it returns passage text
and scores for any stored document.
"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.schemas.retrieval import RetrievalResult
from app.services import retrieval

router = APIRouter()


@router.get("/documents/{document_id}/search", response_model=RetrievalResult)
def search(
    document_id: str,
    q: str,
    k: int = 5,
    sections: list[str] | None = Query(default=None),
) -> RetrievalResult:
    """Rank passages for `q`, with dense, lexical and final scores per candidate."""
    return retrieval.explain(document_id, q, k=k, sections=sections)
