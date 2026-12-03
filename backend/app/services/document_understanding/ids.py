"""Stable ids for sections and chunks.

Chunk ids are derived from what the chunk says and where it sits, not from its
position in the document. An unchanged paragraph keeps its id when the document
is re-ingested or when other paragraphs change. A changed paragraph gets a new
id, so a stored evidence id can never silently point at different text: it
either resolves to the same passage or it does not resolve at all.

Section ids are slugs of the heading. A heading that repeats in one document
gets a numeric suffix ("results", "results-2").
"""
from __future__ import annotations

import hashlib

from app.core.ids import section_slug

_DIGEST_CHARS = 12


class StableIds:
    """Hands out section and chunk ids for one document, in reading order."""

    def __init__(self, document_id: str) -> None:
        self.document_id = document_id
        self._sections: dict[str, int] = {}
        self._chunks: dict[str, int] = {}

    def section(self, title: str) -> str:
        base = section_slug(title)
        count = self._sections.get(base, 0) + 1
        self._sections[base] = count
        return base if count == 1 else f"{base}-{count}"

    def chunk(self, page: int | None, section_id: str | None, text: str) -> str:
        key = "\x00".join([str(page or 0), section_id or "", text])
        digest = hashlib.sha256(key.encode()).hexdigest()[:_DIGEST_CHARS]
        count = self._chunks.get(digest, 0) + 1
        self._chunks[digest] = count
        suffix = "" if count == 1 else f"-{count}"
        return f"{self.document_id}-{digest}{suffix}"
