"""Value-free preflight for protected learning state on Render (run as the service user, ``python -S`` ok).

Reports, without printing any secret value, whether:
  * the process is non-root and which ``sys.path`` entries are site-packages (``-S`` drops them);
  * ``/data`` (or ``--data``) exists, its owner/mode, and whether the service user can create
    ``/data/nija/state`` and ``/data/nija/anchors`` (``--write-probe`` creates and removes a probe file);
  * the protected-state settings are present (names only) and the recovery public key decodes;
  * ``redis`` and ``cryptography`` are importable from the current ``sys.path``.

Exit 0 when every required check passes, 2 otherwise. Changes nothing unless ``--write-probe``.
To check the private bootstrap, run this the same way the bootstrap starts Python; the script does not
read ``/etc/secrets``.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import stat
import sys

REQUIRED_ENV = ("NIJA_STATE_CONTEXT", "NIJA_STATE_ANCHOR_DIR")


def _mode(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"uid": st.st_uid, "gid": st.st_gid, "mode": oct(stat.S_IMODE(st.st_mode)),
            "writable": os.access(path, os.W_OK | os.X_OK)}


def check(data: str, write_probe: bool) -> dict:
    out: dict = {"uid": os.getuid(), "gid": os.getgid(), "no_site_flag": bool(sys.flags.no_site),
                 "site_packages_on_path": [p for p in sys.path if p.endswith(("site-packages", "dist-packages"))]}
    req: dict = {"non_root": os.getuid() != 0}
    out["data"] = _mode(data)
    req["data_writable"] = bool(out["data"] and out["data"]["writable"])
    nija = os.path.join(data, "nija")
    for sub in ("state", "anchors"):
        d = os.path.join(nija, sub)
        info = _mode(d)
        out[sub] = info
        if info is not None:
            req[f"{sub}_private"] = info["uid"] == os.getuid() and info["mode"] in ("0o700",)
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
    mods = {m: importlib.util.find_spec(m) is not None for m in ("redis", "cryptography")}
    out["importable"] = mods
    req.update({f"import:{k}": v for k, v in mods.items()})
    out["required"] = req
    out["ok"] = all(req.values())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="value-free protected-state storage preflight")
    ap.add_argument("--data", default="/data")
    ap.add_argument("--write-probe", action="store_true")
    args = ap.parse_args(argv)
    result = check(args.data, args.write_probe)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
