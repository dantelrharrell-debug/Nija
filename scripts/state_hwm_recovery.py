"""Offline-authorized recovery of a lost independent high-water mark (``bot/state_hwm.py``).

Separation of duties: ``keygen`` and ``sign`` run on the operator's offline machine with the private
recovery key; the service only ever holds the public half (``NIJA_STATE_HWM_RECOVERY_PUBKEY``).
``inspect`` and ``apply`` run in the service environment and never print key material or payloads.

    keygen  --private-key-out FILE          create the recovery key (0600), print the public key
    inspect --path FILE                     print purpose/context/seq/sha256 from the envelope header
    sign    --private-key FILE --purpose P --context C --seq N --sha256 H [--ttl 600]
    apply   --path FILE --purpose P --schema S --context C --max-bytes B --token-file FILE
            --checkpoint FILE --checkpoint-public-key HEX --checkpoint-digest SHA256

Before signing, the operator compares ``inspect`` output with independently retained evidence
(release record, previous readback). Signing an older state authorizes a rollback; do not.
``apply`` refuses when a mark exists, when the envelope or local anchor does not verify, or when the
authorization is expired (15 minutes at most), for another identity, or for other content.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _keygen(args) -> int:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

    from bot import state_hwm

    private = Ed25519PrivateKey.generate()
    fd = os.open(args.private_key_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
    pub = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    print(json.dumps({"public_key": state_hwm._b64e(pub), "env": state_hwm.RECOVERY_PUBKEY_ENV}))
    return 0


def _header(path: str) -> dict:
    from bot import authenticated_snapshot as snap

    raw = snap._read_bounded(path, snap._MAX_HEADER + len(snap.MAGIC) + (64 << 20))
    if not raw.startswith(snap.MAGIC):
        raise SystemExit("not an authenticated snapshot")
    return snap._strict_json(raw[len(snap.MAGIC):].split(b"\n", 1)[0])


def _inspect(args) -> int:
    h = _header(args.path)
    print(json.dumps({k: h[k] for k in ("purpose", "schema", "context", "seq", "sha256")}, sort_keys=True))
    print("unauthenticated header peek: verify against independent evidence before signing", file=sys.stderr)
    return 0


def _sign(args) -> int:
    from bot import state_hwm
    from scripts.state_checkpoint import read_offline_private_key

    private = read_offline_private_key(Path(args.private_key))
    print(state_hwm.sign_recovery(private, args.purpose, args.context, args.seq, args.sha256, ttl=args.ttl))
    return 0


def _apply(args) -> int:
    from bot import authenticated_snapshot as snap
    from scripts.state_checkpoint import read_evidence

    try:
        checkpoint = read_evidence(args.checkpoint, args.checkpoint_public_key, args.checkpoint_digest)
        with open(args.token_file, "r", encoding="ascii") as fh:
            token = fh.read(4097).strip()
        loaded = snap.recover_hwm(
            args.path, args.purpose, args.schema, args.context, args.max_bytes, token, checkpoint=checkpoint
        )
    except snap.SnapshotError as exc:
        print(json.dumps({"result": "refused", "reason": exc.reason}))
        return 1
    except (OSError, ValueError):
        print(json.dumps({"result": "refused", "reason": "recovery_evidence_invalid"}))
        return 1
    print(json.dumps({"result": "recovered", "purpose": args.purpose, "seq": loaded.seq}))
    return 0


def main(argv=None) -> int:
    from scripts.state_checkpoint import add_evidence_arguments

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--private-key-out", required=True)
    i = sub.add_parser("inspect")
    i.add_argument("--path", required=True)
    s = sub.add_parser("sign")
    s.add_argument("--private-key", required=True)
    s.add_argument("--purpose", required=True)
    s.add_argument("--context", required=True)
    s.add_argument("--seq", required=True, type=int)
    s.add_argument("--sha256", required=True)
    s.add_argument("--ttl", type=int, default=600)
    a = sub.add_parser("apply")
    a.add_argument("--path", required=True)
    a.add_argument("--purpose", required=True)
    a.add_argument("--schema", required=True, type=int)
    a.add_argument("--context", required=True)
    a.add_argument("--max-bytes", required=True, type=int)
    a.add_argument("--token-file", required=True)
    add_evidence_arguments(a)
    args = ap.parse_args(argv)
    return {"keygen": _keygen, "inspect": _inspect, "sign": _sign, "apply": _apply}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
