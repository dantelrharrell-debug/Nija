"""Fail-closed, read-only NIJA website profit reporting API.

Evidence is prepared and signed by a *separate trusted reconciliation process*
and placed in restricted server storage. This module cannot accept visitor
events, purchases, expenses, certification flags or signatures over HTTP.
Nothing in this module changes checkout, subscriptions, or trading authority.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, jsonify, request

from website_net_profit import COST_CATEGORIES, net_profit_report
from website_revenue_attribution import REVENUE_SOURCES

_PERIOD = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
_MAX_BYTES = 8 * 1024 * 1024
_ROUTE = "/api/admin/website-profit"
_REPORTING_TIMEZONES = frozenset({"UTC", "America/Los_Angeles"})


def _canonical(data: dict[str, Any]) -> bytes:
    """Stable, unambiguous encoding for a server-side reconciliation signature."""
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def sign_evidence(data: dict[str, Any], key: str) -> str:
    """Used only by an independent, authenticated finance importer.

    No signing functionality is exposed via the web API.
    """
    unsigned = {k: v for k, v in data.items() if k != "signature"}
    return hmac.new(key.encode("utf-8"), _canonical(unsigned), hashlib.sha256).hexdigest()


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A signed financial field must appear exactly once in the stored JSON."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate evidence field")
        result[key] = value
    return result


def _load_signed_evidence(period: str, folder: str, signing_key: str) -> dict[str, Any] | None:
    if not _PERIOD.fullmatch(period):
        return None
    # Read from the opened file, not from metadata on a previously checked path.
    # Linux (the service runtime) supports descriptor-relative, no-follow opens.
    try:
        root = Path(folder).expanduser()
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            descriptor = os.open(
                period + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
            with os.fdopen(descriptor, "rb") as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_BYTES:
                    return None
                raw = stream.read(_MAX_BYTES + 1)
        finally:
            os.close(directory)
        if len(raw) > _MAX_BYTES:
            return None
        envelope = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (OSError, UnicodeError, ValueError, RecursionError, AttributeError, NotImplementedError):
        return None
    if not isinstance(envelope, dict):
        return None
    provided = envelope.get("signature")
    if not isinstance(provided, str) or re.fullmatch(r"[0-9a-f]{64}", provided) is None:
        return None
    try:
        expected = sign_evidence(envelope, signing_key)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    if not hmac.compare_digest(provided, expected):
        return None
    if envelope.get("reporting_period") != period:
        return None
    if not isinstance(envelope.get("revenue_events"), list):
        return None
    if not isinstance(envelope.get("cost_events"), list):
        return None
    if len(envelope["revenue_events"]) + len(envelope["cost_events"]) > 150000:
        return None
    return envelope


def _reporting_window(period: str, zone: ZoneInfo) -> tuple[dict[str, str], datetime]:
    """Calculate one half-open month from local midnights, including DST."""
    year, month = map(int, period.split("-"))
    start = datetime(year, month, 1, tzinfo=zone).astimezone(timezone.utc)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=zone).astimezone(timezone.utc)
    return {
        "timezone": zone.key,
        "start_utc": start.isoformat().replace("+00:00", "Z"),
        "end_utc": end.isoformat().replace("+00:00", "Z"),
    }, end


def _source_windows_match(
    evidence: dict[str, Any], window: dict[str, str], *, verified_leads: bool
) -> bool:
    reconciliation = evidence.get("reconciliation")
    sources = reconciliation.get("source_windows") if isinstance(reconciliation, dict) else None
    # Legacy envelopes are UTC-only. Partial new metadata is never interpreted as legacy.
    if "reporting_window" not in evidence:
        return window["timezone"] == "UTC" and (
            not isinstance(reconciliation, dict) or "source_windows" not in reconciliation
        )
    if evidence["reporting_window"] != window or not isinstance(sources, dict):
        return False
    expected = {"analytics", "bank", "revenue_sources", "cost_categories"}
    if verified_leads or "qualified_leads" in sources:
        expected.add("qualified_leads")
    return (
        set(sources) == expected
        and sources.get("analytics") == window and sources.get("bank") == window
        and ("qualified_leads" not in expected or sources.get("qualified_leads") == window)
        and sources.get("revenue_sources") == dict.fromkeys(REVENUE_SOURCES, window)
        and sources.get("cost_categories") == dict.fromkeys(COST_CATEGORIES, window)
    )


def _reconciliation_is_complete(
    evidence: dict[str, Any], month_close: datetime, now: datetime
) -> bool:
    """Require explicit signed coverage for each source and the bank close."""
    reconciliation = evidence.get("reconciliation")
    if not isinstance(reconciliation, dict):
        return False
    accounting_basis = reconciliation.get("accounting_basis")
    revenue_sources = reconciliation.get("revenue_sources")
    cost_categories = reconciliation.get("cost_categories")
    if (
        not isinstance(accounting_basis, str)
        or accounting_basis not in {"cash", "accrual"}
        or reconciliation.get("bank_reconciled") is not True
        or not isinstance(revenue_sources, dict)
        or set(revenue_sources) != REVENUE_SOURCES
        or not all(value is True for value in revenue_sources.values())
        or not isinstance(cost_categories, dict)
        or set(cost_categories) != COST_CATEGORIES
        or not all(value is True for value in cost_categories.values())
    ):
        return False

    reconciled_at = evidence.get("reconciled_at")
    if not isinstance(reconciled_at, str) or not reconciled_at:
        return False
    try:
        reconciled = datetime.fromisoformat(reconciled_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if reconciled.utcoffset() is None:
        return False

    try:
        reconciled = reconciled.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return False
    return month_close <= reconciled <= now


def create_profit_blueprint() -> Blueprint:
    """Register an optional admin-only aggregate GET endpoint on billing API."""
    blueprint = Blueprint("website_profit_reporting", __name__)

    @blueprint.get(_ROUTE)
    def get_website_profit():
        dashboard_key = os.getenv("NIJA_PROFIT_DASHBOARD_TOKEN", "").strip()
        signing_key = os.getenv("NIJA_PROFIT_EVIDENCE_HMAC_KEY", "").strip()
        folder = os.getenv("NIJA_PROFIT_EVIDENCE_DIR", "").strip()
        # Unprovisioned deployment is explicitly NOT an enabled dashboard.
        if (
            min(len(dashboard_key), len(signing_key)) < 32
            or not dashboard_key.isascii()
            or not signing_key.isascii()
            or not folder
            or hmac.compare_digest(dashboard_key, signing_key)
        ):
            response = jsonify({"status": "unavailable", "reason": "profit_reporting_not_configured"})
            response.headers["Cache-Control"] = "no-store"
            return response, 503

        header = request.headers.get("Authorization", "")
        parts = header.split(" ")
        if (
            len(parts) != 2
            or parts[0].lower() != "bearer"
            or not parts[1].isascii()
            or not hmac.compare_digest(parts[1], dashboard_key)
        ):
            response = jsonify({"error": "administrator_authorization_required"})
            response.headers["Cache-Control"] = "no-store"
            return response, 401

        period = request.args.get("period", "")
        if not isinstance(period, str) or not _PERIOD.fullmatch(period):
            response = jsonify({"error": "valid_reporting_period_required", "format": "YYYY-MM"})
            response.headers["Cache-Control"] = "no-store"
            return response, 400

        zone_name = os.getenv("NIJA_PROFIT_REPORTING_TIMEZONE", "UTC").strip()
        try:
            if zone_name not in _REPORTING_TIMEZONES:
                raise ValueError
            zone = ZoneInfo(zone_name)
        except (ValueError, ZoneInfoNotFoundError):
            response = jsonify({"status": "unavailable", "reason": "profit_reporting_timezone_invalid"})
            response.headers["Cache-Control"] = "no-store"
            return response, 503
        try:
            window, month_close = _reporting_window(period, zone)
        except (ValueError, OverflowError):
            response = jsonify({"error": "valid_reporting_period_required", "format": "YYYY-MM"})
            response.headers["Cache-Control"] = "no-store"
            return response, 400

        evidence = _load_signed_evidence(period, folder, signing_key)
        if evidence is None:
            response = jsonify({
                "reporting_period": period,
                "status": "unverified",
                "verification_status": "UNVERIFIED",
                "reason": "signed_reconciliation_evidence_not_available",
                "unique_visitors": None,
                "unique_qualified_leads": None,
                "gross_collected_revenue_usd": None,
                "refunds_usd": None,
                "trading_iq_net_revenue_usd": None,
                "net_verified_revenue_usd": None,
                "verified_costs_usd": None,
                "processor_fees_usd": None,
                "operating_acquisition_costs_usd": None,
                "net_profit_usd": None,
                "net_profit_per_visitor_usd": None,
                "net_profit_per_qualified_lead_usd": None,
                "visitor_target_met": None,
                "target_usd_per_visitor": "1.00",
            })
            response.headers["Cache-Control"] = "no-store"
            return response, 200

        certifications = evidence.get("certification", {})
        if not isinstance(certifications, dict):
            certifications = {}
        # In addition to signing, independent analytics, provider receipts,
        # refunds and all cost allocations must each be explicitly approved.
        verified_visitors = (
            certifications.get("visitor_counts_verified") is True
            and certifications.get("analytics_consent_verified") is True
        )
        verified_revenue = certifications.get("provider_revenue_verified") is True
        verified_expenses = certifications.get("all_costs_verified") is True
        verified_leads = certifications.get("qualified_leads_verified") is True
        if not _source_windows_match(evidence, window, verified_leads=verified_leads):
            response = jsonify({
                "status": "unverified",
                "verification_status": "UNVERIFIED",
                "reason": "signed_reporting_scope_unverified",
                "trading_iq_net_revenue_usd": None,
                "reporting_period": period,
                "reporting_window": window,
                "unique_visitors": None,
                "unique_qualified_leads": None,
                "net_profit_usd": None,
                "net_profit_per_visitor_usd": None,
                "visitor_target_met": None,
            })
            response.headers["Cache-Control"] = "no-store, private"
            return response, 200
        aggregates = evidence.get("aggregate_counts")
        if aggregates is not None and not isinstance(aggregates, dict):
            response = jsonify({"status": "invalid_evidence", "reporting_period": period})
            response.headers["Cache-Control"] = "no-store"
            return response, 503
        if aggregates is None:
            aggregates = {}
        now = datetime.now(timezone.utc)
        period_closed = month_close <= now
        reconciliation_complete = period_closed and _reconciliation_is_complete(
            evidence, month_close, now
        )
        revenue_complete = (
            reconciliation_complete and verified_visitors and verified_revenue
            and evidence.get("revenue_complete") is True
        )
        costs_complete = (
            reconciliation_complete and verified_expenses
            and evidence.get("costs_complete") is True
        )
        try:
            result = net_profit_report(
                evidence["revenue_events"],
                evidence["cost_events"],
                reporting_period=period,
                revenue_complete=revenue_complete,
                costs_complete=costs_complete,
                certified_unique_visitors=aggregates.get("unique_visitors") if verified_visitors else None,
                certified_qualified_leads=aggregates.get("unique_qualified_leads") if verified_leads else None,
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            response = jsonify({"status": "invalid_evidence", "reporting_period": period})
            response.headers["Cache-Control"] = "no-store"
            return response, 503

        trading_iq_observed = result.pop("trading_iq_attributed_net_usd")
        trading_iq_verified = (
            result["revenue_evidence_complete"]
            and certifications.get("trading_iq_product_coverage_verified") is True
        )
        result["trading_iq_net_revenue_usd"] = trading_iq_observed if trading_iq_verified else None

        if not period_closed:
            result["status"] = "reporting_period_open"
        elif verified_visitors and result["unique_visitors"] == 0:
            result["status"] = "no_verified_visitors"
            result["net_profit_usd"] = None
            result["net_profit_per_visitor_usd"] = None
            result["net_profit_per_qualified_lead_usd"] = None
            result["visitor_target_met"] = None

        if not verified_leads:
            # Do not claim a per-lead profit ratio for unverified CRM evidence.
            result["unique_qualified_leads"] = None
            result["net_profit_per_qualified_lead_usd"] = None
            result["revenue_per_qualified_lead_usd"] = None
            result["qualified_lead_count_source"] = "unverified"
        if not verified_visitors:
            result["unique_visitors"] = None
            result["visitor_target_met"] = None
            result["net_profit_per_visitor_usd"] = None
            result["revenue_per_visitor_usd"] = None
            result["visitor_count_source"] = "unverified"

        if not period_closed:
            verification_status = "PARTIAL"
        elif not verified_visitors or result["unique_visitors"] == 0:
            verification_status = "UNVERIFIED"
        elif result["net_profit_usd"] is None:
            verification_status = "PARTIAL"
        else:
            verification_status = "VERIFIED"

        result["reporting_window"] = window
        result["verification_status"] = verification_status
        result["reconciliation_freshness"] = evidence.get("reconciled_at")
        result["target_usd_per_visitor"] = "1.00"
        result["source_status"] = {
            "visitor_counts_verified": verified_visitors,
            "analytics_consent_verified": (
                certifications.get("analytics_consent_verified") is True
            ),
            "provider_revenue_verified": verified_revenue,
            "trading_iq_product_coverage_verified": trading_iq_verified,
            "all_costs_verified": verified_expenses,
            "qualified_leads_verified": verified_leads,
            "revenue_evidence_complete": result["revenue_evidence_complete"],
            "cost_evidence_complete": result["cost_evidence_complete"],
            "reconciliation_complete": reconciliation_complete,
            "reporting_period_closed": period_closed,
        }
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return blueprint
