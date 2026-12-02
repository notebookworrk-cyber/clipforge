# Open-source licence audit

Every runtime dependency and model used by ClipForge, with its actual licence.
Versions were read from the working virtual environment, not from documentation.

**Bottom line for redistribution:** ClipForge's own code can be MIT. It *invokes*
FFmpeg as a separate executable and does not link against it, so the GPL build of
FFmpeg that this machine uses does not make the app GPL. If you bundle FFmpeg
with a distributed build, the combined distribution falls under that build's
licence (GPLv3 for `gyan.dev essentials`), so bundle an LGPL build or ship
instructions instead. No proprietary component, model or API is required.

## 1. Application code

| Component | Licence | Notes |
|---|---|---|
| ClipForge engine + UI (this repository) | **MIT** (see `LICENSE`) | Original code, clean-room implementation |
| `clipforge/*.py`, `web/*`, `tools/*`, `tests/*` | MIT | No third-party source copied into the tree |

## 2. Runtime dependencies

| Package | Version | Licence | Why it is here | Redistribution |
|---|---|---|---|---|
| Python | 3.14 | PSF-2.0 | Interpreter | Free to redistribute |
| `numpy` | 2.5.4 | BSD-3-Clause | RMS envelope, sample handling | Yes, with notice |
| `opencv-python-headless` | 5.0.0.93 | Apache-2.0 (OpenCV) + MIT (wrapper) | Face detection, saliency | Yes, with notice |
| `faster-whisper` | 1.2.1 | MIT | ASR front end | Yes |
| `ctranslate2` | 4.8.5 | MIT | Whisper inference engine | Yes |
| `onnxruntime` | 1.31.1 | MIT | VAD model runtime used by faster-whisper | Yes |
| `tokenizers` | 0.23.3 | Apache-2.0 | Whisper tokeniser | Yes |
| `huggingface_hub` / `hf-xet` | 2.4.0 / 1.8.0 | Apache-2.0 | Model download | Yes |
| `av` (PyAV) | 19.0.2 | BSD-3-Clause | Pulled in by faster-whisper; **not used** by ClipForge (we pass float32 samples directly) | Yes |
| `psutil` | 7.2.2 | BSD-3-Clause | Benchmark resource sampling (dev tool) | Yes |
| `tqdm`, `filelock`, `fsspec`, `packaging`, `PyYAML`, `protobuf`, `flatbuffers`, `anyio`, `httpx2`, `h11`, `httpcore2`, `idna`, `certifi`/`truststore`, `typing_extensions`, `click`, `colorama` | transitive | MIT / BSD / Apache-2.0 | Dependency graph only | Yes |

No package in the tree is copyleft. Nothing requires a commercial licence.

## 3. External binaries

| Binary | Version on this machine | Licence | Distribution note |
|---|---|---|---|
| FFmpeg | 9.0.2 `essentials_build` (gyan.dev) | **GPLv3** (built with x264/x265) | Invoked as a subprocess. If you redistribute a bundle containing it, the bundle must satisfy GPLv3 (source offer). For a permissive bundle, use an LGPL-only build. |
| `ffprobe` | same build | GPLv3 | Same as above |
| libass | bundled with FFmpeg | ISC | Permissive |
| libvmaf | bundled with FFmpeg | BSD-2-Clause-Patent | Benchmark only |
| `whisper.cpp` CLI | optional, user-supplied | MIT | Not shipped |

The app **locates** FFmpeg rather than shipping it: `FFMPEG_BIN`/`FFMPEG_DIR`
environment variables, then `tools/ffmpeg/bin/ffmpeg.exe`, then `PATH`, then two
known local install locations on this machine. That is why the app itself stays
MIT.

## 4. Models

| Model | Source | Licence | Size | Shipped? |
|---|---|---|---|---|
| Whisper `base.en` / `tiny.en` / `small` (CTranslate2 conversion) | Systran/faster-whisper-* on Hugging Face, converted from OpenAI Whisper | **MIT** (OpenAI Whisper weights) | ~145 MB (`base.en`) | No — downloaded on first use into `models/` |
| Silero VAD (bundled with faster-whisper) | snakers4/silero-vad | **MIT** | ~2 MB | No — installed with the package |
| OpenCV Haar cascade `frontalface_default` | OpenCV repository | Apache-2.0 (data files distributed with OpenCV) | ~900 KB | No — part of `opencv-python-headless` |

All models are free for commercial use with attribution where required. There is
no non-commercial or research-only model in the pipeline.

## 5. Fonts

ClipForge ships **no font files**. Captions reference font *names* that the
operating system provides:

| Style | Font name | Reality |
|---|---|---|
| Bold white, Karaoke yellow | Arial | Licensed with Windows; fine to *use* for rendering, cannot be redistributed |
| Boxed, Minimal | Segoe UI | Same |

Consequence: rendered video may use Arial, which is normal end-user behaviour,
but a redistributed *build* must not contain the font files. If you want a
fully redistributable default, change `subtitles.STYLES[...]["font"]` to an
OFL font you bundle (e.g. Inter or Open Sans) and install it for the process.

## 6. Things deliberately not used

| Option | Reason |
|---|---|
| OpenAI / Anthropic / ElevenLabs APIs | Paid, requires keys, contradicts the local-only requirement |
| `openai-whisper` (PyTorch) | ~2 GB of wheels, slower on 2 CPU cores, no benefit over CTranslate2 here |
| MediaPipe | Larger install; Haar + saliency met the accuracy bar for v0.1 |
| pyannote diarisation | Model licence is fine (MIT for the toolkit) but weights require accepting terms on HF and the memory cost is real on 8 GB |
| yt-dlp based URL import | Legally/ToS sensitive; would need authorisation checks. Not shipped |
| Any "viral score" model | No public dataset, and pretending a heuristic is a predictor would be dishonest |

## 7. Attribution text for redistributors

If you publish a build of this project, include at minimum:

```
ClipForge — MIT Licence.
Uses FFmpeg (https://ffmpeg.org) invoked as a separate process.
Speech recognition: faster-whisper (MIT) and OpenAI Whisper weights (MIT).
Computer vision: OpenCV (Apache-2.0).
Numerics: NumPy (BSD-3-Clause).
```

If you bundle FFmpeg, add its licence text and a written offer for the
corresponding source, or switch to an LGPL build with the optional GPL components
disabled.
