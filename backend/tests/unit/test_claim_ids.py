"""Claim ids in the episode view are unique per check, and resolve to evidence."""
from __future__ import annotations

import pytest

from app.api import views
from app.core.schemas import (
    ClaimCheck,
    ClaimStatus,
    Document,
    DocumentChunk,
    Episode,
    EpisodePlan,
    ExplanationMode,
    ListenerProfile,
    Script,
    ScriptSegment,
    SourceLocation,
    VerificationReport,
)
from app.services import store


def _episode() -> Episode:
    segments = [
        ScriptSegment(
            segment_id="seg-0",
            speaker="host_b",
            text="The model reached 32.1 BLEU. Training took three weeks.",
            evidence_ids=["c1"],
        ),
        ScriptSegment(
            segment_id="seg-1",
            speaker="host_a",
            text="The model reached 28.4 BLEU.",
            evidence_ids=["c1"],
        ),
    ]
    script = Script(
        document_id="doc",
        plan=EpisodePlan(
            document_id="doc",
            profile=ListenerProfile.STUDENT,
            mode=ExplanationMode.QUICK_BRIEF,
        ),
        segments=segments,
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            ClaimCheck(
                segment_id="seg-0",
                claim="The model reached 32.1 BLEU.",
                status=ClaimStatus.HEDGED,
                evidence_ids=["c1"],
            ),
            ClaimCheck(
                segment_id="seg-0",
                claim="Training took three weeks.",
                status=ClaimStatus.HEDGED,
                evidence_ids=["c1"],
            ),
            ClaimCheck(
                segment_id="seg-1",
                claim="The model reached 28.4 BLEU.",
                status=ClaimStatus.SUPPORTED,
                evidence_ids=["c1"],
            ),
        ],
    )
    return Episode(document_id="doc", script=script, verification=report)


def test_claim_ids_are_unique_across_checks_in_a_segment() -> None:
    view = views.episode_view(_episode(), None)

    ids = [c["claim_id"] for c in view["checks"]]
    assert ids == ["seg-0#0", "seg-0#1", "seg-1#0"]
    assert len(set(ids)) == len(ids)


def test_claim_id_helper_matches_episode_view() -> None:
    assert views.claim_id_for("seg-0", 1) == "seg-0#1"


def _sentence_episode() -> Episode:
    segment = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="What did it reach? The model reached 32.1 BLEU. Training took three weeks.",
        evidence_ids=["c1"],
    )
    script = Script(
        document_id="doc",
        plan=EpisodePlan(
            document_id="doc",
            profile=ListenerProfile.STUDENT,
            mode=ExplanationMode.QUICK_BRIEF,
        ),
        segments=[segment],
    )
    report = VerificationReport(
        document_id="doc",
        checks=[
            ClaimCheck(
                segment_id="seg-0",
                claim="The model reached 32.1 BLEU.",
                status=ClaimStatus.HEDGED,
                evidence_ids=["c1"],
                sentence_index=1,
            ),
            ClaimCheck(
                segment_id="seg-0",
                claim="Training took three weeks.",
                status=ClaimStatus.SUPPORTED,
                evidence_ids=["c1"],
                sentence_index=2,
            ),
        ],
    )
    return Episode(document_id="doc", script=script, verification=report)


def test_episode_view_includes_cited_document_evidence() -> None:
    document = Document(
        document_id="doc",
        filename="paper.pdf",
        chunks=[
            DocumentChunk(
                chunk_id="c1",
                text="The model reached 32.1 BLEU.",
                location=SourceLocation(page=4, section="Results", paragraph=2),
            ),
            DocumentChunk(chunk_id="unused", text="Not cited."),
        ],
    )

    view = views.episode_view(_sentence_episode(), document)

    assert set(view["evidence"]) == {"c1"}
    assert view["evidence"]["c1"]["text"] == "The model reached 32.1 BLEU."
    assert view["evidence"]["c1"]["page"] == 4


def test_each_sentence_is_its_own_entry_with_its_own_badge() -> None:
    view = views.episode_view(_sentence_episode(), None)

    sentences = view["segments"][0]["turns"][0]["sentences"]
    assert [(s["text"], s["kind"]) for s in sentences] == [
        ("What did it reach?", "background"),
        ("The model reached 32.1 BLEU.", "claim"),
        ("Training took three weeks.", "claim"),
    ]
    refs = [c["sentence_ref"]["sentence_index"] for c in view["checks"]]
    assert refs == [1, 2]
    assert len({(c["sentence_ref"]["turn_index"], c["sentence_ref"]["sentence_index"])
                for c in view["checks"]}) == len(view["checks"])


def test_legacy_checks_are_matched_by_claim_text() -> None:
    """Checks stored without sentence_index match their sentence by text."""
    episode = _episode()
    view = views.episode_view(episode, None)

    refs = [(c["sentence_ref"]["segment_id"], c["sentence_ref"]["sentence_index"])
            for c in view["checks"]]
    assert refs == [("seg-0", 0), ("seg-0", 1), ("seg-1", 0)]


def test_legacy_check_does_not_land_on_a_question() -> None:
    """A legacy check must go on its claim, not on a question before it."""
    segment = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="What did it reach? The model reached 32.1 BLEU.",
        evidence_ids=["c1"],
    )
    legacy = ClaimCheck(
        segment_id="seg-0",
        claim="The model reached 32.1 BLEU.",
        status=ClaimStatus.UNSUPPORTED,
        evidence_ids=["c1"],
    )
    episode = Episode(
        document_id="doc",
        script=Script(
            document_id="doc",
            plan=EpisodePlan(
                document_id="doc",
                profile=ListenerProfile.STUDENT,
                mode=ExplanationMode.QUICK_BRIEF,
            ),
            segments=[segment],
        ),
        verification=VerificationReport(document_id="doc", checks=[legacy]),
    )
    view = views.episode_view(episode, None)

    sentences = view["segments"][0]["turns"][0]["sentences"]
    assert [(s["text"], s["kind"]) for s in sentences] == [
        ("What did it reach?", "background"),
        ("The model reached 32.1 BLEU.", "claim"),
    ]
    assert view["checks"][0]["sentence_ref"]["sentence_index"] == 1


def test_legacy_check_with_no_matching_sentence_is_left_out() -> None:
    """No guessed placement: a check whose claim is not in the text is dropped."""
    segment = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text="The model reached 28.4 BLEU.",
        evidence_ids=["c1"],
    )
    legacy = ClaimCheck(
        segment_id="seg-0",
        claim="The model reached 99.9 BLEU.",
        status=ClaimStatus.UNSUPPORTED,
        evidence_ids=["c1"],
    )
    episode = Episode(
        document_id="doc",
        script=Script(
            document_id="doc",
            plan=EpisodePlan(
                document_id="doc",
                profile=ListenerProfile.STUDENT,
                mode=ExplanationMode.QUICK_BRIEF,
            ),
            segments=[segment],
        ),
        verification=VerificationReport(document_id="doc", checks=[legacy]),
    )
    view = views.episode_view(episode, None)

    assert view["checks"] == []
    assert view["segments"][0]["turns"][0]["sentences"][0]["kind"] == "background"


@pytest.fixture
def stored_document(monkeypatch: pytest.MonkeyPatch) -> Document:
    document = Document(
        document_id="doc",
        filename="paper.pdf",
        chunks=[
            DocumentChunk(
                chunk_id="c1",
                text="The model reached 28.4 BLEU.",
                location=SourceLocation(page=8, section="Results", paragraph=1),
            )
        ],
    )
    episode = _episode()
    monkeypatch.setattr(store, "list_documents", lambda: [document])
    monkeypatch.setattr(store, "get_episode", lambda document_id: episode)
    monkeypatch.setattr(store, "get_document", lambda document_id: document)
    return document


def test_claim_evidence_accepts_a_claim_id(stored_document: Document) -> None:
    evidence = views.claim_evidence("seg-0#1")

    assert [e["evidence"]["chunk_id"] for e in evidence] == ["c1"]


def test_claim_evidence_accepts_a_bare_segment_id(stored_document: Document) -> None:
    evidence = views.claim_evidence("seg-1")

    assert [e["evidence"]["chunk_id"] for e in evidence] == ["c1"]


def test_unknown_claim_returns_no_evidence(stored_document: Document) -> None:
    assert views.claim_evidence("seg-9#0") == []


def test_unresolved_evidence_id_fails_loudly(
    stored_document: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id missing from the stored document is a bug, not "no evidence"."""
    other = stored_document.model_copy(
        update={"chunks": [stored_document.chunks[0].model_copy(update={"chunk_id": "doc-r000"})]}
    )
    monkeypatch.setattr(store, "get_document", lambda document_id: other)

    with pytest.raises(views.UnresolvedEvidenceError) as caught:
        views.claim_evidence("seg-0#1")

    assert caught.value.missing == ["c1"]
    assert caught.value.document_id == "doc"


def test_missing_document_fails_loudly_for_a_cited_segment(
    stored_document: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "get_document", lambda document_id: None)

    with pytest.raises(views.UnresolvedEvidenceError):
        views.claim_evidence("seg-0#1")


def test_unresolved_evidence_returns_a_500_with_a_code(
    stored_document: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(
        store, "get_document", lambda document_id: stored_document.model_copy(update={"chunks": []})
    )

    response = TestClient(app, raise_server_exceptions=False).get("/api/claims/seg-0%231/evidence")

    assert response.status_code == 500
    assert response.json()["code"] == "EVIDENCE_UNRESOLVED"
    assert "c1" not in response.text


def test_legacy_check_matches_a_hedged_sentence() -> None:
    """A hedged segment changes its text; a legacy claim must still match it."""
    from app.orchestration.pipeline import _hedged_text

    original = "The model reached 32.1 BLEU. Training took three weeks."
    segment = ScriptSegment(
        segment_id="seg-0",
        speaker="host_b",
        text=_hedged_text(original),
        evidence_ids=["c1"],
    )
    legacy = ClaimCheck(
        segment_id="seg-0",
        claim="The model reached 32.1 BLEU.",
        status=ClaimStatus.HEDGED,
        evidence_ids=["c1"],
    )
    episode = Episode(
        document_id="doc",
        script=Script(
            document_id="doc",
            plan=EpisodePlan(
                document_id="doc",
                profile=ListenerProfile.STUDENT,
                mode=ExplanationMode.QUICK_BRIEF,
            ),
            segments=[segment],
        ),
        verification=VerificationReport(document_id="doc", checks=[legacy]),
    )
    view = views.episode_view(episode, None)

    assert view["checks"][0]["sentence_ref"]["sentence_index"] == 0
    kinds = [s["kind"] for s in view["segments"][0]["turns"][0]["sentences"]]
    assert kinds == ["claim", "background"]
