"""Read-only cutoff assessment. Never starts I/O or enables an order path."""
from dataclasses import dataclass
from enum import Enum

from bot.kraken_retry_cutoff_binding import CutoffBindingDenied, bind_reviewed_cutoff
from bot.kraken_retry_cutoff import Boundary


class ReceiptState(Enum):
    # This type is constructed by a trusted caller after running NIJA's
    # existing receipt verifier. It is not parsed from request/disk JSON.
    NO_VERIFIED_RECEIPT = "no_verified_receipt"
    VERIFIED_DIAGNOSTIC = "verified_diagnostic"
    VERIFIED_RELEASE = "verified_release"


@dataclass(frozen=True)
class CutoffAssessment:
    code: str
    action: str
    boundary: Boundary | None = None

    def diagnostic(self) -> dict:
        # Fixed labels only. No account, key, source path, signatures, or pins.
        return {
            "cutoff_check": self.code,
            "next_action": self.action,
            "authorizes_orders": False,
        }


_ACTIONS = {
    "cutoff_pin_or_size_invalid": "verify_reviewed_pin_and_artifact",
    "cutoff_digest_mismatch": "verify_artifact_bytes_against_reviewed_pin",
    "cutoff_document_invalid": "review_artifact_encoding",
    "cutoff_schema_invalid": "review_artifact_schema",
    "cutoff_scope_invalid": "verify_target_service_and_account",
    "cutoff_runtime_binding_mismatch": "verify_live_release_image_and_account",
    "cutoff_evidence_digest_invalid": "verify_capture_and_producer_digests",
    "cutoff_epoch_invalid": "verify_recovery_epoch",
    "cutoff_time_invalid": "verify_capture_cutoff_and_clock",
}


def assess_cutoff(raw: bytes | None, *, approved_sha256, trust, now_ns,
                  receipt_state: ReceiptState) -> CutoffAssessment:
    """Use after the existing receipt validation, or in offline diagnostics.

    A satisfactory result only returns a typed boundary for the existing
    reservation check. It never means ready to trade, and it is not service
    liveness. Failures are not wired to restart the process or retry the broker.
    """
    if not isinstance(receipt_state, ReceiptState) or receipt_state is ReceiptState.NO_VERIFIED_RECEIPT:
        return CutoffAssessment("receipt_unverified", "verify_existing_startup_receipt")
    if receipt_state is ReceiptState.VERIFIED_DIAGNOSTIC:
        return CutoffAssessment("diagnostic_only", "continue_read_only_reconciliation")
    if raw is None or raw == b"":
        return CutoffAssessment("cutoff_missing", "prepare_verified_cutoff_artifact")
    try:
        boundary = bind_reviewed_cutoff(
            raw, approved_sha256=approved_sha256, trust=trust, now_ns=now_ns
        )
    except CutoffBindingDenied as error:
        code = str(error)
        if code not in _ACTIONS:
            return CutoffAssessment("cutoff_invalid", "review_cutoff_artifact")
        return CutoffAssessment(code, _ACTIONS[code])
    return CutoffAssessment("cutoff_verified", "continue_existing_readiness_checks", boundary)
