"""Offline regression controls for fallback identity, without broker calls."""
import queue
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bot import capital_refresh_stall_guard_v35 as guard


@pytest.mark.parametrize("path", ["timeout", "missing_result", "queue_timeout"])
@pytest.mark.parametrize("changed", [False, True])
def test_fallback_revalidates_identity(monkeypatch, path, changed):
    old = Mock()
    old.public.return_value = {"scope": "original"}
    current = Mock() if changed else old
    broker = object()
    monkeypatch.setattr(guard._identity, "binding_for", lambda *_: current)
    monkeypatch.setattr(guard._identity, "verify",
                        lambda a, b, **kw: (a is not None and a is b, "test"))
    now = time.monotonic()
    observation = guard._Observation(42.0, now, time.time(), 1, old)
    monkeypatch.setattr(guard, "_OBSERVATIONS", {"kraken": observation})
    monkeypatch.setattr(guard, "_WAS_TIMING_OUT", {})
    monkeypatch.setattr(guard, "_LAST_TIMEOUT_LOGGED", {})
    monkeypatch.setattr(guard, "_REFRESH_CONTEXT", SimpleNamespace())
    event = None if path == "queue_timeout" else Mock()
    if event is not None:
        event.wait.return_value = path == "missing_result"
    batch = guard._BalanceFetchBatch.__new__(guard._BalanceFetchBatch)
    batch._bindings = {"kraken": old}
    batch._cycle_deadline = now
    batch._flights = {"kraken": guard._Flight(
        Mock(), queue.Queue(), 1, now, 0, event, {})}
    assert batch.result_for("kraken", broker) == (0.0 if changed else 42.0)
    if changed:
        assert guard._REFRESH_CONTEXT.excluded_brokers["kraken"]["cached_valid"] is False
    else:
        assert guard._REFRESH_CONTEXT.fallback_brokers["kraken"]["identity"] == {"scope": "original"}


def test_unverified_initial_binding_is_not_reusable(monkeypatch):
    binding = object()
    monkeypatch.setattr(guard._identity, "verify",
                        lambda a, b, **kw: (a is not None and a is b, "test"))
    batch = guard._BalanceFetchBatch.__new__(guard._BalanceFetchBatch)
    batch._bindings = {"kraken": binding}
    assert not batch.observation_identity_check(
        "kraken", SimpleNamespace(binding=binding))[0]
