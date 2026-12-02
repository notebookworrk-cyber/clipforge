import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Point the app at an isolated data directory before importing config.
_TMP = tempfile.mkdtemp(prefix="clipforge-test-")
os.environ.setdefault("OPUSCLIP_DATA", _TMP)

from clipforge import config, db  # noqa: E402


class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()

    def test_project_roundtrip_and_info_update(self):
        pid = "p" + os.urandom(4).hex()
        db.create_project(pid, "Test", "C:/x.mp4", {"duration": 12.5})
        project = db.get_project(pid)
        self.assertEqual(project["name"], "Test")
        db.update_project(pid, stage="ingested", info={"duration": 13.0, "width": 1920})
        project = db.get_project(pid)
        self.assertEqual(project["stage"], "ingested")
        self.assertEqual(project["info"]["width"], 1920)

    def test_replace_clips_is_scoped_to_one_project(self):
        a, b = "pa" + os.urandom(3).hex(), "pb" + os.urandom(3).hex()
        db.create_project(a, "A", "a.mp4", {})
        db.create_project(b, "B", "b.mp4", {})
        clip_a = {"id": "ca" + os.urandom(3).hex(), "start": 0, "end": 10,
                  "title": "t", "reason": "r", "score": 50}
        clip_b = {"id": "cb" + os.urandom(3).hex(), "start": 2, "end": 12,
                  "title": "t2", "reason": "r2", "score": 60}
        db.replace_clips(a, [clip_a])
        db.replace_clips(b, [clip_b])
        self.assertEqual([c["id"] for c in db.get_clips(a)], [clip_a["id"]])
        self.assertEqual([c["id"] for c in db.get_clips(b)], [clip_b["id"]])
        # Replacing one project's clips must not touch the other project.
        db.replace_clips(a, [{**clip_a, "id": "ca" + os.urandom(3).hex(), "score": 70}])
        self.assertEqual(len(db.get_clips(a)), 1)
        self.assertEqual([c["id"] for c in db.get_clips(b)], [clip_b["id"]])

    def test_update_clip_fields(self):
        pid = "pc" + os.urandom(3).hex()
        db.create_project(pid, "C", "c.mp4", {})
        db.replace_clips(pid, [{"id": "c1", "start": 0, "end": 10, "title": "t",
                                "reason": "r", "score": 50}])
        updated = db.update_clip("c1", start=1.5, end=8.0, title="Better")
        self.assertEqual(updated["start"], 1.5)
        self.assertEqual(updated["end"], 8.0)
        self.assertEqual(updated["title"], "Better")

    def test_settings_only_known_keys(self):
        out = db.set_settings({"clip_target_seconds": 42, "evil_key": "x"})
        self.assertEqual(out["clip_target_seconds"], 42)
        self.assertNotIn("evil_key", out)

    def test_interrupted_jobs_are_reaped(self):
        pid = "pd" + os.urandom(3).hex()
        db.create_project(pid, "D", "d.mp4", {})
        job = db.create_render("j" + os.urandom(4).hex(), pid, "render", None, {})
        db.update_render(job["id"], status="running")
        # And a project left mid-transcription by the same crash.
        db.update_project(pid, stage="transcribing")
        db.init()
        self.assertEqual(db.get_render(job["id"])["status"], "interrupted")
        project = db.get_project(pid)
        self.assertEqual(project["stage"], "ingested")
        self.assertIn("stopped", project["error"])


if __name__ == "__main__":
    unittest.main()
