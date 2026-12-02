"""Verify provider routing without contacting JustCall."""
import http.client
from unittest.mock import patch

import pytest

import render_outreach_extension as extension
import render_outreach_routes as routes


@pytest.fixture
def provider():
    with patch.object(routes, "_credentials", return_value=("fixture", "generated")), \
         patch.object(http.client, "HTTPSConnection") as transport:
        connection = transport.return_value
        response = connection.getresponse.return_value
        yield transport, connection, response
        connection.close.assert_called_once()


def test_provider_keeps_authorization_on_the_fixed_https_host(provider):
    transport, connection, response = provider
    response.status = 200
    response.read.return_value = b'{"data":[]}'
    assert routes._provider_request("GET", "/calls?page=1") == {"data": []}
    transport.assert_called_once_with("api.justcall.io", timeout=routes._timeout_seconds())
    args, kwargs = connection.request.call_args
    assert args == ("GET", "/v2.1/calls?page=1")
    assert kwargs["headers"]["Authorization"] == "fixture:generated"
    response.read.assert_called_once_with(routes._MAX_PROVIDER_BYTES + 1)


@pytest.mark.parametrize("status", [302, 307, 403])
def test_provider_rejects_non_success_without_reading_the_body(provider, status):
    transport, connection, response = provider
    response.status = status
    with pytest.raises(routes.OutreachProviderError) as failure:
        extension._justcall_webhook_request("GET", "/webhooks")
    assert failure.value.status_code == status
    transport.assert_called_once()
    connection.request.assert_called_once()
    response.read.assert_not_called()


def test_webhook_preserves_list_responses(provider):
    _, _, response = provider
    response.status = 200
    response.read.return_value = b'[{"type":"example"}]'
    assert extension._justcall_webhook_request("GET", "/webhooks") == [{"type": "example"}]


def test_provider_rejects_oversized_success_response(provider, monkeypatch):
    _, _, response = provider
    monkeypatch.setattr(routes, "_MAX_PROVIDER_BYTES", 16)
    response.status = 200
    response.read.return_value = b" " * 17
    with pytest.raises(routes.OutreachProviderError, match="size limit"):
        routes._provider_request("GET", "/voice-agents/list")
    response.read.assert_called_once_with(17)
