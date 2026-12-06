"""Trace both fixed identifier statements through SQLite without source-pin changes."""
import sqlite3
from unittest.mock import patch

import test_nija_lead_storage_preflight as baseline_tests


def test_only_literal_quoted_identifiers_reach_sqlite():
    self = baseline_tests.PreflightTests()
    self.setUp()
    try:
        baseline_tests.make_db(self.lead)
        baseline_tests.make_db(self.forward, forwarding=True)
        calls = []
        original = sqlite3.connect

        def traced(*args, **kwargs):
            db = original(*args, **kwargs)
            db.set_trace_callback(calls.append)
            return db

        with patch("scripts.nija_lead_storage_preflight.sqlite3.connect", side_effect=traced):
            summary = self.run_check()
        self.assertEqual(summary["issues"], [])
        self.assertEqual(
            {statement for statement in calls if statement.startswith(("PRAGMA table_info", "SELECT COUNT"))},
            {'PRAGMA table_info("website_leads")', 'SELECT COUNT(*) FROM "website_leads"',
             'PRAGMA table_info("website_lead_forwarding")', 'SELECT COUNT(*) FROM "website_lead_forwarding"'},
        )

    finally:
        self.tearDown()
