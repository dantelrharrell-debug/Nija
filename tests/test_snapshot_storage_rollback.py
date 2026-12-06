"""Replay protection against the intended storage layouts: separate anchor volume vs one shared disk.

Each "volume" is a directory that is snapshotted and restored wholesale, and every read after a restore runs
with fresh process state, as after a container restart.
"""

from __future__ import annotations

import logging
import shutil

import pytest

from bot import authenticated_snapshot as snap

KEY = "rollback-" + "A1s2D3f4" * 6
CTX = "account=kraken-platform"
PURPOSE, SCHEMA, LIMIT = "live_rl_feedback", 1, 1 << 16


@pytest.fixture(autouse=True)
def env(monkeypatch):
    logging.disable(logging.CRITICAL)
    for n in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
              snap.ANCHOR_ENV, snap.CONTEXT_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(n, raising=False)
    snap.reset_process_state_for_tests()
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.CONTEXT_ENV, CTX)
    yield
    logging.disable(logging.NOTSET)


def _layout(monkeypatch, tmp_path, separate):
    state_vol = tmp_path / "state-volume"
    anchor_vol = tmp_path / "anchor-volume" if separate else state_vol
    (state_vol / "state").mkdir(parents=True)
    (anchor_vol / "anchors").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(snap.ANCHOR_ENV, str(anchor_vol / "anchors"))
    return state_vol, anchor_vol, str(state_vol / "state" / "rl.json")


def _restart():
    snap.reset_process_state_for_tests()


def _snapshot(volume, tmp_path, name):
    copy = tmp_path / f"backup-{name}"
    shutil.copytree(volume, copy, symlinks=True)
    return copy


def _restore(backup, volume):
    shutil.rmtree(volume)
    shutil.copytree(backup, volume, symlinks=True)


def _read(path):
    return snap.read_state(path, PURPOSE, SCHEMA, CTX, LIMIT)


def _write(path, payload):
    return snap.write_state(path, PURPOSE, SCHEMA, CTX, payload, LIMIT)


def _reason(path):
    _restart()
    with pytest.raises(snap.SnapshotError) as exc:
        _read(path)
    return exc.value.reason


def test_restart_recovery_resumes_latest_state_and_sequence(monkeypatch, tmp_path):
    _, _, path = _layout(monkeypatch, tmp_path, separate=True)
    assert [_write(path, b'{"n":%d}' % i) for i in range(1, 4)] == [1, 2, 3]
    _restart()
    loaded = _read(path)
    assert (loaded.payload, loaded.seq) == (b'{"n":3}', 3)
    _restart()
    assert _write(path, b'{"n":4}') == 4
    _restart()
    assert _read(path).seq == 4


def test_separate_anchor_volume_detects_state_disk_rollback(monkeypatch, tmp_path):
    state_vol, _, path = _layout(monkeypatch, tmp_path, separate=True)
    _write(path, b'{"n":1}')
    backup = _snapshot(state_vol, tmp_path, "state")
    _write(path, b'{"n":2}')
    _restore(backup, state_vol)
    assert _reason(path) == "replay"
    assert _reason(path) == "replay"  # stays refused across further restarts


def test_separate_anchor_volume_detects_state_disk_loss(monkeypatch, tmp_path):
    state_vol, _, path = _layout(monkeypatch, tmp_path, separate=True)
    _write(path, b'{"n":1}')
    shutil.rmtree(state_vol)
    (state_vol / "state").mkdir(parents=True)
    assert _reason(path) == "state_missing_after_commit"


def test_anchor_volume_rollback_alone_fails_closed(monkeypatch, tmp_path):
    _, anchor_vol, path = _layout(monkeypatch, tmp_path, separate=True)
    _write(path, b'{"n":1}')
    backup = _snapshot(anchor_vol, tmp_path, "anchor")
    _write(path, b'{"n":2}')
    _restore(backup, anchor_vol)
    assert _reason(path) == "anchor_mismatch"


def test_anchor_volume_loss_fails_closed(monkeypatch, tmp_path):
    _, anchor_vol, path = _layout(monkeypatch, tmp_path, separate=True)
    _write(path, b'{"n":1}')
    shutil.rmtree(anchor_vol / "anchors")
    (anchor_vol / "anchors").mkdir()
    assert _reason(path) == "anchor_missing"


def test_single_shared_disk_rollback_needs_the_independent_mark(monkeypatch, tmp_path):
    """On Render's single disk the anchor rolls back with the state; only the independent mark refuses it.

    Rolling back Redis to the matching older record as well is not detected (documented residual risk).
    """
    from bot import state_hwm

    disk, anchor_vol, path = _layout(monkeypatch, tmp_path, separate=False)
    assert anchor_vol == disk
    _write(path, b'{"n":1}')
    backup = _snapshot(disk, tmp_path, "disk")
    store, key = state_hwm.backend(), state_hwm.record_key(PURPOSE, CTX)
    old_record = store.get(key)
    _write(path, b'{"n":2}')
    _restore(backup, disk)
    _restart()
    assert _reason(path) == "hwm_rollback"
    assert store.cas(key, store.get(key), old_record)  # Redis rolled back to the matching record too
    _restart()
    loaded = _read(path)
    assert (loaded.payload, loaded.seq) == (b'{"n":1}', 1)


def test_single_shared_disk_still_detects_partial_rollback(monkeypatch, tmp_path):
    disk, _, path = _layout(monkeypatch, tmp_path, separate=False)
    _write(path, b'{"n":1}')
    old_state = (disk / "state" / "rl.json").read_bytes()
    _write(path, b'{"n":2}')
    (disk / "state" / "rl.json").write_bytes(old_state)
    assert _reason(path) == "replay"


def test_in_process_high_water_mark_blocks_rollback_without_restart(monkeypatch, tmp_path):
    disk, _, path = _layout(monkeypatch, tmp_path, separate=False)
    _write(path, b'{"n":1}')
    backup = _snapshot(disk, tmp_path, "disk")
    _write(path, b'{"n":2}')
    _read(path)
    _restore(backup, disk)
    with pytest.raises(snap.SnapshotError) as exc:
        _read(path)
    assert exc.value.reason == "replay"
