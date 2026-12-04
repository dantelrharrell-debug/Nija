import hashlib
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from scripts.stage_exact_guarddog_wheels import TARGETS, authenticated_wheel, select

COMMIT = "a" * 40
IMAGE = "sha256:" + "b" * 64
DATA = b"synthetic test bytes"
SHA = hashlib.sha256(DATA).hexdigest()
FILENAME = "example-1-cp311-cp311-manylinux_2_17_x86_64.whl"


class StageExactGuardDogTests(unittest.TestCase):
    def setUp(self):
        self.receipt = {
            "commit": COMMIT, "image_digest": IMAGE,
            "pip_install_artifacts": [
                {"name": n, "version": "1", "filename": n + "-" + FILENAME, "sha256": SHA}
                for n in sorted(TARGETS)
            ],
        }
        self.row = ("example", "1", FILENAME, SHA)
        self.wheel = {"filename": FILENAME, "yanked": False, "size": len(DATA),
                      "digests": {"sha256": SHA},
                      "url": "https://files.pythonhosted.org/packages/" + FILENAME}

    def test_receipt_selects_three_and_binds_image_and_commit(self):
        self.assertEqual(len(select(self.receipt, COMMIT, IMAGE)), 3)
        for commit, image in (("b" * 40, IMAGE), (COMMIT, "sha256:" + "a" * 64)):
            with self.assertRaisesRegex(ValueError, "receipt_identity_mismatch"):
                select(self.receipt, commit, image)

    def test_rejects_missing_duplicate_and_non_linux(self):
        for changed in ("missing", "duplicate", "mac"):
            receipt = deepcopy(self.receipt)
            rows = receipt["pip_install_artifacts"]
            if changed == "missing":
                rows.pop()
            elif changed == "duplicate":
                rows.append(rows[0])
            else:
                rows[0]["filename"] = "example-1-cp311-cp311-macosx_10_9_x86_64.whl"
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                select(receipt, COMMIT, IMAGE)

    def test_fetch_requires_published_and_observed_hash(self):
        payload = json.dumps({"urls": [self.wheel]}).encode()
        self.assertEqual(authenticated_wheel(self.row, Mock(side_effect=[payload, DATA])), DATA)
        with self.assertRaisesRegex(ValueError, "downloaded_wheel_digest_mismatch"):
            authenticated_wheel(self.row, Mock(side_effect=[payload, b"wrong"]))

    def test_rejects_wrong_host_or_hash_before_wheel_download(self):
        for key, value in (("url", "https://example.invalid/" + FILENAME),
                           ("digests", {"sha256": "0" * 64}), ("yanked", True)):
            get = Mock(return_value=json.dumps({"urls": [{**self.wheel, key: value}]}).encode())
            with self.assertRaisesRegex(ValueError, "published_wheel_identity_mismatch"):
                authenticated_wheel(self.row, get)
            self.assertEqual(get.call_count, 1)
