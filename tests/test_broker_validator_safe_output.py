"""Credential diagnostics use synthetic data and never touch an exchange."""
import contextlib
import io
import os
import unittest
from unittest.mock import patch

import validate_broker_credentials as validator


class BrokerValidatorSafeOutput(unittest.TestCase):
    def test_presence_is_useful_without_echoing_any_prefix(self):
        sample = "SYNTHETIC-ONLY"
        fixture = dict.fromkeys(("KRAKEN_PLATFORM_API_KEY", "KRAKEN_PLATFORM_API_SECRET",
                                 "COINBASE_ORG_ID", "COINBASE_JWT_KID"), sample)
        output = io.StringIO()
        with patch.dict(os.environ, fixture, clear=True), contextlib.redirect_stdout(output):
            result = validator.validate_credentials()
        self.assertTrue(result["kraken_platform"])
        self.assertFalse(result["coinbase"])
        self.assertIn("KRAKEN_PLATFORM_API_KEY", output.getvalue())
        self.assertIn("present", output.getvalue())
        self.assertNotIn(sample[:6], output.getvalue())

    def test_placeholder_findings_do_not_echo_configured_values(self):
        sample = "dummy-unique-marker"
        with patch.dict(os.environ, {"KRAKEN_PLATFORM_API_KEY": sample,
                                    "KRAKEN_PLATFORM_API_SECRET": "example"}, clear=True):
            result = validator._validate_kraken_platform()
            legacy_ok, legacy_issues = validator._check_pair(
                "KRAKEN_PLATFORM_API_KEY", "KRAKEN_PLATFORM_API_SECRET", "Kraken",
            )
        self.assertFalse(result["valid"])
        self.assertFalse(legacy_ok)
        self.assertIn("placeholder", str(result["issues"]))
        self.assertNotIn(sample, str(result))
        self.assertNotIn(sample, str(legacy_issues))

    def test_provider_exception_keeps_status_without_echoing_payload(self):
        sample = "SYNTHETIC-ERROR-DETAIL"
        output = io.StringIO()
        fixture = {"KRAKEN_PLATFORM_API_KEY": "fixture-only", "KRAKEN_PLATFORM_API_SECRET": "fixture-only"}
        with patch.dict(os.environ, fixture, clear=True), contextlib.redirect_stdout(output), \
             patch.object(validator, "_kraken_public_request", side_effect=RuntimeError(sample)), \
             patch.object(validator, "_kraken_private_request") as private_request:
            self.assertFalse(validator.test_kraken_platform())
        private_request.assert_not_called()
        self.assertIn("Could not reach Kraken public API", output.getvalue())
        self.assertNotIn(sample, output.getvalue())

    def test_permission_failure_preserves_read_only_guidance_without_payload(self):
        sample = "UNSAFE-REPLY-DETAIL"
        output = io.StringIO()
        fixture = {"KRAKEN_PLATFORM_API_KEY": "fixture-only", "KRAKEN_PLATFORM_API_SECRET": "fixture-only"}
        with patch.dict(os.environ, fixture, clear=True), contextlib.redirect_stdout(output), \
             patch.object(validator, "_kraken_public_request", return_value={
                 "result": {"unixtime": int(validator.time.time())},
             }), patch.object(validator, "_kraken_private_request", return_value={
                 "error": ["EAPI:Permission denied " + sample],
             }) as request:
            self.assertFalse(validator.test_kraken_platform())
        self.assertEqual(request.call_args.args[0], "Balance")
        self.assertIn("Query Funds, not order or withdrawal access", output.getvalue())
        self.assertNotIn(sample, output.getvalue())
