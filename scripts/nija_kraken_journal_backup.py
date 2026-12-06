"""Require the durable submission journal in Kraken commissioning backups."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory

from scripts import nija_trade_ledger_snapshot_v436 as snapshot


def _verify_account_journal(archive: Path, *, expected_sha256: str, exercise_restore: bool) -> None:
    max_archive = (
        snapshot.MAX_SQLITE_BYTES + snapshot.MAX_MANIFEST_BYTES
        + (len(snapshot.OPTIONAL_FILES) + 1) * snapshot.MAX_COMPANION_BYTES + 2 * 1024 * 1024
    )
    with TemporaryDirectory(prefix="nija-journal-verify-") as temporary:
        stage = Path(temporary)
        pinned = stage / "input.tar.gz"
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source, pinned.open("xb") as target:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_archive:
                raise ValueError("unsafe or oversized source archive")
            remaining = info.st_size
            while remaining:
                chunk = source.read(min(remaining, snapshot.CHUNK_SIZE))
                if not chunk:
                    raise ValueError("source archive changed during snapshot")
                target.write(chunk)
                remaining -= len(chunk)
            if source.read(1):
                raise ValueError("source archive changed during snapshot")

        manifest = snapshot.verify_snapshot(
            pinned, expected_sha256=expected_sha256, exercise_restore=exercise_restore,
        )
        if "submission_journal_sqlite_tables" not in manifest:
            raise ValueError("required submission journal is missing from archive")
        snapshot._unpack_bounded_archive(pinned, stage)
        journal = stage / snapshot.SUBMISSION_JOURNAL
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            if db.execute("SELECT scope FROM account LIMIT 2").fetchall() != [("platform:kraken",)]:
                raise ValueError("submission journal account scope mismatch")
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("submission journal contains invalid references")


def capture(source: Path, output_dir: Path) -> dict:
    """Publish a verified journal backup in an owner-private output directory."""
    if not os.getenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", "").strip():
        raise ValueError("required submission journal is not configured")
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory_fd = os.open(output_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory = os.fstat(directory_fd)
        if directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) & 0o077:
            raise ValueError("backup output directory must be private and owned by the current user")
        with TemporaryDirectory(prefix=".nija-capture-", dir=output_dir) as temporary:
            report = snapshot.create_snapshot(source, Path(temporary))
            staged = Path(report["archive"])
            _verify_account_journal(staged, expected_sha256=report["sha256"], exercise_restore=False)
            archive = output_dir / staged.name
            # Publish only verified bytes; never replace a backup. Sync the
            # containing directory before reporting that the archive was saved.
            os.link(staged, archive.name, dst_dir_fd=directory_fd)
            os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    return {**report, "archive": str(archive), "submission_journal_verified": True, "live_trading_eligible": False}


def restore(archive: Path, *, expected_sha256: str) -> dict:
    if not isinstance(expected_sha256, str) or not expected_sha256.strip():
        raise ValueError("independently recorded archive SHA-256 is required")
    _verify_account_journal(archive, expected_sha256=expected_sha256, exercise_restore=True)
    return {
        "expected_archive_sha256_matched": True,
        "isolated_restore_test_verified": True,
        "submission_journal_verified": True,
        "off_host_backup_verified": False,
        "live_trading_eligible": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--source", type=Path, required=True)
    backup.add_argument("--output-dir", type=Path, required=True)
    recovery = commands.add_parser("restore-test")
    recovery.add_argument("--archive", type=Path, required=True)
    recovery.add_argument("--expected-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "backup":
            report = capture(args.source, args.output_dir)
        else:
            report = restore(args.archive, expected_sha256=args.expected_sha256)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"status": "FAILED_CLOSED", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
