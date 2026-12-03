"""The parser's chunk is the only evidence unit in the live pipeline.

An evidence id must mean the same thing in ingestion, retrieval, generation and
verification. `eval_chunker` makes its own chunks for the retrieval gold set; its
ids are not in the stored document, so the UI could not link a claim checked
against one back to the paper.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.core.config import BASE_DIR, Settings
from app.main import app
from app.services import store
from app.services.evaluation import eval_chunker
from tests.fixtures.pdfs import sample_pdf_bytes, write_sample_paper

_APP = BASE_DIR / "app"

# The only modules that may import the evaluation chunker, directly or through
# `corpus`, which wraps it. Everything else is the live pipeline.
_EVAL_ONLY = {
    "app/services/evaluation/eval_chunker.py",
    "app/services/retrieval/corpus.py",
    "app/services/retrieval/cli.py",
}
_EVAL_ID = re.compile(r"-r\d{3}$")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_only_evaluation_tooling_imports_the_evaluation_chunker() -> None:
    offenders = []
    for path in _APP.rglob("*.py"):
        relative = path.relative_to(BASE_DIR).as_posix()
        if relative in _EVAL_ONLY:
            continue
        used = _imports(path)
        if any(
            name.endswith(("evaluation.eval_chunker", "retrieval.corpus"))
            for name in used
        ):
            offenders.append(relative)
    assert offenders == []


def test_evaluation_chunk_ids_cannot_be_mistaken_for_parser_ids(tmp_path: Path) -> None:
    from app.services import document_understanding

    pdf = write_sample_paper(tmp_path / "paper.pdf")
    reference = eval_chunker.chunk_pdf("doc", pdf)
    parsed = document_understanding.extract("doc", pdf)

    assert all(_EVAL_ID.search(c.chunk_id) for c in reference.chunks)
    assert not any(_EVAL_ID.search(c.chunk_id) for c in parsed.chunks)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings = Settings(storage_dir=tmp_path, data_dir=tmp_path)
    monkeypatch.setattr(routes, "get_settings", lambda: settings)
    return TestClient(app, raise_server_exceptions=False)


def test_every_evidence_id_resolves_to_a_stored_parser_chunk(client: TestClient) -> None:
    upload = client.post(
        "/api/documents",
        files={"file": ("paper.pdf", sample_pdf_bytes(), "application/pdf")},
    )
    document_id = upload.json()["document_id"]
    assert client.post("/api/episodes", json={"document_id": document_id}).status_code == 202

    document = store.get_document(document_id)
    chunk_ids = {c.chunk_id for c in document.chunks}
    episode = client.get(f"/api/episodes/{document_id}/export").json()

    # Generation: every cited id is a chunk of the stored document.
    segments = episode["script"]["segments"]
    cited = {eid for seg in segments for eid in seg["evidence_ids"]}
    assert cited, "the sample paper should give the script something to cite"
    assert cited <= chunk_ids

    # Verification: every claim was checked against such a chunk.
    checked = {eid for c in episode["verification"]["checks"] for eid in c["evidence_ids"]}
    assert checked <= chunk_ids

    # Nothing from the evaluation chunker.
    assert not any(_EVAL_ID.search(eid) for eid in cited | checked)

    # The UI: each cited segment links back to the passages it was checked against.
    for seg in segments:
        if seg["evidence_ids"]:
            linked = client.get(f"/api/claims/{seg['segment_id']}/evidence").json()
            assert {e["evidence"]["chunk_id"] for e in linked} == set(seg["evidence_ids"])
