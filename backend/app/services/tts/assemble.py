"""Concatenate per-segment WAV files into one episode file with FFmpeg.

FFmpeg is an optional system dependency in Phase 1. When it is not installed,
per-segment audio is still produced and this step is skipped with a warning, so
the pipeline never fails just because FFmpeg is missing. The concat demuxer
joins same-format WAV files without re-encoding, so it is fast, lossless, and
scales to any number of segments via a manifest file (not a long command line).
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def assemble_episode(segment_paths: list[Path], out_path: Path) -> bool:
    """Join `segment_paths` in order into `out_path`.

    Returns True if an episode file was written, False if the step was skipped
    (no segments, or FFmpeg not installed). Raises only on an actual FFmpeg
    failure when FFmpeg is present.
    """
    if not segment_paths:
        logger.warning("No segments to assemble for %s", out_path)
        return False
    if not ffmpeg_available():
        logger.warning(
            "FFmpeg not installed; skipping episode assembly for %s. "
            "Per-segment audio is still available.",
            out_path,
        )
        return False

    manifest = out_path.with_suffix(".txt")
    manifest.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in segment_paths), encoding="utf-8"
    )
    proc = subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(manifest),
            "-c", "copy",
            str(out_path),
        ],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "FFmpeg failed to assemble the episode: "
            + proc.stderr.decode(errors="replace")
        )
    return True
