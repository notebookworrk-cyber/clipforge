"""Local speech-to-text with pluggable backends.

Priority: faster-whisper (pure pip install, word timestamps) -> whisper.cpp
(single exe, useful when pip cannot build) -> imported SRT/VTT. There is no
cloud backend on purpose: no keys, no quota, no upload.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config, ffmpeg, util

logger = util.log("asr")


class ASRUnavailable(RuntimeError):
    pass


@dataclass
class Word:
    w: str
    s: float
    e: float
    p: float = 0.0

    def as_dict(self) -> dict:
        return {"w": self.w, "s": round(self.s, 3), "e": round(self.e, 3), "p": round(self.p, 3)}


@dataclass
class Segment:
    s: float
    e: float
    text: str

    def as_dict(self) -> dict:
        return {"s": round(self.s, 3), "e": round(self.e, 3), "text": self.text}


@dataclass
class Transcript:
    backend: str
    model: str
    language: str
    duration: float
    words: list[Word] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    approximate_timing: bool = False

    @property
    def text(self) -> str:
        return " ".join(s.text.strip() for s in self.segments).strip()

    def as_dict(self) -> dict:
        return {
            "backend": self.backend,
            "model": self.model,
            "language": self.language,
            "duration": round(self.duration, 3),
            "approximate_timing": self.approximate_timing,
            "text": self.text,
            "segments": [s.as_dict() for s in self.segments],
            "words": [w.as_dict() for w in self.words],
        }


def _whisper_cpp_exe() -> Path | None:
    base = config.TOOLS_DIR / "whisper"
    for name in ("whisper-cli.exe", "main.exe", "whisper.exe", "whisper-cli"):
        direct = base / name
        if direct.is_file():
            return direct
    if base.is_dir():
        for candidate in base.rglob("*.exe"):
            if "whisper" in candidate.name.lower() or candidate.name.lower() in ("main.exe",):
                return candidate
    found = shutil.which("whisper-cli") or shutil.which("whisper.cpp")
    return Path(found) if found else None


def _whisper_cpp_model(model: str) -> Path | None:
    name = model if model.startswith("ggml-") else f"ggml-{model}.bin"
    for path in (
        config.MODELS_DIR / name,
        config.TOOLS_DIR / "whisper" / name,
        config.MODELS_DIR / f"{model}.bin",
    ):
        if path.is_file():
            return path
    return None


def available_backends() -> dict:
    backends = {}
    try:
        import faster_whisper  # noqa: F401
        backends["faster-whisper"] = True
    except Exception:
        backends["faster-whisper"] = False
    exe = _whisper_cpp_exe()
    model = _whisper_cpp_model("base.en")
    backends["whisper.cpp"] = bool(exe and model)
    backends["srt"] = True
    backends["has_ffmpeg"] = True
    try:
        ffmpeg.locate()
    except ffmpeg.FFmpegError:
        backends["has_ffmpeg"] = False
    return backends


def _pick_backend(requested: str) -> str:
    available = available_backends()
    if requested in ("faster-whisper", "whisper.cpp"):
        if not available.get(requested):
            raise ASRUnavailable(
                f"The {requested} backend is not installed. "
                + ("Run: python -m pip install faster-whisper"
                   if requested == "faster-whisper"
                   else "Run the model download step to fetch whisper-cli + ggml-base.en.bin")
            )
        return requested
    if available["faster-whisper"]:
        return "faster-whisper"
    if available["whisper.cpp"]:
        return "whisper.cpp"
    raise ASRUnavailable(
        "No local speech model is installed. Install faster-whisper "
        "(python -m pip install faster-whisper) or download the whisper.cpp bundle, "
        "or import an SRT file for this project."
    )


Progress = Callable[[float, str], None]


def transcribe(audio: Path, duration: float, settings: dict,
               cancel: threading.Event | None = None,
               on_progress: Progress | None = None) -> Transcript:
    backend = _pick_backend(settings.get("asr_backend", "auto"))
    logger.info("transcribing with %s", backend)
    if backend == "faster-whisper":
        return _faster_whisper(audio, duration, settings, cancel, on_progress)
    return _whisper_cpp(audio, duration, settings, cancel, on_progress)


def _read_wav_mono16k(path: Path) -> "object":
    """Read our own 16 kHz mono WAV as float32 without PyAV.

    faster-whisper's decoder goes through PyAV, whose API drifted across
    versions; passing samples directly removes that failure mode and one
    decode pass.
    """
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getframerate() != 16000:
            raise ASRUnavailable("Internal audio must be 16 kHz mono PCM.")
        frames = handle.readframes(handle.getnframes())
    samples = np.frombuffer(frames, dtype="<i2").astype("float32") / 32768.0
    return samples


def _faster_whisper(audio: Path, duration: float, settings: dict,
                    cancel: threading.Event | None,
                    on_progress: Progress | None) -> Transcript:
    from faster_whisper import WhisperModel
    try:
        from faster_whisper.vad import get_vad_model  # noqa: F401
        vad_available = True
    except Exception:
        vad_available = False

    model_name = settings.get("asr_model", "base.en")
    language = settings.get("asr_language", "en") or None
    if language == "auto":
        language = None
    try:
        model = WhisperModel(
            model_name,
            device=settings.get("asr_device", "cpu"),
            compute_type=settings.get("asr_compute_type", "int8"),
            download_root=str(config.MODELS_DIR),
            cpu_threads=max(1, (__import__("os").cpu_count() or 4) - 1),
        )
    except Exception as exc:
        raise ASRUnavailable(
            f"Could not load Whisper model '{model_name}': {exc}. "
            "The first run downloads it from Hugging Face; check your connection "
            "or run: python -m clipforge --download-model"
        ) from exc

    samples = _read_wav_mono16k(audio)
    segments_iter, info = model.transcribe(
        samples,
        language=language,
        beam_size=1,
        best_of=1,
        vad_filter=vad_available,
        vad_parameters={"min_silence_duration_ms": 400},
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    words: list[Word] = []
    segments: list[Segment] = []
    for seg in segments_iter:
        if cancel is not None and cancel.is_set():
            raise ffmpeg.FFmpegError("Cancelled by user", "", -2)
        text = (seg.text or "").strip()
        if text:
            segments.append(Segment(float(seg.start), float(seg.end), text))
        for word in (seg.words or []):
            token = (word.word or "").strip()
            if token:
                words.append(Word(token, float(word.start), float(word.end),
                                  float(getattr(word, "probability", 0.0) or 0.0)))
        if on_progress:
            on_progress(util.clamp((seg.end or 0) / max(duration, 0.001), 0, 1),
                        f"Transcribing {util.fmt_time(seg.end or 0)}")
    if on_progress:
        on_progress(1.0, "Transcription complete")
    return Transcript("faster-whisper", model_name, info.language or (language or "auto"),
                      duration, words, segments)


def _parse_hhmmss(value: str) -> float:
    match = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", value)
    if not match:
        return 0.0
    h, m, s, frac = match.groups()
    return int(h) * 3600 + int(m) * 60 + int(s) + float("0." + frac)


def _whisper_cpp(audio: Path, duration: float, settings: dict,
                 cancel: threading.Event | None,
                 on_progress: Progress | None) -> Transcript:
    exe = _whisper_cpp_exe()
    model_name = settings.get("asr_model", "base.en")
    model_path = _whisper_cpp_model(model_name)
    if not exe or not model_path:
        raise ASRUnavailable("whisper.cpp binary or model file is missing.")

    out_prefix = audio.with_suffix("")
    language = settings.get("asr_language", "en")
    args = [
        str(exe), "-m", str(model_path), "-f", str(audio),
        "-oj", "-of", str(out_prefix), "-ml", "1",
        "-l", "auto" if language in ("auto", "", None) else language,
        "-pp",
    ]
    logger.info("whisper.cpp: %s", " ".join(args))
    import subprocess
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=ffmpeg.CREATE_NO_WINDOW)
    assert proc.stdout is not None
    tail: list[str] = []
    for line in proc.stdout:
        if cancel is not None and cancel.is_set():
            proc.terminate()
            raise ffmpeg.FFmpegError("Cancelled by user", "", -2)
        tail.append(line.rstrip())
        match = re.search(r"progress\s*=\s*(\d+)%", line)
        if match and on_progress:
            on_progress(int(match.group(1)) / 100.0, f"Transcribing {int(match.group(1))}%")
    proc.wait()
    if proc.returncode != 0:
        raise ASRUnavailable("whisper.cpp failed:\n" + "\n".join(tail[-20:]))

    payload = util.read_json(out_prefix.with_suffix(".json"), default={}) or {}
    words: list[Word] = []
    segments: list[Segment] = []
    for item in payload.get("transcription", []):
        text = (item.get("text") or "").strip()
        offsets = item.get("offsets") or {}
        start = float(offsets.get("from", 0)) / 1000.0
        end = float(offsets.get("to", 0)) / 1000.0
        if not text:
            continue
        words.append(Word(text, start, end, 0.0))
    # Rebuild sentence-like segments from word gaps so captions read naturally.
    for word in words:
        if segments and word.s - segments[-1].e < 0.8 and len(segments[-1].text) < 90:
            segments[-1].text += " " + word.w
            segments[-1].e = word.e
        else:
            segments.append(Segment(word.s, word.e, word.w))
    if on_progress:
        on_progress(1.0, "Transcription complete")
    return Transcript("whisper.cpp", model_name, language or "auto", duration,
                      words, segments)


# --------------------------------------------------------------------------- subtitles import

_SRT_BLOCK = re.compile(
    r"(\d+)\s*\n(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})[^\n]*\n(.*?)(?=\n\s*\n|\Z)",
    re.S,
)


def import_subtitles(path: Path, duration: float) -> Transcript:
    raw = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    segments: list[Segment] = []
    for match in _SRT_BLOCK.finditer(raw):
        start = _parse_hhmmss(match.group(2))
        end = _parse_hhmmss(match.group(3))
        text = re.sub(r"<[^>]+>", "", match.group(4)).strip()
        text = re.sub(r"\s+", " ", text)
        if text and end > start:
            segments.append(Segment(start, end, text))
    if not segments:
        raise ValueError("No cues found. Supported: SubRip (.srt) with HH:MM:SS,mmm timings.")
    words = approximate_words(segments)
    return Transcript("srt-import", path.name, "unknown", duration, words, segments,
                      approximate_timing=True)


def approximate_words(segments: list[Segment]) -> list[Word]:
    """Distribute a cue's duration across its words by character length.

    Imported subtitles have no word timing; this is honest approximation, and
    the transcript carries `approximate_timing: true` so the UI can say so.
    """
    words: list[Word] = []
    for seg in segments:
        tokens = seg.text.split()
        if not tokens:
            continue
        weights = [max(1, len(t)) for t in tokens]
        total = sum(weights)
        cursor = seg.s
        span = max(0.05, seg.e - seg.s)
        for token, weight in zip(tokens, weights):
            dur = span * weight / total
            words.append(Word(token, cursor, cursor + dur, 0.5))
            cursor += dur
    return words
