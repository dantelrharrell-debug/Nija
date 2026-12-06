"""Offline checks: never call Apollo, Render, Gmail or a brokerage."""
from __future__ import annotations

from scripts import nija_apollo_readonly_probe as probe


def test_probe_reports_expected_workspace_and_contact_count(monkeypatch):
    monkeypatch.setenv("APOLLO_API_KEY", "local-private-token")
    responses = {
        "/auth/health": {"healthy": True, "is_logged_in": True},
        "/users/api_profile": {"team_id": "6a92e744cf82cd0010f5753c"},
        "/contacts/search": {"contacts": [{"id": "never-print-me"}], "pagination": {"total_entries": 314}},
    }
    monkeypatch.setattr(probe, "_safe_request", lambda path, **kw: responses[path])
    result = probe.check()
    assert result["status"] == "ok"
    assert result["saved_contacts_reported"] == 314
    assert result["profile"] == "expected_workspace"
    assert "local-private-token" not in str(result)
    assert "never-print-me" not in str(result)


def test_probe_identifies_other_workspace_without_disclosing_ids(monkeypatch):
    monkeypatch.setenv("APOLLO_API_KEY", "another-private-token")
    responses = {
        "/auth/health": {"healthy": True, "is_logged_in": True},
        "/users/api_profile": {"team_id": "other-workspace-id"},
        "/contacts/search": {"contacts": [], "pagination": {"total_entries": 0}},
    }
    monkeypatch.setattr(probe, "_safe_request", lambda path, **kw: responses[path])
    result = probe.check()
    assert result["status"] == "requires_review"
    assert result["profile"] == "other_workspace"
    assert result["contacts_search"] == "zero_contacts"
    assert "other-workspace-id" not in str(result)
    assert "another-private-token" not in str(result)


def test_probe_missing_key_makes_no_request(monkeypatch):
    monkeypatch.delenv("APOLLO_API_KEY", raising=False)
    monkeypatch.setattr(
        probe, "_safe_request",
        lambda *args, **kw: (_ for _ in ()).throw(AssertionError("must not access network")),
    )
    assert probe.check() == {"key_present": False, "status": "blocked_missing_key"}


def test_probe_scope_rejected_is_non_sensitive(monkeypatch):
    monkeypatch.setenv("APOLLO_API_KEY", "sensitive-token")
    responses = {
        "/auth/health": {"healthy": True, "is_logged_in": True},
        "/users/api_profile": {"_error": "http_403"},
        "/contacts/search": {"_error": "http_403"},
    }
    monkeypatch.setattr(probe, "_safe_request", lambda path, **kw: responses[path])
    result = probe.check()
    assert result["profile"] == "http_403"
    assert result["contacts_search"] == "http_403"
    assert result["status"] == "requires_review"
    assert "sensitive-token" not in str(result)


def test_probe_transport_uses_fixed_tls_target_and_bounded_reads(monkeypatch):
    import ssl
    from unittest.mock import Mock

    monkeypatch.setenv("APOLLO_API_KEY", "local-fixture")
    transport = Mock()
    factory = Mock(return_value=transport)
    monkeypatch.setattr(probe, "HTTPSConnection", factory)
    response = transport.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"healthy":true}'
    assert probe._safe_request("/auth/health") == {"healthy": True}
    assert factory.call_args.args == ("api.apollo.io",)
    assert factory.call_args.kwargs["port"] == 443
    context = factory.call_args.kwargs["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert transport.request.call_args.args == ("GET", "/api/v1/auth/health")
    response.read.assert_called_once_with(100_001)
    transport.close.assert_called_once_with()


def test_probe_transport_denies_redirect_and_oversized_body(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setenv("APOLLO_API_KEY", "local-fixture")
    transport = Mock()
    factory = Mock(return_value=transport)
    monkeypatch.setattr(probe, "HTTPSConnection", factory)
    response = transport.getresponse.return_value
    response.status = 302
    assert probe._safe_request("/contacts/search", data={"page": 1}) == {
        "_error": "redirect_refused"
    }
    factory.assert_called_once()
    transport.request.assert_called_once()
    transport.close.assert_called_once_with()
    response.read.assert_not_called()
    response.status = 200
    response.read.return_value = b" " * 100_001
    assert probe._safe_request("/auth/health") == {"_error": "body_too_large"}


def test_probe_transport_rejects_unapproved_method_and_path_before_connecting(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setenv("APOLLO_API_KEY", "local-fixture")
    factory = Mock(side_effect=AssertionError("must not access network"))
    monkeypatch.setattr(probe, "HTTPSConnection", factory)
    assert probe._safe_request("/contacts/search") == {"_error": "endpoint_not_allowed"}
    assert probe._safe_request("/auth/health", data={}) == {"_error": "endpoint_not_allowed"}
    assert probe._safe_request("/not-allowed") == {"_error": "endpoint_not_allowed"}
    factory.assert_not_called()
