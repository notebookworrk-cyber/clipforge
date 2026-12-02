"""Clip rendering: one FFmpeg pass per clip, crop path baked into the filtergraph.

Design constraints that make this fast on a 2-core laptop:
  * `-ss` before `-i` so decoding starts at the nearest keyframe, not at 0.
  * Only the requested range is decoded; a 45 s clip of a 90 min podcast never
    touches the remaining 89 minutes.
  * Crop, scale, burn-in and audio normalisation happen inside the same pass.
  * The reframe path is a scalar expression over `t`, so there is no Python
    per-frame loop and no intermediate video files.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import config, ffmpeg, hardware, reframe, subtitles, util

logger = util.log("render")


@dataclass
class RenderResult:
    output: Path
    cached: bool
    seconds: float
    encoder: str
    width: int
    height: int
    framing: dict | None
    warnings: list[str]


def output_dims(aspect: str, height: int) -> tuple[int, int]:
    try:
        aw, ah = (float(x) for x in aspect.split(":"))
    except ValueError:
        aw, ah = 9.0, 16.0
    width = int(round(height * aw / ah / 2) * 2)
    return max(2, width), max(2, int(height / 2) * 2)


def _even(value: float) -> int:
    return int(round(value / 2) * 2)


def crop_expression(keyframes: list[dict], src_w: int, crop_w: int,
                    duration: float, max_points: int = 140) -> str:
    """Build a time -> source-x expression for FFmpeg's crop filter."""
    usable = [kf for kf in keyframes if 0 <= kf.get("t", 0) <= duration + 0.5]
    if not usable:
        return str(max(0, (src_w - crop_w) // 2))
    if len(usable) > max_points:
        step = math.ceil(len(usable) / max_points)
        usable = usable[::step] + ([usable[-1]] if usable[-1] not in usable[::step] else [])
    points: list[tuple[float, float]] = []
    max_x = max(0.0, src_w - crop_w)
    for kf in usable:
        centre = util.clamp(float(kf.get("x", 0.5)), 0.0, 1.0)
        x = util.clamp(centre * src_w - crop_w / 2, 0.0, max_x)
        t = max(0.0, float(kf.get("t", 0)))
        if points and t <= points[-1][0]:
            continue
        points.append((t, _even(x)))
    if not points:
        return str(_even(max_x / 2))
    if points[0][0] > 0:
        points.insert(0, (0.0, points[0][1]))

    expr = str(int(points[-1][1]))
    for index in range(len(points) - 2, -1, -1):
        t0, x0 = points[index]
        t1, x1 = points[index + 1]
        span = t1 - t0
        if span <= 0.001 or x0 == x1:
            segment = str(int(x0))
        else:
            segment = f"({int(x0)}+{int(x1 - x0)}*(t-{t0:.3f})/{span:.3f})"
        expr = f"if(lt(t,{t1:.3f}),{segment},{expr})"
    return expr


def _encoder_args(name: str, crf: int, preset: str) -> list[str]:
    if name == "libx264":
        return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]
    if name == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", str(crf + 2), "-look_ahead", "0"]
    if name == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf), "-b:v", "0"]
    if name == "h264_mf":
        return ["-c:v", "h264_mf", "-b:v", "6M", "-quality", "80"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf)]


def build_filter(src_w: int, src_h: int, out_w: int, out_h: int, fps: float,
                 framing: dict | None, duration: float,
                 ass_name: str | None, src_fps: float | None = None) -> str:
    target = out_w / out_h
    source = src_w / max(1, src_h)
    parts: list[str] = []
    if target < source - 0.001:
        crop_w = _even(src_h * target)
        crop_h = _even(src_h)
        crop_w = min(crop_w, _even(src_w))
        x_expr = "0"
        if framing and framing.get("keyframes"):
            x_expr = crop_expression(framing["keyframes"], src_w, crop_w, duration)
        parts.append(f"crop=w={crop_w}:h={crop_h}:x='{x_expr}':y=0")
        parts.append(f"scale={out_w}:{out_h}:flags=bicubic")
    elif target > source + 0.001:
        fit_w = _even(out_h * source)
        parts.append(f"scale={fit_w}:{out_h}:flags=bicubic")
        parts.append(f"pad={out_w}:{out_h}:({out_w}-iw)/2:({out_h}-ih)/2:color=black")
    else:
        parts.append(f"scale={out_w}:{out_h}:flags=bicubic")
    parts.append("setsar=1")
    # Only resample when the source is faster than the delivery frame rate.
    if src_fps is None or src_fps > fps + 0.01:
        parts.append(f"fps={fps:.4f}")
    if ass_name:
        parts.append(f"subtitles=filename={ass_name}")
    parts.append("format=yuv420p")
    return ",".join(parts)


def render_clip(
    *,
    project_id: str,
    clip: dict,
    info: dict,
    source: Path,
    preview_source: Path | None,
    aspect: str = "9:16",
    preset_name: str = "standard",
    caption_style: str = "bold-white",
    caption_position: str = "bottom",
    burn_captions: bool = True,
    reframe_mode: str = "auto",
    words: list[dict] | None = None,
    encoder: str = "auto",
    cancel: threading.Event | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    force: bool = False,
) -> RenderResult:
    started = time.time()
    preset = config.PRESETS.get(preset_name, config.PRESETS["standard"])
    out_w, out_h = output_dims(aspect, preset.height)
    start = float(clip["start"])
    end = float(clip["end"])
    duration = max(0.5, end - start)
    src_w, src_h = int(info["width"]), int(info["height"])
    warnings: list[str] = []
    words = subtitles.clip_words(words or [], start, end)

    paths = config.Paths(project_id).ensure()
    clip_slug = util.safe_stem(clip.get("title") or clip["id"], clip["id"])[:40]
    key = util.stable_hash([
        str(source), source.stat().st_mtime if source.exists() else 0, round(start, 2),
        round(end, 2), aspect, preset_name, caption_style, caption_position,
        burn_captions, reframe_mode, encoder, len(words),
        util.stable_hash([[w["w"], round(w["s"], 2), round(w["e"], 2)] for w in words]),
    ])
    output = paths.renders / f"{clip_slug}-{aspect.replace(':','x')}-{preset_name}-{key}.mp4"
    ass_path = paths.renders / f"{clip_slug}-{key}.ass"

    if output.exists() and not force and output.stat().st_size > 1000:
        if on_progress:
            on_progress(1.0, "Cached")
        return RenderResult(output, True, 0.0, "cached", out_w, out_h, None, ["cached result"])

    # 1. Reframe path (analysis only reads the clip range from the small proxy).
    framing = None
    needs_crop = (out_w / out_h) < (src_w / max(1, src_h)) - 0.001
    if needs_crop and reframe_mode != "center":
        analysis_source = preview_source if preview_source and preview_source.exists() else source
        try:
            result = reframe.analyze(
                analysis_source, duration, src_w, src_h, aspect, mode=reframe_mode,
                sample_fps=3.0, cancel=cancel, start=start,
                on_progress=(lambda f, m: on_progress(0.0 + f * 0.18, m)) if on_progress else None,
            )
            framing = result.as_dict()
            if result.mode == "auto" and result.backend == "saliency":
                warnings.append("No faces found; used motion saliency for framing.")
        except Exception as exc:
            warnings.append(f"Reframe analysis failed ({exc}); falling back to centre crop.")
            framing = None

    # 2. Subtitles
    ass_name = None
    if burn_captions and words:
        subtitles.write_ass(ass_path, words, out_h, caption_style, caption_position, out_w)
        ass_name = ass_path.name

    # 3. Encode
    chosen = hardware.detect().chosen if encoder in ("auto", "", None) else encoder
    fps = min(float(info.get("fps") or 30.0), 60.0)
    vf = build_filter(src_w, src_h, out_w, out_h, fps, framing, duration, ass_name,
                      src_fps=float(info.get("fps") or 0))
    select_source = source
    audio_filters = "loudnorm=I=-14:TP=-1.5:LRA=11"
    if preview_source and preset_name == "preview" and preview_source.exists():
        select_source = preview_source

    def build(enc_name: str) -> list[str]:
        return [
            "-ss", f"{start:.3f}", "-i", select_source, "-t", f"{duration:.3f}",
            "-vf", vf,
            *_encoder_args(enc_name, preset.crf, preset.preset),
            "-c:a", "aac", "-b:a", preset.audio_bitrate, "-ac", "2", "-ar", "48000",
            "-af", audio_filters,
            "-movflags", "+faststart",
            output,
        ]

    def encode(enc_name: str) -> None:
        ffmpeg.run(
            build(enc_name),
            duration=duration,
            on_progress=(lambda f, s: on_progress(0.18 + f * 0.82, f"Encoding {int(f*100)}%"))
            if on_progress else None,
            cancel=cancel,
            cwd=ass_path.parent if ass_name else None,
        )

    try:
        encode(chosen)
        used = chosen
    except ffmpeg.FFmpegError as exc:
        if chosen == "libx264" or (cancel is not None and cancel.is_set()):
            raise
        warnings.append(f"{chosen} failed ({str(exc)[:120]}); retried with libx264.")
        encode("libx264")
        used = "libx264"

    if not output.exists() or output.stat().st_size < 1000:
        raise ffmpeg.FFmpegError("Encoder reported success but produced no output file.")
    if on_progress:
        on_progress(1.0, "Rendered")
    return RenderResult(output, False, round(time.time() - started, 2), used,
                        out_w, out_h, framing, warnings)


def make_clip_thumb(output: Path, target: Path, at: float = 1.0) -> None:
    try:
        ffmpeg.run(["-ss", f"{at:.2f}", "-i", output, "-frames:v", "1",
                    "-vf", "scale=480:-2", "-q:v", "4", target])
    except ffmpeg.FFmpegError:
        logger.warning("clip thumbnail failed for %s", output)
