"""Chunk and section ids are derived from content, not from position."""
from __future__ import annotations

from pathlib import Path

from app.services.document_understanding import extract
from app.services.document_understanding.chunker import chunk_blocks
from app.services.document_understanding.ids import StableIds, section_slug
from app.services.document_understanding.pdf_parser import TextBlock
from tests.fixtures.pdfs import write_sample_paper


def _block(text: str, page: int = 1) -> TextBlock:
    return TextBlock(page=page, text=text, font_size=11, is_bold=False)


def _heading(text: str, page: int = 1) -> TextBlock:
    return TextBlock(page=page, text=text, font_size=16, is_bold=True)


def _ids_by_text(chunks) -> dict[str, str]:
    return {c.text: c.chunk_id for c in chunks}


def test_section_slug_drops_numbering_and_punctuation() -> None:
    assert section_slug("3.2 Attention") == "3-2-attention"
    assert section_slug("Related Work") == "related-work"
    assert section_slug("!!!") == "section"


def test_repeated_heading_gets_a_numeric_suffix() -> None:
    ids = StableIds("doc")
    assert ids.section("Results") == "results"
    assert ids.section("Results") == "results-2"
    assert ids.section("Discussion") == "discussion"


def test_chunk_ids_survive_edits_elsewhere_in_the_document() -> None:
    before = chunk_blocks(
        [
            _heading("Abstract"),
            _block("Abstract text."),
            _heading("Results"),
            _block("Result one."),
            _block("Result two."),
        ],
        "doc",
        body_font_size=11,
    )
    after = chunk_blocks(
        [
            _heading("Abstract"),
            _block("Abstract text."),
            _block("A new paragraph inserted above the results."),
            _heading("Results"),
            _block("Result one."),
            _block("Result two."),
        ],
        "doc",
        body_font_size=11,
    )

    old, new = _ids_by_text(before), _ids_by_text(after)
    assert new["Result one."] == old["Result one."]
    assert new["Result two."] == old["Result two."]


def test_a_changed_paragraph_gets_a_new_id_and_others_keep_theirs() -> None:
    before = chunk_blocks(
        [_heading("Results"), _block("Result one."), _block("Result two.")],
        "doc",
        body_font_size=11,
    )
    after = chunk_blocks(
        [_heading("Results"), _block("Result one, revised."), _block("Result two.")],
        "doc",
        body_font_size=11,
    )

    old, new = _ids_by_text(before), _ids_by_text(after)
    assert "Result one, revised." in new
    assert new["Result one, revised."] != old["Result one."]
    assert new["Result two."] == old["Result two."]


def test_identical_paragraphs_in_one_section_get_distinct_ids() -> None:
    chunks = chunk_blocks(
        [_heading("Introduction"), _block("Same text."), _block("Same text.")],
        "doc",
        body_font_size=11,
    )

    ids = [c.chunk_id for c in chunks]
    assert len(set(ids)) == 2
    assert ids[1].endswith("-2")


def test_chunks_carry_section_ids_and_titles_separately() -> None:
    chunks = chunk_blocks(
        [
            _block("Before any heading."),
            _heading("Introduction"),
            _block("Intro text."),
            _heading("Results"),
            _block("First results."),
            _heading("Results"),
            _block("Second results."),
        ],
        "doc",
        body_font_size=11,
    )

    by_text = {c.text: c.location for c in chunks}
    assert by_text["Before any heading."].section_id is None
    assert by_text["Intro text."].section == "Introduction"
    assert by_text["Intro text."].section_id == "introduction"
    assert by_text["First results."].section_id == "results"
    assert by_text["Second results."].section == "Results"
    assert by_text["Second results."].section_id == "results-2"


def test_stored_locations_without_a_section_id_get_the_slug() -> None:
    """Documents stored before section ids existed still get a section id."""
    from app.core.schemas import DocumentChunk

    stored = DocumentChunk.model_validate_json(
        '{"chunk_id": "old-c0", "text": "t", '
        '"location": {"page": 2, "section": "3.2 Attention", "paragraph": 1}}'
    )
    assert stored.location.section_id == "3-2-attention"
    assert stored.location.section == "3.2 Attention"


def test_extracting_the_same_pdf_twice_gives_the_same_ids(tmp_path: Path) -> None:
    first = extract("paper", write_sample_paper(tmp_path / "first.pdf"))
    second = extract("paper", write_sample_paper(tmp_path / "second.pdf"))

    assert [c.chunk_id for c in first.chunks] == [c.chunk_id for c in second.chunks]
    assert [c.location.section_id for c in first.chunks] == [
        c.location.section_id for c in second.chunks
    ]
