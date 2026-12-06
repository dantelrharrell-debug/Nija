"""Offline-signed, independently pinned checkpoints for authenticated state recovery."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import asdict, dataclass

DOMAIN = b"NIJA-STATE-CHECKPOINT-v1\0"
MAX_RECORD = 2048
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PURPOSE = re.compile(r"[a-z0-9_]{1,64}")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")


class CheckpointError(ValueError):
    """The independent checkpoint could not be trusted."""


@dataclass(frozen=True)
class Checkpoint:
    """State identity and content attested by the offline checkpoint signer."""

    purpose: str
    schema: int
    context_sha256: str
    seq: int
    sha256: str

    @classmethod
    def for_snapshot(cls, purpose: str, schema: int, context: str, seq: int, sha256: str) -> Checkpoint:
        """Hash the identity context before it leaves the service."""
        return cls(purpose, schema, hashlib.sha256(context.encode("utf-8")).hexdigest(), seq, sha256)

    def validate(self) -> None:
        """Require bounded canonical values before signing or accepting a record."""
        if not (
            isinstance(self.purpose, str) and _PURPOSE.fullmatch(self.purpose)
            and type(self.schema) is int and 0 < self.schema < 2**31
            and type(self.seq) is int and 0 < self.seq < 2**63
            and isinstance(self.context_sha256, str) and _SHA256.fullmatch(self.context_sha256)
            and isinstance(self.sha256, str) and _SHA256.fullmatch(self.sha256)
        ):
            raise CheckpointError("invalid checkpoint fields")


@dataclass(frozen=True)
class CheckpointEvidence:
    """Record and trust values from the independent custody system."""

    record: bytes
    public_key: bytes
    expected_sha256: str

    def verify(self) -> Checkpoint:
        """Authenticate the record against the independently supplied latest digest and key."""
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        if not (
            0 < len(self.record) <= MAX_RECORD
            and _SHA256.fullmatch(self.expected_sha256)
            and hmac.compare_digest(hashlib.sha256(self.record).hexdigest(), self.expected_sha256)
        ):
            raise CheckpointError("checkpoint does not match the independently retained digest")
        try:
            document = json.loads(self.record)
            if set(document) != {"checkpoint", "signature"} or _canonical(document) != self.record:
                raise ValueError
            checkpoint = Checkpoint(**document["checkpoint"])
            checkpoint.validate()
            signature = document["signature"]
            if not _SIGNATURE.fullmatch(signature):
                raise ValueError
            Ed25519PublicKey.from_public_bytes(self.public_key).verify(
                bytes.fromhex(signature), DOMAIN + _canonical(asdict(checkpoint))
            )
        except (InvalidSignature, TypeError, ValueError) as exc:
            raise CheckpointError("checkpoint format or signature is invalid") from exc
        return checkpoint


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign(checkpoint: Checkpoint, private_key: bytes, previous: CheckpointEvidence | None = None) -> bytes:
    """Sign a first checkpoint or advance an independently pinned checkpoint for the same identity."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    checkpoint.validate()
    signer = Ed25519PrivateKey.from_private_bytes(private_key)
    if previous is not None:
        prior = previous.verify()
        if previous.public_key != signer.public_key().public_bytes_raw():
            raise CheckpointError("previous checkpoint uses a different signing key")
        if (checkpoint.purpose, checkpoint.schema, checkpoint.context_sha256) != (
            prior.purpose, prior.schema, prior.context_sha256
        ):
            raise CheckpointError("previous checkpoint belongs to a different state identity")
        if checkpoint.seq <= prior.seq:
            raise CheckpointError("checkpoint sequence must increase")
    fields = asdict(checkpoint)
    signature = signer.sign(DOMAIN + _canonical(fields)).hex()
    return _canonical({"checkpoint": fields, "signature": signature})
