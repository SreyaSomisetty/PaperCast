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
    VerificationReport,
)
from app.services.verification_checks import (
    assess_claim,
    asserts_fact,
    atomic_claim_spans,
)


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
        evidence_text = " ".join(
            evidence_by_chunk[eid].text for eid in resolved
        ).strip()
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


def revise_unsupported(script: Script, report: VerificationReport) -> Script:
    """Hedge or drop segments whose claims did not pass verification.

    Stub: leaves the script unchanged but flips `approved` based on the report.
    """
    # TODO(owner): for each UNSUPPORTED/PARTIAL claim, request a revision from
    # the generator, re-verify, and hedge or drop after the retry budget.
    script.approved = report.all_supported
    return script
