import hashlib
import tempfile
import unittest
from pathlib import Path
from scripts.prepare_foundations_recovery_videos import prepare

class RecoveryVideosTest(unittest.TestCase):
    def test_verified_install_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            entries = []
            for i in range(10):
                raw = bytes([i]) * 100
                name = f"lesson-{i}.mp4"
                (source / name).write_bytes(raw)
                entries.append(dict(filename=name, id=f"lesson-{i}", title=f"Lesson {i}", sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)))
            digest = prepare(source, target, entries)
            self.assertEqual(digest, hashlib.sha256((target / "manifest.json").read_bytes()).hexdigest())
            self.assertEqual(digest, prepare(source, target, entries))
            path = target / (entries[0]["sha256"] + ".mp4")
            path.write_bytes(b"conflicting")
            with self.assertRaises(ValueError):
                prepare(source, target, entries)
            self.assertEqual(path.read_bytes(), b"conflicting")

if __name__ == "__main__":
    unittest.main()
