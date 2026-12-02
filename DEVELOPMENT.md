# Development

## Layout

```
clipforge/
  __init__.py      version
  __main__.py      CLI: serve, --doctor, --download-model, --analyze
  config.py        paths, render presets, default settings
  util.py          atomic JSON, hashing, ids, logging, time formatting
  ffmpeg.py        binary discovery, ffprobe wrapper, cancellable runner
  hardware.py      CPU/RAM/GPU probe, real encoder benchmark, cache
  db.py            SQLite schema and queries
  ingest.py        copy, 480p proxy, 16 kHz audio, poster
  audio.py         RMS envelope, silencedetect, scene detection
  transcribe.py    faster-whisper, whisper.cpp, SRT import
  highlights.py    unit segmentation, 8-factor scoring, candidate selection
  reframe.py       face detection, saliency, smoothing, keyframes
  subtitles.py     ASS/SRT/VTT build, styles, cue grouping
  render.py        filtergraph, crop expression, single-pass encode, cache
  jobs.py          job manager, analyze/render/ingest stages
  server.py        HTTP API + static hosting, Range requests
web/               index.html, styles.css, app.js (no build step)
tools/             benchmark.py
tests/             unit + integration tests
research/          analysis, performance report, licence audit, roadmap
```

## Environment

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m clipforge --doctor
```

Python 3.10+ is required for `X | None` syntax and `dataclass` usage; 3.14 is
what this build is verified against.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

38 tests, ~8 s. Coverage:

| File | What it pins down |
|---|---|
| `test_highlights.py` | bounds, no-overlap, stable per-project ids, positive factors, empty input |
| `test_subtitles.py` | cue grouping, max words, orphan rebalancing, ASS header/escaping, karaoke tags, SRT/VTT |
| `test_reframe_render.py` | crop ratios, smoothing limits, keyframe compression, filter selection, encoder args |
| `test_db.py` | project/clip lifecycle, scoped replacement, settings whitelist, interrupted-job reaping |
| `test_integration.py` | real FFmpeg: probe → render 9:16 → render 16:9 → reframe → SRT import |

Integration tests generate their own 6 s synthetic source, so no external media
is required. They skip cleanly when FFmpeg is missing.

## Benchmark

```powershell
.\.venv\Scripts\python.exe tools\benchmark.py --source "D:\path\long.mp4" --minutes 3
```

Writes `research/benchmarks/benchmark.json` and `.md`. Close the app first;
concurrent encoding invalidates the numbers. The benchmark:

- builds a 3-minute source by stream-copying the input repeatedly;
- times transcription, envelope, silence detection, scene detection;
- times reframe analysis and four render variants;
- times a naive whole-file re-encode for comparison;
- computes VMAF for each encoder against a lossless encode of the same filter
  chain;
- samples CPU% and peak RSS of the whole process tree via `psutil`.

Never commit numbers you did not measure on the machine you claim.

## Adding a scoring signal

1. Compute the factor in `highlights._score`, clamped to 0..1.
2. Add it to `factors` and give it a weight (weights must sum to 1.0).
3. Add a reason string when the factor is high or low.
4. The UI shows `payload.factors` automatically — no frontend change needed.
5. Add a test that the value stays in bounds.

## Adding a caption style

Pure data. Add an entry to `subtitles.STYLES` with `label`, `font`, `size`
(fraction of output height), colours in ASS `&HAABBGGRR`, `bold`,
`border_style`, `outline_w`, `shadow`. The settings endpoint and the editor read
the dict, so nothing else changes.

## Adding an ASR backend

Implement a function with the same contract as `_faster_whisper`:

```python
def _my_backend(audio: Path, duration: float, settings: dict,
                cancel: threading.Event | None,
                on_progress: Progress | None) -> Transcript
```

Register it in `_pick_backend` and `available_backends`. Return real word
timings; if you cannot, set `approximate_timing=True` so the UI warns.

## Windows and FFmpeg gotchas

These cost real debugging time; do not rediscover them.

1. **Progress flags must come before inputs.** `ffmpeg.run` builds
   `ffmpeg -hide_banner -nostdin -y -progress pipe:1 -nostats <args>`. If you
   append `-progress` after the output path, FFmpeg treats it as an output
   option and the run fails.
2. **Paths inside filtergraphs need escaping.** `:` separates options and `\` is
   an escape character. Use `ffmpeg.filter_path()` for any path inside `-vf`.
3. **Pass `cwd` when referencing an ASS file by name.** Relative `subtitles=`
   filenames are resolved against the process working directory, so
   `render_clip` sets `cwd` to the render directory.
4. **Do not use PyAV for decoding.** faster-whisper's `decode_audio` calls
   `av.open(..., metadata_errors=...)`, which newer PyAV releases reject. We
   write a 16 kHz mono WAV with FFmpeg and pass a float32 numpy array to
   `model.transcribe`, which removes the dependency at runtime.
5. **`h264_mf` passes synthetic benchmarks.** It is fast but spends roughly 3x
   the bitrate of QSV at the same perceived quality, so `hardware.detect`
   excludes it from automatic selection.
6. **NVENC is often advertised and broken.** Always test by encoding; error text
   like "Driver does not support the required nvenc API version" is common on
   laptops that still list the encoder.
7. **`lanczos` is slower than it looks.** On a 1080→1920 upscale it cost ~20%
   more than `bicubic` during profiling, with no visible gain at delivered
   bitrates. That comparison came from a manual profiling run, not from
   `tools/benchmark.py`, so treat the percentage as indicative.

## Debugging a failed render

```powershell
.\.venv\Scripts\python.exe -m clipforge --doctor          # encoder status
Get-Content data\logs\clipforge.log -Tail 80              # last job messages
```

Every failed job stores the last few FFmpeg stderr lines in `renders.error`, and
the UI shows them. To reproduce outside the app, take the job's parameters and
run the same filtergraph manually with `-loglevel verbose`.

## Style rules

- Type hints everywhere; `from __future__ import annotations`.
- No bare `except:` — catch the specific error, or log and continue knowingly.
- Every long operation takes a `cancel: threading.Event` and an `on_progress`
  callback.
- Intermediate artefacts are cached on disk, never only in memory.
- Never claim a quality/perf property in a comment unless it was measured.

## Contributing

1. Fork, branch, implement, test.
2. Run the full test suite and, if you touch rendering, the benchmark.
3. Update the relevant document (`PERFORMANCE_REPORT.md` for perf claims,
   `IMPLEMENTATION_ROADMAP.md` for feature status).
4. Do not add a dependency without a licence entry in
   `research/OPEN_SOURCE_LICENSE_AUDIT.md`.
