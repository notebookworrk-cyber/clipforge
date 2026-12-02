"""Hardware probing with real encode tests.

Encoder listings lie on old GPUs: `h264_nvenc` is compiled in but the driver
may reject it. We therefore verify each candidate by actually encoding a short
synthetic clip and timing it, and cache the result.
"""

from __future__ import annotations

import ctypes
import os
import platform
import subprocess
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any

from . import config, ffmpeg, util

logger = util.log("hardware")

# Ordered by expected throughput on this class of machine. libx264 is the
# always-available fallback and is never removed from the list.
CANDIDATES = ["h264_qsv", "h264_nvenc", "h264_mf", "libx264"]

_QUALITY = {
    "h264_qsv": ["-global_quality", "24"],
    "h264_nvenc": ["-preset", "p4", "-cq", "24", "-b:v", "0"],
    "h264_mf": ["-b:v", "5M"],
    "libx264": ["-preset", "veryfast", "-crf", "22"],
}


@dataclass
class EncoderTest:
    name: str
    ok: bool
    seconds: float
    fps: float
    error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class HardwareProfile:
    cpu: str
    physical_cores: int
    logical_cores: int
    ram_gb: float
    os: str
    python: str
    ffmpeg_version: str
    encoders: list[dict] = field(default_factory=list)
    chosen: str = "libx264"
    gpus: list[str] = field(default_factory=list)
    probed_at: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def _total_ram_gb() -> float:
    if os.name == "nt":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return round(stat.ullTotalPhys / (1024 ** 3), 2)
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3, 2)
    except (AttributeError, ValueError):
        return 0.0


def _gpus() -> list[str]:
    if os.name != "nt":
        return []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=20, creationflags=ffmpeg.CREATE_NO_WINDOW,
        )
        return [line.strip() for line in out.stdout.splitlines()
                if line.strip() and "virtual display" not in line.lower()]
    except Exception:
        return []


def _ffmpeg_version() -> str:
    try:
        ffmpeg_bin, _ = ffmpeg.locate()
        out = subprocess.run([str(ffmpeg_bin), "-version"], capture_output=True, text=True,
                             creationflags=ffmpeg.CREATE_NO_WINDOW)
        return out.stdout.splitlines()[0][:120] if out.stdout else "unknown"
    except Exception:
        return "missing"


def _probe_clip() -> Path:
    """A real 1080p encode to measure against.

    Synthetic `testsrc2` generated on the fly is CPU-bound and made QSV look
    slower than x264, which contradicts measurements on real footage. Encoding
    a fixed file removes frame generation from the timing.
    """
    path = config.CACHE_DIR / "probe_1080p30.mp4"
    if path.exists() and path.stat().st_size > 10_000:
        return path
    ffmpeg.run([
        "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=10",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-pix_fmt", "yuv420p", "-an", path,
    ], timeout=180)
    return path


def test_encoder(name: str, seconds: float = 10.0) -> EncoderTest:
    """Encode the fixed 1080p probe to null and measure real throughput."""
    started = time.time()
    try:
        probe = _probe_clip()
        ffmpeg.run([
            "-i", probe, "-t", str(seconds),
            "-c:v", name, *_QUALITY.get(name, []), "-an", "-f", "null", os.devnull,
        ], timeout=120)
    except ffmpeg.FFmpegError as exc:
        detail = "\n".join(exc.stderr.splitlines()[-4:])
        return EncoderTest(name, False, round(time.time() - started, 2), 0.0, detail)
    except Exception as exc:  # missing ffmpeg, permissions, ...
        return EncoderTest(name, False, round(time.time() - started, 2), 0.0, str(exc))
    elapsed = max(1e-6, time.time() - started)
    return EncoderTest(name, True, round(elapsed, 2), round((30 * seconds) / elapsed, 1))


def detect(force: bool = False) -> HardwareProfile:
    cached = util.read_json(config.HARDWARE_CACHE)
    if cached and not force:
        return HardwareProfile(**{k: v for k, v in cached.items()
                                  if k in HardwareProfile.__dataclass_fields__})

    tests = [test_encoder(name) for name in CANDIDATES]
    by_name = {t.name: t for t in tests}
    x264 = by_name.get("libx264")
    chosen = "libx264"
    # Prefer a hardware encoder that is genuinely faster, but never h264_mf by
    # default: it wins synthetic throughput tests while spending 2-3x the
    # bitrate for the same perceived quality (measured on real footage).
    for candidate in ("h264_qsv", "h264_nvenc"):
        test = by_name.get(candidate)
        # Content-dependent: on detailed real footage QSV was 2x faster than
        # x264 while this synthetic probe shows near parity. Accept it unless
        # it is drastically slower, which would mean a software fallback.
        if test and test.ok and (not x264 or test.fps >= 0.7 * x264.fps):
            chosen = candidate
            break
    if chosen == "libx264" and (not x264 or not x264.ok):
        fallback = next((t for t in tests if t.ok), None)
        chosen = fallback.name if fallback else "libx264"

    profile = HardwareProfile(
        cpu=platform.processor() or platform.machine(),
        physical_cores=os.cpu_count() or 1,
        logical_cores=os.cpu_count() or 1,
        ram_gb=_total_ram_gb(),
        os=f"{platform.system()} {platform.release()}",
        python=platform.python_version(),
        ffmpeg_version=_ffmpeg_version(),
        encoders=[t.as_dict() for t in tests],
        chosen=chosen,
        gpus=_gpus(),
        probed_at=time.time(),
    )
    util.write_json(config.HARDWARE_CACHE, profile.as_dict())
    return profile


def encoder_args(name: str) -> list[str]:
    """Encoder-specific quality arguments used by the render module."""
    return ["-c:v", name, *_QUALITY.get(name, ["-preset", "veryfast", "-crf", "21"])]
