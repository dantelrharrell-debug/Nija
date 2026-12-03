"""Offline checks of the legacy read-only balance diagnostic."""
import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parent.parent / "test_v2_balance.py"
SPEC = importlib.util.spec_from_file_location("legacy_balance_diagnostic", SOURCE)
diagnostic = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diagnostic)


class BalanceDiagnosticRedaction(unittest.TestCase):
    def _run_failure(self, *, connection_error=None, balance_error=None):
        output = io.StringIO()
        with patch.object(diagnostic, "_check_credentials", return_value=("key", "secret")), \
             patch.object(diagnostic, "_connect", return_value=(None, {}), side_effect=connection_error), \
             patch.object(diagnostic, "_get_balances", side_effect=balance_error), \
             contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            diagnostic.main()
        self.assertEqual(stopped.exception.code, 1)
        return output.getvalue()

    def test_connection_error_reports_status_without_provider_details(self):
        detail = "mock provider diagnostic contains sensitive account data"
        output = self._run_failure(connection_error=RuntimeError(detail))
        self.assertIn("read-only connection check failed", output)
        self.assertNotIn(detail, output)

    def test_balance_error_reports_status_without_provider_details(self):
        detail = "mock response contains private balance and account data"
        output = self._run_failure(balance_error=ValueError(detail))
        self.assertIn("balance details are unavailable", output)
        self.assertNotIn(detail, output)

    def test_no_secrets_in_shell_guidance(self):
        output = io.StringIO()
        with patch.dict(diagnostic.os.environ, {}, clear=True), contextlib.redirect_stdout(output), \
             self.assertRaises(SystemExit) as stopped:
            diagnostic._check_credentials()
        self.assertEqual(stopped.exception.code, 1)
        self.assertIn("private secret store", output.getvalue())
        self.assertNotIn("export ", output.getvalue())

    def test_existing_read_only_balance_format_is_retained(self):
        totals = diagnostic._get_balances(None, {"accounts": [
            {"currency": "USD", "available_balance": {"value": "4.25"}},
            {"currency": "USDC", "available_balance": {"value": "2.75"}},
        ]})
        self.assertEqual(totals["trading_balance"], 7.0)
