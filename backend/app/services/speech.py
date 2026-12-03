"""Speech service (FR-E8): render an approved script into playable audio.

For each approved segment the renderer calls a TTS adapter, writes the audio to
the local object store (``storage_dir/audio/{document_id}/{segment_id}.wav``),
and records the real duration and per-segment synthesis latency. The optional
FFmpeg step then concatenates the segments into one ``episode.wav``; when FFmpeg
is not installed the per-segment files are still produced and the step is
skipped with a warning.

Only the url/path of each file is kept in the episode record (the relational
store); the audio bytes live on disk (the object store), matching the
architecture's separation and keeping the database small even for large papers.

Rendering an unapproved script is a hard error (NFR-3). Whisper transcription of
spoken questions is a Phase 2 stub.
"""
from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

from app.core.config import get_settings
from app.core.schemas import AudioSegment, RenderMetadata, Script
from app.services.tts import MockTTSAdapter, TTSAdapter, TTSError
from app.services.tts.assemble import assemble_episode
from app.services.tts.macsay import MacSayTTSAdapter, is_available as _macsay_available

logger = logging.getLogger(__name__)


def _default_adapter() -> TTSAdapter:
    """Pick the best available local adapter.

    Uses the macOS `say` engine when present (real speech, offline), otherwise
    the silent mock. A hosted engine, once configured, would be selected here.
    """
    if _macsay_available():
        return MacSayTTSAdapter()
    return MockTTSAdapter()


def script_version(script: Script) -> str:
    """Stable hash of the script's spoken content and order.

    Includes segment id, speaker, and text, so reordering or editing any
    segment yields a different version (SR-AUD-4).
    """
    joined = "\u0001".join(
        f"{s.segment_id}|{s.speaker}|{s.text}" for s in script.segments
    )
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def render_audio(
    script: Script,
    tts: TTSAdapter | None = None,
    voice: str = "default",
) -> list[AudioSegment]:
    """Synthesize audio for each approved segment and return the segment list.

    Keeps the original one-argument contract: the orchestrator calls
    ``render_audio(script)`` and gets the default (mock) adapter until a real
    engine is configured. Use ``build_render_metadata`` to attach the
    script-version hash and totals to the episode.
    """
    if not script.approved:
        raise ValueError("Refusing to render audio for an unapproved script.")

    adapter = tts or _default_adapter()
    out_dir = Path(get_settings().storage_dir) / "audio" / script.document_id
    out_dir.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    segments: list[AudioSegment] = []
    seg_files: list[Path] = []
    for seg in script.segments:
        if not seg.text or not seg.text.strip():
            logger.warning("Skipping empty segment %s", seg.segment_id)
            continue
        seg_started = time.perf_counter()
        # Pass the speaker as the voice so the two hosts sound distinct; the
        # adapter maps it (host_a/host_b) to concrete engine voices.
        seg_voice = seg.speaker or voice
        try:
            result = adapter.synthesize(seg.text, seg_voice)
        except TTSError:
            # Keep already-rendered segments; surface which one failed (NFR-3).
            logger.error(
                "TTS failed on segment %s; %d prior segment(s) kept.",
                seg.segment_id,
                len(segments),
            )
            raise
        # Stream straight to disk; do not hold all audio in memory (large docs).
        seg_path = out_dir / f"{seg.segment_id}.wav"
        seg_path.write_bytes(result.audio_bytes)
        seg_files.append(seg_path)
        segments.append(
            AudioSegment(
                segment_id=seg.segment_id,
                audio_url=_audio_url(script.document_id, seg.segment_id),
                duration_seconds=result.duration_seconds,
                synth_ms=int((time.perf_counter() - seg_started) * 1000),
            )
        )

    # Assemble one playable episode file (skipped gracefully without FFmpeg).
    assemble_episode(seg_files, out_dir / "episode.wav")
    render_audio.last_render_seconds = time.perf_counter() - started
    return segments


def build_render_metadata(
    script: Script,
    voice: str = "default",
    render_seconds: float = 0.0,
) -> RenderMetadata:
    """Build metadata tying audio to the approved script version.

    Assembly happens inside ``render_audio``; this records the script version,
    voice, total render time, and the episode url when the combined file exists.
    """
    out_dir = Path(get_settings().storage_dir) / "audio" / script.document_id
    episode_exists = (out_dir / "episode.wav").exists()
    return RenderMetadata(
        script_version=script_version(script),
        voice=voice,
        render_seconds=round(render_seconds, 3),
        episode_audio_url=(
            f"/audio/{script.document_id}/episode.wav"
            if episode_exists
            else None
        ),
    )


def _audio_url(document_id: str, segment_id: str) -> str:
    return f"/audio/{document_id}/{segment_id}.wav"


def transcribe(audio_path: str) -> str:
    """Transcribe a spoken listener question (Phase 2 stub)."""
    return "[placeholder] transcription not yet implemented."
