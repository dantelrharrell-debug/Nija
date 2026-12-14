"""Rev 144: security regression for the non-TEST (fragment + POST) claim flow.

Replaces the incompatible baseline assertion that POST /claim is disabled outside TEST. Outside the TEST
role the secret must still never reach a URL the server sees, and every protection must stay in force.
"""
import logging
import re

import pytest

import billing_service as billing
import course_portal as portal
from billing_service_store import BillingServiceStore

URL = "/course-portal/claim"
BASE = "https://localhost"


@pytest.fixture
def env(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("NIJA_COURSE_SANDBOX_MODE", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'c.db'}")
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "test-session-secret-" * 4)
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    monkeypatch.setattr(portal.PortalStore, "has_bundle", lambda self: True)
    paid = {"cs_a": {"customer_email": "buyer@example.com"}}
    monkeypatch.setattr(portal, "_valid_paid", lambda sid: paid.get(sid))
    app = billing.create_app(BillingServiceStore(f"sqlite:///{tmp_path / 'c.db'}"))
    caplog.set_level(logging.DEBUG)
    return app, app.test_client(), app.config["COURSE_PORTAL_STORE"], paid, caplog


def test_outside_test_role_email_link_carries_secret_only_in_fragment(monkeypatch):
    monkeypatch.delenv("NIJA_COURSE_SANDBOX_MODE", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.setenv("RESEND_API_KEY", "unused")
    sent = []
    monkeypatch.setattr(portal.requests, "post", lambda url, **kw: (sent.append(kw), type(
        "R", (), {"status_code": 201, "json": lambda s: {"id": "x"}})())[1])
    tok = "T" * 43
    portal._email_access("buyer@example.com", "cs_a", tok)
    body = sent[0]["json"]["html"]
    assert "/course-portal/claim#t=" + tok in body
    assert "?token=" not in body and "<code>" not in body


def test_get_and_head_are_inert_and_never_echo_a_secret(env):
    _, client, store, _, _ = env
    token = store.mint("cs_a")
    head = client.head(URL, base_url=BASE)
    assert head.status_code == 204 and not head.data and "Set-Cookie" not in head.headers
    page = client.get(URL, base_url=BASE)
    assert page.status_code == 200 and token not in page.get_data(as_text=True)
    assert page.headers["Cache-Control"].startswith("no-store") or "no-store" in page.headers["Cache-Control"]
    assert page.headers["Referrer-Policy"] == "no-referrer"
    assert "Set-Cookie" not in page.headers
    assert store.inspect_unconsumed(token) == "cs_a"            # nothing consumed by looking


def test_script_clears_fragment_before_post(env):
    _, client, _, _, _ = env
    html = client.get(URL, base_url=BASE).get_data(as_text=True)
    assert re.search(r'history\.replaceState\(null,"",location\.pathname\);document\.getElementById\("c"\)\.submit', html)
    assert 'method="post"' in html and "#t=" in html           # regex reads the fragment only in the browser


def test_legacy_query_token_is_retired_without_access(env):
    _, client, store, _, caplog = env
    token = store.mint("cs_a")
    r = client.get(URL + "?token=" + token, base_url=BASE)
    assert r.status_code == 403 and "Set-Cookie" not in r.headers
    assert token not in r.get_data(as_text=True)
    assert store.inspect_unconsumed(token) is None               # exposed token is burned, never honoured
    assert client.post(URL, data={"token": token}, base_url=BASE).status_code == 403
    assert token not in caplog.text


def test_post_validation_matrix_never_consumes_or_grants(env):
    _, client, store, _, _ = env
    token = store.mint("cs_a")
    for data in ({}, {"token": ""}, {"token": "x" * 129}, {"other": token}):
        r = client.post(URL, data=data, base_url=BASE)
        assert r.status_code == 403 and "Set-Cookie" not in r.headers
    assert client.post(URL + "?token=" + token, data={"token": "bad"}, base_url=BASE).status_code == 403
    assert client.get(URL + "?token=" + token, base_url=BASE).status_code == 403
    assert store.inspect_unconsumed(token) is None            # the query copy burned it, but POST never accepted it
    t2 = store.mint("cs_a")
    assert client.post(URL, data={"token": t2[:-1] + ("A" if t2[-1] != "A" else "B")}, base_url=BASE).status_code == 403
    assert store.inspect_unconsumed(t2) == "cs_a"


def test_unpaid_or_disabled_never_burns_the_token(env, monkeypatch):
    _, client, store, paid, _ = env
    token = store.mint("cs_unpaid")
    assert client.post(URL, data={"token": token}, base_url=BASE).status_code == 403
    assert store.inspect_unconsumed(token) == "cs_unpaid"
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "false")
    paid["cs_unpaid"] = {"customer_email": "b@example.com"}
    assert client.post(URL, data={"token": token}, base_url=BASE).status_code == 403
    assert store.inspect_unconsumed(token) == "cs_unpaid"


def test_successful_claim_is_one_time_with_secure_session_cookie(env):
    _, client, store, _, caplog = env
    token = store.mint("cs_a")
    ok = client.post(URL, data={"token": token}, base_url=BASE)
    assert ok.status_code == 303 and ok.headers["Location"] == "/course-portal/library"
    cookie = ok.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Lax" in cookie
    assert "Path=/course-portal" in cookie and token not in cookie
    assert ok.headers["Cache-Control"] == "no-store"
    assert client.post(URL, data={"token": token}, base_url=BASE).status_code == 403   # replay
    assert token not in caplog.text


def test_concurrent_claims_have_exactly_one_winner(env):
    from concurrent.futures import ThreadPoolExecutor
    app, _, store, _, _ = env
    token = store.mint("cs_a")
    def go(_):
        return app.test_client().post(URL, data={"token": token}, base_url=BASE).status_code
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(go, range(8)))
    assert codes.count(303) == 1 and codes.count(403) == 7


def test_test_role_posts_are_not_enabled_by_this_path(env, monkeypatch):
    """TEST role still demands Origin + CSRF cookie (checked in the TEST suites); here we only pin the role split."""
    _, client, store, _, _ = env
    monkeypatch.setenv("NIJA_COURSE_SANDBOX_MODE", "true")
    token = store.mint("cs_a")
    r = client.post(URL, data={"token": token}, base_url=BASE)
    assert r.status_code in (403, 404) and store.inspect_unconsumed(token) == "cs_a"
