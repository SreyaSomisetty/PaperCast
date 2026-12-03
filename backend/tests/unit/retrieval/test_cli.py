"""The retrieval CLI, run on a small generated PDF with the fake embedder."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.core.config import get_retrieval_settings
from app.services import document_understanding, retrieval
from app.services.retrieval import cli, index_store
from app.services.retrieval.corpus import (
    chunks_fingerprint,
    file_sha256,
    load_document,
    load_manifest,
)
from tests.fixtures.pdfs import write_sample_paper


@pytest.fixture
def corpus(tmp_path: Path) -> dict[str, Path]:
    """A one-paper corpus whose PDF is already on disk, so nothing downloads."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    pdf = write_sample_paper(corpus_dir / "sample.pdf")
    manifest = tmp_path / "papers.json"
    manifest.write_text(json.dumps({"papers": [{
        "document_id": "sample",
        "title": "Sample paper",
        "url": "https://example.invalid/sample.pdf",
        "sha256": file_sha256(pdf),
    }]}))
    return {"dir": corpus_dir, "manifest": manifest, "pdf": pdf, "tmp": tmp_path}


def _run(corpus: dict[str, Path], *args: str) -> int:
    return cli.main(
        ["--manifest", str(corpus["manifest"]), "--corpus-dir", str(corpus["dir"]), *args]
    )


def _results_chunk(corpus: dict[str, Path]) -> str:
    paper = load_manifest(corpus["manifest"]).papers[0]
    document = load_document(paper, corpus["dir"])
    return next(c.chunk_id for c in document.chunks if "28.4" in c.text)


def _write_gold(corpus: dict[str, Path], verified: bool) -> Path:
    gold = corpus["tmp"] / "gold.jsonl"
    gold.write_text(json.dumps({
        "qid": "s-1",
        "document_id": "sample",
        "type": "claim",
        "query": "The model reached 28.4 BLEU on English-to-German.",
        "relevant": {_results_chunk(corpus): 2},
        "verified": verified,
    }) + "\n")
    return gold


def test_search_explains_scores(corpus, capsys) -> None:
    assert _run(corpus, "search", "sample", "28.4 BLEU", "--explain") == 0

    out = capsys.readouterr().out
    assert out.startswith("Model ready in")
    assert "28.4 BLEU" in out
    assert "dense" in out and "outcome" in out and "kept" in out


def test_search_accepts_a_pdf_path(corpus, capsys) -> None:
    assert _run(corpus, "search", str(corpus["pdf"]), "self-attention") == 0
    assert "passage(s)" in capsys.readouterr().out


def test_chunks_lists_matching_chunks(corpus, capsys) -> None:
    assert _run(corpus, "chunks", "sample", "--grep", "BLEU") == 0

    out = capsys.readouterr().out
    assert "28.4" in out
    assert "Self-attention" not in out


def test_inspect_reports_the_index_and_exclusions(corpus, capsys) -> None:
    assert _run(corpus, "--chunking", "parser", "inspect", "sample") == 0

    out = capsys.readouterr().out
    assert '"status": "ready"' in out
    assert "Excluded (1)" in out  # the References section


@pytest.mark.parametrize("command", [("search", "sample", "28.4 BLEU"), ("inspect", "sample")])
def test_eval_chunks_never_touch_the_live_index(corpus, command) -> None:
    """The evaluation chunker's ids must not reach the index the app serves.

    An index is keyed by document id, and a PDF given by path takes its id from
    the file name, so a debugging run can share an id with a live document.
    """
    live = document_understanding.extract("sample", corpus["pdf"])
    before = retrieval.build_index(live)

    assert _run(corpus, *command) == 0  # default chunking: the evaluation chunker

    assert retrieval.get_index_info("sample") == before
    indexed = {row.chunk_id for row in index_store.read("sample").rows}
    assert indexed <= {c.chunk_id for c in live.chunks}


def test_fetch_record_saves_the_fingerprint(corpus) -> None:
    assert _run(corpus, "fetch", "--record") == 0

    paper = load_manifest(corpus["manifest"]).papers[0]
    for chunking in ("reference", "parser"):
        assert paper.fingerprints[chunking] == chunks_fingerprint(
            load_document(paper, corpus["dir"], chunking)
        )


def test_fetch_rejects_a_changed_pdf(corpus) -> None:
    corpus["pdf"].write_bytes(corpus["pdf"].read_bytes() + b"\n%changed")

    with pytest.raises(ValueError, match="checksum"):
        _run(corpus, "fetch")


def test_eval_skips_unverified_labels_unless_asked(corpus, capsys) -> None:
    gold = _write_gold(corpus, verified=False)
    _run(corpus, "fetch", "--record")

    assert _run(corpus, "eval", "--gold", str(gold)) == 1
    assert "No verified queries" in capsys.readouterr().out

    assert _run(corpus, "eval", "--gold", str(gold), "--include-unverified") == 0
    out = capsys.readouterr().out
    assert "unverified (draft)" in out
    assert "overall" in out


def test_eval_refuses_labels_when_the_parser_output_changed(corpus, capsys) -> None:
    gold = _write_gold(corpus, verified=True)
    manifest = json.loads(corpus["manifest"].read_text())
    manifest["papers"][0]["fingerprints"] = {"reference": "stale"}
    corpus["manifest"].write_text(json.dumps(manifest))

    assert _run(corpus, "eval", "--gold", str(gold)) == 1
    assert "splits this paper differently" in capsys.readouterr().out


def test_eval_compares_configs_and_writes_json(corpus, capsys) -> None:
    gold = _write_gold(corpus, verified=True)
    _run(corpus, "fetch", "--record")
    report = corpus["tmp"] / "report.json"
    before = dict(os.environ)

    code = _run(corpus, "eval", "--gold", str(gold), "--ablation",
                "--compare", "dense_weight=0.5", "--json", str(report))

    assert code == 0
    out = capsys.readouterr().out
    for label in ("default", "embedding-only", "bm25-only", "rrf",
                  "no-section-title", "no-section-filter", "dense_weight=0.5"):
        assert f"== {label}" in out
    data = json.loads(report.read_text())
    assert data[0]["config"] == "default"
    assert data[0]["summary"][0]["recall"] == 1.0
    # Each config ran in its own settings and restored them afterwards.
    assert dict(os.environ) == before
    assert get_retrieval_settings().fusion == "weighted"


def test_unknown_config_is_reported(corpus) -> None:
    gold = _write_gold(corpus, verified=True)
    _run(corpus, "fetch", "--record")

    with pytest.raises(SystemExit, match="Unknown config"):
        _run(corpus, "eval", "--gold", str(gold), "--compare", "nonsense")


def test_review_writes_each_query_with_its_passages(corpus, capsys) -> None:
    gold = _write_gold(corpus, verified=False)
    out = corpus["tmp"] / "review.md"

    assert _run(corpus, "review", "--gold", str(gold), "--out", str(out)) == 0

    sheet = out.read_text()
    assert "## s-1 (claim, NOT VERIFIED)" in sheet
    assert "**Grade 2**" in sheet
    assert "28.4 BLEU" in sheet
