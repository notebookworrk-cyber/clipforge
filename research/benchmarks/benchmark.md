# Benchmark results

Generated 2026-11-06 16:01 on Intel64 Family 6 Model 78 Stepping 3, GenuineIntel (4 threads, 7.84 GB RAM, Windows 10).

Source: `1080x1920` @ 30.0 fps, 180.07 s, 175.1 MB.

| Stage | Seconds | Peak RSS | Mean CPU | Notes |
|---|---:|---:|---:|---|
| transcribe | 41.81 | 374.3 MB | 93.2% | faster-whisper, 600 words, 4.31x realtime |
| audio_envelope | 0.18 | 154.9 MB | 93.2% |  |
| silence_detect | 0.17 | 123.4 MB | — |  |
| scene_detect | 36.6 | 213.6 MB | 97.3% |  |
| reframe_analysis_30s | 9.38 | 230.3 MB | 98.9% | {"keyframes": 26, "backend": "saliency", "face_ratio": 0.0} |
| render_preview_30s | 11.92 | 311.3 MB | 95.4% | h264_qsv 360x640, 1.4 MB |
| render_standard_30s_auto | 13.03 | 326.1 MB | 95.5% | h264_qsv 608x1080, 5.81 MB |
| render_standard_30s_center_crop | 15.38 | 331.1 MB | 87.9% | h264_qsv 608x1080, 5.81 MB |
| render_standard_30s_x264 | 20.46 | 357.5 MB | 94.4% | libx264 608x1080, 5.75 MB |
| render_standard_30s_no_captions | 13.55 | 331.0 MB | 97.2% | h264_qsv 608x1080, 5.81 MB |
| naive_whole_file_9x16 | 60.82 | 288.1 MB | 97.5% | whole source re-encoded to produce a single clip |

## Encoder quality (VMAF vs a lossless encode of the same filter chain)

| Encoder | VMAF | Size | Bitrate |
|---|---:|---:|---:|
| h264_qsv | 74.67 | 2.33 MB | 1957 kbps |
| h264_nvenc | unavailable | — | — |
| h264_mf | 52.85 | 6.94 MB | 5824 kbps |
| libx264 | 74.41 | 2.57 MB | 2158 kbps |

## What this means

- A 30 s clip renders at **2.3x realtime** with the automatically selected encoder; the preview preset runs at **2.52x realtime**.
- Reframe overhead is **not measurable on this source**: the auto path measured -2.35 s *less* than a centre crop, i.e. within run-to-run noise. The benchmark source is already vertical, so no crop path is exercised. Re-run with a landscape source to measure it.
- The auto-selected encoder is **1.57x** the speed of `libx264` on the same clip with the same filter chain.
- Re-encoding the whole file to produce one clip costs **60.82 s**; rendering only the clip range is **4.67x faster** here.
- Ten clips of this length: **2.2 min** (ClipForge) vs **10.1 min** (naive).

Encoders are probed with a real encode, not assumed. Raw per-run detail is in `benchmark.json`.
