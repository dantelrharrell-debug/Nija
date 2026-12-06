"""Independent Redis high-water mark: whole-disk rollback, outages, tampering and restart recovery.

Uses an in-memory backend with the same GET / compare-and-set contract as ``RedisBackend``.
When ``NIJA_TEST_REDIS_URL`` is set, the same scenarios also run against a real Redis server.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time

import pytest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption

from bot import authenticated_snapshot as snap
from bot import state_checkpoint, state_hwm

KEY = "hwm-test-" + "Q7w8E9r0" * 6
OLD_KEY = "hwm-old-" + "Z1x2C3v4" * 6
CTX = "account=kraken-platform"
PURPOSE, SCHEMA, LIMIT = "live_rl_feedback", 1, 1 << 16


class MemoryBackend:
    """Dict-backed store with an atomic compare-and-set and a switchable outage."""

    def __init__(self):
        self.data: dict[str, bytes] = {}
        self.down = False

    def _check(self):
        if self.down:
            raise state_hwm.HwmError("hwm_unavailable", "ConnectionError")

    def get(self, key):
        self._check()
        return self.data.get(key)

    def cas(self, key, expected, new):
        self._check()
        if self.data.get(key) != expected:
            return False
        self.data[key] = new
        return True


def _redis_backend():
    url = os.environ.get("NIJA_TEST_REDIS_URL", "").strip()
    if not url:
        pytest.skip("NIJA_TEST_REDIS_URL not set")
    import redis

    redis.Redis.from_url(url).flushdb()
    return state_hwm.RedisBackend(url)


@pytest.fixture(params=["memory", "redis"])
def store(request, monkeypatch, tmp_path):
    logging.disable(logging.CRITICAL)
    for n in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
              snap.ANCHOR_ENV, snap.CONTEXT_ENV, state_hwm.BACKEND_ENV, state_hwm.REDIS_URL_ENV,
              state_hwm.RECOVERY_PUBKEY_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(n, raising=False)
    backend = MemoryBackend() if request.param == "memory" else _redis_backend()
    state_hwm.set_backend_for_tests(backend)
    snap.reset_process_state_for_tests()
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.CONTEXT_ENV, CTX)
    monkeypatch.setenv(state_hwm.BACKEND_ENV, "redis")
    disk = tmp_path / "data"
    (disk / "state").mkdir(parents=True)
    (disk / "anchors").mkdir()
    monkeypatch.setenv(snap.ANCHOR_ENV, str(disk / "anchors"))
    yield backend
    state_hwm.set_backend_for_tests(None)
    logging.disable(logging.NOTSET)


def _path(tmp_path):
    return str(tmp_path / "data" / "state" / "rl.json")


def _read(path, **kw):
    snap.reset_process_state_for_tests()
    return snap.read_state(path, PURPOSE, SCHEMA, CTX, LIMIT, **kw)


def _write(path, payload):
    return snap.write_state(path, PURPOSE, SCHEMA, CTX, payload, LIMIT)


def _reason(fn, *a, **kw):
    with pytest.raises(snap.SnapshotError) as exc:
        fn(*a, **kw)
    return exc.value.reason


def _backup(tmp_path, name):
    copy = tmp_path / f"disk-{name}"
    shutil.copytree(tmp_path / "data", copy, symlinks=True)
    return copy


def _restore(tmp_path, backup):
    shutil.rmtree(tmp_path / "data")
    shutil.copytree(backup, tmp_path / "data", symlinks=True)


def _raw(store):
    return store.get(state_hwm.record_key(PURPOSE, snap._check_context(CTX)))


def test_write_read_and_restart_recovery(store, tmp_path):
    p = _path(tmp_path)
    assert _write(p, b"one") == 1
    assert _write(p, b"two") == 2
    loaded = _read(p)
    assert (loaded.payload, loaded.seq) == (b"two", 2)
    assert state_hwm.load(store, PURPOSE, CTX, {snap._kid(KEY.encode()): KEY.encode()}).seq == 2
    assert _write(p, b"three") == 3
    assert _read(p).payload == b"three"


def test_whole_disk_rollback_is_refused(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    old_disk = _backup(tmp_path, "seq1")
    _write(p, b"two")
    _restore(tmp_path, old_disk)  # state and anchor rolled back together
    assert _reason(_read, p) == "hwm_rollback"
    assert _reason(_write, p, b"overwrite") == "hwm_rollback"


def test_state_deleted_after_commit_is_refused(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    shutil.rmtree(tmp_path / "data")
    (tmp_path / "data" / "state").mkdir(parents=True)
    (tmp_path / "data" / "anchors").mkdir()
    with pytest.raises((snap.SnapshotError, FileNotFoundError)):
        _read(p)
    assert _reason(_write, p, b"fresh") == "hwm_rollback"


def test_redis_outage_fails_closed_on_read_and_write(store, tmp_path):
    if not isinstance(store, MemoryBackend):
        pytest.skip("outage is simulated on the in-memory backend; real-server outage is covered separately")
    p = _path(tmp_path)
    _write(p, b"one")
    store.down = True
    assert _reason(_read, p) == "hwm_unavailable"
    before = open(p, "rb").read()
    assert _reason(_write, p, b"two") == "hwm_unavailable"
    assert open(p, "rb").read() == before  # nothing written while the mark is unreachable


def _flush(store):
    if isinstance(store, MemoryBackend):
        store.data.clear()
    else:
        import redis

        redis.Redis.from_url(os.environ["NIJA_TEST_REDIS_URL"]).flushdb()


def _recovery_key(monkeypatch):
    private = Ed25519PrivateKey.generate()
    raw_pub = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setenv(state_hwm.RECOVERY_PUBKEY_ENV, state_hwm._b64e(raw_pub))
    return private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())


def _disk_header(path):
    raw = open(path, "rb").read()
    header = snap._strict_json(raw[len(snap.MAGIC):].split(b"\n", 1)[0])
    return header["seq"], header["sha256"]


def _checkpoint(path, identity=None):
    signer = Ed25519PrivateKey.generate()
    seq, digest = identity or _disk_header(path)
    snapshot = state_checkpoint.Checkpoint.for_snapshot(PURPOSE, SCHEMA, CTX, seq, digest)
    record = state_checkpoint.sign(snapshot, signer.private_bytes_raw())
    return state_checkpoint.CheckpointEvidence(
        record, signer.public_key().public_bytes_raw(), hashlib.sha256(record).hexdigest()
    )


def _recover(path, token, checkpoint=None):
    snap.reset_process_state_for_tests()
    from unittest.mock import patch
    checkpoint = checkpoint or _checkpoint(path)
    inventory = [(path, PURPOSE, SCHEMA, CTX, LIMIT, checkpoint.verify(), checkpoint)]
    with patch("bot.checkpoint_gate.expected_states", return_value=inventory):
        return snap.recover_hwm(path, PURPOSE, SCHEMA, CTX, LIMIT, token, checkpoint=checkpoint)


def test_missing_mark_is_never_recreated_implicitly(store, tmp_path):
    """Delete / flush / eviction: reads, bootstrap reads and writes all refuse; nothing re-creates the mark."""
    p = _path(tmp_path)
    _write(p, b"one")
    _flush(store)
    assert _reason(_read, p) == "hwm_missing"
    assert _reason(_read, p, allow_anchor_bootstrap=True) == "hwm_missing"
    before = open(p, "rb").read()
    assert _reason(_write, p, b"two") == "hwm_missing"
    assert open(p, "rb").read() == before
    assert _raw(store) is None


def test_missing_mark_refused_even_without_local_anchor_or_after_restart(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    _flush(store)
    shutil.rmtree(tmp_path / "data" / "anchors")
    (tmp_path / "data" / "anchors").mkdir()
    snap.reset_process_state_for_tests()
    assert _reason(_write, p, b"two") == "hwm_missing"  # sealed state on disk is enough to refuse
    assert _raw(store) is None


def test_signed_recovery_recreates_exactly_the_authenticated_state(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    _write(p, b"two")
    _flush(store)
    private = _recovery_key(monkeypatch)
    seq, sha = _disk_header(p)
    token = state_hwm.sign_recovery(private, PURPOSE, CTX, seq, sha, ttl=300)
    assert _recover(p, token).payload == b"two"
    assert _read(p).seq == 2
    assert _write(p, b"three") == 3
    assert _reason(_recover, p, token) == "hwm_recovery_refused"  # a mark exists: no reuse, no overwrite


def test_unauthorized_reinitialisation_is_refused(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    _flush(store)
    seq, sha = _disk_header(p)
    private = Ed25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    token = state_hwm.sign_recovery(private, PURPOSE, CTX, seq, sha)
    assert _reason(_recover, p, token) == "hwm_recovery_refused"  # no public key configured
    good = _recovery_key(monkeypatch)
    assert _reason(_recover, p, token) == "hwm_recovery_refused"  # signed by a different key
    now = time.time()
    cases = [
        state_hwm.sign_recovery(good, PURPOSE, CTX, seq, sha, ttl=60, now=now - 120),  # expired
        state_hwm.sign_recovery(good, PURPOSE, CTX, seq, sha, ttl=900, now=now + 3600),  # beyond 15 minutes
        state_hwm.sign_recovery(good, PURPOSE, CTX, seq + 1, sha),  # other sequence
        state_hwm.sign_recovery(good, PURPOSE, CTX, seq, "0" * 64),  # other content
        state_hwm.sign_recovery(good, PURPOSE, "account=other", seq, sha),  # other identity
        state_hwm.sign_recovery(good, "meta_optimizer", CTX, seq, sha),
        "not-a-token", "",
    ]
    body, sig = state_hwm.sign_recovery(good, PURPOSE, CTX, seq, sha).split(".")
    tampered = state_hwm._b64d(body).replace(b'"seq":1', b'"seq":2')
    cases.append(state_hwm._b64e(tampered) + "." + sig)
    for bad in cases:
        assert _reason(_recover, p, bad) == "hwm_recovery_refused", bad
    with pytest.raises(ValueError):
        state_hwm.sign_recovery(good, PURPOSE, CTX, seq, sha, ttl=901)
    assert _raw(store) is None
    assert _reason(_read, p) == "hwm_missing"


def test_combined_disk_rollback_and_redis_flush_is_refused(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    old_disk = _backup(tmp_path, "seq1")
    _write(p, b"two")
    current = _disk_header(p)
    _restore(tmp_path, old_disk)
    _flush(store)
    assert _reason(_read, p) == "hwm_missing"
    assert _reason(_write, p, b"overwrite") == "hwm_missing"
    private = _recovery_key(monkeypatch)
    token = state_hwm.sign_recovery(private, PURPOSE, CTX, *current)  # operator authorized the real seq 2
    checkpoint = _checkpoint(p, current)
    assert _reason(_recover, p, token, checkpoint) == "checkpoint_mismatch"
    assert _reason(snap.recover_hwm, p, PURPOSE, SCHEMA, CTX, LIMIT, token) == "checkpoint_required"
    assert _raw(store) is None


def test_stale_redis_backup_alone_rolls_forward(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    old_record = _raw(store)
    _write(p, b"two")
    key = state_hwm.record_key(PURPOSE, CTX)
    assert store.cas(key, _raw(store), old_record)  # Redis restored from an older backup
    assert _read(p).payload == b"two"
    assert state_hwm.load(store, PURPOSE, CTX, {snap._kid(KEY.encode()): KEY.encode()}).seq == 2


def test_configuration_removal_fails_closed(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    for value in (None, "", "off", "none", "OFF"):
        if value is None:
            monkeypatch.delenv(state_hwm.BACKEND_ENV, raising=False)
        else:
            monkeypatch.setenv(state_hwm.BACKEND_ENV, value)
        assert _reason(_read, p) == "hwm_required"
        assert _reason(_write, p, b"two") == "hwm_required"
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.setenv("RENDER", "true")  # a production signal keeps protected mode
    assert _reason(_read, p) == "hwm_required"
    monkeypatch.setenv(state_hwm.BACKEND_ENV, "redis")
    monkeypatch.delenv("RENDER")
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    assert _read(p).payload == b"one"


def test_split_brain_writers_on_separate_disks_cannot_regress(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"a1")
    _write(p, b"a2")
    clone = _backup(tmp_path, "clone")  # writer B starts from a copy of A's disk
    monkeypatch.setenv(snap.ANCHOR_ENV, str(clone / "anchors"))
    snap.reset_process_state_for_tests()
    assert _write(str(clone / "state" / "rl.json"), b"b3") == 3
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "data" / "anchors"))
    snap.reset_process_state_for_tests()
    assert _reason(_write, p, b"a3") == "hwm_rollback"  # A is now behind the shared mark
    assert _reason(_read, p) == "hwm_rollback"
    fresh = tmp_path / "fresh"
    (fresh / "state").mkdir(parents=True)
    (fresh / "anchors").mkdir()
    monkeypatch.setenv(snap.ANCHOR_ENV, str(fresh / "anchors"))
    snap.reset_process_state_for_tests()
    assert _reason(_write, str(fresh / "state" / "rl.json"), b"c1") == "hwm_rollback"  # empty disk


def test_concurrent_writers_on_one_disk_serialise_and_never_regress(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"seed")
    errors, results = [], []

    def worker(n):
        for i in range(5):
            try:
                results.append(_write(p, b"w%d-%d" % (n, i)))
            except snap.SnapshotError as exc:
                errors.append(exc.reason)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(errors) <= {"hwm_conflict"}
    assert sorted(results) == list(range(2, 2 + len(results)))
    final = _read(p)
    assert final.seq == max(results)
    assert state_hwm.load(store, PURPOSE, CTX, {snap._kid(KEY.encode()): KEY.encode()}).seq == final.seq


def test_forged_or_foreign_records_are_refused(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    key = state_hwm.record_key(PURPOSE, CTX)
    good = _raw(store)
    forged = good.replace(b'"seq":1', b'"seq":9')
    assert store.cas(key, good, forged)
    assert _reason(_read, p) == "hwm_invalid"
    foreign = state_hwm.seal(PURPOSE, CTX, 1, "0" * 64, "unknown-kid", b"x" * 32)
    assert store.cas(key, forged, foreign)
    assert _reason(_read, p) == "hwm_invalid"
    other_ctx = state_hwm.seal(PURPOSE, "account=other", 1, "0" * 64, snap._kid(KEY.encode()), KEY.encode())
    assert store.cas(key, foreign, other_ctx)
    assert _reason(_read, p) == "hwm_invalid"


def test_same_sequence_different_content_is_refused(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    key = state_hwm.record_key(PURPOSE, CTX)
    swapped = state_hwm.seal(PURPOSE, CTX, 1, "f" * 64, snap._kid(KEY.encode()), KEY.encode())
    assert store.cas(key, _raw(store), swapped)
    assert _reason(_read, p) == "hwm_mismatch"


def test_crash_before_mark_advanced_rolls_forward(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    real = state_hwm.advance

    def crash(*a, **kw):
        raise state_hwm.HwmError("hwm_unavailable", "simulated crash after the file commit")

    monkeypatch.setattr(state_hwm, "advance", crash)
    assert _reason(_write, p, b"two") == "hwm_unavailable"
    monkeypatch.setattr(state_hwm, "advance", real)
    assert _read(p).payload == b"two"  # the genuine newer envelope moves the mark forward
    assert state_hwm.load(store, PURPOSE, CTX, {snap._kid(KEY.encode()): KEY.encode()}).seq == 2


def test_concurrent_mark_change_is_refused(store, tmp_path, monkeypatch):
    p = _path(tmp_path)
    _write(p, b"one")
    key = state_hwm.record_key(PURPOSE, CTX)
    real_load = state_hwm.load

    def racing_load(st, purpose, context, accepted):
        mark = real_load(st, purpose, context, accepted)
        newer = state_hwm.seal(PURPOSE, CTX, mark.seq, mark.sha256, snap._kid(KEY.encode()), KEY.encode()) + b" "
        assert st.cas(key, mark.raw, newer)  # another writer changes the record after it was read
        return mark

    monkeypatch.setattr(state_hwm, "load", racing_load)
    assert _reason(_write, p, b"two") == "hwm_conflict"


def test_mark_signed_by_previous_key_is_accepted_after_rotation(store, tmp_path, monkeypatch):
    monkeypatch.setenv(snap.KEY_ENV, OLD_KEY)
    p = _path(tmp_path)
    _write(p, b"one")
    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.PREV_KEY_ENV, OLD_KEY)
    assert _read(p).seq == 1
    assert _write(p, b"two") == 2
    monkeypatch.delenv(snap.PREV_KEY_ENV)
    assert _read(p).seq == 2  # mark and envelope are now sealed by the current key


def test_invalid_backend_value_fails_closed(store, tmp_path, monkeypatch):
    monkeypatch.setenv(state_hwm.BACKEND_ENV, "sqlite")
    assert _reason(_write, _path(tmp_path), b"one") == "hwm_config_invalid"


def test_independent_preflight_detects_matching_disk_and_redis_rollback(store, tmp_path):
    """The separately retained checkpoint detects a rollback of two otherwise matching stores."""
    from scripts import state_checkpoint as checkpoint_cli

    p = _path(tmp_path)
    _write(p, b"one")
    old_disk, old_record = _backup(tmp_path, "seq1"), _raw(store)
    _write(p, b"two")
    checkpoint = _checkpoint(p)
    evidence = tmp_path / "independent.json"
    evidence.write_bytes(checkpoint.record)
    args = ["verify", "--path", p, "--purpose", PURPOSE, "--schema", str(SCHEMA), "--context", CTX,
            "--max-bytes", str(LIMIT), "--checkpoint", str(evidence), "--checkpoint-public-key",
            checkpoint.public_key.hex(), "--checkpoint-digest", checkpoint.expected_sha256]
    assert checkpoint_cli.main(args) == 0
    _restore(tmp_path, old_disk)
    assert store.cas(state_hwm.record_key(PURPOSE, CTX), _raw(store), old_record)
    assert _read(p).payload == b"one"
    assert checkpoint_cli.main(args) == 1


def test_env_resolution_and_real_unreachable_redis_fail_closed(store, tmp_path, monkeypatch):
    """No test backend: the URL comes from the environment, and an unreachable server refuses."""
    if not isinstance(store, MemoryBackend):
        pytest.skip("runs once")
    p = _path(tmp_path)
    state_hwm.set_backend_for_tests(None)
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert _reason(_write, p, b"one") == "hwm_config_invalid"
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens on port 1
    assert _reason(_write, p, b"one") == "hwm_unavailable"
    assert not os.path.exists(p)
    monkeypatch.setenv(state_hwm.REDIS_URL_ENV, "redis://127.0.0.1:1/1")
    assert isinstance(state_hwm.backend(), state_hwm.RedisBackend)
    assert state_hwm.backend()._client.connection_pool.connection_kwargs["db"] == 1


def test_real_redis_outage_mid_run_fails_closed(store, tmp_path, monkeypatch):
    """The real server becomes unreachable after the first write: reads and writes refuse."""
    if isinstance(store, MemoryBackend):
        pytest.skip("needs a real server")
    p = _path(tmp_path)
    _write(p, b"one")
    state_hwm.set_backend_for_tests(state_hwm.RedisBackend("redis://127.0.0.1:1/5"))
    assert _reason(_read, p) == "hwm_unavailable"
    before = open(p, "rb").read()
    assert _reason(_write, p, b"two") == "hwm_unavailable"
    assert open(p, "rb").read() == before
    state_hwm.set_backend_for_tests(store)
    assert _read(p).payload == b"one"


def test_missing_redis_client_fails_closed(store, tmp_path, monkeypatch):
    """python -S without site-packages: the client import fails and protected access refuses."""
    if not isinstance(store, MemoryBackend):
        pytest.skip("runs once")
    import builtins

    p = _path(tmp_path)
    state_hwm.set_backend_for_tests(None)
    monkeypatch.setenv(state_hwm.REDIS_URL_ENV, "redis://127.0.0.1:1/0")
    real_import = builtins.__import__

    def no_redis(name, *a, **kw):
        if name == "redis":
            raise ImportError("no site-packages")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_redis)
    assert _reason(_write, p, b"one") == "hwm_unavailable"
    assert not os.path.exists(p)


def test_startup_requires_current_independent_custody(store, tmp_path, monkeypatch):
    import json
    from bot import checkpoint_gate as gate
    from scripts import checkpoint_startup

    p = _path(tmp_path)
    monkeypatch.setattr(gate, "LIMITS", {PURPOSE: (SCHEMA, LIMIT)})
    index = tmp_path / "independent-index.json"
    monkeypatch.setattr(gate, "INDEX", index)
    recovery = _recovery_key(monkeypatch)
    assert checkpoint_startup.main() == 78
    _write(p, b"one")
    old_disk, old_mark = _backup(tmp_path, "first"), _raw(store)
    _write(p, b"two")
    evidence = _checkpoint(p)
    monkeypatch.setenv("NIJA_CHECKPOINT_PUBLIC_KEY_HEX", evidence.public_key.hex())
    row = {"path": p, "context": CTX, "record": evidence.record.decode(), "digest": evidence.expected_sha256}
    def publish(expires):
        raw = json.dumps({"expires_at": expires, "states": {PURPOSE: row}}).encode()
        index.write_bytes(raw)
        monkeypatch.setenv("NIJA_CHECKPOINT_INDEX_SHA256", hashlib.sha256(raw).hexdigest())

    publish(1)
    assert checkpoint_startup.main() == 78
    publish(int(time.time()) + 300)
    assert checkpoint_startup.main() == 0
    monkeypatch.setenv("NIJA_CHECKPOINT_PUBLIC_KEY_HEX", Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex())
    assert checkpoint_startup.main() == 78
    monkeypatch.setenv("NIJA_CHECKPOINT_PUBLIC_KEY_HEX", evidence.public_key.hex())
    token = state_hwm.sign_recovery(recovery, PURPOSE, CTX, *_disk_header(p))
    assert _reason(snap.recover_hwm, p, PURPOSE, SCHEMA, CTX, LIMIT, token,
                   checkpoint=_checkpoint(p)) == "checkpoint_invalid"
    _restore(tmp_path, old_disk)
    assert store.cas(state_hwm.record_key(PURPOSE, CTX), _raw(store), old_mark)
    assert checkpoint_startup.main() == 78
    _flush(store)
    token = state_hwm.sign_recovery(recovery, PURPOSE, CTX, *_disk_header(p))
    assert _reason(snap.recover_hwm, p, PURPOSE, SCHEMA, CTX, LIMIT, token,
                   checkpoint=_checkpoint(p)) == "checkpoint_invalid"
    assert _raw(store) is None
    shutil.rmtree(tmp_path / "data")
    assert checkpoint_startup.main() == 78
    index.unlink()
    assert checkpoint_startup.main() == 78


def test_complete_custody_catalog_in_final_interpreter(store, tmp_path, monkeypatch):
    """Exercise all three real schemas and the runtime dependency path under -I -S."""
    import json
    import subprocess
    import sys
    from pathlib import Path
    from bot import checkpoint_gate as gate

    if isinstance(store, MemoryBackend):
        pytest.skip("fresh interpreter requires its own connection to the disposable server")
    monkeypatch.setenv(state_hwm.REDIS_URL_ENV, os.environ["NIJA_TEST_REDIS_URL"])
    _recovery_key(monkeypatch)
    signer = Ed25519PrivateKey.generate()
    monkeypatch.setenv("NIJA_CHECKPOINT_PUBLIC_KEY_HEX", signer.public_key().public_bytes_raw().hex())
    rows = {}
    for purpose, (schema, limit) in gate.LIMITS.items():
        path = str(tmp_path / "data" / "state" / (purpose + ".json"))
        snap.write_state(path, purpose, schema, CTX, b"{}", limit)
        state = snap.verify_readonly(path, purpose, schema, CTX, limit, export_checkpoint=True)["checkpoint"]
        record = state_checkpoint.sign(state, signer.private_bytes_raw())
        rows[purpose] = {"path": path, "context": CTX, "digest": hashlib.sha256(record).hexdigest(),
                         "record": record.decode()}
    index = tmp_path / "catalog.json"
    raw = json.dumps({"states": rows, "expires_at": int(time.time()) + 600}).encode()
    index.write_bytes(raw)
    monkeypatch.setenv("NIJA_CHECKPOINT_INDEX_SHA256", hashlib.sha256(raw).hexdigest())
    # Use the shipped bootstrap with only the provider's test file location substituted.
    source = ("import runpy, sys; from pathlib import Path; "
              "entry = runpy.run_path(sys.argv[1]); entry['isolated_import_paths'](); "
              "from scripts.check_state_storage import _snapshot_module; _snapshot_module(); "
              "from bot import checkpoint_gate; checkpoint_gate.INDEX = Path(sys.argv[2]); "
              "raise SystemExit(entry['main']())")
    script = Path(__file__).resolve().parents[1] / "scripts/checkpoint_startup.py"
    argv = [sys.executable, "-I", "-S", "-c", source, str(script), str(index)]
    assert subprocess.run(argv, check=False, timeout=20).returncode == 0
    index.unlink()
    assert subprocess.run(argv, check=False, timeout=20).returncode == 78
