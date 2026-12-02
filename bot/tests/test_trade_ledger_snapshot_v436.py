"""Offline tests for non-mutating NIJA ledger snapshot and archive validation."""
from __future__ import annotations

import importlib.util
import json
import sys
import sqlite3
from pathlib import Path

import pytest

from scripts import nija_kraken_journal_backup as journal_backup


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "nija_trade_ledger_snapshot_v436.py"
spec = importlib.util.spec_from_file_location("nija_trade_ledger_snapshot_v436", SCRIPT)
assert spec and spec.loader
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)


def _ledger(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        for name in snapshot.MANDATORY_TABLES:
            conn.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO trade_ledger(value) VALUES ('immutable proof')")
        conn.commit()


def test_backup_roundtrip_integrity_and_original_unchanged(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    original_sha = snapshot._sha256(original)
    monkeypatch.chdir(tmp_path)
    result = snapshot.create_snapshot(original, tmp_path / "exports")
    assert snapshot._sha256(original) == original_sha
    manifest = snapshot.verify_snapshot(Path(result["archive"]))
    assert manifest["sqlite_tables"]["trade_ledger"] == 1
    assert manifest["off_host_backup_verified"] is False
    assert manifest["restore_test_verified"] is False
    assert result["sha256"] == snapshot._sha256(Path(result["archive"]))


def test_missing_ledger_does_not_create_blank_database(tmp_path):
    absent = tmp_path / "absent.db"
    with pytest.raises(FileNotFoundError):
        snapshot.create_snapshot(absent, tmp_path / "exports")
    assert not absent.exists()


def test_missing_required_table_fails_closed(tmp_path):
    original = tmp_path / "incomplete.db"
    with sqlite3.connect(original) as conn:
        conn.execute("CREATE TABLE trade_ledger (id INTEGER PRIMARY KEY)")
    with pytest.raises(RuntimeError, match="tables missing"):
        snapshot.create_snapshot(original, tmp_path / "exports")


def test_snapshot_archive_rejects_member_tampering(tmp_path):
    original = tmp_path / "live.db"
    _ledger(original)
    result = snapshot.create_snapshot(original, tmp_path / "exports")
    import tarfile
    import io
    archive = Path(result["archive"])
    snapshot.verify_snapshot(archive)
    payload = io.BytesIO()
    # Preserve the complete inventory (including optional recovery files), so
    # this exercises member tampering rather than an unrelated missing member.
    with tarfile.open(archive, "r:gz") as source, tarfile.open(fileobj=payload, mode="w:gz") as output:
        for entry in source.getmembers():
            raw = source.extractfile(entry).read()
            if entry.name == "trade_ledger.db":
                raw = b"malicious substitution"
            entry.size = len(raw)
            output.addfile(entry, io.BytesIO(raw))
    archive.write_bytes(payload.getvalue())
    with pytest.raises(ValueError, match="digest mismatch|size mismatch"):
        snapshot.verify_snapshot(archive)


def test_isolated_restore_test_preserves_table_counts_without_touching_source(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    original_sha = snapshot._sha256(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    archive = Path(report["archive"])
    checked = snapshot.verify_snapshot(
        archive, expected_sha256=report["sha256"], exercise_restore=True,
    )
    assert checked["sqlite_tables"]["trade_ledger"] == 1
    assert checked["isolated_restore_test_verified"] is True
    assert checked["expected_archive_sha256_matched"] is True
    assert checked["off_host_backup_verified"] is False
    assert checked["historical_fill_completeness_verified"] is False
    assert checked["live_trading_eligible"] is False
    assert snapshot._sha256(original) == original_sha
    assert not list(tmp_path.glob("_isolated_restore.db"))


def test_restore_requires_matching_source_hash(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    with pytest.raises(ValueError, match="SHA-256"):
        snapshot.verify_snapshot(
            Path(report["archive"]), expected_sha256="0" * 64,
            exercise_restore=True,
        )


def test_restore_rejects_oversized_member_before_extraction(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    src = Path(report["archive"])
    malicious = tmp_path / "oversized.tar.gz"
    import io
    import tarfile
    with tarfile.open(src, "r:gz") as archive_in, tarfile.open(malicious, "w:gz") as archive_out:
        for member in archive_in.getmembers():
            data = archive_in.extractfile(member).read()
            info = tarfile.TarInfo(name=member.name)
            info.size = len(data)
            archive_out.addfile(info, io.BytesIO(data))
        data = b"x" * 100
        extra = tarfile.TarInfo(name="execution_journal.jsonl")
        extra.size = len(data)
        archive_out.addfile(extra, io.BytesIO(data))
    monkeypatch.setattr(snapshot, "MAX_COMPANION_BYTES", 64)
    with pytest.raises(ValueError, match="oversized"):
        snapshot.verify_snapshot(malicious)


def test_restore_rejects_archive_path_traversal(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    import io
    import tarfile
    malicious = tmp_path / "path-traversal.tar.gz"
    with tarfile.open(report["archive"], "r:gz") as archive_in, tarfile.open(malicious, "w:gz") as archive_out:
        for member in archive_in.getmembers():
            data = archive_in.extractfile(member).read()
            info = tarfile.TarInfo(name="../" + member.name if member.name == "trade_ledger.db" else member.name)
            info.size = len(data)
            archive_out.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="unsafe"):
        snapshot.verify_snapshot(malicious)


def test_restore_rejects_oversized_pax_header_without_parsing_it(tmp_path, monkeypatch):
    """A PAX extension cannot allocate its attacker-declared metadata payload."""
    import io
    import tarfile

    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    malicious = tmp_path / "oversized-pax.tar.gz"
    with tarfile.open(report["archive"], "r:gz") as source, tarfile.open(
        malicious, "w:gz", format=tarfile.PAX_FORMAT,
    ) as target:
        for member in source.getmembers():
            raw = source.extractfile(member).read()
            info = tarfile.TarInfo(member.name)
            info.size = len(raw)
            if member.name == "trade_ledger.db":
                info.pax_headers = {"comment": "X" * 20000}
            target.addfile(info, io.BytesIO(raw))
    with pytest.raises(ValueError, match="pax|metadata|unsafe|oversized"):
        snapshot.verify_snapshot(malicious)


def test_restore_rejects_pax_path_override(tmp_path, monkeypatch):
    """A PAX path override cannot redirect a recovered SQLite write."""
    import io
    import tarfile

    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    malicious = tmp_path / "path-pax.tar.gz"
    with tarfile.open(report["archive"], "r:gz") as source, tarfile.open(
        malicious, "w:gz", format=tarfile.PAX_FORMAT,
    ) as target:
        for member in source.getmembers():
            raw = source.extractfile(member).read()
            info = tarfile.TarInfo(member.name)
            info.size = len(raw)
            if member.name == "trade_ledger.db":
                info.pax_headers = {"path": "../outside.db"}
            target.addfile(info, io.BytesIO(raw))
    with pytest.raises(ValueError, match="pax|metadata|unsafe"):
        snapshot.verify_snapshot(malicious)
    assert not (tmp_path / "outside.db").exists()


def test_archive_symlink_rejected(tmp_path, monkeypatch):
    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    link = tmp_path / "archive-link.tar.gz"
    link.symlink_to(Path(report["archive"]))
    with pytest.raises(ValueError, match="symlink"):
        snapshot.verify_snapshot(link)


def test_verified_restore_uses_pinned_bytes_if_original_archive_is_replaced(tmp_path, monkeypatch):
    """A file swap between source hash and gzip parsing cannot change restore."""
    original = tmp_path / "live.db"
    _ledger(original)
    monkeypatch.chdir(tmp_path)
    report = snapshot.create_snapshot(original, tmp_path / "exports")
    archive = Path(report["archive"])
    original_gzip_open = snapshot.gzip.open
    swapped = []

    def replace_original_before_decompression(path, mode):
        if not swapped:
            # This replaces only the untrusted *input path*, never the pinned
            # copy the verifier already wrote to its private temp directory.
            archive.unlink()
            archive.write_bytes(b"tampered archive after verification")
            swapped.append(True)
        return original_gzip_open(path, mode)

    monkeypatch.setattr(snapshot.gzip, "open", replace_original_before_decompression)
    checked = snapshot.verify_snapshot(
        archive, expected_sha256=report["sha256"], exercise_restore=True,
    )
    assert swapped
    assert checked["expected_archive_sha256_matched"] is True
    assert checked["isolated_restore_test_verified"] is True
    assert checked["off_host_backup_verified"] is False


def test_configured_submission_journal_roundtrip_preserves_order_fence(tmp_path, monkeypatch):
    import tarfile
    from bot.kraken_submission_journal import (
        KrakenSubmissionJournal, SubmissionDenied, initialize_journal,
    )

    source = tmp_path / "live.db"
    _ledger(source)
    journal_path = tmp_path / "writer.db"
    initialize_journal(journal_path, "platform:kraken")
    journal = KrakenSubmissionJournal(journal_path, "platform:kraken")
    journal.reserve("awaiting-terminal-proof")
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal_path))

    report = journal_backup.capture(source, tmp_path / "exports")
    assert report["submission_journal_verified"] is True
    archive = Path(report["archive"])
    verified = journal_backup.restore(archive, expected_sha256=report["sha256"])
    assert verified["submission_journal_verified"] is True
    assert verified["isolated_restore_test_verified"] is True
    assert verified["live_trading_eligible"] is False

    restored = tmp_path / "restored-journal.db"
    with tarfile.open(archive) as tar:
        member = tar.extractfile(snapshot.SUBMISSION_JOURNAL)
        assert member is not None
        with member:
            restored.write_bytes(member.read())
    reopened = KrakenSubmissionJournal(restored, "platform:kraken")
    assert reopened.unresolved_count() == 1
    with pytest.raises(SubmissionDenied, match="already reserved"):
        reopened.reserve("awaiting-terminal-proof")
    with pytest.raises(SubmissionDenied, match="unresolved"):
        reopened.reserve("new-intent")


@pytest.mark.parametrize("sync_fails", [False, True])
def test_strict_capture_flushes_the_published_archive_directory(tmp_path, monkeypatch, sync_fails):
    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "ledger.db"
    journal = tmp_path / "journal.db"
    destination = tmp_path / "exports"
    destination.mkdir()
    _ledger(source)
    initialize_journal(journal, "platform:kraken")
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    expected = destination.stat()
    published = []
    original_sync = journal_backup.os.fsync

    def inspect_directory_sync(fd):
        actual = journal_backup.os.fstat(fd)
        if (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino):
            published.extend(destination.glob("*.tar.gz"))
            if sync_fails:
                raise OSError("synthetic directory sync failure")
        original_sync(fd)

    monkeypatch.setattr(journal_backup.os, "fsync", inspect_directory_sync)
    if sync_fails:
        with pytest.raises(OSError, match="synthetic directory sync failure"):
            journal_backup.capture(source, destination)
    else:
        report = journal_backup.capture(source, destination)
        assert report["submission_journal_verified"] is True
        assert published == [Path(report["archive"])]
    assert len(published) == 1
    assert published[0].is_file()


@pytest.mark.parametrize("include_journal", [False, True])
def test_generic_offhost_report_does_not_certify_kraken_journal(
    tmp_path, monkeypatch, capsys, include_journal
):
    from bot.kraken_submission_journal import initialize_journal
    from scripts import nija_offhost_ledger_evidence_report_v448 as reporter

    source = tmp_path / "ledger.db"
    _ledger(source)
    monkeypatch.delenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", raising=False)
    if include_journal:
        journal_path = tmp_path / "journal.db"
        initialize_journal(journal_path, "platform:kraken")
        monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal_path))

    archive = snapshot.create_snapshot(source, tmp_path / "exports")
    assert reporter.main([
        "--archive", archive["archive"], "--expected-sha256", archive["sha256"],
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["submission_journal_present_in_archive"] is include_journal
    assert output["submission_journal_verified"] is False
    assert output["backup_restore_verified"] is False
    assert output["production_readiness_changed"] is False


def test_configured_missing_submission_journal_cannot_produce_backup(tmp_path, monkeypatch):
    source = tmp_path / "live.db"
    _ledger(source)
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(tmp_path / "missing.db"))
    with pytest.raises(FileNotFoundError):
        snapshot.create_snapshot(source, tmp_path / "exports")
    assert not list((tmp_path / "exports").glob("*.tar.gz"))


@pytest.mark.parametrize("index_definition, valid", [
    ("", False),
    ("CREATE INDEX order_ids ON submission(broker_order_id)", False),
    ("CREATE UNIQUE INDEX order_ids ON submission(broker_order_id) WHERE reserved_at > 0", False),
    ("CREATE UNIQUE INDEX order_ids ON submission(broker_order_id, reserved_at)", False),
    ("CREATE UNIQUE INDEX order_ids ON submission(broker_order_id)", True),
])
def test_strict_backup_requires_a_complete_broker_order_uniqueness_constraint(
    tmp_path, monkeypatch, index_definition, valid,
):
    from contextlib import closing

    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "ledger.db"
    canonical = tmp_path / "canonical.db"
    fixture = tmp_path / "journal.db"
    _ledger(source)
    initialize_journal(canonical, "platform:kraken")
    with closing(sqlite3.connect(canonical)) as db:
        schema = "\n".join(db.iterdump()).replace("broker_order_id TEXT UNIQUE", "broker_order_id TEXT")
    with closing(sqlite3.connect(fixture)) as db:
        db.executescript(schema)
        if index_definition:
            db.execute(index_definition)
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(fixture))
    report = snapshot.create_snapshot(source, tmp_path / "generic")
    archive = Path(report["archive"])
    if valid:
        assert journal_backup.restore(archive, expected_sha256=report["sha256"])["submission_journal_verified"]
    else:
        with pytest.raises(ValueError, match="broker order uniqueness"):
            journal_backup.restore(archive, expected_sha256=report["sha256"])
        with pytest.raises(ValueError, match="broker order uniqueness"):
            journal_backup.capture(source, tmp_path / "strict")
        assert not list((tmp_path / "strict").glob("*.tar.gz"))


@pytest.mark.parametrize("with_orphan", [False, True])
def test_strict_backup_requires_resolution_foreign_key(tmp_path, monkeypatch, with_orphan):
    from contextlib import closing

    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "ledger.db"
    canonical = tmp_path / "canonical.db"
    journal = tmp_path / "journal.db"
    _ledger(source)
    initialize_journal(canonical, "platform:kraken")
    with closing(sqlite3.connect(canonical)) as db:
        schema = "\n".join(db.iterdump()).replace(" REFERENCES submission(intent_id)", "")
    with closing(sqlite3.connect(journal)) as db, db:
        db.executescript(schema)
        if with_orphan:
            db.execute("INSERT INTO submission_resolution VALUES (?, ?, ?, ?, ?)",
                       ("unreserved-intent", 1, "closed", "a" * 64, "b" * 64))
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    report = snapshot.create_snapshot(source, tmp_path / "generic")
    with pytest.raises(ValueError, match="resolution foreign key"):
        journal_backup.restore(Path(report["archive"]), expected_sha256=report["sha256"])
    with pytest.raises(ValueError, match="resolution foreign key"):
        journal_backup.capture(source, tmp_path / "strict")
    assert not list((tmp_path / "strict").glob("*.tar.gz"))


def test_journal_required_for_strict_capture_and_restore(tmp_path, monkeypatch):
    source = tmp_path / "live.db"
    _ledger(source)
    monkeypatch.delenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", raising=False)
    exports = tmp_path / "exports"
    with pytest.raises(ValueError, match="required submission journal is not configured"):
        journal_backup.capture(source, exports)
    assert not exports.exists()

    report = snapshot.create_snapshot(source, exports)
    archive = Path(report["archive"])
    with pytest.raises(ValueError, match="independently recorded archive SHA-256 is required"):
        journal_backup.restore(archive, expected_sha256=None)
    with pytest.raises(ValueError, match="required submission journal is missing from archive"):
        journal_backup.restore(archive, expected_sha256=report["sha256"])


@pytest.mark.parametrize("problem", [
    "wrong_scope", "orphan_resolution", "missing_order_id", "blank_order_id",
    "nonterminal_status", "early_observation", "future_observation",
    "invalid_evidence_digest", "trailing_digest_bytes", "valid_terminal",
])
def test_strict_backup_checks_journal_scope_and_references(tmp_path, monkeypatch, problem):
    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "live.db"
    _ledger(source)
    journal = tmp_path / "writer.db"
    scope = "platform:other" if problem == "wrong_scope" else "platform:kraken"
    initialize_journal(journal, scope)
    if problem != "wrong_scope":
        with sqlite3.connect(journal) as db:
            if problem != "orphan_resolution":
                order_id = {"missing_order_id": None, "blank_order_id": " \t"}.get(problem, "fixture-order")
                db.execute("INSERT INTO submission VALUES (?, ?, ?)", ("intent", 1, order_id))
            observed_at = {"early_observation": 0, "future_observation": 1e20}.get(problem, 1)
            status = "open" if problem == "nonterminal_status" else "closed"
            broker_digest = ("g" if problem == "invalid_evidence_digest" else "a") * 64
            ledger_digest = "b" * 64 + ("\x00invalid" if problem == "trailing_digest_bytes" else "")
            db.execute("INSERT INTO submission_resolution VALUES (?, ?, ?, ?, ?)",
                       ("intent", observed_at, status, broker_digest, ledger_digest))
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    if problem == "valid_terminal":
        archive = journal_backup.capture(source, tmp_path / "strict")
        assert archive["submission_journal_verified"] is True
        restored = journal_backup.restore(Path(archive["archive"]), expected_sha256=archive["sha256"])
        assert restored["submission_journal_verified"] is True
        return
    expected = {
        "wrong_scope": "account scope mismatch",
        "orphan_resolution": "invalid references",
        "missing_order_id": "terminal evidence without a broker order reference",
        "blank_order_id": "terminal evidence without a broker order reference",
        "nonterminal_status": "invalid terminal evidence metadata",
        "early_observation": "invalid terminal evidence metadata",
        "future_observation": "invalid terminal evidence metadata",
        "invalid_evidence_digest": "invalid terminal evidence metadata",
        "trailing_digest_bytes": "invalid terminal evidence metadata",
    }[problem]
    with pytest.raises(ValueError, match=expected):
        journal_backup.capture(source, tmp_path / "strict")
    assert not list((tmp_path / "strict").glob("*.tar.gz"))
    archive = snapshot.create_snapshot(source, tmp_path / "legacy")
    with pytest.raises(ValueError, match=expected):
        journal_backup.restore(Path(archive["archive"]), expected_sha256=archive["sha256"])


@pytest.mark.parametrize("digest", ["invalid", "a" * 63, "g" * 64])
def test_strict_restore_rejects_malformed_digest_before_archive_check(tmp_path, monkeypatch, digest):
    def unexpected_archive_access(*args, **kwargs):
        pytest.fail("invalid checksum must not reach archive validation")

    monkeypatch.setattr(journal_backup, "_verify_account_journal", unexpected_archive_access)
    with pytest.raises(ValueError, match="64 hex characters"):
        journal_backup.restore(tmp_path / "unused.tar.gz", expected_sha256=digest)


@pytest.mark.parametrize("field", ["expected_archive_sha256_matched", "isolated_restore_test_verified"])
@pytest.mark.parametrize("replacement", [None, False, 1])
def test_strict_restore_requires_explicit_integrity_and_restore_proof(tmp_path, monkeypatch, field, replacement):
    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "ledger.db"
    journal = tmp_path / "journal.db"
    _ledger(source)
    initialize_journal(journal, "platform:kraken")
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    report = journal_backup.capture(source, tmp_path / "exports")
    verify_snapshot = journal_backup.snapshot.verify_snapshot

    def incomplete_proof(*args, **kwargs):
        result = verify_snapshot(*args, **kwargs)
        if replacement is None:
            del result[field]
        else:
            result[field] = replacement
        return result

    monkeypatch.setattr(journal_backup.snapshot, "verify_snapshot", incomplete_proof)
    with pytest.raises(ValueError, match="incomplete.*proof"):
        journal_backup.restore(Path(report["archive"]), expected_sha256=report["sha256"])


def test_strict_restore_cli_redacts_integrity_failure(tmp_path, monkeypatch, capsys):
    def failed_integrity_check(*args, **kwargs):
        raise RuntimeError("synthetic integrity failure details")

    monkeypatch.setattr(journal_backup, "restore", failed_integrity_check)
    monkeypatch.setattr(sys, "argv", [
        "journal-backup", "restore-test", "--archive", str(tmp_path / "unused.tar.gz"),
        "--expected-sha256", "0" * 64,
    ])
    assert journal_backup.main() == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err) == {"status": "FAILED_CLOSED", "error_type": "RuntimeError"}


def test_companion_replaced_by_symlink_after_initial_check(tmp_path, monkeypatch):
    source = tmp_path / "journal.jsonl"
    source.write_bytes(b"journal")
    other = tmp_path / "different.jsonl"
    other.write_bytes(b"unrelated")
    destination = tmp_path / "copy.jsonl"
    original = Path.is_symlink

    def replace_after_check(path):
        result = original(path)
        if path == source and not result:
            path.unlink()
            path.symlink_to(other)
        return result

    monkeypatch.setattr(Path, "is_symlink", replace_after_check)
    with pytest.raises(OSError):
        snapshot._copy_companion(source, destination)
    assert not destination.exists()
    assert other.read_bytes() == b"unrelated"


def test_companion_growth_cannot_exceed_copy_budget(tmp_path, monkeypatch):
    source = tmp_path / "journal.jsonl"
    source.write_bytes(b"size")
    destination = tmp_path / "copy.jsonl"
    original = Path.open

    def grow_after_source_opened(path, *args, **kwargs):
        if path == destination:
            with original(source, "ab") as stream:
                stream.write(b"-beyond-limit")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(snapshot, "MAX_COMPANION_BYTES", 8)
    monkeypatch.setattr(Path, "open", grow_after_source_opened)
    with pytest.raises(ValueError, match="maximum safe snapshot size"):
        snapshot._copy_companion(source, destination)
    assert not destination.exists() or destination.stat().st_size <= 8


@pytest.mark.parametrize("replace_source", [False, True])
def test_companion_replacement_cannot_reuse_closed_source_identity(tmp_path, monkeypatch, replace_source):
    from types import SimpleNamespace

    source = tmp_path / "journal.jsonl"
    source.write_bytes(b"journal")
    original_stat = source.stat()
    destination = tmp_path / "copy.jsonl"
    original_fdopen = snapshot.os.fdopen
    original_lstat = Path.lstat
    opened = []
    replacements = []

    def track_source_descriptor(*args, **kwargs):
        incoming = original_fdopen(*args, **kwargs)
        opened.append(incoming)
        return incoming

    def replace_at_identity_check(path):
        if path != source or not opened or not replace_source:
            return original_lstat(path)
        if not replacements:
            source.unlink()
            source.write_bytes(b"changed")
            snapshot.os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            replacements.append(True)
        current = original_lstat(path)
        if opened[0].closed:
            # Model legal inode reuse after the last descriptor is closed,
            # without depending on the test filesystem's inode allocator.
            return SimpleNamespace(
                st_dev=original_stat.st_dev,
                st_ino=original_stat.st_ino,
                st_size=current.st_size,
                st_mtime_ns=current.st_mtime_ns,
            )
        return current

    monkeypatch.setattr(snapshot.os, "fdopen", track_source_descriptor)
    monkeypatch.setattr(Path, "lstat", replace_at_identity_check)
    assert snapshot._copy_companion(source, destination) is (not replace_source)
    assert destination.read_bytes() == b"journal"
    assert source.read_bytes() == (b"changed" if replace_source else b"journal")
    assert opened[0].closed


def test_restore_rejects_fifo_swapped_in_at_open(tmp_path, monkeypatch):
    os = snapshot.os
    if not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"):
        pytest.skip("requires Unix FIFO and nonblocking file open support")
    archive = tmp_path / "restore.tar.gz"
    archive.write_bytes(b"regular archive placeholder")
    original_open = os.open

    def replace_at_open(path, flags, *args, **kwargs):
        if Path(path) == archive:
            archive.unlink()
            os.mkfifo(archive)
            assert flags & os.O_NONBLOCK, "opening a FIFO without a writer must never block"
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_at_open)
    with pytest.raises(ValueError, match="unsafe or oversized source archive"):
        snapshot.verify_snapshot(archive)
