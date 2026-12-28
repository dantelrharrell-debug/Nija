"""Keep invoice callbacks inside the provider's HTTPS API boundary."""
from decimal import Decimal
from unittest.mock import Mock

import pytest
from flask import Flask

from bitcoin_billing import BitPayClient, BitcoinBillingError, register_bitcoin_routes


@pytest.mark.parametrize("origin", [
    "http://bitpay.com", "https://bitpay.com.attacker.test",
    "https://bitpay.com@attacker.test", "https://bitpay.com:444",
    "https://bitpay.com/api", "https://bitpay.com?next=other",
    "https://bitpay.com#other", "https://127.0.0.1",
])
def test_unapproved_origin_is_rejected_before_transport(origin: str) -> None:
    """Reject alternate origins before any HTTP call."""
    session = Mock()
    with pytest.raises(BitcoinBillingError, match="^bitpay_api_origin_invalid$"):
        BitPayClient("synthetic", base_url=origin, session=session)
    session.assert_not_called()
    session.get.assert_not_called()
    session.post.assert_not_called()


@pytest.mark.parametrize("invoice_id", [
    "", "../invoices", "a/b", "a\\b", "a?token=x", "a#other",
    "%2e%2e", "a\n", "a\r", "a b", "é", "a" * 129, None, 7,
])
def test_invoice_id_cannot_change_the_request_target(invoice_id: object) -> None:
    """Reject path, query and control syntax supplied as an invoice ID."""
    session = Mock()
    client = BitPayClient("synthetic", session=session)
    with pytest.raises(BitcoinBillingError, match="^bitpay_invoice_id_invalid$"):
        client.retrieve_invoice(invoice_id)
    session.get.assert_not_called()


@pytest.mark.parametrize("origin", ["https://bitpay.com", "https://test.bitpay.com"])
def test_valid_invoice_stays_on_provider_without_redirects(origin: str) -> None:
    """Preserve valid provider retrieval while disabling redirects."""
    session = Mock()
    session.get.return_value.status_code = 200
    session.get.return_value.json.return_value = {"data": {"id": "invoice_1-Ab"}}
    client = BitPayClient("synthetic", base_url=origin, session=session)
    assert client.retrieve_invoice("invoice_1-Ab") == {"id": "invoice_1-Ab"}
    args, kwargs = session.get.call_args
    assert args == (origin + "/invoices/invoice_1-Ab",)
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == 10.0
    session.get.return_value.raise_for_status.assert_called_once()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("operation", ["create", "retrieve"])
def test_redirect_cannot_forward_provider_credentials(status: int, operation: str) -> None:
    """Reject redirect responses from both credential-bearing operations."""
    session = Mock()
    response = session.get.return_value = session.post.return_value = Mock(status_code=status)
    client = BitPayClient("synthetic", session=session)
    with pytest.raises(BitcoinBillingError, match="^bitpay_redirect_rejected$"):
        if operation == "retrieve":
            client.retrieve_invoice("invoice_1")
        else:
            client.create_invoice(amount_usd=Decimal("99"), order_id="order_1",
                                  item_desc="Fixture", notification_url="https://example.test/ipn",
                                  redirect_url="https://example.test/return",
                                  buyer_email="fixture@example.test")
    transport = session.get if operation == "retrieve" else session.post
    assert transport.call_args.kwargs["allow_redirects"] is False
    response.json.assert_not_called()


def test_identity_exception_details_are_not_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return a fixed identity error instead of private exception contents."""
    monkeypatch.setenv("NIJA_BITCOIN_PAYMENTS_ENABLED", "true")
    app = Flask(__name__)
    register_bitcoin_routes(app, store_getter=Mock(),
                           identity_loader=Mock(side_effect=ValueError("private fixture detail")),
                           identity_error_types=(ValueError,), site_url=lambda: "https://example.test")
    response = app.test_client().post("/api/billing/bitcoin/checkout")
    assert response.status_code == 401
    assert response.get_json() == {"error": "invalid_billing_identity"}


def test_callback_uses_durable_invoice_identity_and_redacts_errors(caplog: pytest.LogCaptureFixture) -> None:
    """Reconcile durable identity and keep provider exceptions out of logs."""
    app = Flask(__name__)
    store = Mock()
    store.get_bitcoin_order_by_invoice.return_value = {"bitpay_invoice_id": "durable_1"}
    provider = Mock()
    provider.retrieve_invoice.side_effect = RuntimeError("private fixture detail")
    register_bitcoin_routes(app, store_getter=lambda: store, identity_loader=Mock(),
                           identity_error_types=(ValueError,), site_url=lambda: "https://example.test",
                           client_factory=lambda: provider)
    response = app.test_client().post("/api/billing/bitcoin/webhook", json={"id": "callback\nforged"})
    assert response.status_code == 503
    provider.retrieve_invoice.assert_called_once_with("durable_1")
    assert "private fixture detail" not in caplog.text
    assert "callback" not in caplog.text
    assert "forged" not in caplog.text
    store.update_bitcoin_order_state.assert_not_called()
