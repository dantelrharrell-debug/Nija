from __future__ import annotations

import time
import traceback
from threading import RLock
from types import SimpleNamespace

import pytest

from bot import runtime_kraken_balance_epoch_handoff_v312_patch as v312


def test_failed_timeout_handoff_preserves_original_timeout(monkeypatch, caplog):
    broker = SimpleNamespace(account_identifier="PLATFORM")
    monkeypatch.setattr(v312, "_OBSERVATIONS", {})

    monkeypatch.setattr(v312, "_credential_key", lambda _broker: ("credential:test", True))

    def original(_broker):
        assert v312._record_observation(
            broker,
            {"error": [], "result": {"XXBT": "0.001"}},
        )
        raise TimeoutError("original authoritative Balance timeout")

    def broken_builder(_broker, _result):
        raise ValueError("private fixture diagnostic detail")

    fake_v286 = SimpleNamespace(
        _AUTH_LOCK=RLock(),
        _authoritative_positions=original,
        _build_authoritative_rows=broken_builder,
        _record_snapshot_success=lambda _broker, _rows: True,
    )
    monkeypatch.setattr(v312, "_v286", lambda: fake_v286)

    assert v312._patch_v286_authoritative_positions() is True
    with pytest.raises(TimeoutError, match="original authoritative Balance timeout") as caught:
        fake_v286._authoritative_positions(broker)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert "private fixture diagnostic detail" not in "".join(
        traceback.format_exception(caught.value)
    )
    assert "private fixture diagnostic detail" not in caplog.text
    assert "error_type=ValueError" in caplog.text


def test_failed_pre_read_handoff_uses_fallback_without_raw_error(monkeypatch, caplog):
    broker = SimpleNamespace(account_identifier="PLATFORM")
    monkeypatch.setattr(v312, "_OBSERVATIONS", {})
    monkeypatch.setattr(v312, "_credential_key", lambda _broker: ("fixture", True))
    flight = {"started_at": time.monotonic()}
    assert v312._record_observation(broker, {"error": [], "result": {"XXBT": "0.001"}})

    def broken_builder(_broker, _result):
        raise ValueError("private fixture diagnostic detail")

    def fallback(_flight, _broker):
        assert _flight is flight
        assert _broker is broker
        raise RuntimeError("normal-read failure")

    fake_v286 = SimpleNamespace(
        _AUTH_LOCK=RLock(), _finish_auth_flight=fallback, _build_authoritative_rows=broken_builder
    )
    monkeypatch.setattr(v312, "_v286", lambda: fake_v286)

    assert v312._patch_v286_finish_flight() is True
    with pytest.raises(RuntimeError, match="normal-read failure") as caught:
        fake_v286._finish_auth_flight(flight, broker)
    assert "private fixture diagnostic detail" not in "".join(
        traceback.format_exception(caught.value)
    )
    assert "private fixture diagnostic detail" not in caplog.text
    assert "error_type=ValueError" in caplog.text
