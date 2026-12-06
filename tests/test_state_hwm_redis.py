"""Independent Redis high-water mark: whole-disk rollback, outages, tampering and restart recovery.

Uses an in-memory backend with the same GET / compare-and-set contract as ``RedisBackend``.
When ``NIJA_TEST_REDIS_URL`` is set, the same scenarios also run against a real Redis server.
"""

from __future__ import annotations

import logging
import os
import shutil

import pytest

from bot import authenticated_snapshot as snap
from bot import state_hwm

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
              *snap._PRODUCTION_ENVS):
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


def test_missing_mark_requires_operator_bootstrap(store, tmp_path):
    p = _path(tmp_path)
    _write(p, b"one")
    if isinstance(store, MemoryBackend):
        store.data.clear()
    else:
        import redis

        redis.Redis.from_url(os.environ["NIJA_TEST_REDIS_URL"]).flushdb()
    assert _reason(_read, p) == "hwm_missing"
    assert _read(p, allow_anchor_bootstrap=True).seq == 1
    assert _read(p).seq == 1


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


def test_disk_plus_replayed_signed_record_is_a_documented_limit(store, tmp_path):
    """Rolling back BOTH the disk and Redis (with an older signed record) is not detected."""
    p = _path(tmp_path)
    _write(p, b"one")
    old_disk, old_record = _backup(tmp_path, "seq1"), _raw(store)
    _write(p, b"two")
    _restore(tmp_path, old_disk)
    assert store.cas(state_hwm.record_key(PURPOSE, CTX), _raw(store), old_record)
    assert _read(p).payload == b"one"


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
