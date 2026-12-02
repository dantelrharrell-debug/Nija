"""Read-only provider observations for independent website-profit reconciliation.

No signing, certification, HTTP routes, scheduled jobs or provider writes.
An authenticated caller supplies read-only transports; credentials never enter
the returned data. Observations are NOT evidence that all NIJA sales/costs exist.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from string import Template
from typing import Callable
from zoneinfo import ZoneInfo

PRODUCTION_HOSTS = (
    "nijaaitrading.com", "www.nijaaitrading.com",
    "shop.nijaaitrading.com", "game.nijaaitrading.com",
)


def _window(start: str, end: str, reporting_timezone: str) -> tuple[int, int]:
    """Validate complete inclusive calendar days; return half-open timestamps."""
    zone = ZoneInfo(reporting_timezone)
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end:
        raise ValueError("Use ISO calendar dates")
    if first > last or last >= datetime.now(zone).date():
        raise ValueError("Only complete past calendar days are supported")
    return (
        int(datetime.combine(first, time.min, zone).timestamp()),
        int(datetime.combine(last + timedelta(days=1), time.min, zone).timestamp()),
    )


def collect_ga4(
    run_report: Callable[[str, dict], dict], *, property_id: str,
    start: str, end: str, reporting_timezone: str,
) -> dict:
    """Request one deduplicated total across production hosts, never sum users.

    run_report performs the authenticated read-only Data API runReport call.
    Its OAuth scope must be analytics.readonly. A successful response still
    requires property coverage, consent, identity and bot-quality review.
    """
    _window(start, end, reporting_timezone)
    if not re.fullmatch(r"[0-9]+", property_id):
        raise ValueError("Invalid GA4 property identity")
    body = {
        "dateRanges": [{"startDate": start, "endDate": end}],
        "metrics": [{"name": "totalUsers"}],
        "dimensionFilter": {"filter": {
            "fieldName": "hostName",
            "inListFilter": {"values": list(PRODUCTION_HOSTS), "caseSensitive": False},
        }},
        "limit": "1",
    }
    response = run_report("properties/" + property_id, body)
    if not isinstance(response, dict):
        raise ValueError("Invalid GA4 response")
    metadata = response.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("timeZone") != reporting_timezone:
        raise ValueError("GA4 property timezone must match the requested window")
    if (metadata.get("subjectToThresholding") or metadata.get("dataLossFromOtherRow")
            or metadata.get("samplingMetadatas")):
        raise ValueError("GA4 data quality requires review")
    if response.get("dimensionHeaders", []) != []:
        raise ValueError("Grouped user counts cannot be added into unique visitors")
    if response.get("metricHeaders") != [{"name": "totalUsers", "type": "TYPE_INTEGER"}]:
        raise ValueError("GA4 metric identity mismatch")
    rows = response.get("rows", [])
    row_count = response.get("rowCount", 0)
    if not isinstance(rows, list) or len(rows) > 1 or type(row_count) is not int or row_count != len(rows):
        raise ValueError("Incomplete GA4 aggregate")
    if rows:
        if not isinstance(rows[0], dict) or rows[0].get("dimensionValues", []) != []:
            raise ValueError("Invalid GA4 aggregate row")
        values = rows[0].get("metricValues")
        if (not isinstance(values, list) or len(values) != 1
                or not isinstance(values[0], dict)):
            raise ValueError("Invalid GA4 metric values")
        raw = values[0].get("value")
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,13}", raw):
            raise ValueError("Invalid GA4 totalUsers")
        users = int(raw)
    else:
        users = 0
    return {
        "provider": "ga4", "property_id": property_id,
        "start": start, "end": end, "timezone": reporting_timezone,
        "hostname_filter": list(PRODUCTION_HOSTS), "observed_total_users": users,
        "verification_status": "PROVISIONAL",
        "visitor_counts_verified": False, "analytics_consent_verified": False,
    }


def collect_stripe(
    get: Callable[[str, dict], dict], *, expected_account_id: str,
    start: str, end: str, reporting_timezone: str, max_pages: int = 1000,
) -> dict:
    """Collect every balance transaction in a window, with no revenue guessing.

    get performs authenticated GETs ONLY against api.stripe.com. Use a live
    restricted read-only key and verify its mode in the secure caller. This
    transport contract is not production authentication or a live-mode proof.
    Payouts, top-ups and transfers remain separate rows, never customer revenue.
    """
    lower, upper = _window(start, end, reporting_timezone)
    if not re.fullmatch(r"acct_[A-Za-z0-9]+", expected_account_id):
        raise ValueError("Invalid Stripe account identity")
    if type(max_pages) is not int or not 1 <= max_pages <= 1000:
        raise ValueError("Invalid Stripe pagination limit")
    account = get("/v1/account", {})
    if not isinstance(account, dict) or account.get("id") != expected_account_id:
        raise ValueError("Stripe account identity mismatch")
    query = {"limit": 100, "created[gte]": lower, "created[lt]": upper}
    rows, seen = [], set()
    allowed = ("id", "created", "amount", "fee", "net", "currency", "source", "type", "reporting_category")
    for _ in range(max_pages):
        page = get("/v1/balance_transactions", dict(query))
        if (not isinstance(page, dict) or page.get("object") != "list"
                or type(page.get("has_more")) is not bool
                or not isinstance(page.get("data"), list)):
            raise ValueError("Invalid Stripe page")
        data = page["data"]
        if len(data) > 100 or (page["has_more"] and not data):
            raise ValueError("Incomplete Stripe pagination")
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("Invalid Stripe transaction")
            identity = item.get("id")
            if not isinstance(identity, str) or not re.fullmatch(r"txn_[A-Za-z0-9]+", identity):
                raise ValueError("Invalid Stripe transaction identity")
            if identity in seen:
                raise ValueError("Repeated Stripe page or transaction")
            if any(type(item.get(k)) is not int for k in ("created", "amount", "fee", "net")):
                raise ValueError("Stripe amounts must be integer minor units")
            if not lower <= item["created"] < upper:
                raise ValueError("Stripe transaction outside reporting window")
            if item["net"] != item["amount"] - item["fee"]:
                raise ValueError("Stripe amount/fee/net mismatch")
            if not isinstance(item.get("currency"), str) or not re.fullmatch(r"[a-z]{3}", item["currency"]):
                raise ValueError("Invalid Stripe currency")
            if any(not isinstance(item.get(k), str) or not item[k] for k in ("type", "reporting_category")):
                raise ValueError("Missing Stripe accounting classification")
            source = item.get("source")
            if source is not None and not isinstance(source, str):
                raise ValueError("Expanded Stripe source is not allowed")
            rows.append({key: item.get(key) for key in allowed})
            seen.add(identity)
        if not page["has_more"]:
            return {
                "provider": "stripe", "account_id": expected_account_id,
                "start": start, "end": end, "timezone": reporting_timezone,
                "pagination_complete": True, "transactions": rows,
                "amount_unit": "currency_minor_units", "verification_status": "PROVISIONAL",
                "provider_revenue_verified": False, "livemode_verified": False,
                "revenue_complete": False, "costs_complete": False,
                "net_profit_usd": None, "net_profit_per_visitor_usd": None,
            }
        query["starting_after"] = data[-1]["id"]
    raise ValueError("Stripe pagination limit reached; collection is incomplete")


def collect_trading_iq_candidates(get, ledger, *, price_id, product_id, max_reads=40):
    """Join Stripe balance rows to live Checkout evidence; never certify coverage."""
    def is_id(value, prefix):
        return isinstance(value, str) and re.fullmatch(prefix + r"[A-Za-z0-9]{1,200}", value)

    if not is_id(price_id, "price_") or not is_id(product_id, "prod_"):
        raise ValueError("Invalid Trading IQ catalog IDs")
    if type(max_reads) is not int or not 1 <= max_reads <= 100:
        raise ValueError("Invalid Trading IQ read budget")
    if ledger.get("pagination_complete") is not True:
        raise ValueError("Trading IQ attribution needs a complete balance window")

    reads = 0

    def read(path, query):
        nonlocal reads
        if reads >= max_reads:
            raise ValueError("Trading IQ attribution read budget exhausted")
        reads += 1
        result = get(path, query)
        if not isinstance(result, dict):
            raise ValueError("Invalid Stripe attribution response")
        return result

    def single(page):
        rows = page.get("data")
        if (page.get("object") != "list" or page.get("has_more") is not False
                or not isinstance(rows, list) or len(rows) > 1
                or (rows and not isinstance(rows[0], dict))):
            raise ValueError("Ambiguous or incomplete Stripe attribution list")
        return rows[0] if rows else {}

    matches = []
    candidate_count = 0
    for row in ledger["transactions"]:
        source = row["source"]
        is_refund = row["type"] in {"refund", "payment_refund"}
        if row["currency"] != "usd":
            continue
        if is_refund and -100 <= row["amount"] < 0 and is_id(source, "re_"):
            candidate_count += 1
            refund = read("/v1/refunds/" + source, {})
            if (refund.get("object") != "refund" or refund.get("id") != source
                    or refund.get("livemode") is not True or refund.get("status") != "succeeded"
                    or refund.get("balance_transaction") != row["id"]
                    or refund.get("currency") != "usd" or refund.get("amount") != -row["amount"]
                    or not is_id(refund.get("charge"), "ch_")):
                raise ValueError("Stripe refund did not match the live balance record")
            charge_id = refund["charge"]
        elif row["type"] in {"charge", "payment"} and row["amount"] == 100 and is_id(source, "ch_"):
            candidate_count += 1
            charge_id = source
        else:
            continue

        charge = read("/v1/charges/" + charge_id, {})
        if (charge.get("object") != "charge" or charge.get("id") != charge_id
                or charge.get("livemode") is not True or charge.get("paid") is not True
                or charge.get("captured") is not True or charge.get("currency") != "usd"
                or (not is_refund and charge.get("balance_transaction") != row["id"])):
            raise ValueError("Stripe charge did not match the live balance record")
        intent = charge.get("payment_intent")
        if charge.get("amount_captured") != 100 or not is_id(intent, "pi_"):
            continue
        session = single(read("/v1/checkout/sessions", {"payment_intent": intent, "limit": 2}))
        if not session:
            continue
        session_id = session.get("id")
        if (session.get("object") != "checkout.session" or not is_id(session_id, "cs_live_")
                or session.get("livemode") is not True or session.get("payment_intent") != intent
                or session.get("payment_status") != "paid" or session.get("status") != "complete"
                or session.get("mode") != "payment" or session.get("currency") != "usd"
                or session.get("amount_total") != 100):
            raise ValueError("Stripe Checkout Session did not match the live capture")
        line = single(read("/v1/checkout/sessions/" + session_id + "/line_items", {"limit": 2}))
        price = line.get("price")
        if not isinstance(price, dict) or price.get("id") != price_id:
            continue
        if (price.get("product") != product_id or price.get("livemode") is not True
                or price.get("currency") != "usd" or price.get("unit_amount") != 100
                or line.get("quantity") != 1 or line.get("amount_total") != 100):
            raise ValueError("Trading IQ line item did not match the approved catalog item")
        matches.append({"balance_transaction_id": row["id"], "provider_transaction_id": source,
                        "charge_id": charge_id, "product_stream": "trading_iq",
                        "type": "refund" if is_refund else "revenue", "livemode": True})

    return {"checkout_matches": matches, "candidate_count": candidate_count,
            "provider_reads": reads, "trading_iq_product_coverage_verified": False}


def _invoice_date(value):
    if not isinstance(value, str):
        raise ValueError("Expense dates must be ISO calendar dates")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Expense dates must be ISO calendar dates")
    return parsed


def reconcile_invoice_observations(records, *, start, end):
    """Deduplicate invoices and separate cash dates from service periods.

    Inputs are reviewed invoice metadata, not PDFs or signatures. Accept no
    receipt-only rows, credit notes, partial-payment assumptions, or currency
    conversions. Cross-window amounts are listed, never allocated implicitly.
    """
    first, last = _invoice_date(start), _invoice_date(end)
    if first > last or not isinstance(records, list) or len(records) > 10000:
        raise ValueError("Invalid expense window or invoice inventory")
    allowed = {"vendor", "invoice_id", "currency", "amount_minor", "service_start",
               "service_end", "issued_on", "paid_on"}
    canonical = {}
    for row in records:
        if not isinstance(row, dict) or set(row) - allowed:
            raise ValueError("Invalid invoice fields")
        vendor, invoice_id = row.get("vendor"), row.get("invoice_id")
        if not isinstance(vendor, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", vendor):
            raise ValueError("Invalid invoice vendor")
        if not isinstance(invoice_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", invoice_id):
            raise ValueError("Invalid invoice identity")
        currency, amount = row.get("currency"), row.get("amount_minor")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("Invalid invoice currency")
        if type(amount) is not int or not 0 <= amount <= 10**14:
            raise ValueError("Invalid invoice amount")
        service_start, service_end = _invoice_date(row.get("service_start")), _invoice_date(row.get("service_end"))
        issued = _invoice_date(row["issued_on"]) if row.get("issued_on") is not None else None
        paid = _invoice_date(row["paid_on"]) if row.get("paid_on") is not None else None
        if service_start > service_end:
            raise ValueError("Contradictory invoice dates")
        key = vendor, invoice_id.casefold()
        normalized = (currency, amount, service_start, service_end)
        previous = canonical.get(key)
        if previous:
            prior, prior_issued, prior_paid = previous
            if (prior != normalized or (paid and prior_paid and paid != prior_paid)
                    or (issued and prior_issued and issued != prior_issued)):
                raise ValueError("Conflicting invoice evidence")
            issued, paid = issued or prior_issued, paid or prior_paid
        if paid is not None and issued is not None and paid < issued:
            raise ValueError("Contradictory invoice dates")
        canonical[key] = (normalized, issued, paid)

    service, cash, unallocated, rows = {}, {}, [], []
    for (vendor, invoice_id), ((currency, amount, since, until), issued, paid) in sorted(canonical.items()):
        if first <= since <= until <= last:
            service[currency] = service.get(currency, 0) + amount
            status = "within_window"
        elif since <= last and until >= first:
            unallocated.append({"vendor": vendor, "invoice_id": invoice_id})
            status = "overlaps_unallocated"
        else:
            status = "outside_window"
        if paid and first <= paid <= last:
            cash[currency] = cash.get(currency, 0) + amount
        rows.append({"vendor": vendor, "invoice_id": invoice_id, "currency": currency,
                     "amount_minor": amount, "service_start": since.isoformat(), "service_end": until.isoformat(),
                     "issued_on": issued.isoformat() if issued else None, "paid_on": paid.isoformat() if paid else None,
                     "service_window_status": status})
    return {"verification_status": "PROVISIONAL", "costs_complete": False,
            "in_window_service_observed_minor": service, "in_window_cash_observed_minor": cash,
            "unallocated_overlap": unallocated, "invoices": rows}


def collect_google_ads(search, *, customer_id, start, end, reporting_timezone):
    """Read account-level daily ad spend, without billing or campaign writes.

    This is serving cost, not a settled invoice. Keep raw micros, missing days,
    and source scope explicit for independent reconciliation.
    """
    _window(start, end, reporting_timezone)
    first, last = _invoice_date(start), _invoice_date(end)
    days = (last - first).days + 1
    if not isinstance(customer_id, str) or not re.fullmatch(r"[0-9]{10}", customer_id):
        raise ValueError("Invalid Google Ads customer")
    if days > 93:
        raise ValueError("Google Ads report window exceeds 93 days")

    resource = "customers/" + customer_id
    metadata = search({
        "query": "SELECT customer.id, customer.currency_code, customer.time_zone, "
                 "customer.manager FROM customer LIMIT 2",
    })
    rows = metadata.get("results") if isinstance(metadata, dict) else None
    if not isinstance(rows, list) or len(rows) != 1 or metadata.get("nextPageToken"):
        raise ValueError("Google Ads customer identity unavailable")
    account = rows[0].get("customer") if isinstance(rows[0], dict) else None
    currency = account.get("currencyCode") if isinstance(account, dict) else None
    if (not isinstance(account, dict) or account.get("id") != customer_id
            or account.get("timeZone") != reporting_timezone
            or account.get("manager", False) is not False
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)):
        raise ValueError("Google Ads account scope, currency or timezone not verified")

    # GAQL does not bind date parameters. Substitute only re-serialized dates
    # parsed above, not raw flags or provider values; all field names are fixed.
    read_daily = Template(
        "SELECT customer.id, segments.date, metrics.cost_micros FROM customer "
        "WHERE segments.date BETWEEN '$first' AND '$last' ORDER BY segments.date"
    )
    query = read_daily.substitute(first=first.isoformat(), last=last.isoformat())
    daily = {}
    tokens = set()
    body = {"query": query}
    for _ in range(10):
        page = search(body)
        if not isinstance(page, dict):
            raise ValueError("Invalid Google Ads report")
        batch = page.get("results", [])
        if not isinstance(batch, list):
            raise ValueError("Invalid Google Ads rows")
        for row in batch:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(key), dict) for key in ("customer", "segments", "metrics")
            ):
                raise ValueError("Invalid Google Ads row")
            when = _invoice_date(row["segments"].get("date"))
            value = row["metrics"].get("costMicros")
            if (row["customer"].get("id") != customer_id or not first <= when <= last
                    or not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,19}", value)
                    or int(value) > 2**63 - 1):
                raise ValueError("Invalid Google Ads cost or scope")
            micros = int(value)
            if when in daily and daily[when] != micros:
                raise ValueError("Conflicting Google Ads daily totals")
            daily[when] = micros
        token = page.get("nextPageToken")
        if token is None:
            break
        if not isinstance(token, str) or not token or len(token) > 4096 or token in tokens:
            raise ValueError("Incomplete Google Ads pagination")
        tokens.add(token)
        body = {"query": query, "pageToken": token}
    else:
        raise ValueError("Google Ads page limit exceeded")

    return {
        "verification_status": "PROVISIONAL", "costs_complete": False,
        "customer_resource": resource, "currency": currency,
        "reporting_timezone": reporting_timezone, "start": start, "end": end,
        "observed_cost_micros": sum(daily.values()) if daily else None,
        "days_with_evidence": len(daily), "days_without_rows": days - len(daily),
        "rows": [
            {"date": when.isoformat(), "cost_micros": micros}
            for when, micros in sorted(daily.items())
        ],
        "basis": "serving_cost_not_settled_invoice",
    }
