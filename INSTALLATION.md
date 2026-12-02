# Installation (Windows)

ClipForge needs three things: **Python**, **FFmpeg**, and about 500 MB of disk
for the speech model. There is no installer, no account and no API key.

## 1. Requirements

| Item | Minimum | Notes |
|---|---|---|
| Windows | 10 or 11, 64-bit | Developed and measured on Windows 10 |
| CPU | Any x86-64 with 2 cores | 2 cores / 4 threads is the tested floor |
| RAM | 8 GB | 6 GB may work with `tiny.en`; 4 GB is not recommended |
| Disk | 2 GB free for the app + models | Renders go in `data/projects/` |
| GPU | **Optional** | Intel QSV or NVIDIA NVENC used only if a real encode succeeds |
| Python | 3.10–3.14, 64-bit | 3.14 is what this build was verified on |
| FFmpeg | 6.0 or newer, with libass | Any build; `gyan.dev essentials` is fine |

## 2. Install FFmpeg

Pick one:

```powershell
winget install Gyan.FFmpeg
```

or download a build and unzip it, then either add `bin` to `PATH` or point the
app at it:

```powershell
setx FFMPEG_BIN "D:\tools\ffmpeg\bin\ffmpeg.exe"
```

Verify:

```powershell
ffmpeg -version
```

The app also looks in `tools\ffmpeg\bin\ffmpeg.exe` inside the repository.

## 3. Install ClipForge

```powershell
cd D:\opusclip-local
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` is intentionally short: `numpy`, `opencv-python-headless`,
`faster-whisper`, `psutil`.

## 4. Download the speech model

```powershell
.\.venv\Scripts\python.exe -m clipforge --download-model base.en
```

This downloads ~145 MB once into `models\`. Nothing else is downloaded at
runtime. Alternatives:

| Model | Size | Speed on i7-6500U | When to use |
|---|---|---|---|
| `tiny.en` | ~75 MB | fastest | slow machine, clear audio, English |
| `base.en` | ~145 MB | **default** | best speed/accuracy balance |
| `small.en` | ~480 MB | slower (not benchmarked here) | difficult audio, accented speech |
| `base` (no `.en`) | ~145 MB | default for | non-English audio; set language to `auto` |

## 5. Check the machine

```powershell
.\.venv\Scripts\python.exe -m clipforge --doctor
```

It prints the FFmpeg paths, CPU/RAM, GPUs, and a **real encode test** per
encoder. A GPU appearing in the list does not mean its encoder works; the
doctor output is the truth. On this laptop:

```
h264_qsv      73.9 fps
h264_nvenc    unavailable   (driver too old for NVENC API 13.1)
h264_mf       58.6 fps      (never auto-selected: ~3x the bitrate)
libx264       45.9 fps
```

(One probe run on this machine; encoder throughput varies by roughly 10–20%
between runs, so treat the exact fps as indicative.)

## 6. Run it

```powershell
.\run.ps1
```

or manually:

```powershell
.\.venv\Scripts\python.exe -m clipforge --port 8765
```

The UI opens at <http://127.0.0.1:8765/>. Use `--no-browser` to skip launching
the browser.

## 7. First project

1. Drop a video on the import panel, or paste a local path.
2. Wait for the proxy/audio step (a progress bar is shown).
3. Press **Analyse video**. The first run also loads the model (~30–80 s).
4. Pick a clip card → **Edit** → choose aspect, framing, caption style.
5. **Render clip** for final quality, or **Quick preview render** to check fast.
6. Download from the **Render queue**.

## 8. Where files live

| Path | Contents |
|---|---|
| `data\clipforge.db` | Projects, clips, jobs, settings |
| `data\projects\<id>\` | Source copy, proxy, audio, transcript, renders |
| `data\cache\` | Encoder probe clip, benchmark scratch |
| `models\` | Whisper weights |
| `data\logs\clipforge.log` | Structured log |

Back up the database and `data\projects\` to keep your work. Deleting a project
from the UI removes its folder.

## 9. Moving data to another drive

`C:` is small; the app already defaults to the repository location. To relocate:

```powershell
setx OPUSCLIP_DATA "E:\clipforge-data"
setx OPUSCLIP_MODELS "E:\clipforge-models"
```

Create both folders first. These must be set before starting the app.

## 10. Uninstall

Delete the folder. Nothing is written to the registry or to system directories.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `FFmpeg was not found` | Not on `PATH` | `setx FFMPEG_BIN "…\ffmpeg.exe"`, reopen the terminal |
| `No local speech model is installed` | Model missing | `--download-model base.en` |
| `Could not load Whisper model` | No network on first run, or Hugging Face blocked | Download once, or copy `models\` from another machine |
| Transcription is slow | 2-core CPU | Use `tiny.en`, or import an SRT file instead |
| `h264_nvenc unavailable` | Driver older than the encoder API FFmpeg was built against | Expected; QSV or x264 is used instead |
| Render fails with an unsupported filter | Old FFmpeg without libass | Use a newer build (`ffmpeg -filters | findstr subtitles`) |
| UI shows "hardware probe failed" | FFmpeg missing | Fix FFmpeg first |
| Import rejects the file | No audio track | Add audio, or supply an SRT and a separate audio file is still needed |
