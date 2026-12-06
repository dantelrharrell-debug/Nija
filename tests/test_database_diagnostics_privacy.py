"""Database errors should not escape through diagnostics or routine logs."""
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlalchemy.exc import OperationalError

from database import db_connection


def test_driver_details_stay_out_of_health_and_logs(monkeypatch, caplog):
    internal = "synthetic private driver detail"
    engine = MagicMock()
    engine.connect.side_effect = OperationalError("SELECT 1", {}, RuntimeError(internal))
    monkeypatch.setattr(db_connection, "_engine", engine)

    assert db_connection.check_database_health() == {
        "healthy": False,
        "error": "Database health check failed",
    }
    assert db_connection.test_connection() is False
    assert internal not in caplog.text


def test_control_center_health_reports_database_failure_without_details(monkeypatch):
    # Stub unrelated application imports; no exchange client is initialized.
    for name, method in (
        ("controls", "get_hard_controls"),
        ("bot.user_pnl_tracker", "get_user_pnl_tracker"),
        ("bot.user_risk_manager", "get_user_risk_manager"),
        ("bot.command_center_metrics", "get_command_center_metrics"),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**{method: lambda: None}))
    monkeypatch.delitem(sys.modules, "control_center_api", raising=False)
    module = importlib.import_module("control_center_api")

    engine = MagicMock()
    engine.pool.size.return_value = 5
    engine.pool.checkedin.return_value = 4
    engine.pool.overflow.return_value = 0
    monkeypatch.setattr(db_connection, "_engine", engine)
    monkeypatch.setattr(module, "DATABASE_AVAILABLE", True)
    client = module.create_control_center_api().test_client()
    try:
        healthy = client.get("/api/control-center/health")
        assert healthy.get_json()["status"] == "healthy"
        internal = "synthetic private driver detail"
        engine.connect.side_effect = RuntimeError(internal)
        degraded = client.get("/api/control-center/health")
        assert degraded.get_json()["status"] == "degraded"
        assert degraded.get_json()["components"]["database"]["healthy"] is False
        assert internal not in degraded.get_data(as_text=True)
    finally:
        sys.modules.pop("control_center_api", None)


def test_initialization_failure_does_not_print_details(monkeypatch, caplog, capsys):
    import init_database

    internal = "synthetic private connection detail"

    def fail(**kwargs):
        raise RuntimeError(internal)

    monkeypatch.setattr(sys, "argv", ["init_database.py"])
    monkeypatch.setattr(init_database, "init_database", fail)
    monkeypatch.setattr(init_database, "close_database", lambda: None)
    assert init_database.main() == 1
    assert internal not in caplog.text
    assert internal not in capsys.readouterr().err
