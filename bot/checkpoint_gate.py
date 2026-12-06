"""Mandatory production startup checkpoint policy; never writes or grants orders."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import time

from bot import checkpoint_custody, state_checkpoint, state_hwm

SERVICE = "srv-d98dsr5aeets73fpbaqg"
POLICY_SHA_ENV = "NIJA_PROTECTED_CHECKPOINT_POLICY_SHA256"
PROTECTED_ROOT = Path("/etc/secrets")
POLICY_NAME = ".render-nija-state-checkpoints.json"
CUSTODY_NAME = ".render-nija-checkpoint-custody.json"
CUSTODY_SHA_ENV = "NIJA_PROTECTED_CHECKPOINT_CUSTODY_SHA256"
CHECKPOINT_KEY_ENV = "NIJA_CHECKPOINT_PUBLIC_KEY_HEX"
WITNESS_KEY_ENV = "NIJA_CHECKPOINT_WITNESS_PUBLIC_KEY"
IMAGE_ENV = "NIJA_PROTECTED_IMAGE_SHA256"
STATE_ROOT = Path("/data/nija/state")
MAX_POLICY = 12288
MAX_VALIDITY_S = 86400
_SHA = re.compile("[0-9a-f]{64}")
_RELEASE = re.compile("[0-9a-f]{40}")
# Complete expected state inventory; a supplied policy cannot silently omit a slot.
SLOTS = {
    "live_rl": ("live_rl.json", 2, 32 * 1024 * 1024),
    "meta_optimizer": ("meta_optimizer.json", 1, 16 * 1024 * 1024),
    "trade_quality_model": ("trade_quality_filter.json", 2, 64 * 1024 * 1024),
}


class GateDenied(state_checkpoint.CheckpointError):
    pass


@dataclass(frozen=True)
class Slot:
    path: Path
    purpose: str
    schema: int
    context: str
    limit: int
    evidence: state_checkpoint.CheckpointEvidence
    checkpoint: state_checkpoint.Checkpoint


@dataclass(frozen=True)
class Policy:
    expires: int
    slots: dict[str, Slot]


def _read_protected(name: str, limit: int) -> bytes:
    root = PROTECTED_ROOT.resolve(strict=True)
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise GateDenied("checkpoint_policy_path_denied")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        st = os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022 or st.st_uid not in {0, os.geteuid()}
                or not 0 < st.st_size <= limit):
            raise GateDenied("checkpoint_policy_file_denied")
        blob = f.read(limit + 1)
    if not blob or len(blob) != st.st_size or len(blob) > limit:
        raise GateDenied("checkpoint_policy_file_denied")
    return blob


def _unique(items):
    out = {}
    for key, value in items:
        if key in out:
            raise GateDenied("checkpoint_policy_format_denied")
        out[key] = value
    return out


def _time_ok(issued: int, expires: int) -> bool:
    return (type(issued) is int and type(expires) is int
            and 0 < expires - issued <= MAX_VALIDITY_S and issued <= time.time() < expires)


def load_policy() -> Policy:
    """Verify independently pinned protected bytes and all signed identities; no disk state reads."""
    from bot import authenticated_snapshot as snapshot

    try:
        release = os.getenv("RENDER_GIT_COMMIT", "")
        pin = os.getenv(POLICY_SHA_ENV, "")
        if os.getenv("RENDER_SERVICE_ID") != SERVICE or not _RELEASE.fullmatch(release) or not _SHA.fullmatch(pin):
            raise GateDenied("checkpoint_policy_pin_required")
        blob = _read_protected(POLICY_NAME, MAX_POLICY)
        if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), pin):
            raise GateDenied("checkpoint_policy_digest_mismatch")
        item = json.loads(blob, object_pairs_hook=_unique)
        if type(item) is not dict or set(item) != {
            "version", "service", "release", "issued_at", "expires_at", "public_key", "slots"
        } or type(item["version"]) is not int or item["version"] != 1:
            raise GateDenied("checkpoint_policy_format_denied")
        if item["service"] != SERVICE or item["release"] != release:
            raise GateDenied("checkpoint_policy_target_mismatch")
        if not _time_ok(item["issued_at"], item["expires_at"]):
            raise GateDenied("checkpoint_policy_stale")
        key_hex = item["public_key"]
        if (not isinstance(key_hex, str) or not _SHA.fullmatch(key_hex)
                or not hmac.compare_digest(key_hex, os.getenv(CHECKPOINT_KEY_ENV, ""))):
            raise GateDenied("checkpoint_policy_key_denied")
        key = bytes.fromhex(key_hex)
        recovery_key = state_hwm._b64d(os.getenv(state_hwm.RECOVERY_PUBKEY_ENV, ""))
        if len(recovery_key) != 32 or hmac.compare_digest(key, recovery_key):
            raise GateDenied("checkpoint_policy_key_denied")
        rows = item["slots"]
        if type(rows) is not dict or set(rows) != set(SLOTS):
            raise GateDenied("checkpoint_inventory_incomplete")
        context_default = snapshot.default_context()
        if not context_default:
            raise GateDenied("checkpoint_context_required")
        slots = {}
        for purpose, (name, schema, limit) in SLOTS.items():
            row = rows[purpose]
            if type(row) is not dict or set(row) != {"context", "record", "record_sha256"}:
                raise GateDenied("checkpoint_policy_format_denied")
            context = snapshot._check_context(row["context"])
            expected_context = (context == context_default if purpose != "live_rl" else
                                bool(re.fullmatch(re.escape(context_default) + r"\|strategies=[1-9][0-9]{0,8}", context)))
            if not expected_context:
                raise GateDenied("checkpoint_context_mismatch")
            evidence = state_checkpoint.CheckpointEvidence(
                row["record"].encode("ascii"), key, row["record_sha256"]
            )
            attested = evidence.verify()
            if attested != state_checkpoint.Checkpoint.for_snapshot(
                purpose, schema, context, attested.seq, attested.sha256
            ):
                raise GateDenied("checkpoint_identity_mismatch")
            slots[purpose] = Slot(STATE_ROOT / name, purpose, schema, context, limit, evidence, attested)
        if not _time_ok(item["issued_at"], item["expires_at"]):
            raise GateDenied("checkpoint_policy_stale")
        try:
            witness_hex = os.getenv(WITNESS_KEY_ENV, "")
            if not _SHA.fullmatch(witness_hex):
                raise checkpoint_custody.CustodyError("independent_public_keys_required")
            checkpoint_custody.verify_current(
                _read_protected(CUSTODY_NAME, checkpoint_custody.MAX_RECORD), blob,
                checkpoint_custody.Trust(key, bytes.fromhex(witness_hex), recovery_key),
                os.getenv(CUSTODY_SHA_ENV, ""), now=int(time.time()), service=SERVICE,
                release=release, image=os.getenv(IMAGE_ENV, ""),
            )
        except (OSError, GateDenied, checkpoint_custody.CustodyError, ImportError):
            raise GateDenied("checkpoint_custody_unavailable_or_invalid") from None
        if not _time_ok(item["issued_at"], item["expires_at"]):
            raise GateDenied("checkpoint_policy_stale")
        return Policy(item["expires_at"], slots)
    except GateDenied:
        raise
    except (OSError, ValueError, TypeError, AttributeError, ImportError, RecursionError,
            snapshot.SnapshotError):
        raise GateDenied("checkpoint_policy_unavailable_or_invalid") from None


def require_current() -> None:
    """Unconditionally verify the exact startup policy with no state or broker writes."""
    from bot import authenticated_snapshot as snapshot

    policy = load_policy()
    try:
        # Refuse a redirected state directory even when the sealed payload happens to match.
        if STATE_ROOT.resolve(strict=True) != STATE_ROOT:
            raise GateDenied("checkpoint_state_path_denied")
        for slot in policy.slots.values():
            if slot.path.resolve(strict=True) != slot.path:
                raise GateDenied("checkpoint_state_path_denied")
            seen = snapshot.verify_readonly(str(slot.path), slot.purpose, slot.schema, slot.context,
                                            slot.limit, export_checkpoint=True)
            if seen.get("checkpoint") != slot.checkpoint:
                raise GateDenied("checkpoint_state_mismatch")
    except (OSError, snapshot.SnapshotError, ImportError):
        raise GateDenied("checkpoint_state_unavailable_or_inconsistent") from None
    if time.time() >= policy.expires:
        raise GateDenied("checkpoint_policy_stale")


def pin_recovery(path, purpose, schema, context, max_bytes, supplied) -> int:
    """Require the same independent trust and exact state slot as startup."""
    policy = load_policy()
    slot = policy.slots.get(purpose)
    if (slot is None or slot.schema != schema or slot.context != context or max_bytes != slot.limit
            or Path(path) != slot.path or not isinstance(supplied, state_checkpoint.CheckpointEvidence)
            or supplied != slot.evidence):
        raise GateDenied("checkpoint_recovery_not_pinned")
    try:
        if STATE_ROOT.resolve(strict=True) != STATE_ROOT or slot.path.resolve(strict=True) != slot.path:
            raise GateDenied("checkpoint_state_path_denied")
    except OSError:
        raise GateDenied("checkpoint_state_unavailable_or_inconsistent") from None
    if time.time() >= policy.expires:
        raise GateDenied("checkpoint_policy_stale")
    return policy.expires



def main() -> int:
    """Pre-restart transport: unlike the startup dispatch, this command never skips verification."""
    try:
        require_current()
    except GateDenied as exc:
        result = {"status": "denied", "reason": exc.args[0], "authorizes_orders": False}
    except Exception:
        result = {"status": "denied", "reason": "checkpoint_verifier_unavailable", "authorizes_orders": False}
    else:
        result = {"status": "verified_read_only", "authorizes_orders": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "verified_read_only" else 2


if __name__ == "__main__":
    raise SystemExit(main())
