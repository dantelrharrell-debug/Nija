from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import pytest

from bot import kraken_submission_journal as journal
from bot.runtime_correlation import runtime_correlation_scope
from test_kraken_retry_cutoff import BOUNDARY, store


@pytest.fixture
def fenced(tmp_path, store):
    dest = tmp_path / "review-journal.db"
    journal.initialize_journal(dest, BOUNDARY.scope)
    with closing(sqlite3.connect(dest)) as db, db:
        db.execute("ATTACH DATABASE ? AS fixtures", (str(store),))
        for table in ("boundary", "source", "intake"):
            db.execute(f"CREATE TABLE {table} AS SELECT * FROM fixtures.{table}")
    return dest


def count(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM submission").fetchone()[0]


def test_old_retry_denied_before_transport_and_records_preserved(fenced, monkeypatch):
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(fenced))
    calls = []
    broker = SimpleNamespace(broker_type="kraken", account_type="platform", user_id=None,
                             api=SimpleNamespace(query_private=lambda *args: calls.append(args)))
    for intent in ("legacy", "unrecorded"):
        with runtime_correlation_scope(intent_id=intent):
            with pytest.raises(journal.SubmissionDenied, match="retry cutoff denied"):
                journal.query_direct_order(broker, "AddOrder", {}, assert_deadline=lambda _: None, recovery_boundary=BOUNDARY)
    assert calls == [] and count(fenced) == 0
    with closing(sqlite3.connect(fenced)) as db:
        assert db.execute("SELECT count(*) FROM intake WHERE intent_id='legacy'").fetchone() == (1,)


def test_ordinary_open_cannot_bypass_a_cutoff_store(fenced):
    with pytest.raises(journal.SubmissionDenied, match="requires a verified boundary"):
        journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope).reserve("fresh")
    assert count(fenced) == 0


@pytest.mark.parametrize("change", ["drop", "mismatch"])
def test_explicit_boundary_denies_missing_or_wrong_metadata(fenced, change):
    boundary = BOUNDARY
    if change == "drop":
        with closing(sqlite3.connect(fenced)) as db, db:
            db.execute("DROP TABLE boundary")
    else:
        boundary = replace(BOUNDARY, epoch="other")
    with pytest.raises(journal.SubmissionDenied):
        journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope, recovery_boundary=boundary).reserve("fresh")
    assert count(fenced) == 0


def test_current_intent_reserves_exactly_once_across_connections(fenced):
    def reserve(_):
        try:
            j = journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope, recovery_boundary=BOUNDARY)
            return bool(j.reserve("fresh"))
        except journal.SubmissionDenied:
            return False
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(reserve, range(8))) == 1
    assert count(fenced) == 1


def test_failed_insert_rolls_back_and_keeps_approved_intake(fenced):
    with closing(sqlite3.connect(fenced)) as db, db:
        db.execute("CREATE TRIGGER simulate_failure BEFORE INSERT ON submission "
                   "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
    j = journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope, recovery_boundary=BOUNDARY)
    with pytest.raises(journal.SubmissionDenied, match="could not commit"):
        j.reserve("fresh")
    assert count(fenced) == 0
    with closing(sqlite3.connect(fenced)) as db, db:
        db.execute("DROP TRIGGER simulate_failure")
    assert j.reserve("fresh")
    assert count(fenced) == 1


def test_failed_deadline_leaves_reservation_and_never_calls_transport(fenced, monkeypatch):
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(fenced))
    calls = []
    broker = SimpleNamespace(broker_type="kraken", account_type="platform", user_id=None,
                             api=SimpleNamespace(query_private=lambda *args: calls.append(args)))

    def lost_authority(_):
        raise RuntimeError("synthetic authority loss")

    with runtime_correlation_scope(intent_id="fresh"):
        with pytest.raises(RuntimeError, match="authority loss"):
            journal.query_direct_order(
                broker, "AddOrder", {}, assert_deadline=lost_authority, recovery_boundary=BOUNDARY
            )
        with pytest.raises(journal.SubmissionDenied, match="already reserved"):
            journal.query_direct_order(
                broker, "AddOrder", {}, assert_deadline=lambda _: None, recovery_boundary=BOUNDARY
            )
    assert calls == []
    assert journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope).unresolved_count() == 1


def test_unmarked_replacement_denied_if_runtime_still_requires_boundary(tmp_path, monkeypatch):
    blank = tmp_path / "replacement.db"
    journal.initialize_journal(blank, BOUNDARY.scope)
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(blank))
    calls = []
    broker = SimpleNamespace(broker_type="kraken", account_type="platform", user_id=None,
                             api=SimpleNamespace(query_private=lambda *args: calls.append(args)))
    with runtime_correlation_scope(intent_id="legacy"):
        with pytest.raises(journal.SubmissionDenied, match="could not commit"):
            journal.query_direct_order(
                broker, "AddOrder", {}, assert_deadline=lambda _: None, recovery_boundary=BOUNDARY
            )
    assert calls == [] and count(blank) == 0


def test_maker_to_market_retry_same_intent_stops_before_second_transport(fenced, monkeypatch):
    """Model the canonical fallback with the same correlation ID and fake broker only."""
    monkeypatch.setenv("NIJA_KRAKEN_SUBMISSION_JOURNAL_PATH", str(fenced))
    calls = []

    def fake_post_only_rejection(method, params):
        calls.append((method, params))
        return {"error": ["Synthetic post only rejection"]}

    broker = SimpleNamespace(
        broker_type="kraken", account_type="platform", user_id=None,
        api=SimpleNamespace(query_private=fake_post_only_rejection),
    )
    with runtime_correlation_scope(intent_id="fresh"):
        result = journal.query_direct_order(
            broker, "AddOrder", {"ordertype": "limit", "oflags": "post"},
            assert_deadline=lambda _: None, recovery_boundary=BOUNDARY,
        )
        assert "post only" in result["error"][0]
        with pytest.raises(journal.SubmissionDenied, match="already reserved"):
            journal.query_direct_order(
                broker, "AddOrder", {"ordertype": "market"},
                assert_deadline=lambda _: None, recovery_boundary=BOUNDARY,
            )
    assert len(calls) == 1
    assert journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope).unresolved_count() == 1


@pytest.mark.parametrize("edit", [
    "UPDATE source SET coverage_floor=1",
    "INSERT INTO source VALUES ('unreviewed','platform:kraken','review-epoch',1)",
    "DELETE FROM source",
    "INSERT INTO source SELECT * FROM source",
])
def test_changed_producer_inventory_cannot_pass_the_original_binding(fenced, edit):
    with closing(sqlite3.connect(fenced)) as db, db:
        db.execute(edit)
    j = journal.KrakenSubmissionJournal(fenced, BOUNDARY.scope, recovery_boundary=BOUNDARY)
    with pytest.raises(journal.SubmissionDenied, match="source_policy"):
        j.reserve("fresh")
    assert count(fenced) == 0
