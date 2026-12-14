"""Rev 135 adversarial regressions: capital observations are identity-bound.

A capital observation may only be reused for the SAME brokerage, account scope,
authenticated credential/identity and adapter generation that produced it.
Failed fetches are never fresh observations.  Reproduces Dot's Rev 134
cross-adapter defect (reproduce_cross_adapter_cache.py) as a permanent test.
"""
from __future__ import annotations

import threading
import time
import types

import pytest

from bot import capital_observation_identity as ident
from bot import capital_refresh_stall_guard_v35 as g
from bot.capital_authority import get_capital_authority, reset_capital_authority_singleton


class Adapter:
    """Minimal fake adapter; ``who`` is the authenticated account identity."""

    def __init__(self, value=None, who="acct-A", broker_type="coinbase", error=None):
        self.value = value
        self.error = error
        self.authenticated_account_id = who
        self.broker_type = broker_type

    def get_account_balance(self):
        if self.error is not None:
            raise self.error
        if self.value is None:
            raise RuntimeError("balance unavailable")
        return self.value


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.setattr(g, "_IN_FLIGHT", {})
    monkeypatch.setattr(g, "_BROKER_SEQUENCE", {})
    monkeypatch.setattr(g, "_OBSERVATIONS", {})
    monkeypatch.setattr(g, "_LAST_TIMEOUT_LOGGED", {})
    monkeypatch.setattr(g, "_WAS_TIMING_OUT", {})
    monkeypatch.setattr(g, "_REFRESH_CONTEXT", threading.local())
    monkeypatch.setenv("NIJA_CAPITAL_FRESHNESS_TTL_S", "90")
    g._begin_refresh_context()


def _fetch(adapter, venue="coinbase"):
    batch = g._BalanceFetchBatch({venue: adapter})
    out = batch.result_for(venue, adapter)
    batch._flights[venue].thread.join(1.0)
    assert not batch._flights[venue].thread.is_alive()
    return out


def _status():
    return g.current_refresh_fallback_status()


# --- Dot's Rev 134 reproducer -------------------------------------------------

def test_failed_replacement_adapter_never_inherits_previous_adapter_balance():
    old, new = Adapter(123.45, who="acct-A"), Adapter(None, who="acct-A")
    assert _fetch(old) == 123.45
    g._begin_refresh_context()
    assert _fetch(new) == 0.0  # distinct adapter object, same label and account
    st = _status()
    assert "coinbase" in st["excluded_brokers"]
    assert st["all_recent"] is False
    assert "identity:adapter_replaced" in st["excluded_brokers"]["coinbase"]["reason"]


# --- account switching --------------------------------------------------------

def test_account_switch_on_a_new_adapter_is_rejected():
    assert _fetch(Adapter(500.0, who="acct-A")) == 500.0
    g._begin_refresh_context()
    assert _fetch(Adapter(None, who="acct-B")) == 0.0
    assert "coinbase" in _status()["excluded_brokers"]


def test_in_place_account_switch_on_same_object_is_rejected():
    adapter = Adapter(500.0, who="acct-A")
    assert _fetch(adapter) == 500.0
    adapter.authenticated_account_id = "acct-B"  # same object, new account
    adapter.value = None
    g._begin_refresh_context()
    assert _fetch(adapter) == 0.0
    reason = _status()["excluded_brokers"]["coinbase"]["reason"]
    assert "identity:" in reason and ("generation_mismatch" in reason or "authenticated_id_mismatch" in reason)


def test_in_place_credential_rotation_is_rejected():
    adapter = types.SimpleNamespace(_api_key="key-ONE", broker_type="coinbase")
    adapter.get_account_balance = lambda: 77.0
    assert _fetch(adapter) == 77.0
    adapter._api_key = "key-TWO"
    adapter.get_account_balance = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    g._begin_refresh_context()
    assert _fetch(adapter) == 0.0
    assert "identity:" in _status()["excluded_brokers"]["coinbase"]["reason"]


# --- failed / stale / unverifiable --------------------------------------------

def test_same_adapter_recent_observation_is_reused_and_labelled():
    adapter = Adapter(42.0)
    assert _fetch(adapter) == 42.0
    adapter.value = None
    g._begin_refresh_context()
    assert _fetch(adapter) == 42.0
    st = _status()
    assert st["source"] == "cached_live_observation"
    assert st["brokers"]["coinbase"]["identity_verified"] is True


def test_stale_observation_is_never_reused_even_with_matching_identity():
    adapter = Adapter(42.0)
    assert _fetch(adapter) == 42.0
    saved = g._OBSERVATIONS["coinbase"]
    g._OBSERVATIONS["coinbase"] = saved._replace(
        observed_monotonic=saved.observed_monotonic - 500.0,
        observed_epoch=saved.observed_epoch - 500.0,
    )
    adapter.value = None
    g._begin_refresh_context()
    assert _fetch(adapter) == 0.0
    assert "coinbase" in _status()["excluded_brokers"]


def test_unauthenticated_adapter_observation_is_not_reusable():
    adapter = types.SimpleNamespace(broker_type="coinbase")
    adapter.get_account_balance = lambda: 9.0
    assert _fetch(adapter) == 9.0  # live read is still returned
    adapter.get_account_balance = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    g._begin_refresh_context()
    assert _fetch(adapter) == 0.0
    assert "unauthenticated" in _status()["excluded_brokers"]["coinbase"]["reason"]


def test_observation_without_recorded_binding_is_unverifiable():
    adapter = Adapter(None)
    g._OBSERVATIONS["coinbase"] = g._Observation(
        10.0, time.monotonic(), time.time(), 1
    )
    assert _fetch(adapter) == 0.0
    assert "identity:" in _status()["excluded_brokers"]["coinbase"]["reason"]


def test_failed_fetch_is_not_represented_as_a_fresh_observation():
    adapter = Adapter(None)
    assert _fetch(adapter) == 0.0
    assert "coinbase" not in _status()["live_brokers"]
    assert "coinbase" not in g._OBSERVATIONS


def test_brokerage_label_must_match_adapter_brokerage():
    binding, reason = ident.describe(Adapter(1.0, broker_type="kraken"), "coinbase")
    assert binding is None and reason == "brokerage_label_mismatch"


# --- concurrency --------------------------------------------------------------

def test_concurrent_replacement_does_not_share_inflight_flight_or_result():
    gate = threading.Event()

    class Slow(Adapter):
        def get_account_balance(self):
            gate.wait(2.0)
            return self.value

    old, new = Slow(1.0, who="acct-A"), Slow(2.0, who="acct-B")
    b_old = g._BalanceFetchBatch({"coinbase": old})
    b_new = g._BalanceFetchBatch({"coinbase": new})
    assert b_old._flights["coinbase"] is not b_new._flights["coinbase"]
    gate.set()
    # Rev 137 (Dot check 3): the superseded worker's result is NOT consumable.
    assert b_old.result_for("coinbase", old) == 0.0
    assert b_new.result_for("coinbase", new) == 2.0
    obs = g._OBSERVATIONS["coinbase"]
    assert obs.binding is not None  # recorded under an identity


def test_binding_change_during_fetch_discards_observation():
    adapter = Adapter(None, who="acct-A")
    gate = threading.Event()

    def slow_balance():
        gate.wait(2.0)
        return 321.0

    adapter.get_account_balance = slow_balance
    batch = g._BalanceFetchBatch({"coinbase": adapter})
    adapter.authenticated_account_id = "acct-B"  # switches while in flight
    gate.set()
    assert batch.result_for("coinbase", adapter) == 0.0
    assert "coinbase" not in g._OBSERVATIONS


# --- identity helper ----------------------------------------------------------

def test_verify_rejects_every_mismatch_kind():
    a = Adapter(1.0, who="acct-A")
    rec = ident.binding_for(a, "coinbase")
    assert ident.verify(rec, ident.binding_for(a, "coinbase")) == (True, "ok") or \
        ident.verify(rec, ident.binding_for(a, "coinbase"))[0]
    assert not ident.verify(None, rec)[0]
    assert not ident.verify(rec, None)[0]
    assert not ident.verify(rec, ident.binding_for(Adapter(1.0, who="acct-A"), "coinbase"))[0]
    assert not ident.verify(rec, ident.binding_for(Adapter(1.0, who="acct-B"), "coinbase"))[0]


def test_binding_public_view_never_contains_credentials():
    adapter = types.SimpleNamespace(_api_key="super-secret-key-value", broker_type="coinbase")
    pub = ident.binding_for(adapter, "coinbase").public()
    assert "super-secret-key-value" not in repr(pub)


# --- CapitalAuthority preserve paths -----------------------------------------

class _ReadyManager:
    """Fully hydrated broker-manager stub (no startup window)."""

    platform_brokers: dict = {}
    _capital_bootstrap_barrier_started_at = None
    capital_startup_invariant_timeout_s = 0.0

    def has_registered_sources(self) -> bool:
        return True

    def refresh_registry(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _ready_manager():
    from importlib import import_module
    from unittest.mock import patch

    patchers = []
    for name in ("bot.multi_account_broker_manager", "multi_account_broker_manager"):
        try:
            import_module(name)
        except ModuleNotFoundError:
            continue
        p = patch(f"{name}.get_broker_manager", return_value=_ReadyManager())
        p.start()
        patchers.append(p)
    yield
    for p in patchers:
        p.stop()


def _authority_with(adapter_a):
    reset_capital_authority_singleton(clear_disk_cache=True)
    auth = get_capital_authority()
    auth.refresh({"coinbase": adapter_a}, _bypass_startup_lock=True)
    return auth


def test_authority_refresh_does_not_preserve_balance_for_replacement_adapter():
    auth = _authority_with(Adapter(250.0, who="acct-A"))
    assert auth.get_raw_per_broker("coinbase") == 250.0
    assert auth.get_broker_binding("coinbase") is not None
    auth.refresh({"coinbase": Adapter(0.0, who="acct-B")}, _bypass_startup_lock=True)  # zero read
    assert auth.get_raw_per_broker("coinbase") == 0.0


def test_authority_refresh_preserves_for_same_adapter_zero_read():
    adapter = Adapter(250.0, who="acct-A")
    auth = _authority_with(adapter)
    adapter.value = 0.0
    auth.refresh({"coinbase": adapter}, _bypass_startup_lock=True)
    # same identity: documented transient-zero preservation still applies
    assert auth.get_raw_per_broker("coinbase") == 250.0


def test_authority_pushed_feed_clears_binding():
    auth = _authority_with(Adapter(250.0, who="acct-A"))
    auth.force_accept_feed("coinbase", 10.0)
    assert auth.get_broker_binding("coinbase") is None


# --- Rev 136: late workers, real SDK client compatibility ---------------------

def test_late_worker_of_replaced_adapter_cannot_overwrite_newer_observation():
    gate = threading.Event()

    class Slow(Adapter):
        def get_account_balance(self):
            gate.wait(2.0)
            return self.value

    old, new = Slow(99.0, who="acct-A"), Adapter(20.0, who="acct-B")
    b_old = g._BalanceFetchBatch({"coinbase": old})        # sequence 1, still in flight
    assert _fetch(new) == 20.0                             # sequence 2 completes first
    gate.set()
    b_old._flights["coinbase"].thread.join(2.0)
    obs = g._OBSERVATIONS["coinbase"]
    assert obs.value == 20.0 and obs.sequence == 2
    assert obs.binding == ident.binding_for(new, "coinbase")


def test_okx_real_client_has_authenticated_identity_and_detects_rotation():
    bm = pytest.importorskip("bot.broker_manager")
    client = bm._OKXRestClient("OKXFIXTUREKEY1", "OKXFIXTURESECRET", "OKXPASS", simulated=True)
    adapter = types.SimpleNamespace(broker_type="okx", account_type="PLATFORM", user_id=None, client=client)
    first, reason = ident.describe(adapter, "okx")
    assert first is not None and first.authenticated and reason == "ok"
    adapter.client = bm._OKXRestClient("OKXFIXTUREKEY2", "OKXFIXTURESECRET", "OKXPASS", simulated=True)
    second, _ = ident.describe(adapter, "okx")
    assert second.credential_fp != first.credential_fp
    assert not ident.verify(first, second)[0]


def test_kraken_and_coinbase_sdk_clients_have_authenticated_identity():
    krakenex = pytest.importorskip("krakenex")
    adapter = types.SimpleNamespace(broker_type="kraken", account_type="PLATFORM", user_id=None,
                                    account_identifier="PLATFORM",
                                    api=krakenex.API(key="KRAKEN-FIXTURE-KEY-1", secret="c2VjcmV0"))
    b, reason = ident.describe(adapter, "kraken")
    assert b is not None and b.authenticated, reason
    adapter.api = krakenex.API(key="KRAKEN-FIXTURE-KEY-2", secret="c2VjcmV0")
    assert not ident.verify(b, ident.binding_for(adapter, "kraken"))[0]
    coinbase = pytest.importorskip("coinbase.rest")
    cb = types.SimpleNamespace(broker_type="coinbase", account_type="PLATFORM", user_id=None,
                               client=coinbase.RESTClient(api_key="organizations/x/apiKeys/FIX1",
                                                          api_secret="fixture-not-a-key"))
    assert ident.binding_for(cb, "coinbase").authenticated
