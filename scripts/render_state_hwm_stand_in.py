"""Render stand-in for /data snapshots plus the Redis high-water mark (python -S, non-root, read-only root fs).

State and anchors share the single /data disk, as on Render. Each step runs in a fresh interpreter started by
multiprocessing's spawn method, which re-applies the parent's -S flag; no command line or code string is executed.
"""
import glob, hashlib, json, multiprocessing, os, shutil, sys, tempfile, time
from pathlib import Path
from unittest.mock import patch

SITE = glob.glob("/usr/local/lib/python3.11/site-packages")[0]
sys.path.insert(0, SITE); sys.path.insert(0, "/src")
import redis  # noqa: E402

DATA = "/data"; STATE = DATA + "/nija/state"; ANCH = DATA + "/nija/anchors"
BASE_CONTEXT = "account=render-sim"
P = STATE + "/live_rl.json"; PUR, SCH, MAX, CTX = "live_rl", 2, 32 << 20, BASE_CONTEXT + "|strategies=4"
res = []


def _child(conn, op, arg):
    try:
        from bot import authenticated_snapshot as s
        if op == "probe":
            out = "ok"
        elif op == "write":
            out = str(s.write_state(P, PUR, SCH, CTX, arg, MAX))
        elif op == "recover":
            from bot import checkpoint_gate
            checkpoint_gate.PROTECTED_ROOT = Path(os.environ["STANDIN_POLICY_ROOT"])
            token, checkpoint = arg
            out = str(s.recover_hwm(P, PUR, SCH, CTX, MAX, token, checkpoint=checkpoint).seq)
        elif op == "sign":
            from bot import state_hwm
            out = state_hwm.sign_recovery(arg[0], PUR, CTX, arg[1], arg[2], ttl=300)
        elif op == "loop":
            while True:
                s.write_state(P, PUR, SCH, CTX, arg, MAX)
        else:
            loaded = s.read_state(P, PUR, SCH, CTX, MAX, allow_anchor_bootstrap=bool(arg))
            out = loaded.payload.decode() + " " + str(loaded.seq)
        conn.send((0, out))
    except Exception as exc:  # report the refusal reason to the parent
        conn.send((1, str(exc)))


def run(op, arg=None, timeout=30, **env):
    saved = dict(os.environ)
    for k in [k for k in os.environ if k.startswith("NIJA_STATE")]:
        del os.environ[k]
    os.environ.update(BASE); os.environ.update(env)
    try:
        rx, tx = CTX_MP.Pipe(duplex=False)
        pr = CTX_MP.Process(target=_child, args=(tx, op, arg))
        t0 = time.monotonic(); pr.start()
    finally:
        os.environ.clear(); os.environ.update(saved)
    tx.close()
    if op == "loop":
        return pr
    pr.join(timeout)
    if pr.is_alive():
        pr.kill(); pr.join()
        return 1, "timeout", time.monotonic() - t0
    c, o = rx.recv() if rx.poll() else (pr.exitcode or 1, "")
    return c, o, time.monotonic() - t0


def check(name, ok, detail=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))


BACKUPS = tempfile.mkdtemp(prefix="nija-standin-backups-")  # private 0700 directory, not a fixed /tmp path


def snapshot(tag):
    shutil.rmtree(os.path.join(BACKUPS, tag), ignore_errors=True)
    shutil.copytree(DATA + "/nija", os.path.join(BACKUPS, tag), symlinks=True)


def restore(tag):
    shutil.rmtree(DATA + "/nija")
    shutil.copytree(os.path.join(BACKUPS, tag), DATA + "/nija", symlinks=True)


def disk_header():
    with open(P, "rb") as fh:
        header = json.loads(fh.read().split(b"\n", 2)[1])
    return header["seq"], header["sha256"]


def keypair():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
    import base64
    k = Ed25519PrivateKey.generate()
    pub = base64.urlsafe_b64encode(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).rstrip(b"=").decode()
    return k.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()), pub


def make_checkpoint(private, public, seq, digest, previous=None):
    from bot import state_checkpoint, state_hwm

    candidate = state_checkpoint.Checkpoint.for_snapshot(PUR, SCH, CTX, seq, digest)
    record = state_checkpoint.sign(candidate, private, previous)
    return state_checkpoint.CheckpointEvidence(record, state_hwm._b64d(public), hashlib.sha256(record).hexdigest())


def publish_standin_index(checkpoint, signer, witness):
    """Provision the disposable control-plane inventory outside the disk under rehearsal."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from bot import authenticated_snapshot as snap, checkpoint_custody as custody
    from bot import checkpoint_gate, state_checkpoint, state_hwm

    rows = {}
    for purpose, (filename, schema, limit) in checkpoint_gate.SLOTS.items():
        path = os.path.join(STATE, filename)
        context = CTX if purpose == PUR else BASE_CONTEXT
        record = checkpoint.record
        if purpose != PUR:
            snap.write_state(path, purpose, schema, context, b"{}", limit)
            identity = snap.verify_readonly(path, purpose, schema, context, limit, export_checkpoint=True)["checkpoint"]
            record = state_checkpoint.sign(identity, signer)
        rows[purpose] = {"context": context, "record": record.decode(),
                         "record_sha256": hashlib.sha256(record).hexdigest()}
    now = int(time.time())
    policy = {"version": 1, "service": checkpoint_gate.SERVICE, "release": BASE["RENDER_GIT_COMMIT"],
              "issued_at": now, "expires_at": now + 3600, "public_key": checkpoint.public_key.hex(),
              "slots": rows}
    raw = json.dumps(policy).encode()
    path = Path(BACKUPS, checkpoint_gate.POLICY_NAME)
    path.write_bytes(raw)
    policy_sha = hashlib.sha256(raw).hexdigest()
    witness_key = Ed25519PrivateKey.from_private_bytes(witness)
    statement = {
        "version": 1, "service": checkpoint_gate.SERVICE, "release": policy["release"],
        "issued_at": now, "expires_at": policy["expires_at"], "image_sha256": "2" * 64,
        "generation": 1, "previous_sha256": None, "policy_sha256": policy_sha,
        "evidence_sha256": "1" * 64,
        "recovery_public_key": state_hwm._b64d(BASE[state_hwm.RECOVERY_PUBKEY_ENV]).hex(),
    }
    record = custody.canonical({"statement": statement, "signatures": {
        "checkpoint": Ed25519PrivateKey.from_private_bytes(signer).sign(
            custody.signing_bytes("checkpoint", statement)).hex(),
        "witness": witness_key.sign(custody.signing_bytes("witness", statement)).hex(),
    }})
    Path(BACKUPS, checkpoint_gate.CUSTODY_NAME).write_bytes(record)
    BASE.update({
        "STANDIN_POLICY_ROOT": BACKUPS, checkpoint_gate.CHECKPOINT_KEY_ENV: checkpoint.public_key.hex(),
        checkpoint_gate.WITNESS_KEY_ENV: witness_key.public_key().public_bytes_raw().hex(),
        checkpoint_gate.CUSTODY_SHA_ENV: hashlib.sha256(record).hexdigest(),
        checkpoint_gate.IMAGE_ENV: statement["image_sha256"], checkpoint_gate.POLICY_SHA_ENV: policy_sha,
    })


def main():
    global BASE, CTX_MP
    url = os.environ["NIJA_STATE_HWM_REDIS_URL"]
    BASE = {"NIJA_STATE_INTEGRITY_MODE": "protected", "NIJA_STATE_ANCHOR_DIR": ANCH, "NIJA_STATE_CONTEXT": BASE_CONTEXT,
            "NIJA_STATE_HMAC_KEY": os.urandom(32).hex(), "NIJA_STATE_HWM_BACKEND": "redis",
            "NIJA_STATE_HWM_REDIS_URL": url, "ALLOW_NEW_ORDERS": "false"}
    from bot import checkpoint_gate
    BASE.update(RENDER_SERVICE_ID=checkpoint_gate.SERVICE, RENDER_GIT_COMMIT="a" * 40)
    CTX_MP = multiprocessing.get_context("spawn")
    recovery_private, BASE["NIJA_STATE_HWM_RECOVERY_PUBKEY"] = keypair()
    other_private, _ = keypair()
    checkpoint_private, checkpoint_public = keypair()
    witness_private, _ = keypair()
    r = redis.Redis.from_url(url); r.flushdb()
    st = os.stat(DATA)
    check("uid is non-root", os.getuid() != 0, f"uid={os.getuid()} gid={os.getgid()}")
    check("root filesystem read-only", not os.access("/app", os.W_OK) and not os.access("/usr", os.W_OK))
    check("/data writable by service user", os.access(DATA, os.W_OK), f"/data owner={st.st_uid}:{st.st_gid} mode={oct(st.st_mode & 0o7777)}")
    os.makedirs(STATE, mode=0o700, exist_ok=True); os.makedirs(ANCH, mode=0o700, exist_ok=True)
    check("bootstrap of python -S path imports bot + redis", run("probe")[1] == "ok")

    c, o, _ = run("write", b'{"v":1}')
    check("first write seq1 establishes the mark", c == 0 and o == "1", o)
    snapshot("seq1")
    c, o, _ = run("write", b'{"v":2}')
    check("write seq2", c == 0 and o == "2", o)
    c, o, _ = run("read")
    check("restart: fresh process reads seq2", c == 0 and o.startswith('{"v":2}'), o)
    mode = {p: oct(os.stat(p).st_mode & 0o777) for p in (STATE, ANCH, P)}
    check("state/anchor paths are not group/world accessible", all(m in ("0o700", "0o600") for m in mode.values()), str(mode))

    restore("seq1")
    c, o, _ = run("read")
    check("whole-/data rollback (state+anchor) refused on read", c != 0 and o.startswith("hwm_rollback"), o)
    c, o, _ = run("write", b'{"v":"overwrite"}')
    check("whole-/data rollback refused on write", c != 0 and o.startswith("hwm_rollback"), o)
    restore_ok = True

    # restore the current disk by writing nothing: put back seq2 image from a fresh snapshot of Redis-consistent state
    r.flushdb(); shutil.rmtree(DATA + "/nija"); os.makedirs(STATE, mode=0o700); os.makedirs(ANCH, mode=0o700)
    c, o, _ = run("write", b'{"v":10}')
    check("clean re-initialisation after wipe", c == 0 and o == "1", o)

    key = r.keys("nija:state-hwm:v1:*")
    check("one Redis record, context hashed (no account label in key)", len(key) == 1 and b"render-sim" not in key[0], key[0].decode() if key else "")
    good = r.get(key[0])
    r.set(key[0], good.replace(b'"seq":1', b'"seq":7'))
    c, o, _ = run("read")
    check("unauthorized Redis write (no key) refused", c != 0 and o.startswith("hwm_invalid"), o)
    r.set(key[0], b"{}")
    c, o, _ = run("write", b'{"v":11}')
    check("garbage Redis record refuses writes", c != 0 and o.startswith("hwm_invalid"), o)
    r.set(key[0], good)

    r.delete(key[0])
    c, o, _ = run("read")
    check("Redis key deleted: read refused", c != 0 and o.startswith("hwm_missing"), o)
    c, o, _ = run("write", b'{"v":11}')
    check("Redis key deleted: write refused (no silent re-creation)", c != 0 and o.startswith("hwm_missing"), o)
    c, o, _ = run("read", True)
    check("anchor bootstrap flag cannot re-create the mark", c != 0 and o.startswith("hwm_missing") and not r.keys("nija:state-hwm:v1:*"), o)
    seq, sha = disk_header()
    checkpoint = make_checkpoint(checkpoint_private, checkpoint_public, seq, sha)
    with patch.dict(os.environ, BASE):
        publish_standin_index(checkpoint, checkpoint_private, witness_private)
    c, bad, _ = run("sign", (other_private, seq, sha))
    c, o, _ = run("recover", (bad, checkpoint))
    check("recovery signed by an unknown key refused", c != 0 and o.startswith("hwm_recovery_refused"), o)
    c, stale, _ = run("sign", (recovery_private, seq + 1, sha))
    c, o, _ = run("recover", (stale, checkpoint))
    check("recovery for other state refused", c != 0 and o.startswith("hwm_recovery_refused"), o)
    c, token, _ = run("sign", (recovery_private, seq, sha))
    c, o, _ = run("recover", (token, checkpoint))
    check("offline-signed recovery re-creates the exact mark", c == 0 and o == str(seq), o)
    c, o, _ = run("recover", (token, checkpoint))
    check("recovery token cannot overwrite an existing mark", c != 0 and o.startswith("hwm_recovery_refused"), o)
    c, o, _ = run("read")
    check("read after recovery", c == 0 and o.endswith(" %d" % seq), o)

    snapshot("pre-flush")
    c, o, _ = run("write", b'{"v":13}')
    snapshot("latest")
    latest_seq, latest_sha = disk_header()
    checkpoint = make_checkpoint(checkpoint_private, checkpoint_public, latest_seq, latest_sha, checkpoint)
    with patch.dict(os.environ, BASE):
        publish_standin_index(checkpoint, checkpoint_private, witness_private)
    restore("pre-flush"); r.flushdb()
    c, o, _ = run("read")
    check("combined /data rollback + Redis flush: read refused", c != 0 and o.startswith("hwm_missing"), o)
    c, o, _ = run("write", b'{"v":14}')
    check("combined /data rollback + Redis flush: write refused", c != 0 and o.startswith("hwm_missing"), o)
    c, token, _ = run("sign", (recovery_private, latest_seq, latest_sha))
    c, o, _ = run("recover", (token, checkpoint))
    check("independent checkpoint rejects the rolled-back disk", c != 0 and o.startswith("checkpoint_mismatch"), o)
    restore("latest")
    c, o, _ = run("recover", (token, checkpoint))
    check("latest independently attested state can be recovered", c == 0 and o == str(latest_seq), o)
    for value in ("", "off"):
        c, o, _ = run("read", NIJA_STATE_HWM_BACKEND=value)
        check(f"protected mode with NIJA_STATE_HWM_BACKEND={value!r} refused", c != 0 and o.startswith("hwm_required"), o)

    before = open(P, "rb").read()
    c, o, dt = run("write", b'{"v":12}', NIJA_STATE_HWM_REDIS_URL="redis://127.0.0.1:1/0")
    check("Redis refused connection: write fails closed", c != 0 and o.startswith("hwm_unavailable"), f"{o} {dt:.1f}s")
    c, o, dt = run("read", NIJA_STATE_HWM_REDIS_URL="redis://10.255.255.1:6379/0")
    check("Redis black-holed: read fails closed within timeout", c != 0 and o.startswith("hwm_unavailable") and dt < 15, f"{o} {dt:.1f}s")
    check("no file change while Redis unavailable", open(P, "rb").read() == before)
    c, o, _ = run("read", NIJA_STATE_HWM_BACKEND="sqlite")
    check("unknown backend value fails closed", c != 0 and o.startswith("hwm_config_invalid"), o)
    c, o, _ = run("read", NIJA_STATE_HWM_REDIS_URL="", REDIS_URL="")
    check("backend enabled without URL fails closed", c != 0 and o.startswith("hwm_config_invalid"), o)

    last = 0
    for i in range(15):
        pr = run("loop", b'{"v":20}')
        time.sleep(1.0 + i * 0.041); pr.kill(); pr.join()
        c, o, _ = run("read")
        seq = int(o.split()[-1]) if c == 0 else -1
        if c != 0 or seq < last:
            break
        last = seq
    check("15 SIGKILLs mid-write: every restart authenticates, mark rolls forward, seq never regresses",
          c == 0 and seq >= last, o)

    print(f"SUMMARY {sum(res)}/{len(res)} passed")
    return 0 if all(res) else 1


BASE: dict = {}
CTX_MP = None

if __name__ == "__main__":
    sys.exit(main())
