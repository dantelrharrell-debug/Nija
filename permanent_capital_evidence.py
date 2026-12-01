"""Read-only treasury evidence boundary; not a financial execution interface."""
from datetime import datetime, timedelta, timezone

from permanent_capital import OPTIONAL, REQUIRED, capital_plan


def plan_from_evidence(records, *, now, owner_id, max_age=timedelta(hours=24)):
    """Consume records from a trusted server-side reconciliation adapter only.

    Each record must represent a distinct, reconciled USD-cent balance category.
    The caller must authenticate the owner and verify source provenance before
    invoking this function. Never expose this function directly to HTTP input.
    """
    blocked = capital_plan({})
    if (
        type(owner_id) is not str or not owner_id.strip()
        or not isinstance(now, datetime) or now.tzinfo is None
        or now.utcoffset() is None
        or not isinstance(max_age, timedelta)
        or not timedelta(0) < max_age <= timedelta(hours=24)
        or type(records) not in (list, tuple)
        or not len(REQUIRED) <= len(records) <= len(REQUIRED) + len(OPTIONAL)
    ):
        return blocked
    now = now.astimezone(timezone.utc)
    last_month = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    amounts = {}
    references = set()
    for record in records:
        if type(record) is not dict:
            return blocked
        category = record.get("category")
        reference = record.get("reference")
        observed = record.get("observed_at")
        if (
            type(category) is not str or category not in REQUIRED + OPTIONAL
            or category in amounts
            or type(reference) is not str or not reference.strip()
            or reference in references
            or record.get("owner_id") != owner_id
            or record.get("currency") != "USD"
            or record.get("reconciled") is not True
            or (category == "monthly_operating_cash_outflow" and record.get("period") != last_month)
            or not isinstance(observed, datetime) or observed.tzinfo is None
            or observed.utcoffset() is None
        ):
            return blocked
        age = now - observed.astimezone(timezone.utc)
        if not timedelta(0) <= age <= max_age:
            return blocked
        references.add(reference)
        amounts[category] = record.get("amount_cents")
    return capital_plan(amounts, evidence_verified=True)
