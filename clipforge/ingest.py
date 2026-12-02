"""Import, probe, proxy and audio extraction.

The proxy is deliberately small (480p, CRF 30): it exists so the editor can
scrub instantly and so reframe analysis never decodes 4K frames.
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Callable

from . import config, ffmpeg, util

logger = util.log("ingest")


def ingest_file(project_id: str, source: Path, display_name: str | None = None,
                cancel: threading.Event | None = None,
                on_progress: Callable[[str, float], None] | None = None) -> dict:
    """Copy the source into the project, then build proxy/audio/thumbnail."""
    paths = config.Paths(project_id).ensure()
    info = ffmpeg.probe(source)
    if not info.has_audio:
        raise ffmpeg.FFmpegError(
            "This file has no audio track. Transcription needs audio; "
            "import a video with sound or attach a separate audio file."
        )

    if source.resolve() != paths.source.resolve():
        shutil.copy2(source, paths.source)

    total_work = 3.0
    done = 0.0

    def step(name: str, weight: float):
        nonlocal done
        start = done

        def report(fraction: float, _seconds: float) -> None:
            if on_progress:
                on_progress(name, (start + fraction * weight) / total_work)

        return report

    _make_proxy(paths, info, cancel, step("Building preview proxy", 1.0))
    done += 1.0
    _extract_audio(paths, info, cancel, step("Extracting audio", 1.0))
    done += 1.0
    _make_thumb(paths, info)
    done += 1.0
    if on_progress:
        on_progress("Ready", 1.0)

    return {
        "info": info.as_dict(),
        "proxy": paths.proxy.exists(),
        "audio": paths.audio.exists(),
        "thumb": paths.thumb.exists(),
        "name": display_name or source.stem,
    }


def _make_proxy(paths: config.Paths, info: ffmpeg.MediaInfo,
                cancel: threading.Event | None,
                on_progress: ffmpeg.Progress | None) -> None:
    target_h = 480
    if info.height and info.height <= target_h:
        # Still normalise container/codec so the browser can always play it.
        vf = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    else:
        vf = f"scale=-2:{target_h}"
    fps = min(info.fps or 30.0, 30.0)
    ffmpeg.run([
        "-i", paths.source, "-t", f"{info.duration:.3f}",
        "-vf", f"{vf},fps={fps:.4f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ac", "2",
        "-movflags", "+faststart", paths.proxy,
    ], duration=info.duration, on_progress=on_progress, cancel=cancel)


def _extract_audio(paths: config.Paths, info: ffmpeg.MediaInfo,
                   cancel: threading.Event | None,
                   on_progress: ffmpeg.Progress | None) -> None:
    ffmpeg.run([
        "-i", paths.source, "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", paths.audio,
    ], duration=info.duration, on_progress=on_progress, cancel=cancel)


def _make_thumb(paths: config.Paths, info: ffmpeg.MediaInfo) -> None:
    at = min(max(info.duration * 0.15, 0.5), max(info.duration - 0.5, 0.5))
    try:
        ffmpeg.run([
            "-ss", f"{at:.3f}", "-i", paths.source, "-frames:v", "1",
            "-vf", "scale=640:-2", "-q:v", "4", paths.thumb,
        ])
    except ffmpeg.FFmpegError as exc:
        logger.warning("thumbnail failed: %s", exc)
