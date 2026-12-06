"""Watchdog (off by default), retired-worker request fencing and customer credential classification."""
from __future__ import annotations

import logging
import sys
import threading
import time
import types

import pytest


def _load_v287(monkeypatch):
    sys.modules.pop("bot.runtime_kraken_position_flight_recovery_v287_patch", None)
    from bot import runtime_kraken_position_flight_recovery_v287_patch as v287

    monkeypatch.setattr(v287, "_RETIRED_WORKERS", {})
    monkeypatch.setattr(v287, "_WATCHDOG_HISTORY", {})
    monkeypatch.setattr(v287, "_WATCHDOG_BLOCKED_LOGGED", set())
    monkeypatch.setattr(v287, "_monitoring_interval_s", lambda _broker: 10.0)
    return v287


def _flight(age_s: float, thread=None, **extra):
    flight = {
        "event": threading.Event(),
        "result": None,
        "error": None,
        "started_at": time.monotonic() - age_s,
        "finished_at": 0.0,
        "thread": thread,
        "broker": object(),
    }
    flight.update(extra)
    return flight


@pytest.fixture
def blocked_thread():
    release = threading.Event()

    def blocked_balance_worker():
        release.wait(10.0)

    thread = threading.Thread(target=blocked_balance_worker, daemon=True)
    thread.start()
    yield thread
    release.set()
    thread.join(5.0)


def _install_flights(monkeypatch, v287, flights):
    v286 = types.SimpleNamespace(_AUTH_LOCK=threading.RLock(), _AUTH_FLIGHTS=flights)
    monkeypatch.setattr(v287, "_v286", lambda: v286)
    return v286


def test_watchdog_is_disabled_by_default_and_takes_no_action(monkeypatch, blocked_thread):
    monkeypatch.delenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", raising=False)
    v287 = _load_v287(monkeypatch)
    flight = _flight(35.0, blocked_thread)
    _install_flights(monkeypatch, v287, {1: flight})
    assert v287._watchdog_enabled() is False
    assert v287._retire_stale_flights() == 0
    assert "retired" not in flight


def test_watchdog_retires_stalled_flight_before_ttl_without_publishing(monkeypatch, caplog, blocked_thread):
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", "true")
    v287 = _load_v287(monkeypatch)
    flight = _flight(31.0, blocked_thread)
    flights = {1: flight}
    _install_flights(monkeypatch, v287, flights)
    caplog.set_level(logging.WARNING)
    assert v287._retire_stale_flights() == 1
    assert flight["retired"] is True and flights == {}
    assert flight["event"].is_set() is False and flight["result"] is None
    assert "reason=stalled_no_progress" in caplog.text
    assert "KRAKEN_POSITION_V287_RETIRED_WORKER_STACK" in caplog.text
    assert "blocked_balance_worker" in caplog.text


def test_watchdog_never_retires_a_slow_but_progressing_flight(monkeypatch, blocked_thread):
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", "1")
    v287 = _load_v287(monkeypatch)
    now = time.monotonic()
    paced = _flight(35.0, blocked_thread, progress_at=now - 35.0, progress_until=now + 25.0)
    progressing = _flight(35.0, blocked_thread, progress_at=now - 5.0, progress_until=now - 5.0)
    _install_flights(monkeypatch, v287, {1: paced, 2: progressing})
    assert v287._retire_stale_flights() == 0


def test_watchdog_respects_retired_worker_thread_ceiling(monkeypatch, caplog, blocked_thread):
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", "1")
    v287 = _load_v287(monkeypatch)
    v287._track_retired_worker(blocked_thread, 1, 95.0)
    flight = _flight(31.0, blocked_thread)
    _install_flights(monkeypatch, v287, {1: flight})
    caplog.set_level(logging.WARNING)
    assert v287._retire_stale_flights() == 0
    assert v287._retire_stale_flights() == 0
    assert "retired" not in flight
    assert caplog.text.count("reason=retired_worker_thread_ceiling") == 1
    assert "CRITICAL" in caplog.text


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def test_watchdog_window_cap_and_backoff_fail_closed(monkeypatch, blocked_thread):
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", "1")
    v287 = _load_v287(monkeypatch)
    handler = _ListHandler()
    logger = v287.LOGGER
    monkeypatch.setattr(logger, "disabled", False)
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    logger.addHandler(handler)
    try:
        now = time.monotonic()
        v287._WATCHDOG_HISTORY[1] = [now - 5.0]
        flight = _flight(31.0, blocked_thread)
        _install_flights(monkeypatch, v287, {1: flight})
        assert v287._retire_stale_flights() == 0
        assert any("reason=backoff" in m for m in handler.messages)
        v287._WATCHDOG_HISTORY[1] = [now - 500.0, now - 400.0, now - 200.0]
        assert v287._retire_stale_flights() == 0
        assert any("reason=window_cap_reached" in m for m in handler.messages)
        assert "retired" not in flight
    finally:
        logger.removeHandler(handler)


def test_watchdog_bounds_keep_ttl_and_rate_values(monkeypatch):
    v287 = _load_v287(monkeypatch)
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_STALL_S", "500")
    assert v287._watchdog_stall_s() == 40.0
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_STALL_S", "nan")
    assert v287._watchdog_stall_s() == 30.0
    assert v287._WATCHDOG_STALL_MAX_S < 90.0 - 0.55 * 90.0
    assert v287._WATCHDOG_RETIRED_ALIVE_CEILING == 1
    assert v287._WATCHDOG_MAX_PER_WINDOW == 3
    from bot.kraken_rate_profiles import KrakenRateMode, get_kraken_rate_profile

    assert get_kraken_rate_profile(KrakenRateMode.STANDARD)["monitoring"]["min_interval_seconds"] == 10.0


def test_live_flight_reported_once_at_30_seconds(monkeypatch, caplog, blocked_thread):
    v287 = _load_v287(monkeypatch)
    young = _flight(10.0, blocked_thread)
    old = _flight(31.0, blocked_thread, progress_phase="rate_prewait")
    _install_flights(monkeypatch, v287, {1: young, 2: old})
    caplog.set_level(logging.WARNING)
    v287._report_live_flights()
    v287._report_live_flights()
    assert caplog.text.count("KRAKEN_POSITION_V287_LIVE_FLIGHT_SLOW") == 1
    assert "phase=rate_prewait" in caplog.text and "watchdog_enabled=false" in caplog.text


def test_retired_tracking_full_is_logged_once(monkeypatch, caplog, blocked_thread):
    v287 = _load_v287(monkeypatch)
    monkeypatch.setattr(v287, "_RETIRED_WORKER_LIMIT", 0)
    monkeypatch.setattr(v287, "_RETIRED_TRACKING_FULL_LOGGED", False)
    caplog.set_level(logging.WARNING)
    v287._track_retired_worker(blocked_thread, 1, 95.0)
    v287._track_retired_worker(blocked_thread, 1, 95.0)
    assert caplog.text.count("KRAKEN_POSITION_V287_RETIRED_WORKER_TRACKING_FULL") == 1


def _patched_private_call(monkeypatch):
    from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286

    calls = []

    class FakeKrakenBroker:
        account_identifier = "platform"

        def _kraken_private_call(self, method, **kwargs):
            calls.append(method)
            return {"error": [], "result": {}}

    monkeypatch.setattr(v286, "_broker_module", lambda: types.SimpleNamespace(KrakenBroker=FakeKrakenBroker))
    monkeypatch.setattr(v286, "_read_rate_delay", lambda *_a, **_k: (0.0, "monitoring"))
    monkeypatch.setattr(v286, "_instance_rate_gate", lambda _broker: threading.Lock())
    monkeypatch.setattr(v286._WORKER_CONTEXT, "flight", None, raising=False)
    assert v286._patch_private_read_prewait() is True
    return v286, FakeKrakenBroker(), calls


def test_retired_worker_sends_no_balance_request_after_gate(monkeypatch, caplog):
    v286, broker, calls = _patched_private_call(monkeypatch)
    flight = {"retired": True}
    errors = []

    def worker():
        v286._WORKER_CONTEXT.flight = flight
        try:
            broker._kraken_private_call("Balance", category="monitoring")
        except RuntimeError as exc:
            errors.append(str(exc))

    caplog.set_level(logging.WARNING)
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(5.0)
    assert calls == []
    assert errors == ["kraken_authoritative_position_flight_retired_before_request"]
    assert "request_sent=false nonce_consumed=false" in caplog.text


def test_live_worker_records_progress_and_other_methods_are_untouched(monkeypatch):
    v286, broker, calls = _patched_private_call(monkeypatch)
    flight = {}

    def worker():
        v286._WORKER_CONTEXT.flight = flight
        broker._kraken_private_call("Balance", category="monitoring")
        broker._kraken_private_call("OpenPositions", category="monitoring")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(5.0)
    assert calls == ["Balance", "OpenPositions"]
    assert flight["progress_phase"] == "request_finished"
    flight["retired"] = True
    broker._kraken_private_call("Balance", category="monitoring")  # no worker flight on this thread
    assert calls[-1] == "Balance"


FAKE_A = ("fake-key-a", "fake-secret-a")
FAKE_B = ("fake-key-b", "fake-secret-b")


def _clear_aliases(monkeypatch):
    for name in ("DAIVON", "DAIVON_FRAZIER"):
        for part in ("API_KEY", "API_SECRET"):
            monkeypatch.delenv(f"KRAKEN_USER_{name}_{part}", raising=False)


def _set(monkeypatch, alias, pair):
    if pair[0] is not None:
        monkeypatch.setenv(f"KRAKEN_USER_{alias}_API_KEY", pair[0])
    if pair[1] is not None:
        monkeypatch.setenv(f"KRAKEN_USER_{alias}_API_SECRET", pair[1])


@pytest.mark.parametrize(
    "aliases,expected",
    [
        ({}, "missing"),
        ({"DAIVON": FAKE_A}, "complete"),
        ({"DAIVON_FRAZIER": FAKE_A}, "complete"),
        ({"DAIVON": FAKE_A, "DAIVON_FRAZIER": FAKE_A}, "complete"),
        ({"DAIVON": FAKE_A, "DAIVON_FRAZIER": FAKE_B}, "conflicting"),
        ({"DAIVON": (FAKE_A[0], None), "DAIVON_FRAZIER": FAKE_A}, "incomplete"),
        ({"DAIVON": (FAKE_A[0], None), "DAIVON_FRAZIER": (None, FAKE_A[1])}, "incomplete"),
        ({"DAIVON": ("   ", "  ")}, "incomplete"),
    ],
)
def test_customer_credential_alias_states(monkeypatch, aliases, expected):
    from bot import kraken_user_connection_convergence_v90_patch as v90

    _clear_aliases(monkeypatch)
    for alias, pair in aliases.items():
        _set(monkeypatch, alias, pair)
    assert v90.kraken_user_credential_state("daivon_frazier")[0] == expected


def test_connect_rejects_conflicting_aliases_without_broker_io_or_values(monkeypatch, caplog):
    from bot import kraken_user_connection_convergence_v90_patch as v90

    _clear_aliases(monkeypatch)
    _set(monkeypatch, "DAIVON", FAKE_A)
    _set(monkeypatch, "DAIVON_FRAZIER", FAKE_B)
    connects = []

    class FakeBroker:
        def __init__(self, account_type):
            self.account_type = account_type
            self.user_id = "daivon_frazier"
            self.credentials_configured = True
            self.connected = False

        def connect(self):
            connects.append(self.account_type)
            return True

    assert v90._patch_kraken_connect(FakeBroker, "user") is True
    assert v90._patch_kraken_connect(FakeBroker, "user") is False
    caplog.set_level(logging.WARNING)
    customer = FakeBroker("user")
    assert customer.connect() is False
    assert customer.credentials_configured is False and connects == []
    assert "state=conflicting" in caplog.text and "fake-" not in caplog.text
    assert FakeBroker("platform").connect() is True
    _clear_aliases(monkeypatch)
    assert FakeBroker("user").connect() is True  # missing: original connect owns the not-configured path


class _FakeIsolation:
    def __init__(self):
        self.failures = []

    def register_account(self, *args):
        pass

    def can_execute_operation(self, *args):
        return True, ""

    def record_failure(self, *args):
        self.failures.append(args[-1])

    def record_success(self, *args, **kwargs):
        pass


def _manager_with_fake_kraken(monkeypatch, configured, config_state=None):
    import bot.multi_account_broker_manager as mabm

    class FakeKrakenBroker:
        def __init__(self, account_type=None, user_id=None):
            self.account_type = account_type
            self.user_id = user_id
            self.credentials_configured = configured
            self.connected = False
            if config_state is not None:
                self.nija_credential_config_state = config_state

        def connect(self):
            return False

    monkeypatch.setattr(mabm, "KrakenBroker", FakeKrakenBroker)
    manager = mabm.MultiAccountBrokerManager()
    manager.isolation_manager = _FakeIsolation()
    return mabm, manager


@pytest.mark.parametrize("config_state", ["missing", "incomplete", "conflicting"])
def test_missing_credentials_never_count_against_breaker(monkeypatch, config_state):
    mabm, manager = _manager_with_fake_kraken(monkeypatch, configured=False, config_state=config_state)
    for _ in range(10):
        broker = manager.add_user_broker("daivon_frazier", mabm.BrokerType.KRAKEN)
        assert broker is not None and broker.credentials_configured is False
    assert manager.isolation_manager.failures == []


def test_configured_connect_failures_still_count_against_breaker(monkeypatch):
    mabm, manager = _manager_with_fake_kraken(monkeypatch, configured=True)
    for _ in range(5):
        manager.add_user_broker("daivon_frazier", mabm.BrokerType.KRAKEN)
    assert len(manager.isolation_manager.failures) == 5
    assert all(failure is not None for failure in manager.isolation_manager.failures)


def test_watchdog_spares_balance_waiting_behind_paced_gate_holder(monkeypatch, blocked_thread):
    monkeypatch.setenv("NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED", "1")
    v287 = _load_v287(monkeypatch)
    now = time.monotonic()
    waiting = _flight(35.0, blocked_thread, progress_at=now - 35.0, progress_phase="worker_started")
    v286 = _install_flights(monkeypatch, v287, {1: waiting})
    v286.gate_progress_until = lambda _broker: now + 25.0  # e.g. a Micro-Cap TradeBalance pacing wait
    assert v287._retire_stale_flights() == 0
    v286.gate_progress_until = lambda _broker: now - 31.0  # the gate holder itself stopped moving
    assert v287._retire_stale_flights() == 1
    assert waiting["retired"] is True


def test_gate_progress_includes_non_balance_pacing(monkeypatch):
    from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286

    _v286, broker, calls = _patched_private_call(monkeypatch)
    monkeypatch.setattr(v286, "_read_rate_delay", lambda *_a, **_k: (0.002, "monitoring"))
    before = time.monotonic()
    broker._kraken_private_call("TradeBalance", category="monitoring")
    assert calls == ["TradeBalance"]
    assert v286.gate_progress_until(broker) >= before


def test_non_kraken_rejections_still_count_against_breaker(monkeypatch):
    import bot.multi_account_broker_manager as mabm

    class FakeCoinbaseBroker:
        def __init__(self, *args, **kwargs):
            self.credentials_configured = False  # Coinbase leaves the base default after a rejected auth
            self.connected = False

        def connect(self):
            return False

    monkeypatch.setattr(mabm, "CoinbaseBroker", FakeCoinbaseBroker)
    manager = mabm.MultiAccountBrokerManager()
    manager.isolation_manager = _FakeIsolation()
    for _ in range(5):
        manager.add_user_broker("alice", mabm.BrokerType.COINBASE)
    assert len(manager.isolation_manager.failures) == 5
    assert all(failure is not None for failure in manager.isolation_manager.failures)


def test_production_registration_tags_broker_before_worker_starts(monkeypatch):
    from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286

    release = threading.Event()
    seen = []

    def worker(flight, broker):
        seen.append(flight.get("broker") is broker)
        release.wait(5.0)

    broker = types.SimpleNamespace(account_identifier="platform")
    monkeypatch.setattr(v286, "_finish_auth_flight", worker)
    monkeypatch.setattr(v286, "_auth_wait_s", lambda: 0.05)
    monkeypatch.setattr(v286, "_balance_rows_while_waiting", lambda *_a: None)
    monkeypatch.setattr(v286, "_AUTH_FLIGHTS", {})
    try:
        with pytest.raises(TimeoutError):
            v286._authoritative_positions(broker)
        assert v286._AUTH_FLIGHTS[id(broker)]["broker"] is broker
        assert seen == [True]
    finally:
        release.set()


@pytest.mark.parametrize("config_state", [None, "complete"])
def test_pre_credential_kraken_connect_failures_still_count(monkeypatch, config_state):
    mabm, manager = _manager_with_fake_kraken(monkeypatch, configured=False, config_state=config_state)
    for _ in range(5):
        manager.add_user_broker("daivon_frazier", mabm.BrokerType.KRAKEN)
    assert len(manager.isolation_manager.failures) == 5


def test_v90_records_credential_config_state(monkeypatch):
    from bot import kraken_user_connection_convergence_v90_patch as v90

    class FakeBroker:
        account_type = "user"
        user_id = "daivon_frazier"

        def connect(self):
            return True

    monkeypatch.setattr(v90, "kraken_user_credential_state", lambda _uid: ("missing", ()))
    assert v90._patch_kraken_connect(FakeBroker, "user") is True
    broker = FakeBroker()
    broker.connect()
    assert broker.nija_credential_config_state == "missing"


def test_retired_worker_skips_pacing_wait_when_retired_before_gate(monkeypatch):
    v286, broker, calls = _patched_private_call(monkeypatch)
    paced = []
    monkeypatch.setattr(v286, "_read_rate_delay", lambda *_a, **_k: paced.append(1) or (5.0, "monitoring"))
    v286._WORKER_CONTEXT.flight = {"retired": True}
    try:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="retired_before_request"):
            broker._kraken_private_call("Balance", category="monitoring")
        assert time.monotonic() - started < 1.0
    finally:
        v286._WORKER_CONTEXT.flight = None
    assert paced == [] and calls == []


def test_worker_retired_during_pacing_wait_sends_nothing(monkeypatch):
    v286, broker, calls = _patched_private_call(monkeypatch)
    flight = {}

    def delay(*_a, **_k):
        flight["retired"] = True
        return 0.002, "monitoring"

    monkeypatch.setattr(v286, "_read_rate_delay", delay)
    v286._WORKER_CONTEXT.flight = flight
    try:
        with pytest.raises(RuntimeError, match="retired_before_request"):
            broker._kraken_private_call("Balance", category="monitoring")
    finally:
        v286._WORKER_CONTEXT.flight = None
    assert calls == []


def _priority_broker(monkeypatch, enabled=True):
    from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286

    order = []
    gate = threading.Lock()

    class FakeKrakenBroker:
        account_identifier = "platform"

        def _kraken_private_call(self, method, **kwargs):
            order.append(method)
            time.sleep(0.01)
            return {"error": [], "result": {}}

    monkeypatch.setattr(v286, "_broker_module", lambda: types.SimpleNamespace(KrakenBroker=FakeKrakenBroker))
    monkeypatch.setattr(v286, "_read_rate_delay", lambda *_a, **_k: (0.0, "monitoring"))
    monkeypatch.setattr(v286, "_instance_rate_gate", lambda _broker: gate)
    monkeypatch.setattr(v286, "_BALANCE_WAITERS", {})
    monkeypatch.setattr(v286._WORKER_CONTEXT, "flight", None, raising=False)
    if enabled:
        monkeypatch.setenv("NIJA_KRAKEN_BALANCE_PRIORITY_ENABLED", "1")
    else:
        monkeypatch.delenv("NIJA_KRAKEN_BALANCE_PRIORITY_ENABLED", raising=False)
    assert v286._patch_private_read_prewait() is True
    return v286, FakeKrakenBroker(), gate, order


def _start(broker, method):
    thread = threading.Thread(target=broker._kraken_private_call, args=(method,), daemon=True)
    thread.start()
    return thread


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_balance_priority_is_off_by_default(monkeypatch):
    v286, broker, _gate, order = _priority_broker(monkeypatch, enabled=False)
    broker._kraken_private_call("Balance")
    assert order == ["Balance"] and v286._BALANCE_WAITERS == {}


@pytest.mark.parametrize("trial", range(10))
def test_waiting_balance_goes_before_queued_reads(monkeypatch, trial):
    v286, broker, gate, order = _priority_broker(monkeypatch)
    gate.acquire()
    readers = [_start(broker, "OpenPositions") for _ in range(3)]
    time.sleep(0.02)
    balance = _start(broker, "Balance")
    _wait_until(lambda: v286._BALANCE_WAITERS.get(id(broker)) == 1)
    later = [_start(broker, "TradeBalance") for _ in range(2)]
    time.sleep(0.02)
    gate.release()
    for thread in readers + [balance] + later:
        thread.join(5.0)
    assert order[0] == "Balance"
    assert sorted(order) == sorted(["Balance", "OpenPositions", "OpenPositions", "OpenPositions",
                                    "TradeBalance", "TradeBalance"])
    assert v286._BALANCE_WAITERS == {}


def test_non_balance_yield_is_bounded(monkeypatch):
    v286, broker, _gate, order = _priority_broker(monkeypatch)
    monkeypatch.setattr(v286, "_BALANCE_PRIORITY_MAX_YIELD_S", 0.2)
    v286._BALANCE_WAITERS[id(broker)] = 1
    handler = _ListHandler()
    v286.LOGGER.addHandler(handler)
    monkeypatch.setattr(v286.LOGGER, "disabled", False)
    monkeypatch.setattr(v286.LOGGER, "level", logging.DEBUG)
    try:
        started = time.monotonic()
        broker._kraken_private_call("OpenPositions")
        elapsed = time.monotonic() - started
    finally:
        v286.LOGGER.removeHandler(handler)
    assert order == ["OpenPositions"]
    assert 0.15 <= elapsed < 1.5
    assert any("YIELD_BOUND" in m for m in handler.messages)


def test_balance_priority_keeps_pacing_and_mutating_calls(monkeypatch):
    v286, broker, gate, order = _priority_broker(monkeypatch)
    paced = []
    monkeypatch.setattr(v286, "_read_rate_delay", lambda _b, method, *_a: paced.append(method) or (0.0, "monitoring"))
    monkeypatch.setattr(v286, "_mutating_methods", lambda: {"AddOrder"})
    v286._BALANCE_WAITERS[id(broker)] = 1
    gate.acquire()
    try:
        broker._kraken_private_call("AddOrder")
    finally:
        gate.release()
        v286._BALANCE_WAITERS.clear()
    broker._kraken_private_call("Balance")
    assert order == ["AddOrder", "Balance"] and paced == ["Balance"]


def test_balance_waiter_released_when_gate_acquire_fails(monkeypatch):
    v286, broker, _gate, _order = _priority_broker(monkeypatch)

    class BrokenGate:
        def acquire(self):
            raise RuntimeError("gate_unavailable")

    monkeypatch.setattr(v286, "_instance_rate_gate", lambda _broker: BrokenGate())
    with pytest.raises(RuntimeError, match="gate_unavailable"):
        broker._kraken_private_call("Balance")
    assert v286._BALANCE_WAITERS == {}
