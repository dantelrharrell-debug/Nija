"""Revision 134: one canonical heartbeat, independently bounded consumers."""

import os
import time
from types import ModuleType, SimpleNamespace

import pytest

import bot.heartbeat_authority_single_source_patch as hb
import bot.heartbeat_state as heartbeat_state


@pytest.mark.parametrize(
    ("writer_limit", "convergence_limit", "age", "writer_allows", "convergence_allows", "threshold"),
    [
        (120, "90", 89, True, True, 90),
        (120, "90", 91, True, False, 90),
        (120, None, 91, True, False, 90),
        (120, "180", 121, False, False, 120),
        (120, "inf", 91, True, False, 90),
    ],
)
def test_convergence_keeps_own_ceiling_on_canonical_heartbeat(
    monkeypatch, writer_limit, convergence_limit, age, writer_allows, convergence_allows, threshold
):
    writer_key = "NIJA_WRITER_HEARTBEAT_MAX_AGE_S"
    convergence_key = "NIJA_RUNTIME_AUTHORITY_CONVERGENCE_HEARTBEAT_MAX_AGE_S"
    generation = 43
    monkeypatch.setenv(writer_key, str(writer_limit))
    if convergence_limit is None:
        monkeypatch.delenv(convergence_key, raising=False)
    else:
        monkeypatch.setenv(convergence_key, convergence_limit)
    monkeypatch.setenv("NIJA_WRITER_LEASE_GENERATION", str(generation))
    monkeypatch.setenv("NIJA_WRITER_LEASE_ACQUIRED", "1")
    monkeypatch.setenv("NIJA_WRITER_FENCING_TOKEN", "offline-fixture-writer")
    monkeypatch.setenv("NIJA_WRITER_HEARTBEAT_ACTIVE", "1")
    monkeypatch.setenv("NIJA_CORE_THREAD_ALIVE", "1")
    monkeypatch.delenv("KRAKEN_NONCE_LEASE_REQUIRED", raising=False)

    now = 10000.0
    monkeypatch.setattr(
        heartbeat_state,
        "time",
        SimpleNamespace(**{**vars(time), "monotonic": lambda: now}),
    )
    state = heartbeat_state.reset_heartbeat_state_for_testing()
    state.record_heartbeat(generation=generation, monotonic_timestamp=now - age)
    convergence = ModuleType("local_revision134_convergence_consumer")
    convergence._truthy = hb._truthy
    hb._patch_runtime_authority_convergence(convergence)
    writer = hb.heartbeat_check(source="offline-writer-review")
    assert writer[0] is writer_allows and writer[4] is True
    allowed, detail = convergence._heartbeat_ready()
    assert allowed is convergence_allows, detail
    if not convergence_allows:
        assert detail == f"heartbeat_stale age_s={age:.1f} max_age_s={threshold:.1f}"
    assert os.environ.get(convergence_key) == convergence_limit
