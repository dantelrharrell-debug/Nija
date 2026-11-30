import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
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
                self.assertFalse(response.json["execution_authorized"])
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(client.post("/api/treasury", auth=auth).status_code, 405)
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write("invalid")
                self.assertEqual(client.get("/api/treasury", auth=auth).status_code, 503)
