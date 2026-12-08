"""Read-only Stripe customer, subscription and payment reconciliation.

Collects complete paginated lists through a caller-supplied ``get`` that performs
authenticated GET requests only, then produces an aggregate report with no names,
emails or raw identifiers (identifiers in findings are salted hashes). Active
subscriptions, trials, open invoices and payment attempts are never counted as
collected revenue: only paid, captured, succeeded charges net of refunds are.
Nothing here creates charges, retries payments or modifies billing configuration.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Callable, Mapping, Optional

RESOURCES = {
    "customers": ("/v1/customers", "cus_"),
    "subscriptions": ("/v1/subscriptions", "sub_"),
    "invoices": ("/v1/invoices", "in_"),
    "payment_intents": ("/v1/payment_intents", "pi_"),
    "charges": ("/v1/charges", "ch_"),
    "refunds": ("/v1/refunds", "re_"),
    "disputes": ("/v1/disputes", "dp_"),
}
EXTRA_QUERY = {"subscriptions": {"status": "all"}}
# Stripe Refund objects carry no livemode field; their mode is bound through the listed charge.
MODE_FIELD_ABSENT = {"refunds"}
LOST_DISPUTE = {"lost"}
OPEN_DISPUTE = {"warning_needs_response", "warning_under_review", "needs_response", "under_review"}


def _ident(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping) and isinstance(value.get("id"), str):
        return value["id"]
    return ""


def collect(get: Callable[[str, dict], dict], *, expected_account_id: str, livemode: bool,
            max_pages: int = 200) -> dict:
    """Read every object of each resource; any incomplete page aborts collection."""
    if not re.fullmatch(r"acct_[A-Za-z0-9]+", expected_account_id):
        raise ValueError("invalid_account_identity")
    if type(livemode) is not bool or type(max_pages) is not int or not 1 <= max_pages <= 1000:
        raise ValueError("invalid_collection_parameters")
    account = get("/v1/account", {})
    if not isinstance(account, dict) or account.get("id") != expected_account_id:
        raise ValueError("account_identity_mismatch")
    snapshot = {"account_id": expected_account_id, "livemode": livemode}
    for name, (path, prefix) in RESOURCES.items():
        query = {"limit": 100, **EXTRA_QUERY.get(name, {})}
        rows, seen = [], set()
        for _ in range(max_pages):
            page = get(path, dict(query))
            if (not isinstance(page, dict) or page.get("object") != "list"
                    or type(page.get("has_more")) is not bool or not isinstance(page.get("data"), list)
                    or len(page["data"]) > 100 or (page["has_more"] and not page["data"])):
                raise ValueError(f"incomplete_{name}_page")
            for item in page["data"]:
                identity = item.get("id") if isinstance(item, dict) else None
                if not isinstance(identity, str) or not identity.startswith(prefix) or identity in seen:
                    raise ValueError(f"invalid_or_repeated_{name}_object")
                if (name not in MODE_FIELD_ABSENT or "livemode" in item) and item.get("livemode") is not livemode:
                    raise ValueError(f"{name}_mode_mismatch")
                seen.add(identity)
                rows.append(item)
            if not page["has_more"]:
                break
            query["starting_after"] = page["data"][-1]["id"]
        else:
            raise ValueError(f"{name}_pagination_limit_reached")
        snapshot[name] = rows
    snapshot["pagination_complete"] = True
    return snapshot


def _amount(obj: Mapping, key: str) -> int:
    value = obj.get(key, 0)
    if type(value) is not int or value < 0:
        raise ValueError("amounts_must_be_nonnegative_integer_minor_units")
    return value


def _signed_amount(obj: Mapping, key: str) -> int:
    value = obj.get(key, 0)
    if type(value) is not int:
        raise ValueError("amounts_must_be_integer_minor_units")
    return value


def _monthly_amount(item: Mapping) -> Optional[int]:
    price = item.get("price") if isinstance(item.get("price"), Mapping) else {}
    recurring = price.get("recurring") if isinstance(price.get("recurring"), Mapping) else {}
    unit, quantity = price.get("unit_amount"), item.get("quantity", 1)
    interval, count = recurring.get("interval"), recurring.get("interval_count", 1)
    if type(unit) is not int or type(quantity) is not int or type(count) is not int or count < 1:
        return None
    per_month = {"month": 1, "year": 12, "week": 12 / 52, "day": 12 / 365}.get(interval)
    return None if per_month is None else round(unit * quantity / (count * per_month))


def reconcile(snapshot: Mapping, *, salt: str, product_names: Optional[Mapping[str, str]] = None) -> dict:
    """Aggregate classification and discrepancy report from a complete snapshot."""
    if snapshot.get("pagination_complete") is not True:
        raise ValueError("snapshot_incomplete")
    if not isinstance(salt, str) or len(salt) < 16:
        raise ValueError("salt_required")
    names = dict(product_names or {})

    def ref(identity: str) -> str:
        return hashlib.sha256((salt + identity).encode()).hexdigest()[:16]

    customers, subscriptions = snapshot["customers"], snapshot["subscriptions"]
    invoices, intents, charges = snapshot["invoices"], snapshot["payment_intents"], snapshot["charges"]
    refunds, disputes = snapshot["refunds"], snapshot["disputes"]
    currencies = ({c.get("currency") for c in charges} | {i.get("currency") for i in invoices}
                  | {s.get("currency") for s in subscriptions} | {d.get("currency") for d in disputes})
    currencies.discard(None)
    findings: list[dict] = []

    def finding(code: str, identity: str) -> None:
        findings.append({"code": code, "ref": ref(identity)})

    emails = Counter(hashlib.sha256(str(c.get("email") or "").strip().lower().encode()).hexdigest()
                     for c in customers if c.get("email") and not c.get("deleted"))
    duplicate_email_groups = sum(1 for n in emails.values() if n > 1)

    collected = [c for c in charges if c.get("status") == "succeeded" and c.get("paid") is True
                 and c.get("captured") is True]
    gross = sum(_amount(c, "amount_captured") or _amount(c, "amount") for c in collected)
    refunded = sum(_amount(c, "amount_refunded") for c in collected)
    lost = [d for d in disputes if d.get("status") in LOST_DISPUTE]
    lost_amount = sum(_amount(d, "amount") for d in lost)
    paying = {_ident(c.get("customer")) for c in collected
              if _ident(c.get("customer")) and _amount(c, "amount_refunded") < (
                  _amount(c, "amount_captured") or _amount(c, "amount"))
              and c.get("disputed") is not True}
    # Guest Checkout charges have no Customer; they are paid but cannot be counted as distinct customers.
    guest_charges = sum(1 for c in collected if not _ident(c.get("customer")) and _amount(c, "amount_refunded") < (
        _amount(c, "amount_captured") or _amount(c, "amount")))

    charge_ids = {c["id"] for c in charges}
    succeeded_intents = [p for p in intents if p.get("status") == "succeeded"]
    collected_intents = {_ident(c.get("payment_intent")) for c in collected}
    for intent in succeeded_intents:
        if intent["id"] not in collected_intents:
            finding("succeeded_payment_intent_without_collected_charge", intent["id"])
    for invoice in invoices:
        if invoice.get("status") == "paid" and _amount(invoice, "amount_paid") > 0:
            charge = _ident(invoice.get("charge"))
            if charge and charge not in charge_ids:
                finding("paid_invoice_charge_not_listed", invoice["id"])
    paid_invoice_subs = {_ident(i.get("subscription")) for i in invoices
                         if i.get("status") == "paid" and _amount(i, "amount_paid") > 0}
    contracted_mrr, mrr_unpriced, by_status, truncated = 0, 0, Counter(), False
    for sub in subscriptions:
        status = sub.get("status")
        by_status[status] += 1
        if status in {"active", "past_due"}:
            items = (sub.get("items") or {}).get("data") or []
            truncated |= (sub.get("items") or {}).get("has_more") is True
            amounts = [_monthly_amount(item) for item in items]
            if not items or any(a is None for a in amounts):
                mrr_unpriced += 1
            else:
                contracted_mrr += sum(amounts)
            if sub["id"] not in paid_invoice_subs:
                finding("active_subscription_without_paid_invoice", sub["id"])
    for refund in refunds:
        if _ident(refund.get("charge")) and _ident(refund.get("charge")) not in charge_ids:
            finding("refund_for_unlisted_charge", refund["id"])

    revenue_by_product: Counter = Counter()
    for invoice in invoices:
        if invoice.get("status") != "paid" or _amount(invoice, "amount_paid") <= 0:
            continue
        truncated |= (invoice.get("lines") or {}).get("has_more") is True
        for line in (invoice.get("lines") or {}).get("data") or []:
            price = line.get("price") if isinstance(line.get("price"), Mapping) else {}
            product = _ident(price.get("product"))
            # Proration and credit lines are negative and reduce the product's revenue.
            discounts = sum(_amount(d, "amount") for d in line.get("discount_amounts") or [])
            revenue_by_product[names.get(product, "unmapped_product")] += _signed_amount(line, "amount") - discounts
    invoice_charges = {_ident(i.get("charge")) for i in invoices}
    one_time = sum((_amount(c, "amount_captured") or _amount(c, "amount")) - _amount(c, "amount_refunded")
                   for c in collected if c["id"] not in invoice_charges)
    one_time -= sum(_amount(d, "amount") for d in lost
                    if _ident(d.get("charge")) and _ident(d.get("charge")) not in invoice_charges)

    single_currency = len(currencies) <= 1
    # Embedded item/line lists are a first page only; partial pages cannot give complete totals.
    complete = single_currency and not truncated
    return {
        "account_id": snapshot["account_id"],
        "livemode": snapshot["livemode"],
        "currency": next(iter(currencies), None) if single_currency else None,
        "status": ("unverified_multiple_currencies" if not single_currency
                   else "unverified_truncated_embedded_lists" if truncated else "reconciled"),
        "customers": {"total": len(customers), "duplicate_email_groups": duplicate_email_groups,
                      "distinct_paying_customers": len(paying), "guest_paying_charges": guest_charges,
                      "distinct_paying_customers_complete": guest_charges == 0},
        "subscriptions_by_status": dict(sorted((str(k), v) for k, v in by_status.items())),
        "contracted_mrr_minor_units": contracted_mrr if complete else None,
        "contracted_mrr_note": "Contracted recurring amount on active/past_due subscriptions; not collected revenue.",
        "subscriptions_with_unpriced_items": mrr_unpriced,
        "invoices_by_status": dict(sorted(Counter(str(i.get("status")) for i in invoices).items())),
        "payment_intents_by_status": dict(sorted(Counter(str(p.get("status")) for p in intents).items())),
        "charges_by_status": dict(sorted(Counter(str(c.get("status")) for c in charges).items())),
        "collected": {
            "successful_charges": len(collected),
            "gross_minor_units": gross if single_currency else None,
            "refunded_minor_units": refunded if single_currency else None,
            "lost_disputes": len(lost),
            "lost_dispute_minor_units": lost_amount if single_currency else None,
            "net_collected_minor_units": gross - refunded - lost_amount if single_currency else None,
            "processor_fees": "unavailable_use_balance_transactions",
        },
        "disputes": {"total": len(disputes), "open": sum(d.get("status") in OPEN_DISPUTE for d in disputes)},
        "invoice_revenue_by_product_minor_units": (
            dict(sorted(revenue_by_product.items())) if complete else None),
        "non_invoice_collected_minor_units": one_time if single_currency else None,
        "findings": sorted(findings, key=lambda f: (f["code"], f["ref"])),
        "finding_counts": dict(sorted(Counter(f["code"] for f in findings).items())),
    }
