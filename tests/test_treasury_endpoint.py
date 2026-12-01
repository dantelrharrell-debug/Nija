import json
import os
import signal
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from permanent_capital import REQUIRED
from revenue_command_center.app import app


class TreasuryEndpointTests(unittest.TestCase):
    def test_owner_and_evidence_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "evidence.json")
            env = {
                "NIJA_OWNER_BUSINESS_PASSWORD": "synthetic-business-password",
                "NIJA_OWNER_PERSONAL_PASSWORD": "synthetic-personal-password",
                "NIJA_TREASURY_EVIDENCE_FILE": path,
                "NIJA_TREASURY_OWNER_ID": "synthetic-owner",
            }
            with patch.dict(os.environ, env, clear=True):
                client = app.test_client()
                auth = ("dante.harrell@nijaaitrading.com", env["NIJA_OWNER_BUSINESS_PASSWORD"])
                self.assertEqual(client.get("/api/treasury").status_code, 401)
                self.assertEqual(client.get("/api/treasury", auth=("unknown", "wrong")).status_code, 401)
                self.assertEqual(client.get("/api/treasury?evidence_verified=true", auth=auth).status_code, 503)
                records = [
                    dict(category=category, reference=str(index), owner_id="synthetic-owner",
                         currency="USD", reconciled=True,
                         observed_at=datetime.now(timezone.utc).isoformat(),
                         amount_cents=10000 if index == 0 else 1000)
                    for index, category in enumerate(REQUIRED)
                ]
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                response = client.get("/api/treasury", auth=auth)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["surplus_cents"], 6000)
                self.assertIsNone(response.json["balances_cents"]["restricted_cash"])
                self.assertIsNone(response.json["operating_runway_days"])
                self.assertFalse(response.json["execution_authorized"])
                expiry = datetime.fromisoformat(response.json["evidence_expires_at"])
                checked = datetime.fromisoformat(response.json["server_checked_at"])
                self.assertEqual(expiry, min(datetime.fromisoformat(r["observed_at"]) for r in records) + timedelta(hours=24))
                self.assertGreater(expiry, checked)
                records.append(dict(category="restricted_cash", reference="restricted",
                                    owner_id="synthetic-owner", currency="USD", reconciled=True,
                                    observed_at=datetime.now(timezone.utc).isoformat(), amount_cents=50000))
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                extended = client.get("/api/treasury", auth=auth)
                self.assertEqual(extended.json["balances_cents"]["restricted_cash"], 50000)
                self.assertEqual(extended.json["surplus_cents"], 6000)
                now = datetime.now(timezone.utc)
                period = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
                records.append(dict(category="monthly_operating_cash_outflow", reference="outflow",
                                    owner_id="synthetic-owner", currency="USD", reconciled=True,
                                    observed_at=now.isoformat(), amount_cents=1000, period=period))
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                self.assertEqual(client.get("/api/treasury", auth=auth).json["operating_runway_days"], 210)
                records[-1]["period"] = "2020-01"
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                self.assertEqual(client.get("/api/treasury", auth=auth).status_code, 503)
                records[-1]["period"] = period
                denied = client.get("/api/treasury")
                self.assertEqual(denied.status_code, 401)
                self.assertNotIn("evidence_expires_at", denied.get_data(as_text=True))
                records[0]["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                stale = client.get("/api/treasury", auth=auth)
                self.assertEqual(stale.status_code, 503)
                self.assertNotIn("evidence_expires_at", stale.json)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(client.post("/api/treasury", auth=auth).status_code, 405)
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write("invalid")
                self.assertEqual(client.get("/api/treasury", auth=auth).status_code, 503)

    def test_monthly_outflow_expires_at_calendar_rollover(self):
        now = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
        rollover = datetime(2027, 1, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "evidence.json")
            env = {
                "NIJA_OWNER_BUSINESS_PASSWORD": "synthetic-business-password",
                "NIJA_OWNER_PERSONAL_PASSWORD": "synthetic-personal-password",
                "NIJA_TREASURY_EVIDENCE_FILE": path,
                "NIJA_TREASURY_OWNER_ID": "synthetic-owner",
            }
            records = [
                dict(category=category, reference=str(index), owner_id="synthetic-owner",
                     currency="USD", reconciled=True, observed_at=now.isoformat(),
                     amount_cents=10000 if index == 0 else 1000)
                for index, category in enumerate(REQUIRED)
            ]
            outflow = dict(category="monthly_operating_cash_outflow", reference="outflow",
                           owner_id="synthetic-owner", currency="USD", reconciled=True,
                           observed_at=now.isoformat(), amount_cents=1000, period="2026-11")
            with patch.dict(os.environ, env, clear=True), patch(
                    "revenue_command_center.app.datetime", wraps=datetime) as clock:
                client = app.test_client()
                auth = ("dante.harrell@nijaaitrading.com", env["NIJA_OWNER_BUSINESS_PASSWORD"])
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records, stream)
                clock.now.return_value = now
                without_outflow = client.get("/api/treasury", auth=auth)
                self.assertEqual(without_outflow.status_code, 200)
                self.assertEqual(datetime.fromisoformat(without_outflow.json["evidence_expires_at"]),
                                 now + timedelta(hours=24))
                with open(path, "w", encoding="utf-8") as stream:
                    json.dump(records + [outflow], stream)
                before = client.get("/api/treasury", auth=auth)
                self.assertEqual(before.status_code, 200)
                self.assertEqual(before.json["operating_runway_days"], 210)
                self.assertEqual(datetime.fromisoformat(before.json["evidence_expires_at"]), rollover)
                clock.now.side_effect = [now, rollover]
                crossing = client.get("/api/treasury", auth=auth)
                self.assertEqual(crossing.status_code, 503)
                self.assertIsNone(crossing.json["operating_runway_days"])
                self.assertNotIn("evidence_expires_at", crossing.json)
                self.assertFalse(crossing.json["execution_authorized"])
                clock.now.side_effect = None
                clock.now.return_value = rollover
                after = client.get("/api/treasury", auth=auth)
                self.assertEqual(after.status_code, 503)
                self.assertFalse(after.json["execution_authorized"])

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(signal, "SIGALRM"), "requires a POSIX FIFO")
    def test_misconfigured_pipe_fails_closed_without_blocking(self):
        def fail_if_blocked(_signal, _frame):
            raise AssertionError("Treasury blocked opening its configured evidence path")

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "evidence.pipe")
            os.mkfifo(path)
            env = {
                "NIJA_OWNER_BUSINESS_PASSWORD": "synthetic-business-password",
                "NIJA_OWNER_PERSONAL_PASSWORD": "synthetic-personal-password",
                "NIJA_TREASURY_EVIDENCE_FILE": path,
                "NIJA_TREASURY_OWNER_ID": "synthetic-owner",
            }
            with patch.dict(os.environ, env, clear=True):
                previous = signal.signal(signal.SIGALRM, fail_if_blocked)
                try:
                    signal.alarm(2)
                    auth = ("dante.harrell@nijaaitrading.com", env["NIJA_OWNER_BUSINESS_PASSWORD"])
                    response = app.test_client().get("/api/treasury", auth=auth)
                finally:
                    signal.alarm(0)
                    signal.signal(signal.SIGALRM, previous)
                self.assertEqual(response.status_code, 503)
                self.assertFalse(response.json["execution_authorized"])
                self.assertNotIn("evidence_expires_at", response.json)
