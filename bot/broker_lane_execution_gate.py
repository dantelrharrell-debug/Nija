"""Per-brokerage fail-closed execution authorization gate.

Every broker order-submission chokepoint calls ``lane_execution_decision``
before the canonical account-wide gate. A lane may submit orders only when an
owner-signed authorization document, bound to the running release commit and
the deployed risk-configuration digest, classifies that exact lane as
``LIVE_TRADING_ACTIVE`` in ``bot.broker_operational_status``. Any missing,
unreadable, unsigned, expired, mismatched or malformed input denies. Nothing
here grants account-wide authority: the canonical gate still applies.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from bot.broker_operational_status import (
    BROKERS, POLICY_DISABLED, REQUIREMENTS, BrokerEvidence, EvidenceClass, GlobalControls,
    OperationalState, OwnerAuthorization, classify,
)

AUTHORIZATION_PATH_ENV = "NIJA_BROKER_LANE_AUTHORIZATION_PATH"
PUBLIC_KEY_ENV = "NIJA_OWNER_LANE_AUTHORIZATION_PUBLIC_KEY"
RISK_CONFIGURATION_PATH_ENV = "NIJA_RISK_CONFIGURATION_PATH"
RELEASE_COMMIT_ENVS = ("NIJA_RELEASE_COMMIT", "RENDER_GIT_COMMIT")
SCHEMA = "nija.broker_lane_authorization.v1"
# Matches the execution pipeline's non-exchange markers so a lane denial is
# never counted as an exchange rejection by the kill-switch protector.
LANE_DENIAL_MARKER = "execution_authority_blocked: "
MAX_DOCUMENT_BYTES = 256 * 1024
_ALIASES = {
    "alpaca_equity": "alpaca",
    "coinbase_advanced": "coinbase",
    "interactive_brokers_futures": "interactive_brokers",
    "ibkr": "interactive_brokers",
    "tradier_options": "tradier",
}
_DOCUMENT_FIELDS = frozenset({
    "schema", "release_commit", "risk_configuration_sha256", "allow_new_orders", "recovery_mode",
    "global_emergency_stop", "issued_at_epoch", "expires_at_epoch", "lanes",
})
_LANE_FIELDS = frozenset({
    "enabled", "connected", "mode", "recovery_active", "emergency_stop", "verified", "approved_by", "approved_at",
})


@dataclass(frozen=True)
class LaneDecision:
    """Result for one lane; ``allowed`` is never True for an unknown lane."""

    allowed: bool
    lane: str
    reason: str


class _Denied(Exception):
    pass


def normalize_lane(broker_name: Any) -> Optional[str]:
    """Map a broker identifier to a lane name, or None when unsupported."""
    if not isinstance(broker_name, str):
        return None
    name = broker_name.strip().lower()
    name = _ALIASES.get(name, name)
    return name if name in BROKERS else None


def _hex(value: Any, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and all(c in "0123456789abcdef" for c in value)


def _epoch(value: Any) -> bool:
    return type(value) in (int, float) and value > 0 and value == value and value != float("inf")


def _public_key() -> bytes:
    raw = os.environ.get(PUBLIC_KEY_ENV, "").strip()
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise _Denied("owner_public_key_invalid") from None
    if len(key) != 32:
        raise _Denied("owner_public_key_missing")
    return key


def _verified_document(public_key: bytes) -> Mapping[str, Any]:
    path = os.environ.get(AUTHORIZATION_PATH_ENV, "").strip()
    if not path:
        raise _Denied("authorization_document_not_configured")
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_DOCUMENT_BYTES + 1)
    except OSError:
        raise _Denied("authorization_document_unreadable") from None
    if len(data) > MAX_DOCUMENT_BYTES:
        raise _Denied("authorization_document_too_large")
    try:
        envelope = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Denied("authorization_document_invalid_json") from None
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise _Denied("signed_envelope_required")
    payload, signature = envelope["payload"], envelope["signature"]
    if not isinstance(payload, dict) or set(payload) != _DOCUMENT_FIELDS or payload.get("schema") != SCHEMA:
        raise _Denied("authorization_schema_invalid")
    if not isinstance(signature, str) or len(signature) > 128:
        raise _Denied("signature_invalid")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise _Denied("signature_verifier_unavailable") from None
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(base64.b64decode(signature, validate=True), canonical)
    except (ValueError, TypeError, binascii.Error, InvalidSignature):
        raise _Denied("signature_invalid") from None
    return payload


def _running_release() -> str:
    for name in RELEASE_COMMIT_ENVS:
        value = os.environ.get(name, "").strip().lower()
        if value:
            return value
    return ""


def _risk_configuration_digest() -> str:
    path = os.environ.get(RISK_CONFIGURATION_PATH_ENV, "").strip()
    if not path:
        raise _Denied("risk_configuration_not_configured")
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    except OSError:
        raise _Denied("risk_configuration_unreadable") from None
    return digest.hexdigest()


def _lane_evidence(lane: str, entry: Any, release: str, risk: str) -> BrokerEvidence:
    if not isinstance(entry, dict) or set(entry) != _LANE_FIELDS:
        raise _Denied("lane_schema_invalid")
    verified_raw = entry["verified"]
    if not isinstance(verified_raw, dict) or not set(verified_raw) <= set(REQUIREMENTS):
        raise _Denied("lane_verified_schema_invalid")
    try:
        verified = {req: EvidenceClass(value) for req, value in verified_raw.items()}
    except (ValueError, TypeError):
        raise _Denied("lane_evidence_class_invalid") from None
    approved_by, approved_at = entry["approved_by"], entry["approved_at"]
    if not isinstance(approved_by, str) or not isinstance(approved_at, str):
        raise _Denied("lane_approval_invalid")
    return BrokerEvidence(
        broker=lane, enabled=entry["enabled"], connected=entry["connected"], mode=entry["mode"],
        recovery_active=entry["recovery_active"], emergency_stop=entry["emergency_stop"],
        live_orders_observed=True, verified=verified,
        authorization=OwnerAuthorization(lane, release, approved_by, approved_at, risk),
    )


def lane_execution_decision(broker_name: Any, *, now: Optional[float] = None) -> LaneDecision:
    """Decide whether one brokerage lane may submit an order; fails closed."""
    lane = normalize_lane(broker_name)
    if lane is None:
        return LaneDecision(False, str(broker_name)[:64], "unsupported_lane")
    if lane in POLICY_DISABLED:
        return LaneDecision(False, lane, "owner_policy_disabled")
    try:
        document = _verified_document(_public_key())
        release = _running_release()
        if not _hex(release, 40) or document["release_commit"] != release:
            raise _Denied("release_commit_mismatch")
        risk = document["risk_configuration_sha256"]
        if not _hex(risk, 64) or risk != _risk_configuration_digest():
            raise _Denied("risk_configuration_mismatch")
        issued, expires = document["issued_at_epoch"], document["expires_at_epoch"]
        current = time.time() if now is None else now
        if not (_epoch(issued) and _epoch(expires) and issued <= current < expires):
            raise _Denied("authorization_not_current")
        lanes = document["lanes"]
        if not isinstance(lanes, dict) or not set(lanes) <= set(BROKERS):
            raise _Denied("lanes_schema_invalid")
        if lane not in lanes:
            raise _Denied("lane_not_authorized")
        evidence = _lane_evidence(lane, lanes[lane], release, risk)
        controls = GlobalControls(
            release_commit=release, risk_configuration_sha256=risk,
            allow_new_orders=document["allow_new_orders"], recovery_mode=document["recovery_mode"],
            global_emergency_stop=document["global_emergency_stop"],
        )
        status = classify(evidence, controls)
    except _Denied as denied:
        return LaneDecision(False, lane, str(denied))
    except Exception:  # any unexpected input shape denies
        return LaneDecision(False, lane, "authorization_evaluation_error")
    if status.state is not OperationalState.LIVE_TRADING_ACTIVE:
        return LaneDecision(False, lane, "lane_state:" + status.state.value)
    return LaneDecision(True, lane, "lane_authorized")


try:
    from bot.execution_authority_context import ExecutionBlocked as _ExecutionBlockedBase
except ImportError:  # pragma: no cover - minimal import contexts
    _ExecutionBlockedBase = RuntimeError  # type: ignore[assignment,misc]


class LaneExecutionBlocked(_ExecutionBlockedBase):  # type: ignore[misc,valid-type]
    """Raised at broker transports when a lane is not authorized to submit orders."""


KRAKEN_ORDER_METHODS = frozenset({"AddOrder", "AddOrderBatch", "EditOrder", "AmendOrder"})


def enforce_lane_execution(broker_name: Any, surface: str) -> None:
    """Raise ``LaneExecutionBlocked`` unless the lane is authorized to submit orders."""
    decision = lane_execution_decision(broker_name)
    if not decision.allowed:
        raise LaneExecutionBlocked(
            f"FATAL: {LANE_DENIAL_MARKER}Lane execution authorization denied (lane={decision.lane}, "
            f"reason={decision.reason}, surface={surface})"
        )


def enforce_kraken_transport(method: Any, params: Any, surface: str) -> None:
    """Gate Kraken order-mutating private calls; validate-only AddOrder is not execution."""
    if method not in KRAKEN_ORDER_METHODS:
        return
    if method == "AddOrder" and isinstance(params, Mapping) and params.get("validate") is True:
        return
    enforce_lane_execution("kraken", surface)
