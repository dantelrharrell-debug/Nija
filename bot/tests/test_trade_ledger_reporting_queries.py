"""Exercise the reporting API against a strictly disposable SQLite ledger."""
import csv
import io

import pytest

from bot.trade_ledger_db import TradeLedgerDB


@pytest.fixture
def database(tmp_path):
    ledger = TradeLedgerDB(str(tmp_path / "reporting.sqlite"))
    with ledger._get_connection() as db:
        for who, result in (("owner-a", 5), ("owner-b", -3)):
            db.execute(
                "INSERT INTO trade_ledger (timestamp,user_id,symbol,side,action,price,quantity,size_usd) "
                "VALUES ('2026-01-01',?,'BTC-USD','BUY','OPEN',1,1,1)", (who,),
            )
            db.execute(
                "INSERT INTO open_positions "
                "(position_id,user_id,symbol,side,entry_price,quantity,size_usd,entry_time) "
                "VALUES (?,?,'BTC-USD','long',1,1,1,'2026-01-01')", (who, who),
            )
            db.execute(
                "INSERT INTO completed_trades (position_id,user_id,symbol,side,entry_price,"
                "exit_price,quantity,size_usd,net_profit,total_fees,entry_time,exit_time) "
                "VALUES (?,?,'BTC-USD','long',1,2,1,1,?,1,'2026-01-01','2026-01-02')",
                (who, who, result),
            )
    return ledger


@pytest.mark.parametrize("table", ["trade_ledger", "open_positions", "completed_trades"])
def test_ledger_export_user_filter_is_literal_data(database, table):
    def users(owner=None):
        return {row["user_id"] for row in csv.DictReader(io.StringIO(database.export_to_csv(table, owner)))}

    assert users() == {"owner-a", "owner-b"}
    assert users("") == users()
    assert users("owner-a") == {"owner-a"}
    assert users("O'Reilly") == set()


def test_selects_only_supported_ledger_export_tables(database):
    with pytest.raises(ValueError, match="Invalid table"):
        database.export_to_csv("unregistered_table")


def test_ledger_statistics_keeps_account_scope_and_empty_behavior(database):
    summary = database.get_statistics()
    assert (summary["total_trades"], summary["total_pnl"], summary["open_positions"], summary["win_rate"]) == (2, 2, 2, 50)
    assert database.get_statistics("") == summary
    selected = database.get_statistics("owner-a")
    assert (selected["total_trades"], selected["total_pnl"], selected["open_positions"], selected["win_rate"]) == (1, 5, 1, 100)
    refused = database.get_statistics("O'Reilly")
    assert (refused["total_trades"], refused["total_pnl"], refused["open_positions"], refused["win_rate"]) == (0, None, 0, 0)
