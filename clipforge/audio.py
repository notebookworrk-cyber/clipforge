"""Audio analysis: RMS envelope, silences and scene cuts.

All three are cheap FFmpeg passes. They are the features used when no speech
model is available, and they add structure (pauses, visual changes) when it is.
"""

from __future__ import annotations

import math
import re
from array import array
from pathlib import Path
from typing import Iterable

from . import ffmpeg, util

logger = util.log("audio")

try:  # numpy is optional: it only speeds up the envelope
    import numpy as _np
except Exception:  # pragma: no cover
    _np = None

_SILENCE_RE = re.compile(r"silence_(start|end):\s*(-?[0-9.]+)")
_PTS_RE = re.compile(r"pts_time:\s*([0-9.]+)")


def rms_envelope(wav: Path, window: float = 0.05, block_seconds: float = 60.0) -> dict:
    """Return {'window': w, 'rms': [...]} normalised to 0..1 (peak = 1)."""
    import subprocess

    ffmpeg_bin, _ = ffmpeg.locate()
    cmd = [str(ffmpeg_bin), "-hide_banner", "-nostdin", "-v", "error",
           "-i", str(wav), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=ffmpeg.CREATE_NO_WINDOW)
    assert proc.stdout is not None
    samples_per_window = max(1, int(16000 * window))
    values: list[float] = []

    if _np is not None:
        leftover = b""
        while True:
            chunk = proc.stdout.read(int(16000 * 2 * block_seconds))
            if not chunk:
                break
            data = leftover + chunk
            usable = len(data) - (len(data) % 2)
            leftover = data[usable:]
            arr = _np.frombuffer(data[:usable], dtype="<i2").astype("float32") / 32768.0
            count = len(arr) // samples_per_window
            if count:
                trimmed = arr[: count * samples_per_window].reshape(count, samples_per_window)
                values.extend(_np.sqrt((trimmed ** 2).mean(axis=1)).tolist())
        if leftover:
            arr = _np.frombuffer(leftover[: len(leftover) - len(leftover) % 2], dtype="<i2")
            if len(arr):
                values.append(float(_np.sqrt((arr.astype("float32") / 32768.0) ** 2).mean()))
    else:
        buf = array("h")
        pending: list[int] = []
        while True:
            chunk = proc.stdout.read(int(16000 * 2 * 10))
            if not chunk:
                break
            usable = len(chunk) - (len(chunk) % 2)
            buf.frombytes(chunk[:usable])
            pending.extend(buf)
            buf = array("h")
            while len(pending) >= samples_per_window:
                block = pending[:samples_per_window]
                del pending[:samples_per_window]
                values.append(math.sqrt(sum(v * v for v in block) / samples_per_window) / 32768.0)
    proc.stdout.close()
    proc.wait()

    peak = max(values) if values else 0.0
    if peak > 0:
        values = [min(1.0, v / peak) for v in values]
    return {"window": window, "rms": values}


def silences(wav: Path, threshold_db: float = -35.0, min_duration: float = 0.35) -> list[dict]:
    stderr = ffmpeg.run_capture([
        "-i", wav, "-af", f"silencedetect=n={threshold_db}dB:d={min_duration}",
        "-f", "null", "-",
    ])
    spans: list[dict] = []
    current: dict | None = None
    for line in stderr.splitlines():
        match = _SILENCE_RE.search(line)
        if not match:
            continue
        kind, value = match.group(1), float(match.group(2))
        if kind == "start":
            current = {"start": value}
        elif current is not None:
            current["end"] = value
            spans.append(current)
            current = None
    return spans


def scene_cuts(video: Path, threshold: float = 0.30, height: int = 320) -> list[float]:
    """Visual scene-change timestamps. Decodes a downscaled stream only."""
    try:
        stderr = ffmpeg.run_capture([
            "-i", video, "-an",
            "-vf", f"scale=-2:{height},select='gt(scene,{threshold})',showinfo",
            "-f", "null", "-",
        ])
    except ffmpeg.FFmpegError as exc:
        logger.warning("scene detection failed: %s", exc)
        return []
    cuts = sorted({round(float(m.group(1)), 3) for m in _PTS_RE.finditer(stderr)})
    return cuts


def energy_at(envelope: dict, start: float, end: float) -> float:
    rms = envelope.get("rms") or []
    window = envelope.get("window") or 0.05
    if not rms:
        return 0.0
    first = max(0, int(start / window))
    last = min(len(rms), max(first + 1, int(end / window)))
    if last <= first:
        return 0.0
    segment = rms[first:last]
    return sum(segment) / len(segment)
