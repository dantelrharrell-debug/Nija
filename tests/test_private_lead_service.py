"""Synthetic isolated coverage for PocketBase lead intake, outbox and restore."""
import io
import json
import secrets
import sqlite3
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

import private_lead_service as service
import render_lead_crm_sync as crm


@pytest.fixture
def private_service(monkeypatch, tmp_path):
    path = tmp_path / "isolated.sqlite3"
    monkeypatch.setenv("NIJA_LEAD_DB_PATH", str(path))
    config = dict(token=secrets.token_urlsafe(), activation=time.time() - 60,
                  apollo_key=secrets.token_urlsafe(), resend_key=secrets.token_urlsafe(),
                  sender="qa@nijaaitrading.com")
    return service.PrivateLeadService(**config), config, path


def lead(**changes):
    timestamp = datetime.now(timezone.utc).isoformat()
    return dict(source_event_id="evt_" + secrets.token_hex(12), source_created_at=timestamp,
                submitted_at=timestamp, form_name="free_trader_assessment", email="qa@example.com",
                name="Isolated Fixture", crm_allowed=True, receipt_requested=True,
                email_suppressed=False, consent_marketing_email=False, **changes)


def request(app, payload, token=None, path="/api/leads/intake"):
    body = json.dumps(payload).encode()
    environ = {"PATH_INFO": path, "REQUEST_METHOD": "POST", "CONTENT_TYPE": "application/json",
               "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
    if token:
        environ["HTTP_AUTHORIZATION"] = "Bearer " + token
    result = {}
    response = app.app(environ, lambda status, headers: result.update(status=int(status[:3]), headers=dict(headers)))
    return result["status"], json.loads(response[0])


def rows(path, table):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM " + table)]


def mocked_response(data):
    response = MagicMock(status=200)
    response.read.return_value = json.dumps(data).encode()
    response.__enter__.return_value = response
    return response


def test_authenticated_concurrent_duplicates_and_distinct_submissions(private_service):
    app, config, path = private_service
    event = lead()
    assert request(app, event)[0] == 401
    assert request(app, event, secrets.token_urlsafe())[0] == 401
    assert request(app, event, config["token"], path="/api/leads/account-check")[0] == 404
    with ThreadPoolExecutor(8) as pool:
        output = list(pool.map(lambda _: request(app, event, config["token"]), range(20)))
    assert [code for code, _ in output].count(201) == 1
    assert [code for code, _ in output].count(200) == 19
    assert len({body["lead_id"] for _, body in output}) == 1
    assert request(app, {**event, "email": "different@example.com"}, config["token"])[0] == 422
    assert request(app, lead(), config["token"])[0] == 201
    assert len(rows(path, "website_leads")) == 2
    assert len(rows(path, "website_lead_crm_sync")) == 2


def test_suppression_no_implicit_crm_and_no_historical_replay(private_service):
    app, config, path = private_service
    event = lead()
    stale = datetime.fromtimestamp(config["activation"] - 1, timezone.utc).isoformat()
    assert request(app, {**event, "source_created_at": stale}, config["token"])[0] == 422
    missing = {k: v for k, v in event.items() if k != "email_suppressed"}
    assert request(app, missing, config["token"])[0] == 422
    app.accept({**event, "email_suppressed": True, "crm_allowed": False})
    app.accept({**lead(), "receipt_requested": False, "crm_allowed": False})
    assert not app.dispatch_receipt()
    assert {row["mail_state"] for row in rows(path, "private_lead_dispatch")} == {"suppressed", "skipped"}
    assert crm._sync_pending_sqlite(config["apollo_key"], 20, recover_recent=False)["attempted"] == 0
    assert len(rows(path, "website_leads")) == 2
    assert rows(path, "website_lead_crm_sync") == []


def test_atomic_intake_rolls_back_on_queue_failure(private_service, monkeypatch):
    app, config, path = private_service

    def disk_failure(*args):
        raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(crm, "enqueue_sqlite_lead", disk_failure)
    assert request(app, lead(), config["token"])[0] == 503
    assert rows(path, "website_leads") == []
    assert rows(path, "private_lead_dispatch") == []


def test_apollo_resend_concurrent_dispatch_restart_and_sqlite_restore(private_service, monkeypatch, tmp_path):
    app, config, path = private_service
    event = lead()
    app.accept(event)
    def apollo(request, **kwargs):
        body = json.loads(request.data)
        assert body["run_dedupe"] is True and len(body["contacts"]) == 1
        return mocked_response({"existing_contacts": [{"email": event["email"], "id": "fixture"}]})

    sends = []

    def resend(request, **kwargs):
        assert request.full_url == service.RESEND_URL
        assert request.get_header("Idempotency-key").startswith("lead-receipt/")
        body = json.loads(request.data)
        assert body["tags"][0]["value"] == event["source_event_id"]
        assert "marketing" not in request.data.decode()
        sends.append(request)
        return mocked_response({"id": "fixture-message-id"})

    monkeypatch.setattr(crm, "_open_apollo", apollo)
    monkeypatch.setattr(service.NO_REDIRECT, "open", resend)
    assert crm._sync_pending_sqlite(config["apollo_key"], 20, recover_recent=False)["synced"] == 1
    restarted = service.PrivateLeadService(**config)
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda _: restarted.dispatch_receipt(), range(12))) == 1
    assert len(sends) == 1
    assert rows(path, "private_lead_dispatch")[0]["mail_id"] == "fixture-message-id"
    assert rows(path, "website_lead_crm_sync")[0]["state"] == "synced"

    backup = tmp_path / "restore.sqlite3"
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(backup)) as destination:
        source.backup(destination)
        assert destination.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    monkeypatch.setenv("NIJA_LEAD_DB_PATH", str(backup))
    restored = service.PrivateLeadService(**config)
    assert restored.accept(event)["duplicate"]
    assert not restored.dispatch_receipt()
    assert crm._sync_pending_sqlite(config["apollo_key"], 20, recover_recent=False)["attempted"] == 0
    assert rows(backup, "private_lead_dispatch") == rows(path, "private_lead_dispatch")


@pytest.mark.parametrize("status, expected", [(429, "pending"), (401, "needs_review"), (500, "uncertain")])
def test_failed_resend_outcomes(private_service, monkeypatch, status, expected):
    app, _, path = private_service
    app.accept(lead())

    def fail(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, status, "synthetic failure", None, None)

    monkeypatch.setattr(service.NO_REDIRECT, "open", fail)
    assert app.dispatch_receipt()
    assert rows(path, "private_lead_dispatch")[0]["mail_state"] == expected
    assert not app.dispatch_receipt()


def test_interrupted_claim_is_held(private_service):
    app, _, path = private_service
    app.accept(lead())
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE private_lead_dispatch SET mail_state='sending', claim_until=1")
    assert not app.dispatch_receipt()
    assert rows(path, "private_lead_dispatch")[0]["mail_state"] == "uncertain"
