"""Repository-level pytest compatibility hooks.

The nested ``bot/tests/conftest.py`` deliberately stretches writer restart
fallbacks to 3600 seconds so production-style ``os._exit(75)`` timers cannot
kill the test runner.  One focused legacy test explicitly verifies the older
core-registration fallback setting.  During that one test only, remove the
broader writer grace so the production helper can fall back to the explicit
``NIJA_CORE_REGISTRATION_RESTART_GRACE_S`` value supplied by the test.

This file changes test-process environment only.  It does not alter production
restart timing, writer authority, broker execution, or fail-closed behavior.
"""
from __future__ import annotations

import os

import pytest

# Test processes only: the learning-state loaders default to the fail-closed protected mode, so the
# pre-existing JSON-state unit tests (unsigned fixtures) opt in to the explicit migration mode here.
# Production never reads this file; tests of the protected default clear the variable themselves.
os.environ.setdefault("NIJA_STATE_INTEGRITY_MODE", "standard")

_TARGET = (
    "bot/tests/test_runtime_startup_handoff_v87.py::"
    "RuntimeStartupHandoffV87Tests::"
    "test_core_registration_restart_is_bounded_and_nonzero"
)
_WRITER_GRACE = "NIJA_WRITER_AUTHORITY_RESTART_GRACE_S"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    if not item.nodeid.endswith(_TARGET):
        yield
        return

    previous = os.environ.pop(_WRITER_GRACE, None)
    try:
        yield
    finally:
        if previous is not None:
            os.environ[_WRITER_GRACE] = previous
        else:
            os.environ.pop(_WRITER_GRACE, None)


class _MemoryHwmBackend:
    """In-memory stand-in for the Redis high-water store (GET plus atomic compare-and-set)."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def cas(self, key, expected, new):
        if self.data.get(key) != expected:
            return False
        self.data[key] = new
        return True


@pytest.fixture(autouse=True)
def _independent_hwm_for_snapshot_tests(monkeypatch):
    """Protected snapshots require the independent mark; give each test a fresh in-memory store.

    Only acts when the test already imported ``bot.state_hwm`` (no import side effects for other
    tests). Tests of the configuration itself override or remove these settings explicitly.
    """
    import sys

    module = sys.modules.get("bot.state_hwm")
    if module is None:
        yield
        return
    module.set_backend_for_tests(_MemoryHwmBackend())
    monkeypatch.setenv(module.BACKEND_ENV, "redis")
    yield
    module.set_backend_for_tests(None)
