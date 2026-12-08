#!/usr/bin/env python3
"""Read-only Stripe customer/payment reconciliation; prints an aggregate JSON report.

Run as ``python -m scripts.stripe_customer_reconciliation_readonly --account-id acct_...``.
Inject a restricted read-only key through NIJA_STRIPE_RECON_READ_KEY (``rk_live_`` for
live, ``rk_test_``/``sk_test_`` with --test-mode) and a private salt through
NIJA_STRIPE_RECON_SALT. Only allowlisted GET paths are reachable; no names, emails or raw
identifiers are printed, and nothing is created, retried or modified.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse

from scripts.collect_website_profit_sources import _request
from stripe_customer_reconciliation import RESOURCES, collect, reconcile

ALLOWED_PATHS = {"/v1/account", *(path for path, _ in RESOURCES.values())}
# Basil (2025-03-31) moved invoice subscription, charge and line price fields; pin the shape parsed here.
STRIPE_API_VERSION = "2024-06-20"


def main(argv: list[str] | None = None) -> int:
    """Collect and reconcile; print nothing but a failure category on any error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--test-mode", action="store_true")
    parser.add_argument("--product-names", help="JSON object mapping prod_ IDs to product labels")
    args = parser.parse_args(argv)
    key = os.environ.get("NIJA_STRIPE_RECON_READ_KEY", "").strip()
    salt = os.environ.get("NIJA_STRIPE_RECON_SALT", "").strip()
    prefixes = ("rk_test_", "sk_test_") if args.test_mode else ("rk_live_",)
    if not key.startswith(prefixes) or len(salt) < 16:
        sys.stderr.write("Inject a restricted read-only key for the selected mode and a private salt.\n")
        return 2

    def get(path: str, query: dict) -> dict:
        if path not in ALLOWED_PATHS:
            raise ValueError("Unsupported read path")
        suffix = "?" + urllib.parse.urlencode(query) if query else ""
        return _request("https://api.stripe.com" + path + suffix, key,
                        provider_headers={"Stripe-Version": STRIPE_API_VERSION})

    try:
        names = json.loads(args.product_names) if args.product_names else {}
        if not isinstance(names, dict):
            raise ValueError("invalid_product_names")
        snapshot = collect(get, expected_account_id=args.account_id, livemode=not args.test_mode)
        report = reconcile(snapshot, salt=salt, product_names=names)
    except ValueError as exc:
        sys.stderr.write("Reconciliation failed: " + str(exc).split(";")[0][:80] + "\n")
        return 1
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
