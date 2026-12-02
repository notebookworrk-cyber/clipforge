import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipforge import reframe, render


class ReframeTests(unittest.TestCase):
    def test_crop_ratio_for_vertical_from_landscape(self):
        ratio = reframe._crop_width_ratio(1920, 1080, "9:16")
        self.assertAlmostEqual(ratio, 1080 * 9 / 16 / 1920, places=4)

    def test_crop_ratio_for_square(self):
        self.assertAlmostEqual(reframe._crop_width_ratio(1920, 1080, "1:1"),
                               1080 / 1920, places=4)

    def test_crop_ratio_never_increases_width(self):
        self.assertEqual(reframe._crop_width_ratio(1920, 1080, "16:9"), 1.0)

    def test_smoothing_is_bounded_and_reduces_jitter(self):
        raw = [0.5, 0.52, 0.48, 0.9, 0.5, 0.51, 0.49, 0.5]
        smooth = reframe._smooth(raw)
        self.assertEqual(len(smooth), len(raw))
        self.assertTrue(all(0.0 <= v <= 1.0 for v in smooth))
        # A one-sample spike must not move the crop by the full jump.
        self.assertLess(max(smooth), 0.9)
        jitter = sum(abs(smooth[i] - smooth[i - 1]) for i in range(1, len(smooth)))
        raw_jitter = sum(abs(raw[i] - raw[i - 1]) for i in range(1, len(raw)))
        self.assertLess(jitter, raw_jitter)

    def test_smoothing_respects_max_step(self):
        smooth = reframe._smooth([0.0, 1.0, 1.0, 1.0], alpha=1.0, deadband=0.0, max_step=0.06)
        self.assertLessEqual(smooth[1] - smooth[0], 0.06 + 1e-9)

    def test_keyframes_only_emit_changes(self):
        frames = reframe._keyframes([0, 1, 2, 3], [0.5, 0.5, 0.5, 0.5])
        self.assertEqual(len(frames), 1)
        frames = reframe._keyframes([0, 1, 2], [0.2, 0.8, 0.8])
        self.assertEqual(len(frames), 2)


class RenderFilterTests(unittest.TestCase):
    def test_output_dimensions(self):
        self.assertEqual(render.output_dims("9:16", 1080), (608, 1080))
        self.assertEqual(render.output_dims("1:1", 1080), (1080, 1080))
        self.assertEqual(render.output_dims("16:9", 1080), (1920, 1080))

    def test_crop_expression_is_bounded_and_uses_time(self):
        keyframes = [{"t": 0, "x": 0.1}, {"t": 5, "x": 0.9}, {"t": 10, "x": 0.5}]
        expr = render.crop_expression(keyframes, 1920, 608, 10.0)
        self.assertIn("t", expr)
        self.assertIn("if(lt(t,", expr)
        # Extract literal integers and ensure no value exceeds the crop limit.
        import re
        values = [int(v) for v in re.findall(r"-?\d+", expr) if abs(int(v)) > 2]
        limit = 1920 - 608
        self.assertTrue(all(-limit <= v <= limit for v in values), values)

    def test_crop_expression_empty_keyframes_centres(self):
        expr = render.crop_expression([], 1920, 608, 10.0)
        self.assertEqual(expr, str((1920 - 608) // 2))

    def test_filter_crops_for_vertical_and_pads_for_wide(self):
        vertical = render.build_filter(1920, 1080, 608, 1080, 30, None, 10, None)
        self.assertIn("crop=w=608:h=1080", vertical)
        wide = render.build_filter(1080, 1920, 1920, 1080, 30, None, 10, None)
        self.assertIn("pad=1920:1080", wide)

    def test_filter_skips_fps_when_source_slower(self):
        filtered = render.build_filter(1920, 1080, 608, 1080, 30, None, 10, None, src_fps=24)
        self.assertNotIn("fps=", filtered)
        filtered = render.build_filter(1920, 1080, 608, 1080, 30, None, 10, None, src_fps=60)
        self.assertIn("fps=30", filtered)

    def test_encoder_args(self):
        self.assertIn("libx264", render._encoder_args("libx264", 21, "veryfast"))
        self.assertIn("h264_qsv", render._encoder_args("h264_qsv", 21, "veryfast"))


if __name__ == "__main__":
    unittest.main()
