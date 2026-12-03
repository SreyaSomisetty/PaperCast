"""The evaluation corpus: open-access papers listed in a manifest.

PDFs are downloaded into `data/corpus/` and never committed. Each manifest entry
records the file's SHA-256, so everyone evaluates the same bytes, and a
fingerprint of the chunks for each chunking. Gold-set labels name chunk ids, and
those ids shift whenever the chunker changes how it splits text, so a changed
fingerprint means the labels may point at the wrong passages.

Two chunkings are available. "reference" is the fixed evaluation chunker in
`services/evaluation/eval_chunker.py`, which the gold set uses. "parser" is the ingestion parser the
app uses, for inspecting what the app actually indexes.
"""
from __future__ import annotations

import hashlib
import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.core.config import BASE_DIR
from app.core.schemas import Document
from app.services import document_understanding
from app.services.evaluation import eval_chunker

Chunking = Literal["reference", "parser"]

DEFAULT_MANIFEST = BASE_DIR / "tests" / "fixtures" / "retrieval_papers.json"
DEFAULT_CORPUS_DIR = BASE_DIR / "data" / "corpus"


class Paper(BaseModel):
    document_id: str
    title: str
    url: str
    sha256: str | None = None
    fingerprints: dict[str, str] = {}  # chunking name to chunks fingerprint


class Manifest(BaseModel):
    papers: list[Paper]

    def get(self, document_id: str) -> Paper:
        for paper in self.papers:
            if paper.document_id == document_id:
                return paper
        known = ", ".join(p.document_id for p in self.papers)
        raise KeyError(f"{document_id} is not in the manifest (known: {known})")


def load_manifest(path: Path = DEFAULT_MANIFEST) -> Manifest:
    return Manifest.model_validate_json(path.read_text(encoding="utf-8"))


def save_manifest(manifest: Manifest, path: Path = DEFAULT_MANIFEST) -> None:
    text = json.dumps(manifest.model_dump(), indent=2) + "\n"
    path.write_text(text, encoding="utf-8")


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pdf_path(paper: Paper, corpus_dir: Path = DEFAULT_CORPUS_DIR) -> Path:
    return corpus_dir / f"{paper.document_id}.pdf"


def fetch(paper: Paper, corpus_dir: Path = DEFAULT_CORPUS_DIR) -> Path:
    """Download a paper if it is missing, and check it matches the manifest."""
    path = pdf_path(paper, corpus_dir)
    if not path.exists():
        corpus_dir.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(paper.url, headers={"User-Agent": "PaperCast"})
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
        if not data.startswith(b"%PDF-"):
            raise ValueError(f"{paper.url} did not return a PDF")
        path.write_bytes(data)
    if paper.sha256 and file_sha256(path) != paper.sha256:
        raise ValueError(
            f"{path} does not match the manifest checksum. Delete it to download "
            "it again, or update the manifest if the paper changed on purpose."
        )
    return path


def chunks_fingerprint(document: Document) -> str:
    h = hashlib.sha256()
    for chunk in document.chunks:
        for part in (chunk.chunk_id, chunk.location.section or "", chunk.text):
            h.update(part.encode())
            h.update(b"\x00")
    return h.hexdigest()


def chunk(document_id: str, path: Path, chunking: Chunking) -> Document:
    if chunking == "parser":
        return document_understanding.extract(document_id, path)
    return eval_chunker.chunk_pdf(document_id, path)


def load_document(
    paper: Paper,
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    chunking: Chunking = "reference",
) -> Document:
    return chunk(paper.document_id, fetch(paper, corpus_dir), chunking)


@dataclass(frozen=True)
class ResolvedDocument:
    document: Document
    paper: Paper | None  # None for a PDF given by path


def resolve(
    target: str,
    manifest_path: Path = DEFAULT_MANIFEST,
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    chunking: Chunking = "reference",
) -> ResolvedDocument:
    """Accept a manifest document_id or a path to any PDF."""
    path = Path(target)
    if path.suffix.lower() == ".pdf" and path.exists():
        document_id = "".join(c if c.isalnum() else "-" for c in path.stem.lower())
        return ResolvedDocument(chunk(document_id, path, chunking), paper=None)
    paper = load_manifest(manifest_path).get(target)
    return ResolvedDocument(load_document(paper, corpus_dir, chunking), paper=paper)
