"""Product-Market Fit validation scorecard over independently verified evidence.

Every metric is reported as one of: ``unavailable`` (no verified evidence, which is
never shown as zero), ``insufficient_sample``, ``below_target`` or ``met``. The
scorecard never declares Product-Market Fit unless every target is met on verified
evidence. Inputs must come from server-side reconciliation, not browser events.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Mapping, Optional

TARGETS = {
    "qualified_prospects": 100,
    "completed_customer_interviews": 20,
    "verified_paying_customers": 10,
    "retention_30_day": Decimal("0.70"),
    "very_disappointed_share": Decimal("0.40"),
    "net_operating_profit_per_verified_visitor_usd": Decimal("1.00"),
}
MIN_RETENTION_COHORT = 5


@dataclass(frozen=True)
class Evidence:
    """A verified measurement and where it came from; ``verified`` must be set by reconciliation."""

    value: object
    source: str
    verified: bool
    sample_size: Optional[int] = None


def _decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("invalid_metric_value") from None
    if not result.is_finite():
        raise ValueError("invalid_metric_value")
    return result


def _metric(name: str, evidence: Optional[Evidence], minimum_sample: int = 0) -> dict:
    target = TARGETS[name]
    row = {"metric": name, "target": str(target), "value": None, "source": None, "status": "unavailable"}
    if evidence is None or evidence.verified is not True or evidence.value is None:
        return row
    value = _decimal(evidence.value)
    if isinstance(target, int) and (value != value.to_integral_value() or value < 0):
        raise ValueError("count_metrics_must_be_nonnegative_integers")
    row.update(value=str(value), source=evidence.source)
    if minimum_sample and (evidence.sample_size is None or evidence.sample_size < minimum_sample):
        row["status"] = "insufficient_sample"
    else:
        row["status"] = "met" if value >= target else "below_target"
    return row


def retention_rate(customers: Iterable[Mapping], *, days: int, as_of: datetime) -> Optional[Evidence]:
    """Share of paying customers still active ``days`` after their first verified payment.

    Each customer needs ``customer_ref``, ``first_paid_at`` (aware datetime) and
    ``ended_at`` (aware datetime or None while active). Customers whose window has not
    yet elapsed are excluded; an empty eligible cohort is unavailable, not 0%.
    """
    if days not in (30, 60, 90) or as_of.tzinfo is None:
        raise ValueError("invalid_retention_window")
    seen, eligible, retained = set(), 0, 0
    for row in customers:
        ref, start, end = row.get("customer_ref"), row.get("first_paid_at"), row.get("ended_at")
        if not isinstance(ref, str) or not ref or ref in seen:
            raise ValueError("duplicate_or_missing_customer_ref")
        seen.add(ref)
        if not isinstance(start, datetime) or start.tzinfo is None or (
                end is not None and (not isinstance(end, datetime) or end.tzinfo is None or end < start)):
            raise ValueError("invalid_retention_dates")
        if start + timedelta(days=days) > as_of:
            continue
        eligible += 1
        retained += end is None or end >= start + timedelta(days=days)
    if not eligible:
        return None
    return Evidence(Decimal(retained) / Decimal(eligible), f"retention_{days}d", True, eligible)


def scorecard(evidence: Mapping[str, Optional[Evidence]], *, as_of: Optional[datetime] = None) -> dict:
    """Score every validation target; missing keys are unavailable evidence."""
    unknown = set(evidence) - set(TARGETS)
    if unknown:
        raise ValueError("unknown_metric")
    rows = [
        _metric(name, evidence.get(name),
                MIN_RETENTION_COHORT if name == "retention_30_day" else (
                    5 if name == "very_disappointed_share" else 0))
        for name in TARGETS
    ]
    statuses = {row["status"] for row in rows}
    return {
        "as_of": (as_of or datetime.now(timezone.utc)).isoformat(),
        "metrics": rows,
        "targets_met": sum(row["status"] == "met" for row in rows),
        "targets_total": len(rows),
        "unavailable": sorted(row["metric"] for row in rows if row["status"] == "unavailable"),
        "product_market_fit_established": statuses == {"met"},
        "note": "Validation targets, not achieved results, unless every metric is met on verified evidence.",
    }
