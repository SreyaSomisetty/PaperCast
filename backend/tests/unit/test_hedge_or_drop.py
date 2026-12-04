"""The final hedge/drop pass handles every unfit claim in a segment."""
from __future__ import annotations

from app.core.schemas import (
    ClaimCheck,
    ClaimStatus,
    EpisodePlan,
    ExplanationMode,
    ListenerProfile,
    Script,
    ScriptSegment,
    VerificationReport,
)
from app.orchestration import pipeline
from app.services.verification_checks import split_sentences


def _script(*segments: ScriptSegment) -> Script:
    return Script(
        document_id="doc",
        plan=EpisodePlan(
            document_id="doc",
            profile=ListenerProfile.STUDENT,
            mode=ExplanationMode.QUICK_BRIEF,
        ),
        segments=list(segments),
    )


def _check(segment_id: str, claim: str, status: ClaimStatus) -> ClaimCheck:
    return ClaimCheck(segment_id=segment_id, claim=claim, status=status)


def test_every_unfit_claim_in_a_cited_segment_is_hedged() -> None:
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 32.1 BLEU. It also cut training cost in half.",
        evidence_ids=["c1"],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            _check("seg-0", "The model reached 32.1 BLEU.", ClaimStatus.UNSUPPORTED),
            _check("seg-0", "It also cut training cost in half.", ClaimStatus.PARTIAL),
        ],
    )

    revised_script, revised_report = pipeline._hedge_or_drop(_script(seg), report)

    assert [c.status for c in revised_report.checks] == [
        ClaimStatus.HEDGED,
        ClaimStatus.HEDGED,
    ]
    assert revised_report.all_supported
    assert revised_script.approved
    assert revised_script.segments[0].text.startswith("The paper appears to suggest that")


def test_mixed_segment_hedges_only_the_unfit_claims() -> None:
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 28.4 BLEU. The model reached 32.1 BLEU.",
        evidence_ids=["c1"],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            _check("seg-0", "The model reached 28.4 BLEU.", ClaimStatus.SUPPORTED),
            _check("seg-0", "The model reached 32.1 BLEU.", ClaimStatus.UNSUPPORTED),
        ],
    )

    _, revised_report = pipeline._hedge_or_drop(_script(seg), report)

    assert [c.status for c in revised_report.checks] == [
        ClaimStatus.SUPPORTED,
        ClaimStatus.HEDGED,
    ]
    assert revised_report.all_supported


def test_every_unfit_claim_in_an_uncited_segment_is_dropped() -> None:
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 32.1 BLEU. Training took three weeks.",
        evidence_ids=[],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            _check("seg-0", "The model reached 32.1 BLEU.", ClaimStatus.UNSUPPORTED),
            _check("seg-0", "Training took three weeks.", ClaimStatus.UNSUPPORTED),
        ],
    )

    revised_script, revised_report = pipeline._hedge_or_drop(_script(seg), report)

    assert revised_script.segments == []
    assert revised_report.checks == []
    assert revised_report.all_supported
    # Nothing is left to play, so the script must not be approved.
    assert not revised_script.approved


def test_hedging_keeps_sentence_positions() -> None:
    """A check's sentence index must still point at its sentence after hedging.

    The first sentence is rewritten with a hedge prefix, so the split must give
    the same sentences before and after. "Fig." must not start a new sentence.
    """
    text = (
        "Fig. 2 shows the model reached 32.1 BLEU. Training took three weeks. "
        "Did it converge?"
    )
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text=text,
        evidence_ids=["c1"],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            _check("seg-0", "Fig. 2 shows the model reached 32.1 BLEU.", ClaimStatus.UNSUPPORTED),
        ],
    )
    report.checks[0].sentence_index = 0

    revised_script, _ = pipeline._hedge_or_drop(_script(seg), report)

    before = split_sentences(text)
    after = split_sentences(revised_script.segments[0].text)
    assert len(after) == len(before) == 3
    assert after[1] == before[1]


def test_unfit_claim_in_one_segment_does_not_touch_another() -> None:
    cited = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 32.1 BLEU.",
        evidence_ids=["c1"],
    )
    clean = ScriptSegment(
        segment_id="seg-1",
        speaker="host_a",
        text="The model reached 28.4 BLEU.",
        evidence_ids=["c1"],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            _check("seg-0", "The model reached 32.1 BLEU.", ClaimStatus.UNSUPPORTED),
            _check("seg-1", "The model reached 28.4 BLEU.", ClaimStatus.SUPPORTED),
        ],
    )

    revised_script, revised_report = pipeline._hedge_or_drop(
        _script(cited, clean), report
    )

    assert revised_script.segments[1].text == "The model reached 28.4 BLEU."
    assert [c.status for c in revised_report.checks] == [
        ClaimStatus.HEDGED,
        ClaimStatus.SUPPORTED,
    ]
