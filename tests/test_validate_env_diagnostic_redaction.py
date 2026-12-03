"""Offline checks for the optional account diagnostics."""
import contextlib
import io
import os
import sys
import types
import unittest
import uuid
from unittest.mock import patch

import validate_all_env_vars as validation


class EnvironmentDiagnosticTests(unittest.TestCase):
    def test_unexpected_key_and_pem_never_echo_to_console(self):
        key, secret = str(uuid.uuid4()), str(uuid.uuid4())
        out = io.StringIO()
        with patch.dict(os.environ, {"COINBASE_API_KEY": key, "COINBASE_API_SECRET": secret},
                        clear=True), patch.object(validation, "_coinbase_live_test",
                                                   return_value=(False, "Unavailable")), contextlib.redirect_stdout(out):
            self.assertTrue(validation.check_coinbase())
        self.assertNotIn(key, out.getvalue())
        self.assertNotIn(secret, out.getvalue())
        self.assertIn("account-view", out.getvalue())
        self.assertNotIn("Grant 'View' and 'Trade'", out.getvalue())

    def test_sdk_failure_details_are_not_returned(self):
        private = str(uuid.uuid4())
        rest = types.ModuleType("coinbase.rest")
        class Client:
            def __init__(self, **kwargs):
                pass

            def get_accounts(self):
                raise RuntimeError("timeout " + private)

        rest.RESTClient = Client
        with patch.dict(sys.modules, {"coinbase": types.ModuleType("coinbase"), "coinbase.rest": rest}):
            status, detail = validation._coinbase_live_test("identifier", "fixture")
        self.assertFalse(status)
        self.assertNotIn(private, detail)
        self.assertIn("timeout", detail.lower())
