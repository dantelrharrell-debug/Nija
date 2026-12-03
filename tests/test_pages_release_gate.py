import unittest
from scripts.verify_pages_release import REQUIRED, validate


class PagesEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.trusted = {name: 123 for name in REQUIRED}
        self.checks = [dict(name=name, sha='abc', workflow_id=123, conclusion='success') for name in sorted(REQUIRED)]

    def test_success(self):
        self.assertTrue(validate('abc', 'abc', self.checks, self.trusted))

    def test_missing(self):
        self.assertFalse(validate('abc', 'abc', self.checks[:-1], self.trusted))

    def test_duplicate(self):
        self.assertFalse(validate('abc', 'abc', self.checks + self.checks[:1], self.trusted))

    def test_changed_main(self):
        self.assertFalse(validate('abc', 'def', self.checks, self.trusted))

    def test_invalid_evidence(self):
        for key, values in [('sha', ['def', None]), ('workflow_id', [999, None]), ('conclusion', ['failure', 'skipped', 'neutral', 'cancelled', None, 'timed_out'])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    checks = [dict(c) for c in self.checks]
                    checks[0][key] = value
                    self.assertFalse(validate('abc', 'abc', checks, self.trusted))

    def test_untrusted(self):
        self.assertFalse(validate('abc', 'abc', self.checks, {}))
