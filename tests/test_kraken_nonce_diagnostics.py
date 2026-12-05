"""Regression tests for Kraken nonce diagnostics and public clock fallback."""
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

import pytest

from bot.global_kraken_nonce import _fetch_kraken_server_time_ms
from bot.kraken_nonce_diagnostics import nonce_error_diagnostic
from bot.nonce_fsm import _fetch_kraken_server_time_ms as _fetch_fsm_server_time_ms


class Manager:
    def __init__(self, expected_key="user-key", nonce=123456):
        self.expected_key = expected_key
        self.nonce = nonce
        self.reads = []

    def get_last_nonce(self, key_id):
        self.reads.append(key_id)
        assert key_id == self.expected_key
        return self.nonce


def test_user_nonce_uses_only_its_own_key():
    manager = Manager()
    broker = SimpleNamespace(nonce_manager=manager, api_key_id="user-key")
    result = nonce_error_diagnostic(broker)
    assert "last_issued_nonce=123456 nonce_scope=account" in result
    assert manager.reads == ["user-key"]


def test_missing_scope_does_not_claim_platform_nonce():
    manager = Manager()
    broker = SimpleNamespace(nonce_manager=manager, api_key_id=None)
    assert "last_issued_nonce=unavailable nonce_scope=unverified" in nonce_error_diagnostic(broker)
    assert manager.reads == []


def test_unavailable_backend_fails_closed_in_diagnostics():
    manager = Manager(nonce=0)
    broker = SimpleNamespace(nonce_manager=manager, api_key_id="user-key")
    result = nonce_error_diagnostic(broker, parenthesized=True)
    assert result == " (last_issued_nonce=unavailable nonce_scope=unverified)"


def test_diagnostic_never_issues_or_resets_nonce():
    class ReadOnlyManager:
        def get_last_nonce(self, key_id):
            raise RuntimeError("Redis unavailable")

        def get_nonce(self, key_id):
            raise AssertionError("must never issue nonce")

        def reset_key(self, key_id):
            raise AssertionError("must never reset nonce")

    broker = SimpleNamespace(nonce_manager=ReadOnlyManager(), api_key_id="user-key")
    assert "nonce_scope=unverified" in nonce_error_diagnostic(broker)


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (200, b'{"error":[],"result":{"unixtime":1796000000}}', 1796000000000),
        (200, b'{"error":["fixture"],"result":{"unixtime":1796000000}}', None),
        (200, b'invalid json', None),
        (302, b'', None),
    ],
)
@pytest.mark.parametrize("fetch", [_fetch_kraken_server_time_ms, _fetch_fsm_server_time_ms])
def test_public_clock_only_uses_the_fixed_kraken_endpoint(monkeypatch, status, payload, expected, fetch):
    visited = []

    def fake_https_open(self, request):
        visited.append((request.full_url, request.timeout))
        headers = Message()
        if status == 302:
            headers["Location"] = "https://example.invalid/time"
        response = addinfourl(BytesIO(payload), headers, request.full_url, status)
        response.msg = ""
        return response

    monkeypatch.setattr(HTTPSHandler, "https_open", fake_https_open)

    assert fetch() == expected
    assert visited == [("https://api.kraken.com/0/public/Time", 5)]
