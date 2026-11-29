#!/usr/bin/env python3
"""Read GA4 and Stripe into a PRIVATE provisional reconciliation candidate.

Run from the repository root using `python -m scripts.collect_website_profit_sources`.
Credentials are injected through the environment, never command arguments.
This utility does not sign evidence, deploy, or modify any provider resource.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from website_profit_sources import (
    collect_ga4, collect_stripe, collect_trading_iq_candidates, reconcile_invoice_observations,
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Never forward authorization to a redirect destination."""
        return None


def _request(url: str, token: str, body: dict | None = None) -> dict:
    payload = None if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=payload, method="GET" if body is None else "POST",
        headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=30) as response:
            raw = response.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError("Provider response too large")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Invalid provider response")
        return result
    except (OSError, ValueError, urllib.error.URLError):
        # Do not include response bodies, request headers, or credential values.
        raise ValueError("Provider read failed; no completed candidate produced") from None


def main(argv: list[str] | None = None) -> int:
    """Collect a matching date window; print no candidate on any failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("property-id", "account-id", "start", "end", "timezone"):
        parser.add_argument("--" + name, required=name not in {"property-id", "account-id"})
    parser.add_argument("--expense-invoices", type=Path, help="Private reviewed invoice metadata JSON file")
    parser.add_argument("--expenses-only", action="store_true", help="Normalize invoices without network access")
    args = parser.parse_args(argv)
    google_token = os.environ.get("NIJA_PROFIT_GA4_ACCESS_TOKEN", "").strip()
    stripe_key = os.environ.get("NIJA_PROFIT_STRIPE_READ_KEY", "").strip()
    if args.expenses_only and args.expense_invoices is None:
        parser.error("--expenses-only requires --expense-invoices")
    if not args.expenses_only and not (args.property_id and args.account_id):
        parser.error("--property-id and --account-id are required for provider collection")
    if not args.expenses_only and (not google_token or not stripe_key.startswith("rk_live_")):
        sys.stderr.write("Inject GA4 read-only access and a Stripe live restricted read-only key securely.\n")
        return 2

    def report(resource: str, body: dict) -> dict:
        return _request("https://analyticsdata.googleapis.com/v1beta/" + resource + ":runReport", google_token, body)

    def get(path: str, query: dict) -> dict:
        if path not in {"/v1/account", "/v1/balance_transactions", "/v1/checkout/sessions"} and not re.fullmatch(
            r"/v1/(?:(?:charges/ch_|refunds/re_)[A-Za-z0-9]{1,200}|checkout/sessions/cs_live_[A-Za-z0-9]{1,200}/line_items)",
            path,
        ):
            raise ValueError("Unsupported read path")
        suffix = "?" + urllib.parse.urlencode(query) if query else ""
        return _request("https://api.stripe.com" + path + suffix, stripe_key)

    try:
        window = dict(start=args.start, end=args.end, reporting_timezone=args.timezone)
        ZoneInfo(args.timezone)
        costs = None
        if args.expense_invoices is not None:
            with args.expense_invoices.open("rb") as source:
                data = source.read(4_000_001)
            if len(data) > 4_000_000:
                raise ValueError("Invoice inventory too large")
            costs = reconcile_invoice_observations(json.loads(data), start=args.start, end=args.end)
        visitors = None if args.expenses_only else collect_ga4(report, property_id=args.property_id, **window)
        ledger = None if args.expenses_only else collect_stripe(get, expected_account_id=args.account_id, **window)
        price_id = os.environ.get("NIJA_PROFIT_TIQ_STRIPE_PRICE_ID", "").strip()
        product_id = os.environ.get("NIJA_PROFIT_TIQ_STRIPE_PRODUCT_ID", "").strip()
        trading_iq = (
            collect_trading_iq_candidates(get, ledger, price_id=price_id, product_id=product_id)
            if ledger is not None and (price_id or product_id) else None
        )
        candidate = {
            "schema": "nija-profit-source-observations-v1",
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "verification_status": "PROVISIONAL", "ga4": visitors, "stripe": ledger, "trading_iq": trading_iq,
            "invoice_observations": costs,
            "window": window,
            "costs_complete": False, "revenue_complete": False,
            "net_profit_usd": None, "net_profit_per_visitor_usd": None,
            "remaining": ["property/hostname coverage and consent review", "payment mode and product attribution",
                          "Shopify and other revenue sources", "refund/dispute and fee reconciliation",
                          "all attributable expenses", "independent finance reconciliation and signing"],
        }
        print(json.dumps(candidate, allow_nan=False, indent=2))
        return 0
    except Exception:
        # Provider and parser exceptions may contain private response content.
        sys.stderr.write("Source collection incomplete. No financial certification or candidate produced.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
