"""Verify PostgreSQL connection URL handling without connecting to a server."""

import pytest
from sqlalchemy.engine import make_url

from database.db_connection import get_database_url


def test_component_credentials_round_trip_reserved_characters(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    username = "service@local"
    credential = "/:@?#%".join(("example", "credential"))
    monkeypatch.setenv("POSTGRES_USER", username)
    monkeypatch.setenv("POSTGRES_PASSWORD", credential)
    monkeypatch.setenv("POSTGRES_HOST", "::1")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    monkeypatch.setenv("POSTGRES_DB", "nija_test")

    url = make_url(get_database_url())

    assert (url.username, url.password) == (username, credential)
    assert (url.host, url.port, url.database) == ("::1", 5433, "nija_test")


def test_invalid_component_port_reports_without_value(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture")
    monkeypatch.setenv("POSTGRES_PORT", "invalid-port")

    with pytest.raises(ValueError, match=r"^POSTGRES_PORT must be an integer\.$"):
        get_database_url()


def test_explicit_url_preserves_escaped_credentials_and_query(monkeypatch):
    supplied = "postgres://sample:" + "%25%40" + "@localhost:5433/test?sslmode=require"
    monkeypatch.setenv("DATABASE_URL", supplied)
    assert get_database_url() == supplied.replace("postgres://", "postgresql://", 1)


def test_component_password_is_still_required(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(ValueError, match="POSTGRES_PASSWORD environment variable is required"):
        get_database_url()
