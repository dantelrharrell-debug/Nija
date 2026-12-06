"""Capture, sign, retain and verify an independent state checkpoint."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from dataclasses import asdict
from pathlib import Path

from bot import state_checkpoint


def read_evidence(path: Path, public_key: str, digest: str) -> state_checkpoint.CheckpointEvidence:
    """Load bounded checkpoint bytes and the operator's independent trust inputs."""
    with path.open("rb") as stream:
        record = stream.read(state_checkpoint.MAX_RECORD + 1)
    if len(public_key) != 64 or len(digest) != 64:
        raise ValueError("invalid independent trust inputs")
    return state_checkpoint.CheckpointEvidence(record, bytes.fromhex(public_key), digest)


def read_offline_private_key(path: Path) -> bytes:
    """Read a raw Ed25519 key from a private, locally owned regular file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("offline key must be a private regular file owned by the operator")
        return stream.read(33)


def _create(path: Path, data: bytes) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _capture(args: argparse.Namespace) -> state_checkpoint.Checkpoint:
    from bot import authenticated_snapshot as snapshot

    return snapshot.verify_readonly(
        str(args.path), args.purpose, args.schema, args.context, args.max_bytes, export_checkpoint=True
    )["checkpoint"]


def _keygen(args: argparse.Namespace) -> dict:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    _create(args.output, key.private_bytes_raw())
    return {"checkpoint_public_key": key.public_key().public_bytes_raw().hex()}


def _sign(args: argparse.Namespace) -> dict:
    with args.candidate.open("rb") as stream:
        candidate = stream.read(state_checkpoint.MAX_RECORD + 1)
    if len(candidate) > state_checkpoint.MAX_RECORD:
        raise ValueError("candidate exceeds the checkpoint size limit")
    checkpoint = state_checkpoint.Checkpoint(**json.loads(candidate))
    if not args.first and not (args.previous_public_key and args.previous_digest):
        raise ValueError("advancing a checkpoint requires its independently retained key and digest")
    previous = None
    if args.previous is not None:
        previous = read_evidence(args.previous, args.previous_public_key, args.previous_digest)
    private_key = read_offline_private_key(args.private_key)
    record = state_checkpoint.sign(checkpoint, private_key, previous)
    _create(args.output, record)
    return {"checkpoint_digest": hashlib.sha256(record).hexdigest(), "sequence": checkpoint.seq}


def _verify(args: argparse.Namespace) -> dict:
    expected = read_evidence(args.checkpoint, args.checkpoint_public_key, args.checkpoint_digest).verify()
    actual = _capture(args)
    if actual != expected:
        raise ValueError("checkpoint and authenticated state differ")
    return {"checkpoint_matches": True, "sequence": actual.seq}


def main(argv: list[str] | None = None) -> int:
    """Run the checkpoint command and emit bounded, value-free errors."""
    from bot.authenticated_snapshot import SnapshotError
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("keygen")
    gen.add_argument("--output", required=True, type=Path)
    sign = sub.add_parser("sign")
    sign.add_argument("--private-key", required=True, type=Path)
    sign.add_argument("--candidate", required=True, type=Path)
    sign.add_argument("--output", required=True, type=Path)
    prior = sign.add_mutually_exclusive_group(required=True)
    prior.add_argument("--first", action="store_true")
    prior.add_argument("--previous", type=Path)
    sign.add_argument("--previous-public-key")
    sign.add_argument("--previous-digest")
    capture = sub.add_parser("capture")
    verify = sub.add_parser("verify")
    for command in (capture, verify):
        command.add_argument("--path", required=True, type=Path)
        command.add_argument("--purpose", required=True)
        command.add_argument("--schema", required=True, type=int)
        command.add_argument("--context", required=True)
        command.add_argument("--max-bytes", required=True, type=int)
    add_evidence_arguments(verify)
    args = parser.parse_args(argv)
    commands = {"capture": lambda a: asdict(_capture(a)), "verify": _verify, "sign": _sign, "keygen": _keygen}
    try:
        result = commands[args.command](args)
    except (OSError, ValueError, TypeError, ImportError, SnapshotError) as exc:
        print(json.dumps({"result": "refused", "reason": getattr(exc, "reason", type(exc).__name__)}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def add_evidence_arguments(parser: argparse.ArgumentParser) -> None:
    """Add caller-supplied trust inputs to a verification or recovery command."""
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--checkpoint-public-key", required=True)
    parser.add_argument("--checkpoint-digest", required=True)


if __name__ == "__main__":
    sys.exit(main())
