"""Paths and tunable defaults.

Everything writable lives under DATA_DIR so the checkout stays clean and the
whole app can be moved or deleted without touching system directories.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _path_from_env(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser() if raw else default


DATA_DIR = _path_from_env("OPUSCLIP_DATA", ROOT / "data")
PROJECTS_DIR = DATA_DIR / "projects"
CACHE_DIR = DATA_DIR / "cache"
MODELS_DIR = _path_from_env("OPUSCLIP_MODELS", ROOT / "models")
TOOLS_DIR = ROOT / "tools"
WEB_DIR = ROOT / "web"
LOG_DIR = DATA_DIR / "logs"

for _d in (DATA_DIR, PROJECTS_DIR, CACHE_DIR, MODELS_DIR, TOOLS_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "clipforge.db"
HARDWARE_CACHE = DATA_DIR / "hardware.json"


@dataclass(frozen=True)
class RenderPreset:
    name: str
    height: int
    crf: int
    preset: str
    audio_bitrate: str = "160k"
    burn_captions: bool = True


PRESETS = {
    "preview": RenderPreset("preview", 640, 30, "ultrafast", "96k"),
    "standard": RenderPreset("standard", 1080, 21, "veryfast", "160k"),
    "high": RenderPreset("high", 1080, 18, "medium", "192k"),
}

ASPECTS = {
    "9:16": (9, 16),
    "1:1": (1, 1),
    "16:9": (16, 9),
    "4:5": (4, 5),
}

DEFAULT_SETTINGS: dict = {
    "asr_backend": "auto",          # auto | faster-whisper | whisper.cpp | srt
    "asr_model": "base.en",         # faster-whisper model name
    "asr_language": "en",
    "asr_device": "cpu",
    "asr_compute_type": "int8",
    "clip_min_seconds": 18.0,
    "clip_max_seconds": 60.0,
    "clip_target_seconds": 35.0,
    "max_candidates": 8,
    "reframe_mode": "auto",         # auto | face | saliency | center
    "reframe_sample_fps": 3.0,
    "caption_style": "bold-white",
    "caption_position": "bottom",
    "encoder": "auto",
    "max_parallel_renders": 1,
}


@dataclass
class Paths:
    """Per-project layout. All intermediate artifacts are kept (never temp-only)."""

    project_id: str

    @property
    def base(self) -> Path:
        return PROJECTS_DIR / self.project_id

    @property
    def source(self) -> Path:
        return self.base / "source.mp4"

    @property
    def proxy(self) -> Path:
        return self.base / "proxy.mp4"

    @property
    def audio(self) -> Path:
        return self.base / "audio.wav"

    @property
    def thumb(self) -> Path:
        return self.base / "thumb.jpg"

    @property
    def transcript(self) -> Path:
        return self.base / "transcript.json"

    @property
    def analysis(self) -> Path:
        return self.base / "analysis.json"

    @property
    def renders(self) -> Path:
        return self.base / "renders"

    @property
    def framedata(self) -> Path:
        return self.base / "framing.json"

    def ensure(self) -> "Paths":
        self.base.mkdir(parents=True, exist_ok=True)
        self.renders.mkdir(parents=True, exist_ok=True)
        return self
