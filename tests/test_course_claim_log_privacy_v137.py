"""Rev 137: the claim secret must never appear in any URL, application log record or response header."""
import logging
import re

import billing_service as billing
import course_portal as portal
from billing_service_store import BillingServiceStore


def test_full_claim_flow_never_puts_the_secret_in_a_url_or_a_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("BILLING_DATABASE_URL", f"sqlite:///{tmp_path / 'c.db'}")
    monkeypatch.setenv("NIJA_COURSE_SESSION_SECRET", "test-session-secret-" * 4)
    monkeypatch.setenv("NIJA_COURSE_DELIVERY_ENABLED", "true")
    monkeypatch.setattr(portal.PortalStore, "has_bundle", lambda self: True)
    monkeypatch.setattr(portal, "_valid_paid", lambda _sid: {"customer_email": "buyer@example.com"})
    app = billing.create_app(BillingServiceStore(f"sqlite:///{tmp_path / 'c.db'}"))
    client = app.test_client()
    tokens = app.config["COURSE_PORTAL_STORE"]
    token = tokens.mint("cs_claim_log_privacy")

    seen_urls = []
    orig = app.wsgi_app

    def spy(environ, start_response):
        seen_urls.append((environ.get("RAW_URI") or "") + "?" + environ.get("QUERY_STRING", "")
                          + " " + environ.get("PATH_INFO", ""))
        return orig(environ, start_response)

    app.wsgi_app = spy
    caplog.set_level(logging.DEBUG)
    # The link that is emailed carries the secret ONLY after '#', which browsers never transmit.
    emailed = "https://nija-billing-api.onrender.com/course-portal/claim#t=" + token
    path_sent_to_server = emailed.split("#", 1)[0]
    assert token not in path_sent_to_server

    page = client.get(path_sent_to_server.replace("https://nija-billing-api.onrender.com", ""),
                      base_url="https://localhost")
    assert page.status_code == 200
    done = client.post("/course-portal/claim", data={"token": token}, base_url="https://localhost")
    assert done.status_code == 303 and done.headers["Location"] == "/course-portal/library"

    assert not any(token in u for u in seen_urls)
    assert token not in caplog.text
    for k, v in done.headers.items():
        assert token not in v
    assert not re.search(r"token=", " ".join(seen_urls))
