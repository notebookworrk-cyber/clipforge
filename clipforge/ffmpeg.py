"""FFmpeg discovery, probing and a cancellable progress-aware runner.

This module is the only place that talks to FFmpeg directly. Every long
operation reports progress through `-progress pipe:1`, so the UI never has to
guess and cancelled work stops the child process instead of orphaning it.
"""

from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from . import config, util

logger = util.log("ffmpeg")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class FFmpegError(RuntimeError):
    def __init__(self, message: str, stderr: str = "", returncode: int = -1):
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode


def _candidates() -> Iterable[Path]:
    for env in ("FFMPEG_BIN", "FFMPEG_DIR"):
        raw = os.environ.get(env)
        if not raw:
            continue
        p = Path(raw)
        yield p if p.suffix.lower() == ".exe" else p / "ffmpeg.exe"
    yield config.TOOLS_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
    for name in ("ffmpeg.exe", "ffmpeg"):
        found = shutil.which(name)
        if found:
            yield Path(found)
    yield Path(r"D:\tools\ffmpeg\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe")
    yield Path(r"C:\Users\hp\ai-animation-studio\tools\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe")


def locate() -> tuple[Path, Path]:
    """Return (ffmpeg, ffprobe) or raise a readable error."""
    seen: set[Path] = set()
    for cand in _candidates():
        try:
            cand = cand.resolve()
        except OSError:
            continue
        if cand in seen or not cand.is_file():
            continue
        seen.add(cand)
        probe = cand.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if probe.is_file():
            return cand, probe
    raise FFmpegError(
        "FFmpeg was not found. Install it (winget install Gyan.FFmpeg) or set "
        "FFMPEG_BIN to the full path of ffmpeg.exe."
    )


@dataclass
class MediaInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    vcodec: str
    acodec: str | None
    sample_rate: int | None
    channels: int | None
    bitrate: int
    size: int
    rotation: int = 0
    pix_fmt: str = ""

    @property
    def has_audio(self) -> bool:
        return bool(self.acodec)

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}"

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def probe(path: Path | str) -> MediaInfo:
    _, ffprobe = locate()
    cmd = [
        str(ffprobe), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if out.returncode != 0:
        raise FFmpegError(f"ffprobe failed for {path}", out.stderr)
    data = json.loads(out.stdout or "{}")
    fmt = data.get("format", {}) or {}
    streams = data.get("streams", []) or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise FFmpegError(f"No video stream in {path}", out.stderr)

    def _fps(raw: str | None) -> float:
        if not raw or raw in ("0/0", "N/A"):
            return 0.0
        try:
            num, den = raw.split("/")
            return float(num) / float(den) if float(den) else 0.0
        except (ValueError, ZeroDivisionError):
            return 0.0

    fps = _fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate"))
    rotation = 0
    for side in video.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(float(side["rotation"]))
    if not rotation:
        try:
            rotation = int(float((video.get("tags") or {}).get("rotate", 0)))
        except (TypeError, ValueError):
            rotation = 0

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    # FFmpeg auto-rotates on decode, so every filter sees the display
    # orientation. Report the same dimensions or crop maths ends up sideways.
    if abs(rotation) % 180 == 90:
        width, height = height, width

    return MediaInfo(
        path=str(path),
        duration=float(fmt.get("duration") or video.get("duration") or 0.0),
        width=width,
        height=height,
        fps=round(fps, 4),
        vcodec=video.get("codec_name") or "",
        acodec=(audio or {}).get("codec_name"),
        sample_rate=int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
        channels=int(audio["channels"]) if audio and audio.get("channels") else None,
        bitrate=int(fmt.get("bit_rate") or 0),
        size=int(fmt.get("size") or 0),
        rotation=rotation,
        pix_fmt=video.get("pix_fmt") or "",
    )


Progress = Callable[[float, float], None]


def run(
    args: Sequence[str],
    *,
    duration: float | None = None,
    on_progress: Progress | None = None,
    cancel: threading.Event | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
) -> str:
    """Run ffmpeg. Returns captured stderr. Raises FFmpegError on failure/cancel."""
    ffmpeg, _ = locate()
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-y",
           "-progress", "pipe:1", "-nostats", *map(str, args)]
    logger.debug("run: %s", " ".join(cmd))
    started = time.time()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd else None,
        creationflags=CREATE_NO_WINDOW,
    )
    tail: collections.deque[str] = collections.deque(maxlen=400)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            tail.append(line.rstrip())

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    cancelled = False
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                cancelled = True
                proc.terminate()
                break
            line = line.strip()
            if not line or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key in ("out_time_us", "out_time_ms") and duration and on_progress:
                try:
                    seconds = int(value) / 1_000_000
                except ValueError:
                    continue
                on_progress(util.clamp(seconds / duration, 0.0, 1.0), seconds)
            elif key == "progress" and value == "end" and on_progress and duration:
                on_progress(1.0, duration)
    finally:
        try:
            proc.wait(timeout=timeout or 30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        stderr_thread.join(timeout=2)

        for stream in (proc.stdout, proc.stderr):
            try:
                stream and stream.close()
            except Exception:
                pass

    stderr = "\n".join(tail)
    if cancelled:
        raise FFmpegError("Cancelled by user", stderr, -2)
    if proc.returncode != 0:
        raise FFmpegError(
            f"FFmpeg failed (exit {proc.returncode}) after {time.time() - started:.1f}s",
            stderr, proc.returncode,
        )
    return stderr


def run_capture(args: Sequence[str], cwd: Path | None = None) -> str:
    """Run a short analysis command and return stderr (where filters log)."""
    ffmpeg, _ = locate()
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", *map(str, args)]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", cwd=str(cwd) if cwd else None,
                         creationflags=CREATE_NO_WINDOW)
    if out.returncode != 0:
        raise FFmpegError(f"FFmpeg analysis failed (exit {out.returncode})", out.stderr)
    return (out.stderr or "") + (out.stdout or "")


def filter_path(path: Path) -> str:
    """Escape a path for use inside an FFmpeg filter argument."""
    text = path.resolve().as_posix()
    text = text.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return text


def escape_concat_line(path: Path) -> str:
    return "file '" + path.resolve().as_posix().replace("'", "'\\''") + "'"
