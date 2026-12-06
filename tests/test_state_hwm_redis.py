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
    with patch("bot.checkpoint_gate.pin_recovery", return_value=int(time.time()) + 60):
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


@pytest.fixture
def startup_checkpoint_policy(store, tmp_path, monkeypatch):
    import json
    from bot import checkpoint_custody as custody, checkpoint_gate as gate

    _recovery = _recovery_key(monkeypatch)
    monkeypatch.setenv("RENDER_SERVICE_ID", gate.SERVICE)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    protected = tmp_path / "protected"
    protected.mkdir()
    monkeypatch.setattr(gate, "PROTECTED_ROOT", protected)
    disk = tmp_path / "data" / "state"
    monkeypatch.setattr(gate, "STATE_ROOT", disk)
    signer = Ed25519PrivateKey.generate()
    witness = Ed25519PrivateKey.generate()
    monkeypatch.setenv(gate.CHECKPOINT_KEY_ENV, signer.public_key().public_bytes_raw().hex())
    monkeypatch.setenv(gate.WITNESS_KEY_ENV, witness.public_key().public_bytes_raw().hex())
    monkeypatch.setenv(gate.IMAGE_ENV, "2" * 64)
    now = int(time.time())
    policy = {
        "version": 1, "service": gate.SERVICE, "release": "a" * 40,
        "issued_at": now - 10, "expires_at": now + 900,
        "public_key": signer.public_key().public_bytes_raw().hex(), "slots": {},
    }
    config = {
        purpose: (disk / filename, schema, CTX + "|strategies=4" if purpose == "live_rl" else CTX, cap)
        for purpose, (filename, schema, cap) in gate.SLOTS.items()
    }

    def update(payload):
        for purpose, (path, schema, context, cap) in config.items():
            snap.write_state(str(path), purpose, schema, context, payload, cap)
            seal = snap.verify_readonly(str(path), purpose, schema, context, cap, export_checkpoint=True)["checkpoint"]
            record = state_checkpoint.sign(seal, signer.private_bytes_raw())
            policy["slots"][purpose] = {
                "context": context, "record": record.decode("ascii"),
                "record_sha256": hashlib.sha256(record).hexdigest(),
            }

    def persist(*, generation=1, parent=None, install=True):
        raw = json.dumps(policy, sort_keys=True).encode()
        policy_digest = hashlib.sha256(raw).hexdigest()
        statement = {
            "version": 1, "service": gate.SERVICE, "release": policy["release"],
            "issued_at": policy["issued_at"], "expires_at": policy["expires_at"],
            "image_sha256": "2" * 64, "generation": generation, "previous_sha256": parent,
            "policy_sha256": policy_digest, "evidence_sha256": "1" * 64,
            "recovery_public_key": state_hwm._b64d(os.environ[state_hwm.RECOVERY_PUBKEY_ENV]).hex(),
        }
        record = custody.canonical({"statement": statement, "signatures": {
            name: key.sign(custody.signing_bytes(name, statement)).hex()
            for name, key in (("checkpoint", signer), ("witness", witness))
        }})
        digest = hashlib.sha256(record).hexdigest()
        if install:
            (protected / gate.POLICY_NAME).write_bytes(raw)
            monkeypatch.setenv(gate.POLICY_SHA_ENV, policy_digest)
            (protected / gate.CUSTODY_NAME).write_bytes(record)
            monkeypatch.setenv(gate.CUSTODY_SHA_ENV, digest)
        return record, raw, digest

    update(b"before")
    persist()
    return gate, policy, config, update, persist, _recovery


def test_startup_checkpoint_rejects_coordinated_disk_and_backend_rollback(
    store, tmp_path, startup_checkpoint_policy,
):
    gate, _policy, config, update, persist, _ = startup_checkpoint_policy
    gate.require_current()
    old_disk = _backup(tmp_path, "all-old")
    previous = {state_hwm.record_key(p, row[2]): store.get(state_hwm.record_key(p, row[2]))
                for p, row in config.items()}
    update(b"current")
    persist()
    gate.require_current()
    _restore(tmp_path, old_disk)
    _flush(store)
    for key, raw in previous.items():
        assert store.cas(key, None, raw)
    snap.reset_process_state_for_tests()
    with pytest.raises(gate.GateDenied, match="checkpoint_state_mismatch"):
        gate.require_current()
    assert all(store.get(key) == raw for key, raw in previous.items())


def test_d1_signed_renewal_after_real_state_write(store, tmp_path, startup_checkpoint_policy):
    from bot import checkpoint_custody as custody, checkpoint_lifecycle as life

    gate, policy, config, update, persist, _ = startup_checkpoint_policy
    gate.require_current()
    previous = persist()
    old_disk = _backup(tmp_path, "d1-parent")
    old_marks = {state_hwm.record_key(p, row[2]): store.get(state_hwm.record_key(p, row[2]))
                 for p, row in config.items()}
    update(b"legitimate-advance")
    # Old static pins deny, including after a restart, even when the stores agree.
    snap.reset_process_state_for_tests()
    with pytest.raises(gate.GateDenied, match="checkpoint_state_mismatch"):
        gate.require_current()

    policy["issued_at"] += 1
    policy["expires_at"] += 1
    successor = persist(generation=2, parent=previous[2], install=False)
    signer = Ed25519PrivateKey.generate()
    challenge, now = life.new_challenge(), int(time.time())
    observed = {
        purpose: snap.verify_readonly(str(path), purpose, schema, ctx, cap,
                                      export_checkpoint=True)["checkpoint"]
        for purpose, (path, schema, ctx, cap) in config.items()
    }
    statement = {
        "version": 1, "nonce": challenge, "service": gate.SERVICE, "release": policy["release"],
        "image_sha256": "2" * 64, "head_sha256": successor[2], "generation": 2,
        "issued_at": now, "expires_at": now + 5,
    }
    args = {
        "candidate": successor, "previous": previous, "observed": observed,
        "trust": custody.Trust(bytes.fromhex(os.environ[gate.CHECKPOINT_KEY_ENV]),
                               bytes.fromhex(os.environ[gate.WITNESS_KEY_ENV]),
                               state_hwm._b64d(os.environ[state_hwm.RECOVERY_PUBKEY_ENV])),
        "freshness_key": signer.public_key().public_bytes_raw(),
        "attestation": custody.canonical({"statement": statement, "signature":
            signer.sign(life.freshness_signing_bytes(statement)).hex()}),
        "challenge": challenge, "now": now, "service": gate.SERVICE,
        "release": policy["release"], "image": "2" * 64,
    }
    assert life.verify_renewal(**args).digest == successor[2]
    # Offline rehearsal of independently approved pin replacement, not a live API.
    assert persist(generation=2, parent=previous[2]) == successor
    gate.require_current()

    _restore(tmp_path, old_disk)
    _flush(store)
    for key, raw in old_marks.items():
        assert store.cas(key, None, raw)
    snap.reset_process_state_for_tests()
    with pytest.raises(gate.GateDenied, match="checkpoint_state_mismatch"):
        gate.require_current()
    rolled_back = {
        purpose: snap.verify_readonly(str(path), purpose, schema, ctx, cap,
                                      export_checkpoint=True)["checkpoint"]
        for purpose, (path, schema, ctx, cap) in config.items()
    }
    with pytest.raises(custody.CustodyError, match="renewal_state_mismatch"):
        life.verify_renewal(**(args | {"observed": rolled_back}))


def test_initial_frozen_runtime_expiry_and_offline_renewal(store, startup_checkpoint_policy, monkeypatch):
    """Rehearse the frozen runtime with real signed slot/mark verification on each backend."""
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock
    from bot import checkpoint_custody as custody, checkpoint_lifecycle as life
    from bot.ai_trade_quality_filter import AITradeQualityFilter
    from bot.god_mode_engine import GodModeEngine

    gate, policy, slots, _, persist, _ = startup_checkpoint_policy
    gate.require_current()
    previous = persist()
    before = {slot[0]: slot[0].read_bytes() for slot in slots.values()}
    marks = {state_hwm.record_key(purpose, context): store.get(state_hwm.record_key(purpose, context))
             for purpose, (_, _, context, _) in slots.items()}
    assert all(marks.values())

    god = GodModeEngine.__new__(GodModeEngine)
    god.config = SimpleNamespace(auto_save=True, state_dir=str(Path(gate.STATE_ROOT)))
    god.meta_optimizer, god.live_rl = Mock(), Mock()
    quality = AITradeQualityFilter.__new__(AITradeQualityFilter)
    quality.training_data = []
    model = object()
    quality.model = model
    for _ in range(2):
        god.record_trade_entry("synthetic", None, {}, 0, 1.0, {})
        god.record_trade_exit("synthetic", None, {}, 1.0, 0.0, {})
        god.save_state()
        quality.add_trade_outcome(None, True)
        quality.train()
        quality.save_model()
        gate.require_current()
    assert not god.meta_optimizer.mock_calls and not god.live_rl.mock_calls
    assert not quality.training_data and quality.model is model
    assert {path: path.read_bytes() for path in before} == before
    assert {key: store.get(key) for key in marks} == marks

    # Advance only the test clock. An unchanged snapshot does not excuse expiry.
    now = policy["expires_at"]
    monotonic_policy_time = Mock(return_value=now)
    monkeypatch.setattr(gate, "time", SimpleNamespace(time=monotonic_policy_time))
    with pytest.raises(gate.GateDenied, match="checkpoint_policy_stale"):
        gate.require_current()

    policy.update(issued_at=now, expires_at=now + 900)
    renewed = persist(generation=2, parent=previous[2], install=False)
    observed = {purpose: snap.verify_readonly(str(path), purpose, schema, context, cap,
                                              export_checkpoint=True)["checkpoint"]
                for purpose, (path, schema, context, cap) in slots.items()}
    trust = custody.Trust(bytes.fromhex(os.environ[gate.CHECKPOINT_KEY_ENV]),
                          bytes.fromhex(os.environ[gate.WITNESS_KEY_ENV]),
                          state_hwm._b64d(os.environ[state_hwm.RECOVERY_PUBKEY_ENV]))
    assert json.loads(renewed[1])["slots"] == json.loads(previous[1])["slots"]
    offline = custody.verify_transition(renewed[0], renewed[1], trust, renewed[2],
                                        now=now, service=gate.SERVICE, release=policy["release"],
                                        image="2" * 64, previous=previous)
    assert offline.slots == observed
    # Preserve the isolated freshness-reference test, but it is not required
    # by the selected offline installation/verification flow.
    signer = Ed25519PrivateKey.generate()
    nonce = life.new_challenge()
    statement = {
        "version": 1, "nonce": nonce, "service": gate.SERVICE, "release": policy["release"],
        "image_sha256": "2" * 64, "head_sha256": renewed[2], "generation": 2,
        "issued_at": now, "expires_at": now + 5,
    }
    attestation = custody.canonical({"statement": statement, "signature":
                                     signer.sign(life.freshness_signing_bytes(statement)).hex()})
    assert life.verify_renewal(candidate=renewed, previous=previous, observed=observed, trust=trust,
                               freshness_key=signer.public_key().public_bytes_raw(),
                               attestation=attestation, challenge=nonce, now=now, service=gate.SERVICE,
                               release=policy["release"], image="2" * 64).digest == renewed[2]
    # The verifier did not hot-install anything. Change pins only inside fixtures.
    with pytest.raises(gate.GateDenied, match="checkpoint_policy_stale"):
        gate.require_current()
    assert persist(generation=2, parent=previous[2]) == renewed
    snap.reset_process_state_for_tests()
    gate.require_current()
    assert {path: path.read_bytes() for path in before} == before

    # A restart after missing high-water marks is held until trustworthy state returns.
    _flush(store)
    snap.reset_process_state_for_tests()
    with pytest.raises(gate.GateDenied, match="checkpoint_state_unavailable_or_inconsistent"):
        gate.require_current()
    assert all(store.get(key) is None for key in marks)
    # Restore only saved synthetic fixture bytes; no production recovery path invoked.
    for key, blob in marks.items():
        assert store.cas(key, None, blob)
    snap.reset_process_state_for_tests()
    gate.require_current()


@pytest.mark.parametrize("problem,reason", [
    ("missing", "checkpoint_policy_unavailable_or_invalid"),
    ("wrong_hash", "checkpoint_policy_digest_mismatch"),
    ("stale", "checkpoint_policy_stale"),
    ("partial_inventory", "checkpoint_inventory_incomplete"),
    ("forged", "checkpoint_policy_unavailable_or_invalid"),
    ("same_signer", "checkpoint_policy_key_denied"),
    ("state_loss", "checkpoint_state_unavailable_or_inconsistent"),
    ("backend_outage", "checkpoint_state_unavailable_or_inconsistent"),
])
def test_startup_checkpoint_inputs_fail_closed(store, startup_checkpoint_policy, monkeypatch, problem, reason):
    gate, policy, config, _update, persist, _ = startup_checkpoint_policy
    if problem == "missing":
        (gate.PROTECTED_ROOT / gate.POLICY_NAME).unlink()
    elif problem == "wrong_hash":
        monkeypatch.setenv(gate.POLICY_SHA_ENV, "0" * 64)
    elif problem == "stale":
        policy["expires_at"] = int(time.time()) - 1
        persist()
    elif problem == "partial_inventory":
        policy["slots"].pop("meta_optimizer")
        persist()
    elif problem == "forged":
        slot = policy["slots"]["meta_optimizer"]
        import json
        v = json.loads(slot["record"])
        v["signature"] = "0" * 128
        slot["record"] = json.dumps(v, separators=(",", ":"), sort_keys=True)
        slot["record_sha256"] = hashlib.sha256(slot["record"].encode()).hexdigest()
        persist()
    elif problem == "same_signer":
        monkeypatch.setenv(state_hwm.RECOVERY_PUBKEY_ENV, state_hwm._b64e(bytes.fromhex(policy["public_key"])))
    elif problem == "state_loss":
        for path, *_ in config.values():
            path.unlink()
        _flush(store)
    else:
        failure = MemoryBackend()
        failure.down = True
        state_hwm.set_backend_for_tests(failure)
    with pytest.raises(gate.GateDenied, match=reason):
        gate.require_current()


def test_protected_recovery_requires_provisioned_signer_and_current_slot(store, startup_checkpoint_policy):
    gate, _policy, config, _update, _persist, recovery_key = startup_checkpoint_policy
    purpose = "meta_optimizer"
    path, schema, context, limit = config[purpose]
    slot = gate.load_policy().slots[purpose]
    seq, sha = _disk_header(path)
    _flush(store)
    token = state_hwm.sign_recovery(recovery_key, purpose, context, seq, sha, ttl=300)
    other = Ed25519PrivateKey.generate()
    record = state_checkpoint.sign(slot.checkpoint, other.private_bytes_raw())
    supplied = state_checkpoint.CheckpointEvidence(
        record, other.public_key().public_bytes_raw(), hashlib.sha256(record).hexdigest()
    )
    assert _reason(snap.recover_hwm, str(path), purpose, schema, context, limit, token,
                   checkpoint=supplied) == "checkpoint_recovery_not_pinned"
    assert store.get(state_hwm.record_key(purpose, context)) is None
    restored = snap.recover_hwm(str(path), purpose, schema, context, limit, token, checkpoint=slot.evidence)
    assert restored.payload == b"before"
    assert store.get(state_hwm.record_key(purpose, context)) is not None


def test_canonical_launch_gate_precedes_writer_and_rechecks_before_core():
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).resolve().parents[1] / "bot" / "bot_main.py").read_text())
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    calls = {}
    for node in ast.walk(main):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            calls.setdefault(node.func.id, []).append(node.lineno)
    first, second = sorted(calls["require_current"])
    assert first < calls["_acquire_writer_authority_before_nonce"][0]
    assert second < calls["install_from_canonical_startup"][0]
    assert second < next(node.lineno for node in ast.walk(main) if isinstance(node, ast.Constant)
                         and node.value == "\n[STEP 3] Starting Trading Loop")


def test_canonical_main_never_enters_writer_when_policy_is_absent(monkeypatch):
    from bot import bot_main, checkpoint_gate as gate

    monkeypatch.setenv("RENDER_SERVICE_ID", gate.SERVICE)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    monkeypatch.delenv(gate.POLICY_SHA_ENV, raising=False)
    # Do not change test runner signal handlers or attempt any live startup actions.
    monkeypatch.setattr(bot_main.signal, "signal", lambda *_: None)
    def unreachable():
        pytest.fail("writer authority must not be acquired when checkpoint preflight fails")
    monkeypatch.setattr(bot_main, "_acquire_writer_authority_before_nonce", unreachable)
    assert bot_main.main() == 1
    assert bot_main._main_active is False


def test_pre_restart_command_never_passes_unscoped_shell(monkeypatch, capsys):
    from bot import checkpoint_gate as gate

    for key in (gate.POLICY_SHA_ENV, "RENDER_SERVICE_ID", "RENDER_GIT_COMMIT"):
        monkeypatch.delenv(key, raising=False)
    assert gate.main() == 2
    out = capsys.readouterr().out
    assert '"status": "denied"' in out
    assert '"authorizes_orders": false' in out


def test_pre_restart_command_checks_all_three_exact_states(startup_checkpoint_policy, capsys):
    gate, _policy, config, _update, _persist, _ = startup_checkpoint_policy
    assert gate.main() == 0
    assert '"status": "verified_read_only"' in capsys.readouterr().out
    config["trade_quality_model"][0].unlink()
    assert gate.main() == 2
    assert '"status": "denied"' in capsys.readouterr().out


def test_policy_in_isolated_final_interpreter(store, startup_checkpoint_policy):
    import subprocess
    import sys
    from pathlib import Path
    if isinstance(store, MemoryBackend):
        pytest.skip("fresh interpreter uses the disposable Redis/Valkey server")
    gate, _, _, _, _, _ = startup_checkpoint_policy
    entry = Path(__file__).resolve().parents[1] / "scripts/checkpoint_startup.py"
    source = ("import runpy, sys; from pathlib import Path; "
              "entry=runpy.run_path(sys.argv[1]); entry['isolated_import_paths'](); "
              "from scripts.check_state_storage import _snapshot_module; _snapshot_module(); "
              "from bot import checkpoint_gate as gate; gate.PROTECTED_ROOT=Path(sys.argv[2]); "
              "gate.STATE_ROOT=Path(sys.argv[3]); raise SystemExit(entry['main']())")
    env = dict(os.environ, NIJA_STATE_HWM_REDIS_URL=os.environ["NIJA_TEST_REDIS_URL"])
    argv = [sys.executable, "-I", "-S", "-c", source, str(entry), str(gate.PROTECTED_ROOT), str(gate.STATE_ROOT)]
    assert subprocess.run(argv, env=env, timeout=20, check=False).returncode == 0
    head = gate.PROTECTED_ROOT / gate.CUSTODY_NAME
    head_bytes = head.read_bytes()
    head.unlink()
    assert subprocess.run(argv, env=env, timeout=20, check=False).returncode == 78
    head.write_bytes(head_bytes)
    (gate.PROTECTED_ROOT / gate.POLICY_NAME).unlink()
    assert subprocess.run(argv, env=env, timeout=20, check=False).returncode == 78


@pytest.mark.parametrize("problem", ["missing_record", "old_external_head", "wrong_witness", "missing_image"])
def test_protected_runtime_requires_the_independent_custody_record(
    startup_checkpoint_policy, monkeypatch, problem,
):
    gate, *_ = startup_checkpoint_policy
    if problem == "missing_record":
        (gate.PROTECTED_ROOT / gate.CUSTODY_NAME).unlink()
    elif problem == "old_external_head":
        monkeypatch.setenv(gate.CUSTODY_SHA_ENV, "0" * 64)
    elif problem == "wrong_witness":
        monkeypatch.setenv(gate.WITNESS_KEY_ENV, Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex())
    else:
        monkeypatch.delenv(gate.IMAGE_ENV)
    with pytest.raises(gate.GateDenied, match="checkpoint_custody_unavailable_or_invalid"):
        gate.require_current()
