"""Offline evidence reporter must never attest trading readiness."""
from __future__ import annotations
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import nija_offhost_ledger_evidence_report_v448 as reporter


def test_failed_verification_remains_fail_closed(capsys):
    with patch.object(reporter, "verify_snapshot", side_effect=ValueError("bad checksum")):
        status = reporter.main(["--archive", "/nonexistent/archive.tar.gz",
                                "--expected-sha256", "0" * 64])
    output = json.loads(capsys.readouterr().out)
    assert status == 1
    assert output["backup_restore_verified"] is False
    assert output["production_readiness_changed"] is False
    assert output["verification"] == "failed"


def test_success_never_certifies_custody_or_trading(capsys):
    with patch.object(reporter, "verify_snapshot", return_value={
        "sqlite_tables": {"trade_ledger": 3},
        "expected_archive_sha256_matched": True,
        "isolated_restore_test_verified": True,
    }) as mock:
        status = reporter.main(["--archive", "/offline/archive.tar.gz",
                                "--expected-sha256", "a" * 64])
    output = json.loads(capsys.readouterr().out)
    assert status == 0
    mock.assert_called_once_with(Path("/offline/archive.tar.gz"),
                                 expected_sha256="a" * 64, exercise_restore=True)
    assert output["verification"] == "archive_integrity_and_isolated_restore_passed"
    assert output["expected_archive_sha256_matched"] is True
    assert output["isolated_restore_test_verified"] is True
    assert output["backup_restore_verified"] is False
    assert output["off_host_custody_independently_established"] is False
    assert output["historical_reconciliation_verified"] is False
    assert output["production_readiness_changed"] is False


@pytest.mark.parametrize("proof", [
    {},
    {"sqlite_tables": {"trade_ledger": 3}},
    {"expected_archive_sha256_matched": True},
    {"isolated_restore_test_verified": True},
    {"expected_archive_sha256_matched": True, "isolated_restore_test_verified": "true"},
    {"expected_archive_sha256_matched": 1, "isolated_restore_test_verified": True},
])
def test_incomplete_or_non_boolean_restore_proof_is_rejected(capsys, proof):
    with patch.object(reporter, "verify_snapshot", return_value=proof):
        status = reporter.main(["--archive", "/offline/archive.tar.gz",
                                "--expected-sha256", "a" * 64])
    output = json.loads(capsys.readouterr().out)
    assert status == 1
    assert output["verification"] == "failed"
    assert output["backup_restore_verified"] is False
    assert output["production_readiness_changed"] is False


# These cases live in an existing unittest-discovered
# module to preserve NIJA's stable, 25-file CI partition grouping.
import hashlib
import os
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
VERIFY_SCRIPT = ROOT / "ops/recovery/nija_offhost_backup_verify_v4.sh"
VERIFIERS = (
    "nija_state_store_persistence_audit_v441.py",
    "nija_trade_ledger_snapshot_v436.py",
    "nija_account_state_offhost_evidence_v449.py",
    "nija_legacy_global_state_evidence_v462.py",
)
ARCHIVES = (
    "nija-trading-ledger-20261027T160000Z-abcdef.tar.gz",
    "nija-account-state-20261027T160000Z-abcdef.zip",
    "nija-legacy-state-20261027T160000Z-abcdef.zip",
)
EVIDENCE = (
    "CAPTURE_CONTEXT.json",
    "source_persistence_audit.json",
    "ledger_snapshot_receipt.json",
    "account_state_receipt.json",
    "legacy_state_receipt.json",
)
MANIFESTS = (
    "SHA256SUMS",
    "EVIDENCE_SHA256SUMS",
    "VERIFIERS_SHA256SUMS",
)
HISTORICAL_DEPLOY = "f7ffa0692c8c00466a8a58587aa186a63b74687b"
VERIFIED_RENDER_DEPLOY = "37ec05484334dee23baa3b3b689d9bcf8cecf1fa"
OTHER_DEPLOY = "12a9b0b2bfbfa559dc77553a0a98c09e3f82be64"


def _manifest(root: Path, filename: str, paths: tuple[str, ...]) -> None:
    lines = []
    for path in paths:
        digest = hashlib.sha256((root / path).read_bytes()).hexdigest()
        lines.append(f"{digest}  {path}\n")
    (root / filename).write_text("".join(lines), encoding="ascii")


class OffhostRestoreDeploymentPinTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nija-offhost-sha-test-")
        self.addCleanup(self.temp.cleanup)
        self.capture = Path(self.temp.name) / "capture"
        self.capture.mkdir(mode=0o700)
        verifiers = self.capture / "verifiers"
        verifiers.mkdir(mode=0o700)
        for name in VERIFIERS:
            historical_source = subprocess.run(
                ["git", "show", f"{HISTORICAL_DEPLOY}:scripts/{name}"],
                cwd=ROOT, capture_output=True, check=True, timeout=10,
            ).stdout
            (verifiers / name).write_bytes(historical_source)

        # These archives deliberately are NOT valid recovery data. A matching
        # deployment pin may reach isolated restore validation, never pass it.
        for name in ARCHIVES:
            (self.capture / name).write_bytes(b"synthetic-invalid-archive\n")

        payloads = {
            EVIDENCE[0]: {
                "source_service_id": "srv-d98dsr5aeets73fpbaqg",
                "source_deployed_sha": HISTORICAL_DEPLOY,
                "executed_on_existing_instance": True,
                "deployment_authorized": False,
                "trading_authorized": False,
            },
            EVIDENCE[1]: {"storage_paths_aligned": True},
            EVIDENCE[2]: {"status": "captured"},
            EVIDENCE[3]: {"status": "captured"},
            EVIDENCE[4]: {"status": "captured"},
        }
        for filename, payload in payloads.items():
            (self.capture / filename).write_text(
                json.dumps(payload, sort_keys=True), encoding="utf-8"
            )
        _manifest(self.capture, MANIFESTS[0], ARCHIVES)
        _manifest(self.capture, MANIFESTS[1], EVIDENCE)
        _manifest(
            self.capture, MANIFESTS[2], tuple("verifiers/" + n for n in VERIFIERS)
        )
        self.seal = self.capture_seal()

    def capture_seal(self) -> str:
        seal_lines = "".join(
            f"{hashlib.sha256((self.capture / name).read_bytes()).hexdigest()}  {name}\n"
            for name in MANIFESTS
        )
        return hashlib.sha256(seal_lines.encode("ascii")).hexdigest()

    def run_verifier(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            ["bash", str(VERIFY_SCRIPT), str(self.capture), self.seal, *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=25, check=False,
        )

    def test_matching_independently_supplied_sha_reaches_restore_check(self) -> None:
        result = self.run_verifier(HISTORICAL_DEPLOY)
        # Identity and manifests pass, but deliberately corrupted synthetic
        # archives MUST fail. This never fabricates a successful restore.
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OFF_HOST_SOURCE_SEAL=PASS", result.stdout)
        self.assertIn("OFF_HOST_ARCHIVE_AND_RECEIPT_HASHES=PASS", result.stdout)
        self.assertIn("OFF_HOST_PINNED_VERIFIERS=PASS", result.stdout)
        self.assertNotIn("OFF_HOST_RESTORE_AND_ARCHIVE_VERIFICATION=PASS", result.stdout)

    def test_reused_verifier_bytes_are_bound_to_exact_render_commit(self) -> None:
        context = self.capture / EVIDENCE[0]
        report = json.loads(context.read_text(encoding="utf-8"))
        for deploy in (VERIFIED_RENDER_DEPLOY, OTHER_DEPLOY):
            with self.subTest(deploy=deploy):
                report["source_deployed_sha"] = deploy
                context.write_text(json.dumps(report), encoding="utf-8")
                _manifest(self.capture, MANIFESTS[1], EVIDENCE)
                self.seal = self.capture_seal()
                result = self.run_verifier(deploy)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("OFF_HOST_RESTORE_AND_ARCHIVE_VERIFICATION=PASS", result.stdout)
                if deploy == VERIFIED_RENDER_DEPLOY:
                    self.assertIn("OFF_HOST_PINNED_VERIFIERS=PASS", result.stdout)
                else:
                    self.assertIn("STOP: unreviewed verifier source code", result.stderr)

    def test_mismatched_deploy_sha_is_denied_even_with_valid_manifests(self) -> None:
        result = self.run_verifier(OTHER_DEPLOY)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: source identity", result.stderr)
        self.assertNotIn("OFF_HOST_SOURCE_SEAL=PASS", result.stdout)

    def test_missing_independent_deploy_sha_is_denied(self) -> None:
        result = self.run_verifier()
        self.assertEqual(result.returncode, 2)
        self.assertIn("INDEPENDENTLY_CONFIRMED_DEPLOY_SHA", result.stderr)

    def test_malformed_independent_deploy_sha_is_denied(self) -> None:
        result = self.run_verifier("NOT_A_SHA")
        self.assertEqual(result.returncode, 2)
        self.assertIn("INDEPENDENTLY_CONFIRMED_DEPLOY_SHA", result.stderr)
