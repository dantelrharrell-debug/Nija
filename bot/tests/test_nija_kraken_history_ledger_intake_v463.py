"""Offline-only Kraken v441 receipt / pending-close intake contract tests."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing

import pytest

from scripts.nija_kraken_history_ledger_intake_v463 import inspect_intake
from scripts.nija_kraken_readonly_history_collector_v441 import collect_history


def _broker_read(endpoint, params):
    if endpoint == "Balance":
        return {"error": [], "result": {"ZUSD": "100.00"}}
    if endpoint == "OpenOrders":
        assert params["with_cursor"] is True
        return {"error": [], "result": {"open": {}, "cursor": {"next": ""}}}
    field = {"TradesHistory": "trades", "ClosedOrders": "closed", "Ledgers": "ledger"}[endpoint]
    rows = {
        "trades": {"trade-1": {"ordertxid": "CLOSE-1", "pair": "ETHUSD",
                                "type": "sell", "vol": "0.01", "cost": "25.0", "fee": "0.05"}},
        "closed": {"CLOSE-1": {"status": "closed", "vol_exec": "0.01", "fee": "0.05"}},
        "ledger": {"ledger-1": {"refid": "trade-1", "type": "trade"}},
    }
    assert params == {
        "TradesHistory": {"ofs": 0, "consolidate_taker": False},
        "ClosedOrders": {"ofs": 0, "trades": True, "consolidate_taker": False},
        "Ledgers": {"ofs": 0},
    }[endpoint]
    return {"error": [], "result": {"count": 1, field: rows[field]}}


@pytest.fixture
def sample(tmp_path):
    source = tmp_path / "recovery.evidence.json"
    ledger = tmp_path / "ledger.db"
    with sqlite3.connect(ledger) as con:
        for table in ("trade_ledger", "open_positions", "completed_trades"):
            con.execute('CREATE TABLE "' + table + '" (id INTEGER PRIMARY KEY)')
        con.execute(
            "CREATE TABLE pending_kraken_closes (broker TEXT, account_scope TEXT, "
            "order_id TEXT, state TEXT)"
        )
        con.execute("INSERT INTO pending_kraken_closes VALUES (?,?,?,?)",
                    ("kraken", "platform:kraken", "CLOSE-1", "pending"))
        con.execute("INSERT INTO pending_kraken_closes VALUES (?,?,?,?)",
                    ("kraken", "platform:kraken", "CLOSE-2", "pending"))
        con.execute("INSERT INTO pending_kraken_closes VALUES (?,?,?,?)",
                    ("kraken", "user:other:kraken", "CLOSE-USER", "pending"))
    start = time.time()
    evidence = collect_history(
        _broker_read, account_scope="platform:kraken", max_pages=2,
        include_balance=True, include_open_orders=True,
    )
    document = {
        "request_id": "a" * 32,
        "collection_succeeded": True, "trading_authorized": False,
        "collection_started_at": start, "collection_finished_at": time.time(),
        "evidence": evidence,
    }
    source.write_text(json.dumps(document), encoding="utf-8")
    source.chmod(0o600)
    return source, ledger, document


def _rewrite(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


def test_intake_counts_exact_ids_without_reconciling_or_writing(sample):
    source, ledger, _ = sample
    original_hash = hashlib.sha256(ledger.read_bytes()).hexdigest()
    report = inspect_intake(source, ledger, "platform:kraken")
    assert report["status"] == "READ_ONLY_INTAKE_COMPLETE"
    assert report["receipt_integrity_consistent"] is True
    assert report["pending_confirmed_closes"] == 2
    assert report["closed_order_ids_present"] == 1
    assert report["trade_order_ids_present"] == 1
    assert report["both_order_and_trade_ids_present"] == 1
    assert report["pending_closes_still_unresolved"] == 2
    for field in (
        "authenticated_account_owner_certified", "fills_and_fees_reconciled",
        "protective_exits_broker_verified", "offhost_backup_restore_certified",
        "execution_ready", "execution_authority", "authorizes_orders",
        "writes_performed",
    ):
        assert report[field] is False
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == original_hash


def test_intake_keeps_one_ledger_snapshot_across_concurrent_commit(sample, monkeypatch):
    source, ledger, _ = sample
    connect = sqlite3.connect
    with closing(connect(ledger)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)

        def add_pending_close(statement):
            if statement.startswith("SELECT order_id FROM pending_kraken_closes"):
                writer.execute(
                    "INSERT INTO pending_kraken_closes VALUES (?,?,?,?)",
                    ("kraken", "platform:kraken", "CLOSE-3", "pending"),
                )
                writer.commit()

        def connect_reader(*args, **kwargs):
            reader = connect(*args, **kwargs)
            reader.set_trace_callback(add_pending_close)
            return reader

        monkeypatch.setattr(sqlite3, "connect", connect_reader)
        report = inspect_intake(source, ledger, "platform:kraken")
        assert writer.execute("SELECT COUNT(*) FROM pending_kraken_closes").fetchone() == (4,)
        assert report["status"] == "READ_ONLY_INTAKE_COMPLETE"
        assert report["pending_confirmed_closes"] == 2
        assert report["authorizes_orders"] is False


def test_payload_tamper_does_not_gain_identity_or_proof(sample):
    source, ledger, document = sample
    document["evidence"]["history"]["closed"]["CLOSE-1"]["status"] = "not-closed"
    _rewrite(source, document)
    report = inspect_intake(source, ledger, "platform:kraken")
    assert report["status"] == "FAILED_CLOSED"
    assert report["failure_code"] == "receipt_digest_mismatch"
    assert report["execution_authority"] is False


@pytest.mark.parametrize("empty_history", [False, True])
def test_exact_receipt_reports_matching_and_missing_ledger_references(sample, tmp_path, empty_history):
    source, ledger, document = sample
    if empty_history:
        document["evidence"]["history"] = {key: {} for key in ("trades", "closed", "ledger")}
        envelope = {key: document["evidence"][key] for key in (
            "account_scope_asserted_by_caller", "history", "balance",
            "open_orders", "open_orders_observations",
        )}
        document["evidence"]["evidence_sha256"] = hashlib.sha256(
            json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        _rewrite(source, document)
    exact = tmp_path / "exact.evidence.json"
    _rewrite(exact, {
        "account_scope": "platform:kraken", "collection_succeeded": True, "trading_authorized": False,
        "evidence": {
            "exact_trade_links_read": True,
            "orders": {
                "CLOSE-1": {"trades": ["trade-1"]},
                "CLOSE-2": {"trades": ["trade-later", "trade-no-refs"]},
            },
            "trades": {
                "trade-1": {"ordertxid": "CLOSE-1", "ledgers": ["ledger-1", "ledger-missing"]},
                "trade-later": {"ordertxid": "CLOSE-2", "ledgers": ["ledger-1"]},
                "trade-no-refs": {"ordertxid": "CLOSE-2"},
            },
        },
    })
    report = inspect_intake(source, ledger, "platform:kraken", exact_receipt_path=exact)
    assert report["status"] == "READ_ONLY_INTAKE_COMPLETE"
    assert report["exact_ledger_references"] == {
        "matching": 0 if empty_history else 1,
        "missing": 3 if empty_history else 1,
        "conflicting": 0 if empty_history else 1,
        "fills_absent_from_history": 3 if empty_history else 2,
        "fills_without_ledger_references": 1,
    }
    assert report["pending_closes_still_unresolved"] == 2
    assert report["fills_and_fees_reconciled"] is False
    assert report["authorizes_orders"] is False
    assert "ledger-missing" not in json.dumps(report)


def test_exact_receipt_from_other_scope_is_rejected(sample, tmp_path):
    source, ledger, _ = sample
    exact = tmp_path / "exact.evidence.json"
    _rewrite(exact, {
        "account_scope": "user:other:kraken", "collection_succeeded": True, "trading_authorized": False,
        "evidence": {"exact_trade_links_read": True, "orders": {}, "trades": {}},
    })
    report = inspect_intake(source, ledger, "platform:kraken", exact_receipt_path=exact)
    assert report["status"] == "FAILED_CLOSED"
    assert report["failure_code"] == "exact_receipt_scope_or_outcome_invalid"


@pytest.mark.parametrize("scenario", [
    "missing_from_same_order", "missing_from_another_order", "belongs_to_another_order",
    "invalid_reference", "duplicate_reference",
])
def test_exact_receipt_cannot_omit_or_mislink_order_listed_fills(sample, tmp_path, scenario):
    source, ledger, _ = sample
    ledger_hash = hashlib.sha256(ledger.read_bytes()).hexdigest()
    exact = tmp_path / "exact.evidence.json"
    orders = {"CLOSE-1": {"trades": ["trade-1"]}}
    trades = {"trade-1": {"ordertxid": "CLOSE-1", "ledgers": ["ledger-1"]}}
    if scenario == "missing_from_same_order":
        orders["CLOSE-1"]["trades"].append("trade-absent")
    elif scenario == "missing_from_another_order":
        orders["CLOSE-2"] = {"trades": ["trade-absent"]}
    elif scenario == "belongs_to_another_order":
        orders["CLOSE-1"]["trades"].append("trade-2")
        orders["CLOSE-2"] = {"trades": ["trade-2"]}
        trades["trade-2"] = {"ordertxid": "CLOSE-2", "ledgers": []}
    elif scenario == "invalid_reference":
        orders["CLOSE-1"]["trades"].append({"not": "a fill identifier"})
    else:
        orders["CLOSE-1"]["trades"].append("trade-1")
    _rewrite(exact, {
        "account_scope": "platform:kraken", "collection_succeeded": True, "trading_authorized": False,
        "evidence": {"exact_trade_links_read": True, "orders": orders, "trades": trades},
    })

    report = inspect_intake(source, ledger, "platform:kraken", exact_receipt_path=exact)
    assert report["status"] == "FAILED_CLOSED"
    assert report["failure_code"] == "exact_receipt_order_link_invalid"
    assert "exact_ledger_references" not in report
    assert report["fills_and_fees_reconciled"] is False
    assert report["authorizes_orders"] is False
    assert "trade-absent" not in json.dumps(report)
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == ledger_hash


def test_self_claimed_authenticated_certification_rejected(sample):
    source, ledger, document = sample
    document["evidence"]["ledger_links_verified"] = True
    _rewrite(source, document)
    report = inspect_intake(source, ledger, "platform:kraken")
    assert report["failure_code"] == "receipt_provenance_invalid"
    assert report["authorizes_orders"] is False


def test_cross_account_receipt_rejected(sample):
    source, ledger, _ = sample
    assert inspect_intake(source, ledger, "user:other:kraken")["failure_code"] == "receipt_scope_mismatch"
    assert inspect_intake(source, ledger, "platform: kraken")["failure_code"] == "account_scope_invalid"


def test_world_readable_or_symlink_receipt_rejected(sample, tmp_path):
    source, ledger, _ = sample
    source.chmod(0o644)
    assert inspect_intake(source, ledger, "platform:kraken")["failure_code"] == "receipt_not_private_regular"
    source.chmod(0o600)
    link = tmp_path / "alias.json"
    link.symlink_to(source)
    assert inspect_intake(link, ledger, "platform:kraken")["failure_code"] == "receipt_location_invalid"


def test_missing_ledger_table_denied(sample):
    source, ledger, _ = sample
    with sqlite3.connect(ledger) as con:
        con.execute("DROP TABLE pending_kraken_closes")
    assert inspect_intake(source, ledger, "platform:kraken")["failure_code"] == "ledger_schema_missing"


def test_missing_trade_order_reference_denied(sample):
    source, ledger, document = sample
    document["evidence"]["history"]["trades"]["trade-1"].pop("ordertxid")
    envelope = {key: document["evidence"][key] for key in (
        "account_scope_asserted_by_caller", "history", "balance",
        "open_orders", "open_orders_observations",
    )}
    document["evidence"]["evidence_sha256"] = hashlib.sha256(
        json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False)
        .encode("utf-8")
    ).hexdigest()
    _rewrite(source, document)
    assert inspect_intake(source, ledger, "platform:kraken")["failure_code"] == "trade_order_identity_invalid"


def test_duplicate_receipt_keys_denied(sample):
    source, ledger, _ = sample
    source.write_text('{"request_id":"a","request_id":"b"}', encoding="utf-8")
    source.chmod(0o600)
    assert inspect_intake(source, ledger, "platform:kraken")["failure_code"] == "receipt_duplicate_key"
