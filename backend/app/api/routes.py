"""REST + WebSocket routes.

Thin HTTP layer over the orchestrator and services. Keeps no business logic of
its own. The WebSocket endpoint is a placeholder for the live listening session
(playback position + interruptions) described in the architecture.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse

from app.api import views
from app.core.config import get_settings
from app.core.schemas import (
    EpisodeRequest,
    QuestionAnswer,
    QuestionRequest,
)
from app.orchestration import pipeline
from app.services import adaptive_learning, document_understanding, retrieval, store
from app.services.document_understanding import CorruptPdfError

router = APIRouter()


def _reject_upload(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"code": code, "message": message}
    )


@router.post("/documents")
async def upload_document(file: UploadFile = File(...)) -> JSONResponse:
    """Accept a PDF, persist it, and extract its content (FR-E1, FR-E2).

    The browser checks files too, but the API must not rely on that. A damaged
    PDF that still starts with %PDF- can only be caught by the parser.

    Phase 1 ingests synchronously; the response uses the frontend's
    processing-status shape so its polling flow works (the first poll of
    GET /documents/{id} already returns ``ready``).
    """
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        return _reject_upload(400, "NOT_PDF", "PaperCast accepts PDF files only.")

    settings = get_settings()
    limit = settings.max_upload_mb * 1024 * 1024
    content = await file.read(limit + 1)
    if not content:
        return _reject_upload(400, "EMPTY_FILE", "This file is empty.")
    if len(content) > limit:
        return _reject_upload(
            413,
            "FILE_TOO_LARGE",
            f"This file is too large. The limit is {settings.max_upload_mb} MB.",
        )
    if not content.startswith(b"%PDF-"):
        return _reject_upload(400, "NOT_PDF", "PaperCast accepts PDF files only.")

    document_id = uuid.uuid4().hex[:12]
    dest = Path(settings.storage_dir) / f"{document_id}.pdf"
    dest.write_bytes(content)

    try:
        document = document_understanding.extract(document_id, dest)
    except CorruptPdfError:
        dest.unlink(missing_ok=True)
        return _reject_upload(
            400,
            "CORRUPT_PDF",
            "This PDF could not be read. The file may be damaged.",
        )

    retrieval.build_index(document)
    store.save_document(document)
    return JSONResponse(status_code=201, content=views.upload_accepted(document))


@router.get("/documents")
def list_documents() -> JSONResponse:
    """List all uploaded documents for the library screen (DocumentSummary[])."""
    docs = [views.document_summary(d) for d in store.list_documents()]
    return JSONResponse(content=docs)


@router.get("/documents/{document_id}")
def get_document(document_id: str) -> JSONResponse:
    """Return one document's processing status (DocumentSummary).

    The frontend polls this after upload. Because ingestion is synchronous, a
    document that exists is already ``ready``.
    """
    document = store.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Unknown document_id.")
    return JSONResponse(content=views.document_summary(document))


@router.post("/episodes")
def create_episode(req: EpisodeRequest) -> JSONResponse:
    """Generate an episode, then return the frontend's accepted shape.

    Phase 1 runs the pipeline synchronously here and persists the result; the
    frontend then fetches GET /episodes/{id}, which already returns a COMPLETED
    EpisodeView. Moving to a real background job (Celery) is Phase 2.
    """
    document = store.get_document(req.document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Unknown document_id.")

    episode = pipeline.run_episode(document, req.profile, req.mode)
    store.save_episode(episode)
    return JSONResponse(
        status_code=202, content=views.episode_accepted(req.document_id)
    )


@router.get("/episodes/{document_id}")
def get_episode(document_id: str) -> JSONResponse:
    """Return the full EpisodeView the listening screen consumes."""
    episode = store.get_episode(document_id)
    if episode is None:
        raise HTTPException(status_code=404, detail="No episode for this document.")
    document = store.get_document(document_id)
    return JSONResponse(content=views.episode_view(episode, document))


@router.get("/documents/{document_id}/pdf")
def get_document_pdf(document_id: str) -> FileResponse:
    """Serve the original uploaded PDF (for the 'open in PDF' link)."""
    document = store.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Unknown document_id.")
    pdf_path = Path(get_settings().storage_dir) / f"{document_id}.pdf"
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Source PDF not found.")
    return FileResponse(
        pdf_path, media_type="application/pdf", filename=f"{document_id}.pdf"
    )


@router.get("/episodes/{document_id}/export")
def export_episode(document_id: str) -> JSONResponse:
    """Export the episode's script, verification, and audio metadata.

    A reproducible package (FR-O2) in JSON form: everything the pipeline
    produced for this episode, so a run can be inspected or archived.
    """
    episode = store.get_episode(document_id)
    if episode is None:
        raise HTTPException(status_code=404, detail="No episode for this document.")
    return JSONResponse(content=episode.model_dump(mode="json"))


@router.get("/claims/{claim_id}/evidence")
def get_claim_evidence(claim_id: str) -> JSONResponse:
    """Return the evidence passages behind a claim (ClaimEvidence[]).

    `claim_id` is `segment_id#n` (as returned in the episode's checks) or a bare
    segment id. Returns the source passages the segment cited, with the scores
    retrieval produced. Support scores and bounding boxes
    are not produced by the Phase 1 stub verifier and come back null; the
    frontend's type allows that. A cited id that is missing from the stored
    document is a pipeline bug and returns a 500 (EVIDENCE_UNRESOLVED).
    """
    evidence = views.claim_evidence(claim_id)
    return JSONResponse(content=evidence)


@router.post("/questions", response_model=QuestionAnswer)
def ask_question(req: QuestionRequest) -> QuestionAnswer:
    """Answer a listener question with evidence (FR-D2 — desired)."""
    document = store.get_document(req.document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Unknown document_id.")
    return adaptive_learning.answer_question(document, req.question)


@router.websocket("/ws/session/{document_id}")
async def listening_session(websocket: WebSocket, document_id: str) -> None:
    """Live listening session: playback position + interruptions.

    TODO(owner, session layer): track playback position in Redis, stream
    answers to interruptions, and keep recent conversation context.
    """
    await websocket.accept()
    await websocket.send_json({"type": "connected", "document_id": document_id})
    try:
        while True:
            message = await websocket.receive_json()
            # Echo for now — real handler routes questions / seeks / mode changes.
            await websocket.send_json({"type": "echo", "payload": message})
    except Exception:
        # Client disconnected or sent a non-JSON frame; close quietly.
        return


@router.get("/health")
def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})
