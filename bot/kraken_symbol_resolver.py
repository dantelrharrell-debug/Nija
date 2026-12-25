"""Kraken symbol resolver (Rev 135 contract implementation).

Resolves NIJA-style symbols (``BTC-USD``) to Kraken ``Ticker`` pair keys and
last-trade prices through an *injected* ``krakenex``-style API object
(``query_public(endpoint, params)``).  The module performs no network I/O of
its own, never touches private endpoints or credentials, and never places or
modifies orders.

Authoritative contract (derived from ``bot/tests/test_kraken_symbol_resolver.py``,
the only artefact that ever referenced this module; no caller exists elsewhere):

* ``_AssetPairsCache(ttl_seconds)`` -- ``is_stale()`` is True until a successful
  ``refresh(api)``; ``len()`` is the number of cached pairs; ``find_ticker``
  looks a symbol up by ``wsname`` (``XBT/USD``) or ``altname`` (``XBTUSD``).
  ``refresh`` returns False when the API reports an error / no result.
* ``KrakenSymbolResolver(kraken_api, asset_pairs_ttl, max_failures_before_unsupported)``
  with ``resolve``, ``get_price``, ``is_unsupported``, ``refresh_asset_pairs`` and
  ``get_cache_stats``.
* Outcomes: RESOLVED (direct), ALIASED (BTC->XBT style alias), CACHED (pair key
  came from the resolution cache), UNKNOWN (not resolved yet), UNSUPPORTED
  (``max_failures_before_unsupported`` consecutive clean "no such pair" probes;
  later calls make no API calls).

Safety decisions beyond the tests: a price is always re-read from the exchange
(only the pair mapping is cached), non-positive/non-finite prices are rejected,
and transient API errors or exceptions are never counted as evidence that a
symbol is unsupported.
"""
from __future__ import annotations

import enum
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("nija.kraken_symbol_resolver")

_BASE_ALIASES: Dict[str, str] = {"BTC": "XBT", "DOGE": "XDG"}
_REVERSE_ALIASES: Dict[str, str] = {v: k for k, v in _BASE_ALIASES.items()}


class ResolutionOutcome(enum.Enum):
    """How a symbol resolution ended."""

    RESOLVED = "resolved"
    ALIASED = "aliased"
    CACHED = "cached"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class ResolvedSymbol:
    """Result of :meth:`KrakenSymbolResolver.resolve`."""

    symbol: str
    outcome: ResolutionOutcome
    kraken_ticker: Optional[str] = None
    price: Optional[float] = None


def _split_symbol(symbol: str) -> Tuple[str, str]:
    """Return ``(base, quote)`` upper-case parts of ``BTC-USD`` / ``BTC/USD`` / ``BTCUSD``."""
    text = str(symbol or "").strip().upper()
    for sep in ("-", "/", "_"):
        if sep in text:
            base, _, quote = text.partition(sep)
            return base, quote
    for quote in ("USDT", "USDC", "USD", "EUR", "GBP"):
        if text.endswith(quote) and len(text) > len(quote):
            return text[: -len(quote)], quote
    return text, ""


def _positive_price(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0.0 else None


class _AssetPairsCache:
    """TTL cache of Kraken ``AssetPairs`` keyed by ``wsname`` and ``altname``."""

    def __init__(self, ttl_seconds: float = 3600.0) -> None:
        self._ttl = float(ttl_seconds)
        self._lock = threading.Lock()
        self._by_name: Dict[str, str] = {}
        self._pair_keys: set = set()
        self._loaded_at: Optional[float] = None

    def __len__(self) -> int:
        with self._lock:
            return len(self._pair_keys)

    def is_stale(self) -> bool:
        with self._lock:
            return self._loaded_at is None or (time.monotonic() - self._loaded_at) > self._ttl

    def refresh(self, api: Any) -> bool:
        try:
            response = api.query_public("AssetPairs")
        except Exception as exc:  # network / client failure: keep prior cache
            logger.warning("AssetPairs refresh failed: %s", type(exc).__name__)
            return False
        if not isinstance(response, dict) or response.get("error"):
            return False
        result = response.get("result")
        if not isinstance(result, dict):
            return False
        by_name: Dict[str, str] = {}
        keys: set = set()
        for key, info in result.items():
            info = info if isinstance(info, dict) else {}
            keys.add(str(key))
            by_name[str(key).upper()] = str(key)
            for field in ("wsname", "altname"):
                name = info.get(field)
                if name:
                    by_name[str(name).upper()] = str(key)
        with self._lock:
            self._by_name = by_name
            self._pair_keys = keys
            self._loaded_at = time.monotonic()
        return True

    def find_ticker(self, symbol: str) -> Optional[str]:
        with self._lock:
            return self._by_name.get(str(symbol or "").strip().upper())


class KrakenSymbolResolver:
    """Resolve symbols to Kraken pair keys and last-trade prices (public data only)."""

    def __init__(
        self,
        kraken_api: Any,
        asset_pairs_ttl: float = 3600.0,
        max_failures_before_unsupported: int = 3,
    ) -> None:
        self._api = kraken_api
        self._cache = _AssetPairsCache(asset_pairs_ttl)
        self._max_failures = max(1, int(max_failures_before_unsupported))
        self._lock = threading.RLock()
        self._resolved: Dict[str, Tuple[str, bool]] = {}  # symbol -> (pair key, aliased)
        self._failures: Dict[str, int] = {}
        self._unsupported: set = set()

    # -- public API ---------------------------------------------------------

    def refresh_asset_pairs(self) -> bool:
        """Force-refresh the asset pair map; True on success."""
        return self._cache.refresh(self._api)

    def is_unsupported(self, symbol: str) -> bool:
        with self._lock:
            return self._norm(symbol) in self._unsupported

    def get_price(self, symbol: str) -> Optional[float]:
        return self.resolve(symbol).price

    def get_cache_stats(self) -> Dict[str, int]:
        with self._lock:
            return {
                "asset_pairs_count": len(self._cache),
                "resolution_cache_size": len(self._resolved),
                "unsupported_count": len(self._unsupported),
            }

    def resolve(self, symbol: str) -> ResolvedSymbol:
        key = self._norm(symbol)
        with self._lock:
            if key in self._unsupported:
                return ResolvedSymbol(key, ResolutionOutcome.UNSUPPORTED)
            cached = self._resolved.get(key)
        if cached is not None:
            ticker, _aliased = cached
            status, price = self._ticker_price(ticker)
            if price is not None:
                return ResolvedSymbol(key, ResolutionOutcome.CACHED, ticker, price)
            with self._lock:
                self._resolved.pop(key, None)  # mapping no longer yields a valid price

        if self._cache.is_stale():
            self._cache.refresh(self._api)

        transient = False
        for ticker, aliased in self._candidates(key):
            status, price = self._ticker_price(ticker)
            if price is not None:
                with self._lock:
                    self._resolved[key] = (ticker, aliased)
                    self._failures.pop(key, None)
                outcome = ResolutionOutcome.ALIASED if aliased else ResolutionOutcome.RESOLVED
                return ResolvedSymbol(key, outcome, ticker, price)
            transient = transient or status == "transient"

        if transient:  # API trouble is not evidence the symbol is unsupported
            return ResolvedSymbol(key, ResolutionOutcome.UNKNOWN)
        with self._lock:
            count = self._failures.get(key, 0) + 1
            self._failures[key] = count
            if count >= self._max_failures:
                self._unsupported.add(key)
                logger.info("Kraken symbol %s marked unsupported after %d clean misses", key, count)
                return ResolvedSymbol(key, ResolutionOutcome.UNSUPPORTED)
        return ResolvedSymbol(key, ResolutionOutcome.UNKNOWN)

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _norm(symbol: str) -> str:
        base, quote = _split_symbol(symbol)
        return f"{base}-{quote}" if quote else base

    def _candidates(self, key: str) -> List[Tuple[str, bool]]:
        base, quote = _split_symbol(key)
        bases: List[Tuple[str, bool]] = [(base, False)]
        alias = _BASE_ALIASES.get(base) or _REVERSE_ALIASES.get(base)
        if alias:
            bases.append((alias, alias != base and base not in _REVERSE_ALIASES))
        seen: set = set()
        out: List[Tuple[str, bool]] = []
        for name, aliased in bases:
            for form in (f"{name}/{quote}", f"{name}{quote}"):
                ticker = self._cache.find_ticker(form)
                if ticker and ticker not in seen:
                    seen.add(ticker)
                    out.append((ticker, aliased))
        if not out:  # not in the pair map: probe the plain altname forms directly
            for name, aliased in bases:
                probe = f"{name}{quote}"
                if probe not in seen:
                    seen.add(probe)
                    out.append((probe, aliased))
        return out

    def _ticker_price(self, ticker: str) -> Tuple[str, Optional[float]]:
        """Return ``(status, price)``; status is ``ok``, ``miss`` or ``transient``."""
        try:
            response = self._api.query_public("Ticker", {"pair": ticker})
        except Exception as exc:
            logger.warning("Ticker probe failed for %s: %s", ticker, type(exc).__name__)
            return "transient", None
        if not isinstance(response, dict):
            return "transient", None
        errors = response.get("error") or []
        if errors:
            unknown = all("unknown asset pair" in str(e).lower() for e in errors)
            return ("miss" if unknown else "transient"), None
        result = response.get("result")
        if not isinstance(result, dict) or not result:
            return "miss", None
        entry = result.get(ticker) or next(iter(result.values()))
        last = entry.get("c") if isinstance(entry, dict) else None
        price = _positive_price(last[0]) if isinstance(last, (list, tuple)) and last else None
        return ("ok", price) if price is not None else ("miss", None)


__all__ = ["KrakenSymbolResolver", "ResolutionOutcome", "ResolvedSymbol", "_AssetPairsCache"]
