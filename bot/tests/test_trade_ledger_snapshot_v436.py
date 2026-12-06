"""Offline tests for non-mutating NIJA ledger snapshot and archive validation."""
from __future__ import annotations

import importlib.util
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


def test_configured_missing_submission_journal_cannot_produce_backup(tmp_path, monkeypatch):
    source = tmp_path / "live.db"
    _ledger(source)
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(tmp_path / "missing.db"))
    with pytest.raises(FileNotFoundError):
        snapshot.create_snapshot(source, tmp_path / "exports")
    assert not list((tmp_path / "exports").glob("*.tar.gz"))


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


@pytest.mark.parametrize("problem", ["wrong_scope", "orphan_resolution"])
def test_strict_backup_checks_journal_scope_and_references(tmp_path, monkeypatch, problem):
    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "live.db"
    _ledger(source)
    journal = tmp_path / "writer.db"
    scope = "platform:other" if problem == "wrong_scope" else "platform:kraken"
    initialize_journal(journal, scope)
    if problem == "orphan_resolution":
        with sqlite3.connect(journal) as db:
            db.execute("INSERT INTO submission_resolution VALUES (?, ?, ?, ?, ?)",
                       ("missing-intent", 1, "closed", "a" * 64, "b" * 64))
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    expected = "account scope mismatch" if problem == "wrong_scope" else "invalid references"
    with pytest.raises(ValueError, match=expected):
        journal_backup.capture(source, tmp_path / "strict")
    assert not list((tmp_path / "strict").glob("*.tar.gz"))
    archive = snapshot.create_snapshot(source, tmp_path / "legacy")
    with pytest.raises(ValueError, match=expected):
        journal_backup.restore(Path(archive["archive"]), expected_sha256=archive["sha256"])


def test_strict_capture_rejects_non_private_output_before_capture(tmp_path, monkeypatch):
    export = tmp_path / "exports"
    export.mkdir(mode=0o755)
    export.chmod(0o755)
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(tmp_path / "journal.db"))

    with pytest.raises(ValueError, match="must be private"):
        journal_backup.capture(tmp_path / "ledger.db", export)

    assert not list(export.iterdir())


def test_strict_capture_syncs_published_archive_directory(tmp_path, monkeypatch):
    import os
    import stat
    from bot.kraken_submission_journal import initialize_journal

    source = tmp_path / "ledger.db"
    journal = tmp_path / "journal.db"
    export = tmp_path / "exports"
    _ledger(source)
    initialize_journal(journal, "platform:kraken")
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(journal))
    monkeypatch.chdir(tmp_path)
    actual_fsync = os.fsync
    archive_names_when_synced = []

    def observe_fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            archive_names_when_synced.extend(p.name for p in export.glob("*.tar.gz"))
        return actual_fsync(fd)

    monkeypatch.setattr(journal_backup.os, "fsync", observe_fsync)
    report = journal_backup.capture(source, export)

    assert archive_names_when_synced == [Path(report["archive"]).name]
    assert journal_backup.restore(Path(report["archive"]), expected_sha256=report["sha256"])[
        "isolated_restore_test_verified"
    ]
