"""The TTS adapter contract.

A concrete adapter wraps one engine (for example a hosted API or a local model)
and turns text into audio bytes plus a measured duration. The engine choice is
open for Phase 1; everything downstream depends only on this interface.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.core.schemas import SynthesisResult


class TTSError(Exception):
    """Raised when an engine fails to synthesize a segment."""


@runtime_checkable
class TTSAdapter(Protocol):
    def synthesize(self, text: str, voice: str) -> SynthesisResult:
        """Turn `text` into audio for `voice`.

        Must not be called with empty text. Raises `TTSError` on engine failure.
        Returns a `SynthesisResult` with audio bytes, sample rate, and the
        measured duration in seconds.
        """
        ...
