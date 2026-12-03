"""Natural language inference for claim verification.

The cross-encoder loads once per process, on the first paraphrase. Tests replace
it with `set_nli` so the suite never downloads weights. A load failure leaves
the scorer unavailable and verification falls back to the text-overlap rule.
"""
from __future__ import annotations

import threading
from enum import Enum
from typing import Protocol

from app.core.config import get_verification_settings

# cross-encoder/nli-deberta-v3-small uses this order when id2label is missing.
_FALLBACK_LABELS = {0: "contradiction", 1: "entailment", 2: "neutral"}


class NliLabel(str, Enum):
    ENTAILMENT = "entailment"
    NEUTRAL = "neutral"
    CONTRADICTION = "contradiction"


class NliScorer(Protocol):
    def score(self, premise: str, hypothesis: str) -> NliLabel | None:
        """Score premise against hypothesis. None when the model is unavailable."""
        ...


class UnavailableNli:
    """Scorer that never calls a model."""

    def score(self, premise: str, hypothesis: str) -> None:
        return None


class CrossEncoderNli:
    """Lazy CrossEncoder. The cited passage is the premise and the claim is the hypothesis."""

    def __init__(self, model_id: str, device: str) -> None:
        self.model_id = model_id
        self._device = device
        self._model = None
        self._failed = False
        self._lock = threading.Lock()

    @property
    def status(self) -> str:
        """Status: "loaded", "failed", or "not_loaded" (no paraphrase has needed it yet)."""
        if self._failed:
            return "failed"
        if self._model is not None:
            return "loaded"
        return "not_loaded"

    def score(self, premise: str, hypothesis: str) -> NliLabel | None:
        model = self._load()
        if model is None:
            return None
        try:
            scores = model.predict(
                [(premise, hypothesis)],
                show_progress_bar=False,
                apply_softmax=True,
                convert_to_numpy=True,
            )
        except Exception:
            return None
        index = _argmax(scores)
        if index is None:
            return None
        return _label_at(model, index)

    def _load(self):
        if self._failed:
            return None
        if self._model is None:
            with self._lock:
                if self._model is None and not self._failed:
                    try:
                        from sentence_transformers import CrossEncoder

                        self._model = CrossEncoder(self.model_id, device=self._device)
                    except Exception:
                        self._failed = True
                        return None
        return self._model


_scorer: NliScorer | None = None
_scorer_lock = threading.Lock()


def get_nli() -> NliScorer:
    global _scorer
    if _scorer is None:
        with _scorer_lock:
            if _scorer is None:
                cfg = get_verification_settings()
                _scorer = CrossEncoderNli(cfg.model, cfg.device)
    return _scorer


def set_nli(scorer: NliScorer | None) -> None:
    """Replace the process scorer. `None` restores the configured model."""
    global _scorer
    _scorer = scorer


def nli_status() -> dict[str, str | None]:
    """Model id and load state of the process scorer, for evaluation records.

    The state is process-wide: once the model loads (or fails to), later runs in
    the same process report that state.
    """
    scorer = get_nli()
    if isinstance(scorer, CrossEncoderNli):
        return {"nli_model": scorer.model_id, "nli_status": scorer.status}
    return {"nli_model": None, "nli_status": "unavailable"}


def _argmax(scores) -> int | None:
    row = scores[0] if _depth(scores) == 2 else scores
    try:
        values = [float(value) for value in row]
    except TypeError:
        return None
    if not values:
        return None
    return max(range(len(values)), key=values.__getitem__)


def _depth(scores) -> int:
    ndim = getattr(scores, "ndim", None)
    if isinstance(ndim, int):
        return ndim
    if isinstance(scores, (list, tuple)) and scores and isinstance(scores[0], (list, tuple)):
        return 2
    return 1


def _label_at(model, index: int) -> NliLabel | None:
    names = [_id2label(model).get(index, ""), _FALLBACK_LABELS.get(index, "")]
    for name in names:
        if "entail" in name:
            return NliLabel.ENTAILMENT
        if "contradict" in name:
            return NliLabel.CONTRADICTION
        if "neutral" in name:
            return NliLabel.NEUTRAL
    return None


def _id2label(model) -> dict[int, str]:
    config = getattr(model, "config", None)
    if config is None:
        config = getattr(getattr(model, "model", None), "config", None)
    raw = getattr(config, "id2label", None) or {}
    labels: dict[int, str] = {}
    for key, value in raw.items():
        try:
            labels[int(key)] = str(value).lower()
        except (TypeError, ValueError):
            continue
    return labels
