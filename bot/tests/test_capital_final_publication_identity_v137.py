"""Revision 137 adversarial checks: final publication identity (author-written).

These are the AUTHOR's checks derived from the Rev 137 directive items 2-7.  They are
NOT Dot's 13 independent checks (not yet supplied) and are not independent evidence.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import bot.capital_authority as ca_mod
import bot.capital_observation_identity as ident
from bot.capital_observation_identity import ObservationBinding
from bot.tests.test_capital_flow_state_machine_guards import (
    _StubAuthority, _build_coordinator, _PositiveBroker,
)
from bot.tests.test_capital_snapshot_publication_status import _make_bare_ca

WRITER = "mabm_capital_refresh_coordinator"


def _snap(balances, bindings=None, age_s=0.0):
    return SimpleNamespace(
        broker_balances=dict(balances), broker_bindings=dict(bindings or {}),
        computed_at=datetime.now(timezone.utc) - timedelta(seconds=age_s),
        open_exposure_usd=0.0, real_capital=float(sum(balances.values())),
        broker_count=len(balances),
    )


def _bound(venue):
    return ObservationBinding(venue, "PLATFORM", "fp-" + venue, "", 7, 1)


def _refresh(authority, broker_map, lookup=None):
    coordinator, _ = _build_coordinator()
    coordinator.live_adapter_lookup = lookup
    with patch("bot.capital_authority.get_capital_authority", return_value=authority):
        return coordinator.execute_refresh(broker_map=broker_map, trigger="t137", open_exposure_usd=0.0)


class _Broker(_PositiveBroker):
    def __init__(self, bal, acct):
        super().__init__(bal)
        self.authenticated_account_id = acct


# ---- item 2: rejected balances cannot be reintroduced at final publication ----
def test_authority_rejects_unbound_positive_balance():
    ca = _make_bare_ca()
    assert ca.publish_snapshot(_snap({"kraken": 100.0}, {}), WRITER) is False
    assert ca._broker_balances == {}
    assert ca.get_snapshot_publication_status().reason == "unbound_balances_rejected"


def test_authority_drops_only_the_unbound_broker():
    ca = _make_bare_ca()
    ok = ca.publish_snapshot(_snap({"kraken": 100.0, "coinbase": 50.0}, {"kraken": _bound("kraken")}), WRITER)
    assert ok is True
    assert ca._broker_balances == {"kraken": 100.0}


def test_authority_rejects_unauthenticated_binding():
    ca = _make_bare_ca()
    weak = ObservationBinding("kraken", "PLATFORM", "", "", 7, 1)
    assert ca.publish_snapshot(_snap({"kraken": 100.0}, {"kraken": weak}), WRITER) is False


# ---- items 3, 6, 7: replacement / switching between fetch and publish ----
def test_adapter_replaced_before_publish_balance_not_published():
    old, new = _Broker(100.0, "acct-A"), _Broker(5.0, "acct-A")
    auth = _StubAuthority()
    snap = _refresh(auth, {"kraken": old}, lookup=lambda key: new)   # live registry now holds `new`
    assert not auth.published or all(s.broker_balances == {} for s, _ in auth.published)
    assert snap is None


def test_account_switched_in_place_before_publish_balance_not_published():
    b = _Broker(100.0, "acct-A")
    orig = b.get_account_balance
    def switching():
        value = orig()
        b.authenticated_account_id = "acct-B"      # account switch after the observation
        return value
    b.get_account_balance = switching
    auth = _StubAuthority()
    snap = _refresh(auth, {"kraken": b})
    assert snap is None and not auth.published


def test_unchanged_adapter_still_publishes_with_binding():
    b = _Broker(100.0, "acct-A")
    auth = _StubAuthority()
    snap = _refresh(auth, {"kraken": b})
    assert snap is not None and snap.broker_balances == {"kraken": 100.0}
    assert snap.broker_bindings["kraken"].authenticated_id == "acct-A"


def test_gate_excludes_one_broker_keeps_the_other_and_recomputes_totals():
    a, c = _Broker(100.0, "acct-A"), _Broker(40.0, "acct-C")
    c_new = _Broker(40.0, "acct-OTHER")
    auth = _StubAuthority()
    auth.expected_brokers = 1
    snap = _refresh(auth, {"kraken": a, "coinbase": c}, lookup=lambda k: c_new if k == "coinbase" else a)
    assert snap.broker_balances == {"kraken": 100.0}
    assert snap.real_capital == pytest.approx(100.0)
    assert set(snap.broker_bindings) == {"kraken"}


def test_excluded_balance_is_not_reintroduced_by_the_next_failed_fetch():
    ca = _make_bare_ca()
    assert ca.publish_snapshot(_snap({"kraken": 100.0}, {"kraken": _bound("kraken")}), WRITER)
    class Failing:
        authenticated_account_id = "acct-A"
        def get_account_balance(self):
            raise RuntimeError("down")
    snap = _refresh(ca, {"kraken": Failing()})
    assert snap is None or snap.broker_balances.get("kraken", 0.0) == 0.0


# ---- item 5: warm start is hydrated, never ready, until a verified live publish ----
def test_warm_start_does_not_grant_readiness_or_bindings(tmp_path, monkeypatch):
    f = tmp_path / "state.json"
    now = datetime.now(timezone.utc).isoformat()
    f.write_text(json.dumps({
        "schema_version": ca_mod._STATE_SCHEMA_VERSION, "saved_at": now, "last_updated": now,
        "broker_balances": {"kraken": 250.0}, "broker_roles": {"kraken": "PLATFORM"},
        "expected_brokers": 1,
    }))
    monkeypatch.setattr(ca_mod, "_STATE_FILE", f)
    ca = _make_bare_ca()
    ca._state_max_age_s = 3600.0
    ca._broker_bindings = {}
    ca_mod.CAPITAL_SYSTEM_READY.clear()
    assert ca._load_cached_state() is True
    assert ca._broker_bindings == {}
    assert not ca_mod.CAPITAL_SYSTEM_READY.is_set()
    # first verified live publish grants readiness
    assert ca.publish_snapshot(_snap({"kraken": 260.0}, {"kraken": _bound("kraken")}), WRITER)
    assert ca_mod.CAPITAL_SYSTEM_READY.is_set()
    ca_mod.CAPITAL_SYSTEM_READY.clear()


# ---- item 4: Kraken proof bound to the original account; never relabelled ----
def _proofed_broker(acct="acct-A"):
    import bot.runtime_kraken_aggregate_valuation_confidence_v184_patch as v184
    b = SimpleNamespace(authenticated_account_id=acct)
    b._balance_last_updated = time.time()
    b._balance_fetch_errors = 0
    b.get_balance_fetch_timestamp = lambda: b._balance_last_updated
    b.get_last_pricing_coverage = lambda: 1.0
    b.get_error_count = lambda: 0
    v184._record_tradebalance_result(b, {"error": [], "result": {"eb": "250.0"}})
    b._balance_last_updated = getattr(b, v184._PROOF_TS_ATTR)
    return v184, b


def test_proof_valid_for_its_own_account():
    v184, b = _proofed_broker()
    ok, reason, eq, _ = v184._aggregate_proof_status(b)
    assert ok, reason


def test_proof_not_relabelled_after_account_switch():
    v184, b = _proofed_broker("acct-A")
    b.authenticated_account_id = "acct-B"
    ok, reason, _, _ = v184._aggregate_proof_status(b)
    assert ok is False and reason.startswith("aggregate_proof_identity_")


def test_proof_not_relabelled_after_credential_rotation_unstamped_proof_rejected():
    v184, b = _proofed_broker()
    setattr(b, v184._PROOF_BINDING_ATTR, None)       # unstamped legacy proof
    ok, reason, _, _ = v184._aggregate_proof_status(b)
    assert ok is False


def test_v227_observation_uses_stamped_binding_not_a_fresh_one():
    import bot.runtime_kraken_capital_admission_v227_patch as v227
    v184, b = _proofed_broker("acct-A")
    stamped = getattr(b, v184._PROOF_BINDING_ATTR)
    recorded = {}
    class Obs:
        def __init__(self, *a): recorded["a"] = a
    guard = SimpleNamespace(_OBSERVATIONS={}, _Observation=Obs, _OBSERVATION_LOCK=None, _REFRESH_CONTEXT=None, _BROKER_SEQUENCE={})
    b.authenticated_account_id = "acct-B"            # switch after proof
    v227._publish_same_cycle_provenance(guard, SimpleNamespace(), 250.0, time.time(), b)
    assert recorded["a"][-1] == stamped and recorded["a"][-1].authenticated_id == "acct-A"
