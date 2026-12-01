"""Read-only treasury planning. Not a payment or investment execution interface."""
from __future__ import annotations

from types import MappingProxyType

WEIGHTS = MappingProxyType({"ai_research": 35, "expansion": 20, "additional_reserves": 20,
           "long_term_assets": 15, "owner_distributions": 10})
REQUIRED = ("unrestricted_cash", "tax_obligations", "other_liabilities",
            "operating_reserve_floor", "committed_spending")
OPTIONAL = ("restricted_cash", "monthly_operating_cash_outflow")


def capital_plan(snapshot: dict, *, evidence_verified: bool = False) -> dict:
    """All amounts are integer USD cents from a reconciled server-side snapshot.

    The trusted caller must certify completeness, freshness, ownership and
    non-overlapping obligations. Never accept certification from a browser.
    This function does not authenticate evidence or authorize disbursements.
    """
    blocked = {"status": "unverified", "surplus_cents": None,
               "allocations_cents": None, "execution_authorized": False,
               "balances_cents": None, "funding_shortfall_cents": None,
               "operating_runway_days": None}
    if evidence_verified is not True or type(snapshot) is not dict:
        return blocked
    amounts = snapshot.copy()
    if any(type(amounts.get(k)) is not int or not 0 <= amounts[k] <= 10**15
           for k in REQUIRED) or any(
        k in amounts and (type(amounts[k]) is not int or not 0 <= amounts[k] <= 10**15)
        for k in OPTIONAL
    ):
        return blocked
    available = amounts["unrestricted_cash"] - sum(amounts[k] for k in REQUIRED[1:])
    surplus = max(0, available)
    allocations = {k: surplus * v // 100 for k, v in WEIGHTS.items()}
    allocations["additional_reserves"] += surplus - sum(allocations.values())
    outflow = amounts.get("monthly_operating_cash_outflow")
    runway_cash = max(0, amounts["unrestricted_cash"] - amounts["tax_obligations"]
                      - amounts["other_liabilities"] - amounts["committed_spending"])
    runway_days = runway_cash * 30 // outflow if outflow else None
    return {"status": "planning_only", "surplus_cents": surplus,
            "allocations_cents": allocations, "execution_authorized": False,
            "balances_cents": {k: amounts.get(k) for k in REQUIRED + OPTIONAL},
            "funding_shortfall_cents": max(0, -available),
            "operating_runway_days": runway_days}
