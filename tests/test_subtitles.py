import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipforge import subtitles


WORDS = [
    {"w": "Why", "s": 0.0, "e": 0.3},
    {"w": "do", "s": 0.32, "e": 0.5},
    {"w": "bridges", "s": 0.52, "e": 0.9},
    {"w": "collapse?", "s": 0.92, "e": 1.4},
    # deliberate 1.2 s pause -> new cue
    {"w": "Seventy", "s": 2.6, "e": 3.0},
    {"w": "four", "s": 3.02, "e": 3.3},
    {"w": "men", "s": 3.32, "e": 3.6},
    {"w": "marched", "s": 3.62, "e": 4.0},
    {"w": "in", "s": 4.02, "e": 4.1},
    {"w": "step", "s": 4.12, "e": 4.5},
]


class SubtitleTests(unittest.TestCase):
    def test_groups_split_on_pause_and_length(self):
        cues = subtitles.group_cues(WORDS)
        # 4 words, a 1.2 s pause, then 6 words which exceed MAX_WORDS=5.
        self.assertEqual(len(cues), 3)
        self.assertEqual([len(c.words) for c in cues], [4, 4, 2])
        self.assertAlmostEqual(cues[0].start, 0.0)
        self.assertAlmostEqual(cues[1].start, 2.6)
        self.assertAlmostEqual(cues[0].end, 1.4)
        # No cue may be a lone word: orphans are rebalanced into the neighbour.
        self.assertTrue(all(len(c.words) > 1 for c in cues))
        self.assertEqual(" ".join(w["w"] for c in cues for w in c.words),
                         " ".join(w["w"] for w in WORDS))

    def test_group_respects_max_words(self):
        words = [{"w": f"w{i}", "s": i * 0.2, "e": i * 0.2 + 0.18} for i in range(17)]
        cues = subtitles.group_cues(words)
        self.assertTrue(all(len(c.words) <= subtitles.MAX_WORDS for c in cues))
        self.assertEqual(sum(len(c.words) for c in cues), 17)

    def test_ass_header_and_escape(self):
        ass = subtitles.build_ass(
            [{"w": "hello{world}", "s": 0.0, "e": 0.5}], 1920, "bold-white", "bottom", width=1080)
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        self.assertIn("Style: ClipForge", ass)
        self.assertIn("(world)", ass)
        self.assertNotIn("{world}", ass)

    def test_karaoke_tags_only_for_karaoke_style(self):
        plain = subtitles.build_ass(WORDS, 1920, "bold-white", "bottom", width=1080)
        karaoke = subtitles.build_ass(WORDS, 1920, "karaoke-yellow", "bottom", width=1080)
        self.assertNotIn("\\kf", plain)
        self.assertIn("\\kf", karaoke)

    def test_positions_change_alignment(self):
        bottom = subtitles.build_ass(WORDS, 1920, "minimal", "bottom", width=1080)
        top = subtitles.build_ass(WORDS, 1920, "minimal", "top", width=1080)
        self.assertIn(",2,", bottom)
        self.assertIn(",8,", top)

    def test_srt_and_vtt(self):
        srt = subtitles.build_srt(WORDS)
        self.assertIn("00:00:00,000 --> 00:00:01,400", srt)
        vtt = subtitles.build_vtt(WORDS)
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertIn("00:00:00.000 --> 00:00:01.400", vtt)

    def test_clip_words_rebases_and_filters(self):
        clipped = subtitles.clip_words(WORDS, 2.5, 4.2)
        self.assertEqual(clipped[0]["w"], "Seventy")
        self.assertAlmostEqual(clipped[0]["s"], 0.1, places=3)
        self.assertLessEqual(clipped[-1]["e"], 1.7 + 1e-6)

    def test_clip_words_empty_outside_range(self):
        self.assertEqual(subtitles.clip_words(WORDS, 10, 12), [])


if __name__ == "__main__":
    unittest.main()
