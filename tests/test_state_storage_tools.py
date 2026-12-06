"""Operator tools for the independent mark: recovery CLI round trip and the value-free storage preflight."""

from __future__ import annotations

import json
import logging
import os

import pytest

from bot import authenticated_snapshot as snap
from bot import state_hwm
from scripts import check_state_storage, state_checkpoint, state_hwm_recovery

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
    candidate = env / "candidate.json"
    checkpoint = env / "checkpoint.json"
    signer = env / "checkpoint.key"
    identity = ["--path", path, "--purpose", PURPOSE, "--schema", str(SCHEMA), "--context", CTX,
                "--max-bytes", str(LIMIT)]
    assert state_checkpoint.main(["capture", *identity]) == 0
    candidate.write_text(capsys.readouterr().out)
    assert state_checkpoint.main(["keygen", "--output", str(signer)]) == 0
    public = _last_json(capsys)["checkpoint_public_key"]
    assert state_checkpoint.main(["sign", "--first", "--private-key", str(signer), "--candidate", str(candidate),
                                  "--output", str(checkpoint)]) == 0
    digest = _last_json(capsys)["checkpoint_digest"]
    evidence = ["--checkpoint", str(checkpoint), "--checkpoint-public-key", public, "--checkpoint-digest", digest]
    assert state_checkpoint.main(["verify", *identity, *evidence]) == 0
    assert _last_json(capsys)["checkpoint_matches"]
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
    argv = ["apply", *identity, "--token-file", str(env / "token"), *evidence]
    pinned = state_checkpoint.read_evidence(checkpoint, public, digest)
    monkeypatch.setattr("bot.checkpoint_gate.expected_states",
                        lambda: [(path, PURPOSE, SCHEMA, CTX, LIMIT, pinned.verify(), pinned)])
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
    assert local["off_host"] is False and local["error"] == "redis_unreachable"


def _spec(path, purpose=PURPOSE, schema=SCHEMA, context=CTX):
    return f"{purpose}:{schema}:{LIMIT}:{path}:{context}"


def _split(path):
    raw = open(path, "rb").read()
    body = raw[len(snap.MAGIC):]
    end = body.index(b"\n")
    return json.loads(body[:end]), body[end + 1:]


def _join(path, header, payload):
    with open(path, "wb") as fh:
        fh.write(snap.MAGIC + json.dumps(header, sort_keys=True, separators=(",", ":")).encode() + b"\n" + payload)


def _sealed(env):
    path = str(env / "data" / "nija" / "state" / "rl.json")
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":1,"w":[0.25,0.75]}', LIMIT)
    return path


def test_verify_mark_valid_snapshot_authenticates_whole_envelope(env):
    [ok] = check_state_storage.verify_marks([_spec(_sealed(env))])
    assert ok == {"file": "rl.json", "purpose": PURPOSE, "envelope_valid": True, "disk_seq": 1,
                  "sealed_with_current_key": True, "anchor_configured": True, "anchor_present": True,
                  "anchor_seq": 1, "anchor_matches_disk": True, "mark_present": True, "mark_seq": 1,
                  "matches_disk": True}


@pytest.mark.parametrize("tamper, reason", [
    ("altered_payload", "digest_mismatch"),
    ("replaced_body_same_size", "digest_mismatch"),
    ("replaced_body_other_size", "size_mismatch"),
    ("zeroed_mac", "bad_signature"),
    ("header_seq_and_digest_forged", "bad_signature"),
    ("unknown_kid", "unknown_key"),
])
def test_verify_mark_rejects_tampered_envelope_even_when_mark_matches_header(env, tamper, reason):
    path = _sealed(env)
    header, payload = _split(path)
    if tamper == "altered_payload":
        payload = payload[:-2] + bytes([payload[-2] ^ 1]) + payload[-1:]
    elif tamper == "replaced_body_same_size":
        payload = b"x" * len(payload)
    elif tamper == "replaced_body_other_size":
        payload = b'{"n":1}'  # authentic header still claims the original size
    elif tamper == "zeroed_mac":
        header["mac"] = "0" * len(header["mac"])
    elif tamper == "header_seq_and_digest_forged":
        payload = b'{"n":9}'
        header.update(seq=1, size=len(payload), sha256=__import__("hashlib").sha256(payload).hexdigest())
    elif tamper == "unknown_kid":
        header["kid"] = "0" * 16
    _join(path, header, payload)
    [res] = check_state_storage.verify_marks([_spec(path)])
    assert res["error"] == reason and res["matches_disk"] is False and "mark_present" not in res


@pytest.mark.parametrize("field, value, reason", [
    ("schema", SCHEMA + 1, "schema_mismatch"), ("context", "account=other", "context_mismatch"),
    ("purpose", "meta_optimizer", "purpose_mismatch")])
def test_verify_mark_binds_expected_identity(env, field, value, reason):
    path = _sealed(env)
    kw = {"schema": SCHEMA, "context": CTX, "purpose": PURPOSE, field: value}
    [res] = check_state_storage.verify_marks([_spec(path, **kw)])
    assert res["error"] == reason and res["matches_disk"] is False


def test_verify_mark_stale_and_missing_marks(env):
    path = _sealed(env)
    store = state_hwm.backend()
    key = state_hwm.record_key(PURPOSE, CTX)
    old = store.get(key)
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":2}', LIMIT)
    assert store.cas(key, store.get(key), old)  # Redis restored from an older backup
    [stale] = check_state_storage.verify_marks([_spec(path)])
    assert stale["envelope_valid"] and stale["disk_seq"] == 2 and stale["mark_seq"] == 1
    assert stale["matches_disk"] is False
    store.data.clear()
    [missing] = check_state_storage.verify_marks([_spec(path)])
    assert missing["mark_present"] is False and missing["matches_disk"] is False
    out = check_state_storage.check(str(env / "data"), False, False, [_spec(path)])
    assert out["required"]["marks_valid_and_current"] is False and out["ok"] is False


def test_error_categories_never_include_messages():
    sample_url = "redis://" + ":".join(("operator", "x" * 12)) + "@db.internal:6379/0"
    import redis

    assert check_state_storage.error_category(redis.ConnectionError(sample_url)) == "redis_unreachable"
    assert check_state_storage.error_category(redis.AuthenticationError(sample_url)) == "redis_auth_failed"
    assert check_state_storage.error_category(redis.TimeoutError(sample_url)) == "timeout"
    assert check_state_storage.error_category(FileNotFoundError(sample_url)) == "state_missing"
    assert check_state_storage.error_category(RuntimeError(sample_url)) == "unexpected:RuntimeError"
    assert check_state_storage.error_category(snap.SnapshotError("bad_signature", sample_url)) == "bad_signature"


def test_persistence_and_eviction_requirements_are_strict():
    pc = check_state_storage.persistence_configured
    assert pc({"aof_enabled": True, "aof_last_write_ok": True})
    assert pc({"rdb_save_configured": True, "rdb_last_bgsave_ok": True})
    assert not pc({"rdb_last_bgsave_ok": True})  # a past save alone is not configured persistence
    assert not pc({"rdb_save_configured": None, "rdb_last_bgsave_ok": True})  # CONFIG disabled: unverifiable
    assert not pc({"aof_enabled": True, "aof_last_write_ok": False})


def _fs_state(root):
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            st = os.lstat(os.path.join(d, n))
            out[os.path.join(d, n)] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode)
    return out


@pytest.fixture
def real_redis(env, monkeypatch):
    url = os.environ.get("NIJA_TEST_REDIS_URL", "").strip()
    if not url:
        pytest.skip("NIJA_TEST_REDIS_URL not set")
    import redis

    client = redis.Redis.from_url(url)
    client.flushdb()
    saved = {k: client.config_get(k)[k] for k in ("save", "appendonly", "maxmemory-policy")}
    state_hwm.set_backend_for_tests(None)
    monkeypatch.setenv(state_hwm.BACKEND_ENV, "redis")
    monkeypatch.setenv(state_hwm.REDIS_URL_ENV, url)
    yield client
    for k, v in saved.items():
        client.config_set(k, v)
    state_hwm.set_backend_for_tests(None)


def _redis_state(client):
    return (client.info("persistence")["rdb_changes_since_last_save"],
            {k: (client.get(k), client.ttl(k)) for k in client.scan_iter("*")})


def test_readonly_diagnostic_makes_zero_redis_and_filesystem_writes(env, real_redis, capsys):
    path = _sealed(env)
    snap.write_state(path, PURPOSE, SCHEMA, CTX, b'{"n":2}', LIMIT)
    real_redis.config_set("save", "3600 1")
    real_redis.config_set("maxmemory-policy", "noeviction")
    redis_before, fs_before = _redis_state(real_redis), _fs_state(env)
    calls_before = {k: v["calls"] for k, v in real_redis.info("commandstats").items()}
    rc = check_state_storage.main(["--data", str(env / "data"), "--redis-readonly", "--verify-mark", _spec(path)])
    out = _last_json(capsys)
    calls_after = {k: v["calls"] for k, v in real_redis.info("commandstats").items()}
    assert _redis_state(real_redis) == redis_before and _fs_state(env) == fs_before
    used = {k for k in calls_after if calls_after[k] != calls_before.get(k)} - {"cmdstat_info"}
    assert used <= {"cmdstat_ping", "cmdstat_config|get", "cmdstat_scan", "cmdstat_get", "cmdstat_client|setinfo",
                    "cmdstat_hello", "cmdstat_select", "cmdstat_auth"}, used  # connection setup and reads only
    [mark] = out["marks"]
    assert mark["envelope_valid"] and mark["matches_disk"] and mark["disk_seq"] == 2
    req = out["required"]
    assert req["redis_ping"] and req["redis_noeviction"] and req["redis_persistence_configured"]
    assert req["marks_valid_and_current"]
    assert "s3cr3t" not in json.dumps(out) and os.environ["NIJA_TEST_REDIS_URL"] not in json.dumps(out)
    assert rc == 2  # unrelated production env requirements are absent in the test environment


@pytest.mark.parametrize("policy", ["volatile-lru", "volatile-ttl", "allkeys-lru"])
def test_volatile_eviction_policies_are_refused(env, real_redis, policy):
    real_redis.config_set("maxmemory-policy", policy)
    out = check_state_storage.check(str(env / "data"), False, True)
    assert out["redis"]["maxmemory_policy"] == policy and out["required"]["redis_noeviction"] is False


def test_redis_persistence_must_be_configured(env, real_redis):
    real_redis.config_set("appendonly", "no")
    real_redis.config_set("save", "")
    out = check_state_storage.check(str(env / "data"), False, True)
    assert out["redis"]["rdb_save_configured"] is False
    assert out["required"]["redis_persistence_configured"] is False
    real_redis.config_set("appendonly", "yes")
    assert check_state_storage.check(str(env / "data"), False, True)["required"]["redis_persistence_configured"]
