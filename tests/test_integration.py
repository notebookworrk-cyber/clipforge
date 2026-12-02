"""Integration test: real FFmpeg ingest → subtitles → reframe → render.

Runs on a synthetic 6 s clip, so it needs no external media and takes ~10 s.
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipforge import config, ffmpeg, reframe, render, subtitles

try:
    FFMPEG_OK = bool(ffmpeg.locate())
except ffmpeg.FFmpegError:
    FFMPEG_OK = False


@unittest.skipUnless(FFMPEG_OK, "FFmpeg not installed")
class PipelineIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="clipforge-int-"))
        cls.source = cls.tmp / "source.mp4"
        ffmpeg.run([
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=6",
            "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=6",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", cls.source,
        ])
        cls.info = ffmpeg.probe(cls.source)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_probe(self):
        self.assertAlmostEqual(self.info.duration, 6.0, delta=0.3)
        self.assertEqual((self.info.width, self.info.height), (1280, 720))
        self.assertTrue(self.info.has_audio)

    def test_render_preview_with_captions(self):
        words = [{"w": "Integration", "s": 0.2, "e": 0.7},
                 {"w": "test", "s": 0.72, "e": 1.1},
                 {"w": "caption", "s": 1.12, "e": 1.6}]
        out = render.render_clip(
            project_id="integration",
            clip={"id": "c1", "start": 0.5, "end": 4.5, "title": "Integration clip"},
            info=self.info.as_dict(),
            source=self.source,
            preview_source=None,
            aspect="9:16",
            preset_name="preview",
            burn_captions=True,
            words=words,
            encoder="libx264",
            force=True,
        )
        self.assertTrue(out.output.exists())
        probe = ffmpeg.probe(out.output)
        self.assertAlmostEqual(probe.duration, 4.0, delta=0.4)
        self.assertGreater(probe.width, 0)
        self.assertAlmostEqual(probe.width / probe.height, 9 / 16, delta=0.02)
        self.assertTrue(probe.has_audio)
        self.assertEqual(out.encoder, "libx264")

    def test_landscape_pads_instead_of_cropping(self):
        out = render.render_clip(
            project_id="integration",
            clip={"id": "c2", "start": 1.0, "end": 3.0, "title": "Wide"},
            info=self.info.as_dict(),
            source=self.source,
            preview_source=None,
            aspect="16:9",
            preset_name="preview",
            burn_captions=False,
            words=[],
            encoder="libx264",
            force=True,
        )
        probe = ffmpeg.probe(out.output)
        self.assertAlmostEqual(probe.width / probe.height, 16 / 9, delta=0.02)

    def test_reframe_analysis_returns_bounded_path(self):
        result = reframe.analyze(self.source, 3.0, 1280, 720, "9:16",
                                 mode="saliency", sample_fps=2.0, start=1.0)
        self.assertTrue(result.keyframes)
        self.assertTrue(all(0.0 <= k["x"] <= 1.0 for k in result.keyframes))
        self.assertGreater(result.crop_width_ratio, 0.0)

    def test_rotation_metadata_reports_display_dimensions(self):
        rotated = self.tmp / "rotated.mp4"
        # `-display_rotation` is an *input* option in modern FFmpeg and writes
        # real display-matrix side data. The old `-metadata:s:v rotate=90`
        # spelling is silently dropped by FFmpeg 7+, which would make this test
        # pass while asserting nothing.
        try:
            ffmpeg.run(["-display_rotation", "90", "-i", self.source,
                        "-t", "1", "-c", "copy", rotated])
        except ffmpeg.FFmpegError:
            self.skipTest("this FFmpeg build cannot write a display matrix")
        rotated_info = ffmpeg.probe(rotated)
        if rotated_info.rotation == 0:
            self.skipTest("rotation metadata was not preserved, nothing to assert")
        self.assertEqual((rotated_info.width, rotated_info.height), (720, 1280))

    def test_srt_import(self):
        from clipforge import transcribe
        srt = self.tmp / "clip.srt"
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:02,000\nFirst line here\n\n"
            "2\n00:00:02,100 --> 00:00:04,000\nSecond line here\n",
            encoding="utf-8")
        transcript = transcribe.import_subtitles(srt, 6.0)
        self.assertEqual(len(transcript.segments), 2)
        self.assertTrue(transcript.approximate_timing)
        self.assertEqual(len(transcript.words), 6)


if __name__ == "__main__":
    unittest.main()
