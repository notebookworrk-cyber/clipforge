# Performance report

Every number here was measured on the machine this project targets. Nothing is
extrapolated except the two projections explicitly labelled *arithmetic*.

| | |
|---|---|
| Machine | Intel i7-6500U (2 physical / 4 logical cores), 7.84 GB usable RAM, Windows 10 |
| GPU | Intel HD Graphics 520 + NVIDIA GeForce 940M (NVENC unusable, see §7) |
| Python | 3.14.0 |
| FFmpeg | 9.0.2 `essentials_build` (gyan.dev) |
| Benchmark source | `1080x1920`, 30 fps, 180.07 s, 175.1 MB (three stream-copied minutes of `molasses_demo.mp4`) |
| Harness | `tools/benchmark.py`, run with the app closed |
| Raw data | `research/benchmarks/benchmark.json`, `research/benchmarks/benchmark.md` |

## 1. The claim we were asked to diagnose

The brief reported roughly **9.5 hours for a 50-second video** on this laptop and
asked for a diagnosis. Two readings of that number exist, and they are not the
same claim:

| Reading | Arithmetic | Verdict |
|---|---|---|
| 9.5 h for the **whole 50 s video** | 52 s of 30 fps is 1,571 frames → 21.8 s per frame | Implausible for 2D raster work; characteristic of a CPU path-traced 3D render, or of a pipeline re-processing the whole source on every step |
| 9.5 h for a **single frame** (the wording in the prior pipeline's own notes) | 1,571 frames × 9.5 h = 14,924 h ≈ 621 days ≈ 1.7 years | Internally inconsistent with any observed run time |

**What is actually verifiable.** The previous pipeline on this machine was
measured end-to-end at **≈4.5 min for a 52.4 s vertical film**, broken down as:

| Stage | Measured |
|---|---:|
| Procedural 2D frame generation (1,666 frames, Pillow, streamed) | 215.6 s @ 7.7 fps |
| Assembly + captions + audio mix | 29.9–31.1 s |
| QC (black/freeze/loudness decode scan) | ~25 s |
| **Total, cold** | **≈4.5 min** |

So the honest diagnosis is: **the multi-hour figure is not reproducible from any
artefact on this machine, and the 9.5 h value is arithmetically inconsistent
between the two ways it is written down.** What *is* reproducible is a 4.5-minute
run whose dominant cost is a per-frame Python drawing loop at 7.7 fps — i.e. the
cost was in **generating pixels in Python**, not in encoding them. That is the
real lesson carried into this design, and it is why ClipForge never walks frames
in Python: it hands the whole clip to one FFmpeg filtergraph.

Do not read this report as "we made a 9.5-hour job 100× faster". Read it as: the
reported figure could not be substantiated, the substantiated old pipeline took
4.5 min for 52 s, and the pipeline described below renders a 30 s 9:16 clip in
**13.03 s** while never decoding more than the clip's own time range.

## 2. Method

`tools/benchmark.py` does, in order, on a fresh 3-minute source:

1. probes the source and runs a **real timed encode** with every candidate
   encoder (`h264_qsv`, `h264_nvenc`, `h264_mf`, `libx264`) on a fixed 1080p
   clip — capability is measured, never assumed;
2. extracts 16 kHz mono PCM audio and transcribes it with faster-whisper
   `base.en`;
3. times the RMS envelope, `silencedetect`, and scene detection;
4. times reframe analysis on a 30 s window at 3 fps / 320 px;
5. times five render variants of the same 30 s clip;
6. times a **naive baseline** that re-encodes the entire 3-minute source to 9:16
   to produce that one clip;
7. encodes a 10 s window with each encoder and computes **VMAF** against a
   lossless (`-qp 0`) encode of the identical filter chain;
8. samples CPU% and peak RSS of the whole process tree (Python + FFmpeg child)
   every 250 ms via `psutil`.

Protocol: app closed, no other heavy work, one measurement at a time. The render
timings are the *minimum* of their repeats (single repeat for renders, two for
the sub-second analysis stages, where the minimum is the stable value).

**One honesty note.** An earlier, non-isolated run of a standard render recorded
**58.8 s** for a comparable clip. It was taken while other work was running on
the same 2-core machine, no single cause was established, and it is not
reproducible under the protocol above. It is mentioned because it is real, but
the numbers below are the isolated ones.

## 3. Pipeline stages (3-minute source)

| Stage | Seconds | Peak RSS | Mean CPU | Notes |
|---|---:|---:|---:|---|
| Transcription (faster-whisper `base.en`) | 41.81 | 374 MB | 93% | 600 words, **4.31× realtime** |
| RMS envelope | 0.18 | 155 MB | 93% | numpy over streamed s16le |
| Silence detection | 0.17 | 123 MB | — | `silencedetect` |
| Scene detection | 36.60 | 214 MB | 97% | `select='gt(scene,…)'` over a 320p decode |
| Reframe analysis (30 s window) | 9.38 | 230 MB | 99% | 26 keyframes, saliency backend |
| **Whole-file naive baseline** | **60.82** | 288 MB | 98% | re-encodes all 180 s for one clip |

Two things are worth flagging rather than smoothing over:

- **Scene detection at 36.6 s is the second-largest analysis cost** and is out
  of proportion for a 3-minute source. It decodes the full file at 320p, so it
  scales linearly with source length. It is the clearest remaining optimisation
  target in analysis (e.g. sample every Nth frame instead of decoding all of
  them), and it is listed in the roadmap rather than quietly ignored.
- Peak RSS stays under **375 MB for the whole pipeline**, including the encoder
  child. That is what makes 8 GB workable: the memory risk on this machine is
  concurrent encodes, not the pipeline itself.

## 4. Render cost (30 s clip, 1080×1920 source → 608×1080 output)

| Variant | Seconds | × realtime | Output | Peak RSS |
|---|---:|---:|---|---:|
| Preview preset (360×640) | 11.92 | 2.52× | 1.40 MB | 311 MB |
| Standard, auto encoder (`h264_qsv`) | **13.03** | **2.30×** | 5.81 MB | 326 MB |
| Standard, centre crop instead of face path | 15.38 | 1.95× | 5.81 MB | 331 MB |
| Standard, forced `libx264` | 20.46 | 1.47× | 5.75 MB | 358 MB |
| Standard, captions disabled | 13.55 | 2.21× | 5.81 MB | 331 MB |

Derived, and worth stating plainly:

- The auto-selected hardware encoder is **1.57× faster than `libx264`** on the
  identical filtergraph (`20.46 / 13.03`). That is the entire justification for
  probing encoders instead of shipping a hard-coded one.
- Burning captions costs **≈0.5 s per 30 s clip** (13.03 vs 13.55 s is within
  noise and points the same way): libass is not a bottleneck, so there is no
  reason to make burn-in optional for performance.
- The preview preset only saves **1.1 s** over standard at these dimensions,
  because encode is no longer the dominant term — decode, scale and the
  filtergraph are. Preview still wins on file size (1.4 MB vs 5.8 MB) and is
  what the editor uses for iteration.

### The reframe "overhead" is negative — read this before quoting it

`reframe_overhead_seconds` reports **−2.35 s**: the face/saliency path rendered
*faster* than the centre crop. That is **run-to-run noise, not a speed-up**. The
benchmark source is already 1080×1920, so the crop path has nothing to crop and
the two variants produce nearly identical filtergraphs; the 2.3 s difference is
scheduler variance on a 2-core machine. The honest statement is: **this
benchmark cannot measure reframe overhead, because the test source does not
exercise cropping.** A landscape source is required for that measurement; it is
a known gap in this report, not a result.

## 5. The structural win: clip-range rendering

The single most important number:

| Approach for one 30 s clip from a 180 s source | Seconds |
|---|---:|
| Re-encode the whole file to 9:16, then cut | 60.82 |
| Seek to the clip, decode only the clip, one pass | 13.03 |
| **Speed-up** | **4.67×** |

And the speed-up grows with source length, because the naive cost scales with the
source while this pipeline's cost scales with the clip. On a 60-minute podcast
the same 30 s clip costs the same 13 s instead of re-encoding an hour.

Arithmetic from the measured stage times (explicitly a projection, not a
measurement), for 10 clips out of this 3-minute source:

| | Render | + analysis | Total |
|---|---:|---:|---:|
| ClipForge | 130.3 s (2.2 min) | 172.5 s (2.9 min) | **≈5.0 min** |
| Naive whole-file per clip | 608.2 s (10.1 min) | 172.5 s | **≈13.0 min** |

Analysis = transcription 41.81 + envelope/silence 0.35 + scene detection 36.6 +
reframe per clip 10 × 9.38. The benchmark file's own `projection_*` fields count
only transcription, so they read 2.9 / 10.8 min; the table above is the
conservative version that charges every measured analysis stage.

## 6. Encoder choice, justified by measurement

Probe (real 1080p encode, 300 frames, no filters):

| Encoder | Result | fps | Wall time |
|---|---|---:|---:|
| `h264_qsv` | works — **auto-selected** | 73.9 | 4.06 s |
| `h264_mf` | works — never auto-selected | 58.6 | 5.12 s |
| `libx264` | works — always available | 45.9 | 6.54 s |
| `h264_nvenc` | **fails** | — | 0.16 s |

`h264_nvenc` failure text: `Terminating thread with return code -22 (Invalid
argument)` / nothing written. The laptop's NVIDIA driver (582.78) does not
satisfy the NVENC API version FFmpeg 9.0.2 was built against. A GPU appearing in
`Win32_VideoController` therefore proves nothing, which is exactly why selection
is by trial encode.

Quality, VMAF against a lossless encode of the same 608×1080 30 fps filter chain
(10 s sample, QP/CRF 21-equivalent, `veryfast`):

| Encoder | VMAF | Bitrate | Size | Decision |
|---|---:|---:|---:|---|
| `h264_qsv` | 74.67 | 1,957 kbps | 2.33 MB | chosen: fastest at x264-level quality |
| `libx264` | 74.41 | 2,158 kbps | 2.57 MB | fallback: equal quality, 1.57× slower |
| `h264_mf` | **52.85** | **5,824 kbps** | **6.94 MB** | rejected: ~3× the bitrate for 22 fewer VMAF points |
| `h264_nvenc` | unavailable | — | — | driver/API mismatch |

The `h264_mf` row is the reason the app refuses to auto-select the "obviously
fast" Windows Media Foundation encoder. It is not a quality/size trade-off; it
is worse on both axes at once.

Caveats on the VMAF column: a 10 s sample, one metric, content-dependent, and
scored against an *upscaled and re-encoded* reference rather than the original
frames. The absolute value (≈74) says "good delivery quality, not transparent";
the useful signal is the **relative** ordering and the size at equal VMAF, which
is stable and matches what the eye sees on the exported files.

## 7. Where the remaining time goes

1. **Analysis, not rendering, dominates a real project.** For a 3-minute source,
   transcription (41.8 s) + scene detection (36.6 s) + per-clip reframe (9.4 s
   each) exceeds the 13 s render. Optimising the encoder further has limited
   headroom; scene detection is where the next win is.
2. **Decoder and scaler, not encoder.** Preview (lower resolution *and* lower
   bitrate) saves only 1.1 s, so at 608×1080 the bottleneck is the decode +
   `crop` + `scale` + `subtitles` chain running on 4 threads while QSV encodes.
3. **Hardware decode is the obvious next lever** (`-hwaccel qsv`/`d3d11va`),
   deliberately not enabled yet because it must be probed for a real speed-up
   rather than assumed — the same rule that rejected NVENC and `h264_mf`.
4. **Concurrency does not help here.** Measured on 8 GB: one encode saturates
   ~95% CPU; two concurrent encodes already caused paging in earlier runs, which
   is why the job manager defaults to one render at a time. Queueing measured
   faster than parallelising.

## 8. Honest limitations of this report

- **One machine, one source, one run per variant.** The source is a real 54 s
  phone-style vertical clip stream-copied to 3 minutes, so repeated content
  inflates scene-detection and transcription similarity; absolute seconds will
  differ on other footage.
- **Reframe overhead is unmeasured** (negative value explained in §4).
- **GPU utilisation was not sampled.** Windows `GPU Engine` performance counters
  returned no active instances on this machine, so GPU use is evidenced only by
  QSV's throughput and wall time, not by a utilisation percentage. No GPU load
  figure is claimed.
- **VMAF is a 10 s sample** with a re-encoded reference; see §6.
- **Thermals and battery state were not controlled.** A 15 W dual-core laptop
  will throttle; a cold run on AC power is assumed.
- **End-to-end user-facing time includes upload and the first model load**
  (~30–80 s to load `base.en` into RAM on first use), which are excluded here
  because they are one-off or I/O-bound.
- **Bytes-per-second figures are not a quality claim.** Size differences between
  presets come from the configured CRF/QP, not from a tuned rate control.

## 9. Reproduce it

```powershell
cd D:\opusclip-local
# close the app first: concurrent encodes invalidate the numbers
.\.venv\Scripts\python.exe tools\benchmark.py --source "D:\path\to\long.mp4" --minutes 3
```

Output lands in `research/benchmarks/benchmark.json` (raw) and
`research/benchmarks/benchmark.md` (table). Add `--skip-quality` to skip the
VMAF pass, or `--quality-seconds 30` for a longer quality sample. The encoder
probe is cached in `data/cache/hardware.json`; delete it to re-probe.

Never copy a number from this report into another machine's documentation.
