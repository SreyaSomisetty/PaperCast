"""Integrity Verification service (FR-E6, FR-E7).

Splits the script into claims and checks each against source evidence — numbers,
names, negation, and qualifiers. Unsupported or overconfident claims are revised,
hedged, or dropped before audio.

Deterministic checks run first. The NLI model judges a claim that is not a
quote of its evidence. An LLM judge is not called yet.
"""
from __future__ import annotations

from app.core.schemas import (
    ClaimCheck,
    ClaimStatus,
    EvidencePassage,
    Script,
    ScriptSegment,
    VerificationReport,
)
from app.services.verification_checks import (
    assess_claim,
    asserts_fact,
    atomic_claim_spans,
    atomic_claims,
    content_words,
    mismatch_kind,
    reported_clause,
    sentences_match,
    split_sentences,
)

# Statuses that mark a sentence for repair.
_FAILED = (ClaimStatus.UNSUPPORTED, ClaimStatus.PARTIAL)

# A passage sentence must share at least this many content words with the claim
# to replace it.
_MIN_SHARED_WORDS = 2


def verify_script(
    script: Script,
    evidence_by_chunk: dict[str, EvidencePassage],
) -> VerificationReport:
    """Check every substantive claim in the script against its cited evidence.

    Each assertive sentence becomes one claim and inherits the segment's
    evidence ids. Cited ids missing from `evidence_by_chunk` are ignored. A
    claim with no usable evidence is unsupported. Segments that only connect
    the dialogue and cite nothing produce no check. A claim that quotes its
    evidence is supported. Otherwise the NLI model scores the passage against
    the claim.
    """
    checks: list[ClaimCheck] = []
    for seg in script.segments:
        resolved = [eid for eid in seg.evidence_ids if eid in evidence_by_chunk]
        evidence_text = _evidence_text(resolved, evidence_by_chunk)
        sentences = atomic_claim_spans(seg.text)
        if not resolved or not evidence_text:
            for index, sentence in sentences:
                if not asserts_fact(sentence):
                    continue
                checks.append(
                    ClaimCheck(
                        segment_id=seg.segment_id,
                        claim=sentence,
                        status=ClaimStatus.UNSUPPORTED,
                        explanation="No cited evidence for this claim.",
                        evidence_ids=[],
                        sentence_index=index,
                    )
                )
            continue

        for index, sentence in sentences:
            status, explanation = assess_claim(sentence, evidence_text)
            checks.append(
                ClaimCheck(
                    segment_id=seg.segment_id,
                    claim=sentence,
                    status=status,
                    explanation=explanation,
                    evidence_ids=resolved,
                    sentence_index=index,
                )
            )
    return VerificationReport(document_id=script.document_id, checks=checks)


def revise_unsupported(
    script: Script,
    report: VerificationReport,
    evidence_by_chunk: dict[str, EvidencePassage] | None = None,
) -> Script:
    """Repair the sentences that failed verification, returning a revised script.

    Each failed sentence is found through its check's `sentence_index`:
    - If its number or name is not in the cited passage, it is replaced by the
      passage sentence that best matches it. That sentence must be a supported
      quote and share enough content words with the claim.
    - Otherwise, or when no such passage sentence exists, it is deleted.

    Sentences that passed are unchanged. A segment that would be left with no
    text keeps its original text, so the orchestrator's hedge/drop pass decides
    it. Approval is not set here. The caller re-verifies the revised script.
    """
    evidence = evidence_by_chunk or {}
    failed_by_segment: dict[str, dict[int, ClaimCheck]] = {}
    for check in report.checks:
        if check.status in _FAILED and check.sentence_index is not None:
            failed_by_segment.setdefault(check.segment_id, {}).setdefault(
                check.sentence_index, check
            )
    if not failed_by_segment:
        return script

    segments = [
        _repair_segment(seg, failed_by_segment[seg.segment_id], evidence)
        if seg.segment_id in failed_by_segment
        else seg
        for seg in script.segments
    ]
    return script.model_copy(update={"segments": segments})


def _repair_segment(
    seg: ScriptSegment,
    failed: dict[int, ClaimCheck],
    evidence_by_chunk: dict[str, EvidencePassage],
) -> ScriptSegment:
    sentences = split_sentences(seg.text)
    evidence_text = _evidence_text(
        [eid for eid in seg.evidence_ids if eid in evidence_by_chunk],
        evidence_by_chunk,
    )
    kept: list[str] = []
    for index, sentence in enumerate(sentences):
        check = failed.get(index)
        # A check whose claim is not this sentence is stale. Leave the sentence
        # alone rather than edit the wrong one.
        if check is None or not sentences_match(sentence, check.claim):
            kept.append(sentence)
            continue
        replacement = _quoted_replacement(check.claim, evidence_text, sentences)
        if replacement is not None:
            kept.append(replacement)

    if not kept:
        return seg
    return seg.model_copy(update={"text": " ".join(kept)})


def _quoted_replacement(
    claim: str,
    evidence_text: str,
    script_sentences: list[str],
) -> str | None:
    """Return a passage sentence that can stand in for a failed claim, or None.

    Only a number or name mismatch is repaired this way. Other failures are
    deleted by the caller.
    """
    if not evidence_text or mismatch_kind(claim, evidence_text) is None:
        return None

    wanted = content_words(reported_clause(claim))
    best: str | None = None
    best_shared = _MIN_SHARED_WORDS - 1
    for candidate in atomic_claims(evidence_text):
        if any(sentences_match(candidate, s) for s in script_sentences):
            continue
        status, _explanation = assess_claim(candidate, evidence_text)
        if status != ClaimStatus.SUPPORTED:
            continue
        shared = len(wanted & content_words(candidate))
        if shared > best_shared:
            best, best_shared = candidate, shared
    return best


def _evidence_text(
    resolved_ids: list[str],
    evidence_by_chunk: dict[str, EvidencePassage],
) -> str:
    return " ".join(evidence_by_chunk[eid].text for eid in resolved_ids).strip()
