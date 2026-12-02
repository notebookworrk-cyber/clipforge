# Implementation roadmap

Status of every capability promised in the brief, with the code that implements
it. "Done" means it runs end-to-end on this machine and has a test or a verified
run behind it. Nothing in this table is a stub.

## v0.1 — shipped

| # | Capability | Status | Implementation |
|---|---|---|---|
| 1 | Import MP4/MOV/MKV/WEBM and anything FFmpeg reads | **Done** | `ingest.py`, `/api/projects`, `/api/projects/upload` |
| 2 | Probe metadata (duration, fps, rotation, audio layout) | **Done** | `ffmpeg.probe`, `tests/test_integration.py` |
| 3 | 480p preview proxy + poster + 16 kHz audio | **Done** | `ingest._make_proxy`, `_make_thumb`, `_extract_audio` |
| 4 | Local word-level transcription | **Done** | `transcribe.py`, faster-whisper `base.en`, 180 words on the 54 s fixture |
| 5 | whisper.cpp backend | **Done (optional)** | `transcribe._whisper_cpp`; needs a user-supplied binary + `ggml-*.bin` |
| 6 | SRT import fallback | **Done** | `transcribe.import_subtitles`, timing marked approximate |
| 7 | Pause and scene-cut detection | **Done** | `audio.silences`, `audio.scene_cuts` |
| 8 | Heuristic highlight scoring with visible factors | **Done** | `highlights.py`, 8 weighted factors, reasons per clip |
| 9 | Ranked candidate list, non-overlapping | **Done** | `generate_candidates` (IoU ≤ 0.45, target duration, min/max bounds) |
| 10 | Manual clip creation | **Done** | `POST /api/projects/{id}/clips` |
| 11 | 9:16 / 1:1 / 4:5 / 16:9 output | **Done** | `render.output_dims`, crop or pad per aspect |
| 12 | Face-aware reframing | **Done** | `reframe.py` (Haar + smoothing), applied as an FFmpeg time expression |
| 13 | Saliency fallback when no face is found | **Done** | `reframe._saliency_center`, warning surfaced in the UI |
| 14 | Burned captions, 4 styles, 3 positions | **Done** | `subtitles.build_ass`, verified by frame inspection |
| 15 | Word-highlight (karaoke) captions | **Done** | ASS `\kf` tags, `karaoke-yellow` style |
| 16 | SRT + VTT export | **Done** | `subtitles.build_srt/build_vtt`, `/api/clips/{id}/subtitles.*` |
| 17 | Clip editor (trim, aspect, framing, style, position, quality) | **Done** | `openEditor` in `web/app.js` |
| 18 | Batch render queue with progress, cancel and retry | **Done** | `jobs.py`, `/api/jobs`, `POST /api/jobs/{id}/retry`, queue view |
| 19 | Multi-select batch render | **Done** | `selected` flag on clips, `POST /api/projects/{id}/render-selected`, checkbox + toolbar in the project view |
| 20 | Encoder selection by real measurement | **Done** | `hardware.test_encoder` encodes a fixed 1080p file and times it |
| 21 | CPU fallback | **Done** | `libx264` always available; failed HW encode is retried on x264 |
| 22 | Result cache keyed by render parameters | **Done** | `render.render_clip` cache key over range, filters, captions and word timings + `force` |
| 23 | Interrupted-job and interrupted-project recovery | **Done** | `db.init` marks orphaned jobs `interrupted` and returns mid-stage projects to a usable stage with an explanation |
| 24 | Progress + cancellation plumbing | **Done** | `ffmpeg.run` (`-progress pipe:1`), `threading.Event`, job cancel API |
| 25 | Licence audit | **Done** | `research/OPEN_SOURCE_LICENSE_AUDIT.md` |
| 26 | Unit + integration tests | **Done** | 38 tests, `python -m unittest discover -s tests` |
| 27 | Reproducible benchmark | **Done** | `tools/benchmark.py` → `research/benchmarks/benchmark.json` |
| 28 | Keyword topics + real word-timing API | **Done** | `highlights.top_keywords` (frequency, not topic modelling), `GET /api/projects/{id}/words`; the editor preview groups those words with the same rules as the burn-in |

## v0.2 — next, in priority order

| # | Work | Why | Notes |
|---|---|---|---|
| 1 | Speaker diarisation | Captions that name the speaker; better clip boundaries in interviews | Needs a small diarisation model; must be lazy-loaded and unloaded after analysis to protect 8 GB |
| 2 | Multi-person layout | 9:16 with two speakers stacked when both faces are active | Requires tracking two boxes and a different filtergraph (vstack of two crops) |
| 3 | Optional LLM re-ranking via Ollama | Better titles and ordering than heuristics | Must be disabled by default, and must not run while Whisper is resident |
| 4 | Word-level caption editor | Fix a misheard word without re-running ASR | Store an editable transcript overlay per clip |
| 5 | Project export/import bundle | Move a project between machines | JSON + rendered files, no absolute paths |
| 6 | Windows launcher + tray | Double-click start without a terminal | `run.ps1` exists; a small Tauri/exe wrapper is the natural next step |
| 7 | Two-pass loudnorm | Accurate EBU R128 without a second full decode | Cache the measured values per source |
| 8 | Hardware decode (`-hwaccel qsv/d3d11va`) | Decode is now the remaining CPU cost | Only enable when the measured decode path is faster; must be probed, not assumed |

## v1.0 — product hardening

- Proxy-based editing that never blocks on the source file being online.
- Resumable renders at the segment level.
- Multi-track audio (mix or pick a channel) for recordings with separate mics.
- Colour/levels presets and a brand kit (logo overlay, intro/outro).
- Packaging: signed installer, bundled LGPL FFmpeg, bundled OFL font.
- Localisation of the UI.

## Deliberately out of scope

- Cloud rendering, accounts, teams, billing.
- Any feature that requires uploading footage to a third party.
- "Virality prediction" marketed as fact. The score stays explainable and
  labelled as a heuristic.
- Automatic downloading of third-party videos from streaming platforms.

## Known defects / accepted limitations

| Item | State | Plan |
|---|---|---|
| Face tracking loses profiles and non-human subjects | Accepted | Saliency fallback + roadmap item 2 |
| `loudnorm` single-pass is approximate | Accepted, documented | Two-pass in v0.2 |
| Very long sources (>2 h) keep one Whisper transcript in memory | Works, ~tens of MB | Stream segments to disk if it becomes a problem |
| SRT-imported captions have estimated word timings | Labelled in UI | Real ASR is the fix |
| `h264_mf` is never auto-selected | Intentional | It measured ~3x the bitrate of QSV at equal quality |
| Reframe analysis reads the proxy, so a 4K source is framed from 480p | Accepted | Crop coordinates are ratio-based, so this is safe; analyse the source if faces are small in frame |
| Scene detection decodes the whole source | Measured 36.6 s for a 3-min file — the largest analysis cost after ASR | Sample every Nth frame instead of decoding all of them (v0.2) |
| The published benchmark cannot measure reframe overhead | Its source is already vertical, so no crop path is exercised | Re-run `tools/benchmark.py` with a landscape source before quoting an overhead figure |
