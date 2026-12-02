# Opus Clip: independent technical analysis

**Scope of this document.** This is a clean-room analysis of publicly observable
behaviour of Opus Clip (opus.pro) as of late 2026, plus the engineering decisions
taken when reproducing that behaviour locally. It does **not** describe, and this
project does not use, Opus Clip's source code, private APIs, model weights,
prompts or internal architecture. Where a mechanism is not publicly documented,
the text says so and describes what could be reconstructed from observable
input/output behaviour instead.

The companion documents are:

- `PERFORMANCE_REPORT.md` — measured rendering performance on this machine.
- `OPEN_SOURCE_LICENSE_AUDIT.md` — every dependency and model, with licence terms.
- `IMPLEMENTATION_ROADMAP.md` — what is built, what is partial, what is next.

---

## 1. What the product does

Opus Clip takes a long recording (podcast, interview, webinar, stream VOD) and
returns a set of short vertical clips, each with:

| Output element | Observable behaviour |
|---|---|
| Clip boundaries | Chosen automatically, typically 15–90 s, aligned to sentence or topic edges |
| Clip title | Short generated headline describing the clip |
| "Virality" score | 0–100 number used to rank clips in the UI |
| Reframing | Subject kept inside a 9:16 frame that follows faces/action rather than a fixed centre crop |
| Captions | Word-level, animated, with a highlighted spoken word |
| Export | MP4 at platform-ready resolutions, plus subtitle files |
| Batch | Many clips rendered from one analysis, tracked in a queue |

Everything above is reproducible locally. The interesting engineering is not the
feature list; it is where the time goes and how the pipeline is structured.

## 2. The pipeline, reconstructed

Observable timings in the product imply a staged pipeline rather than a single
render pass. The stages that must exist for the output to look the way it does:

```
ingest ──▶ probe ──▶ audio extract ──▶ ASR (word timestamps)
                                        │
                                        ▼
                              transcript post-processing
                                        │
                    ┌───────────────────┼───────────────────┐
                    ▼                   ▼                   ▼
              segmentation        signal features     LLM/heuristic scoring
                    └───────────────────┼───────────────────┘
                                        ▼
                              candidate clip list (ranked)
                                        │
                                        ▼
                       per-clip: reframe analysis ──▶ crop keyframes
                                        │
                                        ▼
                       per-clip: caption layout ──▶ subtitle events
                                        │
                                        ▼
                       per-clip: single encode pass ──▶ MP4
```

The critical structural point: **analysis is done once per source, rendering is
done once per clip, and the render only touches the clip's time range.** Any
implementation that re-encodes the full source for each clip multiplies the cost
by the number of clips and by the ratio of source length to clip length — which
is exactly the failure mode that produced multi-hour render times in the
previous workflow on this machine.

## 3. Feature-by-feature assessment

Legend:

- **A** — reproducible with existing open-source tools, no custom model needed.
- **B** — reproducible with a custom implementation (heuristics, filtergraphs).
- **C** — needs a suitable open model, feasible locally.
- **D** — needs substantial performance work on this hardware.
- **E** — not practical on this hardware (i7-6500U, 8 GB, HD 520 + 940M).

### 3.1 Ingestion and probing — **A**

Container/codec coverage is an FFmpeg question. `ffprobe` supplies duration,
frame rate, rotation, audio layout and pixel format. Rotation metadata must be
honoured or vertical phone footage is analysed sideways.

*Implemented:* direct file import and browser upload, `ffprobe` metadata, a 480p
proxy, 16 kHz mono PCM audio, and a poster frame.

### 3.2 Transcription — **A**

Word-level timestamps are the foundation for both caption timing and clip
boundaries. Whisper-family models on CPU are the only realistic local option at
this price point.

Choices measured on this machine:

| Option | Verdict |
|---|---|
| `faster-whisper` + CTranslate2 (int8) | **Selected.** Pip-installable, word timestamps, VAD, no compilation |
| `whisper.cpp` | Supported as a secondary backend (single exe, useful when pip cannot build) |
| `openai-whisper` (PyTorch) | Rejected: ~2 GB of wheels and slow on 2 cores |
| Cloud ASR | Excluded by the no-paid-API requirement |

Measured: `base.en` transcribes at roughly **4x realtime** on this CPU (see
`PERFORMANCE_REPORT.md`). Model size is the dominant accuracy/cost knob;
`tiny.en` is faster and worse, `small.en` is better and slower (the compute
roughly scales with parameter count, but `small.en` was not benchmarked here —
measure it on your own audio before relying on the difference).

*Implemented:* faster-whisper (primary), whisper.cpp (alternate), SRT import
(fallback with explicitly approximated word timings stored as
`approximate_timing: true` so the UI can warn instead of pretending).

### 3.3 Highlight detection and scoring — **B**, optionally **C**

Public material does not document how the score is computed. Two families of
implementation are legitimate:

1. **Heuristic scoring** — transcript + audio features + structural signals, with
   an explicit, inspectable formula.
2. **LLM scoring** — send transcript windows to a language model and ask for a
   ranking. Locally this means a small quantised model (e.g. via Ollama), which
   on 8 GB competes with the ASR model for memory.

This project implements (1) and leaves (2) as an optional backend, because (1)
runs in milliseconds, is deterministic, and — most importantly — can explain
itself. Eight weighted factors, all normalised to 0..1:

| Factor | Signal | Weight |
|---|---|---|
| `hook` | question mark, numbers, curiosity markers in the opening sentence, short opening line | 0.20 |
| `completeness` | starts after a pause or at 0, ends on terminal punctuation, pause just after the cut | 0.16 |
| `density` | words per second inside a readable band (~2.2–4.6) | 0.12 |
| `dynamics` | standard deviation of the RMS envelope inside the window vs the file mean | 0.13 |
| `novelty` | unique content-word ratio minus repeated-trigram rate | 0.10 |
| `payoff` | conclusion markers in the final sentences | 0.15 |
| `clean_edges` | internal dead air subtracted, normalised by clip length | 0.09 |
| `visual_change` | proximity of a detected scene cut to the clip start | 0.05 |

Candidate generation walks the sentence units, grows a window toward a target
duration (default 35 s), scores it, then greedily keeps the best non-overlapping
candidates (IoU ≤ 0.45).

**Honest limitations.** This score is not a virality predictor. It rewards
structural and acoustic properties that correlate with "a coherent, energetic,
self-contained statement". It cannot know whether a joke is funny or a claim is
true. The UI says "heuristic score, not a virality prediction" for that reason,
and every card shows the factor values that produced the number.

### 3.4 Automatic reframing and subject tracking — **B** (with **C** as an upgrade path)

Three approaches were considered:

| Approach | Cost on this hardware | Quality |
|---|---|---|
| Centre crop | zero | bad: cuts people out of frame |
| OpenCV Haar cascade face detection + temporal smoothing | ~1–3 ms per sampled frame at 320 px | adequate for frontal faces, fails in profile and on non-human subjects |
| MediaPipe / learned saliency / person segmentation | larger wheel, GPU-friendly, still CPU-capable | better, more memory |

*Implemented:* face detection on 3 fps downscaled frames, a centre-weighted
motion+edge saliency fallback, then a **keyframe path**, not a per-frame Python
loop. The path is median-filtered, exponentially smoothed, dead-banded and
speed-limited so the crop does not jitter or teleport. FFmpeg applies the path
inside the crop filter as a time expression, in the same pass as the encode.

This is deliberately not speaker diarisation: it tracks the most prominent face
(weighted toward the previous position so two people cannot steal the crop every
frame). Multi-speaker split layouts are out of scope for v0.1 and are listed in
the roadmap.

### 3.5 Caption engine — **A** + **B**

Word timings already exist, so caption generation is a layout problem:

- group words into cues (max 5 words, max 3.2 s, split on gaps > 0.55 s, orphan
  words rebalanced so a single word never flashes alone);
- emit **ASS** for burned-in captions, with `\kf` karaoke timing for the
  highlight style;
- emit **SRT** and **VTT** for platform uploads;
- keep style as data (font size as a fraction of output height, colours, border
  style, margin, alignment) so re-styling regenerates a text file only — it never
  touches the source video or an existing render.

Styles shipped: Bold white, Karaoke yellow, Boxed, Minimal. Positions: bottom,
centre, top. Burn-in is optional.

### 3.6 Rendering — **B**, plus hardware acceleration where it is real — **D**

The render is one FFmpeg invocation per clip:

```
-ss <start> -i source -t <duration>
  -vf "crop=w:h:x='<time expression>':y=0, scale=…:flags=bicubic, setsar=1,
       [fps=…,] subtitles=filename=…, format=yuv420p"
  -c:v <probed encoder> <quality args>
  -c:a aac -af loudnorm=I=-14:TP=-1.5:LRA=11
  output.mp4
```

Why each choice matters is quantified in `PERFORMANCE_REPORT.md`; the summary:

- `-ss` before `-i` seeks instead of decoding from zero;
- the crop path is a scalar expression over `t`, so no Python per-frame work;
- `fps` is only inserted when the source is faster than delivery;
- `bicubic` measured materially faster than `lanczos` with no visible penalty at
  these output sizes;
- the encoder is chosen by encoding a real file and timing it, because GPU
  driver capabilities are frequently advertised and then refused.

### 3.7 Speaker identification — **D**

Diarisation (pyannote, NeMo) needs another model in memory and meaningful CPU
time. On 8 GB with ASR already resident this is a paging risk, so v0.1 does not
ship it. The transcript schema is segment-based, so a diarisation backend can be
added without changing the renderer.

### 3.8 Topic detection / chaptering — **C**

Topic segmentation can come from embedding similarity between adjacent
transcript windows or from an LLM. It is useful for navigation, not required to
produce clips. Not implemented; the candidate reasons already expose *why* a
window was chosen.

### 3.9 UI workflow — **A**

The observable product workflow is: dashboard → import → analysis progress →
ranked clip cards → per-clip editor → render queue → download.

*Implemented* as an equivalent flow in a build-less vanilla-JS single-page app
served by the Python process. Justification is in `ARCHITECTURE.md`: no Node
toolchain, no bundler, no framework runtime on a 2-core/8 GB laptop.

### 3.10 Export — **A**

MP4 (H.264 + AAC, `+faststart`), plus SRT/VTT. Aspect ratios 9:16, 1:1, 4:5,
16:9 at 640/1080 output heights.

## 4. Where the time actually goes

Ranked by measured impact on this machine:

1. **Encoder throughput.** x264 on 2 cores is the floor; QSV roughly doubles it
   on real footage.
2. **Decode range.** Seeking to the clip start and stopping at its end is the
   single largest structural win: cost scales with clip length, not source
   length.
3. **Scale filter choice.** `lanczos` on a 1080→1920 upscale cost roughly 20%
   more than `bicubic` in profiling, with no perceptible difference at the
   delivered bitrate range. (Profiling observation; the published benchmark does
   not isolate this variable.)
4. **Face tracking.** Sampling 3 fps at 320 px costs a few seconds per 30 s clip;
   the smoothing keeps the resulting expression short enough that FFmpeg's
   expression evaluator is not a bottleneck.
5. **Caption burn-in.** libass is cheap; the ASS file is small and cues are few.
6. **`loudnorm`.** Two-pass loudnorm would be more accurate but requires a full
   analysis pass; single-pass linear=false is used and documented as approximate.

## 5. What is reproducible, and what is not

Reproducible now, locally, with no paid API:

- import, probe, proxy, audio extraction
- word-level transcription in many languages
- heuristic highlight detection with explicit factors
- 9:16 / 1:1 / 4:5 / 16:9 output
- face-aware crop path with saliency fallback
- styled, word-timed burned captions; SRT/VTT export
- clip editor with trim, style and framing controls
- batch render queue with progress, cancel and retry
- hardware encoder detection by measurement, CPU fallback

Reproducible but not shipped in v0.1:

- speaker diarisation and speaker-labelled captions
- multi-person split-screen layouts
- topic chaptering
- LLM-based re-ranking (optional Ollama backend)
- URL ingestion with authorisation checks

Not practical on this hardware:

- diffusion-based video generation or "AI B-roll" inserts
- real-time 4K rendering
- running ASR, diarisation and an LLM simultaneously in 8 GB

## 6. Explicit non-claims

- No claim is made about Opus Clip's internal models, prompts or scoring formula.
- The heuristic score is not validated against real audience retention data; it
  encodes structural preferences only.
- Face tracking is not identity tracking and does not follow a named speaker.
- Caption timing accuracy is bounded by the ASR word timings; imported SRT files
  carry approximate timings and are labelled as such.
