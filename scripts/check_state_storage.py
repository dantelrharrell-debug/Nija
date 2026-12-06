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
  * with ``--verify-mark PURPOSE:SCHEMA:MAX_BYTES:PATH[:CONTEXT]``: ``authenticated_snapshot.verify_readonly``
    authenticates the whole envelope (header MAC, purpose, schema, context, sequence, size, payload digest),
    then requires the local anchor and the independent mark (one GET) to equal it. No lock file, anchor
    append, mark write or process-state change; no values, URL or credentials printed; errors are categories.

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


def error_category(exc: BaseException) -> str:
    """Stable, value-free failure category; exception messages (which can embed URLs) are never reported."""
    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason.replace("_", "").isalnum():
        return reason
    name = type(exc).__name__
    for cls in type(exc).__mro__:
        if cls.__name__ in _ERROR_CATEGORIES:
            return _ERROR_CATEGORIES[cls.__name__]
    return f"unexpected:{name}"


_ERROR_CATEGORIES = {
    "AuthenticationError": "redis_auth_failed", "AuthorizationError": "redis_not_authorized",
    "NoPermissionError": "redis_not_authorized", "TimeoutError": "timeout",
    "ConnectionError": "redis_unreachable", "ResponseError": "redis_command_refused",
    "ModuleNotFoundError": "dependency_missing", "ImportError": "dependency_missing",
    "FileNotFoundError": "state_missing", "PermissionError": "permission_denied",
    "IsADirectoryError": "not_a_file", "ValueError": "invalid_argument", "OSError": "os_error",
}


def redis_readonly() -> dict:
    """Read-only Redis evidence: PING, INFO, CONFIG GET save and a SCAN count of mark keys. No values or URL."""
    url = (os.environ.get("NIJA_STATE_HWM_REDIS_URL") or os.environ.get("REDIS_URL") or "").strip()
    out: dict = {"url_set": bool(url)}
    if not url:
        return out
    try:
        parts = urlsplit(url)
        out["tls"] = parts.scheme == "rediss"
        out["unix_socket"] = parts.scheme == "unix"
        out["off_host"] = not out["unix_socket"] and not _is_local_host(parts.hostname or "")
    except ValueError:
        out["error"] = "redis_url_invalid"
        return out
    try:
        import redis

        client = redis.Redis.from_url(url, socket_timeout=3, socket_connect_timeout=3, retry_on_timeout=False)
        out["ping"] = bool(client.ping())
        server, persistence, memory = client.info("server"), client.info("persistence"), client.info("memory")
        out["redis_version"] = server.get("redis_version")
        out["aof_enabled"] = bool(persistence.get("aof_enabled"))
        out["aof_last_write_ok"] = persistence.get("aof_last_write_status") == "ok"
        out["rdb_last_bgsave_ok"] = persistence.get("rdb_last_bgsave_status") == "ok"
        out["rdb_changes_since_last_save"] = persistence.get("rdb_changes_since_last_save")
        try:
            out["rdb_save_configured"] = bool(str(client.config_get("save").get("save", "")).strip())
        except redis.ResponseError:
            out["rdb_save_configured"] = None  # CONFIG is disabled (managed Redis): not verifiable
        out["maxmemory_policy"] = memory.get("maxmemory_policy")
        out["hwm_marks"] = sum(1 for _ in client.scan_iter(match="nija:state-hwm:v1:*", count=200))
    except Exception as exc:
        out["error"] = error_category(exc)
    return out


def persistence_configured(rd: dict) -> bool:
    """AOF enabled with a healthy last write, or an RDB save schedule configured with a healthy last save."""
    return bool((rd.get("aof_enabled") and rd.get("aof_last_write_ok"))
                or (rd.get("rdb_save_configured") is True and rd.get("rdb_last_bgsave_ok")))


def _snapshot_module():
    """Import ``bot.authenticated_snapshot`` without executing ``bot/__init__`` (its runtime hooks)."""
    import types

    if "bot" not in sys.modules:
        pkg = types.ModuleType("bot")
        pkg.__path__ = [os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot")]
        sys.modules["bot"] = pkg
    return importlib.import_module("bot.authenticated_snapshot")


def parse_mark_spec(spec: str) -> tuple:
    """``PURPOSE:SCHEMA:MAX_BYTES:PATH[:CONTEXT]``; CONTEXT defaults to NIJA_STATE_CONTEXT."""
    parts = spec.split(":", 4)
    if len(parts) < 4:
        raise ValueError("expected PURPOSE:SCHEMA:MAX_BYTES:PATH[:CONTEXT]")
    context = parts[4] if len(parts) == 5 else os.environ.get("NIJA_STATE_CONTEXT", "").strip()
    return parts[0], int(parts[1]), int(parts[2]), parts[3], context


def verify_marks(specs) -> list:
    """Authenticate each whole snapshot envelope, then compare the anchor and the mark (no writes)."""
    results = []
    for spec in specs:
        item: dict = {}
        try:
            purpose, schema, max_bytes, path, context = parse_mark_spec(spec)
            item.update(file=os.path.basename(path), purpose=purpose)
            item.update(_snapshot_module().verify_readonly(path, purpose, schema, context, max_bytes))
        except Exception as exc:
            item["error"] = error_category(exc)
            item["matches_disk"] = False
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
        req["redis_persistence_configured"] = persistence_configured(rd)
        req["redis_noeviction"] = rd.get("maxmemory_policy") == "noeviction"
    if mark_paths:
        marks = verify_marks(mark_paths)
        out["marks"] = marks
        req["marks_valid_and_current"] = all(m.get("matches_disk") is True and m.get("anchor_matches_disk", True)
                                             for m in marks)
    out["required"] = req
    out["ok"] = all(req.values())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="value-free protected-state storage preflight")
    ap.add_argument("--data", default="/data")
    ap.add_argument("--write-probe", action="store_true")
    ap.add_argument("--redis-readonly", action="store_true", help="PING/INFO/SCAN the configured Redis")
    ap.add_argument("--verify-mark", action="append", default=[], metavar="PURPOSE:SCHEMA:MAX_BYTES:PATH[:CONTEXT]",
                    help="read-only: authenticate the whole envelope, then require the anchor and mark to match it")
    args = ap.parse_args(argv)
    result = check(args.data, args.write_probe, args.redis_readonly, args.verify_mark)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
