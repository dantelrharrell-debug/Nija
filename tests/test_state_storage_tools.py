"""Operator tools for the independent mark: recovery CLI round trip and the value-free storage preflight."""

from __future__ import annotations

import json
import logging
import os

import pytest

from bot import authenticated_snapshot as snap
from bot import state_hwm
from scripts import check_state_storage, state_hwm_recovery

KEY = "tools-" + "P0o9I8u7" * 6
CTX = "account=kraken-platform"
PURPOSE, SCHEMA, LIMIT = "live_rl_feedback", 1, 1 << 16


@pytest.fixture
def env(monkeypatch, tmp_path):
    logging.disable(logging.CRITICAL)
    for n in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
              snap.ANCHOR_ENV, snap.CONTEXT_ENV, state_hwm.RECOVERY_PUBKEY_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(n, raising=False)
    snap.reset_process_state_for_tests()
    (tmp_path / "data" / "nija" / "state").mkdir(parents=True, mode=0o700)
    (tmp_path / "data" / "nija" / "anchors").mkdir(mode=0o700)
    os.chmod(tmp_path / "data", 0o700)
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.CONTEXT_ENV, CTX)
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "data" / "nija" / "anchors"))
    yield tmp_path
    logging.disable(logging.NOTSET)


def _last_json(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_recovery_cli_round_trip_never_prints_key_material(env, monkeypatch, capsys):
    path = str(env / "data" / "nija" / "state" / "rl.json")
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":1}', LIMIT)
    state_hwm.backend().data.clear()  # the mark is lost
    key_file = env / "offline.key"
    assert state_hwm_recovery.main(["keygen", "--private-key-out", str(key_file)]) == 0
    out = _last_json(capsys)
    assert oct(os.stat(key_file).st_mode & 0o777) == "0o600"
    assert key_file.read_bytes().hex() not in json.dumps(out)
    with pytest.raises(OSError):
        state_hwm_recovery.main(["keygen", "--private-key-out", str(key_file)])  # never overwrites
    monkeypatch.setenv(out["env"], out["public_key"])
    assert state_hwm_recovery.main(["inspect", "--path", path]) == 0
    header = _last_json(capsys)
    assert header["seq"] == 1 and "n" not in header
    assert state_hwm_recovery.main(["sign", "--private-key", str(key_file), "--purpose", PURPOSE,
                                    "--context", header["context"], "--seq", "1",
                                    "--sha256", header["sha256"]]) == 0
    token = capsys.readouterr().out.strip()
    (env / "token").write_text(token)
    argv = ["apply", "--path", path, "--purpose", PURPOSE, "--schema", str(SCHEMA), "--context", CTX,
            "--max-bytes", str(LIMIT), "--token-file", str(env / "token")]
    assert state_hwm_recovery.main(argv) == 0
    assert _last_json(capsys) == {"result": "recovered", "purpose": PURPOSE, "seq": 1}
    assert state_hwm_recovery.main(argv) == 1
    assert _last_json(capsys) == {"result": "refused", "reason": "hwm_recovery_refused"}
    snap.reset_process_state_for_tests()
    assert snap.read_state(path, PURPOSE, SCHEMA, CTX, LIMIT).payload == b'{"n":1}'


def test_storage_preflight_reports_names_only(env, monkeypatch):
    marker = "pw-not-printed"
    monkeypatch.setenv("NIJA_STATE_HWM_REDIS_URL", "redis://" + ":".join(("user", marker)) + "@redis:6379/0")
    result = check_state_storage.check(str(env / "data"), write_probe=True)
    text = json.dumps(result)
    assert KEY not in text and marker not in text
    assert result["required"]["data_writable"] and result["required"]["write_probe"]
    assert result["required"]["state_private"] and result["required"]["anchors_private"]
    assert result["env"]["anchor_dir_under_data"]
    assert result["required"]["env:recovery_pubkey_valid"] is False  # not configured here
    assert result["ok"] is False
    os.chmod(env / "data" / "nija" / "state", 0o755)
    assert check_state_storage.check(str(env / "data"), write_probe=False)["required"]["state_private"] is False


def test_storage_preflight_mount_imports_and_redis_readonly(env, monkeypatch):
    mountinfo = env / "mountinfo"
    data = str(env / "data")
    mountinfo.write_text(
        "22 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n"
        f"97 22 8:17 / {data} rw,nosuid,nodev - ext4 /dev/sdb rw\n")
    mount = check_state_storage._mount(data, str(mountinfo))
    assert mount == {"mount_point": data, "fstype": "ext4", "read_only": False, "dedicated_mount": True}
    sub = check_state_storage._mount(data + "/nija/state", str(mountinfo))
    assert sub["dedicated_mount"] is False and sub["mount_point"] == data
    result = check_state_storage.check(data, write_probe=False)
    assert result["imports"]["cryptography"]["importable"] and result["imports"]["redis"]["importable"]
    assert result["required"]["state_present"] and result["required"]["anchors_present"]
    url = os.environ.get("NIJA_TEST_REDIS_URL", "").strip()
    if not url:
        pytest.skip("NIJA_TEST_REDIS_URL not set")
    monkeypatch.setenv("NIJA_STATE_HWM_REDIS_URL", url)
    rd = check_state_storage.redis_readonly()
    assert rd["ping"] is True and isinstance(rd["hwm_marks"], int) and rd["maxmemory_policy"]
    assert url not in json.dumps(rd)
    monkeypatch.setenv("NIJA_STATE_HWM_REDIS_URL", "redis://127.0.0.1:1/0")
    local = check_state_storage.redis_readonly()
    assert local["off_host"] is False and local["error"] == "ConnectionError"


def test_verify_mark_is_get_only_and_detects_missing_or_stale(env, monkeypatch):
    url = os.environ.get("NIJA_TEST_REDIS_URL", "").strip()
    if not url:
        pytest.skip("NIJA_TEST_REDIS_URL not set")
    import redis

    client = redis.Redis.from_url(url)
    client.flushdb()
    state_hwm.set_backend_for_tests(state_hwm.RedisBackend(url))
    monkeypatch.setenv(state_hwm.REDIS_URL_ENV, url)
    path = str(env / "data" / "nija" / "state" / "rl.json")
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":1}', LIMIT)
    before = {k: client.get(k) for k in client.keys("*")}
    [ok] = check_state_storage.verify_marks([path])
    assert ok == {"file": "rl.json", "purpose": PURPOSE, "disk_seq": 1, "mark_present": True, "mark_valid": True,
                  "mark_seq": 1, "matches_disk": True}
    assert {k: client.get(k) for k in client.keys("*")} == before  # nothing written
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":2}', LIMIT)
    key = state_hwm.record_key(PURPOSE, CTX)
    client.set(key, before[key.encode()])  # stale mark restored
    assert check_state_storage.verify_marks([path])[0]["matches_disk"] is False
    client.delete(key)
    assert check_state_storage.verify_marks([path])[0]["mark_present"] is False
    client.set(key, b"{}")
    assert check_state_storage.verify_marks([path])[0]["error"] == "hwm_invalid"
    assert KEY not in json.dumps(check_state_storage.verify_marks([path]))
