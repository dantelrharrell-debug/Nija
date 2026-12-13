# bot/broker_manager.py
"""
NIJA Multi-Brokerage Manager
Supports: Coinbase, Interactive Brokers, TD Ameritrade, Alpaca, etc.
"""

from enum import Enum
from abc import ABC, abstractmethod
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple, cast
import datetime as _dt_module
from datetime import datetime, timezone
import base64
import functools
import hashlib
import hmac
import json
import logging
import os
import random
import re
import math
import sys
import time
import traceback
import uuid
import weakref
import threading
from urllib.parse import urlencode

# ── OKX uses direct REST — no candlelite / okx SDK import needed ─────────────
# NIJA's OKX integration uses _OKXRestClient (HMAC-signed HTTPS calls) instead
# of the upstream okx/candlelite SDK.  No environment patching is required.
# ─────────────────────────────────────────────────────────────────────────────

# Optional: 'requests' is used for Kraken gateway routing (NIJA_KRAKEN_GATEWAY_URL).
# Imported here at module level so the dependency is visible to scanners;
# gateway calls will raise RuntimeError if not installed.
try:
    import requests as _requests_lib  # type: ignore[import]
    _REQUESTS_AVAILABLE = True
except ImportError:
    _requests_lib = None  # type: ignore[assignment]
    _REQUESTS_AVAILABLE = False

_GATEWAY_BLOCKED_ERROR_TAGS = ("blocked", "lease", "fencing")

try:
    from bot.runtime_contract import build_canonical_intent_id
except ImportError:
    try:
        from runtime_contract import build_canonical_intent_id  # type: ignore[import]
    except ImportError:
        build_canonical_intent_id = None  # type: ignore[assignment]

try:
    from bot.order_submission_deadline import assert_mutation_deadline
except ImportError:
    from order_submission_deadline import assert_mutation_deadline  # type: ignore[no-redef]

try:
    from bot.runtime_correlation import get_runtime_correlation
except ImportError:
    try:
        from runtime_correlation import get_runtime_correlation  # type: ignore[import]
    except ImportError:
        def get_runtime_correlation() -> Dict[str, str]:  # type: ignore[no-redef]
            return {}

try:
    from bot.execution_journal import append_execution_journal_event
except ImportError:
    try:
        from execution_journal import append_execution_journal_event  # type: ignore[import]
    except ImportError:
        def append_execution_journal_event(  # type: ignore[no-redef]
            event_type: str,
            intent_id: str,
            payload: Optional[Dict[str, Any]] = None,
            ts: Optional[str] = None,
        ) -> None:
            return None

try:
    from bot.global_kraken_nonce import (
        KrakenNonceManager as NonceManager,
        get_global_kraken_nonce,
        get_kraken_nonce,
        get_kraken_api_lock,
        jump_global_kraken_nonce_forward,
        get_global_nonce_manager,
        reset_global_kraken_nonce,
        is_nonce_trading_paused,
        get_nonce_pause_remaining,
        probe_and_resync_nonce,
        register_broker_quarantine_callback,
        is_broker_quarantined,
        is_kraken_key_invalidated,
        rebuild_nonce_manager,
        clear_broker_quarantine,
        is_nonce_issuance_authorized,
        check_ntp_sync,
    )
except ImportError:
    try:
        from global_kraken_nonce import (  # type: ignore[import]
            KrakenNonceManager as NonceManager,
            get_global_kraken_nonce,
            get_kraken_nonce,
            get_kraken_api_lock,
            jump_global_kraken_nonce_forward,
            get_global_nonce_manager,
            reset_global_kraken_nonce,
            is_nonce_trading_paused,
            get_nonce_pause_remaining,
            probe_and_resync_nonce,
            register_broker_quarantine_callback,
            is_broker_quarantined,
            is_kraken_key_invalidated,
            rebuild_nonce_manager,
            clear_broker_quarantine,
            is_nonce_issuance_authorized,
            check_ntp_sync,
        )
    except ImportError:
        NonceManager = None  # type: ignore[assignment]
        get_global_kraken_nonce = None  # type: ignore[assignment]
        get_kraken_nonce = None  # type: ignore[assignment]
        get_kraken_api_lock = None  # type: ignore[assignment]
        jump_global_kraken_nonce_forward = None  # type: ignore[assignment]
        get_global_nonce_manager = None  # type: ignore[assignment]
        reset_global_kraken_nonce = None  # type: ignore[assignment]
        is_nonce_trading_paused = None  # type: ignore[assignment]
        get_nonce_pause_remaining = None  # type: ignore[assignment]
        probe_and_resync_nonce = None  # type: ignore[assignment]
        register_broker_quarantine_callback = None  # type: ignore[assignment]
        is_broker_quarantined = None  # type: ignore[assignment]
        is_kraken_key_invalidated = None  # type: ignore[assignment]
        rebuild_nonce_manager = None  # type: ignore[assignment]
        clear_broker_quarantine = None  # type: ignore[assignment]
        is_nonce_issuance_authorized = None  # type: ignore[assignment]
        check_ntp_sync = None  # type: ignore[assignment]

try:
    from bot.execution_authority_context import (
        can_execute,
        can_execute_startup_probe,
        ExecutionBlocked,
        emit_pretrade_execution_validator_trace,
    )
except ImportError:
    try:
        from execution_authority_context import (  # type: ignore[import]
            can_execute,
            can_execute_startup_probe,
            ExecutionBlocked,
            emit_pretrade_execution_validator_trace,
        )
    except ImportError:
        def can_execute():
            class _Decision:
                allowed = False
                reason = "execution_authority_unavailable"
            return _Decision()

        def can_execute_startup_probe():
            return False, "startup_probe_unavailable"

        class ExecutionBlocked(RuntimeError):
            pass

        def emit_pretrade_execution_validator_trace(*args, **kwargs):
            return None

try:
    from bot.broker_lane_execution_gate import lane_execution_decision
except ImportError:
    try:
        from broker_lane_execution_gate import lane_execution_decision  # type: ignore[import]
    except ImportError:
        def lane_execution_decision(broker_name, **_kwargs):  # type: ignore[no-redef]
            class _LaneDecision:
                allowed = False
                lane = str(broker_name)
                reason = "lane_gate_unavailable"
            return _LaneDecision()

try:
    from bot.broker_lane_execution_gate import enforce_kraken_transport, enforce_lane_execution
except ImportError:
    try:
        from broker_lane_execution_gate import (  # type: ignore[import]
            enforce_kraken_transport, enforce_lane_execution,
        )
    except ImportError:
        def enforce_lane_execution(broker_name, surface):  # type: ignore[no-redef]
            raise RuntimeError(f"FATAL: lane gate unavailable (lane={broker_name}, surface={surface})")

        def enforce_kraken_transport(method, params, surface):  # type: ignore[no-redef]
            if method in {"AddOrder", "AddOrderBatch", "EditOrder", "AmendOrder"} and not (
                isinstance(params, dict) and params.get("validate") is True
            ):
                enforce_lane_execution("kraken", surface)

try:
    from bot.exchange_kill_switch import get_exchange_kill_switch_protector
except ImportError:
    try:
        from exchange_kill_switch import get_exchange_kill_switch_protector  # type: ignore[import]
    except ImportError:
        get_exchange_kill_switch_protector = None  # type: ignore[assignment]

try:
    from bot.broker_circuit_breaker import get_circuit_breaker
    CIRCUIT_BREAKER_AVAILABLE = True
except ImportError:
    try:
        from broker_circuit_breaker import get_circuit_breaker  # type: ignore[import]
        CIRCUIT_BREAKER_AVAILABLE = True
    except ImportError:
        get_circuit_breaker = None  # type: ignore[assignment]
        CIRCUIT_BREAKER_AVAILABLE = False

try:
    from bot.rate_limiter import RateLimiter
except ImportError:
    try:
        from rate_limiter import RateLimiter  # type: ignore[import]
    except ImportError:
        RateLimiter = None  # type: ignore[assignment]

try:
    import requests
    REQUESTS_TIMEOUT_EXCEPTIONS_AVAILABLE = True
except ImportError:
    requests = None  # type: ignore[assignment]
    REQUESTS_TIMEOUT_EXCEPTIONS_AVAILABLE = False

# ── Broker quarantine state ───────────────────────────────────────────────────
# Set to True when the nonce manager confirms nonce poisoning (consecutive
# nuclear resets >= threshold).  Once active, the KrakenBroker blocks new BUY
# orders (exit-only) and BrokerManager auto-promotes Coinbase to primary.
_kraken_quarantine_active: bool = False

# Error fragments that indicate Kraken is physically blocked by a duplicate
# NIJA process holding the process-level nonce lock for this API key.
_KRAKEN_NONCE_LOCK_ERROR_FRAGMENTS = (
    "kraken nonce writer lock not acquired",
    "one api key = one writer",
    "process-lifetime nonce lock",
    "duplicate bot process detected",
)

_KRAKEN_NONCE_MUTATING_METHODS = {
    "AddOrder",
    "AddOrderBatch",
    "CancelOrder",
    "CancelOrderBatch",
    "CancelAll",
    "CancelAllOrdersAfter",
    "EditOrder",
}

# ── Canonical Kraken authentication error reason codes ────────────────────────
# Maps substrings from Kraken error arrays/exception messages to canonical codes
# that are safe to expose in logs, status dicts, and readiness reports.
_KRAKEN_CANONICAL_ERROR_MAP = (
    # (substring_lower, canonical_code)
    ("eapi:invalid key",         "INVALID_API_KEY"),
    ("invalid key",              "INVALID_API_KEY"),
    ("eapi:invalid signature",   "INVALID_SIGNATURE"),
    ("invalid signature",        "INVALID_SIGNATURE"),
    ("eapi:invalid nonce",       "NONCE_REJECTED"),
    ("invalid nonce",            "NONCE_REJECTED"),
    ("egeneral:permission denied", "PERMISSION_DENIED"),
    ("eapi:invalid permission",  "PERMISSION_DENIED"),
    ("permission denied",        "PERMISSION_DENIED"),
    ("insufficient permission",  "PERMISSION_DENIED"),
)


def _kraken_canonical_auth_reason(error_list: list) -> str:
    """Return the first matching canonical reason code for a Kraken error array.

    Args:
        error_list: The ``balance['error']`` list returned by krakenex.

    Returns:
        A canonical code string (e.g. ``"INVALID_API_KEY"``) or ``""`` if no
        match is found.
    """
    combined = " ".join(str(e) for e in error_list).lower()
    for fragment, code in _KRAKEN_CANONICAL_ERROR_MAP:
        if fragment in combined:
            return code
    return ""


def _kraken_canonical_auth_reason_from_str(error_str: str) -> str:
    """Return the first matching canonical reason code from an exception message.

    Args:
        error_str: Exception message string.

    Returns:
        A canonical code string or ``""`` if no match is found.
    """
    lower = (error_str or "").lower()
    for fragment, code in _KRAKEN_CANONICAL_ERROR_MAP:
        if fragment in lower:
            return code
    return ""

# Keep both import paths bound to the same module object so process-wide broker
# registries and platform-broker guards are not duplicated.
if __name__ == "bot.broker_manager":
    sys.modules.setdefault("broker_manager", sys.modules[__name__])
elif __name__ == "broker_manager":
    sys.modules.setdefault("bot.broker_manager", sys.modules[__name__])


# ── Shared credential-prefix helper ──────────────────────────────────────────
def _user_env_prefix(user_id: str) -> tuple:
    """Return ``(short_prefix, full_prefix)`` env-var name prefixes for *user_id*.

    ``short_prefix`` is the first word of user_id in upper-case
    (e.g. ``"DAIVON"`` for ``"daivon_frazier"``).
    ``full_prefix`` is the normalized user_id upper-cased with hyphens → underscores
    and an optional leading ``user_`` stripped
    (e.g. ``"DAIVON_FRAZIER"`` for ``"user_daivon_frazier"``).

    Used by CoinbaseBroker, OKXBroker, and multi_account_broker_manager to build
    environment-variable names like ``COINBASE_USER_{prefix}_API_KEY``.
    """
    normalized = (user_id or "").strip().replace("-", "_")
    if normalized.lower().startswith("user_"):
        normalized = normalized[5:]
    short = normalized.split('_')[0].upper() if '_' in normalized else normalized.upper()
    full = normalized.upper()
    return short, full


def _kraken_user_credentials_configured(user_id: str) -> bool:
    """Match the FIRST nonempty Kraken user alias as connect() does.

    A key from one alias and a secret from another are never a pair. A partial
    primary alias must not be silently satisfied by a later complete alias.
    This is only a presence check; no authenticated readiness is inferred.
    """
    short, full = _user_env_prefix(user_id)
    raw_full = (user_id or "").strip().upper().replace("-", "_")
    prefixes = tuple(dict.fromkeys(
        f"KRAKEN_USER_{name}" for name in (short, full, raw_full)
    ))
    for prefix in prefixes:
        raw_key = os.environ.get(f"{prefix}_API_KEY", "")
        raw_secret = os.environ.get(f"{prefix}_API_SECRET", "")
        if raw_key or raw_secret:
            return bool(raw_key.strip() and raw_secret.strip())
    return False


def _kraken_clock_readiness() -> Tuple[bool, str, Dict[str, Any]]:
    """Verify direct Kraken authentication can use the current host clock."""

    if not callable(check_ntp_sync):
        return False, "clock_verifier_unavailable", {}
    try:
        status = dict(check_ntp_sync())
    except Exception as exc:
        return False, f"clock_verification_exception:{type(exc).__name__}", {}
    if status.get("error"):
        return False, "clock_reference_unavailable", status
    if not bool(status.get("ok")):
        offset_s = float(status.get("offset_s", 0.0) or 0.0)
        return False, f"clock_drift_out_of_tolerance:{offset_s:+.3f}s", status
    return True, "clock_verified", status


class NoncePauseActive(Exception):
    """Raised when a Kraken nonce trading pause is active.

    Signals the trade execution path to fail fast and retry on the next
    scan cycle instead of sleeping inside the execution thread.
    """


def _on_kraken_nonce_quarantine() -> None:
    """Quarantine callback: fired by KrakenNonceManager when nonce poisoning is
    confirmed.  Marks every connected KrakenBroker PLATFORM instance as
    exit-only and logs a prominent alert.  USER accounts have independent API
    keys and are intentionally NOT quarantined here — only the platform account
    whose nonce window is poisoned is restricted.
    BrokerManager.get_primary_broker() will then skip Kraken and promote the
    next available broker (Coinbase) automatically.
    """
    global _kraken_quarantine_active
    _kraken_quarantine_active = True
    logging.critical(
        "\n" + "=" * 70 + "\n"
        "🚫  KRAKEN BROKER QUARANTINED — NONCE POISONING CONFIRMED\n"
        "    Consecutive nuclear nonce resets have exceeded the quarantine\n"
        "    threshold.  Kraken PLATFORM is now in EXIT-ONLY mode; all new\n"
        "    entries will be routed to the Coinbase fallback broker.\n"
        "    USER accounts with separate API keys remain unaffected.\n\n"
        "    REQUIRED RECOVERY STEPS:\n"
        "      1. Stop ALL Railway/Heroku deployments using this API key.\n"
        "      2. Revoke the compromised Kraken key and create a NEW one.\n"
        "      3. Set Nonce Window = 10000 on the new key.\n"
        "      4. Update KRAKEN_PLATFORM_API_KEY / KRAKEN_PLATFORM_API_SECRET.\n"
        "      5. Set NIJA_DEEP_NONCE_RESET=1 on the first restart.\n"
        "      6. Deploy ONE instance only.\n"
        + "=" * 70
    )
    # Mark every live PLATFORM KrakenBroker with quarantine flags so per-instance
    # callers can inspect broker.quarantined without reading the module global.
    # USER accounts are deliberately skipped — their nonce windows are independent.
    try:
        for _broker in KrakenBroker._iter_live():
            if getattr(_broker, 'account_type', None) == AccountType.PLATFORM:
                _broker.exit_only_mode = True
                _broker.quarantined = True
                _broker.quarantine_until = 0.0  # permanent until cleared
                logging.warning(
                    "🚫  KrakenBroker[PLATFORM] flagged quarantined/exit-only"
                )
    except Exception as _qe:
        logging.warning("⚠️  Could not mark broker instances during quarantine: %s", _qe)


def _clear_kraken_broker_quarantine_internal() -> None:
    """Clear the Kraken broker quarantine after a successful key rotation + resync.

    Performs a full reset:
      - Clears the module-level ``_kraken_quarantine_active`` flag.
      - Calls ``clear_broker_quarantine()`` on the nonce module to reset
        ``_quarantine_triggered`` there too.
      - Resets every live KrakenBroker instance:
          broker.exit_only_mode  = False
          broker.quarantined     = False
          broker.quarantine_until = 0
          broker.error_count     = 0

    Call this only after the compromised API key has been rotated and a fresh
    ``probe_and_resync_nonce()`` confirms the new key is healthy.
    """
    global _kraken_quarantine_active
    _kraken_quarantine_active = False

    # Clear the nonce-module quarantine flag as well
    if clear_broker_quarantine is not None:
        try:
            clear_broker_quarantine()
        except Exception as _ce:
            logging.warning("⚠️  clear_broker_quarantine() raised: %s", _ce)

    # Reset all live KrakenBroker instances and immediately attempt reconnect.
    cleared_count = 0
    try:
        for _broker in KrakenBroker._iter_live():
            _broker.exit_only_mode = False
            _broker.quarantined = False
            _broker.quarantine_until = 0.0
            _broker.error_count = 0
            cleared_count += 1
            # Forced reconnect: bring Kraken back online without waiting for the
            # next trading loop iteration.
            try:
                _broker.connect()
                logging.info(
                    "🔌 clear_kraken_broker_quarantine: forced reconnect triggered for KrakenBroker"
                )
            except Exception as _conn_err:
                logging.warning(
                    "⚠️  clear_kraken_broker_quarantine: reconnect attempt failed: %s", _conn_err
                )
    except Exception as _re:
        logging.warning("⚠️  Error resetting broker instances during quarantine clear: %s", _re)

    logging.warning(
        "✅  Kraken broker quarantine CLEARED — %d broker instance(s) reset.  "
        "Ensure the API key has been rotated before resuming live entries.",
        cleared_count,
    )


if register_broker_quarantine_callback is not None:
    register_broker_quarantine_callback(_on_kraken_nonce_quarantine)


def clear_kraken_broker_quarantine(
    broker_manager_instance=None,
    multi_account_manager_instance=None,
) -> None:
    """Clear the broker-level Kraken quarantine and restore entry eligibility.

    Resets the module-level ``_kraken_quarantine_active`` flag, mirrors the
    clear into the nonce-manager module, and resets Kraken PLATFORM broker
    instance flags used by deterministic execution gates:
        exit_only_mode = False
        quarantined    = False
        quarantine_until = 0.0
        error_count    = 0

    Instance discovery is resilient:
      1) Explicit broker-manager registry (when provided)
      2) Multi-account platform registry (when provided)
      3) All live KrakenBroker PLATFORM instances (safe default path)

    Call this at startup (after the broker connection phase) so that a stale
    quarantine from a previous session never blocks new entries.  All three
    promotion conditions then pass:
        connected == True  AND  quarantined == False  AND  exit_only == False
    """
    global _kraken_quarantine_active
    _kraken_quarantine_active = False

    # Mirror the clear into the nonce-manager module so both flags stay in sync.
    try:
        try:
            from bot.global_kraken_nonce import clear_broker_quarantine as _gnm_clear
        except ImportError:
            from global_kraken_nonce import clear_broker_quarantine as _gnm_clear  # type: ignore
        _gnm_clear()
    except Exception as _qc_err:
        logging.warning("clear_kraken_broker_quarantine: nonce-manager clear failed: %s", _qc_err)

    # Collect all unique KrakenBroker instances from supplied registries.
    _seen_ids: set = set()
    _kraken_instances = []

    if broker_manager_instance is not None:
        _kb = broker_manager_instance.brokers.get(BrokerType.KRAKEN)
        if _kb is not None:
            _seen_ids.add(id(_kb))
            _kraken_instances.append(_kb)

    # Also scan multi_account_manager.platform_brokers (may be a distinct registry).
    if multi_account_manager_instance is not None:
        try:
            for _bt, _b in multi_account_manager_instance.platform_brokers.items():
                if (
                    _b is not None
                    and getattr(_bt, 'value', '') == 'kraken'
                    and id(_b) not in _seen_ids
                ):
                    _seen_ids.add(id(_b))
                    _kraken_instances.append(_b)
        except Exception as _mam_err:
            logging.debug("clear_kraken_broker_quarantine: multi_account scan failed: %s", _mam_err)

    # Safe default: also clear all live Kraken PLATFORM instances so callers
    # that do not pass manager objects (e.g. reconnect path) still fully clear.
    try:
        for _live in KrakenBroker._iter_live():
            if getattr(_live, 'account_type', None) != AccountType.PLATFORM:
                continue
            if id(_live) in _seen_ids:
                continue
            _seen_ids.add(id(_live))
            _kraken_instances.append(_live)
    except Exception as _live_err:
        logging.debug("clear_kraken_broker_quarantine: live-instance scan failed: %s", _live_err)

    for _kb in _kraken_instances:
        if hasattr(_kb, "exit_only_mode"):
            _kb.exit_only_mode = False
        if hasattr(_kb, "quarantined"):
            _kb.quarantined = False
        if hasattr(_kb, "quarantine_until"):
            _kb.quarantine_until = 0.0
        if hasattr(_kb, "error_count"):
            _kb.error_count = 0
        logging.info("✅ clear_kraken_broker_quarantine: quarantine flags cleared on KrakenBroker")
        # Forced reconnect: trigger an immediate connection attempt so Kraken
        # is eligible for new entries on the very next market scan cycle.
        try:
            _kb.connect()
            logging.info(
                "🔌 clear_kraken_broker_quarantine: forced reconnect triggered for KrakenBroker"
            )
        except Exception as _conn_err:
            logging.warning(
                "⚠️ clear_kraken_broker_quarantine: reconnect attempt failed: %s", _conn_err
            )

    logging.info(
        "✅ Kraken broker quarantine cleared — "
        "connected + NOT quarantined + NOT exit_only → eligible for new entries"
    )


try:
    from bot.balance_models import BalanceSnapshot, UserBrokerState, create_balance_snapshot_from_broker_response
except ImportError:
    try:
        from balance_models import BalanceSnapshot, UserBrokerState, create_balance_snapshot_from_broker_response
    except ImportError:
        # Fallback: Balance models not available
        BalanceSnapshot = None
        UserBrokerState = None
        create_balance_snapshot_from_broker_response = None

# Import Entry Price Store — rich metadata Layer 2 fallback + self-healing repair job
try:
    from bot.entry_price_store import get_entry_price_store
    ENTRY_PRICE_STORE_AVAILABLE = True
except ImportError:
    try:
        from entry_price_store import get_entry_price_store
        ENTRY_PRICE_STORE_AVAILABLE = True
    except ImportError:
        ENTRY_PRICE_STORE_AVAILABLE = False
        get_entry_price_store = None  # type: ignore

# Import BrokerPerformanceScorer — used for score-based broker auto-promotion
try:
    from bot.broker_performance_scorer import get_broker_performance_scorer as _get_broker_performance_scorer
    _BROKER_PERFORMANCE_SCORER_AVAILABLE = True
except ImportError:
    try:
        from broker_performance_scorer import get_broker_performance_scorer as _get_broker_performance_scorer
        _BROKER_PERFORMANCE_SCORER_AVAILABLE = True
    except ImportError:
        _BROKER_PERFORMANCE_SCORER_AVAILABLE = False
        _get_broker_performance_scorer = None  # type: ignore

# Import Kraken Symbol Mapper for symbol validation and conversion
try:
    from bot.kraken_symbol_mapper import get_kraken_symbol_mapper, validate_kraken_symbol, convert_to_kraken
except ImportError:
    try:
        from kraken_symbol_mapper import get_kraken_symbol_mapper, validate_kraken_symbol, convert_to_kraken
    except ImportError:
        # Fallback: Symbol mapper not available
        get_kraken_symbol_mapper = None
        validate_kraken_symbol = None
        convert_to_kraken = None

# Import Kraken Order Validator for order size validation
try:
    from bot.kraken_order_validator import validate_order_size, KRAKEN_MINIMUM_ORDER_USD
except ImportError:
    try:
        from kraken_order_validator import validate_order_size, KRAKEN_MINIMUM_ORDER_USD
    except ImportError:
        # Fallback: Order validator not available
        validate_order_size = None
        KRAKEN_MINIMUM_ORDER_USD = None

# Import Emergency Symbol Resolver for delisted/renamed symbol handling
try:
    from bot.emergency_symbol_resolver import (
        EmergencySymbolResolver, SymbolStatus,
        DelistedAssetRegistry, is_excluded_from_exposure, notify_exchange_metadata_refresh,
    )
    EMERGENCY_RESOLVER_AVAILABLE = True
except ImportError:
    try:
        from emergency_symbol_resolver import (
            EmergencySymbolResolver, SymbolStatus,
            DelistedAssetRegistry, is_excluded_from_exposure, notify_exchange_metadata_refresh,
        )
        EMERGENCY_RESOLVER_AVAILABLE = True
    except ImportError:
        EMERGENCY_RESOLVER_AVAILABLE = False
        EmergencySymbolResolver = None
        SymbolStatus = None
        DelistedAssetRegistry = None
        is_excluded_from_exposure = None
        notify_exchange_metadata_refresh = None

# Import Kraken Rate Profiles for separate entry/exit API budgets (Jan 23, 2026)
try:
    from bot.kraken_rate_profiles import (
        KrakenRateMode,
        KrakenAPICategory,
        get_kraken_rate_profile,
        get_category_for_method,
        calculate_min_interval,
        get_rate_profile_summary
    )
except ImportError:
    try:
        from kraken_rate_profiles import (
            KrakenRateMode,
            KrakenAPICategory,
            get_kraken_rate_profile,
            get_category_for_method,
            calculate_min_interval,
            get_rate_profile_summary
        )
    except ImportError:
        # Fallback: Rate profiles not available
        KrakenRateMode = None
        KrakenAPICategory = None
        get_kraken_rate_profile = None
        get_category_for_method = None
        calculate_min_interval = None
        get_rate_profile_summary = None

# Import Tier Configuration for minimum enforcement and auto-resize
try:
    from bot.tier_config import get_tier_from_balance, get_tier_config, validate_trade_size, auto_resize_trade
except ImportError:
    try:
        from tier_config import get_tier_from_balance, get_tier_config, validate_trade_size, auto_resize_trade
    except ImportError:
        # Fallback: Tier config not available
        get_tier_from_balance = None

# Configure logger for broker operations (must be before imports that use it)
logger = logging.getLogger('nija.broker')

# Process-wide critical-log dedupe registry.
_GLOBAL_CRITICAL_LOG_NEXT_AT: Dict[str, float] = {}
_GLOBAL_CRITICAL_LOG_LOCK = threading.Lock()


def _should_emit_critical_log(key: str, interval_s: float) -> bool:
    """Return True when a deduped critical log key can be emitted now."""
    now = time.time()
    with _GLOBAL_CRITICAL_LOG_LOCK:
        next_at = _GLOBAL_CRITICAL_LOG_NEXT_AT.get(key, 0.0)
        if now < next_at:
            return False
        _GLOBAL_CRITICAL_LOG_NEXT_AT[key] = now + max(1.0, float(interval_s))
    return True

# Process-wide Coinbase low-cash warning throttle. This survives per-instance
# broker recreation and prevents warning bursts during reconnect churn.
_GLOBAL_COINBASE_CASH_LOW_NEXT_AT: Dict[str, float] = {}
_GLOBAL_COINBASE_CASH_LOW_LOCK = threading.Lock()


def _get_balance_raw_log_interval_s() -> float:
    """Return dedupe interval for raw balance diagnostics."""
    try:
        return max(1.0, float(os.getenv("NIJA_BALANCE_RAW_LOG_INTERVAL_S", "300")))
    except Exception:
        return 300.0


def _get_balance_snapshot_log_interval_s() -> float:
    """Return dedupe interval for informational balance snapshots."""
    try:
        return max(1.0, float(os.getenv("NIJA_BALANCE_SNAPSHOT_LOG_INTERVAL_S", "120")))
    except Exception:
        return 120.0


def _log_balance_snapshot(
    account_label: str,
    source: str,
    usd_available: float,
    secondary_available: float = 0.0,
    secondary_label: str = "USDC",
    usd_held: float = 0.0,
    secondary_held: float = 0.0,
    raw_balances: Optional[Dict[str, Any]] = None,
    emit_info: bool = True,
    emit_critical: bool = True,
) -> None:
    """Emit a normalized balance snapshot for all brokers/users/platforms."""
    trading_balance = float(usd_available) + float(secondary_available)
    total_held = float(usd_held) + float(secondary_held)
    total_funds = trading_balance + total_held

    if emit_info and _should_emit_critical_log(
        f"balance_snapshot_info:{account_label}:{source}",
        _get_balance_snapshot_log_interval_s(),
    ):
        logger.info("-" * 70)
        logger.info(f"💼 Balance Snapshot: {account_label}")
        logger.info(f"   💰 Available USD (portfolio):  ${float(usd_available):.2f}")
        logger.info(
            f"   💰 Available {secondary_label} (portfolio): ${float(secondary_available):.2f}"
        )
        logger.info(f"   💰 Total Available: ${trading_balance:.2f}")
        if total_held > 0:
            logger.info(f"   🔒 Held USD:  ${float(usd_held):.2f} (in open orders/positions)")
            logger.info(
                f"   🔒 Held {secondary_label}: ${float(secondary_held):.2f} "
                "(in open orders/positions)"
            )
            logger.info(f"   🔒 Total Held: ${total_held:.2f}")
            logger.info(f"   💎 TOTAL FUNDS (Available + Held): ${total_funds:.2f}")
        logger.info(f"   (Source: {source})")
        logger.info("-" * 70)

    if emit_critical and raw_balances is not None:
        dedupe_key = f"raw_balance_snapshot:{account_label}"
        if _should_emit_critical_log(dedupe_key, _get_balance_raw_log_interval_s()):
            logger.info(f"=== RAW BALANCES [{account_label}] === {raw_balances}")
            logger.info(f"=== USD AVAILABLE [{account_label}] === {float(usd_available)}")


def _reject_if_unauthorized_order_submit(
    broker_name: str,
    symbol: str,
    side: str,
    quantity: float,
) -> Optional[Dict[str, Any]]:
    """Fail closed when direct broker order submit bypasses ExecutionPipeline."""
    _lane = lane_execution_decision(broker_name)
    if not _lane.allowed:
        # Lane denials are authority denials, not exchange order rejections.
        logger.critical(
            "🔒 Lane execution authorization denied | broker=%s lane=%s reason=%s symbol=%s side=%s qty=%s",
            broker_name, _lane.lane, _lane.reason, symbol, side, quantity,
        )
        raise ExecutionBlocked(
            f"FATAL: execution_authority_blocked: Lane execution authorization denied (lane={_lane.lane}, reason={_lane.reason})"
        )
    decision = can_execute()
    if decision.allowed:
        emit_pretrade_execution_validator_trace(
            decision,
            symbol=symbol,
            side=side,
            size=quantity,
            terminal_surface="broker_manager",
        )
        return None
    probe_allowed, probe_reason = can_execute_startup_probe()
    if probe_allowed:
        emit_pretrade_execution_validator_trace(
            decision,
            symbol=symbol,
            side=side,
            size=quantity,
            terminal_surface="broker_manager_startup_probe",
        )
        logger.warning(
            "⚠️ Startup execution probe authorized before LIVE_ACTIVE "
            "(broker=%s symbol=%s side=%s qty=%s reason=%s)",
            broker_name,
            symbol,
            side,
            quantity,
            probe_reason,
        )
        return None

    msg = (
        "Execution authority violation: broker order submission blocked "
        f"(reason={decision.reason})"
    )
    emit_pretrade_execution_validator_trace(
        decision,
        symbol=symbol,
        side=side,
        size=quantity,
        terminal_surface="broker_manager",
    )
    # NOTE: Authority-gate denials are NOT recorded as exchange order rejections.
    # Recording them caused a feedback loop: denials → high rejection rate →
    # ExchangeKillSwitchProtector trigger → EMERGENCY_STOP → more denials.
    logger.critical(
        "🔒 %s | broker=%s symbol=%s side=%s qty=%s",
        msg,
        broker_name,
        symbol,
        side,
        quantity,
    )
    raise ExecutionBlocked(f"FATAL: {msg}")

# ── Optional: entry price store (local truth for entry prices) ─────────────
try:
    from bot.entry_price_store import get_entry_price_store as _get_eps
    _ENTRY_PRICE_STORE_AVAILABLE = True
except ImportError:
    try:
        from entry_price_store import get_entry_price_store as _get_eps
        _ENTRY_PRICE_STORE_AVAILABLE = True
    except ImportError:
        _ENTRY_PRICE_STORE_AVAILABLE = False
        _get_eps = None

# ── Execution Risk Firewall — venue health-score routing ────────────────────
try:
    from bot.execution_risk_firewall import get_execution_risk_firewall as _get_erf_bm
    _ERF_BM_AVAILABLE = True
except ImportError:
    try:
        from execution_risk_firewall import get_execution_risk_firewall as _get_erf_bm
        _ERF_BM_AVAILABLE = True
    except ImportError:
        _ERF_BM_AVAILABLE = False
        _get_erf_bm = None  # type: ignore

# Import Execution Layer Hardening (Feb 16, 2026) - CRITICAL ENFORCEMENT
# This module enforces ALL hardening requirements at the execution layer:
# 1. Position cap enforcement
# 2. Minimum position size enforcement
# 3. Average position size monitoring
# 4. Dust prevention
# These checks CANNOT be bypassed by strategy, signal engine, or broker adapters
try:
    from bot.execution_layer_hardening import get_execution_layer_hardening  # type: ignore[assignment]
    EXECUTION_HARDENING_AVAILABLE = True
    logger.info("✅ Execution Layer Hardening loaded - ENFORCING POSITION CAPS AND MINIMUMS")
except ImportError:
    try:
        from execution_layer_hardening import get_execution_layer_hardening  # type: ignore[assignment]
        EXECUTION_HARDENING_AVAILABLE = True
        logger.info("✅ Execution Layer Hardening loaded - ENFORCING POSITION CAPS AND MINIMUMS")
    except ImportError:
        EXECUTION_HARDENING_AVAILABLE = False
        logger.warning("⚠️ Execution Layer Hardening not available - POSITION CONTROLS DISABLED")
        def get_execution_layer_hardening(*args, **kwargs):  # type: ignore[misc]
            return None
        get_tier_config = None
        validate_trade_size = None
        auto_resize_trade = None

# Import Connection Stability Manager for watchdog, auto-reconnect, and HTTP pool optimisation
try:
    from bot.connection_stability_manager import get_connection_stability_manager  # type: ignore[assignment]
    CONNECTION_STABILITY_AVAILABLE = True
except ImportError:
    try:
        from connection_stability_manager import get_connection_stability_manager  # type: ignore[assignment]
        CONNECTION_STABILITY_AVAILABLE = True
    except ImportError:
        CONNECTION_STABILITY_AVAILABLE = False
        def get_connection_stability_manager(*args, **kwargs):  # type: ignore[misc]
            return None

# ── Exchange Order Validator — step-size normalisation + PERMANENT_DUST_UNSELLABLE ──
try:
    from bot.exchange_order_validator import (  # type: ignore[assignment]
        get_exchange_order_validator,
        validate_order as _eov_validate_order,
    )
    EXCHANGE_ORDER_VALIDATOR_AVAILABLE = True
    logger.info("✅ Exchange Order Validator loaded — step-size normalisation + PERMANENT_DUST_UNSELLABLE active")
except ImportError:
    try:
        from exchange_order_validator import (  # type: ignore[assignment]
            get_exchange_order_validator,
            validate_order as _eov_validate_order,
        )
        EXCHANGE_ORDER_VALIDATOR_AVAILABLE = True
        logger.info("✅ Exchange Order Validator loaded — step-size normalisation + PERMANENT_DUST_UNSELLABLE active")
    except ImportError:
        EXCHANGE_ORDER_VALIDATOR_AVAILABLE = False
        get_exchange_order_validator = None  # type: ignore
        _eov_validate_order = None  # type: ignore
        logger.warning("⚠️ Exchange Order Validator not available — order normalisation disabled")

# Module-level cache: NotionalGateConfig for exchange minimum notional checks.
# Instantiated once at import time to avoid repeated per-order construction.
try:
    from bot.minimum_notional_gate import NotionalGateConfig as _NotionalGateConfig
    _NOTIONAL_GATE_CONFIG: Optional[Any] = _NotionalGateConfig()
except ImportError:
    _NOTIONAL_GATE_CONFIG = None
    logger.warning("⚠️ MinimumNotionalGate not available — exchange minimum notional check disabled")

# Root nija logger for flushing all handlers
# Child loggers (like 'nija.broker', 'nija.multi_account') propagate to this logger
# but don't have their own handlers, so we need to flush the root logger's handlers
_root_logger = logging.getLogger('nija')

# ============================================================================
# STDOUT SUPPRESSION FOR PYKRAKENAPI (FIX - Jan 20, 2026)
# ============================================================================
# Import the shared utility for suppressing pykrakenapi's print() statements
# The pykrakenapi library uses print() instead of logging for retry messages
# ============================================================================
try:
    from bot.stdout_utils import suppress_pykrakenapi_prints
except ImportError:
    try:
        from stdout_utils import suppress_pykrakenapi_prints
    except ImportError:
        # Fallback: Define locally if import fails
        import sys
        import io
        from contextlib import contextmanager

        @contextmanager
        def suppress_pykrakenapi_prints():
            original_stdout = sys.stdout
            try:
                sys.stdout = io.StringIO()
                yield
            finally:
                sys.stdout = original_stdout

# Import custom exceptions for safety checks
try:
    from bot.exceptions import ExecutionError, BrokerMismatchError, InvalidTxidError, InvalidFillPriceError, OrderRejectedError  # type: ignore[assignment]
except ImportError:
    try:
        from exceptions import ExecutionError, BrokerMismatchError, InvalidTxidError, InvalidFillPriceError, OrderRejectedError  # type: ignore[assignment]
    except ImportError:
        # Fallback: Define locally if import fails
        class ExecutionError(Exception):
            pass
        class BrokerMismatchError(ExecutionError):
            pass
        class InvalidTxidError(ExecutionError):
            pass
        class InvalidFillPriceError(ExecutionError):
            pass
        class OrderRejectedError(ExecutionError):
            pass

# Import DelistedAssetRegistry for persistent tracking of invalid/delisted symbols
try:
    from bot.delisted_asset_registry import get_delisted_asset_registry
except ImportError:
    try:
        from delisted_asset_registry import get_delisted_asset_registry
    except ImportError:
        get_delisted_asset_registry = None

# Balance threshold constants
# Note: Gap between PROTECTION and TRADING thresholds allows small account operation:
#   - PROTECTION ($0.50): Absolute minimum to allow bot to start (hard requirement)
#   - TRADING ($10.00): Default minimum for trading (can be raised via environment variable)
#   This allows small accounts ($10-20) to trade while preventing dust-level trading
#
# ACCOUNT SIZE MODES: Can be customized via MINIMUM_TRADING_BALANCE environment variable:
#   - Small accounts: $10-15 (default, suitable for testing and small capital)
#   - Standard accounts: $25+ (better for fee efficiency and multiple positions)
#   - Large accounts: See tier-specific env files (.env.saver_tier, .env.investor_tier, etc.)
MINIMUM_BALANCE_PROTECTION = 0.50  # Absolute minimum to start (system-wide hard floor)
# Lowered to $50 to allow trading with ~$174 balance in HF scalp mode (Apr 2026).
STANDARD_MINIMUM_BALANCE = float(os.getenv('MINIMUM_TRADING_BALANCE', '50'))  # Capital gate: $50 minimum for HF scalp mode
MINIMUM_TRADING_BALANCE = STANDARD_MINIMUM_BALANCE  # Alias for backward compatibility
MIN_CASH_TO_BUY = float(os.getenv('MIN_CASH_TO_BUY', os.getenv('MIN_TRADE_USD', '10.00')))  # Minimum cash required to place a buy order — $10 for HF scalp mode
DUST_THRESHOLD_USD = 1.00  # USD value threshold for dust positions (consistent with enforcer)

# Broker-specific minimum balance requirements
# Both require the same amount (default $1, configurable via MINIMUM_TRADING_BALANCE env var) but with different priority and strategy rules:
# - Kraken: PRIMARY engine for small accounts ($10-$75 range with low-capital mode)
# - Coinbase: SECONDARY/selective (uses Coinbase-specific strategy, higher fees)
KRAKEN_MINIMUM_BALANCE = STANDARD_MINIMUM_BALANCE  # Kraken is PRIMARY for small accounts
# 🚑 FIX (Jan 24, 2026): Use environment variable for Coinbase minimum to support small accounts
# Coinbase has higher fees than Kraken, but should still support small balances when needed
# Can be overridden via COINBASE_MINIMUM_BALANCE or MINIMUM_TRADING_BALANCE environment variable
# At $10 balance, can make smaller trades; at $25+ can make multiple concurrent trades
COINBASE_MINIMUM_BALANCE = float(os.getenv('COINBASE_MINIMUM_BALANCE', STANDARD_MINIMUM_BALANCE))  # Respects env override or uses STANDARD_MINIMUM_BALANCE

# ── Exchange-scoped capital rules (Steps 2, 5, 6) ──────────────────────────
# Coinbase uses its own floors, independent of Kraken conservatism.
# Lowered to $10 for micro-cap / HF scalp mode with $174 balance (Apr 2026).
COINBASE_MIN_CAPITAL: float = float(os.getenv('COINBASE_MIN_CAPITAL', '10.0'))
COINBASE_MIN_ORDER: float = float(os.getenv('COINBASE_MIN_ORDER_USD', os.getenv('COINBASE_MIN_ORDER', '10.0')))
COINBASE_MICRO_CAP_MODE: bool = os.getenv('COINBASE_MICRO_CAP_MODE', 'true').strip().lower() in ('1', 'true', 'yes')
_SIMULATION_MODE: bool = (
    os.getenv('DRY_RUN_MODE', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
    or os.getenv('PAPER_MODE', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
)
COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR: bool = (
    _SIMULATION_MODE
    and os.getenv('COINBASE_IGNORE_GLOBAL_CAPITAL_FLOOR', 'false').strip().lower() in ('1', 'true', 'yes')
)
KRAKEN_EXECUTION_DISABLED: bool = os.getenv('KRAKEN_EXECUTION_DISABLED', 'false').strip().lower() in ('1', 'true', 'yes')
# Opt-in emergency test mode: force routing to Kraken while validating live order flow.
# Default OFF to preserve normal multi-broker safety behavior.
NIJA_FORCE_KRAKEN_ONLY_TEST: bool = (
    _SIMULATION_MODE
    and os.getenv('NIJA_FORCE_KRAKEN_ONLY_TEST', '0').strip().lower() in ('1', 'true', 'yes', 'on')
)
# Optional companion flag for tiny-balance validation runs: bypass Kraken BUY capital gates.
# Default OFF so production capital protections remain intact.
NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES: bool = (
    _SIMULATION_MODE
    and os.getenv('NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES', '0').strip().lower() in ('1', 'true', 'yes', 'on')
)

# ── Platform account active trading flags ───────────────────────────────────
# NIJA_PLATFORM_ONLY_MODE: when true, platform account is the sole active trader.
# NIJA_PLATFORM_TRADING_ENABLED: when true (default), platform account opens new positions.
# NIJA_PLATFORM_LIFT_CAPITAL_GATES is a simulation-only diagnostic override.
# Live platform accounts must satisfy the same broker-reported capital floor as
# every other account; portfolio holdings already contribute to total_funds.
NIJA_PLATFORM_ONLY_MODE: bool = os.getenv('NIJA_PLATFORM_ONLY_MODE', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
NIJA_PLATFORM_TRADING_ENABLED: bool = os.getenv('NIJA_PLATFORM_TRADING_ENABLED', 'true').strip().lower() in ('1', 'true', 'yes', 'on')
NIJA_PLATFORM_LIFT_CAPITAL_GATES: bool = (
    _SIMULATION_MODE
    and os.getenv('NIJA_PLATFORM_LIFT_CAPITAL_GATES', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
)

# ── Small account / small order flags (Apr 2026) ────────────────────────────
# Allow trading with small account balances (~$174) and small order sizes (~$10).
# Both default to True to enable HF scalp mode with limited capital.
ALLOW_SMALL_ORDERS: bool = (
    _SIMULATION_MODE
    and os.getenv('ALLOW_SMALL_ORDERS', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
)
ALLOW_SMALL_ACCOUNT_TRADING: bool = (
    _SIMULATION_MODE
    and os.getenv('ALLOW_SMALL_ACCOUNT_TRADING', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
)

# When micro-cap mode is active, Coinbase minimum balance matches COINBASE_MIN_CAPITAL ($1)
if COINBASE_MICRO_CAP_MODE:
    COINBASE_MINIMUM_BALANCE = COINBASE_MIN_CAPITAL

# ── Isolation skip sentinel (Step 6) ───────────────────────────────────────
_BROKER_ISOLATION_SKIP: Dict = {
    'status': 'broker_isolated_skip',
    'partial_fill': False,
    'filled_pct': 0.0,
}


def _check_broker_isolation(broker_type: 'BrokerType', side: str) -> Optional[Dict]:
    """Check isolation registry; return skip-result if execution should be blocked.

    This is the LAYER 1 guard inserted at the top of every broker's
    ``place_market_order``.  It replaces the pattern::

        raise RuntimeError("Capital below minimum")

    with::

        logger.warning("Broker isolated mode: non-execution broker")
        return SKIP_BROKER
    """
    try:
        try:
            from bot.broker_isolation_registry import get_broker_isolation_registry
        except ImportError:
            from broker_isolation_registry import get_broker_isolation_registry  # type: ignore
        registry = get_broker_isolation_registry()
        skip = registry.check_execution(broker_type.value, side)
        if skip is not None:
            return _BROKER_ISOLATION_SKIP
    except Exception:
        pass
    return None

# Broker health monitoring constants
# Maximum consecutive errors before marking broker unavailable
# This prevents trading when API is persistently failing
BROKER_MAX_CONSECUTIVE_ERRORS = 3

# 🔒 CAPITAL PROTECTION: Balance fetch retry configuration (Feb 2026)
# Balance fetch must retry exactly 3 times before pausing trading cycle
# This ensures we never trade with stale or missing balance data
BALANCE_FETCH_MAX_RETRIES = 3  # Exactly 3 retries as per capital protection requirements

# Hard timeout (seconds) for Kraken trade-history fetches — applies to both
# get_real_entry_price() and get_bulk_entry_prices().  If elapsed wall-clock
# time exceeds this value no further retry/page attempts are started and the
# function returns whatever it has (or None / {}).  Override via env var.
_TRADE_HISTORY_TIMEOUT_SECONDS: int = int(os.environ.get('NIJA_TRADE_HISTORY_TIMEOUT', '8'))

# TTL (seconds) for the bulk-entry-price cache stored on KrakenBroker.
# Subsequent adoption cycles within this window skip the API call entirely.
_BULK_PRICE_CACHE_TTL_SECONDS: int = int(os.environ.get('NIJA_BULK_PRICE_CACHE_TTL', '300'))

# TTL (seconds) for KrakenBroker.get_account_balance() — if the last
# successful fetch is younger than this value the cached balance is returned
# immediately, avoiding a BlockingIO Kraken API round-trip every cycle.
# Default is 55 s (5 s below the BALANCE_STABLE_SECONDS guard threshold of 60 s)
# so that a fresh API call is always made before the timing guard fires and
# blocks new entries.  Override via NIJA_KRAKEN_BALANCE_CACHE_TTL env var.
_KRAKEN_BALANCE_CACHE_TTL_SECONDS: int = int(os.environ.get('NIJA_KRAKEN_BALANCE_CACHE_TTL', '55'))

# Kraken startup delay (Jan 17, 2026) - Critical fix for nonce collisions
# This delay is applied before the first Kraken API call to ensure:
# - Nonce file exists and is initialized properly
# - No collision with other user accounts starting simultaneously
# - No parallel nonce generation during bootstrap
# Pre-connection startup delay and jitter.
#
# History: these were 10 s base + 5 s jitter to serialise multi-instance
# nonce ownership.  With the server-anchored nonce formula each manager
# independently anchors to Kraken server time, so the nonce-gap rationale
# no longer applies.  The values are now env-overridable so operators can
# tune without a redeploy; Railway single-replica deployments use the lower
# default (1 s base + 1 s jitter → 1–2 s total).
def _float_env(name: str, default: float) -> float:
    """Read a float from an env var; fall back to *default* and warn on invalid input."""
    raw = os.environ.get(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning(
            "⚠️  Invalid value for %s=%r — expected a number; using default %.1f",
            name, raw, default,
        )
        return default


def _feed_capital_authority(
    broker_key: str,
    balance: float,
    timestamp=None,
    source: str = "",
) -> None:
    """Feed a freshly-fetched balance into CapitalAuthority.

    Uses a deferred local import to avoid circular-import issues (capital_authority
    imports multi_account_broker_manager which imports broker_manager).  Any
    failure is logged as a warning so a transient import error never stops trading.

    Parameters
    ----------
    broker_key:
        Logical broker identifier (e.g. ``"kraken"`` or ``"coinbase"``).
    balance:
        Raw USD balance (positive values only).
    timestamp:
        Optional ``datetime`` observation timestamp forwarded to
        ``CapitalAuthority.feed_broker_balance``.  Defaults to *now* when
        omitted so callers can pin an explicit wall-clock instant.
    source:
        Optional caller/source label for recursion guards.
    """
    if source == "capital_authority_refresh":
        return
    if balance <= 0:
        return
    try:
        import time
        try:
            from bot.capital_authority import get_capital_authority as _get_ca
        except ImportError:
            from capital_authority import get_capital_authority as _get_ca  # type: ignore[import]
        _ca = _get_ca()
        _is_registered = getattr(_ca, "is_registered", None)
        _registration_gate = getattr(_ca, "_broker_registration_complete", None)
        if callable(_is_registered):
            _deadline = time.monotonic() + 5.0
            while time.monotonic() < _deadline:
                if _is_registered(broker_key):
                    break
                if _registration_gate is not None and not _registration_gate.is_set():
                    time.sleep(0.05)
                    continue
                time.sleep(0.05)
            if not _is_registered(broker_key):
                if _registration_gate is not None and not _registration_gate.is_set():
                    logger.info(
                        "[CapitalHook] feed deferred broker=%s: source registration still pending before startup gate opens",
                        broker_key,
                    )
                    return
                raise RuntimeError(
                    f"CapitalAuthority source not registered for broker={broker_key} within 5s"
                )
        if callable(_is_registered):
            assert _is_registered(broker_key), (
                f"CapitalAuthority source must be registered before feed for broker={broker_key}"
            )
        if _registration_gate is not None and not _registration_gate.is_set():
            logger.info(
                "[CapitalHook] feed deferred broker=%s: broker registration gate not complete yet",
                broker_key,
            )
            return
        _ca.feed_broker_balance(broker_key, balance, timestamp=timestamp)
        # Collapse eventual-consistency delay: signal the capital manager so it
        # can refresh synchronously on the feed event rather than waiting for
        # the next scheduled scan cycle.
        try:
            try:
                from bot.multi_account_broker_manager import get_broker_manager as _get_bm
            except ImportError:
                from multi_account_broker_manager import get_broker_manager as _get_bm  # type: ignore[import]
            _get_bm().refresh_capital_authority(trigger="feed_event")
        except Exception as _mabm_exc:
            logger.debug(
                "[CapitalHook] refresh_capital_authority skipped broker=%s: %s",
                broker_key,
                _mabm_exc,
            )
    except Exception as _exc:
        logger.warning(
            "⚠️ [CapitalHook] failed to register capital source broker=%s: %s",
            broker_key,
            _exc,
        )


def _feed_kraken_platform_capital_authority(
    broker: object,
    balance: float,
    timestamp=None,
) -> bool:
    """Feed Kraken capital only for the canonical PLATFORM account.

    User Kraken accounts are independently capitalized. Their balances must
    never overwrite the shared platform kraken CapitalAuthority source.
    """
    account_type = getattr(broker, "account_type", None)
    if account_type != AccountType.PLATFORM:
        logger.info(
            "KRAKEN_USER_CAPITAL_FEED_EXCLUDED account=%s balance=%.8f "
            "platform_capital_mutated=false reason=independent_account_isolation",
            getattr(broker, "account_identifier", "USER:unknown"),
            float(balance or 0.0),
        )
        return False
    _feed_capital_authority("kraken", balance, timestamp=timestamp)
    return True


def _get_authoritative_broker_balance_usd(broker_key: str) -> float:
    """Return broker balance from CapitalAuthority as the sole balance truth source."""
    key = str(broker_key or "").strip().lower()
    if not key:
        raise RuntimeError("capital_authority_lookup_failed:missing_broker_key")
    try:
        try:
            from bot.capital_authority import get_capital_authority as _get_ca
        except ImportError:
            from capital_authority import get_capital_authority as _get_ca  # type: ignore[import]
        authority = _get_ca()
    except Exception as exc:
        raise RuntimeError(f"capital_authority_lookup_failed:{exc}") from exc

    if not bool(getattr(authority, "is_hydrated", False)):
        raise RuntimeError("capital_authority_not_hydrated")

    try:
        balance = float(authority.get_raw_per_broker(key))
    except Exception as exc:
        raise RuntimeError(f"capital_authority_balance_read_failed:{exc}") from exc
    return max(0.0, balance)


KRAKEN_STARTUP_DELAY_SECONDS: float = _float_env("NIJA_KRAKEN_STARTUP_DELAY_S", 1.0)
KRAKEN_STARTUP_DELAY_JITTER:  float = _float_env("NIJA_KRAKEN_STARTUP_DELAY_JITTER_S", 1.0)
# Minimum inter-call spacing injected in _kraken_private_call() to prevent
# ultra-fast bursts that can cause nonce-ordering issues on Kraken's servers.
# Jittered: random.uniform(0.05, 0.15) seconds per call.
_KRAKEN_PRIVATE_CALL_SPACING_MIN_S: float = 0.05   # 50 ms
_KRAKEN_PRIVATE_CALL_SPACING_MAX_S: float = 0.15   # 150 ms
# Retry attempt on which to perform a single nonce reset during connect().
# Only ONE reset is applied (at this attempt) to avoid pushing the nonce too far ahead.
_KRAKEN_CONNECT_NONCE_RESET_ATTEMPT: int = 2
# Per-attempt probe jump during connect() nonce resync handshake.
# 0 = let AdaptiveNonceOffsetEngine choose (recommended); set an explicit value
# (e.g. 300_000 = 5 min) via env NIJA_NONCE_PROBE_STEP_MS to override.
_NONCE_PROBE_STEP_MS: int = int(os.environ.get("NIJA_NONCE_PROBE_STEP_MS", "0"))
# Fallback step used by the retry-loop probe jump when _NONCE_PROBE_STEP_MS==0
# (i.e. when AdaptiveOffsetEngine owns the step during the pre-flight probe but
# the retry loop still needs a concrete jump value).
_KRAKEN_CONNECT_PROBE_FALLBACK_MS: int = 300_000   # 5 min

# ── Platform-first gate ───────────────────────────────────────────────────────
# When the Kraken PLATFORM account connects successfully, it sets this Event so
# that USER accounts waiting in connect() can proceed.  USER accounts wait on
# this flag indefinitely — they proceed only when the platform connects or raises
# a hard failure.  Set NIJA_USER_PLATFORM_WAIT to a positive integer (seconds)
# to impose an upper limit.
#
# Rule: Kraken is extremely sensitive to clock drift and nonce ordering.
# The platform account MUST connect and stabilise its nonce FIRST.
# User accounts connecting simultaneously risk nonce-window collisions.
class KrakenStartupFSM:
    """Single source of truth for the Kraken platform startup sequence.

    States (startup is linear; runtime authority loss may demote CONNECTED):

        IDLE → CONNECTING → NONCE_READY → CAPITAL_READY → CONNECTED   (success path)
        IDLE → CONNECTING → FAILED                    (failure path)
        CONNECTED → FAILED → CONNECTING               (runtime recovery path)

    Principle: **event = truth, state = derived.**

    The two ``threading.Event`` objects are the authoritative primitives.
    Every boolean helper (``is_connected``, ``is_failed``, …) is a pure read of
    those events.  This eliminates the three-write race that existed when
    ``_platform_ready_flag`` (bool) + ``_connection_already_complete`` (bool) +
    ``_PLATFORM_KRAKEN_READY`` (Event) were set in three separate statements and
    could be observed in partial state by concurrent USER threads.
    """

    def __init__(self) -> None:
        self._connected: threading.Event = threading.Event()
        self._failed: threading.Event = threading.Event()
        self._nonce_ready: threading.Event = threading.Event()
        self._capital_ready: threading.Event = threading.Event()
        # Lightweight "in-flight" marker — NOT the authoritative state.
        self._connecting: bool = False
        self._lock: threading.Lock = threading.Lock()

    # ── Transitions (all writes go through here) ──────────────────────────────

    def begin_platform_boot(self) -> None:
        """Start a fresh PLATFORM boot attempt from a deterministic baseline.

        No-op once CONNECTED is reached; that stable state is intentionally
        immutable for the lifetime of the process.
        """
        with self._lock:
            if not self._connected.is_set():
                self._failed.clear()
                self._nonce_ready.clear()
                self._capital_ready.clear()
                self._connecting = True
            else:
                logger.debug(
                    "KrakenStartupFSM.begin_platform_boot: ignored because state is CONNECTED"
                )

    def mark_connecting(self) -> None:
        """Backward-compatible alias for begin_platform_boot()."""
        self.begin_platform_boot()

    def mark_nonce_ready(self) -> None:
        """Signal that nonce startup calibration is complete for this boot attempt."""
        with self._lock:
            if self._connecting and not self._failed.is_set() and not self._connected.is_set():
                self._nonce_ready.set()
            else:
                logger.debug(
                    "KrakenStartupFSM.mark_nonce_ready: ignored (connecting=%s failed=%s connected=%s)",
                    self._connecting,
                    self._failed.is_set(),
                    self._connected.is_set(),
                )

    def mark_connected(self) -> None:
        """Atomically signal CONNECTED — wakes all waiting USER threads instantly.

        This is a single atomic ``Event.set()`` call.  There is no window in
        which ``is_connected`` can be True while other guards are still False.

        Note: ``_capital_ready`` is intentionally NOT set here.  Capital
        readiness is only set by an explicit ``mark_capital_ready()`` call
        once the capital authority bootstrap has completed, preventing the FSM
        from falsely reporting capital-ready before balances are validated.
        """
        with self._lock:
            self._connecting = False
            # A successful authenticated reconnect supersedes a prior FAILED
            # attempt.  Clear the failure latch atomically with the nonce-ready
            # transition so capital_ready and USER waiters observe one coherent
            # CONNECTED state.
            self._failed.clear()
            self._nonce_ready.set()
            self._connected.set()

    def mark_failed(self) -> None:
        """Atomically signal FAILED and revoke any stale CONNECTED latch.

        Startup CONNECTED is a stable success latch only while the live broker
        retains private writer/nonce authority.  Runtime authority loss must
        clear it so platform waiters and USER accounts cannot proceed from a
        historical handshake after the platform broker has been demoted.
        """
        with self._lock:
            self._connecting = False
            self._connected.clear()
            self._nonce_ready.clear()
            self._capital_ready.clear()
            self._failed.set()

    def reset(self) -> None:
        """Reset to IDLE so a retry can start fresh.

        Safe to call only before CONNECTED is reached; calling after
        ``mark_connected()`` is a no-op to protect the stable state.
        """
        with self._lock:
            if not self._connected.is_set():
                self._failed.clear()
                self._nonce_ready.clear()
                self._capital_ready.clear()
                self._connecting = False

    # ── Queries (read-only, derived from events) ───────────────────────────────

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    @property
    def is_failed(self) -> bool:
        # The FSM invariant ensures _connected and _failed are mutually exclusive
        # (mark_connected() and mark_failed() each hold _lock while clearing
        # _connecting, and neither unsets the other event).  The ``not connected``
        # guard is a defensive belt-and-suspenders check so that if external code
        # ever calls both in sequence, is_failed() returns False rather than True
        # while the broker is actually usable.
        return self._failed.is_set() and not self._connected.is_set()

    @property
    def is_connecting(self) -> bool:
        with self._lock:
            return (
                self._connecting
                and not self._connected.is_set()
                and not self._failed.is_set()
            )

    @property
    def is_nonce_ready(self) -> bool:
        with self._lock:
            return self._nonce_ready.is_set() and not self._failed.is_set()

    @property
    def is_capital_ready(self) -> bool:
        with self._lock:
            return self._capital_ready.is_set() and not self._failed.is_set()

    def mark_capital_ready(self) -> None:
        """Signal that capital authority has been refreshed and validated.

        May be called after ``mark_connected()`` — the guard only rejects
        calls when the FSM is in a FAILED state, so that the explicit
        capital-authority callback at the end of the bootstrap pipeline
        (which runs after ``mark_connected()``) is never silently ignored.
        """
        with self._lock:
            if not self._failed.is_set():
                self._capital_ready.set()
            else:
                logger.debug(
                    "KrakenStartupFSM.mark_capital_ready: ignored (failed=%s)",
                    self._failed.is_set(),
                )

    # ── Blocking wait (called by USER accounts) ────────────────────────────────

    def wait_connected(self, timeout: Optional[float] = None) -> bool:
        """Block until CONNECTED or FAILED.

        Returns ``True`` only on CONNECTED; ``False`` on FAILED or timeout.

        ``timeout=None`` (default) means *indefinite* — the call returns only
        when the FSM transitions to CONNECTED or FAILED, never on a time-limit.
        ``timeout=0.0`` is a non-blocking probe.

        USER threads stay parked here across all nonce retries that the
        PLATFORM account may need — they are unblocked only by a single
        ``mark_connected()`` call, which guarantees deterministic startup
        regardless of how many retry cycles occur.

        Implementation note: the loop uses a 1-second wake-up ceiling even for
        the indefinite case so that the ``_failed`` event can be detected promptly.
        Python's ``threading.Event`` does not support waiting on two events
        simultaneously, so short-polling is the cleanest cross-version solution.
        """
        if self._connected.is_set():
            return True
        if self._failed.is_set():
            return False
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        _wait_started = time.monotonic()
        _timeout_logged = False
        while True:
            remaining = (
                max(0.0, deadline - time.monotonic())
                if deadline is not None
                else 1.0  # wake every 1 s to check _failed (see note above)
            )
            if self._connected.wait(timeout=min(remaining, 1.0)):
                return True
            if not _timeout_logged and (time.monotonic() - _wait_started) >= 30.0:
                logger.critical("TIMEOUT_WAITING_FOR_BROKER_READY")
                try:
                    from bot.bootstrap_utils import dump_startup_state
                except ImportError:
                    try:
                        from bootstrap_utils import dump_startup_state  # type: ignore[import]
                    except ImportError:
                        dump_startup_state = None  # type: ignore[assignment]
                if dump_startup_state is not None:
                    dump_startup_state("broker_wait_connected")
                _timeout_logged = True
            if self._failed.is_set():
                return False
            if deadline is not None and time.monotonic() >= deadline:
                if not _timeout_logged:
                    logger.critical("TIMEOUT_WAITING_FOR_BROKER_READY")
                    try:
                        from bot.bootstrap_utils import dump_startup_state
                    except ImportError:
                        try:
                            from bootstrap_utils import dump_startup_state  # type: ignore[import]
                        except ImportError:
                            dump_startup_state = None  # type: ignore[assignment]
                    if dump_startup_state is not None:
                        dump_startup_state("broker_wait_connected")
                return False


# Module-level singleton — one FSM per process, shared by all KrakenBroker
# instances.  USER KrakenBroker instances call ``wait_connected()``; the
# PLATFORM KrakenBroker instance calls ``mark_connecting()`` /
# ``mark_connected()`` / ``mark_failed()``.
_KRAKEN_STARTUP_FSM: KrakenStartupFSM = KrakenStartupFSM()

_env_wait = os.environ.get("NIJA_USER_PLATFORM_WAIT", "0")
_USER_PLATFORM_WAIT_S: Optional[int] = int(_env_wait) if _env_wait.strip().isdigit() and int(_env_wait) > 0 else None

# ── Global platform-broker registry guard ────────────────────────────────────
# Tracks whether a PLATFORM broker of each type has already been initialised
# in this process.  The guard prevents a second instantiation from racing with
# the first one (e.g. when TradingStrategy and a background thread both enter
# the broker-creation path before the first instance is registered).
#
# Usage (in MultiAccountBrokerManager.initialize_platform_brokers):
#
#   with _PLATFORM_BROKER_REGISTRY_LOCK:
#       if GLOBAL_PLATFORM_BROKERS["coinbase"]:
#           return _PLATFORM_BROKER_INSTANCES.get("coinbase")
#       GLOBAL_PLATFORM_BROKERS["coinbase"] = True
#       broker = CoinbaseBroker()
#       _PLATFORM_BROKER_INSTANCES["coinbase"] = broker
#
# Keys must match the lowercase BrokerType.value strings used throughout the
# codebase ("coinbase", "kraken", "okx", "binance", "alpaca").
GLOBAL_PLATFORM_BROKERS: Dict[str, bool] = {
    "coinbase": False,
    "kraken":   False,
    "okx":      False,
    "binance":  False,
    "alpaca":   False,
}
# Stores the actual singleton broker instance once created.
_PLATFORM_BROKER_INSTANCES: Dict[str, "BaseBroker"] = {}
# Tracks whether the initial connect() lifecycle has completed for each broker.
# Distinct from GLOBAL_PLATFORM_BROKERS (instance exists) so that a second call
# to initialize_platform_brokers() can skip connect() even when the instance flag
# was set in a previous run.
_PLATFORM_BROKER_CONNECTED: Dict[str, bool] = {
    "coinbase": False,
    "kraken":   False,
    "okx":      False,
    "binance":  False,
    "alpaca":   False,
}
# Protects all three dicts from concurrent reads/writes during startup.
_PLATFORM_BROKER_REGISTRY_LOCK: threading.Lock = threading.Lock()


def get_platform_broker(key: str) -> "Optional[BaseBroker]":
    """Return the singleton platform broker for *key* (e.g. ``"coinbase"``).

    Returns ``None`` when the broker has not been initialised yet.  Callers
    must not call ``connect()`` on the returned object — connection lifecycle
    is owned exclusively by
    ``MultiAccountBrokerManager.initialize_platform_brokers()``.
    """
    return _PLATFORM_BROKER_INSTANCES.get(key)


def register_platform_broker(key: str, broker: "BaseBroker", connected: bool = True) -> None:
    """Register a platform broker instance in the global registry.

    This is the **public** API for writing into the registry.  It is
    intended for use by the fallback/standalone paths in
    ``CoinbaseBrokerAdapter`` and similar modules that construct a broker
    without going through ``MultiAccountBrokerManager.initialize_platform_brokers()``.

    Args:
        key:       Lowercase broker key matching ``BrokerType.value``
                   (e.g. ``"coinbase"``).
        broker:    Fully-constructed broker instance to register.
        connected: Whether the broker's ``connect()`` lifecycle has already
                   completed successfully.  Defaults to ``True`` so callers
                   that call this after a successful ``broker.connect()`` do
                   not need to pass the flag explicitly.
    """
    with _PLATFORM_BROKER_REGISTRY_LOCK:
        GLOBAL_PLATFORM_BROKERS[key] = True
        _PLATFORM_BROKER_INSTANCES[key] = broker
        if connected:
            _PLATFORM_BROKER_CONNECTED[key] = True

# Credential validation constants
PLACEHOLDER_PASSPHRASE_VALUES = [
    'your_passphrase', 'YOUR_PASSPHRASE',
    'passphrase', 'PASSPHRASE',
    'your_password', 'YOUR_PASSWORD',
    'password', 'PASSWORD'
]

# Regex that detects unfilled placeholder values in API credentials (e.g.
# "your_kraken_api_key_here", "your_kraken_private_key_here", "<your-secret>").
# Anchored so real keys that happen to start with a common word are NOT flagged.
# Bracketed groups use negated char classes (e.g. [^>]+) to prevent backtracking
# and ensure only exact delimited values match (e.g. "<foo>" but not "abc<foo>").
# "none" / "null" are anchored by ^...$ so they only match when the entire
# credential value is that word, not when a real key starts with it.
_KRAKEN_PLACEHOLDER_RE = re.compile(
    r"^(your[_\-]?.*|replace[_\-]?.*|change[_\-]?me?|insert[_\-]?.*|fill[_\-]?.*|"
    r"xxx+|placeholder.*|example.*|sample.*|testkey|test[_\-]api|test[_\-]secret|"
    r"dummy.*|fake.*|todo.*|none|null|n/?a|"
    r"<[^>]+>|\[[^\]]+\]|\{[^}]+\}|api[_\-]?key|api[_\-]?secret|key[_\-]?here|"
    r"secret[_\-]?here|\*+)$",
    re.IGNORECASE,
)

# Logging constants
LOG_SEPARATOR = "=" * 70

# First trade tracking flag (for legal/operational protection)
# This flag ensures the "FIRST LIVE TRADE" banner is displayed only once per bot session
_FIRST_TRADE_EXECUTED = False
_FIRST_TRADE_LOCK = threading.Lock()

# ── Market scanning / cycle timing constants (NIJA Profit Mode) ──────────────
# Reduce the number of markets scanned per cycle from 150 → 50 so each
# rotation completes in 8–10 min instead of 30–38 min, keeping prices fresh
# and capturing fast volatility on micro-cap accounts.
MARKETS_PER_SCAN: int = 50

# Rate-limit intervals for MICRO_CAP accounts ($20–$100).
# These mirror the values in kraken_rate_profiles.py KrakenRateMode.MICRO_CAP
# and are exposed here so broker-level logic can reference them directly.
ENTRY_INTERVAL_MICRO_CAP: int = 30    # seconds between entry orders
MONITOR_INTERVAL_MICRO_CAP: int = 60  # seconds between balance/position checks


# ============================================================================
# BROKER-AWARE SYMBOL NORMALIZATION (FIX #1 - Jan 19, 2026)
# ============================================================================
# Each exchange uses different symbol formats:
# - Coinbase:  ETH-USD, ETH-USDT, ETH-USDC (dash separator)
# - Kraken:    ETH-USD, ETH-USDT (dash separator, internally XETHZUSD/XXBTZUSD)
# - Binance:   ETHUSDT, ETHBUSD (no separator, includes BUSD)
# - OKX:       ETH-USDT (dash separator, prefers USDT over USD)
#
# Common mistakes that cause failures:
# - Using Binance symbols (ETH.BUSD) on Kraken → Kraken doesn't support BUSD
# - Using generic symbols without broker-specific mapping → Invalid product errors
#
# This function ensures symbols are properly formatted for each broker.
# ============================================================================

def normalize_symbol_for_broker(symbol: str, broker_name: str) -> str:
    """
    Normalize a trading symbol to the format expected by a specific broker.

    This prevents cross-broker symbol compatibility issues like trying to
    trade Binance-only pairs (BUSD) on Kraken, or using wrong separators.

    Args:
        symbol: Input symbol in any format (ETH-USD, ETH.BUSD, ETHUSDT, etc.)
        broker_name: Broker name ('coinbase', 'kraken', 'binance', 'okx', etc.)

    Returns:
        Normalized symbol in broker-specific format

    Examples:
        normalize_symbol_for_broker("ETH.BUSD", "kraken") → "ETH-USD"
        normalize_symbol_for_broker("ETH-USD", "kraken") → "ETH-USD"
        normalize_symbol_for_broker("ETHUSDT", "coinbase") → "ETH-USD"
        normalize_symbol_for_broker("BTC-USD", "binance") → "BTCUSDT"
    """
    if not symbol or not broker_name:
        return symbol

    broker_name = broker_name.lower()
    symbol_upper = symbol.upper()

    # Extract base and quote currencies from various formats
    # Handle formats: ETH-USD, ETH.BUSD, ETHUSDT, ETH/USD
    base = None
    quote = None

    # Split on common separators
    if '-' in symbol_upper:
        parts = symbol_upper.split('-')
        base, quote = parts[0], parts[1] if len(parts) > 1 else 'USD'
    elif '/' in symbol_upper:
        parts = symbol_upper.split('/')
        base, quote = parts[0], parts[1] if len(parts) > 1 else 'USD'
    elif '.' in symbol_upper:
        parts = symbol_upper.split('.')
        base, quote = parts[0], parts[1] if len(parts) > 1 else 'USD'
    else:
        # No separator - try to detect common patterns
        # Most common: ETHUSDT, BTCUSDT, ETHBUSD
        if symbol_upper.endswith('USDT'):
            base = symbol_upper[:-4]
            quote = 'USDT'
        elif symbol_upper.endswith('BUSD'):
            base = symbol_upper[:-4]
            quote = 'BUSD'
        elif symbol_upper.endswith('USDC'):
            base = symbol_upper[:-4]
            quote = 'USDC'
        elif symbol_upper.endswith('USD'):
            base = symbol_upper[:-3]
            quote = 'USD'
        else:
            # Can't parse - return as-is
            return symbol

    # CRITICAL: Map BUSD (Binance-only) to supported stablecoins
    # Kraken, Coinbase, OKX don't support BUSD
    if quote == 'BUSD':
        if broker_name == 'kraken':
            quote = 'USD'  # Kraken prefers native USD
        elif broker_name == 'coinbase':
            quote = 'USD'  # Coinbase prefers native USD
        elif broker_name == 'okx':
            quote = 'USDT'  # OKX prefers USDT
        elif broker_name == 'binance':
            quote = 'BUSD'  # Keep BUSD for Binance
        else:
            quote = 'USD'  # Default to USD for unknown brokers

    # Broker-specific formatting
    if broker_name == 'kraken':
        # Kraken: ETH-USD (dash separator, matches kraken_symbol_mapper expectations)
        return f"{base}-{quote}"

    elif broker_name == 'coinbase':
        # Coinbase format: ETH-USD, BTC-USDT (dash separator)
        # NOTE: Coinbase supports both USD and USDT/USDC pairs
        # We don't auto-convert USDC/USDT to USD because some assets
        # may only have USDT/USDC pairs available, not USD
        return f"{base}-{quote}"

    elif broker_name == 'binance':
        # Binance format: ETHUSDT, BTCBUSD (no separator)
        return f"{base}{quote}"

    elif broker_name == 'okx':
        # OKX format: ETH-USDT, BTC-USDT (dash separator, prefers USDT)
        # Convert USD to USDT for OKX
        if quote == 'USD':
            quote = 'USDT'
        return f"{base}-{quote}"

    elif broker_name == 'alpaca':
        # Alpaca format: varies, but generally handles standard formats
        # Keep dash separator
        return f"{base}-{quote}"

    else:
        # Unknown broker - return with dash separator (most common)
        return f"{base}-{quote}"

# Rate limiting retry constants
# UPDATED (Jan 10, 2026): Significantly increased 403 error delays to prevent persistent API blocks
# 403 "Forbidden Too many errors" indicates API key is temporarily banned - needs longer cooldown
RATE_LIMIT_MAX_RETRIES = 3  # Maximum retries for rate limit errors (reduced from 6)
RATE_LIMIT_BASE_DELAY = 5.0  # Base delay in seconds for exponential backoff on 429 errors
FORBIDDEN_BASE_DELAY = 60.0  # Fixed delay for 403 "Forbidden" errors (increased from 30s to 60s for API key temporary ban)
FORBIDDEN_JITTER_MAX = 30.0   # Maximum additional random delay for 403 "Forbidden" errors (60-90s total, increased from 30-45s)

# Fallback market list - popular crypto trading pairs used when API fails
FALLBACK_MARKETS = [
    'BTC-USD', 'ETH-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD',
    'DOGE-USD', 'MATIC-USD', 'DOT-USD', 'LINK-USD', 'UNI-USD',
    'AVAX-USD', 'ATOM-USD', 'LTC-USD', 'NEAR-USD', 'ALGO-USD',
    'XLM-USD', 'HBAR-USD', 'APT-USD', 'ARB-USD', 'OP-USD',
    'INJ-USD', 'SUI-USD', 'TIA-USD', 'SEI-USD', 'RUNE-USD',
    'FET-USD', 'IMX-USD', 'RENDER-USD', 'GRT-USD', 'AAVE-USD',
    'MKR-USD', 'SNX-USD', 'CRV-USD', 'LDO-USD', 'COMP-USD',
    'SAND-USD', 'MANA-USD', 'AXS-USD', 'FIL-USD', 'VET-USD',
    'ICP-USD', 'FLOW-USD', 'EOS-USD', 'XTZ-USD', 'THETA-USD',
    'ZEC-USD', 'ETC-USD', 'BAT-USD', 'ENJ-USD', 'CHZ-USD'
]


def _serialize_object_to_dict(obj) -> Dict:
    """
    Safely convert any object to a dictionary for JSON serialization.
    Handles nested objects, dataclasses, and Coinbase SDK response objects.

    Args:
        obj: Any object to convert

    Returns:
        dict: Flattened dictionary representation
    """
    if obj is None:
        return {}

    if isinstance(obj, dict):
        return obj

    # If it's already a string that looks like JSON/dict, try to parse
    if isinstance(obj, str):
        try:
            return json.loads(obj)
        except Exception:
            try:
                import ast
                return ast.literal_eval(obj)
            except Exception:
                return {"_raw": obj, "_type": type(obj).__name__}

    # Try JSON serialization first (handles dataclasses with json.JSONEncoder)
    try:
        json_str = json.dumps(obj, default=str)
        return json.loads(json_str)
    except Exception:
        pass

    # Fallback: convert object attributes
    try:
        result = {}
        if hasattr(obj, '__dict__'):
            for key, value in obj.__dict__.items():
                # Recursively serialize nested objects
                if isinstance(value, (dict, list, str, int, float, bool, type(None))):
                    result[key] = value
                else:
                    # For nested objects, convert to string representation
                    result[key] = str(value)
        return result
    except Exception:
        # Last resort: convert to string
        return {"_object": str(obj), "_type": type(obj).__name__}

class BrokerType(Enum):
    COINBASE = "coinbase"
    BINANCE = "binance"
    KRAKEN = "kraken"
    OKX = "okx"
    INTERACTIVE_BROKERS = "interactive_brokers"
    TD_AMERITRADE = "td_ameritrade"
    ALPACA = "alpaca"
    TRADIER = "tradier"


class AccountType(Enum):
    """
    Account type for separating platform (Nija system) from user accounts.

    PLATFORM: Nija platform account that controls the system
    USER: Individual user/investor accounts
    """
    PLATFORM = "platform"
    USER = "user"


class BaseBroker(ABC):
    """Base class for all broker integrations"""

    def __init__(self, broker_type: BrokerType, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        self.broker_type = broker_type
        self.account_type = account_type  # PLATFORM or USER account
        self.user_id = user_id  # User identifier for USER accounts (None for PLATFORM)
        self.connected = False
        self.credentials_configured = False  # Track if credentials were provided
        self.last_connection_error = None  # Track last connection error for troubleshooting
        self.exit_only_mode = False  # Default: not in exit-only mode (can be overridden by subclasses)
        self.mode = "ACTIVE"  # Broker deployment mode: "ACTIVE" = tradable, "PASSIVE" = track-only (balance below deployable threshold)
        self._has_balance_payload = False
        try:
            _hydration_interval = float(os.getenv("NIJA_ACCOUNT_HYDRATED_LOG_INTERVAL_S", "300"))
        except (TypeError, ValueError):
            _hydration_interval = 300.0
        self._account_hydrated_log_interval_s = max(30.0, _hydration_interval)
        self._account_hydrated_log_next_at = 0.0
        self._account_hydrated_log_lock = threading.Lock()

        # ── Quarantine state (broker-instance level) ─────────────────────────
        # Set by clear_kraken_broker_quarantine() / _on_kraken_nonce_quarantine().
        # `quarantined` mirrors the module-level _kraken_quarantine_active flag
        # so external code can inspect individual broker instances without reading
        # the module global.  `quarantine_until` is reserved for time-bounded
        # quarantines (0 = permanent until explicitly cleared).  `error_count`
        # is the consecutive-error counter driving quarantine escalation.
        self.quarantined: bool = False
        self.quarantine_until: float = 0.0   # epoch seconds; 0 = not time-bounded
        self.error_count: int = 0
        
        # Initialize circuit breaker for this broker
        if CIRCUIT_BREAKER_AVAILABLE:
            broker_name = f"{broker_type.value}_{account_type.value}"
            if user_id:
                broker_name = f"{broker_name}_{user_id}"
            self.circuit_breaker = get_circuit_breaker(broker_name)
        else:
            self.circuit_breaker = None
    
    def get_broker_health_state(self) -> Optional[str]:
        """
        Get current broker health state.
        
        Returns:
            str: Health state ('healthy', 'degraded', 'offline') or None if unavailable
        """
        if self.circuit_breaker:
            return self.circuit_breaker.get_health_state().value
        return None
    
    def is_trading_allowed(self) -> bool:
        """
        Check if trading is allowed based on broker health.
        
        Returns:
            bool: True if trading allowed, False if broker offline
        """
        if self.circuit_breaker:
            return self.circuit_breaker.is_trading_allowed()
        return self.connected  # Fallback to connection state
    
    def get_circuit_breaker_status(self) -> Optional[Dict]:
        """
        Get circuit breaker status for monitoring.
        
        Returns:
            dict: Status information or None if unavailable
        """
        if self.circuit_breaker:
            return self.circuit_breaker.get_status()
        return None

    def has_balance_payload(self) -> bool:
        """Return whether this broker has observed a real balance payload this session."""
        return bool(self._has_balance_payload)

    def _log_account_hydrated_gate(self) -> None:
        """Emit hydration gate CRITICAL log at most once per configured interval."""
        now = time.time()
        with self._account_hydrated_log_lock:
            if now < self._account_hydrated_log_next_at:
                return
            self._account_hydrated_log_next_at = now + self._account_hydrated_log_interval_s

        account_key = f"hydrated:{getattr(self, 'account_identifier', getattr(self, 'account_type', 'PLATFORM'))}"
        if not _should_emit_critical_log(account_key, self._account_hydrated_log_interval_s):
            return

        logger.critical("ACCOUNT HYDRATED — STARTUP CAPITAL GATE CAN NOW ADVANCE")
    def has_balance_payload_for_capital(self) -> bool:
        """
        Return True when a usable balance payload exists for capital accounting.

        Contract: this is a payload-presence check, not a positivity check; a
        legitimate zero balance is still a valid payload.

        Payload sources (in precedence order):
            1) ``get_balance_fetch_timestamp()`` when the broker exposes it
            2) ``_last_known_balance`` cache populated by balance fetch paths
            3) ``_balance_cache`` payload cache used by some broker adapters
        """
        try:
            ts_getter = getattr(self, "get_balance_fetch_timestamp", None)
            if callable(ts_getter) and ts_getter() is not None:
                return True
        except Exception:
            pass

        if getattr(self, "_last_known_balance", None) is not None:
            return True
        if getattr(self, "_balance_cache", None) is not None:
            return True
        return False

    def is_ready_for_capital(self) -> bool:
        """
        Single-source readiness contract for capital eligibility.

        A broker is eligible to contribute capital when it has a balance
        payload — i.e. it has completed at least one successful balance fetch
        this session.

        **Why ``self.connected`` is intentionally NOT checked here:**
        The PLATFORM KrakenBroker sets ``connected = False`` until
        ``mark_connected()`` fires (which only happens *after* the capital
        authority confirms a non-zero balance).  Requiring ``connected = True``
        here creates a circular deadlock:

            connect()
              └─▶ resolve_startup_capital_invariant()
                    └─▶ _is_broker_ready_for_capital()  # needs connected=True
                          └─▶ is_ready_for_capital()   # connected=False → False
                                ← broker excluded from broker_map
                                ← total_capital = $0
                                ← NOT READY → timeout → trading halted

        Balance-payload presence is the correct gate: if the broker fetched a
        balance (even a zero balance), it is alive and can contribute to the
        capital picture.  The ``connected`` flag is separately gated by the
        trading execution layers and does not need to be duplicated here.

        Kraken additionally requires a non-terminal FSM state so that a
        permanently failed / revoked-key broker cannot accidentally contribute
        stale cached capital.
        """
        if not self.has_balance_payload_for_capital():
            return False
        if self.broker_type != BrokerType.KRAKEN:
            return True
        # Kraken eligibility: allow capital ingestion in CONNECTING (startup
        # balance fetch in flight), CONNECTED (steady state), and even FAILED
        # (lets the refresh escape a FAILED loop while the broker is alive).
        return (
            _KRAKEN_STARTUP_FSM.is_connected
            or _KRAKEN_STARTUP_FSM.is_connecting
            or _KRAKEN_STARTUP_FSM.is_failed
        )

    @abstractmethod
    def connect(self) -> bool:
        """Establish connection to broker"""
        pass

    @abstractmethod
    def get_account_balance(self) -> float:
        """Get USD trading balance. Must be implemented by each broker."""
        pass

    @abstractmethod
    def get_positions(self) -> List[Dict]:
        """Get open positions. Must be implemented by each broker."""
        pass

    @abstractmethod
    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False
    ) -> Dict:
        """
        Place market order. Must be implemented by each broker.

        Args:
            symbol: Trading symbol
            side: 'buy' or 'sell'
            quantity: Order size
            size_type: 'quote' (USD) or 'base' (crypto quantity)
            ignore_balance: Bypass balance validation (EMERGENCY ONLY)
            ignore_min_trade: Bypass minimum trade size validation (EMERGENCY ONLY)
            force_liquidate: Bypass ALL validation (EMERGENCY ONLY)
        """
        pass

    @abstractmethod
    def get_available_markets(self) -> List[str]:
        """
        Return the list of tradeable market symbols for this broker.

        Heartbeat verification uses this to select a candidate symbol without
        becoming dependent on metadata, exchange catalog state, or any optional
        capability beyond authenticated order submission.

        Implementations MUST:
        - Return a non-empty list when the broker is connected and markets are
          discoverable.
        - Return a non-empty fallback list when discovery fails (never raise).

        Returns:
            List of trading-pair strings in broker-native format (e.g. 'BTC-USD').
        """
        pass

    def _call_with_circuit_breaker(self, func, *args, **kwargs):
        """
        Execute broker API call with circuit breaker protection.
        
        Args:
            func: Function to call
            *args: Positional arguments for function
            **kwargs: Keyword arguments for function
        
        Returns:
            Result from function
        
        Raises:
            Exception: If circuit is open or call fails
        """
        if self.circuit_breaker:
            return self.circuit_breaker.call_with_circuit_breaker(func, *args, **kwargs)
        else:
            # No circuit breaker, call directly
            return func(*args, **kwargs)

    def close_position(self, symbol: str, base_size: Optional[float] = None, **kwargs) -> Dict:
        """Default implementation calls place_market_order. Brokers can override."""
        quantity = kwargs.get('quantity', base_size)
        side = kwargs.get('side', 'sell')
        size_type = kwargs.get('size_type', 'base')
        if quantity is None:
            raise ValueError("close_position requires a quantity or base_size")
        return self.place_market_order(symbol, side, quantity, size_type)

    def get_asset_balance(self, base_asset: str) -> float:
        """Return the held quantity of *base_asset* (e.g. 'BTC', 'ETH').

        Default implementation scans ``get_positions()`` for any entry whose
        symbol starts with *base_asset* and returns its ``quantity`` /
        ``base_size`` / ``size`` field.  Brokers with a dedicated balance API
        should override this method.

        Returns 0.0 when the asset is not found or on any error.
        """
        try:
            positions = self.get_positions() or []
            for pos in positions:
                sym = pos.get('symbol', '')
                # Accept both "BTC-USD" and "BTC/USD" notations
                pos_base = sym.split('-')[0].split('/')[0]
                if pos_base.upper() == base_asset.upper():
                    # Use explicit None checks so a legitimate 0.0 holding
                    # does not accidentally trigger the next fallback field.
                    for field in ('quantity', 'base_size', 'size'):
                        val = pos.get(field)
                        if val is not None:
                            return float(val)
                    return 0.0
        except Exception as exc:
            logging.warning(
                "get_asset_balance(%s): error scanning positions: %s",
                base_asset, exc,
            )
        return 0.0

    def cancel_all_orders(self) -> int:
        """Cancel all open orders. Optional method, brokers can override.

        Default implementation uses duck typing: if the broker exposes
        ``get_open_orders()`` and ``cancel_order(order_id)`` methods they are
        called to enumerate and cancel every open order. Returns 0 when
        neither method is available.

        Returns:
            int: Number of orders successfully cancelled.
        """
        cancelled = 0
        try:
            _get_orders = getattr(self, 'get_open_orders', None)
            if callable(_get_orders):
                orders = _get_orders()
                _cancel = getattr(self, 'cancel_order', None)
                if not isinstance(orders, list):
                    orders = []
                for order in orders:
                    order_id = (
                        order.get('order_id') or order.get('id') or order.get('txid')
                    )
                    if order_id and callable(_cancel):
                        try:
                            if _cancel(order_id):
                                cancelled += 1
                        except Exception:
                            pass
        except Exception as e:
            logging.warning(f"cancel_all_orders: error listing/cancelling orders: {e}")
        return cancelled

    def get_candles(self, symbol: str, timeframe: str, count: int) -> List[Dict]:
        """Get candle data. Optional method, brokers can override."""
        return []

    def get_current_price(self, symbol: str) -> float:
        """Get current price. Optional method, brokers can override."""
        return 0.0

    def get_total_capital(self, include_positions: bool = True) -> Dict:
        """
        Get total capital including both free balance and open position values.

        PRO MODE Feature: Default implementation for brokers that don't override.

        Args:
            include_positions: If True, includes position values in total capital (default True)

        Returns:
            dict: Capital breakdown with keys:
                - free_balance: Available USD/USDC for new trades
                - position_value: Total USD value of all open positions
                - total_capital: free_balance + position_value
                - positions: List of positions with values
                - position_count: Number of open positions
        """
        try:
            # Get free balance
            free_balance = self.get_account_balance()

            # Get positions and calculate their values
            positions = self.get_positions()
            position_value_total = 0.0
            position_details = []

            if include_positions:
                for pos in positions:
                    symbol = pos.get('symbol')
                    quantity = pos.get('quantity', 0)

                    if not symbol or quantity <= 0:
                        continue

                    # Get current price for position
                    try:
                        price = self.get_current_price(symbol)
                        if price > 0:
                            value = quantity * price
                            position_value_total += value
                            position_details.append({
                                'symbol': symbol,
                                'quantity': quantity,
                                'price': price,
                                'value': value
                            })
                    except Exception:
                        continue

            total_capital = free_balance + position_value_total

            return {
                'free_balance': free_balance,
                'position_value': position_value_total,
                'total_capital': total_capital,
                'positions': position_details,
                'position_count': len(position_details)
            }

        except Exception:
            return {
                'free_balance': 0.0,
                'position_value': 0.0,
                'total_capital': 0.0,
                'positions': [],
                'position_count': 0
            }

    def get_market_data(self, symbol: str, timeframe: str = '5m', limit: int = 100) -> Dict:
        """Get market data. Optional method, brokers can override."""
        candles = self.get_candles(symbol, timeframe, limit)
        return {'candles': candles}

    def supports_asset_class(self, asset_class: str) -> bool:
        """Check if broker supports asset class. Optional method, brokers can override."""
        return False

    def supports_symbol(self, symbol: str) -> bool:
        """
        Check if broker supports a given trading symbol.

        This is a critical safety check to prevent attempting trades on unsupported pairs.
        For example, Kraken doesn't support BUSD (Binance-only stablecoin).

        Args:
            symbol: Trading symbol to check (any format)

        Returns:
            bool: True if broker supports this symbol, False otherwise

        Default implementation: extracts quote currency and checks against known unsupported pairs.
        Brokers can override for more sophisticated checks (e.g., API-based validation).
        """
        if not symbol:
            return False

        symbol_upper = symbol.upper()
        broker_name = self.broker_type.value.lower()

        # Extract quote currency (USD, USDT, BUSD, etc.)
        quote = None
        if '-' in symbol_upper:
            quote = symbol_upper.split('-')[-1]
        elif '/' in symbol_upper:
            quote = symbol_upper.split('/')[-1]
        elif '.' in symbol_upper:
            quote = symbol_upper.split('.')[-1]
        else:
            # No separator - try to detect common patterns
            # CRITICAL: Check longer patterns first to avoid false matches
            # Check USDT/USDC first (4 chars), then BUSD (4 chars), then USD (3 chars)
            if symbol_upper.endswith('USDT'):
                quote = 'USDT'
            elif symbol_upper.endswith('USDC'):
                quote = 'USDC'
            elif symbol_upper.endswith('BUSD'):
                quote = 'BUSD'
            elif symbol_upper.endswith('USD'):
                quote = 'USD'

        if not quote:
            # Can't determine quote currency - assume supported
            return True

        # Broker-specific unsupported pairs
        unsupported = {
            'kraken': ['BUSD'],  # Kraken doesn't support Binance USD
            'coinbase': ['BUSD'],  # Coinbase doesn't support BUSD
            'okx': ['BUSD'],  # OKX doesn't support BUSD
            'alpaca': ['BUSD', 'USDT', 'USDC'],  # Alpaca is stocks/traditional assets
        }

        # Check if quote currency is unsupported for this broker
        if broker_name in unsupported:
            if quote in unsupported[broker_name]:
                logger.debug(f"⏭️ {broker_name.title()} doesn't support {quote} pairs (symbol: {symbol})")
                return False

        return True

    @property
    def min_trade_size(self) -> float:
        """
        Minimum trade size for this broker (hard block).
        Trades below this size will be rejected.

        Broker-specific minimums are env-overridable so that small-capital
        accounts (e.g. $46 Coinbase) are not blocked by a hard-coded $5 floor
        that exceeds the strategy's computed position size.

        Override precedence (highest → lowest):
          1. MIN_CASH_TO_BUY  — global policy floor (default $1)
          2. COINBASE_MIN_ORDER_USD / COINBASE_MIN_ORDER  — Coinbase-specific
          3. Hard-coded exchange floor ($1 Coinbase, $1 Kraken)

        Returns:
            float: Minimum trade size in USD
        """
        import os as _mts_os
        broker_name = self.broker_type.value.lower()

        # Hard-coded exchange floors (actual exchange minimums, not policy)
        exchange_floors = {
            'coinbase': 1.00,
            'kraken': 1.00,
            'binance': 5.00,
            'okx': 5.00,
            'alpaca': 1.00,
        }
        exchange_floor = exchange_floors.get(broker_name, 1.00)

        if broker_name == 'coinbase':
            # Respect COINBASE_MIN_ORDER_USD → MIN_CASH_TO_BUY → exchange floor
            try:
                env_min = float(
                    _mts_os.getenv('MIN_CASH_TO_BUY')
                    or _mts_os.getenv('COINBASE_MIN_ORDER_USD')
                    or _mts_os.getenv('COINBASE_MIN_ORDER')
                    or str(exchange_floor)
                )
            except (TypeError, ValueError):
                env_min = exchange_floor
            return max(exchange_floor, env_min)

        if broker_name == 'kraken':
            # Respect MIN_CASH_TO_BUY → KRAKEN_MIN_NOTIONAL_USD → exchange floor
            try:
                env_min = float(
                    _mts_os.getenv('MIN_CASH_TO_BUY')
                    or _mts_os.getenv('KRAKEN_MIN_NOTIONAL_USD')
                    or str(exchange_floor)
                )
            except (TypeError, ValueError):
                env_min = exchange_floor
            return max(exchange_floor, env_min)

        return exchange_floors.get(broker_name, 1.00)

    @property
    def warn_trade_size(self) -> float:
        """
        Warning threshold for trade size.
        Trades below this size will generate a warning but still execute.

        Set to $10 for copy trading optics (user experience).

        Returns:
            float: Warning threshold in USD
        """
        return 10.00

    def execute_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False,
        metadata: Optional[Dict] = None,
    ) -> Dict:
        """
        Execute order with broker-specific pre-flight validation.

        This is a wrapper around place_market_order that adds:
        1. Symbol support validation
        2. EXIT-ONLY mode validation
        3. Minimum trade size validation with warnings

        One signal → Broker-specific execution
        SIGNAL: AUSD-USD BUY
        ├── Kraken → SUPPORTED → EXECUTE ✅
        └── Coinbase → UNSUPPORTED + EXIT-ONLY → SKIP 🚫

        Args:
            symbol: Trading symbol
            side: 'buy' or 'sell'
            quantity: Order size
            size_type: 'quote' (USD) or 'base' (crypto quantity)
            ignore_balance: Bypass balance validation (EMERGENCY ONLY)
            ignore_min_trade: Bypass minimum trade size validation (EMERGENCY ONLY)
            force_liquidate: Bypass ALL validation (EMERGENCY ONLY)

        Returns:
            Dict with order result or error
        """
        broker_name = self.broker_type.value.lower()
        broker_title = broker_name.title()

        # ── EXEC TEST MODE detection ──────────────────────────────────────
        # When the caller passes reason="EXEC_TEST_PROBE" via metadata, log
        # the test intent and force ignore_min_trade so a tiny probe order
        # is not silently rejected by size guards.
        # Auth, nonce, and exchange connection are intentionally NOT bypassed.
        _metadata = metadata or {}
        if _metadata.get("reason") == "EXEC_TEST_PROBE":
            logger.info(
                "🧪 TEST ORDER — bypassing non-critical validations "
                "(strategy filters / scoring gates) for %s",
                symbol,
            )
            ignore_min_trade = True

        # PRE-FLIGHT CHECK 1: Symbol support validation
        # Skip if symbol not supported by this broker
        if not self.supports_symbol(symbol):
            logger.info(f"   ❌ Trade rejected for {symbol}")
            logger.info(f"      Reason: {broker_title} does not support this symbol")
            logger.info(f"      💡 This symbol may be specific to another exchange")
            return {
                "status": "skipped",
                "error": "UNSUPPORTED_SYMBOL",
                "message": f"{broker_title} does not support {symbol}",
                "partial_fill": False,
                "filled_pct": 0.0
            }

        # PRE-FLIGHT CHECK 2: EXIT-ONLY mode validation
        # Block BUY orders when broker is in exit-only mode
        if side.lower() == 'buy' and self.exit_only_mode and not force_liquidate:
            logger.info(f"   ❌ Trade rejected for {symbol}")
            logger.info(f"      Reason: {broker_title} is in EXIT-ONLY mode")
            logger.info(f"      Only SELL orders are allowed to close existing positions")
            return {
                "status": "skipped",
                "error": "EXIT_ONLY_MODE",
                "message": f"BUY orders blocked: {broker_title} in EXIT-ONLY mode",
                "partial_fill": False,
                "filled_pct": 0.0
            }

        # PRE-FLIGHT CHECK 3: Minimum trade size validation
        # Only check for quote (USD) size, not base (crypto quantity)
        if size_type == 'quote' and not ignore_min_trade and not force_liquidate:
            # Check warning threshold
            if quantity < self.warn_trade_size:
                logger.warning(f"   ⚠️  Trade size warning for {symbol}")
                logger.warning(f"      Size: ${quantity:.2f} < ${self.warn_trade_size:.2f} (warning threshold)")
                logger.warning(f"      Broker: {broker_title}")
                logger.warning(f"      💡 For better copy trading optics, consider larger positions")

            # Check hard minimum (block)
            if quantity < self.min_trade_size:
                logger.info(f"   ❌ Trade rejected for {symbol}")
                logger.info(f"      Reason: Size ${quantity:.2f} < ${self.min_trade_size:.2f} minimum for {broker_title}")
                logger.info(f"      Minimum trade size: ${self.min_trade_size:.2f}")
                return {
                    "status": "skipped",
                    "error": "TRADE_SIZE_TOO_SMALL",
                    "message": f"Trade size ${quantity:.2f} below ${self.min_trade_size:.2f} minimum",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

        # PRE-FLIGHT CHECK 4: Exchange minimum notional (hard floor — not bypassable by ignore_min_trade)
        # Even when the bot's policy minimum is bypassed (e.g. EXEC_TEST_PROBE), the exchange's
        # absolute floor must still be respected so the API never rejects the order outright.
        # Only force_liquidate (emergency exit) is permitted to skip this guard.
        if size_type == 'quote' and not force_liquidate:
            if _NOTIONAL_GATE_CONFIG is not None:
                exchange_min_notional = _NOTIONAL_GATE_CONFIG.get_min_notional_for_broker(broker_name)
                order_value = quantity
                if order_value < exchange_min_notional:
                    dedupe_key = f"min_notional:{broker_name}:{symbol}"
                    if _should_emit_critical_log(dedupe_key, 60.0):
                        logger.critical("🛑 ORDER BLOCKED: BELOW MIN NOTIONAL")
                        logger.critical(
                            "   order_value=$%.2f < exchange_min_notional=$%.2f (%s)",
                            order_value, exchange_min_notional, broker_title,
                        )
                    return {
                        "status": "unfilled",
                        "error": "BELOW_MIN_NOTIONAL",
                        "message": (
                            f"Order value ${order_value:.2f} is below the exchange "
                            f"minimum notional ${exchange_min_notional:.2f} for {broker_title}"
                        ),
                        "partial_fill": False,
                        "filled_pct": 0.0,
                    }
            else:
                logger.warning(
                    "⚠️ Skipping exchange min-notional check for %s — NotionalGateConfig unavailable",
                    symbol,
                )

        # All pre-flight checks passed - execute order
        return self.place_market_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            size_type=size_type,
            ignore_balance=ignore_balance,
            ignore_min_trade=ignore_min_trade,
            force_liquidate=force_liquidate
        )


# CRITICAL FIX (Jan 11, 2026): Invalid ProductID error detection
# Used by both logging filter and exception handler for consistency
def _is_invalid_product_error(error_message: str) -> bool:
    """
    Check if an error message indicates an invalid/delisted product.

    This function is used both for logging filter and exception handling to
    maintain consistency in how we detect invalid ProductID errors.

    Args:
        error_message: The error message to check (case-insensitive)

    Returns:
        True if the error indicates an invalid product, False otherwise
    """
    error_str = str(error_message).lower()

    # Check for various patterns that indicate invalid/delisted products
    has_invalid_keyword = 'invalid' in error_str and ('product' in error_str or 'symbol' in error_str)
    is_productid_invalid = 'productid is invalid' in error_str
    is_400_invalid_arg = '400' in error_str and 'invalid_argument' in error_str
    is_no_key_error = 'no key' in error_str and 'was found' in error_str

    return has_invalid_keyword or is_productid_invalid or is_400_invalid_arg or is_no_key_error


class _CoinbaseInvalidProductFilter(logging.Filter):
    """Filter to suppress Coinbase SDK errors for invalid/delisted products"""
    def filter(self, record):
        """
        Determine if a log record should be logged.

        Filters out ERROR-level logs from Coinbase SDK that contain
        invalid ProductID error messages, as these are expected errors
        that are already handled by exception handlers.

        Args:
            record: LogRecord instance to be filtered

        Returns:
            False if the record should be filtered out (invalid ProductID error),
            True if the record should be logged normally
        """
        # Only filter records from coinbase.RESTClient logger
        if not record.name.startswith('coinbase'):
            return True

        # Check if this is an invalid ProductID error using shared detection logic
        msg = record.getMessage()
        is_invalid_product = _is_invalid_product_error(msg)

        # Completely suppress ERROR logs for invalid products
        # Return False to prevent the log from being emitted at all
        if is_invalid_product and record.levelno >= logging.ERROR:
            return False  # Filter out completely

        # Let all other logs through
        return True


# Coinbase-specific broker implementation
class CoinbaseBroker(BaseBroker):
    """Coinbase Advanced Trade crypto broker implementation.

    Coinbase Capital Markets stocks use a separate brokerage surface.  This
    adapter must remain crypto-only until a dedicated equity API client is
    connected.
    """

    brokerage_surface = "coinbase_advanced_trade"
    equity_brokerage_surface = "coinbase_capital_markets"
    equity_api_available = False

    def __init__(self, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        """Initialize Coinbase broker"""
        super().__init__(BrokerType.COINBASE, account_type=account_type, user_id=user_id)
        self.client: Any = None
        self.portfolio_uuid = None
        self._product_cache = {}  # Cache for product metadata (tick sizes, increments)
        self._invalid_symbols_cache = set()  # In-memory fast-lookup; backed by DelistedAssetRegistry

        # Persistent registry for delisted/invalid symbols (survives restarts)
        self._delisted_registry = get_delisted_asset_registry() if get_delisted_asset_registry else None
        if self._delisted_registry:
            # Pre-populate in-memory cache from persisted registry
            self._invalid_symbols_cache = set(self._delisted_registry.all_symbols().keys())
            if self._invalid_symbols_cache:
                logging.info(
                    f"DelistedAssetRegistry: pre-loaded {len(self._invalid_symbols_cache)} "
                    "cached invalid symbol(s) from disk"
                )

        # Cache for account data to prevent redundant API calls during initialization
        # NOTE: These caches are only accessed during bot startup in the main thread,
        # before any trading threads are spawned. Thread safety is not a concern as
        # the cache TTL (120s) expires before multi-threaded trading begins.
        self._accounts_cache = None
        self._accounts_cache_time = None
        self._balance_cache = None
        self._balance_cache_time = None
        self._cache_ttl = 120  # Cache TTL in seconds (increased from 30s to 120s to reduce API calls and avoid rate limits)

        # Short-lived candle cache: avoids redundant Coinbase API calls when the
        # same symbol is requested multiple times within a single scan cycle.
        # Key: (symbol, timeframe, count) → (candles_list, fetch_timestamp)
        # TTL: 30 seconds — fresh enough for 1-minute candles, avoids rate-limit hits.
        self._candle_cache: dict = {}
        self._candle_cache_lock = threading.Lock()
        self._candle_cache_ttl: float = float(os.getenv("NIJA_COINBASE_CANDLE_CACHE_TTL", "30"))

        # Initialize rate limiter for API calls to prevent 403/429 errors
        # Coinbase has strict rate limits: ~10 req/s burst but much lower sustained rate
        # Using 12 requests per minute (1 every 5 seconds) for safe sustained operation
        if RateLimiter:
            self._rate_limiter = RateLimiter(
                default_per_min=12,  # 12 requests per minute = 1 request every 5 seconds
                per_key_overrides={
                    'get_candles': 8,   # Very conservative for candle fetching (7.5s between calls = 8 req/min)
                    'get_product': 15,  # Slightly faster for product queries (4s between calls)
                    'get_all_products': 5,  # Ultra conservative for bulk product fetching (12s between calls = 5 req/min)
                    'get_fills': 12,    # Standard rate for fills fetching (5s between calls)
                }
            )
            logger.info("✅ Rate limiter initialized (12 req/min default)")
            logger.debug("   - get_candles: 8 req/min, get_all_products: 5 req/min, get_fills: 12 req/min")
        else:
            self._rate_limiter = None
            logger.warning("⚠️ RateLimiter not available - using manual delays only")

        # Initialize position tracker for profit-based exits
        # 🔒 CAPITAL PROTECTION: Position tracker is MANDATORY - no silent fallback
        try:
            try:
                from bot.position_tracker import PositionTracker
            except ImportError:
                from position_tracker import PositionTracker  # type: ignore[import]
            self.position_tracker = PositionTracker(storage_file="data/positions.json")
            logger.info("✅ Position tracker initialized for profit-based exits")
        except Exception as e:
            logger.error(f"❌ CAPITAL PROTECTION: Position tracker initialization FAILED: {e}")
            logger.error("❌ Position tracker is MANDATORY for capital protection - cannot proceed")
            raise RuntimeError(f"MANDATORY position_tracker initialization failed: {e}")

        # Entry Price Store — self-healing sync repair job (every 5 min)
        # Re-fetches real entry prices from broker fills API for any record that
        # wasn't captured at execution time, overwriting stale/override values.
        if ENTRY_PRICE_STORE_AVAILABLE and get_entry_price_store is not None:
            try:
                _eps = get_entry_price_store()
                _self_ref = self  # capture broker reference for the lambda
                _eps.start_sync_repair_job(  # type: ignore[union-attr]
                    broker_getter=lambda: _self_ref,
                    interval_secs=300,
                    symbols_getter=lambda: (
                        list(_self_ref.position_tracker.positions.keys())
                        if _self_ref.position_tracker else []
                    ),
                )
                logger.info("✅ EntryPriceStore sync repair job started (interval=300s)")
            except Exception as _eps_init_err:
                logger.warning(f"⚠️ EntryPriceStore repair job failed to start: {_eps_init_err}")


        # When balance fetch fails, preserve last known balance instead of returning 0
        self._last_known_balance = None  # Last successful balance fetch
        self._balance_last_updated = None  # Timestamp of last successful balance fetch (Jan 24, 2026)
        self._balance_fetch_errors = 0   # Count of consecutive errors
        self._is_available = True        # Broker availability flag
        self._auth_failed = False        # Set permanently on 401 — stops all retries until restart
        self._auth_failed_last_logged: float = 0.0  # Throttle: last time auth failure was logged

        # Throttle repeated low-cash critical alerts so frequent balance polls do not spam logs.
        try:
            _cash_low_interval = float(os.getenv("NIJA_COINBASE_CASH_LOW_LOG_INTERVAL_S", "300"))
        except (TypeError, ValueError):
            _cash_low_interval = 300.0
        self._coinbase_cash_low_log_interval_s = max(30.0, _cash_low_interval)
        self._coinbase_cash_low_next_at = 0.0
        self._coinbase_cash_low_lock = threading.Lock()
        try:
            self._coinbase_cash_low_threshold = float(os.getenv("NIJA_COINBASE_CASH_LOW_THRESHOLD", "10.0"))
        except (TypeError, ValueError):
            self._coinbase_cash_low_threshold = 10.0

        # In-memory permanent cache for entry prices fetched from Coinbase fills.
        # Once fetched successfully the price is not re-fetched until the position
        # changes, eliminating redundant API calls.
        self._entry_price_cache: dict = {}
        self._entry_price_cache_lock = threading.Lock()

        # FIX 2: EXIT-ONLY mode when balance is below minimum (Jan 20, 2026)
        # Allows emergency sells even when account is too small for new entries
        self.exit_only_mode = False

        # Re-entrance guard for connect(): prevents the ConnectionStabilityManager watchdog
        # from racing into a second concurrent connect() call while one is already midway
        # through the retry loop.  RLock is used so that internal helpers called from
        # within connect() can safely re-acquire without deadlocking.
        self._connect_lock = threading.RLock()

        # CONNECTION STABILITY: Initialize per-broker watchdog and HTTP pool manager
        if CONNECTION_STABILITY_AVAILABLE:
            _cm_key = f"coinbase_{account_type.value}"
            if user_id:
                _cm_key = f"{_cm_key}_{user_id}"
            self._connection_stability_manager = get_connection_stability_manager(_cm_key)
            logger.info("✅ ConnectionStabilityManager attached to CoinbaseBroker")
        else:
            self._connection_stability_manager = None

        # CRITICAL FIX (Jan 11, 2026): Install logging filter to suppress invalid ProductID errors
        # The Coinbase SDK logs "ProductID is invalid" as ERROR before raising exceptions
        # These errors are expected (delisted coins) and already handled by our exception logic
        # This filter prevents log pollution while preserving our own error handling
        self._install_logging_filter()

    def _install_logging_filter(self):
        """Suppress noisy third-party loggers used by the Coinbase SDK."""
        # NOTE: Unlike handlers, filters are NOT inherited by child loggers.
        # We must add the filter to both the parent and child loggers explicitly.
        # See: https://docs.python.org/3/library/logging.html#filter-objects

        # Apply invalid-product filter to parent 'coinbase' logger
        coinbase_logger = logging.getLogger('coinbase')
        coinbase_logger.addFilter(_CoinbaseInvalidProductFilter())
        # Silence SDK info/debug chatter — only warnings and above pass through
        coinbase_logger.setLevel(logging.WARNING)

        # Apply filter to 'coinbase.RESTClient' child logger (not inherited from parent)
        rest_logger = logging.getLogger('coinbase.RESTClient')
        rest_logger.addFilter(_CoinbaseInvalidProductFilter())
        rest_logger.setLevel(logging.WARNING)

        # Silence urllib3 and http.client — they log every HTTP request at DEBUG/INFO
        for _noisy in ('urllib3', 'urllib3.connectionpool', 'http.client'):
            logging.getLogger(_noisy).setLevel(logging.WARNING)

        logging.debug("✅ Coinbase SDK logging filter installed (SDK + urllib3 silenced to WARNING)")

    def _log_coinbase_cash_low(self, available_cash: float, cash_label: str) -> None:
        """Emit low-cash critical alert at most once per interval.

        The throttle is enforced both per-instance and process-wide (per account
        label) so reconnects do not reset the warning cadence.
        """
        if available_cash >= self._coinbase_cash_low_threshold:
            return

        now = time.time()
        with self._coinbase_cash_low_lock:
            if now < self._coinbase_cash_low_next_at:
                return
            self._coinbase_cash_low_next_at = now + self._coinbase_cash_low_log_interval_s

        account_key = f"coinbase:{getattr(self, 'account_identifier', getattr(self, 'account_type', 'PLATFORM'))}"
        with _GLOBAL_COINBASE_CASH_LOW_LOCK:
            next_at = _GLOBAL_COINBASE_CASH_LOW_NEXT_AT.get(account_key, 0.0)
            if now < next_at:
                return
            _GLOBAL_COINBASE_CASH_LOW_NEXT_AT[account_key] = (
                now + self._coinbase_cash_low_log_interval_s
            )

        logging.critical(
            "=== COINBASE VENUE CASH LOW === %s %.2f is below the Coinbase venue threshold $%.2f; aggregate platform capital may still satisfy startup ===",
            cash_label,
            available_cash,
            self._coinbase_cash_low_threshold,
        )

    def _is_cache_valid(self, cache_time) -> bool:
        """
        Check if a cache entry is still valid based on its timestamp.

        Args:
            cache_time: Timestamp when cache was last updated (or None if never cached)

        Returns:
            True if cache is still valid, False otherwise
        """
        return cache_time is not None and (time.time() - cache_time) < self._cache_ttl

    def clear_cache(self):
        """
        Clear all cached data to force fresh API calls.

        This is useful when stale cached data needs to be refreshed,
        particularly for balance checking immediately after connection.
        """
        self._balance_cache = None
        self._balance_cache_time = None
        self._accounts_cache = None
        self._accounts_cache_time = None
        logger.debug("Cache cleared (balance and accounts)")

    def _api_call_with_retry(self, api_func, *args, max_retries=3, base_delay=5.0, **kwargs):
        """
        Execute an API call with exponential backoff retry logic for rate limiting and connection errors.

        Args:
            api_func: The API function to call
            *args: Positional arguments for the API function
            max_retries: Maximum number of retry attempts (default: 3 — tightened from 5)
            base_delay: Base delay in seconds for exponential backoff (default: 5.0)
            **kwargs: Keyword arguments for the API function

        Returns:
            The API response if successful

        Raises:
            Exception: If all retries are exhausted
        """
        for attempt in range(max_retries):
            try:
                return api_func(*args, **kwargs)
            except Exception as e:
                # Catch all exceptions to handle various API error types (HTTP errors, network errors, etc.)
                # This is intentionally broad to ensure all rate limiting and connection errors are caught
                error_msg = str(e).lower()

                # Guard against pathological recursion errors observed in requests/cookiejar.
                # This can occur after malformed/inconsistent response headers in long-running sessions.
                is_recursion_error = isinstance(e, RecursionError) or "maximum recursion depth exceeded" in error_msg
                if is_recursion_error:
                    logging.warning(
                        "⚠️  API recursion error detected (attempt %s/%s): %s",
                        attempt + 1,
                        max_retries,
                        e,
                    )
                    # Reinitialise the REST client entirely — merely clearing cookies does not
                    # fix the broken requests.Session state that triggers the recursion.
                    try:
                        _old_client = getattr(self, "client", None)
                        if _old_client is not None:
                            _stored_key = getattr(_old_client, "api_key", None)
                            _stored_secret = getattr(_old_client, "api_secret", None)
                            if _stored_key and _stored_secret:
                                try:
                                    from coinbase.rest import RESTClient as _CBRESTClient
                                except ImportError:
                                    _CBRESTClient = None  # type: ignore[assignment,misc]
                                if _CBRESTClient is not None:
                                    self.client = _CBRESTClient(
                                        api_key=_stored_key, api_secret=_stored_secret
                                    )
                                    logging.warning(
                                        "   Recreated Coinbase REST client to recover from recursion state"
                                    )
                                else:
                                    # SDK unavailable — fall back to cookie-clear only
                                    _session = getattr(_old_client, "session", None)
                                    if _session is not None and hasattr(_session, "cookies"):
                                        _session.cookies.clear()
                                        logging.warning(
                                            "   Cleared Coinbase HTTP session cookies (recursion recovery fallback)"
                                        )
                            else:
                                # Credentials not cached on old client — fall back to cookie-clear
                                _session = getattr(_old_client, "session", None)
                                if _session is not None and hasattr(_session, "cookies"):
                                    _session.cookies.clear()
                                    logging.warning(
                                        "   Cleared Coinbase HTTP session cookies (recursion recovery fallback)"
                                    )
                    except Exception as _reinit_err:
                        logging.debug("Client reinit failed (non-fatal): %s", _reinit_err)

                    if attempt >= max_retries - 1:
                        raise

                    delay = min(base_delay * (2 ** attempt), 10.0)
                    logging.warning("   Waiting %.1fs before retry after recursion guard...", delay)
                    time.sleep(delay)
                    continue

                # Check if this is a connection error (network issues, connection reset, etc.)
                is_connection_error = (
                    'connection' in error_msg or
                    'connectionreseterror' in error_msg or
                    'connection reset' in error_msg or
                    'connection aborted' in error_msg or
                    'timeout' in error_msg or
                    'timed out' in error_msg or
                    'network' in error_msg or
                    'unreachable' in error_msg or
                    'eof occurred' in error_msg or
                    'broken pipe' in error_msg
                )

                # Check for authentication/authorization errors (401, 403)
                # 401 = Unauthorized (invalid credentials)
                # 403 = Forbidden (valid credentials but no permission)
                is_401_error = (
                    '401 ' in error_msg or ' 401' in error_msg or
                    'unauthorized' in error_msg.lower() or
                    'invalid api key' in error_msg.lower()
                )

                # Check if this is a rate limiting error (403, 429, or "too many" errors)
                # Use precise pattern matching to avoid false positives
                is_403_error = (
                    '403 ' in error_msg or ' 403' in error_msg or
                    'forbidden' in error_msg or
                    'too many errors' in error_msg or
                    'too many' in error_msg  # Coinbase sometimes returns "too many" without "errors"
                )
                is_429_error = (
                    '429 ' in error_msg or ' 429' in error_msg or
                    'rate limit' in error_msg or
                    'too many requests' in error_msg
                )
                is_rate_limit = is_403_error or is_429_error

                # 401 MUST NOT RETRY - fail fast on auth errors
                if is_401_error:
                    logging.error(f"🔴 AUTHENTICATION FAILURE (401): {e}")
                    logging.error("   This indicates invalid or expired API credentials.")
                    logging.error("   Verify your COINBASE_API_KEY and COINBASE_API_SECRET environment variables.")
                    raise  # Fail immediately, do not retry

                # Determine if error is retryable
                is_retryable = is_rate_limit or is_connection_error

                # If this is the last attempt or not a retryable error, raise
                if attempt >= max_retries - 1 or not is_retryable:
                    raise

                # Calculate exponential backoff delay with maximum cap (tightened upper bounds)
                # attempt=0 → first retry delay; attempt=1 → second retry delay (max_retries=3 → 2 retries)
                # For connection errors, use moderate delays
                # For 403 errors, use longer delays (more aggressive backoff)
                if is_connection_error:
                    delay = min(base_delay * (1.5 ** attempt), 20.0)  # retry 1: 5s, retry 2: 7.5s (capped at 20s)
                    error_type = "Connection error"
                elif is_403_error:
                    delay = min(base_delay * (3 ** attempt), 30.0)   # retry 1: 5s, retry 2: 15s (capped at 30s)
                    error_type = "Rate limit (403)"
                else:
                    delay = min(base_delay * (2 ** attempt), 30.0)   # retry 1: 5s, retry 2: 10s (capped at 30s)
                    error_type = "Rate limit (429)"

                logging.warning(f"⚠️  API {error_type} (attempt {attempt + 1}/{max_retries}): {e}")
                logging.warning(f"   Waiting {delay:.1f}s before retry...")
                time.sleep(delay)

    def _log_trade_to_journal(self, symbol: str, side: str, price: float,
                               size_usd: float, quantity: float, pnl_data: Optional[dict] = None):
        """
        Log trade to trade_journal.jsonl with P&L tracking.

        Args:
            symbol: Trading symbol
            side: 'BUY' or 'SELL'
            price: Execution price
            size_usd: Trade size in USD
            quantity: Crypto quantity
            pnl_data: Optional P&L data for SELL orders (from position_tracker.calculate_pnl)
        """
        try:
            from datetime import datetime

            trade_entry = {
                "timestamp": datetime.now().isoformat(),
                "symbol": symbol,
                "side": side,
                "price": price,
                "size_usd": size_usd,
                "quantity": quantity
            }

            # Add P&L data for SELL orders
            if pnl_data and side == 'SELL':
                trade_entry["entry_price"] = pnl_data.get('entry_price', 0)
                trade_entry["pnl_dollars"] = pnl_data.get('pnl_dollars', 0)
                trade_entry["pnl_percent"] = pnl_data.get('pnl_percent', 0)
                trade_entry["entry_value"] = pnl_data.get('entry_value', 0)

            # Append to trade journal file
            journal_file = "trade_journal.jsonl"
            with open(journal_file, 'a') as f:
                f.write(json.dumps(trade_entry) + '\n')

            logger.debug(f"Trade logged to journal: {symbol} {side} @ ${price:.2f}")
        except Exception as e:
            logger.warning(f"Failed to log trade to journal: {e}")

    def connect(self) -> bool:
        """Connect to Coinbase Advanced Trade API with retry logic"""
        # Fast path before acquiring lock (avoids lock overhead when already connected).
        if self.connected:
            return True
        # Re-entrance guard: prevents the ConnectionStabilityManager watchdog from
        # starting a concurrent connect() while one is already in progress.
        # timeout=120s so a stalled attempt cannot block the watchdog thread forever.
        if not self._connect_lock.acquire(blocking=True, timeout=120):
            logging.warning(
                "⚠️  CoinbaseBroker.connect() lock acquire timed out — returning current state"
            )
            return self.connected
        # Re-check under lock: another thread may have connected while we waited.
        if self.connected:
            self._connect_lock.release()
            return True
        if self.account_type == AccountType.PLATFORM:
            try:
                from bot.multi_account_broker_manager import get_broker_manager
            except ImportError:
                from multi_account_broker_manager import get_broker_manager  # type: ignore[import]
            manager = get_broker_manager()
            manager.register_broker("coinbase", self)
            assert len(get_broker_manager().platform_brokers) > 0, "FATAL: No brokers registered"
        try:
            from coinbase.rest import RESTClient
            import os
            import time

            # Get credentials from environment — support per-user overrides for USER accounts
            # and both secret variable conventions:
            # - COINBASE_API_SECRET or COINBASE_PEM_CONTENT (platform)
            # - COINBASE_USER_{ID}_API_SECRET or COINBASE_USER_{ID}_PEM_CONTENT (user)
            if self.account_type == AccountType.USER and self.user_id:
                # Per-user Coinbase credentials:
                # COINBASE_USER_{USERID}_API_KEY + (_API_SECRET or _PEM_CONTENT)
                _short_env, _full_env = _user_env_prefix(self.user_id)
                api_key = os.getenv(f"COINBASE_USER_{_short_env}_API_KEY", "")
                api_secret = os.getenv(f"COINBASE_USER_{_short_env}_API_SECRET", "")
                api_secret = api_secret or os.getenv(f"COINBASE_USER_{_short_env}_PEM_CONTENT", "")
                # Fallback: try full user_id in uppercase (e.g. COINBASE_USER_TANIA_GILBERT_API_KEY)
                if (not api_key or not api_secret) and _full_env != _short_env:
                    api_key = api_key or os.getenv(f"COINBASE_USER_{_full_env}_API_KEY", "")
                    api_secret = api_secret or os.getenv(f"COINBASE_USER_{_full_env}_API_SECRET", "")
                    api_secret = api_secret or os.getenv(f"COINBASE_USER_{_full_env}_PEM_CONTENT", "")
                if not api_key or not api_secret:
                    logging.info(
                        "ℹ️  Coinbase USER credentials not configured for %s "
                        "(checked COINBASE_USER_%s_API_KEY + _API_SECRET/_PEM_CONTENT) — skipping",
                        self.user_id, _short_env,
                    )
                    return False
            else:
                api_key = os.getenv("COINBASE_API_KEY")
                api_secret = os.getenv("COINBASE_API_SECRET", "")
                if not api_secret:
                    api_secret = os.getenv("COINBASE_PEM_CONTENT", "")

            if not api_key or not api_secret:
                logging.error("❌ Coinbase API credentials not found (need COINBASE_API_KEY + COINBASE_API_SECRET/COINBASE_PEM_CONTENT)")
                return False

            # Normalize PEM key: Railway/Docker env vars may store newlines as
            # literal '\n' two-character sequences instead of real newlines.
            api_secret = api_secret.replace("\\n", "\n").strip()
            logging.info(
                "Coinbase PEM loaded: begin=%s end=%s lines=%d",
                api_secret.startswith("-----BEGIN"),
                api_secret.endswith("-----END EC PRIVATE KEY-----"),
                len(api_secret.splitlines()),
            )

            # Initialize REST client
            self.client = RESTClient(api_key=api_key, api_secret=api_secret)

            # Test connection by fetching accounts with retry logic
            # Increased max attempts for 403 "too many errors" which indicates temporary API key blocking
            # Note: 403 differs from 429 (rate limiting) - it means the API key was temporarily blocked
            max_attempts = 10  # Increased from 6 to give more chances for API to recover from rate limits

            for attempt in range(1, max_attempts + 1):
                try:
                    accounts_resp = self.client.get_accounts()

                    # Cache accounts response to avoid redundant API calls during initialization
                    self._accounts_cache = accounts_resp
                    self._accounts_cache_time = time.time()

                    self.connected = True
                    # A successful private accounts request is authoritative:
                    # clear any transient fail-closed state left by a lost SDK
                    # client so balance/readiness checks can resume.
                    self._auth_failed = False
                    self._auth_failed_last_logged = 0.0
                    self._is_available = True
                    self._balance_fetch_errors = 0

                    if attempt > 1:
                        logging.info(f"✅ Connected to Coinbase Advanced Trade API (succeeded on attempt {attempt})")
                    else:
                        logging.info("✅ Connected to Coinbase Advanced Trade API")

                    # Portfolio detection (will use cached accounts)
                    self._detect_portfolio()

                    # 🚑 FIX 2: DISABLE COINBASE FOR SMALL ACCOUNTS
                    # If total equity < $75, disable Coinbase and route to Kraken
                    # This prevents Coinbase fees from eating small accounts
                    try:
                        balance_data = self._get_account_balance_detailed(verbose=True)
                        if balance_data is None:
                            # Balance fetch failed - this is critical for small account check
                            # We MUST know account size before allowing connection
                            logging.error("=" * 70)
                            logging.error("⚠️  COINBASE CONNECTION BLOCKED")
                            logging.error("=" * 70)
                            logging.error("   Could not verify account balance")
                            logging.error("   This check prevents small accounts from using Coinbase")
                            logging.error("   ")
                            logging.error("   Possible causes:")
                            logging.error("   1. API permission issues")
                            logging.error("   2. Network connectivity problems")
                            logging.error("   3. Coinbase API temporarily unavailable")
                            logging.error("   ")
                            logging.error("   Solution: Fix API connectivity first")
                            logging.error("=" * 70)
                            self.connected = False
                            return False

                        total_funds = balance_data.get('total_funds', 0.0)

                        # EXIT-ONLY MODE DISABLED: Allow full trading regardless of balance.
                        # The balance check that previously forced exit_only_mode=True has been
                        # removed so the bot can enter new positions at any balance level.
                        if total_funds < COINBASE_MINIMUM_BALANCE:
                            logging.info(
                                f"   ℹ️  Balance ${total_funds:.2f} is below soft minimum "
                                f"${COINBASE_MINIMUM_BALANCE:.2f} — EXIT-ONLY mode is OFF, "
                                f"full trading allowed."
                            )
                        self.exit_only_mode = False  # EXIT-ONLY mode permanently OFF
                        self.connected = True
                    except Exception as balance_check_err:
                        # Balance check failed - this is CRITICAL, do NOT allow connection
                        # We cannot safely determine if account is too small
                        logging.error("=" * 70)
                        logging.error("⚠️  COINBASE CONNECTION BLOCKED")
                        logging.error("=" * 70)
                        logging.error(f"   Balance check failed: {balance_check_err}")
                        logging.error("   Cannot verify account size - blocking Coinbase connection")
                        logging.error("   ")
                        logging.error("   This safety check prevents small accounts from using Coinbase.")
                        logging.error("   Fix the balance check error before allowing Coinbase connection.")
                        logging.error("=" * 70)
                        self.connected = False
                        return False

                    # CONNECTION STABILITY: Register broker and start watchdog
                    if self._connection_stability_manager is not None:
                        self._connection_stability_manager.register_broker(
                            broker=self,
                            reconnect_fn=self.connect,
                        )
                        self._connection_stability_manager.mark_connected()
                        self._connection_stability_manager.start_watchdog()

                    return True

                except Exception as e:
                    error_msg = str(e)
                    error_msg_lower = error_msg.lower()

                    # Distinguish between error types to decide retry strategy
                    is_401_unauthorized = (
                        '401' in error_msg_lower or
                        'unauthorized' in error_msg_lower
                    )
                    is_403_forbidden = (
                        '403' in error_msg_lower or
                        'forbidden' in error_msg_lower or
                        'too many errors' in error_msg_lower
                    )
                    is_429_rate_limit = (
                        '429' in error_msg_lower or
                        'rate limit' in error_msg_lower or
                        'too many requests' in error_msg_lower
                    )
                    is_network_error = any(keyword in error_msg_lower for keyword in [
                        'timeout', 'connection', 'network', 'service unavailable',
                        '503', '504', 'temporary', 'try again'
                    ])
                    # Recursion errors arise from the requests/cookiejar internal state after
                    # long-running sessions.  The REST client must be recreated to recover.
                    is_recursion_error = (
                        isinstance(e, RecursionError)
                        or 'maximum recursion depth exceeded' in error_msg_lower
                    )

                    # 401 Unauthorized means invalid credentials — retrying is pointless
                    if is_401_unauthorized:
                        logging.error("❌ Coinbase authentication failed (401 Unauthorized)")
                        logging.error("   Your COINBASE_API_KEY or Coinbase PEM secret is invalid.")
                        logging.error("   Possible causes:")
                        logging.error("   1. API key was revoked or expired")
                        logging.error("   2. Wrong key/secret values in environment")
                        logging.error("   3. API key created for wrong account or environment")
                        logging.error("   Fix: Verify credentials at https://www.coinbase.com/settings/api")
                        logging.error("   Then run: python3 validate_all_env_vars.py")
                        # Permanently flag auth failure so balance fetches are skipped
                        self._auth_failed = True
                        self._is_available = False
                        return False

                    # Recursion error: reinitialise the REST client before the next attempt.
                    # Simply clearing cookies is insufficient — the requests.Session object
                    # itself may be in a broken recursive state and must be replaced.
                    if is_recursion_error:
                        logging.warning(
                            "⚠️  Recursion error in connect() attempt %s/%s — "
                            "reinitialising Coinbase REST client: %s",
                            attempt, max_attempts, e,
                        )
                        try:
                            self.client = RESTClient(api_key=api_key, api_secret=api_secret)
                            logging.warning("   ✅ Coinbase REST client reinitialized for next retry")
                        except Exception as _reinit_err:
                            logging.warning("   Client reinit failed: %s", _reinit_err)

                    is_retryable = is_403_forbidden or is_429_rate_limit or is_network_error or is_recursion_error

                    if is_retryable and attempt < max_attempts:
                        # Use different delays based on error type
                        if is_403_forbidden:
                            # 403 errors: API key temporarily blocked - use LONG fixed delay with jitter
                            # This prevents rapid retries that make the block worse
                            delay = FORBIDDEN_BASE_DELAY + random.uniform(0, FORBIDDEN_JITTER_MAX)
                            logging.warning(f"⚠️  Connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                            logging.warning(f"   API key temporarily blocked - waiting {delay:.1f}s before retry...")
                        elif is_429_rate_limit:
                            # 429 errors: Rate limit quota - use exponential backoff
                            delay = min(RATE_LIMIT_BASE_DELAY * (2 ** (attempt - 1)), 120.0)
                            logging.warning(f"⚠️  Connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                            logging.warning(f"   Rate limit exceeded - waiting {delay:.1f}s before retry...")
                        elif is_recursion_error:
                            # Recursion errors: use a short fixed delay — the real fix is the
                            # client reinitialisation above; we don't need an aggressive backoff.
                            delay = min(15.0 * (2 ** (attempt - 1)), 60.0)
                            logging.warning(f"⚠️  Connection attempt {attempt}/{max_attempts} failed (recursion): {error_msg}")
                            logging.warning(f"   Waiting {delay:.1f}s before retry...")
                        else:
                            # Network errors: Moderate exponential backoff
                            delay = min(10.0 * (2 ** (attempt - 1)), 60.0)
                            logging.warning(f"⚠️  Connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                            logging.warning(f"   Network error - waiting {delay:.1f}s before retry...")

                        logging.info(f"🔄 Retrying connection in {delay:.1f}s (attempt {attempt + 1}/{max_attempts})...")
                        time.sleep(delay)
                        continue
                    else:
                        logging.error(f"❌ Failed to verify Coinbase connection: {e}")
                        return False

            # Should never reach here, but just in case
            logging.error("❌ Failed to connect after maximum retry attempts")
            return False

        except ImportError:
            logging.error("❌ Coinbase SDK not installed. Run: pip install coinbase-advanced-py")
            return False
        except Exception as e:
            logging.error(f"❌ Coinbase connection error: {e}")
            return False
        finally:
            self._connect_lock.release()

    def _detect_portfolio(self):
        """DISABLED: Always use default Advanced Trade portfolio"""
        try:
            # CRITICAL FIX: Do NOT auto-detect portfolio
            # The Coinbase Advanced Trade API can ONLY trade from the default trading portfolio
            # Consumer wallets (even if they show up in accounts list) CANNOT be used for trading
            # The SDK's market_order_buy() always routes to the default portfolio

            logging.debug("=" * 70)
            logging.debug("🎯 PORTFOLIO ROUTING: DEFAULT ADVANCED TRADE")
            logging.debug("=" * 70)
            logging.debug("   Using default Advanced Trade portfolio (SDK default)")
            logging.debug("   Consumer wallets are NOT accessible for trading")
            logging.debug("   Transfer funds via: https://www.coinbase.com/advanced-portfolio")
            logging.debug("=" * 70)

            # Do NOT set portfolio_uuid - let SDK use default
            self.portfolio_uuid = None

            # Use cached accounts if available to avoid redundant API calls
            try:
                if self._accounts_cache and self._is_cache_valid(self._accounts_cache_time):
                    # Use cached response
                    accounts_resp = self._accounts_cache
                    logging.debug("Using cached accounts data from connect()")
                else:
                    # Cache expired or not available, fetch fresh
                    accounts_resp = self.client.get_accounts() if hasattr(self.client, 'get_accounts') else self.client.list_accounts()
                    self._accounts_cache = accounts_resp
                    self._accounts_cache_time = time.time()

                accounts = getattr(accounts_resp, 'accounts', [])

                logging.debug("📊 ACCOUNT BALANCES (for information only):")
                logging.debug("-" * 70)

                for account in accounts:
                    currency = getattr(account, 'currency', None)
                    available_obj = getattr(account, 'available_balance', None)
                    available = float(getattr(available_obj, 'value', 0) or 0)
                    account_name = getattr(account, 'name', 'Unknown')
                    account_type = getattr(account, 'type', 'Unknown')

                    if currency in ['USD', 'USDC'] and available > 0:
                        tradeable = "✅ TRADEABLE" if account_type == "ACCOUNT_TYPE_CRYPTO" else "❌ NOT TRADEABLE (Consumer)"
                        logging.debug(f"   {currency}: ${available:.2f} | {account_name} | {tradeable}")

                logging.debug("=" * 70)

            except Exception as e:
                logging.warning(f"⚠️  Portfolio detection failed: {e}")
                logging.info("   Will use default portfolio routing")

        except Exception as e:
            logging.error(f"❌ Portfolio detection error: {e}")

    def _is_account_tradeable(self, account_type: Optional[str], platform: Optional[str]) -> bool:
        """
        IMPROVEMENT #3: Expanded account type matching patterns.
        Checks multiple patterns to identify tradeable accounts.

        Args:
            account_type: Type string from API (e.g., "ACCOUNT_TYPE_CRYPTO")
            platform: Platform string from API (e.g., "ADVANCED_TRADE")

        Returns:
            True if account is tradeable via Advanced Trade API
        """
        if not account_type:
            return False

        account_type_str = str(account_type).upper()
        platform_str = str(platform or "").upper()

        # Pattern 1: Explicit ACCOUNT_TYPE_CRYPTO
        if account_type_str == "ACCOUNT_TYPE_CRYPTO":
            return True

        # Pattern 2: Advanced Trade platform designation
        if "ADVANCED_TRADE" in platform_str or "ADVANCED" in platform_str:
            return True

        # Pattern 3: Trading portfolio indicators
        if "TRADING" in platform_str or "TRADING_PORTFOLIO" in account_type_str:
            return True

        # Pattern 4: Not explicitly a consumer/vault account
        if "CONSUMER" not in account_type_str and "VAULT" not in account_type_str and "WALLET" not in account_type_str:
            # If platform is not explicitly consumer, assume tradeable
            if platform_str and "ADVANCED" in platform_str:
                return True

        return False

    @staticmethod
    def _canonicalize_kraken_ws_market(wsname: str) -> str:
        """Normalize Kraken websocket market names into NIJA canonical symbols.

        Kraken exposes legacy asset aliases such as XBT/USD and XDG/USD.
        NIJA's strategy universe uses BTC-USD and DOGE-USD. Market discovery
        must normalize these aliases before availability checks or the heartbeat
        can incorrectly skip an executable BTC market and fall through to a
        higher-minimum symbol.
        """
        symbol = str(wsname or "").strip().upper().replace("/", "-")
        if not symbol:
            return ""
        parts = symbol.split("-", 1)
        base_aliases = {"XBT": "BTC", "XDG": "DOGE"}
        if len(parts) == 2:
            base, quote = parts
            return f"{base_aliases.get(base, base)}-{quote}"
        return base_aliases.get(symbol, symbol)

    def get_all_products(self) -> list:
        """
        Fetch ALL available products (cryptocurrency pairs) from Coinbase.
        Handles pagination to retrieve 700+ markets without timeouts.
        Uses rate limiting and retry logic to prevent 403/429 errors.

        Returns:
            List of product IDs (e.g., ['BTC-USD', 'ETH-USD', ...])
        """
        try:
            logging.debug("📡 Fetching all products from Coinbase API (700+ markets)...")
            all_products = []

            # Get products with pagination
            if hasattr(self.client, 'get_products'):
                # CRITICAL FIX: Add retry logic for 403/429 rate limit errors
                # The Coinbase SDK's get_all_products=True can trigger rate limits
                # We need to retry with exponential backoff to handle temporary blocks
                max_retries = RATE_LIMIT_MAX_RETRIES
                retry_count = 0
                products_resp = None

                while retry_count <= max_retries:
                    try:
                        # CRITICAL FIX: Wrap get_products() call with rate limiting
                        # The Coinbase SDK's get_all_products=True internally makes multiple paginated
                        # requests rapidly, which can exhaust rate limits before market scanning begins
                        # Using rate limiter with retry logic to prevent 403 "Forbidden" errors

                        def _fetch_products():
                            """Inner function for rate-limited product fetching"""
                            return self.client.get_products(get_all_products=True)

                        # Apply rate limiting if available
                        if self._rate_limiter:
                            # Rate-limited call - enforces minimum interval between requests
                            products_resp = self._rate_limiter.call('get_all_products', _fetch_products)
                        else:
                            # Fallback to direct call without rate limiting
                            products_resp = _fetch_products()

                        # Success! Break out of retry loop
                        break

                    except Exception as fetch_err:
                        error_str = str(fetch_err)

                        # Check if it's a rate limit error (403 or 429)
                        is_rate_limit = '429' in error_str or 'rate limit' in error_str.lower()
                        is_forbidden = '403' in error_str or 'forbidden' in error_str.lower() or 'too many' in error_str.lower()

                        if (is_rate_limit or is_forbidden) and retry_count < max_retries:
                            retry_count += 1

                            # Calculate backoff delay
                            if is_forbidden:
                                # 403 errors: Use fixed delay with jitter (API key temporarily blocked)
                                delay = FORBIDDEN_BASE_DELAY + random.uniform(0, FORBIDDEN_JITTER_MAX)
                                logging.warning(f"⚠️  Rate limit (403 Forbidden): API key temporarily blocked on get_all_products, waiting {delay:.1f}s before retry {retry_count}/{max_retries}")
                            else:
                                # 429 errors: Use exponential backoff
                                delay = RATE_LIMIT_BASE_DELAY * (2 ** (retry_count - 1))
                                logging.warning(f"⚠️  Rate limit (429 Too Many Requests): Quota exceeded on get_all_products, waiting {delay:.1f}s before retry {retry_count}/{max_retries}")

                            time.sleep(delay)
                            continue
                        else:
                            # Not a rate limit error or max retries reached
                            raise fetch_err

                # Check if we successfully fetched products
                if not products_resp:
                    logging.error("⚠️  Failed to fetch products after retries")
                    return FALLBACK_MARKETS

                # Log response type and structure
                logging.debug(f"   Response type: {type(products_resp).__name__}")

                # Handle both object and dict responses
                if hasattr(products_resp, 'products'):
                    products = products_resp.products
                    logging.debug(f"   Extracted {len(products) if products else 0} products from .products attribute")
                elif isinstance(products_resp, dict):
                    products = products_resp.get('products', [])
                    logging.debug(f"   Extracted {len(products)} products from dict['products']")
                else:
                    products = []
                    logging.warning(f"⚠️  Unexpected response type: {type(products_resp).__name__}")

                if not products:
                    logging.warning("⚠️  No products returned from API - response may be empty or malformed")
                    # Debug: Show what attributes/keys are available
                    if hasattr(products_resp, '__dict__'):
                        attrs = [k for k in dir(products_resp) if not k.startswith('_')][:10]
                        logging.info(f"   Available attributes: {attrs}")
                    elif isinstance(products_resp, dict):
                        logging.info(f"   Available keys: {list(products_resp.keys())}")
                    return []

                # Extract product IDs - handle various response formats
                # CRITICAL FIX (Jan 10, 2026): Add status filtering to exclude delisted/disabled products
                # This prevents invalid symbols (e.g., 2Z-USD, AGLD-USD, HIO, BOE) from causing API errors
                filtered_count = 0
                filtered_products_count = 0  # Tracks all filtered products (status, disabled, format)
                DEBUG_LOG_LIMIT = 5  # Maximum number of filtered products to log at debug level

                for i, product in enumerate(products):
                    product_id = None
                    status = None
                    trading_disabled = False

                    # Debug first product to understand structure
                    if i == 0:
                        if hasattr(product, '__dict__'):
                            attrs = [k for k in dir(product) if not k.startswith('_')][:10]
                            logging.debug(f"   First product attributes: {attrs}")
                        elif isinstance(product, dict):
                            logging.debug(f"   First product keys: {list(product.keys())[:10]}")

                    # Try object attribute access (Coinbase uses 'product_id', not 'id')
                    if hasattr(product, 'product_id'):
                        product_id = getattr(product, 'product_id', None)
                        status = getattr(product, 'status', None)
                        trading_disabled = getattr(product, 'trading_disabled', False)
                    elif hasattr(product, 'id'):
                        product_id = getattr(product, 'id', None)
                        status = getattr(product, 'status', None)
                        trading_disabled = getattr(product, 'trading_disabled', False)
                    # Try dict access
                    elif isinstance(product, dict):
                        product_id = product.get('product_id') or product.get('id')
                        status = product.get('status')
                        trading_disabled = product.get('trading_disabled', False)

                    # CRITICAL FILTERS to prevent invalid symbol errors:
                    # 1. Must have product_id
                    if not product_id:
                        continue

                    # 2. Must be USD or USDC pair
                    if not (product_id.endswith('-USD') or product_id.endswith('-USDC')):
                        continue

                    # 3. Status must be 'online' (exclude offline, delisted, etc.)
                    # This is the KEY fix - prevents delisted coins from being scanned
                    if not status or status.lower() != 'online':
                        filtered_products_count += 1
                        if filtered_products_count <= DEBUG_LOG_LIMIT:  # Log first 5 for debugging
                            logging.debug(f"   Filtered out {product_id}: status={status}")
                        continue

                    # 4. Trading must not be disabled
                    if trading_disabled:
                        filtered_products_count += 1
                        if filtered_products_count <= DEBUG_LOG_LIMIT:
                            logging.debug(f"   Filtered out {product_id}: trading_disabled=True")
                        continue

                    # A visible catalog listing is not market-order eligibility.
                    # Preserve the adapter's spot scope and reject known entry
                    # restrictions before spending candle/scoring capacity.
                    def _product_field(name: str, default: Any = None) -> Any:
                        return product.get(name, default) if isinstance(product, dict) else getattr(product, name, default)

                    restricted = any(_product_field(flag, False) for flag in (
                        'view_only', 'is_disabled', 'cancel_only', 'limit_only', 'post_only', 'auction_mode',
                    ))
                    product_type = str(getattr(_product_field('product_type', ''), 'value',
                                               _product_field('product_type', '')) or '').upper()
                    if restricted or product_type not in {'', 'SPOT'}:
                        filtered_products_count += 1
                        continue

                    # 5. Validate symbol format (basic sanity check)
                    # Use the authenticated catalog id; legitimate long/new base
                    # tickers must not disappear behind an arbitrary length cap.
                    parts = product_id.split('-')
                    if len(parts) != 2 or not re.fullmatch(r'[A-Z0-9]+', parts[0]):
                        filtered_products_count += 1
                        if filtered_products_count <= DEBUG_LOG_LIMIT:
                            logging.debug(f"   Filtered out {product_id}: invalid format (length)")
                        continue

                    # Passed all filters - add to list
                    all_products.append(product_id)

                if filtered_products_count > 0:
                    logging.debug(f"   Filtered out {filtered_products_count} products (offline/delisted/disabled/invalid format)")

                logging.debug(f"   Fetched {len(products)} total products, {len(all_products)} USD/USDC pairs after filtering")

                # Remove duplicates and sort
                all_products = sorted(list(set(all_products)))

                logging.info(f"✅ Coinbase: {len(all_products)} markets ready")
                logging.debug(f"   Sample markets: {', '.join(all_products[:10])}")

                # CRITICAL FIX (Jan 10, 2026): Add cooldown after get_all_products to prevent burst
                # This gives the API time to reset before we start scanning markets
                logging.debug("   💤 Cooling down for 10s after bulk product fetch to prevent rate limiting...")
                time.sleep(10.0)

                return all_products

            # Fallback: Use curated list of popular crypto markets
            logging.warning("⚠️  Could not fetch products from API, using fallback list of popular markets")
            logging.debug(f"   Using {len(FALLBACK_MARKETS)} fallback markets")
            return FALLBACK_MARKETS

        except Exception as e:
            logging.error(f"🔥 Error fetching all products: {e}")
            return []

    def _get_account_balance_detailed(self, verbose: bool = False):
        """Return ONLY tradable Advanced Trade USD/USDC balances (detailed version).

        Coinbase frequently shows Consumer wallet balances that **cannot** be used
        for Advanced Trade orders. To avoid false positives (and endless
        INSUFFICIENT_FUND rejections), we enumerate accounts and only count
        ones marked as Advanced Trade / crypto accounts.

        IMPROVEMENTS:
        1. Better consumer wallet diagnostics - tells user to transfer funds
        2. API permission validation - checks if we can see accounts
        3. Expanded account type matching - handles more Coinbase account types
        4. Caching - reuses accounts data from connect() to avoid redundant API calls

        Args:
            verbose: If True, logs detailed balance breakdown (default: False)

        Returns dict with: {"usdc", "usd", "trading_balance", "crypto", "consumer_*"}
        """
        # Check if we have a cached balance (during initialization only)
        if self._balance_cache and self._is_cache_valid(self._balance_cache_time):
            logging.debug("Using cached balance data")
            return self._balance_cache

        usd_balance = 0.0
        usdc_balance = 0.0
        usd_held = 0.0  # Track held funds (in open orders/positions)
        usdc_held = 0.0
        consumer_usd = 0.0
        consumer_usdc = 0.0
        crypto_holdings = {}
        accounts_seen = 0
        tradeable_accounts = 0

        # Preferred path: portfolio breakdown (more reliable than get_accounts)
        try:
            if verbose:
                logging.info("💰 Fetching account balance via portfolio breakdown (preferred)...")

            # 🔒 CAPITAL PROTECTION: Use exactly 3 retries for balance fetch operations
            # Use retry logic for portfolio API calls to handle rate limiting
            portfolios_resp = None
            if hasattr(self.client, 'get_portfolios'):
                portfolios_resp = self._api_call_with_retry(
                    self.client.get_portfolios,
                    max_retries=BALANCE_FETCH_MAX_RETRIES
                )

            portfolios = getattr(portfolios_resp, 'portfolios', [])
            if isinstance(portfolios_resp, dict):
                portfolios = portfolios_resp.get('portfolios', [])

            default_portfolio = None
            for pf in portfolios:
                pf_type = getattr(pf, 'type', None) if not isinstance(pf, dict) else pf.get('type')
                if str(pf_type).upper() == 'DEFAULT':
                    default_portfolio = pf
                    break
            if not default_portfolio and portfolios:
                default_portfolio = portfolios[0]

            portfolio_uuid = None
            if default_portfolio:
                portfolio_uuid = getattr(default_portfolio, 'uuid', None)
                if isinstance(default_portfolio, dict):
                    portfolio_uuid = default_portfolio.get('uuid', portfolio_uuid)

            if default_portfolio and portfolio_uuid:
                # 🔒 CAPITAL PROTECTION: Use exactly 3 retries for balance fetch operations
                # Use retry logic for portfolio breakdown API call
                breakdown_resp = self._api_call_with_retry(
                    self.client.get_portfolio_breakdown,
                    portfolio_uuid=portfolio_uuid,
                    max_retries=BALANCE_FETCH_MAX_RETRIES
                )
                breakdown = getattr(breakdown_resp, 'breakdown', None)
                if isinstance(breakdown_resp, dict):
                    breakdown = breakdown_resp.get('breakdown', breakdown)

                spot_positions = getattr(breakdown, 'spot_positions', []) if breakdown else []
                if isinstance(breakdown, dict):
                    spot_positions = breakdown.get('spot_positions', spot_positions)

                logging.debug(f"💡 Portfolio breakdown: Found {len(spot_positions)} spot positions")

                for pos in spot_positions:
                    asset = getattr(pos, 'asset', None) if not isinstance(pos, dict) else pos.get('asset')
                    available_val = getattr(pos, 'available_to_trade_fiat', None) if not isinstance(pos, dict) else pos.get('available_to_trade_fiat')
                    # Try to get held amount if available in the response
                    held_val = getattr(pos, 'hold_fiat', None) if not isinstance(pos, dict) else pos.get('hold_fiat')

                    # CRITICAL FIX (Jan 24, 2026): Use CORRECT Coinbase API field names
                    # The Coinbase Advanced Trade API uses:
                    # - available_to_trade_crypto (amount freely tradable in crypto units)
                    # - total_balance_crypto (total balance in crypto units)
                    # NOT the old field names: available_to_trade_base, hold_base, available_to_trade, hold
                    base_available = None
                    base_total = None
                    if isinstance(pos, dict):
                        base_available = pos.get('available_to_trade_crypto')
                        base_total = pos.get('total_balance_crypto')
                        # Debug: log what fields are available in the response
                        if asset and asset not in ['USD', 'USDC']:
                            logging.debug(f"   📊 {asset} API fields: total_balance_crypto={base_total}, available_to_trade_crypto={base_available}")
                    else:
                        base_available = getattr(pos, 'available_to_trade_crypto', None)
                        base_total = getattr(pos, 'total_balance_crypto', None)
                        # Debug: log what fields are available in the response
                        if asset and asset not in ['USD', 'USDC']:
                            logging.debug(f"   📊 {asset} API fields: total_balance_crypto={base_total}, available_to_trade_crypto={base_available}")

                    try:
                        available = float(available_val or 0)
                    except Exception:
                        available = 0.0

                    try:
                        held = float(held_val or 0)
                    except Exception:
                        held = 0.0

                    try:
                        base_avail_qty = float(base_available or 0)
                    except Exception:
                        base_avail_qty = 0.0

                    try:
                        base_total_qty = float(base_total or 0)
                    except Exception:
                        base_total_qty = 0.0

                    if asset == 'USD':
                        usd_balance += available
                        usd_held += held
                    elif asset == 'USDC':
                        usdc_balance += available
                        usdc_held += held
                    elif asset:
                        # CRITICAL FIX (Jan 24, 2026): Use total_balance_crypto which includes available + held
                        # This ensures sells can find the FULL position on the exchange
                        # The API provides total_balance_crypto which is the complete amount we own
                        if base_total_qty is not None and base_total_qty > 0:
                            # Use total balance in crypto units (e.g., BTC amount, not USD value)
                            crypto_holdings[asset] = crypto_holdings.get(asset, 0.0) + base_total_qty
                            # Calculate held amount (total - available), ensure non-negative
                            base_held_qty = max(0, base_total_qty - base_avail_qty)
                            if base_held_qty > 0:
                                logging.debug(f"   {asset}: available={base_avail_qty:.8f}, held={base_held_qty:.8f}, total={base_total_qty:.8f}")
                            else:
                                logging.debug(f"   {asset}: total={base_total_qty:.8f}")
                        elif base_avail_qty > 0:
                            # Fallback: if only available_to_trade_crypto is present
                            crypto_holdings[asset] = crypto_holdings.get(asset, 0.0) + base_avail_qty
                            logging.debug(f"   {asset}: available={base_avail_qty:.8f} (total not available)")
                        else:
                            # Last fallback: if base quantities not available, skip (don't use fiat values)
                            # This prevents incorrect calculations
                            logging.debug(f"   {asset}: No crypto quantity data available in API response")

                trading_balance = usd_balance + usdc_balance
                total_held = usd_held + usdc_held
                total_funds = trading_balance + total_held

                result = {
                    "usdc": usdc_balance,
                    "usd": usd_balance,
                    "trading_balance": trading_balance,
                    "usd_held": usd_held,
                    "usdc_held": usdc_held,
                    "total_held": total_held,
                    "total_funds": total_funds,
                    "crypto": crypto_holdings,
                    "consumer_usd": consumer_usd,
                    "consumer_usdc": consumer_usdc,
                }

                _log_balance_snapshot(
                    account_label=f"coinbase:{getattr(self, 'account_identifier', getattr(self, 'account_type', 'PLATFORM'))}",
                    source="get_portfolio_breakdown",
                    usd_available=usd_balance,
                    secondary_available=usdc_balance,
                    secondary_label="USDC",
                    usd_held=usd_held,
                    secondary_held=usdc_held,
                    raw_balances=result,
                    emit_info=verbose,
                    emit_critical=verbose,
                )
                self._log_coinbase_cash_low(usd_balance, "USD available")

                # Cache the result
                self._balance_cache = result
                self._balance_cache_time = time.time()

                return result
            else:
                logging.warning("⚠️  No default portfolio found; falling back to get_accounts()")
        except Exception as e:
            # Format connection errors more clearly for better readability
            error_msg = str(e)
            if 'ConnectionResetError' in error_msg or 'Connection reset' in error_msg:
                logging.warning("⚠️  Portfolio breakdown failed: Network connection reset by Coinbase API")
                logging.warning("   Falling back to get_accounts() method...")
            elif 'Connection aborted' in error_msg or 'ConnectionAbortedError' in error_msg:
                logging.warning("⚠️  Portfolio breakdown failed: Network connection aborted")
                logging.warning("   Falling back to get_accounts() method...")
            elif 'timeout' in error_msg.lower() or 'timed out' in error_msg.lower():
                logging.warning("⚠️  Portfolio breakdown failed: API request timed out")
                logging.warning("   Falling back to get_accounts() method...")
            else:
                logging.warning(f"⚠️  Portfolio breakdown failed, falling back to get_accounts(): {error_msg}")

        try:
            if verbose:
                logging.info("💰 Fetching account balance (Advanced Trade only)...")

            # Use cached accounts if available to avoid redundant API calls
            if self._accounts_cache and self._is_cache_valid(self._accounts_cache_time):
                logging.debug("Using cached accounts data")
                resp = self._accounts_cache
            else:
                # 🔒 CAPITAL PROTECTION: Use exactly 3 retries for balance fetch operations
                # Use retry logic for get_accounts API call to handle rate limiting
                resp = self._api_call_with_retry(
                    self.client.get_accounts,
                    max_retries=BALANCE_FETCH_MAX_RETRIES
                )
                self._accounts_cache = resp
                self._accounts_cache_time = time.time()

            accounts = getattr(resp, 'accounts', []) or (resp.get('accounts', []) if isinstance(resp, dict) else [])
            logging.info(
                "BALANCE RESPONSE SUMMARY: broker=coinbase type=%s accounts=%d",
                type(resp).__name__,
                len(accounts),
            )

            # IMPROVEMENT #2: Validate API permissions
            if not accounts:
                if verbose:
                    logging.warning("=" * 70)
                    logging.warning("⚠️  API PERMISSION CHECK: Zero accounts returned")
                    logging.warning("=" * 70)
                    logging.warning("This usually means:")
                    logging.warning("  1. ❌ API key lacks 'View account details' permission")
                    logging.warning("  2. ❌ No Advanced Trade portfolio created yet")
                    logging.warning("  3. ❌ Wrong API credentials for this account")
                    logging.warning("")
                    logging.warning("FIX:")
                    logging.warning("  1. Go to: https://portal.cloud.coinbase.com/access/api")
                    logging.warning("  2. Edit your API key → Enable 'View' permission")
                    logging.warning("  3. Or create portfolio: https://www.coinbase.com/advanced-portfolio")
                    logging.warning("=" * 70)

            if verbose:
                logging.info("=" * 70)
                logging.info("📊 ACCOUNT BALANCES (v3 get_accounts)")
                logging.info(f"📁 Total accounts returned: {len(accounts)}")
                logging.info("=" * 70)

            for acc in accounts:
                accounts_seen += 1
                # Normalize object/dict access
                if isinstance(acc, dict):
                    currency = acc.get('currency')
                    name = acc.get('name')
                    platform = acc.get('platform')
                    account_type = acc.get('type')
                    available_val = (acc.get('available_balance') or {}).get('value')
                    hold_val = (acc.get('hold') or {}).get('value')
                else:
                    currency = getattr(acc, 'currency', None)
                    name = getattr(acc, 'name', None)
                    platform = getattr(acc, 'platform', None)
                    account_type = getattr(acc, 'type', None)
                    available_val = getattr(getattr(acc, 'available_balance', None), 'value', None)
                    hold_val = getattr(getattr(acc, 'hold', None), 'value', None)

                try:
                    available = float(available_val or 0)
                    hold = float(hold_val or 0)
                except Exception:
                    available = 0.0
                    hold = 0.0

                # IMPROVEMENT #3: Use expanded matching function
                is_tradeable = self._is_account_tradeable(account_type, platform)
                if is_tradeable:
                    tradeable_accounts += 1

                if currency in ("USD", "USDC"):
                    location = "✅ TRADEABLE" if is_tradeable else "❌ CONSUMER"
                    logging.info(
                        f"   {currency:>4} | avail=${available:8.2f} | hold=${hold:8.2f} | type={account_type} | platform={platform} | {location}"
                    )

                    if is_tradeable:
                        if currency == "USD":
                            usd_balance += available
                            usd_held += hold  # Track held funds
                        else:
                            usdc_balance += available
                            usdc_held += hold  # Track held funds
                    else:
                        # IMPROVEMENT #1: Better consumer wallet diagnostics
                        if currency == "USD":
                            consumer_usd += available
                        else:
                            consumer_usdc += available
                elif currency and (available > 0 or hold > 0):
                    # Track non-cash crypto holdings ONLY if tradeable via API
                    # Consumer wallet positions cannot be traded and will cause INSUFFICIENT_FUND errors
                    if is_tradeable:
                        # CRITICAL FIX: Include HELD crypto, not just available
                        # This ensures sells can see the full position (available + held in orders/positions)
                        # Use same logic as portfolio breakdown path for consistency
                        total_crypto = available + hold
                        if total_crypto > 0:
                            crypto_holdings[currency] = total_crypto
                            if hold > 0:
                                logging.info(
                                    f"   ✅ 🪙 {currency}: available={available:.8f}, held={hold:.8f}, total={total_crypto:.8f} (type={account_type}, platform={platform})"
                                )
                            else:
                                logging.info(
                                    f"   ✅ 🪙 {currency}: {available:.8f} (type={account_type}, platform={platform})"
                                )
                    else:
                        # Log consumer wallet holdings separately but don't add to crypto_holdings
                        logging.info(
                            f"   ⏭️  {currency}: {available} in CONSUMER wallet (not API-tradeable, skipping)"
                        )

            trading_balance = usd_balance + usdc_balance
            total_held = usd_held + usdc_held
            total_funds = trading_balance + total_held

            if verbose:
                logging.info(f"   🪙 Crypto Holdings: {len(crypto_holdings)} assets")

            # IMPROVEMENT #1: Enhanced consumer wallet detection and diagnosis
            if consumer_usd > 0 or consumer_usdc > 0:
                if verbose:
                    logging.warning("-" * 70)
                    logging.warning("⚠️  CONSUMER WALLET DETECTED:")
                    logging.warning(f"   🏦 Consumer USD:  ${consumer_usd:.2f}")
                    logging.warning(f"   🏦 Consumer USDC: ${consumer_usdc:.2f}")
                    logging.warning("")
                    logging.warning("These funds are in your Coinbase Consumer wallet and")
                    logging.warning("CANNOT be used for Advanced Trade API orders.")
                    logging.warning("")
                    logging.warning("TO FIX:")
                    logging.warning("  1. Go to: https://www.coinbase.com/advanced-portfolio")
                    logging.warning("  2. Click 'Deposit' on the Advanced Trade portfolio")
                    logging.warning(f"  3. Transfer ${consumer_usd + consumer_usdc:.2f} from Consumer wallet")
                    logging.warning("")
                    logging.warning("After transfer, bot will see funds and start trading! ✅")
                    logging.warning("-" * 70)

            if verbose:
                logging.info(f"📊 API Status: Saw {accounts_seen} accounts, {tradeable_accounts} tradeable")
                logging.info(f"   💎 Tradeable crypto holdings: {len(crypto_holdings)} assets")
                logging.info("=" * 70)

            result = {
                "usdc": usdc_balance,
                "usd": usd_balance,
                "trading_balance": trading_balance,
                "usd_held": usd_held,
                "usdc_held": usdc_held,
                "total_held": total_held,
                "total_funds": total_funds,
                "crypto": crypto_holdings,
                "consumer_usd": consumer_usd,
                "consumer_usdc": consumer_usdc,
            }

            _log_balance_snapshot(
                account_label=f"coinbase:{getattr(self, 'account_identifier', getattr(self, 'account_type', 'PLATFORM'))}",
                source="get_accounts",
                usd_available=usd_balance,
                secondary_available=usdc_balance,
                secondary_label="USDC",
                usd_held=usd_held,
                secondary_held=usdc_held,
                raw_balances=result,
                emit_info=verbose,
                emit_critical=verbose,
            )
            self._log_coinbase_cash_low(usd_balance, "USD available")

            # Cache the result
            self._balance_cache = result
            self._balance_cache_time = time.time()

            return result
        except Exception as e:
            # Explicitly detect authentication failures (401 Unauthorized)
            error_msg = str(e).lower()
            is_auth_error = (
                '401' in str(e) or
                'unauthorized' in error_msg or
                'invalid api key' in error_msg or
                'authentication' in error_msg
            )

            if is_auth_error:
                # Mark permanently so subsequent calls skip the API entirely.
                self._auth_failed = True
                self._is_available = False
                self.exit_only_mode = True
                # Rate-limit the CRITICAL log to once every 300 s to prevent log spam.
                _now = time.time()
                if _now - self._auth_failed_last_logged >= 300.0:
                    self._auth_failed_last_logged = _now
                    logging.critical("❌ AUTHENTICATION FAILURE: Invalid or expired Coinbase API credentials")
                    logging.critical("")
                    logging.critical("This is a BLOCKING error. The bot cannot proceed without valid credentials.")
                    logging.critical("")
                    logging.critical("✅ TO FIX:")
                    logging.critical("  1. Verify COINBASE_API_KEY environment variable is set correctly")
                    logging.critical("  2. Verify COINBASE_API_SECRET environment variable is set correctly")
                    logging.critical("  3. Check that API key has 'View' permissions at:")
                    logging.critical("     https://portal.cloud.coinbase.com/access/api")
                    logging.critical("  4. Ensure API key IP restrictions (if any) include your current IP")
                    logging.critical("")
                    import traceback
                    logging.critical(traceback.format_exc())
                # CRITICAL: Raise immediately instead of returning $0.0
                # This signals startup/hydration to FAIL FAST instead of retrying
                raise RuntimeError("CRITICAL: Coinbase API authentication failed (401). Check credentials and permissions.") from e
            else:
                # For non-auth errors, log and return $0.0 as fallback
                logging.error(f"🔥 ERROR get_account_balance: {e}")
                logging.error("This usually indicates:")
                logging.error("  1. Network connectivity issue")
                logging.error("  2. Coinbase API temporarily unavailable")
                logging.error("  3. API permissions issue")
                logging.error("")
                logging.error("Verify your credentials at:")
                logging.error("  https://portal.cloud.coinbase.com/access/api")
                import traceback
                logging.error(traceback.format_exc())
                return {
                    "usdc": usdc_balance,
                    "usd": usd_balance,
                    "trading_balance": usd_balance + usdc_balance,
                    "usd_held": 0.0,
                    "usdc_held": 0.0,
                    "total_held": 0.0,
                    "total_funds": usd_balance + usdc_balance,
                    "crypto": crypto_holdings,
                    "consumer_usd": consumer_usd,
                    "consumer_usdc": consumer_usdc,
                }

    def get_account_balance(self, verbose: bool = False) -> float:
        """Get USD trading balance with fail-closed behavior (conforms to BaseBroker interface).

        🚑 FIX 4: BALANCE MUST INCLUDE LOCKED FUNDS
        Returns total_equity (available + locked) instead of just available_usd.
        This prevents NIJA from thinking it's broke when it has funds locked in positions.

        CRITICAL FIX (Jan 19, 2026): Fail closed - not "balance = 0"
        - On error: Return last known balance (if available) instead of 0
        - Track consecutive errors to mark broker unavailable
        - Distinguish API errors from actual zero balance

        Args:
            verbose: If True, logs detailed balance breakdown (default: False)

        Returns:
            float: TOTAL EQUITY (cash + positions) not just available cash
                   Returns last known balance on error (not 0)
        """
        # Short-circuit permanently on auth failure — no API call, no log spam.
        if self._auth_failed:
            _now = time.time()
            if _now - self._auth_failed_last_logged >= 300.0:
                self._auth_failed_last_logged = _now
                logger.error(
                    "❌ Coinbase auth permanently failed (401) — balance fetch skipped. "
                    "Update COINBASE_API_KEY/COINBASE_API_SECRET in Railway and redeploy."
                )
            if self._last_known_balance is not None:
                return self._last_known_balance
            return 0.0

        try:
            balance_data = self._get_account_balance_detailed(verbose=verbose)
            if balance_data is None:
                # 🔒 CAPITAL PROTECTION: After 3 failed retries, pause trading cycle
                # API call failed - use last known balance if available
                self._balance_fetch_errors += 1
                if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                    self._is_available = False
                    self.exit_only_mode = True  # Pause new entries, only allow exits
                    logger.error(f"❌ CAPITAL PROTECTION: Coinbase balance fetch failed after {self._balance_fetch_errors} retries")
                    logger.error(f"❌ Trading cycle PAUSED - entering EXIT-ONLY mode")

                if self._last_known_balance is not None:
                    logger.warning(f"⚠️ Coinbase balance fetch failed, using last known balance: ${self._last_known_balance:.2f}")
                    return self._last_known_balance
                else:
                    logger.error("❌ Coinbase balance fetch failed and no last known balance available, returning 0.0")
                    return 0.0

            # 🚑 FIX 4: Return total_funds (available + locked) instead of just trading_balance
            # This ensures rotation and sizing use TOTAL EQUITY not just free cash
            # Fallback chain: total_funds -> trading_balance -> 0.0
            total_funds = balance_data.get('total_funds', None)
            if total_funds is None:
                total_funds = balance_data.get('trading_balance', 0.0)
            result = float(total_funds)

            # Log what we're returning for transparency
            trading_balance = float(balance_data.get('trading_balance', 0.0))
            total_held = float(balance_data.get('total_held', 0.0))

            self._log_coinbase_cash_low(trading_balance, "Available cash (USD+USDC)")

            if total_held > 0:
                logger.debug(f"💎 Total Equity: ${result:.2f} (Available: ${trading_balance:.2f} + Locked: ${total_held:.2f})")
            else:
                logger.debug(f"💰 Total Equity: ${result:.2f} (no locked funds)")

            # SUCCESS: Update last known balance and reset error count
            self._last_known_balance = result
            logger.info(f"ACCOUNT BALANCE HYDRATED: {result}")
            self._log_account_hydrated_gate()
            self._balance_last_updated = time.time()  # Track when balance was last updated (Jan 24, 2026)
            self._balance_fetch_errors = 0
            self._is_available = True
            # 🔒 CAPITAL PROTECTION: Resume trading if it was paused due to balance errors
            if self.exit_only_mode:
                logger.info("✅ Balance fetch successful - resuming normal trading (EXIT-ONLY mode cleared)")
                self.exit_only_mode = False

            return result

        except Exception as e:
            error_str = str(e)
            is_auth_error = (
                '401' in error_str or
                'unauthorized' in error_str.lower() or
                'authentication failed' in error_str.lower() or
                'invalid api key' in error_str.lower()
            )
            if is_auth_error:
                # Permanently disable Coinbase balance fetches — retrying a bad key wastes
                # API quota and floods the logs.  Only a redeploy with fresh credentials
                # can clear this flag.
                self._auth_failed = True
                self._is_available = False
                self.exit_only_mode = True
                _now = time.time()
                if _now - self._auth_failed_last_logged >= 300.0:
                    self._auth_failed_last_logged = _now
                    logger.error(f"❌ Exception fetching Coinbase balance: {e}")
                    logger.error(
                        "❌ Coinbase auth permanently failed (401) — balance fetch disabled. "
                        "Update COINBASE_API_KEY/COINBASE_API_SECRET in Railway and redeploy."
                    )
            else:
                logger.error(f"❌ Exception fetching Coinbase balance: {e}")
                self._balance_fetch_errors += 1
                if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                    self._is_available = False
                    self.exit_only_mode = True  # Pause new entries after consecutive errors
                    logger.error(f"❌ CAPITAL PROTECTION: Coinbase marked unavailable after {self._balance_fetch_errors} consecutive errors")
                    logger.error(f"❌ Trading cycle PAUSED - entering EXIT-ONLY mode")

            # Return last known balance instead of 0
            if self._last_known_balance is not None:
                logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                return self._last_known_balance

            return 0.0

    def get_account_balance_detailed(self, verbose: bool = False) -> dict:
        """Get detailed account balance information including crypto holdings.

        This is a public wrapper around _get_account_balance_detailed() for
        callers that need the full balance breakdown (crypto holdings, consumer wallets, etc).

        Args:
            verbose: If True, logs detailed balance breakdown (default: False)

        Returns:
            dict: Detailed balance info with keys: usdc, usd, trading_balance, crypto, consumer_usd, consumer_usdc
        """
        return self._get_account_balance_detailed(verbose=verbose)

    def cancel_all_orders(self) -> int:
        """Cancel all open orders on Coinbase.

        Uses the Coinbase Advanced Trade API to list and cancel every open
        order. Delegates to the base-class default if the client is not yet
        initialized.

        Returns:
            int: Number of orders successfully cancelled.
        """
        if self.client is None:
            return 0

        cancelled = 0
        try:
            resp = self.client.list_orders(order_status=["OPEN"])
            orders = getattr(resp, 'orders', None)
            if isinstance(resp, dict):
                orders = resp.get('orders', [])
            if not orders:
                return 0

            for order in orders:
                order_id = (
                    order.get('order_id') if isinstance(order, dict)
                    else getattr(order, 'order_id', None)
                )
                if not order_id:
                    continue
                try:
                    self.client.cancel_orders(order_ids=[order_id])
                    logger.info(f"   ✅ Cancelled Coinbase order: {order_id}")
                    cancelled += 1
                except Exception as exc:
                    logger.warning(f"   ⚠️ Could not cancel order {order_id}: {exc}")
        except Exception as e:
            logger.error(f"cancel_all_orders: Coinbase error: {e}")

        return cancelled

    def is_available(self) -> bool:
        """
        Check if Coinbase broker is available for trading.

        Returns False if there have been 3+ consecutive balance fetch errors.
        This prevents trading when the API is not working properly.

        Returns:
            bool: True if broker is available, False if unavailable
        """
        return self._is_available

    def get_error_count(self) -> int:
        """
        Get the number of consecutive balance fetch errors.

        Returns:
            int: Number of consecutive errors
        """
        return self._balance_fetch_errors

    def get_total_capital(self, include_positions: bool = True) -> Dict:
        """
        Get total capital including both free balance and open position values.

        PRO MODE Feature: Counts open positions as available capital for rotation trading.

        Args:
            include_positions: If True, includes position values in total capital (default True)

        Returns:
            dict: Capital breakdown with keys:
                - free_balance: Available USD/USDC for new trades
                - position_value: Total USD value of all open positions
                - total_capital: free_balance + position_value
                - positions: List of positions with values
                - position_count: Number of open positions
        """
        try:
            # Get free balance
            free_balance = self.get_account_balance()

            # Get positions and calculate their values
            positions = self.get_positions()
            position_value_total = 0.0
            position_details = []

            if include_positions:
                for pos in positions:
                    symbol = pos.get('symbol')
                    quantity = pos.get('quantity', 0)

                    if not symbol or quantity <= 0:
                        continue

                    # Get current price for position
                    try:
                        price = self.get_current_price(symbol)
                        if price > 0:
                            value = quantity * price
                            position_value_total += value
                            position_details.append({
                                'symbol': symbol,
                                'quantity': quantity,
                                'price': price,
                                'value': value
                            })
                    except Exception as price_err:
                        logger.warning(f"⚠️ Could not get price for {symbol}: {price_err}")
                        continue

            total_capital = free_balance + position_value_total

            result = {
                'free_balance': free_balance,
                'position_value': position_value_total,
                'total_capital': total_capital,
                'positions': position_details,
                'position_count': len(position_details)
            }

            logger.debug(f"💰 Total capital: ${total_capital:.2f} (free: ${free_balance:.2f}, positions: ${position_value_total:.2f})")

            return result

        except Exception as e:
            logger.error(f"Error calculating total capital: {e}")
            return {
                'free_balance': 0.0,
                'position_value': 0.0,
                'total_capital': 0.0,
                'positions': [],
                'position_count': 0
            }

    def get_account_balance_OLD_BROKEN_METHOD(self):
        """
        OLD METHOD - DOES NOT WORK - Kept for reference
        Parse balances from ONLY v3 Advanced Trade API

        CRITICAL: Consumer wallet balances are NOT usable for API trading.
        Only Advanced Trade portfolio balance can be used for orders.
        This method ONLY returns Advanced Trade balance to prevent mismatches.
        """
        usd_balance = 0.0
        usdc_balance = 0.0
        consumer_usd = 0.0
        consumer_usdc = 0.0
        crypto_holdings: Dict[str, float] = {}

        try:
            # Check v2 Consumer wallets for DIAGNOSTIC purposes only
            logging.info(f"💰 Checking v2 API (Consumer wallets - DIAGNOSTIC ONLY)...")
            try:
                import requests
                import time
                import jwt
                from cryptography.hazmat.primitives import serialization

                api_key = os.getenv("COINBASE_API_KEY")
                api_secret = os.getenv("COINBASE_API_SECRET", "") or os.getenv("COINBASE_PEM_CONTENT", "")

                if not api_secret:
                    raise ValueError("COINBASE_API_SECRET/COINBASE_PEM_CONTENT environment variable not set")

                # Normalize PEM
                api_secret = api_secret.replace("\\n", "\n").strip()

                from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
                private_key = serialization.load_pem_private_key(api_secret.encode('utf-8'), password=None)
                if not isinstance(private_key, EllipticCurvePrivateKey):
                    raise ValueError("Expected EC private key for Coinbase JWT")

                # Make v2 API call
                uri = "GET api.coinbase.com/v2/accounts"
                payload = {
                    'sub': api_key,
                    'iss': 'coinbase-cloud',
                    'nbf': int(time.time()),
                    'exp': int(time.time()) + 120,
                    'aud': ['coinbase-apis'],
                    'uri': uri
                }
                token = jwt.encode(payload, private_key, algorithm='ES256',
                                  headers={'kid': api_key, 'nonce': str(int(time.time()))})
                headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
                response = requests.get(f"https://api.coinbase.com/v2/accounts", headers=headers, timeout=10)

                if response.status_code == 200:
                    data = response.json()
                    v2_accounts = data.get('data', [])
                    logging.info(f"📁 v2 Consumer API: {len(v2_accounts)} account(s)")

                    for acc in v2_accounts:
                        currency_obj = acc.get('currency', {})
                        currency = currency_obj.get('code', 'N/A') if isinstance(currency_obj, dict) else currency_obj
                        balance_obj = acc.get('balance', {})
                        balance = float(balance_obj.get('amount', 0) if isinstance(balance_obj, dict) else balance_obj or 0)
                        account_type = acc.get('type', 'unknown')
                        name = acc.get('name', 'Unknown')

                        if currency == "USD":
                            consumer_usd += balance
                            if balance > 0:
                                logging.info(f"   📊 Consumer USD: ${balance:.2f} (type={account_type}, name={name}) [NOT TRADABLE VIA API]")
                        elif currency == "USDC":
                            consumer_usdc += balance
                            if balance > 0:
                                logging.info(f"   📊 Consumer USDC: ${balance:.2f} (type={account_type}, name={name}) [NOT TRADABLE VIA API]")
                else:
                    logging.warning(f"⚠️  v2 API returned status {response.status_code}")

            except Exception as v2_error:
                logging.warning(f"⚠️  v2 API check failed: {v2_error}")

            # Check v3 Advanced Trade API - THIS IS THE ONLY TRADABLE BALANCE
            logging.info(f"💰 Checking v3 API (Advanced Trade - TRADABLE BALANCE)...")
            try:
                logging.info(f"   🔍 Calling client.list_accounts()...")
                accounts_resp = self.client.list_accounts() if hasattr(self.client, 'list_accounts') else self.client.get_accounts()
                accounts = getattr(accounts_resp, 'accounts', [])
                logging.info(f"📁 v3 Advanced Trade API: {len(accounts)} account(s)")

                # ENHANCED DEBUG: Show ALL accounts
                if len(accounts) == 0:
                    logging.error(f"   🚨 API returned ZERO accounts!")
                    logging.error(f"   Response type: {type(accounts_resp)}")
                    logging.error(f"   Response object: {accounts_resp}")
                else:
                    logging.info(f"   📋 Listing all {len(accounts)} accounts:")

                for account in accounts:
                    currency = getattr(account, 'currency', None)
                    available_obj = getattr(account, 'available_balance', None)
                    available = float(getattr(available_obj, 'value', 0) or 0)
                    account_type = getattr(account, 'type', None)
                    account_name = getattr(account, 'name', 'Unknown')
                    account_uuid = getattr(account, 'uuid', 'no-uuid')

                    # DEBUG: Log EVERY account we see
                    logging.info(f"      → {currency}: ${available:.2f} | {account_name} | {account_type} | UUID: {account_uuid[:8]}...")

                    # ONLY count Advanced Trade balances for trading
                    if currency == "USD":
                        usd_balance += available
                        if available > 0:
                            logging.info(f"   ✅ Advanced Trade USD: ${available:.2f} (name={account_name}, type={account_type}) [TRADABLE]")
                    elif currency == "USDC":
                        usdc_balance += available
                        if available > 0:
                            logging.info(f"   ✅ Advanced Trade USDC: ${available:.2f} (name={account_name}, type={account_type}) [TRADABLE]")
                    elif available > 0 and currency:
                        crypto_holdings[currency] = crypto_holdings.get(currency, 0) + available
            except Exception as v3_error:
                logging.error(f"⚠️  v3 API check failed!")
                logging.error(f"   Error type: {type(v3_error).__name__}")
                logging.error(f"   Error message: {v3_error}")
                import traceback
                logging.error(f"   Traceback: {traceback.format_exc()}")

            # CRITICAL FIX: ONLY Advanced Trade balances are tradeable
            # Consumer wallet balances CANNOT be used for trading via API
            # The market_order_buy() function can ONLY access Advanced Trade portfolio
            trading_balance = usdc_balance if usdc_balance > 0 else usd_balance

            # IGNORE ALLOW_CONSUMER_USD flag - it's misleading
            # Consumer wallets are simply NOT accessible for API trading
            if getattr(self, 'allow_consumer_usd', False) and (consumer_usd > 0 or consumer_usdc > 0):
                logging.warning("⚠️  ALLOW_CONSUMER_USD is enabled, but API cannot trade from Consumer wallets!")
                logging.warning("   This flag has no effect. Transfer funds to Advanced Trade instead.")

            logging.info("=" * 70)
            logging.info("💰 BALANCE SUMMARY:")
            logging.info(f"   Consumer USD:  ${consumer_usd:.2f} ❌ [NOT TRADABLE - API LIMITATION]")
            logging.info(f"   Consumer USDC: ${consumer_usdc:.2f} ❌ [NOT TRADABLE - API LIMITATION]")
            logging.info(f"   Advanced Trade USD:  ${usd_balance:.2f} ✅ [TRADABLE]")
            logging.info(f"   Advanced Trade USDC: ${usdc_balance:.2f} ✅ [TRADABLE]")
            logging.info(f"   ▶ TRADING BALANCE: ${trading_balance:.2f}")
            logging.info("")

            # Warn if funds are insufficient (using module-level constants)
            if trading_balance < MINIMUM_BALANCE_PROTECTION:
                funding_needed = MINIMUM_BALANCE_PROTECTION - trading_balance
                logging.error("=" * 70)
                logging.error("🚨 CRITICAL: INSUFFICIENT TRADING BALANCE!")
                logging.error(f"   Current balance: ${trading_balance:.2f}")
                logging.error(f"   MINIMUM_BALANCE (Protection): ${MINIMUM_BALANCE_PROTECTION:.2f}")
                logging.error(f"   💵 Funding Needed: ${funding_needed:.2f}")
                logging.error(f"   Why? Minimum for small trades to cover fees and safety margin")
                logging.error("")
                if (consumer_usd > 0 or consumer_usdc > 0):
                    logging.error("   🔍 ROOT CAUSE: Your funds are in Consumer wallet!")
                    logging.error(f"   Consumer wallet has ${consumer_usd + consumer_usdc:.2f} (NOT TRADABLE)")
                    logging.error(f"   Advanced Trade has ${trading_balance:.2f} (TRADABLE)")
                    logging.error("")
                    logging.error("   🔧 SOLUTION: Transfer to Advanced Trade")
                    logging.error("      1. Go to: https://www.coinbase.com/advanced-portfolio")
                    logging.error("      2. Click 'Deposit' → 'From Coinbase'")
                    logging.error(f"      3. Transfer ${consumer_usd + consumer_usdc:.2f} USD/USDC to Advanced Trade")
                    logging.error("      4. Instant transfer, no fees")
                    logging.error("")
                    logging.error("   ❌ CANNOT FIX WITH CODE:")
                    logging.error("      The Coinbase Advanced Trade API cannot access Consumer wallets")
                    logging.error("      This is a Coinbase API limitation, not a bot issue")
                elif trading_balance == 0:
                    logging.error("   No funds detected in any account")
                    logging.error("   Add funds to your Coinbase account")
                else:
                    logging.error("   Your balance is very low for reliable trading")
                    logging.error("   💡 Note: Funds will become available as open positions are sold")
                    logging.error("   💡 Bot will attempt to trade but with very limited capacity")
                    logging.error(f"   With ${trading_balance:.2f}, position sizing will be extremely small")
                    logging.error("")
                    logging.error("   🎯 RECOMMENDED: Deposit at least $25-$50")
                    logging.error("      - Allows multiple trades")
                    logging.error("      - Better position sizing")
                    logging.error("      - Strategy works more effectively")
                logging.error("=" * 70)
            elif trading_balance < MINIMUM_TRADING_BALANCE:
                funding_recommended = MINIMUM_TRADING_BALANCE - trading_balance
                logging.warning("=" * 70)
                logging.warning("⚠️  WARNING: Trading balance below recommended minimum")
                logging.warning(f"   Current balance: ${trading_balance:.2f}")
                logging.warning(f"   MINIMUM_TRADING_BALANCE (Recommended): ${MINIMUM_TRADING_BALANCE:.2f}")
                logging.warning(f"   💵 Additional Funding Recommended: ${funding_recommended:.2f}")
                logging.warning("")
                logging.warning("   Bot can operate but with limited capacity")
                logging.warning("   💡 Add funds for optimal trading performance")
                logging.warning("   💡 Or wait for positions to close and reinvest profits")
                logging.warning("=" * 70)
            else:
                logging.info(f"   ✅ Sufficient funds in Advanced Trade for trading!")

            logging.info("=" * 70)

            return {
                "usdc": usdc_balance,
                "usd": usd_balance,
                "trading_balance": trading_balance,
                "crypto": crypto_holdings,
                "consumer_usd": consumer_usd,
                "consumer_usdc": consumer_usdc,
            }
        except Exception as e:
            logging.error(f"🔥 ERROR get_account_balance: {e}")
            import traceback
            traceback.print_exc()
            return {
                "usdc": 0.0,
                "usd": 0.0,
                "trading_balance": 0.0,
                "crypto": {},
                "consumer_usd": 0.0,
                "consumer_usdc": 0.0,
            }

    def _dump_portfolio_summary(self):
        """Diagnostic: dump all portfolios and their USD/USDC balances"""
        try:
            # RATE LIMIT FIX: Wrap get_accounts with retry logic to prevent 429 errors
            accounts_resp = self._api_call_with_retry(self.client.get_accounts)
            accounts = getattr(accounts_resp, 'accounts', [])
            usd_total = 0.0
            usdc_total = 0.0
            for a in accounts:
                curr = getattr(a, 'currency', None)
                av = float(getattr(getattr(a, 'available_balance', None), 'value', 0) or 0)
                if curr == "USD":
                    usd_total += av
                elif curr == "USDC":
                    usdc_total += av
            logging.info(f"   Default portfolio | USD: ${usd_total:.2f} | USDC: ${usdc_total:.2f}")
        except Exception as e:
            logging.warning(f"⚠️ Portfolio summary failed: {e}")

    def get_usd_usdc_inventory(self) -> list[str]:
        """Return a formatted USD/USDC inventory for logging by callers.

        This method mirrors the inventory logic used by diagnostics but returns
        strings so the caller can log with its own logger configuration
        (important because some apps only attach handlers to the 'nija' logger).
        """
        lines: list[str] = []
        try:
            # RATE LIMIT FIX: Wrap get_accounts with retry logic to prevent 429 errors
            resp = self._api_call_with_retry(self.client.get_accounts)
            accounts = getattr(resp, 'accounts', []) or (resp.get('accounts', []) if isinstance(resp, dict) else [])
            usd_total = 0.0
            usdc_total = 0.0

            def _as_float(v):
                try:
                    return float(v)
                except Exception:
                    return 0.0

            for a in accounts:
                if isinstance(a, dict):
                    currency = a.get('currency')
                    name = a.get('name')
                    platform = a.get('platform')
                    account_type = a.get('type')
                    av = (a.get('available_balance') or {}).get('value')
                    hd = (a.get('hold') or {}).get('value')
                else:
                    currency = getattr(a, 'currency', None)
                    name = getattr(a, 'name', None)
                    platform = getattr(a, 'platform', None)
                    account_type = getattr(a, 'type', None)
                    av = getattr(getattr(a, 'available_balance', None), 'value', None)
                    hd = getattr(getattr(a, 'hold', None), 'value', None)

                is_tradeable = account_type == "ACCOUNT_TYPE_CRYPTO" or (platform and "ADVANCED_TRADE" in str(platform))

                if currency in ("USD", "USDC"):
                    avf = _as_float(av)
                    hdf = _as_float(hd)
                    tag = "TRADEABLE" if is_tradeable else "CONSUMER"
                    lines.append(f"{currency:>4} | name={name} | platform={platform} | type={account_type} | avail={avf:>10.2f} | held={hdf:>10.2f} | {tag}")
                    if is_tradeable:
                        if currency == "USD":
                            usd_total += avf
                        else:
                            usdc_total += avf

            lines.append("-" * 70)
            trading = usd_total + usdc_total
            lines.append(f"Totals → USD: ${usd_total:.2f} | USDC: ${usdc_total:.2f} | Trading Balance: ${trading:.2f}")
            if usd_total == 0.0 and usdc_total == 0.0:
                lines.append("👉 Move funds into your Advanced Trade portfolio: https://www.coinbase.com/advanced-portfolio")
        except Exception as e:
            lines.append(f"⚠️ Failed to fetch USD/USDC inventory: {e}")

        return lines

    def _log_insufficient_fund_context(self, base_currency: str, quote_currency: str) -> None:
        """Log available balances for base/quote/USD/USDC across portfolios for diagnostics."""
        try:
            # RATE LIMIT FIX: Wrap get_accounts with retry logic to prevent 429 errors
            resp = self._api_call_with_retry(self.client.get_accounts)
            accounts = getattr(resp, 'accounts', []) or (resp.get('accounts', []) if isinstance(resp, dict) else [])

            def _as_float(val):
                try:
                    return float(val)
                except Exception:
                    return 0.0

            interesting = {base_currency, quote_currency, 'USD', 'USDC'}
            logger.error(f"   Fund snapshot ({', '.join(sorted(interesting))})")
            for a in accounts:
                if isinstance(a, dict):
                    currency = a.get('currency')
                    platform = a.get('platform')
                    account_type = a.get('type')
                    av = (a.get('available_balance') or {}).get('value')
                    hd = (a.get('hold') or {}).get('value')
                else:
                    currency = getattr(a, 'currency', None)
                    platform = getattr(a, 'platform', None)
                    account_type = getattr(a, 'type', None)
                    av = getattr(getattr(a, 'available_balance', None), 'value', None)
                    hd = getattr(getattr(a, 'hold', None), 'value', None)

                if currency not in interesting:
                    continue

                avf = _as_float(av)
                hdf = _as_float(hd)
                tag = "TRADEABLE" if account_type == "ACCOUNT_TYPE_CRYPTO" or (platform and "ADVANCED_TRADE" in str(platform)) else "CONSUMER"
                logger.error(f"     {currency:>4} | avail={avf:>14.6f} | held={hdf:>12.6f} | type={account_type} | platform={platform} | {tag}")
        except Exception as diag_err:
            logger.error(f"   ⚠️ fund diagnostic failed: {diag_err}")

    def _get_product_metadata(self, symbol: str) -> Dict:
        """Fetch and cache product metadata (base_increment, quote_increment)."""
        # Ensure cache exists (defensive programming)
        if not hasattr(self, '_product_cache'):
            self._product_cache = {}

        if symbol in self._product_cache:
            return self._product_cache[symbol]

        meta: Dict = {}
        try:
            # RATE LIMIT FIX: Wrap get_product with rate limiter to prevent 429 errors
            def _fetch_product():
                return self.client.get_product(product_id=symbol)

            if self._rate_limiter:
                product = self._rate_limiter.call('get_product', _fetch_product)
            else:
                product = _fetch_product()

            if isinstance(product, dict):
                meta = product
            else:
                # Serialize SDK object to dict
                meta = _serialize_object_to_dict(product)
            # Some SDK responses nest data under a top-level "product" key
            if isinstance(meta, dict) and 'product' in meta and isinstance(meta['product'], dict):
                meta = meta['product']
            # Some responses wrap the single product in a list under "products"
            if isinstance(meta, dict) and 'products' in meta and isinstance(meta['products'], list) and meta['products']:
                first = meta['products'][0]
                if isinstance(first, dict):
                    meta = first
        except Exception as e:
            logger.warning(f"⚠️ Could not fetch product metadata for {symbol}: {e}")

        self._product_cache[symbol] = meta
        return meta

    def _fetch_actual_fill_price(self, order_dict: dict, symbol: str) -> Optional[float]:
        """
        Resolve the actual average fill price for a completed Coinbase order.

        Checks (in priority order):
          1. ``success_response.average_filled_price`` — present in some immediate responses
          2. ``get_order(order_id)``                   — follow-up API call for the real fill data
          3. ``get_current_price(symbol)``             — live market price as last resort

        Returns float or None.
        """
        # 1. Immediate response field
        success_response = order_dict.get('success_response', {}) if isinstance(order_dict, dict) else {}
        price_str = (success_response or {}).get('average_filled_price')
        if price_str:
            try:
                p = float(price_str)
                if p > 0:
                    return p
            except (TypeError, ValueError):
                pass

        # 2. Follow-up get_order() call to fetch actual fill details
        order_id = (
            (success_response or {}).get('order_id')
            or (order_dict.get('order_id') if isinstance(order_dict, dict) else None)
        )
        if order_id and self.client and hasattr(self.client, 'get_order'):
            try:
                resp = self.client.get_order(order_id=order_id)
                resp_dict = _serialize_object_to_dict(resp)
                if isinstance(resp_dict, dict):
                    order_info = resp_dict.get('order', resp_dict)
                    avg_price = order_info.get('average_filled_price')
                    if avg_price:
                        p = float(avg_price)
                        if p > 0:
                            logger.debug(f"[FillVerify] {symbol}: confirmed fill @ ${p:.4g} (get_order)")
                            return p
            except Exception as _e:
                logger.debug(f"[FillVerify] {symbol}: get_order() unavailable: {_e}")

        # 3. Live market price as last resort
        return self.get_current_price(symbol)

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False
    ) -> Dict:
        """
        Place market order with balance verification (and optional bypasses for emergencies).

        Args:
            symbol: Trading pair (e.g., 'BTC-USD')
            side: 'buy' or 'sell'
            quantity: Amount to trade
            size_type: 'quote' for USD amount (default) or 'base' for crypto amount
            ignore_balance: Bypass balance validation (EMERGENCY ONLY - FIX 1)
            ignore_min_trade: Bypass minimum trade size validation (EMERGENCY ONLY - FIX 1)
            force_liquidate: Bypass ALL validation (EMERGENCY ONLY - FIX 1)

        Returns:
            Order response dictionary
        """
        # 🍎 CRITICAL LAYER 0: APP STORE MODE CHECK (Absolute Block)
        # This check happens BEFORE all other checks to ensure Apple App Review safety
        # When APP_STORE_MODE=true, NO real orders can be placed
        try:
            from bot.app_store_mode import get_app_store_mode
            app_store_mode = get_app_store_mode()
            if app_store_mode.is_enabled():
                return app_store_mode.block_execution_with_log(
                    operation='place_market_order',
                    symbol=symbol,
                    side=side,
                    size=quantity
                )
        except ImportError:
            # App Store mode module not available - continue with other checks
            pass

        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            return _auth_block
        
        try:
            # CRITICAL FIX (Jan 10, 2026): Validate symbol parameter before any API calls
            # Prevents "ProductID is invalid" errors from Coinbase API
            if not symbol:
                logger.error("❌ INVALID SYMBOL: Symbol parameter is None or empty")
                logger.error(f"   Side: {side}, Quantity: {quantity}, Size Type: {size_type}")
                return {
                    "status": "error",
                    "error": "INVALID_SYMBOL",
                    "message": "Symbol parameter is None or empty",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

            if not isinstance(symbol, str):
                logger.error(f"❌ INVALID SYMBOL: Symbol must be string, got {type(symbol)}")
                logger.error(f"   Symbol value: {symbol}")
                return {
                    "status": "error",
                    "error": "INVALID_SYMBOL",
                    "message": f"Symbol must be string, got {type(symbol)}",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

            # Validate symbol format (should be like "BTC-USD", "ETH-USD", etc.)
            # 🔒 LAYER 1: BROKER ISOLATION CHECK (Steps 2-6)
            _iso = _check_broker_isolation(self.broker_type, side)
            if _iso is not None:
                return _iso

            if '-' not in symbol or len(symbol) < 5:
                logger.error(f"❌ INVALID SYMBOL: Invalid format '{symbol}'")
                logger.error(f"   Expected format: BASE-QUOTE (e.g., 'BTC-USD')")
                logger.error(f"   Side: {side}, Quantity: {quantity}")
                return {
                    "status": "error",
                    "error": "INVALID_SYMBOL",
                    "message": f"Invalid symbol format '{symbol}' - expected 'BASE-QUOTE'",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

            # Global BUY guard: block all buys when emergency stop is active or HARD_BUY_OFF=1
            try:
                import os as _os
                lock_path = _os.path.join(_os.path.dirname(__file__), '..', 'TRADING_EMERGENCY_STOP.conf')
                hard_buy_off = (_os.getenv('HARD_BUY_OFF', '0') in ('1', 'true', 'True'))
                if side.lower() == 'buy' and (hard_buy_off or _os.path.exists(lock_path)):
                    logger.error("🛑 BUY BLOCKED at broker layer: SELL-ONLY mode or HARD_BUY_OFF active")
                    logger.error(f"   Symbol: {symbol}")
                    logger.error(f"   Reason: {'HARD_BUY_OFF' if hard_buy_off else 'TRADING_EMERGENCY_STOP.conf present'}")
                    return {
                        "status": "unfilled",
                        "error": "BUY_BLOCKED",
                        "message": "Global buy guard active (sell-only mode)",
                        "partial_fill": False,
                        "filled_pct": 0.0
                    }
            except Exception:
                # If guard check fails, proceed but log later if needed
                pass

            # 🚑 FIX #1: FORCE SELL OVERRIDE - SELL orders bypass ALL restrictions
            # ================================================================
            # CRITICAL: SELL orders are NEVER blocked by:
            #   ✅ MINIMUM_TRADING_BALANCE (balance checks only apply to BUY)
            #   ✅ MIN_CASH_TO_BUY (balance checks only apply to BUY)
            #   ✅ ENTRY_ONLY mode / EXIT_ONLY mode (blocks BUY, not SELL)
            #   ✅ Broker preference routing (SELL always executes)
            #   ✅ Emergency stop flags (only block BUY)
            #
            # This ensures:
            #   - Stop-loss exits always execute
            #   - Emergency liquidation always executes
            #   - Losing positions can always be closed
            #   - Capital bleeding can always be stopped
            # ================================================================

            # Log explicit bypass for SELL orders
            if side.lower() == 'sell':
                logger.info(f"🛡️ PROTECTIVE SELL MODE for {symbol}: EMERGENCY EXIT MODE — SELL ONLY")
                logger.info(f"   ✅ Balance validation: SKIPPED (protective exit)")
                logger.info(f"   ✅ Minimum balance check: SKIPPED (protective exit)")
                logger.info(f"   ✅ EXIT-ONLY mode: ALLOWED (protective exit)")
                logger.info(f"   ✅ Capital preservation: ACTIVE")

            # FIX 2: Reject BUY orders when in EXIT-ONLY mode
            # NOTE: SELL orders are NOT checked here - they always pass through
            if side.lower() == 'buy' and getattr(self, 'exit_only_mode', False) and not force_liquidate:
                logger.error(f"❌ BUY order rejected: Coinbase is in EXIT-ONLY mode (balance < ${COINBASE_MINIMUM_BALANCE:.2f})")
                logger.error(f"   Only SELL orders are allowed to close existing positions")
                logger.error(f"   To enable new entries, fund your account to at least ${COINBASE_MINIMUM_BALANCE:.2f}")
                return {
                    "status": "unfilled",
                    "error": "EXIT_ONLY_MODE",
                    "message": f"BUY orders blocked: Account balance below ${COINBASE_MINIMUM_BALANCE:.2f} minimum",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

            if quantity <= 0:
                raise ValueError(f"Refusing to place {side} order with non-positive size: {quantity}")

            base_currency, quote_currency = (symbol.split('-') + ['USD'])[:2]

            # 🛡️ PROTECTIVE EXIT OVERRIDE - Skip balance check for protective exits
            # This allows NIJA to exit losing positions for capital preservation
            if force_liquidate or ignore_balance:
                logger.warning(f"🛡️ PROTECTIVE EXIT MODE for {symbol} (force_liquidate={force_liquidate}, ignore_balance={ignore_balance})")

            # PRE-FLIGHT CHECK: Verify sufficient balance before placing order
            # CRITICAL: This check ONLY applies to BUY orders
            # SELL orders ALWAYS bypass this check
            # SKIP if force_liquidate or ignore_balance is True
            if side.lower() == 'buy' and not (force_liquidate or ignore_balance):
                try:
                    trading_balance = _get_authoritative_broker_balance_usd(self.broker_type.value)
                except Exception as bal_exc:
                    logger.error(
                        "❌ PRE-FLIGHT CHECK FAILED: CapitalAuthority unavailable for %s (%s)",
                        self.broker_type.value,
                        bal_exc,
                    )
                    return {
                        "status": "unfilled",
                        "error": "CAPITAL_AUTHORITY_UNAVAILABLE",
                        "message": "CapitalAuthority is not ready; broker balance checks are blocked",
                        "partial_fill": False,
                        "filled_pct": 0.0
                    }
                try:
                    min_trade_floor = max(
                        1.0,
                        float(
                            os.getenv('MIN_TRADE_USD')
                            or os.getenv('MIN_NOTIONAL_OVERRIDE')
                            or os.getenv('MIN_NOTIONAL_USD')
                            or '10.0'
                        ),
                    )
                except (TypeError, ValueError):
                    min_trade_floor = 10.0

                try:
                    allocation_pct = float(os.getenv('MAX_TRADE_PERCENT', '0.10')) * 100.0
                except (TypeError, ValueError):
                    allocation_pct = 10.0

                logger.info(f"💰 Pre-flight balance check for {symbol}:")
                logger.info(f"   Available: ${trading_balance:.2f}")
                logger.info(f"   Required:  ${quantity:.2f}")

                # ADD FIX #2: Add 2% safety buffer for fees/rounding (Coinbase typically takes 0.5-1%)
                safety_buffer = quantity * 0.02  # 2% buffer
                required_with_buffer = quantity + safety_buffer

                if trading_balance < required_with_buffer:
                    error_msg = f"Insufficient funds: ${trading_balance:.2f} available, ${required_with_buffer:.2f} required (with 2% fee buffer)"
                    logger.error(f"❌ PRE-FLIGHT CHECK FAILED: {error_msg}")
                    logger.error(f"   Bot detected ${trading_balance:.2f} but needs ${required_with_buffer:.2f} for this order")
                    logger.error(
                        "   Sizing diagnostics: order=$%.2f fee_buffer=$%.2f min_trade_usd=$%.2f allocation_pct=%.2f%%",
                        quantity,
                        safety_buffer,
                        min_trade_floor,
                        allocation_pct,
                    )

                    # Log USD/USDC inventory for debugging
                    logger.error(f"   Account inventory:")
                    inventory_lines = self.get_usd_usdc_inventory()
                    for line in inventory_lines:
                        logger.error(f"     {line}")

                    return {
                        "status": "unfilled",
                        "error": "INSUFFICIENT_FUND",
                        "message": error_msg,
                        "partial_fill": False,
                        "filled_pct": 0.0
                    }

            # ============================================================
            # 🛡️ EXECUTION LAYER HARDENING (Feb 16, 2026) - CRITICAL
            # ============================================================
            # This enforcement runs at the EXECUTION LAYER and CANNOT be bypassed
            # by strategy layer, signal engine, copy trading, or broker adapters.
            #
            # Enforces:
            # 1. User position cap (match platform cap)
            # 2. Minimum per-position allocation (5-10% of account)
            # 3. Block new entries below $X minimum position size
            # 4. Consolidate dust positions
            # 5. Disable trading if average position size < fee threshold
            #
            # CRITICAL: These checks only apply to BUY orders (new positions).
            # SELL orders always bypass to ensure exits can execute.
            # ============================================================
            if EXECUTION_HARDENING_AVAILABLE and side.lower() == 'buy' and not force_liquidate:
                try:
                    # Get current positions for validation
                    current_positions = self.get_positions()
                    
                    # Get account balance from CapitalAuthority (exclusive financial truth source)
                    account_balance = _get_authoritative_broker_balance_usd(self.broker_type.value)
                    
                    # Get hardening enforcer
                    hardening: Any = get_execution_layer_hardening(broker_type='coinbase')
                    
                    # Validate order against ALL hardening requirements
                    if hardening and hasattr(hardening, 'validate_order_hardening'):
                        is_valid, error_reason, validation_details = hardening.validate_order_hardening(
                            symbol=symbol,
                            side=side,
                            position_size_usd=quantity,
                            balance=account_balance,
                            current_positions=current_positions,
                            user_id=getattr(self, 'user_id', None),
                            force_liquidate=force_liquidate
                        )
                    else:
                        is_valid, error_reason, validation_details = True, None, {}
                    
                    if not is_valid:
                        # Hardening check FAILED - block this order
                        logger.error("=" * 80)
                        logger.error("🛡️ EXECUTION LAYER HARDENING: ORDER BLOCKED")
                        logger.error("=" * 80)
                        logger.error(f"Symbol: {symbol}")
                        logger.error(f"Side: {side}")
                        logger.error(f"Position Size: ${quantity:.2f}")
                        logger.error(f"Balance: ${account_balance:.2f}")
                        logger.error(f"Current Positions: {len(current_positions)}")
                        logger.error(f"Reason: {error_reason}")
                        logger.error("")
                        logger.error("This order was blocked to prevent:")
                        logger.error("  • Excessive position count (exceeding tier limits)")
                        logger.error("  • Position sizes too small to be profitable")
                        logger.error("  • Dust accumulation and fee bleeding")
                        logger.error("  • Average position size below profitability threshold")
                        logger.error("")
                        logger.error("To fix: Close small positions or increase position size")
                        logger.error("=" * 80)
                        
                        return {
                            "status": "unfilled",
                            "error": "HARDENING_ENFORCEMENT",
                            "message": error_reason,
                            "partial_fill": False,
                            "filled_pct": 0.0,
                            "validation_details": validation_details
                        }
                    
                    logger.info(f"✅ EXECUTION LAYER HARDENING: Order validated")
                    logger.info(f"   Checks performed: {len(validation_details.get('checks_performed', []))}")
                    
                except Exception as hardening_error:
                    # If hardening check fails (e.g., module error), LOG but allow order
                    # This prevents hardening bugs from blocking legitimate trades
                    logger.error(f"⚠️ Hardening validation error (allowing order): {hardening_error}")
                    logger.error(f"   This is a bug - hardening should never crash")
                    logger.error(f"   Order will proceed but hardening may not be enforced")

            # ================================================================
            # 🛡️ EXCHANGE ORDER VALIDATOR — step-size + PERMANENT_DUST_UNSELLABLE
            # ================================================================
            # Runs for EVERY order (buy, sell, cleanup, forced exit) BEFORE the
            # API call.  Responsibilities:
            #   1. Reject permanently-unsellable symbols immediately (no retry).
            #   2. Normalise base-size SELL quantities to the exchange step size.
            #   3. Normalise quote-size BUY amounts to 2 decimal places.
            #   4. Mark symbols as PERMANENT_DUST_UNSELLABLE when adjusted value
            #      is still below the exchange floor after normalisation.
            #   5. Emit [ORDER NORMALIZED] log whenever quantity is adjusted.
            # ================================================================
            if EXCHANGE_ORDER_VALIDATOR_AVAILABLE:
                try:
                    _eov_factory = get_exchange_order_validator
                    if not callable(_eov_factory):
                        raise RuntimeError("Exchange order validator unavailable")
                    _eov = _eov_factory()

                    # Fast-path: block permanently flagged symbols immediately
                    if _eov.is_permanently_unsellable(symbol):
                        logger.warning(
                            "🚫 PERMANENT_DUST_UNSELLABLE: %s — order blocked, "
                            "excluded from all systems permanently",
                            symbol,
                        )
                        return {
                            "status": "unfilled",
                            "error": "PERMANENT_DUST_UNSELLABLE",
                            "message": (
                                f"{symbol} is permanently marked as unsellable "
                                "(below exchange minimum — will not retry)"
                            ),
                            "partial_fill": False,
                            "filled_pct": 0.0,
                        }

                    # Determine current price for notional checks on base-size orders
                    _eov_price = 0.0
                    if size_type == "base":
                        try:
                            _eov_price = float(self.get_current_price(symbol) or 0)
                        except Exception:
                            _eov_price = 0.0

                    # Full validation + normalisation
                    _norm = _eov.validate_and_normalize(
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        price=_eov_price,
                        size_type=size_type,
                        broker_ref=self,
                    )

                    if _norm.is_permanently_unsellable:
                        logger.warning(
                            "🚫 PERMANENT_DUST_UNSELLABLE: %s — $%.4f — order blocked permanently",
                            symbol, _norm.value_usd,
                        )
                        return {
                            "status": "unfilled",
                            "error": "PERMANENT_DUST_UNSELLABLE",
                            "message": (
                                f"{symbol} value ${_norm.value_usd:.4f} is permanently "
                                "below exchange minimum — will not retry"
                            ),
                            "partial_fill": False,
                            "filled_pct": 0.0,
                        }

                    if not _norm.is_valid:
                        logger.warning(
                            "⚠️ ORDER BLOCKED by exchange validator: %s — %s",
                            symbol, _norm.reason,
                        )
                        return {
                            "status": "unfilled",
                            "error": "ORDER_TOO_SMALL",
                            "message": _norm.reason,
                            "partial_fill": False,
                            "filled_pct": 0.0,
                        }

                    # Apply normalised quantity for the rest of this method
                    if _norm.adjusted_qty != quantity:
                        quantity = _norm.adjusted_qty

                except Exception as _eov_err:
                    # Validator must never block a legitimate order due to its own bug
                    logger.warning(
                        "⚠️ Exchange order validator error (allowing order): %s", _eov_err
                    )

            client_order_id = str(uuid.uuid4())

            if side.lower() == 'buy':
                # CRITICAL FIX: Round quote_size to 2 decimal places for Coinbase precision requirements
                # Floating point math can create values like 23.016000000000002
                # Coinbase rejects these with PREVIEW_INVALID_QUOTE_SIZE_PRECISION
                quote_size_rounded = round(quantity, 2)

                # Use positional client_order_id to avoid SDK signature mismatch
                logger.info(f"📤 Placing BUY order: {symbol}, quote_size=${quote_size_rounded:.2f}")
                if self.portfolio_uuid:
                    logger.info(f"   Routing to portfolio: {self.portfolio_uuid[:8]}...")
                else:
                    logger.info(f"   This API can ONLY trade from Advanced Trade portfolio, NOT Consumer wallets")

                # ── Fix 5: Maker-preferred orders (Coinbase) ──────────────────
                # When NIJA_PREFER_MAKER_ORDERS=true (default) attempt a
                # post-only limit order at the current ask price so we pay the
                # maker fee (0 % on Coinbase Advanced) instead of the taker fee
                # (0.60 %).  On rejection we fall back to market_order_buy.
                import os as _os
                _cb_prefer_maker = _os.environ.get("NIJA_PREFER_MAKER_ORDERS", "true").lower() not in ("0", "false", "no")
                order = None

                if _cb_prefer_maker:
                    try:
                        _cb_price = self.get_current_price(symbol)
                        if _cb_price and _cb_price > 0:
                            # base_size = quote / price, rounded to 8 dp
                            import math as _math
                            _cb_base = _math.floor((quote_size_rounded / _cb_price) * 1e8) / 1e8
                            logger.info(
                                f"📌 MAKER BUY [{symbol}]: {_cb_base:.8f} @ ${_cb_price:.8f} "
                                f"(post-only limit, Coinbase)"
                            )
                            order = self.client.create_order(
                                client_order_id=client_order_id,
                                product_id=symbol,
                                side="BUY",
                                order_configuration={
                                    'limit_limit_gtc': {
                                        'base_size':  str(_cb_base),
                                        'limit_price': str(round(_cb_price, 8)),
                                        'post_only':  True,
                                    }
                                },
                                **({'portfolio_id': self.portfolio_uuid} if getattr(self, 'portfolio_uuid', None) else {})
                            )
                        else:
                            _cb_prefer_maker = False
                    except Exception as _cb_maker_err:
                        logger.warning(f"⚠️  Coinbase maker BUY failed ({_cb_maker_err}) — retrying as market")
                        order = None
                        _cb_prefer_maker = False

                if not _cb_prefer_maker or order is None:
                    # Market fallback (original path)
                    logger.info(f"   Using Coinbase market_order_buy (taker)")
                    order = self.client.market_order_buy(
                        client_order_id,
                        product_id=symbol,
                        quote_size=str(quote_size_rounded)
                    )
            else:
                # SELL order - use base_size (crypto amount) or quote_size (USD value)
                def _with_backoff(fn, *args, **kwargs):
                    import time
                    delays = [1, 2, 4]
                    for i, d in enumerate(delays):
                        try:
                            return fn(*args, **kwargs)
                        except Exception as err:
                            msg = str(err)
                            if 'Too Many Requests' in msg or '429' in msg:
                                logger.warning(f"⚠️ Rate limited, retrying in {d}s (attempt {i+1}/{len(delays)})")
                                time.sleep(d)
                                continue
                            raise
                    return fn(*args, **kwargs)

                available_base = 0.0
                base_increment = 0.0
                precision = 0
                base_size_rounded = 0.0
                if size_type == 'base':
                    base_currency = symbol.split('-')[0].upper()

                    precision_map = {
                        'XRP': 2,
                        'DOGE': 2,
                        'ADA': 2,
                        'SHIB': 0,
                        'BTC': 8,
                        'ETH': 6,
                        'SOL': 4,
                        'ATOM': 4,
                        'LTC': 8,
                        'BCH': 8,
                        'LINK': 4,
                        'IMX': 4,
                        'XLM': 4,
                        'CRV': 4,
                        'APT': 4,
                        'ICP': 5,
                        'NEAR': 5,
                        'AAVE': 4,
                    }

                    # CRITICAL FIX: Use ACTUAL Coinbase increment values
                    # Many coins only accept WHOLE numbers (increment=1) despite supporting decimal balances
                    fallback_increment_map = {
                        'BTC': 0.00000001,  # 8 decimals
                        'ETH': 0.000001,    # 6 decimals
                        'ADA': 1,           # WHOLE NUMBERS ONLY
                        'SOL': 0.001,       # 3 decimals
                        'XRP': 1,           # WHOLE NUMBERS ONLY
                        'DOGE': 1,          # WHOLE NUMBERS ONLY
                        'AVAX': 0.001,      # 3 decimals
                        'DOT': 0.1,         # 1 decimal
                        'LINK': 0.01,       # 2 decimals
                        'LTC': 0.00000001,  # 8 decimals
                        'UNI': 0.01,        # 2 decimals
                        'XLM': 1,           # WHOLE NUMBERS ONLY
                        'HBAR': 1,          # WHOLE NUMBERS ONLY
                        'APT': 0.01,        # 2 decimals
                        'ICP': 0.01,        # 2 decimals
                        'RENDER': 0.1,      # 1 decimal
                        'ZRX': 1,           # WHOLE NUMBERS ONLY
                        'CRV': 1,           # WHOLE NUMBERS ONLY
                        'FET': 1,           # WHOLE NUMBERS ONLY
                        'AAVE': 0.001,      # 3 decimals
                        'VET': 1,           # WHOLE NUMBERS ONLY
                        'SHIB': 1,          # WHOLE NUMBERS ONLY
                        'BCH': 0.00000001,  # 8 decimals
                        'ATOM': 0.0001,     # 4 decimals
                        'IMX': 0.0001,      # 4 decimals
                        'NEAR': 0.00001,    # 5 decimals
                    }

                    precision = max(0, min(precision_map.get(base_currency, 2), 8))
                    base_increment = None

                    # Emergency mode: skip preflight balance calls to reduce API 429s
                    emergency_file = os.path.join(os.path.dirname(__file__), '..', 'LIQUIDATE_ALL_NOW.conf')
                    skip_preflight = side.lower() == 'sell' and os.path.exists(emergency_file)

                    if not skip_preflight:
                        try:
                            balance_snapshot = self._get_account_balance_detailed()
                            holdings = (balance_snapshot or {}).get('crypto', {}) or {}
                            available_base = float(holdings.get(base_currency, 0.0))

                            # NOTE: available_base now includes BOTH available AND held crypto
                            # (fixed in _get_account_balance_detailed to prevent INSUFFICIENT_FUND errors)
                            # No need to adjust for holds separately - they're already included

                            logger.info(f"   Real-time balance check: {available_base:.8f} {base_currency} total (available+held)")
                            logger.info(f"   Tracked position size: {quantity:.8f} {base_currency}")

                            # FIX 2: SELL MUST IGNORE CASH BALANCE
                            # CRITICAL: We're selling CRYPTO, not buying with USD
                            # The check should be: "Do we have the crypto?" NOT "Do we have USD?"
                            # Old (WRONG): if available_base <= epsilon: block_sell()
                            # New (CORRECT): if position.quantity > 0: execute_sell()
                            #
                            # This single change stops the bleeding:
                            # - We can now exit losing positions even with $0 USD balance
                            # - Sells are NOT blocked by insufficient USD (which makes no sense!)
                            # - Position management works correctly

                            epsilon = 1e-8

                            # Validate quantity is positive before proceeding
                            if quantity <= epsilon:
                                logger.error(
                                    f"❌ INVALID SELL: Zero or negative quantity "
                                    f"(quantity: {quantity:.8f})"
                                )
                                return {
                                    "status": "unfilled",
                                    "error": "INVALID_QUANTITY",
                                    "message": f"Cannot sell zero or negative quantity: {quantity}",
                                    "partial_fill": False,
                                    "filled_pct": 0.0
                                }

                            if available_base <= epsilon:
                                # FIX 2: Changed from ERROR to WARNING
                                # We should still TRY to sell even if balance shows zero
                                # (position might exist on exchange but not in our cache)
                                logger.warning(
                                    f"⚠️ PRE-FLIGHT WARNING: Zero {base_currency} balance shown "
                                    f"(available: {available_base:.8f})"
                                )
                                logger.warning(
                                    f"   Attempting sell anyway - position may exist on exchange"
                                )
                                # DON'T RETURN - continue with sell attempt
                                # The exchange will reject if there's truly no balance

                                # CRITICAL FIX (Jan 24, 2026): Preemptively clear likely phantom positions
                                # When balance is zero and we're being asked to sell, this is likely
                                # a phantom position (already sold/transferred but still tracked)
                                # We'll continue with the sell attempt (in case position exists on exchange)
                                # but if it fails later, the position will already be marked for cleanup
                                if quantity > epsilon and self.position_tracker:
                                    logger.warning(
                                        f"   ⚠️ LIKELY PHANTOM: Tracked {quantity:.8f} {base_currency} but balance is zero"
                                    )
                                    logger.warning(
                                        f"   If sell fails, position will be auto-cleared from tracker"
                                    )

                            if available_base < quantity:
                                diff = quantity - available_base
                                logger.warning(
                                    f"⚠️ Balance mismatch: tracked {quantity:.8f} but only {available_base:.8f} total (available+held)"
                                )
                                logger.warning(f"   Difference: {diff:.8f} {base_currency} (likely from partial fills or fees)")
                                logger.warning(f"   SOLUTION: Adjusting sell size to actual total balance")
                                quantity = available_base
                        except Exception as bal_err:
                            logger.warning(f"⚠️ Could not pre-check balance for {base_currency}: {bal_err}")
                    else:
                        logger.info("   EMERGENCY MODE: Skipping pre-flight balance checks")

                    meta = self._get_product_metadata(symbol)
                    inc_candidates = []
                    if isinstance(meta, dict):
                        inc_candidates = [
                            meta.get('base_increment'),
                            meta.get('base_increment_decimal'),
                            meta.get('base_increment_value'),
                            # base_min_size is a minimum size, not an increment; exclude from precision detection
                        ]
                        if meta.get('base_increment_exponent') is not None:
                            try:
                                exp_raw = meta.get('base_increment_exponent')
                                exp_val = float(exp_raw)  # type: ignore[arg-type]
                                inc_candidates.append(10 ** exp_val)
                            except Exception as exp_err:
                                logger.warning(f"⚠️ Could not parse base_increment_exponent for {symbol}: {exp_err}")
                    for inc in inc_candidates:
                        if not inc:
                            continue
                        try:
                            base_increment = float(inc)
                            if base_increment > 0:
                                break
                        except Exception as inc_err:
                            logger.warning(f"⚠️ Could not parse base_increment for {symbol}: {inc_err}")

                    # If API metadata did not provide an increment, use a conservative fallback per asset
                    if base_increment <= 0 and base_currency in fallback_increment_map:
                        base_increment = fallback_increment_map[base_currency]

                    # Final safety: ensure we have an increment
                    if base_increment <= 0:
                        base_increment = 0.01  # Default to 2 decimal places

                    # Calculate precision from increment CORRECTLY
                    import math
                    if base_increment >= 1:
                        precision = 0  # Whole numbers only
                    else:
                        # Count decimal places: 0.001 → 3, 0.0001 → 4, etc.
                        precision = int(abs(math.floor(math.log10(base_increment))))

                    # Adjust requested quantity against available balance with a safety margin
                    # FIX #3: Use a larger safety margin to account for fees and rounding
                    # Coinbase typically charges 0.5-1% in trading fees, plus potential precision rounding
                    requested_qty = float(quantity)  # Already adjusted to available if needed

                    # CRITICAL FIX: For small positions (< $10 value), use minimal safety margin
                    # The 0.5% margin was causing tiny positions to round to 0 after subtraction
                    try:
                        current_price = self.get_current_price(symbol)
                        position_usd_value = requested_qty * current_price
                    except Exception as price_err:
                        # If we can't get price, assume it's a larger position (safer - uses percentage margin)
                        logger.warning(f"⚠️ Could not get price for {symbol}: {price_err}")
                        position_usd_value = 100  # Default to large position logic

                    if position_usd_value < 10.0:
                        # For small positions, use tiny epsilon only (not percentage)
                        # These positions are too small for fees to matter much
                        safety_margin = 1e-8  # Minimal epsilon
                        logger.info(f"   Small position (${position_usd_value:.2f}) - using minimal safety margin")
                    else:
                        # For larger positions, use 0.5% margin
                        safety_margin = max(requested_qty * 0.005, 1e-8)

                    # Subtract safety margin to leave room for fees and rounding
                    trade_qty = max(0.0, requested_qty - safety_margin)

                    logger.info(f"   Safety margin: {safety_margin:.8f} {base_currency}")
                    logger.info(f"   Final trade qty: {trade_qty:.8f} {base_currency}")

                    # Quantize size DOWN to allowed increment using floor division
                    # This is more reliable than Decimal arithmetic
                    import math

                    # Calculate how many increments fit into trade_qty (floor division)
                    num_increments = math.floor(trade_qty / base_increment)
                    base_size_rounded = num_increments * base_increment

                    # Round to the correct decimal places to avoid floating point artifacts
                    base_size_rounded = round(base_size_rounded, precision)

                    # CRITICAL FIX: If rounding resulted in 0 or too small, try selling FULL available balance
                    # This happens with very small positions where safety margin + rounding = 0
                    if base_size_rounded <= 0 or base_size_rounded < base_increment:
                        logger.warning(f"   ⚠️ Rounded size too small ({base_size_rounded}), attempting to sell FULL balance")
                        # Try using the full requested quantity without safety margin
                        num_increments = math.floor(requested_qty / base_increment)
                        base_size_rounded = num_increments * base_increment
                        base_size_rounded = round(base_size_rounded, precision)
                        logger.info(f"   Retry with full balance: {base_size_rounded} {base_currency}")

                    logger.info(f"   Derived base_increment={base_increment} precision={precision} → rounded={base_size_rounded}")

                    # FINAL CHECK: If still too small, mark as dust and skip
                    # This is expected behavior for very small positions, not an error
                    if base_size_rounded <= 0 or base_size_rounded < base_increment:
                        logger.warning(f"   💡 Position too small to sell - marking as dust")
                        logger.info(f"   Symbol: {symbol}, Base: {base_currency}")
                        logger.info(f"   Available: {available_base:.8f}" if not skip_preflight else f"   Available: (preflight skipped)")
                        logger.info(f"   Requested: {requested_qty}")
                        logger.info(f"   Increment: {base_increment}, Precision: {precision}")
                        logger.info(f"   Rounded: {base_size_rounded}")
                        logger.info(f"   💡 This dust position will be retried in 24h in case it grows")

                        # CRITICAL FIX (Jan 24, 2026): Clear phantom positions from tracker
                        # If available balance is essentially zero (< 1e-8) but position is tracked,
                        # this is a phantom position that needs to be cleared from tracker
                        if not skip_preflight and available_base <= 1e-8 and self.position_tracker and self.position_tracker.get_position(symbol):
                            logger.warning(f"   🧹 PHANTOM POSITION DETECTED: Zero balance but position tracked")
                            logger.warning(f"   Clearing {symbol} from position tracker (likely already sold/transferred)")
                            try:
                                self.position_tracker.track_exit(symbol, exit_quantity=0.0)
                                logger.info(f"   ✅ Phantom position cleared from tracker")
                            except Exception as clear_err:
                                logger.error(f"   ❌ Failed to clear phantom position: {clear_err}")

                        return {
                            "status": "skipped_dust",
                            "error": "INVALID_SIZE",
                            "message": f"Position too small (dust): {symbol} rounded to {base_size_rounded} (min: {base_increment}). Will retry later.",
                            "partial_fill": False,
                            "filled_pct": 0.0
                        }

                    logger.info(f"📤 Placing SELL order: {symbol}, base_size={base_size_rounded} ({precision} decimals)")
                    if self.portfolio_uuid:
                        logger.info(f"   Routing to portfolio: {self.portfolio_uuid[:8]}...")

                    # Prefer create_order; fallback to market_order_sell, with 429 backoff
                    def _with_backoff(fn, *args, **kwargs):
                        import time
                        delays = [1, 2, 4]
                        for i, d in enumerate(delays):
                            try:
                                return fn(*args, **kwargs)
                            except Exception as err:
                                msg = str(err)
                                if 'Too Many Requests' in msg or '429' in msg:
                                    logger.warning(f"⚠️ Rate limited, retrying in {d}s (attempt {i+1}/{len(delays)})")
                                    time.sleep(d)
                                    continue
                                raise
                        return fn(*args, **kwargs)

                    try:
                        order = _with_backoff(
                            self.client.create_order,
                            client_order_id=client_order_id,
                            product_id=symbol,
                            order_configuration={
                                'market_market_ioc': {
                                    'base_size': str(base_size_rounded),
                                    'reduce_only': True
                                }
                            },
                            **({'portfolio_id': self.portfolio_uuid} if getattr(self, 'portfolio_uuid', None) else {})
                        )
                    except Exception as co_err:
                        logger.warning(f"⚠️ create_order failed, falling back to market_order_sell: {co_err}")
                        order = _with_backoff(
                            self.client.market_order_sell,
                            client_order_id,
                            product_id=symbol,
                            base_size=str(base_size_rounded)
                        )
                else:
                    # CANONICAL SELL CONTRACT: Coinbase ``market_order_sell`` requires an
                    # explicit ``base_size`` (base-asset quantity).  A USD notional must
                    # NEVER be forwarded here — doing so previously raised
                    # ``TypeError: market_order_sell() missing 1 required positional
                    # argument: 'base_size'`` inside the execution pipeline, which was
                    # then misreported as an exchange rejection.
                    #
                    # Convert the requested quote notional into a validated base-asset
                    # quantity (capped by the owned balance) before submitting.
                    quote_notional = round(float(quantity), 2)
                    logger.info(
                        f"📤 SELL requested with quote notional ${quote_notional:.2f} for {symbol} — "
                        f"converting to explicit base_size (Coinbase requires base_size for sells)"
                    )
                    try:
                        reference_price = float(self.get_current_price(symbol) or 0.0)
                    except Exception as price_err:
                        logger.error(f"❌ Cannot resolve reference price for {symbol}: {price_err}")
                        reference_price = 0.0

                    if reference_price <= 0:
                        return {
                            "status": "error",
                            "error": "INTERNAL_DISPATCH_FAILURE",
                            "failure_stage": "pre_broker_submission",
                            "exchange_contacted": False,
                            "message": (
                                f"SELL {symbol} received a USD notional but no reference price is "
                                f"available to derive base_size; order was not submitted."
                            ),
                            "partial_fill": False,
                            "filled_pct": 0.0,
                        }

                    derived_base = quote_notional / reference_price
                    owned_base = 0.0
                    try:
                        balance_snapshot = self._get_account_balance_detailed()
                        owned_base = float(
                            ((balance_snapshot or {}).get('crypto', {}) or {}).get(
                                symbol.split('-')[0].upper(), 0.0
                            )
                        )
                    except Exception as bal_err:
                        logger.warning(f"⚠️ Could not resolve owned balance for {symbol}: {bal_err}")

                    # A SELL can never exceed the authoritative owned quantity.
                    if owned_base > 0:
                        derived_base = min(derived_base, owned_base)

                    if derived_base <= 0:
                        return {
                            "status": "error",
                            "error": "INTERNAL_DISPATCH_FAILURE",
                            "failure_stage": "pre_broker_submission",
                            "exchange_contacted": False,
                            "message": (
                                f"SELL {symbol} derived a non-positive base_size "
                                f"(notional=${quote_notional:.2f} price={reference_price} "
                                f"owned={owned_base}); order was not submitted."
                            ),
                            "partial_fill": False,
                            "filled_pct": 0.0,
                        }

                    derived_base = float(f"{derived_base:.8f}")
                    logger.info(
                        f"📤 Placing SELL order: {symbol}, base_size={derived_base} "
                        f"(derived from ${quote_notional:.2f} @ {reference_price}, owned={owned_base})"
                    )
                    if self.portfolio_uuid:
                        logger.info(f"   Routing to portfolio: {self.portfolio_uuid[:8]}...")

                    order = _with_backoff(
                        self.client.market_order_sell,
                        client_order_id,
                        product_id=symbol,
                        base_size=str(derived_base)
                    )

            # CRITICAL: Parse order response to check for success/failure
            # Coinbase returns an object with 'success' field and 'error_response'
            # Use helper to safely serialize the response
            order_dict = _serialize_object_to_dict(order)

            # If SDK returns a stringified dict, coerce it to a dict to avoid false positives
            if isinstance(order_dict, str):
                try:
                    order_dict = json.loads(order_dict)
                except Exception:
                    try:
                        import ast
                        order_dict = ast.literal_eval(order_dict)
                    except Exception:
                        pass

            # Guard against SDK returning plain strings or unexpected types
            if not isinstance(order_dict, dict):
                logger.error("Received non-dict order response from Coinbase SDK")
                logger.error(f"   Raw response: {order_dict}")
                logger.error(f"   Response type: {type(order_dict)}")
                return {
                    "status": "error",
                    "error": "INVALID_ORDER_RESPONSE",
                    "message": "Coinbase SDK returned non-dict response",
                    "raw_response": str(order_dict)
                }

            # Check for Coinbase error response
            success = order_dict.get('success', True)
            error_response = order_dict.get('error_response', {})

            if not success or error_response:
                error_code = error_response.get('error', 'UNKNOWN_ERROR')
                error_message = error_response.get('message', 'Unknown error from broker')

                logger.error(f"❌ Trade failed for {symbol}:")
                logger.error(f"   Status: unfilled")
                logger.error(f"   Error: {error_message}")
                logger.error(f"   Full order response: {order_dict}")

                if error_code == 'INSUFFICIENT_FUND':
                    self._log_insufficient_fund_context(base_currency, quote_currency)
                elif error_code == 'INVALID_SIZE_PRECISION' and size_type == 'base':
                    # One-shot degradation retry: use stricter per-asset increment if available
                    logger.error(
                        f"   Hint: base_increment={base_increment} precision={precision} quantity={quantity} rounded={base_size_rounded}"
                    )
                    stricter_map = {
                        'APT': 0.001,
                        'NEAR': 0.0001,
                        'ICP': 0.0001,
                        'AAVE': 0.01,
                    }
                    base_currency = symbol.split('-')[0].upper()
                    alt_inc = stricter_map.get(base_currency)
                    if alt_inc and (base_increment is None or alt_inc != base_increment):
                        try:
                            from decimal import Decimal, ROUND_DOWN, getcontext
                            getcontext().prec = 18
                            step2 = Decimal(str(alt_inc))

                            # Recompute safe trade qty based on same available snapshot
                            safety_epsilon2 = max(alt_inc, 1e-6)
                            safe_available2 = max(0.0, available_base - safety_epsilon2)
                            trade_qty2 = min(float(quantity), safe_available2)

                            qty2 = (Decimal(str(trade_qty2)) / step2).to_integral_value(rounding=ROUND_DOWN) * step2
                            base_size_rounded2 = float(qty2)
                            inc_str2 = f"{alt_inc:.16f}".rstrip('0').rstrip('.')
                            precision2 = len(inc_str2.split('.')[1]) if '.' in inc_str2 else 0
                            logger.info(f"   Retry with alt increment {alt_inc} (precision {precision2}) → {base_size_rounded2}")

                            order2 = self.client.market_order_sell(
                                client_order_id,
                                product_id=symbol,
                                base_size=str(base_size_rounded2)
                            )
                            order_dict2 = _serialize_object_to_dict(order2)
                            if isinstance(order_dict2, str):
                                try:
                                    order_dict2 = json.loads(order_dict2)
                                except Exception:
                                    try:
                                        import ast
                                        order_dict2 = ast.literal_eval(order_dict2)
                                    except Exception:
                                        pass

                            success2 = isinstance(order_dict2, dict) and order_dict2.get('success', True) and not order_dict2.get('error_response')
                            if success2:
                                logger.info(f"✅ Order filled successfully (retry): {symbol}")
                                return {
                                    "status": "filled",
                                    "order": order_dict2,
                                    "filled_size": base_size_rounded2
                                }
                            else:
                                logger.error(f"   Retry failed: {order_dict2}")
                        except Exception as retry_err:
                            logger.error(f"   Retry with stricter increment failed: {retry_err}")

                # Generic fallback: decrement by one increment and retry a few times
                if size_type == 'base' and base_increment > 0 and error_code in ('INVALID_SIZE_PRECISION', 'INSUFFICIENT_FUND', 'PREVIEW_INVALID_SIZE_PRECISION', 'PREVIEW_INSUFFICIENT_FUND'):
                    try:
                        from decimal import Decimal, ROUND_DOWN, getcontext
                        getcontext().prec = 18
                        step = Decimal(str(base_increment))

                        max_attempts = 5
                        current_qty = Decimal(str(base_size_rounded if base_size_rounded else quantity))
                        for attempt in range(1, max_attempts + 1):
                            # Reduce by one increment per attempt and quantize down
                            reduced = current_qty - step * attempt
                            if reduced <= Decimal('0'):
                                break
                            qtry = (reduced / step).to_integral_value(rounding=ROUND_DOWN) * step
                            new_size = float(qtry)
                            logger.info(f"   Fallback attempt {attempt}/{max_attempts}: base_size → {new_size} (decrement by {attempt}×{base_increment})")

                            order_try = self.client.market_order_sell(
                                client_order_id,
                                product_id=symbol,
                                base_size=str(new_size)
                            )
                            od_try = _serialize_object_to_dict(order_try)
                            if isinstance(od_try, str):
                                try:
                                    od_try = json.loads(od_try)
                                except Exception:
                                    try:
                                        import ast
                                        od_try = ast.literal_eval(od_try)
                                    except Exception:
                                        pass

                            if isinstance(od_try, dict) and od_try.get('success', True) and not od_try.get('error_response'):
                                logger.info(f"✅ Order filled successfully (fallback attempt {attempt}): {symbol}")
                                return {
                                    "status": "filled",
                                    "order": od_try,
                                    "filled_size": new_size
                                }
                            else:
                                emsg = od_try.get('error_response', {}).get('message') if isinstance(od_try, dict) else str(od_try)
                                logger.error(f"   Fallback attempt {attempt} failed: {emsg}")
                    except Exception as fb_err:
                        logger.error(f"   Fallback decrement retry failed: {fb_err}")

                return {
                    "status": "unfilled",
                    "error": error_code,
                    "message": error_message,
                    "order": order_dict,
                    "partial_fill": order_dict.get('partial_fill', False),
                    "filled_pct": order_dict.get('filled_pct', 0.0)
                }

            logger.info(f"✅ Order filled successfully: {symbol}")

            # P0 GUARD: Execution broker decides reality - verify order success before ANY position creation
            # This is the CRITICAL guard that prevents "fake positions" when broker orders actually fail
            if not success:
                logger.error("=" * 70)
                logger.error("🔴 P0 GUARD: Order failed — aborting position creation")
                logger.error("=" * 70)
                logger.error(f"   Symbol: {symbol}")
                logger.error(f"   Side: {side.upper()}")
                logger.error(f"   Reason: Execution broker reported order failure")
                logger.error(f"   Enforcement: No ledger write. No position. No copy trading.")
                logger.error("=" * 70)
                return {
                    "status": "unfilled",
                    "error": "ORDER_FAILED",
                    "message": "Broker reported order failure",
                    "order": order_dict
                }

            # Account label used in confirmation logs
            account_label = getattr(self, 'account_identifier', None) or "PLATFORM"

            # FIRST LIVE TRADE BANNER (for legal/operational protection)
            global _FIRST_TRADE_EXECUTED
            with _FIRST_TRADE_LOCK:
                if not _FIRST_TRADE_EXECUTED:
                    _FIRST_TRADE_EXECUTED = True
                    logger.info(LOG_SEPARATOR)
                    logger.info("🚨 FIRST LIVE TRADE EXECUTED 🚨")
                    logger.info(LOG_SEPARATOR)
                    logger.info(f"   {side.upper()} {symbol}  account={account_label}  exchange=Coinbase  "
                                f"ts={time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
                    logger.info(LOG_SEPARATOR)

            # Extract or estimate filled size
            # Coinbase API v3 doesn't return filled_size in the response,
            # so we estimate based on what we sent
            filled_size = None

            # Try to extract from success_response
            success_response = order_dict.get('success_response', {})
            if success_response:
                filled_size = success_response.get('filled_size')

            # If not available, estimate based on order configuration
            if not filled_size:
                order_config = order_dict.get('order_configuration', {})
                market_config = order_config.get('market_market_ioc', {})

                if side.upper() == 'BUY' and 'quote_size' in market_config:
                    # For buy orders, estimate crypto received = quote_size / price
                    try:
                        quote_size = float(market_config['quote_size'])
                        # RATE LIMIT FIX: Wrap get_product with rate limiter to prevent 429 errors
                        def _fetch_price_data():
                            return self.client.get_product(symbol)

                        if self._rate_limiter:
                            price_data = self._rate_limiter.call('get_product', _fetch_price_data)
                        else:
                            price_data = _fetch_price_data()

                        if price_data and 'price' in price_data:
                            current_price = float(price_data['price'])
                            filled_size = quote_size / current_price
                    except Exception:
                        # Fallback: use quantity as estimate
                        filled_size = quantity
                else:
                    # For sell orders or unknown, use quantity as estimate
                    filled_size = quantity

            logger.debug(f"   Filled crypto amount: {filled_size:.6f}" if filled_size else "   Filled amount: unknown")

            # Resolve actual fill price: immediate response → get_order() → current price
            fill_price = self._fetch_actual_fill_price(order_dict, symbol)

            # ── ENTRY CONFIRMED (BUY only — single-line end-to-end verification) ────
            if side.lower() == 'buy':
                size_usd = quantity if size_type == 'quote' else (
                    (filled_size * fill_price) if (filled_size and fill_price) else 0)
                logger.info(
                    f"▶ ENTRY CONFIRMED [{symbol}]: "
                    f"filled @ ${fill_price:.4g} | "
                    f"qty: {filled_size:.6g} | "
                    f"size: ${size_usd:.2f} | "
                    f"acct: {account_label}"
                )

            # Flush logs immediately to ensure confirmation is visible
            if _root_logger.handlers:
                for handler in _root_logger.handlers:
                    handler.flush()

            # CRITICAL: Track position for profit-based exits (ONLY after P0 guard passes)
            if self.position_tracker:
                try:
                    if side.lower() == 'buy':
                        # Track entry for profit calculation
                        if fill_price and fill_price > 0:
                            size_usd = quantity if size_type == 'quote' else (filled_size * fill_price if filled_size else 0)
                            self.position_tracker.track_entry(
                                symbol=symbol,
                                entry_price=fill_price,
                                quantity=filled_size if filled_size else 0,
                                size_usd=size_usd,
                                strategy="APEX_v7.1"
                            )
                            logger.debug(f"   Position tracked: entry=${fill_price:.4g}, size=${size_usd:.2f}")

                            # Log BUY trade to journal
                            self._log_trade_to_journal(
                                symbol=symbol,
                                side='BUY',
                                price=fill_price,
                                size_usd=size_usd,
                                quantity=filled_size if filled_size else 0
                            )
                    else:
                        # Calculate P&L for this exit
                        pnl_data = None
                        if fill_price and fill_price > 0:
                            pnl_data = self.position_tracker.calculate_pnl(symbol, fill_price)

                        # ── EXIT CONFIRMED (single-line, includes P&L when available) ──
                        if pnl_data:
                            logger.info(
                                f"◀ EXIT CONFIRMED [{symbol}]: "
                                f"fill @ ${fill_price:.4g} | "
                                f"qty: {filled_size:.6g} | "
                                f"P&L: ${pnl_data['pnl_dollars']:+.2f} "
                                f"({pnl_data['pnl_percent']:+.2f}%)"
                            )
                        else:
                            logger.info(
                                f"◀ EXIT CONFIRMED [{symbol}]: "
                                f"fill @ ${fill_price:.4g} | "
                                f"qty: {filled_size:.6g} | "
                                f"acct: {account_label}"
                            )

                        # Track exit (partial or full sell)
                        self.position_tracker.track_exit(
                            symbol=symbol,
                            exit_quantity=float(filled_size or 0.0)
                        )
                        logger.debug(f"   Position exit recorded")

                        # Log SELL trade to journal with P&L
                        self._log_trade_to_journal(
                            symbol=symbol,
                            side='SELL',
                            price=fill_price if fill_price else 0,
                            size_usd=quantity if size_type == 'quote' else (filled_size * fill_price if filled_size and fill_price else 0),
                            quantity=filled_size if filled_size else 0,
                            pnl_data=pnl_data
                        )
                except Exception as track_err:
                    logger.warning(f"   ⚠️ Position tracking failed: {track_err}")

            # COPY TRADING: Emit trade signal for platform account trades
            # This allows user accounts to replicate platform trades automatically
            try:
                # Only emit signals for PLATFORM accounts (not USER accounts)
                if self.account_type == AccountType.PLATFORM:
                    from trade_signal_emitter import emit_trade_signal

                    # Get current balance for position sizing
                    balance_data = self._get_account_balance_detailed()
                    platform_balance = balance_data.get('trading_balance', 0.0) if balance_data else 0.0

                    # CRITICAL: Log if platform balance fetch failed
                    if not balance_data or platform_balance <= 0:
                        logger.warning("⚠️  Platform balance could not be retrieved for copy trading")
                        logger.warning(f"   Balance data: {balance_data}")
                        logger.warning("   Position sizing for users may fail without valid platform balance")

                    # Get execution price
                    exec_price = fill_price if (fill_price and fill_price > 0) else self.get_current_price(symbol)

                    # Determine broker name
                    broker_name = self.broker_type.value.lower() if hasattr(self, 'broker_type') else 'coinbase'

                    logger.debug(
                        f"📡 Emitting copy signal: {side.upper()} {symbol} @ "
                        f"${exec_price:.4g} size={quantity} ({size_type})"
                    )

                    # Emit signal
                    # CRITICAL FIX (Jan 23, 2026): Add order_status parameter
                    # Use actual order status from order_dict if available, otherwise assume FILLED
                    # This is accurate because this code runs after fill confirmation
                    actual_status = order_dict.get('status', 'FILLED').upper() if order_dict else 'FILLED'
                    # Map partial fills to PARTIALLY_FILLED for consistency
                    if actual_status in ['PARTIAL_FILL', 'PARTIAL', 'PARTIALLY_FILLED']:
                        signal_status = 'PARTIALLY_FILLED'
                    else:
                        signal_status = actual_status

                    signal_emitted = emit_trade_signal(
                        broker=broker_name,
                        symbol=symbol,
                        side=side,
                        price=exec_price if exec_price else 0.0,
                        size=quantity,
                        size_type=size_type,
                        order_id=order_dict.get('order_id', client_order_id),
                        platform_balance=platform_balance,
                        order_status=signal_status  # Use actual order status
                    )

                    if signal_emitted:
                        logger.info(f"✅ Copy signal emitted: {side.upper()} {symbol}")
                    else:
                        logger.error("❌ CRITICAL: TRADE SIGNAL EMISSION FAILED")
                        logger.error(f"   Symbol: {symbol}, Side: {side} — user accounts will NOT copy this trade!")
                        logger.error("   🔧 Check trade_signal_emitter.py logs for error details")
            except Exception as signal_err:
                # Don't fail the trade if signal emission fails
                logger.warning(f"   ⚠️ Trade signal emission failed: {signal_err}")
                logger.warning(f"   ⚠️ User accounts will NOT copy this trade!")
                logger.warning(f"   Traceback: {traceback.format_exc()}")

            return {
                "status": "filled",
                "order": order_dict,
                "filled_size": float(filled_size) if filled_size else 0.0
            }

        except Exception as e:
            # Enhanced error logging with full details
            error_msg = str(e)
            error_type = type(e).__name__
            logger.error(f"🚨 Coinbase order error for {symbol}:")
            logger.error(f"   Type: {error_type}")
            logger.error(f"   Message: {error_msg}")
            logger.error(f"   Side: {side}, Quantity: {quantity}")

            # Log additional context if available
            if hasattr(e, 'response'):
                logger.error(f"   Response: {getattr(cast(Any, e), 'response', None)}")
            if hasattr(e, 'status_code'):
                logger.error(f"   Status code: {getattr(cast(Any, e), 'status_code', None)}")

            return {"status": "error", "error": f"{error_type}: {error_msg}"}

    def force_liquidate(
        self,
        symbol: str,
        quantity: float,
        reason: str = "Emergency liquidation"
    ) -> Dict:
        """
        🚑 EMERGENCY SELL OVERRIDE - Force liquidate position bypassing ALL checks.

        This is the FIX 1 implementation that allows NIJA to exit losing positions
        immediately without being blocked by balance validation or minimum trade limits.

        CRITICAL: This method MUST be used for emergency exits and losing trades.
        It bypasses:
        - Balance checks (ignore_balance=True)
        - Minimum trade size validation (ignore_min_trade=True)
        - All other validation that could prevent exit

        Args:
            symbol: Trading symbol (e.g., 'BTC-USD')
            quantity: Quantity to sell (in base currency)
            reason: Reason for forced liquidation (for logging)

        Returns:
            Order result dict with status
        """
        logger.warning("=" * 70)
        logger.warning(f"🛡️ PROTECTIVE LIQUIDATION: {symbol}")
        logger.warning(f"   Reason: {reason}")
        logger.warning(f"   Quantity: {quantity}")
        logger.warning(f"   Mode: EMERGENCY EXIT MODE — SELL ONLY")
        logger.warning("=" * 70)

        try:
            # Force market sell with ALL checks bypassed
            # This uses place_market_order but with special flags
            result = self.place_market_order(
                symbol=symbol,
                side='sell',
                quantity=quantity,
                size_type='base',
                ignore_balance=True,      # ← REQUIRED: Bypass balance validation
                ignore_min_trade=True,    # ← REQUIRED: Bypass minimum trade size
                force_liquidate=True      # ← REQUIRED: Bypass all other checks
            )

            if result.get('status') == 'filled':
                logger.warning(f"✅ FORCE LIQUIDATE SUCCESSFUL: {symbol}")
            else:
                logger.error(f"❌ FORCE LIQUIDATE FAILED: {symbol} - {result.get('error', 'Unknown error')}")

            return result

        except Exception as e:
            logger.error(f"❌ FORCE LIQUIDATE EXCEPTION: {symbol} - {e}")
            logger.error(traceback.format_exc())
            return {
                "status": "error",
                "error": str(e),
                "symbol": symbol
            }

    def close_position(
        self,
        symbol: str,
        base_size: Optional[float] = None,
        *,
        side: str = 'sell',
        quantity: Optional[float] = None,
        size_type: str = 'base',
        **_: Dict
    ) -> Dict:
        """Close a position by submitting a market order.

        Accepts both legacy (symbol, base_size) calls and newer keyword-based
        calls that provide ``side``/``quantity``/``size_type``. Defaults to
        selling a base-size amount when only ``base_size`` is provided.
        """
        # Prefer explicitly provided quantity; fall back to legacy base_size
        size = quantity if quantity is not None else base_size
        if size is None:
            raise ValueError("close_position requires a quantity or base_size")

        try:
            return self.place_market_order(
                symbol,
                side.lower() if side else 'sell',
                size,
                size_type=size_type or 'base'
            )
        except TypeError:
            # Graceful fallback if upstream signatures drift
            return self.place_market_order(symbol, 'sell', size, size_type='base')

    def get_positions(self) -> List[Dict]:
        """Return tradable crypto positions with base quantities.

        Prefers portfolio breakdown (Advanced Trade) for accurate, tradable amounts.
        Falls back to get_accounts() if breakdown is unavailable.
        """
        positions: List[Dict] = []

        # Preferred: Use portfolio breakdown to derive base quantities
        try:
            # RATE LIMIT FIX: Wrap get_portfolios with rate limiter to prevent 429 errors
            portfolios_resp = None
            if hasattr(self.client, 'get_portfolios'):
                portfolios_resp = self._api_call_with_retry(self.client.get_portfolios)

            portfolios = getattr(portfolios_resp, 'portfolios', [])
            if isinstance(portfolios_resp, dict):
                portfolios = portfolios_resp.get('portfolios', [])

            default_portfolio = None
            for pf in portfolios:
                pf_type = getattr(pf, 'type', None) if not isinstance(pf, dict) else pf.get('type')
                if str(pf_type).upper() == 'DEFAULT':
                    default_portfolio = pf
                    break
            if not default_portfolio and portfolios:
                default_portfolio = portfolios[0]

            portfolio_uuid = None
            if default_portfolio:
                portfolio_uuid = getattr(default_portfolio, 'uuid', None)
                if isinstance(default_portfolio, dict):
                    portfolio_uuid = default_portfolio.get('uuid', portfolio_uuid)

            if default_portfolio and portfolio_uuid:
                # RATE LIMIT FIX: Wrap get_portfolio_breakdown with retry logic to prevent 429 errors
                breakdown_resp = self._api_call_with_retry(
                    self.client.get_portfolio_breakdown,
                    portfolio_uuid=portfolio_uuid
                )
                breakdown = getattr(breakdown_resp, 'breakdown', None)
                if isinstance(breakdown_resp, dict):
                    breakdown = breakdown_resp.get('breakdown', breakdown)

                spot_positions = getattr(breakdown, 'spot_positions', []) if breakdown else []
                if isinstance(breakdown, dict):
                    spot_positions = breakdown.get('spot_positions', spot_positions)

                for pos in spot_positions:
                    asset = getattr(pos, 'asset', None) if not isinstance(pos, dict) else pos.get('asset')

                    # Skip fiat assets; we only return crypto positions
                    if not asset or asset in ['USD', 'USDC']:
                        continue

                    # CRITICAL FIX (Jan 24, 2026): Use CORRECT Coinbase API field names
                    # Try to fetch base available to trade using correct field name
                    base_avail = None
                    base_total = None
                    if isinstance(pos, dict):
                        base_avail = pos.get('available_to_trade_crypto')
                        base_total = pos.get('total_balance_crypto')
                        fiat_avail = pos.get('available_to_trade_fiat')
                    else:
                        base_avail = getattr(pos, 'available_to_trade_crypto', None)
                        base_total = getattr(pos, 'total_balance_crypto', None)
                        fiat_avail = getattr(pos, 'available_to_trade_fiat', None)

                    quantity = 0.0
                    try:
                        # Prefer total_balance_crypto (includes available + held)
                        if base_total is not None:
                            quantity = float(base_total or 0)
                        elif base_avail is not None:
                            quantity = float(base_avail or 0)
                        else:
                            # Derive base qty from fiat using current price
                            fiat_val = float(fiat_avail or 0)
                            if fiat_val > 0:
                                symbol = f"{asset}-USD"
                                price = self.get_current_price(symbol)
                                if price > 0:
                                    quantity = fiat_val / price
                    except Exception:
                        quantity = 0.0

                    # CRITICAL FIX: Skip true dust positions to match enforcer
                    # Calculate USD value to filter consistently
                    if quantity > 0:
                        position_symbol = f"{asset}-USD"
                        price = 0.0
                        usd_value = 0.0
                        try:
                            price = self.get_current_price(position_symbol)
                            usd_value = quantity * price if price > 0 else 0
                            # Only skip TRUE dust - count all other positions
                            if usd_value < DUST_THRESHOLD_USD:
                                logger.debug(f"Skipping dust position {position_symbol}: qty={quantity}, value=${usd_value:.4f}")
                                continue
                        except Exception:
                            # If we can't get price, include it anyway to be safe
                            pass

                        positions.append({
                            'symbol': position_symbol,
                            'quantity': quantity,
                            'currency': asset,
                            'current_price': price,
                            'size_usd': usd_value,
                        })

                # If we built positions from breakdown, return them
                if positions:
                    return positions
        except Exception as e:
            logger.warning(f"⚠️ Portfolio breakdown unavailable, falling back to get_accounts(): {e}")

        # Fallback: Use get_accounts available balances
        try:
            # RATE LIMIT FIX: Wrap get_accounts with retry logic to prevent 429 errors
            accounts = self._api_call_with_retry(self.client.get_accounts)
            # Handle both dict and object responses from Coinbase SDK
            accounts_list = accounts.get('accounts') if isinstance(accounts, dict) else getattr(accounts, 'accounts', [])

            for account in accounts_list or []:
                if isinstance(account, dict):
                    currency = account.get('currency')
                    balance = float(account.get('available_balance', {}).get('value', 0)) if account.get('available_balance') else 0
                else:
                    currency = getattr(account, 'currency', None)
                    balance_obj = getattr(account, 'available_balance', {})
                    balance = float(balance_obj.get('value', 0)) if isinstance(balance_obj, dict) else float(getattr(balance_obj, 'value', 0)) if balance_obj else 0

                # CRITICAL FIX: Apply same dust filtering as primary path
                if currency and currency not in ['USD', 'USDC'] and balance > 0:
                    # Calculate USD value to filter consistently
                    position_symbol = f"{currency}-USD"
                    price = 0.0
                    usd_value = 0.0
                    try:
                        price = self.get_current_price(position_symbol)
                        usd_value = balance * price if price > 0 else 0
                        # Only skip TRUE dust - count all other positions
                        if usd_value < DUST_THRESHOLD_USD:
                            logger.debug(f"Skipping dust position {position_symbol}: qty={balance}, value=${usd_value:.4f}")
                            continue
                    except Exception:
                        # If we can't get price, include it anyway to be safe
                        pass

                    positions.append({
                        'symbol': position_symbol,
                        'quantity': balance,
                        'currency': currency,
                        'current_price': price,
                        'size_usd': usd_value,
                    })
            return positions
        except Exception as e:
            logger.error(f"Error fetching positions: {e}")
            return []

    def get_market_data(self, symbol: str, timeframe: str = '5m', limit: int = 100) -> Dict:
        """
        Get market data (wrapper around get_candles for compatibility)
        Returns dict with 'candles' key containing list of candle dicts
        """
        candles = self.get_candles(symbol, timeframe, limit)
        return {'candles': candles}

    def get_current_price(self, symbol: str) -> float:
        """Fetch latest trade/last candle price for a product."""
        try:
            # CRITICAL FIX (Jan 19, 2026): Normalize symbol for Coinbase format
            # This prevents cross-broker symbol issues (e.g., using Binance BUSD symbols on Coinbase)
            normalized_symbol = normalize_symbol_for_broker(symbol, self.broker_type.value)

            # Check if broker supports this symbol (e.g., Coinbase doesn't support BUSD)
            if not self.supports_symbol(normalized_symbol):
                logger.info(f"⏭️ Skipping unsupported symbol {symbol} on Coinbase (normalized: {normalized_symbol})")
                return 0.0

            # Fast path: product ticker price
            try:
                # RATE LIMIT FIX: Wrap get_product with rate limiter to prevent 429 errors
                def _fetch_product_price():
                    return self.client.get_product(normalized_symbol)

                if self._rate_limiter:
                    product = self._rate_limiter.call('get_product', _fetch_product_price)
                else:
                    product = _fetch_product_price()

                price_val = product.get('price') if isinstance(product, dict) else getattr(product, 'price', None)
                if price_val:
                    return float(price_val)
            except Exception:
                # Ignore and fall back to candles
                pass

            # Fallback: last close from 1m candle
            candles = self.get_candles(normalized_symbol, '1m', 1)
            if candles:
                last = candles[-1]
                close = last.get('close') if isinstance(last, dict) else getattr(last, 'close', None)
                if close:
                    return float(close)
            raise RuntimeError("No price data available")
        except Exception as e:
            logging.error(f"⚠️ get_current_price failed for {symbol}: {e}")
            return 0.0

    def get_candles(self, symbol: str, timeframe: str, count: int) -> List[Dict]:
        """Get candle data with rate limiting and retry logic

        UPDATED (Jan 9, 2026): Added RateLimiter integration to prevent 403/429 errors
        - Uses centralized rate limiter (10 req/min for candles = 1 every 6 seconds)
        - Reduced max retries from 6 to 3 for 403 errors (API key ban, not transient)
        - 429 errors get standard retry with exponential backoff
        - Rate limiter prevents cascading retries that trigger API key bans

        UPDATED (Jan 11, 2026): Added invalid symbol caching to prevent repeated API calls
        - Caches known invalid symbols to avoid wasted API calls
        - Reduces log pollution from Coinbase SDK error messages

        FIXED (2026): Corrected start-time calculation to use actual granularity seconds
        - Previously hardcoded 300s (5-min candle) regardless of timeframe
        - Coinbase API enforces max 300 candles per request (end-start <= granularity*300)
        - Requesting 1m candles over a 16.7h window (300*200s) exceeded the 5h limit
        - This caused the API to return an error, resulting in empty [] for every symbol
        - Fix: calculate start = end - (granularity_seconds * min(count, 300))
        """

        # CRITICAL FIX (Jan 11, 2026): Check invalid symbols cache first
        # If symbol is known to be invalid, skip API call entirely
        if symbol in self._invalid_symbols_cache:
            logging.debug(f"⚠️  Skipping cached invalid symbol: {symbol}")
            return []

        # Short-lived candle cache: serve from cache when the same (symbol, timeframe,
        # count) was fetched within the last NIJA_COINBASE_CANDLE_CACHE_TTL seconds.
        # This prevents redundant API calls when multiple strategy components request
        # the same candle data within a single scan cycle, reducing latency and
        # avoiding Coinbase rate-limit hits.
        _cache_key = (symbol, timeframe, count)
        with self._candle_cache_lock:
            _cached_entry = self._candle_cache.get(_cache_key)
        if _cached_entry is not None:
            _cached_candles, _cached_ts = _cached_entry
            _cache_age = time.time() - _cached_ts
            if _cache_age < self._candle_cache_ttl:
                logging.debug(
                    f"[get_candles] {symbol}: returning cached candles "
                    f"({len(_cached_candles)} rows, {_cache_age:.1f}s old)"
                )
                return _cached_candles

        # Diagnostic: log the first 3 candle fetch calls at WARNING level so they
        # are visible in production logs without enabling DEBUG logging.
        _candle_call_count = getattr(self, "_candle_call_count", 0) + 1
        self._candle_call_count = _candle_call_count
        if _candle_call_count <= 3:
            logging.warning(
                f"[get_candles] DIAG call #{_candle_call_count}: symbol={symbol} "
                f"timeframe={timeframe} count={count} client_ready={self.client is not None}"
            )

        # Wrapper function for rate-limited API call
        def _fetch_candles():
            granularity_map = {
                "1m": "ONE_MINUTE",
                "5m": "FIVE_MINUTE",
                "15m": "FIFTEEN_MINUTE",
                "1h": "ONE_HOUR",
                "1d": "ONE_DAY"
            }
            # Granularity in seconds — used to compute the correct time window.
            # Coinbase Advanced Trade API enforces: end - start <= granularity_seconds * 300
            # Previously this was hardcoded to 300 (5-min candle seconds) regardless of
            # the requested timeframe, causing the API to reject 1m/15m/1h requests with
            # "start and end must be within 300 candles of each other" errors.
            granularity_seconds_map = {
                "1m": 60,
                "5m": 300,
                "15m": 900,
                "1h": 3600,
                "1d": 86400,
            }

            granularity = granularity_map.get(timeframe, "FIVE_MINUTE")
            granularity_secs = granularity_seconds_map.get(timeframe, 300)

            # Cap at 300 candles — Coinbase API hard limit per request
            capped_count = min(count, 300)

            end = int(time.time())
            # FIXED: use actual granularity seconds so the time window matches the
            # requested candle size.  The old code always used 300 (5-min seconds),
            # which made 1m requests span 16.7 hours — 3× the API's 5-hour limit.
            start = end - (granularity_secs * capped_count)

            logging.debug(
                f"[get_candles] {symbol} tf={timeframe} granularity={granularity} "
                f"count={count} capped={capped_count} "
                f"window={granularity_secs * capped_count}s "
                f"start={start} end={end}"
            )

            candles = self.client.get_candles(
                product_id=symbol,
                start=str(start),
                end=str(end),
                granularity=granularity
            )

            if hasattr(candles, 'candles'):
                raw = [dict(vars(c)) for c in candles.candles]
                logging.debug(
                    f"[get_candles] {symbol}: API returned {len(raw)} candles "
                    f"(first={raw[0] if raw else 'EMPTY'}, last={raw[-1] if raw else 'EMPTY'})"
                )
                return raw
            elif isinstance(candles, dict) and 'candles' in candles:
                raw = candles['candles']
                logging.debug(
                    f"[get_candles] {symbol}: API returned {len(raw)} candles (dict path)"
                )
                return raw
            logging.warning(
                f"[get_candles] {symbol}: unexpected response type {type(candles)} — "
                f"no 'candles' attribute or key. Response: {str(candles)[:200]}"
            )
            return []

        # Timeout for a single Coinbase candle fetch (configurable via env var).
        # Prevents slow Coinbase responses from blocking the entire scan loop.
        _cb_candle_timeout = float(os.getenv("NIJA_COINBASE_CANDLE_TIMEOUT", "20"))

        # Use rate limiter if available
        for attempt in range(RATE_LIMIT_MAX_RETRIES):
            try:
                # Wrap the actual fetch in a daemon thread with a hard timeout so a
                # slow or hung Coinbase connection never stalls the scan loop.
                _fetch_result_holder: List[Any] = [None]
                _fetch_err_holder: List[Any] = [None]

                def _timed_fetch():
                    try:
                        if self._rate_limiter:
                            _fetch_result_holder[0] = self._rate_limiter.call('get_candles', _fetch_candles)
                        else:
                            _fetch_result_holder[0] = _fetch_candles()
                    except Exception as _fe:
                        _fetch_err_holder[0] = _fe

                _fetch_thread = threading.Thread(target=_timed_fetch, daemon=True)
                _fetch_thread.start()
                _fetch_thread.join(_cb_candle_timeout)

                if _fetch_thread.is_alive():
                    logging.warning(
                        f"⏱️ [get_candles] {symbol}: Coinbase fetch timed out after "
                        f"{_cb_candle_timeout:.0f}s — skipping symbol "
                        f"(NIJA_COINBASE_CANDLE_TIMEOUT={_cb_candle_timeout:.0f})"
                    )
                    return []

                if _fetch_err_holder[0] is not None:
                    raise _fetch_err_holder[0]

                _result = _fetch_result_holder[0] or []

                # Store successful (non-empty) result in the short-lived candle cache
                # so repeated requests within the same scan cycle are served instantly.
                if _result:
                    with self._candle_cache_lock:
                        self._candle_cache[_cache_key] = (_result, time.time())
                return _result

            except Exception as e:
                error_str = str(e).lower()

                # CRITICAL FIX (Jan 10, 2026): Distinguish invalid symbols from rate limits
                # Invalid symbols should not trigger retries or count toward rate limit errors
                # This prevents delisted coins from causing circuit breaker activation

                # Check for invalid product/symbol errors using shared detection logic
                is_invalid_symbol = _is_invalid_product_error(str(e))

                # If invalid symbol, don't retry - just skip it
                if is_invalid_symbol:
                    # CRITICAL FIX (Jan 11, 2026): Cache invalid symbol to prevent future API calls
                    self._invalid_symbols_cache.add(symbol)
                    # Persist to disk so the symbol is remembered across restarts
                    if self._delisted_registry:
                        self._delisted_registry.register(symbol)
                    logging.debug(f"⚠️  Invalid/delisted symbol: {symbol} - cached and skipping")
                    return []  # Return empty to signal "no data" without counting as error

                # Distinguish between 429 (rate limit) and 403 (too many errors / temporary ban)
                is_403_forbidden = '403' in error_str or 'forbidden' in error_str or 'too many errors' in error_str
                is_429_rate_limit = '429' in error_str or 'rate limit' in error_str or 'too many requests' in error_str
                is_rate_limited = is_403_forbidden or is_429_rate_limit

                if is_rate_limited and attempt < RATE_LIMIT_MAX_RETRIES - 1:
                    # Different handling for 403 vs 429
                    if is_403_forbidden:
                        # 403 "too many errors" means API key was temporarily blocked
                        # Don't retry aggressively - the key needs time to unblock
                        # Use fixed delay with jitter
                        total_delay = FORBIDDEN_BASE_DELAY + random.uniform(0, FORBIDDEN_JITTER_MAX)
                        logging.warning(f"⚠️  API key temporarily blocked (403) on {symbol}, waiting {total_delay:.1f}s before retry {attempt+1}/{RATE_LIMIT_MAX_RETRIES}")
                    else:
                        # 429 rate limit - exponential backoff
                        retry_delay = RATE_LIMIT_BASE_DELAY * (2 ** attempt)
                        jitter = random.uniform(0, retry_delay * 0.3)  # 30% jitter
                        total_delay = retry_delay + jitter
                        logging.warning(f"⚠️  Rate limited (429) on {symbol}, retrying in {total_delay:.1f}s (attempt {attempt+1}/{RATE_LIMIT_MAX_RETRIES})")

                    time.sleep(total_delay)
                    continue
                else:
                    if attempt == RATE_LIMIT_MAX_RETRIES - 1:
                        # Log at warning level so candle fetch failures are visible in production
                        logging.warning(
                            f"⚠️  [get_candles] {symbol}: failed after {RATE_LIMIT_MAX_RETRIES} "
                            f"attempts. Last error: {e}"
                        )
                    else:
                        # Non-rate-limit, non-invalid-symbol error — always log at warning
                        logging.warning(
                            f"⚠️  [get_candles] {symbol} attempt {attempt+1}/{RATE_LIMIT_MAX_RETRIES} "
                            f"failed: {type(e).__name__}: {e}"
                        )
                    return []

        return []

    def get_real_entry_price(self, symbol: str) -> Optional[float]:
        """
        Get real entry price for *symbol* with three layers of resilience:

        1. **In-memory cache** — return immediately if already fetched this session.
        2. **Local entry price store** — check the JSON-backed store populated when
           trades execute; avoids redundant API calls after restarts.
        3. **Coinbase fills API** — up to 3 retries (backoff: 1.5 s, 3 s, 4.5 s).

        Successful results are cached permanently in memory and in the local store.

        Args:
            symbol: Trading symbol (e.g., 'BNB-USD')

        Returns:
            Real entry price if found, None otherwise
        """
        # ── Layer 1: in-memory permanent cache ────────────────────────────────
        with self._entry_price_cache_lock:
            cached = self._entry_price_cache.get(symbol)
        if cached is not None:
            return cached

        # ── Layer 2: local entry price store (JSON) ───────────────────────────
        if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
            try:
                local_price = _get_eps().get(symbol)
                if isinstance(local_price, (int, float)) and local_price > 0:
                    logger.debug(f"[EntryPrice] {symbol}: Using local store price ${local_price:.6g}")
                    with self._entry_price_cache_lock:
                        self._entry_price_cache[symbol] = local_price
                    return float(local_price)
            except Exception as _eps_err:
                logger.debug(f"[EntryPrice] {symbol}: local store lookup failed: {_eps_err}")

        # ── Layer 3: Coinbase fills API (3× retry with backoff) ───────────────
        if not self.client:
            logger.debug(f"[EntryPrice] {symbol}: Coinbase client not connected")
            return None

        last_exc = None
        for attempt in range(3):
            try:
                def _fetch_fills():
                    fills_resp = self.client.get_fills(
                        product_ids=[symbol],
                        limit=100,
                    )
                    return fills_resp

                if self._rate_limiter:
                    fills_resp = self._rate_limiter.call('get_fills', _fetch_fills)
                else:
                    fills_resp = _fetch_fills()

                # Parse fills response
                fills = []
                if hasattr(fills_resp, 'fills'):
                    fills = fills_resp.fills
                elif isinstance(fills_resp, dict) and 'fills' in fills_resp:
                    fills = fills_resp['fills']

                if not fills:
                    logger.debug(f"[EntryPrice] {symbol}: No fills found in Coinbase history")
                    return None

                # Find the most recent BUY fill
                for fill in fills:
                    if isinstance(fill, dict):
                        side = fill.get('side', '').upper()
                        price = fill.get('price')
                        size = fill.get('size')
                    else:
                        side = getattr(fill, 'side', '').upper()
                        price = getattr(fill, 'price', None)
                        size = getattr(fill, 'size', None)

                    if side == 'BUY' and price:
                        try:
                            entry_price = float(price)
                            fill_size = float(size) if size else 0
                            logger.info(f"[EntryPrice] {symbol}: Fetched ${entry_price:.6g} from Coinbase fills (size: {fill_size})")
                            # Persist to in-memory cache and local store
                            with self._entry_price_cache_lock:
                                self._entry_price_cache[symbol] = entry_price
                            if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
                                try:
                                    _get_eps().save(symbol, entry_price)
                                except Exception:
                                    pass
                            return entry_price
                        except (ValueError, TypeError) as parse_err:
                            logger.warning(f"[EntryPrice] {symbol}: Invalid price data {price}: {parse_err}")
                            continue

                # Successful call, no BUY fill — stop retrying
                logger.debug(f"[EntryPrice] {symbol}: No BUY fills found in Coinbase history")
                return None

            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    delay = 1.5 * (attempt + 1)
                    logger.warning(
                        f"[EntryPrice] {symbol}: Coinbase fills attempt {attempt + 1}/3 failed "
                        f"({exc}); retrying in {delay:.1f}s"
                    )
                    time.sleep(delay)

        logger.warning(f"[EntryPrice] {symbol}: All 3 Coinbase attempts failed ({last_exc})")
        return None

    def get_bulk_entry_prices(self, symbols: List[str]) -> Dict[str, float]:
        """
        Bulk fetch entry prices from Coinbase fills for multiple symbols at once.

        Calls get_fills() with all product_ids in a single request, then computes
        VWAP per symbol from BUY fills. Far more efficient than N individual
        get_real_entry_price() calls when adopting many positions on startup.

        Args:
            symbols: List of trading symbols (e.g., ['BTC-USD', 'ETH-USD'])

        Returns:
            Dict mapping symbol -> VWAP entry price. Missing symbols not included.
        """
        if not self.client or not symbols:
            return {}

        entry_prices: Dict[str, float] = {}

        try:
            logger.info(f"   📋 Bulk-fetching entry prices for {len(symbols)} symbols from Coinbase fills...")

            def _fetch_bulk_fills():
                return self.client.get_fills(
                    product_ids=symbols,
                    limit=250,
                )

            if self._rate_limiter:
                fills_resp = self._rate_limiter.call('get_fills', _fetch_bulk_fills)
            else:
                fills_resp = _fetch_bulk_fills()

            # Parse fills response (SDK returns object or dict)
            fills = []
            if hasattr(fills_resp, 'fills'):
                fills = fills_resp.fills
            elif isinstance(fills_resp, dict) and 'fills' in fills_resp:
                fills = fills_resp['fills']

            if not fills:
                logger.debug("   Bulk fill fetch returned no fills")
                return {}

            # Group BUY fills by product_id and compute VWAP per symbol
            symbol_fills: Dict[str, list] = {}
            for fill in fills:
                if isinstance(fill, dict):
                    side = fill.get('side', '').upper()
                    price_str = fill.get('price')
                    size_str = fill.get('size')
                    product_id = fill.get('product_id', '')
                else:
                    side = getattr(fill, 'side', '').upper()
                    price_str = getattr(fill, 'price', None)
                    size_str = getattr(fill, 'size', None)
                    product_id = getattr(fill, 'product_id', '')

                if side == 'BUY' and price_str and product_id:
                    try:
                        price = float(price_str)
                        size = float(size_str) if size_str else 0.0
                        if price > 0 and size > 0:
                            symbol_fills.setdefault(product_id, []).append((price, size))
                    except (ValueError, TypeError):
                        continue

            for symbol, fills_data in symbol_fills.items():
                if fills_data:
                    total_vol = sum(s for _, s in fills_data)
                    if total_vol > 0:
                        vwap = sum(p * s for p, s in fills_data) / total_vol
                        entry_prices[symbol] = vwap
                        logger.debug(f"   {symbol}: VWAP entry ${vwap:.4f} ({len(fills_data)} fill(s))")

            found = len(entry_prices)
            missing = len(symbols) - found
            logger.info(
                f"   ✅ Bulk entry prices: {found}/{len(symbols)} found"
                + (f", {missing} not found in fills" if missing else "")
            )

        except Exception as e:
            logger.warning(f"   Coinbase bulk entry price fetch failed: {e}")

        return entry_prices

    def supports_asset_class(self, asset_class: str) -> bool:
        """This API adapter supports crypto, not Capital Markets equities."""
        return asset_class.lower() == "crypto"

    def get_available_markets(self) -> List[str]:
        """Return tradeable markets for this Coinbase broker instance.

        Delegates to ``get_all_products()`` and provides a minimal fallback so
        heartbeat execution is never blocked by market discovery failures.
        """
        try:
            markets = self.get_all_products()
            if markets:
                return markets
        except Exception as exc:
            logging.warning("[HeartbeatTrade] Coinbase market discovery failed: %s", exc)
        return ['BTC-USD', 'ETH-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD']


class AlpacaBroker(BaseBroker):
    """
    Alpaca integration for stocks and crypto.

    Features:
    - Stock trading (US equities)
    - Crypto trading (select cryptocurrencies)
    - Paper and live trading modes
    - Multi-account support (platform + user accounts)

    Documentation: https://alpaca.markets/docs/
    """

    @property
    def supports_atomic_protected_entry(self) -> bool:
        """Advertise protected-entry support only after explicit production opt-in.

        Alpaca equity bracket orders bind the entry, take-profit and stop-loss in
        one broker request.  The feature flag is intentionally default-off so a
        code deploy cannot silently enable a new real-money execution path.
        """
        enabled = str(
            os.getenv("NIJA_ENABLE_ALPACA_PROTECTED_ENTRY", "false") or ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        return bool(enabled and self.api is not None)

    def __init__(self, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        """
        Initialize Alpaca broker with account type support.

        Args:
            account_type: PLATFORM for Nija system account, USER for individual user accounts
            user_id: User ID for USER account_type (e.g., 'tania_gilbert')

        Raises:
            ValueError: If account_type is USER but user_id is not provided
        """
        super().__init__(BrokerType.ALPACA, account_type=account_type, user_id=user_id)

        # Validate that USER account_type has user_id
        if account_type == AccountType.USER and not user_id:
            raise ValueError("USER account_type requires user_id parameter")

        self.api = None
        self._api_key = ""
        self._api_secret = ""
        self._paper = True

        # Set identifier for logging
        if account_type == AccountType.PLATFORM:
            self.account_identifier = "PLATFORM"
        else:
            self.account_identifier = f"USER:{user_id}" if user_id else "USER:unknown"

        # Initialize position tracker for profit-based exits
        # 🔒 CAPITAL PROTECTION: Position tracker is MANDATORY - no silent fallback
        try:
            try:
                from bot.position_tracker import PositionTracker
            except ImportError:
                from position_tracker import PositionTracker  # type: ignore[import]
            self.position_tracker = PositionTracker(storage_file="data/positions.json")
            logger.info("✅ Position tracker initialized for profit-based exits")
        except Exception as e:
            logger.error(f"❌ CAPITAL PROTECTION: Position tracker initialization FAILED: {e}")
            logger.error("❌ Position tracker is MANDATORY for capital protection - cannot proceed")
            raise RuntimeError(f"MANDATORY position_tracker initialization failed: {e}")

    @property
    def client(self):
        """Alias for self.api to maintain consistency with other brokers"""
        return self.api

    def connect(self) -> bool:
        """
        Connect to Alpaca API with retry logic.

        Uses different credentials based on account_type:
        - PLATFORM: ALPACA_API_KEY / ALPACA_API_SECRET / ALPACA_PAPER
        - USER: ALPACA_USER_{user_id}_API_KEY / ALPACA_USER_{user_id}_API_SECRET / ALPACA_USER_{user_id}_PAPER

        Returns:
            bool: True if connected successfully
        """
        enable_alpaca = os.getenv("ENABLE_ALPACA", "true").lower() in ("1", "true", "yes", "on")
        if not enable_alpaca:
            self.credentials_configured = False
            logger.warning(
                "⚠️  Alpaca disabled (ENABLE_ALPACA=false) — skipping connection for %s",
                self.account_identifier,
            )
            return False

        if self.account_type == AccountType.PLATFORM:
            try:
                from bot.multi_account_broker_manager import get_broker_manager
            except ImportError:
                from multi_account_broker_manager import get_broker_manager  # type: ignore[import]
            manager = get_broker_manager()
            manager.register_broker("alpaca", self)
            assert len(get_broker_manager().platform_brokers) > 0, "FATAL: No brokers registered"
        try:
            from alpaca.trading.client import TradingClient
            import time
            user_id = self.user_id or ""

            # Get credentials based on account type
            if self.account_type == AccountType.PLATFORM:
                api_key = os.getenv("ALPACA_API_KEY", "").strip()
                api_secret = os.getenv("ALPACA_API_SECRET", "").strip()
                paper = os.getenv("ALPACA_PAPER", "true").lower() == "true"
                cred_label = "PLATFORM"
            else:
                # User account - construct env var name from user_id
                # Convert user_id to uppercase for env var
                # For user_id like 'tania_gilbert', extracts 'TANIA' for ALPACA_USER_TANIA_API_KEY
                # For user_id like 'john', uses 'JOHN' for ALPACA_USER_JOHN_API_KEY
                user_env_name, full_env_name = _user_env_prefix(user_id)
                raw_full_env_name = user_id.upper().replace('-', '_')
                api_key = os.getenv(f"ALPACA_USER_{user_env_name}_API_KEY", "").strip()
                api_secret = os.getenv(f"ALPACA_USER_{user_env_name}_API_SECRET", "").strip()
                # Fallback: also try the full user_id in uppercase
                # e.g. ALPACA_USER_TANIA_GILBERT_API_KEY for user_id='tania_gilbert'
                if not api_key or not api_secret:
                    if full_env_name != user_env_name:
                        if not api_key:
                            api_key = os.getenv(f"ALPACA_USER_{full_env_name}_API_KEY", "").strip()
                        if not api_secret:
                            api_secret = os.getenv(f"ALPACA_USER_{full_env_name}_API_SECRET", "").strip()
                if not api_key or not api_secret:
                    if raw_full_env_name not in {user_env_name, full_env_name}:
                        if not api_key:
                            api_key = os.getenv(f"ALPACA_USER_{raw_full_env_name}_API_KEY", "").strip()
                        if not api_secret:
                            api_secret = os.getenv(f"ALPACA_USER_{raw_full_env_name}_API_SECRET", "").strip()
                paper_str = os.getenv(
                    f"ALPACA_USER_{user_env_name}_PAPER",
                    os.getenv(f"ALPACA_USER_{user_id.upper()}_PAPER", "true"),
                ).strip()
                paper = paper_str.lower() == "true"
                cred_label = f"USER:{self.user_id}"

            if not api_key or not api_secret:
                # Mark that credentials were not configured (not an error, just not set up)
                self.credentials_configured = False
                # Silently skip - Alpaca is optional
                logger.info(f"⚠️  Alpaca credentials not configured for {cred_label} (skipping)")
                if self.account_type == AccountType.PLATFORM:
                    logger.info("   To enable Alpaca PLATFORM trading, set:")
                    logger.info("      ALPACA_API_KEY=<your-api-key>")
                    logger.info("      ALPACA_API_SECRET=<your-api-secret>")
                    logger.info("      ALPACA_PAPER=true  # or false for live trading")
                else:
                    # USER account - provide specific instructions
                    logger.info(f"   To enable Alpaca USER trading for {user_id}, set:")
                    logger.info(f"      ALPACA_USER_{user_id.upper()}_API_KEY=<your-api-key>")
                    logger.info(f"      ALPACA_USER_{user_id.upper()}_API_SECRET=<your-api-secret>")
                    logger.info(f"      ALPACA_USER_{user_id.upper()}_PAPER=true  # or false for live trading")
                return False

            # Log connection mode
            mode_str = "PAPER" if paper else "LIVE"
            logging.info(f"📊 Attempting to connect Alpaca {cred_label} ({mode_str} mode)...")

            # Mark that credentials were configured (we have API key and secret)
            self.credentials_configured = True
            self._api_key = api_key
            self._api_secret = api_secret
            self._paper = bool(paper)

            client = TradingClient(api_key, api_secret, paper=paper)
            if client is None:
                logging.warning(f"⚠️  Alpaca {cred_label} client creation returned None")
                self.api = None
                self.connected = False
                return False

            # Test connection with retry logic
            # Increased max attempts for 403 "too many errors" which indicates temporary API key blocking
            # Note: 403 differs from 429 (rate limiting) - it means the API key was temporarily blocked
            max_attempts = 5
            base_delay = 5.0  # Increased from 2.0 to allow API key blocks to reset

            for attempt in range(1, max_attempts + 1):
                try:
                    if attempt > 1:
                        # Add delay before retry with exponential backoff
                        # For 403 errors, we need longer delays: 5s, 10s, 20s, 40s (attempts 2-5)
                        delay = base_delay * (2 ** (attempt - 2))
                        logging.info(f"🔄 Retrying Alpaca {cred_label} connection in {delay}s (attempt {attempt}/{max_attempts})...")
                        time.sleep(delay)

                    account = client.get_account()
                    self.api = client
                    self.connected = True

                    if attempt > 1:
                        logging.info(f"✅ Connected to Alpaca {cred_label} API (succeeded on attempt {attempt})")
                    else:
                        logging.info(f"✅ Alpaca {cred_label} connected ({'PAPER' if paper else 'LIVE'})")

                    return True

                except Exception as e:
                    error_msg = str(e)

                    # Special handling for paper trading being disabled
                    if "paper" in error_msg.lower() and "not" in error_msg.lower():
                        logging.warning(f"⚠️  Alpaca {cred_label} paper trading may be disabled or account not configured for paper trading")
                        logging.warning(f"   Try setting ALPACA{'_USER_' + user_id.upper() if self.account_type == AccountType.USER else ''}_PAPER=false for live trading")
                        return False

                    # Check if error is retryable (rate limiting, network issues, 403 errors, etc.)
                    # CRITICAL: Include 403, forbidden, and "too many errors" as retryable
                    # These indicate API key blocking and need longer cooldown periods
                    is_retryable = any(keyword in error_msg.lower() for keyword in [
                        'timeout', 'connection', 'network', 'rate limit',
                        'too many requests', 'service unavailable',
                        '503', '504', '429', '403', 'forbidden',
                        'too many errors', 'temporary', 'try again'
                    ])

                    if is_retryable and attempt < max_attempts:
                        logging.warning(f"⚠️  Alpaca {cred_label} connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                        continue
                    else:
                        self.api = None
                        self.connected = False
                        logging.warning(f"⚠️  Alpaca {cred_label} connection failed: {e}")
                        return False

            # Should never reach here, but just in case
            self.api = None
            self.connected = False
            logging.error(f"❌ Failed to connect to Alpaca {cred_label} after maximum retry attempts")
            return False

        except ImportError as e:
            # SDK not installed or import failed
            self.api = None
            self.connected = False
            logging.error(f"❌ Alpaca connection failed ({self.account_identifier}): SDK import error")
            logging.error(f"   ImportError: {e}")
            logging.error("   The Alpaca SDK (alpaca-py) failed to import")
            logging.error("")
            logging.error("   📋 Troubleshooting steps:")
            logging.error("      1. Verify alpaca-py is in requirements.txt")
            logging.error("      2. Check deployment logs for package installation errors")
            logging.error("      3. Try manual install: pip install alpaca-py")
            logging.error("      4. Check for dependency conflicts with: pip check")
            return False

    def get_account_balance(self, verbose: bool = True) -> float:
        """
        Get total equity (cash + position values) for Alpaca account.

        CRITICAL FIX (Rule #3): Balance = CASH + POSITION VALUE
        Returns total equity (available cash + position market value), not just cash.

        For Alpaca, the account object provides 'equity' which includes both cash and positions.
        This is the correct value to use for risk calculations and position sizing.

        Args:
            verbose: If True, logs detailed balance breakdown (default: True)

        Returns:
            float: Total equity (cash + positions)
        """
        try:
            if self.api is None:
                logger.debug(
                    "AlpacaBroker.get_account_balance: api client is None "
                    "(broker not connected or disabled) - returning 0.0"
                )
                return 0.0
            account = self.api.get_account()

            # Alpaca provides 'equity' which is cash + position values
            # This is exactly what we need per Rule #3
            equity = float(getattr(account, 'equity', 0.0) or 0.0)
            cash = float(getattr(account, 'cash', 0.0) or 0.0)
            position_value = equity - cash

            # Enhanced logging to show breakdown (only if verbose=True)
            if verbose:
                alpaca_raw = {
                    "usd": cash,
                    "usdc": 0.0,
                    "trading_balance": cash,
                    "usd_held": max(0.0, position_value),
                    "usdc_held": 0.0,
                    "total_held": max(0.0, position_value),
                    "total_funds": equity,
                }
                _log_balance_snapshot(
                    account_label=f"alpaca:{self.account_identifier}",
                    source="alpaca.get_account",
                    usd_available=cash,
                    secondary_available=0.0,
                    secondary_label="USDC",
                    usd_held=max(0.0, position_value),
                    secondary_held=0.0,
                    raw_balances=alpaca_raw,
                    emit_info=True,
                    emit_critical=True,
                )
            else:
                # Minimal logging when verbose=False
                logger.debug(f"Alpaca balance ({self.account_identifier}): ${equity:.2f}")

            return equity

        except Exception as e:
            logger.error(f"Error fetching Alpaca balance: {e}")
            return 0.0

    def get_available_balance(self) -> float:
        """Return spendable Alpaca cash, excluding open-position equity."""
        if self.api is None:
            return 0.0
        try:
            account = self.api.get_account()
            return max(0.0, float(getattr(account, "cash", 0.0) or 0.0))
        except Exception as exc:
            logger.error(
                "Error fetching Alpaca available cash for %s: %s",
                self.account_identifier,
                exc,
            )
            return 0.0

    def is_market_open(self) -> bool:
        """Return Alpaca's regular-session status, failing closed on errors."""
        if self.api is None:
            return False
        try:
            clock = self.api.get_clock()
            return bool(getattr(clock, "is_open", False))
        except Exception as exc:
            logger.error(
                "Alpaca market-clock probe failed for %s: %s",
                self.account_identifier,
                exc,
            )
            return False

    def get_asset(self, symbol: str) -> Dict[str, Any]:
        """Read current asset/borrow metadata with authenticated account eligibility.

        Returning shortable=True requires current account equity, explicit short
        permission and an active, unblocked account. This read-only interface
        makes metadata available to the existing profitability capability gate.
        It does not request a locate, enable margin or submit an order.
        """
        if self.api is None:
            return {}
        try:
            asset = self.api.get_asset(symbol)
            account = self.api.get_account()

            def value(obj: Any, name: str, default: Any = None) -> Any:
                raw = obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)
                return getattr(raw, "value", raw)

            equity = float(value(account, "equity", 0.0) or 0.0)
            eligible = bool(
                math.isfinite(equity) and equity >= 2000.0
                and value(account, "shorting_enabled") is True
                and str(value(account, "status", "")).lower() == "active"
                and value(account, "trading_blocked") is False
                and value(account, "account_blocked") is False
                and value(account, "trade_suspended_by_user") is False
            )
            return {
                "symbol": value(asset, "symbol", symbol),
                "asset_class": value(asset, "asset_class", value(asset, "class", "")),
                "status": value(asset, "status", ""),
                "tradable": value(asset, "tradable", False),
                "borrow_status": value(asset, "borrow_status", ""),
                "easy_to_borrow": value(asset, "easy_to_borrow"),
                "shortable": bool(eligible and value(asset, "shortable") is True
                                  and value(asset, "tradable") is True
                                  and str(value(asset, "status", "")).lower() == "active"),
                "account_shorting_eligible": eligible,
            }
        except Exception as exc:
            logger.warning("Alpaca asset/short eligibility unavailable symbol=%s error=%s", symbol, type(exc).__name__)
            return {}

    @staticmethod
    @staticmethod
    def _alpaca_protected_price(value: float) -> float:
        """Round an Alpaca equity protection price without creating sub-penny noise."""
        price = float(value or 0.0)
        if price <= 0.0:
            return 0.0
        return round(price, 2 if price >= 1.0 else 4)

    def _alpaca_protected_reference_price(self, symbol: str, side: str) -> float:
        """Return a current executable Alpaca quote for conservative sizing."""
        try:
            from alpaca.data.historical import StockHistoricalDataClient
            from alpaca.data.requests import StockLatestQuoteRequest

            if not self._api_key or not self._api_secret:
                return 0.0
            data_client = StockHistoricalDataClient(self._api_key, self._api_secret)
            quotes = data_client.get_stock_latest_quote(
                StockLatestQuoteRequest(symbol_or_symbols=symbol)
            )
            quote = quotes.get(symbol) if isinstance(quotes, dict) else None
            if quote is None:
                return 0.0
            normalized_side = str(side or "").strip().lower()
            raw_price = (
                getattr(quote, "ask_price", 0.0)
                if normalized_side == "buy"
                else getattr(quote, "bid_price", 0.0)
            )
            return max(0.0, float(raw_price or 0.0))
        except Exception as exc:
            logger.warning(
                "Alpaca protected-entry quote unavailable symbol=%s side=%s: %s",
                symbol,
                side,
                exc,
            )
            return 0.0

    @staticmethod
    def _alpaca_order_status(order: Any) -> str:
        return str(
            getattr(getattr(order, "status", None), "value", None)
            or getattr(order, "status", "")
            or ""
        ).strip().lower()

    @staticmethod
    def _alpaca_order_class(order: Any) -> str:
        return str(
            getattr(getattr(order, "order_class", None), "value", None)
            or getattr(order, "order_class", "")
            or ""
        ).strip().lower()

    def place_market_order_with_protection(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        size_type: str = "quote",
        stop_loss_pct: Optional[float] = None,
        take_profit_pct: Optional[float] = None,
        protection_required: bool = True,
        decision_trace_id: Optional[str] = None,
    ) -> Dict:
        """Submit one Alpaca bracket and prove a real fill plus both live exit legs.

        The broker request contains the entry, take-profit and stop-loss together.
        NIJA does not report success until Alpaca confirms the parent filled and
        both expected child legs are present in acceptable live states.  If an
        unfilled parent cannot be verified promptly, NIJA requests cancellation
        and confirms a zero-fill terminal state.  Any accepted order whose final
        state cannot be proven is returned as submission-uncertain with its
        exchange order id so idempotency/reconciliation can block blind retries.
        """
        if not protection_required:
            return {
                "status": "blocked",
                "error": "PROTECTED_ENTRY_REQUIRED",
                "protection_verified": False,
            }
        if not self.supports_atomic_protected_entry:
            return {
                "status": "blocked",
                "error": "ALPACA_PROTECTED_ENTRY_NOT_ENABLED",
                "protection_verified": False,
            }

        # APP_STORE_MODE is an absolute execution block.  If its state cannot
        # be loaded, fail closed instead of assuming live execution is allowed.
        try:
            try:
                from bot.app_store_mode import get_app_store_mode
            except ImportError:
                from app_store_mode import get_app_store_mode  # type: ignore[import]
            app_store_mode = get_app_store_mode()
        except Exception as exc:
            return {
                "status": "blocked",
                "error": f"APP_STORE_GUARD_UNAVAILABLE:{exc}",
                "protection_verified": False,
            }
        if app_store_mode.is_enabled():
            blocked = app_store_mode.block_execution_with_log(
                operation="place_market_order_with_protection",
                symbol=symbol,
                side=side,
                size=quantity,
            )
            if isinstance(blocked, dict):
                blocked["protection_verified"] = False
                return blocked
            return {
                "status": "blocked",
                "error": "APP_STORE_MODE",
                "protection_verified": False,
            }

        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            if isinstance(_auth_block, dict):
                _auth_block["protection_verified"] = False
            return _auth_block

        if self.api is None:
            return {
                "status": "error",
                "error": "API not connected",
                "protection_verified": False,
            }
        if not self.is_market_open():
            return {
                "status": "skipped",
                "error": "MARKET_CLOSED",
                "protection_verified": False,
            }
        _iso = _check_broker_isolation(self.broker_type, side)
        if _iso is not None:
            if isinstance(_iso, dict):
                _iso["protection_verified"] = False
            return _iso

        try:
            order_size = float(quantity)
            stop_pct = float(stop_loss_pct or 0.0)
            target_pct = float(take_profit_pct or 0.0)
        except (TypeError, ValueError):
            return {
                "status": "error",
                "error": "INVALID_PROTECTED_ENTRY_PARAMETERS",
                "protection_verified": False,
            }
        if not (
            order_size > 0.0
            and stop_pct > 0.0
            and target_pct > 0.0
            and order_size < float("inf")
            and stop_pct < float("inf")
            and target_pct < float("inf")
        ):
            return {
                "status": "error",
                "error": "INVALID_PROTECTED_ENTRY_PARAMETERS",
                "protection_verified": False,
            }

        normalized_side = str(side or "").strip().lower()
        if normalized_side not in {"buy", "sell"}:
            return {
                "status": "error",
                "error": "INVALID_ORDER_SIDE",
                "protection_verified": False,
            }

        normalized_size_type = str(size_type or "").strip().lower()
        if normalized_size_type not in {
            "quote", "usd", "notional", "base", "qty", "quantity", "shares"
        }:
            return {
                "status": "error",
                "error": f"UNSUPPORTED_SIZE_TYPE:{normalized_size_type or 'empty'}",
                "protection_verified": False,
            }

        reference_price = self._alpaca_protected_reference_price(symbol, normalized_side)
        if reference_price <= 0.0:
            return {
                "status": "error",
                "error": "PROTECTED_ENTRY_PRICE_UNAVAILABLE",
                "protection_verified": False,
            }

        try:
            price_buffer_pct = float(
                os.getenv("NIJA_ALPACA_PROTECTED_ENTRY_PRICE_BUFFER_PCT", "0.01")
            )
        except (TypeError, ValueError):
            price_buffer_pct = 0.01
        price_buffer_pct = min(max(price_buffer_pct, 0.0), 0.05)
        sizing_price = reference_price * (1.0 + price_buffer_pct)

        if normalized_size_type in {"quote", "usd", "notional"}:
            share_qty = int(order_size / sizing_price)
        else:
            if not float(order_size).is_integer():
                return {
                    "status": "blocked",
                    "error": "PROTECTED_ENTRY_REQUIRES_WHOLE_SHARES",
                    "protection_verified": False,
                }
            share_qty = int(order_size)

        if share_qty < 1:
            return {
                "status": "blocked",
                "error": "PROTECTED_ENTRY_REQUIRES_AT_LEAST_ONE_SHARE",
                "protection_verified": False,
            }

        if normalized_side == "buy":
            stop_price = self._alpaca_protected_price(
                reference_price * (1.0 - stop_pct)
            )
            target_price = self._alpaca_protected_price(
                reference_price * (1.0 + target_pct)
            )
            valid_prices = 0.0 < stop_price < reference_price < target_price
        else:
            stop_price = self._alpaca_protected_price(
                reference_price * (1.0 + stop_pct)
            )
            target_price = self._alpaca_protected_price(
                reference_price * (1.0 - target_pct)
            )
            valid_prices = 0.0 < target_price < reference_price < stop_price

        if not valid_prices or stop_price == target_price:
            return {
                "status": "error",
                "error": "INVALID_PROTECTION_PRICES",
                "protection_verified": False,
            }

        try:
            from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce
            from alpaca.trading.requests import (
                GetOrderByIdRequest,
                MarketOrderRequest,
                StopLossRequest,
                TakeProfitRequest,
            )

            order_side = (
                OrderSide.BUY if normalized_side == "buy" else OrderSide.SELL
            )
            order_data = MarketOrderRequest(
                symbol=symbol,
                qty=share_qty,
                side=order_side,
                time_in_force=TimeInForce.DAY,
                order_class=OrderClass.BRACKET,
                take_profit=TakeProfitRequest(limit_price=target_price),
                stop_loss=StopLossRequest(stop_price=stop_price),
            )

            # One submission carries entry + both protection legs.  Never fall
            # back to an unprotected market order if the bracket is rejected.
            order = self.api.submit_order(order_data)
            order_id = getattr(order, "id", None)
            if not order_id:
                return {
                    "status": "error",
                    "error": "PROTECTED_ENTRY_NO_ORDER_ID",
                    "protection_verified": False,
                }

            terminal_failure_statuses = {
                "rejected", "canceled", "cancelled", "expired", "stopped", "suspended"
            }
            live_leg_statuses = {
                "new", "accepted", "accepted_for_bidding", "pending_new",
                "held", "partially_filled",
            }

            def _price_matches(actual: Any, expected: float) -> bool:
                try:
                    return abs(float(actual) - float(expected)) <= max(
                        0.0001, abs(float(expected)) * 1e-6
                    )
                except (TypeError, ValueError):
                    return False

            def _inspect(current: Any) -> Dict[str, Any]:
                current_status = self._alpaca_order_status(current)
                current_class = self._alpaca_order_class(current)
                legs = list(getattr(current, "legs", None) or [])
                take_profit_leg = None
                stop_loss_leg = None
                for leg in legs:
                    leg_status = self._alpaca_order_status(leg)
                    if (
                        take_profit_leg is None
                        and leg_status in live_leg_statuses
                        and _price_matches(getattr(leg, "limit_price", None), target_price)
                        and not getattr(leg, "stop_price", None)
                    ):
                        take_profit_leg = leg
                    if (
                        stop_loss_leg is None
                        and leg_status in live_leg_statuses
                        and _price_matches(getattr(leg, "stop_price", None), stop_price)
                    ):
                        stop_loss_leg = leg
                try:
                    filled_qty = float(getattr(current, "filled_qty", 0.0) or 0.0)
                except (TypeError, ValueError):
                    filled_qty = 0.0
                try:
                    filled_price = float(
                        getattr(current, "filled_avg_price", 0.0) or 0.0
                    )
                except (TypeError, ValueError):
                    filled_price = 0.0
                return {
                    "status": current_status,
                    "order_class": current_class,
                    "take_profit_leg": take_profit_leg,
                    "stop_loss_leg": stop_loss_leg,
                    "filled_qty": filled_qty,
                    "filled_price": filled_price,
                    "protection_verified": bool(
                        current_status == "filled"
                        and current_class == "bracket"
                        and filled_qty > 0.0
                        and filled_price > 0.0
                        and take_profit_leg is not None
                        and stop_loss_leg is not None
                    ),
                }

            last_order = order
            last_state = _inspect(order)
            # Continue through partial nested readbacks.  A single visible child
            # is not enough evidence to fail or succeed the protection contract.
            for delay_s in (0.0, 0.10, 0.20, 0.40, 0.80, 1.20):
                if delay_s:
                    time.sleep(delay_s)
                try:
                    last_order = self.api.get_order_by_id(
                        order_id,
                        GetOrderByIdRequest(nested=True),
                    )
                    last_state = _inspect(last_order)
                except Exception as verify_exc:
                    logger.warning(
                        "Alpaca protected-entry readback failed trace_id=%s order_id=%s: %s",
                        decision_trace_id or "n/a",
                        order_id,
                        verify_exc,
                    )
                    continue

                if last_state["protection_verified"]:
                    tp_leg = last_state["take_profit_leg"]
                    sl_leg = last_state["stop_loss_leg"]
                    return {
                        "status": "filled",
                        "order_id": str(order_id),
                        "order": last_order,
                        "filled_price": last_state["filled_price"],
                        "filled_size_usd": (
                            last_state["filled_qty"] * last_state["filled_price"]
                        ),
                        "protection_verified": True,
                        "protection_order_class": last_state["order_class"],
                        "stop_loss_price": stop_price,
                        "take_profit_price": target_price,
                        "stop_loss_order_id": str(getattr(sl_leg, "id", "") or ""),
                        "take_profit_order_id": str(getattr(tp_leg, "id", "") or ""),
                        "decision_trace_id": decision_trace_id,
                    }
                if (
                    last_state["status"] in terminal_failure_statuses
                    and last_state["filled_qty"] <= 0.0
                ):
                    return {
                        "status": last_state["status"] or "error",
                        "error": f"PROTECTED_ENTRY_{(last_state['status'] or 'FAILED').upper()}",
                        "order_id": str(order_id),
                        "protection_verified": False,
                        "submission_uncertain": False,
                    }

            # An accepted but still-unfilled parent can be canceled safely.  Do
            # not call this "canceled" until a zero-fill terminal readback proves it.
            if last_state["filled_qty"] <= 0.0 and last_state["status"] != "filled":
                try:
                    self.api.cancel_order_by_id(order_id)
                except Exception as cancel_exc:
                    logger.warning(
                        "Alpaca protected-entry cancel request failed order_id=%s: %s",
                        order_id,
                        cancel_exc,
                    )

                for delay_s in (0.0, 0.10, 0.25, 0.50):
                    if delay_s:
                        time.sleep(delay_s)
                    try:
                        last_order = self.api.get_order_by_id(
                            order_id,
                            GetOrderByIdRequest(nested=True),
                        )
                        last_state = _inspect(last_order)
                    except Exception:
                        continue

                    if last_state["protection_verified"]:
                        tp_leg = last_state["take_profit_leg"]
                        sl_leg = last_state["stop_loss_leg"]
                        return {
                            "status": "filled",
                            "order_id": str(order_id),
                            "order": last_order,
                            "filled_price": last_state["filled_price"],
                            "filled_size_usd": (
                                last_state["filled_qty"] * last_state["filled_price"]
                            ),
                            "protection_verified": True,
                            "protection_order_class": last_state["order_class"],
                            "stop_loss_price": stop_price,
                            "take_profit_price": target_price,
                            "stop_loss_order_id": str(getattr(sl_leg, "id", "") or ""),
                            "take_profit_order_id": str(getattr(tp_leg, "id", "") or ""),
                            "decision_trace_id": decision_trace_id,
                        }
                    if (
                        last_state["status"] in terminal_failure_statuses
                        and last_state["filled_qty"] <= 0.0
                    ):
                        return {
                            "status": "cancelled",
                            "error": "PROTECTED_ENTRY_CANCEL_CONFIRMED_ZERO_FILL",
                            "order_id": str(order_id),
                            "protection_verified": False,
                            "submission_uncertain": False,
                        }

            # The exchange accepted the parent and NIJA cannot prove a safe
            # terminal state.  Preserve the exchange id so the caller keeps the
            # idempotency reservation in submitted_pending and reconciles rather
            # than creating a duplicate position.
            return {
                "status": "submission_uncertain",
                "error": "PROTECTED_ENTRY_RECONCILIATION_REQUIRED",
                "order_id": str(order_id),
                "protection_verified": False,
                "submission_uncertain": True,
                "parent_status": last_state.get("status", ""),
                "filled_qty": last_state.get("filled_qty", 0.0),
                "filled_price": last_state.get("filled_price", 0.0),
                "decision_trace_id": decision_trace_id,
            }
        except Exception as exc:
            logger.error(
                "Alpaca protected bracket error trace_id=%s symbol=%s: %s",
                decision_trace_id or "n/a",
                symbol,
                exc,
            )
            return {
                "status": "error",
                "error": str(exc),
                "protection_verified": False,
            }

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False,
    ) -> Dict:
        """Place market order"""
        # 🍎 CRITICAL LAYER 0: APP STORE MODE CHECK (Absolute Block)
        try:
            from bot.app_store_mode import get_app_store_mode
            app_store_mode = get_app_store_mode()
            if app_store_mode.is_enabled():
                return app_store_mode.block_execution_with_log(
                    operation='place_market_order',
                    symbol=symbol,
                    side=side,
                    size=quantity
                )
        except ImportError:
            pass

        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            return _auth_block

        try:
            if self.api is None:
                return {"status": "error", "error": "API not connected"}

            try:
                order_size = float(quantity)
            except (TypeError, ValueError):
                return {"status": "error", "error": "INVALID_ORDER_SIZE"}
            if order_size <= 0.0:
                return {"status": "error", "error": "INVALID_ORDER_SIZE"}

            normalized_side = str(side or "").strip().lower()
            if normalized_side not in {"buy", "sell"}:
                return {"status": "error", "error": "INVALID_ORDER_SIDE"}

            normalized_size_type = str(size_type or "").strip().lower()
            if normalized_size_type not in {
                "quote",
                "usd",
                "notional",
                "base",
                "qty",
                "quantity",
                "shares",
            }:
                return {
                    "status": "error",
                    "error": f"UNSUPPORTED_SIZE_TYPE:{normalized_size_type or 'empty'}",
                }

            if not force_liquidate and not self.is_market_open():
                logger.warning(
                    "⛔ Alpaca order blocked: regular market is closed | "
                    "account=%s symbol=%s side=%s",
                    self.account_identifier,
                    symbol,
                    side,
                )
                return {"status": "skipped", "error": "MARKET_CLOSED"}

            _iso = _check_broker_isolation(self.broker_type, side)
            if _iso is not None:
                return _iso

            from alpaca.trading.requests import MarketOrderRequest
            from alpaca.trading.enums import OrderSide, TimeInForce

            order_side = OrderSide.BUY if normalized_side == "buy" else OrderSide.SELL
            request_kwargs: Dict[str, Any] = {
                "symbol": symbol,
                "side": order_side,
                "time_in_force": TimeInForce.DAY,
            }
            if normalized_size_type in {"quote", "usd", "notional"}:
                # The execution pipeline sizes entries in USD.  Alpaca's ``qty``
                # field means shares, so using it here can multiply exposure by
                # the stock price.  Fractional market orders support ``notional``.
                request_kwargs["notional"] = round(order_size, 2)
                size_label = "USD notional"
            else:
                request_kwargs["qty"] = order_size
                size_label = "shares"

            order_data = MarketOrderRequest(**request_kwargs)

            order = self.api.submit_order(order_data)
            account_label = getattr(self, 'account_identifier', None) or "PLATFORM"

            global _FIRST_TRADE_EXECUTED
            with _FIRST_TRADE_LOCK:
                if not _FIRST_TRADE_EXECUTED:
                    _FIRST_TRADE_EXECUTED = True
                    logger.info("")
                    logger.info(LOG_SEPARATOR)
                    logger.info("🚨 FIRST LIVE TRADE EXECUTED 🚨")
                    logger.info(LOG_SEPARATOR)
                    logger.info(f"   Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
                    logger.info(f"   Symbol: {symbol}")
                    logger.info(f"   Size: {order_size} ({size_label})")
                    logger.info(f"   Account: {account_label}")
                    logger.info(f"   Side: {side.upper()}")
                    logger.info(f"   Exchange: Alpaca (Stocks)")
                    logger.info("")
                    logger.info("   This confirms live trading is operational.")
                    logger.info("   All subsequent trades will be logged normally.")
                    logger.info(LOG_SEPARATOR)
                    logger.info("")

            logger.info(LOG_SEPARATOR)
            logger.info(f"✅ TRADE CONFIRMATION - {account_label}")
            logger.info(LOG_SEPARATOR)
            logger.info(f"   Exchange: Alpaca (Stocks)")
            logger.info(f"   Order Type: {side.upper()}")
            logger.info(f"   Symbol: {symbol}")
            logger.info(f"   Size: {order_size} ({size_label})")
            order_any = cast(Any, order)
            logger.info(f"   Order ID: {getattr(order_any, 'id', 'N/A')}")
            logger.info(f"   Account: {account_label}")
            logger.info(f"   Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
            logger.info(LOG_SEPARATOR)

            if _root_logger.handlers:
                for handler in _root_logger.handlers:
                    handler.flush()

            raw_status = str(getattr(order, 'status', 'submitted')).lower()
            status_map = {
                'new': 'open',
                'accepted': 'open',
                'accepted_for_bidding': 'open',
                'pending_new': 'pending',
                'partially_filled': 'open',
                'filled': 'filled',
                'done_for_day': 'closed',
                'canceled': 'unfilled',
                'cancelled': 'unfilled',
                'rejected': 'error',
                'expired': 'unfilled',
                'replaced': 'open',
                'stopped': 'unfilled',
                'suspended': 'unfilled',
                'submitted': 'open',
            }
            normalized_status = status_map.get(raw_status, 'open')

            return {
                "status": normalized_status,
                "order_id": str(getattr(order_any, 'id', None)) if getattr(order_any, 'id', None) is not None else None,
                "order": order,
                "filled_price": float(getattr(order_any, 'filled_avg_price', 0.0) or 0.0) if getattr(order_any, 'filled_avg_price', None) else None,
                "account": account_label,
            }

        except Exception as e:
            logger.error(f"Alpaca order error: {e}")
            return {"status": "error", "error": str(e)}

    def get_positions(self) -> List[Dict]:
        """Get open positions with normalized field names.

        Alpaca's API already provides avg_entry_price, current_price, and
        market_value, so no additional price fetches are required.
        """
        try:
            if self.api is None:
                return []
            positions = self.api.get_all_positions()
            result = []
            for pos in positions:
                if isinstance(pos, dict):
                    entry_price = float(pos.get('avg_entry_price', 0.0) or 0.0)
                    current_price = float(pos.get('current_price', 0.0) or 0.0)
                    size_usd = float(pos.get('market_value', 0.0) or 0.0)
                    symbol_value = pos.get('symbol', '')
                    qty_value = pos.get('qty', 0.0)
                    unrealized_pl_value = pos.get('unrealized_pl', 0.0)
                else:
                    entry_price = float(getattr(pos, 'avg_entry_price', 0.0) or 0.0)
                    current_price = float(getattr(pos, 'current_price', 0.0) or 0.0)
                    size_usd = float(getattr(pos, 'market_value', 0.0) or 0.0)
                    symbol_value = getattr(pos, 'symbol', '')
                    qty_value = getattr(pos, 'qty', 0.0)
                    unrealized_pl_value = getattr(pos, 'unrealized_pl', 0.0)
                result.append({
                    'symbol': symbol_value,
                    'quantity': float(qty_value or 0.0),
                    'entry_price': entry_price,
                    'current_price': current_price,
                    'size_usd': size_usd,
                    'unrealized_pl': float(unrealized_pl_value or 0.0),
                })
            return result
        except Exception as e:
            logger.error(f"Error fetching positions: {e}")
            return []

    def get_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        count: int = 200,
        *,
        limit: Optional[int] = None,
    ) -> List[Dict]:
        """Get candle data with retry logic for rate limiting"""
        # Import Alpaca SDK dependencies (method-level import to avoid import errors when SDK not installed)
        try:
            from alpaca.data.historical import StockHistoricalDataClient
            from alpaca.data.requests import StockBarsRequest
            from alpaca.data.timeframe import TimeFrame
            from datetime import datetime, timedelta
        except ImportError:
            logging.error("Alpaca SDK not installed. Run: pip install alpaca-py")
            return []

        if limit is not None:
            count = int(limit)

        # Use the credentials selected by connect().  Reading only the platform
        # environment variables here silently broke market data for user Alpaca
        # accounts even when their trading client was connected correctly.
        api_key = self._api_key
        api_secret = self._api_secret

        if not api_key or not api_secret:
            logging.error(
                "Alpaca API credentials not configured for %s",
                self.account_identifier,
            )
            return []

        data_client = StockHistoricalDataClient(api_key, api_secret)

        # Timeframe mapping (constant for all retries)
        timeframe_map = {
            "1m": TimeFrame.Minute,
            "5m": TimeFrame(5, TimeFrame.Minute),
            "15m": TimeFrame(15, TimeFrame.Minute),
            "1h": TimeFrame.Hour,
            "1d": TimeFrame.Day
        }
        tf = timeframe_map.get(timeframe, TimeFrame(5, TimeFrame.Minute))

        # Retry loop for API call (1-based indexing for clearer log messages)
        for attempt in range(1, RATE_LIMIT_MAX_RETRIES + 1):
            try:
                request_params = StockBarsRequest(
                    symbol_or_symbols=symbol,
                    timeframe=tf,
                    start=datetime.now() - timedelta(days=7)
                )

                bars = data_client.get_stock_bars(request_params)

                candles = []
                for bar in bars[symbol]:
                    candles.append({
                        'time': bar.timestamp,
                        'open': float(bar.open),
                        'high': float(bar.high),
                        'low': float(bar.low),
                        'close': float(bar.close),
                        'volume': float(bar.volume)
                    })

                return candles[-count:] if len(candles) > count else candles

            except Exception as e:
                error_str = str(e).lower()

                # CRITICAL FIX (Jan 13, 2026): Use centralized error detection function
                # Alpaca returns various error messages for invalid/delisted stocks:
                # - "invalid symbol", "symbol not found", "asset not found"
                # - "No key SYMBOL was found" (common for delisted stocks)
                # These should not trigger retries or count toward rate limit errors
                is_invalid_symbol = _is_invalid_product_error(str(e))

                # Log invalid symbols at debug level (not error) since it's expected
                if is_invalid_symbol:
                    logging.debug(f"⚠️  Invalid/delisted stock symbol: {symbol} - skipping")
                    return []  # Return empty to signal "no data" without counting as error

                # Distinguish between 429 (rate limit) and 403 (too many errors / temporary ban)
                is_403_forbidden = '403' in error_str or 'forbidden' in error_str or 'too many errors' in error_str
                is_429_rate_limit = '429' in error_str or 'rate limit' in error_str or 'too many requests' in error_str
                is_rate_limited = is_403_forbidden or is_429_rate_limit

                if is_rate_limited and attempt < RATE_LIMIT_MAX_RETRIES:
                    # Different handling for 403 vs 429
                    if is_403_forbidden:
                        # 403 errors: Use fixed delay with jitter (API key temporarily blocked)
                        delay = FORBIDDEN_BASE_DELAY + random.uniform(0, FORBIDDEN_JITTER_MAX)
                        logging.warning(f"⚠️  Alpaca rate limit (403 Forbidden): API key temporarily blocked for {symbol}")
                        logging.warning(f"   Waiting {delay:.1f}s before retry {attempt}/{RATE_LIMIT_MAX_RETRIES}...")
                    else:
                        # 429 errors: Use exponential backoff with jitter (prevent thundering herd)
                        base_delay = RATE_LIMIT_BASE_DELAY * (2 ** (attempt - 1))
                        jitter = random.uniform(0, base_delay * 0.3)  # 30% jitter
                        delay = base_delay + jitter
                        logging.warning(f"⚠️  Alpaca rate limit (429): Too many requests for {symbol}")
                        logging.warning(f"   Waiting {delay:.1f}s before retry {attempt}/{RATE_LIMIT_MAX_RETRIES}...")

                    time.sleep(delay)
                    continue
                else:
                    # Not rate limited or max retries reached
                    if is_rate_limited:
                        # Rate limit persisted after retries - log at WARNING level
                        logging.warning(f"⚠️  Alpaca rate limit exceeded for {symbol} after {RATE_LIMIT_MAX_RETRIES} retries")
                    else:
                        # Non-rate-limit error - log at ERROR level
                        logging.error(f"Error fetching candles for {symbol}: {e}")
                    return []

        return []

    def supports_asset_class(self, asset_class: str) -> bool:
        """Alpaca supports US equities and exchange-traded funds."""
        return asset_class.lower() in {
            "stock",
            "stocks",
            "equity",
            "equities",
            "etf",
            "etfs",
        }

    def get_all_products(self) -> list:
        """
        Get list of tradeable stock symbols from Alpaca.
        Note: Alpaca is for stocks, not crypto. Returns popular stock symbols.

        Returns:
            List of stock symbols (e.g., ['AAPL', 'MSFT', 'GOOGL', ...])
        """
        try:
            if not self.api:
                logging.warning("⚠️  Alpaca not connected, cannot fetch products")
                return []

            # Get all active assets from Alpaca
            from alpaca.trading.requests import GetAssetsRequest
            from alpaca.trading.enums import AssetClass, AssetStatus

            request = GetAssetsRequest(
                status=AssetStatus.ACTIVE,
                asset_class=AssetClass.US_EQUITY
            )

            assets = self.api.get_all_assets(request)

            # Extract tradeable symbols
            symbols = []
            for asset in assets:
                tradable = getattr(asset, 'tradable', False)
                status = getattr(asset, 'status', None)
                symbol_value = getattr(asset, 'symbol', None)
                if tradable and status == AssetStatus.ACTIVE and symbol_value:
                    symbols.append(symbol_value)

            logging.info(f"📊 Alpaca: Found {len(symbols)} tradeable stock symbols")
            return symbols

        except ImportError:
            logging.warning("⚠️  Alpaca SDK not available")
            return []
        except Exception as e:
            logging.warning(f"⚠️  Error fetching Alpaca products: {e}")
            # Return a fallback list of popular stocks
            fallback_stocks = [
                'AAPL', 'MSFT', 'GOOGL', 'AMZN', 'TSLA', 'META', 'NVDA', 'JPM',
                'V', 'WMT', 'MA', 'DIS', 'NFLX', 'ADBE', 'PYPL', 'INTC',
                'CSCO', 'PFE', 'KO', 'NKE', 'BAC', 'XOM', 'T', 'VZ'
            ]
            logging.info(f"📊 Alpaca: Using fallback list of {len(fallback_stocks)} stock symbols")
            return fallback_stocks

    def get_available_markets(self) -> List[str]:
        """Return tradeable markets for this Alpaca broker instance.

        Delegates to ``get_all_products()`` and provides a minimal fallback so
        heartbeat execution is never blocked by market discovery failures.
        """
        try:
            markets = self.get_all_products()
            if markets:
                return markets
        except Exception as exc:
            logging.warning("[HeartbeatTrade] Alpaca market discovery failed: %s", exc)
        return ['AAPL', 'MSFT', 'GOOGL', 'AMZN', 'TSLA']


class BinanceBroker(BaseBroker):
    """
    Binance Exchange integration for cryptocurrency spot trading.

    Features:
    - Spot trading (USDT pairs)
    - Market and limit orders
    - Real-time account balance
    - Historical candle data (OHLCV)

    Documentation: https://python-binance.readthedocs.io/
    """

    def __init__(self, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        super().__init__(BrokerType.BINANCE, account_type=account_type, user_id=user_id)
        self.client = None

        # Initialize position tracker for profit-based exits
        # 🔒 CAPITAL PROTECTION: Position tracker is MANDATORY - no silent fallback
        try:
            try:
                from bot.position_tracker import PositionTracker
            except ImportError:
                from position_tracker import PositionTracker  # type: ignore[import]
            self.position_tracker = PositionTracker(storage_file="data/positions.json")
            logger.info("✅ Position tracker initialized for profit-based exits")
        except Exception as e:
            logger.error(f"❌ CAPITAL PROTECTION: Position tracker initialization FAILED: {e}")
            logger.error("❌ Position tracker is MANDATORY for capital protection - cannot proceed")
            raise RuntimeError(f"MANDATORY position_tracker initialization failed: {e}")

    def connect(self) -> bool:
        """
        Connect to Binance API with retry logic.

        Requires environment variables:
        - BINANCE_API_KEY: Your Binance API key
        - BINANCE_API_SECRET: Your Binance API secret
        - BINANCE_USE_TESTNET: 'true' for testnet, 'false' for live (optional, default: false)

        Returns:
            bool: True if connected successfully
        """
        enable_binance = os.getenv("ENABLE_BINANCE", "true").lower() in ("1", "true", "yes", "on")
        if not enable_binance:
            logger.warning(
                "⚠️  Binance disabled (ENABLE_BINANCE=false) — skipping connection for %s",
                getattr(self, "account_identifier", "PLATFORM"),
            )
            return False
        if self.account_type == AccountType.PLATFORM:
            try:
                from bot.multi_account_broker_manager import get_broker_manager
            except ImportError:
                from multi_account_broker_manager import get_broker_manager  # type: ignore[import]
            manager = get_broker_manager()
            manager.register_broker("binance", self)
            assert len(get_broker_manager().platform_brokers) > 0, "FATAL: No brokers registered"
        try:
            from binance.client import Client
            import time

            api_key = os.getenv("BINANCE_API_KEY", "").strip()
            api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
            use_testnet = os.getenv("BINANCE_USE_TESTNET", "false").lower() in ["true", "1", "yes"]

            if not api_key or not api_secret:
                # Partial credentials are more likely a misconfiguration — warn at WARNING level
                if api_key and not api_secret:
                    logging.warning("⚠️  Binance BINANCE_API_KEY is set but BINANCE_API_SECRET is missing — skipping Binance")
                elif api_secret and not api_key:
                    logging.warning("⚠️  Binance BINANCE_API_SECRET is set but BINANCE_API_KEY is missing — skipping Binance")
                else:
                    logging.info("ℹ️  Binance credentials not configured (optional broker — skipping)")
                return False

            # Initialize Binance client
            if use_testnet:
                # Testnet base URL
                self.client = Client(api_key, api_secret, testnet=True)
            else:
                self.client = Client(api_key, api_secret)

            # Test connection by fetching account status with retry logic
            # Increased max attempts for 403 "too many errors" which indicates temporary API key blocking
            # Note: 403 differs from 429 (rate limiting) - it means the API key was temporarily blocked
            max_attempts = 5
            base_delay = 5.0  # Increased from 2.0 to allow API key blocks to reset

            for attempt in range(1, max_attempts + 1):
                try:
                    if attempt > 1:
                        # Add delay before retry with exponential backoff
                        # For 403 errors, we need longer delays: 5s, 10s, 20s, 40s (attempts 2-5)
                        delay = base_delay * (2 ** (attempt - 2))
                        logging.info(f"🔄 Retrying Binance connection in {delay}s (attempt {attempt}/{max_attempts})...")
                        time.sleep(delay)

                    account = self.client.get_account()

                    if account:
                        self.connected = True

                        if attempt > 1:
                            logging.info(f"✅ Connected to Binance API (succeeded on attempt {attempt})")

                        env_type = "🧪 TESTNET" if use_testnet else "🔴 LIVE"
                        logging.info("=" * 70)
                        logging.info(f"✅ BINANCE CONNECTED ({env_type})")
                        logging.info("=" * 70)

                        # Log account trading status
                        can_trade = account.get('canTrade', False)
                        logging.info(f"   Trading Enabled: {'✅' if can_trade else '❌'}")

                        # Log USDT balance
                        for balance in account.get('balances', []):
                            if balance['asset'] == 'USDT':
                                usdt_balance = float(balance['free'])
                                logging.info(f"   USDT Balance: ${usdt_balance:.2f}")
                                break

                        logging.info("=" * 70)
                        return True
                    else:
                        if attempt < max_attempts:
                            logging.warning(f"⚠️  Binance connection attempt {attempt}/{max_attempts} failed (retryable): No account data returned")
                            continue
                        else:
                            logging.warning("⚠️  Binance connection test failed: No account data returned")
                            return False

                except Exception as e:
                    error_msg = str(e)

                    # Check if error is retryable (rate limiting, network issues, 403 errors, etc.)
                    # CRITICAL: Include 403, forbidden, and "too many errors" as retryable
                    # These indicate API key blocking and need longer cooldown periods
                    is_retryable = any(keyword in error_msg.lower() for keyword in [
                        'timeout', 'connection', 'network', 'rate limit',
                        'too many requests', 'service unavailable',
                        '503', '504', '429', '403', 'forbidden',
                        'too many errors', 'temporary', 'try again'
                    ])

                    if is_retryable and attempt < max_attempts:
                        logging.warning(f"⚠️  Binance connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                        continue
                    else:
                        # Handle authentication errors gracefully
                        error_str = error_msg.lower()
                        if 'api' in error_str and ('key' in error_str or 'signature' in error_str or 'authentication' in error_str):
                            logging.warning("⚠️  Binance authentication failed - invalid or expired API credentials")
                            logging.warning("   Please check your BINANCE_API_KEY and BINANCE_API_SECRET")
                        elif 'connection' in error_str or 'network' in error_str or 'timeout' in error_str:
                            logging.warning("⚠️  Binance connection failed - network issue or API unavailable")
                        else:
                            logging.warning(f"⚠️  Binance connection failed: {e}")
                        return False

            # Should never reach here, but just in case
            logging.error("❌ Failed to connect to Binance after maximum retry attempts")
            return False

        except ImportError as e:
            # SDK not installed or import failed
            logging.error("❌ Binance connection failed: SDK import error")
            logging.error(f"   ImportError: {e}")
            logging.error("   The Binance SDK (python-binance) failed to import")
            logging.error("")
            logging.error("   📋 Troubleshooting steps:")
            logging.error("      1. Verify python-binance is in requirements.txt")
            logging.error("      2. Check deployment logs for package installation errors")
            logging.error("      3. Try manual install: pip install python-binance")
            logging.error("      4. Check for dependency conflicts with: pip check")
            return False

    def get_account_balance(self, verbose: bool = True) -> float:
        """
        Get USDT balance available for trading.

        Args:
            verbose: If True, logs detailed balance breakdown (default: True)

        Returns:
            float: Available USDT balance
        """
        try:
            if not self.client:
                return 0.0

            # Get account balances
            account = self.client.get_account()

            # Find USDT balance
            for balance in account.get('balances', []):
                if balance['asset'] == 'USDT':
                    available = float(balance.get('free', 0))
                    if verbose:
                        binance_raw = {
                            "usd": 0.0,
                            "usdt": available,
                            "trading_balance": available,
                            "usd_held": 0.0,
                            "usdt_held": 0.0,
                            "total_held": 0.0,
                            "total_funds": available,
                        }
                        _log_balance_snapshot(
                            account_label=f"binance:{getattr(self, 'account_identifier', 'PLATFORM')}",
                            source="binance.get_account",
                            usd_available=0.0,
                            secondary_available=available,
                            secondary_label="USDT",
                            usd_held=0.0,
                            secondary_held=0.0,
                            raw_balances=binance_raw,
                            emit_info=True,
                            emit_critical=True,
                        )
                    else:
                        logging.debug(f"Binance USDT Balance: ${available:.2f}")
                    return available

            # No USDT found
            if verbose:
                logging.warning("⚠️  No USDT balance found in Binance account")
            return 0.0

        except Exception as e:
            logging.error(f"Error fetching Binance balance: {e}")
            return 0.0

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False,
    ) -> Dict:
        """
        Place market order on Binance.

        Args:
            symbol: Trading pair (e.g., 'BTC-USD' or 'BTCUSDT')
            side: 'buy' or 'sell'
            quantity: Order size in USDT (for buys) or base currency (for sells)

        Returns:
            dict: Order result with status, order_id, etc.
        """
        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            return _auth_block

        try:
            # 🔒 LAYER 1: BROKER ISOLATION CHECK
            _iso = _check_broker_isolation(self.broker_type, side)
            if _iso is not None:
                return _iso

            if not self.client:
                return {"status": "error", "error": "Not connected to Binance"}

            # Convert symbol format (BTC-USD -> BTCUSDT)
            binance_symbol = symbol.replace('-USD', 'USDT').replace('-', '')

            # Binance uses uppercase for side
            binance_side = side.upper()

            # Place market order
            # Note: Binance requires 'quantity' parameter for market orders
            # For buy orders, you may want to use quoteOrderQty instead
            if binance_side == 'BUY':
                # Use quoteOrderQty for buy orders (spend X USDT)
                order = self.client.order_market_buy(
                    symbol=binance_symbol,
                    quoteOrderQty=quantity
                )
            else:
                # Use quantity for sell orders (sell X crypto)
                order = self.client.order_market_sell(
                    symbol=binance_symbol,
                    quantity=quantity
                )

            if order:
                order_id = order.get('orderId')
                status = order.get('status', 'UNKNOWN')
                filled_qty = float(order.get('executedQty', 0))

                logging.info(f"✅ Binance order placed: {binance_side} {binance_symbol}")
                logging.info(f"   Order ID: {order_id}")
                logging.info(f"   Status: {status}")
                logging.info(f"   Filled: {filled_qty}")

                return {
                    "status": "filled" if status == "FILLED" else "unfilled",
                    "order_id": str(order_id),
                    "symbol": binance_symbol,
                    "side": binance_side.lower(),
                    "quantity": quantity,
                    "filled_quantity": filled_qty
                }

            logging.error("❌ Binance order failed: No order data returned")
            return {"status": "error", "error": "No order data"}

        except Exception as e:
            logging.error(f"Binance order error: {e}")
            return {"status": "error", "error": str(e)}

    def get_positions(self) -> List[Dict]:
        """
        Get open positions (non-zero balances) enriched with current prices.

        Batch-fetches all prices in a single get_all_tickers() call to avoid
        N individual price requests.

        Returns:
            list: List of position dicts with symbol, quantity, currency,
                  current_price, and size_usd.
        """
        try:
            if not self.client:
                return []

            # Get account balances
            account = self.client.get_account()

            # Build raw list of non-zero, non-USDT holdings
            raw_holdings = []
            for balance in account.get('balances', []):
                asset = balance['asset']
                available = float(balance.get('free', 0))
                if asset != 'USDT' and available > 0:
                    binance_symbol = f'{asset}USDT'
                    raw_holdings.append((asset, available, binance_symbol))

            if not raw_holdings:
                return []

            # Batch-fetch prices for all holdings in one call
            batch_prices: Dict[str, float] = {}
            try:
                all_tickers = self.client.get_all_tickers()
                for ticker in all_tickers:
                    sym = ticker.get('symbol', '')
                    try:
                        batch_prices[sym] = float(ticker.get('price', 0))
                    except (ValueError, TypeError):
                        pass
            except Exception as _ticker_err:
                logger.warning(f"Binance batch ticker fetch failed: {_ticker_err}")

            positions = []
            for asset, available, binance_symbol in raw_holdings:
                current_price = batch_prices.get(binance_symbol, 0.0)
                size_usd = available * current_price if current_price > 0 else 0.0
                positions.append({
                    'symbol': f'{asset}-USD',
                    'quantity': available,
                    'currency': asset,
                    'current_price': current_price,
                    'size_usd': size_usd,
                })

            return positions

        except Exception as e:
            logger.error(f"Error fetching Binance positions: {e}")
            return []

    def get_bulk_entry_prices(self, symbols: List[str]) -> Dict[str, float]:
        """
        Bulk fetch entry prices from Binance trade history for multiple symbols.

        Fetches my_trades for each symbol and computes VWAP of BUY trades.
        More efficient than individual calls when adopting many positions.

        Args:
            symbols: Standard-format symbols (e.g., ['BTC-USD', 'ETH-USD'])

        Returns:
            Dict mapping symbol -> VWAP entry price.
        """
        if not self.client or not symbols:
            return {}

        entry_prices: Dict[str, float] = {}
        logger.info(f"   📋 Bulk-fetching entry prices for {len(symbols)} symbols from Binance trade history...")

        for symbol in symbols:
            binance_symbol = symbol.replace('-USD', 'USDT').replace('-', '')
            try:
                trades = self.client.get_my_trades(symbol=binance_symbol, limit=500)
                buy_fills = []
                for trade in trades:
                    if trade.get('isBuyer', False):
                        try:
                            price = float(trade.get('price', 0))
                            qty = float(trade.get('qty', 0))
                            if price > 0 and qty > 0:
                                buy_fills.append((price, qty))
                        except (ValueError, TypeError):
                            pass
                if buy_fills:
                    total_qty = sum(q for _, q in buy_fills)
                    if total_qty > 0:
                        vwap = sum(p * q for p, q in buy_fills) / total_qty
                        entry_prices[symbol] = vwap
                        logger.debug(f"   {symbol}: VWAP entry ${vwap:.4f} ({len(buy_fills)} fill(s))")
            except Exception as _e:
                logger.debug(f"   Could not fetch Binance trades for {symbol}: {_e}")

        found = len(entry_prices)
        missing = len(symbols) - found
        logger.info(
            f"   ✅ Bulk entry prices: {found}/{len(symbols)} found"
            + (f", {missing} not found in trade history" if missing else "")
        )
        return entry_prices

    def get_candles(self, symbol: str, timeframe: str, count: int) -> List[Dict]:
        """
        Get historical candle data from Binance.

        Args:
            symbol: Trading pair (e.g., 'BTC-USD' or 'BTCUSDT')
            timeframe: Candle interval ('1m', '5m', '15m', '1h', '1d', etc.)
            count: Number of candles to fetch (max 1000)

        Returns:
            list: List of candle dicts with OHLCV data
        """
        try:
            if not self.client:
                return []

            # Convert symbol format
            binance_symbol = symbol.replace('-USD', 'USDT').replace('-', '')

            # Map timeframe to Binance interval
            # Binance uses: 1m, 3m, 5m, 15m, 30m, 1h, 2h, 4h, 6h, 8h, 12h, 1d, 3d, 1w, 1M
            interval_map = {
                "1m": "1m",
                "5m": "5m",
                "15m": "15m",
                "1h": "1h",
                "4h": "4h",
                "1d": "1d"
            }

            binance_interval = interval_map.get(timeframe.lower(), "5m")

            # Fetch klines (candles)
            klines = self.client.get_klines(
                symbol=binance_symbol,
                interval=binance_interval,
                limit=min(count, 1000)  # Binance max is 1000
            )

            candles = []
            for kline in klines:
                # Binance kline format: [timestamp, open, high, low, close, volume, ...]
                candles.append({
                    'time': int(kline[0]),
                    'open': float(kline[1]),
                    'high': float(kline[2]),
                    'low': float(kline[3]),
                    'close': float(kline[4]),
                    'volume': float(kline[5])
                })

            return candles

        except Exception as e:
            logging.error(f"Error fetching Binance candles: {e}")
            return []

    def supports_asset_class(self, asset_class: str) -> bool:
        """Binance supports crypto spot trading"""
        return asset_class.lower() in ["crypto", "cryptocurrency"]

    def get_all_products(self) -> list:
        """
        Get list of all tradeable cryptocurrency pairs from Binance.

        Returns:
            List of trading pairs (e.g., ['BTCUSDT', 'ETHUSDT', ...])
        """
        try:
            if not self.client:
                logging.warning("⚠️  Binance not connected, cannot fetch products")
                return []

            # Get all exchange info (includes all trading pairs)
            exchange_info = self.client.get_exchange_info()

            # Extract symbols that are trading (status = 'TRADING')
            symbols = []
            for symbol_info in exchange_info.get('symbols', []):
                if symbol_info.get('status') == 'TRADING':
                    # Filter for USDT pairs (most common for crypto trading)
                    symbol = symbol_info.get('symbol', '')
                    if symbol.endswith('USDT'):
                        symbols.append(symbol)

            logging.info(f"📊 Binance: Found {len(symbols)} tradeable USDT pairs")
            return symbols

        except Exception as e:
            logging.warning(f"⚠️  Error fetching Binance products: {e}")
            # Return a fallback list of popular crypto pairs
            fallback_pairs = [
                'BTCUSDT', 'ETHUSDT', 'BNBUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT',
                'DOGEUSDT', 'MATICUSDT', 'DOTUSDT', 'LINKUSDT', 'UNIUSDT', 'AVAXUSDT',
                'ATOMUSDT', 'LTCUSDT', 'NEARUSDT', 'ALGOUSDT', 'XLMUSDT', 'HBARUSDT'
            ]
            logging.info(f"📊 Binance: Using fallback list of {len(fallback_pairs)} crypto pairs")
            return fallback_pairs

    def get_available_markets(self) -> List[str]:
        """Return tradeable markets for this Binance broker instance.

        Delegates to ``get_all_products()`` and provides a minimal fallback so
        heartbeat execution is never blocked by market discovery failures.
        """
        try:
            markets = self.get_all_products()
            if markets:
                return markets
        except Exception as exc:
            logging.warning("[HeartbeatTrade] Binance market discovery failed: %s", exc)
        return ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT']


def _is_local_kraken_read_contention(error: BaseException) -> bool:
    """Return whether *error* proves process-local Kraken read-lock contention."""
    normalized = str(error or "").strip().lower()
    return any(
        token in normalized
        for token in (
            "kraken read lock busy",
            "krakenreadlockbusy",
            "local_read_lock_timeout",
        )
    )


class KrakenIncompleteValuation(RuntimeError):
    """Authenticated balance exists, but total equity is not yet provable."""


def _kraken_connection_lifecycle(connect: Callable[..., bool]) -> Callable[..., bool]:
    """Serialize native Kraken handshakes and discard failed connection state."""
    @functools.wraps(connect)
    def guarded(self: "KrakenBroker") -> bool:
        with self._connect_lock:
            has_transport = self.api is not None or (
                self._gateway_only_mode and bool(self._gateway_url)
            )
            startup_connected = (
                _KRAKEN_STARTUP_FSM.is_connected
                if self.account_type == AccountType.PLATFORM else self._connection_already_complete
            )
            if self.connected and startup_connected and has_transport:
                return True
            self._discard_connection_clients()
            self._connection_stage = "credentials"
            self.last_connection_error = ""
            succeeded = False
            try:
                succeeded = connect(self) is True and self.connected is True
                if succeeded and not (
                    self.api is not None
                    or (self._gateway_only_mode and bool(self._gateway_url))
                ):
                    succeeded = False
                    self.last_connection_error = "AUTHENTICATED_TRANSPORT_MISSING"
                if succeeded:
                    self._connection_generation += 1
                    self._connection_stage = "connected"
                    self._connection_already_complete = True
                    self._is_available = True
                    self._balance_fetch_errors = 0
                    self.kraken_health = "OK"
                    self.last_connection_error = ""
                return succeeded
            except Exception:
                self.last_connection_error = "CONNECTION_INITIALIZATION_FAILED"
                logger.error("KRAKEN_INITIALIZATION_FAILED stage=%s", self._connection_stage)
                return False
            finally:
                if not succeeded:
                    failed_stage = self._connection_stage
                    self._discard_connection_clients()
                    if self.account_type == AccountType.PLATFORM:
                        _KRAKEN_STARTUP_FSM.mark_failed()
                    reason = _kraken_canonical_auth_reason_from_str(self.last_connection_error)
                    if self.last_connection_error in {
                        "CREDENTIAL_PAIR_MISSING_OR_INCOMPLETE", "INVALID_SECRET_ENCODING",
                        "AUTHENTICATED_TRANSPORT_MISSING", "CONNECTION_INITIALIZATION_FAILED",
                    }:
                        reason = self.last_connection_error
                    logger.error(
                        "KRAKEN_INITIALIZATION_BLOCKED stage=%s reason=%s "
                        "account_role=%s authenticated=false collector_eligible=false",
                        failed_stage, reason or "CHECK_CONNECTION_STAGE_AND_CONFIGURATION",
                        "platform" if self.account_type == AccountType.PLATFORM else "customer",
                    )

    return guarded


class KrakenBroker(BaseBroker):
    """
    Kraken Pro Exchange integration for cryptocurrency spot trading.

    Features:
    - Spot trading (USD/USDT pairs)
    - Market and limit orders
    - Real-time account balance
    - Historical candle data (OHLCV)

    Documentation: https://docs.kraken.com/rest/
    Python wrapper: https://github.com/veox/python3-krakenex
    """

    brokerage_surface = "kraken_spot_futures"
    equity_brokerage_surface = "kraken_securities"
    equity_api_available = False

    # HTTP timeout for Kraken API calls (in seconds)
    # This prevents indefinite hanging if the API is slow or unresponsive
    # 12 seconds is sufficient as Kraken normally responds in 1-5 seconds
    API_TIMEOUT_SECONDS = 12

    # Class-level flag to track if detailed permission error instructions have been logged
    # This prevents spamming the logs with duplicate permission error messages
    # The detailed instructions are logged ONCE GLOBALLY (not once per account)
    # because the fix instructions are the same for all accounts
    # Thread-safe: uses lock for concurrent access protection
    _permission_error_details_logged = False
    _permission_errors_lock = threading.Lock()

    # Class-level set to track accounts that have had permission errors
    # This prevents retrying connections for accounts with permission errors
    # Permission errors require user action (fixing API key permissions) and cannot
    # be resolved by retrying. Thread-safe: uses same lock as _permission_error_details_logged
    _permission_failed_accounts = set()

    # ── Live-instance registry (weakrefs) ─────────────────────────────────────
    # Used by _on_kraken_nonce_quarantine() and clear_kraken_broker_quarantine()
    # to update per-instance quarantine state on all live KrakenBroker objects
    # without requiring a shared dict or a global reference.
    _live_instances: "ClassVar[List[weakref.ref]]" = []
    _instances_lock: "ClassVar[threading.Lock]" = threading.Lock()
    _FIAT_ASSETS = {"USD", "USDT", "USDC", "EUR"}

    @classmethod
    def _register_instance(cls, instance: "KrakenBroker") -> None:
        """Register a new instance and prune stale weakrefs."""
        import weakref as _wr
        with cls._instances_lock:
            # Prune dead refs before appending so the list never grows unboundedly.
            cls._live_instances = [r for r in cls._live_instances if r() is not None]
            cls._live_instances.append(_wr.ref(instance))

    @classmethod
    def _iter_live(cls) -> "List[KrakenBroker]":
        """Return a snapshot list of all currently alive KrakenBroker instances."""
        with cls._instances_lock:
            live = [r() for r in cls._live_instances]
        return [b for b in live if b is not None]

    def __init__(self, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        """
        Initialize Kraken broker with account type support.

        Args:
            account_type: PLATFORM for Nija system account, USER for individual user accounts
            user_id: User ID for USER account_type (e.g., 'daivon_frazier')

        Raises:
            ValueError: If account_type is USER but user_id is not provided
        """
        super().__init__(BrokerType.KRAKEN, account_type=account_type, user_id=user_id)

        # Register this instance in the class-level live-instance registry so
        # quarantine callbacks can reach every KrakenBroker in the process.
        KrakenBroker._register_instance(self)

        # Validate that USER account_type has user_id
        if account_type == AccountType.USER and not user_id:
            raise ValueError("USER account_type requires user_id parameter")

        self.api = None
        self.kraken_api = None
        self._connect_lock = threading.RLock()
        self._connection_generation = 0
        self._connection_stage = "not_started"
        self._initializing_api = None

        # Balance tracking for fail-closed behavior (Fix 3)
        # When balance fetch fails, preserve last known balance instead of returning 0
        self._last_known_balance = None  # Last successful balance fetch
        self._balance_last_updated = None  # Timestamp of last successful balance fetch (Jan 24, 2026)
        # v430: preserve the authenticated spendable quote-cash component
        # separately from total account value.  Order preflight may reuse only
        # this value while it remains inside the existing Kraken balance TTL.
        self._last_known_available_cash: Optional[float] = None
        self._available_cash_last_updated: Optional[float] = None
        self._balance_fetch_errors = 0   # Count of consecutive errors
        self._is_available = True        # Broker availability flag
        # Fraction of non-USD Kraken assets successfully priced in the most
        # recent compute_total_usd_balance() pass.  Used by the capital
        # confidence scorer (Stage 4 of the deterministic pipeline).
        self._last_pricing_coverage_pct: float = 1.0

        # FIX 2: EXIT-ONLY mode when balance is below minimum (Jan 20, 2026)
        # Allows emergency sells even when account is too small for new entries
        self.exit_only_mode = False

        # FIX #2: Balance cache and health status for Kraken
        # Cache balance after successful fetch and track health
        self.balance_cache = {}  # Structure: {"kraken": balance_value}
        self.kraken_health = "UNKNOWN"  # Status: "OK", "ERROR", or "UNKNOWN"

        # CRITICAL FIX (Jan 17, 2026): Monotonic nonce with API call serialization
        #
        # Nonce tracking for guaranteeing strict monotonic increase
        # This prevents "Invalid nonce" errors from rapid consecutive requests
        #
        # Research findings from Kraken API documentation and testing:
        # - Kraken REMEMBERS the last nonce it saw for each API key (persists 60+ seconds)
        # - Kraken expects nonces to be NEAR CURRENT TIME (not far in the future)
        # - The strict monotonic counter prevents collisions even with current time
        # - Nonces should be based on current UNIX timestamp (Kraken's best practice)
        #
        # Why 0-5 seconds is CORRECT:
        # - Aligns with Kraken's expectations (nonces near current time)
        # - Strict monotonic counter prevents all collisions within a session
        # - Small jitter (0-5s) prevents multi-instance collisions
        # - Error recovery uses 60-second immediate jump when nonce errors occur
        #
        # Why 10-20 seconds FAILS:
        # - Nonces too far in the future may exceed Kraken's acceptable window
        # - Causes "Invalid nonce" errors on first connection attempt
        # - Each retry wastes 30-60 seconds before eventual success
        #
        # Why very large offsets (180-240s) FAIL:
        # - Definitely exceeds Kraken's acceptable forward time window
        # - Kraken rejects nonces too far in the future
        #
        # Session Restart Handling:
        # - The strict monotonic counter already handles rapid restarts
        # - If current time hasn't advanced enough, counter increments by 1
        # - This guarantees each nonce is unique and increasing
        # - No large forward offset needed for restart protection
        #
        # Set identifier for logging (must be set BEFORE nonce initialization)
        if account_type == AccountType.PLATFORM:
            self.account_identifier = "PLATFORM"
        else:
            self.account_identifier = f"USER:{user_id}" if user_id else "USER:unknown"

        # ONE global source of nonces for all accounts and threads — no per-instance setup needed.
        logger.debug(f"   ✅ Using GLOBAL KrakenNonceManager for {self.account_identifier}")

        # Instance-level reference to the shared nonce manager singleton.
        # Populated during connect() from get_global_nonce_manager().
        # For USER accounts this points to the UserNonceManager instead.
        self.nonce_manager = None
        self._kraken_private_call_nonce = None

        # Per-account nonce error / success callables.
        # Populated in connect() to route to the correct nonce manager
        # (PLATFORM → global KrakenNonceManager; USER → UserNonceManager).
        # Default no-ops so callers never need to guard for None.
        self._record_nonce_error: Callable[[], None] = lambda: None
        self._record_nonce_success: Callable[[], None] = lambda: None

        # CRITICAL FIX: API call serialization to prevent simultaneous Kraken calls
        # Problem: Multiple threads can call Kraken API simultaneously, causing nonce collisions
        # Solution: Serialize all private API calls through a lock
        # - This ensures only ONE Kraken private API call happens at a time per account
        # - Public API calls don't need nonces and are not serialized
        # - Lock is per-instance, so PLATFORM and USER accounts can still call in parallel
        self._api_call_lock = threading.Lock()

        # Timestamp of last API call for rate limiting
        # Ensures minimum delay between consecutive Kraken API calls
        # CRITICAL FIX (Jan 18, 2026): Increased from 200ms to 1000ms to prevent nonce errors
        # The short 200ms interval was causing "Invalid nonce" errors when balance was checked
        # immediately after connection test. Kraken's API needs more time between requests.
        #
        # NEW (Jan 23, 2026): Per-category rate limiting with separate entry/exit budgets
        # Track last call time per API category for fine-grained rate control
        self._last_api_call_time = 0.0
        self._min_call_interval = 1.0  # 1000ms (1 second) minimum between calls (fallback)
        self._last_call_by_category = {}  # Per-category call tracking: {category: timestamp}

        # Kraken rate profile configuration
        # Will be set during connect() based on account balance
        self._kraken_rate_mode = None  # KrakenRateMode enum
        self._kraken_rate_profile = None  # Rate profile dict

        # Instance-level product list cache (avoids repeated get_tradable_asset_pairs() calls)
        self._kraken_products_cache: list = []
        self._kraken_products_cache_time: float = 0.0
        self._kraken_products_cache_ttl: float = 4 * 3600  # 4-hour TTL

        # Initialize position tracker for profit-based exits
        # 🔒 CAPITAL PROTECTION: Position tracker is MANDATORY - no silent fallback
        try:
            try:
                from bot.position_tracker import PositionTracker
            except ImportError:
                from position_tracker import PositionTracker  # type: ignore[import]
            self.position_tracker = PositionTracker(storage_file="data/positions.json")
            logger.info("✅ Position tracker initialized for profit-based exits")
        except Exception as e:
            logger.error(f"❌ CAPITAL PROTECTION: Position tracker initialization FAILED: {e}")
            logger.error("❌ Position tracker is MANDATORY for capital protection - cannot proceed")
            raise RuntimeError(f"MANDATORY position_tracker initialization failed: {e}")

        # In-memory permanent cache for entry prices fetched from Kraken trade history.
        # Once fetched successfully the price is not re-fetched until the position
        # changes, eliminating redundant API calls.
        self._entry_price_cache: dict = {}
        self._entry_price_cache_lock = threading.Lock()

        # Bulk entry-price result cache — avoids re-fetching TradesHistory on
        # every adoption cycle when positions haven't changed.
        # Populated by get_bulk_entry_prices(); expires after _BULK_PRICE_CACHE_TTL_SECONDS.
        self._bulk_entry_prices_cache: Dict[str, float] = {}
        self._bulk_entry_prices_cache_time: Optional[float] = None

        # Kraken balance cache TTL — get_account_balance() returns the in-memory
        # value without an API call when the cache is younger than this value.
        self._kraken_balance_cache_ttl: int = _KRAKEN_BALANCE_CACHE_TTL_SECONDS

        # Short-lived price cache for get_current_price().
        # Stores {symbol: {\"price\": float, \"ts\": float}} where ts = time.monotonic().
        # Used as a fallback when a live ticker fetch times out — if the cached
        # price is ≤10 s old it is returned so the scan loop is never blocked.
        self._price_cache: dict = {}
        self._price_cache_lock = threading.Lock()

        # Cache of symbols that returned "EQuery:Unknown asset pair" from the
        # Kraken Ticker API.  These are skipped on subsequent calls so they
        # never block the scan loop or spam the Emergency Resolver.
        self._unknown_pairs_cache: set = set()
        self._unknown_pairs_lock = threading.Lock()

        # CONNECTION STABILITY: Initialize per-broker watchdog and HTTP pool manager
        # Mirrors the CoinbaseBroker pattern so Kraken connections benefit from the
        # same keep-alive / connection-reuse infrastructure.
        if CONNECTION_STABILITY_AVAILABLE:
            _cm_key = f"kraken_{account_type.value}"
            if user_id:
                _cm_key = f"{_cm_key}_{user_id}"
            self._connection_stability_manager = get_connection_stability_manager(_cm_key)
            logger.info("✅ ConnectionStabilityManager attached to KrakenBroker")
        else:
            self._connection_stability_manager = None

        # Guard flag — set to True after the first successful handshake and nonce
        # stabilisation so that subsequent polling / retry calls skip the full
        # connection routine and return immediately.
        # Note: for PLATFORM accounts the guard is the module-level
        # ``_KRAKEN_STARTUP_FSM.is_connected``; this flag is used only by USER
        # accounts which have their own independent connection lifecycles.
        self._connection_already_complete: bool = False
        self._gateway_url: str = os.environ.get("NIJA_KRAKEN_GATEWAY_URL", "").strip()
        self._gateway_only_mode: bool = os.environ.get(
            "NIJA_KRAKEN_GATEWAY_ONLY", "0"
        ).strip().lower() in {"1", "true", "yes", "on"}
        self._hard_stopped: bool = False
        self._hard_stop_reason: str = ""

    def _discard_connection_clients(self) -> None:
        """Invalidate local transport/cache bindings without releasing another owner's lease."""
        self.connected = False
        self._connection_already_complete = False
        old_api, initializing_api = self.api, self._initializing_api
        self.api = None
        self._initializing_api = None
        self.kraken_api = None
        self._session_request = None
        self.nonce_manager = None
        self._kraken_private_call_nonce = None
        self.api_key_id = ""
        self._record_nonce_error = lambda: None
        self._record_nonce_success = lambda: None
        self._has_balance_payload = False
        self._balance_last_updated = None
        self._available_cash_last_updated = None
        self.balance_cache.clear()
        self._entry_price_cache.clear()
        self._bulk_entry_prices_cache.clear()
        self._bulk_entry_prices_cache_time = None
        self._is_available = False
        self.kraken_health = "UNKNOWN"
        clients = [old_api]
        if initializing_api is not old_api:
            clients.append(initializing_api)
        for client in clients:
            close = getattr(getattr(client, "session", None), "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.warning("KRAKEN_CLIENT_CLOSE_FAILED transport_discarded=true")

    def _trigger_hard_stop(self, reason: str) -> None:
        """Fail closed and permanently block Kraken activity for this instance."""
        self._hard_stopped = True
        self._hard_stop_reason = reason
        self.connected = False
        logger.critical("⛔ Kraken HARD STOP (%s): %s", self.account_identifier, reason)

    def _demote_on_writer_authority_failure(self, error: BaseException) -> bool:
        """Demote stale Kraken connectivity when private nonce authority is lost.

        A broker that completed an earlier handshake is not operationally
        connected once the canonical process writer can no longer issue its
        nonces.  Keep the condition retryable (not a permanent hard-stop), but
        make every registry/readiness consumer observe the real disconnected
        state immediately.
        """

        message = str(error or "")
        normalized = message.lower()
        authority_failure = bool(
            "canonical process writer authority unavailable" in normalized
            or "nonce issuance blocked (pid lock not held)" in normalized
            or "writer authority unavailable for kraken nonce lease" in normalized
        )
        if not authority_failure:
            return False

        self.connected = False
        self._connection_already_complete = False
        self._is_available = False
        self.exit_only_mode = True
        self.kraken_health = "ERROR"
        self.last_connection_error = f"WRITER_AUTHORITY_UNAVAILABLE: {message}"
        if getattr(self, "account_type", AccountType.PLATFORM) == AccountType.PLATFORM:
            _KRAKEN_STARTUP_FSM.mark_failed()
        logger.critical(
            "KRAKEN_PRIVATE_RUNTIME_DEMOTED account=%s "
            "reason=writer_authority_unavailable connected=false "
            "execution_eligible=false reconnect_required=true "
            "platform_fsm_connected=false",
            self.account_identifier,
        )
        return True

    def _recover_nonce_authority(self, source: str) -> tuple[bool, str]:
        try:
            try:
                from bot.writer_recovery_epoch_core_v81_patch import (
                    repair_core_thread_once,
                )
            except ImportError:
                from writer_recovery_epoch_core_v81_patch import (  # type: ignore[import]
                    repair_core_thread_once,
                )
        except Exception as exc:
            return False, f"recovery_hook_unavailable:{type(exc).__name__}:{exc}"
        try:
            ok, detail = repair_core_thread_once()
        except Exception as exc:
            return False, f"recovery_exception:{type(exc).__name__}:{exc}"
        logger.warning(
            "KRAKEN_NONCE_AUTHORITY_RECOVERY marker=20260811-kraken-nonce-authority "
            "account=%s source=%s recovered=%s detail=%s",
            self.account_identifier,
            source,
            ok,
            detail,
        )
        return bool(ok), str(detail or "unknown")

    @staticmethod
    def _classify_nonce_authority_failure(authority_error: str, recovery_detail: str) -> str:
        detail = f"{authority_error} {recovery_detail}".lower()
        if any(
            token in detail
            for token in (
                "registration_deadline_exceeded",
                "terminal_startup_failure",
                "shutdown_requested",
            )
        ):
            return "persistent"
        return "transient"

    def _initialize_nonce_manager(self) -> bool:
        """Initialize nonce state only after exact process-writer proof.

        The authority-heartbeat monitor owns its telemetry key and performs an
        immediate startup tick.  Kraken startup must never pre-seed that key or
        set the process heartbeat flag itself: either action can make an
        unowned process look nonce-authorized.  Missing writer proof is a
        retryable, fail-closed broker condition.
        """
        try:
            try:
                from bot.execution_authority_context import (
                    assert_distributed_writer_authority,
                )
            except ImportError:
                from execution_authority_context import (  # type: ignore[import]
                    assert_distributed_writer_authority,
                )

            try:
                assert_distributed_writer_authority()
            except Exception as exc:
                repaired, repair_detail = self._recover_nonce_authority(
                    "kraken_nonce_startup_gate"
                )
                if repaired:
                    assert_distributed_writer_authority()
                else:
                    raise RuntimeError(
                        f"{exc} | recovery={repair_detail}"
                    ) from exc
            try:
                from bot.distributed_nonce_manager import (
                    get_distributed_nonce_manager as _get_dnm,
                )
            except ImportError:
                from distributed_nonce_manager import (  # type: ignore[import]
                    get_distributed_nonce_manager as _get_dnm,
                )

            # Obtaining the singleton performs its own startup-authority check.
            _dnm = _get_dnm()
            logger.info(
                "   ✅ Kraken nonce manager initialized after exact writer proof "
                "(account=%s backend=%s heartbeat_telemetry_mutation=false)",
                self.account_identifier,
                "redis" if _dnm._redis is not None else "file/fcntl",
            )
            return True
        except Exception as exc:
            self.connected = False
            self._connection_already_complete = False
            self.last_connection_error = f"WRITER_AUTHORITY_UNAVAILABLE: {exc}"
            repaired, repair_detail = self._recover_nonce_authority(
                "kraken_nonce_startup_failure"
            )
            classification = self._classify_nonce_authority_failure(
                str(exc),
                repair_detail,
            )
            action = "retry_next_reconnect_attempt"
            if classification == "persistent":
                try:
                    from bot.bot_main import request_process_exit

                    request_process_exit(
                        f"kraken_nonce_authority_unavailable:{exc}",
                        exit_code=75,
                        terminal_startup_failure=True,
                    )
                    action = "process_exit_requested"
                except Exception:
                    action = "process_exit_request_failed"
            logger.critical(
                "KRAKEN_NONCE_STARTUP_BLOCKED account=%s reason=%s "
                "classification=%s recovery_detail=%s action=%s "
                "broker_io=false heartbeat_telemetry_mutation=false fail_closed=true",
                self.account_identifier,
                exc,
                classification,
                repair_detail,
                action,
            )
            return False

    # ── Nonce reconnect resync ─────────────────────────────────────────────────

    def _nonce_reconnect_resync(self) -> None:
        """Validate and resync nonce state after a broker reconnect (DOWN→UP).

        Called automatically by the ConnectionStabilityManager reconnect hook
        immediately after the connection transitions from DISCONNECTED/DEGRADED
        back to CONNECTED.

        Protocol
        --------
        1. Fetch the current server-side nonce high-water mark via
           ``DistributedNonceManager.get_last_nonce()``.
        2. Compare with the local wall-clock time (ms) to classify the state:

           SYNCED  — local nonce is within ``_NONCE_RESYNC_THRESHOLD_MS`` of
                     wall-clock time.  No action needed.
           DRIFTED — local nonce is *ahead* of wall-clock time (safe; Kraken
                     will accept it once wall-clock catches up).  No action.
           BEHIND  — local nonce is *behind* wall-clock time (unsafe; Kraken
                     will reject it immediately).  Resync triggered.
           UNKNOWN — nonce state cannot be determined (manager unavailable or
                     key not yet registered).  Resync triggered as a precaution.

        3. If BEHIND or UNKNOWN, call ``probe_server_sync()`` to re-anchor the
           nonce to ``now_ms + NIJA_REDIS_NONCE_RESET_BUFFER_MS``.

        Safety
        ------
        * Resync is atomic — protected by the DistributedNonceManager's own
          internal lock.
        * Resync only fires during reconnect, never during normal operation.
        * A failed resync is logged at WARNING level but does NOT raise — the
          next nonce issuance will self-correct via the monotonic floor formula.
        * A timeout guard (``_NONCE_RESYNC_TIMEOUT_S``) prevents the hook from
          blocking the watchdog thread indefinitely.
        """
        import threading as _threading

        _NONCE_RESYNC_THRESHOLD_MS: int = int(
            os.environ.get("NIJA_NONCE_RESYNC_THRESHOLD_MS", "100")
        )
        _NONCE_RESYNC_SAFETY_OFFSET_MS: int = int(
            os.environ.get("NIJA_NONCE_RESYNC_SAFETY_OFFSET_MS", "5000")
        )
        _NONCE_RESYNC_TIMEOUT_S: float = float(
            os.environ.get("NIJA_NONCE_RESYNC_TIMEOUT_S", "10.0")
        )

        _label = self.account_identifier
        _ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        logger.info(
            "🔄 [NonceResync:%s] Reconnect detected at %s — validating nonce state",
            _label, _ts,
        )

        # Resolve the nonce manager and key id for this broker instance.
        _dnm = getattr(self, "nonce_manager", None)
        _kid = getattr(self, "api_key_id", None)

        if _dnm is None or _kid is None:
            logger.warning(
                "⚠️ [NonceResync:%s] Nonce manager or key_id not available — "
                "skipping resync (broker may not be fully initialised)",
                _label,
            )
            return

        # ── Classify nonce sync state ──────────────────────────────────────────
        _result_holder: dict = {}
        _exc_holder: list = []

        def _do_resync() -> None:
            try:
                now_ms = int(time.time() * 1000)
                last_nonce = 0
                try:
                    last_nonce = int(_dnm.get_last_nonce(_kid))
                except Exception as _ge:
                    logger.debug(
                        "[NonceResync:%s] get_last_nonce failed: %s", _label, _ge
                    )

                if last_nonce == 0:
                    sync_state = "UNKNOWN"
                else:
                    delta_ms = last_nonce - now_ms
                    if abs(delta_ms) <= _NONCE_RESYNC_THRESHOLD_MS:
                        sync_state = "SYNCED"
                    elif delta_ms > _NONCE_RESYNC_THRESHOLD_MS:
                        sync_state = "DRIFTED"
                    else:
                        sync_state = "BEHIND"

                _result_holder["sync_state"] = sync_state
                _result_holder["last_nonce"] = last_nonce
                _result_holder["now_ms"] = now_ms
                _result_holder["delta_ms"] = last_nonce - now_ms if last_nonce else None

                logger.info(
                    "🔍 [NonceResync:%s] Nonce state: %s  "
                    "last_nonce=%d  now_ms=%d  delta_ms=%s",
                    _label, sync_state, last_nonce, now_ms,
                    _result_holder["delta_ms"],
                )

                if sync_state in ("BEHIND", "UNKNOWN"):
                    logger.warning(
                        "⚠️ [NonceResync:%s] Nonce is %s — triggering resync "
                        "(last_nonce=%d, now_ms=%d, safety_offset_ms=%d)",
                        _label, sync_state, last_nonce, now_ms,
                        _NONCE_RESYNC_SAFETY_OFFSET_MS,
                    )
                    _probe_fn = getattr(_dnm, "probe_server_sync", None)
                    if callable(_probe_fn):
                        _probe_fn(_kid)
                        new_nonce = 0
                        try:
                            new_nonce = int(_dnm.get_last_nonce(_kid))
                        except Exception:
                            pass
                        logger.info(
                            "✅ [NonceResync:%s] Resync complete — "
                            "before=%d  after=%d  state_was=%s",
                            _label, last_nonce, new_nonce, sync_state,
                        )
                        _result_holder["resynced"] = True
                        _result_holder["new_nonce"] = new_nonce
                    else:
                        logger.warning(
                            "⚠️ [NonceResync:%s] probe_server_sync not available on "
                            "nonce manager — resync skipped",
                            _label,
                        )
                else:
                    logger.info(
                        "✅ [NonceResync:%s] Nonce state %s — no resync needed",
                        _label, sync_state,
                    )
                    _result_holder["resynced"] = False

            except Exception as _exc:
                _exc_holder.append(_exc)

        # Run resync in a thread with a hard timeout so the watchdog is never
        # blocked indefinitely by a slow Redis call or network hiccup.
        _t = _threading.Thread(
            target=_do_resync,
            name=f"nonce-reconnect-resync-{_label}",
            daemon=True,
        )
        _t.start()
        _t.join(timeout=_NONCE_RESYNC_TIMEOUT_S)

        if _t.is_alive():
            logger.warning(
                "⚠️ [NonceResync:%s] Resync timed out after %.1fs — "
                "nonce will self-correct on next issuance",
                _label, _NONCE_RESYNC_TIMEOUT_S,
            )
            return

        if _exc_holder:
            logger.warning(
                "⚠️ [NonceResync:%s] Resync raised an exception: %s — "
                "nonce will self-correct on next issuance",
                _label, _exc_holder[0],
            )

    def _initialize_kraken_market_data(self):
        """
        Initialize Kraken market data for dynamic minimum volumes.

        This fetches trading pair information from Kraken API and caches it.
        Called after successful connection to ensure API is available.
        """
        try:
            from bot.kraken_market_data import get_kraken_market_data  # type: ignore[import]
            market_data = get_kraken_market_data()
            if market_data.fetch_and_cache(self.kraken_api):
                pair_count = len(market_data.get_all_pairs())
                if callable(notify_exchange_metadata_refresh):
                    try:
                        notify_exchange_metadata_refresh()
                    except Exception:
                        pass
                logger.info(f"   ✅ Market data loaded: {pair_count} trading pairs with minimum volumes")
                return True
            else:
                logger.debug("   Market data will use fallback to static minimums")
                return False
        except ImportError:
            logger.debug("   Market data module not available, using static minimums")
            return False
        except Exception as e:
            logger.warning(f"   ⚠️  Could not load market data: {e}")
            logger.warning("   Will use static minimum volumes as fallback")
            return False

    def _kraken_private_call(self, method: str, params: Optional[Dict] = None, category: Optional[Any] = None):
        """
        CRITICAL: Serialized wrapper for Kraken private API calls.

        This method ensures:
        1. Only ONE private API call happens at a time (prevents nonce collisions)
        2. Category-specific rate limiting (separate budgets for entry/exit/monitoring)
        3. Thread-safe execution using locks
        4. GLOBAL serialization across PLATFORM + ALL USERS (Option B)

        Problem solved:
        - Multiple threads calling Kraken API simultaneously with same nonce
        - Rapid consecutive calls generating duplicate nonces
        - Race conditions in nonce generation
        - Nonce collisions between PLATFORM and USER accounts
        - Different API budgets for entry vs exit vs monitoring operations

        Args:
            method: Kraken API method name (e.g., 'Balance', 'AddOrder')
            params: Optional parameters dict for the API call
            category: Optional KrakenAPICategory to override auto-detection

        Returns:
            API response dict

        Raises:
            Exception: If API call fails or self.api is not initialized
        """
        if self._hard_stopped:
            raise RuntimeError(
                f"Kraken hard-stopped ({self.account_identifier}): {self._hard_stop_reason}"
            )

        enforce_kraken_transport(method, params, "broker_manager.kraken_private_call")

        if method == "AddOrder":
            commissioning_validator = getattr(self, "_commissioning_order_request_validator", None)
            if commissioning_validator is not None:
                if not callable(commissioning_validator):
                    raise RuntimeError("Kraken commissioning order validator is invalid")
                commissioning_validator(method, params or {})

        # ── Gateway mode (Phase B) ─────────────────────────────────────────────
        # When NIJA_KRAKEN_GATEWAY_URL is set, forward this private call to the
        # Kraken Execution Gateway instead of calling Kraken directly.  The
        # gateway owns the single nonce authority, the in-process API lock, and
        # the idempotency journal — which allows strategy containers to scale
        # horizontally without nonce collisions.
        #
        # Direct mode (existing path below) is used when the env var is absent.
        _gateway_url = self._gateway_url
        if method in _KRAKEN_NONCE_MUTATING_METHODS:
            # The execution pipeline may have returned after its bounded
            # dispatch timeout while this worker was still in pre-order work.
            # Never permit a late mutation after that caller deadline.
            assert_mutation_deadline(method)
        if _gateway_url:
            return self._call_via_gateway(_gateway_url, method, params or {})
        if self._gateway_only_mode:
            self._trigger_hard_stop(
                "Gateway-only mode enabled but NIJA_KRAKEN_GATEWAY_URL is missing."
            )
            raise RuntimeError(
                "Kraken blocked: gateway-only mode requires NIJA_KRAKEN_GATEWAY_URL."
            )
        # ── End gateway mode ───────────────────────────────────────────────────

        if not self.api:
            raise Exception("Kraken API not initialized - call connect() first")

        if method in _KRAKEN_NONCE_MUTATING_METHODS:
            _can_issue = False
            _nm = getattr(self, "nonce_manager", None)
            _can_issue_fn = getattr(_nm, "can_issue_nonce", None)
            if callable(_can_issue_fn):
                try:
                    _can_issue = bool(_can_issue_fn(getattr(self, "api_key_id", "")))
                except Exception:
                    _can_issue = False
            if not _can_issue:
                raise RuntimeError("Nonce issuance blocked (PID lock not held)")

        # Determine API category for rate limiting
        if category is None and KrakenAPICategory is not None:
            # Auto-detect category from method name
            category = get_category_for_method(method) if get_category_for_method else KrakenAPICategory.MONITORING

        # Use GLOBAL API lock to serialize calls across ALL accounts (Option B)
        # This ensures only ONE Kraken API call happens at a time across PLATFORM + ALL USERS
        if get_kraken_api_lock is not None:
            global_lock = get_kraken_api_lock()
        else:
            global_lock = self._api_call_lock  # Fallback to per-account lock

        # Respect nonce-triggered trading pause BEFORE acquiring the global lock.
        # Waiting inside the lock would serialize ALL accounts for up to 65 s,
        # blocking every connected user account even if their own nonces are fine.
        # By waiting here (lock-free) each account waits independently and only
        # acquires the global lock once it is safe to proceed.
        if is_nonce_trading_paused is not None and is_nonce_trading_paused():
            remaining = get_nonce_pause_remaining() if get_nonce_pause_remaining is not None else 0.0
            raise NoncePauseActive(
                f"Nonce trading pause active ({remaining:.0f}s remaining) — "
                "skipping cycle, will retry next scan"
            )

        # Serialize API calls - only one call at a time across ALL accounts
        with global_lock:
            # Enforce minimum delay between calls (per-category tracking)
            with self._api_call_lock:
                current_time = time.time()

                # Get category-specific rate limit or fallback to default
                if category and self._kraken_rate_profile and calculate_min_interval:
                    # Use category-specific rate limit from profile
                    min_interval = calculate_min_interval(category, self._kraken_rate_mode)
                    # Extract category key safely - check if it's an enum first
                    if KrakenAPICategory and isinstance(category, type(KrakenAPICategory.ENTRY)):
                        category_key = category.value
                    else:
                        category_key = str(category)
                    last_call = self._last_call_by_category.get(category_key, 0)

                    logger.debug(f"   📊 Rate limit for {method} ({category_key}): {min_interval:.1f}s")
                else:
                    # Fallback to global rate limit
                    min_interval = self._min_call_interval
                    last_call = self._last_api_call_time
                    category_key = 'global'

                time_since_last_call = current_time - last_call

                if time_since_last_call < min_interval:
                    # Sleep to maintain minimum interval
                    sleep_time = min_interval - time_since_last_call
                    logger.debug(f"   🛡️  Rate limiting ({category_key}): sleeping {sleep_time*1000:.0f}ms between Kraken calls")
                    time.sleep(sleep_time)

                # Update last call time for this category
                if category and self._kraken_rate_profile:
                    self._last_call_by_category[category_key] = time.time()

                # Also update global last call time
                self._last_api_call_time = time.time()

            # Nonce is generated inside krakenex's query_private() via our
            # _nonce_monotonic override (self.api._nonce = _nonce_monotonic).
            # Do NOT pre-stamp params["nonce"] here — query_private always
            # overwrites data['nonce'] = self._nonce() before signing, so any
            # value set here would be discarded and would only waste a nonce
            # counter increment.
            if params is None:
                params = {}

            # Jitter delay: 50–150 ms per call — prevents burst calls that cause
            # nonce-ordering issues on Kraken's servers.
            time.sleep(random.uniform(_KRAKEN_PRIVATE_CALL_SPACING_MIN_S, _KRAKEN_PRIVATE_CALL_SPACING_MAX_S))

            try:
                # Re-check immediately before the exchange mutation. The worker
                # can spend substantial time waiting on Kraken's serialized
                # private-call lock/rate interval after the earlier check.
                # Lane approval can expire while waiting on the lock/rate limiter.
                enforce_kraken_transport(method, params, "broker_manager.kraken_private_call.pre_submit")
                if method in _KRAKEN_NONCE_MUTATING_METHODS:
                    assert_mutation_deadline(method)
                # Suppress pykrakenapi's print() statements that flood the console
                with suppress_pykrakenapi_prints():
                    if method == "GetApiKeyInfo":
                        from bot.kraken_identity_read_timing import query_identity_with_timing
                        result = query_identity_with_timing(self.api, params)
                    elif method in {"AddOrder", "AddOrderBatch"}:
                        from bot.kraken_submission_journal import query_direct_order
                        result = query_direct_order(self, method, params, assert_deadline=assert_mutation_deadline)
                    else:
                        result = self.api.query_private(method, params)
            finally:
                # Compatibility: DistributedNonceManager does not expose end_request().
                # Never hard-fail private calls on legacy nonce lifecycle hooks.
                _end_request = getattr(self.nonce_manager, "end_request", None)
                if callable(_end_request):
                    _end_request()

            return result

    def _kraken_api_call(self, method: str, params: Optional[Dict] = None, category: Optional[Any] = None):
        """
        Compatibility wrapper for _kraken_private_call().

        This method provides compatibility with code that expects _kraken_api_call()
        (like KrakenOrderCleanup) while delegating to the actual implementation
        in _kraken_private_call().

        Args:
            method: Kraken API method name (e.g., 'Balance', 'OpenOrders')
            params: Optional parameters dict for the API call
            category: Optional KrakenAPICategory for rate limiting. If None, the category
                     is auto-detected by _kraken_private_call based on the method name.

        Returns:
            API response dict
        """
        return self._kraken_private_call(method, params, category)

    def _call_via_gateway(self, gateway_url: str, method: str, params: Dict) -> Dict:
        """Forward a Kraken private API call to the Execution Gateway.

        This is the Phase-B routing path.  Strategy containers set
        ``NIJA_KRAKEN_GATEWAY_URL`` to activate this path; the gateway process
        owns the single nonce authority and serialization lock so containers
        can scale freely without nonce collisions.

        The method returns the same ``{"error": [...], "result": {...}}`` shape
        that direct ``_kraken_private_call()`` returns, so all callers are
        transparent to whether they are in direct or gateway mode.

        Args:
            gateway_url: Base URL of the Execution Gateway
                (value of ``NIJA_KRAKEN_GATEWAY_URL``).
            method: Kraken private API method name (e.g. ``"AddOrder"``).
            params: Parameter dict for the Kraken call.  Must NOT include a
                ``"nonce"`` key — the gateway injects that.

        Returns:
            Kraken-shaped result dict ``{"error": [...], "result": {...}}``.

        Raises:
            RuntimeError: If the gateway is unreachable or returns an HTTP error.
        """
        if not _REQUESTS_AVAILABLE or _requests_lib is None:
            raise RuntimeError(
                "KrakenBroker: the 'requests' package is required in gateway "
                "mode.  Install it with: pip install requests"
            )

        correlation = get_runtime_correlation() or {}
        intent_id = str(params.get("intent_id") or "")
        try:
            _intent_size = float(params.get("volume") or params.get("quantity") or 0.0)
        except (TypeError, ValueError):
            _intent_size = 0.0
        if not intent_id:
            if callable(build_canonical_intent_id):
                intent_id = build_canonical_intent_id(
                    symbol=str(params.get("pair") or params.get("symbol") or method),
                    side=str(params.get("type") or method).lower(),
                    size_usd=_intent_size,
                    strategy=str(params.get("strategy") or "kraken_gateway"),
                    account_id=str(self.account_identifier or ""),
                    cycle_id=correlation.get("cycle_id", ""),
                    trace_id=correlation.get("trace_id", ""),
                    broker_identity=str(self.account_identifier or "kraken"),
                )
            else:
                intent_id = str(uuid.uuid4())
        append_execution_journal_event(
            event_type="intent_created",
            intent_id=intent_id,
            payload={
                "method": str(method or ""),
                "symbol": str(params.get("pair") or params.get("symbol") or ""),
                "side": str(params.get("type") or ""),
                "size": _intent_size,
                "strategy": str(params.get("strategy") or "kraken_gateway"),
                "account_id": str(self.account_identifier or ""),
            },
        )
        payload = {
            "intent_id": intent_id,
            "method": method,
            "params": params,
            "correlation": correlation,
        }
        endpoint = gateway_url.rstrip("/") + "/execute"

        try:
            resp = _requests_lib.post(endpoint, json=payload, timeout=30)
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:
            if self._gateway_only_mode:
                self._trigger_hard_stop(
                    f"Gateway unreachable for required gateway-only mode: {exc}"
                )
            raise RuntimeError(
                f"KrakenBroker: gateway call to {endpoint!r} failed "
                f"for method {method!r}: {exc}"
            ) from exc

        errors = body.get("errors", [])
        if self._gateway_only_mode and any(
            any(tag in str(err).lower() for tag in _GATEWAY_BLOCKED_ERROR_TAGS)
            for err in errors
        ):
            self._trigger_hard_stop(
                f"Gateway returned blocked/lease error in gateway-only mode: {errors}"
            )
            raise RuntimeError(
                f"Kraken blocked by gateway policy in gateway-only mode: {errors}"
            )

        # Translate gateway response back to the standard krakenex result shape:
        #   {"error": [...], "result": {...}}
        return {
            "error": body.get("errors", []),
            "result": body.get("result", {}),
        }

    def _test_connection(self, retries: int = 5) -> bool:
        """
        Test Kraken connectivity with retry logic.

        Calls the 'Balance' endpoint up to *retries* times.  Returns True on
        the first success.  Uses a fixed 3-second delay between retries — no
        nonce resets or forward jumps are applied here.
        """
        balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
        for attempt in range(1, retries + 1):
            try:
                result = self._kraken_private_call("Balance", {}, category=balance_category)
                if result and "result" in result:
                    logger.info(
                        "✅ Kraken connection test successful on attempt %d (%s)",
                        attempt,
                        self.account_identifier,
                    )
                    return True
                # API returned an error dict rather than raising — treat as failure
                error_msgs = ", ".join(result.get("error", [])) if result else "empty response"
                raise Exception(f"API error: {error_msgs}")
            except Exception as exc:
                logger.warning(
                    "⚠️  Kraken connection test attempt %d/%d failed (%s): %s",
                    attempt,
                    retries,
                    self.account_identifier,
                    exc,
                )
                if attempt < retries:
                    time.sleep(3)
        raise RuntimeError(
            f"❌ Kraken connection test failed after {retries} attempts ({self.account_identifier})"
        )

    @_kraken_connection_lifecycle
    def connect(self) -> bool:
        """
        Connect to Kraken Pro API with retry logic.

        Uses different credentials based on account_type:
        - MASTER: KRAKEN_PLATFORM_API_KEY / KRAKEN_PLATFORM_API_SECRET
        - USER: KRAKEN_USER_{user_id}_API_KEY / KRAKEN_USER_{user_id}_API_SECRET

        Returns:
            bool: True if connected successfully
        """
        # Skip the full connection routine when a prior successful handshake
        # has already been recorded.  For PLATFORM accounts the authoritative
        # guard is the FSM (event = truth); for USER accounts the per-instance
        # bool is sufficient.
        #
        # RECONNECT EXCEPTION: if the FSM says CONNECTED but broker.connected
        # is False (the API link dropped after startup), allow the full handshake
        # to run again so the live connection is re-established.  The FSM is a
        # one-way startup latch and is NOT reset on reconnect; only broker.connected
        # tracks live API health after the initial startup.
        _label = "PLATFORM" if self.account_type == AccountType.PLATFORM else f"USER:{self.user_id}"
        _already_done = (
            _KRAKEN_STARTUP_FSM.is_connected and self.connected
            if self.account_type == AccountType.PLATFORM
            else self._connection_already_complete and self.connected
        )
        if _already_done:
            logger.debug(f"[KrakenBroker:{_label}] Connection already established — skipping reconnect routine")
            return True

        # Reset any previous hard-stop so reconnect attempts are never
        # permanently blocked by a prior transient failure (e.g. the Redis
        # writer lease being held by a previous container at startup).
        # Any condition that should remain a hard-stop will re-trigger the
        # flag within this same connect() call if still present.
        if self._hard_stopped:
            logger.info(
                "[KrakenBroker:%s] Clearing hard-stop flag for reconnect attempt (was: %s)",
                _label, self._hard_stop_reason,
            )
            self._hard_stopped = False
            self._hard_stop_reason = ""

        if self.account_type == AccountType.PLATFORM:
            try:
                from bot.multi_account_broker_manager import get_broker_manager
            except ImportError:
                from multi_account_broker_manager import get_broker_manager  # type: ignore[import]
            manager = get_broker_manager()
            manager.register_broker("kraken", self)
            assert len(get_broker_manager().platform_brokers) > 0, "FATAL: No brokers registered"

        # ── PLATFORM-FIRST GATE (USER accounts only) ─────────────────────────
        # Kraken is extremely sensitive to clock drift and nonce ordering.
        # The PLATFORM account must connect and stabilise its nonce before any
        # USER account begins its own connection handshake.  Concurrent nonce
        # windows from multiple API keys are the #1 source of "EAPI:Invalid nonce"
        # errors on multi-account deployments.
        if self.account_type == AccountType.USER:
            # The platform-first wait happens before the full credential loader
            # below.  Publish credential presence now so the continuous user
            # supervisor does not mistake a platform-gated account for an
            # unconfigured account and permanently skip authenticated retries.
            self.credentials_configured = bool(
                self._gateway_only_mode
                or _kraken_user_credentials_configured(self.user_id or "")
            )
            if not _KRAKEN_STARTUP_FSM.is_connected:
                if _USER_PLATFORM_WAIT_S is None:
                    logger.info(
                        "⏳ USER %s waiting indefinitely for PLATFORM Kraken to connect first …",
                        self.user_id,
                    )
                else:
                    logger.info(
                        "⏳ USER %s waiting for PLATFORM Kraken to connect first "
                        "(up to %d s) …",
                        self.user_id, _USER_PLATFORM_WAIT_S,
                    )
                ready = _KRAKEN_STARTUP_FSM.wait_connected(
                    timeout=float(_USER_PLATFORM_WAIT_S) if _USER_PLATFORM_WAIT_S is not None else None
                )
                if not ready:
                    if _KRAKEN_STARTUP_FSM.is_failed:
                        logger.error(
                            "⛔ USER %s: PLATFORM Kraken startup is currently FAILED. "
                            "Refusing USER connection to protect nonce integrity. "
                            "Authenticated platform recovery will retry before this user.",
                            self.user_id,
                        )
                    else:
                        logger.error(
                            "⛔ USER %s: PLATFORM Kraken did not connect within %d s. "
                            "Refusing USER connection to protect nonce integrity. "
                            "Fix platform credentials/clock, then restart the bot.",
                            self.user_id, _USER_PLATFORM_WAIT_S,
                        )
                    self.connected = False
                    return False
                logger.info("✅ PLATFORM ready — proceeding with USER %s connection.", self.user_id)

        self._gateway_url = os.environ.get("NIJA_KRAKEN_GATEWAY_URL", "").strip()
        self._gateway_only_mode = os.environ.get(
            "NIJA_KRAKEN_GATEWAY_ONLY", "0"
        ).strip().lower() in {"1", "true", "yes", "on"}
        if self.account_type == AccountType.PLATFORM:
            _KRAKEN_STARTUP_FSM.begin_platform_boot()

        if self._gateway_only_mode:
            if not self._gateway_url:
                self._trigger_hard_stop(
                    "NIJA_KRAKEN_GATEWAY_ONLY=1 but NIJA_KRAKEN_GATEWAY_URL is not set."
                )
                return False

            # Enforce strict credential isolation: strategy containers in
            # gateway-only mode must not hold direct Kraken credentials.
            detected_credential_vars: List[str] = []
            if self.account_type == AccountType.PLATFORM:
                for env_name in (
                    "KRAKEN_PLATFORM_API_KEY",
                    "KRAKEN_PLATFORM_API_SECRET",
                    "KRAKEN_API_KEY",
                    "KRAKEN_API_SECRET",
                ):
                    if os.getenv(env_name, "").strip():
                        detected_credential_vars.append(env_name)
            else:
                user_id = self.user_id or ""
                user_env_name, full_env_name = _user_env_prefix(user_id)
                raw_full_env_name = user_id.upper().replace('-', '_')
                for env_name in (
                    f"KRAKEN_USER_{user_env_name}_API_KEY",
                    f"KRAKEN_USER_{user_env_name}_API_SECRET",
                    f"KRAKEN_USER_{full_env_name}_API_KEY",
                    f"KRAKEN_USER_{full_env_name}_API_SECRET",
                    f"KRAKEN_USER_{raw_full_env_name}_API_KEY",
                    f"KRAKEN_USER_{raw_full_env_name}_API_SECRET",
                ):
                    if os.getenv(env_name, "").strip():
                        detected_credential_vars.append(env_name)
            if detected_credential_vars:
                self._trigger_hard_stop(
                    "Gateway-only credential isolation violated. "
                    f"Unset direct Kraken credentials: {sorted(set(detected_credential_vars))}"
                )
                return False

            # Gateway-only connect success: private execution is delegated to
            # gateway, and this local broker never receives private credentials.
            # IMPORTANT: Do not fail/mark_failed here if CapitalAuthority is still
            # bootstrapping; allow upstream broker registration first so startup
            # capital refresh can converge on the next invariant pass.
            self.credentials_configured = True
            self.connected = True
            if self.account_type == AccountType.PLATFORM:
                # Intentional: nonce readiness can be true before capital readiness.
                # USER connect attempts still remain blocked because the startup
                # FSM unblocks wait_connected() only after mark_connected(), which
                # is set only when capital authority is ready.
                _KRAKEN_STARTUP_FSM.mark_nonce_ready()
                logger.info(
                    "⏳ PLATFORM Kraken gateway-only connected — awaiting CapitalAuthority ready before releasing user-connect gate"
                )
            logger.info(
                "✅ Kraken gateway-only mode active (%s) — direct credentials disabled, "
                "private execution delegated to %s",
                self.account_identifier,
                self._gateway_url,
            )

            # REQUIRED INVARIANT: seed _last_known_balance so CapitalAuthority can pass.
            # Best-effort: call get_account_balance() now so the fast-path shortcut in
            # BrokerPayloadFSM.mark_payload_ready() can fire immediately, skipping the
            # probing round-trip.  If this call fails, do NOT raise — the BrokerPayloadFSM
            # in MultiAccountBrokerManager is the authoritative convergence mechanism.
            # It will probe this broker up to MAX_PROBE_ATTEMPTS times and guarantee a
            # terminal outcome (PAYLOAD_READY or EXHAUSTED) without an infinite loop.
            try:
                gw_balance = self.get_account_balance(verbose=False)
                if self._last_known_balance is not None:
                    logger.info(
                        "[BrokerBalance] broker=kraken balance=$%.2f source=gateway",
                        self._last_known_balance,
                    )
                else:
                    logger.warning(
                        "⚠️ [BrokerBalance] broker=kraken gateway balance fetch returned %.2f "
                        "but _last_known_balance is still None — BrokerPayloadFSM will probe",
                        gw_balance,
                    )
            except Exception as gw_bal_exc:
                logger.warning(
                    "⚠️ [BrokerBalance] broker=kraken gateway balance fetch failed: %s — "
                    "BrokerPayloadFSM will probe balance during bootstrap convergence",
                    gw_bal_exc,
                )

            # Do NOT raise RuntimeError here when _last_known_balance is None.
            # The gateway IS connected — the initial balance probe is just deferred.
            # BrokerPayloadFSM.probe_and_advance() in MABM.refresh_capital_authority
            # will call get_account_balance() on each bootstrap iteration, guaranteeing
            # convergence to PAYLOAD_READY or EXHAUSTED within
            # NIJA_BALANCE_PROBE_MAX_ATTEMPTS (default 5) attempts.
            if self._last_known_balance is None:
                logger.info(
                    "⏳ [BrokerPayloadFSM] broker=kraken gateway connected; "
                    "balance payload deferred — bootstrap probing will converge"
                )

            return True

        try:
            import krakenex
            from pykrakenapi import KrakenAPI
            import time

            # Suppress verbose logging from Kraken SDK libraries
            # This prevents "attempt: XXX | ['EQuery:...']" messages from flooding the logs
            kraken_logger = logging.getLogger('krakenex')
            kraken_logger.setLevel(logging.WARNING)
            pykraken_logger = logging.getLogger('pykrakenapi')
            pykraken_logger.setLevel(logging.WARNING)

            # Select one credential namespace atomically. Never combine a key
            # from one account/alias with a secret from a different namespace.
            if self.account_type == AccountType.PLATFORM:
                prefixes = ("KRAKEN_PLATFORM", "KRAKEN")
                cred_label = "PLATFORM"
            else:
                user_id = self.user_id or ""
                user_env_name, full_env_name = _user_env_prefix(user_id)
                raw_full_env_name = user_id.upper().replace('-', '_')
                prefixes = tuple(dict.fromkeys(
                    f"KRAKEN_USER_{name}" for name in (user_env_name, full_env_name, raw_full_env_name)
                ))
                cred_label = f"USER:{self.user_id}"
            key_name, secret_name = f"{prefixes[0]}_API_KEY", f"{prefixes[0]}_API_SECRET"
            api_key_raw = api_secret_raw = ""
            selected_alias_slot = "none"
            for alias_index, prefix in enumerate(prefixes):
                key_name, secret_name = f"{prefix}_API_KEY", f"{prefix}_API_SECRET"
                api_key_raw = os.getenv(key_name, "")
                api_secret_raw = os.getenv(secret_name, "")
                if api_key_raw or api_secret_raw:
                    selected_alias_slot = ("primary", "secondary", "tertiary")[alias_index]
                    break
            api_key, api_secret = api_key_raw.strip(), api_secret_raw.strip()
            # Values, customer identifiers, namespace names and exception text
            # must never enter this diagnostic. It does not change selection.
            logger.info(
                "KRAKEN_CREDENTIAL_SELECTION_DIAGNOSTIC "
                "account_role=%s selected_alias=%s key_present=%s "
                "secret_present=%s pair_complete=%s",
                "platform" if self.account_type == AccountType.PLATFORM else "customer",
                selected_alias_slot, bool(api_key), bool(api_secret),
                bool(api_key and api_secret),
            )

            # Enhanced validation: detect if variables are set but contain only whitespace
            key_is_set = api_key_raw != ""
            secret_is_set = api_secret_raw != ""
            key_valid_after_strip = bool(api_key)
            secret_valid_after_strip = bool(api_secret)

            # Check for malformed credentials (set but empty after stripping)
            if (key_is_set and not key_valid_after_strip) or (secret_is_set and not secret_valid_after_strip):
                # Mark that credentials were NOT properly configured (empty/whitespace = not configured)
                # This ensures the status display shows "NOT CONFIGURED" instead of "Connection failed"
                self.credentials_configured = False
                self.last_connection_error = "Credentials contain only whitespace"
                logger.warning(f"⚠️  Kraken credentials DETECTED but INVALID for {cred_label}")

                # Determine status messages for each credential
                key_status = 'SET but contains only whitespace/invisible characters' if (key_is_set and not key_valid_after_strip) else 'valid'
                secret_status = 'SET but contains only whitespace/invisible characters' if (secret_is_set and not secret_valid_after_strip) else 'valid'

                logger.warning(f"   {key_name}: {key_status}")
                logger.warning(f"   {secret_name}: {secret_status}")
                logger.warning("   🔧 FIX: Check your deployment platform (Railway/Render) environment variables:")
                logger.warning("      1. Remove any leading/trailing spaces or newlines from the values")
                logger.warning("      2. Ensure the values are not just whitespace characters")
                logger.warning("      3. Re-deploy after fixing the values")
                return False

            # Check for placeholder values (e.g. "your_kraken_api_key_here" from .env templates)
            key_is_placeholder = bool(api_key and _KRAKEN_PLACEHOLDER_RE.match(api_key))
            secret_is_placeholder = bool(api_secret and _KRAKEN_PLACEHOLDER_RE.match(api_secret))
            if key_is_placeholder or secret_is_placeholder:
                self.credentials_configured = False
                self.last_connection_error = "Credentials appear to be unfilled placeholder values"
                logger.warning(f"⚠️  Kraken credentials appear to be PLACEHOLDER VALUES for {cred_label}")
                if key_is_placeholder:
                    logger.warning(f"   {key_name}: value looks like a template placeholder")
                if secret_is_placeholder:
                    logger.warning(f"   {secret_name}: value looks like a template placeholder")
                logger.warning("   🔧 FIX: Replace the placeholder with your real Kraken Classic API credentials:")
                logger.warning("      1. Go to https://www.kraken.com/u/security/api")
                logger.warning("      2. Generate a Classic API key (NOT OAuth) with trading permissions")
                logger.warning("      3. Set KRAKEN_PLATFORM_API_KEY and KRAKEN_PLATFORM_API_SECRET")
                logger.warning("      4. Restart the bot")
                return False

            # SMART CACHE MANAGEMENT: If credentials exist NOW, clear any previous permission error cache
            # This allows users to fix their credentials/permissions and have the bot retry automatically
            # without requiring a full restart. The cache is meant to prevent retry loops during a single
            # session with the SAME bad credentials, not to permanently block an account.
            # NOTE: This must happen BEFORE the missing credentials check below, so that if credentials
            # are added after a previous failure, we clear the cache before discovering they're still missing.
            if api_key and api_secret:
                with KrakenBroker._permission_errors_lock:
                    if cred_label in KrakenBroker._permission_failed_accounts:
                        logger.info(f"🔄 Clearing previous permission error cache for {cred_label} - credentials now available")
                        logger.info(f"   Will retry connection with current credentials")
                        KrakenBroker._permission_failed_accounts.discard(cred_label)
                    KrakenBroker._permission_error_details_logged = False

            if not api_key or not api_secret:
                # Mark that credentials were not configured (not an error, just not set up)
                self.credentials_configured = False
                self.last_connection_error = "CREDENTIAL_PAIR_MISSING_OR_INCOMPLETE"
                logger.error(
                    "KRAKEN_CREDENTIAL_PAIR_REQUIRED key_variable=%s secret_variable=%s",
                    key_name, secret_name,
                )
                # Silently skip - Kraken is optional, no need for scary error messages
                logger.info(f"⚠️  Kraken credentials not configured for {cred_label} (skipping)")
                if self.account_type == AccountType.PLATFORM:
                    logger.info("   🔧 FIX #1 — To enable Kraken PLATFORM trading, set:")
                    logger.info("      KRAKEN_PLATFORM_API_KEY=<your-api-key>")
                    logger.info("      KRAKEN_PLATFORM_API_SECRET=<your-api-secret>")
                    logger.info("   OR use legacy credentials:")
                    logger.info("      KRAKEN_API_KEY=<your-api-key>")
                    logger.info("      KRAKEN_API_SECRET=<your-api-secret>")
                    logger.info("   🔧 FIX #3 — Must be Classic API key (NOT OAuth)")
                    logger.info("   📖 Get credentials: https://www.kraken.com/u/security/api")
                else:
                    # USER account - provide specific instructions
                    # Note: user_env_name is guaranteed to be defined from the else block above
                    user_id = self.user_id or ""
                    logger.info(f"   🔧 FIX #1 — To enable Kraken USER trading for {user_id}, set:")
                    logger.info(f"      KRAKEN_USER_{(self.user_id or '').upper()}_API_KEY=<your-api-key>")
                    logger.info(f"      KRAKEN_USER_{(self.user_id or '').upper()}_API_SECRET=<your-api-secret>")
                    logger.info(f"   ⚠️  NOTE: {user_id} needs THEIR OWN Kraken account (not a sub-account)")
                    logger.info(f"   🔧 FIX #3 — Must be Classic API key (NOT OAuth)")
                    logger.info(f"   📖 Each user must create their own API key at: https://www.kraken.com/u/security/api")
                    logger.info("   📖 Setup guide: KRAKEN_QUICK_START.md")
                return False

            try:
                if not base64.b64decode(api_secret, validate=True):
                    raise ValueError("empty_secret")
            except ValueError:
                self.credentials_configured = False
                self.last_connection_error = "INVALID_SECRET_ENCODING"
                logger.error("KRAKEN_CREDENTIALS_INVALID reason=INVALID_SECRET_ENCODING")
                return False

            # Direct authenticated Kraken I/O must not proceed on an
            # unverified or out-of-tolerance host clock.  UDP NTP may be
            # unavailable on managed hosts; check_ntp_sync safely falls back
            # to Kraken's public HTTPS time endpoint.  This gate does not
            # fabricate connection success or bypass nonce safety.
            self._connection_stage = "clock_verification"
            clock_ready, clock_reason, clock_status = _kraken_clock_readiness()
            if not clock_ready:
                self.credentials_configured = True
                self.connected = False
                self.last_connection_error = clock_reason
                logger.error(
                    "KRAKEN_CLOCK_GATE_BLOCKED account=%s reason=%s "
                    "offset_s=%s reference=%s broker_io=false",
                    cred_label,
                    clock_reason,
                    clock_status.get("offset_s", "unknown"),
                    clock_status.get("server", "unavailable"),
                )
                return False
            logger.info(
                "KRAKEN_CLOCK_GATE_VERIFIED account=%s offset_s=%+.3f reference=%s",
                cred_label,
                float(clock_status.get("offset_s", 0.0) or 0.0),
                clock_status.get("server", "unknown"),
            )

            # Initialize Kraken API with custom nonce generator to fix "Invalid nonce" errors
            # CRITICAL FIX: Override default nonce generation to guarantee strict monotonic increase
            # The default krakenex nonce uses time.time() which has seconds precision and can
            # produce duplicate nonces if multiple requests happen in the same second.
            #
            # SOLUTION: Use milliseconds + tracking to ensure each nonce is strictly greater
            # than the previous one, even if requests happen in the same millisecond.
            self._connection_stage = "client_creation"
            api = krakenex.API(key=api_key, secret=api_secret)
            self._initializing_api = api

            # CRITICAL FIX (Jan 17, 2026): Set timeout on HTTP requests to prevent hanging
            # krakenex doesn't set a default timeout, causing indefinite hangs if API is slow.
            # We use functools.partial to patch the session (standard pattern for krakenex).
            # Per-instance modification - no global state affected. Degrades gracefully if session changes.
            try:
                _session_request = getattr(api.session, 'request', None)
                if callable(_session_request):
                    self._session_request = functools.partial(_session_request, timeout=self.API_TIMEOUT_SECONDS)
                logger.debug(f"✅ HTTP timeout configured ({self.API_TIMEOUT_SECONDS}s) for {cred_label}")
            except AttributeError as e:
                # If session attribute doesn't exist, log warning but continue
                # This maintains backward compatibility if krakenex changes its internals
                logger.warning(f"⚠️  Could not configure HTTP timeout: {e}")

            # Configure HTTP keep-alive / connection reuse to prevent RemoteDisconnected errors.
            # Use ConnectionStabilityManager.apply_connection_pool() when available for richer
            # pool configuration (pool_connections=4, pool_maxsize=10, transport-level retries).
            # Falls back to a basic HTTPAdapter if the manager is not initialised.
            # pool_connections=4, pool_maxsize=10 chosen to match ConnectionPoolConfig defaults
            # in connection_stability_manager.py — enough headroom for concurrent balance checks
            # and order submissions without exhausting TCP resources.
            try:
                if self._connection_stability_manager is not None:
                    self._connection_stability_manager.apply_connection_pool(api.session)
                    logger.debug(f"✅ HTTP connection pool applied via ConnectionStabilityManager for {cred_label}")
                else:
                    import requests
                    from requests.adapters import HTTPAdapter

                    _kraken_adapter = HTTPAdapter(
                        pool_connections=4,   # Aligned with ConnectionPoolConfig defaults
                        pool_maxsize=10,      # Aligned with ConnectionPoolConfig defaults
                        max_retries=0,  # Retry logic is handled by our own retry loop
                    )
                    api.session.mount("https://", _kraken_adapter)
                    api.session.mount("http://", _kraken_adapter)
                    logger.debug(f"✅ HTTP keep-alive adapter configured for {cred_label} (prevents RemoteDisconnected)")
            except Exception as e:
                logger.debug(f"⚠️  Could not configure keep-alive adapter: {e}")

            # Mark that credentials were configured (we have API key and secret)
            self.credentials_configured = True

            # Prove the exact canonical process writer before constructing or
            # inspecting per-key nonce state.  A failed proof is retryable but
            # this connection attempt performs no private Kraken I/O.
            self._connection_stage = "writer_authority"
            if not self._initialize_nonce_manager():
                return False

            # ── Nonce generator: DistributedNonceManager (unified path) ──────
            # ONE authority per API key — routes to Redis when available
            # (multi-instance safe across containers/regions) and falls back to
            # per-key fcntl file lock (single-host multi-process safe).
            #
            # Key identity is sha256(raw_api_key)[:16] — deterministic and
            # stable across user_id changes.  Keys can rotate freely: a new
            # raw key gets a new id and a fresh nonce sequence, which is correct
            # because Kraken resets the nonce floor to 0 for a new key.
            #
            # This replaces the old PLATFORM / USER branching entirely.
            # Both account types go through exactly the same code path so there
            # is no way for a PLATFORM nuclear reset to poison USER nonces or
            # vice-versa.
            try:
                try:
                    from bot.distributed_nonce_manager import (
                        get_distributed_nonce_manager as _get_dnm,
                        make_api_key_id as _make_key_id,
                    )
                except ImportError:
                    from distributed_nonce_manager import (  # type: ignore[import]
                        get_distributed_nonce_manager as _get_dnm,
                        make_api_key_id as _make_key_id,
                    )

                self._connection_stage = "nonce_ownership"
                self.api_key_id = _make_key_id(api_key)
                _dnm = _get_dnm()
                _kid = self.api_key_id  # captured in closures below
                _dnm.ensure_writer_lock(_kid)
                self.nonce_manager = _dnm

                def _nonce_distributed() -> str:
                    """Unified nonce — DistributedNonceManager (Redis or file/fcntl)."""
                    return str(_dnm.get_nonce(_kid))

                self._kraken_private_call_nonce = _nonce_distributed
                self._record_nonce_error   = lambda: _dnm.record_error(_kid)
                self._record_nonce_success = lambda: _dnm.record_success(
                    _kid, _dnm.get_last_nonce(_kid)
                )

                api._nonce = self._kraken_private_call_nonce  # type: ignore[assignment]
                _backend = "redis" if _dnm._redis is not None else "file/fcntl"
                logger.info(
                    "   ✅ Nonce: DistributedNonceManager  backend=%-10s  "
                    "key_id=%s  account=%s",
                    _backend, _kid, cred_label,
                )

            except AttributeError as _ae:
                self.last_connection_error = f"Nonce generator override failed: {_ae}"
                logger.error("❌ Failed to override krakenex nonce generator: %s", _ae)
                logger.error(
                    "   This may indicate a version incompatibility with krakenex."
                )
                return False
            except Exception as _ne:
                # Treat writer-lease acquisition failure as a retryable error,
                # not a permanent hard-stop.  The lease may be held by a
                # previous container that has not yet expired; the reconnect
                # loop will retry and eventually succeed once the old TTL
                # clears.  Calling _trigger_hard_stop here would permanently
                # block Kraken even after the lease becomes available.
                self.last_connection_error = (
                    "DistributedNonceManager unavailable — nonce authority cannot be established: "
                    f"{_ne}"
                )
                logger.error(
                    "❌ [KrakenBroker:%s] Nonce authority unavailable (%s) — "
                    "will retry on next reconnect attempt",
                    cred_label,
                    _ne,
                )
                return False

            self.kraken_api = KrakenAPI(api)
            self.api = api
            self._initializing_api = None

            # DistributedNonceManager anchors each key's startup nonce to
            # Kraken server time inside _init() — no additional reset needed here.
            logger.debug(f"   🔄 Nonce startup anchor complete for {cred_label}")


            # Startup delay before first Kraken API call.
            # A random jitter staggers simultaneous multi-account starts so they
            # do not all fire their first API call at the exact same millisecond.
            _startup_jitter = random.uniform(0, KRAKEN_STARTUP_DELAY_JITTER)
            _startup_total  = KRAKEN_STARTUP_DELAY_SECONDS + _startup_jitter
            logger.info(f"   ⏳ Waiting {_startup_total:.1f}s before Kraken connection test (jitter={_startup_jitter:.1f}s)...")
            time.sleep(_startup_total)
            logger.info(f"   ✅ Startup delay complete, testing Kraken connection...")

            # ── Deterministic nonce kernel ─────────────────────────────────────
            # No probe/resync/jump calibration during runtime startup.
            # Nonce mutation is limited to DistributedNonceManager.get_nonce().
            logger.info(
                "   ✅ Deterministic nonce kernel active for %s — "
                "probe/resync handshake disabled",
                cred_label,
            )
            if self.account_type == AccountType.PLATFORM:
                _KRAKEN_STARTUP_FSM.mark_nonce_ready()

            # Test connection by fetching account balance.
            # Deterministic kernel uses distributed monotonic nonce issuance only.
            # Single attempt here; outer reconnect logic handles retries.
            max_attempts = 1
            base_delay = 5.0        # exponential backoff for normal errors
            lockout_base_delay = 120.0  # 2 min per step for "Temporary lockout"
            last_error_was_lockout = False
            last_error_was_nonce = False

            for attempt in range(1, max_attempts + 1):
                try:
                    # Log connection attempt at INFO level so users can see progress
                    if attempt == 1:
                        logger.info("🔌 RECONNECT [%s] attempt %d/%d — connecting to Kraken…",
                                    cred_label, attempt, max_attempts)

                    if attempt > 1:
                        if last_error_was_lockout:
                            delay = lockout_base_delay * (attempt - 1)
                            logger.warning(
                                "🔄 RECONNECT [%s] attempt %d/%d in %.0fs (lockout backoff)",
                                cred_label, attempt, max_attempts, delay,
                            )
                        elif last_error_was_nonce:
                            delay = 5.0
                            logger.warning(
                                "🔄 RECONNECT [%s] attempt %d/%d in %.0fs (nonce recovery)",
                                cred_label, attempt, max_attempts, delay,
                            )
                        else:
                            delay = base_delay * (2 ** (attempt - 2))
                            logger.info(
                                "🔄 RECONNECT [%s] attempt %d/%d in %.0fs",
                                cred_label, attempt, max_attempts, delay,
                            )
                        time.sleep(delay)

                    # The _nonce_monotonic() function automatically handles nonce generation
                    # with guaranteed strict monotonic increase. No manual nonce refresh needed.
                    # It will be called automatically by krakenex when query_private() is invoked.
                    # CRITICAL: Use _kraken_private_call() wrapper to serialize API calls
                    # Use MONITORING category for balance checks (conservative rate limiting)
                    balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
                    self._connection_stage = "authenticated_balance"
                    balance = self._kraken_private_call('Balance', category=balance_category)

                    if balance and 'error' in balance:
                        if balance['error']:
                            error_msgs = ', '.join(balance['error'])

                            # Resolve a canonical authentication failure reason from the Kraken error array.
                            # Kraken returns errors in the format ['EAPI:Invalid key', ...].
                            _canonical_reason = _kraken_canonical_auth_reason(balance['error'])

                            # Check if it's a permission error (EGeneral:Permission denied, EAPI:Invalid permission, etc.)
                            is_permission_error = any(keyword in error_msgs.lower() for keyword in [
                                'permission denied', 'egeneral:permission',
                                'eapi:invalid permission', 'insufficient permission'
                            ])

                            if is_permission_error:
                                self.last_connection_error = (
                                    f"{_canonical_reason}: {error_msgs}"
                                    if _canonical_reason else f"Permission denied: {error_msgs}"
                                )
                                logger.error(
                                    "❌ Kraken connection test failed [%s] reason=%s: %s",
                                    cred_label, _canonical_reason or "PERMISSION_DENIED", error_msgs,
                                )

                                # Track this account as failed due to permission error for this session
                                # The cache will be automatically cleared if valid credentials are detected later
                                # Thread-safe update using class-level lock
                                with KrakenBroker._permission_errors_lock:
                                    KrakenBroker._permission_failed_accounts.add(cred_label)

                                    # Only log detailed permission error instructions ONCE GLOBALLY
                                    # After the first account with permission error, subsequent accounts
                                    # get a brief reference message instead of full instructions
                                    # This prevents log spam when multiple users have permission errors
                                    if not KrakenBroker._permission_error_details_logged:
                                        KrakenBroker._permission_error_details_logged = True
                                        should_log_details = True
                                    else:
                                        should_log_details = False

                                if should_log_details:
                                    logger.error("   ⚠️  API KEY PERMISSION ERROR")
                                    logger.error("   Your Kraken API key does not have the required permissions.")
                                    logger.warning("")
                                    logger.warning("   🔧 FIX #1 — Ensure you're using KRAKEN PLATFORM keys")
                                    logger.warning("      Environment variables: KRAKEN_PLATFORM_API_KEY / KRAKEN_PLATFORM_API_SECRET")
                                    logger.warning("      (Not legacy KRAKEN_API_KEY)")
                                    logger.warning("")
                                    logger.warning("   🔧 FIX #2 — Fix Kraken API permissions (mandatory):")
                                    logger.warning("   1. Go to https://www.kraken.com/u/security/api")
                                    logger.warning("   2. Find your API key and edit its permissions")
                                    logger.warning("   3. Enable these permissions:")
                                    logger.warning("      ✅ Query Funds (required to check balance)")
                                    logger.warning("      ✅ Query Open Orders & Trades (required for position tracking)")
                                    logger.warning("      ✅ Query Closed Orders & Trades (required for trade history)")
                                    logger.warning("      ✅ Create & Modify Orders (required to place trades)")
                                    logger.warning("      ✅ Cancel/Close Orders (required for stop losses)")
                                    logger.warning("   4. Save changes and restart the bot")
                                    logger.warning("")
                                    logger.warning("   🔧 FIX #3 — Confirm Kraken key type:")
                                    logger.warning("      ✅ Must be Classic API key (NOT OAuth or App key)")
                                    logger.warning("      To create: Settings > API > Generate New Key")
                                    logger.warning("")
                                    logger.warning("   🔧 FIX #4 — Nonce handling (auto-fixed):")
                                    logger.warning("      ✅ Bot uses microsecond-precision nonces (monotonically increasing)")
                                    logger.warning("      ✅ If nonce errors persist, check system clock (use NTP sync)")
                                    logger.warning("")
                                    logger.warning("   For security, do NOT enable 'Withdraw Funds' permission")
                                    logger.warning("   📖 See API_CREDENTIALS_GUIDE.md for detailed instructions")
                                    # Flush handlers to ensure all permission error messages appear together
                                    # CRITICAL: Flush root 'nija' logger handlers, not child logger (which has no handlers)
                                    for handler in _root_logger.handlers:
                                        handler.flush()
                                else:
                                    logger.error("   ⚠️  API KEY PERMISSION ERROR")
                                    logger.error("   Your Kraken API key does not have the required permissions.")
                                    logger.error("   🔧 FIX: Must use Classic API key with Query/Create/Cancel Orders permissions")
                                    logger.error("   https://www.kraken.com/u/security/api")
                                    logger.error("   📖 See API_CREDENTIALS_GUIDE.md for detailed instructions")

                                return False

                            # Check if error is retryable (rate limiting, network issues, 403 errors, nonce errors, lockout, etc.)
                            # CRITICAL: Include "invalid nonce" and "lockout" as retryable errors
                            # Invalid nonce errors can happen due to:
                            # - Clock drift/NTP adjustments
                            # - Rapid consecutive requests
                            # - Previous failed requests leaving the nonce counter in inconsistent state
                            # The microsecond-based nonce generator should fix this, but we still retry
                            # to handle edge cases and transient issues.
                            #
                            # "Temporary lockout" errors require special handling with longer delays (minutes, not seconds)
                            # "Invalid nonce" errors require moderate delays (30s increments) and aggressive nonce jumps (10x)
                            is_lockout_error = 'lockout' in error_msgs.lower()
                            # Be specific about nonce errors - match exact Kraken error messages
                            is_nonce_error = any(keyword in error_msgs.lower() for keyword in [
                                'invalid nonce', 'eapi:invalid nonce', 'nonce window'
                            ])
                            is_retryable = is_lockout_error or is_nonce_error or any(keyword in error_msgs.lower() for keyword in [
                                'timeout', 'connection', 'network', 'rate limit',
                                'too many requests', 'service unavailable',
                                '503', '504', '429', '403', 'forbidden',
                                'too many errors', 'temporary', 'try again'
                            ])

                            if is_retryable and attempt < max_attempts:
                                # Set flags for special error types to use appropriate delays on next retry
                                last_error_was_lockout = is_lockout_error
                                last_error_was_nonce = is_nonce_error and not is_lockout_error  # Lockout takes precedence

                                if is_nonce_error:
                                    self._record_nonce_error()

                                # ── Structured logging for nonce / auth / reconnect ───────────
                                if is_nonce_error:
                                    # Always warn on nonce errors — they indicate a real sync issue
                                    try:
                                        from bot.kraken_nonce_diagnostics import nonce_error_diagnostic
                                    except ImportError:
                                        from kraken_nonce_diagnostics import nonce_error_diagnostic
                                    _nonce_state = nonce_error_diagnostic(self, parenthesized=False)
                                    logger.warning(
                                        "⚠️  NONCE ERROR [%s] attempt %d/%d: %s%s — "
                                        "nonce rejected; investigate credential-scoped nonce authority",
                                        cred_label, attempt, max_attempts,
                                        error_msgs, _nonce_state,
                                    )
                                elif is_lockout_error:
                                    logger.warning(
                                        "⚠️  AUTH/LOCKOUT [%s] attempt %d/%d: %s",
                                        cred_label, attempt, max_attempts, error_msgs,
                                    )
                                else:
                                    logger.info(
                                        "🔄 RECONNECT [%s] attempt %d/%d retrying: %s",
                                        cred_label, attempt, max_attempts, error_msgs,
                                    )
                                continue
                            else:
                                _reason = _canonical_reason or (
                                    "NONCE_REJECTED" if is_nonce_error else
                                    "AUTH_LOCKOUT" if is_lockout_error else
                                    "KRAKEN_API_ERROR"
                                )
                                self.last_connection_error = f"{_reason}: {error_msgs}"
                                if is_nonce_error:
                                    try:
                                        from bot.kraken_nonce_diagnostics import nonce_error_diagnostic
                                    except ImportError:
                                        from kraken_nonce_diagnostics import nonce_error_diagnostic
                                    _nonce_state = nonce_error_diagnostic(self, parenthesized=True)
                                    logger.error(
                                        "❌ NONCE ERROR [%s] reason=%s all %d attempts exhausted: %s%s",
                                        cred_label, _reason, max_attempts, error_msgs, _nonce_state,
                                    )
                                elif is_lockout_error:
                                    # Do not include raw credential variable names — log account label only
                                    logger.error(
                                        "❌ AUTH FAILURE [%s] reason=%s: %s",
                                        cred_label, _reason, error_msgs,
                                    )
                                else:
                                    logger.error(
                                        "❌ Kraken connection test failed [%s] reason=%s: %s",
                                        cred_label, _reason, error_msgs,
                                    )
                                return False

                    if (isinstance(balance, dict) and balance.get('error') == []
                            and isinstance(balance.get('result'), dict)):
                        self._connection_stage = "balance_hydration"
                        self._has_balance_payload = True
                        # Avoid a transient connected/ready mismatch for PLATFORM:
                        # keep connected False until startup capital gate is ready.
                        self.connected = self.account_type != AccountType.PLATFORM

                        # Record success — resets the consecutive-error counter
                        self._record_nonce_success()

                        if attempt > 1:
                            logger.info(f"✅ Connected to Kraken Pro API ({cred_label}) (succeeded on attempt {attempt})")

                        logger.info("=" * 70)
                        # Display "PLATFORM KRAKEN CONNECTED" for platform accounts, "USER KRAKEN CONNECTED" for users
                        if cred_label == "PLATFORM":
                            logger.info("✅ PLATFORM KRAKEN CONNECTED")
                        else:
                            logger.info(f"✅ KRAKEN CONNECTED ({cred_label})")
                        logger.info("=" * 70)

                        # Log USD/USDT balance
                        result = balance.get('result', {})
                        usd_balance = float(result.get('ZUSD', 0))  # Kraken uses ZUSD for USD
                        usdt_balance = float(result.get('USDT', 0))

                        total = usd_balance + usdt_balance
                        self._record_authenticated_available_cash(usd_balance, usdt_balance)

                        # FIX (Jan 23, 2026): Calculate held funds to get total account equity
                        # This ensures EXIT-ONLY mode is based on total funds (available + held)
                        # not just available balance, matching the logic in get_account_balance()
                        # Note: get_account_balance() also fetches TradeBalance to calculate held funds
                        balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
                        trade_balance = self._kraken_private_call('TradeBalance', {'asset': 'ZUSD'}, category=balance_category)
                        held_amount = 0.0

                        if trade_balance and 'result' in trade_balance:
                            tb_result = trade_balance['result']
                            # equivalent_balance = total balance including held orders
                            # trade_balance_free = free margin available
                            # held = equivalent_balance - trade_balance_free
                            equivalent_balance = float(tb_result.get('eb', 0))
                            trade_balance_free = float(tb_result.get('tb', 0))
                            held_amount = equivalent_balance - trade_balance_free if equivalent_balance > trade_balance_free else 0.0

                        # Calculate total funds (available + held) for minimum balance check
                        total_funds = total + held_amount

                        # CRITICAL FIX: Cache the balance fetched during connection
                        # This prevents redundant API calls when get_account_balance() is called immediately after connect()
                        # Reduces startup time and prevents potential rate limiting issues
                        self._last_known_balance = total_funds
                        logger.info(f"ACCOUNT BALANCE HYDRATED: {total_funds}")
                        self._log_account_hydrated_gate()
                        self._balance_last_updated = time.time()
                        self.balance_cache["kraken"] = total_funds

                        # Platform CapitalAuthority is strictly PLATFORM-scoped.
                        # USER Kraken accounts are independently capitalized and must
                        # never overwrite the shared platform "kraken" source.
                        _feed_kraken_platform_capital_authority(self, total_funds)

                        kraken_connect_raw = {
                            "usd": usd_balance,
                            "usdt": usdt_balance,
                            "trading_balance": total,
                            "usd_held": held_amount,
                            "usdt_held": 0.0,
                            "total_held": held_amount,
                            "total_funds": total_funds,
                        }
                        _log_balance_snapshot(
                            account_label=f"kraken:{self.account_identifier}",
                            source="connect:Balance+TradeBalance",
                            usd_available=usd_balance,
                            secondary_available=usdt_balance,
                            secondary_label="USDT",
                            usd_held=held_amount,
                            secondary_held=0.0,
                            raw_balances=kraken_connect_raw,
                            emit_info=True,
                            emit_critical=True,
                        )
                        if (NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES
                                and not getattr(self, "_capital_gate_override_logged", False)):
                            logger.warning(
                                "🧪 NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES=1 is enabled for this run "
                                "(Kraken BUY minimum-capital gate override active)"
                            )
                            self._capital_gate_override_logged = True

                        # Initialize Kraken rate profile based on account balance (Jan 23, 2026)
                        # Separate entry/exit/monitoring API budgets for optimal performance
                        # Use total_funds for rate profile selection to match actual capital capacity
                        if get_kraken_rate_profile is not None and KrakenRateMode is not None:
                            # Auto-select rate mode based on account balance.
                            # MICRO_CAP = $20-$50  (30s entry / 60s monitoring — single position)
                            # SMALL_CAP  = $50-$500  (5s entry / 10s monitoring — multi-position)
                            # STANDARD   = $500-$1000
                            # AGGRESSIVE = $1000+
                            self._kraken_rate_profile = get_kraken_rate_profile(account_balance=total_funds)
                            self._kraken_rate_mode = (
                                KrakenRateMode.MICRO_CAP if total_funds < 50.0
                                else KrakenRateMode.SMALL_CAP if total_funds < 500.0
                                else KrakenRateMode.STANDARD if total_funds < 1000.0
                                else KrakenRateMode.AGGRESSIVE
                            )
                            logger.info(f"   📊 Rate Profile: {self._kraken_rate_profile['name']}")
                            logger.info(f"      Entry: {self._kraken_rate_profile['entry']['min_interval_seconds']:.1f}s interval")
                            logger.info(f"      Monitoring: {self._kraken_rate_profile['monitoring']['min_interval_seconds']:.1f}s interval")
                        else:
                            logger.debug(f"   ⚠️  Kraken rate profiles not available, using default rate limiting")

                        # Check minimum balance requirement for Kraken
                        # Kraken is PRIMARY engine for small accounts ($25+)
                        # FIX 2: FORCED EXIT OVERRIDES - Allow connection even when balance < minimum
                        # This enables emergency sells to close losing positions
                        # FIX (Jan 23, 2026): Use total_funds (available + held) for minimum check
                        #
                        # Diagnostic capital-gate lifts are simulation-only.  In live mode a
                        # pricing miss or sub-minimum balance must remain EXIT-ONLY.
                        _is_platform_acct = getattr(self, 'account_type', None) == AccountType.PLATFORM
                        _lift_gate = (
                            NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES
                            or (NIJA_PLATFORM_LIFT_CAPITAL_GATES and _is_platform_acct)
                        )
                        if total_funds < KRAKEN_MINIMUM_BALANCE and not _lift_gate:
                            logger.warning("=" * 70)
                            logger.warning("⚠️ KRAKEN: Account balance below minimum for NEW ENTRIES")
                            logger.warning("=" * 70)
                            logger.warning(f"   Available balance: ${total:.2f}")
                            logger.warning(f"   Total funds (incl. held): ${total_funds:.2f}")
                            logger.warning(f"   Minimum for entries: ${KRAKEN_MINIMUM_BALANCE:.2f}")
                            logger.warning(f"   ")
                            logger.warning(f"   📋 Trading Mode: EXIT-ONLY")
                            logger.warning(f"      ✅ Can SELL (close positions)")
                            logger.warning(f"      ❌ Cannot BUY (new entries blocked)")
                            logger.warning(f"   ")
                            logger.warning(f"   💡 Solution: Fund account to at least ${KRAKEN_MINIMUM_BALANCE:.2f}")
                            logger.warning(f"      Kraken is the best choice for small accounts (4x lower fees)")
                            logger.warning(f"   ")
                            logger.warning(f"   ✅ Kraken connection maintained for emergency exits")
                            logger.warning("=" * 70)

                            # Mark as EXIT-ONLY mode (not fully disabled)
                            self.exit_only_mode = True
                            # Keep connected = True so sells can execute
                            self.connected = True
                        else:
                            # Normal mode - full trading allowed
                            self.exit_only_mode = False
                            if total_funds < KRAKEN_MINIMUM_BALANCE and _lift_gate:
                                if _is_platform_acct and NIJA_PLATFORM_LIFT_CAPITAL_GATES:
                                    logger.info(
                                        "🏦 PLATFORM ACCOUNT: capital gate lifted — platform account "
                                        "will trade with total holdings $%.2f (cash $%.2f + crypto $%.2f). "
                                        "Set NIJA_PLATFORM_LIFT_CAPITAL_GATES=false to disable.",
                                        total_funds, total, max(0.0, total_funds - total),
                                    )
                                else:
                                    logger.warning(
                                        "⚠️ NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES=1: allowing Kraken BUY entries "
                                        "below minimum balance for test validation "
                                        "(total_funds=$%.2f, minimum=$%.2f)",
                                        total_funds, KRAKEN_MINIMUM_BALANCE,
                                    )

                        logger.info("=" * 70)

                        # CRITICAL FIX (Jan 23, 2026): Initialize market data right after connection
                        # Fetch minimum volumes for all trading pairs to prevent order rejections
                        self._initialize_kraken_market_data()

                        # Post-connection cooldown — originally 10 s to let nonces "settle".
                        # With the server-anchored next_nonce() formula every subsequent
                        # nonce is independently floored to server_time + offset, so there
                        # is no stale-nonce window to wait out.  Default is now 0 s;
                        # operators can restore a delay via NIJA_KRAKEN_POST_CONNECT_DELAY_S
                        # if they observe nonce collisions with an unusually fast caller.
                        post_connection_delay: float = _float_env("NIJA_KRAKEN_POST_CONNECT_DELAY_S", 0.0)
                        if post_connection_delay > 0:
                            logger.info(
                                "   ⏳ Post-connection cooldown: %.1fs "
                                "(NIJA_KRAKEN_POST_CONNECT_DELAY_S)...",
                                post_connection_delay,
                            )
                            time.sleep(post_connection_delay)
                        else:
                            logger.debug("   ✅ Post-connection cooldown skipped (server-anchored nonce)")

                        # CONNECTION STABILITY: Register broker and start watchdog
                        if self._connection_stability_manager is not None:
                            self._connection_stability_manager.register_broker(
                                broker=self,
                                reconnect_fn=self.connect,
                            )
                            # Register reconnect hooks once so every subsequent
                            # DOWN→UP reconnect automatically:
                            #   1. Resets _connection_already_complete and broker.connected
                            #      so the full connect routine runs (pre-reconnect hook).
                            #   2. Validates and resyncs nonce state after the
                            #      connection is re-established (post-reconnect hook).
                            if not getattr(self, "_nonce_resync_hook_registered", False):
                                # Pre-reconnect: reset connection guard so connect()
                                # runs the full handshake instead of returning early.
                                # For PLATFORM accounts: also reset broker.connected so
                                # the `_already_done` guard (FSM.is_connected AND
                                # self.connected) allows the handshake to proceed.
                                def _reset_connection_guard(
                                    _broker_ref=self,
                                ) -> None:
                                    _broker_ref._connection_already_complete = False
                                    _broker_ref.connected = False
                                    logger.info(
                                        "🔄 [NonceResync:%s] Connection guard reset — "
                                        "full reconnect handshake will run",
                                        _broker_ref.account_identifier,
                                    )

                                self._connection_stability_manager.register_pre_reconnect_hook(
                                    _reset_connection_guard
                                )
                                # Post-reconnect: validate and resync nonce state.
                                self._connection_stability_manager.register_reconnect_hook(
                                    self._nonce_reconnect_resync
                                )
                                self._nonce_resync_hook_registered = True
                                logger.info(
                                    "✅ [NonceResync:%s] Nonce reconnect resync hook registered",
                                    self.account_identifier,
                                )
                            self._connection_stability_manager.mark_connected()
                            self._connection_stability_manager.start_watchdog()

                        # Mark handshake as complete so future calls to connect()
                        # return immediately without re-running the full routine.
                        self._connection_already_complete = True

                        # For PLATFORM: one atomic FSM transition replaces the
                        # three-write race (_connection_already_complete bool +
                        # _platform_ready_flag bool + _PLATFORM_KRAKEN_READY event)
                        # that previously had a partial-state window between writes.
                        # event = truth: mark_connected() is the single authoritative write;
                        # all readers derive their answer from the FSM.
                        if self.account_type == AccountType.PLATFORM:
                            # FIX: Mark connected immediately after successful private API
                            # interaction (balance fetch above succeeded).  Calling
                            # mark_connected() BEFORE resolve_startup_capital_invariant()
                            # breaks the circular dependency where:
                            #   is_platform_connected() → _KRAKEN_STARTUP_FSM.is_connected
                            #   → False (mark_connected not yet called)
                            #   → broker excluded from broker_map
                            #   → valid_brokers=0 → capital_ready=False
                            #   → mark_connected() never fires  ← deadlock
                            # Rule: if private API works → broker IS connected.
                            self.connected = True
                            _KRAKEN_STARTUP_FSM.mark_nonce_ready()
                            _KRAKEN_STARTUP_FSM.mark_connected()
                            logger.info(
                                "✅ PLATFORM Kraken broker marked CONNECTED "
                                "(private API succeeded — capital resolution follows)"
                            )
                            # Advance MABM ConnectionState to CONNECTED immediately so
                            # is_platform_connected() callers see the correct state without
                            # waiting for the lazy _transition_platform_state sync.
                            # _mark_platform_connected() also triggers _on_platform_ready()
                            # which kicks off the capital bootstrap convergence pipeline.
                            try:
                                try:
                                    from bot.multi_account_broker_manager import (
                                        multi_account_broker_manager as _mabm_conn_adv,
                                    )
                                except ImportError:
                                    from multi_account_broker_manager import (  # type: ignore[import]
                                        multi_account_broker_manager as _mabm_conn_adv,
                                    )
                                if _mabm_conn_adv is not None:
                                    _mabm_conn_adv._mark_platform_connected(BrokerType.KRAKEN)
                                    logger.info(
                                        "✅ PLATFORM Kraken: MABM ConnectionState advanced to CONNECTED"
                                    )
                            except Exception as _adv_err:
                                logger.warning(
                                    "⚠️ MABM ConnectionState advance non-fatal: %s", _adv_err
                                )

                            _capital_ready = False
                            _capital_refresh_deferred = False
                            _cap_total = 0.0
                            _valid = 0
                            try:
                                # Event-driven startup gate:
                                # resolve capital authority now that the broker is
                                # properly marked connected so is_platform_connected()
                                # returns True and the broker is eligible for broker_map.
                                try:
                                    from bot.multi_account_broker_manager import (
                                        multi_account_broker_manager as _mabm_startup,
                                    )
                                except ImportError:
                                    from multi_account_broker_manager import (  # type: ignore[import]
                                        multi_account_broker_manager as _mabm_startup,
                                    )
                                if _mabm_startup is not None:
                                    # Fix 2: State transition guard — advance BrokerPayloadFSM to
                                    # PAYLOAD_READY before resolve_startup_capital_invariant so that
                                    # eligible_brokers = ["kraken"] is only populated after the payload
                                    # guard is satisfied (FSM: REGISTERED → PAYLOAD_READY).
                                    _payload_fsm = getattr(
                                        _mabm_startup, "_broker_payload_fsm", {}
                                    ).get(BrokerType.KRAKEN)
                                    if _payload_fsm is not None and not _payload_fsm.is_payload_ready:
                                        _payload_fsm.mark_payload_ready()
                                        logger.info(
                                            "[BrokerPayloadFSM] broker=kraken → PAYLOAD_READY "
                                            "(balance payload confirmed in connect())"
                                        )
                                    # Do not run the blocking startup invariant until
                                    # broker registration has been finalized by MABM.
                                    # Calling it here (inside broker connect) can spin
                                    # for 30s on "broker registration not complete".
                                    _registration_finalized = False
                                    try:
                                        _registration_finalized = bool(
                                            _mabm_startup.has_attempted_connections()
                                        )
                                    except Exception:
                                        _registration_finalized = False

                                    if _registration_finalized:
                                        _cap = _mabm_startup.resolve_startup_capital_invariant(
                                            trigger="kraken_platform_connect"
                                        )
                                        _capital_ready = bool(_cap.get("ready", 0.0))
                                        _cap_total = float(_cap.get("total_capital", 0.0))
                                        _valid = int(_cap.get("valid_brokers", 0.0))
                                    else:
                                        _capital_refresh_deferred = True
                                        logger.info(
                                            "⏳ PLATFORM Kraken connected; deferring startup capital "
                                            "invariant until broker registration finalizes"
                                        )
                            except Exception as _cap_err:
                                logger.warning(
                                    "⚠️ CapitalAuthority startup refresh unavailable: %s",
                                    _cap_err,
                                )

                            if _capital_ready:
                                _KRAKEN_STARTUP_FSM.mark_capital_ready()
                                logger.info(
                                    "✅ PLATFORM Kraken connected + capital READY "
                                    "(brokers=%d total=$%.2f) — USER accounts may now connect.",
                                    _valid, _cap_total,
                                )
                            elif _capital_refresh_deferred:
                                logger.info(
                                    "⏳ PLATFORM Kraken connected; startup capital invariant deferred "
                                    "until broker registration finalizes"
                                )
                            else:
                                logger.warning(
                                    "⏳ PLATFORM Kraken connected; CapitalAuthority not ready yet "
                                    "(valid_brokers=%d total=$%.2f) — awaiting bootstrap convergence",
                                    _valid, _cap_total,
                                )
                            # If the platform was previously quarantined due to nonce poisoning
                            # and has now successfully reconnected (implying a key rotation + resync
                            # completed), automatically lift the quarantine so new entries are
                            # re-enabled without requiring a full bot restart.
                            if _kraken_quarantine_active:
                                logger.warning(
                                    "🔓 PLATFORM Kraken reconnected while quarantine was active — "
                                    "lifting quarantine now."
                                )
                                clear_kraken_broker_quarantine()

                        return True
                    else:
                        # No result, but could be retryable
                        error_msg = "No balance data returned"
                        if attempt < max_attempts:
                            logger.warning(f"⚠️  Kraken connection attempt {attempt}/{max_attempts} failed (retryable): {error_msg}")
                            continue
                        else:
                            self.last_connection_error = error_msg
                            logger.error(f"❌ Kraken connection test failed: {error_msg}")
                            return False

                except Exception as e:
                    error_msg = str(e)
                    error_msg_lower = error_msg.lower()
                    self.connected = False

                    # Detect HTTP errors from the requests library and log the status code.
                    _http_status: Optional[int] = None
                    try:
                        _resp = getattr(e, 'response', None)
                        if _resp is not None and hasattr(_resp, 'status_code'):
                            _http_status = int(_resp.status_code)
                    except Exception:
                        pass
                    if _http_status is not None:
                        logger.error(
                            "❌ Kraken HTTP error [%s]: status=%d — %s",
                            cred_label, _http_status, error_msg,
                        )

                    # Hard stop: another process owns this Kraken API key's
                    # process-lifetime nonce lock.  This instance may look
                    # "logically configured" but is physically blocked from
                    # safely issuing private Kraken requests until the
                    # duplicate process is stopped.
                    is_nonce_lock_conflict = any(
                        error_keyword in error_msg_lower
                        for error_keyword in _KRAKEN_NONCE_LOCK_ERROR_FRAGMENTS
                    )
                    if is_nonce_lock_conflict:
                        self.last_connection_error = (
                            "PHYSICALLY_BLOCKED_NONCE_LOCK: another running NIJA "
                            "instance holds the process-level nonce lock for this key"
                        )
                        logger.critical(
                            "🚫 Kraken connect blocked (%s): logically configured but physically "
                            "blocked by another NIJA instance holding the process-level nonce "
                            "lock. Stop duplicate deployments/processes and retry.",
                            cred_label,
                        )
                        return False

                    # Check if this is a timeout or connection error from requests library
                    # These errors should be logged clearly and are always retryable
                    # Use the module-level flag to avoid repeated import attempts
                    # NOTE: The imported exception classes (Timeout, etc.) are only defined when
                    # REQUESTS_TIMEOUT_EXCEPTIONS_AVAILABLE is True, so they're only used inside that branch
                    if REQUESTS_TIMEOUT_EXCEPTIONS_AVAILABLE:
                        # Include both timeout and connection errors (network issues)
                        # Note: Using RequestsConnectionError alias to avoid shadowing built-in ConnectionError
                        timeout_exception_types = tuple(
                            exc for exc in (
                                globals().get('Timeout'),
                                globals().get('ReadTimeout'),
                                globals().get('ConnectTimeout'),
                                globals().get('RequestsConnectionError'),
                            )
                            if exc is not None
                        )
                        is_timeout_error = bool(timeout_exception_types) and isinstance(e, timeout_exception_types)
                    else:
                        # Fallback to string matching if requests isn't available
                        is_timeout_error = (
                            'timeout' in error_msg.lower() or
                            'timed out' in error_msg.lower() or
                            'connection' in error_msg.lower()
                        )

                    if is_timeout_error:
                        # Timeout/connection errors are common and expected - log at INFO level, not ERROR
                        # After logging, we 'continue' to the next iteration which applies exponential
                        # backoff via the retry delay logic at the top of the loop
                        if attempt < max_attempts:
                            logger.info(f"   ⏱️  Connection timeout/network error ({cred_label}) - attempt {attempt}/{max_attempts}")
                            logger.info(f"   Will retry with exponential backoff...")
                            continue  # Jump to next iteration, which adds delay before retry
                        else:
                            self.last_connection_error = "NETWORK_TIMEOUT: Connection timeout or network error (API unresponsive)"
                            logger.warning(f"⚠️  Kraken connection failed after {max_attempts} timeout attempts reason=NETWORK_TIMEOUT")
                            logger.warning(f"   The Kraken API may be experiencing issues or network connectivity problems")
                            logger.warning(f"   Will try again on next connection cycle")
                            return False

                    # CRITICAL FIX: Check if this is a permission error in the exception path
                    # Permission errors can also be raised as exceptions by krakenex/pykrakenapi
                    is_permission_error = any(keyword in error_msg.lower() for keyword in [
                        'permission denied', 'egeneral:permission',
                        'eapi:invalid permission', 'insufficient permission'
                    ])

                    if is_permission_error:
                        _exc_canonical = _kraken_canonical_auth_reason_from_str(error_msg) or "PERMISSION_DENIED"
                        self.last_connection_error = f"{_exc_canonical}: {error_msg}"
                        logger.error(
                            "❌ Kraken connection test failed [%s] reason=%s: %s",
                            cred_label, _exc_canonical, error_msg,
                        )
                        # Preserve full traceback for auth exceptions
                        logger.exception(
                            "   Traceback for Kraken auth exception [%s]:", cred_label,
                        )

                        # Track this account as failed due to permission error for this session
                        # The cache will be automatically cleared if valid credentials are detected later
                        # Thread-safe update using class-level lock
                        with KrakenBroker._permission_errors_lock:
                            KrakenBroker._permission_failed_accounts.add(cred_label)

                            # Only log detailed instructions ONCE GLOBALLY (not once per account)
                            # This prevents log spam when multiple users have permission errors
                            if not KrakenBroker._permission_error_details_logged:
                                KrakenBroker._permission_error_details_logged = True
                                should_log_details = True
                            else:
                                should_log_details = False

                        if should_log_details:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR")
                            logger.error("   Your Kraken API key does not have the required permissions.")
                            logger.warning("")
                            logger.warning("   🔧 FIX #1 — Ensure you're using KRAKEN PLATFORM keys")
                            logger.warning("      Environment variables: KRAKEN_PLATFORM_API_KEY / KRAKEN_PLATFORM_API_SECRET")
                            logger.warning("      (Not legacy KRAKEN_API_KEY)")
                            logger.warning("")
                            logger.warning("   🔧 FIX #2 — Fix Kraken API permissions (mandatory):")
                            logger.warning("   1. Go to https://www.kraken.com/u/security/api")
                            logger.warning("   2. Find your API key and edit its permissions")
                            logger.warning("   3. Enable these permissions:")
                            logger.warning("      ✅ Query Funds (required to check balance)")
                            logger.warning("      ✅ Query Open Orders & Trades (required for position tracking)")
                            logger.warning("      ✅ Query Closed Orders & Trades (required for trade history)")
                            logger.warning("      ✅ Create & Modify Orders (required to place trades)")
                            logger.warning("      ✅ Cancel/Close Orders (required for stop losses)")
                            logger.warning("   4. Save changes and restart the bot")
                            logger.warning("")
                            logger.warning("   🔧 FIX #3 — Confirm Kraken key type:")
                            logger.warning("      ✅ Must be Classic API key (NOT OAuth or App key)")
                            logger.warning("      To create: Settings > API > Generate New Key")
                            logger.warning("")
                            logger.warning("   🔧 FIX #4 — Nonce handling (auto-fixed):")
                            logger.warning("      ✅ Bot uses microsecond-precision nonces (monotonically increasing)")
                            logger.warning("      ✅ If nonce errors persist, check system clock (use NTP sync)")
                            logger.warning("")
                            logger.warning("   For security, do NOT enable 'Withdraw Funds' permission")
                            logger.warning("   📖 See API_CREDENTIALS_GUIDE.md for detailed instructions")
                            # Flush handlers to ensure all permission error messages appear together
                            # CRITICAL: Flush root 'nija' logger handlers, not child logger (which has no handlers)
                            for handler in _root_logger.handlers:
                                handler.flush()
                        else:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR")
                            logger.error("   Your Kraken API key does not have the required permissions.")
                            logger.error("   🔧 FIX: Must use Classic API key with Query/Create/Cancel Orders permissions")
                            logger.error("   https://www.kraken.com/u/security/api")
                            logger.error("   📖 See API_CREDENTIALS_GUIDE.md for detailed instructions")

                        return False

                    # Check if error is retryable (rate limiting, network issues, 403 errors, nonce errors, lockout, etc.)
                    # CRITICAL: Include "invalid nonce" and "lockout" as retryable errors
                    # Invalid nonce errors can happen due to:
                    # - Clock drift/NTP adjustments
                    # - Rapid consecutive requests
                    # - Previous failed requests leaving the nonce counter in inconsistent state
                    # The microsecond-based nonce generator should fix this, but we still retry
                    # to handle edge cases and transient issues.
                    #
                    # "Temporary lockout" errors require special handling with longer delays (minutes, not seconds)
                    # "Invalid nonce" errors require moderate delays (30s increments) and aggressive nonce jumps (10x)
                    is_lockout_error = 'lockout' in error_msg.lower()
                    # Be specific about nonce errors - match exact Kraken error messages
                    is_nonce_error = any(keyword in error_msg.lower() for keyword in [
                        'invalid nonce', 'eapi:invalid nonce', 'nonce window'
                    ])
                    is_retryable = is_lockout_error or is_nonce_error or any(keyword in error_msg.lower() for keyword in [
                        'timeout', 'connection', 'network', 'rate limit',
                        'too many requests', 'service unavailable',
                        '503', '504', '429', '403', 'forbidden',
                        'too many errors', 'temporary', 'try again',
                        'remote end closed', 'remotedisconnected',  # keep-alive reset
                        'connection reset', 'broken pipe',
                    ])

                    if is_retryable and attempt < max_attempts:
                        # Set flags for special error types to use appropriate delays on next retry
                        last_error_was_lockout = is_lockout_error
                        last_error_was_nonce = is_nonce_error and not is_lockout_error  # Lockout takes precedence

                        if is_nonce_error:
                            self._record_nonce_error()

                        # Log retryable errors appropriately:
                        # - Timeout errors: Already logged above (special case)
                        # - Nonce errors: Log at INFO level (transient, will auto-retry)
                        # - Lockout/other errors: Log at WARNING on first attempt, INFO on retries
                        error_type = "lockout" if is_lockout_error else "nonce" if is_nonce_error else "retryable"

                        # For nonce errors, log at INFO level so users see progress
                        if is_nonce_error:
                            logger.info(f"   🔄 Kraken ({cred_label}) nonce error - auto-retry (attempt {attempt}/{max_attempts})")
                        # For lockout/other errors, log at WARNING on first attempt, INFO on retries
                        elif attempt == 1:
                            logger.warning(f"⚠️  Kraken ({cred_label}) attempt {attempt}/{max_attempts} failed ({error_type}): {error_msg}")
                        # All retries after first attempt: INFO level for visibility
                        else:
                            logger.info(f"   🔄 Kraken ({cred_label}) retry {attempt}/{max_attempts} ({error_type})")
                        continue
                    else:
                        # Handle errors gracefully for non-retryable or final attempt.
                        # Emit a canonical reason code and preserve the full traceback.
                        error_str = error_msg.lower()
                        _exc_canonical = _kraken_canonical_auth_reason_from_str(error_msg)
                        if not _exc_canonical:
                            _exc_canonical = (
                                "INVALID_API_KEY" if ('api' in error_str and 'key' in error_str) else
                                "INVALID_SIGNATURE" if ('signature' in error_str) else
                                "NETWORK_TIMEOUT" if ('connection' in error_str or 'network' in error_str or 'timeout' in error_str) else
                                "KRAKEN_API_ERROR"
                            )
                        self.last_connection_error = f"{_exc_canonical}: {error_msg}"
                        logger.error(
                            "❌ Kraken connection failed [%s] reason=%s: %s",
                            cred_label, _exc_canonical, error_msg,
                        )
                        # Always preserve the full traceback for non-retryable auth failures
                        logger.exception(
                            "   Full traceback for Kraken connection failure [%s]:", cred_label,
                        )
                        return False

            # Should never reach here, but just in case
            # Log summary of all failed attempts to help with debugging
            self.last_connection_error = "Failed after max retry attempts"
            logger.error(f"❌ Kraken ({cred_label}) failed after {max_attempts} attempts")
            if last_error_was_nonce:
                self.last_connection_error = "Invalid nonce (retry exhausted)"
                logger.error("   Last error was: Invalid nonce (API nonce synchronization issue)")
                logger.error("   This usually resolves after waiting 1-2 minutes")
            elif last_error_was_lockout:
                self.last_connection_error = "Temporary lockout (retry exhausted)"
                logger.error("   Last error was: Temporary lockout (too many failed requests)")
                logger.error("   Wait 5-10 minutes before restarting")
            return False

        except ImportError as e:
            # SDK not installed or import failed
            self.last_connection_error = f"SDK import error: {str(e)}"
            logger.error(f"❌ Kraken connection failed ({self.account_identifier}): SDK import error")
            logger.error(f"   ImportError: {e}")
            logger.error("   The Kraken SDK (krakenex or pykrakenapi) failed to import")
            logger.error("")
            logger.error("   📋 Troubleshooting steps:")
            logger.error("      1. Verify krakenex and pykrakenapi are in requirements.txt")
            logger.error("      2. Check deployment logs for package installation errors")
            logger.error("      3. Try manual install: pip install krakenex pykrakenapi")
            logger.error("      4. Check for dependency conflicts with: pip check")
            logger.error("")
            logger.error("   If the packages are installed but import still fails,")
            logger.error("   there may be a dependency version conflict.")
            return False

    def get_account_balance(self, verbose: bool = True) -> float:
        """
        Get USD/USDT balance available for trading with fail-closed behavior.

        CRITICAL FIX (Fix 3): Fail closed - not "balance = 0"
        - On error: Return last known balance (if available) instead of 0
        - Track consecutive errors to mark broker unavailable
        - Distinguish API errors from actual zero balance

        Args:
            verbose: If True, logs detailed balance breakdown (default: True)

        Returns:
            float: Available USD + USDT balance (not including held funds)
                   Returns last known balance on error (not 0)
        """
        try:
            if not self.api:
                # In gateway-only mode the API object is intentionally absent; private calls
                # are routed through _gateway_url instead.  Allow the balance fetch to
                # proceed to the _kraken_private_call path below so _last_known_balance
                # can be seeded and CapitalAuthority's invariant can be satisfied.
                if not getattr(self, "_gateway_url", ""):
                    # FIX #2: Not connected - log warning and use last known balance
                    # 🔒 CAPITAL PROTECTION: After 3 failed retries, pause trading cycle
                    self._balance_fetch_errors += 1
                    if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                        self._is_available = False
                        self.exit_only_mode = True  # Pause new entries
                        self.kraken_health = "ERROR"
                        logger.error(f"❌ CAPITAL PROTECTION: Kraken marked unavailable ({self.account_identifier}) after {self._balance_fetch_errors} consecutive errors")
                        logger.error(f"❌ Trading cycle PAUSED - entering EXIT-ONLY mode")

                    if self._last_known_balance is not None:
                        logger.warning(f"⚠️ Kraken API not connected ({self.account_identifier}), using last known balance: ${self._last_known_balance:.2f}")
                        # Use cached balance if available
                        if "kraken" in self.balance_cache:
                            return self.balance_cache["kraken"]
                        return self._last_known_balance
                    else:
                        logger.error(f"❌ Kraken API not connected ({self.account_identifier}) and no last known balance")
                        self._is_available = False
                        self.kraken_health = "ERROR"
                        return 0.0
                # else: _gateway_url is set — fall through to _kraken_private_call (gateway route)

            # ── TTL cache check: skip API call if balance was recently fetched ──────
            if (self._last_known_balance is not None
                    and self._balance_last_updated is not None
                    and (time.time() - self._balance_last_updated) < self._kraken_balance_cache_ttl):
                _cache_age = time.time() - self._balance_last_updated
                logger.debug(
                    f"Kraken balance cache hit ({self.account_identifier}): "
                    f"${self._last_known_balance:.2f} "
                    f"(age {_cache_age:.0f}s / TTL {self._kraken_balance_cache_ttl}s)"
                )
                return self.balance_cache.get("kraken", self._last_known_balance)

            # Get account balance using serialized API call
            # Use MONITORING category for balance checks (conservative rate limiting)
            balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
            balance = self._kraken_private_call('Balance', category=balance_category)
            logger.info(
                "[KrakenBalancePipeline] raw_balance_response account=%s type=%s",
                self.account_identifier,
                type(balance).__name__,
            )

            if balance and 'error' in balance and balance['error']:
                error_msgs = ', '.join(balance['error'])

                # FIX #2: On error, log warning and use last known balance
                logger.warning(f"⚠️ Kraken API error fetching balance ({self.account_identifier}): {error_msgs}")

                # DO NOT zero balance on one failure
                # 🔒 CAPITAL PROTECTION: After 3 failed retries, pause trading cycle
                self._balance_fetch_errors += 1
                if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                    self._is_available = False
                    self.exit_only_mode = True  # Pause new entries, only allow exits
                    self.kraken_health = "ERROR"
                    logger.error(f"❌ CAPITAL PROTECTION: Kraken balance fetch failed after {self._balance_fetch_errors} retries ({self.account_identifier})")
                    logger.error(f"❌ Trading cycle PAUSED - entering EXIT-ONLY mode")

                if self._last_known_balance is not None:
                    logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                    # Use cached balance if available
                    if "kraken" in self.balance_cache:
                        return self.balance_cache["kraken"]
                    return self._last_known_balance
                else:
                    logger.error(f"   ❌ No last known balance available, returning 0")
                    return 0.0

            if balance and 'result' in balance:
                self._has_balance_payload = True
                result = balance['result']
                logger.info(
                    "[KrakenBalancePipeline] raw_balance_keys account=%s keys=%s",
                    self.account_identifier,
                    sorted(result.keys()),
                )

                # Kraken uses ZUSD for USD and USDT for Tether
                usd_balance = float(result.get('ZUSD', 0))
                usdt_balance = float(result.get('USDT', 0))

                total = usd_balance + usdt_balance
                self._record_authenticated_available_cash(usd_balance, usdt_balance)
                logger.info(
                    "[KrakenBalancePipeline] parsed_cash account=%s usd=%.8f usdt=%.8f",
                    self.account_identifier,
                    usd_balance,
                    usdt_balance,
                )
                # Do not publish quote cash to CapitalAuthority yet.  Kraken
                # get_account_balance() is total-equity authority; if non-USD
                # holdings exist, publishing cash before those holdings are priced
                # can masquerade as a portfolio drawdown.  Only the completed
                # total_funds observation below may refresh CapitalAuthority.

                non_usd_assets = []
                for asset, amount in result.items():
                    try:
                        qty = float(amount)
                    except (TypeError, ValueError):
                        continue
                    if qty <= 0.0:
                        continue
                    normalized = self._normalize_kraken_asset_code(asset)
                    if normalized in self._FIAT_ASSETS:
                        continue
                    non_usd_assets.append(normalized)
                non_usd_assets = sorted(set(non_usd_assets))
                logger.info(
                    "[KrakenBalancePipeline] non_usd_assets account=%s count=%d assets=%s",
                    self.account_identifier,
                    len(non_usd_assets),
                    non_usd_assets,
                )

                all_assets_usd = self.compute_total_usd_balance(result, self._get_asset_usd_price)
                non_usd_usd_value = max(0.0, all_assets_usd - total)

                # Also get TradeBalance to see held funds.  The dedicated
                # capital-refresh worker already has a genuine authenticated Balance
                # response plus current asset valuation at this point.  A second
                # private Kraken read here can sit behind the monitoring/nonce queue
                # long enough to strand the entire capital-refresh generation.
                #
                # For that worker only, finish from the authenticated Balance-derived
                # valuation instead of issuing redundant private I/O.  This is
                # conservative for capital authority (no held/margin uplift is added)
                # and preserves the normal TradeBalance path everywhere else.
                _capital_refresh_worker = (
                    threading.current_thread().name.startswith("capital-balance-fetch-kraken")
                )
                try:
                    _raw_asset_pricing_coverage = float(
                        getattr(self, "_last_pricing_coverage_pct", 1.0)
                    )
                except (TypeError, ValueError, OverflowError):
                    _raw_asset_pricing_coverage = 0.0
                _valuation_complete = (
                    not non_usd_assets
                    or _raw_asset_pricing_coverage >= (1.0 - 1e-9)
                )

                trade_balance = None
                if _capital_refresh_worker and _valuation_complete:
                    logger.critical(
                        "KRAKEN_CAPITAL_TAIL_V434_TRADEBALANCE_SKIPPED "
                        "account=%s source=authenticated_balance_plus_asset_valuation "
                        "raw_asset_pricing_coverage=%.6f valuation_complete=true "
                        "redundant_private_read=false held_uplift_omitted=true "
                        "capital_overstatement=false freshness_extended=false "
                        "execution_proof_fabricated=false safety_gates_bypassed=false",
                        self.account_identifier,
                        _raw_asset_pricing_coverage,
                    )
                else:
                    if _capital_refresh_worker and not _valuation_complete:
                        logger.critical(
                            "KRAKEN_CAPITAL_TAIL_V435_INCOMPLETE_VALUATION_FALLBACK "
                            "account=%s assets=%s raw_asset_pricing_coverage=%.6f "
                            "cash_only_publication_blocked=true authenticated_tradebalance_required=true "
                            "asset_price_fabricated=false stale_equity_promoted=false "
                            "drawdown_sample_incomplete=true safety_gates_bypassed=false",
                            self.account_identifier,
                            non_usd_assets,
                            _raw_asset_pricing_coverage,
                        )
                    # Use MONITORING category for balance checks (conservative rate limiting).
                    # For the capital worker this call is now made only when local
                    # non-fiat valuation is incomplete, so Kraken's authenticated
                    # equivalent balance (eb) can prevent a missing asset price from
                    # masquerading as a portfolio loss.
                    balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
                    trade_balance = self._kraken_private_call(
                        'TradeBalance', {'asset': 'ZUSD'}, category=balance_category
                    )
                    logger.info(
                        "[KrakenBalancePipeline] trade_balance_response account=%s type=%s has_error=%s",
                        self.account_identifier,
                        type(trade_balance).__name__,
                        bool(isinstance(trade_balance, dict) and trade_balance.get("error")),
                    )
                held_amount = 0.0
                trade_balance_equity_usd = 0.0

                if trade_balance and 'result' in trade_balance:
                    tb_result = trade_balance['result']
                    # eb = equivalent balance (total balance including held orders)
                    # tb = trade balance (free margin available)
                    # held = eb - tb
                    eb = float(tb_result.get('eb', 0))
                    tb = float(tb_result.get('tb', 0))
                    trade_balance_equity_usd = max(0.0, eb)
                    held_amount = eb - tb if eb > tb else 0.0

                if not _valuation_complete and trade_balance_equity_usd <= 0.0:
                    logger.critical(
                        "KRAKEN_CAPITAL_TAIL_V435_INCOMPLETE_VALUATION_REJECTED "
                        "account=%s assets=%s raw_asset_pricing_coverage=%.6f "
                        "authenticated_tradebalance_equity=false "
                        "cash_only_capital_publication=false "
                        "previous_observation_freshness_preserved=true "
                        "drawdown_sample_rejected=true safety_gates_bypassed=false",
                        self.account_identifier,
                        non_usd_assets,
                        _raw_asset_pricing_coverage,
                    )
                    raise KrakenIncompleteValuation(
                        "Kraken total equity unproven: non-USD asset valuation incomplete "
                        "and authenticated TradeBalance equivalent balance unavailable"
                    )

                # Enhanced balance logging with clear breakdown (Jan 19, 2026)
                # Only log detailed breakdown if verbose is True
                # 🚑 FIX 4: Calculate total_funds (available + locked) for Kraken.
                # Use the larger of:
                #   1) local valuation (cash + held + priced non-USD assets), and
                #   2) Kraken TradeBalance equivalent balance (eb).
                # This ensures startup capital doesn't collapse to $0 when local
                # asset pricing coverage is temporarily cold while Kraken already
                # reports a valid equivalent-balance snapshot.
                total_funds = max(
                    total + held_amount + non_usd_usd_value,
                    trade_balance_equity_usd,  # prevents startup $0 when local pricing cache is still cold
                )
                logger.info(
                    "[KrakenBalancePipeline] total_funds account=%s cash=%.8f held=%.8f "
                    "non_usd_usd=%.8f eb=%.8f total=%.8f",
                    self.account_identifier,
                    total,
                    held_amount,
                    non_usd_usd_value,
                    trade_balance_equity_usd,
                    total_funds,
                )

                kraken_raw = {
                    "usd": usd_balance,
                    "usdt": usdt_balance,
                    "trading_balance": total,
                    "usd_held": held_amount,
                    "usdt_held": 0.0,
                    "total_held": held_amount,
                    "total_funds": total_funds,
                }
                _log_balance_snapshot(
                    account_label=f"kraken:{self.account_identifier}",
                    source="Balance+TradeBalance",
                    usd_available=usd_balance,
                    secondary_available=usdt_balance,
                    secondary_label="USDT",
                    usd_held=held_amount,
                    secondary_held=0.0,
                    raw_balances=kraken_raw,
                    emit_info=verbose,
                    emit_critical=True,
                )
                if verbose:
                    # FIX #3 (Jan 20, 2026): Confirmation log for Kraken balance fetch
                    logger.info(f"✅ KRAKEN balance fetched: ${total_funds:.2f}")
                else:
                    # Minimal logging when verbose=False
                    logger.debug(f"Kraken balance ({self.account_identifier}): ${total_funds:.2f}")

                # SUCCESS: Update last known balance and reset error count
                # 🚑 FIX 4: Store and return total_funds instead of just available
                self._last_known_balance = total_funds
                logger.info(f"ACCOUNT BALANCE HYDRATED: {total_funds}")
                self._log_account_hydrated_gate()
                logger.info(
                    "[DEBUG] setting _last_known_balance=%s for broker=%s",
                    total_funds,
                    getattr(self, 'name', 'unknown'),
                )
                self._balance_last_updated = time.time()  # Track when balance was last updated (Jan 24, 2026)
                self._balance_fetch_errors = 0
                self._is_available = True
                # 🔒 CAPITAL PROTECTION: Resume trading if it was paused due to balance errors
                if self.exit_only_mode:
                    logger.info(f"✅ Balance fetch successful - resuming normal trading (EXIT-ONLY mode cleared) ({self.account_identifier})")
                    self.exit_only_mode = False

                # FIX #2: Force Kraken balance cache after success
                self.balance_cache["kraken"] = total_funds
                self.kraken_health = "OK"

                # Fix 1: Source registration hook — keep CapitalAuthority current
                # on every balance refresh so the capital pipeline always has a
                # valid source even after the initial connect cycle.
                _feed_capital_authority(
                    "kraken",
                    total_funds,
                    source="capital_authority_refresh",
                )

                return total_funds

            # Unexpected response - treat as error
            # FIX #2: Log warning and use last known balance
            logger.warning(f"⚠️ Unexpected Kraken API response format ({self.account_identifier})")
            self._balance_fetch_errors += 1
            if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                self._is_available = False
                self.kraken_health = "ERROR"

            if self._last_known_balance is not None:
                logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                # Use cached balance if available
                if "kraken" in self.balance_cache:
                    return self.balance_cache["kraken"]
                return self._last_known_balance

            return 0.0

        except Exception as e:
            # An incomplete valuation is not an exchange outage and must not be
            # converted into a newly-fresh cached balance.  Re-raise it so the
            # capital refresh stall guard can use only its prior observation with
            # the original timestamp, or exclude Kraken if that observation is stale.
            if isinstance(e, KrakenIncompleteValuation):
                logger.warning(
                    "KRAKEN_INCOMPLETE_VALUATION_FAIL_CLOSED account=%s "
                    "broker_health_unchanged=true exit_only_unchanged=true "
                    "cached_balance_not_promoted_to_fresh=true error=%s",
                    self.account_identifier,
                    str(e)[:180],
                )
                raise

            # Process-local read-lock contention is not Kraken/API/auth/nonce
            # unavailability.  Classify it before any broker-health mutation so
            # the transient call fails closed without incrementing the balance
            # error streak or entering EXIT-ONLY.  Reuse only a previously
            # authenticated cached balance; never fabricate success/capital.
            if _is_local_kraken_read_contention(e):
                logger.warning(
                    "KRAKEN_LOCAL_READ_CONTENTION_V243_EXCLUDED account=%s "
                    "health_counter_unchanged=true availability_unchanged=true "
                    "exit_only_unchanged=true current_read_fail_closed=true "
                    "cached_balance_only=true exchange_unavailability_unproven=true error=%s",
                    self.account_identifier,
                    str(e)[:180],
                )
                if self._last_known_balance is not None:
                    return self.balance_cache.get("kraken", self._last_known_balance)
                return 0.0

            if self._demote_on_writer_authority_failure(e):
                return 0.0
            _nonce_rebuild_cooldown_s = self._get_nonce_rebuild_retry_cooldown_seconds(e)
            if _nonce_rebuild_cooldown_s > 0.0:
                _cached_balance = self._activate_nonce_rebuild_cooldown_recovery(
                    _nonce_rebuild_cooldown_s
                )
                if _cached_balance is not None:
                    logger.warning(
                        f"   ⚠️ Using last known balance: ${_cached_balance:.2f}"
                    )
                    return _cached_balance
                self._is_available = False
                self.kraken_health = "ERROR"
                return 0.0

            # FIX #2: Log warning and use last known balance on exception
            # 🔒 CAPITAL PROTECTION: After 3 failed retries, pause trading cycle
            logger.warning(f"⚠️ Exception fetching Kraken balance ({self.account_identifier}): {e}")
            self._balance_fetch_errors += 1
            if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                self._is_available = False
                self.exit_only_mode = True  # Pause new entries after consecutive errors
                self.kraken_health = "ERROR"
                logger.error(f"❌ CAPITAL PROTECTION: Kraken marked unavailable ({self.account_identifier}) after {self._balance_fetch_errors} consecutive errors")
                logger.error(f"❌ Trading cycle PAUSED - entering EXIT-ONLY mode")

            # Return last known balance instead of 0
            if self._last_known_balance is not None:
                logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                # Use cached balance if available
                if "kraken" in self.balance_cache:
                    return self.balance_cache["kraken"]
                return self._last_known_balance

            return 0.0

    def _activate_nonce_rebuild_cooldown_recovery(
        self,
        cooldown_s: float,
    ) -> Optional[float]:
        """Return cached balance and clear stale offline state during nonce rebuild cooldown."""
        self.last_connection_error = (
            "Kraken nonce-manager rebuild recovery active; "
            "investigate Kraken API connectivity or credentials"
        )
        _dedupe_key = (
            f"kraken_nonce_rebuild_cooldown_balance:"
            f"{getattr(self, 'account_identifier', 'platform')}"
        )
        if _should_emit_critical_log(
            _dedupe_key,
            min(max(1.0, cooldown_s), 300.0),
        ):
            logger.warning(
                "⚠️ Kraken nonce-manager rebuild recovery active (%s): "
                "%.1fs cooldown window — reusing cached balance without "
                "counting a new API failure; investigate API connectivity "
                "or credentials",
                self.account_identifier,
                cooldown_s,
            )

        cached_balance: Optional[float] = None
        if "kraken" in self.balance_cache:
            try:
                cached_balance = float(self.balance_cache["kraken"])
            except (TypeError, ValueError):
                cached_balance = None
        if cached_balance is None and self._last_known_balance is not None:
            cached_balance = float(self._last_known_balance)

        if cached_balance is None:
            return None

        if (
            self._balance_fetch_errors
            or not self._is_available
            or self.exit_only_mode
            or self.kraken_health == "ERROR"
        ):
            logger.info(
                "✅ Kraken cooldown recovery cleared stale offline state (%s) "
                "while cached balance fallback is active",
                self.account_identifier,
            )
        self._balance_fetch_errors = 0
        self._is_available = True
        self.exit_only_mode = False
        self.kraken_health = "OK"
        self.balance_cache["kraken"] = cached_balance
        return cached_balance

    @staticmethod
    def _get_nonce_rebuild_retry_cooldown_seconds(error: BaseException) -> float:
        """Return cooldown seconds when Kraken nonce-manager rebuild recovery is active."""
        current: Optional[BaseException] = error
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            message = str(current)
            message_lower = message.lower()
            if "krakennoncemanager singleton was destroyed" in message_lower:
                match = re.search(
                    r"retry suppressed for ([0-9]+(?:\.[0-9]+)?)s",
                    message_lower,
                )
                if match:
                    try:
                        return max(0.0, float(match.group(1)))
                    except Exception:
                        return 0.0

                match = re.search(
                    r"retry cooldown ([0-9]+(?:\.[0-9]+)?)s activated",
                    message_lower,
                )
                if match:
                    try:
                        return max(0.0, float(match.group(1)))
                    except Exception:
                        return 0.0
            current = cast(Optional[BaseException], current.__cause__ or current.__context__)
        return 0.0

    def _record_authenticated_available_cash(self, usd_balance: float, usdt_balance: float) -> float:
        """Record genuine Kraken Balance spendable quote cash for bounded order reuse."""
        try:
            usd = max(0.0, float(usd_balance or 0.0))
            usdt = max(0.0, float(usdt_balance or 0.0))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        total = usd + usdt
        self._last_known_available_cash = total
        self._available_cash_last_updated = time.time()
        return total

    def _fresh_authenticated_available_cash(self) -> Optional[Tuple[float, float]]:
        """Return (cash, age_s) only while the authenticated cash cache is fresh."""
        value = getattr(self, "_last_known_available_cash", None)
        observed_at = getattr(self, "_available_cash_last_updated", None)
        if value is None or observed_at is None:
            return None
        try:
            cash = float(value)
            age_s = max(0.0, time.time() - float(observed_at))
            ttl_s = max(1.0, float(getattr(self, "_kraken_balance_cache_ttl", _KRAKEN_BALANCE_CACHE_TTL_SECONDS)))
        except (TypeError, ValueError, OverflowError):
            return None
        if cash < 0.0 or age_s >= ttl_s:
            return None
        return cash, age_s

    def _get_order_balance_snapshot(self) -> dict:
        """Use fresh authenticated available cash for order checks, else query normally.

        This fast path intentionally carries only the field consumed by Kraken
        BUY tier/preflight checks.  It never invents held funds, crypto holdings,
        total equity, readiness, or fill state.
        """
        cached = self._fresh_authenticated_available_cash()
        if cached is not None:
            cash, age_s = cached
            logger.info(
                "KRAKEN_ORDER_AVAILABLE_CASH_V430_REUSED account=%s cash=%.8f age_s=%.3f "
                "authenticated_balance=true existing_ttl_unchanged=true broker_io=false "
                "held_funds_not_inferred=true total_equity_not_inferred=true",
                self.account_identifier,
                cash,
                age_s,
            )
            return {
                "trading_balance": cash,
                "error": False,
                "source": "authenticated_available_cash_cache_v430",
                "cache_age_s": age_s,
            }
        return self.get_account_balance_detailed()

    def get_account_balance_detailed(self, verbose: bool = False) -> dict:
        """
        Get detailed account balance information with fail-closed behavior.

        CRITICAL FIX (Fix 3): Fail closed - not "balance = 0"
        - On error: Include error flag in response
        - Return last known balance if available
        - Don't return all zeros on error

        Returns detailed balance breakdown for comprehensive fund visibility.
        Matches CoinbaseBroker interface for consistency.

        Returns:
            dict: Detailed balance info with keys:
                - usd: Available USD balance
                - usdt: Available USDT balance
                - trading_balance: Total available (USD + USDT)
                - usd_held: USD held in open orders
                - usdt_held: USDT held in open orders
                - total_held: Total held (usd_held + usdt_held)
                - total_funds: Complete balance (trading_balance + total_held)
                - crypto: Dictionary of crypto asset balances
                - error: Boolean indicating if fetch failed
                - error_message: Error description (if error=True)
        """
        # Default return structure for error cases
        default_balance = {
            'usd': 0.0,
            'usdt': 0.0,
            'trading_balance': 0.0,
            'usd_held': 0.0,
            'usdt_held': 0.0,
            'total_held': 0.0,
            'total_funds': 0.0,
            'crypto': {},
            'error': True,
            'error_message': 'Unknown error'
        }

        try:
            if not self.api:
                error_msg = 'API not connected'
                logger.warning(f"⚠️ {error_msg} ({self.account_identifier})")
                return {**default_balance, 'error_message': error_msg}

            # Get account balance using serialized API call
            # Use MONITORING category for balance checks (conservative rate limiting)
            balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
            balance = self._kraken_private_call('Balance', category=balance_category)

            if balance and 'error' in balance and balance['error']:
                error_msgs = ', '.join(balance['error'])
                logger.error(f"❌ Kraken API error fetching detailed balance ({self.account_identifier}): {error_msgs}")
                return {**default_balance, 'error_message': f'API error: {error_msgs}'}

            if balance and 'result' in balance:
                result = balance['result']

                # Kraken uses ZUSD for USD and USDT for Tether
                usd_balance = float(result.get('ZUSD', 0))
                usdt_balance = float(result.get('USDT', 0))

                # Get crypto holdings (exclude USD and USDT)
                crypto_holdings = {}
                for currency, amount in result.items():
                    clean_currency = self._normalize_kraken_asset_code(currency)
                    if clean_currency in self._FIAT_ASSETS:
                        continue
                    try:
                        qty = float(amount)
                    except (TypeError, ValueError):
                        continue
                    if qty > 0:
                        crypto_holdings[clean_currency] = qty

                trading_balance = usd_balance + usdt_balance
                self._record_authenticated_available_cash(usd_balance, usdt_balance)

                # Get TradeBalance to calculate held funds
                # Use MONITORING category for balance checks (conservative rate limiting)
                balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
                trade_balance = self._kraken_private_call('TradeBalance', {'asset': 'ZUSD'}, category=balance_category)
                usd_held = 0.0
                usdt_held = 0.0
                total_held = 0.0

                if trade_balance and 'result' in trade_balance:
                    tb_result = trade_balance['result']
                    # eb = equivalent balance (total balance including held orders)
                    # tb = trade balance (free margin available)
                    # held = eb - tb
                    eb = float(tb_result.get('eb', 0))
                    tb = float(tb_result.get('tb', 0))
                    total_held = eb - tb if eb > tb else 0.0

                    # NOTE: Kraken's TradeBalance API returns total held amount in base currency (USD)
                    # but doesn't break it down by USD vs USDT. We approximate the distribution
                    # based on the ratio of USD to USDT in available balances.
                    if trading_balance > 0 and total_held > 0:
                        usd_ratio = usd_balance / trading_balance
                        usdt_ratio = usdt_balance / trading_balance
                        usd_held = total_held * usd_ratio
                        usdt_held = total_held * usdt_ratio
                    elif usd_balance > 0:
                        # If only USD, assign all held to USD
                        usd_held = total_held
                    else:
                        # If only USDT or no balance, assign all held to USDT
                        usdt_held = total_held

                total_funds = trading_balance + total_held

                return {
                    'usd': usd_balance,
                    'usdt': usdt_balance,
                    'trading_balance': trading_balance,
                    'usd_held': usd_held,
                    'usdt_held': usdt_held,
                    'total_held': total_held,
                    'total_funds': total_funds,
                    'crypto': crypto_holdings,
                    'error': False
                }

            # Unexpected response
            return {**default_balance, 'error_message': 'Unexpected API response format'}

        except Exception as e:
            if self._demote_on_writer_authority_failure(e):
                error_msg = str(e)
                logger.error(
                    "❌ Exception fetching Kraken detailed balance (%s): %s",
                    self.account_identifier,
                    error_msg,
                )
                return {**default_balance, 'error_message': error_msg}
            _nonce_rebuild_cooldown_s = self._get_nonce_rebuild_retry_cooldown_seconds(e)
            if _nonce_rebuild_cooldown_s > 0.0:
                _cached_balance = self._activate_nonce_rebuild_cooldown_recovery(
                    _nonce_rebuild_cooldown_s
                )
                if _cached_balance is not None:
                    if verbose:
                        logger.warning(
                            "⚠️ Kraken detailed balance recovery active (%s): using cached balance $%.2f",
                            self.account_identifier,
                            _cached_balance,
                        )
                    return {
                        **default_balance,
                        'usd': _cached_balance,
                        'trading_balance': _cached_balance,
                        'total_funds': _cached_balance,
                        'error': False,
                        'error_message': '',
                    }

            error_msg = str(e)
            logger.error(f"❌ Exception fetching Kraken detailed balance ({self.account_identifier}): {error_msg}")
            return {**default_balance, 'error_message': error_msg}

    def is_available(self) -> bool:
        """
        Check if Kraken broker is available for trading.

        Returns False if there have been 3+ consecutive balance fetch errors.
        This prevents trading when the API is not working properly.

        Returns:
            bool: True if broker is available, False if unavailable
        """
        return self._is_available

    def get_error_count(self) -> int:
        """
        Get the number of consecutive balance fetch errors.

        Returns:
            int: Number of consecutive errors
        """
        return self._balance_fetch_errors

    def get_last_pricing_coverage(self) -> float:
        """
        Return the fraction of non-USD Kraken assets successfully priced in
        the most recent ``compute_total_usd_balance()`` pass (0..1).

        A value of 1.0 means all assets were priced; 0.0 means none were.
        Used by the capital-confidence scorer (Stage 4 of the deterministic
        pipeline) to assess valuation quality without an extra API call.
        """
        return self._last_pricing_coverage_pct

    def get_balance_fetch_timestamp(self) -> Optional[float]:
        """
        Return the ``time.time()`` timestamp of the last successful Kraken
        balance fetch, or ``None`` if no fetch has succeeded yet.

        Used by the capital-confidence scorer to compute data freshness
        (Stage 4 of the deterministic pipeline).
        """
        return self._balance_last_updated

    def _normalize_kraken_asset_code(self, asset_code: str) -> str:
        """Normalize Kraken asset codes (e.g. XXBT/XETH/ZUSD) to standard symbols."""
        token = str(asset_code or "").strip().upper()
        if not token:
            return ""
        # Kraken may append class/suffix markers (e.g., "XXBT.M", "ETH.S").
        token = token.split(".", 1)[0]

        # Strip a single Kraken leading namespace prefix.
        # Full chain examples: XXBT.M -> XXBT -> XBT -> BTC, ZUSD -> USD,
        # XETH -> ETH, ZUSDT -> USDT.
        if len(token) > 3 and token[0] in {"X", "Z"}:
            token = token[1:]

        return {"XBT": "BTC", "XDG": "DOGE"}.get(token, token)

    def _get_asset_usd_price(self, symbol: str):
        """Resolve asset price in USD with USDT fallback."""
        if str(symbol).upper() == "BABY":
            # Only Kraken-confirmed metadata and ticker may value this residual.
            # An unavailable quote leaves the existing authenticated TradeBalance
            # aggregate-equity fallback responsible for capital confidence.
            try:
                from bot.kraken_baby_valuation_v461 import resolve_baby_usd_price
                return resolve_baby_usd_price(self.api)
            except Exception:
                logger.exception("KRAKEN_BABY_V461_PRICE_UNAVAILABLE fail_closed=true")
                return None
        price = self.get_current_price(f"{symbol}-USD")
        if price is not None and price > 0:
            return price
        fallback = self.get_current_price(f"{symbol}-USDT")
        if fallback is not None and fallback > 0:
            logger.info(
                "[KrakenBalancePipeline] usd_conversion_fallback account=%s symbol=%s source=USDT",
                self.account_identifier,
                symbol,
            )
        return fallback

    def compute_total_usd_balance(self, balance: dict, price_lookup) -> float:
        """Convert all balance assets to total USD value.

        Also updates ``_last_pricing_coverage_pct`` — the fraction of
        non-USD / non-stablecoin assets that were successfully priced — so
        the capital-confidence scorer can use it without an extra API call.
        """
        """Convert all balance assets to total USD value."""
        def _to_positive_float(value) -> Optional[float]:
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return None
            return parsed if parsed > 0.0 else None

        def _get_cached_pair_price(symbol_code: str) -> Optional[float]:
            price_cache = getattr(self, "_price_cache", {})
            if not isinstance(price_cache, dict):
                return None
            for pair in (f"{symbol_code}-USD", f"{symbol_code}-USDT"):
                cached = price_cache.get(pair)
                cached_price = cached.get("price") if isinstance(cached, dict) else None
                parsed_cached_price = _to_positive_float(cached_price)
                if parsed_cached_price is not None:
                    logger.info(
                        "[KrakenBalancePipeline] usd_conversion_cache_fallback account=%s asset=%s "
                        "pair=%s price=%.8f",
                        self.account_identifier,
                        symbol_code,
                        pair,
                        parsed_cached_price,
                    )
                    return parsed_cached_price
            return None

        total = 0.0
        non_usd_count = 0
        priced_count = 0
        for asset, amount in (balance or {}).items():
            try:
                qty = float(amount)
            except (TypeError, ValueError):
                continue
            if qty <= 0.0:
                continue
            symbol = self._normalize_kraken_asset_code(asset)
            if symbol == "USD":
                total += qty
                continue
            if symbol in {"USDT", "USDC"}:
                stable_price = price_lookup(symbol)
                parsed_stable_price = _to_positive_float(stable_price)
                if parsed_stable_price is not None:
                    total += qty * parsed_stable_price
                else:
                    logger.warning(
                        "[KrakenBalancePipeline] stablecoin_price_fallback account=%s asset=%s "
                        "qty=%.8f assumed_price=1.0",
                        self.account_identifier,
                        symbol,
                        qty,
                    )
                    total += qty
                continue
            non_usd_count += 1
            if symbol == "BABY":
                # Do not let an unverified injected price or stale generic cache
                # bypass Kraken Assets/AssetPairs/Ticker identity checks.
                parsed_price = _to_positive_float(self._get_asset_usd_price(symbol))
            else:
                price = price_lookup(symbol)
                parsed_price = _to_positive_float(price)
                if parsed_price is None:
                    parsed_price = _to_positive_float(self._get_asset_usd_price(symbol))
                if parsed_price is None:
                    parsed_price = _get_cached_pair_price(symbol)
            if parsed_price is not None:
                total += qty * parsed_price
                priced_count += 1
            else:
                logger.warning(
                    "[KrakenBalancePipeline] usd_conversion_missing account=%s asset=%s qty=%.8f"
                    " — asset will be excluded from USD total (no price source available)",
                    self.account_identifier,
                    symbol,
                    qty,
                )
        # Store pricing coverage for Stage 4 confidence scoring.
        self._last_pricing_coverage_pct = (
            priced_count / non_usd_count if non_usd_count > 0 else 1.0
        )
        return total

    def get_current_price(self, symbol: str) -> float:
        """
        Get current market price for a symbol from Kraken.

        CRITICAL FIX: Implements proper price fetching with broker-specific symbol translation.
        This prevents ghost positions by ensuring prices can be fetched correctly.

        Extended with Emergency Symbol Resolver: if the primary ticker lookup fails,
        the resolver tries alternate pair mappings, base/quote inversions, and a USD
        bridge before classifying the asset as a DelistedAsset (Non-Tradeable Residual).

        Args:
            symbol: Trading pair in standard format (e.g., 'BTC-USD', 'ETH-USD', 'DOGE-USD')

            Returns:
            float: Current market price, or 0.0 if fetch fails

        Safety:
            - Uses symbol mapper to convert to Kraken format
            - Falls back to EmergencySymbolResolver on failure
            - Returns 0.0 on failure for compatibility with the base broker interface
            - Logs errors with symbol mismatch hints
        """
        try:
            if not self.api:
                account_role = {
                    AccountType.PLATFORM: "platform", AccountType.USER: "customer",
                }.get(self.account_type, "unknown")
                stage = getattr(self, "_connection_stage", "not_started")
                if stage not in {
                    "not_started", "credentials", "clock_verification", "client_creation",
                    "writer_authority", "nonce_ownership", "authenticated_balance",
                    "balance_hydration", "connected",
                }:
                    stage = "unknown"
                logger.error(
                    "❌ Price fetch failed for %s — Kraken API not connected; "
                    "KRAKEN_MARKET_DATA_UNAVAILABLE account_role=%s lifecycle_stage=%s connected=%s",
                    symbol, account_role, stage, self.connected is True,
                )
                return 0.0

            # Fast-path: skip symbols that previously returned "EQuery:Unknown asset pair"
            # so they never block the scan loop or spam the Emergency Resolver.
            with self._unknown_pairs_lock:
                if symbol in self._unknown_pairs_cache:
                    logger.debug(f"⏭️ Skipping cached unknown Kraken pair: {symbol}")
                    return 0.0

            # CRITICAL: Use symbol mapper to convert to Kraken format
            # This ensures we use the correct format (e.g., XETHZUSD, XXBTZUSD)
            # instead of incorrect formats like ETHUSD, BTCUSD
            kraken_symbol = None
            normalized_symbol = normalize_symbol_for_broker(symbol, self.broker_type.value)

            if convert_to_kraken:
                kraken_symbol = convert_to_kraken(normalized_symbol)
                if not kraken_symbol:
                    logger.warning(f"⚠️ Price fetch: Cannot convert {symbol} to Kraken format — activating Emergency Resolver")
                    return float(self._resolve_price_emergency(symbol) or 0.0)
            else:
                # Fallback: Manual conversion if symbol mapper not available
                kraken_symbol = normalized_symbol.replace('-', '').upper()
                if kraken_symbol.startswith('BTC'):
                    kraken_symbol = kraken_symbol.replace('BTC', 'XBT', 1)

            logger.debug(f"📊 Fetching price for {symbol} (Kraken: {kraken_symbol})")

            # Fetch current price using Kraken Ticker API
            # Ticker is a public endpoint (no authentication needed)
            # CRITICAL FIX: pykrakenapi 0.3.2 retries indefinitely on RemoteDisconnected.
            # Wrap in a 10-second thread timeout to prevent the position-analysis loop
            # from hanging for hours when the Kraken connection is broken.
            _ticker_result_holder: List[Any] = [None]
            _ticker_err_holder: List[Any] = [None]
            def _fetch_ticker():
                try:
                    with suppress_pykrakenapi_prints():
                        _ticker_result_holder[0] = cast(Any, self.api).query_public(
                            'Ticker', {'pair': kraken_symbol}
                        )
                except Exception as _te:
                    _ticker_err_holder[0] = _te
            _ticker_thread = threading.Thread(target=_fetch_ticker, daemon=True)
            _ticker_thread.start()
            _ticker_thread.join(10)  # 10-second hard cap per price fetch
            if _ticker_thread.is_alive():
                # Live fetch timed out — try the short-lived price cache (≤10s old).
                # Read price and ts atomically under the lock to avoid a race where
                # another thread could overwrite the entry between the two accesses.
                with self._price_cache_lock:
                    cached = self._price_cache.get(symbol)
                    cached_price = cached["price"] if cached else None
                    cached_age = (time.monotonic() - cached["ts"]) if cached else None
                if cached_price is not None and cached_age is not None and cached_age <= 10.0:
                    logger.debug(
                        f"⏱️  Ticker fetch for {symbol} timed out — returning cached price "
                        f"${cached_price:.6f} ({cached_age:.1f}s old)"
                    )
                    return cached_price
                logger.debug(
                    f"⏱️  Ticker fetch for {symbol} timed out (10s) — returning None"
                )
                return 0.0
            if _ticker_err_holder[0] is not None:
                raise cast(Exception, _ticker_err_holder[0])
            ticker_result = _ticker_result_holder[0]

            if ticker_result and 'result' in ticker_result:
                ticker_data = ticker_result['result'].get(kraken_symbol, {})
                if ticker_data:
                    # Use last trade price ('c' field is last trade closed array [price, lot volume])
                    last_price = ticker_data.get('c', [None])[0]
                    if last_price:
                        price = float(last_price)
                        with self._price_cache_lock:
                            self._price_cache[symbol] = {"price": price, "ts": time.monotonic()}
                        logger.debug(f"✅ Price for {symbol}: ${price:.2f}")
                        return price
                    else:
                        logger.warning(f"⚠️ No last trade price for {symbol} — activating Emergency Resolver")
                        return float(self._resolve_price_emergency(symbol) or 0.0)
                else:
                    logger.warning(
                        f"⚠️ {symbol} not found in Kraken ticker ('{kraken_symbol}') "
                        f"— activating Emergency Resolver"
                    )
                    return float(self._resolve_price_emergency(symbol) or 0.0)
            else:
                logger.warning(f"⚠️ Ticker API error for {symbol} — activating Emergency Resolver")
                if ticker_result and 'error' in ticker_result and ticker_result['error']:
                    api_errors = ticker_result['error']
                    logger.warning(f"   API errors: {', '.join(api_errors)}")
                    # Detect "EQuery:Unknown asset pair" — cache the symbol so future
                    # calls skip it immediately without hitting the API or Emergency Resolver.
                    if any("unknown asset pair" in e.lower() for e in api_errors):
                        with self._unknown_pairs_lock:
                            self._unknown_pairs_cache.add(symbol)
                        logger.warning(
                            f"⏭️ Kraken: '{symbol}' is an unknown asset pair — "
                            f"cached and will be skipped on future price fetches"
                        )
                        return 0.0
                return float(self._resolve_price_emergency(symbol) or 0.0)

        except Exception as e:
            logger.warning(f"⚠️ Price fetch exception for {symbol}: {e} — activating Emergency Resolver")
            return float(self._resolve_price_emergency(symbol) or 0.0)

    def _resolve_price_emergency(self, symbol: str) -> Optional[float]:
        """
        Emergency Symbol Resolver — called when the primary price fetch fails.

        Resolution pipeline (in order):
          1. Alternate pair mapping  (e.g., AUT-USD → AUTUSD, AUTUSDT, …)
          2. USD bridge valuation    (ASSET → BTC → USD estimate)
          3. DelistedAsset protocol  (Non-Tradeable Residual classification)

        Args:
            symbol: Standard format symbol (e.g. "AUT-USD")

        Returns:
            float price if found via alternate means, or None if unresolvable.
        """
        if not EMERGENCY_RESOLVER_AVAILABLE or EmergencySymbolResolver is None:
            logger.error(f"❌ Price fetch failed for {symbol} — Emergency Resolver unavailable")
            return None

        # Use a per-broker-instance resolver (lazy-init)
        if not hasattr(self, '_emergency_resolver') or self._emergency_resolver is None:
            self._emergency_resolver = EmergencySymbolResolver(self.api)

        result = self._emergency_resolver.resolve(symbol)

        if result.price is not None:
            logger.info(
                f"🔁 Emergency Resolver succeeded for {symbol}: "
                f"${result.price:.6f} via {result.status.value} ({result.reason})"
            )
            return result.price

        if getattr(result, 'status', None) == SymbolStatus.DELISTED:
            logger.warning(
                f"🚫 {symbol} classified as Non-Tradeable Residual (delisted). "
                f"Excluded from cap count and exposure modeling. "
                f"Bot will attempt market sell when liquidity appears."
            )
            # Log to the delisted registry (already done inside the resolver)
            return None

        logger.error(
            f"❌ Emergency Resolver exhausted all options for {symbol} "
            f"({result.reason}) — returning None"
        )
        return None

    def force_liquidate(
        self,
        symbol: str,
        quantity: float,
        reason: str = "Emergency liquidation"
    ) -> Dict:
        """
        🚑 EMERGENCY SELL OVERRIDE - Force liquidate position bypassing ALL checks.

        This is the FIX 1 implementation for Kraken that allows NIJA to exit losing positions
        immediately without being blocked by validation.

        CRITICAL: This method MUST be used for emergency exits and losing trades.

        Args:
            symbol: Trading symbol (e.g., 'BTC-USD')
            quantity: Quantity to sell (in base currency)
            reason: Reason for forced liquidation (for logging)

        Returns:
            Order result dict with status
        """
        logger.warning("=" * 70)
        logger.warning(f"🚑 FORCE LIQUIDATE [Kraken]: {symbol}")
        logger.warning(f"   Account: {self.account_identifier if hasattr(self, 'account_identifier') else 'UNKNOWN'}")
        logger.warning(f"   Reason: {reason}")
        logger.warning(f"   Quantity: {quantity}")
        logger.warning(f"   Mode: EMERGENCY EXIT MODE — SELL ONLY")
        logger.warning("=" * 70)

        try:
            # Force market sell with emergency bypass flags
            result = self.place_market_order(
                symbol=symbol,
                side='sell',
                quantity=quantity,
                ignore_balance=True,
                ignore_min_trade=True,
                force_liquidate=True
            )

            if result.get('status') == 'filled':
                logger.warning(f"✅ PROTECTIVE LIQUIDATION SUCCESSFUL [Kraken]: {symbol}")
            else:
                logger.error(f"❌ PROTECTIVE LIQUIDATION FAILED [Kraken]: {symbol} - {result.get('error', 'Unknown error')}")

            return result

        except Exception as e:
            logger.error(f"❌ PROTECTIVE LIQUIDATION EXCEPTION [Kraken]: {symbol} - {e}")
            logger.error(traceback.format_exc())
            return {
                "status": "error",
                "error": str(e),
                "symbol": symbol
            }

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        size_type: str = 'quote',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False
    ) -> Dict:
        """
        Place market order on Kraken.

        Args:
            symbol: Trading pair (e.g., 'BTC-USD' or 'XBTUSDT')
            side: 'buy' or 'sell'
            quantity: Order size in USD (for buys) or base currency (for sells)

        Returns:
            dict: Order result with status, order_id, etc.
        """
        # 🍎 CRITICAL LAYER 0: APP STORE MODE CHECK (Absolute Block)
        try:
            from bot.app_store_mode import get_app_store_mode
            app_store_mode = get_app_store_mode()
            if app_store_mode.is_enabled():
                return app_store_mode.block_execution_with_log(
                    operation='place_market_order',
                    symbol=symbol,
                    side=side,
                    size=quantity
                )
        except ImportError:
            pass

        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            return _auth_block

        # 🔒 LAYER 1: BROKER ISOLATION CHECK (Step 6)
        # Replaces raise RuntimeError("Capital below minimum")
        # With: logger.warning("Kraken isolated mode: non-execution broker")
        _iso = _check_broker_isolation(self.broker_type, side)
        if _iso is not None:
            logger.warning("Kraken isolated mode: non-execution broker — %s skipped", side.upper())
            return _iso

        try:
            if not self.api:
                return {"status": "error", "error": "Not connected to Kraken"}

            # 🚑 FIX #1: FORCE SELL OVERRIDE - SELL orders bypass ALL restrictions
            # ================================================================
            # CRITICAL: SELL orders are NEVER blocked by:
            #   ✅ MINIMUM_TRADING_BALANCE (balance checks only apply to BUY)
            #   ✅ MIN_CASH_TO_BUY (balance checks only apply to BUY)
            #   ✅ ENTRY_ONLY mode / EXIT_ONLY mode (blocks BUY, not SELL)
            #   ✅ Broker preference routing (SELL always executes)
            #   ✅ Emergency stop flags (only block BUY)
            #
            # This ensures:
            #   - Stop-loss exits always execute
            #   - Emergency liquidation always executes
            #   - Losing positions can always be closed
            #   - Capital bleeding can always be stopped
            # ================================================================

            # Log explicit bypass for SELL orders
            if side.lower() == 'sell':
                logger.info(f"🛡️ PROTECTIVE SELL MODE for {symbol}: EMERGENCY EXIT MODE — SELL ONLY")
                logger.info(f"   ✅ Balance validation: SKIPPED (protective exit)")
                logger.info(f"   ✅ Minimum balance check: SKIPPED (protective exit)")
                logger.info(f"   ✅ EXIT-ONLY mode: ALLOWED (protective exit)")
                logger.info(f"   ✅ Capital preservation: ACTIVE")

            # FIX 2: Reject BUY orders when in EXIT-ONLY mode
            # NOTE: SELL orders are NOT checked here - they always pass through
            if (side.lower() == 'buy'
                    and NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES
                    and not getattr(self, "_capital_gate_runtime_warned", False)):
                dedupe_key = f"kraken_capital_gate_override:{getattr(self, 'account_identifier', 'platform')}"
                if _should_emit_critical_log(dedupe_key, 300.0):
                    logger.critical(
                        "🧪 CAPITAL GATE OVERRIDE ACTIVE: NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES=1 "
                        "permits Kraken BUY attempts below configured minimum balance. "
                        "Use for controlled testing only."
                    )
                self._capital_gate_runtime_warned = True
            _is_platform_order = getattr(self, 'account_type', None) == AccountType.PLATFORM
            _platform_gate_lifted = (
                NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES
                or (NIJA_PLATFORM_LIFT_CAPITAL_GATES and _is_platform_order)
            )
            if (side.lower() == 'buy'
                    and getattr(self, 'exit_only_mode', False)
                    and not force_liquidate
                    and not _platform_gate_lifted):
                logger.error(f"❌ BUY order rejected: Kraken is in EXIT-ONLY mode (balance < ${KRAKEN_MINIMUM_BALANCE:.2f})")
                logger.error(f"   Only SELL orders are allowed to close existing positions")
                logger.error(f"   To enable new entries, fund your account to at least ${KRAKEN_MINIMUM_BALANCE:.2f}")
                return {
                    "status": "unfilled",
                    "error": "EXIT_ONLY_MODE",
                    "message": f"BUY orders blocked: Account balance below ${KRAKEN_MINIMUM_BALANCE:.2f} minimum",
                    "partial_fill": False,
                    "filled_pct": 0.0
                }

            # Quarantine check: nonce poisoning confirmed — no new entries until key is rotated.
            # Only the PLATFORM account is quarantined; USER accounts have independent API keys
            # with their own nonce windows and must not be blocked by a platform-level quarantine.
            if (side.lower() == 'buy'
                    and _kraken_quarantine_active
                    and self.account_type == AccountType.PLATFORM
                    and not force_liquidate
                    and not NIJA_FORCE_KRAKEN_ONLY_TEST):
                dedupe_key = f"kraken_quarantine_buy_block:{getattr(self, 'account_identifier', 'platform')}"
                if _should_emit_critical_log(dedupe_key, 120.0):
                    logger.critical(
                        "🚫 BUY order BLOCKED: Kraken broker is QUARANTINED due to confirmed nonce "
                        "poisoning.  FASTEST recovery: rotate API key (delete old, create new, "
                        "update .env/store_user_api_key, restart)."
                    )
                return {
                    "status": "unfilled",
                    "error": "BROKER_QUARANTINED",
                    "message": (
                        "Kraken blocked: nonce poisoning confirmed — rotate API key "
                        "(delete old, create new, update .env/store_user_api_key, restart)"
                    ),
                    "partial_fill": False,
                    "filled_pct": 0.0,
                }

            # CRITICAL FIX (Jan 19, 2026): Normalize symbol for Kraken and check support
            # Railway Golden Rule #4: Broker-specific trading pairs
            # This prevents trying to trade Binance-only pairs (BUSD) on Kraken
            if not self.supports_symbol(symbol):
                error_msg = f"Kraken does not support symbol: {symbol} (broker-specific pair filtering)"
                logger.warning(f"⏭️ SKIPPING TRADE: {error_msg}")
                logger.warning(f"   💡 TIP: This symbol contains unsupported quote currency for Kraken (e.g., BUSD)")
                return {"status": "error", "error": error_msg}

            # Normalize to standard format for Kraken (ETH-USD, BTC-USDT, etc.)
            normalized_symbol = normalize_symbol_for_broker(symbol, self.broker_type.value)

            # SYMBOL VALIDATION FIX (Jan 20, 2026): Use symbol mapper to validate and convert
            # This prevents "EQuery:Unknown asset pair" errors by validating symbols before trading
            kraken_symbol = None
            if validate_kraken_symbol and convert_to_kraken:
                # Validate symbol is available on Kraken
                if not validate_kraken_symbol(normalized_symbol):
                    error_msg = f"Symbol {normalized_symbol} not available on Kraken"
                    logger.warning(f"⏭️ SKIPPING TRADE: {error_msg}")
                    logger.warning(f"   💡 TIP: This pair may have been delisted or is not tradable")
                    return {"status": "error", "error": error_msg}

                # Convert to Kraken format using symbol mapper
                kraken_symbol = convert_to_kraken(normalized_symbol)
                if not kraken_symbol:
                    error_msg = f"Cannot convert {normalized_symbol} to Kraken format"
                    logger.error(f"❌ CONVERSION ERROR: {error_msg}")
                    return {"status": "error", "error": error_msg}

                logger.debug(f"✅ Symbol validated: {normalized_symbol} -> {kraken_symbol}")

            # Fallback: Manual conversion if symbol mapper not available
            # Convert from standard format (ETH-USD) to Kraken internal format (XETHZUSD)
            # Kraken internal format: no separator, X prefix for some assets
            # Examples: ETH-USD -> XETHZUSD, BTC-USD -> XXBTZUSD
            if not kraken_symbol:
                kraken_symbol = normalized_symbol.replace('-', '').upper()

                # Kraken uses X prefix for BTC
                if kraken_symbol.startswith('BTC'):
                    kraken_symbol = kraken_symbol.replace('BTC', 'XBT', 1)

            # Determine order type
            order_type = side.lower()  # 'buy' or 'sell'

            # ✅ TIER LOCK ENFORCEMENT: Validate trade size against tier minimums
            # This prevents small trades that will be eaten by fees
            # Track if tier auto-resize occurred (used for Kraken minimum enforcement later)
            tier_was_auto_resized = False
            # Determine if this is a platform account (not subject to tier limits)
            # Used in both tier validation and Kraken minimum enforcement
            is_platform_account = (self.account_type == AccountType.PLATFORM)

            if side.lower() == 'buy' and get_tier_from_balance and validate_trade_size:
                try:
                    # Get current balance
                    balance_info = self._get_order_balance_snapshot()
                    if balance_info and not balance_info.get('error', False):
                        current_balance = balance_info.get('trading_balance', 0.0)

                        # Check if balance meets minimum tier requirement ($10 SAVER tier minimum)
                        # Use tier config to get the minimum balance
                        saver_tier_config = get_tier_config(get_tier_from_balance(10.0))
                        min_balance_required = saver_tier_config.capital_min

                        if current_balance < min_balance_required:
                            logging.error(LOG_SEPARATOR)
                            logging.error("❌ TIER ENFORCEMENT: BUY ORDER BLOCKED")
                            logging.error(LOG_SEPARATOR)
                            logging.error(f"   Account balance: ${current_balance:.2f}")
                            logging.error(f"   Minimum required: ${min_balance_required:.2f} (SAVER tier minimum)")
                            logging.error("   ⚠️  Cannot execute trades below tier minimum")
                            logging.error(LOG_SEPARATOR)
                            return {
                                "status": "error",
                                "error": f"Account balance ${current_balance:.2f} below minimum tier requirement ${min_balance_required:.2f}"
                            }

                        # Determine user's tier based on balance
                        # Platform accounts always get BALLER tier regardless of balance
                        user_tier = get_tier_from_balance(current_balance, is_platform=is_platform_account)
                        tier_config = get_tier_config(user_tier)

                        # Calculate order size in USD (quantity is already in USD for buy orders)
                        order_size_usd = quantity

                        # AUTO-RESIZE trade instead of rejecting (smarter approach)
                        # If trade exceeds tier limits, resize to maximum safe size
                        # NOTE: Platform accounts have more flexible limits
                        if auto_resize_trade:
                            resized_size, resize_reason = auto_resize_trade(
                                order_size_usd, user_tier, current_balance,
                                is_platform=is_platform_account, exchange='kraken'
                            )

                            if resized_size == 0.0:
                                # Trade is below minimum - cannot resize
                                logging.error(LOG_SEPARATOR)
                                logging.error("❌ TIER ENFORCEMENT: TRADE SIZE TOO SMALL")
                                logging.error(LOG_SEPARATOR)
                                logging.error(f"   Tier: {user_tier.value}")
                                logging.error(f"   Account balance: ${current_balance:.2f}")
                                logging.error(f"   Trade size: ${order_size_usd:.2f}")
                                logging.error(f"   Reason: {resize_reason}")
                                logging.error(LOG_SEPARATOR)
                                return {
                                    "status": "error",
                                    "error": f"[{user_tier.value} Tier] {resize_reason}"
                                }
                            elif resized_size != order_size_usd:
                                # Trade was auto-resized
                                logging.info(LOG_SEPARATOR)
                                logging.info("📏 AUTO-RESIZE: Trade adjusted to tier limits")
                                logging.info(LOG_SEPARATOR)
                                logging.info(f"   Tier: {user_tier.value}")
                                logging.info(f"   Requested: ${order_size_usd:.2f}")
                                logging.info(f"   Allowed max: ${resized_size:.2f}")
                                logging.info(f"   Executed size: ${resized_size:.2f}")
                                logging.info(f"   Reason: {resize_reason}")
                                logging.info(LOG_SEPARATOR)

                                # Update quantity to resized amount
                                quantity = resized_size
                                order_size_usd = resized_size
                                # Set flag for Kraken minimum enforcement below
                                tier_was_auto_resized = True
                            else:
                                # Trade is within limits
                                logging.info(f"✅ Tier validation passed: [{user_tier.value}] ${order_size_usd:.2f} trade")
                                logging.info(f"   Account balance: ${current_balance:.2f}")
                                logging.info(f"   Tier range: ${tier_config.trade_size_min:.2f}-${tier_config.trade_size_max:.2f}")
                        else:
                            # Fallback to old validation if auto_resize not available
                            is_valid, reason = validate_trade_size(order_size_usd, user_tier, current_balance)

                            if not is_valid:
                                logging.error(LOG_SEPARATOR)
                                logging.error("❌ TIER ENFORCEMENT: TRADE SIZE BLOCKED")
                                logging.error(LOG_SEPARATOR)
                                logging.error(f"   Tier: {user_tier.value}")
                                logging.error(f"   Account balance: ${current_balance:.2f}")
                                logging.error(f"   Trade size: ${order_size_usd:.2f}")
                                logging.error(f"   Reason: {reason}")
                                logging.error("   ⚠️  Trade blocked to prevent fee destruction")
                                logging.error(LOG_SEPARATOR)
                                return {
                                    "status": "error",
                                    "error": f"[{user_tier.value} Tier] {reason}"
                                }

                            # Log tier validation success
                            logging.info(f"✅ Tier validation passed: [{user_tier.value}] ${order_size_usd:.2f} trade")
                            logging.info(f"   Account balance: ${current_balance:.2f}")
                            logging.info(f"   Tier range: ${tier_config.trade_size_min:.2f}-${tier_config.trade_size_max:.2f}")

                except Exception as tier_err:
                    # Don't block trade if tier validation fails - just log warning
                    logging.warning(f"⚠️  Tier validation error (allowing trade): {tier_err}")

            # ✅ KRAKEN MINIMUM ENFORCEMENT: Check if trade meets Kraken's minimum
            # However, DO NOT bump up trades that were auto-resized down by tier limits
            # This prevents violating tier-based risk management for profit protection
            # EXCEPTION: Platform accounts are NOT subject to tier limits
            if side.lower() == 'buy' and size_type == 'quote':
                # Use Kraken minimum from imported constant
                kraken_min = KRAKEN_MINIMUM_ORDER_USD or 10.00

                # Log pre-clamp size so multiplier chain is always visible in logs,
                # regardless of whether the floor adjustment fires.
                logging.info(
                    f"   📐 Kraken size check [{symbol}]: "
                    f"pre-clamp=${quantity:.2f} | floor=${kraken_min:.2f}"
                )

                if quantity < kraken_min:
                    # Check if this trade was auto-resized down due to tier limits
                    # using explicit flag set during tier validation above
                    # CRITICAL: Only enforce tier protection for USER accounts, not MASTER
                    # Note: is_platform_account is defined at line 6691

                    if tier_was_auto_resized and not is_platform_account:
                        # USER account: Trade was resized down by tier limits, and result is below Kraken minimum
                        # REJECT the trade to protect tier-based risk management
                        logging.error(LOG_SEPARATOR)
                        logging.error("❌ TRADE REJECTED: Tier limit conflicts with Kraken minimum")
                        logging.error(LOG_SEPARATOR)
                        # Try to log tier details if available
                        if 'user_tier' in locals() and 'current_balance' in locals():
                            logging.error(f"   Tier: {user_tier.value}")
                            logging.error(f"   Account balance: ${current_balance:.2f}")
                        logging.error(f"   Tier-adjusted size: ${quantity:.2f}")
                        logging.error(f"   Kraken minimum: ${kraken_min:.2f}")
                        logging.error(f"   ⚠️  Cannot meet Kraken minimum without violating tier limits")
                        logging.error(f"   💡 Tier limits protect small USER accounts from excessive risk")
                        logging.error(f"   💡 Platform account is not subject to tier limits")
                        logging.error(LOG_SEPARATOR)
                        return {
                            "status": "error",
                            "error": f"Trade size ${quantity:.2f} below Kraken minimum ${kraken_min:.2f} after tier adjustment. Cannot execute without violating tier risk limits."
                        }
                    else:
                        # Either: (1) Trade wasn't tier-resized, OR (2) This is MASTER account
                        # Safe to bump up to Kraken minimum
                        original_quantity = quantity
                        quantity = kraken_min

                        if is_platform_account and tier_was_auto_resized:
                            # Platform account: tier resize occurred but we override for Kraken minimum
                            logging.info(LOG_SEPARATOR)
                            logging.info("💰 KRAKEN MINIMUM ENFORCEMENT: Trade rounded up (PLATFORM account)")
                            logging.info(LOG_SEPARATOR)
                            logging.info(f"   Original size: ${original_quantity:.2f}")
                            logging.info(f"   Kraken minimum: ${kraken_min:.2f}")
                            logging.info(f"   Adjusted size: ${quantity:.2f}")
                            logging.info(f"   Reason: Meeting Kraken's ${kraken_min:.2f} minimum order value")
                            logging.info(f"   🎯 PLATFORM account: Not subject to tier limits")
                            logging.info(LOG_SEPARATOR)
                        else:
                            # Normal Kraken minimum bump (not tier-resized)
                            logging.info(LOG_SEPARATOR)
                            logging.info("💰 KRAKEN MINIMUM ENFORCEMENT: Trade rounded up")
                            logging.info(LOG_SEPARATOR)
                            logging.info(f"   Original size: ${original_quantity:.2f}")
                            logging.info(f"   Kraken minimum: ${kraken_min:.2f}")
                            logging.info(f"   Adjusted size: ${quantity:.2f}")
                            logging.info(f"   Reason: Meeting Kraken's ${kraken_min:.2f} minimum order value")
                            logging.info(LOG_SEPARATOR)

                # Log post-clamp size so the final quantity submitted to Kraken
                # is always visible regardless of whether the floor fired.
                logging.info(
                    f"   ✅ Kraken size check [{symbol}]: "
                    f"post-clamp=${quantity:.2f}"
                )

            # ✅ PRE-FLIGHT BALANCE CHECK: Verify sufficient funds BEFORE sending to Kraken API
            # This prevents "EOrder:Insufficient funds" rejections from the API
            # Same pattern as Coinbase broker (lines 2550-2580)
            if side.lower() == 'buy' and not (force_liquidate or ignore_balance):
                balance_data = self._get_order_balance_snapshot()
                if balance_data and not balance_data.get('error', False):
                    trading_balance = float(balance_data.get('trading_balance', 0.0))
                    try:
                        min_trade_floor = max(
                            1.0,
                            float(
                                os.getenv('MIN_TRADE_USD')
                                or os.getenv('MIN_NOTIONAL_OVERRIDE')
                                or os.getenv('MIN_NOTIONAL_USD')
                                or '10.0'
                            ),
                        )
                    except (TypeError, ValueError):
                        min_trade_floor = 10.0

                    try:
                        allocation_pct = float(os.getenv('MAX_TRADE_PERCENT', '0.10')) * 100.0
                    except (TypeError, ValueError):
                        allocation_pct = 10.0

                    logging.info(f"💰 Pre-flight balance check for {symbol}:")
                    logging.info(f"   Available: ${trading_balance:.2f}")
                    logging.info(f"   Required:  ${quantity:.2f}")

                    # Add 2% safety buffer for fees/rounding (Kraken typically takes 0.16-0.26%)
                    safety_buffer = quantity * 0.02  # 2% buffer
                    required_with_buffer = quantity + safety_buffer

                    if trading_balance < required_with_buffer:
                        error_msg = f"Insufficient funds: ${trading_balance:.2f} available, ${required_with_buffer:.2f} required (with 2% fee buffer)"
                        logging.error(f"❌ PRE-FLIGHT CHECK FAILED: {error_msg}")
                        logging.error(f"   Bot detected ${trading_balance:.2f} but needs ${required_with_buffer:.2f} for this order")
                        logging.error(f"   This prevents 'EOrder:Insufficient funds' rejection from Kraken API")
                        logging.error(
                            "   Sizing diagnostics: order=$%.2f fee_buffer=$%.2f min_trade_usd=$%.2f allocation_pct=%.2f%%",
                            quantity,
                            safety_buffer,
                            min_trade_floor,
                            allocation_pct,
                        )

                        # Return unfilled status to prevent API call
                        return {
                            "status": "unfilled",
                            "error": "INSUFFICIENT_FUND",
                            "message": error_msg,
                            "partial_fill": False,
                            "filled_pct": 0.0
                        }
                    else:
                        logging.info(f"   ✅ Balance sufficient: ${trading_balance:.2f} available >= ${required_with_buffer:.2f} required")

            # ✅ CRITICAL FIX: Convert USD quantity to base currency volume for Kraken
            # Kraken's AddOrder API expects 'volume' in base currency (e.g., number of tokens)
            # not in quote currency (USD). When size_type='quote', we need to convert.
            #
            # Example: To buy $9.16 worth of FIDA at $0.97/FIDA:
            #   volume = $9.16 / $0.97 = 9.44 FIDA (base currency)
            #
            # This fixes "volume minimum not met" errors when trades are auto-resized
            # to tier limits but the USD amount is too small to meet minimum volume requirements.
            #
            # NOTE: SELL orders always use size_type='base' (selling specific token quantity),
            # so this conversion is only needed for BUY orders with size_type='quote'.
            volume_for_order = quantity  # Default: use quantity as-is

            if size_type == 'quote' and side.lower() == 'buy':
                # For BUY orders with quote currency (USD), convert to base currency
                logging.debug(f"🔄 Converting USD quantity to base currency volume for Kraken")
                logging.debug(f"   Quote amount (USD): ${quantity:.2f}")

                # Get current market price for conversion
                current_price = self.get_current_price(symbol)

                if not current_price or current_price <= 0:
                    error_msg = f"Cannot convert USD to volume: price unavailable for {symbol}"
                    logging.error(f"❌ {error_msg}")
                    logging.error(f"   USD amount: ${quantity:.2f}")
                    logging.error(f"   Price: {current_price}")
                    return {
                        "status": "error",
                        "error": "PRICE_UNAVAILABLE",
                        "message": error_msg
                    }

                # Reserve small quote headroom to absorb fee/slippage drift.
                # Guard near-minimum orders so we do not fall below Kraken min.
                try:
                    _buy_headroom_pct = float(os.environ.get("NIJA_KRAKEN_BUY_HEADROOM_PCT", "0.005"))
                except (TypeError, ValueError):
                    _buy_headroom_pct = 0.005
                _buy_headroom_pct = min(max(_buy_headroom_pct, 0.0), 0.05)
                _min_quote = float(KRAKEN_MINIMUM_ORDER_USD or 10.00)
                _quote_after_headroom = quantity * (1.0 - _buy_headroom_pct)
                if quantity >= _min_quote and _quote_after_headroom < _min_quote:
                    _quote_after_headroom = quantity

                # Convert USD to base currency volume
                volume_for_order = _quote_after_headroom / current_price
                logging.info(f"📊 USD to Volume Conversion:")
                logging.info(f"   USD amount: ${quantity:.2f}")
                logging.info(f"   Fee/slippage headroom: {_buy_headroom_pct * 100:.2f}%")
                logging.info(f"   Effective USD for volume: ${_quote_after_headroom:.2f}")
                logging.info(f"   Price: ${current_price:.8f}")
                logging.info(f"   Volume (base): {volume_for_order:.8f}")

                # ✅ VALIDATION: Check if converted volume meets Kraken minimums
                # This prevents "volume minimum not met" rejections
                if validate_order_size:
                    is_valid, validation_error = validate_order_size(
                        pair=kraken_symbol,
                        volume=volume_for_order,
                        price=current_price,
                        side=side
                    )

                    if not is_valid:
                        logging.error(LOG_SEPARATOR)
                        logging.error("❌ KRAKEN ORDER VALIDATION FAILED")
                        logging.error(LOG_SEPARATOR)
                        logging.error(f"   Symbol: {kraken_symbol}")
                        logging.error(f"   USD amount: ${quantity:.2f}")
                        logging.error(f"   Converted volume: {volume_for_order:.8f}")
                        logging.error(f"   Price: ${current_price:.8f}")
                        logging.error(f"   Validation error: {validation_error}")
                        logging.error("   ⚠️  Trade size too small after conversion")
                        logging.error(LOG_SEPARATOR)
                        return {
                            "status": "error",
                            "error": "INTERNAL_DISPATCH_FAILURE: pre-dispatch:VOLUME_TOO_SMALL",
                            "message": validation_error,
                            "broker_dispatch": False,
                            "v2_pre_submit_proven": True,
                        }

                    logging.info(f"   ✅ Volume validation passed: {volume_for_order:.8f} meets Kraken minimums")

            # ── Fix 5: Maker-preferred orders ────────────────────────────────
            # When NIJA_PREFER_MAKER_ORDERS=true (default), place a post-only
            # limit order at the current price so the order rests in the book
            # and pays the maker fee (~0.16 %) instead of the taker fee (~0.26 %).
            # This cuts round-trip fees nearly in half.
            #
            # Kraken post-only: ordertype=limit + oflags=post
            #   • If the order would cross the spread and fill immediately, Kraken
            #     rejects it with "EOrder:Post only order".  We catch that rejection
            #     and fall back to a plain market order so execution is never lost.
            #   • For SELL orders we fetch the current price here (reuses the price
            #     already fetched for BUY conversions above when available).
            _prefer_maker = os.environ.get("NIJA_PREFER_MAKER_ORDERS", "true").lower() not in ("0", "false", "no")

            if _prefer_maker:
                # Reuse current_price already fetched above; fetch if not yet set.
                _maker_price = locals().get('current_price') or None
                if not _maker_price or _maker_price <= 0:
                    try:
                        _maker_price = self.get_current_price(symbol)
                    except Exception:
                        _maker_price = None

                if _maker_price and _maker_price > 0:
                    order_params = {
                        'pair':      kraken_symbol,
                        'type':      order_type,
                        'ordertype': 'limit',
                        'price':     str(round(_maker_price, 8)),
                        'volume':    str(volume_for_order),
                        'oflags':    'post',   # post-only — guarantees maker fill
                    }
                    logging.info(
                        f"📌 MAKER order [{symbol}]: {order_type} {volume_for_order:.8f} "
                        f"@ ${_maker_price:.8f} (post-only, oflags=post)"
                    )
                else:
                    # Price unavailable — fall back to market silently
                    _prefer_maker = False

            if not _prefer_maker:
                order_params = {
                    'pair':      kraken_symbol,
                    'type':      order_type,
                    'ordertype': 'market',
                    'volume':    str(volume_for_order),
                }

            # Determine API category: ENTRY for buy, EXIT for sell
            if KrakenAPICategory is not None:
                api_category = KrakenAPICategory.ENTRY if side.lower() == 'buy' else KrakenAPICategory.EXIT
            else:
                api_category = None

            result = self._kraken_private_call('AddOrder', order_params, category=api_category)

            # ── Maker-order fallback: retry as market if post-only was rejected ──
            if (
                _prefer_maker
                and result
                and result.get('error')
                and any('Post only' in str(e) or 'post only' in str(e).lower() for e in result['error'])
            ):
                logging.warning(
                    f"⚠️  Post-only order rejected for {symbol} (would cross spread) — "
                    f"retrying as market order"
                )
                fallback_params = {
                    'pair':      kraken_symbol,
                    'type':      order_type,
                    'ordertype': 'market',
                    'volume':    str(volume_for_order),
                }
                result = self._kraken_private_call('AddOrder', fallback_params, category=api_category)

            # ✅ SAFETY CHECK #2: Hard-stop on rejected orders
            # DO NOT allow rejected orders to be recorded as successful trades
            if result and 'error' in result and result['error']:
                error_msgs = ', '.join(result['error'])
                logging.error(LOG_SEPARATOR)
                logging.error("❌ KRAKEN ORDER REJECTED - ABORTING")
                logging.error(LOG_SEPARATOR)
                logging.error(f"   Symbol: {kraken_symbol}, Side: {order_type}, Volume: {volume_for_order:.8f}")
                if size_type == 'quote' and side.lower() == 'buy':
                    logging.error(f"   Original USD amount: ${quantity:.2f}")
                logging.error(f"   Rejection Reason: {error_msgs}")
                logging.error("   ⚠️  ORDER REJECTED - DO NOT RECORD TRADE")
                logging.error(LOG_SEPARATOR)
                # Return error status to prevent recording this as a successful trade
                return {"status": "error", "error": error_msgs}

            # ✅ REQUIREMENT 1: VERIFY TXID EXISTS (no txid → no trade → nothing visible)
            if result and 'result' in result:
                order_result = result['result']
                txid = order_result.get('txid', [])
                order_id = txid[0] if txid else None

                # ✅ SAFETY CHECK #3: Require txid before recording position
                # If no txid → trade not executed → return error
                if not order_id:
                    account_label = f"{self.account_identifier}" if hasattr(self, 'account_identifier') else "UNKNOWN"
                    logging.error(LOG_SEPARATOR)
                    logging.error(f"❌ KRAKEN ORDER FAILED - NO TXID RETURNED")
                    logging.error(LOG_SEPARATOR)
                    logging.error(f"   Account: {account_label}")
                    logging.error(f"   Symbol: {kraken_symbol}, Side: {order_type}, Quantity: {quantity}")
                    logging.error(f"   API Response: {result}")
                    logging.error("   ⚠️  NO TRADE EXECUTED - Kraken must return txid for valid order")
                    logging.error(LOG_SEPARATOR)
                    # Return error status to prevent recording this as a successful trade
                    return {"status": "error", "error": "No txid returned from Kraken - order did not execute"}

                logging.info(f"✅ Kraken txid received: {order_id}")

                # Enhanced trade confirmation logging with account identification
                account_label = f"{self.account_identifier}" if hasattr(self, 'account_identifier') else "UNKNOWN"

                # FIRST LIVE TRADE BANNER (for legal/operational protection)
                global _FIRST_TRADE_EXECUTED
                with _FIRST_TRADE_LOCK:
                    if not _FIRST_TRADE_EXECUTED:
                        _FIRST_TRADE_EXECUTED = True
                        logging.info("")
                        logging.info(LOG_SEPARATOR)
                        logging.info("🚨 FIRST LIVE TRADE EXECUTED 🚨")
                        logging.info(LOG_SEPARATOR)
                        logging.info(f"   Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
                        logging.info(f"   Symbol: {kraken_symbol}")
                        logging.info(f"   Size: {quantity} (base currency)")
                        logging.info(f"   Account: {account_label}")
                        logging.info(f"   Side: {order_type.upper()}")
                        logging.info(f"   Exchange: Kraken")
                        logging.info("")
                        logging.info("   This confirms live trading is operational.")
                        logging.info("   All subsequent trades will be logged normally.")
                        logging.info(LOG_SEPARATOR)
                        logging.info("")

                logging.info(LOG_SEPARATOR)
                logging.info(f"✅ TRADE CONFIRMATION - {account_label}")
                logging.info(LOG_SEPARATOR)
                logging.info(f"   Exchange: Kraken")
                logging.info(f"   Order Type: {order_type.upper()}")
                logging.info(f"   Symbol: {kraken_symbol}")
                logging.info(f"   Quantity: {quantity}")
                logging.info(f"   Order ID: {order_id}")
                logging.info(f"   Account: {account_label}")
                logging.info(f"   Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
                logging.info(LOG_SEPARATOR)

                # Flush logs immediately to ensure confirmation is visible
                if _root_logger.handlers:
                    for handler in _root_logger.handlers:
                        handler.flush()

                # COPY TRADING: Emit trade signal for platform account trades
                # This allows user accounts to replicate platform trades automatically
                try:
                    # Only emit signals for PLATFORM accounts (not USER accounts)
                    if self.account_type == AccountType.PLATFORM:
                        from trade_signal_emitter import emit_trade_signal

                        # Get current balance for position sizing
                        balance_data = self.get_account_balance_detailed()
                        platform_balance = balance_data.get('trading_balance', 0.0) if balance_data else 0.0

                        # Get current price for this symbol
                        # For market orders, use a reasonable estimate
                        # In future, could fetch actual execution price from order details
                        exec_price = 0.0
                        try:
                            # Try to get current market price using public API
                            # Ticker is a public endpoint, so we use query_public instead of _kraken_private_call
                            # Suppress pykrakenapi's print() statements
                            with suppress_pykrakenapi_prints():
                                ticker_result = self.api.query_public('Ticker', {'pair': kraken_symbol})
                            if ticker_result and 'result' in ticker_result:
                                ticker_data = ticker_result['result'].get(kraken_symbol, {})
                                if ticker_data:
                                    # Use last trade price if available
                                    last_price = ticker_data.get('c', [0.0])[0]  # 'c' is last trade closed array [price, lot volume]
                                    exec_price = float(last_price) if last_price else 0.0
                        except Exception as price_err:
                            logger.debug(f"Could not fetch execution price: {price_err}")

                        # Determine broker name
                        broker_name = self.broker_type.value.lower() if hasattr(self, 'broker_type') else 'kraken'

                        # Determine size_type (Kraken uses base currency quantity for market orders)
                        size_type = 'base'

                        logger.info("📡 Emitting trade signal to copy engine")

                        # Emit signal
                        signal_emitted = emit_trade_signal(
                            broker=broker_name,
                            symbol=symbol,  # Use original symbol format (e.g., BTC-USD)
                            side=side,
                            price=exec_price if exec_price else 0.0,
                            size=quantity,
                            size_type=size_type,
                            order_id=order_id,
                            platform_balance=platform_balance
                        )

                        # ENHANCED COPY TRADING: Also trigger direct on_platform_trade hook
                        # This provides a simplified interface for copy trading implementations
                        try:
                            from bot.kraken_copy_trading import on_platform_trade  # type: ignore[import]

                            # Build trade object for hook
                            trade_obj = {
                                'symbol': symbol,
                                'side': side,
                                'size': quantity,
                                'platform_balance': platform_balance,
                                'price': exec_price if exec_price else 0.0,
                                'order_id': order_id,
                                'broker': broker_name
                            }

                            logger.info("🎯 Triggering on_platform_trade hook for direct copy execution")
                            on_platform_trade(trade_obj)
                            logger.info("✅ on_platform_trade hook completed")
                        except ImportError:
                            logger.debug("on_platform_trade hook not available (expected for non-copy-trading setups)")
                        except Exception as hook_err:
                            logger.warning(f"⚠️ on_platform_trade hook failed: {hook_err}")
                            logger.warning(f"   Copy trading may not execute properly")

                        # Confirm signal emission status
                        if signal_emitted:
                            logger.info(f"✅ Trade signal emitted successfully for {symbol} {side}")
                        else:
                            logger.error(f"❌ Trade signal emission FAILED for {symbol} {side}")
                            logger.error("   ⚠️ User accounts will NOT copy this trade!")
                except Exception as signal_err:
                    # Don't fail the trade if signal emission fails
                    logger.warning(f"   ⚠️ Trade signal emission failed: {signal_err}")
                    logger.warning(f"   ⚠️ User accounts will NOT copy this trade!")
                    logger.warning(f"   Traceback: {traceback.format_exc()}")

                return {
                    "status": "filled",
                    "order_id": order_id,
                    "symbol": kraken_symbol,
                    "side": order_type,
                    "quantity": quantity,
                    "account": account_label  # Add account identification to result
                }

            logger.error("❌ Kraken order failed: No result data")
            return {"status": "error", "error": "No result data"}

        except NoncePauseActive as _npa:
            # Nonce trading pause is active — fail fast instead of sleeping.
            # The nonce recovery runs asynchronously; this cycle is skipped and
            # the next scan will retry automatically.
            logger.warning("⚠️  NONCE PAUSE: %s", _npa)
            logger.warning("   Skipping cycle — will retry next scan")
            return {
                "status": "nonce_skip",
                "error": "NONCE_PAUSE",
                "message": str(_npa),
            }

        except Exception as e:
            logger.error(f"Kraken order error: {e}")
            return {"status": "error", "error": str(e)}

    def get_positions(self) -> List[Dict]:
        """
        Get open positions (non-zero balances) enriched with current prices.

        Returns:
            list: List of position dicts with symbol, quantity, currency,
                  current_price, and size_usd. Prices are batch-fetched in
                  a single Ticker API call to minimise rate-limit pressure.
        """
        try:
            if not self.api:
                return []

            # Get account balance using serialized API call
            # Use MONITORING category for balance checks (conservative rate limiting)
            balance_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
            balance = self._kraken_private_call('Balance', category=balance_category)

            if balance and 'error' in balance and balance['error']:
                error_msgs = ', '.join(balance['error'])
                logger.error(f"Error fetching Kraken positions: {error_msgs}")
                return []

            if not (balance and 'result' in balance):
                return []

            result = balance['result']
            raw_positions = []  # (symbol, currency, balance_val, kraken_pair)

            for asset, amount in result.items():
                balance_val = float(amount)

                # Skip USD/USDT and zero balances
                if asset in ['ZUSD', 'USDT'] or balance_val <= 0:
                    continue

                # Convert Kraken asset codes to standard format
                # XXBT -> BTC, XETH -> ETH, etc.
                currency = asset
                if currency.startswith('X') and len(currency) == 4:
                    currency = currency[1:]
                if currency == 'XBT':
                    currency = 'BTC'

                # CRITICAL FIX: Create symbol with dash separator to avoid ambiguity
                # This prevents ARBUSD being misinterpreted as ARB-BUSD instead of ARB-USD
                # Always use dash separator for Kraken symbols: ARB-USD, ETH-USD, etc.
                symbol = f'{currency}-USD'

                # CRITICAL FIX: Filter out unsupported symbols before adding to positions
                # This prevents orphaned positions from unsupported pairs (e.g., BUSD-based)
                if not self.supports_symbol(symbol):
                    logger.debug(f"⏭️ Skipping unsupported position: {symbol} (balance: {balance_val} {currency})")
                    continue

                # Determine Kraken pair name for batch Ticker fetch
                kraken_pair = None
                if convert_to_kraken is not None:
                    try:
                        kraken_pair = convert_to_kraken(symbol)
                    except Exception:
                        pass

                raw_positions.append((symbol, currency, balance_val, kraken_pair))

            if not raw_positions:
                return []

            # Batch-fetch current prices for all positions in ONE Ticker API call.
            # Kraken Ticker accepts a comma-separated list of pairs, so we avoid
            # N individual per-symbol price calls (each rate-limited at ~5-30s).
            batch_prices: Dict[str, float] = {}
            kraken_pairs = [kp for _, _, _, kp in raw_positions if kp]
            if kraken_pairs:
                try:
                    pair_str = ','.join(kraken_pairs)
                    with suppress_pykrakenapi_prints():
                        ticker_result = self.api.query_public('Ticker', {'pair': pair_str})
                    if ticker_result and 'result' in ticker_result:
                        for pair_key, ticker_data in ticker_result['result'].items():
                            last_price_arr = ticker_data.get('c', [None])
                            if last_price_arr and last_price_arr[0]:
                                try:
                                    batch_prices[pair_key.upper()] = float(last_price_arr[0])
                                except (ValueError, TypeError):
                                    pass
                except Exception as _ticker_err:
                    logger.warning(f"Batch Ticker fetch failed, prices will be fetched per-symbol: {_ticker_err}")

            positions = []
            for symbol, currency, balance_val, kraken_pair in raw_positions:
                # Look up price from batch result; fall back to individual fetch
                current_price = 0.0
                if kraken_pair and kraken_pair.upper() in batch_prices:
                    current_price = batch_prices[kraken_pair.upper()]
                elif kraken_pair:
                    # Fallback: individual price fetch (slower, but correct for edge cases)
                    try:
                        fetched = self.get_current_price(symbol)
                        if fetched and fetched > 0:
                            current_price = fetched
                    except Exception:
                        pass

                # Skip positions we cannot price — cannot determine tradability without a price
                if current_price <= 0:
                    logger.debug(
                        f"⏭️ Skipping {symbol}: price unavailable "
                        f"(cannot determine tradability)"
                    )
                    continue

                size_usd = balance_val * current_price

                # Skip true dust positions (below the hard floor).
                # Positions between DUST_THRESHOLD_USD and the exchange minimum order
                # size are still returned here; the trading strategy applies a
                # higher filter (EXCHANGE_MIN_ORDER_SIZE) when counting positions.
                if size_usd < DUST_THRESHOLD_USD:
                    logger.debug(
                        f"⏭️ Skipping dust position {symbol}: "
                        f"qty={balance_val}, value=${size_usd:.4f}"
                    )
                    continue

                positions.append({
                    'symbol': symbol,
                    'quantity': balance_val,
                    'currency': currency,
                    'current_price': current_price,
                    'size_usd': size_usd,
                })

            return positions

        except Exception as e:
            if _is_local_kraken_read_contention(e):
                logger.warning(
                    "KRAKEN_LOCAL_READ_CONTENTION_V245_POSITION_EXCLUDED account=%s "
                    "health_counter_unchanged=true availability_unchanged=true "
                    "exit_only_unchanged=true position_snapshot_fail_closed=true "
                    "exchange_unavailability_unproven=true error=%s",
                    self.account_identifier,
                    str(e)[:180],
                )
                return []
            self._demote_on_writer_authority_failure(e)
            logger.error(f"Error fetching Kraken positions: {e}")
            return []

    def get_real_entry_price(self, symbol: str) -> Optional[float]:
        """
        Get real entry price for *symbol* with three layers of resilience:

        1. **In-memory cache** — return immediately if already fetched this session.
        2. **Local entry price store** — check the JSON-backed store populated when
           trades execute; avoids redundant API calls after restarts.
        3. **Kraken TradesHistory API** — up to 3 retries (backoff: 1.5 s, 3 s, 4.5 s).

        Successful results are cached permanently in memory and in the local store.

        Args:
            symbol: Standard format symbol (e.g., 'BTC-USD', 'ETH-USD')

        Returns:
            Volume-weighted average entry price if found, None otherwise
        """
        # ── Layer 1: in-memory permanent cache ────────────────────────────────
        with self._entry_price_cache_lock:
            cached = self._entry_price_cache.get(symbol)
        if cached is not None:
            return cached

        # ── Layer 2: local entry price store (JSON) ───────────────────────────
        if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
            try:
                local_price = _get_eps().get(symbol)
                if local_price and local_price > 0:
                    logger.debug(f"[EntryPrice] {symbol}: Using local store price ${local_price:.6g}")
                    with self._entry_price_cache_lock:
                        self._entry_price_cache[symbol] = local_price
                    return local_price
            except Exception as _eps_err:
                logger.debug(f"[EntryPrice] {symbol}: local store lookup failed: {_eps_err}")

        # ── Layer 3: Kraken TradesHistory API (3× retry with backoff) ─────────
        if not self.api:
            logger.debug(f"[EntryPrice] {symbol}: Kraken API not connected")
            return None

        # Convert standard symbol to Kraken pair format for filtering
        kraken_pair = None
        if convert_to_kraken is not None:
            kraken_pair = convert_to_kraken(symbol)

        symbol_currency = symbol.replace('-USD', '').replace('-USDT', '')
        match_pairs: set = set()
        if kraken_pair:
            match_pairs.add(kraken_pair.upper())
        match_pairs.add(f"X{symbol_currency}ZUSD")
        match_pairs.add(f"{symbol_currency}USD")
        match_pairs.add(f"X{symbol_currency}ZUSDT")
        match_pairs.add(f"{symbol_currency}USDT")
        match_pairs.add(f"{symbol_currency}/USD")
        match_pairs.add(f"{symbol_currency}/USDT")

        last_exc = None
        _deadline = time.monotonic() + _TRADE_HISTORY_TIMEOUT_SECONDS
        for attempt in range(3):
            # Hard-stop: don't start a new attempt after the wall-clock deadline
            if time.monotonic() > _deadline:
                logger.warning(
                    f"[EntryPrice] {symbol}: trade history deadline exceeded "
                    f"({_TRADE_HISTORY_TIMEOUT_SECONDS}s) — skipping remaining retries"
                )
                break
            try:
                history_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
                response = self._kraken_private_call('TradesHistory', category=history_category)

                if not response or 'result' not in response:
                    logger.debug(f"[EntryPrice] {symbol}: No trade history response")
                    return None

                if response.get('error'):
                    error_msgs = ', '.join(response['error'])
                    logger.warning(f"[EntryPrice] {symbol}: Kraken TradesHistory error: {error_msgs}")
                    return None

                trades = response['result'].get('trades', {})
                if not trades:
                    logger.debug(f"[EntryPrice] {symbol}: No trade history found")
                    return None

                # Collect all BUY trades for this symbol
                buy_trades = []
                for _tid, trade in trades.items():
                    trade_pair = trade.get('pair', '').upper()
                    if trade.get('type', '').lower() != 'buy':
                        continue
                    pair_matches = (
                        trade_pair in match_pairs
                        or symbol_currency.upper() in trade_pair
                    )
                    if not pair_matches:
                        continue
                    try:
                        price = float(trade.get('price', 0))
                        vol = float(trade.get('vol', 0))
                        trade_time = float(trade.get('time', 0))
                        if price > 0 and vol > 0:
                            buy_trades.append((trade_time, price, vol))
                    except (ValueError, TypeError):
                        continue

                if not buy_trades:
                    logger.debug(f"[EntryPrice] {symbol}: No BUY trades found in Kraken history")
                    return None

                # VWAP of all found BUY trades (most recent first)
                buy_trades.sort(key=lambda t: t[0], reverse=True)
                total_vol = sum(vol for _, _, vol in buy_trades)
                vwap = sum(price * vol for _, price, vol in buy_trades) / total_vol

                logger.info(
                    f"[EntryPrice] {symbol}: Fetched ${vwap:.4f} from Kraken history "
                    f"(VWAP of {len(buy_trades)} buy trade(s))"
                )
                # Persist to in-memory cache and local store
                with self._entry_price_cache_lock:
                    self._entry_price_cache[symbol] = vwap
                if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
                    try:
                        _get_eps().save(symbol, vwap)
                    except Exception:
                        pass
                return vwap

            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    delay = 1.5 * (attempt + 1)
                    logger.warning(
                        f"[EntryPrice] {symbol}: Kraken TradesHistory attempt {attempt + 1}/3 failed "
                        f"({exc}); retrying in {delay:.1f}s"
                    )
                    time.sleep(delay)

        logger.warning(f"[EntryPrice] {symbol}: All 3 Kraken attempts failed ({last_exc})")
        return None

    def get_bulk_entry_prices(self, symbols: List[str]) -> Dict[str, float]:
        """
        Bulk fetch entry prices from Kraken trade history for multiple symbols at once.

        Fetches paginated TradesHistory once and builds a symbol→VWAP entry price map.
        Far more efficient than calling get_real_entry_price() individually for each symbol
        (one API call instead of N calls, each rate-limited at ~30s each).

        Args:
            symbols: List of standard format symbols (e.g., ['BTC-USD', 'ETH-USD'])

        Returns:
            Dict mapping symbol -> VWAP entry price from most recent BUY trades.
            Symbols with no BUY trades found are absent from the dict.
        """
        if not self.api or not symbols:
            return {}

        # ── Bulk entry price cache (TTL) ──────────────────────────────────────
        # Return the cached result when it is still fresh — this prevents a
        # blocking TradesHistory API call on every adoption cycle.
        if (self._bulk_entry_prices_cache
                and self._bulk_entry_prices_cache_time is not None
                and (time.time() - self._bulk_entry_prices_cache_time) < _BULK_PRICE_CACHE_TTL_SECONDS):
            _cache_age = time.time() - self._bulk_entry_prices_cache_time
            logger.debug(
                f"   Bulk entry price cache hit "
                f"({len(self._bulk_entry_prices_cache)} symbol(s), "
                f"age {_cache_age:.0f}s / TTL {_BULK_PRICE_CACHE_TTL_SECONDS}s)"
            )
            return dict(self._bulk_entry_prices_cache)

        entry_prices: Dict[str, float] = {}

        try:
            logger.info(f"   📋 Bulk-fetching entry prices for {len(symbols)} symbols from Kraken trade history...")

            # Build match-pair sets for every requested symbol.
            # Kraken returns pairs in many formats (e.g. XXBTZUSD, XBTUSD, BTC/USD),
            # so we pre-build all known variants to avoid per-symbol re-computation.
            symbol_match_sets: Dict[str, tuple] = {}
            for symbol in symbols:
                symbol_currency = symbol.replace('-USD', '').replace('-USDT', '')
                match_pairs: set = set()
                if convert_to_kraken is not None:
                    try:
                        kraken_pair = convert_to_kraken(symbol)
                        if kraken_pair:
                            match_pairs.add(kraken_pair.upper())
                    except Exception:
                        pass
                # Common Kraken pair variants
                match_pairs.update([
                    f"X{symbol_currency}ZUSD",
                    f"{symbol_currency}USD",
                    f"X{symbol_currency}ZUSDT",
                    f"{symbol_currency}USDT",
                    f"{symbol_currency}/USD",
                    f"{symbol_currency}/USDT",
                ])
                symbol_match_sets[symbol] = (symbol_currency, match_pairs)

            # Accumulate BUY trades per symbol across paginated TradesHistory pages.
            # Kraken returns up to 50 trades per page; we page until we have prices for
            # all symbols or exhaust available history (up to MAX_PAGES × 50 trades).
            all_buy_trades: Dict[str, list] = {}   # symbol -> [(trade_time, price, vol)]
            history_category = KrakenAPICategory.MONITORING if KrakenAPICategory is not None else None
            MAX_PAGES = 5  # Cap at 250 trades — keeps the fetch within the hard timeout
            offset = 0
            total_trade_count = None  # filled from first response
            _bulk_deadline = time.monotonic() + _TRADE_HISTORY_TIMEOUT_SECONDS

            for page in range(MAX_PAGES):
                # Hard wall-clock deadline — don't start another page after timeout
                if time.monotonic() > _bulk_deadline:
                    logger.warning(
                        f"   Bulk fetch: wall-clock deadline ({_TRADE_HISTORY_TIMEOUT_SECONDS}s) "
                        f"exceeded after {page} page(s) — stopping early"
                    )
                    break

                params = {'ofs': offset} if offset > 0 else {}
                response = self._kraken_private_call('TradesHistory', params, category=history_category)

                if not response or 'result' not in response:
                    logger.debug(f"   Bulk fetch: no result on page {page + 1} (offset={offset})")
                    break

                if response.get('error'):
                    error_msgs = ', '.join(response['error'])
                    logger.warning(f"   Bulk fetch TradesHistory error: {error_msgs}")
                    break

                result = response['result']
                trades = result.get('trades', {})
                if total_trade_count is None:
                    total_trade_count = result.get('count', 0)

                if not trades:
                    break

                # Match each BUY trade to a requested symbol
                for _trade_id, trade in trades.items():
                    if trade.get('type', '').lower() != 'buy':
                        continue

                    trade_pair = trade.get('pair', '').upper()

                    for symbol, (symbol_currency, match_pairs) in symbol_match_sets.items():
                        if trade_pair in match_pairs or symbol_currency.upper() in trade_pair:
                            try:
                                price = float(trade.get('price', 0))
                                vol = float(trade.get('vol', 0))
                                trade_time = float(trade.get('time', 0))
                                if price > 0 and vol > 0:
                                    all_buy_trades.setdefault(symbol, []).append((trade_time, price, vol))
                            except (ValueError, TypeError):
                                pass
                            break  # Each trade belongs to at most one symbol

                offset += len(trades)

                # Stop early once we've found prices for every requested symbol
                if len(all_buy_trades) >= len(symbols):
                    logger.debug(f"   Bulk fetch: found prices for all {len(symbols)} symbols after {page + 1} page(s)")
                    break

                # Stop if we've consumed all available trades
                if total_trade_count is not None and offset >= total_trade_count:
                    break

            # Compute VWAP per symbol from accumulated BUY trades
            for symbol, trades_data in all_buy_trades.items():
                if not trades_data:
                    continue
                total_vol = sum(vol for _, _, vol in trades_data)
                if total_vol > 0:
                    vwap = sum(price * vol for _, price, vol in trades_data) / total_vol
                    entry_prices[symbol] = vwap
                    logger.debug(f"   {symbol}: VWAP entry price ${vwap:.4f} ({len(trades_data)} buy trade(s))")

            found_count = len(entry_prices)
            missing_count = len(symbols) - found_count
            logger.info(
                f"   ✅ Bulk entry prices: {found_count}/{len(symbols)} found"
                + (f", {missing_count} not found in trade history" if missing_count else "")
            )

            # Persist results in the TTL cache so subsequent adoption cycles are instant
            if entry_prices:
                self._bulk_entry_prices_cache = dict(entry_prices)
                self._bulk_entry_prices_cache_time = time.time()

        except Exception as e:
            logger.warning(f"   Bulk entry price fetch failed: {e}")

        return entry_prices

    def get_candles(self, symbol: str, timeframe: str, count: int) -> List[Dict]:
        """
        Get historical candle data from Kraken.

        Args:
            symbol: Trading pair (e.g., 'BTC-USD' or 'XBTUSD')
            timeframe: Candle interval ('1m', '5m', '15m', '1h', '1d', etc.)
            count: Number of candles to fetch (max 720)

        Returns:
            list: List of candle dicts with OHLCV data
        """
        try:
            if not self.kraken_api:
                return []

            # CRITICAL FIX: Use symbol mapper to convert to Kraken format
            # This ensures we use the correct format (e.g., XETHZUSD, XXBTZUSD)
            # instead of incorrect formats like ETHUSD, BTCUSD
            kraken_symbol = None
            normalized_symbol = normalize_symbol_for_broker(symbol, self.broker_type.value)

            if convert_to_kraken:
                kraken_symbol = convert_to_kraken(normalized_symbol)
                if not kraken_symbol:
                    logger.error(f"❌ Cannot convert {symbol} to Kraken format for candles")
                    return []
            else:
                # Fallback: Manual conversion if symbol mapper not available
                kraken_symbol = normalized_symbol.replace('-', '').upper()
                if kraken_symbol.startswith('BTC'):
                    kraken_symbol = kraken_symbol.replace('BTC', 'XBT', 1)

            # Map timeframe to Kraken interval (in minutes)
            # Kraken supports: 1, 5, 15, 30, 60, 240, 1440, 10080, 21600
            interval_map = {
                "1m": 1,
                "5m": 5,
                "15m": 15,
                "30m": 30,
                "1h": 60,
                "4h": 240,
                "1d": 1440
            }

            kraken_interval = interval_map.get(timeframe.lower(), 5)

            # Fetch OHLC data using pykrakenapi
            # CRITICAL FIX: pykrakenapi 0.3.2 retries indefinitely on RemoteDisconnected.
            # Wrap in a 15-second thread timeout so a broken connection never hangs the
            # position-analysis loop for hours (root cause of 13,000s+ pre-scan times).
            _ohlc_result_holder: List[Any] = [None]
            _ohlc_err_holder: List[Any] = [None]
            _kraken_symbol_cap  = kraken_symbol
            _kraken_interval_cap = kraken_interval
            def _fetch_ohlc():
                try:
                    with suppress_pykrakenapi_prints():
                        _ohlc_result_holder[0] = self.kraken_api.get_ohlc_data(
                            _kraken_symbol_cap,
                            interval=_kraken_interval_cap,
                            ascending=True,
                        )
                except Exception as _oe:
                    _ohlc_err_holder[0] = _oe
            _ohlc_thread = threading.Thread(target=_fetch_ohlc, daemon=True)
            _ohlc_thread.start()
            _ohlc_thread.join(15)  # 15-second hard cap per candle fetch
            if _ohlc_thread.is_alive():
                logging.warning(
                    f"⏱️  get_ohlc_data for {symbol} timed out (15s) — returning []"
                )
                return []
            if _ohlc_err_holder[0] is not None:
                raise _ohlc_err_holder[0]
            ohlc, last = _ohlc_result_holder[0]

            # Convert to standard format (vectorised – avoids iterrows overhead)
            tail = ohlc.tail(count)
            timestamps = [int(ts.timestamp()) for ts in tail.index]
            ohlcv_data = tail[['open', 'high', 'low', 'close', 'volume']].astype(float).values
            candles = [
                {'time': ts, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v}
                for ts, (o, h, l, c, v) in zip(timestamps, ohlcv_data)
            ]

            return candles

        except Exception as e:
            logging.error(f"Error fetching Kraken candles: {e}")
            return []

    def supports_asset_class(self, asset_class: str) -> bool:
        """
        Return the asset classes exposed by this Kraken API adapter.

        - Crypto: Spot trading via Kraken API (fully supported)
        - Futures: Via Kraken Futures API (enabled)
        - Stocks: Kraken Securities is a separate brokerage surface and is not
          exposed through this spot/futures adapter
        - Options: Not exposed through this adapter

        Returns:
            bool: True if asset class is supported
        """
        supported = asset_class.lower() in ["crypto", "cryptocurrency", "futures"]
        return supported

    @staticmethod
    def _canonicalize_kraken_ws_market(wsname: str) -> str:
        """Normalize Kraken websocket market names into NIJA canonical symbols.

        Kraken exposes legacy base aliases such as XBT and XDG while NIJA's
        strategy universe uses BTC and DOGE. Normalize only the exact base
        alias and preserve the API-observed quote currency.
        """
        symbol = str(wsname or "").strip().upper().replace("/", "-")
        if not symbol:
            return ""
        parts = symbol.split("-", 1)
        base_aliases = {"XBT": "BTC", "XDG": "DOGE"}
        if len(parts) == 2:
            base, quote = parts
            return f"{base_aliases.get(base, base)}-{quote}"
        return base_aliases.get(symbol, symbol)

    def get_all_products(self) -> list:
        """
        Get list of all tradeable cryptocurrency and futures pairs from Kraken.

        Includes:
        - Crypto spot pairs (BTC-USD, ETH-USD, etc.)
        - Futures pairs (if enable_futures is True in config)

        Returns:
            List of trading pairs in standard format (e.g., ['BTC-USD', 'ETH-USD', 'BTC-PERP', ...])
        """
        # ── Instance-level product cache (4-hour TTL) ─────────────────────────
        # Avoids repeated get_tradable_asset_pairs() + _initialize_kraken_market_data()
        # calls within a session, which are the dominant source of pre-scan overhead.
        _now = time.time()
        if (
            hasattr(self, '_kraken_products_cache')
            and self._kraken_products_cache
            and (_now - self._kraken_products_cache_time) < self._kraken_products_cache_ttl
        ):
            _cache_age_min = int((_now - self._kraken_products_cache_time) / 60)
            logging.debug(
                f"[KrakenProducts] Returning cached product list "
                f"({len(self._kraken_products_cache)} pairs, age {_cache_age_min}m)"
            )
            return list(self._kraken_products_cache)

        try:
            if not self.kraken_api:
                logging.info("Kraken not connected, skipping products fetch")
                return []

            # Initialize symbol mapper with API data for dynamic symbol detection
            # This prevents "Unknown asset pair" errors by building a complete symbol map
            if get_kraken_symbol_mapper:
                try:
                    mapper = get_kraken_symbol_mapper()
                    mapper.initialize_from_api(self.kraken_api)
                    logging.debug("✅ Symbol mapper initialized with Kraken API data")
                except Exception as mapper_err:
                    logging.warning(f"⚠️  Could not initialize symbol mapper: {mapper_err}")

            # CRITICAL FIX (Jan 23, 2026): Initialize market data for dynamic minimum volumes
            # This prevents "volume minimum not met" rejections by fetching actual pair minimums
            self._initialize_kraken_market_data()

            # Fetch tradable asset pairs with retry + exponential backoff
            asset_pairs = None
            _max_fetch_attempts = 3
            _fetch_delay = 2.0
            for _attempt in range(1, _max_fetch_attempts + 1):
                try:
                    with suppress_pykrakenapi_prints():
                        asset_pairs = self.kraken_api.get_tradable_asset_pairs()
                    break  # success — exit retry loop
                except Exception as _fetch_err:
                    if _attempt < _max_fetch_attempts:
                        logging.warning(
                            f"⚠️  Kraken get_tradable_asset_pairs attempt {_attempt}/{_max_fetch_attempts} "
                            f"failed: {_fetch_err} — retrying in {_fetch_delay:.0f}s"
                        )
                        time.sleep(_fetch_delay)
                        _fetch_delay = min(_fetch_delay * 2.0, 30.0)
                    else:
                        logging.warning(
                            f"⚠️  Kraken get_tradable_asset_pairs failed after {_max_fetch_attempts} "
                            f"attempts: {_fetch_err}"
                        )

            if asset_pairs is None:
                raise RuntimeError("get_tradable_asset_pairs returned no data after retries")

            # Extract pairs that trade against USD or USDT
            symbols = []
            futures_count = 0
            spot_count = 0

            # Iterate over DataFrame rows using iterrows()
            # pykrakenapi returns DataFrame with pair info including 'wsname' column
            for pair_name, pair_info in asset_pairs.iterrows():
                # Kraken uses format like 'XXBTZUSD' for BTC/USD
                # Convert to our standard format BTC-USD
                # Access DataFrame column value - pair_info is a pandas Series
                wsname = pair_info.get('wsname', '')
                pair_status = str(pair_info.get('status', '') or '').strip().lower()
                quote = str(wsname).rsplit('/', 1)[-1].upper() if wsname else ''
                if wsname and quote in {'USD', 'USDT', 'USDC'} and pair_status in {'', 'online'}:
                    # Convert from Kraken format to standard format
                    # e.g., BTC/USD -> BTC-USD
                    symbol = self._canonicalize_kraken_ws_market(wsname)

                    # Detect futures pairs (contain 'PERP', 'F0', or quarter codes like 'Z24', 'H25')
                    # Kraken futures typically have symbols like BTC-PERP, ETH-F0, BTC-Z24
                    is_futures = any(x in symbol for x in ['PERP', 'F0', 'F1', 'F2', 'F3', 'F4'])

                    if is_futures:
                        futures_count += 1
                        # Only add futures if enabled in config
                        from bot.broker_configs.kraken_config import KRAKEN_CONFIG
                        if KRAKEN_CONFIG.enable_futures:
                            symbols.append(symbol)
                    else:
                        spot_count += 1
                        symbols.append(symbol)

            logging.info(f"📊 Kraken: Found {spot_count} spot pairs + {futures_count} futures pairs = {len(symbols)} total tradable USD/USDT pairs")

            # Populate instance cache so subsequent calls within the TTL are instant
            if symbols:
                self._kraken_products_cache = list(symbols)
                self._kraken_products_cache_time = time.time()

            return symbols

        except Exception as e:
            logging.warning(f"⚠️  Error fetching Kraken products: {e}")
            # Return a comprehensive fallback list covering the most-liquid Kraken USD pairs.
            # Intentionally larger (100 pairs) to give the bot meaningful coverage
            # even when the API is temporarily unavailable.
            fallback_pairs = [
                # Majors
                'BTC-USD', 'ETH-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD', 'DOGE-USD',
                'DOT-USD', 'LINK-USD', 'AVAX-USD', 'ATOM-USD', 'LTC-USD', 'ALGO-USD',
                'XLM-USD', 'UNI-USD', 'MATIC-USD',
                # Mid-caps
                'FIL-USD', 'AAVE-USD', 'COMP-USD', 'MKR-USD', 'SNX-USD', 'YFI-USD',
                'SUSHI-USD', 'CRV-USD', '1INCH-USD', 'BAL-USD', 'REN-USD', 'KNC-USD',
                'ZRX-USD', 'ENJ-USD', 'MANA-USD', 'SAND-USD', 'GRT-USD', 'LRC-USD',
                'BAND-USD', 'BAT-USD', 'OGN-USD', 'OMG-USD', 'OCEAN-USD', 'ANKR-USD',
                # Alt layer-1 / layer-2
                'NEAR-USD', 'FLOW-USD', 'ICP-USD', 'VET-USD', 'EOS-USD', 'TRX-USD',
                'XTZ-USD', 'THETA-USD', 'EGLD-USD', 'HBAR-USD', 'ONE-USD', 'KLAY-USD',
                'CELO-USD', 'ZIL-USD', 'ICX-USD', 'ONT-USD', 'IOST-USD', 'QTUM-USD',
                'NEO-USD', 'WAVES-USD', 'ZEC-USD', 'DASH-USD', 'XMR-USD', 'ETC-USD',
                'BCH-USD',
                # DeFi / newer
                'APE-USD', 'APT-USD', 'ARB-USD', 'OP-USD', 'SUI-USD', 'INJ-USD',
                'FTM-USD', 'ROSE-USD', 'RNDR-USD', 'IMX-USD', 'CHZ-USD', 'AXS-USD',
                'GMT-USD', 'STX-USD', 'CFG-USD', 'KSM-USD', 'SCRT-USD', 'KAVA-USD',
                'GLMR-USD', 'CTSI-USD', 'ALICE-USD',
                # USDT variants of top pairs
                'BTC-USDT', 'ETH-USDT', 'SOL-USDT', 'XRP-USDT', 'ADA-USDT',
                'AVAX-USDT', 'DOGE-USDT', 'DOT-USDT', 'MATIC-USDT', 'LINK-USDT',
            ]
            logging.info(f"📊 Kraken: Using fallback list of {len(fallback_pairs)} crypto pairs")
            return fallback_pairs

    def get_available_markets(self) -> List[str]:
        """
        Return tradeable market symbols for this Kraken broker instance.

        Delegates to ``get_all_products()`` which handles caching, retry, and
        its own built-in fallback list, so this method always returns a
        non-empty list and never raises.

        Contract (satisfies BaseBroker abstract method):
        - Market discovery failure must not block heartbeat execution.
        - Returns the cached product list when available (zero API cost).
        - Returns the built-in fallback list on any discovery error.
        """
        try:
            markets = self.get_all_products()
            if markets:
                return markets
        except Exception as exc:
            logging.warning("[HeartbeatTrade] Kraken market discovery failed: %s", exc)
        # Hard-coded minimal fallback so heartbeat is never market-discovery dependent.
        return ['BTC-USD', 'ETH-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD']


class _OKXRestClient:
    """Small OKX REST v5 client that avoids the okx/candlelite SDK import.

    OKX's REST API supports direct HTTPS calls with OK-ACCESS headers, so NIJA
    can trade OKX in read-only containers without importing the SDK dependency
    that caused site-packages write attempts.
    """

    # Class-level default — overridden per-instance so runtime OKX_BASE_URL
    # changes (e.g. from sitecustomize.py running after module load) take effect.
    BASE_URL = os.getenv("OKX_BASE_URL", "https://us.okx.com").rstrip("/")

    def __init__(self, api_key: str, api_secret: str, passphrase: str, *, simulated: bool = False, timeout: float = 10.0):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.simulated = simulated
        self.timeout = timeout
        # Read OKX_BASE_URL from the environment at instance-creation time so that
        # any normalization done by sitecustomize._normalize_okx() is honoured even
        # when this module was imported before that normalization ran.
        self.BASE_URL = os.getenv("OKX_BASE_URL", "https://us.okx.com").rstrip("/")
        logger.debug(
            "OKX_AUTH_DIAG key=%s secret_len=%s passphrase_len=%s base_url=%s simulated=%s",
            bool(api_key),
            len(api_secret or ""),
            len(passphrase or ""),
            self.BASE_URL,
            simulated,
        )
        if not _REQUESTS_AVAILABLE or _requests_lib is None:
            raise RuntimeError("requests is required for OKX REST trading")
        self.session = _requests_lib.Session()

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    @staticmethod
    def _json_body(payload: Optional[Dict[str, Any]]) -> str:
        if not payload:
            return ""
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    def _sign(self, timestamp: str, method: str, request_path: str, body: str) -> str:
        # Signature message: timestamp + method + requestPath + body
        # The passphrase is NOT part of the signature — it is sent as OK-ACCESS-PASSPHRASE header only.
        # OKX requires the method in its original case (e.g. "GET", "POST") — do NOT re-uppercase here.
        message = timestamp + method + request_path + body
        return base64.b64encode(hmac.new(self.api_secret.encode(), message.encode(), hashlib.sha256).digest()).decode()

    def _headers(self, timestamp: str, method: str, request_path: str, body: str, *, private: bool) -> Dict[str, str]:
        if private:
            signature = self._sign(timestamp, method, request_path, body)
            logger.debug(
                "OKX_AUTH_DETAIL timestamp=%s method=%s path=%s "
                "signing_algo=Base64-HMAC-SHA256 signature_len=%s",
                timestamp,
                method.upper(),
                request_path,
                len(signature),
            )
            headers: Dict[str, str] = {
                "OK-ACCESS-KEY": self.api_key,
                "OK-ACCESS-SIGN": signature,
                "OK-ACCESS-TIMESTAMP": timestamp,
                "OK-ACCESS-PASSPHRASE": self.passphrase,
                "Content-Type": "application/json",
            }
        else:
            headers = {"Content-Type": "application/json"}
        # Send x-simulated-trading:1 only when explicitly in simulated/testnet mode.
        # Live credentials must NOT include this header — OKX rejects live keys
        # that arrive with x-simulated-trading:1 (and vice versa).
        _sim_env = os.getenv("OKX_SIMULATED_TRADING", "").strip().lower()
        _sim_active = self.simulated or _sim_env in {"1", "true", "yes", "y", "on"}
        if _sim_active:
            headers["x-simulated-trading"] = "1"
        logger.debug(
            "OKX_HEADERS_DIAG simulated_instance=%s simulated_env=%r simulated_header_sent=%s headers_keys=%s",
            self.simulated,
            _sim_env or "absent",
            _sim_active,
            list(headers.keys()),
        )
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        private: bool = False,
    ) -> Dict[str, Any]:
        method = method.upper()
        query = ""
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        if clean_params:
            query = "?" + urlencode(clean_params)
        request_path = f"{path}{query}"
        body = self._json_body(payload) if method != "GET" else ""
        ts = self._timestamp()

        _sim_env_val = os.getenv("OKX_SIMULATED_TRADING", "").strip().lower()
        _sim_active = self.simulated or _sim_env_val in {"1", "true", "yes", "y", "on"}
        logger.debug(
            "OKX_REQUEST_DIAG method=%s path=%s base_url=%s simulated_instance=%s simulated_env=%r "
            "simulated_header_will_be_sent=%s key_present=%s passphrase_present=%s "
            "timestamp=%s body_empty=%s",
            method,
            request_path,
            self.BASE_URL,
            self.simulated,
            _sim_env_val or "absent",
            _sim_active,
            bool(self.api_key),
            bool(self.passphrase),
            ts,
            not body,
        )

        request_headers = self._headers(ts, method, request_path, body, private=private)
        response = self.session.request(
            method,
            f"{self.BASE_URL}{request_path}",
            data=body if body else None,
            headers=request_headers,
            timeout=self.timeout,
        )

        try:
            response_body = response.json()
        except Exception:
            # Keep malformed-response diagnostics bounded.  Successful market
            # and instrument payloads can be hundreds of kilobytes, and private
            # balance bodies contain unnecessary account-level detail.
            body_preview = str(response.text or "")[:512]
            logger.error(
                "OKX_RESPONSE_JSON_INVALID status=%s method=%s path=%s "
                "body_bytes=%s body_preview=%r",
                response.status_code,
                method,
                request_path,
                len((response.text or "").encode("utf-8", errors="replace")),
                body_preview,
            )
            if not response.ok:
                response.raise_for_status()
            raise

        okx_code = str(response_body.get("code", "unknown")) if isinstance(response_body, dict) else "unknown"
        okx_msg = str(response_body.get("msg", "")) if isinstance(response_body, dict) else ""
        response_data = response_body.get("data", []) if isinstance(response_body, dict) else []
        data_items = len(response_data) if isinstance(response_data, list) else 0
        body_bytes = len((response.text or "").encode("utf-8", errors="replace"))

        logger.debug(
            "OKX_RESPONSE_DIAG status=%s method=%s path=%s okx_code=%s "
            "data_items=%s body_bytes=%s",
            response.status_code,
            method,
            request_path,
            okx_code,
            data_items,
            body_bytes,
        )

        if not response.ok:
            logger.error(
                "OKX_REQUEST_FAILED status=%s method=%s path=%s "
                "okx_code=%s okx_msg=%r body_bytes=%s",
                response.status_code,
                method,
                request_path,
                okx_code,
                okx_msg[:512],
                body_bytes,
            )

            # Parse the JSON body even on HTTP 4xx responses so we can surface
            # OKX-specific error codes and messages for faster diagnosis.
            try:
                logger.error(
                    "OKX_ERROR_DETAIL okx_code=%s okx_msg=%s",
                    okx_code,
                    okx_msg,
                )

                # Emit targeted hints for the most common authentication failures
                # so engineers can pinpoint the root cause without guessing.
                _hint_map = {
                    "50100": "API key does not exist — verify OKX_API_KEY is set correctly for this environment.",
                    "50101": "API key missing from request — verify OK-ACCESS-KEY header is being sent.",
                    "50102": "Request timestamp expired — clock skew too large; ensure UTC time is accurate.",
                    "50110": "IP not whitelisted — the originating IP is not on the key's IP whitelist; add it in OKX API settings.",
                    "50111": "Invalid API key — key may be deleted, expired, or belong to a different environment (live vs. demo).",
                    "50112": "Invalid passphrase — OK-ACCESS-PASSPHRASE does not match the passphrase set when the API key was created.",
                    "50113": "Invalid signature — HMAC-SHA256 mismatch; check OKX_API_SECRET, timestamp format (RFC3339 with ms), and request-path construction.",
                    "50114": "Timestamp out of sync — server time differs from request timestamp by more than 30 s; sync system clock.",
                    "50119": (
                        "API key does not exist in this OKX environment (error 50119) — "
                        "the key is not found on the OKX account. Possible causes: "
                        "(1) OKX_API_KEY value is wrong or was never created, "
                        "(2) key belongs to a different OKX account or sub-account, "
                        "(3) live key used with x-simulated-trading:1 header (or vice versa), "
                        "(4) key was deleted from the OKX dashboard. "
                        "Action: log into OKX → API Management and verify the key exists and matches OKX_API_KEY exactly."
                    ),
                }
                hint = _hint_map.get(str(okx_code))
                if hint:
                    logger.error("OKX_AUTH_HINT %s", hint)
                elif response.status_code in (401, 403):
                    logger.error(
                        "OKX_AUTH_HINT HTTP %s — possible causes: wrong environment "
                        "(live key used with x-simulated-trading:1 or vice versa), "
                        "IP not whitelisted, invalid/expired key, or signature mismatch.",
                        response.status_code,
                    )
            except Exception:
                # Error-detail diagnostics are best effort; the bounded request
                # failure record above remains available.
                pass

            response.raise_for_status()

        if okx_code != "0":
            logger.warning(
                "OKX_API_ERROR status=%s method=%s path=%s okx_code=%s okx_msg=%r",
                response.status_code,
                method,
                request_path,
                okx_code,
                okx_msg[:512],
            )

        return response_body

    def get_balance(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v5/account/balance", private=True)

    def place_order(self, **kwargs: Any) -> Dict[str, Any]:
        enforce_lane_execution("okx", "broker_manager.okx_rest_place_order")
        return self._request("POST", "/api/v5/trade/order", payload=kwargs, private=True)

    def get_tickers(self, instType: str = "SPOT") -> Dict[str, Any]:
        return self._request("GET", "/api/v5/market/tickers", params={"instType": instType})

    def get_ticker(self, instId: str) -> Dict[str, Any]:
        return self._request("GET", "/api/v5/market/ticker", params={"instId": instId})

    def get_candles(self, instId: str, bar: str = "5m", limit: str = "100") -> Dict[str, Any]:
        return self._request("GET", "/api/v5/market/candles", params={"instId": instId, "bar": bar, "limit": limit})

    def get_instruments(self, instType: str = "SPOT") -> Dict[str, Any]:
        return self._request("GET", "/api/v5/public/instruments", params={"instType": instType})

    def get_fills(self, instId: str, limit: str = "100") -> Dict[str, Any]:
        return self._request("GET", "/api/v5/trade/fills", params={"instId": instId, "limit": limit}, private=True)


_OKX_SPENDABLE_CASH_CURRENCIES = frozenset({"USD", "USDT", "USDC"})


def _okx_spendable_cash(details: Any) -> Dict[str, float]:
    """Return spendable OKX quote cash without pricing stable cash as positions."""
    balances = {currency: 0.0 for currency in _OKX_SPENDABLE_CASH_CURRENCIES}
    if not isinstance(details, list):
        return balances
    for detail in details:
        if not isinstance(detail, dict):
            continue
        currency = str(detail.get("ccy") or "").strip().upper()
        if currency not in balances:
            continue
        raw_available = detail.get("availBal")
        if raw_available in (None, ""):
            raw_available = detail.get("cashBal")
        try:
            balances[currency] += max(0.0, float(raw_available or 0.0))
        except (TypeError, ValueError):
            continue
    return balances


class OKXBroker(BaseBroker):
    """
    OKX Exchange integration for crypto spot and futures trading.

    Features:
    - Spot trading (USDT pairs)
    - Futures/perpetual contracts
    - Testnet support for paper trading
    - Advanced order types

    Documentation: https://www.okx.com/docs-v5/en/
    Python SDK: https://github.com/okx/okx-python-sdk
    """

    def __init__(self, account_type: AccountType = AccountType.PLATFORM, user_id: Optional[str] = None):
        super().__init__(BrokerType.OKX, account_type=account_type, user_id=user_id)
        self.client = None
        self.account_api = None
        self.market_api = None
        self.trade_api = None
        self.use_testnet = False

        # Re-entrance guard: prevents concurrent connect() calls from racing into
        # credential validation and setting up duplicate REST clients.
        # Uses an RLock so the same thread can call connect() recursively without
        # deadlocking (consistent with the CoinbaseBroker pattern).
        self._connect_lock = threading.RLock()

        # Balance tracking for fail-closed behavior (Jan 19, 2026)
        # When balance fetch fails, preserve last known balance instead of returning 0
        self._last_known_balance = None  # Last successful balance fetch
        self._balance_fetch_errors = 0   # Count of consecutive errors
        self._is_available = True        # Broker availability flag

        # Re-entrance guard for connect(): prevents concurrent reconnect attempts
        # (e.g. from ConnectionStabilityManager watchdog) from racing into a second
        # concurrent connect() while one is already in progress.  Mirrors CoinbaseBroker.
        self._connect_lock = threading.RLock()
        # OKX is a degraded optional broker — a position-tracker failure puts the
        # instance into degraded mode rather than crashing startup entirely.
        self.position_tracker = None
        try:
            try:
                from bot.position_tracker import PositionTracker
            except ImportError:
                from position_tracker import PositionTracker  # type: ignore[import]
            # Resolve an absolute path for the data directory so the tracker works
            # regardless of the current working directory, and create it with
            # restrictive permissions (0o750) to prevent world-readable config files.
            _okx_data_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data'
            )
            os.makedirs(_okx_data_dir, mode=0o750, exist_ok=True)
            _okx_positions_file = os.path.join(_okx_data_dir, "positions.json")
            self.position_tracker = PositionTracker(storage_file=_okx_positions_file)
            logger.info("✅ Position tracker initialized for profit-based exits")
        except Exception as e:
            logger.warning(
                "⚠️ OKX position tracker unavailable (degraded optional broker): %s", e
            )
            # Do NOT disable the broker here — position tracker is non-critical.
            # The broker will still be marked available and connect() will be called
            # immediately after, which sets _is_available based on credential validation.

    def connect(self) -> bool:
        """Connect to OKX through direct REST v5 without importing okx/candlelite.

        Uses _OKXRestClient (HMAC-SHA256 signed HTTPS) so no okx SDK or
        candlelite dependency is imported.  Failures are isolated — Kraken and
        Coinbase continue trading even if OKX credentials are missing or the
        connection test fails.

        Requires environment variables:
        - OKX_API_KEY: Your OKX API key
        - OKX_API_SECRET: Your OKX API secret
        - OKX_PASSPHRASE: Your OKX API passphrase
        - OKX_USE_TESTNET: 'true' for testnet, 'false' for live (optional, default: false)

        Returns:
            bool: True if connected successfully
        """
        # Fast path before acquiring lock (avoids lock overhead when already connected).
        if self.connected:
            return True
        # Re-entrance guard: prevents concurrent reconnect attempts (e.g. from
        # ConnectionStabilityManager watchdog) from starting a second connect() while
        # one is already in progress.  Mirrors CoinbaseBroker's locking pattern.
        # Fast path before acquiring lock: avoids lock overhead when already connected.
        if self.connected:
            return True
        # Re-entrance guard: prevents concurrent connect() calls from racing into
        # credential validation and setting up duplicate REST clients.
        # timeout=120s matches the CoinbaseBroker pattern.
        if not self._connect_lock.acquire(blocking=True, timeout=120):
            logging.warning(
                "⚠️  OKXBroker.connect() lock acquire timed out — returning current state"
            )
            return self.connected
        # Re-check under lock: another thread may have connected while we waited.
        if self.connected:
            self._connect_lock.release()
            return True
        try:
            # Support per-user credentials for USER accounts:
            #   OKX_USER_{USERID}_API_KEY / _API_SECRET / _PASSPHRASE
            if self.account_type == AccountType.USER and self.user_id:
                _short_env, _full_env = _user_env_prefix(self.user_id)
                api_key = os.getenv(f"OKX_USER_{_short_env}_API_KEY", "").strip()
                api_secret = os.getenv(f"OKX_USER_{_short_env}_API_SECRET", "").strip()
                passphrase = os.getenv(f"OKX_USER_{_short_env}_PASSPHRASE", "").strip()
                if (not api_key or not api_secret or not passphrase) and _full_env != _short_env:
                    api_key = api_key or os.getenv(f"OKX_USER_{_full_env}_API_KEY", "").strip()
                    api_secret = api_secret or os.getenv(f"OKX_USER_{_full_env}_API_SECRET", "").strip()
                    passphrase = passphrase or os.getenv(f"OKX_USER_{_full_env}_PASSPHRASE", "").strip()
                if not api_key or not api_secret or not passphrase:
                    logging.info(
                        "ℹ️  OKX USER credentials not configured for %s "
                        "(checked OKX_USER_%s_API_KEY / _API_SECRET / _PASSPHRASE) — skipping",
                        self.user_id, _short_env,
                    )
                    return False
            else:
                api_key = os.getenv("OKX_API_KEY", "").strip()
                api_secret = os.getenv("OKX_API_SECRET", "").strip()
                passphrase = (
                    os.getenv("OKX_API_PASSPHRASE")
                    or os.getenv("OKX_PASSPHRASE")
                    or ""
                ).strip()

            self.use_testnet = os.getenv("OKX_USE_TESTNET", "false").lower() in ["true", "1", "yes"]

            if not api_key or not api_secret or not passphrase:
                missing = []
                if not api_key:
                    missing.append("OKX_API_KEY")
                if not api_secret:
                    missing.append("OKX_API_SECRET")
                if not passphrase:
                    missing.append("OKX_PASSPHRASE")
                if api_key or api_secret or passphrase:
                    logging.warning("⚠️  OKX credentials partially configured — missing: %s (skipping OKX)", ", ".join(missing))
                else:
                    logging.info("ℹ️  OKX credentials not configured (optional broker — skipping)")
                return False

            if passphrase in PLACEHOLDER_PASSPHRASE_VALUES:
                logging.warning("⚠️  OKX passphrase appears to be a placeholder value")
                return False

            rest_client = _OKXRestClient(api_key, api_secret, passphrase, simulated=self.use_testnet)
            result = rest_client.get_balance()
            if result and result.get("code") == "0":
                self.account_api = rest_client
                self.market_api = rest_client
                self.trade_api = rest_client
                self.connected = True
                self._is_available = True
                env_type = "🧪 TESTNET" if self.use_testnet else "🔴 LIVE"
                logging.info("=" * 70)
                logging.info("✅ OKX REST CONNECTED (%s, no SDK import)", env_type)
                logging.info("=" * 70)
                data = result.get("data", [])
                if data:
                    try:
                        logging.info("   Total Account Value: $%.2f", float(data[0].get("totalEq", "0") or 0.0))
                    except Exception:
                        pass
                return True
            error_msg = result.get("msg", "Unknown error") if result else "No response"
            logging.warning("⚠️  OKX REST connection test failed: %s", error_msg)
            self.connected = False
            return False
        except Exception as exc:
            logging.warning("⚠️  OKX REST connection failed (non-critical): %s", exc)
            self.connected = False
            self._is_available = False
            return False
        finally:
            self._connect_lock.release()

    def get_account_balance(self, verbose: bool = True) -> float:
        """
        Get total equity (USD/USDT/USDC + position values) fail-closed.

        CRITICAL FIX (Rule #3): Balance = CASH + POSITION VALUE
        Returns total equity (available cash + position market value), not just available balance.
        This ensures risk calculations and position sizing account for capital deployed in positions.

        CRITICAL FIX (Jan 19, 2026): Fail closed - not "balance = 0"
        - On error: Return last known balance (if available) instead of 0
        - Track consecutive errors to mark broker unavailable
        - Distinguish API errors from actual zero balance

        Args:
            verbose: If True, logs detailed balance breakdown (default: True)

        Returns:
            float: Total equity (available USD/USDT/USDC + position values)
                   Returns last known balance on error (not 0)
        """
        try:
            if not self.account_api:
                # Not connected - return last known balance if available
                if self._last_known_balance is not None:
                    logger.warning(f"⚠️ OKX API not connected, using last known balance: ${self._last_known_balance:.2f}")
                    self._balance_fetch_errors += 1
                    if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                        self._is_available = False
                        logger.error(f"❌ OKX marked unavailable after {self._balance_fetch_errors} consecutive errors")
                    return self._last_known_balance
                else:
                    logger.error("❌ OKX API not connected and no last known balance")
                    self._balance_fetch_errors += 1
                    self._is_available = False
                    return 0.0

            # Get account balance (available cash)
            result = self.account_api.get_balance()

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    details = data[0].get('details', [])

                    # OKX US accounts may hold quote cash as USD rather than
                    # USDT.  Treat USD, USDT, and USDC as spendable quote cash
                    # and never send them through the position-pricing path.
                    cash_balances = _okx_spendable_cash(details)
                    usd_available = cash_balances["USD"] + cash_balances["USDC"]
                    usdt_available = cash_balances["USDT"]
                    available = usd_available + usdt_available

                    # FIX Rule #3: Get position values and add to available cash
                    position_value = 0.0
                    try:
                        positions = self.get_positions()
                        for pos in positions:
                            symbol = pos.get('symbol', '')
                            quantity = pos.get('quantity', 0.0)
                            if symbol and quantity > 0:
                                # Get current price for this position
                                try:
                                    price = self.get_current_price(symbol)
                                    if price > 0:
                                        pos_value = quantity * price
                                        position_value += pos_value
                                        logger.debug(f"   Position {symbol}: {quantity:.8f} @ ${price:.2f} = ${pos_value:.2f}")
                                except Exception as price_err:
                                    logger.debug(f"   Could not price position {symbol}: {price_err}")
                                    # If we can't price a position, skip it rather than fail
                                    continue
                    except Exception as pos_err:
                        logger.debug(f"   Could not fetch positions: {pos_err}")
                        # Continue with just cash balance if positions can't be fetched

                    # Calculate total equity
                    total_equity = available + position_value

                    # Enhanced logging (only if verbose=True)
                    if verbose:
                        okx_raw = {
                            "usd": cash_balances["USD"],
                            "usdc": cash_balances["USDC"],
                            "usdt": usdt_available,
                            "trading_balance": available,
                            "usd_held": 0.0,
                            "usdt_held": max(0.0, position_value),
                            "total_held": max(0.0, position_value),
                            "total_funds": total_equity,
                        }
                        _log_balance_snapshot(
                            account_label=f"okx:{getattr(self, 'account_identifier', 'PLATFORM')}",
                            source="okx.get_balance+positions",
                            usd_available=usd_available,
                            secondary_available=usdt_available,
                            secondary_label="USDT",
                            usd_held=0.0,
                            secondary_held=max(0.0, position_value),
                            raw_balances=okx_raw,
                            emit_info=True,
                            emit_critical=True,
                        )
                    else:
                        # Minimal logging when verbose=False
                        logger.debug(f"OKX balance: ${total_equity:.2f}")

                    # SUCCESS: Update last known balance and reset error count
                    self._last_known_balance = total_equity
                    self._balance_fetch_errors = 0
                    self._is_available = True

                    return total_equity

                # No quote cash found - treat as zero balance (not an error)
                if verbose:
                    logger.warning("⚠️  No USD/USDT/USDC balance found in OKX account")
                # Update last known balance to 0 (this is a successful API call, just zero balance)
                self._last_known_balance = 0.0
                self._balance_fetch_errors = 0
                self._is_available = True
                return 0.0
            else:
                error_msg = result.get('msg', 'Unknown error') if result else 'No response'
                logger.error(f"❌ OKX API error fetching balance: {error_msg}")

                # Return last known balance instead of 0
                self._balance_fetch_errors += 1
                if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                    self._is_available = False
                    logger.error(f"❌ OKX marked unavailable after {self._balance_fetch_errors} consecutive errors")

                if self._last_known_balance is not None:
                    logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                    return self._last_known_balance
                else:
                    logger.error(f"   ❌ No last known balance available, returning 0")
                    return 0.0

        except Exception as e:
            logger.error(f"❌ Exception fetching OKX balance: {e}")
            self._balance_fetch_errors += 1
            if self._balance_fetch_errors >= BROKER_MAX_CONSECUTIVE_ERRORS:
                self._is_available = False
                logger.error(f"❌ OKX marked unavailable after {self._balance_fetch_errors} consecutive errors")

            # Return last known balance instead of 0
            if self._last_known_balance is not None:
                logger.warning(f"   ⚠️ Using last known balance: ${self._last_known_balance:.2f}")
                return self._last_known_balance

            return 0.0

    def is_available(self) -> bool:
        """
        Check if OKX broker is available for trading.

        Returns False if there have been 3+ consecutive balance fetch errors.
        This prevents trading when the API is not working properly.

        Returns:
            bool: True if broker is available, False if unavailable
        """
        return self._is_available

    def get_error_count(self) -> int:
        """
        Get the number of consecutive balance fetch errors.

        Returns:
            int: Number of consecutive errors
        """
        return self._balance_fetch_errors

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        size_type: str = 'base',
        ignore_balance: bool = False,
        ignore_min_trade: bool = False,
        force_liquidate: bool = False,
    ) -> Dict:
        """
        Place market order on OKX.

        Args:
            symbol: Trading pair (e.g., 'BTC-USDT')
            side: 'buy' or 'sell'
            quantity: Order size — in USDT when size_type='quote', in base currency
                      when size_type='base'.  The multi-broker router always passes
                      size_type='quote' (USD/USDT notional).
            size_type: 'quote' (default from router) or 'base'.

        Returns:
            dict: Order result with status, order_id, etc.
        """
        # Defense-in-depth: block live OKX order submission unless the operator
        # has explicitly opted in.  The dispatch path still has an unfixed
        # generic fallback that omits size_type, which would submit the wrong
        # denomination.  This guard prevents silent mis-sized orders.
        _okx_exec_vars = (
            "NIJA_OKX_EXECUTION_ENABLED",
            "NIJA_OKX_LIVE_TRADING_ENABLED",
            "OKX_LIVE_TRADING_ENABLED",
            "NIJA_ENABLE_OKX_EXECUTION",
        )
        _okx_live_enabled = any(
            os.environ.get(v, "").lower() in ("1", "true", "yes")
            for v in _okx_exec_vars
        )
        if not _okx_live_enabled:
            logger.warning(
                "OKX_ORDER_BLOCKED symbol=%s side=%s qty=%s — OKX live execution "
                "is disabled (set one of %s to enable)",
                symbol, side, quantity, ", ".join(_okx_exec_vars),
            )
            return {
                "status": "error",
                "error": "OKX live execution is disabled — adapter dispatch path not yet repaired",
                "blocked_by": "okx_live_execution_guard",
            }

        _auth_block = _reject_if_unauthorized_order_submit(
            broker_name=self.broker_type.value,
            symbol=symbol,
            side=side,
            quantity=quantity,
        )
        if _auth_block is not None:
            return _auth_block

        try:
            # 🔒 LAYER 1: BROKER ISOLATION CHECK
            _iso = _check_broker_isolation(self.broker_type, side)
            if _iso is not None:
                return _iso

            if not self.trade_api:
                return {"status": "error", "error": "Not connected to OKX"}

            # Convert symbol format if needed (BTC-USD -> BTC-USDT)
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Determine order side (buy/sell)
            okx_side = side.lower()

            okx_submit = getattr(self.trade_api, 'place_order', None)
            if okx_submit is None:
                return {"status": "error", "error": "OKX trade API missing place_order"}

            # Resolve the order size to submit.
            # OKX spot: buys accept quote (USDT) via tgtCcy='quote_ccy'.
            #           sells require base currency quantity.
            # When the caller passes size_type='quote' (USD notional) for a sell,
            # we must convert to base currency using the current ticker price.
            sz_to_submit = quantity
            fill_price_hint: float = 0.0
            if okx_side == "sell" and size_type == "quote":
                try:
                    ticker_resp = self.market_api.get_ticker(instId=okx_symbol)
                    ticker_data = (ticker_resp or {}).get("data", [])
                    last_price = float((ticker_data[0].get("last") or 0) if ticker_data else 0)
                    if last_price > 0:
                        fill_price_hint = last_price
                        sz_to_submit = quantity / last_price  # convert USD → base qty
                    else:
                        logging.warning(
                            "OKX sell size conversion failed: ticker returned no price for %s; "
                            "submitting raw quantity as base currency (may be incorrect)",
                            okx_symbol,
                        )
                except Exception as _tick_err:
                    logging.warning(
                        "OKX sell size conversion error for %s: %s; "
                        "submitting raw quantity as base currency (may be incorrect)",
                        okx_symbol, _tick_err,
                    )

            # Place market order
            # For spot trading: tdMode = 'cash'
            # For margin/futures: tdMode = 'cross' or 'isolated'
            order_payload = {
                "instId": okx_symbol,
                "tdMode": "cash",  # Spot trading mode
                "side": okx_side,
                "ordType": "market",
                "sz": str(sz_to_submit),
            }
            if okx_side == "buy":
                # NIJA passes quote/notional USD(T) for entry buys.  OKX spot
                # market buys must be explicit to avoid interpreting sz as base.
                order_payload["tgtCcy"] = "quote_ccy"
            result = okx_submit(**order_payload)

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    order_id = data[0].get('ordId')
                    logging.info(f"✅ OKX order placed: {okx_side.upper()} {okx_symbol} (Order ID: {order_id})")
                    return {
                        "status": "filled",
                        "order_id": order_id,
                        "symbol": okx_symbol,
                        "side": okx_side,
                        "quantity": sz_to_submit,
                        # Provide fill_price hint so pipeline fill-price waterfall
                        # (multi_broker_execution_router lines ~1164-1185) does not
                        # fail with "acknowledged without fill price" when the broker
                        # response doesn't include a fill price directly.
                        "filled_price": fill_price_hint or 0.0,
                    }

            error_msg = result.get('msg', 'Unknown error') if result else 'No response'
            logging.error(f"❌ OKX order failed: {error_msg}")
            return {"status": "error", "error": error_msg}

        except Exception as e:
            logging.error(f"OKX order error: {e}")
            return {"status": "error", "error": str(e)}

    def get_positions(self) -> List[Dict]:
        """
        Get open positions (non-zero balances) enriched with current prices.

        Batch-fetches all prices via the OKX tickers endpoint (one API call)
        to avoid N individual per-symbol price requests.

        Returns:
            list: List of position dicts with symbol, quantity, currency,
                  current_price, and size_usd.
        """
        try:
            if not self.account_api:
                return []

            # Get account balance to see all assets
            result = self.account_api.get_balance()

            if not (result and result.get('code') == '0'):
                return []

            data = result.get('data', [])
            if not data:
                return []

            details = data[0].get('details', [])
            raw_holdings = []
            for detail in details:
                ccy = str(detail.get('ccy') or '').strip().upper()
                raw_available = detail.get('availBal')
                if raw_available in (None, ''):
                    raw_available = detail.get('cashBal')
                available = float(raw_available or 0)
                if ccy not in _OKX_SPENDABLE_CASH_CURRENCIES and available > 0:
                    okx_symbol = f'{ccy}-USDT'
                    raw_holdings.append((ccy, available, okx_symbol))

            if not raw_holdings:
                return []

            # Batch-fetch prices for all holdings in one tickers call
            batch_prices: Dict[str, float] = {}
            if self.market_api:
                try:
                    tickers_result = self.market_api.get_tickers(instType='SPOT')
                    if tickers_result and tickers_result.get('code') == '0':
                        for ticker in tickers_result.get('data', []):
                            inst_id = ticker.get('instId', '')
                            try:
                                batch_prices[inst_id] = float(ticker.get('last', 0))
                            except (ValueError, TypeError):
                                pass
                except Exception as _ticker_err:
                    logger.warning(f"OKX batch ticker fetch failed: {_ticker_err}")

            positions = []
            for ccy, available, okx_symbol in raw_holdings:
                current_price = batch_prices.get(okx_symbol, 0.0)
                if current_price == 0.0:
                    # Fallback: individual ticker fetch
                    current_price = self.get_current_price(f'{ccy}-USD') or 0.0
                size_usd = available * current_price if current_price > 0 else 0.0
                positions.append({
                    'symbol': f'{ccy}-USD',
                    'quantity': available,
                    'currency': ccy,
                    'current_price': current_price,
                    'size_usd': size_usd,
                })

            return positions

        except Exception as e:
            logger.error(f"Error fetching OKX positions: {e}")
            return []

    def get_bulk_entry_prices(self, symbols: List[str]) -> Dict[str, float]:
        """
        Bulk fetch entry prices from OKX trade history for multiple symbols.

        Fetches fills (transaction history) for each symbol and computes VWAP
        of BUY trades. More efficient than individual calls when adopting many
        positions on startup.

        Args:
            symbols: Standard-format symbols (e.g., ['BTC-USD', 'ETH-USD'])

        Returns:
            Dict mapping symbol -> VWAP entry price.
        """
        if not self.trade_api or not symbols:
            return {}

        entry_prices: Dict[str, float] = {}
        logger.info(f"   📋 Bulk-fetching entry prices for {len(symbols)} symbols from OKX trade history...")

        for symbol in symbols:
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol
            try:
                result = self.trade_api.get_fills(instId=okx_symbol, limit='100')
                if not (result and result.get('code') == '0'):
                    continue
                buy_fills = []
                for fill in result.get('data', []):
                    if fill.get('side', '').lower() == 'buy':
                        try:
                            price = float(fill.get('fillPx', 0))
                            qty = float(fill.get('fillSz', 0))
                            if price > 0 and qty > 0:
                                buy_fills.append((price, qty))
                        except (ValueError, TypeError):
                            pass
                if buy_fills:
                    total_qty = sum(q for _, q in buy_fills)
                    if total_qty > 0:
                        vwap = sum(p * q for p, q in buy_fills) / total_qty
                        entry_prices[symbol] = vwap
                        logger.debug(f"   {symbol}: VWAP entry ${vwap:.4f} ({len(buy_fills)} fill(s))")
            except Exception as _e:
                logger.debug(f"   Could not fetch OKX fills for {symbol}: {_e}")

        found = len(entry_prices)
        missing = len(symbols) - found
        logger.info(
            f"   ✅ Bulk entry prices: {found}/{len(symbols)} found"
            + (f", {missing} not found in trade history" if missing else "")
        )
        return entry_prices

    def get_candles(self, symbol: str, timeframe: str, count: int) -> List[Dict]:
        """
        Get historical candle data from OKX.

        Args:
            symbol: Trading pair (e.g., 'BTC-USDT')
            timeframe: Candle interval ('1m', '5m', '15m', '1H', '1D', etc.)
            count: Number of candles to fetch (max 100)

        Returns:
            list: List of candle dicts with OHLCV data
        """
        try:
            if not self.market_api:
                return []

            # Convert symbol format if needed
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Map timeframe to OKX format
            # OKX uses: 1m, 3m, 5m, 15m, 30m, 1H, 2H, 4H, 6H, 12H, 1D, 1W, 1M
            timeframe_map = {
                "1m": "1m",
                "5m": "5m",
                "15m": "15m",
                "1h": "1H",
                "4h": "4H",
                "1d": "1D"
            }

            okx_timeframe = timeframe_map.get(timeframe.lower(), "5m")

            # Fetch candles
            result = self.market_api.get_candles(
                instId=okx_symbol,
                bar=okx_timeframe,
                limit=str(min(count, 100))  # OKX max is 100
            )

            if result and result.get('code') == '0':
                data = result.get('data', [])
                candles = []

                for candle in data:
                    # OKX candle format: [timestamp, open, high, low, close, volume, volumeCcy, volumeCcyQuote, confirm]
                    candles.append({
                        'time': int(candle[0]),
                        'open': float(candle[1]),
                        'high': float(candle[2]),
                        'low': float(candle[3]),
                        'close': float(candle[4]),
                        'volume': float(candle[5])
                    })

                return candles

            return []

        except Exception as e:
            logging.error(f"Error fetching OKX candles: {e}")
            return []

    def get_current_price(self, symbol: str) -> float:
        """
        Get current market price for a symbol.

        Args:
            symbol: Trading pair (e.g., 'BTC-USDT')

        Returns:
            float: Current price or 0.0 on error
        """
        try:
            if not self.market_api:
                return 0.0

            # Convert symbol format if needed
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Get ticker data
            result = self.market_api.get_ticker(instId=okx_symbol)

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    last_price = data[0].get('last')
                    return float(last_price) if last_price else 0.0

            return 0.0

        except Exception as e:
            logging.debug(f"Error fetching OKX price for {symbol}: {e}")
            return 0.0

    def supports_asset_class(self, asset_class: str) -> bool:
        """OKX supports crypto spot and futures"""
        return asset_class.lower() in ["crypto", "futures"]

    def get_all_products(self) -> list:
        """
        Get list of all tradeable cryptocurrency pairs from OKX.

        Returns:
            List of trading pairs (e.g., ['BTC-USDT', 'ETH-USDT', ...])
        """
        try:
            if not self.market_api:
                logging.warning("⚠️  OKX not connected, cannot fetch products")
                return []

            # Get all trading instruments (spot trading)
            result = self.market_api.get_instruments(instType='SPOT')

            if result and result.get('code') == '0':
                instruments = result.get('data', [])

                # Extract symbols that trade against USDT
                symbols = []
                for inst in instruments:
                    inst_id = inst.get('instId', '')
                    # Filter for USDT pairs
                    if inst_id.endswith('-USDT') and inst.get('state') == 'live':
                        symbols.append(inst_id)

                logging.info(f"📊 OKX: Found {len(symbols)} tradeable USDT pairs")
                return symbols
            else:
                logging.warning(f"⚠️  OKX API returned error: {result.get('msg', 'Unknown error')}")
                return self._get_okx_fallback_pairs()

        except Exception as e:
            logging.warning(f"⚠️  Error fetching OKX products: {e}")
            return self._get_okx_fallback_pairs()

    def _get_okx_fallback_pairs(self) -> list:
        """Get fallback list of popular OKX trading pairs"""
        fallback_pairs = [
            'BTC-USDT', 'ETH-USDT', 'SOL-USDT', 'XRP-USDT', 'ADA-USDT', 'DOGE-USDT',
            'MATIC-USDT', 'DOT-USDT', 'LINK-USDT', 'UNI-USDT', 'AVAX-USDT', 'ATOM-USDT',
            'LTC-USDT', 'NEAR-USDT', 'ALGO-USDT', 'XLM-USDT', 'HBAR-USDT', 'APT-USDT'
        ]
        logging.info(f"📊 OKX: Using fallback list of {len(fallback_pairs)} crypto pairs")
        return fallback_pairs

    def get_available_markets(self) -> List[str]:
        """Return tradeable markets for this OKX broker instance.

        Delegates to ``get_all_products()`` and provides a minimal fallback so
        heartbeat execution is never blocked by market discovery failures.
        """
        try:
            markets = self.get_all_products()
            if markets:
                return markets
        except Exception as exc:
            logging.warning("[HeartbeatTrade] OKX market discovery failed: %s", exc)
        return ['BTC-USDT', 'ETH-USDT', 'SOL-USDT', 'XRP-USDT', 'ADA-USDT']


# ---------------------------------------------------------------------------
# Execution Eligibility Layer
# ---------------------------------------------------------------------------

class BrokerEligibilityStatus(Enum):
    """Precise reason a broker is or is not eligible for execution routing.

    The three ineligibility states map directly to the three independent
    checks that constitute full eligibility:

        CONNECTED  ──┐
        HEALTHY    ──┤  ALL three required  →  ELIGIBLE
        NOT_QUARANTINED ──┘

    Having CONNECTED alone is not sufficient.  A quarantined broker may
    remain CONNECTED (for price feeds and exit orders) but must never
    receive new capital or new BUY routing.
    """

    ELIGIBLE                 = "ELIGIBLE"
    INELIGIBLE_DISCONNECTED  = "INELIGIBLE_DISCONNECTED"
    INELIGIBLE_UNHEALTHY     = "INELIGIBLE_UNHEALTHY"
    INELIGIBLE_QUARANTINED   = "INELIGIBLE_QUARANTINED"
    INELIGIBLE_EXIT_ONLY     = "INELIGIBLE_EXIT_ONLY"

    def is_eligible(self) -> bool:
        return self == BrokerEligibilityStatus.ELIGIBLE


class BrokerManager:
    """
    Manages multiple broker connections with independent operation.

    ARCHITECTURE (Jan 10, 2026 Update):
    ------------------------------------
    Each broker operates INDEPENDENTLY and should NOT affect other brokers.

    The "primary broker" concept exists only for backward compatibility:
    - Used by legacy single-broker code paths
    - Used for platform account position cap enforcement
    - Does NOT control independent broker trading

    For multi-broker trading, use IndependentBrokerTrader which:
    - Runs each broker in its own thread
    - Isolates errors between brokers
    - Prevents cascade failures
    - Ensures one broker's issues don't affect others

    CRITICAL: No broker should have automatic priority over others.
    Previously, Coinbase was automatically set as primary, which caused
    it to control trading decisions for all brokers. This has been fixed.
    """

    def __init__(self):
        self.brokers: Dict[BrokerType, BaseBroker] = {}
        self.active_broker: Optional[BaseBroker] = None
        self.primary_broker_type: Optional[BrokerType] = None
        self.platform_broker: Optional[BaseBroker] = None
        self.primary_broker: Optional[BaseBroker] = None
        self._platform_locked: bool = False
        self._stale_balance_ttl_s: float = float(
            os.environ.get("NIJA_BROKER_BALANCE_STALE_TTL_S", "30")
        )

    def _get_broker_health_score(self, broker: BaseBroker) -> float:
        """Return broker health score in range [0, 100].

        Resolution order:
          1) broker.health_score attribute (if present)
          2) ExecutionRiskFirewall venue score snapshot
          3) 100.0 conservative default
        """
        # Prefer explicit broker health score when present.
        _raw = getattr(broker, "health_score", None)
        if _raw is not None:
            try:
                return max(0.0, min(100.0, float(_raw)))
            except Exception:
                pass
        # Fallback to execution risk firewall venue score.
        if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
            try:
                _report = _get_erf_bm().get_report()
                _scores = _report.get("venue_scores", {}) if isinstance(_report, dict) else {}
                if broker.broker_type.value in _scores:
                    return max(0.0, min(100.0, float(_scores.get(broker.broker_type.value, 100.0))))
            except Exception:
                pass
        return 100.0

    def _get_broker_equity(self, broker: BaseBroker) -> float:
        """Best-effort non-blocking broker equity fetch for routing math."""
        try:
            _cached = getattr(broker, "_last_known_balance", None)
            if _cached is not None:
                return max(0.0, float(_cached))
        except Exception:
            pass
        try:
            _live = broker.get_account_balance()
            if isinstance(_live, dict):
                _equity = float(
                    _live.get("trading_balance")
                    or _live.get("total_funds")
                    or (_live.get("usd", 0.0) + _live.get("usdc", 0.0))
                    or 0.0
                )
            else:
                _equity = float(_live or 0.0)
            if _equity > 0.0:
                return _equity
        except Exception:
            pass
        return 0.0

    def _get_broker_balance_age_s(self, broker: BaseBroker) -> Optional[float]:
        """Return balance snapshot age in seconds, or None when unknown.

        Uses ``broker.last_updated`` first, then ``broker._balance_last_updated``.
        """
        try:
            ts = getattr(broker, "last_updated", None)
            if ts is None:
                ts = getattr(broker, "_balance_last_updated", None)
            if ts is None:
                return None
            if hasattr(ts, "timestamp"):
                ts = float(ts.timestamp())
            else:
                ts = float(ts)
            return max(0.0, time.time() - ts)
        except Exception:
            return None

    def _resolve_broker_effective_metrics(self, broker: BaseBroker) -> Tuple[float, float, bool]:
        """Return ``(equity, health_score, is_stale)`` and update broker.health_score."""
        _equity = self._get_broker_equity(broker)
        _health = self._get_broker_health_score(broker)
        _age_s = self._get_broker_balance_age_s(broker)
        _is_stale = _age_s is None or (_age_s > self._stale_balance_ttl_s)
        if _is_stale:
            _health = 0.0
        setattr(broker, "health_score", _health)
        return _equity, _health, _is_stale

    def _evaluate_system_ready(self) -> Tuple[bool, bool, bool, float, float, int]:
        """
        Evaluate hard trading gates and return diagnostics.

        Returns:
            (nonce_ok, platform_ok, capital_ok, total_capital, effective_capital, healthy_count)

        Note:
            This method normalizes ``broker.health_score`` in-place (stale brokers
            are forced to 0) so downstream routing/allocation remains consistent.
        """
        nonce_ok = False
        try:
            if get_global_nonce_manager is not None:
                _mgr = get_global_nonce_manager()
                _can_issue = getattr(_mgr, "can_issue_nonce", None)
                if callable(_can_issue):
                    nonce_ok = bool(_can_issue())
                elif is_nonce_issuance_authorized is not None:
                    nonce_ok = bool(is_nonce_issuance_authorized())
            elif is_nonce_issuance_authorized is not None:
                nonce_ok = bool(is_nonce_issuance_authorized())
        except Exception:
            nonce_ok = False

        platform_ok = False
        capital_ok = False
        try:
            try:
                from bot.multi_account_broker_manager import multi_account_broker_manager as _mabm_gate
            except ImportError:
                from multi_account_broker_manager import multi_account_broker_manager as _mabm_gate  # type: ignore[import]

            if _mabm_gate is not None:
                platform_ok = any(
                    _mabm_gate.is_platform_connected(bt)
                    for bt in list(_mabm_gate.platform_brokers.keys())
                )
                capital_ok = bool(
                    getattr(_mabm_gate, "is_capital_authority_ready", lambda: False)()
                )
        except Exception:
            platform_ok = any(
                getattr(b, "connected", False)
                and getattr(getattr(b, "account_type", None), "value", "") == "platform"
                for b in self.brokers.values()
            )
            capital_ok = False

        platform_brokers = [
            b for b in self.brokers.values()
            if getattr(b, "connected", False)
            and getattr(getattr(b, "account_type", None), "value", "") == "platform"
        ]

        total_capital = 0.0
        effective_capital = 0.0
        healthy_count = 0
        stale_count = 0

        for _b in platform_brokers:
            _equity, _health, _is_stale = self._resolve_broker_effective_metrics(_b)

            if _is_stale:
                stale_count += 1
            else:
                healthy_count += 1

            total_capital += _equity
            effective_capital += _equity * (_health / 100.0)

        # Phantom-capital detection: if all connected platform brokers are stale,
        # force capital gate closed regardless of prior readiness state.
        if platform_brokers and stale_count == len(platform_brokers):
            capital_ok = False

        logger.info(
            f"[SYSTEM READY CHECK] "
            f"nonce={nonce_ok} | "
            f"platform={platform_ok} | "
            f"capital={capital_ok} | "
            f"total=${total_capital:.2f} | "
            f"effective=${effective_capital:.2f} | "
            f"healthy_brokers={healthy_count} | "
            f"stale_brokers={stale_count}"
        )
        return nonce_ok, platform_ok, capital_ok, total_capital, effective_capital, healthy_count

    def add_broker(self, broker: BaseBroker):
        """
        Add a broker to the manager.

        IMPORTANT: Each broker is independent and should be treated equally.
        No broker automatically becomes "primary" - this prevents one broker
        from controlling or affecting trading decisions for other brokers.

        To set a primary broker for legacy compatibility, explicitly call
        set_primary_broker() after adding brokers.
        """
        self.brokers[broker.broker_type] = broker

        # ── Platform-slot registration ───────────────────────────────────────
        # KRAKEN-FIRST RULE (Apr 2026): Kraken is the sole execution authority.
        # It must own the platform_broker / primary_broker slots.  Coinbase (or
        # any other non-Kraken broker) must never overwrite a Kraken entry here,
        # because once `_platform_locked` is set, set_primary_broker() is blocked
        # and the bot would be stuck on Coinbase for the rest of the session.
        account_type_val = getattr(broker.account_type, 'value', None)
        is_kraken = broker.broker_type == BrokerType.KRAKEN
        if account_type_val == "platform":
            kraken_already_primary = (
                self.platform_broker is not None
                and self.platform_broker.broker_type == BrokerType.KRAKEN
            )
            if is_kraken or not kraken_already_primary:
                # Register this broker as the execution authority only when it
                # is Kraken, or when no Kraken has been registered yet.
                self.platform_broker = broker
                self.primary_broker = broker
                self._platform_locked = True
                logger.info("✅ PLATFORM broker registered globally")
                logger.info(f"✅ {broker.broker_type.value} set as PRIMARY (execution authority)")
                logger.info("✅ Cross-account orchestration ENABLED")
            else:
                # Coinbase (or other non-Kraken) added after Kraken — do NOT
                # overwrite Kraken's authority in the platform/primary slots.
                logger.info(
                    f"✅ {broker.broker_type.value} registered (Kraken remains execution authority)"
                )

        # ── active_broker assignment ─────────────────────────────────────────
        # BUGFIX (Mar 2026): set_primary_broker() returns False when
        # _platform_locked=True, leaving active_broker=None and the bot showing
        # "NO TRADING ACTIVE".  We set active_broker directly here instead.
        #
        # KRAKEN-FIRST RULE (Apr 2026): If Kraken is added and is already
        # connected (late re-registration after a startup retry), it immediately
        # takes over as active_broker regardless of what was set before.
        if is_kraken and getattr(broker, 'connected', False):
            self.active_broker = broker
            self.primary_broker_type = BrokerType.KRAKEN
            logger.info("🎯 Kraken connected — promoted to active_broker (execution authority)")
        elif self.active_broker is None:
            self.active_broker = broker
            self.primary_broker_type = broker.broker_type
            logger.info(f"   First broker {broker.broker_type.value} set as active (for legacy compatibility)")

        logger.info(f"📊 Added {broker.broker_type.value} broker (independent operation)")

    def set_primary_broker(self, broker_type: BrokerType) -> bool:
        """
        Set a specific broker as the primary/active broker.

        NOTE: This method exists for backward compatibility with legacy code
        that expects a "primary" broker. In modern multi-broker architecture,
        each broker should operate independently via IndependentBrokerTrader.

        The primary broker is used only for:
        - Legacy single-broker trading logic
        - Position cap enforcement (shared across platform account)
        - Backward compatibility with older code

        It does NOT control or affect other brokers' independent trading.

        Args:
            broker_type: Type of broker to set as primary

        Returns:
            bool: True if successfully set as primary
        """
        # KRAKEN-FIRST RULE (Apr 2026): Kraken may always claim the primary slot
        # even when the platform is locked.  All other brokers are blocked so
        # they cannot silently take over execution authority from Kraken.
        if getattr(self, "_platform_locked", False) and broker_type != BrokerType.KRAKEN:
            return False  # 🔒 Only Kraken can override the platform lock

        if broker_type in self.brokers:
            self.active_broker = self.brokers[broker_type]
            self.primary_broker_type = broker_type
            logging.info(f"📌 PRIMARY BROKER SET: {broker_type.value}")
            return True
        else:
            logging.warning(f"⚠️  Cannot set {broker_type.value} as primary - not connected")
            return False

    # ── Execution Eligibility Layer ──────────────────────────────────────────
    # Single source of truth for "can this broker receive new BUY orders / capital".
    # All routing and capital-allocation paths MUST gate on this — never on
    # `connected` alone.  The three independent guards are:
    #   1. CONNECTED           — broker TCP connection is live
    #   2. HEALTHY             — venue health score ≥ firewall threshold
    #   3. NOT QUARANTINED     — nonce-poisoning quarantine is NOT active
    #   4. NOT EXIT_ONLY       — broker is not restricted to sell-side only
    # A broker that passes only subset of these guards is partially usable
    # (e.g. for price feeds or SELL execution) but must not receive new entries
    # or capital weight.

    def get_broker_eligibility(self, broker: BaseBroker) -> BrokerEligibilityStatus:
        """Return the precise eligibility status for *broker*.

        This is the authoritative eligibility check.  Callers that need a
        simple boolean should use :meth:`is_execution_eligible` instead.

        Checks are evaluated in priority order so the most actionable reason
        is returned first:

        1. Disconnected  → ``INELIGIBLE_DISCONNECTED``
        2. Quarantined   → ``INELIGIBLE_QUARANTINED``  (still connected — SELLs OK)
        3. Exit-only     → ``INELIGIBLE_EXIT_ONLY``    (still connected — SELLs OK)
        4. Unhealthy     → ``INELIGIBLE_UNHEALTHY``    (venue score below threshold)
        5. All clear     → ``ELIGIBLE``
        """
        if not getattr(broker, 'connected', False):
            return BrokerEligibilityStatus.INELIGIBLE_DISCONNECTED

        if NIJA_FORCE_KRAKEN_ONLY_TEST:
            if broker.broker_type == BrokerType.KRAKEN:
                if getattr(broker, 'exit_only_mode', False) and not NIJA_KRAKEN_TEST_LIFT_CAPITAL_GATES:
                    return BrokerEligibilityStatus.INELIGIBLE_EXIT_ONLY
                return BrokerEligibilityStatus.ELIGIBLE
            logger.debug(
                "NIJA_FORCE_KRAKEN_ONLY_TEST=1: broker %s marked ineligible "
                "(Kraken-only validation mode)",
                broker.broker_type.value,
            )
            return BrokerEligibilityStatus.INELIGIBLE_UNHEALTHY

        if (
            _kraken_quarantine_active
            and broker.broker_type == BrokerType.KRAKEN
        ):
            return BrokerEligibilityStatus.INELIGIBLE_QUARANTINED

        if getattr(broker, 'exit_only_mode', False):
            return BrokerEligibilityStatus.INELIGIBLE_EXIT_ONLY

        if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
            try:
                if not _get_erf_bm().is_venue_healthy(broker.broker_type.value):
                    return BrokerEligibilityStatus.INELIGIBLE_UNHEALTHY
            except Exception:
                pass  # health check unavailable — treat as healthy

        return BrokerEligibilityStatus.ELIGIBLE

    def is_execution_eligible(self, broker: BaseBroker) -> bool:
        """Return ``True`` only when *broker* may receive new entries and capital.

        Convenience wrapper around :meth:`get_broker_eligibility` for use in
        filter expressions::

            eligible = [b for b in self.brokers.values()
                        if self.is_execution_eligible(b)]
        """
        return self.get_broker_eligibility(broker).is_eligible()

    def get_eligible_brokers(self) -> Dict[str, BaseBroker]:
        """Return ``{broker_type_value: broker}`` for every execution-eligible broker.

        Eligible means CONNECTED + HEALTHY + NOT QUARANTINED + NOT EXIT_ONLY.
        Use this for any routing or capital-allocation decision that involves
        new BUY orders.

        Returns:
            Ordered dict (insertion order) of eligible brokers.  Empty dict
            when no broker is currently eligible.
        """
        return {
            b.broker_type.value: b
            for b in self.brokers.values()
            if self.is_execution_eligible(b)
        }

    def get_primary_broker(self, prefer_platform: bool = False) -> Optional[BaseBroker]:
        """
        Get the current primary/active broker.

        This is the single authoritative resolution path for obtaining the
        active broker.  All code that needs a broker should call this method
        rather than reading ``self.active_broker`` directly.

        Parameters
        ----------
        prefer_platform:
            When ``True`` and the platform broker is connected, return it
            immediately regardless of ``active_broker``.  Useful for
            platform-level orchestration that must always use the platform
            account (e.g. position-cap enforcement, copy-trading).

        Resolution order
        ----------------
        1. Platform broker (when ``prefer_platform=True`` and connected).
        2. ``active_broker`` when it is connected.
        3. Score-based auto-promotion: rank all connected brokers by their
           ``BrokerPerformanceScorer`` composite score and promote the winner.
        4. Disconnected ``active_broker`` (legacy safety net).
        5. ``platform_broker`` → ``primary_broker`` (final fallback).

        Returns
        -------
        BaseBroker instance or None if no broker is active
        """
        # ── 1. Prefer platform broker ────────────────────────────────
        if prefer_platform and self.platform_broker is not None:
            if getattr(self.platform_broker, 'connected', False):
                return self.platform_broker

        # ── 1a. Kraken-only test override (temporary validation mode) ─────────
        if NIJA_FORCE_KRAKEN_ONLY_TEST and BrokerType.KRAKEN in self.brokers:
            _kraken_broker = self.brokers[BrokerType.KRAKEN]
            if getattr(_kraken_broker, 'connected', False):
                if self.active_broker is not _kraken_broker:
                    logger.warning(
                        "🧪 NIJA_FORCE_KRAKEN_ONLY_TEST=1: forcing Kraken as active broker "
                        "(bypassing selection/promotion routing)"
                    )
                    self.active_broker = _kraken_broker
                    self.primary_broker_type = BrokerType.KRAKEN
                else:
                    logger.debug(
                        "NIJA_FORCE_KRAKEN_ONLY_TEST=1: Kraken already active broker"
                    )
                return _kraken_broker

        # ── 1b. KRAKEN-FIRST execution-layer rule ─────────────────────────────
        # Bridges the gap between the platform-layer FSM (which may have promoted
        # Kraken) and the execution-layer ``active_broker`` slot (which may still
        # point to Coinbase from before a reconnect or from initial startup when
        # Kraken was added while disconnected).
        # When Kraken is connected, non-quarantined, and non-exit-only it always
        # takes priority so the execution router never sticks on Coinbase after a
        # Kraken recovery.
        if (
            not _kraken_quarantine_active
            and BrokerType.KRAKEN in self.brokers
        ):
            _kraken_broker = self.brokers[BrokerType.KRAKEN]
            if (
                getattr(_kraken_broker, 'connected', False)
                and not getattr(_kraken_broker, 'exit_only_mode', False)
            ):
                if self.active_broker is not _kraken_broker:
                    logger.info(
                        "🎯 KRAKEN-FIRST (execution): Kraken connected — "
                        "promoting to active_broker (was %s)",
                        self.active_broker.broker_type.value if self.active_broker else "none",
                    )
                    self.active_broker = _kraken_broker
                    self.primary_broker_type = BrokerType.KRAKEN
                return _kraken_broker

        # ── 2. Active broker is healthy ─────────────────────────────
        if self.active_broker is not None:
            if getattr(self.active_broker, 'connected', False):
                # ── 2a. Quarantine check — skip quarantined Kraken ────────
                # When nonce poisoning is confirmed, force a fallback to the
                # next available broker (Coinbase) so new entries are never
                # routed through a poisoned Kraken key.
                if (
                    _kraken_quarantine_active
                    and self.active_broker.broker_type == BrokerType.KRAKEN
                ):
                    fallback = next(
                        (
                            b for bt, b in self.brokers.items()
                            if bt != BrokerType.KRAKEN
                            and getattr(b, 'connected', False)
                            and not getattr(b, 'exit_only_mode', False)
                        ),
                        None,
                    )
                    if fallback is not None:
                        logger.warning(
                            "🔄 Kraken QUARANTINED (nonce poisoning) — "
                            "forced fallback to %s broker.",
                            fallback.broker_type.value,
                        )
                        self.active_broker = fallback
                        self.primary_broker_type = fallback.broker_type
                        return fallback
                    # No healthy fallback — allow Kraken to serve SELLs only.
                    logger.warning(
                        "⚠️  Kraken quarantined but no fallback broker is available; "
                        "Kraken will handle exits only."
                    )
                    return self.active_broker

                # ── 2b. Venue health check — route to highest-score venue ─────
                # When active_broker is connected but its venue health score has
                # degraded below the firewall threshold, bypass it and let the
                # promotion scan (step 3) pick the healthiest available venue.
                _venue_ok = True
                if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
                    try:
                        _venue_ok = _get_erf_bm().is_venue_healthy(
                            self.active_broker.broker_type.value
                        )
                    except Exception:
                        pass
                if _venue_ok:
                    return self.active_broker
                logger.warning(
                    "⚠️ BrokerRouter: venue '%s' health degraded — "
                    "bypassing for promotion scan.",
                    self.active_broker.broker_type.value,
                )
                # Fall through to step 3 to pick the highest-score venue

        # ── 3. Health-score-based promotion ──────────────────────────────
        # Build the eligible candidate pool using consistent criteria:
        # connected, non-exit-only, non-quarantined.
        connected_brokers = {
            broker.broker_type.value: broker
            for broker in self.brokers.values()
            if (getattr(broker, 'connected', False)
                and not getattr(broker, 'exit_only_mode', False)
                and not (
                    _kraken_quarantine_active
                    and broker.broker_type == BrokerType.KRAKEN
                ))
        }

        if connected_brokers:
            # ── Health-score-first selection ──────────────────────────────
            # Pick the venue with the highest composite health score.  When the
            # firewall is unavailable fall back to the legacy KRAKEN-FIRST rule.
            best_broker: Optional[BaseBroker] = None
            if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
                try:
                    best_venue = _get_erf_bm().get_best_venue(list(connected_brokers.keys()))
                    if best_venue is not None:
                        best_broker = connected_brokers.get(best_venue)
                except Exception:
                    pass

            # Legacy fallback: KRAKEN-FIRST when ERF is unavailable
            if best_broker is None and not _kraken_quarantine_active:
                best_broker = connected_brokers.get(BrokerType.KRAKEN.value)

            # Final fallback: BrokerPerformanceScorer composite score
            if best_broker is None:
                if _BROKER_PERFORMANCE_SCORER_AVAILABLE and _get_broker_performance_scorer is not None:
                    try:
                        scorer = _get_broker_performance_scorer()
                        best_name = scorer.get_best_broker(list(connected_brokers.keys()))
                        if best_name is not None:
                            best_broker = connected_brokers.get(best_name)
                    except Exception:
                        pass

            if best_broker is None:
                best_broker = next(iter(connected_brokers.values()))

            prev = self.active_broker.broker_type.value if self.active_broker else "none"
            logger.info(
                "🔄 BrokerRouter: health-score promotion %s → %s",
                prev, best_broker.broker_type.value,
            )
            self.active_broker = best_broker
            self.primary_broker_type = best_broker.broker_type
            return best_broker

        # No connected broker found — return the disconnected one for legacy compatibility
        if self.active_broker is not None:
            return self.active_broker

        # ── 4. Fallback ──────────────────────────────────────────────
        if self.platform_broker is not None:
            return self.platform_broker
        return self.primary_broker

    def select_primary_platform_broker(self):
        """
        Select the primary master broker with intelligent fallback logic.

        KRAKEN-FIRST RULE (Apr 2026): Kraken is always the execution authority
        for new entries.  If Kraken is connected and healthy it immediately
        takes the active_broker slot regardless of what was set before.

        Priority rules:
        1. Kraken connected & healthy → always PRIMARY (execution authority)
        2. If Coinbase is in exit_only mode → Kraken becomes PRIMARY for all new entries
        3. If current primary has insufficient balance → Promote Kraken to PRIMARY
        4. Coinbase exists ONLY for: Emergency exits, Position closures, Legacy compatibility

        This ensures the platform portfolio uses the correct broker for new entries.
        """
        if NIJA_FORCE_KRAKEN_ONLY_TEST:
            kraken_broker = self.brokers.get(BrokerType.KRAKEN)
            if kraken_broker is not None and getattr(kraken_broker, 'connected', False):
                if self.active_broker is not kraken_broker:
                    logger.warning(
                        "🧪 NIJA_FORCE_KRAKEN_ONLY_TEST=1: forcing Kraken primary "
                        "(temporary routing bypass mode)"
                    )
                self.active_broker = kraken_broker
                self.primary_broker_type = BrokerType.KRAKEN
                self.primary_broker = kraken_broker
                return

        if not self.active_broker and BrokerType.KRAKEN not in self.brokers:
            # No active broker AND no Kraken registered — try any connected broker
            # before giving up so Coinbase can serve as the sole execution authority.
            for _fb_type, _fb_broker in self.brokers.items():
                if getattr(_fb_broker, 'connected', False) and not getattr(_fb_broker, 'exit_only_mode', False):
                    self.active_broker = _fb_broker
                    self.primary_broker_type = _fb_type
                    logger.info(
                        "🔄 select_primary_platform_broker: no active broker — "
                        "promoted %s as primary (first connected broker)",
                        _fb_type.value,
                    )
                    return
            logger.warning("⚠️ No primary broker set - cannot select primary platform")
            return

        # ── KRAKEN-FIRST: Restore Kraken as active_broker whenever it is ─────
        # connected and healthy, even if Coinbase was promoted during a Kraken
        # outage.  This is the primary guard against the "stuck on Coinbase" bug.
        kraken_broker = self.brokers.get(BrokerType.KRAKEN)
        if (kraken_broker is not None
                and getattr(kraken_broker, 'connected', False)
                and not getattr(kraken_broker, 'exit_only_mode', False)
                and not _kraken_quarantine_active):
            if self.active_broker is None or self.active_broker.broker_type != BrokerType.KRAKEN:
                logger.info("🎯 Kraken connected — restoring as PRIMARY (execution authority)")
                self.active_broker = kraken_broker
                self.primary_broker_type = BrokerType.KRAKEN
                self.primary_broker = kraken_broker
            else:
                logger.debug("✅ Kraken already active_broker — no change needed")
            return

        if not self.active_broker:
            # Kraken is offline and no active_broker is set — promote the first
            # connected, non-exit-only broker so trading is not silently blocked.
            for _fb_type, _fb_broker in self.brokers.items():
                if getattr(_fb_broker, 'connected', False) and not getattr(_fb_broker, 'exit_only_mode', False):
                    self.active_broker = _fb_broker
                    self.primary_broker_type = _fb_type
                    logger.info(
                        "🔄 select_primary_platform_broker: Kraken offline, active_broker=None — "
                        "promoted %s as primary fallback",
                        _fb_type.value,
                    )
                    return
            logger.warning("⚠️ No primary broker set - cannot select primary platform")
            return

        # ✅ HARDENING: Short-circuit when the current broker is already healthy.
        # Avoids redundant balance API calls and Kraken promotion churn on every
        # cycle when nothing has changed.
        # A quarantined Kraken broker is NOT considered healthy for new entries.
        # A venue whose health score has fallen below the firewall threshold is
        # also NOT considered healthy — fall through to the promotion scan.
        kraken_is_quarantined = (
            _kraken_quarantine_active
            and self.active_broker.broker_type == BrokerType.KRAKEN
        )
        _venue_is_healthy = True
        if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
            try:
                _venue_is_healthy = _get_erf_bm().is_venue_healthy(
                    self.active_broker.broker_type.value
                )
            except Exception:
                pass
        if (self.active_broker.connected
                and not getattr(self.active_broker, 'exit_only_mode', False)
                and not kraken_is_quarantined
                and _venue_is_healthy):
            logger.debug("✅ Active broker healthy — skipping promotion scan")
            return

        current_primary = self.active_broker.broker_type.value.upper()

        # FIX #2: Check if Coinbase is in exit_only mode (Kraken becomes PRIMARY)
        should_promote_kraken = False
        promotion_reason = ""

        # Primary check: Is the current broker in EXIT_ONLY mode?
        if self.active_broker.exit_only_mode:
            should_promote_kraken = True
            promotion_reason = f"{current_primary} in EXIT-ONLY mode"
            logger.info(f"🔍 {current_primary} is in EXIT_ONLY mode → Kraken will become PRIMARY for entries")
        else:
            # Secondary check: Does current broker have sufficient balance?
            try:
                balance = self.active_broker.get_account_balance()
                if balance < MINIMUM_TRADING_BALANCE:
                    should_promote_kraken = True
                    promotion_reason = f"{current_primary} balance (${balance:.2f}) < minimum (${MINIMUM_TRADING_BALANCE:.2f})"
                    logger.info(f"🔍 {current_primary} has insufficient balance: ${balance:.2f} < ${MINIMUM_TRADING_BALANCE:.2f}")
            except Exception as e:
                # Broker is unreachable — treat the same as insufficient balance so the
                # fallback scan below promotes Coinbase (or another live broker) instead
                # of silently leaving a disconnected Kraken as active_broker.
                should_promote_kraken = True
                promotion_reason = f"{current_primary} balance unavailable (exception: {e})"
                logger.warning(
                    "⚠️ Could not check balance for %s — treating as offline and "
                    "promoting fallback broker: %s",
                    current_primary, e,
                )

        if should_promote_kraken:
            # FIX #2: Promote Kraken to PRIMARY broker for all new entries
            if BrokerType.KRAKEN in self.brokers:
                kraken = self.brokers[BrokerType.KRAKEN]
                if kraken.connected and not kraken.exit_only_mode:
                    logger.info("=" * 70)
                    logger.info("🔄 KRAKEN PROMOTED TO PRIMARY BROKER (FIX #2)")
                    logger.info("=" * 70)
                    logger.info(f"   Reason: {promotion_reason}")
                    logger.info(f"   ✅ Kraken: PRIMARY for all new entries")
                    logger.info(f"   ✅ Coinbase: EXIT-ONLY (emergency sells, position closures)")
                    logger.info("=" * 70)
                    self.active_broker = kraken
                    self.primary_broker_type = BrokerType.KRAKEN
                    return
                else:
                    logger.warning(f"⚠️ Kraken not available for promotion")
                    logger.warning(f"   Connected: {kraken.connected}, Exit-Only: {getattr(kraken, 'exit_only_mode', 'unknown')}")
            else:
                logger.warning("⚠️ Kraken broker not configured - cannot promote to PRIMARY")
                logger.warning("   Add Kraken credentials to enable PRIMARY broker fallback")

            # BUGFIX (Mar 2026): When Kraken cannot be promoted, fall back to ANY connected,
            # non-exit-only broker rather than leaving active_broker pointing at a broken one.
            # This ensures Coinbase (or another exchange) is used when Kraken is unavailable.
            current_active_type = (
                self.active_broker.broker_type if self.active_broker is not None else None
            )
            for fb_type, fb_broker in self.brokers.items():
                if (fb_broker.connected
                        and not fb_broker.exit_only_mode
                        and fb_type != current_active_type):
                    logger.info(
                        f"🔄 Switching primary broker to {fb_type.value} "
                        f"(fallback — {current_primary} is unavailable)"
                    )
                    self.active_broker = fb_broker
                    self.primary_broker_type = fb_type
                    return

            logger.warning(
                f"⚠️ No connected, non-exit-only broker available as fallback "
                f"(staying with {current_primary})"
            )
        else:
            logger.debug(f"✅ Primary broker ({current_primary}) is ready for entries")

    def connect_all(self):
        """Connect to all configured brokers, platform accounts first.

        Connecting the platform (MASTER) Kraken account before any user
        accounts ensures the global nonce is stabilised before concurrent
        user-account threads begin issuing API calls.  This eliminates the
        most common source of startup nonce collisions on multi-account
        deployments.
        """
        logger.info("")
        logger.info("🔌 Connecting to brokers...")

        # ── Pre-connection nonce resync for ALL Kraken API keys ───────────────
        # Run probe_server_sync() unconditionally on every startup for every
        # registered Kraken key (platform + all users).  This resets each key's
        # nonce to Kraken server time + safety offset BEFORE the first API call,
        # preventing "invalid nonce" / "Connection failed" errors caused by a
        # stale persisted nonce from a previous session or container restart.
        #
        # Guard: require exact distributed process-writer proof, not the
        # mutable NIJA_WRITER_LEASE_ACQUIRED environment alias.  A failed proof
        # skips all nonce I/O and remains fail-closed until a later supervised
        # reconnect proves the canonical writer.
        _writer_lease_error = ""
        try:
            try:
                from bot.execution_authority_context import (
                    assert_distributed_writer_authority as _assert_writer_startup,
                )
            except ImportError:
                from execution_authority_context import (  # type: ignore[import]
                    assert_distributed_writer_authority as _assert_writer_startup,
                )
            _assert_writer_startup()
            _writer_lease_ready = True
        except Exception as _writer_exc:
            _writer_lease_ready = False
            _writer_lease_error = str(_writer_exc)
        if not _writer_lease_ready:
            logger.warning(
                "KRAKEN_STARTUP_NONCE_RESYNC_BLOCKED reason=%s "
                "broker_io=false env_flag_only=false fail_closed=true",
                _writer_lease_error or "exact_writer_proof_unavailable",
            )
        else:
            try:
                try:
                    from bot.distributed_nonce_manager import get_distributed_nonce_manager as _get_dnm_startup
                except ImportError:
                    from distributed_nonce_manager import get_distributed_nonce_manager as _get_dnm_startup  # type: ignore[import]
                _dnm_startup = _get_dnm_startup()
                _all_kraken_brokers = list(self.brokers.values())
                _resynced_keys: set = set()
                for _b in _all_kraken_brokers:
                    _kid = getattr(_b, "api_key_id", None)
                    if _kid and _kid not in _resynced_keys:
                        _probe_fn = getattr(_dnm_startup, "probe_server_sync", None)
                        if callable(_probe_fn):
                            try:
                                _probe_fn(_kid)
                                _resynced_keys.add(_kid)
                                logger.info(
                                    "🔄 Startup nonce resync complete for key=%s account=%s",
                                    _kid,
                                    getattr(_b, "account_identifier", "unknown"),
                                )
                            except Exception as _resync_err:
                                logger.warning(
                                    "⚠️ Startup nonce resync failed for key=%s: %s",
                                    _kid, _resync_err,
                                )
                if _resynced_keys:
                    logger.info(
                        "✅ Startup nonce resync complete for %d Kraken key(s)", len(_resynced_keys)
                    )
            except Exception as _nonce_startup_err:
                logger.warning(
                    "⚠️ Startup nonce resync skipped (DistributedNonceManager unavailable): %s",
                    _nonce_startup_err,
                )

        platform_brokers = [
            b for b in self.brokers.values()
            if getattr(b, "account_type", None) == AccountType.PLATFORM
        ]
        user_brokers = [
            b for b in self.brokers.values()
            if b not in platform_brokers
        ]

        # Step 1: connect platform broker(s) synchronously so the nonce is
        # fully stabilised before user accounts begin their connection handshake.
        for broker in platform_brokers:
            broker.connect()

        # Step 2: connect remaining (user / non-Kraken) brokers.
        for broker in user_brokers:
            broker.connect()

    def get_broker_for_symbol(self, symbol: str) -> Optional[BaseBroker]:
        """Get appropriate broker for a symbol, preferring the healthiest venue."""
        from market_adapter import market_adapter

        # Detect market type
        market_type = market_adapter.detect_market_type(symbol)

        # Map to asset class
        asset_class_map = {
            "crypto": "crypto",
            "stocks": "stocks",
            "futures": "futures",
            "options": "options"
        }

        asset_class = asset_class_map.get(market_type.value, "stocks")

        # Build the eligible candidates — execution-eligible + supports asset class.
        # Execution eligibility enforces CONNECTED + HEALTHY + NOT QUARANTINED +
        # NOT EXIT_ONLY so that quarantined/degraded venues never receive new orders.
        candidates = {
            broker.broker_type.value: broker
            for broker in self.brokers.values()
            if self.is_execution_eligible(broker) and broker.supports_asset_class(asset_class)
        }

        if not candidates:
            return None

        # Route to the venue with the highest health score
        if _ERF_BM_AVAILABLE and _get_erf_bm is not None:
            try:
                best_venue = _get_erf_bm().get_best_venue(list(candidates.keys()))
                if best_venue is not None and best_venue in candidates:
                    return candidates[best_venue]
            except Exception:
                pass

        # Fallback: first eligible broker
        return next(iter(candidates.values()))

    def get_health_weighted_capital_split(
        self, total_capital: float
    ) -> Dict[str, float]:
        """Allocate *total_capital* across execution-eligible brokers weighted by venue health.

        Only execution-eligible brokers (CONNECTED + HEALTHY + NOT QUARANTINED +
        NOT EXIT_ONLY) participate in capital allocation.  A quarantined broker
        such as Kraken during nonce poisoning is excluded from the pool entirely
        so no phantom capital is routed to it.

        A broker whose venue health score is twice that of another receives
        twice the capital.  Disabled venues (score below the firewall
        threshold) receive $0.  If all venues are disabled, capital is split
        equally so it is never stranded.

        Args:
            total_capital: USD amount to be distributed.

        Returns:
            ``{broker_type_value: usd_amount}`` mapping that sums to
            *total_capital*.  Returns ``{}`` when no eligible brokers exist.

        Example::

            split = manager.get_health_weighted_capital_split(1000.0)
            # → {"coinbase": 1000.0}  when kraken is quarantined
            # → {"kraken": 666.67, "coinbase": 333.33}  when both healthy (scores 80/40)
        """
        eligible_brokers = [
            b for b in self.brokers.values() if self.is_execution_eligible(b)
        ]
        if not eligible_brokers:
            return {}
        eligible_venues = [b.broker_type.value for b in eligible_brokers]

        def _equal_split() -> Dict[str, float]:
            # Adjust last entry so amounts sum exactly to total_capital.
            result: Dict[str, float] = {}
            running = 0.0
            for v in eligible_venues[:-1]:
                amt = round(total_capital / len(eligible_venues), 6)
                result[v] = amt
                running += amt
            result[eligible_venues[-1]] = round(total_capital - running, 6)
            return result

        # Next-level weighting: effective_capital = sum(equity * health_score/100)
        # and venue split is proportional to each broker's effective contribution.
        effective_by_venue: Dict[str, float] = {}
        for _b in eligible_brokers:
            _equity, _health, _ = self._resolve_broker_effective_metrics(_b)
            effective_by_venue[_b.broker_type.value] = max(0.0, _equity * (_health / 100.0))

        _effective_total = sum(effective_by_venue.values())
        if _effective_total <= 0.0:
            return _equal_split()

        weights = {}
        running_w = 0.0
        items_w = list(effective_by_venue.items())
        for v, eff in items_w[:-1]:
            w = round(eff / _effective_total, 6)
            weights[v] = w
            running_w += w
        weights[items_w[-1][0]] = round(1.0 - running_w, 6)

        # Multiply weights × total_capital; last entry absorbs rounding residual.
        result: Dict[str, float] = {}
        running = 0.0
        items = list(weights.items())
        for v, w in items[:-1]:
            amt = round(w * total_capital, 6)
            result[v] = amt
            running += amt
        result[items[-1][0]] = round(total_capital - running, 6)
        return result

    def place_order(self, symbol: str, side: str, quantity: float) -> Dict:
        """Route order to appropriate broker"""
        nonce_ok, platform_ok, capital_ok, _, _, _ = self._evaluate_system_ready()

        if not (nonce_ok and platform_ok and capital_ok):
            return {
                "status": "error",
                "error": (
                    "Trading gate blocked: "
                    f"nonce_ok={nonce_ok}, platform_ok={platform_ok}, capital_ok={capital_ok}"
                ),
            }

        broker = self.get_broker_for_symbol(symbol)

        if not broker:
            return {
                "status": "error",
                "error": f"No broker available for {symbol}"
            }

        logger.info(f"📤 Routing {side} order for {symbol} to {broker.broker_type.value}")

        try:
            try:
                from bot.execution_pipeline import get_execution_pipeline, PipelineRequest
            except ImportError:
                from execution_pipeline import get_execution_pipeline, PipelineRequest  # type: ignore

            price_hint = None
            bid_price = None
            ask_price = None
            try:
                if hasattr(broker, "get_best_bid_ask"):
                    ticker = broker.get_best_bid_ask(product_ids=[symbol])
                    pb = (ticker or {}).get("pricebooks", [{}])[0]
                    bid_raw = float((pb.get("bids") or [{}])[0].get("price", 0) or 0)
                    ask_raw = float((pb.get("asks") or [{}])[0].get("price", 0) or 0)
                    bid_price = bid_raw if bid_raw > 0 else None
                    ask_price = ask_raw if ask_raw > 0 else None
                    if bid_price is not None and ask_price is not None:
                        price_hint = (bid_price + ask_price) / 2.0
                if hasattr(broker, "get_current_price"):
                    p = broker.get_current_price(symbol)
                    if p and p > 0:
                        price_hint = price_hint or float(p)
            except Exception:
                price_hint = None
                bid_price = None
                ask_price = None

            result = get_execution_pipeline().execute(
                PipelineRequest(
                    strategy="BrokerManager",
                    symbol=symbol,
                    side=side,
                    size_usd=float(quantity),
                    order_type="MARKET",
                    preferred_broker=broker.broker_type.value,
                    price_hint_usd=price_hint,
                    bid_price_usd=bid_price,
                    ask_price_usd=ask_price,
                )
            )
            if not result.success:
                return {
                    "status": "error",
                    "error": result.error or "Execution pipeline rejected order",
                    "symbol": symbol,
                    "side": side,
                    "broker": broker.broker_type.value,
                }

            return {
                "status": "filled",
                "symbol": symbol,
                "side": side,
                "broker": result.broker or broker.broker_type.value,
                "filled_price": result.fill_price,
                "filled_size_usd": result.filled_size_usd,
                "latency_ms": result.latency_ms,
                "order_id": "pipeline",
            }
        except Exception as exc:
            return {
                "status": "error",
                "error": f"ExecutionPipeline unavailable and direct broker bypass blocked: {exc}",
                "symbol": symbol,
                "side": side,
                "broker": broker.broker_type.value,
            }

    def is_trading_allowed(self) -> bool:
        """
        Hard trading gate:
          1) nonce issuance must be authorized
          2) at least one platform broker must be connected
          3) unified capital authority must be ready
        """
        nonce_ok, platform_ok, capital_ok, _, _, _ = self._evaluate_system_ready()
        return nonce_ok and platform_ok and capital_ok

    def get_total_balance(self) -> float:
        """Get total USD balance across all brokers"""
        total = 0.0
        for broker in self.brokers.values():
            if broker.connected:
                total += broker.get_account_balance()
        return total

    def get_all_positions(self) -> List[Dict]:
        """Get positions from all brokers"""
        all_positions = []
        for broker_type, broker in self.brokers.items():
            if broker.connected:
                positions = broker.get_positions()
                for pos in positions:
                    pos['broker'] = broker_type.value
                all_positions.extend(positions)
        return all_positions

    def get_connected_brokers(self) -> List[str]:
        """Get list of connected broker names"""
        return [b.broker_type.value for b in self.brokers.values() if b.connected]

    def get_active_brokers(self) -> List['BaseBroker']:
        """Return execution-eligible broker instances for multi-broker order splitting.

        A broker is considered *active* when it is CONNECTED, HEALTHY,
        NOT QUARANTINED, and NOT in EXIT_ONLY mode — the same four conditions
        enforced by :meth:`is_execution_eligible`.

        Use this method wherever the execution layer needs to iterate across
        all live venues::

            for broker in self.broker_manager.get_active_brokers():
                execute_trade_split(broker, ...)

        Returns:
            List of :class:`BaseBroker` instances ordered by broker-type value
            (deterministic; insertion order of ``self.brokers``).  An empty
            list means no broker is currently eligible for new entries.
        """
        return [b for b in self.brokers.values() if self.is_execution_eligible(b)]

    def get_all_brokers(self) -> Dict[BrokerType, 'BaseBroker']:
        """
        Get all broker objects managed by this BrokerManager.
        
        Returns:
            Dict[BrokerType, BaseBroker]: Dictionary mapping broker types to broker instances.
            Returns a copy to prevent external modification of internal state.
        """
        return self.brokers.copy()

    def get_all_balances(self) -> Dict[str, float]:
        """Return a per-broker balance snapshot for diagnostic logging.

        Iterates over every registered broker, calls ``get_account_balance()``,
        and emits an INFO log line per broker so operators can confirm each
        exchange actually returned a non-zero figure.

        Returns:
            ``{broker_name: balance_usd}`` for every registered broker.
            Disconnected or error-prone brokers are included with a ``0.0``
            fallback so the dict always has an entry for every configured venue.

        Example log output::

            Fetched balance: $312.50 from Kraken
            Fetched balance: $0.00 from Coinbase (disconnected or error)
        """
        balances: Dict[str, float] = {}
        for broker_type, broker in self.brokers.items():
            name = broker_type.value
            try:
                if getattr(broker, "connected", False):
                    raw = broker.get_account_balance()
                    bal = float(raw) if raw is not None else 0.0
                else:
                    bal = 0.0
                    logger.info("Fetched balance: $%.2f from %s (disconnected)", bal, name)
                    balances[name] = bal
                    continue
                logger.info("Fetched balance: $%.2f from %s", bal, name)
            except Exception as exc:
                bal = 0.0
                logger.warning("Fetched balance: $%.2f from %s (error: %s)", bal, name, exc)
            balances[name] = bal
        return balances

# Global instance
broker_manager = BrokerManager()

def get_broker_manager():
    """Get the global broker manager instance."""
    return broker_manager
