"""Offline-tested verifier for a custody-preserving rolling checkpoint.

There is deliberately no production transport, signer, or alternate admission
path here. The witness must be provisioned outside the Render control plane.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from secrets import token_hex

from bot.checkpoint_custody import (
    CustodyError, Head, MAX_RECORD, Trust, _object, canonical, verify_transition,
)
from bot.state_checkpoint import Checkpoint

_FRESHNESS_DOMAIN = b"NIJA-CHECKPOINT-LATEST-v1\0"
_HEX = re.compile("[0-9a-f]{64}")
_SIGNATURE = re.compile("[0-9a-f]{128}")
_FIELDS = {
    "version", "nonce", "service", "release", "image_sha256", "head_sha256",
    "generation", "issued_at", "expires_at",
}
_VALIDITY_SECONDS = 10


def new_challenge() -> str:
    """Create a new challenge for every observation, never use a cached receipt."""
    return token_hex(32)


def freshness_signing_bytes(statement: dict) -> bytes:
    """Canonical bytes for a freshness-only signer with no custody authority."""
    if type(statement) is not dict or set(statement) != _FIELDS:
        raise CustodyError("invalid_freshness_statement")
    return _FRESHNESS_DOMAIN + canonical(statement)


def verify_renewal(
    *,
    candidate: tuple[bytes, bytes, str],
    previous: tuple[bytes, bytes, str],
    observed: Mapping[str, Checkpoint],
    trust: Trust,
    freshness_key: bytes,
    attestation: bytes,
    challenge: str,
    now: int,
    service: str,
    release: str,
    image: str,
) -> Head:
    """Verify one successor using the externally retained predecessor and latest head.

    The caller must supply the predecessor read independently, not a local
    cache, and obtain a new challenge response from an independently operated
    compare-and-swap store. 'observed' must come from coherent authenticated
    state under the existing gate. The successor must match exactly.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    trust.validate()
    if (type(freshness_key) is not bytes or len(freshness_key) != 32
            or freshness_key in {trust.checkpoint_key, trust.witness_key, trust.recovery_key}):
        raise CustodyError("separate_freshness_key_required")
    if type(challenge) is not str or not _HEX.fullmatch(challenge):
        raise CustodyError("invalid_freshness_challenge")
    if previous is None:
        raise CustodyError("independently_retained_predecessor_required")
    if type(candidate) is not tuple or len(candidate) != 3 or type(previous) is not tuple or len(previous) != 3:
        raise CustodyError("invalid_renewal_inputs")
    head = verify_transition(candidate[0], candidate[1], trust, candidate[2], now=now, service=service,
                             release=release, image=image, previous=previous)
    # verify_transition has already authenticated the predecessor bytes. Rolling
    # renewal is not a release change or a recovery-authorization mechanism.
    prior = _object(previous[0], MAX_RECORD)["statement"]
    if prior["release"] != release or prior["image_sha256"] != image:
        raise CustodyError("renewal_release_change_denied")
    row = _object(attestation, 2048)
    if set(row) != {"statement", "signature"} or canonical(row) != attestation:
        raise CustodyError("invalid_freshness_document")
    statement = row["statement"]
    signed = freshness_signing_bytes(statement)
    sig = row["signature"]
    if type(sig) is not str or not _SIGNATURE.fullmatch(sig):
        raise CustodyError("invalid_freshness_signature")
    try:
        Ed25519PublicKey.from_public_bytes(freshness_key).verify(bytes.fromhex(sig), signed)
    except (InvalidSignature, ValueError):
        raise CustodyError("invalid_freshness_signature") from None
    wanted = {
        "version": 1, "nonce": challenge, "service": service, "release": release,
        "image_sha256": image, "head_sha256": head.digest,
        "generation": head.statement["generation"],
    }
    if (type(statement["version"]) is not int or type(statement["generation"]) is not int
            or any(statement[k] != v for k, v in wanted.items())):
        raise CustodyError("freshness_binding_mismatch")
    issued, expires = statement["issued_at"], statement["expires_at"]
    if (type(issued) is not int or type(expires) is not int
            or not 0 < issued <= now < expires or expires - issued > _VALIDITY_SECONDS
            or issued < head.statement["issued_at"] or expires > head.statement["expires_at"]):
        raise CustodyError("freshness_expired_or_future")
    if not isinstance(observed, Mapping) or dict(observed) != head.slots:
        raise CustodyError("renewal_state_mismatch")
    return head
