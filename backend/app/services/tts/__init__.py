"""Text-to-speech adapters.

The pipeline talks only to the `TTSAdapter` interface, so the concrete engine
(hosted or local) can be chosen or swapped without touching `render_audio`. A
`MockTTSAdapter` produces silent but valid WAV audio for offline, deterministic
tests and for running the full pipeline before a real engine is wired.
"""
from app.services.tts.adapter import TTSAdapter, TTSError
from app.services.tts.macsay import MacSayTTSAdapter
from app.services.tts.mock import MockTTSAdapter

__all__ = ["TTSAdapter", "TTSError", "MockTTSAdapter", "MacSayTTSAdapter"]
