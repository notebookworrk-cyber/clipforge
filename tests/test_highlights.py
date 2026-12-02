import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from clipforge import highlights


def transcript_fixture():
    segments = [
        {"s": 0.0, "e": 4.2, "text": "Why do bridges collapse when soldiers march?"},
        {"s": 4.4, "e": 9.8, "text": "In 1831 a suspension bridge in Broughton snapped."},
        {"s": 10.0, "e": 15.5, "text": "Seventy four men were walking in step."},
        {"s": 15.7, "e": 21.0, "text": "The vibration matched the bridge's natural frequency."},
        {"s": 21.2, "e": 27.0, "text": "That is why armies break step on bridges today."},
        {"s": 27.2, "e": 33.0, "text": "The fix was a rule, not stronger iron."},
        {"s": 33.2, "e": 38.5, "text": "Engineers still study that day."},
    ]
    words = []
    for seg in segments:
        tokens = seg["text"].split()
        span = (seg["e"] - seg["s"]) / max(1, len(tokens))
        for i, token in enumerate(tokens):
            words.append({"w": token, "s": seg["s"] + i * span,
                          "e": seg["s"] + (i + 1) * span, "p": 0.9})
    return {"segments": segments, "words": words}


def envelope_fixture(duration=40.0):
    values = []
    step = 0.05
    t = 0.0
    while t < duration:
        # speech with pauses every ~6 s
        values.append(0.6 if (t % 6.0) < 4.2 else 0.05)
        t += step
    return {"window": step, "rms": values}


class HighlightTests(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "clip_min_seconds": 15, "clip_max_seconds": 40,
            "clip_target_seconds": 25, "max_candidates": 5,
        }

    def test_candidates_respect_bounds_and_overlap(self):
        result = highlights.generate_candidates(
            transcript_fixture(), envelope_fixture(), [], [5.0, 20.0], 40.0,
            self.settings, seed="p1")
        self.assertTrue(result)
        for clip in result:
            self.assertLessEqual(clip["end"] - clip["start"], 40.5)
            self.assertGreaterEqual(clip["end"] - clip["start"], 14.5)
            self.assertGreaterEqual(clip["start"], 0.0)
            for key in ("title", "reason", "score", "payload"):
                self.assertIn(key, clip)
        for i, a in enumerate(result):
            for b in result[i + 1:]:
                overlap = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
                union = max(a["end"], b["end"]) - min(a["start"], b["start"])
                self.assertLessEqual(overlap / union, 0.46, "candidates must not duplicate")

    def test_scores_sorted_and_explainable(self):
        result = highlights.generate_candidates(
            transcript_fixture(), envelope_fixture(), [], [5.0], 40.0,
            self.settings, seed="p1")
        scores = [c["score"] for c in result]
        self.assertEqual(scores, sorted(scores, reverse=True))
        for clip in result:
            self.assertTrue(clip["reason"])
            factors = clip["payload"]["factors"]
            self.assertTrue(factors)
            self.assertTrue(all(0.0 <= v <= 1.0 for v in factors.values()))

    def test_ids_are_stable_per_project_and_unique_across_projects(self):
        a1 = highlights.generate_candidates(transcript_fixture(), envelope_fixture(), [],
                                            [], 40.0, self.settings, seed="one")
        a2 = highlights.generate_candidates(transcript_fixture(), envelope_fixture(), [],
                                            [], 40.0, self.settings, seed="one")
        b1 = highlights.generate_candidates(transcript_fixture(), envelope_fixture(), [],
                                            [], 40.0, self.settings, seed="two")
        self.assertEqual([c["id"] for c in a1], [c["id"] for c in a2])
        self.assertFalse({c["id"] for c in a1} & {c["id"] for c in b1})

    def test_no_transcript_falls_back_to_audio(self):
        result = highlights.generate_candidates(
            None, envelope_fixture(60.0), [{"start": 6, "end": 6.6}], [], 60.0,
            self.settings, seed="p1")
        self.assertTrue(result)
        self.assertTrue(all(c["payload"]["flags"]["no_transcript"] for c in result))

    def test_empty_transcript_returns_nothing(self):
        self.assertEqual(highlights.generate_candidates(
            {"segments": [], "words": []}, {"window": 0.05, "rms": []}, [], [],
            40.0, self.settings), [])

    def test_titles_are_cleaned(self):
        self.assertEqual(highlights._clean_title("and so the bridge fell."), "The bridge fell")
        self.assertTrue(highlights._clean_title("x" * 200).endswith("…"))

    def test_top_keywords_counts_recurring_terms_only(self):
        transcript = {
            "segments": [
                {"s": 0, "e": 3, "text": "The bridge collapsed because the bridge was old."},
                {"s": 3, "e": 6, "text": "Soldiers marched on the bridge in step."},
                {"s": 6, "e": 9, "text": "Nobody expected the bridge to fall."},
            ]
        }
        topics = highlights.top_keywords(transcript, limit=5)
        self.assertTrue(topics)
        terms = [item["term"] for item in topics]
        self.assertIn("bridge", terms)
        self.assertTrue(all(item["count"] >= 2 for item in topics))
        self.assertEqual(highlights.top_keywords(None), [])


if __name__ == "__main__":
    unittest.main()
