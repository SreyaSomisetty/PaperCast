"""Sentence repair in revise_unsupported: replace or delete failed sentences."""
from __future__ import annotations

from app.core.schemas import (
    ClaimStatus,
    EpisodePlan,
    EvidencePassage,
    ExplanationMode,
    ListenerProfile,
    Script,
    ScriptSegment,
)
from app.orchestration import pipeline
from app.services import verification


def _script(text: str, evidence_ids: list[str], segment_id: str = "seg-0") -> Script:
    return Script(
        document_id="doc",
        plan=EpisodePlan(
            document_id="doc",
            profile=ListenerProfile.STUDENT,
            mode=ExplanationMode.QUICK_BRIEF,
        ),
        segments=[
            ScriptSegment(
                segment_id=segment_id,
                speaker="host_b",
                text=text,
                evidence_ids=evidence_ids,
            )
        ],
    )


def _evidence(text: str, chunk_id: str = "c1") -> dict[str, EvidencePassage]:
    return {
        chunk_id: EvidencePassage(
            document_id="doc",
            chunk_id=chunk_id,
            text=text,
            score=1.0,
        )
    }


def _revise(script: Script, evidence: dict[str, EvidencePassage]) -> Script:
    report = verification.verify_script(script, evidence)
    return verification.revise_unsupported(script, report, evidence)


def test_number_mismatch_is_replaced_by_the_passage_sentence() -> None:
    passage = "The model reached 28.4 BLEU on English-to-German translation."
    script = _script(
        "The model reached 32.1 BLEU on English-to-German translation.", ["c1"]
    )
    evidence = _evidence(passage)

    revised = _revise(script, evidence)

    assert revised.segments[0].text == passage
    assert revised.segments[0].evidence_ids == ["c1"]
    after = verification.verify_script(revised, evidence)
    assert [c.status for c in after.checks] == [ClaimStatus.SUPPORTED]


def test_failed_sentence_with_no_matching_quote_is_deleted() -> None:
    passage = "The model reached 28.4 BLEU."
    script = _script(
        "The model reached 32.1 BLEU. Training took three weeks.", ["c1"]
    )
    evidence = _evidence(passage)

    revised = _revise(script, evidence)

    # The number is repaired from the passage; "Training" is an unknown name
    # with no matching passage sentence, so that sentence is deleted.
    assert revised.segments[0].text == passage


def test_uncited_factual_sentence_is_deleted_and_question_kept() -> None:
    script = _script(
        "Hello there. The model reached 28.4 BLEU. What did it reach?", []
    )

    revised = _revise(script, {})

    assert revised.segments[0].text == "Hello there. What did it reach?"


def test_partial_sentence_is_deleted_and_passed_sentence_kept() -> None:
    passage = "The model reached about 28.4 BLEU. The model is small."
    script = _script(
        "The model reached exactly 28.4 BLEU. The model is small.", ["c1"]
    )
    evidence = _evidence(passage)

    revised = _revise(script, evidence)

    assert revised.segments[0].text == "The model is small."


def test_segment_left_with_no_text_keeps_its_text() -> None:
    """Nothing survives, so the orchestrator's hedge/drop pass decides it."""
    original = "The model reached exactly 28.4 BLEU."
    script = _script(original, ["c1"])
    evidence = _evidence("The model reached about 28.4 BLEU.")

    revised = _revise(script, evidence)

    assert revised.segments[0].text == original


def test_revise_does_not_set_approval() -> None:
    script = _script("The model reached 32.1 BLEU.", ["c1"])
    evidence = _evidence("The model reached 28.4 BLEU.")

    revised = _revise(script, evidence)

    assert revised.approved is False


def test_stale_check_leaves_its_sentence_alone() -> None:
    from app.core.schemas import ClaimCheck, VerificationReport

    original = "The model reached 28.4 BLEU."
    script = _script(original, ["c1"])
    stale = VerificationReport(
        document_id="doc",
        checks=[
            ClaimCheck(
                segment_id="seg-0",
                claim="Something else entirely.",
                status=ClaimStatus.UNSUPPORTED,
                evidence_ids=["c1"],
                sentence_index=0,
            )
        ],
    )

    revised = verification.revise_unsupported(
        script, stale, _evidence("The model reached 28.4 BLEU.")
    )

    assert revised.segments[0].text == original


def test_without_evidence_argument_the_call_still_works() -> None:
    script = _script("The model reached 28.4 BLEU.", [])
    report = verification.verify_script(script, {})

    revised = verification.revise_unsupported(script, report)

    assert isinstance(revised, Script)


def test_retry_loop_repairs_a_number_and_approves() -> None:
    """Through the orchestrator's retry loop, a repaired script passes without
    the hedge/drop pass."""
    passage = "The model reached 28.4 BLEU on English-to-German translation."
    script = _script(
        "The model reached 32.1 BLEU on English-to-German translation.", ["c1"]
    )
    evidence = _evidence(passage)
    report = verification.verify_script(script, evidence)
    assert not report.all_supported

    revised, final_report = pipeline._retry_until_approved(script, report, evidence)

    assert final_report.all_supported
    assert "28.4" in revised.segments[0].text
    assert "32.1" not in revised.segments[0].text
