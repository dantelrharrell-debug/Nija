"""Two-role, release-bound checkpoint endorsements for protected startup.

The latest digest and trust roots must come from independent custody. This is
not remote attestation of the Render process or a substitute for O12.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re

from bot.state_checkpoint import Checkpoint, CheckpointEvidence

MAX_RECORD = 4096
MAX_POLICY = 12288
MAX_VALIDITY = 86400
_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SIG = re.compile(r"[0-9a-f]{128}")
_ROLES = ("checkpoint", "witness")
_FIELDS = {
    "version", "service", "release", "image_sha256", "issued_at", "expires_at",
    "generation", "previous_sha256", "policy_sha256", "evidence_sha256", "recovery_public_key",
}
_PURPOSES = {"live_rl": 2, "meta_optimizer": 1, "trade_quality_model": 2}
_DOMAIN = b"NIJA-CHECKPOINT-CUSTODY-v1\0"


class CustodyError(ValueError):
    """Verification refused; error text contains no input values."""


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _unique(pairs):
    value = {}
    for key, member in pairs:
        if key in value:
            raise CustodyError("duplicate_fields")
        value[key] = member
    return value


def _object(raw: bytes, limit: int) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise CustodyError("invalid_size")
    try:
        decoded = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise CustodyError("invalid_document") from None
    if type(decoded) is not dict:
        raise CustodyError("invalid_document")
    return decoded


def _matches(regex, value):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def signing_bytes(role: str, statement: dict) -> bytes:
    """Return the payload for a detached signature; never reads or creates a key."""
    if role not in _ROLES or type(statement) is not dict or set(statement) != _FIELDS:
        raise CustodyError("invalid_statement")
    return _DOMAIN + role.encode("ascii") + b"\0" + canonical(statement)


@dataclass(frozen=True)
class Trust:
    checkpoint_key: bytes
    witness_key: bytes
    recovery_key: bytes

    def validate(self):
        keys = (self.checkpoint_key, self.witness_key, self.recovery_key)
        if any(type(key) is not bytes or len(key) != 32 for key in keys) or len(set(keys)) != 3:
            raise CustodyError("separate_keys_required")


@dataclass(frozen=True)
class Head:
    digest: str
    statement: dict
    slots: dict[str, Checkpoint]


def _verify(raw: bytes, policy: bytes, trust: Trust, expected_digest: str, *, now: int,
            service: str, release: str | None, image: str | None, current: bool) -> Head:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    trust.validate()
    if type(now) is not int or now < 1:
        raise CustodyError("invalid_clock")
    record = _object(raw, MAX_RECORD)
    digest = hashlib.sha256(raw).hexdigest()
    if not _matches(_SHA, expected_digest) or not hmac.compare_digest(digest, expected_digest):
        raise CustodyError("latest_digest_mismatch")
    if set(record) != {"statement", "signatures"} or raw != canonical(record):
        raise CustodyError("invalid_document")
    stmt, signatures = record["statement"], record["signatures"]
    if (type(stmt) is not dict or set(stmt) != _FIELDS or type(stmt["version"]) is not int
            or stmt["version"] != 1 or type(signatures) is not dict or set(signatures) != set(_ROLES)):
        raise CustodyError("invalid_statement")
    gen, parent = stmt["generation"], stmt["previous_sha256"]
    if type(gen) is not int or not 0 < gen < 2**63:
        raise CustodyError("invalid_lineage")
    if (gen == 1 and parent is not None) or (gen > 1 and not _matches(_SHA, parent)):
        raise CustodyError("invalid_lineage")
    issued, expires = stmt["issued_at"], stmt["expires_at"]
    if (type(issued) is not int or type(expires) is not int or not 0 < issued <= now
            or not 0 < expires - issued <= MAX_VALIDITY or (current and now >= expires)):
        raise CustodyError("stale_or_future")
    if (stmt["service"] != service or not _matches(_COMMIT, stmt["release"])
            or not _matches(_SHA, stmt["image_sha256"])
            or (release is not None and stmt["release"] != release)
            or (image is not None and stmt["image_sha256"] != image)):
        raise CustodyError("target_mismatch")
    if (stmt["recovery_public_key"] != trust.recovery_key.hex()
            or not _matches(_SHA, stmt["evidence_sha256"])):
        raise CustodyError("invalid_recovery_or_evidence_binding")
    for role, key in zip(_ROLES, (trust.checkpoint_key, trust.witness_key)):
        sig = signatures[role]
        if not _matches(_SIG, sig):
            raise CustodyError("signature_denied")
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(bytes.fromhex(sig), signing_bytes(role, stmt))
        except (InvalidSignature, ValueError):
            raise CustodyError("signature_denied") from None

    doc = _object(policy, MAX_POLICY)
    if (stmt["policy_sha256"] != hashlib.sha256(policy).hexdigest()
            or set(doc) != {"version", "service", "release", "issued_at", "expires_at", "public_key", "slots"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or type(doc["issued_at"]) is not int or type(doc["expires_at"]) is not int
            or any(doc[k] != stmt[k] for k in ("service", "release", "issued_at", "expires_at"))
            or doc["public_key"] != trust.checkpoint_key.hex()):
        raise CustodyError("policy_mismatch")
    slots = doc["slots"]
    if type(slots) is not dict or set(slots) != set(_PURPOSES):
        raise CustodyError("invalid_inventory")
    checked = {}
    for purpose, row in slots.items():
        if (type(row) is not dict or set(row) != {"context", "record", "record_sha256"}
                or not isinstance(row["context"], str) or not 0 < len(row["context"]) <= 256
                or not isinstance(row["record"], str) or not _matches(_SHA, row["record_sha256"])):
            raise CustodyError("invalid_inventory")
        try:
            cp = CheckpointEvidence(row["record"].encode("ascii"), trust.checkpoint_key,
                                    row["record_sha256"]).verify()
            identity = Checkpoint.for_snapshot(purpose, _PURPOSES[purpose], row["context"], cp.seq, cp.sha256)
        except (ValueError, TypeError, RecursionError):
            raise CustodyError("invalid_inventory") from None
        if cp != identity:
            raise CustodyError("invalid_inventory")
        checked[purpose] = cp
    return Head(digest, stmt, checked)


def verify_current(raw: bytes, policy: bytes, trust: Trust, expected_digest: str, *,
                   now: int, service: str, release: str, image: str) -> Head:
    """Verify one independently retained latest head, as enforced at protected runtime."""
    if not _matches(_COMMIT, release) or not _matches(_SHA, image):
        raise CustodyError("target_mismatch")
    return _verify(raw, policy, trust, expected_digest, now=now, service=service,
                   release=release, image=image, current=True)


def verify_transition(raw: bytes, policy: bytes, trust: Trust, expected_digest: str, *,
                      now: int, service: str, release: str, image: str,
                      previous: tuple[bytes, bytes, str] | None = None,
                      genesis_evidence_sha256: str | None = None) -> Head:
    """Offline witness compare against independently retained prior bytes and head.

    Historical expiry is tolerated only for the parent. No replace/reset path.
    """
    head = verify_current(raw, policy, trust, expected_digest, now=now,
                          service=service, release=release, image=image)
    if previous is None:
        if (head.statement["generation"] != 1 or not _matches(_SHA, genesis_evidence_sha256)
                or head.statement["evidence_sha256"] != genesis_evidence_sha256):
            raise CustodyError("separate_genesis_authorization_required")
        return head
    if genesis_evidence_sha256 is not None:
        raise CustodyError("cannot_reset_existing_chain")
    prior_raw, prior_policy, prior_digest = previous
    prior = _verify(prior_raw, prior_policy, trust, prior_digest, now=now, service=service,
                    release=None, image=None, current=False)
    if (head.statement["generation"] != prior.statement["generation"] + 1
            or head.statement["previous_sha256"] != prior.digest
            or head.statement["issued_at"] <= prior.statement["issued_at"]
            or head.statement["expires_at"] <= prior.statement["expires_at"]):
        raise CustodyError("non_monotonic_head")
    for purpose, new in head.slots.items():
        old = prior.slots[purpose]
        if (new.context_sha256 != old.context_sha256 or new.seq < old.seq
                or (new.seq == old.seq and new.sha256 != old.sha256)):
            raise CustodyError("state_rollback_or_equivocation")
    return head
