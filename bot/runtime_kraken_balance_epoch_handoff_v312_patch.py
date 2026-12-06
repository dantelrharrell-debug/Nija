"""Credential-scoped authenticated Kraken Balance epoch handoff v312.

Production evidence on 2026-08-31 showed a specific liveness race: an old
v286 authoritative PLATFORM Balance flight could remain pending while a newer
capital-refresh Balance call for the exact same Kraken credential completed
successfully. Position reconciliation then continued waiting on the older
worker even though NIJA already possessed a newer genuine authenticated response
from the same exchange account.

v312 allows authoritative position reconciliation to consume that newer
response, but only under strict provenance constraints:

* the Balance call completed successfully through the existing v299
  credential-scoped read path;
* v293 proved the credential scope; object-local/unproven identities are never
  shared;
* the observation is no older than a short bounded cache TTL (10 seconds by
  default, hard-capped below the existing position snapshot TTL);
* the observation belongs to the same reconciliation epoch: it was observed no
  earlier than one second before the authoritative attempt started;
* the Kraken payload is structurally valid (empty error list and Mapping result).

Two paths are covered. A newly-created v286 flight can use the observation before
issuing a redundant Balance call. A reconciliation caller already attached to an
older in-flight worker may, after its normal bounded timeout, use a newer
same-credential authenticated observation that arrived during that caller's own
reconciliation attempt. The old worker is never cancelled or force-released; it
may finish normally. This makes v312 useful both when installed before startup
and when a deployment converges while an older flight is already running.

The handoff only eliminates a redundant same-credential read. It does not alter
Kraken rate intervals, transport timeouts, nonce ordering, credential locking,
position freshness, capital readiness, writer/risk/kill-switch/order/fill gates,
or execution proof. It never fabricates a Balance response, position, cost
basis, readiness state, fill, heartbeat marker, or LIVE_ACTIVE transition.
"""
from __future__ import annotations

import copy
import importlib
import logging
import os
import threading
import time
from collections.abc import Mapping
from functools import wraps
from typing import Any, Callable

LOGGER = logging.getLogger("nija.runtime_kraken_balance_epoch_handoff_v312")
MARKER = "20260831-kraken-balance-epoch-handoff-v312"
RELEASE_ID = "20260831-runtime-convergence-v312"
_READY_FLAG = "NIJA_RUNTIME_KRAKEN_BALANCE_EPOCH_HANDOFF_V312_READY"
_V299_PATCH_ATTR = "_nija_kraken_balance_epoch_observer_v312"
_V286_FINISH_PATCH_ATTR = "_nija_kraken_balance_epoch_finish_handoff_v312"
_V286_POSITIONS_PATCH_ATTR = "_nija_kraken_balance_epoch_positions_handoff_v312"
_LOCK = threading.RLock()
_OBSERVATIONS: dict[str, dict[str, Any]] = {}


def _float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
        return default if parsed != parsed else parsed
    except Exception:
        return default


def _ttl_s() -> float:
    try:
        value = float(os.environ.get("NIJA_KRAKEN_BALANCE_EPOCH_HANDOFF_TTL_S", "10") or 10.0)
    except (TypeError, ValueError):
        value = 10.0
    return max(1.0, min(30.0, value))


def _epoch_slack_s() -> float:
    try:
        value = float(os.environ.get("NIJA_KRAKEN_BALANCE_EPOCH_HANDOFF_SLACK_S", "1") or 1.0)
    except (TypeError, ValueError):
        value = 1.0
    return max(0.0, min(2.0, value))


def _v286() -> Any:
    return importlib.import_module("bot.runtime_kraken_position_refresh_liveness_v286_patch")


def _v299() -> Any:
    return importlib.import_module("bot.runtime_kraken_credential_read_convergence_v299_patch")


def _clone(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def _chain_has_attr(callable_obj: Any, attr: str) -> bool:
    seen: set[int] = set()
    current = callable_obj
    for _ in range(128):
        if not callable(current) or id(current) in seen:
            return False
        seen.add(id(current))
        if bool(getattr(current, attr, False)):
            return True
        current = getattr(current, "__wrapped__", None)
    return False


def _credential_key(broker: Any) -> tuple[str, bool]:
    try:
        helper = getattr(_v299(), "_coordination_key", None)
        if callable(helper):
            key, proven = helper(broker)
            return str(key or ""), bool(proven)
    except Exception:
        return "", False
    return "", False


def _valid_balance_response(response: Any) -> bool:
    if not isinstance(response, Mapping):
        return False
    errors = response.get("error")
    if errors:
        return False
    return isinstance(response.get("result"), Mapping)


def _failure_serial(broker: Any) -> int | None:
    """Return v286's authoritative failure serial, or None when unreadable."""
    try:
        return int(getattr(broker, "_nija_authoritative_position_failure_serial_v286", 0) or 0)
    except (TypeError, ValueError):
        return None


def _record_observation(broker: Any, response: Any) -> bool:
    if not _valid_balance_response(response):
        return False
    key, proven = _credential_key(broker)
    if not key or not proven:
        return False
    now = time.monotonic()
    failure_serial = _failure_serial(broker)
    with _LOCK:
        _OBSERVATIONS[key] = {
            "identity": object(),
            "response": _clone(response),
            "observed_at": now,
            "failure_serial": failure_serial,
            "account": str(getattr(broker, "account_identifier", "unknown") or "unknown"),
        }
        if len(_OBSERVATIONS) > 64:
            oldest = sorted(
                _OBSERVATIONS.items(),
                key=lambda item: _float(item[1].get("observed_at")),
            )[: len(_OBSERVATIONS) - 64]
            for stale_key, _row in oldest:
                _OBSERVATIONS.pop(stale_key, None)
    return True


def _fresh_observation(broker: Any, *, not_before: float) -> dict[str, Any] | None:
    key, proven = _credential_key(broker)
    if not key or not proven:
        return None
    now = time.monotonic()
    with _LOCK:
        row = _OBSERVATIONS.get(key)
        if not isinstance(row, dict):
            return None
        observed_at = _float(row.get("observed_at"))
        age = max(0.0, now - observed_at)
        if age > _ttl_s():
            _OBSERVATIONS.pop(key, None)
            return None
        if observed_at + _epoch_slack_s() < max(0.0, float(not_before or 0.0)):
            return None
        # An authenticated failure recorded after this Balance was observed
        # (for example, local read contention rejecting this same response)
        # supersedes it. Never hand a pre-failure response to a later flight.
        recorded_serial = row.get("failure_serial")
        if recorded_serial is None or recorded_serial != _failure_serial(broker):
            _OBSERVATIONS.pop(key, None)
            return None
        response = row.get("response")
        if not _valid_balance_response(response):
            return None
        return {
            "identity": row.get("identity"),
            "response": _clone(response),
            "observed_at": observed_at,
            "failure_serial": row.get("failure_serial"),
            "age_s": age,
            "account": str(row.get("account") or "unknown"),
        }


def _build_observation_rows(broker: Any, observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    v286 = _v286()
    response = observation.get("response")
    if not _valid_balance_response(response):
        raise RuntimeError("v312_invalid_observation_response")
    result = response.get("result")
    builder = getattr(v286, "_build_authoritative_rows", None)
    if not callable(builder):
        raise RuntimeError("v312_v286_authoritative_helpers_unavailable")
    return builder(broker, result)


def _rows_from_observation(broker: Any, observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    recorder = getattr(_v286(), "_record_snapshot_success", None)
    if not callable(recorder):
        raise RuntimeError("v312_v286_authoritative_helpers_unavailable")
    rows = _build_observation_rows(broker, observation)
    recorder(broker, rows)
    return [dict(row) for row in rows]


def _snapshot_epoch(broker: Any) -> tuple[int, int]:
    return (
        getattr(broker, "_nija_authoritative_position_snapshot_generation_v285", 0),
        getattr(broker, "_nija_authoritative_position_failure_serial_v286", 0),
    )


def _log_handoff(broker: Any, observation: Mapping[str, Any], rows: list[dict[str, Any]], source: str) -> None:
    LOGGER.critical(
        "KRAKEN_BALANCE_EPOCH_V312_HANDOFF marker=%s account=%s source=%s held_assets=%d "
        "observation_age_s=%.3f same_credential=true credential_proven=true "
        "authenticated_balance=true newer_reconciliation_epoch=true redundant_read_eliminated=true "
        "old_worker_cancelled=false lock_force_release=false rate_interval_unchanged=true "
        "transport_timeout_unchanged=true snapshot_ttl_unchanged=true "
        "position_success_fabricated=false readiness_granted=false execution_proof_fabricated=false "
        "forced_trade=false forced_activation=false safety_gates_bypassed=false",
        MARKER,
        str(getattr(broker, "account_identifier", "unknown") or "unknown"),
        source,
        len(rows),
        float(observation.get("age_s", 0.0) or 0.0),
    )


def _patch_v299_observer() -> bool:
    v299 = _v299()
    current = getattr(v299, "_credential_balance_call", None)
    if not callable(current):
        return False
    if _chain_has_attr(current, _V299_PATCH_ATTR):
        return True
    original = current

    @wraps(original)
    def credential_balance_v312(broker: Any, call: Callable[[], Any]) -> Any:
        response = original(broker, call)
        if _record_observation(broker, response):
            LOGGER.debug(
                "KRAKEN_BALANCE_EPOCH_V312_OBSERVED marker=%s account=%s "
                "credential_proven=true authenticated_balance=true response_valid=true "
                "freshness_extended=false readiness_granted=false",
                MARKER,
                str(getattr(broker, "account_identifier", "unknown") or "unknown"),
            )
        return response

    setattr(credential_balance_v312, _V299_PATCH_ATTR, True)
    setattr(credential_balance_v312, "__wrapped__", original)
    v299._credential_balance_call = credential_balance_v312
    return True


def _patch_v286_finish_flight() -> bool:
    v286 = _v286()
    current = getattr(v286, "_finish_auth_flight", None)
    if not callable(current):
        return False
    if _chain_has_attr(current, _V286_FINISH_PATCH_ATTR):
        return True
    original = current

    @wraps(original)
    def finish_auth_flight_v312(flight: dict[str, Any], broker: Any) -> None:
        started_at = _float(flight.get("started_at")) if isinstance(flight, dict) else 0.0
        with v286._AUTH_LOCK:
            initial_epoch = _snapshot_epoch(broker)
            observation = _fresh_observation(broker, not_before=started_at)
        if observation is None or observation.get("identity") is None:
            return original(flight, broker)

        try:
            # Valuation can perform bounded public I/O. Keep it outside the
            # writer lock, then recheck the exact observation before publishing.
            rows = _build_observation_rows(broker, observation)
            with v286._AUTH_LOCK, _LOCK:
                fresh = _fresh_observation(broker, not_before=started_at)
                if (
                    not flight.get("retired")
                    and _snapshot_epoch(broker) == initial_epoch
                    and fresh is not None
                    and fresh.get("identity") is observation["identity"]
                ):
                    generation = v286._record_snapshot_success(broker, rows)
                    flight["result"] = v286._PublishedBalanceRows(rows, generation)
                    flight["error"] = None
                    flight["finished_at"] = time.monotonic()
                    flight["event"].set()
                else:
                    fresh = None
        except Exception as exc:
            LOGGER.warning(
                "KRAKEN_BALANCE_EPOCH_V312_HANDOFF_DEFERRED marker=%s account=%s source=new_flight_pre_read "
                "error_type=%s fallback=normal_authoritative_read fail_closed=true readiness_granted=false",
                MARKER,
                str(getattr(broker, "account_identifier", "unknown") or "unknown"),
                type(exc).__name__,
            )
            # Leave the handler before the fallback so a failure in it does
            # not render the private handoff error as an exception context.
            fresh = None
        if fresh is None:
            return original(flight, broker)
        _log_handoff(broker, fresh, rows, "new_flight_pre_read")

    setattr(finish_auth_flight_v312, _V286_FINISH_PATCH_ATTR, True)
    setattr(finish_auth_flight_v312, "__wrapped__", original)
    v286._finish_auth_flight = finish_auth_flight_v312
    return True


def _patch_v286_authoritative_positions() -> bool:
    """Recover after the normal bounded wait using newer authenticated data."""
    v286 = _v286()
    current = getattr(v286, "_authoritative_positions", None)
    if not callable(current):
        return False
    if _chain_has_attr(current, _V286_POSITIONS_PATCH_ATTR):
        return True
    original = current

    @wraps(original)
    def authoritative_positions_v312(broker: Any):
        attempt_started = time.monotonic()
        with v286._AUTH_LOCK:
            initial_epoch = _snapshot_epoch(broker)
        try:
            return original(broker)
        except TimeoutError as timeout_exc:
            observation = _fresh_observation(broker, not_before=attempt_started)
            if observation is None or observation.get("identity") is None:
                raise
            try:
                rows = _build_observation_rows(broker, observation)
                # A timed-out caller must not replace a worker publication
                # or revive evidence after an authoritative failure.
                with v286._AUTH_LOCK, _LOCK:
                    fresh = _fresh_observation(broker, not_before=attempt_started)
                    if (
                        _snapshot_epoch(broker) != initial_epoch
                        or fresh is None
                        or fresh.get("identity") is not observation["identity"]
                    ):
                        fresh = None
                    else:
                        v286._record_snapshot_success(broker, rows)
            except Exception as exc:
                LOGGER.warning(
                    "KRAKEN_BALANCE_EPOCH_V312_HANDOFF_DEFERRED marker=%s account=%s "
                    "source=bounded_wait_timeout_recovery error_type=%s "
                    "original_timeout_preserved=true fail_closed=true readiness_granted=false",
                    MARKER,
                    str(getattr(broker, "account_identifier", "unknown") or "unknown"),
                    type(exc).__name__,
                )
                raise timeout_exc from None
            if fresh is None:
                raise
            _log_handoff(broker, fresh, rows, "bounded_wait_timeout_recovery")
            return [dict(row) for row in rows]

    setattr(authoritative_positions_v312, _V286_POSITIONS_PATCH_ATTR, True)
    setattr(authoritative_positions_v312, "__wrapped__", original)
    v286._authoritative_positions = authoritative_positions_v312
    return True


def _register_manifest() -> bool:
    try:
        manifest = importlib.import_module("bot.runtime_release_manifest_patch")
        required = getattr(manifest, "_REQUIRED_FLAGS", None)
        if not isinstance(required, dict):
            return False
        required["runtime_kraken_balance_epoch_handoff_v312"] = _READY_FLAG
        return True
    except Exception:
        return False


def reconcile_once() -> dict[str, Any]:
    observer = _patch_v299_observer()
    finish_handoff = _patch_v286_finish_flight()
    timeout_handoff = _patch_v286_authoritative_positions()
    with _LOCK:
        observations = len(_OBSERVATIONS)
    return {
        "ready": bool(observer and finish_handoff and timeout_handoff),
        "v299_observer": bool(observer),
        "v286_finish_handoff": bool(finish_handoff),
        "v286_timeout_handoff": bool(timeout_handoff),
        "observations": int(observations),
    }


def install() -> bool:
    try:
        manifest = _register_manifest()
        state = reconcile_once()
    except Exception as exc:
        manifest = False
        state = {"ready": False, "error": f"{type(exc).__name__}:{exc}"}
    ready = bool(manifest and state.get("ready"))
    os.environ[_READY_FLAG] = "1" if ready else "0"
    log = LOGGER.critical if ready else LOGGER.error
    log(
        "RUNTIME_KRAKEN_BALANCE_EPOCH_HANDOFF_V312_%s marker=%s ready=%s "
        "authenticated_balance_only=true same_credential_only=true credential_proof_required=true "
        "new_flight_handoff=true existing_flight_timeout_handoff=true epoch_bounded=true cache_ttl_s=%.1f "
        "old_worker_cancelled=false snapshot_ttl_unchanged=true rate_interval_unchanged=true "
        "transport_timeout_unchanged=true nonce_ordering_unchanged=true lock_bypass=false lock_force_release=false "
        "position_success_fabricated=false readiness_granted=false execution_proof_fabricated=false "
        "forced_trade=false forced_activation=false writer_nonce_risk_capital_killswitch_order_fill_gates_unchanged=true "
        "safety_gates_bypassed=false",
        "READY" if ready else "NOT_READY",
        MARKER,
        str(ready).lower(),
        _ttl_s(),
    )
    return ready


def install_import_hook() -> bool:
    return install()


__all__ = [
    "MARKER",
    "RELEASE_ID",
    "install",
    "install_import_hook",
    "reconcile_once",
    "_ttl_s",
    "_credential_key",
    "_valid_balance_response",
    "_record_observation",
    "_fresh_observation",
    "_rows_from_observation",
    "_patch_v299_observer",
    "_patch_v286_finish_flight",
    "_patch_v286_authoritative_positions",
]
