import hashlib
import json

import pytest

from bot.kraken_retry_cutoff_status import ReceiptState, assess_cutoff
from test_kraken_retry_cutoff_binding import BOUNDARY, TRUST, doc


def overview(raw, state=ReceiptState.VERIFIED_RELEASE, pin=None):
    return assess_cutoff(
        raw, approved_sha256=pin if pin is not None else hashlib.sha256(raw or b"").hexdigest(),
        trust=TRUST, now_ns=200, receipt_state=state,
    )


def test_valid_cutoff_passes_only_to_further_checks_and_redacts_all_pins():
    result = overview(json.dumps(doc()).encode())
    assert result.boundary == BOUNDARY
    assert result.diagnostic() == {
        "cutoff_check": "cutoff_verified",
        "next_action": "continue_existing_readiness_checks",
        "authorizes_orders": False,
    }


@pytest.mark.parametrize("state,code", [
    (ReceiptState.NO_VERIFIED_RECEIPT, "receipt_unverified"),
    (ReceiptState.VERIFIED_DIAGNOSTIC, "diagnostic_only"),
    ("verified_release", "receipt_unverified"),
    (True, "receipt_unverified"),
])
def test_diagnostic_or_unverified_receipt_never_produces_a_boundary(state, code):
    result = overview(json.dumps(doc()).encode(), state=state)
    assert result.boundary is None and result.code == code
    assert not result.diagnostic()["authorizes_orders"]


@pytest.mark.parametrize("raw,code", [
    (None, "cutoff_missing"), (b"", "cutoff_missing"),
    (b"bad", "cutoff_document_invalid"),
    (json.dumps(doc(release_id="5"*40)).encode(), "cutoff_runtime_binding_mismatch"),
    (json.dumps(doc(cutoff_ns=201)).encode(), "cutoff_time_invalid"),
    (json.dumps(doc(allow_new_orders=True)).encode(), "cutoff_schema_invalid"),
])
def test_missing_or_bad_artifact_yields_action_without_restart_or_order_authority(raw, code):
    result = overview(raw)
    assert result.boundary is None and result.code == code
    assert not result.diagnostic()["authorizes_orders"]


def test_corrected_artifact_recovers_without_keeping_rejected_boundary():
    raw = json.dumps(doc()).encode()
    approved = hashlib.sha256(raw).hexdigest()
    assert overview(raw + b" ", pin=approved).boundary is None
    assert overview(raw, pin=approved).boundary == BOUNDARY
