import hashlib
import io
import unittest
from scripts.verify_pages_artifact import verify_artifact


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.data = b'synthetic artifact'
        self.sha = 'a' * 40
        self.meta = dict(id=1, expired=False, workflow_run=dict(id=2, head_sha=self.sha), digest='sha256:' + hashlib.sha256(self.data).hexdigest(), size_in_bytes=len(self.data))

    def verify(self, data=None):
        return verify_artifact(io.BytesIO(self.data if data is None else data), self.meta, self.sha, 1, 2)

    def test_valid(self):
        self.assertTrue(self.verify())

    def test_modified_bytes(self):
        self.assertFalse(self.verify(b'x' * len(self.data)))

    def test_size(self):
        self.assertFalse(self.verify(b''))
        self.assertFalse(self.verify(self.data + b'x'))

    def test_metadata(self):
        for key, value in [('id', 3), ('expired', True), ('digest', None), ('size_in_bytes', 0), ('workflow_run', {'id': 3, 'head_sha': self.sha}), ('workflow_run', {'id': 2, 'head_sha': 'b' * 40})]:
            with self.subTest(key=key, value=value):
                original = self.meta[key]
                self.meta[key] = value
                self.assertFalse(self.verify())
                self.meta[key] = original
