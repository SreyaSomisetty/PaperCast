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

from app.core.schemas import ClaimCheck, Document, Episode, ScriptSegment
from app.services.verification_checks import split_sentences


class UnresolvedEvidenceError(Exception):
    """A segment cites evidence ids the stored document does not contain.

    Evidence ids must be the parser's chunk ids. If one does not resolve, the
    claim was checked against text the UI cannot show, so this is a pipeline
    bug and must not look like "this claim has no evidence".
    """

    def __init__(self, segment_id: str, document_id: str, missing: list[str]) -> None:
        self.segment_id = segment_id
        self.document_id = document_id
        self.missing = missing
        super().__init__(
            f"segment {segment_id} of document {document_id} cites evidence ids "
            f"that are not in the stored document: {missing}"
        )

# --- status / stage vocabularies the frontend expects --------------------- #
DOC_READY = "ready"
DOC_PROCESSING = "processing"
DOC_FAILED = "failed"

RUN_COMPLETED = "COMPLETED"
RUN_FAILED = "FAILED"
ERROR_NOTHING_APPROVED = "NOTHING_APPROVED"  # frontend: "could not verify enough"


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
    # An approved script with no segments has nothing to play. Older stored
    # episodes may still carry approved=True, so check the segments here too.
    playable = episode.script.approved and bool(episode.script.segments)
    status = RUN_COMPLETED if playable else RUN_FAILED
    error_code = None if playable else ERROR_NOTHING_APPROVED
    cited_ids = {
        chunk_id
        for segment in episode.script.segments
        for chunk_id in segment.evidence_ids
    }
    chunks_by_id = (
        {chunk.chunk_id: chunk for chunk in document.chunks}
        if document is not None
        else {}
    )
    evidence = {
        chunk_id: {
            "chunk_id": chunk.chunk_id,
            "text": chunk.text,
            "score": 0.0,
            "page": chunk.location.page or 0,
            "section_id": chunk.location.section_id or "",
            "section_title": chunk.location.section,
            "paragraph": chunk.location.paragraph,
            "document_id": document_id,
        }
        for chunk_id in cited_ids
        if (chunk := chunks_by_id.get(chunk_id)) is not None
    }

    plan = [
        {
            "item_id": f"item-{i}",
            "order": i,
            "topic": item.topic,
            "role": item.objective,
        }
        for i, item in enumerate(episode.script.plan.items)
    ]

    # Each claim check lands on its own sentence, so every claim gets its own
    # badge. Checks are keyed by (segment_id, sentence index).
    checks_at: dict[tuple[str, int], ClaimCheck] = {}
    checks = []
    if episode.verification:
        segments_by_id = {s.segment_id: s for s in episode.script.segments}
        # A segment can produce several claim checks, so the claim id is the
        # segment id plus the check's position within that segment.
        position: dict[str, int] = {}
        for c in episode.verification.checks:
            seg = segments_by_id.get(c.segment_id)
            if seg is None:
                continue
            index = _sentence_index(c, seg, checks_at)
            if index is None:
                continue  # the script has no sentence this check belongs to
            ordinal = position.get(c.segment_id, 0)
            position[c.segment_id] = ordinal + 1
            checks_at.setdefault((c.segment_id, index), c)
            checks.append(
                {
                    "claim_id": claim_id_for(c.segment_id, ordinal),
                    "status": c.status.value,
                    "reason": c.explanation,
                    "hedged": c.status.value == "hedged",
                    "support_score": None,
                    "sentence_ref": {
                        "segment_id": c.segment_id,
                        "turn_index": 0,
                        "sentence_index": index,
                    },
                }
            )

    segments = [
        {
            "segment_id": seg.segment_id,
            "item_id": None,
            "turns": [
                {
                    "speaker": seg.speaker,
                    "sentences": _sentences(seg, checks_at),
                }
            ],
            "status": "APPROVED",
            "attempt": 1,
            "topic": "",
        }
        for seg in episode.script.segments
    ]

    audio = _audio_manifest(episode)

    return {
        "episode_id": document_id,
        "run_id": document_id,
        "status": status,
        "error_code": error_code,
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
        "evidence": evidence,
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


# Separates a segment id from a claim's position within that segment.
_CLAIM_SEPARATOR = "#"


def claim_id_for(segment_id: str, index: int) -> str:
    """Build the unique id for the `index`-th claim check of a segment."""
    return f"{segment_id}{_CLAIM_SEPARATOR}{index}"


def _sentence_index(
    check: ClaimCheck,
    seg: ScriptSegment,
    taken: dict[tuple[str, int], ClaimCheck],
) -> Optional[int]:
    """Return the sentence index a check belongs to, or None if there is none.

    A check made after `sentence_index` existed carries its index. An older
    check is matched to a sentence by its claim text, taking the first sentence
    not already claimed. It is never placed on a sentence by position, because
    verification skips questions, so position can be wrong.
    """
    if check.sentence_index is not None:
        return check.sentence_index
    claim = _comparable(check.claim)
    for index, sentence in enumerate(split_sentences(seg.text)):
        if (seg.segment_id, index) in taken:
            continue
        text = _comparable(sentence)
        # A hedged sentence is the hedge prefix plus the claim with its first
        # letter lowercased, so an older claim can match at the end of the text.
        if text == claim or text.endswith(" " + claim):
            return index
    return None


def _comparable(text: str) -> str:
    return " ".join(text.split()).lower()


def _sentences(seg: ScriptSegment, checks_at: dict[tuple[str, int], ClaimCheck]) -> list[dict]:
    """Split a segment into sentences; a sentence with a check is a claim.

    Sentences use the same split as verification, so a check's sentence index
    points at the sentence it was made for. A sentence with no check is
    background, even in a cited segment (for example a question).
    """
    sentences = []
    for index, text in enumerate(split_sentences(seg.text)):
        check = checks_at.get((seg.segment_id, index))
        sentences.append(
            {
                "text": text,
                "kind": "claim" if check is not None else "background",
                "evidence_ids": seg.evidence_ids if check is not None else [],
            }
        )
    return sentences


def claim_evidence(claim_id: str) -> list[dict]:
    """Resolve a claim to its cited evidence passages.

    Accepts a claim id from `claim_id_for` (`segment#n`) or a bare segment id.
    Looks the segment up across stored episodes, finds the chunks it cited, and
    maps them to the frontend's ClaimEvidence shape. Retrieval scores are
    included where known; support score and bbox are not produced by the Phase 1
    stub verifier and come back null (the frontend's type allows that). An
    unknown claim returns an empty list rather than erroring, so the evidence
    panel simply shows nothing. A known claim that cites an id missing from the
    stored document raises `UnresolvedEvidenceError` instead of dropping the id.
    """
    # Imported here to avoid a circular import at module load.
    from app.services import store

    segment_id = claim_id.split(_CLAIM_SEPARATOR, 1)[0]
    for episode in _episodes_with_segment(store, segment_id):
        segment = next(
            (s for s in episode.script.segments if s.segment_id == segment_id), None
        )
        if segment is None:
            continue
        document = store.get_document(episode.document_id)
        chunks = {c.chunk_id: c for c in (document.chunks if document else [])}
        missing = [cid for cid in segment.evidence_ids if cid not in chunks]
        if missing:
            raise UnresolvedEvidenceError(segment_id, episode.document_id, missing)
        out: list[dict] = []
        for chunk_id in segment.evidence_ids:
            chunk = chunks[chunk_id]
            out.append(
                {
                    "evidence": {
                        "chunk_id": chunk.chunk_id,
                        "text": chunk.text,
                        "score": 0.0,
                        "page": chunk.location.page or 0,
                        "section_id": chunk.location.section_id or "",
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
