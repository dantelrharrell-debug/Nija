"""Regression tests for capital-flow coordinator safety contracts.

Authoritative contracts pinned here (sources in parentheses):

* K1 freshness authority: ``CapitalAuthority.get_snapshot_publication_status()``
  is the only source of truth for stale/expired publication; a stale publication
  is never returned or announced as published
  (bot/current_capital_snapshot_freshness_repair_patch.py docstring,
  bot/tests/test_capital_snapshot_publication_status.py).
* K2 zero live balance: a live balance of exactly 0 never resurrects a previous
  positive balance.  The base coordinator drops zero rows; CapitalAuthority
  rejects the resulting hollow snapshot fail-closed
  (bot/capital_authority.py "EMPTY SNAPSHOT REJECTED"); v209 restores exact-zero
  live entries only at runtime (bot/runtime_zero_balance_completeness_v209_patch.py).
* K3 failed fetch (revised Rev 135): a failed fetch is never an observation; the
  coordinator excludes the broker and never republishes the previous authority
  balance.  The only sanctioned reuse is the identity-bound, TTL-limited,
  explicitly labelled fallback of the v35 stall guard
  (bot/capital_observation_identity.py, test_capital_observation_identity_v135).
* K4 snapshot age: the base coordinator records the age of the PREVIOUS snapshot
  (stage-2 comment); the runtime repair hook
  bot/current_snapshot_freshness_repair.py reports the current snapshot's own age.

NOTE: the original ``check_*`` functions were never collected by pytest and had
drifted from these contracts (wrong patch target ``capital_authority`` vs the
``bot.capital_authority`` module the coordinator imports, a dead
``_current_refresh_requires_stale`` hook, and an exact ``== 0.0`` age).
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from enum import Enum
from unittest.mock import patch

import pytest

import bot.capital_flow_state_machine as _cfsm
from bot.capital_authority import SnapshotPublicationStatus
from bot.capital_flow_state_machine import (
    CapitalBootstrapState,
    CapitalEventBus,
    CapitalEventType,
    CapitalRefreshCoordinator,
    CapitalRuntimeStateMachine,
    get_capital_bootstrap_fsm,
)


class _StubAuthority:
    """CapitalAuthority stub with configurable previous per-broker value."""

    def __init__(self, previous: float = 0.0) -> None:
        self._previous = previous
        self.reserve_pct = 0.10
        self.expected_brokers = 1
        self.opportunistic = False
        self.last_updated = datetime.now(timezone.utc)
        self.published = []

    def get_raw_per_broker(self, _broker_key: str) -> float:
        return self._previous

    def publish_snapshot(self, snapshot, writer_id: str) -> bool:
        self.published.append((snapshot, writer_id))
        return True


class _ZeroBalanceBroker:
    """Broker stub that returns an explicit zero balance."""

    def get_account_balance(self):
        return 0.0


class _FailingBroker:
    """Broker stub that always raises during balance fetch."""

    def get_account_balance(self):
        raise RuntimeError("balance fetch failed")


class _PositiveBroker:
    """Broker stub that returns a fixed positive balance."""

    def __init__(self, balance: float) -> None:
        self._balance = balance
        # Rev 137: a positive observation must be bound to an authenticated account.
        self.authenticated_account_id = 'acct-fixture-1'

    def get_account_balance(self):
        return self._balance


class _BrokerType(Enum):
    KRAKEN = "kraken"


class _TimestampedKrakenBroker(_PositiveBroker):
    def __init__(self, balance: float) -> None:
        super().__init__(balance)
        self._fetched_at = time.time()

    def get_balance_fetch_timestamp(self):
        return self._fetched_at

    def get_last_pricing_coverage(self):
        return 1.0

    def get_error_count(self):
        return 0


def _build_coordinator() -> tuple[CapitalRefreshCoordinator, CapitalRuntimeStateMachine]:
    bootstrap = get_capital_bootstrap_fsm()
    bootstrap.claim_bootstrap_ownership()
    bootstrap.force_transition(CapitalBootstrapState.BOOT_IDLE, "test reset")
    runtime = CapitalRuntimeStateMachine()
    coordinator = CapitalRefreshCoordinator(
        event_bus=CapitalEventBus(),
        bootstrap_fsm=bootstrap,
        runtime_fsm=runtime,
    )
    return coordinator, runtime


@contextmanager
def _freshness_repair_scoped():
    """Install the runtime freshness-repair hook on CapitalSnapshot, then undo it."""
    import bot.current_snapshot_freshness_repair as repair

    cls = _cfsm.CapitalSnapshot
    already = id(cls) in repair._PATCHED_CLASSES
    try:
        repair._patch_snapshot_class(_cfsm)
        yield
    finally:
        if not already:
            if "__getattribute__" in cls.__dict__:
                delattr(cls, "__getattribute__")
            repair._PATCHED_CLASSES.discard(id(cls))


def _refresh(authority, broker_map, trigger):
    coordinator, _runtime = _build_coordinator()
    with patch("bot.capital_authority.get_capital_authority", return_value=authority):
        return coordinator.execute_refresh(
            broker_map=broker_map, trigger=trigger, open_exposure_usd=0.0
        )


def test_zero_live_balance_never_reuses_previous_positive_balance() -> None:
    authority = _StubAuthority(previous=250.0)
    snapshot = _refresh(authority, {"kraken": _ZeroBalanceBroker()}, "test_zero")
    assert snapshot is not None
    assert snapshot.real_capital == 0.0
    assert snapshot.broker_balances == {}
    assert all(s.real_capital == 0.0 for s, _w in authority.published)


def test_hollow_zero_snapshot_is_rejected_by_real_authority_fail_closed() -> None:
    from bot.tests.test_capital_snapshot_publication_status import _make_bare_ca

    ca = _make_bare_ca()
    ca._hydrated = True
    snapshot = _refresh(ca, {"kraken": _ZeroBalanceBroker()}, "test_zero_real_ca")
    assert snapshot is None


def test_failed_fetch_never_reuses_previous_authority_balance() -> None:
    """K3 (revised Rev 135): a failed fetch is not an observation.

    The previous CapitalAuthority balance has no adapter/account provenance, so
    the base coordinator excludes the broker instead of republishing it.
    """
    authority = _StubAuthority(previous=250.0)
    snapshot = _refresh(authority, {"kraken": _FailingBroker()}, "test_fail_prev")
    assert snapshot is not None
    assert snapshot.broker_balances == {}
    assert snapshot.real_capital == 0.0
    assert all(s.real_capital == 0.0 for s, _w in authority.published)


def test_failed_fetch_without_previous_balance_excludes_broker() -> None:
    authority = _StubAuthority(previous=0.0)
    snapshot = _refresh(authority, {"kraken": _FailingBroker()}, "test_fail_noprev")
    assert snapshot is not None
    assert snapshot.broker_balances == {}
    assert snapshot.real_capital == 0.0


def _enum_kraken_snapshot():
    authority = _StubAuthority(previous=0.0)
    authority.last_updated = datetime.now(timezone.utc) - timedelta(minutes=10)
    snapshot = _refresh(
        authority,
        {_BrokerType.KRAKEN: _TimestampedKrakenBroker(226.45)},
        "test_enum_kraken_freshness",
    )
    assert snapshot is not None
    return snapshot


def test_enum_kraken_current_fetch_is_fresh_even_when_previous_snapshot_is_stale() -> None:
    snapshot = _enum_kraken_snapshot()
    assert snapshot.real_capital == 226.45
    assert snapshot.confidence.freshness_score > 0.90
    assert snapshot.is_fresh is True
    assert snapshot.is_stale is False
    # Base coordinator records the PREVIOUS snapshot's age (10 min), see K4.
    assert snapshot.snapshot_age_s >= 590.0


def test_runtime_repair_reports_current_snapshot_age_not_previous_age() -> None:
    with _freshness_repair_scoped():
        snapshot = _enum_kraken_snapshot()
        assert snapshot.is_fresh is True
        assert snapshot.is_stale is False
        assert 0.0 <= snapshot.snapshot_age_s < 5.0
    # Hook fully undone: base behaviour restored.
    assert "__getattribute__" not in _cfsm.CapitalSnapshot.__dict__


def test_stale_publication_is_never_returned_or_announced_as_published() -> None:
    """Expired/stale fallback: CapitalAuthority publication status is authoritative."""
    stale = SnapshotPublicationStatus(
        accepted=False,
        stale=True,
        reason="snapshot expired at publish",
        timestamp=datetime.now(timezone.utc),
        expiry=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    authority = _StubAuthority(previous=250.0)
    authority.get_snapshot_publication_status = lambda: stale
    coordinator, _runtime = _build_coordinator()
    events = []
    coordinator._bus.subscribe(lambda e: events.append(e.event_type))
    with patch("bot.capital_authority.get_capital_authority", return_value=authority):
        snapshot = coordinator.execute_refresh(
            broker_map={"kraken": _FailingBroker()},
            trigger="test_expired_fallback",
            open_exposure_usd=0.0,
        )
    coordinator._bus.dispatch_pending()
    assert snapshot is None
    assert CapitalEventType.SNAPSHOT_PUBLISHED not in events
    assert CapitalEventType.REFRESH_REQUESTED in events


def test_runtime_refresh_does_not_mutate_terminal_bootstrap_state() -> None:
    coordinator, _runtime = _build_coordinator()
    bootstrap = get_capital_bootstrap_fsm()
    bootstrap.force_transition(CapitalBootstrapState.RUNNING, "test terminal")
    authority = _StubAuthority(previous=0.0)
    snapshot = _refresh(authority, {"kraken": _PositiveBroker(50.0)}, "test_terminal_skip")
    assert snapshot is not None
    assert bootstrap.state == CapitalBootstrapState.RUNNING
