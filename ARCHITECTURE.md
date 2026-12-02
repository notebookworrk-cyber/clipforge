# Architecture

## 1. Shape of the system

```
┌──────────────────────────────────────────────────────────────┐
│  web/  (vanilla ES modules, no build step)                   │
│  index.html · styles.css · app.js                             │
└───────────────▲──────────────────────────────────────────────┘
                │  HTTP + JSON, Range requests for video
┌───────────────┴──────────────────────────────────────────────┐
│  clipforge/server.py   stdlib ThreadingHTTPServer, 127.0.0.1 │
├──────────────────────────────────────────────────────────────┤
│  clipforge/jobs.py     job queue, one worker by default      │
├───────────────┬───────────────┬──────────────────────────────┤
│ ingest.py     │ transcribe.py │ highlights.py                │
│ audio.py      │ reframe.py    │ subtitles.py                 │
│ render.py     │ hardware.py   │ ffmpeg.py                    │
├───────────────┴───────────────┴──────────────────────────────┤
│  db.py (SQLite WAL)      config.py (paths, presets)          │
├──────────────────────────────────────────────────────────────┤
│  ffmpeg / ffprobe   ·   faster-whisper (CTranslate2)         │
│  OpenCV (Haar + saliency)   ·   libass (inside FFmpeg)       │
└──────────────────────────────────────────────────────────────┘
```

Everything runs in one Python process plus short-lived FFmpeg children. There is
no message broker, no separate worker service and no database server.

## 2. Why these choices

### No web framework

`http.server.ThreadingHTTPServer` serves the API and the static files. FastAPI +
Uvicorn would add two dependencies and a second process model for an app that
serves one user on loopback. The routing table is ~200 lines and every endpoint
is visible in one file.

### No frontend build step

The UI is three static files using ES modules and `fetch`. On a 2-core laptop,
`npm install` + a bundler dev server is a meaningful cost (disk, RAM, startup
time) for a UI with four views. Vanilla JS is also the reason the installer is
"Python plus FFmpeg" and nothing else.

This is a deliberate trade-off, not a claim that React is bad. If the UI grows
past ~2000 lines or needs complex state synchronisation, moving to a framework
with a build step becomes the right call.

### SQLite in WAL mode

One file, no server, safe concurrent reads while a job writes progress. Every
write uses a fresh connection, so a killed encode cannot leave a lock held.

Schema: `projects`, `clips`, `renders`, `settings`. JSON payload columns
(`info_json`, `transcript_json`, `payload_json`, `params_json`) keep the schema
stable while the analysis payloads evolve.

### Jobs on a thread pool with one worker

`analyze` always runs alone. Renders use `max_parallel_renders` (default 1).
Measured reason: one Whisper model (~200 MB resident) plus one FFmpeg encode
already saturates both cores and ~1 GB of RAM; two concurrent encodes on 8 GB
caused paging, which is slower than queueing.

Cancellation is cooperative: the UI sets a flag in the database, the job manager
sets a `threading.Event`, and `ffmpeg.run` terminates the child process as soon
as it observes the flag.

## 3. Data flow for one project

```
upload / path
   │
   ├─ probe ──▶ projects.info_json
   ├─ copy source ──▶ data/projects/<id>/source.mp4
   ├─ proxy (480p, CRF 30, faststart) ──▶ proxy.mp4
   ├─ audio (16 kHz mono PCM WAV) ──▶ audio.wav
   └─ poster frame ──▶ thumb.jpg
        │
analyse │
   ├─ faster-whisper ──▶ transcript.json  (words + segments + backend)
   ├─ RMS envelope (streamed s16le from FFmpeg, numpy windowing)
   ├─ silencedetect ──▶ pause spans
   ├─ scene detection on a 320p decode ──▶ cut timestamps
   ├─ candidate windows ──▶ 8 factors ──▶ score ──▶ clips table
   └─ poster per clip
        │
render  │
   ├─ reframe.analyze (proxy, 3 fps, 320 px) ──▶ keyframes [{t, x}]
   ├─ crop expression builder ──▶ "if(lt(t,…),…)…"
   ├─ ASS writer (clip-relative word timings)
   └─ one FFmpeg pass ──▶ renders/<slug>-<aspect>-<preset>-<hash>.mp4
```

## 4. Why the render is a single pass

A naive pipeline decodes the whole source, writes an intermediate, then encodes
it again — and often repeats that per clip. This one:

1. seeks with `-ss` **before** `-i`, so FFmpeg jumps to the keyframe before the
   clip and decodes only the clip's frames;
2. applies crop, scale, caption burn and audio normalisation in one filtergraph;
3. writes the final file directly, with no intermediate video.

The crop path is a *scalar expression over time*, which is why there is no
Python frame loop in the render. `crop_expression()` samples at most 140
keyframes and emits a nested `if(lt(t,…))` chain with linear interpolation
between points.

## 5. Failure behaviour

| Failure | Behaviour |
|---|---|
| HW encoder advertised but broken | Probe marks it unavailable; render retries on `libx264` and records a warning |
| Face detection finds nothing | Saliency fallback, warning in the UI |
| Reframe analysis crashes | Centre crop, warning in the UI |
| FFmpeg missing | `/api/health` and `--doctor` report it; import fails with an actionable message |
| No audio track | Import rejected with an explanation (transcription is impossible) |
| ASR model not downloaded | Clear message with the exact command to run |
| Process killed mid-job | Next start marks `queued`/`running` rows `interrupted`; nothing is silently "done" |
| Disk full during render | FFmpeg error surfaces in the job row; partial file is not registered as output |

## 6. Security model

- Binds to `127.0.0.1` only; no remote access, no auth, no telemetry.
- Static file serving resolves paths and rejects anything outside `web/`.
- Uploads are size-capped (12 GB) and written under `data/uploads/` with a
  sanitised name plus a random id.
- No shell=True anywhere; FFmpeg is invoked with an argument list.
- No network access in the core path after the model download.

## 7. Extending it

| Want to add | Touch |
|---|---|
| A new ASR backend | `transcribe.py` (`_pick_backend`, one function returning `Transcript`) |
| A new scoring signal | `highlights._score` — add a factor + weight, it appears in the UI automatically |
| A new caption style | `subtitles.STYLES` (data only, no code change) |
| A different output codec | `render._encoder_args` + `hardware.CANDIDATES` |
| A new job kind | `jobs.JobManager._run` + one route in `server.py` |
| A desktop shell | Wrap `python -m clipforge` in Tauri/webview; the API stays the same |
