"""A cached Balance observed before an authoritative failure must never be republished."""
from __future__ import annotations

import threading
import time

import pytest

from bot import runtime_kraken_authoritative_snapshot_ownership_v305_patch as v305
from bot import runtime_kraken_balance_epoch_handoff_v312_patch as v312
from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286


class Broker:
    account_identifier = "USER:epoch"
    broker_type = "kraken"
    connected = True


@pytest.fixture(autouse=True)
def _isolated_cache(monkeypatch):
    monkeypatch.setattr(v312, "_OBSERVATIONS", {})
    monkeypatch.setattr(v312, "_credential_key", lambda _broker: ("credential:epoch", True))


def _balance(amount: str = "0.001") -> dict:
    return {"error": [], "result": {"XXBT": amount, "ZUSD": "10.0"}}


def test_observation_recorded_before_failure_is_rejected_and_evicted():
    broker = Broker()
    assert v312._record_observation(broker, _balance()) is True
    assert v312._fresh_observation(broker, not_before=0.0)["failure_serial"] == 0

    v286._record_snapshot_failure(broker, "local_read_contention_during_authoritative_position_fetch:1->2")

    assert v312._fresh_observation(broker, not_before=0.0) is None
    assert "credential:epoch" not in v312._OBSERVATIONS


def test_balance_observed_after_failure_is_accepted():
    broker = Broker()
    assert v312._record_observation(broker, _balance("0.001")) is True
    v286._record_snapshot_failure(broker, "authenticated_balance_request_failed")
    assert v312._record_observation(broker, _balance("0.002")) is True

    observation = v312._fresh_observation(broker, not_before=0.0)
    assert observation is not None
    assert observation["failure_serial"] == 1
    assert observation["response"]["result"]["XXBT"] == "0.002"


def test_unreadable_failure_serial_fails_closed():
    broker = Broker()
    broker._nija_authoritative_position_failure_serial_v286 = object()
    assert v312._record_observation(broker, _balance()) is True
    assert v312._fresh_observation(broker, not_before=0.0) is None


def test_rejected_balance_replay_during_overlapping_ordinary_read_stays_revoked():
    """Reviewer example: ordinary read at gen 1, Balance rejected, cached replay attempted."""
    broker = Broker()
    v286._record_snapshot_success(
        broker, [{"symbol": "BTC-USD", "quantity": 1.0, "authoritative_balance": True}]
    )
    entered = threading.Event()
    release = threading.Event()

    def ordinary(self):
        entered.set()
        assert release.wait(3)
        return []

    wrapped = v305._wrap_get_positions(ordinary)
    worker = threading.Thread(target=lambda: wrapped(broker))
    worker.start()
    replayed = []
    try:
        assert entered.wait(3)
        assert v312._record_observation(broker, _balance()) is True
        v286._record_snapshot_failure(broker, "local_read_contention_during_authoritative_position_fetch:1->2")
        with v286._AUTH_LOCK:
            observation = v312._fresh_observation(broker, not_before=0.0)
            if observation is not None:
                replayed.append(v312._rows_from_observation(broker, observation))
    finally:
        release.set()
        worker.join(timeout=3)

    assert not worker.is_alive()
    assert replayed == []
    assert broker._nija_authoritative_position_raw_generation_v286 == 1
    assert broker._nija_authoritative_position_snapshot_fetch_ok_v285 is False
    assert broker._nija_authoritative_position_failure_serial_v286 == 1


def test_observed_at_is_unchanged_by_epoch_binding():
    broker = Broker()
    before = time.monotonic()
    assert v312._record_observation(broker, _balance()) is True
    assert v312._fresh_observation(broker, not_before=before)["observed_at"] >= before
