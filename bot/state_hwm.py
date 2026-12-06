"""Independent monotonic high-water mark for authenticated snapshots (optional Redis backend).

The anchor log in ``NIJA_STATE_ANCHOR_DIR`` lives on the same Render disk as the snapshots, so
restoring an older copy of the whole disk restores an older, self-consistent anchor too. This
module keeps the last committed ``(seq, sha256)`` for each snapshot identity in a separate
store, so a whole-disk rollback is refused as long as that store was not rolled back with it.

Enabled only when ``NIJA_STATE_HWM_BACKEND=redis``. The URL comes from
``NIJA_STATE_HWM_REDIS_URL`` (falling back to ``REDIS_URL``). When enabled, every failure is
fail-closed: an unreachable Redis, a missing record, a record with a bad MAC or unknown key,
a lower on-disk sequence, a same-sequence content mismatch, or a lost compare-and-set all raise
``SnapshotError`` and nothing is loaded or written.

Records are ``HMAC-SHA256`` sealed with the snapshot key under their own domain tag, so a Redis
user without the key cannot forge a higher or lower mark. Limits, stated plainly:

* An attacker with both disk write access and Redis write access can replay an older *signed*
  record into Redis and restore the matching disk image. That is not detected.
* Restoring an older Redis snapshot on its own is safe: a genuine, newer sealed envelope on
  disk rolls the mark forward.
* A Redis flush or a new Redis instance leaves no record; reads then refuse until an operator
  re-initialises the mark with ``allow_anchor_bootstrap=True``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from dataclasses import dataclass
from typing import Optional, Protocol

BACKEND_ENV = "NIJA_STATE_HWM_BACKEND"
REDIS_URL_ENV = "NIJA_STATE_HWM_REDIS_URL"
FALLBACK_REDIS_URL_ENV = "REDIS_URL"
KEY_PREFIX = "nija:state-hwm:v1:"
_DOMAIN = b"NIJA-HWM-v1\0"
_MAX_RECORD = 1024
_FIELDS = {"v", "purpose", "context", "seq", "sha256", "kid", "mac"}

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


def enabled() -> bool:
    """True when a high-water backend is configured; unknown values fail closed."""
    value = os.environ.get(BACKEND_ENV, "").strip().lower()
    if value in ("", "off", "none"):
        return False
    if value != "redis":
        raise HwmError("hwm_config_invalid", f"{BACKEND_ENV} must be 'redis' or unset")
    return True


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
            _BACKEND, _BACKEND_URL = RedisBackend(url), url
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
