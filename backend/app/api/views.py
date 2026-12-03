"""Adapters from internal pipeline objects to the frontend's API contract.

The frontend (and the design spec, Table 15) expects richer, differently-shaped
responses than the pipeline produces internally: documents carry a processing
status and stage, and an episode is an ``EpisodeView`` with a run status,
per-claim checks, and an audio manifest. These builders translate the backend's
``Document`` / ``Episode`` into those shapes.

Phase 1 is synchronous, so a document is ``ready`` as soon as the upload call
returns, and an episode is ``COMPLETED`` as soon as generation returns. Fields
the pipeline does not yet produce (per-turn audio timings, claim support scores,
sentence classification) are filled with safe defaults the frontend tolerates;
they become real as the generation and verification stages mature.
"""
from __future__ import annotations

from typing import Optional

from app.core.schemas import Document, Episode

# --- status / stage vocabularies the frontend expects --------------------- #
DOC_READY = "ready"
DOC_PROCESSING = "processing"
DOC_FAILED = "failed"

RUN_COMPLETED = "COMPLETED"
RUN_FAILED = "FAILED"


def document_summary(document: Document) -> dict:
    """Map a stored Document to the frontend's DocumentSummary shape.

    Because ingestion runs synchronously during upload, a document that exists
    in the store is already fully processed, so its status is ``ready``.
    """
    sections = {
        c.location.section for c in document.chunks if c.location.section
    }
    latest = {
        "episode_id": document.document_id,
        "status": RUN_COMPLETED,
        "error_code": None,
    }
    return {
        "document_id": document.document_id,
        "title": _title(document.filename),
        "pages": document.num_pages,
        "sections": len(sections) or None,
        "status": DOC_READY,
        "stage": None,
        "error_code": None,
        "passages_indexed": len(document.chunks) or None,
        "latest_episode": latest,
    }


def upload_accepted(document: Document) -> dict:
    """The response the client reads right after a successful upload.

    The client polls ``GET /documents/{id}`` until ready; since Phase 1 ingests
    synchronously, that first poll already returns ``ready``.
    """
    return {
        "document_id": document.document_id,
        "status": DOC_PROCESSING,
        "stage": "extract",
    }


def episode_accepted(document_id: str) -> dict:
    """The 202 body the client reads right after requesting an episode.

    The client then fetches ``GET /episodes/{id}``; Phase 1 generates
    synchronously, so the episode is already COMPLETED when it does.
    """
    return {"episode_id": document_id, "status": "PENDING"}


def episode_view(episode: Episode, document: Optional[Document]) -> dict:
    """Map an internal Episode to the frontend's EpisodeView shape.

    Turns the flat script segments into the expected per-segment/turn structure,
    the verification report into claim checks, and the audio segments into an
    audio manifest. Fields the pipeline does not yet produce are set to the
    nulls/empties the frontend's types already allow.
    """
    document_id = episode.document_id
    status = RUN_COMPLETED if episode.script.approved else RUN_FAILED

    plan = [
        {
            "item_id": f"item-{i}",
            "order": i,
            "topic": item.topic,
            "role": item.objective,
        }
        for i, item in enumerate(episode.script.plan.items)
    ]

    segments = [
        {
            "segment_id": seg.segment_id,
            "item_id": None,
            "turns": [
                {
                    "speaker": seg.speaker,
                    "sentences": [
                        {
                            "text": seg.text,
                            "kind": "claim" if seg.evidence_ids else "background",
                            "evidence_ids": seg.evidence_ids,
                        }
                    ],
                }
            ],
            "status": "APPROVED",
            "attempt": 1,
            "topic": "",
        }
        for seg in episode.script.segments
    ]

    checks = []
    if episode.verification:
        for c in episode.verification.checks:
            checks.append(
                {
                    "claim_id": c.segment_id,
                    "status": c.status.value,
                    "reason": c.explanation,
                    "hedged": c.status.value == "hedged",
                    "support_score": None,
                    "sentence_ref": {
                        "segment_id": c.segment_id,
                        "turn_index": 0,
                        "sentence_index": 0,
                    },
                }
            )

    audio = _audio_manifest(episode)

    return {
        "episode_id": document_id,
        "run_id": document_id,
        "status": status,
        "error_code": None,
        "profile": episode.script.plan.profile.value,
        "mode": episode.script.plan.mode.value,
        "format": "two_host",
        "document": document_summary(document) if document else None,
        "progress": {
            "items_total": len(plan),
            "items_done": len(plan),
            "current_item_id": None,
        },
        "plan": plan or None,
        "segments": segments,
        "script_version": (
            episode.render_metadata.script_version
            if episode.render_metadata
            else None
        ),
        "checks": checks,
        "evidence": {},  # claim-evidence endpoint serves these; see follow-ups
        "audio": audio,
        "rejected": [],
        "removed_claims": [],
        "updated_at": "",
    }


def _audio_manifest(episode: Episode) -> Optional[dict]:
    """Build the audio manifest, or None if nothing was rendered."""
    if not episode.audio_segments:
        return None
    start = 0
    segments = []
    for seg in episode.audio_segments:
        duration_ms = int(seg.duration_seconds * 1000)
        segments.append(
            {
                "segment_id": seg.segment_id,
                "url": seg.audio_url,
                "start_ms": start,
                "duration_ms": duration_ms,
                "turn_starts_ms": [start],
            }
        )
        start += duration_ms
    episode_url = (
        episode.render_metadata.episode_audio_url
        if episode.render_metadata
        else None
    )
    return {
        "episode_url": episode_url,
        "export_url": None,
        "duration_ms": start,
        "segments": segments,
    }


def _title(filename: str) -> str:
    return filename[:-4] if filename.lower().endswith(".pdf") else filename


def claim_evidence(claim_id: str) -> list[dict]:
    """Resolve a claim (script segment) to its cited evidence passages.

    Looks the segment up across stored episodes, finds the chunks it cited, and
    maps them to the frontend's ClaimEvidence shape. Retrieval scores are
    included where known; support score and bbox are not produced by the Phase 1
    stub verifier and come back null (the frontend's type allows that). An
    unknown claim returns an empty list rather than erroring, so the evidence
    panel simply shows nothing.
    """
    # Imported here to avoid a circular import at module load.
    from app.services import store

    for episode in _episodes_with_segment(store, claim_id):
        segment = next(
            (s for s in episode.script.segments if s.segment_id == claim_id), None
        )
        if segment is None:
            continue
        document = store.get_document(episode.document_id)
        chunks = {c.chunk_id: c for c in (document.chunks if document else [])}
        out: list[dict] = []
        for chunk_id in segment.evidence_ids:
            chunk = chunks.get(chunk_id)
            if chunk is None:
                continue
            out.append(
                {
                    "evidence": {
                        "chunk_id": chunk.chunk_id,
                        "text": chunk.text,
                        "score": 0.0,
                        "page": chunk.location.page or 0,
                        "section_id": chunk.location.section or "",
                        "document_id": episode.document_id,
                        "section_title": chunk.location.section,
                        "paragraph": chunk.location.paragraph,
                        "rank": None,
                        "dense_score": None,
                        "lexical_score": None,
                    },
                    "retrieval_score": 0.0,
                    "support_score": None,
                    "bbox": None,
                    "cited_span": None,
                }
            )
        return out
    return []


def _episodes_with_segment(store_module, claim_id: str):
    """Yield stored episodes (newest first) so a claim can be located.

    The segment id embeds no document id, so the lookup scans episodes. Phase 1
    corpora are small; a claim->episode index is a Phase 2 optimization.
    """
    for document in store_module.list_documents():
        episode = store_module.get_episode(document.document_id)
        if episode is not None:
            yield episode
