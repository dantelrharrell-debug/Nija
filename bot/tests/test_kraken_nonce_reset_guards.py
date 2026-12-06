"""Exercise the operator command without a broker, running writer, or nonce store."""
from unittest import TestCase
from unittest.mock import patch

import reset_kraken_nonce as reset


class NonceResetGuardTests(TestCase):
    def test_preview_only_inventories_files(self):
        with patch.object(reset, "DRY_RUN", True), patch.object(
            reset, "find_nonce_files", return_value=["synthetic.state"]
        ), patch.object(reset, "check_no_bot_running") as inventory, patch.object(
            reset, "reset_nonce"
        ) as manager, patch.object(reset, "live_test") as broker:
            self.assertEqual(reset.main(), 0)
            inventory.assert_not_called()
            manager.assert_not_called()
            broker.assert_not_called()

    def test_missing_authority_blocks_before_reading_nonce_store(self):
        with patch.object(reset, "DRY_RUN", False), patch.object(
            reset, "assert_startup_write_authority", side_effect=RuntimeError("unavailable")
        ), patch.object(reset, "find_nonce_files") as files:
            self.assertEqual(reset.main(), 1)
            files.assert_not_called()

    def test_failed_reset_never_calls_kraken(self):
        with patch.object(reset, "DRY_RUN", False), patch.object(
            reset, "assert_startup_write_authority"
        ), patch.object(reset, "check_no_bot_running", return_value=True), patch.object(
            reset, "check_clock", return_value=True
        ), patch.object(reset, "check_credentials", return_value=True), patch.object(
            reset, "find_nonce_files", return_value=[]
        ), patch.object(reset, "reset_nonce", return_value=(None, None)), patch.object(
            reset, "live_test"
        ) as broker:
            self.assertEqual(reset.main(), 1)
            broker.assert_not_called()

    def test_unknown_clock_stops_before_backup(self):
        with patch.object(reset, "DRY_RUN", False), patch.object(
            reset, "assert_startup_write_authority"
        ), patch.object(reset, "check_no_bot_running", return_value=True), patch.object(
            reset, "check_clock", return_value=False
        ), patch.object(reset, "find_nonce_files") as files:
            self.assertEqual(reset.main(), 1)
            files.assert_not_called()
