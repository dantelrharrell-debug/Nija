"""Read-only, per-brokerage operational status for the owner dashboard.

Pure classification over supplied evidence. No broker imports, network, I/O
or gate mutation. Every state is an observational label; none grants trading
authority. The canonical runtime gates remain independently authoritative.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple


class OperationalState(str, Enum):
    """Dashboard states, one per brokerage lane."""

    DISABLED = "DISABLED"
    DISCONNECTED = "DISCONNECTED"
    READ_ONLY_RECOVERY = "READ_ONLY_RECOVERY"
    ISOLATED_TEST = "ISOLATED_TEST"
    PAPER_TRADING = "PAPER_TRADING"
    QUALIFICATION_PENDING = "QUALIFICATION_PENDING"
    READY_FOR_OWNER_APPROVAL = "READY_FOR_OWNER_APPROVAL"
    LIVE_TRADING_ACTIVE = "LIVE_TRADING_ACTIVE"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class EvidenceClass(str, Enum):
    """Where a verification came from; only authentic production qualifies live."""

    SIMULATED = "simulated"
    ISOLATED = "isolated"
    AUTHENTIC_BROKERAGE = "authentic_brokerage"
    AUTHENTIC_PRODUCTION = "authentic_production"


BROKERS: Tuple[str, ...] = ("kraken", "coinbase", "alpaca", "okx", "binance", "tradier", "interactive_brokers")
# Owner-disabled lanes; no evidence can enable them here.
POLICY_DISABLED = frozenset({"interactive_brokers"})
REQUIREMENTS: Tuple[str, ...] = (
    "authentication", "market_data", "balances", "orders", "positions", "execution_controls",
    "risk_limits", "emergency_stop", "recovery", "monitoring", "audit_logs", "activation_controls",
)
MODES = frozenset({"isolated_test", "paper", "live"})


@dataclass(frozen=True)
class OwnerAuthorization:
    """Owner approval bound to one exact release and one brokerage."""

    broker: str
    release_commit: str
    approved_by: str
    approved_at: str
    risk_configuration_sha256: str


@dataclass(frozen=True)
class BrokerEvidence:
    """Independently collected facts for one lane; absent facts are false."""

    broker: str
    enabled: bool = False
    connected: bool = False
    mode: Optional[str] = None
    recovery_active: bool = False
    emergency_stop: bool = False
    live_orders_observed: bool = False
    verified: Mapping[str, EvidenceClass] = field(default_factory=dict)
    authorization: Optional[OwnerAuthorization] = None


@dataclass(frozen=True)
class GlobalControls:
    """Account-wide controls read from the canonical runtime, never inferred."""

    release_commit: str
    risk_configuration_sha256: str = ""
    allow_new_orders: bool = False
    recovery_mode: Optional[str] = "READ_ONLY_RECOVERY"
    global_emergency_stop: bool = False


@dataclass(frozen=True)
class BrokerStatus:
    """Classified lane state; grants_authority is always False."""

    broker: str
    state: OperationalState
    reasons: Tuple[str, ...]
    pending_requirements: Tuple[str, ...]
    grants_authority: bool = False


def _pending(evidence: BrokerEvidence) -> Tuple[str, ...]:
    return tuple(r for r in REQUIREMENTS if evidence.verified.get(r) is not EvidenceClass.AUTHENTIC_PRODUCTION)


def _sha256_hex(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _authorization_valid(evidence: BrokerEvidence, controls: GlobalControls) -> bool:
    auth = evidence.authorization
    return (isinstance(auth, OwnerAuthorization) and auth.broker == evidence.broker
            and bool(controls.release_commit) and auth.release_commit == controls.release_commit
            and bool(auth.approved_by.strip()) and bool(auth.approved_at.strip())
            and _sha256_hex(controls.risk_configuration_sha256)
            and auth.risk_configuration_sha256 == controls.risk_configuration_sha256)


def classify(evidence: BrokerEvidence, controls: GlobalControls) -> BrokerStatus:
    """Classify one lane in fail-closed precedence order."""
    name = evidence.broker
    if name not in BROKERS:
        raise ValueError("unsupported_broker")
    pending = _pending(evidence)

    def status(state: OperationalState, *reasons: str) -> BrokerStatus:
        return BrokerStatus(name, state, tuple(reasons), pending)

    if name in POLICY_DISABLED:
        return status(OperationalState.DISABLED, "owner_policy_disabled")
    if evidence.enabled is not True:
        return status(OperationalState.DISABLED, "lane_not_enabled")
    if controls.global_emergency_stop is not False or evidence.emergency_stop is not False:
        return status(OperationalState.EMERGENCY_STOP,
                      "global_emergency_stop" if controls.global_emergency_stop is not False else "broker_emergency_stop")
    if evidence.recovery_active is not False:
        return status(OperationalState.READ_ONLY_RECOVERY, "broker_recovery_active")
    if evidence.connected is not True:
        return status(OperationalState.DISCONNECTED, "not_connected")
    if evidence.mode not in MODES:
        return status(OperationalState.QUALIFICATION_PENDING, "mode_unknown")
    if evidence.mode == "isolated_test":
        return status(OperationalState.ISOLATED_TEST, "isolated_test_only")
    if evidence.mode == "paper":
        return status(OperationalState.PAPER_TRADING, "paper_only")
    if controls.recovery_mode is not None:
        return status(OperationalState.READ_ONLY_RECOVERY, "global_recovery_mode:" + str(controls.recovery_mode))
    if pending:
        return status(OperationalState.QUALIFICATION_PENDING, *("unverified:" + r for r in pending))
    if not _authorization_valid(evidence, controls):
        return status(OperationalState.READY_FOR_OWNER_APPROVAL, "owner_authorization_missing_or_unbound")
    if controls.allow_new_orders is not True:
        return status(OperationalState.READY_FOR_OWNER_APPROVAL, "allow_new_orders_false")
    if evidence.live_orders_observed is not True:
        return status(OperationalState.READY_FOR_OWNER_APPROVAL, "live_order_path_not_observed")
    return status(OperationalState.LIVE_TRADING_ACTIVE, "observed_live")


def dashboard_snapshot(evidence: Iterable[BrokerEvidence], controls: GlobalControls) -> Dict[str, Any]:
    """Return a JSON-safe snapshot; each lane is classified independently."""
    by_broker: Dict[str, BrokerEvidence] = {}
    rejected = []
    for item in evidence:
        if not isinstance(item, BrokerEvidence) or item.broker not in BROKERS or item.broker in by_broker:
            rejected.append(getattr(item, "broker", "?"))
            continue
        by_broker[item.broker] = item
    lanes: Dict[str, Dict[str, Any]] = {}
    for name in BROKERS:
        try:
            result = classify(by_broker.get(name, BrokerEvidence(broker=name)), controls)
        except Exception:  # one malformed lane never affects another
            result = BrokerStatus(name, OperationalState.QUALIFICATION_PENDING, ("evidence_invalid",), REQUIREMENTS)
        lanes[name] = {
            "state": result.state.value, "reasons": list(result.reasons),
            "pending_requirements": list(result.pending_requirements), "grants_authority": False,
        }
    return {
        "read_only": True, "grants_authority": False, "release_commit": controls.release_commit,
        "allow_new_orders": controls.allow_new_orders is True, "recovery_mode": controls.recovery_mode,
        "global_emergency_stop": controls.global_emergency_stop is not False,
        "rejected_evidence": sorted(set(map(str, rejected))), "lanes": lanes,
    }
