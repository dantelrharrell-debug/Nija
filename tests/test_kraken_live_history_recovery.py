"""Offline read-only collector tests; synthetic responses are not live proof."""
import fcntl
import json
import os

import pytest

from bot import kraken_live_history_recovery as api

NOW = 1000.0
ID = "a" * 32


@pytest.fixture
def root(tmp_path):
    tmp_path.chmod(0o700)
    return tmp_path


def request(root, **changes):
    row = dict(request_id=ID, account_scope="platform:kraken", created_at=NOW, max_pages=2)
    row.update(changes)
    path = root / "request.json"
    path.write_text(json.dumps(row))
    path.chmod(0o600)
    return path


class Broker:
    broker_type = "kraken"
    account_type = "platform"
    user_id = None
    connected = True

    def __init__(self):
        self.calls = []

    def _kraken_private_call(self, endpoint, params, *, category):
        assert category is CATEGORY
        self.calls.append((endpoint, dict(params)))
        if endpoint == "OpenOrders":
            return {"error": [], "result": {"open": {}}}
        if endpoint == "Balance":
            return {"error": [], "result": {"ZUSD": "100"}}
        field = dict(TradesHistory="trades", ClosedOrders="closed", Ledgers="ledger")[endpoint]
        return {"error": [], "result": {"count": 1, field: {"id": {"fee": "1"}}}}


CATEGORY = object()


def run(root, brokers, category=CATEGORY):
    return api.collect_requested_history(root, brokers, monitoring_category=category, now=NOW)


def test_exact_existing_broker_read_only_evidence_and_permanent_claim(root):
    request(root)
    broker = Broker()
    assert run(root, [broker, broker])
    assert len(broker.calls) == 10  # balances, history and two current open-order reads
    assert all(params.get("ledgers") is True for endpoint, params in broker.calls
               if endpoint == "TradesHistory")
    assert all(e in {"Balance", "TradesHistory", "ClosedOrders", "Ledgers", "OpenOrders"} for e, _ in broker.calls)
    out = json.loads((root / (ID + ".evidence.json")).read_text())
    assert out["collection_succeeded"] is True and out["trading_authorized"] is False
    assert out["evidence"]["authenticated_identity_independently_verified"] is False
    assert out["evidence"]["ledger_links_verified"] is False
    assert out["evidence"]["atomic_broker_snapshot_verified"] is False
    assert (root / (ID + ".claimed.json")).is_file()
    assert not (root / "request.json").exists()
    assert (root / (ID + ".evidence.json")).stat().st_mode & 0o077 == 0
    request(root)
    with pytest.raises(ValueError, match="replay"):
        run(root, [broker])
    assert len(broker.calls) == 10


@pytest.mark.parametrize("brokers,category", [([], CATEGORY), ([Broker(), Broker()], CATEGORY), ([Broker()], None)])
def test_missing_ambiguous_client_or_enum_performs_no_read(root, brokers, category):
    request(root)
    assert run(root, brokers, category) is False
    assert (root / "request.json").exists()
    assert all(not broker.calls for broker in brokers)


def test_wrong_account_and_disconnected_clients_do_not_read(root):
    request(root, account_scope="user:member:kraken")
    broker = Broker()
    assert not run(root, [broker])
    broker.account_type, broker.user_id, broker.connected = "user", "member", False
    assert not run(root, [broker])
    assert not broker.calls


@pytest.mark.parametrize("changes", [
    {"created_at": 699}, {"created_at": 1001}, {"created_at": True},
    {"created_at": float("nan")}, {"max_pages": True}, {"max_pages": 101},
    {"account_scope": "user: member:kraken"}, {"account_scope": "user::kraken"},
    {"request_id": "../escape"}, {"unknown": True},
])
def test_invalid_request_denied_before_calls(root, changes):
    request(root, **changes)
    broker = Broker()
    with pytest.raises(ValueError):
        run(root, [broker])
    assert not broker.calls


def test_partial_history_is_failure_not_certificate_and_no_automatic_retry(root):
    request(root)
    broker = Broker()
    def fail(*args, **kwargs):
        raise RuntimeError("private upstream credential text must never be persisted")
    broker._kraken_private_call = fail
    assert run(root, [broker])
    output = (root / (ID + ".evidence.json")).read_text()
    assert "private upstream" not in output
    assert json.loads(output) == dict(
        request_id=ID, collection_succeeded=False,
        error_type="RuntimeError", trading_authorized=False,
        transport_mode_label="transport_mode_unverified",
    )
    assert not run(root, [broker])


def test_process_lock_blocks_duplicate_collection(root):
    request(root)
    with (root / "collector.lock").open("w") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        broker = Broker()
        assert not run(root, [broker])
        assert not broker.calls


def test_private_path_and_request_requirements(root):
    broker = Broker()
    path = request(root)
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        run(root, [broker])
    path.unlink()
    target = root / "target.json"
    target.write_text("{}")
    path.symlink_to(target)
    with pytest.raises(OSError):
        run(root, [broker])
    path.unlink()
    request(root)
    root.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        run(root, [broker])
    assert not broker.calls


def test_claim_survives_failure_to_persist_output(root, monkeypatch):
    request(root)
    def fail(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(api, "write_recovery_state", fail)
    broker = Broker()
    with pytest.raises(OSError):
        run(root, [broker])
    assert (root / (ID + ".claimed.json")).exists()
    before = len(broker.calls)
    assert not run(root, [broker])
    assert len(broker.calls) == before

@pytest.mark.parametrize("scenario,code,endpoint", [
    ("api", "api_failure", "Balance"),
    ("count", "invalid_count", "TradesHistory"),
    ("pages", "page_limit", "TradesHistory"),
])
def test_failed_collection_records_safe_reason_and_keeps_claim(root, caplog, scenario, code, endpoint):
    request(root)
    broker = Broker()
    calls = []

    def read(name, params, *, category):
        calls.append(name)
        assert category is CATEGORY
        if name == "Balance":
            if scenario == "api":
                return {"error": ["sensitive-canary"], "result": {}}
            return {"error": [], "result": {"ZUSD": "100"}}
        assert name == "TradesHistory"
        if scenario == "count":
            return {"error": [], "result": {"count": True, "trades": {}}}
        offset = params["ofs"]
        return {"error": [], "result": {
            "count": 101, "trades": {str(i): {"note": "sensitive-canary"} for i in range(offset, offset + 50)},
        }}

    broker._kraken_private_call = read
    with caplog.at_level("WARNING"):
        assert run(root, [broker])
    raw = (root / (ID + ".evidence.json")).read_text()
    result = json.loads(raw)
    assert result["error_code"] == code
    assert result["error_endpoint"] == endpoint
    assert result["collection_succeeded"] is False
    assert result["trading_authorized"] is False
    assert (root / (ID + ".claimed.json")).exists()
    assert "sensitive-canary" not in raw + caplog.text
    assert "KRAKEN_HISTORY_COLLECTION_FAILED" in caplog.text
    assert len(calls) == {"api": 1, "count": 2, "pages": 3}[scenario]
    assert not run(root, [broker])


def test_unknown_collector_message_is_not_persisted(root, monkeypatch, caplog):
    from scripts.nija_kraken_readonly_history_collector_v441 import IncompleteHistory

    request(root)

    def fail(*args, **kwargs):
        raise IncompleteHistory("TradesHistory: sensitive-canary")

    monkeypatch.setattr(api, "collect_from_existing_broker", fail)
    with caplog.at_level("WARNING"):
        assert run(root, [Broker()])
    raw = (root / (ID + ".evidence.json")).read_text()
    result = json.loads(raw)
    assert result["error_code"] == "history_incomplete_unknown"
    assert "error_endpoint" not in result
    assert "sensitive-canary" not in raw + caplog.text
    assert result["trading_authorized"] is False


def test_exception_subclass_cannot_supply_diagnostic_text():
    from scripts.nija_kraken_readonly_history_collector_v441 import (
        IncompleteHistory, history_failure_diagnostic,
    )

    class UpstreamError(IncompleteHistory):
        def __str__(self):
            raise AssertionError("Upstream exception text must not be inspected")

    assert history_failure_diagnostic(UpstreamError("OpenOrders: API failure")) == {}


def test_explicit_eleven_page_history_request_retains_fail_closed_authority(root):
    """A larger opt-in history budget must not activate trading."""
    request(root, max_pages=11)
    broker = Broker()
    calls = []

    def read(endpoint, params, *, category):
        assert category is CATEGORY
        calls.append((endpoint, dict(params)))
        if endpoint == "OpenOrders":
            return {"error": [], "result": {"open": {}}}
        if endpoint == "Balance":
            assert params == {}
            return {"error": [], "result": {"ZUSD": "100"}}
        assert set(params) == {
            "TradesHistory": {"ofs", "consolidate_taker", "ledgers"},
            "ClosedOrders": {"ofs", "trades", "consolidate_taker"}, "Ledgers": {"ofs"},
        }[endpoint]
        field = {"TradesHistory": "trades", "ClosedOrders": "closed", "Ledgers": "ledger"}[endpoint]
        count = 501 if endpoint == "TradesHistory" else 0
        offset = params["ofs"]
        batch = {str(i): {"vol": "1"} for i in range(offset, min(count, offset + 50))}
        return {"error": [], "result": {"count": count, field: batch}}

    broker._kraken_private_call = read
    assert run(root, [broker])
    result = json.loads((root / (ID + ".evidence.json")).read_text())
    assert result["collection_succeeded"] is True
    assert len(result["evidence"]["history"]["trades"]) == 501
    assert result["evidence"]["repeat_read_consistent"] is True
    assert result["evidence"]["trading_authorized"] is False
    assert result["evidence"]["authenticated_identity_independently_verified"] is False
    assert result["evidence"]["ledger_links_verified"] is False
    assert result["evidence"]["entry_exit_reconciliation_verified"] is False
    assert result["trading_authorized"] is False
    assert len(calls) == 30  # two balances, 26 history pages and two open-order reads
    assert {endpoint for endpoint, _ in calls} <= {
        "Balance", "TradesHistory", "ClosedOrders", "Ledgers", "OpenOrders"
    }
    assert (root / (ID + ".claimed.json")).exists()
    assert not run(root, [broker])


def test_full_pages_exhaust_explicit_budget_without_guessing_total(root):
    request(root, max_pages=11)
    broker = Broker()
    calls = []

    def read(endpoint, params, *, category):
        assert category is CATEGORY
        calls.append(endpoint)
        if endpoint == "OpenOrders":
            return {"error": [], "result": {"open": {}}}
        if endpoint == "Balance":
            return {"error": [], "result": {"ZUSD": "100"}}
        assert endpoint == "TradesHistory"
        offset = params["ofs"]
        assert params == {"ofs": offset, "consolidate_taker": False, "ledgers": True}
        assert offset == (len(calls) - 2) * 50
        batch = {str(i): {"vol": "1"} for i in range(offset, offset + 50)}
        return {"error": [], "result": {"count": 50, "trades": batch}}

    broker._kraken_private_call = read
    assert run(root, [broker])
    result = json.loads((root / (ID + ".evidence.json")).read_text())
    assert result["collection_succeeded"] is False
    assert result["error_code"] == "page_limit"
    assert result["error_endpoint"] == "TradesHistory"
    assert "required_pages" not in result
    assert "requested_pages" not in result
    assert result["trading_authorized"] is False
    assert calls == ["Balance"] + ["TradesHistory"] * 11
    assert (root / (ID + ".claimed.json")).exists()
    assert not run(root, [broker])


def test_closed_orders_page_budget_does_not_expose_raw_records(root, caplog):
    request(root, max_pages=11)
    broker = Broker()
    calls = []

    def read(endpoint, params, *, category):
        assert category is CATEGORY
        calls.append((endpoint, dict(params)))
        if endpoint == "Balance":
            return {"error": [], "result": {"ZUSD": "100"}}
        field = {"TradesHistory": "trades", "ClosedOrders": "closed"}[endpoint]
        if endpoint == "TradesHistory":
            return {"error": [], "result": {"count": 0, field: {}}}
        assert endpoint == "ClosedOrders"
        offset = params["ofs"]
        assert params == {"ofs": offset, "trades": True, "consolidate_taker": False}
        batch = {f"order-id-{i}": {"vol": "1"} for i in range(offset, offset + 50)}
        return {"error": [], "result": {"count": 552, field: batch}}

    broker._kraken_private_call = read
    with caplog.at_level("WARNING"):
        assert run(root, [broker])
    raw = (root / (ID + ".evidence.json")).read_text()
    result = json.loads(raw)
    assert result["collection_succeeded"] is False
    assert result["error_code"] == "page_limit"
    assert result["error_endpoint"] == "ClosedOrders"
    assert "requested_pages" not in result
    assert "required_pages" not in result
    assert result["trading_authorized"] is False
    assert "552" not in caplog.text
    assert "order-id" not in caplog.text
    assert calls == [
        ("Balance", {}), ("TradesHistory", {"ofs": 0, "consolidate_taker": False, "ledgers": True}),
    ] + [("ClosedOrders", {"ofs": i * 50, "trades": True, "consolidate_taker": False}) for i in range(11)]
    assert (root / (ID + ".claimed.json")).exists()
    assert not run(root, [broker])


def test_open_order_permission_failure_keeps_claim_without_false_certificate(root, caplog):
    request(root)
    broker = Broker()
    original = broker._kraken_private_call

    def read(endpoint, params, *, category):
        if endpoint == "OpenOrders":
            return {"error": ["private-open-order-error-canary"]}
        return original(endpoint, params, category=category)

    broker._kraken_private_call = read
    with caplog.at_level("WARNING"):
        assert run(root, [broker])
    raw = (root / (ID + ".evidence.json")).read_text()
    result = json.loads(raw)
    assert result["collection_succeeded"] is False
    assert result["error_code"] == "api_failure"
    assert result["error_endpoint"] == "OpenOrders"
    assert result["trading_authorized"] is False
    assert "private-open-order-error-canary" not in raw + caplog.text
    assert (root / (ID + ".claimed.json")).exists()
    assert not run(root, [broker])


def test_unknown_failure_cannot_inject_page_budget(root, monkeypatch, caplog):
    from scripts.nija_kraken_readonly_history_collector_v441 import IncompleteHistory
    request(root)

    def fail(*args, **kwargs):
        raise IncompleteHistory(
            "ClosedOrders: untrusted-message",
            required_pages=999999, requested_pages=1,
        )

    monkeypatch.setattr(api, "collect_from_existing_broker", fail)
    with caplog.at_level("WARNING"):
        assert run(root, [Broker()])
    raw = (root / (ID + ".evidence.json")).read_text()
    result = json.loads(raw)
    assert result["collection_succeeded"] is False
    assert result["error_code"] == "history_incomplete_unknown"
    assert "error_endpoint" not in result
    assert "required_pages" not in result
    assert "requested_pages" not in result
    assert result["trading_authorized"] is False
    assert "untrusted-message" not in raw + caplog.text
    assert (root / (ID + ".claimed.json")).exists()
    assert not run(root, [Broker()])


def test_private_progress_is_visible_before_each_read_without_broker_values(root):
    request(root)
    broker = Broker()
    original = broker._kraken_private_call
    seen = []

    def read(endpoint, params, *, category):
        progress_path = root / (ID + ".progress.json")
        row = json.loads(progress_path.read_text())
        assert set(row) == {
            "request_id", "endpoint", "phase", "read_sequence",
            "observed_at_epoch", "diagnostic_only", "trading_authorized",
        }
        assert row["endpoint"] == endpoint
        assert row["phase"] == "started"
        assert row["read_sequence"] == len(seen) + 1
        assert row["diagnostic_only"] is True
        assert row["trading_authorized"] is False
        assert progress_path.stat().st_mode & 0o077 == 0
        seen.append(row)
        result = original(endpoint, params, category=category)
        params["nonce"] = "private-nonce-canary"
        return result

    broker._kraken_private_call = read
    assert run(root, [broker])
    assert len(seen) == len(broker.calls) == 10
    row = json.loads((root / (ID + ".progress.json")).read_text())
    assert row["phase"] == "returned" and row["endpoint"] == "Balance"
    assert row["read_sequence"] == 10
    raw = (root / (ID + ".progress.json")).read_text()
    assert "private-nonce-canary" not in raw and "ZUSD" not in raw
    assert not run(root, [broker])


def test_transport_exception_records_fixed_progress_without_exception_text(root):
    request(root)
    broker = Broker()
    original = broker._kraken_private_call

    def read(endpoint, params, *, category):
        if endpoint == "ClosedOrders":
            raise RuntimeError("private-upstream-secret-canary")
        return original(endpoint, params, category=category)

    broker._kraken_private_call = read
    assert run(root, [broker])
    progress = root / (ID + ".progress.json")
    row = json.loads(progress.read_text())
    assert row["endpoint"] == "ClosedOrders"
    assert row["phase"] == "raised"
    assert row["read_sequence"] == 3
    receipt = root / (ID + ".evidence.json")
    assert json.loads(receipt.read_text())["collection_succeeded"] is False
    assert "private-upstream-secret-canary" not in progress.read_text() + receipt.read_text()
    assert not run(root, [broker])


def test_progress_write_failure_performs_no_broker_read_and_preserves_claim(root, monkeypatch):
    request(root)
    broker = Broker()

    def fail(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(api, "write_recovery_state", fail)
    with pytest.raises(OSError):
        run(root, [broker])
    assert broker.calls == []
    assert (root / (ID + ".claimed.json")).exists()
    assert not (root / "request.json").exists()
    assert not run(root, [broker])


def test_progress_callback_must_be_callable_before_broker_io():
    from scripts.nija_kraken_readonly_history_collector_v441 import collect_from_existing_broker

    broker = Broker()
    with pytest.raises(ValueError, match="callback must be callable"):
        collect_from_existing_broker(
            broker, account_scope="platform:kraken",
            monitoring_category=CATEGORY, on_private_read=True,
        )
    assert broker.calls == []


@pytest.mark.parametrize("gateway", ["", "https://gateway.invalid", None])
def test_single_read_preserves_direct_gateway_and_unknown_transport(root, gateway):
    request(root, use_cursor=True)
    broker = Broker()
    if gateway is not None:
        broker._gateway_url = gateway
        broker._gateway_only_mode = False
    calls = []

    def read(endpoint, params, *, category):
        assert category is CATEGORY and "nonce" not in params
        calls.append(endpoint)
        if endpoint == "Balance":
            return {"error": [], "result": {"ZUSD": "100"}}
        expected = "true" if gateway == "" else True
        assert params["with_cursor"] == expected
        assert type(params["with_cursor"]) is type(expected)
        if endpoint == "OpenOrders":
            assert params["trades"] == expected
            result = {"error": [], "result": {"open": {}}}
        else:
            field = dict(TradesHistory="trades", ClosedOrders="closed", Ledgers="ledger")[endpoint]
            result = {"error": [], "result": {field: {}, "cursor": {}}}
        params["nonce"] = "transport-only-canary"
        return result

    broker._kraken_private_call = read
    assert run(root, [broker])
    assert len(calls) == 10
    report = json.loads((root / (ID + ".evidence.json")).read_text())
    assert report["collection_succeeded"] is True
    assert report["trading_authorized"] is False
    assert not run(root, [broker])


def test_returned_progress_does_not_claim_broker_acceptance(root):
    request(root)
    broker = Broker()
    broker._kraken_private_call = lambda *a, **k: {"error": ["private-api-canary"]}
    assert run(root, [broker])
    progress_path = root / (ID + ".progress.json")
    row = json.loads(progress_path.read_text())
    assert row["phase"] == "returned" and row["diagnostic_only"] is True
    receipt_path = root / (ID + ".evidence.json")
    receipt = json.loads(receipt_path.read_text())
    assert receipt["collection_succeeded"] is False
    assert receipt["trading_authorized"] is False
    assert "private-api-canary" not in progress_path.read_text() + receipt_path.read_text()


@pytest.mark.parametrize("reply,success", [
    ({"open": {}}, True), ({"open": {"example": {"status": "open"}}}, True),
    ({"open": {}, "cursor": {"next": "more"}}, False), ({"open": {}, "cursor": {}}, False),
    ({"open": {str(i): {"status": "open"} for i in range(51)}}, False),
    ({"open": None}, False), ({}, False), ({"open": {}, "count": 3}, False),
])
def test_current_inventory_has_separate_private_result_and_no_history_calls(root, reply, success):
    class InventoryBroker(Broker):
        api = object()
        _gateway_url = ""
        _gateway_only_mode = False

        def _kraken_private_call(self, endpoint, params, *, category):
            assert category is CATEGORY
            self.calls.append(endpoint)
            if endpoint == "BalanceEx":
                return {"error": [], "result": {"XXBT": {"balance": "0.000001", "hold_trade": "0"}}}
            if endpoint == "OpenOrders":
                assert params == {}
                return {"error": [], "result": reply}
            assert endpoint == "OpenPositions" and params == {}
            return {"error": [], "result": {}}

    request(root, mode="current_inventory", max_pages=1)
    broker = InventoryBroker()
    assert run(root, [broker])
    assert broker.calls == (["BalanceEx", "OpenOrders", "OpenPositions"] if success else ["BalanceEx", "OpenOrders"])
    path = root / (ID + ".inventory.json")
    result = json.loads(path.read_text())
    assert result["inventory_read_succeeded"] is success
    assert result["complete_history"] is False and result["trading_authorized"] is False
    assert ("observations" in result) is success
    if success:
        observation = result["observations"]["OpenOrders"]
        assert observation["request_mode"] == "all_unfiltered_no_limit"
        assert observation["result"] == reply
    assert not (root / (ID + ".evidence.json")).exists()
    assert path.stat().st_mode & 0o077 == 0


def test_inventory_schema_is_exclusive_and_unavailable_to_other_consumers(root):
    request(root, mode="current_inventory", max_pages=1)
    with pytest.raises(ValueError, match="schema"):
        api._request(root, NOW)
    request(root, mode="current_inventory", use_cursor=True, max_pages=1)
    with pytest.raises(ValueError, match="schema"):
        run(root, [Broker()])


def test_inventory_owner_change_stops_after_first_read(root):
    class ChangingOwner(Broker):
        api = object()
        _gateway_url = ""
        _gateway_only_mode = False

        def _kraken_private_call(self, endpoint, params, *, category):
            self.calls.append(endpoint)
            self.api = object()
            return {"error": [], "result": {}}

    request(root, mode="current_inventory", max_pages=1)
    broker = ChangingOwner()
    assert run(root, [broker])
    assert broker.calls == ["BalanceEx"]
    result = json.loads((root / (ID + ".inventory.json")).read_text())
    assert result["reason"] == "inventory_owner_changed"
    assert "observations" not in result
    request(root, mode="current_inventory", max_pages=1)
    with pytest.raises(ValueError, match="replay"):
        run(root, [broker])
    assert broker.calls == ["BalanceEx"]


@pytest.mark.parametrize("event_time,success", [(100, False), (101, True), (200, True), (201, False)])
def test_window_uses_existing_broker_and_scoped_evidence(root, event_time, success):
    request(root, history_start=100, history_end=200)
    broker = Broker()
    original_read = broker._kraken_private_call

    def read(endpoint, params, *, category):
        response = original_read(endpoint, params, category=category)
        if endpoint in {"Balance", "OpenOrders"}:
            assert "start" not in params and "end" not in params
        else:
            assert (params["start"], params["end"]) == (100, 200)
            assert "ofs" in params and "with_cursor" not in params
            if endpoint == "ClosedOrders":
                assert params["closetime"] == "close"
            field = {"TradesHistory": "trades", "Ledgers": "ledger", "ClosedOrders": "closed"}[endpoint]
            row = response["result"][field]["id"]
            row["closetm" if endpoint == "ClosedOrders" else "time"] = event_time
        return response

    broker._kraken_private_call = read
    assert run(root, [broker])
    result = json.loads((root / (ID + ".window") / (ID + ".evidence.json")).read_text())
    assert result["collection_succeeded"] is success
    assert result["trading_authorized"] is False
    if success:
        assert result["evidence"]["history_window"] == {"start_exclusive": 100, "end_inclusive": 200}
        assert len(broker.calls) == 6
    assert not list(root.glob("*.evidence.json"))
    assert not list(root.glob("*.response.*.json"))


@pytest.mark.parametrize("changes", [
    {"history_start": 1}, {"history_end": 2}, {"history_start": 2, "history_end": 2},
    {"history_start": True, "history_end": 2}, {"history_start": 1, "history_end": 1001},
])
def test_invalid_window_never_calls_broker(root, changes):
    request(root, **changes)
    broker = Broker()
    with pytest.raises(ValueError, match="window_invalid"):
        run(root, [broker])
    assert not broker.calls


@pytest.mark.parametrize("filename", ["exact_request.json", "identity_request.json"])
def test_other_recovery_modes_reject_window_fields(root, filename):
    request(root, history_start=100, history_end=200).rename(root / filename)
    with pytest.raises(ValueError, match="window_invalid"):
        api._request(root, NOW, filename=filename)


@pytest.mark.parametrize("when,success", [(100, False), (101, True), (200, True), (201, False)])
def test_bounded_cursor_history_keeps_bounds_on_every_page(root, when, success):
    request(root, history_start=100, history_end=200, use_cursor=True)
    fields = {"TradesHistory": "trades", "ClosedOrders": "closed", "Ledgers": "ledger"}

    class WindowBroker(Broker):
        def _kraken_private_call(self, endpoint, params, *, category):
            assert category is CATEGORY
            self.calls.append((endpoint, dict(params)))
            assert endpoint in fields and "ofs" not in params
            assert params["with_cursor"] is True
            assert (params["start"], params["end"]) == (100, 200)
            assert params.get("closetime") == ("close" if endpoint == "ClosedOrders" else None)
            field = fields[endpoint]
            stamp = "closetm" if endpoint == "ClosedOrders" else "time"
            if "cursor" not in params:
                return {"error": [], "result": {field: {"first": {stamp: 150}}, "cursor": {"next": "page-two"}}}
            assert params["cursor"] == "page-two"
            return {"error": [], "result": {field: {"last": {stamp: when}}}}

    broker = WindowBroker()
    assert run(root, [broker])
    result = json.loads((root / (ID + ".window") / (ID + ".evidence.json")).read_text())
    assert result["collection_succeeded"] is success
    assert result["trading_authorized"] is False
    if success:
        evidence = result["evidence"]
        assert evidence["history_window"] == {"start_exclusive": 100, "end_inclusive": 200}
        assert evidence["history_pagination"] == "cursor"
        assert set(evidence["history"]) == set(fields.values())
        assert all(len(rows) == 2 for rows in evidence["history"].values())
        assert len(broker.calls) == 12
    else:
        assert result["error_code"] == "invalid_record"
        assert len(broker.calls) == 2


def test_bounded_request_requires_boolean_cursor(root):
    request(root, history_start=100, history_end=200, use_cursor=1)
    broker = Broker()
    with pytest.raises(ValueError, match="cursor_invalid"):
        run(root, [broker])
    assert not broker.calls
