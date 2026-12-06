"""Read-only startup and admission checks against separately provisioned custody pins."""
from __future__ import annotations

import hashlib
import hmac
import os
import stat
import time
from pathlib import Path

from bot import authenticated_snapshot as snapshot
from bot import state_checkpoint, state_hwm

# The custody index is public. Its current digest and signer key must be
# independently provisioned outside the snapshot volume and Redis backup.
INDEX = Path("/etc/secrets/nija-checkpoint-index.json")
LIMITS = {"live_rl": (2, 32 << 20), "meta_optimizer": (1, 16 << 20),
          "trade_quality_model": (2, 64 << 20)}


def custody_index():
    """Load the bounded, current, pinned index. Never use a cached success."""
    with os.fdopen(os.open(INDEX, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid checkpoint provider")
        raw = stream.read(65537)
    if len(raw) > 65536 or not hmac.compare_digest(
        hashlib.sha256(raw).hexdigest(), os.environ["NIJA_CHECKPOINT_INDEX_SHA256"]
    ):
        raise ValueError("checkpoint index digest mismatch")
    index = snapshot._strict_json(raw)
    if (type(index["expires_at"]) is not int or index["expires_at"] <= time.time()
            or set(index["states"]) != set(LIMITS)):
        raise ValueError("expired or incomplete checkpoint index")
    public_key = bytes.fromhex(os.environ["NIJA_CHECKPOINT_PUBLIC_KEY_HEX"])
    recovery_key = state_hwm._b64d(os.environ[state_hwm.RECOVERY_PUBKEY_ENV])
    if len(recovery_key) != 32 or public_key == recovery_key:
        raise ValueError("distinct recovery and checkpoint keys required")
    return index, public_key


def expected_states():
    """Yield authenticated state identities from the complete independent inventory."""
    index, public_key = custody_index()
    for purpose, (schema, limit) in LIMITS.items():
        row = index["states"][purpose]
        path, context = row["path"], row["context"]
        if not os.path.isabs(path) or not context:
            raise ValueError("invalid checkpoint target")
        record = row["record"].encode("ascii")
        evidence = state_checkpoint.CheckpointEvidence(record, public_key, row["digest"])
        expected = evidence.verify()
        if expected != state_checkpoint.Checkpoint.for_snapshot(
            purpose, schema, context, expected.seq, expected.sha256
        ):
            raise ValueError("checkpoint identity mismatch")
        yield path, purpose, schema, context, limit, expected, evidence
    if time.time() >= index["expires_at"]:
        raise ValueError("checkpoint index expired during verification")


def require_current():
    """Require every signed checkpoint to match the envelope, anchor and Redis."""
    try:
        for path, purpose, schema, context, limit, expected, _ in expected_states():
            actual = snapshot.verify_readonly(path, purpose, schema, context, limit, export_checkpoint=True)
            if actual["checkpoint"] != expected:
                raise ValueError("checkpoint state mismatch")
    except (OSError, KeyError, ValueError, TypeError, AttributeError, ImportError, snapshot.SnapshotError) as exc:
        raise state_checkpoint.CheckpointError("independent checkpoint gate refused") from exc


def require_recovery_state(path, purpose, schema, context, supplied):
    """Bind operator-supplied recovery evidence to the independently provisioned latest state."""
    try:
        inventory = list(expected_states())
        if not any((p, name, version, scope, evidence) == (path, purpose, schema, context, supplied)
                   for p, name, version, scope, _, _, evidence in inventory):
            raise ValueError("recovery target differs from current custody inventory")
    except (OSError, KeyError, ValueError, TypeError, AttributeError, ImportError) as exc:
        raise snapshot.SnapshotError("checkpoint_invalid", "independent custody verification failed") from exc
