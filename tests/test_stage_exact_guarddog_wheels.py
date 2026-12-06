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
                {"name": n, "version": "1", "filename": n.replace("-", "_") + FILENAME.removeprefix("example"), "sha256": SHA}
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


    def _receipt_with_universal_wheels(self):
        receipt = deepcopy(self.receipt)
        for name in ("flask", "gunicorn", "requests", "setuptools", "stripe"):
            tag = "py2.py3" if name == "stripe" else "py3"
            receipt["pip_install_artifacts"].append({
                "name": name, "version": "1", "filename": f"{name}-1-{tag}-none-any.whl", "sha256": SHA,
            })
        return receipt

    def test_original_scope_unchanged_and_expanded_mode_selects_eight(self):
        receipt = self._receipt_with_universal_wheels()
        self.assertEqual(len(select(receipt, COMMIT, IMAGE)), 3)
        rows = select(receipt, COMMIT, IMAGE, include_universal=True)
        self.assertEqual(len(rows), 8)
        self.assertEqual(sum(row[2].endswith("-none-any.whl") for row in rows), 5)

    def test_expanded_mode_requires_complete_unambiguous_receipt(self):
        for change in ("missing", "duplicate", "wrong_tag", "wrong_name", "wrong_version", "wrong_abi"):
            receipt = self._receipt_with_universal_wheels()
            rows = receipt["pip_install_artifacts"]
            if change == "missing":
                rows.pop()
            elif change == "duplicate":
                rows.append(rows[-1])
            else:
                rows[-1]["filename"] = {
                    "wrong_tag": "stripe-1-py3-none-win_amd64.whl",
                    "wrong_name": "flask-1-py3-none-any.whl",
                    "wrong_version": "stripe-2-py3-none-any.whl",
                    "wrong_abi": "stripe-1-py3-cp311-any.whl",
                }[change]
            with self.subTest(change=change), self.assertRaises(ValueError):
                select(receipt, COMMIT, IMAGE, include_universal=True)

    def test_universal_mode_does_not_relax_native_package_tags(self):
        receipt = self._receipt_with_universal_wheels()
        receipt["pip_install_artifacts"][0]["filename"] = "cryptography-1-py3-none-any.whl"
        with self.assertRaisesRegex(ValueError, "invalid_wheel_identity"):
            select(receipt, COMMIT, IMAGE, include_universal=True)

    def test_workflow_retains_required_scanner_behavior(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        workflow = (root / ".github/workflows/artifact-scanning.yml").read_text()
        step = workflow.split("id: exact-linux-guarddog", 1)[1].split("Retain exact Linux wheel scan", 1)[0]
        self.assertIn("--include-universal", step)
        self.assertIn('--exit-non-zero-on-finding', step)
        self.assertIn('scripts/check_guarddog_report.py', step)
        self.assertNotIn('--no-sandbox', step)
