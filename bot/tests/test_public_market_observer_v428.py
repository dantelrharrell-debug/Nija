"""Safety and coverage regressions for the isolated v428 public market observer.

All API results are synthetic fixtures. No live exchange or trading account I/O.
"""
from __future__ import annotations

import http.client
import io
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote
import urllib.request

import pytest

from scripts import public_market_observer_v428 as observer


@pytest.fixture()
def http_transport(monkeypatch):
    """Exercise real urllib response/redirect handlers without a socket."""
    state = {"planned": [], "requests": [], "responses": [], "connections": []}

    class Response(http.client.HTTPResponse):
        def __init__(self, row):
            body = row.get("body", b'{"ok": true}')
            headers = {"Content-Length": str(len(body)), **row.get("headers", {})}
            wire = (f'HTTP/1.1 {row.get("status", 200)} Synthetic\r\n'
                    + "".join(f"{key}: {value}\r\n" for key, value in headers.items())
                    + "\r\n").encode("ascii") + body

            class Socket:
                def makefile(self, _mode):
                    return io.BytesIO(wire)

            super().__init__(Socket(), method="GET")
            self.begin()
            self.read_sizes = []
            self.was_closed = False
            self.read_error = row.get("read_error")

        def read(self, amount=None):
            self.read_sizes.append(amount)
            if self.read_error:
                raise OSError("synthetic response read failure")
            return super().read(amount)

        def close(self):
            self.was_closed = True
            return super().close()

    class Connection:
        def __init__(self, host, timeout, **options):
            self.host, self.timeout, self.options = host, timeout, options
            self.sock = None
            self.tunnel = None
            state["connections"].append(self)

        def set_tunnel(self, host, **options):
            self.tunnel = (host, options)

        def set_debuglevel(self, level):
            self.debuglevel = level

        def request(self, method, target, body=None, headers=None, **_options):
            state["requests"].append({
                "host": self.host, "method": method, "target": target,
                "body": body, "headers": headers, "timeout": self.timeout,
            })

        def getresponse(self):
            assert state["planned"], "unexpected additional HTTP request"
            response = Response(state["planned"].pop(0))
            state["responses"].append(response)
            return response

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "_opener", None)
    return state


@pytest.fixture()
def market_fixture(monkeypatch):
    now = [1000.0]
    calls: list[str] = []
    catalogs = {
        "kraken": {
            "error": [],
            "result": {
                f"X{i:03d}ZUSD": {"wsname": f"K{i:03d}/USD", "status": "online"}
                for i in range(21)
            },
        },
        "coinbase": [
            {"id": f"C{i:03d}-USD", "status": "online", "quote_currency": "USD",
             "trading_disabled": False}
            for i in range(23)
        ],
        "okx": {
            "code": "0",
            "data": [
                {"instId": f"T{i:03d}-USDT", "quoteCcy": "USDT", "state": "live"}
                for i in range(43)
            ],
        },
    }

    def fake_http(url, timeout=4.0):
        assert 1.0 <= timeout <= 5.0
        assert any(url.startswith(h + "/") for h in observer.HOSTS.values())
        calls.append(url)
        if url.endswith("/0/public/AssetPairs"):
            return catalogs["kraken"]
        if url.endswith("/products"):
            return catalogs["coinbase"]
        if url.endswith("public/instruments?instType=SPOT"):
            return catalogs["okx"]
        if "/0/public/Ticker?pair=" in url:
            pairs = unquote(url.split("?pair=", 1)[1]).split(",")
            return {
                "error": [],
                "result": {
                    pair: {"a": ["101"], "b": ["99"], "c": ["100"]}
                    for pair in pairs
                },
            }
        if url.endswith("market/tickers?instType=SPOT"):
            return {
                "code": "0",
                "data": [
                    {"instId": f"T{i:03d}-USDT", "bidPx": "99",
                     "askPx": "101", "last": "100"}
                    for i in range(43)
                ],
            }
        if "/products/" in url and url.endswith("/ticker"):
            return {"bid": "99", "ask": "101", "price": "100"}
        raise AssertionError("unexpected public URL: " + url)

    monkeypatch.setattr(observer, "_http_json", fake_http)
    monkeypatch.setattr(observer.time, "time", lambda: now[0])
    return now, calls, catalogs


def test_all_three_venues_rotate_every_eligible_ticker_without_trading(market_fixture):
    clock, calls, _ = market_fixture
    service = observer.PublicMarketObserver(max_symbols=500, interval_s=150)
    assert service.max_symbols == 20  # Bounded regardless of dashboard setting
    for _ in range(3):
        report = service.poll_once()
        assert report["orders_submitted"] is False
        assert report["broker_credentials_used"] is False
        assert report["trading_authority_unchanged"] is True
        assert all(v["window_attempted"] <= 20 for v in report["venues"].values())
        clock[0] += 151.0
    final = service.snapshot()
    assert final["venues"]["kraken"]["catalog_count"] == 21
    assert final["venues"]["coinbase"]["catalog_count"] == 23
    assert final["venues"]["okx"]["catalog_count"] == 43
    assert all(v["coverage_pct_24h"] == 100.0 for v in final["venues"].values())
    assert any("0/public/Ticker?pair=" in url for url in calls)
    assert any(url.startswith(observer.HOSTS["coinbase"] + "/") for url in calls)
    assert any("api/v5/market/tickers?" in url for url in calls)


def test_observer_runs_when_live_execution_is_blocked(monkeypatch, market_fixture):
    monkeypatch.setenv("NIJA_RUNTIME_TRADING_STATE", "LIVE_PENDING_CONFIRMATION")
    monkeypatch.setenv("NIJA_RUNTIME_EXECUTION_AUTHORITY", "0")
    service = observer.PublicMarketObserver(max_symbols=5)
    report = service.poll_once()
    assert report["status"] == "running"
    assert all(v["quotes_verified_this_cycle"] == 5 for v in report["venues"].values())
    assert report["orders_submitted"] is False


def test_invalid_ask_below_bid_does_not_count_as_evaluated(monkeypatch, market_fixture):
    original_http = observer._http_json

    def invalid(url, timeout=4.0):
        if "/products/" in url and url.endswith("/ticker"):
            return {"bid": "105", "ask": "100", "price": "101"}
        return original_http(url, timeout)

    monkeypatch.setattr(observer, "_http_json", invalid)
    report = observer.PublicMarketObserver(max_symbols=2).poll_once()
    assert report["venues"]["coinbase"]["quotes_verified_this_cycle"] == 0
    assert report["venues"]["coinbase"]["unique_quotes_verified_24h"] == 0
    assert report["venues"]["coinbase"]["unique_attempted_24h"] == 2


def test_catalog_api_failure_does_not_claim_completed_coverage(monkeypatch):
    monkeypatch.setattr(observer, "_http_json", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    report = observer.PublicMarketObserver().poll_once()
    assert report["status"] == "degraded"
    assert all(v["catalog_count"] == 0 for v in report["venues"].values())
    assert all(v["coverage_pct_24h"] == 0.0 for v in report["venues"].values())
    assert all(v["errors"] for v in report["venues"].values())


def test_only_literal_exchange_public_hosts_and_get_method(http_transport):
    http_transport["planned"].append({})
    assert observer._http_json("https://api.kraken.com/0/public/AssetPairs") == {"ok": True}
    assert len(http_transport["requests"]) == 1
    request = http_transport["requests"][0]
    assert request["method"] == "GET" and request["body"] is None
    assert request["host"] == "api.kraken.com"
    assert request["target"] == "/0/public/AssetPairs"
    assert not any(k.lower() in ("authorization", "api-key", "api-sign") for k in request["headers"])
    headers = {key.lower(): value for key, value in request["headers"].items()}
    assert headers["accept"] == "application/json"
    assert headers["user-agent"] == "NIJA-PublicMarketObserver/1.0"
    response = http_transport["responses"][0]
    assert response.read_sizes == [5_000_001]
    assert response.was_closed
    connection = http_transport["connections"][0]
    assert connection.options.get("context") is None
    assert connection.options.get("check_hostname") is None
    with pytest.raises(ValueError, match="host_not_allowed"):
        observer._http_json("https://evil.example/orders")
    assert len(http_transport["requests"]) == 1


@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 305, 307, 308])
@pytest.mark.parametrize("location", [
    "https://outside.example/collect", "http://outside.example/collect", "/0/public/Ticker",
])
def test_redirects_never_dispatch_a_second_request_or_read_the_body(http_transport, status, location):
    http_transport["planned"].extend([
        {"status": status, "headers": {"Location": location}, "body": b"redirect-response"},
        {},
    ])
    with pytest.raises(ValueError, match="public_market_redirect_not_allowed"):
        observer._http_json("https://api.kraken.com/0/public/AssetPairs")
    assert len(http_transport["requests"]) == 1
    response = http_transport["responses"][0]
    assert response.read_sizes == []
    assert response.was_closed


@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_http_error_stream_is_closed_without_reading_its_body(http_transport, status):
    http_transport["planned"].append({"status": status, "body": b"upstream-error-body"})
    with pytest.raises(HTTPError) as error:
        observer._http_json("https://api.kraken.com/0/public/AssetPairs")
    assert error.value.code == status
    assert len(http_transport["requests"]) == 1
    assert http_transport["responses"][0].read_sizes == []
    assert http_transport["responses"][0].was_closed


@pytest.mark.parametrize("timeout,expected", [(0.0, 1.0), (3.0, 3.0), (99.0, 5.0)])
def test_timeout_bounds_and_default_proxy_route_are_preserved(http_transport, monkeypatch, timeout, expected):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://proxy.example:8080"})
    http_transport["planned"].append({})
    assert observer._http_json("https://api.kraken.com/0/public/AssetPairs", timeout) == {"ok": True}
    assert http_transport["requests"][0]["timeout"] == expected
    assert http_transport["connections"][0].host == "proxy.example:8080"
    assert http_transport["connections"][0].tunnel == ("api.kraken.com", {"headers": {}})


@pytest.mark.parametrize("body,error", [
    (b"x" * 5_000_001, "public_market_payload_too_large"),
    (b"not-json", None), (b"\xff", None),
], ids=["oversized", "invalid_json", "invalid_utf8"])
def test_invalid_or_oversized_payload_is_bounded_and_closed(http_transport, body, error):
    http_transport["planned"].append({"body": body})
    with pytest.raises(ValueError, match=error):
        observer._http_json("https://api.kraken.com/0/public/AssetPairs")
    assert http_transport["responses"][0].read_sizes == [5_000_001]
    assert http_transport["responses"][0].was_closed


def test_failed_payload_read_closes_the_response(http_transport):
    http_transport["planned"].append({"read_error": True})
    with pytest.raises(OSError, match="synthetic response read failure"):
        observer._http_json("https://api.kraken.com/0/public/AssetPairs")
    assert http_transport["responses"][0].was_closed


def test_render_liveness_config_still_disables_live_heartbeat_orders():
    root = Path(__file__).resolve().parents[2]
    source = (root / "scripts" / "render_entrypoint.sh").read_text()
    liveness = (root / "render_liveness_server.py").read_text()
    scanner = (root / "scripts" / "public_market_observer_v428.py").read_text()
    assert "export NIJA_ALLOW_LIVE_HEARTBEAT_ORDERS=false" in source
    assert "export HEARTBEAT_TRADE=false" in source
    assert "export NIJA_PUBLIC_MARKET_OBSERVER_ENABLED=true" in source
    assert '"/market-observerz"' in liveness
    assert "import bot." not in scanner and "from bot." not in scanner
    assert "place_market_order" not in scanner and "submit_order" not in scanner
    assert '"trading_authority_unchanged": True' in scanner
