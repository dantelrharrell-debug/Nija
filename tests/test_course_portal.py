"""Fail-closed NIJA course-portal integration and asset integrity tests."""
from __future__ import annotations
import hashlib
import io
import json
import zipfile

import pytest
from sqlalchemy import create_engine

from course_portal import PortalStore, validate_bundle


def test_recovery_requires_the_recipient_reverified_for_the_purchase(tmp_path, monkeypatch):
    from flask import Flask
    from types import SimpleNamespace
    from unittest.mock import Mock
    from sqlalchemy import func, select
    from course_fulfillment import CourseLedger
    import course_portal as portal

    current = "current@example.invalid"
    prior = "prior@example.invalid"
    sid = "cs_test_recipient_recovery"
    engine = create_engine(f"sqlite:///{tmp_path / 'course.db'}")
    ledger = CourseLedger(engine)
    ledger.upsert(sid, prior, None, None, "paid", True)
    app = Flask(__name__)
    app.config["COURSE_LEDGER"] = ledger
    store = portal.register_course_portal(app, SimpleNamespace(engine=engine))
    client = app.test_client()

    def reverify(session_id):
        assert session_id == sid
        ledger.upsert(sid, current, None, None, "paid", True)
        return ledger.get(sid)

    send = Mock(return_value="offline-provider-fixture")
    monkeypatch.setattr(portal, "_email_ready", lambda app: True)
    monkeypatch.setattr(portal, "_valid_paid", reverify)
    monkeypatch.setattr(portal, "_email_access", send)
    rejected = client.post("/course-portal/recover", data={"email": prior})
    assert rejected.status_code == 202
    assert not send.called
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(store.tokens)) == 0
    allowed = client.post("/course-portal/recover", data={"email": current})
    assert allowed.status_code == 202 and allowed.data == rejected.data
    assert send.call_count == 1 and send.call_args.args[:2] == (current, sid)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(store.tokens)) == 1


@pytest.mark.parametrize("recipient", ["stale@example.invalid", None, "current@example.invalid"])
def test_initial_delivery_requires_reverified_recipient(monkeypatch, recipient):
    from flask import Flask
    from unittest.mock import Mock
    import course_portal as portal

    current = "current@example.invalid"
    sid = "cs_test_recipient_delivery"
    app = Flask(__name__)
    store = Mock()
    store.mark_sending.return_value = True
    store.mint_initial.return_value = "local-claim-fixture"
    app.config["COURSE_PORTAL_STORE"] = store
    monkeypatch.setattr(portal, "_email_ready", lambda app: True)
    monkeypatch.setattr(portal, "_valid_paid", lambda sid: {"customer_email": recipient})
    send = Mock(return_value="offline-provider-fixture")
    monkeypatch.setattr(portal, "_email_access", send)
    with app.app_context():
        portal._dispatch_one(sid, current)
    if recipient != current:
        assert not store.mint_initial.called
        assert not send.called
        store.mark_mail.assert_called_once_with(sid, "error", error="recipient_not_verified")
    else:
        store.mint_initial.assert_called_once_with(sid)
        send.assert_called_once_with(current, sid, "local-claim-fixture", delivery=True)
        store.mark_mail.assert_called_once_with(sid, "sent", provider_id="offline-provider-fixture")


def test_course_routes_do_not_grant_anonymous_access(tmp_path, monkeypatch):
    import billing_service as billing
    from billing_service_store import BillingServiceStore

    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    store = BillingServiceStore(f"sqlite:///{tmp_path / 'app.db'}")
    app = billing.create_app(store)
    client = app.test_client()

    assert client.get("/course-portal/").status_code == 200
    assert client.get("/course-portal/library").status_code == 303
    resp = client.get("/course-portal/file/NIJA_Trading_Foundations_eBook.pdf")
    assert resp.status_code == 403
    assert resp.get_json()["error"] == "verified_course_access_required"
    assert client.get("/course-portal/thank-you").status_code == 200
    assert b"Payment Verified" not in client.get("/course-portal/thank-you").data
    assert client.get("/course-portal/thank-you?session_id=cs_fake").status_code == 200
    assert b"Payment Verified" not in client.get("/course-portal/thank-you?session_id=cs_fake").data
    assert client.get("/course-portal/readyz").get_json()["ready"] is False
    assert client.post("/course-portal/admin/import").status_code == 403
    assert client.post("/course-portal/admin/retry").status_code == 403


def test_email_recovery_is_generic_for_unknown_customer(tmp_path, monkeypatch):
    import billing_service as billing
    from billing_service_store import BillingServiceStore
    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    store = BillingServiceStore(f"sqlite:///{tmp_path / 'app.db'}")
    client = billing.create_app(store).test_client()
    resp = client.post("/course-portal/recover", data={"email": "unknown@example.com"})
    assert resp.status_code == 202
    assert b"If this email has a verified course purchase" in resp.data


def test_one_time_magic_tokens_cannot_be_reused(tmp_path):
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'portal.db'}"))
    token = store.mint("cs_example")
    assert store.consume(token) == "cs_example"
    assert store.consume(token) is None


def test_initial_delivery_token_is_stable_for_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "S" * 48)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'portal.db'}"))
    first = store.mint_initial("cs_example")
    assert first == store.mint_initial("cs_example")
    assert store.consume(first) == "cs_example"
    assert store.consume(first) is None


def test_bundle_integrity_and_reject_modified_asset(monkeypatch):
    import course_portal as course
    pdf = b"%PDF-1.4\nreference example"
    mp3 = b"ID3" + b"\x00" * 12
    good = {"Sample.pdf": pdf, "Sample.mp3": mp3}
    hashes = {name: hashlib.sha256(blob).hexdigest() for name, blob in good.items()}
    monkeypatch.setattr(course, "ALLOWED", hashes)

    def archive(blobs):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for filename, content in blobs.items():
                z.writestr(filename, content)
            z.writestr("file_manifest.json", json.dumps([
                {"filename": filename, "sha256": digest}
                for filename, digest in hashes.items()
            ]))
        return b.getvalue()

    ok = archive(good)
    assert validate_bundle(ok) == hashlib.sha256(ok).hexdigest()

    damaged = archive({"Sample.pdf": pdf, "Sample.mp3": mp3 + b"X"})
    with pytest.raises(ValueError, match="asset_digest_mismatch"):
        validate_bundle(damaged)

    with pytest.raises(ValueError):
        validate_bundle(b"not a zip")


def test_authenticated_library_serves_only_purchased_content(tmp_path, monkeypatch):
    import billing_service as billing
    import course_portal as portal
    from billing_service_store import BillingServiceStore
    from itsdangerous import URLSafeTimedSerializer

    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'authed.db'}")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "test-session-secret-" * 4)
    monkeypatch.setattr(portal.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(portal.PortalStore, "asset_bytes",
                        lambda self, filename: b"%PDF-1.4\\nVerified" if filename.endswith(".pdf") else b"ID3test")
    monkeypatch.setattr(portal, "_valid_paid",
                        lambda sid: {"customer_email": "buyer@example.com"} if sid == "cs_good" else None)
    store = BillingServiceStore(f"sqlite:///{tmp_path / 'authed.db'}")
    app = billing.create_app(store)
    client = app.test_client()
    assert client.get("/course-portal/file/NIJA_Trading_Foundations_eBook.pdf", base_url="https://localhost").status_code == 403
    signer = URLSafeTimedSerializer("test-session-secret-" * 4, salt="nija-foundations-portal-v1")
    cookie = signer.dumps({"sid": "cs_good", "email": "buyer@example.com"})
    client.set_cookie("nija_foundations_session", cookie, path="/course-portal", secure=True)

    assert client.get("/course-portal/library", base_url="https://localhost").status_code == 200
    pdf = client.get("/course-portal/file/NIJA_Trading_Foundations_eBook.pdf", base_url="https://localhost")
    assert pdf.status_code == 200
    assert pdf.content_type.startswith("application/pdf")
    audio = client.get("/course-portal/file/NIJA_AI_Trading_Foundations_Final_Audiobook_Under_50MB.mp3", base_url="https://localhost")
    assert audio.status_code == 200
    assert audio.content_type.startswith("audio/mpeg")

    monkeypatch.setattr(portal, "_valid_paid", lambda sid: None)
    assert client.get("/course-portal/file/NIJA_Trading_Foundations_eBook.pdf", base_url="https://localhost").status_code == 403



def test_claim_token_survives_disabled_and_unverified_payment(tmp_path, monkeypatch):
    """A valid one-time link must not be burned by service/payment outages."""
    import billing_service as billing
    import course_portal as portal
    from billing_service_store import BillingServiceStore

    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'claim.db'}")
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "test-session-secret-" * 4)
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setattr(portal.PortalStore, "has_bundle", lambda self: True)
    store = BillingServiceStore(f"sqlite:///{tmp_path / 'claim.db'}")
    app = billing.create_app(store)
    client = app.test_client()
    tokens = app.config["COURSE_PORTAL_STORE"]

    sid = "cs_claim_only_once"
    token = tokens.mint(sid)
    claim_url = "/course-portal/claim"
    claim = {"token": token}

    # Disabled delivery must not consume the token.
    assert client.post(claim_url, data=claim, base_url="https://localhost").status_code == 403
    assert tokens.inspect_unconsumed(token) == sid

    # Even when the portal is up, an unverified payment cannot burn the link.
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    monkeypatch.setattr(portal, "_valid_paid", lambda _sid: None)
    assert client.post(claim_url, data=claim, base_url="https://localhost").status_code == 403
    assert tokens.inspect_unconsumed(token) == sid

    # Upon authoritative payment verification the token works exactly once.
    monkeypatch.setattr(portal, "_valid_paid",
                        lambda query_sid: {"customer_email": "buyer@example.com"}
                        if query_sid == sid else None)
    probe = client.head(claim_url, base_url="https://localhost")
    assert probe.status_code == 204 and not probe.data
    assert "Set-Cookie" not in probe.headers and tokens.inspect_unconsumed(token) == sid
    accepted = client.post(claim_url, data=claim, base_url="https://localhost")
    assert accepted.status_code == 303
    assert accepted.headers["Location"] == "/course-portal/library"
    assert tokens.inspect_unconsumed(token) is None
    assert client.post(claim_url, data=claim, base_url="https://localhost").status_code == 403





def test_claim_page_never_carries_the_secret_and_legacy_query_tokens_are_retired(tmp_path, monkeypatch):
    """Rev 137: secrets travel in the fragment/POST body; a query-string token is burned, not honoured."""
    import billing_service as billing
    import course_portal as portal
    from billing_service_store import BillingServiceStore

    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'claim2.db'}")
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "test-session-secret-" * 4)
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    monkeypatch.setattr(portal.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(portal, "_valid_paid", lambda _sid: {"customer_email": "buyer@example.com"})
    app = billing.create_app(BillingServiceStore(f"sqlite:///{tmp_path / 'claim2.db'}"))
    client = app.test_client()
    tokens = app.config["COURSE_PORTAL_STORE"]
    token = tokens.mint("cs_claim_legacy")

    page = client.get("/course-portal/claim", base_url="https://localhost")
    assert page.status_code == 200 and token not in page.get_data(as_text=True)
    assert "location.hash" in page.get_data(as_text=True)
    assert page.headers["Referrer-Policy"] == "no-referrer"

    legacy = client.get("/course-portal/claim?token=" + token, base_url="https://localhost")
    assert legacy.status_code == 403 and token not in legacy.get_data(as_text=True)
    assert "Set-Cookie" not in legacy.headers
    assert tokens.inspect_unconsumed(token) is None          # exposed token is retired
    assert client.post("/course-portal/claim", data={"token": token},
                       base_url="https://localhost").status_code == 403
def _synthetic_private_course_bundle(monkeypatch):
    import course_portal as course
    files = {
        "unit.pdf": b"%PDF-1.6\n" + b"long-form-risk-exercise-" * 250,
        "audio.mp3": b"ID3" + b"private-audio-" * 300,
    }
    expected = {name: hashlib.sha256(value).hexdigest() for name, value in files.items()}
    monkeypatch.setattr(course, "ALLOWED", expected)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, value)
        archive.writestr("file_manifest.json", json.dumps([
            {"filename": name, "sha256": digest} for name, digest in expected.items()
        ]))
    return files, buffer.getvalue()


def test_isolated_chunked_course_import_is_integrity_checked_and_idempotent(tmp_path, monkeypatch):
    import course_portal as course
    from sqlalchemy import select, func
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_ASSET_CHUNKS", "true")
    monkeypatch.setattr(course, "CHUNK_BYTES", 256)
    originals, archive = _synthetic_private_course_bundle(monkeypatch)
    digest = course.validate_bundle(archive)
    engine = create_engine(f"sqlite:///{tmp_path / 'chunks.db'}")
    store = PortalStore(engine)
    assert not store.has_bundle()
    store.import_bundle(archive, digest)
    assert store.has_bundle()
    assert store.asset_bytes("NIJA_Foundations_Customer_Package.zip") == archive
    assert store.asset_bytes("unit.pdf") == originals["unit.pdf"]
    assert store.asset_bytes("audio.mp3") == originals["audio.mp3"]
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(store.assets)).scalar_one() == 0
        parts = conn.execute(select(func.count()).select_from(store.asset_chunks)).scalar_one()
        assert parts > 2
    # New process instance, same DB: archive remains available and private.
    assert PortalStore(engine).asset_bytes("unit.pdf") == originals["unit.pdf"]
    store.import_bundle(archive, digest)
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(store.asset_chunks)).scalar_one() == parts
    with pytest.raises(ValueError, match="asset_digest_mismatch"):
        store.import_bundle(archive, "0" * 64)


def test_chunked_course_write_interruption_does_not_publish_partial_archive(tmp_path, monkeypatch):
    import course_portal as course
    from sqlalchemy import event
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_ASSET_CHUNKS", "true")
    monkeypatch.setattr(course, "CHUNK_BYTES", 512)
    originals, archive = _synthetic_private_course_bundle(monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'interrupted.db'}")
    store = PortalStore(engine)
    count = [0]

    def simulate_database_restart(_conn, _cursor, statement, _params, _ctx, _executemany):
        if "INSERT INTO billing_course_private_asset_chunks" in statement:
            count[0] += 1
            if count[0] == 4:
                raise RuntimeError("simulated loss of database worker")

    event.listen(engine, "before_cursor_execute", simulate_database_restart)
    try:
        with pytest.raises(RuntimeError, match="simulated loss"):
            store.import_bundle(archive, course.validate_bundle(archive))
    finally:
        event.remove(engine, "before_cursor_execute", simulate_database_restart)
    assert not store.has_bundle()
    assert store.asset_bytes("unit.pdf") is None
    # Re-upload resumes matching immutable pieces without publishing partial rows.
    store.import_bundle(archive, course.validate_bundle(archive))
    assert store.has_bundle()
    assert store.asset_bytes("unit.pdf") == originals["unit.pdf"]


def test_chunked_course_detects_corrupt_part_without_serving_private_data(tmp_path, monkeypatch):
    import course_portal as course
    from sqlalchemy import update
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_ASSET_CHUNKS", "true")
    monkeypatch.setattr(course, "CHUNK_BYTES", 512)
    _, archive = _synthetic_private_course_bundle(monkeypatch)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'corrupt.db'}"))
    store.import_bundle(archive, course.validate_bundle(archive))
    with store.engine.begin() as conn:
        conn.execute(update(store.asset_chunks).where(
            store.asset_chunks.c.part_index == 0).values(data=b"corrupted-part"))
    assert store.asset_bytes("unit.pdf") is None
    assert store.asset_bytes("NIJA_Foundations_Customer_Package.zip") is None


@pytest.mark.parametrize("corrupt_bytes", [True, False])
def test_verified_course_archive_retry_repairs_only_the_bad_part(tmp_path, monkeypatch, corrupt_bytes):
    import course_portal as course
    from sqlalchemy import event, update

    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_ASSET_CHUNKS", "true")
    monkeypatch.setattr(course, "CHUNK_BYTES", 512)
    originals, archive = _synthetic_private_course_bundle(monkeypatch)
    digest = course.validate_bundle(archive)
    database_url = f"sqlite:///{tmp_path / 'retry.db'}"
    engine = create_engine(database_url)
    store = PortalStore(engine)
    store.import_bundle(archive, digest)
    corruption = {"data": b"stale bytes"} if corrupt_bytes else {"part_sha256": "0" * 64}
    with engine.begin() as conn:
        conn.execute(update(store.asset_chunks).where(
            store.asset_chunks.c.part_index == 0).values(**corruption))
    assert store.asset_bytes("unit.pdf") is None

    writes = []

    def record_chunk_writes(_conn, _cursor, statement, _params, _ctx, _executemany):
        if statement.startswith(("UPDATE billing_course_private_asset_chunks",
                                 "INSERT INTO billing_course_private_asset_chunks")):
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", record_chunk_writes)
    store.import_bundle(archive, digest)
    assert len(writes) == 1 and writes[0].startswith("UPDATE")
    store.import_bundle(archive, digest)
    assert len(writes) == 1  # exact healthy retries write no chunks
    engine.dispose()
    reopened = create_engine(database_url)
    try:
        assert PortalStore(reopened).asset_bytes("unit.pdf") == originals["unit.pdf"]
        assert PortalStore(reopened).asset_bytes("NIJA_Foundations_Customer_Package.zip") == archive
    finally:
        reopened.dispose()


def test_legacy_assets_remain_compatible_when_chunk_mode_enabled_later(tmp_path, monkeypatch):
    import course_portal as course
    monkeypatch.delenv("NIJA_COURSE_ASSET_CHUNKS", raising=False)
    _, archive = _synthetic_private_course_bundle(monkeypatch)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'legacy.db'}"))
    store.import_bundle(archive, course.validate_bundle(archive))
    assert store.has_bundle()
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_ASSET_CHUNKS", "true")
    assert store.has_bundle()
    assert store.asset_bytes("NIJA_Foundations_Customer_Package.zip") == archive


def test_protected_course_upload_storage_failure_returns_safe_json(tmp_path, monkeypatch):
    import billing_service as billing
    import course_portal as course
    from billing_service_store import BillingServiceStore
    originals, archive = _synthetic_private_course_bundle(monkeypatch)
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    token = "test-only-operator-token-" * 3
    monkeypatch.setenv("NIJA_COURSE_UPLOAD_SECRET", token)
    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'error.db'}")
    app = billing.create_app(BillingServiceStore(f"sqlite:///{tmp_path / 'error.db'}"))
    course_store = app.config["COURSE_PORTAL_STORE"]
    def fails_before_committed(_archive, _digest):
        raise RuntimeError("server-private-diagnostic")
    monkeypatch.setattr(course_store, "import_bundle", fails_before_committed)
    client = app.test_client()
    reply = client.post(
        "/course-portal/admin/import",
        headers={"Authorization": "Bearer " + token},
        data={"package": (io.BytesIO(archive), "test-private.zip")},
        content_type="multipart/form-data")
    assert reply.status_code == 503
    assert reply.get_json() == {"error": "course_storage_unavailable"}
    assert b"server-private-diagnostic" not in reply.data
    assert not course_store.has_bundle()


def test_course_admin_preview_button_keeps_sensitive_order_data_server_side(tmp_path, monkeypatch):
    """Read-only status UI must require the existing operator token and show only counts."""
    import billing_service as billing
    from billing_service_store import BillingServiceStore
    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'preview.db'}")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    app = billing.create_app(BillingServiceStore(f"sqlite:///{tmp_path / 'preview.db'}"))
    client = app.test_client()

    html = client.get("/course-portal/admin/").get_data(as_text=True)
    assert "Review Paid Test Orders (Read Only)" in html
    assert 'fetch("/course-portal/admin/preview"' in html
    assert '"Authorization":"Bearer "+input.value' in html
    assert "DRY RUN — NO ORDERS CHANGED" in html
    assert "paid_without_entitlement" in html
    assert "input.value=\"\"" in html
    denied = client.get("/course-portal/admin/preview")
    assert denied.status_code == 403
    assert denied.get_json() == {"error": "unauthorized"}


def _build_test_reconcile_app(tmp_path, monkeypatch):
    import billing_service as billing
    import course_portal as course
    from billing_service_store import BillingServiceStore
    from types import SimpleNamespace

    db = f"sqlite:///{tmp_path / 'two-tests.db'}"
    token = "sandbox-operator-token-" * 3
    monkeypatch.setenv("BILLING_DATABASE_URL", db)
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setenv("NIJA_COURSE_UPLOAD_SECRET", token)
    monkeypatch.setattr(course.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(course, "expected_course_identity",
                        lambda: ("plink_test", "price_test", "prod_test", False))
    monkeypatch.setattr(course, "expected_course_link", lambda: "plink_test")
    ids = ["cs_test_paid_one", "cs_test_paid_two", "cs_test_paid_three"]
    sessions = [{"id": x, "payment_link": "plink_test", "livemode": False,
                 "status": "complete", "payment_status": "paid"} for x in ids]
    session_list = lambda **_kw: {"data": sessions, "has_more": False}
    fake_stripe = SimpleNamespace(
        checkout=SimpleNamespace(Session=SimpleNamespace(list=session_list)))
    monkeypatch.setattr(course, "_stripe", lambda: fake_stripe)
    app = billing.create_app(BillingServiceStore(db))
    ledger = app.config["COURSE_LEDGER"]
    ledger.upsert(ids[0], "test@example.com", None, "pi_test_one", "paid", True)
    grant_calls = []
    def verified(_stripe, book, sid):
        grant_calls.append(sid)
        book.upsert(sid, "test@example.com", None, "pi_" + sid, "paid", True)
        return {"session_id": sid, "paid": True}
    monkeypatch.setattr(course, "reconcile_session", verified)
    monkeypatch.setattr(course, "on_course_payment",
                        lambda *_args: pytest.fail("customer email or queue unexpectedly invoked"))
    monkeypatch.setattr(course, "_email_access",
                        lambda *_args, **_kw: pytest.fail("outbound email unexpectedly invoked"))
    return app, token, ids, sessions, grant_calls


def test_two_missing_test_entitlements_reconcile_exactly_without_emails(tmp_path, monkeypatch):
    app, token, ids, _sessions, calls = _build_test_reconcile_app(tmp_path, monkeypatch)
    client = app.test_client()
    path = "/course-portal/admin/reconcile-test-missing"
    headers = {"Authorization": "Bearer " + token}
    assert client.post(path, json={"expected_session_ids": ids[1:]}).status_code == 403
    preview = client.get("/course-portal/admin/preview", headers=headers).get_json()
    assert preview["dry_run"] is True
    assert preview["counts"]["paid"] == 3
    assert preview["counts"]["already_reconciled"] == 1
    assert preview["counts"]["paid_without_entitlement"] == 2
    assert set(preview["missing_test_session_ids"]) == set(ids[1:])

    response = client.post(path, json={"expected_session_ids": ids[1:]}, headers=headers)
    assert response.status_code == 200
    assert response.get_json() == {
        "reconciled": 2, "email_sent": False,
        "delivery_enabled": False, "test_mode": True
    }
    assert set(calls) == set(ids[1:])
    recounted = client.get("/course-portal/admin/preview", headers=headers).get_json()
    assert recounted["counts"]["already_reconciled"] == 3
    assert recounted["counts"]["paid_without_entitlement"] == 0
    assert recounted["missing_test_session_ids"] == []
    assert client.post(path, json={"expected_session_ids": ids[1:]},
                       headers=headers).status_code == 409
    assert len(calls) == 2


def test_test_grant_reconciliation_fails_closed_on_mode_delivery_or_stale_preview(tmp_path, monkeypatch):
    import course_portal as course
    app, token, ids, sessions, calls = _build_test_reconcile_app(tmp_path, monkeypatch)
    c = app.test_client()
    p = "/course-portal/admin/reconcile-test-missing"
    h = {"Authorization": "Bearer " + token}
    for bad in [None, {}, {"expected_session_ids": ids},
                {"expected_session_ids": ids[:1]},
                {"expected_session_ids": [ids[1], ids[1]]},
                {"expected_session_ids": [ids[1], "cs_live_other"]}]:
        assert c.post(p, json=bad, headers=h).status_code == 400
    assert c.post(p, json={"expected_session_ids": [ids[0], ids[1]]},
                  headers=h).status_code == 409

    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    assert c.post(p, json={"expected_session_ids": ids[1:]}, headers=h).status_code == 503
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "false")
    assert c.post(p, json={"expected_session_ids": ids[1:]}, headers=h).status_code == 503
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setattr(course, "expected_course_identity",
                        lambda: ("plink_live", "price_live", "prod_live", True))
    assert c.post(p, json={"expected_session_ids": ids[1:]}, headers=h).status_code == 503
    assert calls == []


def test_simulated_sender_transport_only_in_private_isolated_sandbox(tmp_path, monkeypatch):
    """The diagnostic sends ONLY Resend's simulator payload; no payment or link."""
    import billing_service as billing
    import course_portal as course
    from billing_service_store import BillingServiceStore
    from types import SimpleNamespace

    token = "operator-test-token-2026-" * 3
    db = f"sqlite:///{tmp_path / 'simulated-email.db'}"
    monkeypatch.setenv("BILLING_DATABASE_URL", db)
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setenv("NIJA_COURSE_UPLOAD_SECRET", token)
    monkeypatch.setenv("RESEND_API_KEY", "not-a-real-test-key")
    monkeypatch.setenv("NIJA_COURSE_SENDER", "NIJA AI Trading <support@nijaaitrading.com>")
    monkeypatch.setattr(course.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(course, "expected_course_identity",
                        lambda: ("plink_test", "price_test", "prod_test", False))
    forbidden = lambda *_a, **_k: pytest.fail("Cannot queue actual course delivery")
    monkeypatch.setattr(course, "on_course_payment", forbidden)
    monkeypatch.setattr(course, "_email_access", forbidden)

    calls = []
    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return SimpleNamespace(status_code=200, json=lambda: {"id": "email_simulator_id"})
    monkeypatch.setattr(course.requests, "post", fake_post)
    app = billing.create_app(BillingServiceStore(db))
    client = app.test_client()
    url = "/course-portal/admin/test-simulator-email"
    auth = {"Authorization": "Bearer " + token}
    confirmation = {"confirmation": "SIMULATOR_ONLY"}
    assert client.post(url, json=confirmation).status_code == 403
    assert client.post(url, headers=auth, json={}).status_code == 400
    response = client.post(url, headers=auth, json=confirmation)
    assert response.status_code == 200
    assert response.get_json() == {
        "provider_accepted": True, "simulated": True,
        "email_sent_to_real_customer": False,
        "course_access_granted": False, "test_mode": True
    }
    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.resend.com/emails"
    assert calls[0]["json"]["to"] == ["delivered@resend.dev"]
    assert "claim?token=" not in str(calls[0]["json"])
    assert "course access link" in calls[0]["json"]["text"].lower()
    assert calls[0]["headers"]["Idempotency-Key"].startswith("nija-course-simulator-v1-")

    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    assert client.post(url, headers=auth, json=confirmation).status_code == 503
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "false")
    assert client.post(url, headers=auth, json=confirmation).status_code == 503
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setattr(course, "expected_course_identity",
                        lambda: ("plink_live", "price_live", "prod_live", True))
    assert client.post(url, headers=auth, json=confirmation).status_code == 503
    assert len(calls) == 1


def test_simulated_sender_failure_is_generic_and_does_not_issue_access(tmp_path, monkeypatch):
    import billing_service as billing
    import course_portal as course
    from billing_service_store import BillingServiceStore
    from types import SimpleNamespace
    db = f"sqlite:///{tmp_path / 'simulator-failure.db'}"
    token = "other-test-operator-token-" * 3
    monkeypatch.setenv("BILLING_DATABASE_URL", db)
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    monkeypatch.setenv("NIJA_COURSE_UPLOAD_SECRET", token)
    monkeypatch.setenv("RESEND_API_KEY", "not-a-real-key")
    monkeypatch.setattr(course.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(course, "expected_course_identity",
                        lambda: ("plink_test", "price_test", "prod_test", False))
    def rejected(*_a, **_k):
        return SimpleNamespace(status_code=401, json=lambda: {"message": "internal secret"})
    monkeypatch.setattr(course.requests, "post", rejected)
    client = billing.create_app(BillingServiceStore(db)).test_client()
    response = client.post("/course-portal/admin/test-simulator-email",
                           headers={"Authorization": "Bearer " + token},
                           json={"confirmation": "SIMULATOR_ONLY"})
    assert response.status_code == 503
    assert response.get_json() == {"error": "simulated_provider_not_accepted"}
    assert b"internal secret" not in response.data


def test_sandbox_course_email_never_leaves_resend_simulated_recipient(monkeypatch):
    """No existing paid test row or recovery request can email a real recipient."""
    import course_portal as course
    from types import SimpleNamespace

    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    monkeypatch.setenv("RESEND_API_KEY", "test-only-unusable-resend-key")
    monkeypatch.setenv("NIJA_COURSE_PUBLIC_URL",
                       "https://nija-course-sandbox.onrender.com")
    calls = []

    def fake_send(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=201, json=lambda: {"id": "simulated_accepted"})
    monkeypatch.setattr(course.requests, "post", fake_send)

    for address in ["previous.test.buyer@example.org", "admin@nijaaitrading.com",
                    "delivered@resend.dev.evil.example", "bounced@resend.dev"]:
        with pytest.raises(RuntimeError, match="sandbox_simulator_recipient_required"):
            course._email_access(address, "cs_test_paid", "fake-token", delivery=True)
    assert calls == [], "Blocked customer mail must not reach provider"

    provider_id = course._email_access("DELIVERED@RESEND.DEV", "cs_test_paid",
                                        "fake-token", delivery=True)
    assert provider_id == "simulated_accepted"
    assert len(calls) == 1
    assert calls[0][0] == "https://api.resend.com/emails"
    assert calls[0][1]["json"]["to"] == ["DELIVERED@RESEND.DEV"]
    assert calls[0][1]["headers"]["Idempotency-Key"] == (
        "nija-foundations-delivery-v1-cs_test_paid"
    )

def test_simultaneous_recovery_requests_consume_only_three_slots(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import course_portal as portal

    monkeypatch.setattr(portal.time, "time", lambda: 1800000000)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'recovery.db'}"))
    barrier = Barrier(8)

    def recover(_):
        barrier.wait(timeout=10)
        return store.allow_recovery("buyer@example.test", "127.0.0.1")

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(recover, range(8))) == 3
    assert not store.allow_recovery("buyer@example.test", "127.0.0.1")


def test_expired_course_token_cannot_be_consumed(tmp_path):
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'expired.db'}"))
    token = store.mint("cs_expired", expiry_hours=-1)
    assert store.consume(token) is None


def test_private_legacy_package_rejects_replaced_bytes_even_for_entitled_reader(tmp_path, monkeypatch):
    """The fallback must not return bytes that differ from the stored checksum."""
    import course_portal as course
    from sqlalchemy import update

    monkeypatch.delenv("NIJA_COURSE_ASSET_CHUNKS", raising=False)
    _, archive = _synthetic_private_course_bundle(monkeypatch)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'legacy_integrity.db'}"))
    store.import_bundle(archive, course.validate_bundle(archive))
    assert store.asset_bytes("unit.pdf") is not None
    assert store.verify_bundle_inventory() == {
        "bundle_sha256": hashlib.sha256(archive).hexdigest(), "package_assets_verified": 2,
    }
    with store.engine.begin() as conn:
        conn.execute(update(store.assets).where(store.assets.c.bundle_id == course.BUNDLE)
                     .values(data=b"not-a-verified-archive"))
    assert store.asset_bytes("NIJA_Foundations_Customer_Package.zip") is None
    assert store.asset_bytes("unit.pdf") is None
    with pytest.raises(ValueError, match="course_bundle_missing_or_corrupt"):
        store.verify_bundle_inventory()


def test_uninitialized_portal_store_can_inspect_without_creating_tables(tmp_path):
    """An operator inventory must not create or migrate schema."""
    from sqlalchemy import inspect

    engine = create_engine(f"sqlite:///{tmp_path / 'readonly_inventory.db'}")
    PortalStore(engine, initialize=False)
    assert not inspect(engine).get_table_names()


def test_rehashed_archive_cannot_supply_unreviewed_private_bytes(tmp_path, monkeypatch):
    """A stored archive digest alone cannot replace the independent member hashes."""
    import course_portal as course
    from sqlalchemy import update

    monkeypatch.delenv("NIJA_COURSE_ASSET_CHUNKS", raising=False)
    _, archive = _synthetic_private_course_bundle(monkeypatch)
    store = PortalStore(create_engine(f"sqlite:///{tmp_path / 'legacy_member_integrity.db'}"))
    store.import_bundle(archive, course.validate_bundle(archive))
    changed = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as original, zipfile.ZipFile(changed, "w") as replacement:
        for name in original.namelist():
            replacement.writestr(name, b"%PDF-1.6\nDifferent fixture bytes" if name == "unit.pdf"
                                  else original.read(name))
    payload = changed.getvalue()
    with store.engine.begin() as conn:
        conn.execute(update(store.assets).where(store.assets.c.bundle_id == course.BUNDLE)
                     .values(data=payload, sha256=hashlib.sha256(payload).hexdigest()))
    assert store.asset_bytes("unit.pdf") is None
    assert store.asset_bytes("NIJA_Foundations_Customer_Package.zip") is None


def test_preserved_package_rejects_duplicate_declarations(monkeypatch):
    import course_portal as course

    _, archive = _synthetic_private_course_bundle(monkeypatch)
    changed = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as original, zipfile.ZipFile(changed, "w") as replacement:
        for name in original.namelist():
            data = original.read(name)
            if name == "file_manifest.json":
                declarations = json.loads(data)
                data = json.dumps([*declarations, declarations[0]])
            replacement.writestr(name, data)
    with pytest.raises(ValueError, match="manifest_mismatch"):
        course.validate_bundle(changed.getvalue())
