"""Verify a proposed checkpoint on a separate custody host; read only."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import time

from bot import checkpoint_custody as custody
from bot.checkpoint_gate import SERVICE


def _read(path, limit):
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("policy", "record", "evidence_manifest"):
        parser.add_argument("--" + option.replace("_", "-"), type=Path, required=True)
    for option in ("record-sha256", "checkpoint-public-key", "witness-public-key",
                   "recovery-public-key", "release", "image-sha256"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--previous-record", type=Path)
    parser.add_argument("--previous-policy", type=Path)
    parser.add_argument("--previous-sha256")
    parser.add_argument("--genesis-evidence-sha256")
    args = parser.parse_args(argv)
    try:
        fields = (args.previous_record, args.previous_policy, args.previous_sha256)
        keys = (args.checkpoint_public_key, args.witness_public_key, args.recovery_public_key)
        if any(len(key) != 64 for key in keys) or (any(fields) and not all(fields)):
            raise custody.CustodyError("incomplete_inputs")
        previous = (_read(fields[0], custody.MAX_RECORD), _read(fields[1], custody.MAX_POLICY),
                    fields[2]) if all(fields) else None
        head = custody.verify_transition(
            _read(args.record, custody.MAX_RECORD), _read(args.policy, custody.MAX_POLICY),
            custody.Trust(*(bytes.fromhex(key) for key in keys)), args.record_sha256,
            now=int(time.time()), service=SERVICE, release=args.release, image=args.image_sha256,
            previous=previous, genesis_evidence_sha256=args.genesis_evidence_sha256,
        )
        evidence = _read(args.evidence_manifest, 64 * 1024)
        if (not 0 < len(evidence) <= 64 * 1024 or
                not hmac.compare_digest(hashlib.sha256(evidence).hexdigest(), head.statement["evidence_sha256"])):
            raise custody.CustodyError("evidence_manifest_mismatch")
        print(json.dumps({"status": "verified_off_host", "generation": head.statement["generation"],
                          "head_sha256": head.digest, "authorizes_orders": False}, sort_keys=True))
    except (OSError, ValueError, TypeError, ImportError, RecursionError):
        print('{"authorizes_orders": false, "status": "denied"}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
