"""Offline checks of the isolated TIQ72 preview migration boundary."""
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch
from urllib.parse import urlunsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import migrate_tiq72_preview_rate_limit_test as runner  # noqa: E402


def settings():
    return {
        "RENDER_SERVICE_ID": runner.TARGET,
        "STRIPE_LIVE_MODE": "false",
        "TIQ72_LIVE_PAYMENTS_ENABLED": "false",
        "TIQ72_TEST_DATABASE_URL": urlunsplit(("postgresql", runner.USER + ":fixture@" + runner.HOST, "/" + runner.DB, "", "")),
        "NIJA_TIQ72_ISOLATED_BACKUP_RESTORE_VERIFIED": "APPROVED",
        "NIJA_TIQ72_PREVIEW_RATE_LIMIT_SCHEMA_APPROVAL": runner.SCHEMA_DIGEST,
    }


@pytest.fixture
def fake():
    db = MagicMock()
    cursor = db.cursor.return_value.__enter__.return_value
    inventory = [("public", table) for table in runner.TABLES]
    cursor.fetchone.side_effect = [(runner.DB, runner.USER, "public"), (True,)]
    cursor.fetchall.side_effect = [
        inventory,
        inventory + [("public", runner.LIMITER_TABLE)],
    ]
    with patch.object(runner, "schema_contract_verified", return_value=True) as verified:
        yield db, cursor, verified


@pytest.mark.parametrize("key", [
    "RENDER_SERVICE_ID", "STRIPE_LIVE_MODE", "TIQ72_LIVE_PAYMENTS_ENABLED",
    "TIQ72_TEST_DATABASE_URL", "NIJA_TIQ72_ISOLATED_BACKUP_RESTORE_VERIFIED",
    "NIJA_TIQ72_PREVIEW_RATE_LIMIT_SCHEMA_APPROVAL",
])
def test_missing_apply_gate_never_connects(key):
    env = settings()
    env.pop(key)
    connect = MagicMock()
    with pytest.raises(runner.MigrationDenied):
        runner.migrate(env, apply=True, connect=connect)
    connect.assert_not_called()


def test_changed_sql_never_connects(tmp_path, monkeypatch):
    sql = tmp_path / "changed.sql"
    sql.write_bytes(runner.SCHEMA.read_bytes() + b"\n")
    monkeypatch.setattr(runner, "SCHEMA", sql)
    connect = MagicMock()
    with pytest.raises(runner.MigrationDenied, match="reviewed_schema_digest_mismatch"):
        runner.migrate(settings(), apply=True, connect=connect)
    connect.assert_not_called()


def test_preflight_is_readonly(fake):
    db, cursor, _ = fake
    assert runner.migrate(settings(), connect=lambda *_a, **_k: db) == "core_ready_no_changes"
    db.set_session.assert_called_once_with(readonly=True, autocommit=False)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    assert not any("CREATE TABLE" in call.args[0] for call in cursor.execute.call_args_list)


def test_apply_commits_only_after_inventory_and_privileges(fake):
    db, cursor, _ = fake
    assert runner.migrate(settings(), apply=True, connect=lambda *_a, **_k: db) == (
        "isolated_preview_rate_limit_installed"
    )
    ddl = [call.args[0] for call in cursor.execute.call_args_list if "CREATE TABLE" in call.args[0]]
    assert len(ddl) == 1
    assert "BEGIN;" not in ddl[0] and "COMMIT;" not in ddl[0]
    db.commit.assert_called_once()
    db.rollback.assert_not_called()


@pytest.mark.parametrize("defect", ["identity", "inventory", "core", "privileges"])
def test_failure_rolls_back(fake, defect):
    db, cursor, verified = fake
    if defect == "identity":
        cursor.fetchone.side_effect = [("wrong", runner.USER, "public")]
    elif defect == "inventory":
        cursor.fetchall.side_effect = [[("public", runner.LIMITER_TABLE)]]
    elif defect == "core":
        verified.return_value = False
    else:
        cursor.fetchone.side_effect = [(runner.DB, runner.USER, "public"), (False,)]
    with pytest.raises(runner.MigrationDenied):
        runner.migrate(settings(), apply=True, connect=lambda *_a, **_k: db)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    db.close.assert_called_once()
