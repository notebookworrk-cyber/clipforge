# ClipForge

A free, local, open-source alternative to Opus Clip for Windows. Point it at a long recording: it transcribes the audio, proposes ranked short clips, reframes them to vertical with face tracking, burns word-timed captions, and renders them in a queue.

**No account, no subscription, no API key, no upload.**

> **Status:** active development. 38 unit tests pass; performance was measured on a 2-core i7-6500U / 8 GB laptop, including an encoder probe on the actual hardware.

```
long video → local Whisper → heuristic scoring → face-aware 9:16 → one-pass MP4
```

## What it does

| Area | Behaviour |
|---|---|
| Import | MP4, MOV, MKV, WEBM — anything FFmpeg reads; drag-drop, picker or local path |
| Analysis | Word-level transcription, pause detection, scene-cut detection, keyword summary |
| Clips | Ranked candidates with duration, title, reason and the eight factor scores behind the number |
| Reframing | 9:16, 1:1, 4:5, 16:9; face-aware crop with motion-saliency fallback and centre crop |
| Captions | Four styles, three positions, optional burn-in, word highlight, SRT + VTT export |
| Editor | Trim, aspect, framing mode, caption style/position, preview vs standard render |
| Batch | Multi-select render queue with progress, cancel, retry and download |
| Hardware | Encoder chosen by a timed encode; QSV/NVENC only when they actually work, x264 fallback |

## Stack

Python 3.11+, PyAV/OpenCV/NumPy, faster-whisper with whisper.cpp and imported SRT/VTT as fallbacks, FFmpeg, small HTML/CSS/JS web UI, standard-library HTTP server, SQLite job state.

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m clipforge --download-model base.en
.\run.ps1
```

Open <http://127.0.0.1:8765/>. Check hardware capability first:

```powershell
.\run.ps1 -Doctor
```

One probe on the target laptop: `h264_qsv` 73.9 fps, `h264_nvenc` unavailable (old driver), `h264_mf` 58.6 fps, `libx264` 45.9 fps. These numbers are indicative, not guarantees.

Full details: `INSTALLATION.md`, `DEVELOPMENT.md`, `ARCHITECTURE.md`.

## Architecture

```mermaid
flowchart LR
  A[Input video] --> B[Ingest + FFprobe]
  B --> C[Local ASR<br/>faster-whisper / whisper.cpp / SRT]
  C --> D[Highlight scoring]
  D --> E[Face-aware reframing]
  E --> F[Caption generation]
  F --> G[Render queue]
  G --> H[Vertical MP4 + SRT/VTT]
```

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Measured: **38 tests pass in ~12 s**. `pytest` is not required.

## Known limitations

- Windows-focused; hardware acceleration depends on installed drivers.
- Transcription quality depends on the chosen local model size and available RAM.
- Face-aware cropping degrades when no face is detected; motion-saliency fallback is used.
- The local Whisper model is not included in the repository; download it with the CLI.

## Roadmap

1. Model manager UI with size and language guidance.
2. Per-clip manual caption editing in the browser.
3. Optional CLI batch mode for scripted pipelines.
4. Cross-platform encoder probe references for Linux/macOS.

## Licence

MIT. See `LICENSE`. Third-party model licences are documented in `research/OPEN_SOURCE_LICENSE_AUDIT.md`.
