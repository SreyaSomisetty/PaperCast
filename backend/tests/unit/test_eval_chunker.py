"""The reference chunker used for retrieval evaluation."""
from __future__ import annotations

from pathlib import Path

import fitz

from app.services.evaluation.eval_chunker import chunk_pdf
from app.services.retrieval.build import select_rows

_BODY = "Self-attention relates every position of a sequence to every other position."


def _paper(path: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Abstract", fontsize=14)
    page.insert_text((72, 100), _BODY, fontsize=10)
    # "3.2" and its title on two lines, as many PDFs store numbered headings.
    page.insert_text((72, 140), "3.2", fontsize=12)
    page.insert_text((100, 140), "Attention", fontsize=12)
    page.insert_text((72, 170), "The big model reached 28.4 BLEU on English-to-German.", fontsize=10)
    # A long title that wraps onto a third line.
    page.insert_textbox(fitz.Rect(72, 400, 400, 460), "4\nEvaluation - Semantic Textual\nSimilarity", fontsize=12)
    page.insert_text((72, 480), "We evaluate the embeddings on common similarity tasks here.", fontsize=10)
    # A table: one short block per row.
    page.insert_text((72, 200), "Model BLEU Cost", fontsize=9)
    page.insert_text((72, 260), "Transformer big 28.4", fontsize=9)
    # Long numeric rows have many tokens but few words, and must still merge.
    page.insert_text((72, 320), "ConvS2S [9] 25.16 40.46 9.6 · 1018 1.5 · 1020", fontsize=9)
    # The arXiv watermark sits in the left margin.
    page.insert_text((20, 600), "arXiv:1706.03762v7 [cs.CL] 2 Aug 2023", fontsize=9, rotate=90)
    page.insert_text((300, 760), "1", fontsize=9)  # page number

    page = doc.new_page()
    page.insert_text((72, 72), "References", fontsize=14)
    page.insert_text((72, 100), "Smith, J. and Lee, K. Attention survey. In Proceedings of ACL, 2015.", fontsize=9)
    page.insert_text((72, 140), "A Extended derivations", fontsize=14)
    page.insert_text((72, 170), "The appendix derives the bound step by step for completeness here.", fontsize=10)
    doc.save(path)
    doc.close()
    return path


def test_sections_tables_margins_and_references(tmp_path: Path) -> None:
    document = chunk_pdf("t", _paper(tmp_path / "p.pdf"))
    by_text = {c.text: c for c in document.chunks}

    assert by_text[_BODY].location.section == "Abstract"
    bleu = next(c for c in document.chunks if c.text.startswith("The big model"))
    assert bleu.location.section == "3.2 Attention"
    assert bleu.location.page == 1

    evaluation = next(c for c in document.chunks if c.text.startswith("We evaluate"))
    assert evaluation.location.section == "4 Evaluation - Semantic Textual Similarity"
    assert not any(c.text.startswith("4 Evaluation") for c in document.chunks)

    table = next(c for c in document.chunks if "ConvS2S" in c.text)
    assert "Model BLEU Cost" in table.text and "Transformer big 28.4" in table.text
    assert "25.16" in table.text

    assert not any("arXiv" in c.text for c in document.chunks)
    assert not any(c.text == "1" for c in document.chunks)

    reference = next(c for c in document.chunks if "Smith" in c.text)
    assert reference.location.section == "References"
    appendix = next(c for c in document.chunks if "appendix" in c.text)
    assert appendix.location.section == "A Extended derivations"
    assert reference.chunk_id not in {c.chunk_id for c in select_rows(document)}


def test_chunk_ids_are_stable_and_ordered(tmp_path: Path) -> None:
    path = _paper(tmp_path / "p.pdf")

    first = chunk_pdf("t", path)
    second = chunk_pdf("t", path)

    assert first.chunks == second.chunks
    assert [c.chunk_id for c in first.chunks] == [
        f"t-r{i:03d}" for i in range(len(first.chunks))
    ]


def test_long_blocks_split_at_sentences(tmp_path: Path) -> None:
    sentence = "Each training step processed a batch of sentence pairs. "
    doc = fitz.open()
    page = doc.new_page()
    box = fitz.Rect(72, 72, 540, 760)
    page.insert_textbox(box, sentence * 40, fontsize=8)
    path = tmp_path / "long.pdf"
    doc.save(path)
    doc.close()

    chunks = chunk_pdf("long", path).chunks

    assert len(chunks) > 1
    assert all(len(c.text.split()) <= 220 for c in chunks)
    assert all(c.text.endswith(".") for c in chunks)
