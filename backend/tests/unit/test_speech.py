"""Audio rendering tests.

All tests use the MockTTSAdapter (silent but valid WAV) and a temporary storage
directory, so they run offline and leave nothing behind. FFmpeg is optional, so
assembly is only asserted when it is installed.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core import config
from app.core.schemas import (
    EpisodePlan,
    ExplanationMode,
    ListenerProfile,
    Script,
    ScriptSegment,
)
from app.services import speech
from app.services.tts import MockTTSAdapter, TTSError
from app.services.tts.adapter import TTSAdapter


@pytest.fixture
def temp_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the renderer's storage_dir at a throwaway directory."""
    config.get_settings.cache_clear()
    settings = config.get_settings()
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "storage")
    (tmp_path / "storage").mkdir(parents=True, exist_ok=True)
    yield tmp_path / "storage"
    config.get_settings.cache_clear()


def _script(approved: bool = True, n: int = 2) -> Script:
    plan = EpisodePlan(
        document_id="d1",
        profile=ListenerProfile.STUDENT,
        mode=ExplanationMode.QUICK_BRIEF,
    )
    segments = [
        ScriptSegment(
            segment_id=f"s{i}",
            speaker="host_a" if i % 2 == 0 else "host_b",
            text=f"This is spoken sentence number {i} about self attention.",
            evidence_ids=[f"d1-c{i}"],
        )
        for i in range(n)
    ]
    return Script(document_id="d1", plan=plan, segments=segments, approved=approved)


class FailingAdapter:
    """Succeeds on the first segment, fails on the second (fault injection)."""

    def __init__(self) -> None:
        self._calls = 0
        self._mock = MockTTSAdapter()

    def synthesize(self, text: str, voice: str):
        self._calls += 1
        if self._calls >= 2:
            raise TTSError("simulated engine failure")
        return self._mock.synthesize(text, voice)


def test_reject_unapproved(temp_storage: Path) -> None:
    with pytest.raises(ValueError):
        speech.render_audio(_script(approved=False))
    # No audio directory should have been created for this document.
    assert not (temp_storage / "audio" / "d1").exists()


def test_one_file_per_segment_with_duration(temp_storage: Path) -> None:
    segments = speech.render_audio(_script(n=3), tts=MockTTSAdapter())
    assert len(segments) == 3
    for seg in segments:
        assert seg.duration_seconds > 0
        path = temp_storage / "audio" / "d1" / f"{seg.segment_id}.wav"
        assert path.exists() and path.stat().st_size > 0


def test_script_version_changes_on_edit(temp_storage: Path) -> None:
    script = _script()
    v1 = speech.script_version(script)
    script.segments[0].text = "Completely different text now."
    v2 = speech.script_version(script)
    assert v1 != v2


def test_tts_failure_keeps_prior_segments(temp_storage: Path) -> None:
    with pytest.raises(TTSError):
        speech.render_audio(_script(n=3), tts=FailingAdapter())
    # First segment was written before the failure; it must remain on disk.
    assert (temp_storage / "audio" / "d1" / "s0.wav").exists()
    assert not (temp_storage / "audio" / "d1" / "s1.wav").exists()


def test_empty_segment_is_skipped(temp_storage: Path) -> None:
    script = _script(n=2)
    script.segments[0].text = "   "  # whitespace only
    segments = speech.render_audio(script, tts=MockTTSAdapter())
    ids = {s.segment_id for s in segments}
    assert ids == {"s1"}  # the empty one is skipped, never sent to the adapter


def test_mock_satisfies_protocol() -> None:
    assert isinstance(MockTTSAdapter(), TTSAdapter)


def test_macsay_adapter_produces_audible_wav() -> None:
    """On macOS, the say adapter yields real (non-silent) speech audio.

    Skipped where `say`/FFmpeg are unavailable, so the suite stays portable.
    """
    import audioop
    import io
    import wave

    from app.services.tts.macsay import MacSayTTSAdapter, is_available

    if not is_available():
        pytest.skip("macOS `say` or FFmpeg not available")

    adapter = MacSayTTSAdapter()
    assert isinstance(adapter, TTSAdapter)
    result = adapter.synthesize("Hello from PaperCast.", "host_a")
    assert result.duration_seconds > 0
    with wave.open(io.BytesIO(result.audio_bytes), "rb") as w:
        frames = w.readframes(w.getnframes())
    # Real speech has non-zero loudness (the mock would be exactly 0).
    assert audioop.rms(frames, 2) > 0


def test_build_render_metadata(temp_storage: Path) -> None:
    script = _script()
    speech.render_audio(script, tts=MockTTSAdapter())
    meta = speech.build_render_metadata(script, render_seconds=2.0)
    assert meta.script_version == speech.script_version(script)
    assert meta.render_seconds == 2.0
    # episode_audio_url is set only when FFmpeg is installed; both are valid.
    assert meta.episode_audio_url is None or meta.episode_audio_url.endswith(
        "episode.wav"
    )
