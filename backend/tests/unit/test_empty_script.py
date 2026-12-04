"""An approved script with no segments is never reported as a finished episode."""
from __future__ import annotations

from app.api import views
from app.core.schemas import (
    ClaimCheck,
    ClaimStatus,
    Episode,
    EpisodePlan,
    ExplanationMode,
    ListenerProfile,
    Script,
    ScriptSegment,
    VerificationReport,
)
from app.orchestration import pipeline


def _plan() -> EpisodePlan:
    return EpisodePlan(
        document_id="doc",
        profile=ListenerProfile.STUDENT,
        mode=ExplanationMode.QUICK_BRIEF,
    )


def _episode(segments: list[ScriptSegment], approved: bool) -> Episode:
    script = Script(
        document_id="doc",
        plan=_plan(),
        segments=segments,
        approved=approved,
    )
    return Episode(
        document_id="doc",
        script=script,
        verification=VerificationReport(document_id="doc", checks=[]),
    )


def test_empty_report_with_no_segments_is_not_approvable() -> None:
    script = Script(document_id="doc", plan=_plan(), segments=[])
    report = VerificationReport(document_id="doc", checks=[])

    assert report.all_supported  # vacuously true, which is the trap
    assert not pipeline._is_approvable(script, report)


def test_segments_with_fit_claims_are_approvable() -> None:
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 32.1 BLEU.",
        evidence_ids=["c1"],
    )
    script = Script(document_id="doc", plan=_plan(), segments=[seg])
    report = VerificationReport(
        document_id="doc",
        checks=[
            ClaimCheck(
                segment_id="seg-0",
                claim="The model reached 32.1 BLEU.",
                status=ClaimStatus.SUPPORTED,
            )
        ],
    )

    assert pipeline._is_approvable(script, report)


def test_approved_script_with_no_segments_is_a_failed_episode() -> None:
    # Covers rows stored before this fix, which still say approved=True.
    view = views.episode_view(_episode([], approved=True), None)

    assert view["status"] == "FAILED"
    assert view["error_code"] == "NOTHING_APPROVED"
    assert view["segments"] == []


def test_playable_episode_is_completed() -> None:
    seg = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 32.1 BLEU.",
        evidence_ids=["c1"],
    )
    view = views.episode_view(_episode([seg], approved=True), None)

    assert view["status"] == "COMPLETED"
    assert view["error_code"] is None
