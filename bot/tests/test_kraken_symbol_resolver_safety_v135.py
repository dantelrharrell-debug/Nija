"""Rev 135: safety decisions of the offline Kraken symbol resolver (no live contact)."""
from unittest.mock import MagicMock

from bot.kraken_symbol_resolver import KrakenSymbolResolver, ResolutionOutcome

PAIRS = {"XXBTZUSD": {"wsname": "XBT/USD", "altname": "XBTUSD"}}


def _api(ticker):
    api = MagicMock()
    api.query_public.side_effect = lambda ep, params=None: (
        {"result": PAIRS} if ep == "AssetPairs" else ticker(params["pair"])
    )
    return api


def test_transient_errors_never_mark_symbol_unsupported():
    api = _api(lambda p: {"error": ["EAPI:Rate limit exceeded"]})
    r = KrakenSymbolResolver(api, 9999, 2)
    for _ in range(5):
        assert r.resolve("BTC-USD").outcome == ResolutionOutcome.UNKNOWN
    assert r.is_unsupported("BTC-USD") is False


def test_exceptions_are_transient_not_unsupported():
    def boom(_):
        raise TimeoutError("net")
    r = KrakenSymbolResolver(_api(boom), 9999, 1)
    assert r.resolve("BTC-USD").outcome == ResolutionOutcome.UNKNOWN
    assert r.is_unsupported("BTC-USD") is False


def test_non_positive_or_garbage_prices_are_rejected():
    for bad in ("0", "-5", "nan", "inf", "abc"):
        api = _api(lambda p, b=bad: {"result": {p: {"c": [b, "1"]}}})
        r = KrakenSymbolResolver(api, 9999, 99)
        assert r.resolve("BTC-USD").price is None, bad


def test_price_is_refetched_not_served_from_cache():
    state = {"px": "100"}
    api = _api(lambda p: {"result": {p: {"c": [state["px"], "1"]}}})
    r = KrakenSymbolResolver(api, 9999, 3)
    assert r.resolve("BTC-USD").price == 100.0
    state["px"] = "101"
    second = r.resolve("BTC-USD")
    assert second.outcome == ResolutionOutcome.CACHED and second.price == 101.0


def test_success_resets_failure_count():
    seq = iter([{"result": {}}, {"result": {}}])
    state = {"ok": False}
    def ticker(p):
        if state["ok"]:
            return {"result": {p: {"c": ["5", "1"]}}}
        return next(seq, {"result": {}})
    r = KrakenSymbolResolver(_api(ticker), 9999, 3)
    r.resolve("AAA-USD"); r.resolve("AAA-USD")
    state["ok"] = True
    assert r.resolve("AAA-USD").price == 5.0
    state["ok"] = False
    assert r.resolve("AAA-USD").outcome == ResolutionOutcome.UNKNOWN  # count restarted at 1
