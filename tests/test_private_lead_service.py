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
from http.client import IncompleteRead
from threading import Event
from types import SimpleNamespace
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


def request(app, payload, token=None, path="/api/leads/intake", method="POST"):
    body = json.dumps(payload).encode()
    environ = {"PATH_INFO": path, "REQUEST_METHOD": method, "CONTENT_TYPE": "application/json",
               "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
    if token:
        environ["HTTP_AUTHORIZATION"] = "Bearer " + token
    result = {}
    response = app.app(environ, lambda status, headers: result.update(status=int(status[:3]), headers=dict(headers)))
    return result["status"], json.loads(response[0])


TABLE_QUERIES = {
    "private_lead_dispatch": "SELECT * FROM private_lead_dispatch",
    "website_lead_attribution": "SELECT * FROM website_lead_attribution",
    "website_lead_crm_sync": "SELECT * FROM website_lead_crm_sync",
    "website_leads": "SELECT * FROM website_leads",
}


def rows(path, table):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(TABLE_QUERIES[table])]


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
    assert not app.dispatch_crm()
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
    assert app.dispatch_crm()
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
    assert not restored.dispatch_crm()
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


@pytest.mark.parametrize("lease_expires", [False, True])
def test_overlapping_workers_cannot_resend_or_finalize_an_expired_crm_claim(
    private_service, monkeypatch, lease_expires,
):
    app, config, path = private_service
    app.accept(lead())
    other = service.PrivateLeadService(**config)
    sending = Event()
    release = Event()
    calls = []

    def apollo(request, **kwargs):
        calls.append(request)
        sending.set()
        assert release.wait(5)
        return mocked_response({"created_contacts": [{"email": "qa@example.com", "id": "fixture"}]})

    monkeypatch.setattr(crm, "_open_apollo", apollo)
    with ThreadPoolExecutor(1) as pool:
        delivery = pool.submit(app.dispatch_crm)
        try:
            assert sending.wait(5)
            assert rows(path, "website_lead_crm_sync")[0]["state"] == "sending"
            if lease_expires:
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute("UPDATE private_lead_dispatch SET crm_claim_until=1")
            assert not other.dispatch_crm()
        finally:
            release.set()
        assert delivery.result(timeout=5)

    assert len(calls) == 1
    assert rows(path, "website_lead_crm_sync")[0]["state"] == ("uncertain" if lease_expires else "synced")
    assert not other.dispatch_crm()


def test_worker_processes_remaining_work_after_truncated_provider_bodies(private_service, monkeypatch):
    app, _, path = private_service
    app.accept(lead())
    second = {**lead(), "email": "another@example.com"}
    app.accept(second)
    apollo_calls = []
    mail_calls = []

    def apollo(request, **kwargs):
        email = json.loads(request.data)["contacts"][0]["email"]
        response = mocked_response({"created_contacts": [{"email": email, "id": "fixture"}]})
        if not apollo_calls:
            response.read.side_effect = IncompleteRead(b"")
        apollo_calls.append(email)
        return response

    def resend(request, **kwargs):
        response = mocked_response({"id": "fixture"})
        if not mail_calls:
            response.read.side_effect = IncompleteRead(b"")
        mail_calls.append(request)
        return response

    class CycleComplete(Exception):
        pass

    monkeypatch.setattr(crm, "_open_apollo", apollo)
    monkeypatch.setattr(service.NO_REDIRECT, "open", resend)
    monkeypatch.setattr(app.wake, "wait", MagicMock(side_effect=CycleComplete))
    with pytest.raises(CycleComplete):
        app.run_worker()

    assert len(apollo_calls) == len(mail_calls) == 2
    assert {row["state"] for row in rows(path, "website_lead_crm_sync")} == {"uncertain", "synced"}
    assert {row["mail_state"] for row in rows(path, "private_lead_dispatch")} == {"uncertain", "accepted"}
    assert not app.dispatch_crm()
    assert not app.dispatch_receipt()


@pytest.mark.parametrize("attempts", [0, 1])
@pytest.mark.parametrize("claim_columns_present", [False, True])
def test_upgrade_holds_all_old_pending_crm_rows(private_service, attempts, claim_columns_present):
    app, config, path = private_service
    app.accept(lead())
    with closing(sqlite3.connect(path)) as conn, conn:
        if not claim_columns_present:
            conn.execute("ALTER TABLE private_lead_dispatch DROP COLUMN crm_claim_token")
            conn.execute("ALTER TABLE private_lead_dispatch DROP COLUMN crm_claim_until")
        conn.execute("PRAGMA user_version = 0")
        conn.execute("UPDATE website_lead_crm_sync SET attempts=?", (attempts,))
    restarted = service.PrivateLeadService(**config)
    assert not restarted.dispatch_crm()
    current = rows(path, "website_lead_crm_sync")[0]
    assert current["state"] == "uncertain"
    assert current["attempts"] == attempts
    assert current["last_error_code"] == "legacy_dispatch_requires_reconciliation"
    restarted.accept({**lead(), "email": "new@example.com"})
    service.PrivateLeadService(**config)
    assert {row["state"] for row in rows(path, "website_lead_crm_sync")} == {"pending", "uncertain"}


def test_claim_fence_samples_time_after_waiting_for_writer_lock(private_service, monkeypatch):
    app, _, path = private_service
    app.accept(lead())
    sending = Event()
    return_response = Event()
    finalizing = Event()
    current_time = time.time()
    original_connect = service.intake._connect

    def connect():
        conn = original_connect()
        if return_response.is_set():
            def observe(sql):
                if sql.startswith("BEGIN"):
                    finalizing.set()
            conn.set_trace_callback(observe)
        return conn

    def provider(row):
        sending.set()
        assert return_response.wait(5)
        return "synced", ""

    monkeypatch.setattr(service, "time", SimpleNamespace(time=lambda: current_time))
    monkeypatch.setattr(service.intake, "_connect", connect)
    monkeypatch.setattr(app, "_send_crm_contact", provider)

    with ThreadPoolExecutor(1) as pool:
        dispatch = pool.submit(app.dispatch_crm)
        try:
            assert sending.wait(5)
            with closing(sqlite3.connect(path)) as writer, writer:
                writer.execute("BEGIN IMMEDIATE")
                return_response.set()
                assert finalizing.wait(5)
                current_time += service.CLAIM_SECONDS + 1
        finally:
            return_response.set()
        assert dispatch.result(timeout=5)

    assert not app.dispatch_crm()
    current = rows(path, "website_lead_crm_sync")[0]
    assert current["state"] == "uncertain"
    assert current["last_error_code"] == "claim_expired"


def test_readiness_distinguishes_held_delivery_from_dead_or_stalled_worker(private_service, monkeypatch):
    app, _, _ = private_service

    def health():
        return request(app, {}, path="/healthz", method="GET")

    worker = MagicMock()
    monkeypatch.setattr(service, "Thread", MagicMock(return_value=worker))
    assert health() == (200, {"status": "ok"})
    app.start_worker()
    worker.start.assert_called_once()
    assert health() == (200, {"status": "ok"})
    worker.is_alive.return_value = False
    assert health() == (503, {"error": "outbox_unavailable"})
    worker.is_alive.return_value = True
    app._worker_heartbeat -= service.WORKER_STALE_SECONDS + 1
    assert health() == (503, {"error": "outbox_unavailable"})


@pytest.mark.parametrize("form,includes_kit", [
    ("free_trader_assessment", True), ("founding_100_waitlist", False), ("pilot_application", False),
])
def test_transactional_receipt_only_fulfills_the_requested_assessment_kit(
    private_service, monkeypatch, form, includes_kit,
):
    app, config, path = private_service
    event = {**lead(), "form_name": form}
    assert request(app, event, config["token"])[0] == 201
    assert request(app, event, config["token"])[0] == 200
    deliveries = []

    def resend(request, **kwargs):
        deliveries.append(json.loads(request.data))
        return mocked_response({"id": "receipt-fixture"})

    monkeypatch.setattr(service.NO_REDIRECT, "open", resend)
    assert app.dispatch_receipt()
    assert not app.dispatch_receipt()
    assert len(deliveries) == 1
    url = "https://nijaaitrading.com/static/NIJA_Starter_Kit.pdf"
    assert (url in deliveries[0]["text"]) is includes_kit
    assert rows(path, "private_lead_dispatch")[0]["mail_state"] == "accepted"


ATTRIBUTION = {"utm_source": "tiktok", "utm_medium": "social", "utm_campaign": "learn-before-you-trade",
               "referral_code": "creator_01", "page_source": "/free",
               "acquisition_segment": "learn_before_you_trade"}


def test_campaign_attribution_is_persisted_with_the_durable_lead(private_service):
    app, config, path = private_service
    event = lead(attribution=ATTRIBUTION)
    assert request(app, event, config["token"])[0] == 201
    assert request(app, event, config["token"])[0] == 200
    stored = rows(path, "website_lead_attribution")
    assert len(stored) == 1
    assert {k: stored[0][k] for k in ATTRIBUTION} == ATTRIBUTION
    assert stored[0]["event_key"] == rows(path, "website_leads")[0]["event_key"]
    assert request(app, {**event, "attribution": {**ATTRIBUTION, "utm_source": "google"}},
                   config["token"])[0] == 422
    assert request(app, lead(), config["token"])[0] == 201
    assert len(rows(path, "website_lead_attribution")) == 1


@pytest.mark.parametrize("attribution", [
    {}, [], {"utm_source": "a" * 101}, {"utm_source": "has space"}, {"email": "qa@example.com"},
    {"acquisition_segment": "unknown_segment"}, {"page_source": "https://example.com/x"}, {"utm_term": 5},
])
def test_invalid_attribution_rejects_without_persisting(private_service, attribution):
    app, config, path = private_service
    assert request(app, lead(attribution=attribution), config["token"])[0] == 422
    assert rows(path, "website_leads") == []
    assert rows(path, "website_lead_attribution") == []


def test_retry_after_upgrade_may_add_attribution_but_not_change_contact_data(private_service):
    app, config, path = private_service
    event = lead()
    assert request(app, event, config["token"])[0] == 201
    assert request(app, {**event, "attribution": ATTRIBUTION}, config["token"])[0] == 200
    stored = rows(path, "website_lead_attribution")
    assert len(stored) == 1 and stored[0]["utm_source"] == "tiktok"
    assert request(app, {**event, "attribution": {**ATTRIBUTION, "utm_source": "google"}},
                   config["token"])[0] == 200
    assert [r["utm_source"] for r in rows(path, "website_lead_attribution")] == ["tiktok"]
    changed = {**event, "attribution": ATTRIBUTION, "consent_marketing_email": True}
    assert request(app, changed, config["token"])[0] == 422
    assert len(rows(path, "website_leads")) == 1
