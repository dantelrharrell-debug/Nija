"""Exercise the offline report without touching production data."""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import nija_offhost_ledger_evidence_report_v448 as report
from scripts import nija_trade_ledger_snapshot_v436 as snapshot


class OffhostLedgerEvidenceTests(unittest.TestCase):
    def run_report(self, archive, digest):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = report.main(["--archive", str(archive), "--expected-sha256", digest])
        return status, json.loads(stdout.getvalue())

    def test_cannot_claim_success_without_both_literal_proofs(self):
        cases = [{}, {"expected_archive_sha256_matched": True},
                 {"isolated_restore_test_verified": True},
                 {"expected_archive_sha256_matched": 1, "isolated_restore_test_verified": True},
                 {"expected_archive_sha256_matched": True, "isolated_restore_test_verified": "true"}]
        for proof in cases:
            with self.subTest(proof=proof), patch.object(report, "verify_snapshot", return_value=proof):
                status, evidence = self.run_report("unused", "0" * 64)
                self.assertEqual(status, 1)
                self.assertEqual(evidence["verification"], "failed")
                self.assertIsNone(evidence["submission_journal_present_in_archive"])
                self.assertFalse(evidence["production_readiness_changed"])

    def test_error_does_not_disclose_raw_provider_or_path_details(self):
        with patch.object(report, "verify_snapshot", side_effect=ValueError("private-path-example")):
            status, evidence = self.run_report("unused", "0" * 64)
        self.assertEqual(status, 1)
        self.assertNotIn("private-path-example", str(evidence))
        self.assertFalse(evidence["backup_restore_verified"])

    def test_real_synthetic_restore_distinguishes_inclusion_from_verification(self):
        for include_journal in (False, True):
            with self.subTest(include_journal=include_journal), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                ledger = root / "ledger.db"
                journal = root / "journal.db"
                for path, tables in ((ledger, snapshot.MANDATORY_TABLES),
                                     (journal, snapshot.SUBMISSION_JOURNAL_TABLES)):
                    with contextlib.closing(sqlite3.connect(path)) as connection:
                        for name in tables:
                            connection.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY)")
                        connection.commit()
                env = {var: str(root / "absent") for _, var, _ in snapshot.OPTIONAL_FILES}
                env["NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH"] = str(journal) if include_journal else ""
                old_umask = os.umask(0o077)
                try:
                    with patch.dict(os.environ, env):
                        archive = snapshot.create_snapshot(ledger, root / "capture")
                finally:
                    os.umask(old_umask)
                status, evidence = self.run_report(archive["archive"], archive["sha256"])
                self.assertEqual(status, 0)
                self.assertTrue(evidence["expected_archive_sha256_matched"])
                self.assertTrue(evidence["isolated_restore_test_verified"])
                self.assertIs(evidence["submission_journal_present_in_archive"], include_journal)
                self.assertFalse(evidence["submission_journal_verified"])
                self.assertFalse(evidence["backup_restore_verified"])
                self.assertFalse(evidence["off_host_custody_independently_established"])
                self.assertFalse(evidence["historical_reconciliation_verified"])
                self.assertFalse(evidence["production_readiness_changed"])
                status, evidence = self.run_report(archive["archive"], "0" * 64)
                self.assertEqual(status, 1)
                self.assertEqual(evidence["verification"], "failed")
