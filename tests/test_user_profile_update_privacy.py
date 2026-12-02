"""Offline tests for privacy and transaction handling in user profile updates."""
import logging
import secrets
import sqlite3

import auth.user_database as database


def _rows(db):
    with sqlite3.connect(db.db_path) as conn:
        return conn.execute(
            "SELECT user_id, email, subscription_tier, password_hash, risk_acknowledged_at "
            "FROM users ORDER BY user_id"
        ).fetchall()


def _fixture(tmp_path):
    db = database.UserDatabase(str(tmp_path / "fixture.sqlite"))
    with sqlite3.connect(db.db_path) as conn:
        conn.executemany(
            "INSERT INTO users (user_id, email, subscription_tier, password_hash, "
            "created_at, updated_at, risk_acknowledged_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("fixture-owner", "old@example.invalid", "free", "not-a-password-hash", "now", "now", "past"),
                ("fixture-other", "other@example.invalid", "free", "other-placeholder", "now", "now", "other"),
            ],
        )
    return db


def test_profile_update_does_not_record_input_values_or_ignored_fields(tmp_path, caplog):
    db = _fixture(tmp_path)
    ignored_value = secrets.token_hex(16)
    with caplog.at_level(logging.INFO, logger="nija.auth.userdb"):
        assert db.update_user("fixture-owner", {
            "email": "private-user@example.invalid",
            "subscription_tier": "pro",
            "risk_acknowledged_at": None,
            "password_hash": ignored_value,
        })
    assert _rows(db) == [
        ("fixture-other", "other@example.invalid", "free", "other-placeholder", "other"),
        ("fixture-owner", "private-user@example.invalid", "pro", "not-a-password-hash", None),
    ]
    assert "private-user@example.invalid" not in caplog.text
    assert ignored_value not in caplog.text
    assert "fixture-owner" not in caplog.text


def test_profile_update_with_no_allowed_fields_never_opens_db(tmp_path, monkeypatch):
    db = _fixture(tmp_path)
    calls = []

    def connect(*args, **kwargs):
        calls.append(args)
        raise AssertionError("a no-op should not open a database")

    monkeypatch.setattr(database.sqlite3, "connect", connect)
    ignored_value = secrets.token_hex(16)
    assert db.update_user("fixture-owner", {"password_hash": ignored_value}) is False
    assert not calls


def test_profile_update_constraint_failure_rolls_back(tmp_path, caplog):
    db = _fixture(tmp_path)
    before = _rows(db)
    with caplog.at_level(logging.WARNING, logger="nija.auth.userdb"):
        assert db.update_user("fixture-owner", {
            "email": "other@example.invalid", "subscription_tier": "pro",
        }) is False
    assert _rows(db) == before
    assert "other@example.invalid" not in caplog.text


def test_profile_update_missing_user_does_not_mutate_other_user(tmp_path):
    db = _fixture(tmp_path)
    before = _rows(db)
    assert db.update_user("missing-fixture", {"subscription_tier": "pro"}) is False
    assert _rows(db) == before


def test_database_exception_text_is_not_logged(tmp_path, monkeypatch, caplog):
    db = _fixture(tmp_path)

    def connect(*args, **kwargs):
        raise sqlite3.OperationalError("local-path-and-input-marker")

    monkeypatch.setattr(database.sqlite3, "connect", connect)
    assert db.update_user("fixture-owner", {"email": "local@example.invalid"}) is False
    assert "OperationalError" in caplog.text
    assert "local-path-and-input-marker" not in caplog.text
