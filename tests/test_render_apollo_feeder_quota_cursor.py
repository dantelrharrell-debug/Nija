from __future__ import annotations

import http.client
import io
import json
import ssl
import urllib.error
import urllib.request

import render_apollo_feeder as feeder
import render_lead_crm_sync as crm

import pytest


@pytest.fixture()
def apollo_http_transport(monkeypatch):
    """Run the actual urllib handler chain against synthetic in-memory HTTP."""
    state = {"planned": [], "requests": [], "responses": [], "connections": []}

    class Response(http.client.HTTPResponse):
        def __init__(self, row, method):
            body = row.get("body", b"{}")
            headers = {"Content-Length": str(len(body)), **row.get("headers", {})}
            wire = (f'HTTP/1.1 {row.get("status", 200)} Synthetic\r\n'
                    + "".join(f"{key}: {value}\r\n" for key, value in headers.items())
                    + "\r\n").encode("ascii") + body

            class Socket:
                def makefile(self, _mode):
                    return io.BytesIO(wire)

            super().__init__(Socket(), method=method)
            self.begin()
            self.read_sizes = []
            self.was_closed = False
            self.read_error = row.get("read_error")

        def read(self, amount=None):
            self.read_sizes.append(amount)
            if self.read_error:
                raise OSError("synthetic response read failure")
            return super().read(amount)

        def close(self):
            self.was_closed = True
            return super().close()

    class Connection(http.client.HTTPSConnection):
        def __init__(self, host, timeout, **options):
            self.host, self.timeout, self.options = host, timeout, options
            self.sock = None
            self.tunnel = None
            state["connections"].append(self)

        def set_tunnel(self, host, **options):
            self.tunnel = (host, options)

        def set_debuglevel(self, level):
            self.debuglevel = level

        def request(self, method, target, body=None, headers=None, **_options):
            self.method = method
            state["requests"].append({
                "host": self.host, "method": method, "target": target,
                "body": body, "headers": headers, "timeout": self.timeout,
                "previous_responses_closed": all(response.was_closed for response in state["responses"]),
            })

        def getresponse(self):
            assert state["planned"], "unexpected additional authenticated request"
            response = Response(state["planned"].pop(0), self.method)
            state["responses"].append(response)
            return response

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "_opener", None)
    return state


def _apollo_transport_case(endpoint, monkeypatch, tmp_path, transport):
    """Prepare one real caller without starting workers, providers or deliveries."""
    monkeypatch.setenv("APOLLO_API_KEY", "public-fixture-only")
    if endpoint == "contacts":
        return lambda: feeder._apollo_request("/contacts/search", {"page": 1}), {
            "contacts": [],
        }, 1
    if endpoint == "crm":
        rows = [{"event_key": "offline", "email": "offline@example.com", "name": "Offline"}]
        return lambda: crm._deliver_batch(rows, "public-fixture-only"), {
            "created_contacts": [{"id": "synthetic-contact", "email": "offline@example.com"}],
            "existing_contacts": [],
        }, 1
    monkeypatch.setenv("NIJA_OUTREACH_DB_PATH", str(tmp_path / "outreach.sqlite3"))
    for name in ("NIJA_APOLLO_RECIPIENT_TIMEZONE_FIELD_ID", "NIJA_APOLLO_RECIPIENT_JURISDICTION_FIELD_ID"):
        monkeypatch.delenv(name, raising=False)
    fields = [
        {"label": "NIJA Recipient Timezone", "modality": "contact", "type": "string", "id": "timezone"},
        {"label": "NIJA Recipient Jurisdiction", "modality": "contact", "type": "string", "id": "jurisdiction"},
    ]
    if endpoint == "fields_post":
        transport["planned"].append({"body": json.dumps({"fields": fields[:1]}).encode()})
        return feeder._ensure_recipient_fields, {"typed_custom_fields": fields[1:]}, 2
    assert endpoint == "fields_get"
    return feeder._ensure_recipient_fields, {"fields": fields}, 1


@pytest.mark.parametrize("endpoint", ["contacts", "crm", "fields_get", "fields_post"])
@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 305, 307, 308])
@pytest.mark.parametrize("location", [
    "https://outside.example/collect", "http://outside.example/collect", "/api/v1/other",
])
def test_authenticated_apollo_redirect_never_forwards_key_or_reads_body(
    apollo_http_transport, monkeypatch, tmp_path, endpoint, status, location,
):
    call, payload, expected_requests = _apollo_transport_case(
        endpoint, monkeypatch, tmp_path, apollo_http_transport,
    )
    apollo_http_transport["planned"].extend([
        {"status": status, "headers": {"Location": location}, "body": b"redirect-body"},
        {"body": json.dumps(payload).encode()},
    ])
    if endpoint == "contacts":
        with pytest.raises(RuntimeError, match=f"Apollo API HTTP {status}"):
            call()
    elif endpoint == "crm":
        with pytest.raises(urllib.error.HTTPError) as error:
            call()
        assert error.value.code == status
    else:
        call()  # Field migration records a redacted blocked state.
    assert len(apollo_http_transport["requests"]) == expected_requests
    assert all(request["host"] == "api.apollo.io" for request in apollo_http_transport["requests"])
    response = apollo_http_transport["responses"][-1]
    assert response.status == status
    assert response.read_sizes == []
    assert response.was_closed


@pytest.mark.parametrize("endpoint", ["contacts", "crm", "fields_get", "fields_post"])
def test_authenticated_apollo_success_preserves_headers_body_tls_and_timeout(
    apollo_http_transport, monkeypatch, tmp_path, endpoint,
):
    call, payload, expected_requests = _apollo_transport_case(
        endpoint, monkeypatch, tmp_path, apollo_http_transport,
    )
    apollo_http_transport["planned"].append({"body": json.dumps(payload).encode()})
    result = call()
    assert len(apollo_http_transport["requests"]) == expected_requests
    request = apollo_http_transport["requests"][-1]
    assert request["host"] == "api.apollo.io"
    assert request["timeout"] == (12.0 if endpoint == "crm" else 20.0)
    headers = {key.lower(): value for key, value in request["headers"].items()}
    assert headers["x-api-key"] == "public-fixture-only"
    assert headers["accept"] == "application/json"
    assert headers["content-type"] == "application/json"
    assert request["method"] == ("GET" if endpoint == "fields_get" else "POST")
    if endpoint == "contacts":
        assert json.loads(request["body"]) == {"page": 1}
        assert headers["user-agent"] == "NIJA-Apollo-Feeder/1.1"
        assert result == payload
    elif endpoint == "crm":
        body = json.loads(request["body"])
        assert body["run_dedupe"] is True
        assert body["append_label_names"] == ["NIJA Website Leads"]
        assert set(body) == {"contacts", "run_dedupe", "append_label_names"}
        assert headers["user-agent"] == "NIJA-Lead-CRM-Recovery/1.0"
        assert result == {"offline@example.com"}
    elif endpoint == "fields_get":
        assert request["body"] is None
    else:
        assert json.loads(request["body"]) == {
            "label": "NIJA Recipient Jurisdiction", "modality": "contact", "type": "string",
        }
    connection = apollo_http_transport["connections"][-1]
    context = connection.options.get("context")
    assert context is None or (context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname)
    assert connection.options.get("check_hostname") is None
    assert all(response.was_closed for response in apollo_http_transport["responses"])
    expected_limit = 500000 if endpoint == "crm" else None
    assert apollo_http_transport["responses"][-1].read_sizes == [expected_limit]


def test_authenticated_apollo_preserves_default_proxy_route(apollo_http_transport, monkeypatch):
    monkeypatch.setenv("APOLLO_API_KEY", "public-fixture-only")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://proxy.example:8080"})
    apollo_http_transport["planned"].append({"body": b'{"contacts": []}'})
    assert feeder._apollo_request("/contacts/search", {"page": 1}) == {"contacts": []}
    connection = apollo_http_transport["connections"][0]
    assert connection.host == "proxy.example:8080"
    assert connection.tunnel == ("api.apollo.io", {"headers": {}})


@pytest.mark.parametrize("endpoint", ["contacts", "crm", "fields_get", "fields_post"])
@pytest.mark.parametrize("status", [400, 403, 422, 429, 500])
def test_authenticated_apollo_http_errors_keep_redacted_categories_and_close_streams(
    apollo_http_transport, monkeypatch, tmp_path, endpoint, status,
):
    call, _, expected_requests = _apollo_transport_case(endpoint, monkeypatch, tmp_path, apollo_http_transport)
    apollo_http_transport["planned"].append({"status": status, "body": b'{"error": "invalid email"}'})
    if endpoint == "contacts":
        with pytest.raises(RuntimeError, match=f"Apollo API HTTP {status}"):
            call()
    elif endpoint == "crm":
        with pytest.raises(urllib.error.HTTPError) as error:
            call()
        expected_category = "HTTP_422_email" if status == 422 else f"HTTP_{status}"
        assert crm._apollo_error_category(error.value) == expected_category
    else:
        call()
    assert len(apollo_http_transport["requests"]) == expected_requests
    response = apollo_http_transport["responses"][-1]
    assert response.read_sizes == ([8192] if endpoint == "crm" and status == 422 else [])
    assert response.was_closed


def test_crm_closes_rejected_batch_before_validation_bisection(apollo_http_transport):
    rows = [
        {"event_key": "first", "email": "first@example.com", "name": "First"},
        {"event_key": "second", "email": "second@example.com", "name": "Second"},
    ]
    apollo_http_transport["planned"].append({"status": 422, "body": b'{"error": "invalid email"}'})
    for row in rows:
        payload = {"existing_contacts": [{"id": row["event_key"], "email": row["email"]}]}
        apollo_http_transport["planned"].append({"body": json.dumps(payload).encode()})
    accepted, rejected = crm._deliver_batch_isolating_422(rows, "public-fixture-only")
    assert accepted == {"first@example.com", "second@example.com"}
    assert rejected == {}
    assert len(apollo_http_transport["requests"]) == 3
    assert all(request["previous_responses_closed"] for request in apollo_http_transport["requests"])
    assert apollo_http_transport["responses"][0].read_sizes == []
    assert all(response.was_closed for response in apollo_http_transport["responses"])


@pytest.mark.parametrize("endpoint", ["contacts", "crm", "fields_get", "fields_post"])
@pytest.mark.parametrize("failure", ["invalid_json", "invalid_utf8", "read_error"])
def test_authenticated_apollo_response_failures_close_streams(
    apollo_http_transport, monkeypatch, tmp_path, endpoint, failure,
):
    call, _, expected_requests = _apollo_transport_case(endpoint, monkeypatch, tmp_path, apollo_http_transport)
    response = ({"read_error": True} if failure == "read_error" else
                {"body": b"not-json" if failure == "invalid_json" else b"\xff"})
    apollo_http_transport["planned"].append(response)
    if endpoint == "contacts":
        message = "Apollo API unavailable" if failure == "read_error" else "Apollo API returned invalid JSON"
        with pytest.raises(RuntimeError, match=message):
            call()
    elif endpoint == "crm":
        with pytest.raises(OSError if failure == "read_error" else ValueError):
            call()
    else:
        call()
    assert len(apollo_http_transport["requests"]) == expected_requests
    assert all(response.was_closed for response in apollo_http_transport["responses"])


def test_run_sync_rescans_contacts_at_saved_cursor(monkeypatch):
    cursor = "2026-09-05T00:00:00+00:00"
    calls: list[int] = []
    saved: dict[str, object] = {}

    newer = {
        "id": "contact-new",
        "updated_at": "2026-09-05T00:01:00+00:00",
        "label_ids": [],
    }
    at_cursor = {
        "id": "contact-old",
        "updated_at": cursor,
        "label_ids": [],
    }

    def fake_request(path, payload):
        calls.append(payload["page"])
        if payload["page"] == 1:
            return {"contacts": [newer, at_cursor] + [dict(at_cursor) for _ in range(98)]}
        return {"contacts": []}

    monkeypatch.setattr(feeder, "_load_cursor", lambda: cursor)
    monkeypatch.setattr(feeder, "_pages_per_sync", lambda: 5)
    monkeypatch.setattr(feeder, "_apollo_request", fake_request)
    monkeypatch.setattr(feeder, "_mirror_website_lead", lambda contact: "not_website_lead")
    monkeypatch.setattr(feeder, "_contact_payload", lambda contact: (None, "missing_phone"))
    monkeypatch.setattr(
        feeder,
        "_save_state",
        lambda newest, counts, error="": saved.update(
            {"cursor": newest, "counts": dict(counts), "error": error}
        ),
    )

    counts = feeder.run_sync()

    assert calls == [1, 2]
    assert counts["contacts_scanned"] == 100
    assert counts["contacts_seen"] == 100
    assert saved["cursor"] == newer["updated_at"]
    assert counts["audit_missing_ai_consent"] == 100
    assert counts["audit_missing_consent_record"] == 100
    assert counts["audit_missing_jurisdiction"] == 100
    assert counts["audit_missing_phone"] == 100


def test_run_sync_without_cursor_keeps_bootstrap_paging(monkeypatch):
    calls: list[int] = []

    def fake_request(path, payload):
        page = payload["page"]
        calls.append(page)
        if page == 1:
            return {
                "contacts": [
                    {
                        "id": f"contact-{i}",
                        "updated_at": f"2026-09-04T23:{i % 60:02d}:00+00:00",
                        "label_ids": [],
                    }
                    for i in range(100)
                ]
            }
        return {"contacts": []}

    monkeypatch.setattr(feeder, "_load_cursor", lambda: "")
    monkeypatch.setattr(feeder, "_pages_per_sync", lambda: 5)
    monkeypatch.setattr(feeder, "_apollo_request", fake_request)
    monkeypatch.setattr(feeder, "_mirror_website_lead", lambda contact: "not_website_lead")
    monkeypatch.setattr(feeder, "_contact_payload", lambda contact: (None, "missing_phone"))
    monkeypatch.setattr(feeder, "_save_state", lambda newest, counts, error="": None)

    feeder.run_sync()

    assert calls == [1, 2]


def test_empty_first_apollo_page_is_not_reported_as_successful_sync(monkeypatch):
    """NIJA's Apollo account is populated; zero scanned must be an error."""
    monkeypatch.setattr(feeder, "_load_cursor", lambda: "")
    monkeypatch.setattr(feeder, "_pages_per_sync", lambda: 5)
    monkeypatch.setattr(
        feeder,
        "_apollo_request",
        lambda path, payload: {"contacts": [], "pagination": {"total_entries": 0}},
    )
    monkeypatch.setattr(
        feeder, "_save_state",
        lambda *args, **kwargs: pytest.fail("Empty Apollo sync must not checkpoint"),
    )
    with pytest.raises(RuntimeError, match="zero records"):
        feeder.run_sync()


def test_missing_contacts_field_is_not_silently_treated_as_empty(monkeypatch):
    monkeypatch.setattr(feeder, "_load_cursor", lambda: "")
    monkeypatch.setattr(feeder, "_apollo_request", lambda path, payload: {"pagination": {"total_entries": 314}})
    monkeypatch.setattr(
        feeder, "_save_state",
        lambda *args, **kwargs: pytest.fail("Invalid response must not checkpoint"),
    )
    with pytest.raises(RuntimeError, match="invalid contacts field"):
        feeder.run_sync()


def test_empty_later_page_is_valid():
    assert feeder._validated_contact_page({"contacts": []}, page=2) == []


def test_independent_readiness_audit_counts_overlapping_gaps(monkeypatch):
    contact = {"id": "offline-test", "typed_custom_fields": {}, "phone_numbers": []}
    gaps = set(feeder._independent_readiness_gaps(contact))
    assert gaps == {
        "audit_missing_phone",
        "audit_missing_timezone",
        "audit_missing_ai_consent",
        "audit_missing_consent_record",
        "audit_missing_legal_basis",
        "audit_dnc_unverified",
        "audit_missing_jurisdiction",
    }
    # A diagnostic read cannot change the contact or invent calling evidence.
    assert contact["typed_custom_fields"] == {}


def test_independent_readiness_audit_preserves_valid_evidence(monkeypatch):
    fields = {
        "NIJA_APOLLO_CONSENT_FIELD_ID": "consent",
        "NIJA_APOLLO_CONSENT_RECORD_FIELD_ID": "consent_record",
        "NIJA_APOLLO_LEGAL_BASIS_FIELD_ID": "legal_basis",
        "NIJA_APOLLO_RECIPIENT_JURISDICTION_FIELD_ID": "state",
        "NIJA_APOLLO_RECIPIENT_TIMEZONE_FIELD_ID": "recipient_timezone",
    }
    for name, value in fields.items():
        monkeypatch.setenv(name, value)
    contact = {
        "id": "offline-test",
        "time_zone": "America/Los_Angeles",
        "phone_numbers": [
            {"sanitized_number": "+12065550123", "dnc_status_cd": "not_found",
             "dnc_checked_at": "2026-10-15T00:00:00+00:00"}
        ],
        "typed_custom_fields": {
            "consent": True, "consent_record": "offline-record",
            "legal_basis": "offline-test-basis", "state": "US-WA",
            "recipient_timezone": "America/Los_Angeles"
        },
    }
    assert feeder._independent_readiness_gaps(contact) == ()


def test_dnc_found_is_suppressed_before_timezone_gate(monkeypatch):
    """Provider DNC hits cannot be discarded by unrelated missing fields."""
    seen = []
    monkeypatch.setattr(feeder, "set_suppression", lambda **kwargs: seen.append(kwargs))
    contact = {
        "id": "test-dnc-contact",
        "typed_custom_fields": {},
        "phone_numbers": [{
            "sanitized_number": "+12065550123",
            "dnc_status_cd": "found",
        }],
    }
    payload, reason = feeder._contact_payload(contact)
    assert payload is None
    assert reason == "missing_timezone"
    assert seen == [{
        "contact_number": "+12065550123",
        "reason": "apollo_dnc_found",
        "source": "apollo",
        "active": True,
    }]


def test_pending_dnc_is_not_misreported_as_found(monkeypatch):
    seen = []
    monkeypatch.setattr(feeder, "set_suppression", lambda **kwargs: seen.append(kwargs))
    contact = {
        "id": "test-pending-contact",
        "typed_custom_fields": {},
        "phone_numbers": [{
            "sanitized_number": "+12065550123",
            "dnc_status_cd": "pending",
        }],
    }
    payload, reason = feeder._contact_payload(contact)
    assert payload is None
    assert reason == "missing_timezone"
    assert seen == []
