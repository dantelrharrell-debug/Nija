"""Unavailable is never zero, and PMF is never declared without every verified target."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from analytics.pmf_scorecard import Evidence, TARGETS, retention_rate, scorecard

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def full(**overrides):
    values = {
        "qualified_prospects": Evidence(120, "crm", True),
        "completed_customer_interviews": Evidence(20, "interviews", True),
        "verified_paying_customers": Evidence(10, "stripe_reconciliation", True),
        "retention_30_day": Evidence("0.75", "retention_30d", True, 12),
        "very_disappointed_share": Evidence("0.41", "feedback", True, 30),
        "net_operating_profit_per_verified_visitor_usd": Evidence("1.02", "net_profit_report", True),
    }
    values.update(overrides)
    return values


def test_no_evidence_is_unavailable_not_zero():
    card = scorecard({}, as_of=NOW)
    assert card["targets_met"] == 0
    assert card["unavailable"] == sorted(TARGETS)
    assert all(row["value"] is None for row in card["metrics"])
    assert card["product_market_fit_established"] is False


def test_genuine_zero_is_reported_as_below_target():
    card = scorecard({"verified_paying_customers": Evidence(0, "stripe_reconciliation", True)}, as_of=NOW)
    row = next(r for r in card["metrics"] if r["metric"] == "verified_paying_customers")
    assert row == {"metric": "verified_paying_customers", "target": "10", "value": "0",
                   "source": "stripe_reconciliation", "status": "below_target"}


def test_unverified_evidence_does_not_count():
    card = scorecard(full(verified_paying_customers=Evidence(50, "active_subscriptions", False)), as_of=NOW)
    assert "verified_paying_customers" in card["unavailable"]
    assert card["product_market_fit_established"] is False


def test_all_targets_met_on_verified_evidence_establishes_pmf():
    card = scorecard(full(), as_of=NOW)
    assert card["targets_met"] == 6 and card["product_market_fit_established"] is True


@pytest.mark.parametrize("override", [
    {"retention_30_day": Evidence("0.90", "retention_30d", True, 3)},
    {"very_disappointed_share": Evidence("0.80", "feedback", True, 2)},
    {"net_operating_profit_per_verified_visitor_usd": Evidence("0.99", "net_profit_report", True)},
])
def test_small_samples_or_one_missed_target_block_pmf(override):
    assert scorecard(full(**override), as_of=NOW)["product_market_fit_established"] is False


def test_invalid_inputs_fail_closed():
    with pytest.raises(ValueError):
        scorecard({"revenue": Evidence(1, "x", True)})
    with pytest.raises(ValueError):
        scorecard({"qualified_prospects": Evidence("1.5", "crm", True)})
    with pytest.raises(ValueError):
        scorecard({"qualified_prospects": Evidence("NaN", "crm", True)})


def test_retention_excludes_immature_customers_and_counts_churn():
    day = timedelta(days=1)
    customers = [
        {"customer_ref": "cus_a", "first_paid_at": NOW - 40 * day, "ended_at": None},
        {"customer_ref": "cus_b", "first_paid_at": NOW - 40 * day, "ended_at": NOW - 20 * day},
        {"customer_ref": "cus_c", "first_paid_at": NOW - 35 * day, "ended_at": NOW - 1 * day},
        {"customer_ref": "cus_d", "first_paid_at": NOW - 10 * day, "ended_at": None},
    ]
    evidence = retention_rate(customers, days=30, as_of=NOW)
    assert evidence.sample_size == 3 and evidence.value == Decimal(2) / Decimal(3)
    assert retention_rate(customers, days=90, as_of=NOW) is None
    with pytest.raises(ValueError):
        retention_rate(customers + [customers[0]], days=30, as_of=NOW)
