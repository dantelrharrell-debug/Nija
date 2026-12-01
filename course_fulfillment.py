"""Fail-closed course payment verification, independent of subscription/broker entitlements."""
from __future__ import annotations

import os
from urllib.parse import urlsplit
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from sqlalchemy import Boolean, Column, DateTime, MetaData, String, Table, select, update, insert

COURSE_PRICE = "price_1U02soI0gfJjTf3EFtISyrYf"
COURSE_PRODUCT = "prod_V01AbvtwLMQPkn"
COURSE_LINK = "plink_1UEtWDI0gfJjTf3E5L0wb3K9"

# Separate Stripe-account objects: test-mode IDs cannot be used with live keys.
# No production identifiers, database connection, or entitlement are changed.
SANDBOX_COURSE_LINK = "plink_1USrBiRS5Ezp77RQDmNYULEA"
SANDBOX_COURSE_PRICE = "price_1U018cRS5Ezp77RQj9SttnhQ"
SANDBOX_COURSE_PRODUCT = "prod_V01AbvtwLMQPkn"
SANDBOX_COURSE_ORIGIN = "https://nija-course-sandbox.onrender.com"


def sandbox_course_origin():
    """Return only the existing isolated host, with no path or URL credentials."""
    origin = os.getenv("NIJA_COURSE_PUBLIC_URL", "")
    if origin in (SANDBOX_COURSE_ORIGIN, SANDBOX_COURSE_ORIGIN + "/"):
        return SANDBOX_COURSE_ORIGIN
    return None


def expected_course_identity():
    """A sandbox identity is allowed only in an explicitly isolated test runtime."""
    if os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() != "true":
        return (COURSE_LINK, COURSE_PRICE, COURSE_PRODUCT, True)

    key = os.getenv("STRIPE_SECRET_KEY", "")
    db = os.getenv("BILLING_DATABASE_URL", "")
    # Explicit sandbox-only account, storage, origin and owner attestation.
    # Do not accept a sandbox event into the production customer ledger.
    if not key.startswith(("sk_test_", "rk_test_")):
        return None
    if os.getenv("NIJA_COURSE_SANDBOX_DB_ISOLATED", "").lower() != "true":
        return None
    if "nija_course_sandbox" not in urlsplit(db).path.lower():
        return None
    if sandbox_course_origin() is None:
        return None
    return (SANDBOX_COURSE_LINK, SANDBOX_COURSE_PRICE, SANDBOX_COURSE_PRODUCT, False)


def expected_course_link():
    expected = expected_course_identity()
    return expected[0] if expected else None


def _matches_mode(obj, expected_live):
    # Provider objects must explicitly attest the exact configured mode.
    # Missing/null/non-boolean values cannot prove a real payment.
    return obj.get("livemode") is expected_live



class CourseLedger:
    def __init__(self, engine):
        self.engine = engine
        self.metadata = MetaData()
        self.table = Table(
            "billing_course_entitlements", self.metadata,
            Column("session_id", String(128), primary_key=True),
            Column("customer_email", String(320), nullable=False, index=True),
            Column("customer_id", String(128), nullable=True),
            Column("payment_intent", String(128), nullable=True),
            Column("status", String(32), nullable=False),
            Column("granted", Boolean, nullable=False, default=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self.metadata.create_all(engine)

    def get(self, session_id):
        with self.engine.connect() as conn:
            row = conn.execute(select(self.table).where(self.table.c.session_id == session_id)).first()
            return dict(row._mapping) if row else None

    def sessions_for_intent(self, payment_intent: str) -> list[str]:
        """Find only existing course purchases for a verified payment intent."""
        with self.engine.connect() as conn:
            return list(conn.execute(select(self.table.c.session_id).where(
                self.table.c.payment_intent == payment_intent
            )).scalars())

    def upsert(self, session_id, email, customer_id, payment_intent, status, granted):
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            current = conn.execute(select(self.table).where(self.table.c.session_id == session_id)).first()
            values = dict(customer_email=email, customer_id=customer_id,
                          payment_intent=payment_intent, status=status,
                          granted=granted, updated_at=now)
            if current:
                conn.execute(update(self.table).where(self.table.c.session_id == session_id).values(**values))
            else:
                conn.execute(insert(self.table).values(session_id=session_id, **values))


def reconcile_session(stripe, ledger, session_id):
    """Never trust browser success redirects or the webhook event payload as payment proof."""
    expected = expected_course_identity()
    if expected is None:
        return None
    link_id, price_id, expected_product_id, expected_live = expected
    session = stripe.checkout.Session.retrieve(session_id)
    if (not _matches_mode(session, expected_live) or
            session.get("payment_link") != link_id or session.get("mode") != "payment"):
        return None
    lines = stripe.checkout.Session.list_line_items(session_id, limit=10, expand=["data.price.product"])
    items = lines.get("data", [])
    if len(items) != 1 or lines.get("has_more"):
        return None
    price = items[0].get("price") or {}
    product = price.get("product")
    product_id = product if isinstance(product, str) else (product or {}).get("id")
    if (items[0].get("quantity") != 1 or price.get("id") != price_id
            or product_id != expected_product_id or price.get("unit_amount") != 9900
            or price.get("currency") != "usd"):
        return None
    # Unit course price is $99; Stripe Tax may increase the actual charged total.
    # The full paid total must reconcile exactly to the PaymentIntent and charge.
    subtotal = session.get("amount_subtotal")
    total = session.get("amount_total")
    breakdown = session.get("total_details") or {}
    tax = breakdown.get("amount_tax")
    discount = breakdown.get("amount_discount", 0)
    if (type(subtotal) is not int or subtotal != 9900
            or type(total) is not int or total < subtotal
            or (discount is not None and (type(discount) is not int or discount != 0))
            or (tax is None and total != subtotal)
            or (tax is not None and (type(tax) is not int or tax < 0
                                     or total != subtotal + tax))):
        return None
    email = ((session.get("customer_details") or {}).get("email") or "").strip().lower()
    if not email or "@" not in email:
        return None
    paid = session.get("status") == "complete" and session.get("payment_status") == "paid"
    intent = session.get("payment_intent")
    intent_id = intent if isinstance(intent, str) else (intent or {}).get("id")
    if intent_id:
        intent_obj = stripe.PaymentIntent.retrieve(intent_id)
        charge_paid = _matches_mode(intent_obj, expected_live) and (
            intent_obj.get("status") == "succeeded"
            and intent_obj.get("amount_received") == total
            and intent_obj.get("currency") == "usd"
        )
        charge_id = intent_obj.get("latest_charge")
        if isinstance(charge_id, dict):
            charge_id = charge_id.get("id")
        if charge_id and charge_paid:
            charge = stripe.Charge.retrieve(charge_id)
            charge_paid = (
                _matches_mode(charge, expected_live)
                and charge.get("paid") is True
                and charge.get("status") == "succeeded"
                and charge.get("currency") == "usd"
                and charge.get("amount") == total
                and charge.get("captured") is True
                and charge.get("amount_captured") == total
                and not charge.get("refunded")
                and charge.get("amount_refunded", 0) == 0
                and not charge.get("disputed")
                and charge.get("payment_intent") == intent_id
            )
        else:
            charge_paid = False
        paid = paid and charge_paid
    else:
        paid = False
    ledger.upsert(session_id, email, session.get("customer"), intent_id,
                  "paid" if paid else "pending", paid)
    return {"session_id": session_id, "paid": paid}


def handle_course_event(stripe, ledger, event_type, obj):
    """Invoke only after the parent webhook verifies Stripe's signature."""
    if event_type in {"charge.refunded", "charge.dispute.created"}:
        expected = expected_course_identity()
        if not expected or not _matches_mode(obj, expected[3]):
            return
        charge_id = obj.get("id") if event_type == "charge.refunded" else obj.get("charge")
        if not isinstance(charge_id, str) or not charge_id.startswith("ch_"):
            return
        # Re-fetch the provider charge; the event alone cannot change access.
        charge = stripe.Charge.retrieve(charge_id)
        if charge.get("id") != charge_id or not _matches_mode(charge, expected[3]):
            return
        intent_id = charge.get("payment_intent")
        if not isinstance(intent_id, str) or not intent_id.startswith("pi_"):
            return
        for session_id in ledger.sessions_for_intent(intent_id):
            reconcile_session(stripe, ledger, session_id)
        return
    if event_type not in {"checkout.session.completed", "checkout.session.async_payment_succeeded",
                          "checkout.session.async_payment_failed", "checkout.session.expired"}:
        return
    session_id = obj.get("id")
    if not session_id or not session_id.startswith("cs_"):
        return
    # Ignore every other Stripe product without changing its subscription state.
    expected = expected_course_identity()
    if (not expected or obj.get("payment_link") != expected[0] or
            not _matches_mode(obj, expected[3])):
        return
    reconcile_session(stripe, ledger, session_id)


def register_course_routes(app, store):
    course_routes = Blueprint("course_fulfillment", __name__)
    # Disabled until the IONOS customer-auth integration is deployed and tested.
    ledger = CourseLedger(store.engine)
    app.config["COURSE_LEDGER"] = ledger

    @course_routes.get("/api/billing/course/status")
    def course_status():
        # This endpoint is informational only: it does not distribute content.
        # A Checkout Session ID is NOT sufficient authorization to receive lessons.
        return jsonify({"entitled": False, "delivery_enabled": False,
                        "status": "requires_authenticated_delivery"}), 403

    app.register_blueprint(course_routes)
    return ledger
