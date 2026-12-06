"""
NIJA ECEL (Execution Contract Enforcement Layer)
=================================================

ECEL is a pre-trade compiler that converts a high-level order intent into an
exchange-valid order payload with deterministic rejection reasons.

Goals
-----
1. Maintain a canonical Coinbase + Kraken contract schema map.
2. Compile quantity and price to exchange step-size and precision rules.
3. Produce deterministic compiler outputs for broker-native payload mapping.
"""

from __future__ import annotations

import logging
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN, ROUND_UP, InvalidOperation
from typing import Dict, Optional, Tuple
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

logger = logging.getLogger("nija.ecel")


@dataclass(frozen=True)
class ContractRule:
    """Canonical exchange contract rule for one broker/symbol pair."""

    broker: str
    symbol: str
    base_asset: str
    quote_asset: str
    min_notional_usd: float
    min_base_size: float
    base_step_size: float
    price_step_size: float
    base_precision: int
    price_precision: int
    max_base_size: Optional[float] = None


@dataclass
class CompileRequest:
    """High-level pre-trade request consumed by ECEL."""

    broker: str
    symbol: str
    side: str
    order_type: str
    desired_notional_usd: float
    sizing_mode: Optional[str] = None
    desired_units: Optional[float] = None
    unit_type: Optional[str] = None
    leverage: Optional[int] = None
    reduce_only: Optional[bool] = None
    margin_mode: Optional[str] = None
    intent_type: Optional[str] = None
    price_hint_usd: Optional[float] = None
    account_id: str = "default"
    position_effect: Optional[str] = None
    owned_base_qty: Optional[float] = None


@dataclass
class CompiledOrder:
    """Immutable execution truth produced by ECEL — the single source of valid order facts."""

    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    valid: bool
    reason: Optional[str] = None


@dataclass
class CompileResult:
    """Output of ECEL compile pass."""

    accepted: bool
    reason: str
    broker: str
    symbol: str
    side: str = ""
    compiled_notional_usd: float = 0.0
    compiled_base_size: Optional[float] = None
    compiled_price_usd: Optional[float] = None
    reservation_id: Optional[str] = None
    rule: Optional[ContractRule] = None
    diagnostics: Dict[str, float] = field(default_factory=dict)
    compiled_order: Optional[CompiledOrder] = None



_PUBLIC_SCHEMA_ENDPOINTS = frozenset({
    "https://api.exchange.coinbase.com/products",
    "https://api.kraken.com/0/public/AssetPairs",
})
_MAX_SCHEMA_BYTES = 5 * 1024 * 1024


class _NoSchemaRedirect(HTTPRedirectHandler):
    """Do not accept contract constraints from any redirected location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        return None


class ContractSchemaMap:
    """Canonical symbol constraints map for Coinbase and Kraken."""

    def __init__(self) -> None:
        self._rules: Dict[Tuple[str, str], ContractRule] = {}
        self._lock = threading.Lock()
        self._last_refresh_ts: float = 0.0
        self._refresh_interval_s: float = float(os.getenv("ECEL_SCHEMA_REFRESH_INTERVAL_S", "900"))
        self._http_timeout_s: float = float(os.getenv("ECEL_SCHEMA_HTTP_TIMEOUT_S", "5"))
        self._live_refresh_enabled: bool = (
            os.getenv("ECEL_ENABLE_LIVE_SCHEMA_REFRESH", "true").strip().lower() in ("1", "true", "yes")
        )
        self._last_refresh_result: Dict[str, int] = {"coinbase": 0, "kraken": 0}
        self._last_refresh_error: str = ""
        self._seed_defaults()

    def get_rule(self, broker: str, symbol: str) -> Optional[ContractRule]:
        key = (self._norm_broker(broker), self._norm_symbol(symbol))
        with self._lock:
            rule = self._rules.get(key)
            if rule is not None:
                return rule
            # Try alias translation (Kraken XBT <-> BTC)
            alias_symbol = self._alias_symbol(self._norm_broker(broker), key[1])
            return self._rules.get((key[0], alias_symbol))

    def upsert_rule(self, rule: ContractRule) -> None:
        key = (self._norm_broker(rule.broker), self._norm_symbol(rule.symbol))
        with self._lock:
            self._rules[key] = rule

    def as_dict(self) -> Dict[str, Dict[str, dict]]:
        out: Dict[str, Dict[str, dict]] = {}
        with self._lock:
            for (broker, symbol), rule in self._rules.items():
                out.setdefault(broker, {})[symbol] = {
                    "base_asset": rule.base_asset,
                    "quote_asset": rule.quote_asset,
                    "min_notional_usd": rule.min_notional_usd,
                    "min_base_size": rule.min_base_size,
                    "base_step_size": rule.base_step_size,
                    "price_step_size": rule.price_step_size,
                    "base_precision": rule.base_precision,
                    "price_precision": rule.price_precision,
                    "max_base_size": rule.max_base_size,
                }
        return out

    def refresh_if_due(self, target_broker: Optional[str] = None) -> None:
        """Refresh live schemas when stale; no-op when disabled."""
        if not self._live_refresh_enabled:
            return

        now = time.time()
        if (now - self._last_refresh_ts) < self._refresh_interval_s:
            return
        self.refresh_from_public_endpoints(target_broker=target_broker)

    def refresh_from_public_endpoints(self, target_broker: Optional[str] = None) -> Dict[str, int]:
        """Fetch public market metadata and update canonical schema map.

        Uses unauthenticated endpoints only; failures never clear existing rules.
        """
        target = (target_broker or "").strip().lower()
        updated = {"coinbase": 0, "kraken": 0}

        try:
            if target in ("", "coinbase"):
                updated["coinbase"] = self._refresh_coinbase()
            if target in ("", "kraken"):
                updated["kraken"] = self._refresh_kraken()
            self._last_refresh_ts = time.time()
            self._last_refresh_result = updated.copy()
            self._last_refresh_error = ""
        except Exception as exc:
            self._last_refresh_error = str(exc)
            logger.warning("ECEL schema refresh failed: %s", exc)

        if updated["coinbase"] or updated["kraken"]:
            logger.info(
                "ECEL schema refresh complete | coinbase=%d rules | kraken=%d rules",
                updated["coinbase"],
                updated["kraken"],
            )
        return updated

    def get_refresh_health(self) -> Dict[str, object]:
        """Return last refresh timestamps/results for observability."""
        with self._lock:
            coinbase_rules = sum(1 for (broker, _symbol) in self._rules.keys() if broker == "coinbase")
            kraken_rules = sum(1 for (broker, _symbol) in self._rules.keys() if broker == "kraken")
        return {
            "enabled": self._live_refresh_enabled,
            "last_refresh_ts": self._last_refresh_ts,
            "last_refresh_result": dict(self._last_refresh_result),
            "last_refresh_error": self._last_refresh_error,
            "configured_interval_s": self._refresh_interval_s,
            "coinbase_rules": coinbase_rules,
            "kraken_rules": kraken_rules,
        }

    @staticmethod
    def _norm_broker(broker: str) -> str:
        return (broker or "unknown").strip().lower()

    @staticmethod
    def _norm_symbol(symbol: str) -> str:
        s = (symbol or "").strip().upper()
        return s.replace("/", "-")

    @staticmethod
    def _alias_symbol(broker: str, symbol: str) -> str:
        if broker == "kraken":
            return symbol.replace("BTC", "XBT") if "BTC" in symbol else symbol.replace("XBT", "BTC")
        return symbol

    @staticmethod
    def _parse_precision_from_step(step: float) -> int:
        d = Decimal(str(step)).normalize()
        exponent = d.as_tuple().exponent
        if not isinstance(exponent, int):
            return 0
        return max(0, -exponent)

    @staticmethod
    def _safe_float(value: object, fallback: float = 0.0) -> float:
        try:
            return float(str(value))
        except Exception:
            return fallback

    @staticmethod
    def _normalise_kraken_asset(asset: str) -> str:
        x = (asset or "").upper()
        if x.startswith(("X", "Z")) and len(x) > 3:
            x = x[1:]
        if x == "XBT":
            return "XBT"
        if x == "XXBT":
            return "XBT"
        return x

    def _fetch_json(self, url: str) -> Optional[dict]:
        if url not in _PUBLIC_SCHEMA_ENDPOINTS:
            return None
        try:
            req = Request(
                url,
                headers={
                    "User-Agent": "NIJA-ECEL/1.0",
                    "Accept": "application/json",
                },
            )
            opener = build_opener(_NoSchemaRedirect())
            with opener.open(req, timeout=self._http_timeout_s) as response:
                if response.status != 200:
                    return None
                payload = response.read(_MAX_SCHEMA_BYTES + 1)
            if len(payload) > _MAX_SCHEMA_BYTES:
                return None
            return json.loads(payload)
        except (URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            logger.debug("ECEL schema fetch failed for %s: %s", url, exc)
            return None

    def _refresh_coinbase(self) -> int:
        data = self._fetch_json("https://api.exchange.coinbase.com/products")
        if not isinstance(data, list):
            return 0

        updated = 0
        for p in data:
            if not isinstance(p, dict):
                continue

            symbol = self._norm_symbol(str(p.get("id") or ""))
            base = str(p.get("base_currency") or "").upper()
            quote = str(p.get("quote_currency") or "").upper()
            if not symbol or not base or not quote:
                continue

            if quote not in ("USD", "USDC"):
                continue

            min_base = self._safe_float(p.get("base_min_size"), 0.0)
            base_step = self._safe_float(p.get("base_increment"), min_base or 0.00000001)
            price_step = self._safe_float(p.get("quote_increment"), 0.01)
            min_notional = self._safe_float(p.get("min_market_funds"), 1.0)

            rule = ContractRule(
                broker="coinbase",
                symbol=symbol,
                base_asset=base,
                quote_asset=quote,
                min_notional_usd=max(1.0, min_notional),
                min_base_size=max(base_step, min_base, 0.0),
                base_step_size=max(base_step, 1e-12),
                price_step_size=max(price_step, 1e-12),
                base_precision=self._parse_precision_from_step(max(base_step, 1e-12)),
                price_precision=self._parse_precision_from_step(max(price_step, 1e-12)),
            )
            self.upsert_rule(rule)
            updated += 1
        return updated

    def _refresh_kraken(self) -> int:
        data = self._fetch_json("https://api.kraken.com/0/public/AssetPairs")
        if not isinstance(data, dict):
            return 0
        result = data.get("result")
        if not isinstance(result, dict):
            return 0

        updated = 0
        for pair_info in result.values():
            if not isinstance(pair_info, dict):
                continue

            wsname = str(pair_info.get("wsname") or "")
            altname = str(pair_info.get("altname") or "")
            symbol_src = wsname if wsname else altname
            if not symbol_src:
                continue

            symbol = self._norm_symbol(symbol_src)
            if "-" not in symbol and "/" in symbol_src:
                symbol = self._norm_symbol(symbol_src.replace("/", "-"))

            base = self._normalise_kraken_asset(str(pair_info.get("base") or ""))
            quote = self._normalise_kraken_asset(str(pair_info.get("quote") or ""))
            if quote not in ("USD", "USDC", "ZUSD"):
                continue
            if quote == "ZUSD":
                quote = "USD"

            min_base = self._safe_float(pair_info.get("ordermin"), 0.0)
            min_notional = self._safe_float(pair_info.get("costmin"), 10.0)

            lot_decimals = int(self._safe_float(pair_info.get("lot_decimals"), 8))
            pair_decimals = int(self._safe_float(pair_info.get("pair_decimals"), 2))

            base_step = 10 ** (-max(0, lot_decimals))
            price_step = 10 ** (-max(0, pair_decimals))

            rule = ContractRule(
                broker="kraken",
                symbol=symbol,
                base_asset=base,
                quote_asset=quote,
                min_notional_usd=max(10.0, min_notional),
                min_base_size=max(min_base, base_step),
                base_step_size=base_step,
                price_step_size=price_step,
                base_precision=max(0, lot_decimals),
                price_precision=max(0, pair_decimals),
            )
            self.upsert_rule(rule)
            updated += 1
        return updated

    def _seed_defaults(self) -> None:
        # Coinbase samples (step/precision values chosen conservatively).
        defaults = [
            ContractRule("coinbase", "BTC-USD", "BTC", "USD", 1.0, 0.00000001, 0.00000001, 0.01, 8, 2),
            ContractRule("coinbase", "ETH-USD", "ETH", "USD", 1.0, 0.0000001, 0.0000001, 0.01, 7, 2),
            ContractRule("coinbase", "SOL-USD", "SOL", "USD", 1.0, 0.0001, 0.0001, 0.001, 4, 3),
            ContractRule("coinbase", "XRP-USD", "XRP", "USD", 1.0, 0.1, 0.1, 0.0001, 1, 4),
            ContractRule("coinbase", "ADA-USD", "ADA", "USD", 1.0, 0.1, 0.1, 0.0001, 1, 4),
            # Kraken samples (harder min notional floor).
            ContractRule("kraken", "XBT-USD", "XBT", "USD", 10.0, 0.00001, 0.00001, 0.1, 5, 1),
            ContractRule("kraken", "ETH-USD", "ETH", "USD", 10.0, 0.0001, 0.0001, 0.1, 4, 1),
            ContractRule("kraken", "SOL-USD", "SOL", "USD", 10.0, 0.001, 0.001, 0.01, 3, 2),
            ContractRule("kraken", "XRP-USD", "XRP", "USD", 10.0, 1.0, 1.0, 0.0001, 0, 4),
            ContractRule("kraken", "ADA-USD", "ADA", "USD", 10.0, 1.0, 1.0, 0.0001, 0, 4),
        ]
        for rule in defaults:
            self.upsert_rule(rule)


class PreTradeBalanceReservationSystem:
    """Thin wrapper over CapitalReservationManager with deterministic IDs."""

    def __init__(self) -> None:
        self._crm = self._load_crm()

    def reserve(
        self,
        account_id: str,
        broker: str,
        symbol: str,
        amount_usd: float,
        total_balance_usd: float,
    ) -> Tuple[bool, str, Optional[str]]:
        if self._crm is None:
            return True, "reservation-bypassed", None

        can_open, message, _details = self._crm.can_open_position(
            total_balance=total_balance_usd,
            new_position_size=amount_usd,
            account_id=account_id,
        )
        if not can_open:
            return False, message, None

        reservation_id = f"ecel-{uuid.uuid4().hex[:16]}"
        ok = self._crm.reserve_capital(
            position_id=reservation_id,
            amount=amount_usd,
            symbol=symbol,
            account_id=account_id,
            broker=broker,
        )
        if not ok:
            return False, "failed to persist capital reservation", None
        return True, "reserved", reservation_id

    def release(self, reservation_id: Optional[str]) -> None:
        if not reservation_id or self._crm is None:
            return
        self._crm.release_capital(reservation_id)

    @staticmethod
    def _load_crm():
        try:
            from bot.capital_reservation_manager import get_capital_reservation_manager
        except ImportError:
            try:
                from capital_reservation_manager import get_capital_reservation_manager
            except ImportError:
                logger.warning("ECEL: capital reservation manager unavailable")
                return None
        try:
            return get_capital_reservation_manager()
        except Exception as exc:
            logger.warning("ECEL: capital reservation manager failed to initialise: %s", exc)
            return None


class PrecisionCompiler:
    """Compiles base size and price onto broker-supported grids."""

    @staticmethod
    def compile_base_size(raw_base_size: float, rule: ContractRule) -> float:
        raw = Decimal(str(max(0.0, raw_base_size)))
        step = Decimal(str(rule.base_step_size))
        if step <= 0:
            return round(float(raw), rule.base_precision)

        units = (raw / step).to_integral_value(rounding=ROUND_DOWN)
        compiled = (units * step).quantize(Decimal(10) ** -rule.base_precision, rounding=ROUND_DOWN)
        return float(compiled)

    @staticmethod
    def compile_price(raw_price: float, side: str, rule: ContractRule) -> float:
        raw = Decimal(str(max(0.0, raw_price)))
        step = Decimal(str(rule.price_step_size))
        if step <= 0:
            return round(float(raw), rule.price_precision)

        rounding = ROUND_UP if side.lower() == "sell" else ROUND_DOWN
        units = (raw / step).to_integral_value(rounding=rounding)
        compiled = (units * step).quantize(Decimal(10) ** -rule.price_precision, rounding=rounding)
        return float(compiled)


# ---------------------------------------------------------------------------
# Compiler constants
# ---------------------------------------------------------------------------
_FEE_RATE: Decimal = Decimal(os.getenv("ECEL_FEE_RATE", "0.006"))          # 0.6% worst-case taker fee


class ECELExecutionCompiler:
    """Main ECEL facade consumed by execution pipeline."""

    def __init__(self) -> None:
        self.schema = ContractSchemaMap()
        self.precision = PrecisionCompiler()
        self._require_price_hint = os.getenv("ECEL_REQUIRE_PRICE_HINT", "true").strip().lower() in (
            "1", "true", "yes"
        )

    @staticmethod
    def _to_decimal(value: float) -> Decimal:
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")

    @staticmethod
    def _reject(
        reason_code: str,
        broker: str,
        symbol: str,
        side: str,
        rule: Optional[ContractRule],
        **diag: object,
    ) -> "CompileResult":
        """Log a structured ECEL rejection and return a rejected CompileResult."""
        diag_lines = "  ".join(f"• {k}: {v}" for k, v in diag.items())
        logger.warning(
            "❌ ECEL REJECT\n"
            "   • symbol: %s\n"
            "   • reason: %s\n"
            "   %s",
            symbol,
            reason_code,
            diag_lines,
        )
        return CompileResult(
            accepted=False,
            reason=reason_code,
            broker=broker,
            symbol=symbol,
            side=side,
            rule=rule,
            compiled_order=CompiledOrder(
                symbol=symbol,
                side=side,
                qty=Decimal("0"),
                price=Decimal("0"),
                valid=False,
                reason=reason_code,
            ),
        )

    @staticmethod
    def _preflight_assert(
        qty: Decimal,
        price: Decimal,
        base_step: Decimal,
        price_step: Decimal,
        min_qty: Decimal,
        min_notional: Decimal,
    ) -> Optional[str]:
        """Return a rejection code string if any invariant is violated, else None."""
        if qty <= 0 or price <= 0:
            return "ZERO_QTY_OR_PRICE"
        if base_step > 0 and (qty % base_step).normalize() != Decimal("0"):
            return "BASE_STEP_MISALIGNED"
        if price_step > 0 and (price % price_step).normalize() != Decimal("0"):
            return "PRICE_STEP_MISALIGNED"
        if qty < min_qty:
            return "DUST_ORDER"
        if qty * price < min_notional:
            return "BELOW_MIN_NOTIONAL"
        return None

    @staticmethod
    def _is_grid_aligned(value: float, step: float, precision: int) -> bool:
        v = Decimal(str(value)).quantize(Decimal(10) ** -precision)
        s = Decimal(str(step))
        if s <= 0:
            return True
        remainder = (v % s).normalize()
        return remainder == Decimal("0")

    # Known quote assets used to split no-separator symbols (e.g. ADAUSD → ADA-USD).
    # Ordered longest-first so that USDC is matched before USD.
    _KNOWN_QUOTE_ASSETS = ("USDC", "USDT", "USD", "BTC", "ETH", "EUR", "GBP", "ZUSD")

    # Kraken's legacy REST pair ids use exchange-specific asset prefixes
    # (for example XETHZUSD).  These are identity aliases for canonical ECEL
    # contracts, not separate instruments or contract rules.
    _KRAKEN_LEGACY_BASE_ALIASES = {
        "XETH": "ETH",
        "XXBT": "XBT",
        "XXRP": "XRP",
    }

    @staticmethod
    def _canonicalize_kraken_legacy_symbol(symbol: str, broker: str) -> str:
        """Translate known Kraken REST pair ids to existing ECEL symbols.

        Only exact, known Kraken legacy asset prefixes are rewritten. Unknown
        broker-native ids remain unchanged and therefore continue to fail closed
        if no canonical contract rule exists.
        """
        if (broker or "").strip().lower() != "kraken":
            return symbol

        raw = (symbol or "").strip().upper()
        if not raw or "-" in raw or "/" in raw:
            return raw

        for raw_quote, canonical_quote in (("ZUSD", "USD"), ("USD", "USD")):
            if not raw.endswith(raw_quote) or len(raw) <= len(raw_quote):
                continue
            raw_base = raw[: -len(raw_quote)]
            canonical_base = ECELExecutionCompiler._KRAKEN_LEGACY_BASE_ALIASES.get(raw_base)
            if canonical_base:
                return f"{canonical_base}-{canonical_quote}"
        return raw

    @staticmethod
    def _split_no_separator_symbol(symbol: str) -> str:
        """Attempt to insert a dash separator into a symbol that has none.

        Tries each known quote asset as a suffix match.  For example:
          ``ADAUSD``  → ``ADA-USD``
          ``BTCUSDC`` → ``BTC-USDC``
          ``XBTUSD``  → ``XBT-USD``

        Returns the original symbol unchanged when no known quote suffix is found.
        """
        for quote in ECELExecutionCompiler._KNOWN_QUOTE_ASSETS:
            if symbol.endswith(quote) and len(symbol) > len(quote):
                base = symbol[: -len(quote)]
                if base:
                    return f"{base}-{quote}"
        return symbol

    @staticmethod
    def _normalize_symbol(raw_symbol: str, broker: str) -> str:
        """Normalize a raw symbol string to the canonical SYMBOL-ASSET format.

        Handles canonical, slash-separated, generic no-separator, and known
        Kraken legacy REST pair ids without inventing duplicate contract rules.
        """
        s = (raw_symbol or "").strip().upper()

        # Kraken legacy ids must be translated before generic suffix splitting;
        # otherwise XETHZUSD becomes XETHZ-USD and misses the existing ETH-USD
        # contract even though both names identify the same Kraken market.
        kraken_canonical = ECELExecutionCompiler._canonicalize_kraken_legacy_symbol(s, broker)
        if kraken_canonical != s:
            return kraken_canonical

        # Normalise slash-separated form first.
        s = s.replace("/", "-")
        # If still no dash, attempt to infer the separator from known quote assets.
        if "-" not in s:
            s = ECELExecutionCompiler._split_no_separator_symbol(s)
        return s

    def compile(self, req: CompileRequest) -> CompileResult:
        broker = (req.broker or "coinbase").lower()
        side = (req.side or "").strip().lower()
        order_type = (req.order_type or "MARKET").strip().upper()

        if side not in ("buy", "sell"):
            # Use a best-effort normalized symbol for the rejection log only.
            _sym_for_reject = self._normalize_symbol(req.symbol, broker)
            return self._reject("UNSUPPORTED_SIDE", broker, _sym_for_reject, side, None, side=req.side)

        # Normalize the symbol first so that slash-separated (e.g. ADA/USD) and
        # no-separator (e.g. ADAUSD) forms are canonicalized to ADA-USD before
        # any format validation.
        symbol = self._normalize_symbol(req.symbol, broker)
        logger.info(
            "[ECEL compile] DIAG: symbol normalization | raw=%r normalized=%r broker=%s",
            req.symbol,
            symbol,
            broker,
        )

        # Validate that the normalized symbol contains a dash separator.
        # ADA-USD, ADA/USD, and ADAUSD are all accepted (the latter two are
        # normalized above).  Only truly unrecognisable formats are rejected.
        if "-" not in symbol:
            logger.warning(
                "[ECEL compile] DIAG: INVALID_SYMBOL_FORMAT rejected | "
                "req.symbol=%r normalized=%r broker=%s — "
                "accepted formats: 'ADA-USD' (dash), 'ADA/USD' (slash), 'ADAUSD' (no-sep with known quote suffix)",
                req.symbol,
                symbol,
                broker,
            )
            return self._reject("INVALID_SYMBOL_FORMAT", broker, symbol, side, None, raw_symbol=req.symbol)

        if order_type not in ("MARKET", "LIMIT"):
            return self._reject("UNSUPPORTED_ORDER_TYPE", broker, symbol, side, None, order_type=order_type)

        # Keep schema data fresh from public endpoints without blocking every call.
        self.schema.refresh_if_due(target_broker=broker)

        rule = self.schema.get_rule(broker, symbol)
        if rule is None:
            return self._reject("NO_CONTRACT_RULE", broker, symbol, side, None, attempted_broker=broker)

        desired_notional = self._to_decimal(req.desired_notional_usd)
        if desired_notional <= 0:
            return self._reject("ZERO_NOTIONAL", broker, symbol, side, rule,
                                desired_notional_usd=req.desired_notional_usd)

        # ---------------------------------------------------------------------------
        # Step 1: Establish working notional (at least min notional)
        # ---------------------------------------------------------------------------
        # A closing SELL is sized by the authoritative owned quantity, never by
        # the venue minimum.  Bumping a closing sell up to ``min_notional_usd``
        # or ``min_base_size`` would oversell the position (or open a short).
        is_closing_sell = bool(
            side == "sell"
            and (
                bool(req.reduce_only)
                or str(req.intent_type or "").strip().lower() in ("exit", "reduce")
                or str(req.position_effect or "").strip().lower() in ("close", "reduce")
            )
        )
        owned_base_qty = self._to_decimal(req.owned_base_qty) if req.owned_base_qty else None
        if owned_base_qty is not None and owned_base_qty <= 0:
            owned_base_qty = None

        if (req.sizing_mode or "").lower() == "units" and req.desired_units is not None:
            raw_units = self._to_decimal(req.desired_units)
            if raw_units <= 0:
                return self._reject("ZERO_UNITS", broker, symbol, side, rule, desired_units=req.desired_units)
            compiled_notional = float(raw_units * self._to_decimal(req.price_hint_usd or 0.0))
        elif is_closing_sell:
            # Never inflate a position-reducing sell.
            compiled_notional = float(desired_notional)
        else:
            compiled_notional = float(max(desired_notional, self._to_decimal(rule.min_notional_usd)))

        compiled_price: Optional[float] = None
        compiled_base: Optional[float] = None

        if req.price_hint_usd is None or req.price_hint_usd <= 0:
            return self._reject(
                "PRICE_HINT_REQUIRED", broker, symbol, side, rule,
                price_hint=req.price_hint_usd,
            )

        # ---------------------------------------------------------------------------
        # Step 2: Compile price to exchange tick grid
        # ---------------------------------------------------------------------------
        compiled_price = self.precision.compile_price(req.price_hint_usd, side, rule)
        if compiled_price <= 0:
            return self._reject("INVALID_COMPILED_PRICE", broker, symbol, side, rule,
                                compiled_price=compiled_price)

        # ---------------------------------------------------------------------------
        # Step 3: Derive raw base quantity
        # ---------------------------------------------------------------------------
        raw_base = compiled_notional / max(compiled_price, 1e-12)
        compiled_base = self.precision.compile_base_size(raw_base, rule)

        # ── Oversell guard ────────────────────────────────────────────────
        # A closing SELL can never be rounded or increased above the
        # authoritative owned quantity.
        if is_closing_sell and owned_base_qty is not None:
            owned_float = float(owned_base_qty)
            if compiled_base > owned_float:
                compiled_base = self.precision.compile_base_size(owned_float, rule)
            if compiled_base < rule.min_base_size:
                # Do NOT increase to min_base_size: that would oversell or open
                # a short.  Preserve the position for later reconciliation.
                return self._reject(
                    "BELOW_MINIMUM_EXIT_NON_EXECUTABLE", broker, symbol, side, rule,
                    owned_qty=owned_float,
                    minimum_qty=rule.min_base_size,
                    attempted_qty=compiled_base,
                    reason_detail=(
                        "owned quantity is below the venue minimum; the exit is withheld, "
                        "the quantity is never increased to the minimum, and the position "
                        "is preserved for later reconciliation"
                    ),
                )
        elif not is_closing_sell:
            # New positions need a small base-quantity reserve above the venue
            # minimum.  Entering at the exact floor can become uncloseable when
            # a venue deducts base-denominated fees or precision truncates the
            # acquired quantity.  Closing orders are never increased here.
            try:
                reserve_pct = float(os.environ.get(
                    "NIJA_ENTRY_EXIT_QTY_RESERVE_PCT",
                    os.environ.get("NIJA_KRAKEN_PAIR_MIN_BASE_BUFFER_PCT", "0.03")
                    if broker == "kraken" else "0.01",
                ))
            except (TypeError, ValueError, OverflowError):
                reserve_pct = 0.03 if broker == "kraken" else 0.01
            reserve_pct = min(0.25, max(0.0, reserve_pct))
            reserve_qty = rule.min_base_size * (1.0 + reserve_pct)
            if compiled_base < reserve_qty:
                compiled_base = self.precision.compile_base_size(reserve_qty, rule)
                if compiled_base <= rule.min_base_size and reserve_pct > 0.0:
                    compiled_base = self.precision.compile_base_size(
                        reserve_qty + max(rule.base_step_size, 10 ** (-rule.base_precision)),
                        rule,
                    )

        # Max-size guard
        if rule.max_base_size is not None and compiled_base > rule.max_base_size:
            return self._reject(
                "EXCEEDS_MAX_BASE_SIZE", broker, symbol, side, rule,
                compiled_base=compiled_base,
                max_base_size=rule.max_base_size,
            )

        # ---------------------------------------------------------------------------
        # Step 4: Dust prevention — hard floor at min_base_size
        # ---------------------------------------------------------------------------
        if compiled_base < rule.min_base_size:
            return self._reject(
                "DUST_ORDER", broker, symbol, side, rule,
                attempted_qty=compiled_base,
                min_required=rule.min_base_size,
            )

        # ---------------------------------------------------------------------------
        # Step 5: Recompute final notional
        # ---------------------------------------------------------------------------
        compiled_notional = float(
            Decimal(str(compiled_base)) * Decimal(str(compiled_price))
        )

        # ---------------------------------------------------------------------------
        # Step 6: Min-notional gate
        # ---------------------------------------------------------------------------
        if compiled_notional < rule.min_notional_usd:
            return self._reject(
                "BELOW_MIN_NOTIONAL", broker, symbol, side, rule,
                attempted_qty=compiled_base,
                compiled_notional=compiled_notional,
                min_notional=rule.min_notional_usd,
            )

        # ---------------------------------------------------------------------------
        # Step 7: Pre-flight assertion — deterministic compile invariant checks
        # ---------------------------------------------------------------------------
        pf_err = self._preflight_assert(
            qty=Decimal(str(compiled_base)),
            price=Decimal(str(compiled_price)),
            base_step=Decimal(str(rule.base_step_size)),
            price_step=Decimal(str(rule.price_step_size)),
            min_qty=Decimal(str(rule.min_base_size)),
            min_notional=Decimal(str(rule.min_notional_usd)),
        )
        if pf_err is not None:
            return self._reject(
                pf_err, broker, symbol, side, rule,
                qty=compiled_base,
                price=compiled_price,
            )

        # ---------------------------------------------------------------------------
        # Step 8: Build immutable CompiledOrder — the single execution truth
        # ---------------------------------------------------------------------------
        compiled_order = CompiledOrder(
            symbol=symbol,
            side=side,
            qty=Decimal(str(compiled_base)),
            price=Decimal(str(compiled_price)),
            valid=True,
            reason=None,
        )

        logger.info(
            "✅ ECEL ACCEPTED | %s %s  qty=%s  price=%s  notional=$%.4f",
            side.upper(), symbol,
            compiled_order.qty, compiled_order.price,
            compiled_notional,
        )

        return CompileResult(
            accepted=True,
            reason="ACCEPTED",
            broker=broker,
            symbol=symbol,
            side=side,
            compiled_notional_usd=compiled_notional,
            compiled_base_size=compiled_base,
            compiled_price_usd=compiled_price,
            reservation_id=None,
            rule=rule,
            compiled_order=compiled_order,
            diagnostics={
                "min_notional_usd": rule.min_notional_usd,
                "min_base_size": rule.min_base_size,
                "base_step_size": rule.base_step_size,
                "price_step_size": rule.price_step_size,
                "fee_rate": float(_FEE_RATE),
            },
        )

    def release_reservation(self, reservation_id: Optional[str]) -> None:
        _ = reservation_id


_INSTANCE: Optional[ECELExecutionCompiler] = None
_INSTANCE_LOCK = threading.Lock()

# Module-level idempotency guard (double-protection alongside InitRegistry).
_initialized: bool = False


def initialize_ecel() -> None:
    """Idempotent ECEL initialization entry-point.

    Called once by run_bootstrap() via InitRegistry.run_once("ECEL", initialize_ecel).
    Safe to call multiple times — subsequent calls are no-ops.
    """
    global _initialized
    if _initialized:
        return
    _initialized = True
    get_ecel_execution_compiler()  # trigger singleton construction


def get_ecel_execution_compiler() -> ECELExecutionCompiler:
    """Return process-wide ECEL compiler singleton."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = ECELExecutionCompiler()
    return _INSTANCE
