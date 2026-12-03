"""A local macOS TTS adapter using the built-in `say` command.

Real speech with no API key and no network: `say` renders text to AIFF, then
FFmpeg converts it to the same 24 kHz mono WAV the rest of the pipeline uses, so
assembly is unchanged. Intended for local demos on macOS; a hosted engine
(behind this same `TTSAdapter` interface) is the production path.

Not available off macOS or without FFmpeg; `is_available()` reports that, and
the renderer can fall back to the mock adapter.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

from app.core.schemas import SynthesisResult
from app.services.tts.adapter import TTSError

_SAMPLE_RATE = 24000

# Two distinct system voices, so a two-host dialogue sounds like two people.
_VOICE_MAP = {
    "default": "Samantha",
    "host_a": "Samantha",
    "host_b": "Daniel",
}


def is_available() -> bool:
    """True only on macOS with `say` and FFmpeg present."""
    return shutil.which("say") is not None and shutil.which("ffmpeg") is not None


class MacSayTTSAdapter:
    """Synthesize speech with the macOS `say` command (local, offline)."""

    def __init__(self, sample_rate_hz: int = _SAMPLE_RATE) -> None:
        self.sample_rate_hz = sample_rate_hz

    def synthesize(self, text: str, voice: str) -> SynthesisResult:
        if not text or not text.strip():
            raise TTSError("Refusing to synthesize empty text.")
        system_voice = _VOICE_MAP.get(voice, _VOICE_MAP["default"])

        with tempfile.TemporaryDirectory() as tmp:
            aiff = Path(tmp) / "speech.aiff"
            wav = Path(tmp) / "speech.wav"
            try:
                subprocess.run(
                    ["say", "-v", system_voice, "-o", str(aiff), text],
                    check=True,
                    capture_output=True,
                )
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(aiff),
                     "-ar", str(self.sample_rate_hz), "-ac", "1", str(wav)],
                    check=True,
                    capture_output=True,
                )
            except (subprocess.CalledProcessError, FileNotFoundError) as e:
                raise TTSError(f"macOS say synthesis failed: {e}") from e

            audio_bytes = wav.read_bytes()
            with wave.open(str(wav), "rb") as w:
                duration = w.getnframes() / w.getframerate()

        return SynthesisResult(
            audio_bytes=audio_bytes,
            sample_rate_hz=self.sample_rate_hz,
            duration_seconds=round(duration, 3),
        )
