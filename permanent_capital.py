"""Read-only treasury planning. Not a payment or investment execution interface."""
from __future__ import annotations

WEIGHTS = {"ai_research": 35, "expansion": 20, "additional_reserves": 20,
           "long_term_assets": 15, "owner_distributions": 10}
REQUIRED = ("unrestricted_cash", "tax_obligations", "other_liabilities",
            "operating_reserve_floor", "committed_spending")


def capital_plan(snapshot: dict, *, evidence_verified: bool = False) -> dict:
    """All amounts are integer USD cents from a reconciled server-side snapshot.

    The trusted caller must certify completeness, freshness, ownership and
    non-overlapping obligations. Never accept certification from a browser.
    This function does not authenticate evidence or authorize disbursements.
    """
    blocked = {"status": "unverified", "surplus_cents": None,
               "allocations_cents": None, "execution_authorized": False}
    if evidence_verified is not True or not isinstance(snapshot, dict):
        return blocked
    if any(type(snapshot.get(k)) is not int or not 0 <= snapshot[k] <= 10**15
           for k in REQUIRED):
        return blocked
    surplus = max(0, snapshot["unrestricted_cash"] - sum(snapshot[k] for k in REQUIRED[1:]))
    allocations = {k: surplus * v // 100 for k, v in WEIGHTS.items()}
    allocations["additional_reserves"] += surplus - sum(allocations.values())
    return {"status": "planning_only", "surplus_cents": surplus,
            "allocations_cents": allocations, "execution_authorized": False}
