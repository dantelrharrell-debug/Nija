"""Value-free preflight for protected learning state on Render (run as the service user, ``python -S`` ok).

Reports, without printing any secret value, whether:
  * the process is non-root and which ``sys.path`` entries are site-packages (``-S`` drops them);
  * ``/data`` (or ``--data``) is a real mount (``/proc/self/mountinfo``: mount point, filesystem, rw/ro),
    its owner/mode, and whether the service user can create ``/data/nija/state`` and ``/data/nija/anchors``
    (``--write-probe`` creates them and removes a probe file);
  * the required directories exist, are owned by the service user and are mode 0700;
  * the protected-state settings are present (names only) and the recovery public key decodes;
  * ``redis`` and ``cryptography`` actually import from the current ``sys.path`` (versions reported);
  * with ``--redis-readonly``: the configured Redis answers PING, is not on this host, reports its
    persistence and ``maxmemory-policy``, and how many ``nija:state-hwm:v1:*`` marks exist (PING, INFO, SCAN);
  * with ``--verify-mark SNAPSHOT``: one GET per snapshot; the mark exists, its MAC verifies with the configured
    key, and its sequence and digest equal the on-disk header. No writes, no values, URL or credentials printed.

Exit 0 when every required check passes, 2 otherwise. Changes nothing unless ``--write-probe``.
To check the private bootstrap, run this the same way the bootstrap starts Python; the script does not
read ``/etc/secrets``.
"""
from __future__ import annotations

import argparse
import base64
import importlib
import ipaddress
import json
import os
import socket
import stat
import sys
from urllib.parse import urlsplit

REQUIRED_ENV = ("NIJA_STATE_CONTEXT", "NIJA_STATE_ANCHOR_DIR")


def _mode(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"uid": st.st_uid, "gid": st.st_gid, "mode": oct(stat.S_IMODE(st.st_mode)),
            "writable": os.access(path, os.W_OK | os.X_OK)}


def _mount(path: str, mountinfo: str = "/proc/self/mountinfo"):
    """Longest mount point containing ``path`` with its filesystem type and rw/ro flag (Linux)."""
    real = os.path.realpath(path)
    best = None
    try:
        with open(mountinfo, encoding="utf-8") as fh:
            for line in fh:
                left, _, right = line.partition(" - ")
                fields, tail = left.split(), right.split()
                if len(fields) < 6 or not tail:
                    continue
                point = fields[4].replace("\\040", " ")
                if real == point or real.startswith(point.rstrip("/") + "/"):
                    if best is None or len(point) > len(best["mount_point"]):
                        best = {"mount_point": point, "fstype": tail[0],
                                "read_only": "ro" in fields[5].split(",")}
    except OSError:
        return None
    if best is not None:
        best["dedicated_mount"] = best["mount_point"] == real
    return best


def _import(name: str):
    try:
        module = importlib.import_module(name)
    except Exception as exc:  # report the failure class only
        return {"importable": False, "error": type(exc).__name__}
    return {"importable": True, "version": str(getattr(module, "__version__", "unknown"))}


def _is_local_host(host: str) -> bool:
    if not host or host == "localhost":
        return True
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    return any(ipaddress.ip_address(a.split("%")[0]).is_loopback for a in addrs)


def redis_readonly() -> dict:
    """Read-only Redis evidence: PING, INFO and a SCAN count of mark keys. Never prints the URL or values."""
    url = (os.environ.get("NIJA_STATE_HWM_REDIS_URL") or os.environ.get("REDIS_URL") or "").strip()
    out: dict = {"url_set": bool(url)}
    if not url:
        return out
    parts = urlsplit(url)
    out["tls"] = parts.scheme == "rediss"
    out["unix_socket"] = parts.scheme == "unix"
    out["off_host"] = not out["unix_socket"] and not _is_local_host(parts.hostname or "")
    try:
        import redis

        client = redis.Redis.from_url(url, socket_timeout=3, socket_connect_timeout=3, retry_on_timeout=False)
        out["ping"] = bool(client.ping())
        server, persistence, memory = client.info("server"), client.info("persistence"), client.info("memory")
        out["redis_version"] = server.get("redis_version")
        out["aof_enabled"] = bool(persistence.get("aof_enabled"))
        out["rdb_last_bgsave_ok"] = persistence.get("rdb_last_bgsave_status") == "ok"
        out["rdb_changes_since_last_save"] = persistence.get("rdb_changes_since_last_save")
        out["maxmemory_policy"] = memory.get("maxmemory_policy")
        out["hwm_marks"] = sum(1 for _ in client.scan_iter(match="nija:state-hwm:v1:*", count=200))
    except Exception as exc:
        out["error"] = type(exc).__name__
    return out


def _load_state_hwm():
    """Load bot/state_hwm.py by path (stdlib only) so the ``bot`` package and its runtime hooks never import."""
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot", "state_hwm.py")
    spec = importlib.util.spec_from_file_location("nija_state_hwm_readonly", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _accepted_keys() -> dict:
    import hashlib

    keys = {}
    for env, file_env in (("NIJA_STATE_HMAC_KEY", "NIJA_STATE_HMAC_KEY_FILE"),
                          ("NIJA_STATE_HMAC_KEY_PREVIOUS", "NIJA_STATE_HMAC_KEY_PREVIOUS_FILE")):
        raw = None
        if os.environ.get(file_env):
            with open(os.environ[file_env], "rb") as fh:
                raw = fh.read().rstrip(b"\n")
        elif os.environ.get(env):
            raw = os.environ[env].encode("utf-8")
        if raw:
            keys[hashlib.sha256(b"NIJA-KID\0" + raw).hexdigest()[:16]] = raw
    return keys


def verify_marks(paths) -> list:
    """GET-only check that each snapshot's independent mark exists, verifies, and equals the on-disk header."""
    results = []
    try:
        hwm = _load_state_hwm()
        accepted = _accepted_keys()
        url = (os.environ.get(hwm.REDIS_URL_ENV) or os.environ.get(hwm.FALLBACK_REDIS_URL_ENV) or "").strip()
        store = hwm.RedisBackend(url) if url else None
    except Exception as exc:
        return [{"error": type(exc).__name__}]
    for path in paths:
        item = {"file": os.path.basename(path)}
        try:
            with open(path, "rb") as fh:
                head = fh.read(4096)
            if not head.startswith(b"NIJASNAP1\n"):
                raise ValueError("not_sealed")
            header = json.loads(head.split(b"\n", 2)[1])
            item.update(purpose=header["purpose"], disk_seq=header["seq"])
            if store is None or not accepted:
                raise ValueError("redis_url_or_key_missing")
            mark = hwm.load(store, header["purpose"], header["context"], accepted)
            item["mark_present"] = mark is not None
            if mark is not None:
                item["mark_valid"] = True
                item["mark_seq"] = mark.seq
                item["matches_disk"] = mark.seq == header["seq"] and mark.sha256 == header["sha256"]
        except Exception as exc:
            item["error"] = getattr(exc, "reason", None) or type(exc).__name__
        results.append(item)
    return results


def check(data: str, write_probe: bool, with_redis: bool = False, mark_paths=()) -> dict:
    out: dict = {"uid": os.getuid(), "gid": os.getgid(), "no_site_flag": bool(sys.flags.no_site),
                 "site_packages_on_path": [p for p in sys.path if p.endswith(("site-packages", "dist-packages"))]}
    req: dict = {"non_root": os.getuid() != 0}
    out["data"] = _mode(data)
    req["data_writable"] = bool(out["data"] and out["data"]["writable"])
    out["mount"] = _mount(data)
    req["data_is_writable_mount"] = bool(out["mount"] and out["mount"]["dedicated_mount"]
                                         and not out["mount"]["read_only"])
    nija = os.path.join(data, "nija")
    if write_probe and req["data_writable"]:
        try:
            for sub in ("state", "anchors"):
                os.makedirs(os.path.join(nija, sub), mode=0o700, exist_ok=True)
            probe = os.path.join(nija, "state", ".preflight-probe")
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            os.unlink(probe)
            req["write_probe"] = True
        except OSError as exc:
            out["write_probe_error"] = type(exc).__name__
            req["write_probe"] = False
    for sub in ("state", "anchors"):
        info = _mode(os.path.join(nija, sub))
        out[sub] = info
        req[f"{sub}_present"] = info is not None
        req[f"{sub}_private"] = bool(info) and info["uid"] == os.getuid() and info["mode"] == "0o700"
    env = {name: bool(os.environ.get(name, "").strip()) for name in REQUIRED_ENV}
    env["NIJA_STATE_HMAC_KEY_or_FILE"] = bool(os.environ.get("NIJA_STATE_HMAC_KEY") or
                                              os.environ.get("NIJA_STATE_HMAC_KEY_FILE"))
    env["NIJA_STATE_HWM_BACKEND=redis"] = os.environ.get("NIJA_STATE_HWM_BACKEND", "").strip().lower() == "redis"
    env["redis_url_set"] = bool(os.environ.get("NIJA_STATE_HWM_REDIS_URL") or os.environ.get("REDIS_URL"))
    anchor = os.environ.get("NIJA_STATE_ANCHOR_DIR", "")
    env["anchor_dir_under_data"] = bool(anchor) and os.path.realpath(anchor).startswith(os.path.realpath(data) + os.sep)
    pub = os.environ.get("NIJA_STATE_HWM_RECOVERY_PUBKEY", "").strip()
    try:
        env["recovery_pubkey_valid"] = len(base64.urlsafe_b64decode(pub + "=" * (-len(pub) % 4))) == 32 if pub else False
    except ValueError:
        env["recovery_pubkey_valid"] = False
    out["env"] = env
    req.update({f"env:{k}": v for k, v in env.items()})
    mods = {m: _import(m) for m in ("redis", "cryptography")}
    out["imports"] = mods
    req.update({f"import:{k}": v["importable"] for k, v in mods.items()})
    if with_redis:
        rd = redis_readonly()
        out["redis"] = rd
        req["redis_ping"] = bool(rd.get("ping"))
        req["redis_off_host"] = bool(rd.get("off_host"))
        req["redis_persistence"] = bool(rd.get("aof_enabled") or rd.get("rdb_last_bgsave_ok"))
        req["redis_noeviction"] = rd.get("maxmemory_policy") in ("noeviction", "volatile-lru", "volatile-lfu",
                                                                  "volatile-random", "volatile-ttl")
    if mark_paths:
        marks = verify_marks(mark_paths)
        out["marks"] = marks
        req["marks_valid_and_current"] = all(m.get("matches_disk") is True for m in marks)
    out["required"] = req
    out["ok"] = all(req.values())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="value-free protected-state storage preflight")
    ap.add_argument("--data", default="/data")
    ap.add_argument("--write-probe", action="store_true")
    ap.add_argument("--redis-readonly", action="store_true", help="PING/INFO/SCAN the configured Redis")
    ap.add_argument("--verify-mark", action="append", default=[], metavar="SNAPSHOT",
                    help="GET-only: the snapshot's mark exists, verifies with the configured key and matches disk")
    args = ap.parse_args(argv)
    result = check(args.data, args.write_probe, args.redis_readonly, args.verify_mark)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
