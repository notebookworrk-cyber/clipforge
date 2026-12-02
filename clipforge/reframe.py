"""Automatic reframing: face-aware crop path with a saliency fallback.

The output is a list of time -> horizontal crop offset keyframes, not a
frame-by-frame render. FFmpeg applies the path in one pass with `sendcmd`,
which keeps CPU cost near a plain re-encode.

Honest scope: this tracks the most prominent face (or the busiest region when
face detection finds nothing). It is not speaker diarisation and does not
understand multi-person split layouts.
"""

from __future__ import annotations

import math
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from . import ffmpeg, util

logger = util.log("reframe")

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


@dataclass
class Framing:
    mode: str
    backend: str
    aspect: str
    samples: list[float]
    keyframes: list[dict]
    face_ratio: float
    crop_width_ratio: float

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "backend": self.backend,
            "aspect": self.aspect,
            "samples": [round(s, 3) for s in self.samples],
            "keyframes": self.keyframes,
            "face_ratio": round(self.face_ratio, 3),
            "crop_width_ratio": round(self.crop_width_ratio, 4),
        }


def _iter_frames(video: Path, fps: float, width: int, height: int,
                 cancel: threading.Event | None,
                 start: float = 0.0, duration: float | None = None) -> Iterator["np.ndarray"]:
    """Yield BGR frames from a downscaled raw stream."""
    if np is None:
        raise RuntimeError("numpy is required for reframing")
    ffmpeg_bin, _ = ffmpeg.locate()
    cmd = [str(ffmpeg_bin), "-hide_banner", "-nostdin", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(video)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vf", f"fps={fps},scale={width}:{height},setsar=1",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=ffmpeg.CREATE_NO_WINDOW)
    frame_size = width * height * 3

    def _reader():
        assert proc.stdout is not None
        while True:
            data = proc.stdout.read(frame_size)
            if len(data) < frame_size:
                break
            yield np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)

    try:
        yield from _reader()
    finally:
        if cancel is not None and cancel.is_set():
            proc.terminate()
        try:
            proc.stdout and proc.stdout.close()
        except Exception:
            pass
        proc.wait()


def _face_boxes(gray) -> list[tuple[int, int, int, int]]:
    if cv2 is None:
        return []
    try:
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            return []
        boxes = cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5,
                                        minSize=(22, 22))
        return [tuple(int(v) for v in box) for box in boxes]
    except Exception:
        return []


def _saliency_center(frame, previous) -> tuple[float, float]:
    gray = frame.mean(axis=2) if frame.ndim == 3 else frame
    h, w = gray.shape[:2]
    if previous is not None and previous.shape == gray.shape:
        motion = np.abs(gray.astype(np.int16) - previous.astype(np.int16)).astype(np.float32)
    else:
        motion = np.zeros_like(gray, dtype=np.float32)
    gy, gx = np.gradient(gray.astype(np.float32))
    edges = np.hypot(gx, gy)
    weight = motion * 0.65 + edges * 0.35
    # Centre prior: a subject near the middle is more likely to matter.
    ys, xs = np.mgrid[0:h, 0:w]
    prior = np.exp(-(((xs - w / 2) / (w * 0.45)) ** 2 + ((ys - h / 2) / (h * 0.55)) ** 2))
    weight = weight * prior
    total = float(weight.sum())
    if total <= 1e-6:
        return 0.5, 0.5
    return float((weight * xs).sum() / total / w), float((weight * ys).sum() / total / h)


def _smooth(values: list[float], alpha: float = 0.35, deadband: float = 0.02,
            max_step: float = 0.06) -> list[float]:
    """Median-3 then exponential smoothing with a deadband and speed limit.

    The deadband stops micro-jitter; the step limit keeps the crop from
    teleporting across the frame between two samples.
    """
    if not values:
        return []
    medianed: list[float] = []
    for i in range(len(values)):
        window = values[max(0, i - 1): i + 2]
        medianed.append(sorted(window)[len(window) // 2])
    out = [medianed[0]]
    for value in medianed[1:]:
        target = value
        prev = out[-1]
        if abs(target - prev) < deadband:
            target = prev
        step = alpha * (target - prev)
        step = util.clamp(step, -max_step, max_step)
        out.append(util.clamp(prev + step, 0.0, 1.0))
    return out


def _keyframes(times: list[float], centers: list[float], threshold: float = 0.012) -> list[dict]:
    frames: list[dict] = []
    last = None
    for t, c in zip(times, centers):
        if last is None or abs(c - last) >= threshold:
            frames.append({"t": round(t, 3), "x": round(c, 4)})
            last = c
    return frames


def analyze(video: Path, duration: float, width: int, height: int, aspect: str,
            mode: str = "auto", sample_fps: float = 3.0,
            cancel: threading.Event | None = None,
            on_progress: Callable[[float, str], None] | None = None,
            start: float = 0.0) -> Framing:
    src_w, src_h = _display_size(width, height, aspect)
    ratio = _crop_width_ratio(src_w, src_h, aspect)

    sample_w = 320
    sample_h = max(2, int(round(sample_w * src_h / max(1, src_w) / 2)) * 2)
    frames = _iter_frames(video, sample_fps, sample_w, sample_h, cancel,
                          start=start, duration=duration)

    times: list[float] = []
    centers: list[float] = []
    face_hits = 0
    total = 0
    previous = None
    last_center = 0.5
    for index, frame in enumerate(frames):
        if cancel is not None and cancel.is_set():
            break
        gray = None
        chosen = None
        if mode in ("auto", "face") and cv2 is not None:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            boxes = _face_boxes(gray)
            if boxes:
                # Prefer the largest face, nudged toward the previous position
                # so two people do not steal the crop every other sample.
                best = None
                for (x, y, w, h) in boxes:
                    cx = (x + w / 2) / sample_w
                    score = (w * h) * (1.0 - 0.45 * abs(cx - last_center))
                    if best is None or score > best[0]:
                        best = (score, cx)
                if best:
                    chosen = best[1]
                face_hits += 1
        if chosen is None:
            chosen, _ = _saliency_center(frame, previous)
        previous = frame.mean(axis=2)
        times.append(index / sample_fps)
        centers.append(util.clamp(chosen, 0.0, 1.0))
        last_center = chosen
        total += 1
        if on_progress and index % 10 == 0:
            on_progress(util.clamp((index / sample_fps) / max(duration, 0.1), 0, 1),
                        f"Tracking subject {util.fmt_time(index / sample_fps)}")

    if not times:
        raise RuntimeError("Could not decode frames for reframing analysis.")

    face_ratio = face_hits / max(1, total)
    backend = "opencv-haar" if (cv2 is not None and face_hits) else "saliency"
    smoothed = _smooth(centers)
    keyframes = _keyframes(times, smoothed)
    if on_progress:
        on_progress(1.0, "Framing complete")
    return Framing(mode=mode, backend=backend, aspect=aspect, samples=times,
                   keyframes=keyframes, face_ratio=face_ratio, crop_width_ratio=ratio)


def _display_size(width: int, height: int, aspect: str) -> tuple[int, int]:
    return width, height


def _crop_width_ratio(width: int, height: int, aspect: str) -> float:
    """Fraction of source width kept for the requested output aspect."""
    try:
        aw, ah = (float(x) for x in aspect.split(":"))
    except ValueError:
        aw, ah = 9.0, 16.0
    target = aw / ah
    source = width / max(1, height)
    if target < source:
        # Taller than source: full height, crop width.
        keep = (height * target) / max(1, width)
    else:
        # Wider than source: full width (letterbox handled by the renderer).
        keep = 1.0
    return util.clamp(keep, 0.05, 1.0)
