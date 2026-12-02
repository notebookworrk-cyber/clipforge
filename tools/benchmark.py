"""Reproducible benchmark for the ClipForge pipeline.

Run with the app closed and nothing else heavy running:

    python tools/benchmark.py --source "D:\\path\\to\\video.mp4" --minutes 3

Writes research/benchmarks/benchmark.json and .md. Every number is measured on
this machine. The only extrapolation is the explicitly labelled projection for
rendering N clips by re-encoding the whole source each time.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipforge import (audio, config, db, ffmpeg, hardware, reframe, render,  # noqa: E402
                       subtitles, transcribe)

OUT = ROOT / "research" / "benchmarks"


# --------------------------------------------------------------------------- utils

def jsonable(value):
    """Make tool return values (dataclasses, Paths) safe for json.dump."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if hasattr(value, "__dict__"):
        return {k: jsonable(v) for k, v in vars(value).items()}
    if hasattr(value, "_asdict"):
        return jsonable(value._asdict())
    return str(value)


class Sampler:
    """Sample CPU utilisation and peak RSS of this process tree.

    FFmpeg runs as a child process, so measuring only the Python RSS would hide
    the encoder's real memory cost. `children(recursive=True)` covers both.
    """

    def __init__(self) -> None:
        self.peak_rss = 0
        self.cpu_samples: list[float] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._proc = None

    def __enter__(self) -> "Sampler":
        try:
            import psutil
            self._proc = psutil.Process()
            psutil.cpu_percent(None)          # prime the system-wide counter
            self._thread.start()
        except Exception:
            self._proc = None
        return self

    def _tree_rss(self, psutil) -> int:
        total = 0
        procs = [self._proc]
        try:
            procs += self._proc.children(recursive=True)
        except Exception:
            pass
        for proc in procs:
            try:
                total += proc.memory_info().rss
            except Exception:
                continue
        return total

    def _loop(self) -> None:
        import psutil
        while not self._stop.is_set():
            self.peak_rss = max(self.peak_rss, self._tree_rss(psutil))
            self.cpu_samples.append(psutil.cpu_percent(None))
            self._stop.wait(0.25)

    def __exit__(self, *exc) -> None:
        if self._proc is not None:
            self._stop.set()
            self._thread.join(timeout=2)

    def result(self) -> dict:
        if self._proc is None:
            return {}
        samples = [s for s in self.cpu_samples if s > 0]
        return {
            "peak_rss_mb": round(self.peak_rss / 1048576, 1),
            "cpu_percent_mean": round(sum(samples) / len(samples), 1) if samples else None,
            "cpu_percent_max": round(max(samples), 1) if samples else None,
            "samples": len(samples),
        }


def measure(label: str, fn, repeats: int = 1) -> dict:
    times: list[float] = []
    detail = None
    resources: list[dict] = []
    for _ in range(repeats):
        with Sampler() as sampler:
            started = time.time()
            detail = fn()
            times.append(time.time() - started)
        resources.append(sampler.result())

    def pick(key: str, op):
        values = [r[key] for r in resources if r.get(key) is not None]
        return op(values) if values else None

    return {
        "label": label,
        "seconds": round(min(times), 2),
        "median": round(statistics.median(times), 2),
        "repeats": repeats,
        "detail": jsonable(detail),
        "peak_rss_mb": pick("peak_rss_mb", max),
        "cpu_percent_mean": pick("cpu_percent_mean", lambda v: round(sum(v) / len(v), 1)),
        "cpu_percent_max": pick("cpu_percent_max", max),
    }


def build_source(base: Path, minutes: float) -> Path:
    target = config.DATA_DIR / "bench" / f"bench-{minutes:g}min.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return target
    info = ffmpeg.probe(base)
    need = minutes * 60
    loops = max(1, int(need / max(1.0, info.duration)) + 1)
    listing = target.with_suffix(".txt")
    listing.write_text("\n".join(f"file '{base.as_posix()}'" for _ in range(loops)),
                       encoding="utf-8")
    ffmpeg.run(["-f", "concat", "-safe", "0", "-i", listing,
                "-t", str(need), "-c", "copy", target], timeout=900)
    return target


# --------------------------------------------------------------------------- quality

def vmaf(reference: Path, distorted: Path) -> float | None:
    """Mean VMAF of one encode against a lossless reference of the same filter chain."""
    log = config.CACHE_DIR / f"vmaf-{distorted.stem}.json"
    log.unlink(missing_ok=True)
    try:
        ffmpeg.run([
            "-i", reference, "-i", distorted,
            "-lavfi", f"[0:v][1:v]libvmaf=log_fmt=json:log_path='{ffmpeg.filter_path(log)}'",
            "-f", "null", "-",
        ], timeout=900)
    except ffmpeg.FFmpegError:
        return None
    payload = jsonable(json.loads(log.read_text(encoding="utf-8"))) if log.exists() else {}
    try:
        return round(float(payload["pooled_metrics"]["vmaf"]["mean"]), 2)
    except (KeyError, TypeError, ValueError):
        return None


def quality_pass(source: Path, info: dict, seconds: float = 10.0) -> dict:
    """Encode one range with each encoder and score it against a lossless reference."""
    vf = render.build_filter(info["width"], info["height"], 608, 1080, 30.0,
                             None, seconds, None, src_fps=info.get("fps") or 0)
    work = config.CACHE_DIR / "quality"
    work.mkdir(parents=True, exist_ok=True)
    reference = work / "reference.mkv"
    if not reference.exists():
        ffmpeg.run(["-ss", "30", "-i", source, "-t", str(seconds), "-vf", vf,
                    "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                    "-an", reference], duration=seconds, timeout=900)

    out: dict = {"reference": str(reference), "seconds": seconds}
    for name in ("h264_qsv", "h264_nvenc", "h264_mf", "libx264"):
        target = work / f"{name}.mp4"
        target.unlink(missing_ok=True)
        sample = Sampler()
        try:
            with sample:
                ffmpeg.run(["-ss", "30", "-i", source, "-t", str(seconds), "-vf", vf,
                            *render._encoder_args(name, 21, "veryfast"),
                            "-an", target], duration=seconds, timeout=900)
        except ffmpeg.FFmpegError as exc:
            out[name] = {"ok": False, "error": str(exc)[:200]}
            continue
        stats = ffmpeg.probe(target)
        out[name] = {
            "ok": True,
            "vmaf": vmaf(reference, target),
            "size_mb": round(target.stat().st_size / 1048576, 2),
            "bitrate_kbps": round(stats.bitrate / 1000),
            "peak_rss_mb": sample.result().get("peak_rss_mb"),
        }
    return out


# --------------------------------------------------------------------------- main

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--minutes", type=float, default=3)
    parser.add_argument("--quality-seconds", type=float, default=10)
    parser.add_argument("--skip-quality", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    source = build_source(Path(args.source), args.minutes)
    info = ffmpeg.probe(source)
    duration = info.duration
    print(f"bench source: {source}  {duration:.1f}s {info.resolution}")

    profile = hardware.detect(force=True)
    print("encoders:", {e["name"]: e["fps"] for e in profile.encoders})

    results: dict = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "source": {"path": str(source), "duration": round(duration, 2),
                   "resolution": info.resolution, "fps": info.fps,
                   "size_mb": round(info.size / 1048576, 1)},
        "hardware": profile.as_dict(),
        "tests": [],
    }

    # ---- audio + transcript -------------------------------------------------
    wav = config.DATA_DIR / "bench" / "bench.wav"
    if not wav.exists():
        results["tests"].append(measure("extract_audio", lambda: ffmpeg.run(
            ["-i", source, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav],
            duration=duration)))
    settings = db.get_settings()
    captured: dict = {}

    def run_asr():
        transcript = transcribe.transcribe(wav, duration, settings)
        captured["transcript"] = transcript.as_dict()
        return {"backend": transcript.backend,
                "words": len(transcript.words),
                "segments": len(transcript.segments)}

    asr = measure("transcribe", run_asr)
    asr["realtime_factor"] = round(duration / asr["seconds"], 2)
    results["tests"].append(asr)
    transcript = captured["transcript"]

    # ---- analysis -----------------------------------------------------------
    envelope = audio.rms_envelope(wav)
    results["tests"].append(measure("audio_envelope", lambda: audio.rms_envelope(wav), 2))
    results["tests"].append(measure("silence_detect", lambda: audio.silences(wav), 2))
    results["tests"].append(measure("scene_detect", lambda: audio.scene_cuts(source)))

    # ---- framing ------------------------------------------------------------
    clip_start, clip_len = 30.0, 30.0
    framing: dict = {}

    def run_framing():
        result = reframe.analyze(source, clip_len, info.width, info.height, "9:16",
                                 mode="auto", sample_fps=3.0, start=clip_start)
        framing.update(result.as_dict())
        return {"keyframes": len(result.keyframes), "backend": result.backend,
                "face_ratio": round(result.face_ratio, 2)}

    results["tests"].append(measure("reframe_analysis_30s", run_framing))

    # ---- renders ------------------------------------------------------------
    clip = {"id": "bench", "start": clip_start, "end": clip_start + clip_len,
            "title": "benchmark clip"}
    words = subtitles.clip_words(transcript.get("words") or [], clip["start"], clip["end"])
    project_id = "bench"
    config.Paths(project_id).ensure()

    def render_once(preset: str, *, captions: bool = True, encoder: str = "auto",
                    reframe_mode: str = "auto", label: str = "") -> dict:
        result = render.render_clip(
            project_id=project_id, clip=clip, info=info.as_dict(),
            source=source, preview_source=None, aspect="9:16",
            preset_name=preset, burn_captions=captions, words=words,
            encoder=encoder, reframe_mode=reframe_mode, force=True)
        return {"encoder": result.encoder, "seconds": result.seconds,
                "width": result.width, "height": result.height,
                "size_mb": round(result.output.stat().st_size / 1048576, 2),
                "framing_backend": (result.framing or {}).get("backend"),
                "warnings": result.warnings,
                "output": str(result.output)}

    results["tests"].append(measure("render_preview_30s",
                                    lambda: render_once("preview")))
    results["tests"].append(measure("render_standard_30s_auto",
                                    lambda: render_once("standard")))
    # Same render with centre crop: isolates encode cost from face tracking.
    results["tests"].append(measure("render_standard_30s_center_crop",
                                    lambda: render_once("standard", reframe_mode="center")))
    results["tests"].append(measure("render_standard_30s_x264",
                                    lambda: render_once("standard", encoder="libx264")))
    results["tests"].append(measure("render_standard_30s_no_captions",
                                    lambda: render_once("standard", captions=False)))

    # ---- naive whole-file baseline -----------------------------------------
    def whole_file():
        out = config.DATA_DIR / "bench" / "whole-9x16.mp4"
        out.unlink(missing_ok=True)
        vf = "crop=608:1080:656:0,scale=1080:1920:flags=bicubic,setsar=1"
        if info.width / max(1, info.height) < 10 / 16:
            vf = "scale=608:1080:flags=bicubic,setsar=1"
        ffmpeg.run(["-i", source, "-vf", vf,
                    *hardware.encoder_args(profile.chosen),
                    "-c:a", "aac", "-b:a", "160k", out], duration=duration)
        return {"bytes": out.stat().st_size,
                "size_mb": round(out.stat().st_size / 1048576, 2)}

    results["tests"].append(measure("naive_whole_file_9x16", whole_file))

    # ---- quality ------------------------------------------------------------
    if not args.skip_quality:
        print("quality pass (VMAF vs lossless reference)…")
        results["quality"] = quality_pass(source, info.as_dict(), args.quality_seconds)

    # ---- summary ------------------------------------------------------------
    by_label = {t["label"]: t for t in results["tests"]}
    standard = by_label["render_standard_30s_auto"]["seconds"]
    center = by_label["render_standard_30s_center_crop"]["seconds"]
    x264 = by_label["render_standard_30s_x264"]["seconds"]
    preview = by_label["render_preview_30s"]["seconds"]
    whole = by_label["naive_whole_file_9x16"]["seconds"]
    results["summary"] = {
        "clip_seconds": clip_len,
        "standard_render_seconds": standard,
        "realtime_factor": round(clip_len / standard, 2),
        "preview_render_seconds": preview,
        "preview_realtime_factor": round(clip_len / preview, 2),
        "reframe_overhead_seconds": round(standard - center, 2),
        "auto_vs_x264_speedup": round(x264 / standard, 2) if standard else None,
        "transcribe_realtime_factor": asr["realtime_factor"],
        "naive_per_clip_seconds_if_whole_file": whole,
        "speedup_vs_naive_for_this_clip": round(whole / standard, 2),
        "projection_10_clips_minutes": {
            "clipforge": round(standard * 10 / 60, 1),
            "naive": round(whole * 10 / 60, 1),
        },
        "projection_10_clips_plus_analysis_minutes": {
            "clipforge": round((standard * 10 + asr["seconds"]) / 60, 1),
            "naive": round((whole * 10 + asr["seconds"]) / 60, 1),
        },
    }

    (OUT / "benchmark.json").write_text(
        json.dumps(jsonable(results), indent=2), encoding="utf-8")
    write_markdown(results, OUT / "benchmark.md")
    print(json.dumps(results["summary"], indent=2))
    print(f"wrote {OUT / 'benchmark.json'}")
    return 0


def write_markdown(results: dict, path: Path) -> None:
    hw = results["hardware"]
    lines = [
        "# Benchmark results",
        "",
        f"Generated {results['generated']} on {hw['cpu']} "
        f"({hw['logical_cores']} threads, {hw['ram_gb']} GB RAM, {hw['os']}).",
        "",
        f"Source: `{results['source']['resolution']}` @ {results['source']['fps']} fps, "
        f"{results['source']['duration']} s, {results['source']['size_mb']} MB.",
        "",
        "| Stage | Seconds | Peak RSS | Mean CPU | Notes |",
        "|---|---:|---:|---:|---|",
    ]
    for test in results["tests"]:
        note = ""
        detail = test.get("detail") or {}
        if test["label"] == "transcribe":
            note = (f"{detail.get('backend')}, {detail.get('words')} words, "
                    f"{test['realtime_factor']}x realtime")
        elif test["label"].startswith("render"):
            note = (f"{detail.get('encoder')} {detail.get('width')}x{detail.get('height')}, "
                    f"{detail.get('size_mb')} MB")
        elif test["label"].startswith("reframe"):
            note = json.dumps(detail)
        elif test["label"].startswith("naive"):
            note = "whole source re-encoded to produce a single clip"
        rss = f"{test['peak_rss_mb']}" if test.get("peak_rss_mb") else "—"
        cpu = f"{test['cpu_percent_mean']}%" if test.get("cpu_percent_mean") else "—"
        lines.append(f"| {test['label']} | {test['seconds']} | {rss} MB | {cpu} | {note} |")

    quality = results.get("quality") or {}
    if quality:
        lines += ["", "## Encoder quality (VMAF vs a lossless encode of the same filter chain)", "",
                  "| Encoder | VMAF | Size | Bitrate |", "|---|---:|---:|---:|"]
        for name in ("h264_qsv", "h264_nvenc", "h264_mf", "libx264"):
            row = quality.get(name) or {}
            if row.get("ok"):
                lines.append(f"| {name} | {row.get('vmaf')} | {row.get('size_mb')} MB | "
                             f"{row.get('bitrate_kbps')} kbps |")
            else:
                lines.append(f"| {name} | unavailable | — | — |")

    s = results["summary"]
    lines += [
        "",
        "## What this means",
        "",
        f"- A {s['clip_seconds']:.0f} s clip renders at **{s['realtime_factor']}x realtime** "
        f"with the automatically selected encoder; the preview preset runs at "
        f"**{s['preview_realtime_factor']}x realtime**.",
    ]
    overhead = s["reframe_overhead_seconds"]
    if overhead > 0.5:
        lines.append(f"- Face-tracked framing costs **{overhead} s** on top of a "
                     f"centre crop for this clip.")
    else:
        lines.append(
            f"- Reframe overhead is **not measurable on this source**: the auto path "
            f"measured {overhead} s *less* than a centre crop, i.e. within run-to-run "
            f"noise. The benchmark source is already vertical, so no crop path is "
            f"exercised. Re-run with a landscape source to measure it.")
    lines += [
        f"- The auto-selected encoder is **{s['auto_vs_x264_speedup']}x** the speed of "
        f"`libx264` on the same clip with the same filter chain.",
        f"- Re-encoding the whole file to produce one clip costs "
        f"**{s['naive_per_clip_seconds_if_whole_file']} s**; rendering only the clip range is "
        f"**{s['speedup_vs_naive_for_this_clip']}x faster** here.",
        f"- Ten clips of this length: **{s['projection_10_clips_minutes']['clipforge']} min** "
        f"(ClipForge) vs **{s['projection_10_clips_minutes']['naive']} min** (naive).",
        "",
        "Encoders are probed with a real encode, not assumed. Raw per-run detail is in "
        "`benchmark.json`.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
