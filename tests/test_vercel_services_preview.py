"""Offline scope and HTTP contract tests for the Vercel preview only."""
from base64 import b64encode
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts.stage_vercel_services import stage

ROOT = Path(__file__).resolve().parents[1]


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.payload = Path(temp.name) / "payload"
        self.manifest = stage(ROOT, self.payload)
        self.services = self.payload / "vercel_services"

    def test_config_names_only_packaged_services_and_no_trading_bindings(self):
        config = json.loads((self.payload / "vercel.json").read_text())
        self.assertEqual(set(config["services"]), {"preview-api", "preview-game", "revenue", "trading-iq"})
        self.assertEqual(config["rewrites"][-1]["destination"]["service"], "trading-iq")
        self.assertFalse(config["git"]["deploymentEnabled"]["preview/ni-vercel-services-20261202"])
        self.assertFalse(config["git"]["deploymentEnabled"]["feature/ni-vercel-services-20261202"])
        self.assertNotIn("crons", config)
        for service in config["services"].values():
            self.assertTrue((self.payload / service["root"]).is_dir())
            self.assertNotIn("bindings", service)
        self.assertIn(
            {"source": "/api/treasury", "destination": {"service": "revenue"}},
            config["rewrites"],
        )

    def test_package_has_only_allowed_sources_and_copies_dashboard_exactly(self):
        self.assertEqual(
            (self.services / "revenue/index.html").read_bytes(),
            (ROOT / "revenue_command_center/index.html").read_bytes(),
        )
        self.assertEqual(
            (self.services / "revenue/bundled_dashboard.py").read_bytes(),
            (ROOT / "revenue_command_center/app.py").read_bytes(),
        )
        self.assertNotIn("requirements.txt", self.manifest)
        self.assertFalse(any(
            item.startswith(("bot/", "game_sandbox/")) or "/api/" in item.removeprefix("vercel_services/")
            or item.endswith((".sqlite", ".db", ".pem", ".env", "node_modules"))
            for item in self.manifest
        ))

    def test_fastapi_has_no_order_auth_docs_or_billing_routes(self):
        with TestClient(module(self.services / "api/app.py", "preview_api_fixture").app) as client:
            response = client.get("/preview-api/healthz")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["trading"])
            self.assertEqual(response.headers["cache-control"], "no-store")
            for route in ("/api/checkout", "/api/orders", "/openapi.json", "/docs"):
                self.assertEqual(client.get(route).status_code, 404)
                self.assertEqual(client.post(route).status_code, 404)

    def test_stateful_game_routes_stay_off_vercel(self):
        client = module(self.services / "game/app.py", "preview_game_fixture").app.test_client()
        response = client.get("/preview-game/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["checkout_available"])
        self.assertFalse(response.json["durable_storage_connected"])
        self.assertFalse(response.json["live_payments"])
        self.assertEqual(client.post("/sandbox/runs", json={}).status_code, 404)

    def test_dashboard_requires_preview_credentials_and_does_not_read_treasury(self):
        with patch.object(sys, "path", [str(self.services / "revenue"), *sys.path]):
            revenue = module(self.services / "revenue/app.py", "preview_revenue_fixture")
        client = revenue.app.test_client()
        identities = revenue.bundled_dashboard.OWNERS
        fixture = {key: secrets.token_urlsafe(32) for key in identities.values()}
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(client.get("/").status_code, 503)
            self.assertEqual(client.get("/api/treasury").status_code, 503)
        with patch.dict("os.environ", fixture, clear=True):
            self.assertEqual(client.get("/").status_code, 401)
            self.assertEqual(client.get("/api/treasury").status_code, 401)
            for identity, key in identities.items():
                encoded = b64encode(f"{identity}:{fixture[key]}".encode()).decode()
                headers = {"Authorization": "Basic " + encoded}
                response = client.get("/", headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"NIJA Revenue Command Center", response.data)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                treasury = client.get("/api/treasury", headers=headers)
                self.assertEqual(treasury.status_code, 503)
                self.assertFalse(treasury.json["execution_authorized"])
