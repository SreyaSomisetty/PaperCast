"""A mock TTS adapter that emits silent but valid WAV audio.

The duration tracks the input word count at roughly 150 words per minute, so
longer segments produce longer audio. The bytes are a real PCM WAV (correct
header), so the output is a genuinely playable file and can be concatenated by
FFmpeg exactly like engine output. This keeps the whole audio path testable
offline, with no API key and no network.
"""
from __future__ import annotations

import io
import struct
import wave

from app.core.schemas import SynthesisResult
from app.services.tts.adapter import TTSError

_SAMPLE_RATE = 24000
_WORDS_PER_SECOND = 2.5  # ~150 wpm
_MIN_SECONDS = 0.5


def _silent_wav(seconds: float, sample_rate: int) -> bytes:
    frames = int(seconds * sample_rate)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)  # 16-bit PCM
        wav.setframerate(sample_rate)
        wav.writeframes(struct.pack("<h", 0) * frames)
    return buffer.getvalue()


class MockTTSAdapter:
    """Deterministic, offline stand-in for a real TTS engine."""

    def __init__(self, sample_rate_hz: int = _SAMPLE_RATE) -> None:
        self.sample_rate_hz = sample_rate_hz

    def synthesize(self, text: str, voice: str) -> SynthesisResult:
        if not text or not text.strip():
            raise TTSError("Refusing to synthesize empty text.")
        words = len(text.split())
        seconds = max(_MIN_SECONDS, words / _WORDS_PER_SECOND)
        return SynthesisResult(
            audio_bytes=_silent_wav(seconds, self.sample_rate_hz),
            sample_rate_hz=self.sample_rate_hz,
            duration_seconds=round(seconds, 3),
        )
