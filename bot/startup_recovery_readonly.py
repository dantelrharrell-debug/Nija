"""Fail-closed recovery-mode classification; does not authorize trading.

This is a read-only diagnostic state machine. It deliberately separates
recoverability/observability from executable trading authority.
"""
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class RecoveryDecision:
    state: str
    allow_readonly_checks: bool
    allow_new_orders: bool
    reasons: tuple[str, ...]


def classify_recovery(readiness: Mapping[str, bool], *,
                      kill_switch_clear: bool,
                      startup_attempts_reconciled: bool,
                      protective_exits_verified: bool,
                      ledger_reconciled: bool) -> RecoveryDecision:
    """Classify startup without manufacturing execution evidence.

    A stale execution marker permits read-only checks but never new orders.
    An incomplete recovery path always fails closed. The existing canonical
    runtime gate remains independently authoritative.
    """
    required = ("broker_connected", "authority_ready", "capital_ready",
                "risk_ready", "strategy_ready", "nonce_ready",
                "position_sync_ready", "execution_ready")
    reasons = tuple(
        [name for name in required if readiness.get(name) is not True]
        + (["kill_switch"] if kill_switch_clear is not True else [])
        + (["startup_attempts"] if startup_attempts_reconciled is not True else [])
        + (["protective_exits"] if protective_exits_verified is not True else [])
        + (["ledger"] if ledger_reconciled is not True else [])
    )
    if not reasons:
        from bot.checkpoint_gate import require_current
        from bot.state_checkpoint import CheckpointError
        try:
            require_current()
        except CheckpointError:
            reasons = ("independent_checkpoint_unverified",)
    if not reasons:
        # This helper is *never* an execution-authorization source.
        return RecoveryDecision("VERIFICATION_COMPLETE", True, False, ())
    if readiness.get("broker_connected") is True:
        return RecoveryDecision("READ_ONLY_RECOVERY", True, False, reasons)
    return RecoveryDecision("DISCONNECTED", False, False, reasons)


def classify_observed_snapshot(readiness: Mapping[str, bool], *,
                               kill_switch_clear: bool = False,
                               startup_attempts_reconciled: bool = False,
                               protective_exits_verified: bool = False,
                               ledger_reconciled: bool = False) -> RecoveryDecision:
    """Safely inspect incomplete startup telemetry without claiming safety.

    Missing independent safety attestations are intentionally FALSE. This
    diagnostic does not query a broker, create proof, or authorize orders.
    Callers must obtain attestations from authoritative systems separately.
    """
    return classify_recovery(
        readiness,
        kill_switch_clear=kill_switch_clear,
        startup_attempts_reconciled=startup_attempts_reconciled,
        protective_exits_verified=protective_exits_verified,
        ledger_reconciled=ledger_reconciled,
    )
