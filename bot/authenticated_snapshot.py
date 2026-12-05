"""Authenticated, atomic, replay-protected snapshot envelope for learning state.

One file = one envelope, so the bytes that are authenticated are the bytes that are parsed:

    NIJASNAP1\\n<canonical JSON header>\\n<payload bytes>

Header fields: v, purpose, schema, context, seq, kid, size, sha256, mac.  The MAC is
HMAC-SHA256 over a domain tag and every other header field, and ``sha256`` commits to the
payload, so snapshot identity (purpose), schema version, account/strategy context, sequence
number, key id and content are all authenticated together.

``read_state`` opens the file once (no symlinks, regular file, bounded), reads the bytes once
and returns the verified payload bytes; callers parse those same bytes and never reopen the
path, so a file swapped after verification cannot be loaded.

Replay protection is durable when NIJA_STATE_ANCHOR_DIR is set: a MAC-protected anchor records
the last committed (seq, sha256) plus one pending write, written before the snapshot is replaced
and committed afterwards, so a crash at any point leaves a loadable, non-replayable state.
Protected mode REQUIRES the anchor directory; keep it on storage the state writer cannot roll back.

Modes (NIJA_STATE_INTEGRITY_MODE): ``protected`` (also forced when NIJA_ENV/APP_ENV/ENVIRONMENT is
production, and for any unrecognised value) fails closed on a missing/malformed/short key, missing anchor, unsigned or legacy state.
``standard`` is the migration mode: unsigned legacy JSON is read with a warning and, if no key is
configured, written unsigned exactly as before.  Legacy pickle files are never opened here.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import threading
from dataclasses import dataclass
from typing import Iterator, Optional

try:  # POSIX only; absent on Windows
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

import logging

logger = logging.getLogger(__name__)

MODE_ENV = "NIJA_STATE_INTEGRITY_MODE"
KEY_ENV = "NIJA_STATE_HMAC_KEY"
KEY_FILE_ENV = "NIJA_STATE_HMAC_KEY_FILE"
PREV_KEY_ENV = "NIJA_STATE_HMAC_KEY_PREVIOUS"
PREV_KEY_FILE_ENV = "NIJA_STATE_HMAC_KEY_PREVIOUS_FILE"
ANCHOR_ENV = "NIJA_STATE_ANCHOR_DIR"
CONTEXT_ENV = "NIJA_STATE_CONTEXT"
_PRODUCTION_ENVS = ("NIJA_ENV", "APP_ENV", "ENVIRONMENT")

MAGIC = b"NIJASNAP1\n"
MIN_KEY_BYTES = 32
_MAX_HEADER = 2048
_MAX_KEY_FILE = 4096
_HEADER_DOMAIN = b"NIJA-SNAPSHOT-v1\0"
_ANCHOR_DOMAIN = b"NIJA-ANCHOR-v1\0"
_CONTEXT_RE = re.compile(r"\A[A-Za-z0-9_.:@=/|-]{1,128}\Z")
_PURPOSE_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
_HEADER_FIELDS = {"v", "purpose", "schema", "context", "seq", "kid", "size", "sha256", "mac"}
_ANCHOR_FIELDS = {"v", "purpose", "context", "seq", "sha256", "pending_seq", "pending_sha256", "kid", "mac"}

_LOCK = threading.RLock()
_HIGH_WATER: dict[tuple[str, str], int] = {}
_SEALED_SEEN: set[tuple[str, str]] = set()


class SnapshotError(Exception):
    """The snapshot was refused; ``reason`` is a stable machine-readable code."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class Loaded:
    payload: bytes
    seq: int
    authenticated: bool
    rotate: bool  # sealed with a previous key: caller should rewrite under the current key


# ----------------------------------------------------------------------------- configuration
def is_protected() -> bool:
    """Protected in production, when requested, and for any unrecognised value (fail closed)."""
    for name in _PRODUCTION_ENVS:
        if os.environ.get(name, "").strip().lower() in ("production", "prod"):
            return True
    return os.environ.get(MODE_ENV, "").strip().lower() not in ("", "standard")


def default_context() -> str:
    return os.environ.get(CONTEXT_ENV, "").strip()


def _check_context(context: str) -> str:
    if not isinstance(context, str):
        raise SnapshotError("context_invalid", "not a string")
    if not context:
        if is_protected():
            raise SnapshotError("context_required", f"set {CONTEXT_ENV} (account or strategy identity)")
        return ""
    if not _CONTEXT_RE.match(context):
        raise SnapshotError("context_invalid", "unsupported characters")
    return context


def _check_purpose(purpose: str) -> str:
    if not isinstance(purpose, str) or not _PURPOSE_RE.match(purpose):
        raise SnapshotError("purpose_invalid")
    return purpose


def _valid_key_bytes(raw: bytes, where: str) -> bytes:
    if len(raw) < MIN_KEY_BYTES:
        raise SnapshotError("key_too_short", f"{where}: need >= {MIN_KEY_BYTES} bytes")
    if len(set(raw)) < 8 or raw.strip() == b"" or b"\0" in raw:
        raise SnapshotError("key_malformed", f"{where}: low-entropy or malformed key")
    return raw


def _read_key_file(path: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        raise SnapshotError("key_unreadable", f"{os.path.basename(path)}: {type(exc).__name__}")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_KEY_FILE:
            raise SnapshotError("key_malformed", "key file must be a small regular file")
        if os.name == "posix" and info.st_mode & 0o077:
            raise SnapshotError("key_file_permissions", "key file must not be group/world accessible (use 0600)")
        raw = os.read(fd, _MAX_KEY_FILE + 1)
    finally:
        os.close(fd)
    return raw[:-1] if raw.endswith(b"\n") else raw


def _kid(key: bytes) -> str:
    return hashlib.sha256(b"NIJA-KID\0" + key).hexdigest()[:16]


def _one_key(env: str, file_env: str) -> Optional[bytes]:
    value, path = os.environ.get(env), os.environ.get(file_env)
    if value and path:
        raise SnapshotError("key_ambiguous", f"set only one of {env} / {file_env}")
    if path:
        return _valid_key_bytes(_read_key_file(path), file_env)
    if value:
        return _valid_key_bytes(value.encode("utf-8"), env)
    return None


def _keys() -> tuple[Optional[tuple[str, bytes]], dict[str, bytes]]:
    """Return (current (kid, key) or None, {kid: key} of every accepted verification key)."""
    current = _one_key(KEY_ENV, KEY_FILE_ENV)
    previous = _one_key(PREV_KEY_ENV, PREV_KEY_FILE_ENV)
    if previous is not None and current is None:
        raise SnapshotError("key_rotation_invalid", "a previous key requires a current key")
    if previous is not None and hmac.compare_digest(previous, current):
        raise SnapshotError("key_rotation_invalid", "previous key equals current key")
    accepted = {}
    cur = None
    if current is not None:
        cur = (_kid(current), current)
        accepted[cur[0]] = current
    if previous is not None:
        accepted[_kid(previous)] = previous
    return cur, accepted


def signing_key_available() -> bool:
    try:
        return _keys()[0] is not None
    except SnapshotError:
        return False


def _anchor_dir() -> Optional[str]:
    value = os.environ.get(ANCHOR_ENV, "").strip()
    if not value:
        return None
    if os.path.islink(value) or not os.path.isdir(value):
        raise SnapshotError("anchor_dir_invalid", "NIJA_STATE_ANCHOR_DIR must be an existing real directory")
    return value


def reset_process_state_for_tests() -> None:
    with _LOCK:
        _HIGH_WATER.clear()
        _SEALED_SEEN.clear()


# ----------------------------------------------------------------------------- primitives
def _canon(fields: dict) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _mac(key: bytes, domain: bytes, fields: dict) -> str:
    return hmac.new(key, domain + _canon(fields), hashlib.sha256).hexdigest()


def _strict_json(blob: bytes) -> dict:
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate_field")
            out[k] = v
        return out

    value = json.loads(blob.decode("ascii"), object_pairs_hook=unique, parse_constant=lambda _c: (_ for _ in ()).throw(ValueError("nan")))
    if not isinstance(value, dict):
        raise ValueError("not_object")
    return value


def _read_bounded(path: str, limit: int) -> bytes:
    """Open once, refuse links/non-regular/oversize files, read at most limit+1 bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise SnapshotError("unreadable", type(exc).__name__)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SnapshotError("not_regular_file")
        if info.st_size > limit:
            raise SnapshotError("too_large")
        chunks, total = [], 0
        while total <= limit:
            chunk = os.read(fd, min(1 << 20, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    finally:
        os.close(fd)
    if total > limit:
        raise SnapshotError("too_large")
    return b"".join(chunks)


def _fsync_dir(directory: str) -> None:
    if os.name != "posix":  # pragma: no cover
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: str, data: bytes) -> None:
    """Temp file in the same directory -> fsync -> rename -> fsync directory."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp = tempfile.mkstemp(dir=directory, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        temp = None
        _fsync_dir(directory)
    finally:
        if temp is not None:
            with contextlib.suppress(OSError):
                os.unlink(temp)


@contextlib.contextmanager
def _exclusive(anchor_dir: Optional[str]) -> Iterator[None]:
    with _LOCK:
        if anchor_dir is None or fcntl is None:
            yield
            return
        handle = open(os.path.join(anchor_dir, ".lock"), "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()


# ----------------------------------------------------------------------------- anchor
def _anchor_file(anchor_dir: str, purpose: str, context: str) -> str:
    name = hashlib.sha256(f"{purpose}\0{context}".encode()).hexdigest()[:32]
    return os.path.join(anchor_dir, name + ".anchor")


def _anchor_read(anchor_dir: str, purpose: str, context: str, accepted: dict[str, bytes]) -> Optional[dict]:
    path = _anchor_file(anchor_dir, purpose, context)
    try:
        raw = _read_bounded(path, _MAX_HEADER)
    except FileNotFoundError:
        return None
    try:
        doc = _strict_json(raw)
        if set(doc) != _ANCHOR_FIELDS or doc["v"] != 1:
            raise ValueError("fields")
        key = accepted[doc["kid"]]
        body = {k: v for k, v in doc.items() if k != "mac"}
        if not (isinstance(doc["mac"], str) and hmac.compare_digest(doc["mac"], _mac(key, _ANCHOR_DOMAIN, body))):
            raise ValueError("mac")
        if doc["purpose"] != purpose or doc["context"] != context:
            raise ValueError("binding")
        for name in ("seq", "pending_seq"):
            if type(doc[name]) is not int or doc[name] < 0:
                raise ValueError("seq")
    except (ValueError, KeyError, UnicodeDecodeError):
        raise SnapshotError("anchor_invalid", "replay anchor failed authentication")
    return doc


def _anchor_write(anchor_dir: str, purpose: str, context: str, cur: tuple[str, bytes], seq: int, sha: str,
                  pending_seq: int = 0, pending_sha: str = "") -> None:
    body = {"v": 1, "purpose": purpose, "context": context, "seq": seq, "sha256": sha,
            "pending_seq": pending_seq, "pending_sha256": pending_sha, "kid": cur[0]}
    body["mac"] = _mac(cur[1], _ANCHOR_DOMAIN, {k: v for k, v in body.items()})
    _atomic_write(_anchor_file(anchor_dir, purpose, context), _canon(body))


# ----------------------------------------------------------------------------- envelope
def _parse_envelope(raw: bytes, purpose: str, schema: int, context: str, accepted: dict[str, bytes],
                    max_bytes: int) -> tuple[bytes, dict]:
    body = raw[len(MAGIC):]
    end = body.find(b"\n", 0, _MAX_HEADER + 1)
    if end < 0:
        raise SnapshotError("malformed", "header")
    try:
        header = _strict_json(body[:end])
    except (ValueError, UnicodeDecodeError):
        raise SnapshotError("malformed", "header json")
    payload = body[end + 1:]
    if set(header) != _HEADER_FIELDS or header["v"] != 1:
        raise SnapshotError("malformed", "header fields")
    if not isinstance(header["kid"], str) or header["kid"] not in accepted:
        raise SnapshotError("unknown_key", "snapshot was not sealed by a configured key")
    mac = header["mac"]
    unsigned = {k: v for k, v in header.items() if k != "mac"}
    if not (isinstance(mac, str) and hmac.compare_digest(mac, _mac(accepted[header["kid"]], _HEADER_DOMAIN, unsigned))):
        raise SnapshotError("bad_signature")
    # Only now are header values trusted.
    if header["purpose"] != purpose:
        raise SnapshotError("purpose_mismatch")
    if type(header["schema"]) is not int or header["schema"] != schema:
        raise SnapshotError("schema_mismatch")
    if header["context"] != context:
        raise SnapshotError("context_mismatch")
    if type(header["seq"]) is not int or header["seq"] < 1:
        raise SnapshotError("malformed", "seq")
    if type(header["size"]) is not int or header["size"] != len(payload) or len(payload) > max_bytes:
        raise SnapshotError("size_mismatch")
    if header["sha256"] != hashlib.sha256(payload).hexdigest():
        raise SnapshotError("digest_mismatch")
    return payload, header


def read_state(path: str, purpose: str, schema: int, context: str, max_bytes: int,
               *, allow_anchor_bootstrap: bool = False) -> Loaded:
    """Return authenticated payload bytes (or legacy unsigned bytes in standard mode only)."""
    purpose = _check_purpose(purpose)
    context = _check_context(context)
    protected = is_protected()
    cur, accepted = _keys()
    anchor_dir = _anchor_dir()
    if protected and cur is None:
        raise SnapshotError("key_required", f"protected mode requires {KEY_ENV} or {KEY_FILE_ENV}")
    if protected and anchor_dir is None:
        raise SnapshotError("anchor_required", f"protected mode requires {ANCHOR_ENV} for durable replay protection")
    ident = (purpose, context)

    with _exclusive(anchor_dir):
        anchor = _anchor_read(anchor_dir, purpose, context, accepted) if anchor_dir else None
        try:
            raw = _read_bounded(path, max_bytes + _MAX_HEADER + len(MAGIC) + 1)
        except FileNotFoundError:
            if anchor and anchor["seq"] > 0:
                raise SnapshotError("state_missing_after_commit", "committed snapshot has been deleted")
            raise
        if not raw.startswith(MAGIC):
            if protected:
                raise SnapshotError("unsigned_refused", "protected mode never accepts unsigned or legacy state")
            if (anchor and anchor["seq"] > 0) or ident in _SEALED_SEEN:
                raise SnapshotError("downgrade_refused", "this snapshot was previously sealed")
            if len(raw) > max_bytes:
                raise SnapshotError("too_large")
            logger.warning("%s snapshot read WITHOUT authentication (standard migration mode)", purpose)
            return Loaded(raw, 0, False, False)
        if cur is None:
            raise SnapshotError("key_required", "sealed snapshot but no key configured")
        payload, header = _parse_envelope(raw, purpose, schema, context, accepted, max_bytes)
        seq, sha = header["seq"], header["sha256"]
        floor = max(_HIGH_WATER.get(ident, 0), anchor["seq"] if anchor else 0)
        if seq < floor:
            raise SnapshotError("replay", f"seq {seq} is older than committed {floor}")
        if anchor_dir is not None:
            if anchor is None:
                if not allow_anchor_bootstrap:
                    raise SnapshotError("anchor_missing", "sealed state without a replay anchor; operator must initialise it")
                _anchor_write(anchor_dir, purpose, context, cur, seq, sha)
            elif seq == anchor["seq"]:
                if sha != anchor["sha256"]:
                    raise SnapshotError("replay", "same sequence, different content")
                if anchor["kid"] != cur[0]:
                    _anchor_write(anchor_dir, purpose, context, cur, seq, sha)
            elif seq == anchor["pending_seq"] and sha == anchor["pending_sha256"]:
                _anchor_write(anchor_dir, purpose, context, cur, seq, sha)  # finish an interrupted commit
            else:
                raise SnapshotError("anchor_mismatch", "sequence is ahead of anything this host committed")
        _HIGH_WATER[ident] = max(_HIGH_WATER.get(ident, 0), seq)
        _SEALED_SEEN.add(ident)
        return Loaded(payload, seq, True, header["kid"] != cur[0])


def write_state(path: str, purpose: str, schema: int, context: str, payload: bytes, max_bytes: int) -> int:
    """Atomically persist payload; returns the sequence number (0 = unsigned legacy write)."""
    purpose = _check_purpose(purpose)
    context = _check_context(context)
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > max_bytes:
        raise SnapshotError("too_large")
    protected = is_protected()
    cur, accepted = _keys()
    anchor_dir = _anchor_dir()
    if protected and cur is None:
        raise SnapshotError("key_required", f"protected mode requires {KEY_ENV} or {KEY_FILE_ENV}")
    if protected and anchor_dir is None:
        raise SnapshotError("anchor_required", f"protected mode requires {ANCHOR_ENV}")
    ident = (purpose, context)
    payload = bytes(payload)

    with _exclusive(anchor_dir):
        if cur is None:
            if (purpose, context) in _SEALED_SEEN:
                raise SnapshotError("downgrade_refused", "refusing to write unsigned over sealed state")
            _atomic_write(path, payload)
            return 0
        anchor = _anchor_read(anchor_dir, purpose, context, accepted) if anchor_dir else None
        seq = max(_HIGH_WATER.get(ident, 0), anchor["seq"] if anchor else 0, anchor["pending_seq"] if anchor else 0)
        with contextlib.suppress(FileNotFoundError, SnapshotError):  # an existing file only raises the floor
            existing = _read_bounded(path, max_bytes + _MAX_HEADER + len(MAGIC) + 1)
            if existing.startswith(MAGIC):
                _, old = _parse_envelope(existing, purpose, schema, context, accepted, max_bytes)
                seq = max(seq, old["seq"])
        seq += 1
        sha = hashlib.sha256(payload).hexdigest()
        header = {"v": 1, "purpose": purpose, "schema": schema, "context": context, "seq": seq,
                  "kid": cur[0], "size": len(payload), "sha256": sha}
        header["mac"] = _mac(cur[1], _HEADER_DOMAIN, dict(header))
        blob = MAGIC + _canon(header) + b"\n" + payload
        committed_seq = anchor["seq"] if anchor else 0
        committed_sha = anchor["sha256"] if anchor else ""
        if anchor_dir is not None:
            _anchor_write(anchor_dir, purpose, context, cur, committed_seq, committed_sha, seq, sha)
        _atomic_write(path, blob)
        if anchor_dir is not None:
            _anchor_write(anchor_dir, purpose, context, cur, seq, sha)
        _HIGH_WATER[ident] = seq
        _SEALED_SEEN.add(ident)
        return seq
