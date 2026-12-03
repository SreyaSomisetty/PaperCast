"""NLI load state for evaluation records.

The real CrossEncoderNli is driven through a fake `sentence_transformers`
module, so no weights are downloaded.
"""
from __future__ import annotations

import sys
import types

import pytest

from app.services.nli import (
    CrossEncoderNli,
    NliLabel,
    UnavailableNli,
    get_nli,
    nli_status,
    set_nli,
)


class _FakeCrossEncoder:
    """Stands in for sentence_transformers.CrossEncoder; always says entailment."""

    config = types.SimpleNamespace(
        id2label={0: "contradiction", 1: "entailment", 2: "neutral"}
    )

    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def predict(self, pairs, **_kwargs):
        # Softmax scores for [contradiction, entailment, neutral].
        return [[0.05, 0.9, 0.05]]


class _BrokenCrossEncoder:
    def __init__(self, *_args, **_kwargs) -> None:
        raise OSError("no network for the first download")


def _install_fake_sentence_transformers(
    monkeypatch: pytest.MonkeyPatch, cross_encoder: type
) -> None:
    module = types.ModuleType("sentence_transformers")
    module.CrossEncoder = cross_encoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)


@pytest.fixture
def real_scorer() -> CrossEncoderNli:
    """Install a fresh CrossEncoderNli as the process scorer for one test."""
    scorer = CrossEncoderNli("cross-encoder/nli-deberta-v3-small", "cpu")
    set_nli(scorer)
    yield scorer
    set_nli(None)


def test_status_is_not_loaded_before_any_paraphrase(real_scorer) -> None:
    assert real_scorer.status == "not_loaded"


def test_status_is_loaded_after_a_successful_score(
    monkeypatch: pytest.MonkeyPatch, real_scorer
) -> None:
    _install_fake_sentence_transformers(monkeypatch, _FakeCrossEncoder)

    assert real_scorer.score("premise", "hypothesis") is NliLabel.ENTAILMENT
    assert real_scorer.status == "loaded"


def test_status_is_failed_when_the_model_cannot_load(
    monkeypatch: pytest.MonkeyPatch, real_scorer
) -> None:
    _install_fake_sentence_transformers(monkeypatch, _BrokenCrossEncoder)

    assert real_scorer.score("premise", "hypothesis") is None
    assert real_scorer.status == "failed"


def test_nli_status_reports_the_model_id(real_scorer) -> None:
    assert nli_status() == {
        "nli_model": "cross-encoder/nli-deberta-v3-small",
        "nli_status": "not_loaded",
    }


def test_nli_status_reports_unavailable_for_other_scorers() -> None:
    # The autouse fixture in conftest.py installs UnavailableNli.
    assert isinstance(get_nli(), UnavailableNli)
    assert nli_status() == {"nli_model": None, "nli_status": "unavailable"}
