"""Independent monotonic high-water mark for authenticated snapshots (Redis backend).

The anchor log in ``NIJA_STATE_ANCHOR_DIR`` lives on the same Render disk as the snapshots, so
restoring an older copy of the whole disk restores an older, self-consistent anchor too. This
module keeps the last committed ``(seq, sha256)`` for each snapshot identity in a separate
store, so a whole-disk rollback is refused as long as that store was not rolled back with it.

Protected mode REQUIRES ``NIJA_STATE_HWM_BACKEND=redis``: unset, ``off`` or any unknown value
refuses every protected read and write, so removing the setting cannot disable replay protection.
Standard (migration) mode uses the mark only when it is configured. The URL comes from
``NIJA_STATE_HWM_REDIS_URL`` (falling back to ``REDIS_URL``). Every failure is fail-closed: an
unreachable Redis, a missing record, a record with a bad MAC or unknown key, a lower on-disk
sequence, a same-sequence content mismatch, or a lost compare-and-set all raise ``SnapshotError``
and nothing is loaded or written.

Records are ``HMAC-SHA256`` sealed with the snapshot key under their own domain tag, so a Redis
user without the key cannot forge a higher or lower mark.

A missing mark is never re-created silently. Only the very first write of an identity (no sealed
state, no anchor, nothing seen in this process) may create it. After a delete, flush, eviction or
Redis restore that lost the record, reads and writes refuse (``hwm_missing``) until
:func:`verify_recovery` accepts an Ed25519-signed authorization for the exact ``(seq, sha256)``
on disk, signed offline with a key the service does not hold (``NIJA_STATE_HWM_RECOVERY_PUBKEY``
is the public half), valid for at most 15 minutes.

Limits, stated plainly:

* An attacker with both disk write access and Redis write access can replay an older *signed*
  record into Redis and restore the matching disk image. That is not detected.
* Restoring an older Redis snapshot on its own is safe: a genuine, newer sealed envelope on
  disk rolls the mark forward.
* A recovery authorization can be replayed within its validity window if the mark is lost again.
"""
from __future__ import annotations

import hashlib
import hmac
import base64
import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Optional, Protocol

BACKEND_ENV = "NIJA_STATE_HWM_BACKEND"
REDIS_URL_ENV = "NIJA_STATE_HWM_REDIS_URL"
FALLBACK_REDIS_URL_ENV = "REDIS_URL"
KEY_PREFIX = "nija:state-hwm:v1:"
_DOMAIN = b"NIJA-HWM-v1\0"
_MAX_RECORD = 1024
_FIELDS = {"v", "purpose", "context", "seq", "sha256", "kid", "mac"}
RECOVERY_PUBKEY_ENV = "NIJA_STATE_HWM_RECOVERY_PUBKEY"
MAX_RECOVERY_TTL = 900
_RECOVERY_DOMAIN = b"NIJA-HWM-RECOVERY-v1\0"
_RECOVERY_FIELDS = {"v", "purpose", "context_sha256", "seq", "sha256", "not_after", "nonce"}

# Compare-and-set: replace only if the stored bytes are exactly what the caller verified.
_CAS_LUA = """
local cur = redis.call('GET', KEYS[1])
if (cur == false and ARGV[1] == '') or cur == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[2])
  return 1
end
return 0
"""


class HwmError(Exception):
    """Backend-level failure; the snapshot layer converts it into a fail-closed SnapshotError."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class Backend(Protocol):
    """Minimal store interface: raw GET and an atomic compare-and-set."""

    def get(self, key: str) -> Optional[bytes]: ...

    def cas(self, key: str, expected: Optional[bytes], new: bytes) -> bool: ...


@dataclass(frozen=True)
class Mark:
    """A verified high-water record plus the exact stored bytes (for compare-and-set)."""

    seq: int
    sha256: str
    raw: bytes


class RedisBackend:
    """Redis implementation using one Lua script for an atomic compare-and-set."""

    def __init__(self, url: str):
        import redis  # pinned in requirements.txt

        self._client = redis.Redis.from_url(url, socket_timeout=3, socket_connect_timeout=3,
                                            retry_on_timeout=False)
        self._cas = self._client.register_script(_CAS_LUA)

    def get(self, key: str) -> Optional[bytes]:
        try:
            value = self._client.get(key)
        except Exception as exc:  # any client/network error is an outage
            raise HwmError("hwm_unavailable", type(exc).__name__) from None
        return None if value is None else bytes(value)

    def cas(self, key: str, expected: Optional[bytes], new: bytes) -> bool:
        try:
            return int(self._cas(keys=[key], args=[expected or b"", new])) == 1
        except Exception as exc:
            raise HwmError("hwm_unavailable", type(exc).__name__) from None


_LOCK = threading.Lock()
_BACKEND: Optional[Backend] = None
_BACKEND_URL: Optional[str] = None
_TEST_BACKEND: Optional[Backend] = None


def set_backend_for_tests(backend: Optional[Backend]) -> None:
    """Install an in-memory backend (tests only); ``None`` restores normal resolution."""
    global _TEST_BACKEND, _BACKEND, _BACKEND_URL
    with _LOCK:
        _TEST_BACKEND = backend
        _BACKEND = None
        _BACKEND_URL = None


def required_backend(protected: bool) -> Optional[Backend]:
    """Backend for this mode. Protected mode cannot run without one; unknown values always fail closed."""
    value = os.environ.get(BACKEND_ENV, "").strip().lower()
    if value == "redis":
        return backend()
    if value not in ("", "off", "none"):
        raise HwmError("hwm_config_invalid", f"{BACKEND_ENV} must be 'redis'")
    if protected:
        raise HwmError("hwm_required", f"protected mode requires {BACKEND_ENV}=redis for independent replay protection")
    return None


def backend() -> Backend:
    """Return the configured backend, creating the Redis client once per URL."""
    global _BACKEND, _BACKEND_URL
    with _LOCK:
        if _TEST_BACKEND is not None:
            return _TEST_BACKEND
        url = (os.environ.get(REDIS_URL_ENV) or os.environ.get(FALLBACK_REDIS_URL_ENV) or "").strip()
        if not url:
            raise HwmError("hwm_config_invalid", f"{REDIS_URL_ENV} or {FALLBACK_REDIS_URL_ENV} is required")
        if _BACKEND is None or _BACKEND_URL != url:
            try:
                _BACKEND, _BACKEND_URL = RedisBackend(url), url
            except ImportError:  # e.g. python -S without site-packages: refuse, never skip the check
                raise HwmError("hwm_unavailable", "redis client is not importable") from None
        return _BACKEND


def record_key(purpose: str, context: str) -> str:
    """Redis key for one snapshot identity; the context is hashed so no account label is stored in the key."""
    return KEY_PREFIX + purpose + ":" + hashlib.sha256(context.encode("utf-8")).hexdigest()[:32]


def _mac(key: bytes, fields: dict) -> str:
    body = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hmac.new(key, _DOMAIN + body, hashlib.sha256).hexdigest()


def seal(purpose: str, context: str, seq: int, sha256: str, kid: str, key: bytes) -> bytes:
    """Serialise a signed record."""
    fields = {"v": 1, "purpose": purpose, "context": context, "seq": seq, "sha256": sha256, "kid": kid}
    fields["mac"] = _mac(key, {k: v for k, v in fields.items()})
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def load(store: Backend, purpose: str, context: str, accepted: dict[str, bytes]) -> Optional[Mark]:
    """Fetch and verify the record; ``None`` only when Redis holds no record at all."""
    raw = store.get(record_key(purpose, context))
    if raw is None:
        return None
    if len(raw) > _MAX_RECORD:
        raise HwmError("hwm_invalid", "record too large")
    try:
        rec = json.loads(raw.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise HwmError("hwm_invalid", "record is not JSON") from None
    if not isinstance(rec, dict) or set(rec) != _FIELDS or rec["v"] != 1:
        raise HwmError("hwm_invalid", "record fields")
    kid = rec["kid"]
    if not isinstance(kid, str) or kid not in accepted:
        raise HwmError("hwm_invalid", "record was not sealed by a configured key")
    mac = rec["mac"]
    if not (isinstance(mac, str)
            and hmac.compare_digest(mac, _mac(accepted[kid], {k: v for k, v in rec.items() if k != "mac"}))):
        raise HwmError("hwm_invalid", "bad record signature")
    if rec["purpose"] != purpose or rec["context"] != context:
        raise HwmError("hwm_invalid", "record identity mismatch")
    if type(rec["seq"]) is not int or rec["seq"] < 1 or not isinstance(rec["sha256"], str):
        raise HwmError("hwm_invalid", "record values")
    return Mark(rec["seq"], rec["sha256"], raw)


def advance(store: Backend, purpose: str, context: str, previous: Optional[Mark], seq: int, sha256: str,
            kid: str, key: bytes) -> Mark:
    """Atomically move the mark from exactly ``previous`` to ``seq``; refuse to move it backwards."""
    if previous is not None and seq < previous.seq:
        raise HwmError("hwm_rollback", f"refusing to lower mark {previous.seq} to {seq}")
    new = seal(purpose, context, seq, sha256, kid, key)
    if not store.cas(record_key(purpose, context), previous.raw if previous else None, new):
        raise HwmError("hwm_conflict", "mark changed concurrently or was modified outside this process")
    return Mark(seq, sha256, new)


def recover(store: Backend, purpose: str, context: str, seq: int, sha256: str, kid: str, key: bytes) -> Mark:
    """Re-create a missing mark; refuses when any record exists (compare-and-set from absent)."""
    new = seal(purpose, context, seq, sha256, kid, key)
    if not store.cas(record_key(purpose, context), None, new):
        raise HwmError("hwm_recovery_refused", "a mark exists; recovery only re-creates a missing mark")
    return Mark(seq, sha256, new)


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _recovery_body(fields: dict) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign_recovery(private_key: bytes, purpose: str, context: str, seq: int, sha256: str,
                  ttl: int = 600, now: Optional[float] = None) -> str:
    """Operator side (offline key): authorize re-creating the mark for exactly ``(seq, sha256)``."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if type(seq) is not int or seq < 1 or not 1 <= int(ttl) <= MAX_RECOVERY_TTL:
        raise ValueError("seq must be >= 1 and ttl between 1 and %d seconds" % MAX_RECOVERY_TTL)
    fields = {"v": 1, "purpose": purpose, "context_sha256": hashlib.sha256(context.encode("utf-8")).hexdigest(),
              "seq": seq, "sha256": sha256, "not_after": int((time.time() if now is None else now) + int(ttl)),
              "nonce": _b64e(os.urandom(16))}
    body = _recovery_body(fields)
    sig = Ed25519PrivateKey.from_private_bytes(private_key).sign(_RECOVERY_DOMAIN + body)
    return _b64e(body) + "." + _b64e(sig)


def _recovery_public_key():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise HwmError("hwm_recovery_refused", "cryptography is not importable") from None

    text = os.environ.get(RECOVERY_PUBKEY_ENV, "").strip()
    if not text:
        raise HwmError("hwm_recovery_refused", f"{RECOVERY_PUBKEY_ENV} is not configured")
    try:
        raw = _b64d(text)
        if len(raw) != 32:
            raise ValueError("length")
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception:
        raise HwmError("hwm_recovery_refused", f"{RECOVERY_PUBKEY_ENV} is not a 32-byte Ed25519 public key") from None


def verify_recovery(token: str, purpose: str, context: str, seq: int, sha256: str,
                    now: Optional[float] = None) -> None:
    """Service side: accept only a fresh authorization signed by the offline key for this exact state."""
    try:
        from cryptography.exceptions import InvalidSignature
    except ImportError:
        raise HwmError("hwm_recovery_refused", "cryptography is not importable") from None

    pub = _recovery_public_key()
    try:
        body_text, sig_text = token.strip().split(".")
        body, sig = _b64d(body_text), _b64d(sig_text)
    except Exception:
        raise HwmError("hwm_recovery_refused", "malformed authorization") from None
    if len(body) > _MAX_RECORD:
        raise HwmError("hwm_recovery_refused", "authorization too large")
    try:
        pub.verify(sig, _RECOVERY_DOMAIN + body)
    except InvalidSignature:
        raise HwmError("hwm_recovery_refused", "authorization was not signed by the recovery key") from None
    try:
        rec = json.loads(body.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise HwmError("hwm_recovery_refused", "authorization is not JSON") from None
    if not isinstance(rec, dict) or set(rec) != _RECOVERY_FIELDS or rec["v"] != 1:
        raise HwmError("hwm_recovery_refused", "authorization fields")
    current = time.time() if now is None else now
    not_after = rec["not_after"]
    if type(not_after) is not int or not current <= not_after <= current + MAX_RECOVERY_TTL:
        raise HwmError("hwm_recovery_refused", "authorization expired or outside the 15-minute window")
    if rec["purpose"] != purpose or not hmac.compare_digest(
            str(rec["context_sha256"]), hashlib.sha256(context.encode("utf-8")).hexdigest()):
        raise HwmError("hwm_recovery_refused", "authorization is for a different snapshot identity")
    if rec["seq"] != seq or not hmac.compare_digest(str(rec["sha256"]), sha256):
        raise HwmError("hwm_recovery_refused", "authorization does not match the authenticated state on disk")
