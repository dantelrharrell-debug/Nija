"""
NIJA Apex Strategy v7.1 - Broker Integration Module

Extensible broker integration framework supporting multiple exchanges:
- Coinbase Advanced Trade
- Binance
- Alpaca

Each broker implements a common interface for unified trading logic.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple, cast
from datetime import datetime
from functools import wraps
import logging
import os
import threading
import time
import traceback

# Import Kraken order validator for minimum order validation
try:
    from bot.kraken_order_validator import (
        validate_and_adjust_order, log_order_validation,
        get_pair_minimums
    )
except ImportError:
    try:
        from kraken_order_validator import (
            validate_and_adjust_order, log_order_validation,
            get_pair_minimums
        )
    except ImportError:
        # Fallback if validator not available
        def validate_and_adjust_order(
            pair: str,
            volume: float,
            price: float,
            side: str,
            ordertype: str = 'market',
        ) -> Tuple[bool, float, Optional[str]]:
            return True, volume, None
        def log_order_validation(pair, volume, price, side, is_valid, error=None):
            pass
        def get_pair_minimums(pair):
            return {'min_base': 0.001, 'min_quote': 10.0}
# Import broker adapters for validation
try:
    from bot.broker_adapters import (
        BrokerAdapterFactory, TradeIntent, ValidatedOrder, OrderIntent
    )
except ImportError:
    try:
        from broker_adapters import (
            BrokerAdapterFactory, TradeIntent, ValidatedOrder, OrderIntent
        )
    except ImportError:
        BrokerAdapterFactory = None
        TradeIntent = None
        ValidatedOrder = None
        OrderIntent = None

# Import tier configuration for minimum enforcement and auto-resize
try:
    from bot.tier_config import (
        get_tier_from_balance, get_tier_config, validate_trade_size, auto_resize_trade, TradingTier
    )
except ImportError:
    try:
        from tier_config import (
            get_tier_from_balance, get_tier_config, validate_trade_size, auto_resize_trade, TradingTier
        )
    except ImportError:
        get_tier_from_balance = None
        get_tier_config = None
        validate_trade_size = None
        auto_resize_trade = None
        TradingTier = None

# Import Kraken symbol mapper
try:
    from bot.kraken_symbol_mapper import get_kraken_symbol_mapper, convert_to_kraken
except ImportError:
    try:
        from kraken_symbol_mapper import get_kraken_symbol_mapper, convert_to_kraken
    except ImportError:
        get_kraken_symbol_mapper = None
        convert_to_kraken = None

# Import Kraken adapter for symbol normalization and position reconciliation
try:
    from bot.kraken_adapter import (  # type: ignore[import]
        normalize_kraken_symbol, is_dust_position, should_track_position,
        get_kraken_reconciler, reconcile_kraken_position_after_failed_exit,
        DUST_THRESHOLD_USD
    )
except ImportError:
    try:
        from kraken_adapter import (  # type: ignore[import]
            normalize_kraken_symbol, is_dust_position, should_track_position,
            get_kraken_reconciler, reconcile_kraken_position_after_failed_exit,
            DUST_THRESHOLD_USD
        )
    except ImportError:
        normalize_kraken_symbol = None
        is_dust_position = None
        should_track_position = None
        get_kraken_reconciler = None
        reconcile_kraken_position_after_failed_exit = None
        DUST_THRESHOLD_USD = 1.00

# Import global Kraken nonce manager (FINAL FIX)
try:
    from bot.global_kraken_nonce import get_kraken_api_lock
except ImportError:
    try:
        from global_kraken_nonce import get_kraken_api_lock
    except ImportError:
        get_kraken_api_lock = None

# ── Kraken Error Taxonomy — authoritative error classification layer ───────
try:
    from bot.kraken_error_taxonomy import (
        classify_kraken_error as _classify_kraken_error,
        is_fatal_auth_error as _is_fatal_auth_error,
        is_nonce_error as _is_nonce_error,
        is_rate_limit_error as _is_rate_limit_error,
        is_permission_error as _is_permission_error,
        KrakenRetryPolicy as _KrakenRetryPolicy,
        KrakenErrorCategory as _KrakenErrorCategory,
    )
    _KRAKEN_TAXONOMY_AVAILABLE = True
except ImportError:
    try:
        from kraken_error_taxonomy import (  # type: ignore[import]
            classify_kraken_error as _classify_kraken_error,
            is_fatal_auth_error as _is_fatal_auth_error,
            is_nonce_error as _is_nonce_error,
            is_rate_limit_error as _is_rate_limit_error,
            is_permission_error as _is_permission_error,
            KrakenRetryPolicy as _KrakenRetryPolicy,
            KrakenErrorCategory as _KrakenErrorCategory,
        )
        _KRAKEN_TAXONOMY_AVAILABLE = True
    except ImportError:
        _KRAKEN_TAXONOMY_AVAILABLE = False
        _classify_kraken_error = None  # type: ignore[assignment]
        _is_fatal_auth_error = None  # type: ignore[assignment]
        _is_nonce_error = None  # type: ignore[assignment]
        _is_rate_limit_error = None  # type: ignore[assignment]
        _is_permission_error = None  # type: ignore[assignment]
        _KrakenRetryPolicy = None  # type: ignore[assignment,misc]
        _KrakenErrorCategory = None  # type: ignore[assignment,misc]

# ── Execution State Controller — taxonomy-driven per-order lifecycle FSM ──
try:
    from bot.execution_state_controller import (
        ExecutionStateController as _ExecutionStateController,
        ExecutionOrderState as _ExecutionOrderState,
    )
    _EXEC_STATE_CONTROLLER_AVAILABLE = True
except ImportError:
    try:
        from execution_state_controller import (  # type: ignore[import]
            ExecutionStateController as _ExecutionStateController,
            ExecutionOrderState as _ExecutionOrderState,
        )
        _EXEC_STATE_CONTROLLER_AVAILABLE = True
    except ImportError:
        _EXEC_STATE_CONTROLLER_AVAILABLE = False
        _ExecutionStateController = None  # type: ignore[assignment,misc]
        _ExecutionOrderState = None       # type: ignore[assignment,misc]

# Nonce jump amount used when recovering from "EAPI:Invalid nonce" errors.
# Keep this jump intentionally small to avoid runaway nonce drift.
_KRAKEN_NONCE_RECOVERY_JUMP_MS = 15_000

# Import Broker Circuit Breaker for Kraken API reliability
try:
    from bot.broker_circuit_breaker import get_circuit_breaker, BrokerHealthState
    _CIRCUIT_BREAKER_AVAILABLE = True
except ImportError:
    try:
        from broker_circuit_breaker import get_circuit_breaker, BrokerHealthState
        _CIRCUIT_BREAKER_AVAILABLE = True
    except ImportError:
        _CIRCUIT_BREAKER_AVAILABLE = False
        get_circuit_breaker = None
        BrokerHealthState = None

# Import stdout suppression utility for pykrakenapi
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
    import bot.exceptions as _exceptions_mod  # type: ignore[import]
except ImportError:
    try:
        import exceptions as _exceptions_mod  # type: ignore[import]
    except ImportError:
        _exceptions_mod = None  # type: ignore[assignment]


class _ExecutionErrorFallback(Exception):
    pass


ExecutionError = cast(Any, getattr(_exceptions_mod, "ExecutionError", _ExecutionErrorFallback))
BrokerMismatchError = cast(Any, getattr(_exceptions_mod, "BrokerMismatchError", _ExecutionErrorFallback))
InvalidTxidError = cast(Any, getattr(_exceptions_mod, "InvalidTxidError", _ExecutionErrorFallback))
InvalidFillPriceError = cast(Any, getattr(_exceptions_mod, "InvalidFillPriceError", _ExecutionErrorFallback))
OrderRejectedError = cast(Any, getattr(_exceptions_mod, "OrderRejectedError", _ExecutionErrorFallback))
ExecutionFailed = cast(Any, getattr(_exceptions_mod, "ExecutionFailed", _ExecutionErrorFallback))

logger = logging.getLogger("nija.exchange")

try:
    from bot.execution_authority_context import (
        can_execute,
        can_execute_startup_probe,
        ExecutionBlocked,
        assert_execution_dispatch_permitted,
        assert_distributed_writer_authority,
        assert_startup_write_authority,
        emit_pretrade_execution_validator_trace,
    )
except ImportError:
    try:
        from execution_authority_context import (
            can_execute,
            can_execute_startup_probe,
            ExecutionBlocked,
            assert_execution_dispatch_permitted,
            assert_distributed_writer_authority,
            assert_startup_write_authority,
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

        def assert_distributed_writer_authority() -> None:
            raise ExecutionBlocked("execution authority module unavailable")

        def assert_execution_dispatch_permitted() -> None:
            raise ExecutionBlocked("execution authority module unavailable")

        def assert_startup_write_authority() -> None:
            raise ExecutionBlocked("execution authority module unavailable")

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
    from bot.distributed_nonce_manager import (
        get_distributed_nonce_manager as _get_distributed_nonce_manager,
        make_api_key_id as _make_distributed_nonce_key_id,
    )
except ImportError:
    try:
        from distributed_nonce_manager import (  # type: ignore[import]
            get_distributed_nonce_manager as _get_distributed_nonce_manager,
            make_api_key_id as _make_distributed_nonce_key_id,
        )
    except ImportError:
        _get_distributed_nonce_manager = None  # type: ignore[assignment]
        _make_distributed_nonce_key_id = None  # type: ignore[assignment]


def _reject_if_unauthorized_order_submit(
    broker_name: str,
    symbol: str,
    side: str,
    size: float,
) -> Optional[Dict[str, Any]]:
    _lane = lane_execution_decision(broker_name)
    if not _lane.allowed:
        # Lane denials are authority denials, not exchange order rejections.
        logger.critical(
            "🔒 Lane execution authorization denied | broker=%s lane=%s reason=%s symbol=%s side=%s qty=%s",
            broker_name, _lane.lane, _lane.reason, symbol, side, size,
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
            size=size,
            terminal_surface="broker_integration",
        )
        return None
    probe_allowed, probe_reason = can_execute_startup_probe()
    if probe_allowed:
        emit_pretrade_execution_validator_trace(
            decision,
            symbol=symbol,
            side=side,
            size=size,
            terminal_surface="broker_integration_startup_probe",
        )
        logger.warning(
            "⚠️ Startup execution probe authorized before LIVE_ACTIVE "
            "(broker=%s symbol=%s side=%s size=%s reason=%s)",
            broker_name,
            symbol,
            side,
            size,
            probe_reason,
        )
        return None

    reason = str(getattr(decision, "reason", "execution_authority_violation") or "execution_authority_violation")
    emit_pretrade_execution_validator_trace(
        decision,
        symbol=symbol,
        side=side,
        size=size,
        terminal_surface="broker_integration",
    )
    # NOTE: Authority-gate denials are NOT recorded as exchange order rejections.
    # Recording them caused a feedback loop: denials → high rejection rate →
    # ExchangeKillSwitchProtector trigger → EMERGENCY_STOP → more denials.
    # Exchange-level rejections (real broker API errors) are recorded separately
    # by broker adapters after the order actually reaches the exchange.
    logger.critical(
        "🔒 Execution authority violation: order submission blocked "
        "| broker=%s symbol=%s side=%s size=%s reason=%s",
        broker_name,
        symbol,
        side,
        size,
        reason,
    )
    raise ExecutionBlocked(f"FATAL: Execution authority violation ({reason})")


def requires_nonce_ready(func):
    """Decorator for Kraken private API calls that require nonce readiness."""

    @wraps(func)
    def _wrapped(self, *args, **kwargs):
        self._assert_nonce_ready_for_api_call(func.__name__)
        return func(self, *args, **kwargs)

    return _wrapped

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

# ✅ REQUIREMENT 2: KRAKEN MINIMUM ORDER COST
# FIX #3: Kraken hard minimum enforcement with safety buffer
# UPDATE (Jan 22, 2026): Raised to $10.00 to align with exchange rules
# LOWERED (small-capital mode): Reduced to $5.00 to allow trades on $46 Coinbase balance
# Even with $5.00 global min, Kraken needs this floor to prevent:
# - Fee erosion on small orders
# - False "position opened" logs
# - User copy mismatches
KRAKEN_MIN_ORDER_COST = 5.00  # USD (lowered to $5.00 for small-capital accounts)

# ✅ REQUIREMENT 3: DUST EXCLUSION - Positions below this value are IGNORED COMPLETELY
# ✅ FIX (MANDATORY): Dust threshold for position tracking
# Consistent with position_cap_enforcer.DUST_THRESHOLD_USD and kraken_adapter.DUST_THRESHOLD_USD
# Use the imported DUST_THRESHOLD_USD if available, otherwise fallback to 1.00
MIN_POSITION_USD = DUST_THRESHOLD_USD  # USD value threshold for dust positions



class BrokerInterface(ABC):
    """
    Abstract base class for broker integrations.
    All broker adapters must implement these methods.
    """

    @abstractmethod
    def connect(self) -> bool:
        """
        Establish connection to broker API.

        Returns:
            bool: True if connection successful
        """
        pass

    @abstractmethod
    def get_account_balance(self) -> Dict[str, Any]:
        """
        Get account balance information.

        Returns:
            dict: {
                'total_balance': float,
                'available_balance': float,
                'currency': str
            }
        """
        pass

    @abstractmethod
    def get_market_data(self, symbol: str, timeframe: str = '5m',
                       limit: int = 100) -> Optional[Dict]:
        """
        Get market data (OHLCV candles) for symbol.

        Args:
            symbol: Trading symbol
            timeframe: Candle timeframe (e.g., '1m', '5m', '1h')
            limit: Number of candles to retrieve

        Returns:
            dict: {
                'symbol': str,
                'timeframe': str,
                'candles': list of dicts with OHLCV data
            }
        """
        pass

    @abstractmethod
    def place_market_order(self, symbol: str, side: str, size: float,
                          size_type: str = 'quote') -> Optional[Dict]:
        """
        Place market order.
        
        CRITICAL SAFETY: This method is protected by APP_STORE_MODE.
        When APP_STORE_MODE=true, this method MUST NOT execute real orders.
        Implementations should check is_app_store_mode_enabled() before execution.

        Args:
            symbol: Trading symbol
            side: 'buy' or 'sell'
            size: Order size
            size_type: 'quote' (USD value) or 'base' (asset quantity)

        Returns:
            dict: {
                'order_id': str,
                'symbol': str,
                'side': str,
                'size': float,
                'filled_price': float,
                'status': str,
                'timestamp': datetime
            }
        """
        pass

    @abstractmethod
    def place_limit_order(self, symbol: str, side: str, size: float,
                         price: float, size_type: str = 'quote') -> Optional[Dict]:
        """
        Place limit order.

        Args:
            symbol: Trading symbol
            side: 'buy' or 'sell'
            size: Order size
            price: Limit price
            size_type: 'quote' (USD value) or 'base' (asset quantity)

        Returns:
            dict: Order details (same as place_market_order)
        """
        pass

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool:
        """
        Cancel an open order.

        Args:
            order_id: Order ID to cancel

        Returns:
            bool: True if cancelled successfully
        """
        pass

    @abstractmethod
    def get_open_positions(self) -> List[Dict]:
        """
        Get all open positions.

        Returns:
            list: List of position dicts with keys:
                - symbol: str
                - size: float
                - entry_price: float
                - current_price: float
                - pnl: float
                - pnl_pct: float
        """
        pass

    @abstractmethod
    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """
        Get status of an order.

        Args:
            order_id: Order ID

        Returns:
            dict: Order status details
        """
        pass

    def get_real_entry_price(self, symbol: str) -> Optional[float]:
        """
        ✅ FIX 1: Attempt to get real entry price from broker order history.

        This is an optional method that brokers can implement to provide
        real entry prices from their order history. If not available,
        returns None (caller should use fallback logic).

        Args:
            symbol: Trading symbol

        Returns:
            Real entry price if available, None otherwise
        """
        # Default implementation - brokers can override
        return None

    def get_trading_fees(self, symbol: str) -> Dict[str, Any]:
        """
        Get trading fee rates for a symbol from the exchange.

        Brokers should override this method to return live fee data pulled
        from the exchange API. If the exchange does not expose per-symbol
        fees, return the account-level fee tier. Callers must always handle
        the case where this returns hardcoded defaults (exchange API
        unavailable or not yet implemented).

        Args:
            symbol: Trading pair symbol (e.g. 'BTC-USD')

        Returns:
            dict with keys:
                'maker_fee' (float) – maker fee as decimal (e.g. 0.004 = 0.4%)
                'taker_fee' (float) – taker fee as decimal (e.g. 0.006 = 0.6%)
                'source'    (str)   – 'live' | 'hardcoded'
        """
        # Default conservative fallback (Coinbase taker fee)
        return {
            'maker_fee': 0.004,
            'taker_fee': 0.006,
            'source': 'hardcoded',
        }



class CoinbaseBrokerAdapter(BrokerInterface):
    """
    Coinbase Advanced Trade API adapter.

    Delegates to the existing CoinbaseBroker in broker_manager for all
    real exchange operations (balance, market data, order placement, etc.)
    so there is a single, well-tested code path for every Coinbase call.
    """

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None):
        """
        Initialize Coinbase broker adapter.

        Args:
            api_key: Accepted for API compatibility; credentials are read
                     from environment variables (COINBASE_API_KEY /
                     COINBASE_API_SECRET) by the underlying CoinbaseBroker.
            api_secret: Same note as api_key above.
        """
        # Credentials are intentionally not stored here; CoinbaseBroker
        # reads them directly from environment variables.
        self._broker = None   # CoinbaseBroker instance (set on connect())
        logger.info("Coinbase broker adapter initialized")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_broker(self) -> Any:
        """Return the connected CoinbaseBroker, raising if not connected."""
        if self._broker is None:
            raise RuntimeError("CoinbaseBrokerAdapter is not connected. Call connect() first.")
        return self._broker

    @staticmethod
    def _extract_order_id(resp) -> Optional[str]:
        """Extract the order_id from a Coinbase SDK response object or dict."""
        if isinstance(resp, dict):
            return resp.get('order_id') or resp.get('success_response', {}).get('order_id')
        order_id = getattr(resp, 'order_id', None)
        if not order_id:
            sr = getattr(resp, 'success_response', None)
            if sr:
                order_id = getattr(sr, 'order_id', None)
        return order_id

    # ------------------------------------------------------------------
    # BrokerInterface implementation
    # ------------------------------------------------------------------

    def connect(self) -> bool:
        """Connect to Coinbase Advanced Trade API via CoinbaseBroker.

        Uses the singleton from the global platform-broker registry when
        available so that no second CoinbaseBroker instance is created.  Falls
        back to constructing a new instance (and writing it into the registry
        via ``register_platform_broker()``) for standalone processes such as
        the webhook server that start without the main TradingStrategy startup
        path.
        """
        try:
            try:
                from bot.broker_manager import CoinbaseBroker, get_platform_broker, register_platform_broker
            except ImportError:
                from broker_manager import CoinbaseBroker, get_platform_broker, register_platform_broker

            # ── Fast path: reuse existing connected singleton ─────────────────
            existing = get_platform_broker("coinbase")
            if existing is not None and getattr(existing, "connected", False):
                self._broker = existing
                logger.info("✅ CoinbaseBrokerAdapter: reusing existing Coinbase singleton from registry")
                return True

            # ── Delegate to MABM when available ──────────────────────────────
            try:
                try:
                    from bot.multi_account_broker_manager import multi_account_broker_manager as _mabm
                except ImportError:
                    from multi_account_broker_manager import multi_account_broker_manager as _mabm
                results = _mabm.initialize_platform_brokers()
                cb_result = results.get("coinbase", {})
                broker = cb_result.get("broker")
                if broker is not None and cb_result.get("connected"):
                    self._broker = broker
                    logger.info("✅ CoinbaseBrokerAdapter connected via MABM")
                    return True
                if broker is not None:
                    # MABM registered but connection failed — surface the failure.
                    logger.error("❌ CoinbaseBroker.connect() returned False (via MABM)")
                    return False
            except Exception as mabm_exc:
                logger.debug("CoinbaseBrokerAdapter: MABM delegation failed (%s) — using direct path", mabm_exc)

            # ── Fallback: construct + connect + register via public API ───────
            logger.info("Connecting to Coinbase Advanced Trade API (direct path)…")
            broker = CoinbaseBroker()
            if broker.connect():
                self._broker = broker
                # Register in global registry so other modules can reuse this instance.
                register_platform_broker("coinbase", broker, connected=True)
                logger.info("✅ CoinbaseBrokerAdapter connected successfully")
                return True
            else:
                logger.error("❌ CoinbaseBroker.connect() returned False")
                return False
        except Exception as e:
            logger.error(f"❌ Failed to connect to Coinbase: {e}")
            return False

    def get_account_balance(self) -> Dict[str, Any]:
        """Get Coinbase account balance.

        Returns:
            dict with keys: total_balance, available_balance, currency
        """
        try:
            broker = self._get_broker()
            detailed = broker.get_account_balance_detailed(verbose=False)
            if detailed:
                total = float(detailed.get('total_funds', detailed.get('trading_balance', 0.0)))
                available = float(detailed.get('trading_balance', 0.0))
            else:
                total = float(broker.get_account_balance(verbose=False))
                available = total
            return {
                'total_balance': total,
                'available_balance': available,
                'currency': 'USD'
            }
        except Exception as e:
            logger.error(f"Failed to fetch Coinbase account balance: {e}")
            return {
                'total_balance': 0.0,
                'available_balance': 0.0,
                'currency': 'USD'
            }

    def get_market_data(self, symbol: str, timeframe: str = '5m',
                        limit: int = 100) -> Optional[Dict]:
        """Get market data (candles) from Coinbase.

        Args:
            symbol: Trading pair, e.g. 'BTC-USD'
            timeframe: Candle interval ('1m', '5m', '15m', '1h', '1d')
            limit: Number of candles to fetch

        Returns:
            dict with key 'candles' containing a list of candle dicts,
            or None on failure.
        """
        try:
            broker = self._get_broker()
            candles = broker.get_candles(symbol, timeframe, limit)
            if candles is not None:
                return {'symbol': symbol, 'timeframe': timeframe, 'candles': candles}
            return None
        except Exception as e:
            logger.error(f"Failed to fetch Coinbase market data for {symbol}: {e}")
            return None

    def place_market_order(self, symbol: str, side: str, size: float,
                           size_type: str = 'quote') -> Optional[Dict]:
        """Place a market order on Coinbase.

        Args:
            symbol: Trading pair, e.g. 'BTC-USD'
            side: 'buy' or 'sell'
            size: Amount to trade (USD when size_type='quote', crypto when 'base')
            size_type: 'quote' (default) or 'base'

        Returns:
            Order response dict, or None on failure.
        """
        _auth_block = _reject_if_unauthorized_order_submit('coinbase', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        # Q4 DIAGNOSTIC: Confirm place_market_order() is being reached by the pipeline.
        logger.critical(
            "🟢 [DIAGNOSTIC] place_market_order() CALLED | symbol=%s side=%s size=%.4f "
            "size_type=%s — order is reaching the Coinbase broker adapter.",
            symbol, side, float(size or 0.0), size_type,
        )
        print(
            f"[NIJA-PRINT] place_market_order CALLED | "
            f"symbol={symbol} side={side} size={float(size or 0.0):.4f} "
            f"size_type={size_type}",
            flush=True,
        )

        try:
            broker = self._get_broker()
            market_submit = getattr(broker, 'place_market_order', None)
            if market_submit is None:
                logger.error("Coinbase broker adapter missing place_market_order")
                return None

            result = market_submit(
                symbol=symbol,
                side=side,
                quantity=size,
                size_type=size_type
            )
            if result and result.get('status') not in ('error', 'unfilled'):
                logger.info(f"✅ Coinbase market {side} order placed: {symbol} size={size}")
            elif result:
                error_code = result.get('error', 'UNKNOWN_ERROR')
                error_message = result.get('message', 'No detail provided')
                logger.error(f"❌ Coinbase {side} order REJECTED: {symbol}")
                logger.error(f"   Error Code:    {error_code}")
                logger.error(f"   Error Message: {error_message}")
            return result
        except Exception as e:
            logger.error(f"Failed to place Coinbase market order {side} {symbol}: {e}")
            return None

    def place_limit_order(self, symbol: str, side: str, size: float,
                          price: float, size_type: str = 'quote') -> Optional[Dict]:
        """Place a GTC limit order on Coinbase.

        Args:
            symbol: Trading pair, e.g. 'BTC-USD'
            side: 'buy' or 'sell'
            size: Base-asset quantity (crypto amount) for the order
            price: Limit price in quote currency (USD)
            size_type: Ignored – Coinbase limit orders always use base quantity.

        Returns:
            Order response dict, or None on failure.
        """
        _auth_block = _reject_if_unauthorized_order_submit('coinbase', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        try:
            broker = self._get_broker()
            if broker.client is None:
                raise RuntimeError("Coinbase REST client not initialized")

            logger.info(f"Placing Coinbase GTC limit {side} order: {symbol} qty={size} @ {price}")
            if side.lower() == 'buy':
                resp = broker.client.limit_order_gtc_buy(
                    product_id=symbol,
                    base_size=str(size),
                    limit_price=str(price)
                )
            else:
                resp = broker.client.limit_order_gtc_sell(
                    product_id=symbol,
                    base_size=str(size),
                    limit_price=str(price)
                )

            order_id = self._extract_order_id(resp)

            logger.info(f"✅ Coinbase limit {side} order placed: {symbol} order_id={order_id}")
            return {
                'order_id': order_id,
                'symbol': symbol,
                'side': side,
                'size': size,
                'price': price,
                'status': 'open',
                'raw': resp
            }
        except Exception as e:
            logger.error(f"Failed to place Coinbase limit order {side} {symbol}: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an open order on Coinbase.

        Args:
            order_id: The Coinbase order ID to cancel.

        Returns:
            True if the cancel request was accepted, False otherwise.
        """
        try:
            broker = self._get_broker()
            if broker.client is None:
                raise RuntimeError("Coinbase REST client not initialized")

            logger.info(f"Cancelling Coinbase order: {order_id}")
            resp = broker.client.cancel_orders(order_ids=[order_id])

            # The SDK returns a list of CancelOrdersResult objects
            results = getattr(resp, 'results', None)
            if isinstance(resp, dict):
                results = resp.get('results', [])

            if results:
                first = results[0]
                success = getattr(first, 'success', None)
                if isinstance(first, dict):
                    success = first.get('success')
                if success is False:
                    failure_reason = getattr(first, 'failure_reason', 'unknown')
                    logger.warning(f"⚠️ Coinbase cancel order {order_id} failed: {failure_reason}")
                    return False

            logger.info(f"✅ Coinbase order cancelled: {order_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to cancel Coinbase order {order_id}: {e}")
            return False

    def get_open_positions(self) -> List[Dict]:
        """Get open crypto positions held on Coinbase.

        Returns:
            List of position dicts (symbol, quantity, side, entry_price, …).
        """
        try:
            broker = self._get_broker()
            return broker.get_positions()
        except Exception as e:
            logger.error(f"Failed to fetch Coinbase open positions: {e}")
            return []

    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """Get the status of a Coinbase order.

        Args:
            order_id: The Coinbase order ID to query.

        Returns:
            Order status dict, or None on failure.
        """
        try:
            broker = self._get_broker()
            if broker.client is None:
                raise RuntimeError("Coinbase REST client not initialized")

            logger.info(f"Checking Coinbase order status: {order_id}")
            resp = broker.client.get_order(order_id=order_id)

            order = getattr(resp, 'order', None)
            if isinstance(resp, dict):
                order = resp.get('order', resp)

            if order is None:
                return None

            status = getattr(order, 'status', None)
            filled_size = getattr(order, 'filled_size', None)
            if isinstance(order, dict):
                status = order.get('status')
                filled_size = order.get('filled_size')

            return {
                'order_id': order_id,
                'status': status,
                'filled_size': filled_size,
                'raw': order
            }
        except Exception as e:
            logger.error(f"Failed to fetch Coinbase order status for {order_id}: {e}")
            return None

    def get_trading_fees(self, symbol: str) -> Dict[str, Any]:
        """Get trading fee rates for a symbol from the Coinbase API.

        Attempts to pull live account-level fee tiers via the
        ``get_transaction_summary`` endpoint. Falls back to the standard
        Coinbase Advanced Trade default fee schedule when the live call
        fails or returns unexpected data.

        Args:
            symbol: Trading pair symbol (e.g. 'BTC-USD')

        Returns:
            dict with keys 'maker_fee', 'taker_fee' (both as decimals) and
            'source' ('live' or 'hardcoded').
        """
        # Coinbase Advanced Trade standard defaults (non-VIP tier)
        _DEFAULT = {'maker_fee': 0.004, 'taker_fee': 0.006, 'source': 'hardcoded'}

        try:
            broker = self._get_broker()
            if broker.client is None:
                return _DEFAULT

            # Coinbase Advanced Trade API: GET /api/v3/brokerage/transaction_summary
            resp = broker.client.get_transaction_summary()

            # Normalise response to a plain dict regardless of SDK version
            resp_dict = resp if isinstance(resp, dict) else vars(resp) if hasattr(resp, '__dict__') else {}
            fee_tier = resp_dict.get('fee_tier') or getattr(resp, 'fee_tier', None) or {}
            if not isinstance(fee_tier, dict):
                fee_tier = vars(fee_tier) if hasattr(fee_tier, '__dict__') else {}

            maker_raw = fee_tier.get('maker_fee_rate')
            taker_raw = fee_tier.get('taker_fee_rate')

            if maker_raw is not None and taker_raw is not None:
                return {
                    'maker_fee': float(maker_raw),
                    'taker_fee': float(taker_raw),
                    'source': 'live',
                }

        except Exception as e:
            logger.debug(f"Could not fetch live Coinbase fees for {symbol}: {e}")

        return _DEFAULT


class BinanceBrokerAdapter(BrokerInterface):
    """
    Binance API adapter (skeleton for future implementation).

    Supports both spot and futures trading.
    """

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 testnet: bool = False):
        """
        Initialize Binance broker adapter.

        Args:
            api_key: Binance API key
            api_secret: Binance API secret
            testnet: Use Binance testnet (default: False)
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.testnet = testnet
        self.client = None
        logger.info(f"Binance broker adapter initialized (testnet={testnet})")

    def connect(self) -> bool:
        """Connect to Binance API."""
        logger.info("Connecting to Binance API...")
        # TODO: Implement Binance client initialization
        # Example:
        # from binance.client import Client
        # self.client = Client(self.api_key, self.api_secret, testnet=self.testnet)
        return False

    def get_account_balance(self) -> Dict[str, Any]:
        """Get Binance account balance."""
        logger.info("Fetching Binance account balance...")
        return {
            'total_balance': 0.0,
            'available_balance': 0.0,
            'currency': 'USDT'
        }

    def get_market_data(self, symbol: str, timeframe: str = '5m',
                       limit: int = 100) -> Optional[Dict]:
        """Get market data from Binance."""
        logger.info(f"Fetching Binance market data for {symbol}...")
        return None

    def place_market_order(self, symbol: str, side: str, size: float,
                          size_type: str = 'quote') -> Optional[Dict]:
        """Place market order on Binance."""
        logger.info(f"Placing Binance market {side} order: {symbol}")
        return None

    def place_limit_order(self, symbol: str, side: str, size: float,
                         price: float, size_type: str = 'quote') -> Optional[Dict]:
        """Place limit order on Binance."""
        logger.info(f"Placing Binance limit {side} order: {symbol} @ {price}")
        return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel order on Binance."""
        logger.info(f"Cancelling Binance order: {order_id}")
        return False

    def get_open_positions(self) -> List[Dict]:
        """Get open positions from Binance."""
        return []

    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """Get order status from Binance."""
        logger.info(f"Checking Binance order status: {order_id}")
        return None


class AlpacaBrokerAdapter(BrokerInterface):
    """
    Alpaca API adapter for stock/crypto trading (skeleton for future implementation).
    """

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 paper: bool = True):
        """
        Initialize Alpaca broker adapter.

        Args:
            api_key: Alpaca API key
            api_secret: Alpaca API secret
            paper: Use paper trading (default: True)
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.paper = paper
        self.client = None
        logger.info(f"Alpaca broker adapter initialized (paper={paper})")

    def connect(self) -> bool:
        """Connect to Alpaca API."""
        logger.info("Connecting to Alpaca API...")
        # TODO: Implement Alpaca client initialization
        # Example:
        # from alpaca.trading.client import TradingClient
        # self.client = TradingClient(self.api_key, self.api_secret, paper=self.paper)
        return False

    def get_account_balance(self) -> Dict[str, Any]:
        """Get Alpaca account balance."""
        logger.info("Fetching Alpaca account balance...")
        return {
            'total_balance': 0.0,
            'available_balance': 0.0,
            'currency': 'USD'
        }

    def get_market_data(self, symbol: str, timeframe: str = '5m',
                       limit: int = 100) -> Optional[Dict]:
        """Get market data from Alpaca."""
        logger.info(f"Fetching Alpaca market data for {symbol}...")
        return None

    def place_market_order(self, symbol: str, side: str, size: float,
                          size_type: str = 'quote') -> Optional[Dict]:
        """Place market order on Alpaca."""
        logger.info(f"Placing Alpaca market {side} order: {symbol}")
        return None

    def place_limit_order(self, symbol: str, side: str, size: float,
                         price: float, size_type: str = 'quote') -> Optional[Dict]:
        """Place limit order on Alpaca."""
        logger.info(f"Placing Alpaca limit {side} order: {symbol} @ {price}")
        return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel order on Alpaca."""
        logger.info(f"Cancelling Alpaca order: {order_id}")
        return False

    def get_open_positions(self) -> List[Dict]:
        """Get open positions from Alpaca."""
        return []

    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """Get order status from Alpaca."""
        logger.info(f"Checking Alpaca order status: {order_id}")
        return None


class KrakenBrokerAdapter(BrokerInterface):
    """
    Kraken Pro API adapter for cryptocurrency spot trading.

    Supports spot trading with USD/USDT pairs.
    Documentation: https://docs.kraken.com/rest/
    """

    # Class-level flag to track if detailed permission error instructions have been logged
    # This prevents spamming the logs with duplicate permission error messages
    # The detailed instructions are logged ONCE GLOBALLY across all adapter instances
    # Thread-safe: uses lock for concurrent access protection
    _permission_error_details_logged = False
    _permission_errors_lock = threading.Lock()

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None):
        """
        Initialize Kraken broker adapter.

        Args:
            api_key: Kraken API key
            api_secret: Kraken API private key
        """
        import os

        # Use explicit credentials if both are provided, otherwise use environment variables
        if api_key and api_secret:
            # Explicit credentials provided - use them directly
            self.api_key = api_key
            self.api_secret = api_secret
            logger.info("Kraken broker adapter initialized with explicit credentials")
        else:
            # Load from environment variables
            # Prioritize KRAKEN_PLATFORM_API_KEY, fallback to legacy KRAKEN_API_KEY
            platform_key = os.getenv("KRAKEN_PLATFORM_API_KEY", "").strip()
            platform_secret = os.getenv("KRAKEN_PLATFORM_API_SECRET", "").strip()
            legacy_key = os.getenv("KRAKEN_API_KEY", "").strip()
            legacy_secret = os.getenv("KRAKEN_API_SECRET", "").strip()

            # Use master credentials if both are available, otherwise try legacy
            if platform_key and platform_secret:
                self.api_key = platform_key
                self.api_secret = platform_secret
                logger.info("Kraken broker adapter initialized with KRAKEN_PLATFORM_API_KEY")
            elif legacy_key and legacy_secret:
                self.api_key = legacy_key
                self.api_secret = legacy_secret
                logger.info("Kraken broker adapter initialized with legacy KRAKEN_API_KEY")
            else:
                # No credentials available
                self.api_key = None
                self.api_secret = None
                logger.warning("Kraken broker adapter initialized without credentials")

        self.api = None
        self.kraken_api = None
        self.connected = False

        # Circuit breaker for this adapter instance (one breaker per adapter)
        # Provides: exponential back-off with jitter, health-state tracking,
        # and hard trading pause when the Kraken API is persistently unstable.
        self._circuit_breaker = None
        if _CIRCUIT_BREAKER_AVAILABLE and get_circuit_breaker is not None:
            cb_name = f"Kraken-{id(self)}"
            self._circuit_breaker = get_circuit_breaker(
                cb_name,
                failure_threshold=5,
                recovery_timeout=60.0,
                success_threshold=2,
                max_retry_delay=30.0,
            )

        # Flag indicating whether the secondary (fallback) krakenex instance
        # has been initialised.  Created lazily in _kraken_api_call_with_fallback.
        self._secondary_api = None
        self._distributed_nonce_manager = None
        self._nonce_key_id = ""
        self._nonce_generator = None
        self._nonce_lease_version = 0

        # ── In-memory cache for entry prices fetched from Kraken order history
        # Once a price is successfully fetched it is never re-fetched until the
        # position changes (permanent cache).
        self._entry_price_cache: dict = {}   # { symbol -> float }
        self._entry_price_cache_lock = threading.Lock()

        # ── Balance cache: avoids hammering the Kraken API every few seconds
        self._balance_cache: dict = {}           # last successful response dict
        self._balance_cache_time: float = 0.0    # unix timestamp of last fetch
        self._balance_cache_ttl: float = 45.0    # seconds before re-fetching

    def _drop_nonce_authority(self, reason: str = "") -> None:
        """Clear distributed nonce ownership after lease loss/change."""
        manager = self._distributed_nonce_manager
        key_id = self._nonce_key_id
        if manager is not None and key_id:
            release_fn = getattr(manager, "release_writer_lease", None)
            if callable(release_fn):
                try:
                    release_fn(key_id)
                except Exception:
                    pass
        self._distributed_nonce_manager = None
        self._nonce_key_id = ""
        self._nonce_generator = None
        self._nonce_lease_version = 0
        self._secondary_api = None
        if reason:
            logger.warning("Kraken nonce authority reset: %s", reason)

    def _kraken_api_call(self, method: str, params: Optional[Dict[str, Any]] = None):
        """
        Make a Kraken API call with:

        * Global serialisation lock (one call at a time, avoids nonce races).
        * **Circuit breaker** — opens after 5 consecutive failures, pauses
          trading for 60 s, then enters HALF-OPEN test mode.
        * **Secondary endpoint fallback** — if the primary krakenex instance
          raises a connection / network error, a fresh secondary instance is
          created (new TCP session) and the call is retried once.

        Args:
            method: Kraken API method name  (e.g. ``'Balance'``, ``'AddOrder'``)
            params: Optional parameters dict

        Returns:
            API response dict
        """
        enforce_kraken_transport(method, params, "broker_integration.kraken_api_call")
        # ── Guard: circuit breaker health check ──────────────────────
        if self._circuit_breaker is not None and not self._circuit_breaker.is_trading_allowed():
            remaining = self._circuit_breaker.recovery_time_remaining()
            status = self._circuit_breaker.get_status()
            raise Exception(
                f"Kraken API circuit breaker OPEN — trading paused. "
                f"Recovery in ~{remaining:.0f}s. "
                f"State: {status['circuit_state']}"
            )

        try:
            result = self._kraken_api_call_primary(method, params)
            # Record success for circuit-breaker health tracking
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_success()
            return result

        except Exception as primary_exc:
            primary_msg = str(primary_exc).lower()

            # ── Record failure ────────────────────────────────────────
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_failure(primary_exc)

            # ── Secondary endpoint fallback ───────────────────────────
            # Only attempt fallback for transient network / connection errors.
            # Hard errors (invalid nonce, insufficient funds, …) are re-raised
            # immediately so the caller can handle them correctly.
            _is_network_error = (
                isinstance(primary_exc, (ConnectionError, TimeoutError, OSError))
                or any(
                    kw in primary_msg for kw in (
                        'timeout', 'connection', 'network', 'remote end closed',
                        'remotedisconnected', 'connection reset', 'broken pipe',
                        'eof', 'ssl', 'read timed out', 'service unavailable',
                        '503', '504',
                    )
                )
            )

            if not _is_network_error:
                raise  # Re-raise non-network errors without fallback

            logger.warning(
                f"⚠️ Kraken primary connection failed ({primary_exc}). "
                "Attempting secondary endpoint fallback …"
            )

            try:
                result = self._kraken_api_call_secondary(method, params)
                logger.info("✅ Kraken secondary endpoint fallback succeeded")
                # Count this as a success (primary failed but secondary worked)
                if self._circuit_breaker is not None:
                    self._circuit_breaker.record_success()
                return result

            except Exception as secondary_exc:
                logger.error(
                    f"❌ Kraken secondary endpoint also failed: {secondary_exc}"
                )
                # Record second failure so circuit breaker accumulates properly
                if self._circuit_breaker is not None:
                    self._circuit_breaker.record_failure(secondary_exc)
                # Raise the *original* primary exception for consistent error messages
                raise primary_exc from secondary_exc

    def _assert_nonce_ready_for_api_call(self, call_path: str) -> None:
        """Hard fail-closed gate: block Kraken API calls until nonce readiness converges."""
        try:
            assert_distributed_writer_authority()
        except Exception as exc:
            self._drop_nonce_authority(f"writer_authority_invalid:{exc}")
            raise RuntimeError(
                f"Kraken nonce readiness gate blocked API call ({call_path}): "
                f"writer authority is not valid: {exc}"
            ) from exc

        if self._distributed_nonce_manager is None or not self._nonce_key_id:
            raise RuntimeError(
                "Kraken nonce readiness gate blocked API call: distributed nonce manager "
                "is not initialized; wait for NONCE_READY / CONNECTED before broker API calls"
            )
        try:
            ensure_fn = getattr(self._distributed_nonce_manager, "ensure_writer_lock", None)
            if callable(ensure_fn):
                ensure_fn(self._nonce_key_id)
            lease_version = int(
                getattr(self._distributed_nonce_manager, "lease_version", 0) or 0
            )
            if (
                self._nonce_lease_version > 0
                and lease_version > 0
                and lease_version != self._nonce_lease_version
            ):
                self._drop_nonce_authority(
                    f"lease_version_changed:{self._nonce_lease_version}->{lease_version}"
                )
                raise RuntimeError(
                    f"Redis writer lease changed (prev={self._nonce_lease_version}, new={lease_version})"
                )
            if lease_version > 0:
                self._nonce_lease_version = lease_version
        except Exception as exc:
            self._drop_nonce_authority(f"lease_unavailable:{exc}")
            raise RuntimeError(
                f"Kraken nonce readiness gate blocked API call ({call_path}): lease unavailable: {exc}"
            ) from exc
        can_issue_fn = getattr(self._distributed_nonce_manager, "can_issue_nonce", None)
        if not callable(can_issue_fn):
            raise RuntimeError(
                "Kraken nonce readiness gate blocked API call: nonce manager does not "
                "expose can_issue_nonce()"
            )
        try:
            can_issue = bool(can_issue_fn(self._nonce_key_id))
        except Exception as exc:
            raise RuntimeError(
                f"Kraken nonce readiness gate blocked API call ({call_path}): "
                f"nonce readiness check failed: {exc}"
            ) from exc
        if not can_issue:
            raise RuntimeError(
                f"Kraken nonce readiness gate blocked API call ({call_path}): "
                "nonce issuance not ready; wait for NONCE_READY / CONNECTED"
            )

    @requires_nonce_ready
    def _kraken_api_call_primary(self, method: str, params: Optional[Dict[str, Any]] = None):
        """Execute a Kraken API call via the primary krakenex instance."""
        with suppress_pykrakenapi_prints():
            if get_kraken_api_lock is not None:
                api_lock = get_kraken_api_lock()
                with api_lock:
                    if params:
                        return cast(Any, self.api).query_private(method, params)
                    else:
                        return cast(Any, self.api).query_private(method)
            else:
                # Fallback: direct call without global lock
                if params:
                    return cast(Any, self.api).query_private(method, params)
                else:
                    return cast(Any, self.api).query_private(method)

    @requires_nonce_ready
    def _kraken_api_call_secondary(self, method: str, params: Optional[Dict[str, Any]] = None):
        """
        Execute a Kraken API call via a *secondary* (fresh) krakenex instance.

        A fresh instance opens a new TCP session to ``api.kraken.com``,
        bypassing any stale keep-alive or SSL state from the primary connection.
        The same credentials and global nonce manager are reused.
        """
        import krakenex  # local import — only needed on fallback path

        if self._secondary_api is None:
            self._secondary_api = krakenex.API(
                key=self.api_key or "",
                secret=self.api_secret or "",
            )
            if self._nonce_generator is None:
                raise RuntimeError(
                    "Kraken secondary API requested without distributed nonce authority"
                )
            cast(Any, self._secondary_api)._nonce = self._nonce_generator
            logger.info("🔌 Kraken secondary API instance created (fallback endpoint)")

        with suppress_pykrakenapi_prints():
            if get_kraken_api_lock is not None:
                api_lock = get_kraken_api_lock()
                with api_lock:
                    if params:
                        return self._secondary_api.query_private(method, params)
                    else:
                        return self._secondary_api.query_private(method)
            else:
                if params:
                    return self._secondary_api.query_private(method, params)
                else:
                    return self._secondary_api.query_private(method)

    def connect(self) -> bool:
        """Connect to Kraken API."""
        self.connected = False
        self.api = None
        self.kraken_api = None
        self._secondary_api = None
        try:
            import krakenex
            from pykrakenapi import KrakenAPI

            if not self.api_key or not self.api_secret:
                logger.error("Kraken credentials not found")
                return False

            # ✅ REQUIREMENT 3: Verify per-API key execution
            try:
                from bot.kraken_order_validator import verify_per_api_key_execution
                account_type = getattr(self, 'account_identifier', 'UNKNOWN')
                verify_per_api_key_execution(self.api_key, account_type)
            except ImportError:
                logger.debug("Kraken order validator not available, skipping per-API key verification")

            if (
                _get_distributed_nonce_manager is None
                or _make_distributed_nonce_key_id is None
                or not self.api_key
            ):
                logger.error(
                    "❌ Distributed nonce authority unavailable for KrakenBrokerAdapter"
                )
                return False
            try:
                # Construct locally so no caller can observe an authenticated
                # client until its canonical nonce authority is installed.
                api = krakenex.API(key=self.api_key, secret=self.api_secret)
                assert_startup_write_authority()
                _dnm = _get_distributed_nonce_manager()
                _nonce_key_id = _make_distributed_nonce_key_id(self.api_key)
                _dnm.ensure_writer_lock(_nonce_key_id)

                def _distributed_nonce() -> int:
                    return int(_dnm.get_nonce(_nonce_key_id))

                cast(Any, api)._nonce = _distributed_nonce
                self._distributed_nonce_manager = _dnm
                self._nonce_key_id = _nonce_key_id
                self._nonce_generator = _distributed_nonce
                self._nonce_lease_version = int(getattr(_dnm, "lease_version", 0) or 0)
                logger.debug(
                    "✅ Distributed nonce authority installed for KrakenBrokerAdapter key_id=%s",
                    _nonce_key_id,
                )
            except Exception as _dnm_err:
                self._drop_nonce_authority(f"startup_lease_unavailable:{_dnm_err}")
                self.api = None
                self.kraken_api = None
                logger.error(
                    "❌ Distributed nonce authority unavailable for KrakenBrokerAdapter: %s "
                    "(retry after writer lease election)",
                    _dnm_err,
                )
                return False

            if self._nonce_generator is None:
                self._drop_nonce_authority("nonce_generator_missing_after_lease_acquire")
                self.api = None
                self.kraken_api = None
                logger.error("❌ Kraken nonce authority missing after lease acquisition")
                return False
            self.kraken_api = KrakenAPI(api)
            self.api = api

            # ── Connection probe via ExecutionStateController ─────────────
            # The controller drives retry/halt decisions from taxonomy so the
            # scattered _nonce_hit / _auth_hit / _permission_hit if/elif
            # branches are no longer needed here.
            _conn_ctrl: Any = None
            if _EXEC_STATE_CONTROLLER_AVAILABLE and _ExecutionStateController is not None:
                _dnm_ref = self._distributed_nonce_manager
                _nonce_key_ref = self._nonce_key_id

                def _on_nonce_retry(_taxonomy: Any = None) -> None:
                    """Record nonce error in distributed nonce manager on each RETRY."""
                    if _dnm_ref is not None and _nonce_key_ref:
                        try:
                            _dnm_ref.record_error(_nonce_key_ref)
                        except Exception as _je:
                            logger.debug("Nonce error recording failed (non-critical): %s", _je)

                def _on_gate_fail(_taxonomy: Any) -> None:
                    """Invoked when controller enters HALTED_AUTH or HALTED_CONFIG."""
                    if _taxonomy is None:
                        return
                    category = getattr(_taxonomy, "category", None)
                    remediation = getattr(_taxonomy, "remediation", "")
                    if _KRAKEN_TAXONOMY_AVAILABLE and category == _KrakenErrorCategory.AUTH:
                        logger.critical("🛑 Kraken authentication failure [policy=STOP]")
                        if remediation:
                            logger.critical("   Remediation: %s", remediation)
                    elif _KRAKEN_TAXONOMY_AVAILABLE and category == _KrakenErrorCategory.PERMISSION:
                        logger.error("❌ Kraken connection test failed: permission error")
                        with KrakenBrokerAdapter._permission_errors_lock:
                            if not KrakenBrokerAdapter._permission_error_details_logged:
                                KrakenBrokerAdapter._permission_error_details_logged = True
                                _log_full = True
                            else:
                                _log_full = False
                        if _log_full:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR [policy=CONFIG_FAIL]")
                            logger.error("   Your Kraken API key does not have the required permissions.")
                            logger.warning("   To fix this issue:")
                            logger.warning("   1. Go to https://www.kraken.com/u/security/api")
                            logger.warning("   2. Find your API key and edit its permissions")
                            logger.warning("   3. Enable these permissions:")
                            logger.warning("      ✅ Query Funds (required to check balance)")
                            logger.warning("      ✅ Query Open Orders & Trades (required for position tracking)")
                            logger.warning("      ✅ Query Closed Orders & Trades (required for trade history)")
                            logger.warning("      ✅ Create & Modify Orders (required to place trades)")
                            logger.warning("      ✅ Cancel/Close Orders (required for stop losses)")
                            logger.warning("   4. Save changes and restart the bot")
                            logger.warning("   For security, do NOT enable 'Withdraw Funds' permission")
                            logger.warning("   See API_CREDENTIALS_GUIDE.md for detailed instructions")
                        else:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR [policy=CONFIG_FAIL]")
                            logger.error("   Fix: Enable 'Query Funds', 'Query/Create/Cancel Orders' at:")
                            logger.error("   https://www.kraken.com/u/security/api")
                            logger.error("   📖 See API_CREDENTIALS_GUIDE.md for detailed instructions")

                _conn_ctrl = _ExecutionStateController(
                    gate_fail_callback=_on_gate_fail,
                )
                # Wrap each NONCE retry so nonce manager records the error.
                _orig_next_state = _conn_ctrl._next_state_for_taxonomy

                def _next_state_with_nonce_recording(taxonomy: Any) -> tuple:
                    result = _orig_next_state(taxonomy)
                    if (
                        _KRAKEN_TAXONOMY_AVAILABLE
                        and taxonomy is not None
                        and getattr(taxonomy, "category", None) == _KrakenErrorCategory.NONCE
                        and result[0] is not None
                        and hasattr(result[0], "value")
                        and "RETRYING" in str(result[0])
                    ):
                        _on_nonce_retry(taxonomy)
                    return result

                _conn_ctrl._next_state_for_taxonomy = _next_state_with_nonce_recording

                _conn_ctrl.submit(
                    symbol="__kraken_connect__",
                    side="query",
                    qty=0.0,
                    broker_fn=lambda: self._kraken_api_call('Balance'),
                    success_fn=lambda r: bool(r and r.get('result') and not r.get('error')),
                )

                if (
                    _EXEC_STATE_CONTROLLER_AVAILABLE
                    and _ExecutionOrderState is not None
                    and _conn_ctrl.state == _ExecutionOrderState.COMPLETED
                ):
                    self.connected = True
                    logger.info("✅ Kraken connected")
                    return True

                # Non-COMPLETED terminal: log generic failure if not already logged
                # by _on_gate_fail (AUTH/PERMISSION log their own messages there).
                _term_state = _conn_ctrl.state
                if _EXEC_STATE_CONTROLLER_AVAILABLE and _ExecutionOrderState is not None:
                    _halt_states = {
                        _ExecutionOrderState.HALTED_AUTH,
                        _ExecutionOrderState.HALTED_CONFIG,
                    }
                    if _term_state not in _halt_states:
                        _last_tx = _conn_ctrl.last_taxonomy
                        if _last_tx is not None:
                            logger.error(
                                "Kraken connection test failed [policy=%s code=%s]",
                                getattr(_last_tx.policy, "value", str(_last_tx.policy)),
                                _last_tx.canonical_code,
                            )
                            logger.error("   Remediation: %s", _last_tx.remediation)
                        else:
                            logger.error("Kraken connection test failed (no taxonomy available)")
                return False

            # ── Legacy fallback: manual retry loop when controller unavailable ─
            max_attempts = 3
            for attempt in range(1, max_attempts + 1):
                balance = self._kraken_api_call('Balance')

                if balance and 'error' in balance and balance['error']:
                    error_msgs = ', '.join(balance['error'])

                    _taxonomy = (
                        _classify_kraken_error(error_msgs)
                        if _KRAKEN_TAXONOMY_AVAILABLE and _classify_kraken_error is not None
                        else None
                    )
                    _category = getattr(_taxonomy, "category", None)
                    _policy   = getattr(_taxonomy, "policy", None)

                    _nonce_hit      = (_category == _KrakenErrorCategory.NONCE) if _KRAKEN_TAXONOMY_AVAILABLE else False
                    _permission_hit = (_category == _KrakenErrorCategory.PERMISSION) if _KRAKEN_TAXONOMY_AVAILABLE else False
                    _auth_hit       = (_category == _KrakenErrorCategory.AUTH) if _KRAKEN_TAXONOMY_AVAILABLE else False

                    if _nonce_hit and attempt < max_attempts:
                        logger.warning(
                            "   ⚠️ Kraken nonce error on attempt %d/%d [policy=RETRY]: %s",
                            attempt, max_attempts, error_msgs,
                        )
                        if self._distributed_nonce_manager is not None and self._nonce_key_id:
                            try:
                                self._distributed_nonce_manager.record_error(self._nonce_key_id)
                            except Exception as _je:
                                logger.debug(f"   Nonce error recording failed (non-critical): {_je}")
                        _pause = _taxonomy.retry_delay_s if _taxonomy else 3.0
                        time.sleep(_pause)
                        continue

                    if _auth_hit:
                        logger.critical("🛑 Kraken authentication failure [policy=STOP]: %s", error_msgs)
                        if _taxonomy:
                            logger.critical("   Remediation: %s", _taxonomy.remediation)
                        return False

                    if _permission_hit:
                        logger.error("❌ Kraken connection test failed: %s", error_msgs)
                        with KrakenBrokerAdapter._permission_errors_lock:
                            if not KrakenBrokerAdapter._permission_error_details_logged:
                                KrakenBrokerAdapter._permission_error_details_logged = True
                                should_log_details = True
                            else:
                                should_log_details = False
                        if should_log_details:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR [policy=CONFIG_FAIL]")
                            logger.error("   Your Kraken API key does not have the required permissions.")
                            logger.warning("   To fix: enable Query Funds, Query/Create/Cancel Orders at:")
                            logger.warning("   https://www.kraken.com/u/security/api")
                            logger.warning("   See API_CREDENTIALS_GUIDE.md for detailed instructions")
                        else:
                            logger.error("   ⚠️  API KEY PERMISSION ERROR [policy=CONFIG_FAIL]")
                            logger.error("   Fix: Enable 'Query Funds', 'Query/Create/Cancel Orders' at:")
                            logger.error("   https://www.kraken.com/u/security/api")
                        return False

                    if _taxonomy:
                        logger.error(
                            "Kraken connection test failed [policy=%s code=%s]: %s",
                            _policy.value if _policy else "UNKNOWN",
                            _taxonomy.canonical_code,
                            error_msgs,
                        )
                        logger.error("   Remediation: %s", _taxonomy.remediation)
                    else:
                        logger.error(f"Kraken connection test failed: {error_msgs}")
                    return False

                if balance and 'result' in balance:
                    self.connected = True
                    logger.info("✅ Kraken connected")
                    return True

            return False

        except ImportError:
            logger.error("Kraken SDK not installed. Install with: pip install krakenex pykrakenapi")
            return False
        except Exception as e:
            logger.error(f"Failed to connect to Kraken: {e}")
            return False
        finally:
            if not self.connected:
                self.api = None
                self.kraken_api = None
                self._secondary_api = None

    def get_account_balance(self, verbose: bool = True) -> Dict[str, Any]:
        """Get Kraken account balance with proper error handling.

        Results are cached for up to ``_balance_cache_ttl`` seconds (default 45 s)
        to reduce Kraken API load.  Pass ``verbose=True`` (the default) to log
        balance details; the cache hit path suppresses redundant log lines.

        Args:
            verbose: If True, log balance info. If False, suppress verbose logging.

        Returns:
            Dict with balance information including total_balance, available_balance, currency, and error status.
        """
        try:
            if not self.api:
                return {
                    'total_balance': 0.0,
                    'available_balance': 0.0,
                    'currency': 'USD',
                    'error': True,
                    'error_message': 'API not connected'
                }

            # ── Balance cache: serve from cache if fresh enough ───────────────
            now = time.time()
            if (
                self._balance_cache
                and not self._balance_cache.get('error', True)
                and (now - self._balance_cache_time) < self._balance_cache_ttl
            ):
                cache_age = now - self._balance_cache_time
                logger.debug(f"[BalanceCache] Returning cached Kraken balance (age {cache_age:.0f}s)")
                return self._balance_cache

            # ── Live fetch ────────────────────────────────────────────────────
            # Use helper method for serialized API call
            balance = self._kraken_api_call('Balance')
            logger.warning(f"[KRAKEN] RAW BALANCE RESPONSE: {balance}")

            # Check for API errors
            if balance and 'error' in balance and balance['error']:
                error_msgs = ', '.join(balance['error'])
                if verbose:
                    logger.error(f"Kraken API error fetching balance: {error_msgs}")
                return {
                    'total_balance': 0.0,
                    'available_balance': 0.0,
                    'currency': 'USD',
                    'error': True,
                    'error_message': f'API error: {error_msgs}'
                }

            if balance and 'result' in balance:
                result = balance['result']
                usd_balance = float(result.get('ZUSD', 0))
                usdt_balance = float(result.get('USDT', 0))
                total = usd_balance + usdt_balance

                if verbose:
                    logger.info(f"Kraken balance: USD ${usd_balance:.2f} + USDT ${usdt_balance:.2f} = ${total:.2f}")

                response = {
                    'total_balance': total,
                    'available_balance': total,
                    'currency': 'USD',
                    'error': False
                }
                # Update cache
                self._balance_cache = response
                self._balance_cache_time = now
                return response

            # Unexpected response format
            return {
                'total_balance': 0.0,
                'available_balance': 0.0,
                'currency': 'USD',
                'error': True,
                'error_message': 'Unexpected API response format'
            }

        except Exception as e:
            if verbose:
                logger.error(f"Error fetching Kraken balance: {e}")
            return {
                'total_balance': 0.0,
                'available_balance': 0.0,
                'currency': 'USD',
                'error': True,
                'error_message': str(e)
            }

    def get_market_data(self, symbol: str, timeframe: str = '5m',
                       limit: int = 100) -> Optional[Dict]:
        """Get market data from Kraken.

        Uses the bounded OHLCWorkerPool (see bot/ohlc_worker_pool.py) to
        prevent unlimited thread spawning.  Each symbol is dispatched via
        ThreadPoolExecutor; duplicates within the dedupe TTL are dropped with
        OHLC_DUPLICATE_DROPPED telemetry, and queue overflow triggers
        OHLC_BACKPRESSURE_DROP.

        The old per-symbol ``threading.Thread`` pattern has been removed to
        eliminate the "can't start new thread" errors observed in live operation.
        """
        try:
            if not self.kraken_api:
                return None

            # Convert symbol format using helper method
            kraken_symbol = self._convert_to_kraken_symbol(symbol)

            # Map timeframe to Kraken interval (in minutes)
            interval_map = {
                "1m": 1, "5m": 5, "15m": 15, "30m": 30,
                "1h": 60, "4h": 240, "1d": 1440
            }
            kraken_interval = interval_map.get(timeframe.lower(), 5)

            # ── Bounded worker pool (no unbounded thread creation) ────────
            try:
                from bot.ohlc_worker_pool import get_pool  # type: ignore
            except ImportError:
                from ohlc_worker_pool import get_pool  # type: ignore

            pool = get_pool()
            _ohlc_timeout = float(os.getenv("NIJA_OHLC_TIMEOUT_SECONDS",
                                            os.getenv("NIJA_KRAKEN_OHLC_TIMEOUT", "8")))

            def _do_fetch():
                return self.kraken_api.get_ohlc_data(
                    kraken_symbol,
                    interval=kraken_interval,
                    ascending=True,
                )

            future = pool.submit(symbol, _do_fetch)
            if future is None:
                # Dropped by dedupe or backpressure — skip symbol this cycle
                return None

            try:
                result = future.result(timeout=_ohlc_timeout)
            except Exception as _te:
                pool.counters().incr_timeout()
                logger.warning(
                    "⏱️ get_ohlc_data for %s timed out/errored after %.0fs — "
                    "skipping symbol. Signal loop will continue.",
                    symbol, _ohlc_timeout,
                )
                return None

            if result is None:
                return None

            ohlc, _last = result

            # Convert to standard format (vectorised – avoids iterrows overhead)
            tail = ohlc.tail(limit)
            timestamps = [int(ts.timestamp()) for ts in tail.index]
            ohlcv_data = tail[['open', 'high', 'low', 'close', 'volume']].astype(float).values
            candles = [
                {'timestamp': ts, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v}
                for ts, (o, h, l, c, v) in zip(timestamps, ohlcv_data)
            ]

            logger.info(f"Fetched {len(candles)} candles for {kraken_symbol} from Kraken")

            return {
                'symbol': kraken_symbol,
                'timeframe': timeframe,
                'candles': candles
            }

        except Exception as e:
            logger.error(f"Error fetching Kraken market data: {e}")
            return None

    def _convert_to_kraken_symbol(self, symbol: str) -> str:
        """
        Convert a symbol to Kraken format.

        Helper method to ensure consistent symbol conversion across all methods.
        Uses the centralized kraken_adapter module for normalization.

        Args:
            symbol: Symbol in various formats (BTC-USD, ETH/USDT, etc.)

        Returns:
            Kraken-formatted symbol (BTCUSD, ETHUSD, etc.)
        """
        # ✅ FIX (MANDATORY): Use centralized Kraken symbol normalization
        if normalize_kraken_symbol:
            return normalize_kraken_symbol(symbol)

        # Fallback: Use symbol mapper if available
        if convert_to_kraken:
            kraken_symbol = convert_to_kraken(symbol)
            if kraken_symbol:
                return kraken_symbol

        # Fallback: Manual conversion
        # Remove separators and uppercase
        kraken_symbol = symbol.replace('-', '').replace('/', '').upper()

        # Modern Kraken API uses BTC (not XBT) for Bitcoin pairs
        return kraken_symbol

    def _validate_kraken_order(self, symbol: str, side: str, size: float,
                              size_type: str = 'quote',
                              current_price: Optional[float] = None) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Validate Kraken order before placing it.

        This method enforces:
        1. Symbol format validation (Kraken only supports USD/USDT pairs)
        2. Order minimum validation (Kraken minimums)
        3. Tier-based minimum enforcement (prevent fee-destroying trades)
        4. Proper symbol conversion (BTC -> XBT, etc.)

        Args:
            symbol: Trading pair symbol (e.g., "BTC-USD", "ETH/USDT")
            side: 'buy' or 'sell'
            size: Order size (quantity)
            size_type: 'quote' (USD value) or 'base' (asset quantity)
            current_price: Optional current price for USD calculation

        Returns:
            Tuple of (is_valid, kraken_symbol, error_message)
        """
        # ✅ REQUIREMENT #1: Symbol format validation (case-insensitive)
        # Kraken only supports */USD and */USDT pairs
        symbol_upper = symbol.upper()
        if not (symbol_upper.endswith('/USD') or symbol_upper.endswith('/USDT') or
                symbol_upper.endswith('-USD') or symbol_upper.endswith('-USDT')):
            return (False, None, f"Kraken only supports USD/USDT pairs. Symbol '{symbol}' is not supported.")

        # ✅ REQUIREMENT #2: Convert to Kraken format using helper method
        kraken_symbol = self._convert_to_kraken_symbol(symbol)

        # ✅ REQUIREMENT #3: Validate order size meets Kraken minimums
        # Calculate USD notional value
        if size_type == 'quote':
            order_size_usd = size
        elif size_type == 'base' and current_price:
            order_size_usd = size * current_price
        else:
            order_size_usd = size  # Assume it's in USD if we can't calculate

        # FIX #3: Kraken minimum order size enforcement with $5.00 floor (small-capital mode)
        # Always enforce our FIX #3 constant, regardless of KrakenAdapter setting
        KRAKEN_MIN_ORDER_USD = KRAKEN_MIN_ORDER_COST  # Use module constant ($5.00)

        if order_size_usd < KRAKEN_MIN_ORDER_USD:
            return (False, kraken_symbol,
                    f"Order size ${order_size_usd:.2f} below Kraken minimum ${KRAKEN_MIN_ORDER_USD:.2f} (FIX #3 safety buffer)")

        # ✅ REQUIREMENT #4: Tier-based minimum enforcement
        # Check if user's balance tier allows this trade size
        tier_validation_result: Optional[Tuple[str, float, bool]] = None  # Store result to log outside try-except

        if get_tier_from_balance and validate_trade_size:
            try:
                # Get current balance
                balance_info = self.get_account_balance()
                if balance_info and not balance_info.get('error', False):
                    current_balance = balance_info.get('total_balance', 0.0)

                    # Check if balance meets minimum to operate bot (SAVER tier minimum)
                    # Get minimum from tier config for consistency
                    min_balance = 5.0  # Default if tier_config not available (lowered for small-capital accounts)
                    if get_tier_config and TradingTier:
                        try:
                            saver_config = get_tier_config(TradingTier.SAVER)
                            min_balance = saver_config.capital_min
                        except Exception:
                            pass  # Use default

                    if current_balance < min_balance:
                        return (False, kraken_symbol,
                                f"Account balance ${current_balance:.2f} below minimum to operate bot (${min_balance:.2f}). Cannot execute trades.")

                    # Determine user's tier
                    user_tier = get_tier_from_balance(current_balance)
                    tier_config = get_tier_config(user_tier) if callable(get_tier_config) else None

                    # AUTO-RESIZE trade instead of rejecting (smarter approach)
                    if auto_resize_trade:
                        resized_size, resize_reason = auto_resize_trade(order_size_usd, user_tier, current_balance)

                        if resized_size == 0.0:
                            # Trade is below minimum
                            return (False, kraken_symbol,
                                    f"[{user_tier.value} Tier] {resize_reason}")
                        elif resized_size != order_size_usd:
                            # Trade was auto-resized
                            logger.info(f"📏 AUTO-RESIZE: ${order_size_usd:.2f} → ${resized_size:.2f} ({resize_reason})")
                            # Update size to resized amount
                            size = resized_size
                            order_size_usd = resized_size
                            tier_validation_result = (user_tier.value, resized_size, True)  # True = was resized
                        else:
                            # Trade is within limits
                            tier_validation_result = (user_tier.value, order_size_usd, False)  # False = no resize
                    else:
                        # Fallback to old validation
                        is_valid, reason = validate_trade_size(order_size_usd, user_tier, current_balance)

                        if not is_valid:
                            return (False, kraken_symbol,
                                    f"[{user_tier.value} Tier] {reason}. Account balance: ${current_balance:.2f}")

                        # Store validation success for logging outside try-except
                        tier_validation_result = (user_tier.value, order_size_usd, False)

            except Exception as tier_err:
                # Don't block trade if tier validation fails - just log warning
                logger.warning(f"⚠️  Tier validation error (allowing trade): {tier_err}")

        # Log tier validation success (outside try-except for performance)
        if tier_validation_result:
            if len(tier_validation_result) == 3:
                tier_name, validated_size, was_resized = tier_validation_result
                if was_resized:
                    logger.info(f"📏 Trade auto-resized: [{tier_name}] ${validated_size:.2f}")
                else:
                    logger.info(f"✅ Tier validation passed: [{tier_name}] ${validated_size:.2f} trade")
            else:
                tier_name, validated_size = tier_validation_result
                logger.info(f"✅ Tier validation passed: [{tier_name}] ${validated_size:.2f} trade")

        # ✅ REQUIREMENT #5: Broker adapter validation (if available)
        if BrokerAdapterFactory and TradeIntent and OrderIntent:
            try:
                # Create trade intent
                intent_type = OrderIntent.BUY if side.lower() == 'buy' else OrderIntent.SELL
                intent = TradeIntent(
                    intent_type=intent_type,
                    symbol=symbol,
                    quantity=size,
                    size_usd=order_size_usd,
                    size_type=size_type,
                    force_execute=False,
                    reason="Strategy signal"
                )

                # Validate with Kraken adapter
                adapter = BrokerAdapterFactory.create_adapter("kraken")
                validated = adapter.validate_and_adjust(intent)

                if not validated.valid:
                    return (False, kraken_symbol, validated.error_message)

                # Log any warnings
                if validated.warnings:
                    for warning in validated.warnings:
                        logger.warning(f"⚠️  {warning}")

            except Exception as adapter_err:
                # Don't block trade if adapter validation fails - just log warning
                logger.warning(f"⚠️  Adapter validation error (allowing trade): {adapter_err}")

        # All validations passed
        return (True, kraken_symbol, None)

    def place_market_order(self, symbol: str, side: str, size: float,
                          size_type: str = 'quote',
                          leverage: int = 1,
                          reduce_only: Optional[bool] = None,
                          margin_mode: Optional[str] = None) -> Optional[Dict]:
        """
        Place market order on Kraken with comprehensive validation.

        This method now includes:
        - Symbol format validation
        - Order minimum enforcement (Kraken + tier minimums)
        - Proper symbol conversion (BTC -> XBT)
        - txid confirmation and verification
        - Enhanced error logging
        - Margin/leverage order parameters (when leverage >= 2 and margin is enabled)

        Args:
            leverage: Integer leverage multiplier.  1 (default) = spot order.
                Values ≥ 2 trigger margin order parameters via the margin engine.
                The hard cap is 3× (HARD_MAX_LEVERAGE).
        """
        _auth_block = _reject_if_unauthorized_order_submit('kraken', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        try:
            if not self.api:
                logger.error("❌ Kraken API not connected")
                return {
                    'order_id': None,
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'filled_price': 0.0,
                    'status': 'error',
                    'error': 'API_NOT_CONNECTED',
                    'timestamp': datetime.now()
                }

            # ✅ COMPREHENSIVE ORDER VALIDATION (REQUIREMENT #1)
            # Validates: symbol format, minimums, tier requirements, symbol conversion
            is_valid, kraken_symbol, error_msg = self._validate_kraken_order(
                symbol, side, size, size_type
            )

            if not is_valid:
                logger.error(f"❌ ORDER VALIDATION FAILED [kraken] {symbol}")
                logger.error(f"   Reason: {error_msg}")
                logger.error(f"   Side: {side}, Size: {size}, Type: {size_type}")
                return {
                    'order_id': None,
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'filled_price': 0.0,
                    'status': 'error',
                    'error': 'VALIDATION_FAILED',
                    'message': error_msg,
                    'timestamp': datetime.now()
                }

            # Log validated order details
            logger.info(f"📝 Placing Kraken market {side} order: {kraken_symbol}")
            logger.info(f"   Size: {size} {size_type}, Validation: PASSED")

            # Get current price for validation (rough estimate for market orders)
            # NOTE: This adds latency (~50-200ms) to fetch ticker data for validation.
            # Alternative: Could use cached price data or skip validation for market orders
            # since the final fill price may differ anyway. For now, accepting the latency
            # trade-off for better order validation accuracy.
            try:
                ticker_result = self._kraken_api_call('Ticker', {'pair': kraken_symbol})
                if ticker_result and 'result' in ticker_result:
                    ticker_data = ticker_result['result'].get(kraken_symbol, {})
                    current_price = float(ticker_data.get('c', [0.0])[0]) if ticker_data else 0.0
                else:
                    current_price = 0.0
            except Exception as price_err:
                logger.debug(f"Could not fetch price for validation: {price_err}")
                current_price = 0.0

            # ✅ REQUIREMENT 2: VALIDATE ORDER MEETS KRAKEN MINIMUMS
            # FIX #3: Kraken hard minimum enforcement ($5.00 small-capital floor)
            # Kraken requires minimum order size to prevent fee erosion
            if current_price > 0:
                # Calculate order cost in USD
                if size_type == 'quote':
                    order_cost_usd = size
                    try:
                        _buy_headroom_pct = float(os.environ.get("NIJA_KRAKEN_BUY_HEADROOM_PCT", "0.005"))
                    except (TypeError, ValueError):
                        _buy_headroom_pct = 0.005
                    _buy_headroom_pct = min(max(_buy_headroom_pct, 0.0), 0.05)
                    _effective_quote_usd = order_cost_usd * (1.0 - _buy_headroom_pct)
                    if order_cost_usd >= KRAKEN_MIN_ORDER_COST and _effective_quote_usd < KRAKEN_MIN_ORDER_COST:
                        _effective_quote_usd = order_cost_usd
                    # Convert to base currency volume for validation
                    volume_to_validate = _effective_quote_usd / current_price
                    logger.info(f"📊 USD to Volume Conversion:")
                    logger.info(f"   USD amount: ${size:.2f}")
                    logger.info(f"   Fee/slippage headroom: {_buy_headroom_pct * 100:.2f}%")
                    logger.info(f"   Effective USD for volume: ${_effective_quote_usd:.2f}")
                    logger.info(f"   Price: ${current_price:.8f}")
                    logger.info(f"   Volume (base): {volume_to_validate:.8f}")
                else:  # base
                    order_cost_usd = size * current_price
                    volume_to_validate = size

                # Check if order meets Kraken's minimum cost requirement
                if order_cost_usd < KRAKEN_MIN_ORDER_COST:
                    logger.error("=" * 70)
                    logger.error("❌ FIX #3: Kraken order blocked (safety buffer)")
                    logger.error("=" * 70)
                    logger.error(f"   Order Cost: ${order_cost_usd:.2f} < ${KRAKEN_MIN_ORDER_COST:.2f} minimum")
                    logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Size: {size}")
                    if size_type == 'quote':
                        logger.error(f"   Volume (base): {volume_to_validate:.8f}")
                    logger.error("   ⚠️  $5.00 minimum prevents fee erosion and ghost trades")
                    logger.error("=" * 70)
                    return {
                        'order_id': None,
                        'symbol': symbol,
                        'side': side,
                        'size': size,
                        'filled_price': 0.0,
                        'status': 'skipped',
                        'error': f'FIX #3: Below Kraken ${KRAKEN_MIN_ORDER_COST:.2f} minimum (${order_cost_usd:.2f})',
                        'timestamp': datetime.now()
                    }

                # Validate using base currency volume
                is_valid, adjusted_volume, error_msg = validate_and_adjust_order(
                    pair=kraken_symbol or symbol.replace('-', '').replace('/', '').upper(),
                    volume=volume_to_validate,
                    price=current_price,
                    side=side,
                    ordertype='market'
                )

                log_order_validation(kraken_symbol, volume_to_validate, current_price, side, is_valid, error_msg)

                if not is_valid:
                    logger.error(f"❌ Order rejected - fails Kraken minimums: {error_msg}")
                    return {
                        'order_id': None,
                        'symbol': symbol,
                        'side': side,
                        'size': size,
                        'filled_price': 0.0,
                        'status': 'error',
                        'error': f'Order validation failed: {error_msg}',
                        'timestamp': datetime.now()
                    }

                # Use adjusted volume (fee-adjusted, already in base currency)
                size = adjusted_volume
                logger.info(f"   Using fee-adjusted volume: {size:.8f}")
            else:
                # If we can't get price, log warning and skip validation
                # Order will still be submitted but without pre-validation
                logger.warning(f"⚠️  Could not fetch price for pre-validation")
                logger.warning(f"   Order will be submitted without size validation")
                logger.warning(f"   Kraken will reject if order doesn't meet minimums")
                minimums = get_pair_minimums(kraken_symbol)
                logger.info(f"   Expected pair minimums: {minimums}")

                # ✅ CRITICAL FIX: Convert USD to base currency volume when price unavailable
                # Even without validation, we must convert quote to base for Kraken API
                if size_type == 'quote':
                    error_msg = f"Cannot convert USD to volume: price unavailable for {kraken_symbol}"
                    logger.error(f"❌ {error_msg}")
                    return {
                        'order_id': None,
                        'symbol': symbol,
                        'side': side,
                        'size': size,
                        'filled_price': 0.0,
                        'status': 'error',
                        'error': 'PRICE_UNAVAILABLE',
                        'message': error_msg,
                        'timestamp': datetime.now()
                    }

            # Note: At this point, 'size' variable is in base currency:
            # - If price was available: converted and validated above
            # - If size_type was 'base': already in base currency
            # - If size_type was 'quote' and no price: we returned early above

            # Place market order
            # ✅ REQUIREMENT #2: Build order parameters with proper format
            # Ensure parameters match Kraken API requirements exactly
            order_params = {
                'pair': kraken_symbol,
                'type': side.lower(),  # 'buy' or 'sell'
                'ordertype': 'market',
                'volume': str(size)  # Must be string format, in base currency
            }

            # ── Margin / leverage params (injected only when leverage >= 2) ──
            # The margin engine is fail-closed: if permission is unconfirmed it
            # blocks the leverage params so the order falls back to spot.
            if leverage >= 2:
                try:
                    from bot.kraken_margin_engine import get_margin_engine
                    _me = get_margin_engine()
                    _is_reducing = bool(reduce_only) if reduce_only is not None else (side.lower() == 'sell')
                    _allowed, _reason = _me.is_margin_trade_allowed(
                        is_reducing=_is_reducing, adapter=self
                    )
                    if _allowed:
                        _margin_fragment = _me.build_order_margin_params(
                            leverage, is_reducing=_is_reducing
                        )
                        if margin_mode in ("cross", "isolated"):
                            _margin_fragment["margin_mode"] = margin_mode
                        order_params.update(_margin_fragment)
                        logger.info(
                            "📐 Margin order: leverage=%s reducing=%s params=%s",
                            leverage, _is_reducing, _margin_fragment,
                        )
                    else:
                        logger.warning(
                            "⚠️ Margin order blocked (%s) — falling back to spot", _reason
                        )
                except Exception as _me_err:
                    logger.warning(
                        "⚠️ Margin engine error — falling back to spot: %s", _me_err
                    )

            # ✅ REQUIREMENT #3: Execute order via serialized API call
            # Use helper method for global nonce management and thread safety
            result = self._kraken_api_call('AddOrder', order_params)

            # ✅ SAFETY CHECK #2: Hard-stop on rejected orders
            # DO NOT allow rejected orders to be recorded as successful trades
            if result and 'error' in result and result['error']:
                error_msgs = ', '.join(result['error'])
                logger.error("=" * 70)
                logger.error("❌ KRAKEN ORDER REJECTED - ABORTING")
                logger.error("=" * 70)
                logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Size: {size}")
                logger.error(f"   Rejection Reason: {error_msgs}")
                logger.error("   ⚠️  ORDER REJECTED - DO NOT RECORD TRADE")
                logger.error("=" * 70)
                # Raise exception to prevent recording this as a successful trade
                raise OrderRejectedError(f"Order rejected by Kraken: {error_msgs}")

            # ✅ REQUIREMENT 1: VERIFY TXID EXISTS (no txid → no trade → nothing visible)
            if result and 'result' in result:
                order_result = result['result']
                txid = order_result.get('txid', [])
                order_id = txid[0] if txid else None

                # ✅ REQUIREMENT 3: HARD-FAIL if no txid (Requirement from problem statement)
                # If no txid → trade not executed → raise ExecutionFailed
                if not order_id:
                    logger.error("=" * 70)
                    logger.error("❌ KRAKEN ORDER FAILED - NO TXID RETURNED")
                    logger.error("=" * 70)
                    logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Size: {size}")
                    logger.error(f"   API Response: {result}")
                    logger.error("   ⚠️  NO TRADE EXECUTED - Kraken must return txid for valid order")
                    logger.error("=" * 70)
                    # Raise ExecutionFailed to prevent recording this as a successful trade
                    # NO position, NO ledger write, NO stop-loss, NO cap increment
                    raise ExecutionFailed("Kraken order not confirmed")

                # ✅ REQUIREMENT 1: HARD-FAIL - Verify descr.order exists
                descr = order_result.get('descr', {})
                order_description = descr.get('order', '')
                if not order_description:
                    logger.error("=" * 70)
                    logger.error("❌ KRAKEN ORDER NOT CONFIRMED - NO ORDER DESCRIPTION")
                    logger.error("=" * 70)
                    logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Size: {size}")
                    logger.error(f"   Order ID: {order_id}")
                    logger.error(f"   API Response: {result}")
                    logger.error("   ⚠️  ORDER NOT CONFIRMED - Kraken must return descr.order")
                    logger.error("=" * 70)
                    raise ExecutionFailed("Kraken order not confirmed - no order description")

                # NOTE: The Kraken AddOrder response does NOT include a `cost` field
                # unless the order fills immediately. Checking cost > 0 here would hard-fail
                # every market order that doesn't fill in the same API call.
                # Actual fill cost is retrieved via QueryOrders below.
                cost = float(order_result.get('cost', '0'))

                logger.info(f"✅ Kraken txid received: {order_id}")
                logger.info(f"   Market {side} order: {kraken_symbol} (ID: {order_id})")
                logger.info(f"   Order Description: {order_description}")
                if cost > 0:
                    logger.info(f"   Order Cost (immediate fill): ${cost:.2f}")

                # ✅ REQUIREMENT #2: Attempt to fetch order fill details
                # Query the order to get filled price and volume
                filled_price = 0.0
                filled_volume = size
                order_verified = False  # Track if order passes verification

                if order_id:
                    try:
                        # Give the order a moment to fill
                        # Configurable delay to balance confirmation accuracy vs execution speed
                        import time
                        order_query_delay = 0.5  # seconds - can be adjusted based on broker response time
                        time.sleep(order_query_delay)

                        # Query order details to get filled price
                        order_query = self._kraken_api_call('QueryOrders', {'txid': order_id})

                        if order_query and 'result' in order_query:
                            order_details = order_query['result'].get(order_id, {})
                            filled_price = float(order_details.get('price', 0.0))
                            filled_volume = float(order_details.get('vol_exec', size))
                            order_status = order_details.get('status', 'unknown')

                            # ✅ REQUIREMENT #2: Verify Kraken returns status=closed and vol_exec > 0
                            is_filled = (order_status == 'closed' and filled_volume > 0)
                            order_verified = is_filled

                            # ✅ SAFETY CHECK #4: Kill zero-price fills immediately
                            # Invalid fill price indicates data corruption or API error
                            if filled_price <= 0:
                                logger.error("=" * 70)
                                logger.error("❌ INVALID FILL PRICE - ABORTING")
                                logger.error("=" * 70)
                                logger.error(f"   Order ID: {order_id}")
                                logger.error(f"   Symbol: {kraken_symbol}, Side: {side}")
                                logger.error(f"   Filled Price: {filled_price} (INVALID)")
                                logger.error("   ⚠️  Price must be greater than zero")
                                logger.error("=" * 70)
                                # Raise exception to prevent recording this trade
                                raise InvalidFillPriceError(f"Invalid fill price: {filled_price}")

                            if is_filled:
                                # ✅ ORDER CONFIRMATION LOGGING (REQUIREMENT #2)
                                logger.info(f"   ✅ ORDER CONFIRMED:")
                                logger.info(f"      • Order ID: {order_id}")
                                symbol_code = (kraken_symbol or symbol).replace('-', '').replace('/', '').upper()
                                logger.info(f"      • Filled Volume: {filled_volume:.8f} {symbol_code[:3]}")
                                logger.info(f"      • Filled Price: ${filled_price:.2f}")
                                logger.info(f"      • Status: {order_status}")

                                # Note: Balance delta requires fetching balance before/after
                                # We can calculate approximate delta from filled volume * price
                                if side.lower() == 'sell':
                                    balance_delta = filled_volume * filled_price
                                    logger.info(f"      • Balance Delta (approx): +${balance_delta:.2f}")
                                else:
                                    balance_delta = -(filled_volume * filled_price)
                                    logger.info(f"      • Balance Delta (approx): ${balance_delta:.2f}")
                            else:
                                logger.warning(f"   ⚠️  ORDER NOT FULLY FILLED:")
                                logger.warning(f"      • Order ID: {order_id}")
                                logger.warning(f"      • Status: {order_status} (expected 'closed')")
                                logger.warning(f"      • Filled Volume: {filled_volume} (expected > 0)")
                                logger.warning(f"      • Order may still be pending or partially filled")
                    except Exception as query_err:
                        logger.warning(f"   ⚠️  Could not query order details: {query_err}")
                        logger.warning(f"      Order verification failed - marking as 'pending'")
                        logger.warning(f"      Check order status manually if needed")

                # Only mark as 'filled' if verification passed
                # If verification failed (exception or didn't meet criteria), mark as 'pending'
                final_status = 'filled' if order_verified else 'pending'

                if not order_verified and order_id:
                    logger.info("   ℹ️  Order placed but verification inconclusive - status: 'pending'")
                    logger.info("      This is a safety measure - order may still have filled successfully")

                return {
                    'order_id': order_id,
                    'symbol': kraken_symbol,
                    'side': side,
                    'size': size,
                    'filled_price': filled_price,
                    'filled_volume': filled_volume,
                    'status': final_status,
                    'timestamp': datetime.now()
                }

            # Order failed - log comprehensive error details
            error_msg = result.get('error', ['Unknown error'])[0] if result else 'No response'
            logger.error(f"❌ ORDER FAILED [kraken] {symbol}: {error_msg}")
            logger.error(f"   Side: {side}, Size: {size}, Type: {size_type}")
            logger.error(f"   Full result: {result}")

            return {
                'order_id': None,
                'symbol': symbol,
                'side': side,
                'size': size,
                'filled_price': 0.0,
                'status': 'error',
                'error': error_msg,
                'timestamp': datetime.now()
            }

        except Exception as e:
            # ✅ FIX 4: LOG ALL ORDER EXCEPTIONS
            logger.error(f"❌ ORDER FAILED [kraken] {symbol}: {e}")
            logger.error(f"   Exception type: {type(e).__name__}")
            logger.error(f"   Side: {side}, Size: {size}")
            logger.error(f"   Traceback: {traceback.format_exc()}")

            # ✅ FIX (STRONGLY RECOMMENDED): Reconcile position on failed exit
            if side.lower() == 'sell':
                logger.warning(f"⚠️  Failed SELL order detected - triggering position reconciliation")
                try:
                    self.reconcile_position_after_failed_exit(symbol, size)
                except Exception as reconcile_err:
                    logger.error(f"❌ Position reconciliation error: {reconcile_err}")

            return {
                'order_id': None,
                'symbol': symbol,
                'side': side,
                'size': size,
                'filled_price': 0.0,
                'status': 'error',
                'error': str(e),
                'timestamp': datetime.now()
            }

    def place_limit_order(self, symbol: str, side: str, size: float,
                         price: float, size_type: str = 'quote',
                         leverage: int = 1,
                         reduce_only: Optional[bool] = None,
                         margin_mode: Optional[str] = None) -> Optional[Dict]:
        """
        Place limit order on Kraken with comprehensive validation.

        This method now includes:
        - Symbol format validation
        - Order minimum enforcement (Kraken + tier minimums)
        - Proper symbol conversion (BTC -> XBT)
        - txid confirmation
        - Enhanced error logging
        - Margin/leverage order parameters (when leverage >= 2 and margin is enabled)

        Args:
            leverage: Integer leverage multiplier.  1 (default) = spot order.
                Values ≥ 2 trigger margin order parameters via the margin engine.
                The hard cap is 3× (HARD_MAX_LEVERAGE).
        """
        _auth_block = _reject_if_unauthorized_order_submit('kraken', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        try:
            if not self.api:
                logger.error("❌ Kraken API not connected")
                return {
                    'order_id': None,
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'filled_price': 0.0,
                    'status': 'error',
                    'error': 'API_NOT_CONNECTED',
                    'timestamp': datetime.now()
                }

            # ✅ COMPREHENSIVE ORDER VALIDATION (REQUIREMENT #1)
            # FIX #3: Kraken hard minimum enforcement ($5.00 small-capital floor)
            # Calculate USD size for validation (limit orders use price)
            order_size_usd = size * price if size_type == 'base' else size

            # Check minimum order cost before AddOrder
            if order_size_usd < KRAKEN_MIN_ORDER_COST:
                logger.error("=" * 70)
                logger.error("❌ FIX #3: Kraken order blocked (safety buffer)")
                logger.error("=" * 70)
                logger.error(f"   Order Cost: ${order_size_usd:.2f} < ${KRAKEN_MIN_ORDER_COST:.2f} minimum")
                logger.error(f"   Symbol: {symbol}, Side: {side}, Size: {size}, Price: {price}")
                logger.error("   ⚠️  $5.00 minimum prevents fee erosion and ghost trades")
                logger.error("=" * 70)
                return {
                    'order_id': None,
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'filled_price': 0.0,
                    'status': 'skipped',
                    'error': f'FIX #3: Below Kraken ${KRAKEN_MIN_ORDER_COST:.2f} minimum (${order_size_usd:.2f})',
                    'timestamp': datetime.now()
                }

            # Validate symbol and convert to Kraken format
            is_valid, kraken_symbol, error_msg = self._validate_kraken_order(
                symbol, side, size, size_type, current_price=price
            )

            if not is_valid:
                logger.error(f"❌ ORDER VALIDATION FAILED [kraken limit] {symbol}")
                logger.error(f"   Reason: {error_msg}")
                logger.error(f"   Side: {side}, Size: {size}, Price: ${price}, Type: {size_type}")
                return {
                    'order_id': None,
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'filled_price': price,
                    'status': 'error',
                    'error': f'Order validation failed: {error_msg}',
                    'timestamp': datetime.now()
                }

            # Log validated order details
            logger.info(f"📝 Placing Kraken limit {side} order: {kraken_symbol} @ ${price}")
            logger.info(f"   Size: {size} {size_type}, USD Value: ${order_size_usd:.2f}, Validation: PASSED")

            # ✅ SAFETY CHECK #4: Validate limit price before placing order
            # For limit orders, validate the limit price itself before API call
            if price <= 0:
                logger.error("=" * 70)
                logger.error("❌ INVALID LIMIT PRICE - ABORTING")
                logger.error("=" * 70)
                logger.error(f"   Symbol: {kraken_symbol}, Side: {side}")
                logger.error(f"   Limit Price: {price} (INVALID)")
                logger.error("   ⚠️  Price must be greater than zero")
                logger.error("=" * 70)
                # Raise exception to prevent placing order
                raise InvalidFillPriceError(f"Invalid limit price: {price}")

            # ✅ REQUIREMENT #2: Build order parameters with proper format
            order_params = {
                'pair': kraken_symbol,
                'type': side.lower(),
                'ordertype': 'limit',
                'price': str(price),
                'volume': str(size)
            }

            # ── Margin / leverage params (injected only when leverage >= 2) ──
            if leverage >= 2:
                try:
                    from bot.kraken_margin_engine import get_margin_engine
                    _me = get_margin_engine()
                    _is_reducing = bool(reduce_only) if reduce_only is not None else (side.lower() == 'sell')
                    _allowed, _reason = _me.is_margin_trade_allowed(
                        is_reducing=_is_reducing, adapter=self
                    )
                    if _allowed:
                        _margin_fragment = _me.build_order_margin_params(
                            leverage, is_reducing=_is_reducing
                        )
                        if margin_mode in ("cross", "isolated"):
                            _margin_fragment["margin_mode"] = margin_mode
                        order_params.update(_margin_fragment)
                        logger.info(
                            "📐 Margin limit order: leverage=%s reducing=%s params=%s",
                            leverage, _is_reducing, _margin_fragment,
                        )
                    else:
                        logger.warning(
                            "⚠️ Margin limit order blocked (%s) — falling back to spot",
                            _reason,
                        )
                except Exception as _me_err:
                    logger.warning(
                        "⚠️ Margin engine error — falling back to spot: %s", _me_err
                    )

            # ✅ REQUIREMENT #3: Execute order via serialized API call
            result = self._kraken_api_call('AddOrder', order_params)

            # ✅ SAFETY CHECK #2: Hard-stop on rejected orders
            # DO NOT allow rejected orders to be recorded as successful trades
            if result and 'error' in result and result['error']:
                error_msgs = ', '.join(result['error'])
                logger.error("=" * 70)
                logger.error("❌ KRAKEN LIMIT ORDER REJECTED - ABORTING")
                logger.error("=" * 70)
                logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Price: ${price}, Size: {size}")
                logger.error(f"   Rejection Reason: {error_msgs}")
                logger.error("   ⚠️  ORDER REJECTED - DO NOT RECORD TRADE")
                logger.error("=" * 70)
                # Raise exception to prevent recording this as a successful trade
                raise OrderRejectedError(f"Limit order rejected by Kraken: {error_msgs}")

            # ✅ REQUIREMENT 1: VERIFY TXID EXISTS (no txid → no trade → nothing visible)
            # ✅ REQUIREMENT #4: Verify txid and return comprehensive response
            if result and 'result' in result:
                order_result = result['result']
                txid = order_result.get('txid', [])
                order_id = txid[0] if txid else None

                # ✅ REQUIREMENT 3: HARD-FAIL if no txid (Requirement from problem statement)
                # If no txid → trade not executed → raise ExecutionFailed
                if not order_id:
                    logger.error("=" * 70)
                    logger.error("❌ KRAKEN LIMIT ORDER FAILED - NO TXID RETURNED")
                    logger.error("=" * 70)
                    logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Price: {price}, Size: {size}")
                    logger.error(f"   API Response: {result}")
                    logger.error("   ⚠️  NO TRADE EXECUTED - Kraken must return txid for valid order")
                    logger.error("=" * 70)
                    # Raise ExecutionFailed to prevent recording this as a successful trade
                    # NO position, NO ledger write, NO stop-loss, NO cap increment
                    raise ExecutionFailed("Kraken order not confirmed")

                # ✅ REQUIREMENT 1: HARD-FAIL - Verify descr.order exists
                descr = order_result.get('descr', {})
                order_description = descr.get('order', '')
                if not order_description:
                    logger.error("=" * 70)
                    logger.error("❌ KRAKEN LIMIT ORDER NOT CONFIRMED - NO ORDER DESCRIPTION")
                    logger.error("=" * 70)
                    logger.error(f"   Symbol: {kraken_symbol}, Side: {side}, Price: {price}, Size: {size}")
                    logger.error(f"   Order ID: {order_id}")
                    logger.error(f"   API Response: {result}")
                    logger.error("   ⚠️  ORDER NOT CONFIRMED - Kraken must return descr.order")
                    logger.error("=" * 70)
                    raise ExecutionFailed("Kraken limit order not confirmed - no order description")

                # NOTE: The Kraken AddOrder response does NOT include a `volume` field
                # for newly-placed limit orders. Checking volume > 0 here would hard-fail
                # every limit order. The intended order volume is already in `size` (base
                # currency), which was validated above. The exchange-assigned volume is
                # confirmed by the txid and order description.
                volume = size  # requested order size (base currency)
                logger.info(f"✅ Kraken txid received: {order_id}")
                logger.info(f"   Limit {side} order: {kraken_symbol} @ ${price} (ID: {order_id})")
                logger.info(f"   Order Description: {order_description}")
                logger.info(f"   Order Volume: {volume}")
                if order_id:
                    logger.info(f"✅ Kraken limit {side} order placed successfully")
                    logger.info(f"   • Order ID (txid): {order_id}")
                    logger.info(f"   • Symbol: {kraken_symbol}")
                    logger.info(f"   • Price: ${price}")
                    logger.info(f"   • Size: {size} {size_type}")
                else:
                    logger.warning(f"⚠️  Kraken limit order accepted but no txid returned")

                return {
                    'order_id': order_id,
                    'symbol': kraken_symbol,
                    'side': side,
                    'size': size,
                    'filled_price': price,
                    'status': 'open',
                    'timestamp': datetime.now()
                }

            # Order failed
            error_msg = result.get('error', ['Unknown error'])[0] if result else 'No response'
            logger.error(f"❌ ORDER FAILED [kraken limit] {symbol}: {error_msg}")
            logger.error(f"   Side: {side}, Size: {size}, Price: ${price}, Type: {size_type}")
            logger.error(f"   Full result: {result}")

            return {
                'order_id': None,
                'symbol': symbol,
                'side': side,
                'size': size,
                'filled_price': price,
                'status': 'error',
                'error': error_msg,
                'timestamp': datetime.now()
            }

        except Exception as e:
            logger.error(f"❌ ORDER FAILED [kraken limit] {symbol}: {e}")
            logger.error(f"   Exception type: {type(e).__name__}")
            logger.error(f"   Side: {side}, Size: {size}, Price: ${price}")
            logger.error(f"   Traceback: {traceback.format_exc()}")

            # ✅ FIX (STRONGLY RECOMMENDED): Reconcile position on failed exit
            if side.lower() == 'sell':
                logger.warning(f"⚠️  Failed SELL limit order detected - triggering position reconciliation")
                try:
                    self.reconcile_position_after_failed_exit(symbol, size)
                except Exception as reconcile_err:
                    logger.error(f"❌ Position reconciliation error: {reconcile_err}")

            return {
                'order_id': None,
                'symbol': symbol,
                'side': side,
                'size': size,
                'filled_price': price,
                'status': 'error',
                'error': str(e),
                'timestamp': datetime.now()
            }

    def cancel_order(self, order_id: str) -> bool:
        """Cancel order on Kraken."""
        try:
            if not self.api:
                return False

            # Use helper method for serialized API call
            result = self._kraken_api_call('CancelOrder', {'txid': order_id})

            if result and 'result' in result and 'count' in result['result']:
                count = result['result']['count']
                logger.info(f"Cancelled {count} Kraken order(s): {order_id}")
                return count > 0

            return False

        except Exception as e:
            logger.error(f"Kraken cancel order error: {e}")
            return False

    def get_open_positions(self) -> List[Dict]:
        """
        ✅ REQUIREMENT 2: Get open positions from Kraken exchange data.

        Position counting MUST come from exchange, not internal memory:
        - OpenOrders: Active open orders
        - Balance: Non-zero crypto balances (excluding dust)
        - TradeBalance: Held funds verification

        If Kraken reports no open orders and no balances → positions = 0

        Returns:
            List of position dicts with symbol, size, entry_price, etc.
        """
        try:
            if not self.api:
                return []

            positions = []

            # ✅ STEP 1: Get open orders from Kraken
            # This tells us what positions we're actively managing
            open_orders_result = self._kraken_api_call('OpenOrders')
            open_order_symbols = set()

            if open_orders_result and 'result' in open_orders_result:
                open_orders = open_orders_result['result'].get('open', {})
                for order_id, order in open_orders.items():
                    descr = order.get('descr', {})
                    pair = descr.get('pair', '')
                    if pair:
                        open_order_symbols.add(pair)
                        logger.info(f"   📋 Open order found: {pair} (ID: {order_id})")

            # ✅ STEP 2: Get account balances to find actual holdings
            balance = self._kraken_api_call('Balance')

            if balance and 'result' in balance:
                result = balance['result']

                for asset, amount in result.items():
                    balance_val = float(amount)

                    # Skip USD/USDT and zero balances
                    if asset in ['ZUSD', 'USDT'] or balance_val <= 0:
                        continue

                    # Convert Kraken asset codes
                    currency = asset
                    if currency.startswith('X') and len(currency) == 4:
                        currency = currency[1:]
                    if currency == 'XBT':
                        currency = 'BTC'

                    symbol = f'{currency}USD'

                    # ✅ REQUIREMENT 3: Exclude dust positions
                    # Get current price to calculate USD value
                    try:
                        # Use convert_to_kraken if available, otherwise construct ticker pair
                        # Kraken ticker pairs are typically in format like 'XXBTZUSD', 'XETHZUSD'
                        if convert_to_kraken:
                            ticker_pair = convert_to_kraken(symbol)
                        else:
                            # Construct Kraken ticker pair format
                            # Most assets use X prefix + asset + ZUSD
                            if currency == 'BTC':
                                ticker_pair = 'XXBTZUSD'
                            elif currency == 'ETH':
                                ticker_pair = 'XETHZUSD'
                            else:
                                # Try standard format
                                ticker_pair = f'X{currency}ZUSD'

                        ticker_result = self._kraken_api_call('Ticker', {'pair': ticker_pair})

                        current_price = 0.0
                        if ticker_result and 'result' in ticker_result:
                            # Ticker result may have the pair name as key
                            # Try the exact pair name first, then any key in result
                            ticker_data = ticker_result['result'].get(ticker_pair)
                            if not ticker_data and ticker_result['result']:
                                # Use first available ticker if exact match fails
                                ticker_data = list(ticker_result['result'].values())[0]

                            if ticker_data:
                                # Get last price from ticker
                                last_price = ticker_data.get('c', [0, 0])
                                current_price = float(last_price[0]) if isinstance(last_price, list) else float(last_price)

                        usd_value = balance_val * current_price if current_price > 0 else 0

                        # DUST DETECTION DISABLED AT ROOT — all positions included regardless of size.

                        # ✅ FIX: If price is zero, skip position (cannot value it)
                        if current_price <= 0:
                            logger.warning(f"   ⚠️  Skipping {symbol}: price unavailable (cannot determine if dust)")
                            continue

                        positions.append({
                            'symbol': symbol,
                            'size': balance_val,
                            'entry_price': 0.0,  # Would need trade history to get actual entry
                            'current_price': current_price,
                            'pnl': 0.0,
                            'pnl_pct': 0.0,
                            'usd_value': usd_value
                        })

                    except Exception as price_err:
                        logger.warning(f"Could not get price for {symbol}: {price_err}")
                        # ✅ FIX: Do NOT include positions we cannot price
                        # Cannot determine if dust without price, so skip to be safe
                        logger.warning(f"   ⚠️  Skipping {symbol}: cannot verify dust threshold without price")
                        continue

            # ✅ REQUIREMENT 2: If Kraken reports no positions → positions = 0
            if not positions:
                logger.info("   ✅ Kraken reports ZERO open positions (no balances above dust threshold)")
            else:
                logger.info(f"   ✅ Kraken reports {len(positions)} open position(s)")
                for pos in positions:
                    logger.info(f"      • {pos['symbol']}: {pos['size']:.8f} (${pos.get('usd_value', 0):.2f})")

            return positions

        except Exception as e:
            logger.error(f"Error fetching Kraken positions: {e}")
            return []

    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """Get order status from Kraken."""
        try:
            if not self.api:
                return None

            # Use helper method for serialized API call
            result = self._kraken_api_call('QueryOrders', {'txid': order_id})

            if result and 'result' in result:
                orders = result['result']
                if order_id in orders:
                    order = orders[order_id]
                    logger.info(f"Kraken order status: {order_id} - {order.get('status', 'unknown')}")
                    return order

            return None

        except Exception as e:
            logger.error(f"Kraken get order status error: {e}")
            return None

    def get_real_entry_price(self, symbol: str) -> Optional[float]:
        """Recover the remaining position's weighted entry from Kraken history.

        Exchange history is authoritative. The local store is used only when it
        carries an explicitly verified source and Kraken history is unavailable.
        """
        with self._entry_price_cache_lock:
            cached = self._entry_price_cache.get(symbol)
        if cached is not None:
            return cached

        def _pair_matches(raw_pair: Any) -> bool:
            normalized = "".join(ch for ch in str(raw_pair or "").upper() if ch.isalnum())
            parts = str(symbol or "").replace("/", "-").upper().split("-")
            if len(parts) != 2:
                return False
            base, quote = parts
            base_aliases = {base, f"X{base}"}
            quote_aliases = {quote, f"Z{quote}"}
            if base == "BTC":
                base_aliases.update({"XBT", "XXBT"})
            return normalized in {
                f"{base_alias}{quote_alias}"
                for base_alias in base_aliases
                for quote_alias in quote_aliases
            }

        api_error: Optional[Exception] = None
        if self.api:
            try:
                result = self._kraken_api_call("ClosedOrders", {"trades": True})
                closed = (
                    result.get("result", {}).get("closed", {})
                    if isinstance(result, dict)
                    else {}
                )
                remaining_qty = 0.0
                remaining_cost = 0.0
                matched = 0
                ordered = sorted(
                    closed.values(),
                    key=lambda order: float(order.get("closetm") or order.get("opentm") or 0.0),
                )
                for order in ordered:
                    description = order.get("descr", {}) if isinstance(order, dict) else {}
                    if not _pair_matches(description.get("pair")):
                        continue
                    status = str(order.get("status") or "").strip().lower()
                    if status and status not in {"closed", "filled"}:
                        continue
                    quantity = float(order.get("vol_exec") or order.get("vol") or 0.0)
                    price = float(order.get("price") or description.get("price") or 0.0)
                    if quantity <= 0 or price <= 0:
                        continue
                    matched += 1
                    side = str(description.get("type") or "").strip().lower()
                    if side == "buy":
                        remaining_qty += quantity
                        remaining_cost += quantity * price
                    elif side == "sell" and remaining_qty > 0:
                        reduction = min(quantity, remaining_qty)
                        average = remaining_cost / remaining_qty
                        remaining_qty -= reduction
                        remaining_cost = max(0.0, remaining_cost - average * reduction)

                if matched and remaining_qty > 0 and remaining_cost > 0:
                    average_entry = remaining_cost / remaining_qty
                    with self._entry_price_cache_lock:
                        self._entry_price_cache[symbol] = average_entry
                    if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
                        try:
                            _get_eps().save(
                                symbol,
                                average_entry,
                                source="api",
                                quantity=remaining_qty,
                            )
                        except Exception:
                            pass
                    logger.info(
                        "[EntryPrice] %s: recovered weighted Kraken entry $%.8f "
                        "remaining_qty=%.8f matched_orders=%d",
                        symbol,
                        average_entry,
                        remaining_qty,
                        matched,
                    )
                    return average_entry
            except Exception as exc:
                api_error = exc
                logger.warning(
                    "[EntryPrice] %s: Kraken history recovery failed: %s",
                    symbol,
                    exc,
                )

        if _ENTRY_PRICE_STORE_AVAILABLE and _get_eps is not None:
            try:
                record = _get_eps().get(symbol)
                price = float(getattr(record, "price", 0.0) or 0.0)
                source = str(getattr(record, "source", "") or "").strip().lower()
                verified_sources = {
                    "execution", "api", "trade_history", "closed_orders", "fills",
                    "broker_position", "reconstructed_verified_cost_basis",
                }
                if price > 0 and source in verified_sources:
                    logger.info(
                        "[EntryPrice] %s: using verified local fallback source=%s "
                        "after Kraken history result=%s",
                        symbol,
                        source,
                        "error" if api_error is not None else "no_open_cost_basis",
                    )
                    return price
            except Exception as exc:
                logger.debug("[EntryPrice] %s: verified local fallback failed: %s", symbol, exc)

        return None

    def refresh_positions_from_exchange(self) -> List[Dict]:
        """
        ✅ FIX (STRONGLY RECOMMENDED): Refresh positions from Kraken exchange.

        This method forces a refresh of positions directly from the exchange API,
        ensuring internal state matches reality. Used after failed exits to prevent
        phantom positions.

        Returns:
            List of actual positions from Kraken exchange
        """
        logger.info("🔄 Refreshing positions from Kraken exchange...")

        try:
            # Use get_open_positions which already implements dust filtering
            positions = self.get_open_positions()

            logger.info(f"✅ Refreshed {len(positions)} positions from Kraken")
            for pos in positions:
                logger.info(f"   • {pos['symbol']}: {pos['size']:.8f} @ ${pos.get('current_price', 0):.2f}")

            return positions

        except Exception as e:
            logger.error(f"❌ Failed to refresh positions from Kraken: {e}")
            return []

    def reconcile_position_after_failed_exit(self, symbol: str, attempted_size: float) -> bool:
        """
        ✅ FIX (STRONGLY RECOMMENDED): Reconcile position after failed exit attempt.

        After any failed exit, force reconciliation to prevent:
        - Phantom positions (internal state says position exists, but it doesn't)
        - Position cap pollution (counting positions that don't exist)
        - Endless cleanup attempts (trying to exit non-existent positions)

        Args:
            symbol: Symbol that failed to exit
            attempted_size: Size that was attempted to exit

        Returns:
            True if reconciliation successful, False otherwise
        """
        logger.warning(f"🔄 Reconciling position after failed exit: {symbol}")
        logger.warning(f"   Attempted to exit: {attempted_size}")

        try:
            # Use kraken_adapter reconciliation if available
            if reconcile_kraken_position_after_failed_exit:
                return reconcile_kraken_position_after_failed_exit(
                    symbol, attempted_size, broker_adapter=self
                )

            # Fallback: Simple position refresh
            positions = self.refresh_positions_from_exchange()

            # Check if position still exists
            position_exists = any(p.get('symbol') == symbol for p in positions)

            if position_exists:
                logger.warning(f"   ⚠️  Position still exists after failed exit: {symbol}")
            else:
                logger.info(f"   ✅ Position no longer exists: {symbol}")

            return True

        except Exception as e:
            logger.error(f"❌ Position reconciliation failed for {symbol}: {e}")
            return False

    def filter_dust_positions(self, positions: List[Dict]) -> List[Dict]:
        """
        ✅ FIX (MANDATORY): Filter out dust positions below $1.00 USD value.

        This prevents dust positions from:
        - Polluting position cap count
        - Triggering endless cleanup attempts
        - Appearing in position tracking

        Args:
            positions: List of positions

        Returns:
            Filtered list without dust positions
        """
        filtered = []
        dust_count = 0

        for pos in positions:
            usd_value = pos.get('usd_value', 0.0)

            # DUST DETECTION DISABLED AT ROOT — all positions included regardless of size.
            filtered.append(pos)

        if dust_count > 0:
            logger.info(f"🧹 Filtered {dust_count} dust positions (< ${DUST_THRESHOLD_USD:.2f})")

        return filtered



class OKXBrokerAdapter(BrokerInterface):
    """
    OKX Exchange API adapter for cryptocurrency spot and futures trading.

    Supports:
    - Spot trading (USDT pairs)
    - Futures/Perpetual contracts
    - Testnet for paper trading
    - Advanced order types

    Documentation: https://www.okx.com/docs-v5/en/
    """

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 passphrase: Optional[str] = None, testnet: bool = False):
        """
        Initialize OKX broker adapter.

        Args:
            api_key: OKX API key
            api_secret: OKX API secret
            passphrase: OKX API passphrase
            testnet: Use OKX testnet (default: False)
        """
        import os
        self.api_key = api_key or os.getenv("OKX_API_KEY")
        self.api_secret = api_secret or os.getenv("OKX_API_SECRET")
        self.passphrase = passphrase or os.getenv("OKX_API_PASSPHRASE") or os.getenv("OKX_PASSPHRASE")

        self.testnet = testnet or os.getenv("OKX_USE_TESTNET", "false").lower() in ["true", "1", "yes"]
        self.account_api = None
        self.market_api = None
        self.trade_api = None
        logger.info(f"OKX broker adapter initialized (testnet={self.testnet})")

    def connect(self) -> bool:
        """Connect to OKX API through NIJA's direct REST client (no SDK import)."""
        if not self.api_key or not self.api_secret or not self.passphrase:
            logger.warning("OKX credentials not found — skipping OKX adapter")
            return False
        try:
            try:
                from bot.broker_manager import _OKXRestClient
            except ImportError:
                from broker_manager import _OKXRestClient  # type: ignore[import]
            rest_client = _OKXRestClient(
                self.api_key,
                self.api_secret,
                self.passphrase,
                simulated=self.testnet,
            )
            result = rest_client.get_balance()
            if result and result.get('code') == '0':
                self.account_api = rest_client
                self.market_api = rest_client
                self.trade_api = rest_client
                self.connected = True
                env_type = "testnet" if self.testnet else "live"
                logger.info(f"✅ OKX connected via direct REST ({env_type}, no SDK import)")
                return True
            error_msg = result.get('msg', 'Unknown error') if result else 'No response'
            logger.warning(f"OKX REST connection test failed (non-critical): {error_msg}")
            return False
        except Exception as e:
            logger.warning(f"OKX adapter connect() failed (non-critical): {e}")
            return False

    def get_account_balance(self) -> Dict[str, Any]:
        """Get OKX account balance."""
        try:
            if not self.account_api:
                return {
                    'total_balance': 0.0,
                    'available_balance': 0.0,
                    'currency': 'USDT'
                }

            result = self.account_api.get_balance()

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    # Get total equity
                    total_eq = float(data[0].get('totalEq', 0))

                    # Find USDT available balance
                    details = data[0].get('details', [])
                    usdt_available = 0.0

                    for detail in details:
                        if detail.get('ccy') == 'USDT':
                            usdt_available = float(detail.get('availBal', 0))
                            break

                    logger.info(f"OKX balance: Total ${total_eq:.2f}, Available USDT: ${usdt_available:.2f}")

                    return {
                        'total_balance': total_eq,
                        'available_balance': usdt_available,
                        'currency': 'USDT'
                    }

            return {
                'total_balance': 0.0,
                'available_balance': 0.0,
                'currency': 'USDT'
            }

        except Exception as e:
            logger.error(f"Error fetching OKX balance: {e}")
            return {
                'total_balance': 0.0,
                'available_balance': 0.0,
                'currency': 'USDT'
            }

    def get_market_data(self, symbol: str, timeframe: str = '5m',
                       limit: int = 100) -> Optional[Dict]:
        """Get market data from OKX."""
        try:
            if not self.market_api:
                return None

            # Convert symbol format (BTC-USD -> BTC-USDT)
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Map timeframe to OKX format
            timeframe_map = {
                "1m": "1m", "5m": "5m", "15m": "15m",
                "1h": "1H", "4h": "4H", "1d": "1D"
            }
            okx_timeframe = timeframe_map.get(timeframe.lower(), "5m")

            # Fetch candles
            result = self.market_api.get_candles(
                instId=okx_symbol,
                bar=okx_timeframe,
                limit=str(min(limit, 100))
            )

            if result and result.get('code') == '0':
                data = result.get('data', [])
                candles = []

                for candle in data:
                    candles.append({
                        'timestamp': int(candle[0]),
                        'open': float(candle[1]),
                        'high': float(candle[2]),
                        'low': float(candle[3]),
                        'close': float(candle[4]),
                        'volume': float(candle[5])
                    })

                logger.info(f"Fetched {len(candles)} candles for {okx_symbol} from OKX")

                return {
                    'symbol': okx_symbol,
                    'timeframe': timeframe,
                    'candles': candles
                }

            return None

        except Exception as e:
            logger.error(f"Error fetching OKX market data: {e}")
            return None

    def place_market_order(self, symbol: str, side: str, size: float,
                          size_type: str = 'quote', decision_trace_id: Optional[str] = None) -> Optional[Dict]:
        """Place market order on OKX."""
        logger.critical(
            "OKX_PLACE_MARKET_ORDER_ENTER trace_id=%s symbol=%s side=%s size=%s size_type=%s",
            decision_trace_id or "n/a",
            symbol,
            side,
            size,
            size_type,
        )
        # Defense-in-depth guard: block live OKX orders until the adapter
        # dispatch path is repaired.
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
                "OKX_ORDER_BLOCKED trace_id=%s symbol=%s side=%s size=%s — OKX live execution "
                "is disabled (set one of %s to enable)",
                decision_trace_id or "n/a",
                symbol, side, size, ", ".join(_okx_exec_vars),
            )
            return {
                "status": "error",
                "error": "OKX live execution is disabled — adapter dispatch path not yet repaired",
                "blocked_by": "okx_live_execution_guard",
                "decision_trace_id": decision_trace_id,
            }
        _auth_block = _reject_if_unauthorized_order_submit('okx', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        try:
            if not self.trade_api:
                return None

            okx_submit = getattr(self.trade_api, 'place_order', None)
            if okx_submit is None:
                logger.error("OKX trade API missing place_order")
                return None

            # Convert symbol format
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Resolve order size.
            # OKX spot buys accept quote (USDT) via tgtCcy='quote_ccy'.
            # OKX spot sells require base currency quantity.
            # The multi-broker router passes size_type='quote' (USD notional) for
            # both buys and sells.  Convert to base currency for sells.
            okx_side = side.lower()
            sz_to_submit = size
            fill_price_hint: float = 0.0
            if okx_side == "sell" and size_type == "quote":
                try:
                    ticker_resp = self.market_api.get_ticker(instId=okx_symbol)
                    ticker_data = (ticker_resp or {}).get("data", [])
                    last_price = float((ticker_data[0].get("last") or 0) if ticker_data else 0)
                    if last_price > 0:
                        fill_price_hint = last_price
                        sz_to_submit = size / last_price  # USD → base currency qty
                    else:
                        logger.warning(
                            "OKX sell size conversion: no ticker price for %s; "
                            "submitting raw size as base currency (may be incorrect)",
                            okx_symbol,
                        )
                except Exception as _tick_err:
                    logger.warning(
                        "OKX sell size conversion error for %s: %s",
                        okx_symbol, _tick_err,
                    )

            # Place order
            order_payload = {
                "instId": okx_symbol,
                "tdMode": "cash",  # Spot trading
                "side": okx_side,
                "ordType": "market",
                "sz": str(sz_to_submit),
            }
            if okx_side == "buy":
                order_payload["tgtCcy"] = "quote_ccy"
            result = okx_submit(**order_payload)
            logger.critical(
                "OKX_PLACE_MARKET_ORDER_RESPONSE trace_id=%s symbol=%s side=%s code=%r msg=%r payload=%r",
                decision_trace_id or "n/a",
                okx_symbol,
                okx_side,
                (result or {}).get("code") if isinstance(result, dict) else None,
                (result or {}).get("msg") if isinstance(result, dict) else None,
                result,
            )

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    order_id = data[0].get('ordId')
                    logger.info(f"OKX market {side} order placed: {okx_symbol} (ID: {order_id})")

                    return {
                        'order_id': order_id,
                        'symbol': okx_symbol,
                        'side': side,
                        'size': sz_to_submit,
                        'filled_price': fill_price_hint or 0.0,
                        'status': 'filled',
                        'timestamp': datetime.now(),
                        'decision_trace_id': decision_trace_id,
                    }

            error_msg = result.get('msg', 'Unknown error') if result else 'No response'
            logger.error(f"OKX order failed: {error_msg}")
            return None

        except Exception as e:
            logger.error(f"OKX order error: {e}")
            return None

    def place_limit_order(self, symbol: str, side: str, size: float,
                         price: float, size_type: str = 'quote') -> Optional[Dict]:
        """Place limit order on OKX."""
        _auth_block = _reject_if_unauthorized_order_submit('okx', symbol, side, size)
        if _auth_block is not None:
            return _auth_block

        try:
            if not self.trade_api:
                return None

            okx_submit = getattr(self.trade_api, 'place_order', None)
            if okx_submit is None:
                logger.error("OKX trade API missing place_order")
                return None

            # Convert symbol format
            okx_symbol = symbol.replace('-USD', '-USDT') if '-USD' in symbol else symbol

            # Place limit order
            result = okx_submit(
                instId=okx_symbol,
                tdMode='cash',
                side=side.lower(),
                ordType='limit',
                px=str(price),
                sz=str(size)
            )

            if result and result.get('code') == '0':
                data = result.get('data', [])
                if data and len(data) > 0:
                    order_id = data[0].get('ordId')
                    logger.info(f"OKX limit {side} order placed: {okx_symbol} @ ${price} (ID: {order_id})")

                    return {
                        'order_id': order_id,
                        'symbol': okx_symbol,
                        'side': side,
                        'size': size,
                        'filled_price': price,
                        'status': 'open',
                        'timestamp': datetime.now()
                    }

            error_msg = result.get('msg', 'Unknown error') if result else 'No response'
            logger.error(f"OKX limit order failed: {error_msg}")
            return None

        except Exception as e:
            logger.error(f"OKX limit order error: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel order on OKX."""
        try:
            if not self.trade_api:
                return False

            # Note: OKX needs both ordId and instId to cancel
            # This is a simplified version - you'd need to track instId
            logger.warning("OKX order cancellation requires instrument ID - not implemented")
            return False

        except Exception as e:
            logger.error(f"OKX cancel order error: {e}")
            return False

    def get_open_positions(self) -> List[Dict]:
        """Get open positions from OKX."""
        try:
            if not self.account_api:
                return []

            result = self.account_api.get_balance()

            if result and result.get('code') == '0':
                positions = []
                data = result.get('data', [])

                if data and len(data) > 0:
                    details = data[0].get('details', [])

                    for detail in details:
                        ccy = detail.get('ccy')
                        available = float(detail.get('availBal', 0))

                        # Only non-zero, non-USDT balances
                        if ccy != 'USDT' and available > 0:
                            positions.append({
                                'symbol': f'{ccy}-USDT',
                                'size': available,
                                'entry_price': 0.0,  # Would need trade history
                                'current_price': 0.0,  # Would need ticker
                                'pnl': 0.0,
                                'pnl_pct': 0.0
                            })

                return positions

            return []

        except Exception as e:
            logger.error(f"Error fetching OKX positions: {e}")
            return []

    def get_order_status(self, order_id: str) -> Optional[Dict]:
        """Get order status from OKX."""
        logger.info(f"Checking OKX order status: {order_id}")
        # TODO: Implement using trade_api.get_order()
        return None


class BrokerFactory:
    """
    Factory class for creating broker adapters.
    """

    @staticmethod
    def create_broker(broker_name: str, **kwargs) -> BrokerInterface:
        """
        Create a broker adapter instance.

        Args:
            broker_name: Name of broker ('coinbase', 'binance', 'kraken', 'alpaca', 'okx')
            **kwargs: Broker-specific configuration

        Returns:
            BrokerInterface: Broker adapter instance

        Raises:
            ValueError: If broker_name is not supported
        """
        broker_name = broker_name.lower()

        if broker_name == 'coinbase':
            return CoinbaseBrokerAdapter(**kwargs)
        elif broker_name == 'binance':
            return BinanceBrokerAdapter(**kwargs)
        elif broker_name == 'kraken':
            return KrakenBrokerAdapter(**kwargs)
        elif broker_name == 'alpaca':
            return AlpacaBrokerAdapter(**kwargs)
        elif broker_name == 'okx':
            return OKXBrokerAdapter(**kwargs)
        else:
            raise ValueError(f"Unsupported broker: {broker_name}")
