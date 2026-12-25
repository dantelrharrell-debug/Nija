"""
NIJA Broker Profiles — Central Registry
========================================

Single source of truth for per-broker execution policies, capital rules,
risk modes, and execution modes.

Used by:
- GlobalController  (risk_check / execute_trade routing)
- CoinbaseController (micro-cap capital floor)
- KrakenController  (isolation enforcement)

Environment overrides
---------------------
COINBASE_MIN_CAPITAL  — minimum USD balance for Coinbase to trade (default 1.0)
COINBASE_MIN_ORDER    — minimum USD order size on Coinbase (default 1.0)
KRAKEN_MIN_CAPITAL    — minimum USD balance for Kraken (default 25.0)
KRAKEN_MIN_ORDER      — minimum USD order size on Kraken (default 20.0)
"""

import os

_SIMULATION_MODE: bool = (
    os.getenv("DRY_RUN_MODE", "false").strip().lower() in ("1", "true", "yes", "on")
    or os.getenv("PAPER_MODE", "false").strip().lower() in ("1", "true", "yes", "on")
)

# ---------------------------------------------------------------------------
# Exchange-scoped capital constants (Steps 2 & 5)
# Coinbase uses its own floors — it must NOT inherit Kraken conservatism.
#
# Environment variables (Step 5):
#   COINBASE_MICRO_CAP_MODE             — enable micro-cap mode (default true)
#   COINBASE_MIN_ORDER_USD              — alias for COINBASE_MIN_ORDER
#   COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR — bypass global capital floor for Coinbase
#   KRAKEN_EXECUTION_DISABLED           — fully disable Kraken execution (default false)
# ---------------------------------------------------------------------------

#: Activate Coinbase micro-cap mode (Step 5). Default: true.
COINBASE_MICRO_CAP_MODE: bool = (
    os.getenv("COINBASE_MICRO_CAP_MODE", "true").strip().lower()
    in ("1", "true", "yes")
)

#: When true, Coinbase ignores the system-wide global capital floor (Step 5).
COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR: bool = (
    _SIMULATION_MODE
    and os.getenv("COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR", "false").strip().lower()
    in ("1", "true", "yes")
)

def _env_flag(name: str) -> bool:
    """Return True only for an explicit opt-in value; unset means False."""
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes")


#: When true, all Kraken order execution is disabled (Step 5 & 6).
KRAKEN_EXECUTION_DISABLED: bool = (
    os.getenv("KRAKEN_EXECUTION_DISABLED", "false").strip().lower()
    in ("1", "true", "yes")
)

#: Minimum USD balance required for Coinbase to open new positions.
#: COINBASE_MIN_ORDER_USD is accepted as an alias (Step 5).
#: Lowered to $10 to allow the platform's Coinbase ADA holdings (~$9.94) to
#: participate in trading.  The platform account's Coinbase balance includes
#: crypto holdings priced in USD, so the effective gate is the full portfolio
#: value.  Override via COINBASE_MIN_CAPITAL env var if needed.
COINBASE_MIN_CAPITAL: float = float(
    os.getenv("COINBASE_MIN_CAPITAL", "10.0")
)

#: Minimum USD order size allowed on Coinbase.
#: COINBASE_MIN_ORDER_USD takes precedence when set (Step 5).
COINBASE_MIN_ORDER: float = float(
    os.getenv("COINBASE_MIN_ORDER_USD", os.getenv("COINBASE_MIN_ORDER", "10.0"))
)

#: Minimum USD balance required for Kraken to open new positions.
#: Lowered to $10 so the platform account (which holds ADA, ACH, AB worth ~$108)
#: is never blocked by a cash-only balance check.  The total_funds value used
#: during connect() includes crypto holdings priced in USD, so the effective
#: gate is the full portfolio value, not just the USD cash balance.
KRAKEN_MIN_CAPITAL: float = float(os.getenv("KRAKEN_MIN_CAPITAL", "10.0"))

#: Minimum USD order size on Kraken.
#: Kraken enforces a minimum notional of ~$15-20 USD on most pairs (e.g. ADA-USD).
#: Setting this to $20 provides a safe buffer above the exchange hard floor.
KRAKEN_MIN_ORDER: float = float(os.getenv("KRAKEN_MIN_ORDER", "20.0"))

# ---------------------------------------------------------------------------
# BROKER_PROFILES — per-broker policy registry
# ---------------------------------------------------------------------------

#: Profiles indexed by lower-case broker name (matches ``broker_type.value``).
BROKER_PROFILES: dict = {
    "coinbase": {
        # Capital rules — independent of Kraken
        "min_capital_usd": COINBASE_MIN_CAPITAL,
        "min_order_usd": COINBASE_MIN_ORDER,

        # Micro-cap trading enabled when COINBASE_MICRO_CAP_MODE=true
        "micro_cap_enabled": COINBASE_MICRO_CAP_MODE,

        # Ignore global capital floor when COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR=true
        "ignore_global_capital_floor": COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR,

        # Active execution: Coinbase is the live execution path
        "execution_mode": "active",

        # Micro-cap sizing is broker-specific; live risk evaluation is not.
        "risk_mode": "active",

        # Coinbase is included in execution capital weighting
        "include_in_execution_capital": True,
    },
    "kraken": {
        # Capital rules
        "min_capital_usd": KRAKEN_MIN_CAPITAL,
        "min_order_usd": KRAKEN_MIN_ORDER,

        # Micro-cap not applicable — Kraken is the primary platform account
        "micro_cap_enabled": False,

        # PLATFORM-FIRST: Kraken is the primary platform account and must
        # execute trades as the first account in the hierarchy.
        # Active execution: full entry + exit allowed.
        # When KRAKEN_EXECUTION_DISABLED=true, fully passive.
        "execution_mode": "passive" if KRAKEN_EXECUTION_DISABLED else "active",

        # Risk mode: active — Kraken is the primary platform account
        "risk_mode": "active",

        # Kraken IS included in execution capital weighting (platform-first)
        "include_in_execution_capital": True,

        # Step 6: flag consumed by KrakenBroker.place_market_order guard
        "execution_disabled": KRAKEN_EXECUTION_DISABLED,
    },

    # ------------------------------------------------------------------
    # Alpaca — passive by default, $1 floor, fee-free crypto.
    # Profile activation alone never permits orders: the per-lane gate in
    # bot/broker_lane_execution_gate.py must also authorize the lane.
    # ------------------------------------------------------------------
    "alpaca": {
        "min_capital_usd": float(os.getenv("ALPACA_MIN_CAPITAL", "1.0")),
        "min_order_usd": float(os.getenv("ALPACA_MIN_ORDER", "1.0")),
        "micro_cap_enabled": False,
        "execution_mode": "active" if _env_flag("NIJA_ALPACA_EXECUTION_ENABLED") else "passive",
        "risk_mode": "active",
        "include_in_execution_capital": True,
        "base_execution_weight": float(os.getenv("ALPACA_EXECUTION_WEIGHT", "0.8")),
        "ignore_global_capital_floor": False,
    },

    # ------------------------------------------------------------------
    # Binance — passive by default, $5 floor (same lane-gate rule as Alpaca)
    # ------------------------------------------------------------------
    "binance": {
        "min_capital_usd": float(os.getenv("BINANCE_MIN_CAPITAL", "5.0")),
        "min_order_usd": float(os.getenv("BINANCE_MIN_ORDER", "5.0")),
        "micro_cap_enabled": False,
        "execution_mode": "active" if _env_flag("NIJA_BINANCE_EXECUTION_ENABLED") else "passive",
        "risk_mode": "active",
        "include_in_execution_capital": True,
        "base_execution_weight": float(os.getenv("BINANCE_EXECUTION_WEIGHT", "0.8")),
        "ignore_global_capital_floor": False,
    },

    # ------------------------------------------------------------------
    # OKX — disabled for live execution until dispatch path is repaired.
    # Execution mode is passive unless the operator explicitly enables OKX via
    # one of the NIJA_OKX_EXECUTION_ENABLED / NIJA_OKX_LIVE_TRADING_ENABLED /
    # OKX_LIVE_TRADING_ENABLED / NIJA_ENABLE_OKX_EXECUTION env vars.
    # ------------------------------------------------------------------
    "okx": {
        "min_capital_usd": float(os.getenv("OKX_MIN_CAPITAL", "5.0")),
        "min_order_usd": float(os.getenv("OKX_MIN_ORDER", "5.0")),
        "micro_cap_enabled": False,
        "execution_mode": "active" if any(
            os.getenv(v, "").lower() in ("1", "true", "yes")
            for v in (
                "NIJA_OKX_EXECUTION_ENABLED",
                "NIJA_OKX_LIVE_TRADING_ENABLED",
                "OKX_LIVE_TRADING_ENABLED",
                "NIJA_ENABLE_OKX_EXECUTION",
            )
        ) else "passive",
        "risk_mode": "active",
        "include_in_execution_capital": True,
        "base_execution_weight": float(os.getenv("OKX_EXECUTION_WEIGHT", "0.8")),
        "ignore_global_capital_floor": False,
    },

    # ------------------------------------------------------------------
    # Interactive Brokers — passive (not yet implemented)
    # ------------------------------------------------------------------
    "interactive_brokers": {
        "min_capital_usd": 0.0,
        "min_order_usd": 0.0,
        "micro_cap_enabled": False,
        "execution_mode": "passive",
        "risk_mode": "isolated",
        "include_in_execution_capital": False,
        "base_execution_weight": 0.0,
        "ignore_global_capital_floor": True,
    },

    # ------------------------------------------------------------------
    # TD Ameritrade — passive (not yet implemented)
    # ------------------------------------------------------------------
    "td_ameritrade": {
        "min_capital_usd": 0.0,
        "min_order_usd": 0.0,
        "micro_cap_enabled": False,
        "execution_mode": "passive",
        "risk_mode": "isolated",
        "include_in_execution_capital": False,
        "base_execution_weight": 0.0,
        "ignore_global_capital_floor": True,
    },

    # ------------------------------------------------------------------
    # Tradier — passive (not yet implemented)
    # ------------------------------------------------------------------
    "tradier": {
        "min_capital_usd": 0.0,
        "min_order_usd": 0.0,
        "micro_cap_enabled": False,
        "execution_mode": "passive",
        "risk_mode": "isolated",
        "include_in_execution_capital": False,
        "base_execution_weight": 0.0,
        "ignore_global_capital_floor": True,
    },
}


def get_broker_profile(broker_name: str) -> dict:
    """Return the profile for *broker_name* (case-insensitive).

    Falls back to a permissive default so unknown brokers are not silently
    blocked.
    """
    return BROKER_PROFILES.get(broker_name.lower(), {
        "min_capital_usd": 1.0,
        "min_order_usd": 1.0,
        "micro_cap_enabled": False,
        "execution_mode": "active",
        "risk_mode": "default",
        "include_in_execution_capital": True,
    })
