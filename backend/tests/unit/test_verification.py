"""Claim checks in verify_script. NLI is a fake scorer, never a downloaded model."""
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
from app.services.nli import NliLabel, _label_at, set_nli
from app.services.verification import verify_script


def _script(segment_id: str, text: str, evidence_ids: list[str]) -> Script:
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


def _evidence(chunk_id: str, text: str) -> dict[str, EvidencePassage]:
    return {
        chunk_id: EvidencePassage(
            document_id="doc",
            chunk_id=chunk_id,
            text=text,
            score=1.0,
        )
    }


def test_two_sentences_produce_two_checks() -> None:
    evidence = (
        "The model reached 28.4 BLEU. Training cost fell to one quarter."
    )
    script = _script(
        "seg-0",
        evidence,
        ["c1"],
    )
    report = verify_script(script, _evidence("c1", evidence))

    assert [c.claim for c in report.checks] == [
        "The model reached 28.4 BLEU.",
        "Training cost fell to one quarter.",
    ]
    assert all(c.status == ClaimStatus.SUPPORTED for c in report.checks)
    assert all(c.evidence_ids == ["c1"] for c in report.checks)


def test_quoted_passage_is_supported() -> None:
    passage = "The model reached 28.4 BLEU on English-to-German translation."
    script = _script("seg-0", passage, ["c1"])
    report = verify_script(script, _evidence("c1", passage))

    assert len(report.checks) == 1
    assert report.checks[0].status == ClaimStatus.SUPPORTED
    assert report.checks[0].explanation == "The claim matches the cited passage."


def test_host_prefix_does_not_fail_a_faithful_quote() -> None:
    passage = "The authors trained a transformer on 10k samples."
    script = _script(
        "seg-0",
        f"On Methods, the paper reports: {passage}",
        ["c1"],
    )
    report = verify_script(script, _evidence("c1", passage))

    assert len(report.checks) == 1
    assert report.checks[0].status == ClaimStatus.SUPPORTED
    assert report.checks[0].claim.startswith("On Methods,")


def test_invented_number_is_unsupported() -> None:
    script = _script(
        "seg-0",
        "The model reached 32.1 BLEU.",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached 28.4 BLEU.")
    )

    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert "32.1" in report.checks[0].explanation


def test_unknown_name_is_unsupported() -> None:
    script = _script(
        "seg-0",
        "Smith et al. introduced the model.",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The authors introduced the model.")
    )

    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert "Smith" in report.checks[0].explanation


def test_negation_flip_is_unsupported() -> None:
    script = _script(
        "seg-0",
        "The model did not reach 28.4 BLEU.",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached 28.4 BLEU.")
    )

    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert "negation" in report.checks[0].explanation


def test_stronger_qualifier_is_partial() -> None:
    script = _script(
        "seg-0",
        "The model reached exactly 28.4 BLEU.",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached about 28.4 BLEU.")
    )

    assert report.checks[0].status == ClaimStatus.PARTIAL
    assert "qualifier" in report.checks[0].explanation


def test_weaker_qualifier_stays_supported() -> None:
    script = _script(
        "seg-0",
        "The model reached about 28.4 BLEU.",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached 28.4 BLEU.")
    )

    assert report.checks[0].status == ClaimStatus.SUPPORTED


def test_number_only_in_the_passage_is_allowed() -> None:
    script = _script(
        "seg-0",
        "The model reached 28.4 BLEU.",
        ["c1"],
    )
    report = verify_script(
        script,
        _evidence(
            "c1",
            "The model reached 28.4 BLEU after 100000 training steps.",
        ),
    )

    assert report.checks[0].status == ClaimStatus.SUPPORTED


def test_connective_segment_with_no_evidence_produces_no_check() -> None:
    script = _script(
        "seg-0",
        (
            "We wanted to cover Introduction, but we don't have a source "
            "passage for it, so we'll flag this rather than guess."
        ),
        [],
    )
    report = verify_script(script, {})

    assert report.checks == []


def test_uncited_factual_sentence_is_unsupported() -> None:
    script = _script("seg-0", "The model reached 28.4 BLEU.", [])
    report = verify_script(script, {})

    assert len(report.checks) == 1
    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert report.checks[0].evidence_ids == []
    assert report.checks[0].explanation == "No cited evidence for this claim."


def test_question_and_greeting_are_not_claims() -> None:
    script = _script(
        "seg-0",
        "Hello. What did the model reach?",
        ["c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached 28.4 BLEU.")
    )

    assert report.checks == []


def test_missing_evidence_id_is_ignored() -> None:
    script = _script(
        "seg-0",
        "The model reached 28.4 BLEU.",
        ["missing", "c1"],
    )
    report = verify_script(
        script, _evidence("c1", "The model reached 28.4 BLEU.")
    )

    assert report.checks[0].status == ClaimStatus.SUPPORTED
    assert report.checks[0].evidence_ids == ["c1"]


def test_decimal_is_one_number_not_a_sentence_break() -> None:
    passage = "The model reached 28.4 BLEU on the task."
    script = _script("seg-0", passage, ["c1"])
    report = verify_script(script, _evidence("c1", passage))

    assert len(report.checks) == 1
    assert report.checks[0].status == ClaimStatus.SUPPORTED


class _FixedNli:
    def __init__(self, label: NliLabel) -> None:
        self.label = label
        self.calls = 0

    def score(self, premise: str, hypothesis: str) -> NliLabel:
        self.calls += 1
        return self.label


_PARAPHRASE = "The system scored 28.4 BLEU."
_PASSAGE = "The model reached 28.4 BLEU on English-to-German translation."


def test_entailment_supports_a_paraphrase() -> None:
    set_nli(_FixedNli(NliLabel.ENTAILMENT))
    script = _script("seg-0", _PARAPHRASE, ["c1"])
    report = verify_script(script, _evidence("c1", _PASSAGE))

    assert report.checks[0].status == ClaimStatus.SUPPORTED
    assert report.checks[0].explanation == "The cited passage entails the claim."


def test_contradiction_is_unsupported() -> None:
    set_nli(_FixedNli(NliLabel.CONTRADICTION))
    script = _script("seg-0", "The approach failed to improve translation.", ["c1"])
    report = verify_script(script, _evidence("c1", _PASSAGE))

    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert report.checks[0].explanation == "The cited passage contradicts the claim."


def test_neutral_is_partial() -> None:
    set_nli(_FixedNli(NliLabel.NEUTRAL))
    script = _script("seg-0", "The training setup was studied later.", ["c1"])
    report = verify_script(script, _evidence("c1", _PASSAGE))

    assert report.checks[0].status == ClaimStatus.PARTIAL
    assert "neither entails nor contradicts" in report.checks[0].explanation


def test_unavailable_nli_leaves_a_paraphrase_partial() -> None:
    script = _script("seg-0", _PARAPHRASE, ["c1"])
    report = verify_script(script, _evidence("c1", _PASSAGE))

    assert report.checks[0].status == ClaimStatus.PARTIAL
    assert report.checks[0].explanation == (
        "The claim adds wording the cited passage does not state."
    )


def test_entailment_cannot_override_a_bad_number() -> None:
    scorer = _FixedNli(NliLabel.ENTAILMENT)
    set_nli(scorer)
    script = _script("seg-0", "The model reached 32.1 BLEU.", ["c1"])
    report = verify_script(script, _evidence("c1", "The model reached 28.4 BLEU."))

    assert report.checks[0].status == ClaimStatus.UNSUPPORTED
    assert "32.1" in report.checks[0].explanation
    assert scorer.calls == 0


def test_nli_labels_follow_the_model_config() -> None:
    class _Config:
        id2label = {"0": "entailment", "1": "neutral", "2": "contradiction"}

    class _Model:
        config = _Config()

    assert _label_at(_Model(), 0) is NliLabel.ENTAILMENT
    assert _label_at(_Model(), 2) is NliLabel.CONTRADICTION


def test_nli_labels_fall_back_to_deberta_order() -> None:
    class _Config:
        id2label = {0: "LABEL_0", 1: "LABEL_1", 2: "LABEL_2"}

    class _Model:
        config = _Config()

    assert _label_at(_Model(), 0) is NliLabel.CONTRADICTION
    assert _label_at(_Model(), 1) is NliLabel.ENTAILMENT
    assert _label_at(_Model(), 2) is NliLabel.NEUTRAL


def test_check_records_its_sentence_position() -> None:
    passage = "The model reached 28.4 BLEU on the task."
    script = _script(
        "seg-0",
        "Hello. The model reached 28.4 BLEU. What did it reach?",
        ["c1"],
    )
    report = verify_script(script, _evidence("c1", passage))

    assert [(c.claim, c.sentence_index) for c in report.checks] == [
        ("The model reached 28.4 BLEU.", 1),
    ]
