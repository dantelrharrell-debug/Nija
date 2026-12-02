"""Standalone NIJA HTTPS billing API.

This process intentionally imports no trading runtime modules.  Stripe is the
authority for web subscription state; billing state is persisted in a durable
SQL store and exposed to the NIJA success page only as a minimal verification
record.
"""
from __future__ import annotations

import click
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

import jwt
from flask import Flask, current_app, jsonify, request
from flask_cors import CORS

from billing_service_store import BillingIdentityMismatch, BillingServiceStore
from course_fulfillment import expected_course_identity, handle_course_event, register_course_routes
from course_portal import on_course_payment, register_course_portal
from founding_onboarding_api import register_onboarding_routes
from member_broker_availability import member_broker_setup_available
from verified_payment_receipts import ReceiptOutbox, process_batch_from_env, verified_invoice_from_stripe
from pricing_policy import (
    BETA_TRIAL_DAYS,
    FOUNDING_BETA_OFFER,
    LEGACY_STANDARD_BETA_OFFER,
    STANDARD_BETA_OFFER,
)

logger = logging.getLogger("nija.billing.service")

_BILLING_CONTRACT = "nija_web_subscription_v1"
_ENTITLED_SUBSCRIPTION_STATES = {"active", "trialing"}
_REVOKED_SUBSCRIPTION_STATES = {
    "canceled",
    "incomplete",
    "incomplete_expired",
    "past_due",
    "paused",
    "unpaid",
}
_CHECKOUT_PAID_STATES = {"paid", "no_payment_required"}

_STRIPE_WEBHOOK_EVENTS = frozenset({
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.paid",
    "invoice.payment_succeeded",
    "invoice.payment_failed",
    "charge.refunded",
    "charge.dispute.created",
})


_COURSE_SANDBOX_WEBHOOK_EVENTS = frozenset({
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
    "charge.refunded",
    "charge.dispute.created",
})


@dataclass(frozen=True)
class BillingIdentity:
    """Server-signed NIJA identity accepted for Checkout creation."""

    user_id: str
    email: str
    offer_code: str


@dataclass(frozen=True)
class OfferConfig:
    """Expected Stripe resources for an immutable NIJA commercial offer."""

    offer_code: str
    price_id: str
    product_id: str
    trial_days: int


class BillingContractViolation(ValueError):
    """Raised when Stripe state does not match the NIJA billing contract."""


def _obj_value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _id_value(obj: Any) -> Optional[str]:
    if obj in (None, ""):
        return None
    if isinstance(obj, str):
        return obj
    value = _obj_value(obj, "id")
    return str(value) if value else None


def _string_or_none(value: Any) -> Optional[str]:
    return str(value) if value not in (None, "") else None


def _int_or_none(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalized_email(value: Any) -> str:
    return str(value or "").strip().lower()


def _stripe_module():
    secret = os.getenv("STRIPE_SECRET_KEY", "").strip()
    if not secret:
        raise RuntimeError("STRIPE_SECRET_KEY is not configured")
    service_id = os.getenv("RENDER_SERVICE_ID", "").strip()
    course_sandbox = os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true"
    staging_service = service_id == "srv-dasmtjfpn0mc73948r10"
    course_sandbox_service = service_id == "srv-dbc4oe5g1s2s73925fb0"
    if (staging_service or course_sandbox_service or course_sandbox) and not secret.startswith(
            ("rk_test_", "sk_test_")):
        # Never send live, publishable, or unknown keys to Stripe from an
        # isolated billing or course test environment. Fail before import.
        reason = ("course_sandbox_requires_stripe_test_key" if course_sandbox_service or course_sandbox
                  else "billing_staging_requires_stripe_test_key")
        raise RuntimeError(reason)
    import stripe

    stripe.api_key = secret
    return stripe


def _offer_config(offer_code: str) -> OfferConfig:
    env_map = {
        FOUNDING_BETA_OFFER: (
            "STRIPE_PRICE_FOUNDING_BETA",
            "STRIPE_PRODUCT_FOUNDING_BETA",
            BETA_TRIAL_DAYS,
        ),
        LEGACY_STANDARD_BETA_OFFER: (
            "STRIPE_PRICE_STANDARD_BETA_LEGACY_75",
            "STRIPE_PRODUCT_STANDARD_BETA",
            0,
        ),
        STANDARD_BETA_OFFER: (
            "STRIPE_PRICE_STANDARD_BETA_V2_99",
            "STRIPE_PRODUCT_STANDARD_BETA",
            0,
        ),
    }
    mapping = env_map.get(offer_code)
    if mapping is None:
        raise BillingContractViolation("offer_not_supported_for_web_subscription")
    price_env, product_env, trial_days = mapping
    price_id = os.getenv(price_env, "").strip()
    product_id = os.getenv(product_env, "").strip()
    if not price_id or not product_id:
        raise RuntimeError(f"Stripe Price/Product mapping is incomplete for {offer_code}")
    return OfferConfig(
        offer_code=offer_code,
        price_id=price_id,
        product_id=product_id,
        trial_days=trial_days,
    )


def _store() -> BillingServiceStore:
    return current_app.config["BILLING_STORE"]


def _site_url() -> str:
    return os.getenv("NIJA_PUBLIC_SITE_URL", "https://nijaaitrading.com").rstrip("/")


def _identity_from_request() -> BillingIdentity:
    """Verify the server-issued billing identity assertion.

    The assertion must be minted by NIJA server-side code.  Browser-controlled
    user IDs, emails, prices, and offer codes are never accepted as authority.
    """
    secret = os.getenv("NIJA_BILLING_IDENTITY_SECRET", "").strip()
    if not secret:
        raise RuntimeError("NIJA_BILLING_IDENTITY_SECRET is not configured")

    auth_header = request.headers.get("Authorization", "")
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise BillingContractViolation("billing_identity_required")

    try:
        payload = jwt.decode(
            parts[1],
            secret,
            algorithms=["HS256"],
            audience="nija-billing",
            issuer="nija-identity",
            options={"require": ["exp", "iat", "sub", "email", "offer_code"]},
        )
    except jwt.PyJWTError as exc:
        raise BillingContractViolation("billing_identity_invalid") from exc

    user_id = str(payload.get("sub") or "").strip()
    email = _normalized_email(payload.get("email"))
    offer_code = str(payload.get("offer_code") or "").strip()
    if not user_id or not email or not offer_code:
        raise BillingContractViolation("billing_identity_incomplete")
    return BillingIdentity(user_id=user_id, email=email, offer_code=offer_code)


def _line_items_data(container: Any) -> list[Any]:
    items = _obj_value(container, "items")
    if items is not None:
        data = _obj_value(items, "data", [])
        return list(data or [])
    line_items = _obj_value(container, "line_items")
    data = _obj_value(line_items, "data", [])
    return list(data or [])


def _validate_single_expected_item(
    container: Any,
    *,
    expected_price_id: str,
    expected_product_id: str,
) -> None:
    items = _line_items_data(container)
    if len(items) != 1:
        raise BillingContractViolation("stripe_line_item_count_mismatch")
    item = items[0]
    quantity = _int_or_none(_obj_value(item, "quantity"))
    price = _obj_value(item, "price", {})
    price_id = _id_value(price)
    product_id = _id_value(_obj_value(price, "product"))
    if quantity != 1:
        raise BillingContractViolation("stripe_quantity_mismatch")
    if price_id != expected_price_id:
        raise BillingContractViolation("stripe_price_mismatch")
    if product_id != expected_product_id:
        raise BillingContractViolation("stripe_product_mismatch")


def _retrieve_customer_email(stripe: Any, customer_id: str) -> str:
    customer = stripe.Customer.retrieve(customer_id)
    if bool(_obj_value(customer, "deleted", False)):
        raise BillingContractViolation("stripe_customer_deleted")
    email = _normalized_email(_obj_value(customer, "email"))
    if not email:
        raise BillingContractViolation("stripe_customer_email_missing")
    return email


def _validate_customer_identity(
    stripe: Any,
    *,
    customer_id: str,
    expected_email: str,
) -> None:
    actual_email = _retrieve_customer_email(stripe, customer_id)
    if actual_email != _normalized_email(expected_email):
        raise BillingContractViolation("stripe_customer_identity_mismatch")


def _validate_checkout_session(
    stripe: Any,
    session: Any,
    record: dict[str, Any],
) -> tuple[str, str, str]:
    session_id = _string_or_none(_obj_value(session, "id"))
    if session_id != record["checkout_session_id"]:
        raise BillingContractViolation("checkout_session_id_mismatch")
    if str(_obj_value(session, "mode", "")) != "subscription":
        raise BillingContractViolation("checkout_mode_mismatch")
    if str(_obj_value(session, "client_reference_id", "")) != record["nija_user_id"]:
        raise BillingContractViolation("checkout_client_reference_mismatch")

    metadata = _obj_value(session, "metadata", {}) or {}
    if str(_obj_value(metadata, "nija_billing_contract", "")) != _BILLING_CONTRACT:
        raise BillingContractViolation("checkout_contract_marker_missing")
    if str(_obj_value(metadata, "nija_user_id", "")) != record["nija_user_id"]:
        raise BillingContractViolation("checkout_metadata_user_mismatch")
    if str(_obj_value(metadata, "nija_offer_code", "")) != record["offer_code"]:
        raise BillingContractViolation("checkout_metadata_offer_mismatch")

    _validate_single_expected_item(
        session,
        expected_price_id=record["expected_price_id"],
        expected_product_id=record["expected_product_id"],
    )

    customer_id = _id_value(_obj_value(session, "customer"))
    subscription_id = _id_value(_obj_value(session, "subscription"))
    if not customer_id or not subscription_id:
        raise BillingContractViolation("checkout_customer_or_subscription_missing")

    customer_details = _obj_value(session, "customer_details", {}) or {}
    checkout_email = _normalized_email(_obj_value(customer_details, "email"))
    if checkout_email and checkout_email != _normalized_email(record["email"]):
        raise BillingContractViolation("checkout_customer_details_mismatch")
    _validate_customer_identity(
        stripe,
        customer_id=customer_id,
        expected_email=record["email"],
    )

    return customer_id, subscription_id, str(_obj_value(session, "payment_status", "unpaid"))


def _subscription_period_end(subscription: Any) -> Optional[int]:
    direct = _int_or_none(_obj_value(subscription, "current_period_end"))
    if direct is not None:
        return direct
    items = _line_items_data(subscription)
    if not items:
        return None
    return _int_or_none(_obj_value(items[0], "current_period_end"))


def _resolve_subscription_user(subscription: Any) -> Optional[str]:
    metadata = _obj_value(subscription, "metadata", {}) or {}
    user_id = _string_or_none(_obj_value(metadata, "nija_user_id"))
    if user_id:
        return user_id
    subscription_id = _id_value(subscription)
    if subscription_id:
        return _store().find_user_by_subscription(subscription_id)
    customer_id = _id_value(_obj_value(subscription, "customer"))
    if customer_id:
        return _store().find_user_by_customer(customer_id)
    return None


def _apply_subscription_object(stripe: Any, subscription: Any, event_created: int) -> None:
    user_id = _resolve_subscription_user(subscription)
    if not user_id:
        return
    record = _store().get_customer(user_id)
    if not record:
        return

    subscription_id = _id_value(subscription)
    customer_id = _id_value(_obj_value(subscription, "customer"))
    metadata = _obj_value(subscription, "metadata", {}) or {}
    offer_code = _string_or_none(_obj_value(metadata, "nija_offer_code"))
    status = str(_obj_value(subscription, "status", "unknown"))

    try:
        if not subscription_id or not customer_id:
            raise BillingContractViolation("subscription_identity_missing")
        if str(_obj_value(metadata, "nija_billing_contract", "")) != _BILLING_CONTRACT:
            raise BillingContractViolation("subscription_contract_marker_missing")
        if str(_obj_value(metadata, "nija_user_id", "")) != user_id:
            raise BillingContractViolation("subscription_user_mismatch")
        if offer_code != record["offer_code"]:
            raise BillingContractViolation("subscription_offer_mismatch")
        if record.get("stripe_customer_id") and record["stripe_customer_id"] != customer_id:
            raise BillingContractViolation("subscription_customer_mismatch")
        if record.get("stripe_subscription_id") and record["stripe_subscription_id"] != subscription_id:
            raise BillingContractViolation("subscription_id_mismatch")
        _validate_single_expected_item(
            subscription,
            expected_price_id=record["expected_price_id"],
            expected_product_id=record["expected_product_id"],
        )
        _validate_customer_identity(
            stripe,
            customer_id=customer_id,
            expected_email=record["email"],
        )
        entitled = status in _ENTITLED_SUBSCRIPTION_STATES
        reason = "authoritative_subscription_state" if entitled else f"subscription_{status}"
    except BillingContractViolation as exc:
        status = "mismatch"
        entitled = False
        reason = str(exc)

    _store().apply_subscription_state(
        user_id=user_id,
        customer_id=customer_id,
        subscription_id=subscription_id,
        status=status,
        offer_code=offer_code,
        current_period_end=_subscription_period_end(subscription),
        entitled=entitled,
        reason=reason,
        event_created=event_created,
    )


def _process_checkout_event(stripe: Any, event_type: str, event_obj: Any) -> None:
    session_id = _id_value(event_obj)
    if not session_id:
        return
    record = _store().get_checkout(session_id)
    if not record:
        # Generic Payment Links, including the $99 course, are intentionally
        # unable to create NIJA membership entitlement.
        return

    if event_type in {"checkout.session.async_payment_failed", "checkout.session.expired"}:
        _store().set_checkout_status(
            session_id,
            verification_status="payment_failed" if "failed" in event_type else "expired",
            reason=event_type,
            payment_status=str(_obj_value(event_obj, "payment_status", "unpaid")),
            verified=False,
            revoke_customer=True,
        )
        return

    session = stripe.checkout.Session.retrieve(
        session_id,
        expand=["line_items.data.price.product"],
    )
    try:
        customer_id, subscription_id, payment_status = _validate_checkout_session(
            stripe,
            session,
            record,
        )
    except BillingContractViolation as exc:
        _store().mark_checkout_mismatch(session_id, str(exc))
        return

    if payment_status not in _CHECKOUT_PAID_STATES:
        _store().set_checkout_status(
            session_id,
            verification_status="pending_payment",
            reason="stripe_checkout_not_paid",
            payment_status=payment_status,
            verified=False,
            revoke_customer=False,
        )
        return

    _store().mark_checkout_verified(
        session_id=session_id,
        customer_id=customer_id,
        subscription_id=subscription_id,
        payment_status=payment_status,
    )


def _invoice_subscription_id(invoice: Any) -> Optional[str]:
    """Resolve verified Stripe invoice subscription ID across API generations.

    Legacy invoices have a top-level subscription; current Stripe invoices
    carry it under parent.subscription_details.subscription. Only accept the
    explicitly subscription-typed parent, not arbitrary invoice metadata.
    """
    direct = _id_value(_obj_value(invoice, "subscription"))
    if direct:
        return direct if direct.startswith("sub_") else None

    parent = _obj_value(invoice, "parent")
    if _obj_value(parent, "type") != "subscription_details":
        return None
    details = _obj_value(parent, "subscription_details")
    nested = _id_value(_obj_value(details, "subscription"))
    return nested if nested and nested.startswith("sub_") else None


def _process_invoice_failure(event_obj: Any, event_created: int) -> None:
    subscription_id = _invoice_subscription_id(event_obj)
    customer_id = _id_value(_obj_value(event_obj, "customer"))
    user_id = (
        _store().find_user_by_subscription(subscription_id or "")
        or _store().find_user_by_customer(customer_id or "")
    )
    if not user_id:
        return
    record = _store().get_customer(user_id)
    if not record:
        return
    _store().apply_subscription_state(
        user_id=user_id,
        customer_id=customer_id,
        subscription_id=subscription_id,
        status="payment_failed",
        offer_code=record["offer_code"],
        current_period_end=record.get("current_period_end"),
        entitled=False,
        reason="invoice_payment_failed",
        event_created=event_created,
    )


def _process_invoice_paid(stripe: Any, event_obj: Any, event_created: int) -> None:
    subscription_id = _invoice_subscription_id(event_obj)
    if not subscription_id:
        return
    subscription = stripe.Subscription.retrieve(
        subscription_id,
        expand=["items.data.price.product"],
    )
    _apply_subscription_object(stripe, subscription, event_created)


def _process_event(stripe: Any, event_type: str, event_obj: Any, event_created: int) -> None:
    if event_type in {
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
        "checkout.session.async_payment_failed",
        "checkout.session.expired",
    }:
        _process_checkout_event(stripe, event_type, event_obj)
        return

    if event_type in {
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    }:
        _apply_subscription_object(stripe, event_obj, event_created)
        return

    if event_type == "invoice.payment_failed":
        _process_invoice_failure(event_obj, event_created)
        return

    if event_type in {"invoice.paid", "invoice.payment_succeeded"}:
        _process_invoice_paid(stripe, event_obj, event_created)



def _validate_retry_session(session: Any, record: dict[str, Any]) -> None:
    """Allow a pending Checkout retry only for the original, matching NIJA identity."""
    if _id_value(session) != record["checkout_session_id"]:
        raise BillingContractViolation("checkout_session_id_mismatch")
    if str(_obj_value(session, "mode", "")) != "subscription":
        raise BillingContractViolation("checkout_mode_mismatch")
    if str(_obj_value(session, "client_reference_id", "")) != record["nija_user_id"]:
        raise BillingContractViolation("checkout_client_reference_mismatch")
    metadata = _obj_value(session, "metadata", {}) or {}
    if (
        str(_obj_value(metadata, "nija_billing_contract", "")) != _BILLING_CONTRACT
        or str(_obj_value(metadata, "nija_user_id", "")) != record["nija_user_id"]
        or str(_obj_value(metadata, "nija_offer_code", "")) != record["offer_code"]
    ):
        raise BillingContractViolation("checkout_metadata_mismatch")
    _validate_single_expected_item(
        session,
        expected_price_id=record["expected_price_id"],
        expected_product_id=record["expected_product_id"],
    )
    details = _obj_value(session, "customer_details", {}) or {}
    checkout_email = _normalized_email(_obj_value(details, "email"))
    supplied_email = _normalized_email(_obj_value(session, "customer_email"))
    expected_email = _normalized_email(record["email"])
    if any(email and email != expected_email for email in (checkout_email, supplied_email)):
        raise BillingContractViolation("checkout_customer_details_mismatch")
    if not (checkout_email or supplied_email or _id_value(_obj_value(session, "customer"))):
        raise BillingContractViolation("checkout_customer_identity_missing")
    if _id_value(_obj_value(session, "subscription")):
        raise BillingContractViolation("checkout_subscription_already_created")
    if record.get("verified"):
        raise BillingContractViolation("checkout_already_verified")

def create_app(store: Optional[BillingServiceStore] = None) -> Flask:
    """Create the standalone billing-only Flask application."""
    app = Flask(__name__)
    app.config["BILLING_STORE"] = store or BillingServiceStore(
        os.getenv("BILLING_DATABASE_URL", "").strip()
    )
    # Opt-in only: installer creates no new production tables by default.
    if os.getenv("NIJA_VERIFIED_PAYMENT_OUTBOX_ENABLED", "false") == "true":
        app.config["VERIFIED_PAYMENT_OUTBOX"] = ReceiptOutbox(app.config["BILLING_STORE"].engine)

    from resend_delivery import register_delivery_routes
    register_delivery_routes(app, app.config["BILLING_STORE"].engine)

    allowed_origins = [
        origin.strip()
        for origin in os.getenv(
            "NIJA_BILLING_ALLOWED_ORIGINS",
            "https://nijaaitrading.com,https://www.nijaaitrading.com",
        ).split(",")
        if origin.strip()
    ]
    CORS(
        app,
        allow_private_network=False,
        resources={
            r"/api/billing/verify": {"origins": allowed_origins, "methods": ["GET"]},
            r"/api/billing/checkout": {"origins": allowed_origins, "methods": ["POST"]},
            r"/api/billing/bitcoin/verify": {"origins": allowed_origins, "methods": ["GET"]},
            r"/api/billing/bitcoin/checkout": {"origins": allowed_origins, "methods": ["POST"]},
        },
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.get("/healthz")
    def healthz():
        try:
            _store().ping()
        except Exception:
            logger.exception("Billing database health check failed")
            return jsonify({"service": "nija-billing", "status": "unhealthy"}), 503
        return jsonify({"service": "nija-billing", "status": "ok"})

    @app.get("/readyz")
    def readyz():
        """Verify authoritative production billing dependencies without writes."""
        try:
            _store().ping()

            webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
            identity_secret = os.getenv("NIJA_BILLING_IDENTITY_SECRET", "").strip()
            public_url = os.getenv("NIJA_BILLING_PUBLIC_URL", "").strip().rstrip("/")
            if not webhook_secret:
                raise RuntimeError("STRIPE_WEBHOOK_SECRET is not configured")
            if not identity_secret:
                raise RuntimeError("NIJA_BILLING_IDENTITY_SECRET is not configured")
            if not public_url.startswith("https://"):
                raise RuntimeError("NIJA_BILLING_PUBLIC_URL is not a production HTTPS origin")

            sandbox = os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true"
            if sandbox:
                # The separate course sandbox deliberately ignores subscription events.
                # Do not make its readiness depend on Founding 100 membership settings.
                expected = expected_course_identity()
                course_url = os.getenv("NIJA_COURSE_PUBLIC_URL", "").strip().rstrip("/")
                if expected is None or expected[3] is not False or public_url != course_url:
                    raise RuntimeError("Course sandbox identity and storage isolation not verified")
                link_id, price_id, product_id, _expected_live = expected
                stripe = _stripe_module()
                price = stripe.Price.retrieve(price_id, expand=["product"])
                if (not _id_value(price) == price_id
                        or _obj_value(price, "livemode") is not False
                        or not bool(_obj_value(price, "active", False))
                        or str(_obj_value(price, "type", "")).lower() != "one_time"
                        or _id_value(_obj_value(price, "product")) != product_id
                        or _obj_value(price, "unit_amount") != 9900
                        or str(_obj_value(price, "currency", "")).lower() != "usd"):
                    raise RuntimeError("Course sandbox Stripe Price identity mismatch")
                link = stripe.PaymentLink.retrieve(link_id)
                if (_id_value(link) != link_id or _obj_value(link, "livemode") is not False
                        or not bool(_obj_value(link, "active", False))):
                    raise RuntimeError("Course sandbox Stripe Payment Link identity mismatch")
                required_webhook_events = _COURSE_SANDBOX_WEBHOOK_EVENTS
            else:
                # Production subscription readiness remains unchanged.
                stripe = _stripe_module()
                offer = _offer_config(FOUNDING_BETA_OFFER)
                price = stripe.Price.retrieve(offer.price_id, expand=["product"])
                if _id_value(price) != offer.price_id:
                    raise RuntimeError("Stripe founding Price identity mismatch")
                if not bool(_obj_value(price, "active", False)):
                    raise RuntimeError("Stripe founding Price is inactive")
                if str(_obj_value(price, "type", "")).lower() != "recurring":
                    raise RuntimeError("Stripe founding Price is not recurring")
                if _id_value(_obj_value(price, "product")) != offer.product_id:
                    raise RuntimeError("Stripe founding Price/Product mismatch")
                required_webhook_events = _STRIPE_WEBHOOK_EVENTS

            expected_webhook_url = f"{public_url}/api/billing/webhook"
            endpoints = stripe.WebhookEndpoint.list(limit=100)
            matching_endpoint = None
            for endpoint in (_obj_value(endpoints, "data", []) or []):
                if (
                    str(_obj_value(endpoint, "url", "")) == expected_webhook_url
                    and str(_obj_value(endpoint, "status", "")).lower() == "enabled"
                ):
                    matching_endpoint = endpoint
                    break
            if matching_endpoint is None:
                raise RuntimeError("Authoritative Stripe webhook endpoint is missing or disabled")

            enabled_events = set(_obj_value(matching_endpoint, "enabled_events", []) or [])
            if not required_webhook_events.issubset(enabled_events):
                raise RuntimeError("Authoritative Stripe webhook event set is incomplete")
        except Exception:
            logger.exception("Billing readiness check failed")
            return jsonify({"service": "nija-billing", "status": "not_ready"}), 503

        return jsonify({"service": "nija-billing", "status": "ready"})

    @app.post("/api/billing/checkout")
    def create_checkout():
        try:
            identity = _identity_from_request()
            # Stripe Checkout would start this trial before a verified fill.
            if identity.offer_code == FOUNDING_BETA_OFFER:
                return jsonify({"error": "founding_checkout_unavailable"}), 409
            offer = _offer_config(identity.offer_code)
            stripe = _stripe_module()
        except BillingContractViolation as exc:
            return jsonify({"error": str(exc)}), 401
        except RuntimeError:
            logger.exception("Billing checkout configuration is incomplete")
            return jsonify({"error": "billing_temporarily_unavailable"}), 503

        # Issuing or reusing a trial checkout must require working secure setup.
        # Subscription webhooks and existing member access remain independent.
        if offer.trial_days > 0 and not member_broker_setup_available():
            logger.warning("BROKER_TRIAL_CHECKOUT_DEFERRED reason=member_setup_unavailable")
            response = jsonify({
                "error": "brokerage_setup_temporarily_unavailable",
                "message": "Secure brokerage setup is unavailable. Please retry before starting your trial.",
                "checkout_created": False,
                "entitlement_granted": False,
            })
            response.headers["Retry-After"] = "300"
            response.headers["Cache-Control"] = "no-store"
            return response, 503

        existing = _store().get_customer(identity.user_id)
        latest = _store().latest_checkout_for_user(identity.user_id) if existing else None
        if existing:
            if _normalized_email(existing["email"]) != identity.email:
                return jsonify({"error": "billing_identity_mismatch"}), 409
            if existing["offer_code"] != identity.offer_code:
                return jsonify({"error": "billing_offer_mismatch"}), 409
            if str(existing["status"]).lower() in {"active", "trialing", "past_due"} or existing["entitled"]:
                return jsonify({"error": "subscription_already_exists"}), 409

            if str(existing["status"]).lower() not in {
                "checkout_created", "expired",
            }:
                return jsonify({"error": "subscription_or_checkout_already_exists"}), 409

            if str(existing["status"]).lower() in {"checkout_created", "expired"}:
                if not latest:
                    # Never issue a second Stripe subscription if the first Checkout
                    # cannot be recovered from the authoritative local ledger.
                    return jsonify({"error": "checkout_recovery_unavailable"}), 503
                try:
                    pending = stripe.checkout.Session.retrieve(
                        latest["checkout_session_id"],
                        expand=["line_items.data.price.product"],
                    )
                    _validate_retry_session(pending, latest)
                    if _id_value(_obj_value(pending, "customer")):
                        _validate_customer_identity(
                            stripe,
                            customer_id=_id_value(_obj_value(pending, "customer")),
                            expected_email=identity.email,
                        )
                except BillingContractViolation:
                    return jsonify({"error": "checkout_identity_mismatch"}), 409
                except Exception:
                    logger.exception("Could not safely recover existing Stripe Checkout")
                    return jsonify({"error": "checkout_recovery_unavailable"}), 503

                status = str(_obj_value(pending, "status", "")).lower()
                if status == "open":
                    expires_at = _int_or_none(_obj_value(pending, "expires_at"))
                    if expires_at is None:
                        return jsonify({"error": "checkout_recovery_unavailable"}), 503
                    if expires_at <= int(__import__("time").time()):
                        try:
                            pending = stripe.checkout.Session.expire(latest["checkout_session_id"])
                            status = str(_obj_value(pending, "status", "")).lower()
                        except Exception:
                            logger.exception("Could not expire elapsed Stripe Checkout")
                            return jsonify({"error": "checkout_recovery_unavailable"}), 503
                    else:
                        checkout_url = _string_or_none(_obj_value(pending, "url"))
                        if not checkout_url:
                            return jsonify({"error": "checkout_recovery_unavailable"}), 503
                        return jsonify({
                            "checkout_url": checkout_url,
                            "checkout_session_id": latest["checkout_session_id"],
                            "entitlement_granted": False,
                            "reused_checkout": True,
                        })
                if status == "expired":
                    _store().set_checkout_status(
                        latest["checkout_session_id"],
                        verification_status="expired",
                        reason="stripe_checkout_expired",
                        verified=False,
                        revoke_customer=True,
                    )
                    existing = _store().get_customer(identity.user_id)
                    if str(existing["status"]).lower() == "checkout_created":
                        # Another request already created a replacement.
                        return jsonify({"error": "checkout_retry_in_progress"}), 409
                else:
                    # Completed, pending, or unknown Stripe sessions may have
                    # already created a subscription; never create a duplicate.
                    return jsonify({"error": "subscription_or_checkout_already_exists"}), 409

            if existing.get("stripe_subscription_id"):
                try:
                    subscription = stripe.Subscription.retrieve(existing["stripe_subscription_id"])
                    subscription_status = str(_obj_value(subscription, "status", "")).lower()
                    if subscription_status not in {"canceled", "incomplete_expired"}:
                        return jsonify({"error": "subscription_already_exists"}), 409
                    if existing.get("stripe_customer_id") and (
                        _id_value(_obj_value(subscription, "customer"))
                        != existing["stripe_customer_id"]
                    ):
                        return jsonify({"error": "stripe_subscription_identity_mismatch"}), 409
                except Exception:
                    logger.exception("Could not safely check prior Stripe subscription")
                    return jsonify({"error": "subscription_recovery_unavailable"}), 503

        customer_identity: dict[str, str]
        if existing and existing.get("stripe_customer_id"):
            try:
                _validate_customer_identity(
                    stripe,
                    customer_id=existing["stripe_customer_id"],
                    expected_email=identity.email,
                )
            except BillingContractViolation:
                return jsonify({"error": "stripe_customer_identity_mismatch"}), 409
            customer_identity = {"customer": existing["stripe_customer_id"]}
        else:
            customer_identity = {"customer_email": identity.email}

        metadata = {
            "nija_billing_contract": _BILLING_CONTRACT,
            "nija_user_id": identity.user_id,
            "nija_offer_code": identity.offer_code,
        }
        subscription_data: dict[str, Any] = {"metadata": metadata}
        if offer.trial_days > 0:
            subscription_data["trial_period_days"] = offer.trial_days

        success_url = os.getenv(
            "STRIPE_CHECKOUT_SUCCESS_URL",
            f"{_site_url()}/beta-success?session_id={{CHECKOUT_SESSION_ID}}",
        )
        cancel_url = os.getenv(
            "STRIPE_CHECKOUT_CANCEL_URL",
            f"{_site_url()}/apply",
        )

        try:
            session = stripe.checkout.Session.create(
                mode="subscription",
                **customer_identity,
                line_items=[{"price": offer.price_id, "quantity": 1}],
                success_url=success_url,
                cancel_url=cancel_url,
                client_reference_id=identity.user_id,
                metadata=metadata,
                subscription_data=subscription_data,
                allow_promotion_codes=False,
                payment_method_collection="always",
                idempotency_key="nija-checkout-" + __import__("hashlib").sha256(
                    (
                        _BILLING_CONTRACT + ":" + identity.user_id + ":"
                        + identity.offer_code + ":" +
                        (latest["checkout_session_id"] if latest else "first")
                    ).encode()
                ).hexdigest(),
            )
        except Exception:
            logger.exception("Stripe Checkout Session creation failed")
            return jsonify({"error": "checkout_creation_failed"}), 502

        session_id = _id_value(session)
        checkout_url = _string_or_none(_obj_value(session, "url"))
        customer_id = _id_value(_obj_value(session, "customer"))
        if not session_id or not checkout_url:
            return jsonify({"error": "stripe_checkout_response_incomplete"}), 502

        try:
            _store().create_checkout(
                user_id=identity.user_id,
                email=identity.email,
                offer_code=identity.offer_code,
                expected_price_id=offer.price_id,
                expected_product_id=offer.product_id,
                session_id=session_id,
                customer_id=customer_id,
            )
        except BillingIdentityMismatch:
            # The idempotent Stripe session may already belong to a concurrent
            # successful request. Never expire it here and disrupt that buyer.
            logger.exception("Could not persist Checkout Session identity")
            return jsonify({"error": "checkout_identity_conflict"}), 409
        except Exception:
            # Storage errors might race a request using this same idempotent
            # Session. Fail closed for reconciliation instead of expiring it.
            logger.exception("Could not persist Checkout Session")
            return jsonify({"error": "checkout_persistence_failed"}), 503

        return jsonify(
            {
                "checkout_url": checkout_url,
                "checkout_session_id": session_id,
                "entitlement_granted": False,
            }
        )

    @app.get("/api/billing/verify")
    def verify_checkout():
        session_id = str(request.args.get("session_id") or "").strip()
        if not session_id:
            return jsonify({"error": "session_id_required"}), 400
        record = _store().verification_record(session_id)
        if record is None:
            return jsonify(
                {
                    "checkout_session_id": session_id,
                    "state": "pending",
                    "verified": False,
                    "entitled": False,
                }
            ), 404
        response = jsonify(record)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.post("/api/billing/webhook")
    def stripe_webhook():
        webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
        if not webhook_secret:
            logger.error("Stripe webhook called before STRIPE_WEBHOOK_SECRET was configured")
            return jsonify({"error": "webhook_not_configured"}), 503

        signature = request.headers.get("Stripe-Signature", "").strip()
        if not signature:
            return jsonify({"error": "stripe_signature_required"}), 400

        try:
            stripe = _stripe_module()
        except RuntimeError:
            logger.error("Stripe webhook called before STRIPE_SECRET_KEY was configured")
            return jsonify({"error": "stripe_not_configured"}), 503

        try:
            raw_payload = request.get_data(cache=False, as_text=False)
            event = stripe.Webhook.construct_event(raw_payload, signature, webhook_secret)
        except stripe.error.SignatureVerificationError as exc:
            logger.warning(
                "Rejected Stripe webhook: signature verification failed (%s)",
                str(exc).splitlines()[0][:240],
            )
            return jsonify({"error": "invalid_webhook_signature"}), 400
        except ValueError as exc:
            logger.warning(
                "Rejected Stripe webhook: payload parsing failed (%s)",
                type(exc).__name__,
            )
            return jsonify({"error": "invalid_webhook_payload"}), 400
        except Exception as exc:
            logger.warning(
                "Rejected Stripe webhook: event construction failed (%s)",
                type(exc).__name__,
            )
            return jsonify({"error": "invalid_webhook"}), 400

        event_id = _string_or_none(_obj_value(event, "id"))
        event_type = str(_obj_value(event, "type", ""))
        event_created = _int_or_none(_obj_value(event, "created")) or 0
        if not event_id or not event_type:
            return jsonify({"error": "invalid_stripe_event"}), 400

        data = _obj_value(event, "data", {}) or {}
        event_obj = _obj_value(data, "object", {}) or {}
        if os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true":
            # A dedicated sandbox host cannot mutate membership/subscription state
            # and must never process signed live events or other Stripe products.
            expected = expected_course_identity()
            if expected is None:
                return jsonify({"error": "sandbox_isolation_not_verified"}), 503
            if _obj_value(event, "livemode") is not False:
                return jsonify({"error": "sandbox_live_event_rejected"}), 400
            if event_type not in {
                "checkout.session.completed", "checkout.session.async_payment_succeeded",
                "checkout.session.async_payment_failed", "checkout.session.expired",
                "charge.refunded", "charge.dispute.created",
            }:
                return jsonify({"received": True, "ignored": True})
            if (_obj_value(event_obj, "livemode") is not False or
                    (event_type.startswith("checkout.session.") and
                     _obj_value(event_obj, "payment_link") != expected[0])):
                return jsonify({"received": True, "ignored": True})

        if not _store().claim_event(event_id, event_type):
            return jsonify({"received": True, "duplicate": True})

        try:
            _process_event(stripe, event_type, event_obj, event_created)
            # This is invoked ONLY after Stripe-Signature verification and
            # membership reconciliation; never trigger from browser input.
            receipt_outbox = current_app.config.get("VERIFIED_PAYMENT_OUTBOX")
            if receipt_outbox is not None and event_type in {"invoice.paid", "invoice.payment_succeeded"}:
                verified_receipt = verified_invoice_from_stripe(stripe, _store(), event_obj)
                if verified_receipt is not None:
                    receipt_outbox.enqueue(verified_receipt)
            handle_course_event(stripe, current_app.config["COURSE_LEDGER"], event_type, event_obj)
            if event_type in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
                # Only the verified course ledger can queue this customer-facing delivery.
                on_course_payment(current_app, _id_value(event_obj))
            _store().finish_event(event_id)
        except Exception:
            _store().release_event(event_id)
            logger.exception("Stripe event processing failed: %s", event_type)
            return jsonify({"error": "webhook_processing_failed"}), 500

        return jsonify({"received": True})

    # Course-specific ledger; no course content is delivered without authenticated access.
    # Use the app-owned store during startup; current_app has no context yet.
    register_course_routes(app, app.config["BILLING_STORE"])
    register_course_portal(app, app.config["BILLING_STORE"])

    # Optional NIJA Trading Challenge report, isolated from membership and trading.
    from nija_game_billing import register_game_routes
    register_game_routes(app)
    register_onboarding_routes(app, app.config["BILLING_STORE"])

    @app.cli.command("verified-payment-receipt-worker")
    def verified_payment_receipt_worker():
        """Send an approved bounded batch; never re-drive uncertain sends."""
        receipt_outbox = app.config.get("VERIFIED_PAYMENT_OUTBOX")
        if receipt_outbox is None:
            raise click.ClickException("verified_payment_outbox_disabled")
        try:
            outcome = process_batch_from_env(receipt_outbox)
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"accepted={outcome['accepted']} uncertain={outcome['uncertain']}")

    # Restricted, GET-only revenue reporting; no changes to Checkout or Stripe webhooks.
    # Unprovisioned report keys/evidence fail closed with HTTP 503.
    from website_profit_reporting_api import create_profit_blueprint

    app.register_blueprint(create_profit_blueprint())

    # Static, GET-only review shell. Financial totals remain behind the
    # separately authenticated and signed-evidence API above.
    from website_profit_dashboard import create_dashboard_blueprint
    app.register_blueprint(create_dashboard_blueprint())

    # Opt-in only: audit existing Founding 100 identity and entitlement through
    # the internal billing network. Never change a customer, trial or gate.
    from founding100_boot_audit import launch_opt_in_audit
    launch_opt_in_audit()

    # Register the Bitcoin rail only on the standalone billing service. The
    # module intentionally contains no broker/execution imports; verified
    # customer payments stop at NIJA treasury state.
    from bitcoin_billing import register_bitcoin_routes

    register_bitcoin_routes(
        app,
        store_getter=_store,
        identity_loader=_identity_from_request,
        identity_error_types=(BillingContractViolation,),
        site_url=_site_url,
    )

    return app


def _default_app() -> Flask:
    """Expose a Gunicorn app while failing closed when deployment is incomplete."""
    database_url = os.getenv("BILLING_DATABASE_URL", "").strip()
    if database_url:
        # Staging must prove it is bound to its own PostgreSQL database
        # before create_app() can initialize or mutate any billing tables.
        # Other services (including production) are not affected.
        from billing_staging_database_binding import verify_staging_database_binding
        verify_staging_database_binding(database_url)
        return create_app()

    misconfigured = Flask(__name__)

    @misconfigured.get("/healthz")
    def unavailable_healthz():
        return jsonify({"service": "nija-billing", "status": "misconfigured"}), 503

    @misconfigured.route("/", defaults={"path": ""}, methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    @misconfigured.route("/<path:path>", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def unavailable(path: str):
        return jsonify({"error": "billing_service_not_configured"}), 503

    return misconfigured


app = _default_app()


if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
