#!/usr/bin/env python3
"""Operator tool: migrate unsigned learning-state JSON to authenticated snapshots, or re-seal.

Default is a DRY RUN. ``--apply`` additionally needs ``--confirm-reviewed``, a valid signing key
(NIJA_STATE_HMAC_KEY[_FILE], >= 32 bytes), an account/strategy context (``--context`` or
NIJA_STATE_CONTEXT) and, in protected mode, NIJA_STATE_ANCHOR_DIR.

For each snapshot the payload is first validated by the same strict loader the bot uses
(``load_state_bytes`` on a fresh instance); anything invalid is refused and left untouched. A valid
unsigned file is copied to ``<name>.unsigned.bak`` (0600) and replaced atomically by an
authenticated envelope. ``--resign`` re-issues an already authenticated snapshot under the current
key (key rotation) and initialises a missing replay anchor. Symlinks are refused. Legacy ``*.pkl``
files are only reported: never opened, unpickled, converted or deleted. ``--unseal`` verifies each
authenticated snapshot and writes its payload to ``<name>.unsealed`` (never overwriting; the
authenticated file is untouched) so an operator can roll back to the pre-authentication loaders.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import authenticated_snapshot as snap  # noqa: E402

_SNAPSHOTS = {"meta_optimizer": "meta_optimizer.json", "live_rl": "live_rl.json"}
_LEGACY = {"meta_optimizer": "meta_optimizer.pkl", "live_rl": "live_rl.pkl"}


def _spec(purpose: str):
    if purpose == "meta_optimizer":
        from bot import meta_optimizer as m

        return m._STATE_PURPOSE, m._STATE_SCHEMA, m._STATE_MAX_BYTES
    from bot import live_rl_feedback as m

    return m._STATE_PURPOSE, m._STATE_SCHEMA, m._SNAPSHOT_BYTES


def _instance(purpose: str, strategies: int, context: str):
    if purpose == "meta_optimizer":
        from bot.meta_optimizer import MetaLearningOptimizer

        inst = MetaLearningOptimizer()
    else:
        from bot.live_rl_feedback import LiveRLFeedbackLoop

        if type(strategies) is not int or not 1 <= strategies <= 1000:
            raise ValueError("invalid num_strategies")
        inst = LiveRLFeedbackLoop(strategies)
    inst.state_context = context
    return inst


def _header_strategies(raw: bytes) -> int:
    """Unauthenticated peek used only to choose the context; read_state then authenticates it."""
    import re

    match = re.search(rb'"context":"[^"]*\|strategies=(\d+)"', raw[:4096])
    return int(match.group(1)) if match else 0


def _migrate(purpose: str, path: str, context: str, apply: bool, resign: bool, out) -> int:
    pur, schema, limit = _spec(purpose)
    raw = snap._read_bounded(path, limit + 4096)  # one open, no symlinks, bounded
    sealed = raw.startswith(snap.MAGIC)
    if sealed and not resign:
        out(f"{purpose}: already authenticated; use --resign to re-issue under the current key")
        return 0
    if sealed:
        if not apply:
            out(f"{purpose}: authenticated; would re-seal under the current key (dry run)")
            return 0
        inst = _instance(purpose, _header_strategies(raw) if purpose == "live_rl" else 0, context)
        payload = snap.read_state(path, pur, schema, inst._state_context(), limit, allow_anchor_bootstrap=True).payload
    else:
        if len(raw) > limit:
            raise snap.SnapshotError("too_large")
        payload = raw
        count = None
        if purpose == "live_rl":
            import json

            count = json.loads(payload).get("num_strategies")
        inst = _instance(purpose, count, context)
    if not inst.load_state_bytes(payload):
        out(f"{purpose}: REFUSED strict loader rejected the snapshot (left untouched)")
        return 1
    if not apply:
        out(f"{purpose}: valid; would authenticate (dry run)")
        return 0
    if not sealed:
        backup = path + ".unsigned.bak"
        shutil.copyfile(path, backup)
        os.chmod(backup, 0o600)
    inst.save_state(path)
    out(f"{purpose}: authenticated and written atomically")
    return 0


def _unseal(purpose: str, path: str, context: str, apply: bool, out) -> int:
    """Rollback aid: verify an authenticated snapshot and export its payload as plain strict JSON."""
    pur, schema, limit = _spec(purpose)
    raw = snap._read_bounded(path, limit + 4096)
    if not raw.startswith(snap.MAGIC):
        out(f"{purpose}: not an authenticated snapshot; nothing to export")
        return 0
    strategies = _header_strategies(raw) if purpose == "live_rl" else 0
    inst = _instance(purpose, strategies, context)
    target = path + ".unsealed"
    if os.path.lexists(target):
        out(f"{purpose}: REFUSED {os.path.basename(target)} already exists (never overwritten)")
        return 1
    payload = snap.read_state(path, pur, schema, inst._state_context(), limit).payload
    if not inst.load_state_bytes(payload):
        out(f"{purpose}: REFUSED verified payload failed the strict loader")
        return 1
    if not apply:
        out(f"{purpose}: verified; would export plain JSON to {os.path.basename(target)} (dry run)")
        return 0
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    out(f"{purpose}: exported verified payload to {os.path.basename(target)}; the authenticated file is untouched")
    return 0


def run(state_dir: str, apply: bool, confirmed: bool, resign: bool, context: str = "", out=print,
        unseal: bool = False) -> int:
    context = context or snap.default_context()
    if apply and not confirmed:
        out("REFUSED: --apply requires --confirm-reviewed (you must have reviewed the snapshots)")
        return 2
    if apply:
        try:
            snap._keys()  # raises with the precise reason when a configured key is invalid
            if not snap.signing_key_available():
                out("REFUSED: no signing key configured (NIJA_STATE_HMAC_KEY[_FILE])")
                return 2
            if not snap._check_context(context):
                out(f"REFUSED: a context is required (--context or {snap.CONTEXT_ENV})")
                return 2
            if snap.is_protected() and snap._anchor_dir() is None:
                out(f"REFUSED: protected mode requires {snap.ANCHOR_ENV}")
                return 2
        except snap.SnapshotError as exc:
            out(f"REFUSED: {exc}")
            return 2
    failures = 0
    for purpose, name in _SNAPSHOTS.items():
        path = os.path.join(state_dir, name)
        if os.path.exists(os.path.join(state_dir, _LEGACY[purpose])):
            out(f"{purpose}: legacy pickle present and NOT converted (never unpickled); re-learn or convert in an isolated sandbox")
        if not os.path.lexists(path):
            out(f"{purpose}: no snapshot, nothing to do")
            continue
        if os.path.islink(path):
            out(f"{purpose}: REFUSED symbolic link")
            failures += 1
            continue
        try:
            failures += (_unseal(purpose, path, context, apply, out) if unseal
                         else _migrate(purpose, path, context, apply, resign, out))
        except (snap.SnapshotError, ValueError, OSError, AttributeError) as exc:
            out(f"{purpose}: REFUSED {type(exc).__name__}: {exc}")
            failures += 1
    return 1 if failures else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--context", default="")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-reviewed", action="store_true")
    parser.add_argument("--resign", action="store_true")
    parser.add_argument("--unseal", action="store_true",
                        help="rollback aid: export verified payloads as plain JSON next to the sealed files")
    args = parser.parse_args(argv)
    return run(args.state_dir, args.apply, args.confirm_reviewed, args.resign, args.context, unseal=args.unseal)


if __name__ == "__main__":
    raise SystemExit(main())
