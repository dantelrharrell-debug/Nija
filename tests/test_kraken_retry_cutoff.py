from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import sqlite3

import pytest

from bot.kraken_retry_cutoff import Boundary, check_retry, producer_policy_sha256

POLICY = [("intake-a", "platform:kraken", "review-epoch", 20)]
BOUNDARY = Boundary("platform:kraken", "review-epoch", "a" * 64, 100, producer_policy_sha256(POLICY))


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "intake.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE boundary(scope, epoch, evidence_sha256, cutoff_ns);
            CREATE TABLE source(source_id PRIMARY KEY, scope, epoch, coverage_floor);
            CREATE TABLE intake(intent_id PRIMARY KEY, source_id, scope, epoch, origin_ns, source_seq);
            INSERT INTO source VALUES ('intake-a', 'platform:kraken', 'review-epoch', 20);
            INSERT INTO intake VALUES ('legacy', 'intake-a', 'platform:kraken', 'old-epoch', 95, 19);
            INSERT INTO intake VALUES ('at-time', 'intake-a', 'platform:kraken', 'review-epoch', 100, 25);
            INSERT INTO intake VALUES ('at-seq', 'intake-a', 'platform:kraken', 'review-epoch', 115, 20);
            INSERT INTO intake VALUES ('fresh', 'intake-a', 'platform:kraken', 'review-epoch', 110, 22);
            INSERT INTO intake VALUES ('unknown-source', 'elsewhere', 'platform:kraken', 'review-epoch', 110, 22);
        """)
        db.execute("INSERT INTO boundary VALUES (?, ?, ?, ?)", (BOUNDARY.scope, BOUNDARY.epoch, BOUNDARY.evidence_sha256, BOUNDARY.cutoff_ns))
    return path


@pytest.mark.parametrize("intent,reason", [
    ("legacy", "intake_scope_or_epoch_mismatch"),
    ("at-time", "at_or_before_cutoff"),
    ("at-seq", "at_or_before_cutoff"),
    ("unrecorded", "intake_missing_or_ambiguous"),
    ("unknown-source", "intake_missing_or_ambiguous"),
])
def test_denials_are_stable_when_database_reopens(store, intent, reason):
    for _ in range(2):
        result = check_retry(store, BOUNDARY, intent)
        assert not result.eligible_for_further_review and not result.authorizes_orders
        assert result.reason == reason


def test_fresh_never_authorizes_and_concurrent_reopening_preserves_bytes(store):
    before = hashlib.sha256(store.read_bytes()).hexdigest()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: check_retry(store, BOUNDARY, "fresh"), range(8)))
    assert all(result.eligible_for_further_review and not result.authorizes_orders for result in results)
    assert hashlib.sha256(store.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("expected", [
    replace(BOUNDARY, epoch="different-epoch"),
    replace(BOUNDARY, evidence_sha256="b" * 64),
    replace(BOUNDARY, cutoff_ns=101),
    replace(BOUNDARY, scope="user:other:kraken"),
])
def test_altered_boundary_denied(store, expected):
    assert not check_retry(store, expected, "fresh").eligible_for_further_review


def test_missing_blank_corrupt_and_symlink_fail_closed(store, tmp_path):
    blank = tmp_path / "blank.db"
    blank.touch()
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a database")
    link = tmp_path / "link.db"
    link.symlink_to(store)
    for path in (blank, corrupt, link, tmp_path / "missing.db"):
        assert not check_retry(path, BOUNDARY, "fresh").eligible_for_further_review


def test_duplicate_boundary_denied(store):
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("INSERT INTO boundary SELECT * FROM boundary")
    assert check_retry(store, BOUNDARY, "fresh").reason == "boundary_mismatch"
