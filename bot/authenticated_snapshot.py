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

Replay protection is durable when NIJA_STATE_ANCHOR_DIR is set: an append-only, hash-chained,
MAC-protected log records a pending entry before the snapshot is replaced and a commit afterwards,
so a crash at any point leaves a loadable, non-replayable state. This code only opens the log with
O_APPEND. Protected mode REQUIRES the anchor directory; provision it so the bot can append but not
truncate or delete (append-only attribute / separate owner): that OS control, not this code, is what
stops someone who can rewrite both the snapshot and the anchor directory.

Protected mode also REQUIRES the independent, MAC-sealed high-water mark in Redis
(``bot/state_hwm.py``, NIJA_STATE_HWM_BACKEND=redis): it must match on every read and is advanced
after every write, so restoring an older copy of the whole disk is refused unless Redis is rolled
back with it. Unset, ``off`` or unknown values refuse protected reads and writes. A lost mark is never
re-created implicitly; :func:`recover_hwm` needs an offline-signed authorization (``state_hwm``).

Mode (NIJA_STATE_INTEGRITY_MODE): protected is the default. ``standard`` (migration only) must be
selected explicitly and is ignored on any production signal; an unset, empty or unrecognised value is
protected, so deleting environment variables can only tighten the mode. Protected fails closed on a
missing/short/malformed key, missing anchor or context, and unsigned or legacy state. In standard
mode unsigned legacy JSON is read with a warning and, with no key configured, written unsigned
exactly as before. Legacy pickle files are never opened here.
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
import time

from bot import state_checkpoint, state_hwm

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
def _production_signal() -> bool:
    for name in _PRODUCTION_ENVS:
        if os.environ.get(name, "").strip().lower() in ("production", "prod"):
            return True
    return (bool(os.environ.get("RENDER_SERVICE_ID", "").strip())
            or os.environ.get("RENDER", "").strip().lower() == "true"
            or os.environ.get("LIVE_CAPITAL_VERIFIED", "").strip().lower() in ("1", "true", "yes", "on"))


def is_protected() -> bool:
    """Protected unless standard is EXPLICITLY selected, and never standard on a production signal.

    A missing or empty NIJA_STATE_INTEGRITY_MODE, an unrecognised value, or any production signal
    (NIJA_ENV/APP_ENV/ENVIRONMENT=production, a Render service ID, RENDER=true,
    LIVE_CAPITAL_VERIFIED=true) yields
    protected. Removing environment variables therefore can only tighten the mode, never relax it.
    """
    if _production_signal():
        return True
    return os.environ.get(MODE_ENV, "").strip().lower() != "standard"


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
# The anchor is an APPEND-ONLY, hash-chained, MAC'd log per (purpose, context): <id>.<gen>.log.
# This module only ever opens it with O_APPEND (never truncates, rewrites or deletes), so the
# state-writing code path cannot lower the recorded sequence. Rolling it back needs filesystem
# write access to the anchor directory; provision it with an append-only attribute or a separate
# owner so the bot process can append but not truncate/delete (see the handoff). Software alone
# cannot stop an actor who can both replace the snapshot and rewrite the anchor directory.
_ANCHOR_MAX_BYTES = 1024 * 1024  # ~1,500 saves per generation; rollover files need the OS append-only attribute applied
_REC_FIELDS = {"v", "purpose", "context", "gen", "n", "kind", "seq", "sha256", "pseq", "psha", "prev", "kid", "mac"}


@dataclass
class _Anchor:
    gen: int = 0
    n: int = 0
    last_mac: str = ""
    seq: int = 0  # last committed sequence
    sha: str = ""
    pseq: int = 0  # pending (written before the snapshot is replaced), 0 = none
    psha: str = ""
    mixed_kids: bool = False
    size: int = 0


def _anchor_base(purpose: str, context: str) -> str:
    return hashlib.sha256(f"{purpose}\0{context}".encode()).hexdigest()[:32]


def _anchor_path(anchor_dir: str, base: str, gen: int) -> str:
    return os.path.join(anchor_dir, f"{base}.{gen}.log")


def _anchor_generations(anchor_dir: str, base: str) -> list[int]:
    gens = []
    prefix = base + "."
    for name in os.listdir(anchor_dir):
        if name.startswith(prefix) and name.endswith(".log"):
            mid = name[len(prefix):-4]
            if mid.isdigit() and len(mid) < 9:
                gens.append(int(mid))
    return sorted(gens)


def _record_mac(key: bytes, rec: dict) -> str:
    return _mac(key, _ANCHOR_DOMAIN, {k: v for k, v in rec.items() if k != "mac"})


def _anchor_load(anchor_dir: str, purpose: str, context: str, accepted: dict[str, bytes],
                 cur_kid: Optional[str]) -> Optional[_Anchor]:
    base = _anchor_base(purpose, context)
    gens = _anchor_generations(anchor_dir, base)
    if not gens:
        return None
    gen = gens[-1]
    path = _anchor_path(anchor_dir, base, gen)
    raw = _read_bounded(path, _ANCHOR_MAX_BYTES * 2)
    lines = raw.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    elif lines:
        lines.pop()  # torn final append (crash mid-write): never acknowledged, ignore it
    st = _Anchor(gen=gen, size=len(raw))
    try:
        if not lines:
            raise ValueError("empty")
        for index, line in enumerate(lines):
            rec = _strict_json(line)
            if set(rec) != _REC_FIELDS or rec["v"] != 1:
                raise ValueError("fields")
            key = accepted[rec["kid"]]
            if not (isinstance(rec["mac"], str) and hmac.compare_digest(rec["mac"], _record_mac(key, rec))):
                raise ValueError("mac")
            if rec["purpose"] != purpose or rec["context"] != context or rec["gen"] != gen or rec["n"] != index:
                raise ValueError("binding")
            for name in ("seq", "pseq"):
                if type(rec[name]) is not int or rec[name] < 0:
                    raise ValueError("seq")
            if index > 0 and rec["prev"] != st.last_mac:
                raise ValueError("chain")
            kind = rec["kind"]
            if index == 0:
                if gen == 0 and kind != "pending" and kind != "commit":
                    raise ValueError("first")
                if gen > 0 and kind != "checkpoint":
                    raise ValueError("first")
                if gen == 0 and rec["prev"] != "":
                    raise ValueError("chain")
            elif kind == "checkpoint":
                raise ValueError("checkpoint")
            if kind == "checkpoint":
                st.seq, st.sha, st.pseq, st.psha = rec["seq"], rec["sha256"], rec["pseq"], rec["psha"]
            elif kind == "pending":
                if rec["seq"] <= st.seq:
                    raise ValueError("pending_not_ahead")
                st.pseq, st.psha = rec["seq"], rec["sha256"]
            elif kind == "commit":
                if rec["seq"] < st.seq:
                    raise ValueError("regression")
                st.seq, st.sha = rec["seq"], rec["sha256"]
                if st.pseq <= st.seq:
                    st.pseq, st.psha = 0, ""
            else:
                raise ValueError("kind")
            if cur_kid is not None and rec["kid"] != cur_kid:
                st.mixed_kids = True
            st.n, st.last_mac = index + 1, rec["mac"]
    except (ValueError, KeyError, UnicodeDecodeError):
        raise SnapshotError("anchor_invalid", "replay anchor failed authentication")
    return st


def _append_line(path: str, line: bytes) -> bool:
    """Append one record with O_APPEND only. Returns True when the file was created."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    created = not os.path.lexists(path)
    fd = os.open(path, flags, 0o600)
    try:
        if os.write(fd, line) != len(line):
            raise OSError("short anchor write")
        os.fsync(fd)
    finally:
        os.close(fd)
    return created


def _anchor_append(anchor_dir: str, purpose: str, context: str, cur: tuple[str, bytes],
                   st: Optional[_Anchor], kind: str, seq: int, sha: str) -> _Anchor:
    """Append a record, starting a new generation (signed checkpoint) when needed."""
    base = _anchor_base(purpose, context)
    st = st or _Anchor()
    new = _Anchor(**st.__dict__)

    def build(gen: int, n: int, prev: str, rkind: str, rseq: int, rsha: str, pseq: int, psha: str) -> tuple[bytes, str]:
        rec = {"v": 1, "purpose": purpose, "context": context, "gen": gen, "n": n, "kind": rkind,
               "seq": rseq, "sha256": rsha, "pseq": pseq, "psha": psha, "prev": prev, "kid": cur[0]}
        rec["mac"] = _record_mac(cur[1], rec)
        return _canon(rec) + b"\n", rec["mac"]

    lines: list[bytes] = []
    gen, n, prev = st.gen, st.n, st.last_mac
    roll = st.n > 0 and (st.mixed_kids or st.size > _ANCHOR_MAX_BYTES)
    if roll:
        gen, n = st.gen + 1, 0
        line, prev = build(gen, 0, st.last_mac, "checkpoint", st.seq, st.sha, st.pseq, st.psha)
        lines.append(line)
        n = 1
    line, mac = build(gen, n, prev if (n > 0 or gen > 0) else "", kind, seq, sha, 0, "")
    lines.append(line)
    created = False
    path = _anchor_path(anchor_dir, base, gen)
    for item in lines:
        created = _append_line(path, item) or created
    if created:
        _fsync_dir(anchor_dir)
    new.gen, new.n, new.last_mac = gen, n + 1, mac
    new.size = (0 if roll else st.size) + sum(len(x) for x in lines)
    if kind == "pending":
        new.pseq, new.psha = seq, sha
    else:
        new.seq, new.sha = seq, sha
        if new.pseq <= new.seq:
            new.pseq, new.psha = 0, ""
    new.mixed_kids = False
    return new



# ----------------------------------------------------------------------------- independent high-water mark
def _hwm_store(protected: bool) -> Optional["state_hwm.Backend"]:
    try:
        return state_hwm.required_backend(protected)
    except state_hwm.HwmError as exc:
        raise SnapshotError(exc.reason, exc.detail) from None


def _hwm_load(store, purpose: str, context: str, accepted: dict[str, bytes]) -> Optional["state_hwm.Mark"]:
    try:
        return state_hwm.load(store, purpose, context, accepted)
    except state_hwm.HwmError as exc:
        raise SnapshotError(exc.reason, exc.detail) from None


def _hwm_advance(store, purpose: str, context: str, previous, seq: int, sha: str,
                 cur: tuple[str, bytes]) -> None:
    try:
        state_hwm.advance(store, purpose, context, previous, seq, sha, cur[0], cur[1])
    except state_hwm.HwmError as exc:
        raise SnapshotError(exc.reason, exc.detail) from None


def _hwm_recover(store, purpose: str, context: str, seq: int, sha: str, cur: tuple[str, bytes],
                 authorization: str) -> None:
    try:
        state_hwm.verify_recovery(authorization, purpose, context, seq, sha)
        state_hwm.recover(store, purpose, context, seq, sha, cur[0], cur[1])
    except state_hwm.HwmError as exc:
        raise SnapshotError(exc.reason, exc.detail) from None
    logger.warning("%s independent mark re-created at seq %d under an offline-signed recovery authorization",
                   purpose, seq)


def _hwm_verify_read(store, purpose: str, context: str, seq: int, sha: str, cur: tuple[str, bytes],
                     accepted: dict[str, bytes], recovery: Optional[str]) -> None:
    if store is None:
        if recovery is not None:
            raise SnapshotError("hwm_required", "recovery needs the independent high-water backend")
        return
    mark = _hwm_load(store, purpose, context, accepted)
    if recovery is not None:
        if mark is not None:
            raise SnapshotError("hwm_recovery_refused", "a mark exists; recovery only re-creates a missing mark")
        _hwm_recover(store, purpose, context, seq, sha, cur, recovery)
    elif mark is None:
        raise SnapshotError("hwm_missing", "no independent high-water mark; it is only re-created by an "
                            "offline-signed recovery authorization")
    elif seq < mark.seq:
        raise SnapshotError("hwm_rollback", f"seq {seq} is older than the independent mark {mark.seq}")
    elif seq == mark.seq:
        if not hmac.compare_digest(sha, mark.sha256):
            raise SnapshotError("hwm_mismatch", "same sequence, different content than the independent mark")
    else:  # a genuine sealed envelope newer than the mark: a crash before the mark advanced
        logger.warning("%s snapshot seq %d is ahead of the independent mark %d; rolling the mark forward",
                       purpose, seq, mark.seq)
        _hwm_advance(store, purpose, context, mark, seq, sha, cur)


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
    """Return authenticated payload bytes (or legacy unsigned bytes in standard mode only).

    ``allow_anchor_bootstrap`` only initialises a missing local anchor; it never re-creates a missing
    independent high-water mark.
    """
    return _read(path, purpose, schema, context, max_bytes, allow_anchor_bootstrap, None)


def recover_hwm(path: str, purpose: str, schema: int, context: str, max_bytes: int, authorization: str,
                *, checkpoint: state_checkpoint.CheckpointEvidence | None = None) -> Loaded:
    """Re-create a lost independent mark for the authenticated state on disk.

    Requires a missing mark, a valid envelope and local anchor, and an authorization signed with the
    offline recovery key for exactly this state. The latest independently pinned
    checkpoint must attest the same state and use a different Ed25519 key.
    """
    if not isinstance(authorization, str) or not authorization:
        raise SnapshotError("hwm_recovery_refused", "authorization required")
    if checkpoint is None:
        raise SnapshotError("checkpoint_required", "independent checkpoint required for recovery")
    try:
        recovery_public_key = state_hwm._b64d(os.environ.get(state_hwm.RECOVERY_PUBKEY_ENV, ""))
    except ValueError:
        raise SnapshotError("hwm_recovery_refused", "invalid recovery public key") from None
    if len(recovery_public_key) != 32:
        raise SnapshotError("hwm_recovery_refused", "invalid recovery public key")
    if hmac.compare_digest(checkpoint.public_key, recovery_public_key):
        raise SnapshotError("checkpoint_invalid", "recovery and checkpoint keys must be distinct")
    try:
        expected = checkpoint.verify()
    except (state_checkpoint.CheckpointError, ImportError):
        raise SnapshotError("checkpoint_invalid", "independent checkpoint verification failed") from None
    from bot import checkpoint_gate

    try:
        expiry = checkpoint_gate.pin_recovery(path, purpose, schema, context, max_bytes, checkpoint)
    except checkpoint_gate.GateDenied:
        raise SnapshotError("checkpoint_recovery_not_pinned", "protected recovery policy refused") from None
    return _read(path, purpose, schema, context, max_bytes, False, authorization, expected, expiry)


def verify_readonly(path: str, purpose: str, schema: int, context: str, max_bytes: int,
                    *, export_checkpoint: bool = False) -> dict:
    """Value-free audit of one sealed snapshot without any write.

    The full envelope is verified by ``_parse_envelope`` (header MAC, kid, purpose, schema, context, sequence,
    size and payload digest) before the local anchor and the independent mark are compared with it. Unlike
    ``read_state`` this takes no lock file, never appends to the anchor, never touches the mark and does not
    update the process high-water state. Explicit export adds the state digest and hashed identity
    only when the on-disk anchor and Redis both agree with the authenticated envelope.
    """
    purpose = _check_purpose(purpose)
    context = _check_context(context)
    cur, accepted = _keys()
    if cur is None:
        raise SnapshotError("key_required", f"verification requires {KEY_ENV} or {KEY_FILE_ENV}")
    raw = _read_bounded(path, max_bytes + _MAX_HEADER + len(MAGIC) + 1)
    if not raw.startswith(MAGIC):
        raise SnapshotError("unsigned_refused", "not a sealed snapshot")
    _payload, header = _parse_envelope(raw, purpose, schema, context, accepted, max_bytes)
    seq, sha = header["seq"], header["sha256"]
    out = {"envelope_valid": True, "disk_seq": seq, "sealed_with_current_key": header["kid"] == cur[0]}
    anchor_dir = _anchor_dir()
    out["anchor_configured"] = anchor_dir is not None
    if anchor_dir is not None:
        anchor = _anchor_load(anchor_dir, purpose, context, accepted, cur[0])
        out["anchor_present"] = anchor is not None
        out["anchor_seq"] = anchor.seq if anchor else None
        out["anchor_matches_disk"] = bool(anchor) and anchor.seq == seq and anchor.sha == sha
    mark = _hwm_load(_hwm_store(True), purpose, context, accepted)
    out["mark_present"] = mark is not None
    out["mark_seq"] = mark.seq if mark else None
    out["matches_disk"] = bool(mark) and mark.seq == seq and mark.sha256 == sha
    if export_checkpoint:
        if not (out.get("anchor_matches_disk") and out["matches_disk"]):
            raise SnapshotError("checkpoint_inconsistent", "disk, local anchor and Redis must agree")
        out["checkpoint"] = state_checkpoint.Checkpoint.for_snapshot(purpose, schema, context, seq, sha)
    return out


def _read(path: str, purpose: str, schema: int, context: str, max_bytes: int,
          allow_anchor_bootstrap: bool, recovery: Optional[str],
          expected_checkpoint: state_checkpoint.Checkpoint | None = None,
          checkpoint_expiry: int | None = None) -> Loaded:
    purpose = _check_purpose(purpose)
    context = _check_context(context)
    protected = is_protected()
    cur, accepted = _keys()
    anchor_dir = _anchor_dir()
    if protected and cur is None:
        raise SnapshotError("key_required", f"protected mode requires {KEY_ENV} or {KEY_FILE_ENV}")
    if protected and anchor_dir is None:
        raise SnapshotError("anchor_required", f"protected mode requires {ANCHOR_ENV} for durable replay protection")
    hwm_store = _hwm_store(protected) if cur is not None else None
    ident = (purpose, context)

    with _exclusive(anchor_dir):
        if recovery is not None and checkpoint_expiry is not None and time.time() >= checkpoint_expiry:
            raise SnapshotError("checkpoint_policy_stale")
        anchor = _anchor_load(anchor_dir, purpose, context, accepted, cur[0] if cur else None) if anchor_dir else None
        try:
            raw = _read_bounded(path, max_bytes + _MAX_HEADER + len(MAGIC) + 1)
        except FileNotFoundError:
            if anchor and anchor.seq > 0:
                raise SnapshotError("state_missing_after_commit", "committed snapshot has been deleted")
            raise
        if not raw.startswith(MAGIC):
            if protected or recovery is not None:
                raise SnapshotError("unsigned_refused", "protected mode never accepts unsigned or legacy state")
            if (anchor and anchor.seq > 0) or ident in _SEALED_SEEN:
                raise SnapshotError("downgrade_refused", "this snapshot was previously sealed")
            if len(raw) > max_bytes:
                raise SnapshotError("too_large")
            logger.warning("%s snapshot read WITHOUT authentication (standard migration mode)", purpose)
            return Loaded(raw, 0, False, False)
        if cur is None:
            raise SnapshotError("key_required", "sealed snapshot but no key configured")
        payload, header = _parse_envelope(raw, purpose, schema, context, accepted, max_bytes)
        seq, sha = header["seq"], header["sha256"]
        if recovery is not None and expected_checkpoint != state_checkpoint.Checkpoint.for_snapshot(
            purpose, schema, context, seq, sha
        ):
            raise SnapshotError("checkpoint_mismatch", "authenticated state differs from the independent checkpoint")
        if recovery is not None and (anchor is None or anchor.seq != seq or anchor.sha != sha):
            raise SnapshotError("anchor_mismatch", "recovery requires a matching committed local anchor")
        floor = max(_HIGH_WATER.get(ident, 0), anchor.seq if anchor else 0)
        if seq < floor:
            raise SnapshotError("replay", f"seq {seq} is older than committed {floor}")
        if anchor_dir is not None:
            if anchor is None:
                if not allow_anchor_bootstrap:
                    raise SnapshotError("anchor_missing", "sealed state without a replay anchor; operator must initialise it")
                _anchor_append(anchor_dir, purpose, context, cur, None, "commit", seq, sha)
            elif seq == anchor.seq:
                if sha != anchor.sha:
                    raise SnapshotError("replay", "same sequence, different content")
                if anchor.mixed_kids and recovery is None:  # a normal read can rekey the local anchor
                    _anchor_append(anchor_dir, purpose, context, cur, anchor, "commit", seq, sha)
            elif seq == anchor.pseq and sha == anchor.psha:
                _anchor_append(anchor_dir, purpose, context, cur, anchor, "commit", seq, sha)  # finish an interrupted commit
            else:
                raise SnapshotError("anchor_mismatch", "sequence is ahead of anything this host committed")
        if recovery is not None and checkpoint_expiry is not None and time.time() >= checkpoint_expiry:
            raise SnapshotError("checkpoint_policy_stale")
        _hwm_verify_read(hwm_store, purpose, context, seq, sha, cur, accepted, recovery)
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
    hwm_store = _hwm_store(protected) if cur is not None else None
    ident = (purpose, context)
    payload = bytes(payload)

    with _exclusive(anchor_dir):
        if cur is None:
            if ident in _SEALED_SEEN:
                raise SnapshotError("downgrade_refused", "refusing to write unsigned over sealed state")
            _atomic_write(path, payload)
            return 0
        anchor = _anchor_load(anchor_dir, purpose, context, accepted, cur[0]) if anchor_dir else None
        seq = max(_HIGH_WATER.get(ident, 0), anchor.seq if anchor else 0, anchor.pseq if anchor else 0)
        sealed_on_disk = False
        with contextlib.suppress(FileNotFoundError, SnapshotError):  # an existing file only raises the floor
            existing = _read_bounded(path, max_bytes + _MAX_HEADER + len(MAGIC) + 1)
            if existing.startswith(MAGIC):
                sealed_on_disk = True
                _, old = _parse_envelope(existing, purpose, schema, context, accepted, max_bytes)
                seq = max(seq, old["seq"])
        mark = _hwm_load(hwm_store, purpose, context, accepted) if hwm_store is not None else None
        if hwm_store is not None and mark is None and (
                seq > 0 or sealed_on_disk or anchor is not None or ident in _SEALED_SEEN):
            raise SnapshotError("hwm_missing", "established state has no independent mark; refusing to re-create "
                                "it without an offline-signed recovery authorization")
        if mark is not None and mark.seq > seq:
            raise SnapshotError("hwm_rollback", f"local state {seq} is older than the independent mark {mark.seq}")
        seq += 1
        sha = hashlib.sha256(payload).hexdigest()
        header = {"v": 1, "purpose": purpose, "schema": schema, "context": context, "seq": seq,
                  "kid": cur[0], "size": len(payload), "sha256": sha}
        header["mac"] = _mac(cur[1], _HEADER_DOMAIN, dict(header))
        blob = MAGIC + _canon(header) + b"\n" + payload
        if anchor_dir is not None:
            anchor = _anchor_append(anchor_dir, purpose, context, cur, anchor, "pending", seq, sha)
        _atomic_write(path, blob)
        if anchor_dir is not None:
            _anchor_append(anchor_dir, purpose, context, cur, anchor, "commit", seq, sha)
        if hwm_store is not None:
            _hwm_advance(hwm_store, purpose, context, mark, seq, sha, cur)
        _HIGH_WATER[ident] = seq
        _SEALED_SEEN.add(ident)
        return seq
