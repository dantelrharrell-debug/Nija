#!/usr/bin/env python3
"""Read GA4, Stripe and optional Google Ads into a PRIVATE provisional reconciliation candidate.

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
    collect_ga4, collect_google_ads, collect_stripe, collect_trading_iq_candidates, reconcile_invoice_observations,
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Never forward authorization to a redirect destination."""
        return None


def _request(
    url: str, token: str, body: dict | None = None, *, provider_headers: dict | None = None,
) -> dict:
    payload = None if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=payload, method="GET" if body is None else "POST",
        headers={**(provider_headers or {}), "Authorization": "Bearer " + token,
                 "Accept": "application/json", "Content-Type": "application/json"},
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expenses-only", action="store_true", help="Normalize invoices without network access")
    mode.add_argument("--google-ads-only", action="store_true", help="Collect Google Ads without GA4 or Stripe")
    parser.add_argument("--google-ads-customer-id", help="Approved 10-digit Google Ads customer ID")
    args = parser.parse_args(argv)
    google_token = os.environ.get("NIJA_PROFIT_GA4_ACCESS_TOKEN", "").strip()
    stripe_key = os.environ.get("NIJA_PROFIT_STRIPE_READ_KEY", "").strip()
    if args.expenses_only and args.expense_invoices is None:
        parser.error("--expenses-only requires --expense-invoices")
    use_ga4_stripe = not (args.expenses_only or args.google_ads_only)
    if args.expenses_only and args.google_ads_customer_id:
        parser.error("--expenses-only does not permit provider requests")
    if args.google_ads_only and not args.google_ads_customer_id:
        parser.error("--google-ads-only requires --google-ads-customer-id")
    ads_token = os.environ.get("NIJA_PROFIT_GOOGLE_ADS_ACCESS_TOKEN", "").strip()
    ads_dev_token = os.environ.get("NIJA_PROFIT_GOOGLE_ADS_DEVELOPER_TOKEN", "").strip()
    ads_version = os.environ.get("NIJA_PROFIT_GOOGLE_ADS_API_VERSION", "").strip()
    ads_manager = os.environ.get("NIJA_PROFIT_GOOGLE_ADS_LOGIN_CUSTOMER_ID", "").strip()
    if args.google_ads_customer_id and (
        not re.fullmatch(r"[0-9]{10}", args.google_ads_customer_id)
        or not ads_token or not ads_dev_token or not re.fullmatch(r"v[1-9][0-9]", ads_version)
        or (ads_manager and not re.fullmatch(r"[0-9]{10}", ads_manager))
    ):
        sys.stderr.write("Google Ads requires an approved customer and pre-authorized reporting credentials.\n")
        return 2
    if use_ga4_stripe and not (args.property_id and args.account_id):
        parser.error("--property-id and --account-id are required for provider collection")
    if use_ga4_stripe and (not google_token or not stripe_key.startswith("rk_live_")):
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

    def ads_search(body: dict) -> dict:
        headers = {"developer-token": ads_dev_token}
        if ads_manager:
            headers["login-customer-id"] = ads_manager
        url = ("https://googleads.googleapis.com/" + ads_version + "/customers/"
               + args.google_ads_customer_id + "/googleAds:search")
        return _request(url, ads_token, body, provider_headers=headers)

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
        visitors = collect_ga4(report, property_id=args.property_id, **window) if use_ga4_stripe else None
        ledger = collect_stripe(get, expected_account_id=args.account_id, **window) if use_ga4_stripe else None
        google_ads = (
            collect_google_ads(ads_search, customer_id=args.google_ads_customer_id, **window)
            if args.google_ads_customer_id else None
        )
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
            "invoice_observations": costs, "google_ads_observations": google_ads,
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
