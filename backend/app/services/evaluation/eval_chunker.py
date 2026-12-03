"""A reference chunking used only for retrieval evaluation.

Recall@5 should measure retrieval, not the ingestion parser, and gold-set labels
must stay valid while the parser changes. So the evaluation splits each paper
with this small, fixed chunker instead of `document_understanding`. It keeps
PyMuPDF's text blocks as paragraphs and:

- drops margin text such as the arXiv watermark, and page numbers;
- treats numbered lines ("3.2 Attention") and common titles as section headings;
- merges runs of short or mostly numeric blocks, so a table becomes one chunk;
- marks the reference list as "References", so retrieval excludes it;
- splits very long blocks at sentence boundaries.

Evaluation only. Its chunk ids (`<document>-r000`) are not in any stored
document, so they must never reach generation, verification, or the UI. The
live pipeline's evidence unit is the parser's chunk, and only
`retrieval/corpus.py` imports this module.

Change it only on purpose: chunk ids feed the gold-set labels, and the manifest
fingerprint will flag every paper whose chunks changed.
"""
from __future__ import annotations

import re
from pathlib import Path

import fitz

from app.core.schemas import Document, DocumentChunk, SourceLocation
from app.services.document_understanding.ids import StableIds

_MARGIN = 60  # points from the left or right edge that count as margin
_SHORT = 8  # blocks with fewer words are table rows, labels, or fragments
_MAX_WORDS = 220  # longer blocks are split
_TARGET_WORDS = 160  # size of each piece when splitting

# "3.2 Attention", or an appendix letter followed by a real word ("A Extended").
_NUMBERED = re.compile(r"^(\d+(\.\d+)*\.?\s+[A-Z]|[A-H](\.\d+)*\.?\s+[A-Z][a-z])[^.]*$")
_TITLES = {
    "abstract",
    "introduction",
    "conclusion",
    "conclusions",
    "references",
    "acknowledgments",
    "acknowledgements",
    "appendix",
}
_REFERENCES = {"references", "bibliography"}
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def _clean(text: str) -> str:
    return " ".join(text.replace("-\n", "").split())


def _heading(text: str) -> str | None:
    # PyMuPDF often splits "1 Introduction" into a number line and a title line,
    # and wraps long titles onto a third.
    if text.strip().count("\n") > 2 or len(text.split()) > 10:
        return None
    line = _clean(text)
    if line.lower().rstrip(":") in _TITLES or _NUMBERED.match(line):
        return line
    return None


def _letters_words(text: str) -> int:
    return sum(1 for word in text.split() if sum(c.isalpha() for c in word) >= 3)


def _split(text: str) -> list[str]:
    if len(text.split()) <= _MAX_WORDS:
        return [text]
    pieces, current = [], []
    for sentence in _SENTENCE_END.split(text):
        if current and len(" ".join(current + [sentence]).split()) > _TARGET_WORDS:
            pieces.append(" ".join(current))
            current = []
        current.append(sentence)
    if current:
        pieces.append(" ".join(current))
    return pieces


def chunk_pdf(document_id: str, path: Path) -> Document:
    pdf = fitz.open(path)
    chunks: list[DocumentChunk] = []
    ids = StableIds(document_id)
    section: str | None = None
    section_id: str | None = None
    paragraph = 0
    short: list[str] = []
    short_page = 0

    def emit(text: str, page: int) -> None:
        nonlocal paragraph
        for piece in _split(text):
            paragraph += 1
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{document_id}-r{len(chunks):03d}",
                    text=piece,
                    location=SourceLocation(
                        page=page,
                        section=section,
                        section_id=section_id,
                        paragraph=paragraph,
                    ),
                )
            )

    def flush_short() -> None:
        # A run of short blocks is a table, a figure label, or an equation.
        # Keep it only if it holds enough real words to be searchable.
        text = " ".join(short)
        if _letters_words(text) >= 4:
            emit(text, short_page)
        short.clear()

    try:
        for page_number, page in enumerate(pdf, start=1):
            width = page.rect.width
            for x0, _y0, x1, _y1, raw, _n, block_type in page.get_text("blocks"):
                if block_type != 0 or x1 < _MARGIN or x0 > width - _MARGIN:
                    continue
                heading = _heading(raw)
                if heading:
                    if short:
                        flush_short()
                    title = heading.lower()
                    if title in _REFERENCES:
                        section = "References"
                    else:
                        section = heading
                    section_id = ids.section(section)
                    paragraph = 0
                    continue
                text = _clean(raw)
                if not text:
                    continue
                # Table rows are mostly numbers, so judge them by their real
                # words, not their tokens, or rows split apart and get lost.
                if len(text.split()) < _SHORT or _letters_words(text) < 4:
                    if not short:
                        short_page = page_number
                    short.append(text)
                    continue
                if short:
                    flush_short()
                emit(text, page_number)
            if short:
                flush_short()
    finally:
        pdf.close()

    return Document(
        document_id=document_id,
        filename=path.name,
        num_pages=len(chunks) and chunks[-1].location.page,
        chunks=chunks,
    )
