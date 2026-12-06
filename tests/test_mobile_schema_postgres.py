"""Run mobile schema migrations against a real, isolated PostgreSQL database.

Set NIJA_MIGRATION_TEST_DATABASE_URL to a disposable loopback database whose
name ends in ``_test``; every scenario drops and recreates its public schema.
Set NIJA_REQUIRE_MIGRATION_DB=1 (as CI does) to fail instead of skipping when
the database or PostgreSQL client tools are unavailable. NIJA_PG_DUMP and
NIJA_PSQL may name client commands (default ``pg_dump``/``psql``); a
``<db>_restore`` database is created next to it.
"""
from __future__ import annotations

import os
import re
import runpy
import shlex
import shutil
import subprocess  # nosec B404 # Fixed pg_dump/psql argument lists against the disposable database.
import sys
from pathlib import Path

import pytest

URL = os.environ.get("NIJA_MIGRATION_TEST_DATABASE_URL", "")
REQUIRED = os.environ.get("NIJA_REQUIRE_MIGRATION_DB") == "1"
pytestmark = pytest.mark.skipif(not URL and not REQUIRED, reason="isolated PostgreSQL not configured")

ROOT = Path(__file__).resolve().parents[1]
EDUCATION = {"education_mode", "consented_to_live_trading"}
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DISPOSABLE_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}_test")
# Tables a disposable migration database may already hold from earlier runs.
KNOWN_TABLES = frozenset({
    "alembic_version", "users", "broker_credentials", "user_permissions",
    "trading_instances", "positions", "trades", "daily_statistics",
})
APP_DATABASE_VARIABLES = ("DATABASE_URL", "POSTGRES_URL", "DATABASE_PRIVATE_URL")


def _unavailable(reason):
    if REQUIRED:
        pytest.fail(f"required migration database check unavailable: {reason}")
    pytest.skip(reason)


def require_disposable_url(sa, raw_url, environ):
    """Reject any URL that is not an obvious, isolated, disposable test database."""
    url = sa.engine.make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("migration tests require PostgreSQL")
    if not DISPOSABLE_NAME.fullmatch(url.database or ""):
        raise ValueError("database name must match [a-z][a-z0-9_]*_test")
    if (url.host or "") not in LOOPBACK_HOSTS:
        raise ValueError("migration tests only run against a loopback database")
    for name in APP_DATABASE_VARIABLES:
        configured = environ.get(name)
        if configured and configured != raw_url:
            raise ValueError(f"{name} is set to another database; unset it for migration tests")
    return url


def require_disposable_connection(sa, engine, database):
    """Confirm the server-side identity and refuse databases holding unknown tables."""
    with engine.connect() as conn:
        if conn.execute(sa.text("SELECT current_database()")).scalar() != database:
            raise ValueError("connected database differs from the configured test database")
        tables = set(conn.execute(sa.text(
            "SELECT table_schema || '.' || table_name FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")).scalars())
    unknown = {name for name in tables if name.removeprefix("public.") not in KNOWN_TABLES}
    if unknown:
        raise ValueError("test database holds unrecognized tables; refusing to reset it")


def _import_installed_alembic():
    """The repository's alembic/ directory would otherwise shadow the package."""
    for name in [n for n in sys.modules if n == "alembic" or n.startswith("alembic.")]:
        del sys.modules[name]
    saved = sys.path[:]
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]
    try:
        pytest.importorskip("alembic.command")
        pytest.importorskip("alembic.migration")
    finally:
        sys.path[:] = saved


@pytest.fixture(scope="module")
def pg():
    if not URL:
        _unavailable("NIJA_MIGRATION_TEST_DATABASE_URL is not set")
    sa = pytest.importorskip("sqlalchemy")
    _import_installed_alembic()
    try:
        url = require_disposable_url(sa, URL, os.environ)
    except ValueError as exc:
        pytest.fail(f"refusing to migrate: {exc}")
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = URL  # alembic/env.py resolves its own URL
    engine = sa.create_engine(url)
    try:
        try:
            require_disposable_connection(sa, engine, url.database)
        except ValueError as exc:
            pytest.fail(f"refusing to migrate: {exc}")
        yield sa, engine, runpy.run_path(str(ROOT / "scripts/prepare_mobile_schema.py"))
    finally:
        engine.dispose()
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous


def _reset(sa, engine):
    with engine.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))


def _upgrade(engine, *targets):
    from alembic import command
    from alembic.config import Config
    with engine.begin() as conn:
        config = Config(str(ROOT / "alembic.ini"), attributes={"connection": conn})
        config.set_main_option("script_location", str(ROOT / "alembic"))
        for target in targets:
            command.upgrade(config, target)


def _heads(engine):
    from alembic.migration import MigrationContext
    with engine.connect() as conn:
        return set(MigrationContext.configure(conn).get_current_heads())


def _prepare(engine, module):
    with engine.begin() as conn:
        module["prepare_schema"](conn)


def _columns(sa, engine):
    return {column["name"] for column in sa.inspect(engine).get_columns("users")}


def _add_user(sa, engine):
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO users (user_id, email, password_hash) "
            "VALUES ('legacy-user', 'legacy@example.invalid', 'synthetic-hash')"))


def _users(sa, engine):
    with engine.connect() as conn:
        return conn.execute(sa.text(
            "SELECT user_id, education_mode, consented_to_live_trading FROM users")).all()


def test_identity_guard_rejects_non_disposable_targets():
    sa = pytest.importorskip("sqlalchemy")
    good = "postgresql://ci@127.0.0.1:5432/nija_migration_test"
    assert require_disposable_url(sa, good, {}).database == "nija_migration_test"
    assert require_disposable_url(sa, good, {"DATABASE_URL": good}).host == "127.0.0.1"
    rejected = [
        ("sqlite:///nija_migration_test", {}),
        ("postgresql://ci@127.0.0.1/nija", {}),
        ("postgresql://ci@127.0.0.1/test_nija_prod", {}),
        ("postgresql://ci@127.0.0.1/nija_test_prod", {}),
        ("postgresql://ci@db.example.com/nija_migration_test", {}),
        ("postgresql://ci@10.0.0.5/nija_migration_test", {}),
        (good, {"DATABASE_URL": "postgresql://app@127.0.0.1/nija"}),
        (good, {"POSTGRES_URL": "postgresql://app@127.0.0.1/nija"}),
    ]
    for url, environ in rejected:
        with pytest.raises(ValueError):
            require_disposable_url(sa, url, environ)


def test_connection_guard_refuses_unrecognized_tables(pg):
    sa, engine, _ = pg
    _reset(sa, engine)
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE operator_data (id integer)"))
    try:
        with pytest.raises(ValueError):
            require_disposable_connection(sa, engine, engine.url.database)
        with pytest.raises(ValueError):
            require_disposable_connection(sa, engine, "another_test")
    finally:
        _reset(sa, engine)
    require_disposable_connection(sa, engine, engine.url.database)


def test_fresh_empty_database_prepares_to_merge(pg):
    sa, engine, module = pg
    _reset(sa, engine)
    _prepare(engine, module)
    assert _heads(engine) == {"mobile_schema_merge"}
    assert EDUCATION <= _columns(sa, engine)


@pytest.mark.parametrize("order", [
    ("001_initial", "add_education_mode", "mobile_schema_merge"),
    ("add_education_mode", "001_initial", "mobile_schema_merge"),
])
def test_both_root_orders_reach_merge_with_education_columns(pg, order):
    sa, engine, _ = pg
    _reset(sa, engine)
    _upgrade(engine, *order)
    assert _heads(engine) == {"mobile_schema_merge"}
    assert EDUCATION <= _columns(sa, engine)


@pytest.mark.parametrize("legacy", [("001_initial",), ("001_initial", "add_education_mode")])
def test_legacy_databases_upgrade_and_keep_rows(pg, legacy):
    sa, engine, module = pg
    _reset(sa, engine)
    _upgrade(engine, *legacy)
    _add_user(sa, engine)
    _prepare(engine, module)
    assert _heads(engine) == {"mobile_schema_merge"}
    assert _users(sa, engine) == [("legacy-user", True, False)]


def test_unversioned_init_sql_schema_is_refused(pg):
    sa, engine, module = pg
    _reset(sa, engine)
    with engine.begin() as conn:
        conn.exec_driver_sql((ROOT / "init.sql").read_text())
    with pytest.raises(module["SchemaReviewRequired"]):
        _prepare(engine, module)
    assert _heads(engine) == set()


def _client_tools():
    dump = shlex.split(os.environ.get("NIJA_PG_DUMP", "pg_dump"))
    psql = shlex.split(os.environ.get("NIJA_PSQL", "psql"))
    if not shutil.which(dump[0]) or not shutil.which(psql[0]):
        _unavailable("PostgreSQL client tools unavailable")
    return dump, psql


def _schema_dump(dump, database):
    command = [*dump, "--schema-only", "--no-owner", "--no-privileges", "-d", database]
    text = subprocess.run(command, check=True, capture_output=True,  # nosec B603 # fixed args
                          timeout=120).stdout.decode()
    # Compare statements only: comments vary with how the public schema was
    # created, and pg_dump >= 17.6 emits a random per-dump \restrict key.
    return [line for line in text.splitlines()
            if line.strip() and not line.startswith(("--", "\\restrict", "\\unrestrict"))]


def _snapshot(sa, engine):
    """Return the revision heads, table set and exact per-table row counts."""
    tables = sorted(sa.inspect(engine).get_table_names())
    with engine.connect() as conn:
        # Table names come from the disposable database's own catalog.
        counts = {name: conn.execute(sa.text(f'SELECT count(*) FROM "{name}"')).scalar()  # nosec B608
                  for name in tables}
    return _heads(engine), counts


def verify_restore(sa, dump, source, restored):
    """Fail unless the restored database matches the source before any migration."""
    if _snapshot(sa, restored) != _snapshot(sa, source):
        raise AssertionError("restored revision, tables or row counts differ from the backup source")
    if _schema_dump(dump, restored.url.database) != _schema_dump(dump, source.url.database):
        raise AssertionError("restored schema differs from the backup source")


def _restore_into_fresh_database(sa, engine, psql, backup):
    restore_name = f"{engine.url.database}_restore"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{restore_name}"'))
        conn.execute(sa.text(f'CREATE DATABASE "{restore_name}"'))
    command = [*psql, "-v", "ON_ERROR_STOP=1", "--single-transaction", "-q", "-d", restore_name]
    subprocess.run(command, input=backup, check=True,  # nosec B603 # fixed args
                   capture_output=True, timeout=120)
    return sa.create_engine(engine.url.set(database=restore_name))


def _legacy_backup(sa, engine, dump):
    _reset(sa, engine)
    _upgrade(engine, "001_initial")
    _add_user(sa, engine)
    command = [*dump, "--no-owner", "--no-privileges", "-d", engine.url.database]
    return subprocess.run(command, check=True, capture_output=True,  # nosec B603 # fixed args
                          timeout=120).stdout


def test_backup_restore_is_verified_before_migrating_restored_copy(pg):
    sa, engine, module = pg
    dump, psql = _client_tools()
    backup = _legacy_backup(sa, engine, dump)
    restored = _restore_into_fresh_database(sa, engine, psql, backup)
    try:
        verify_restore(sa, dump, engine, restored)
        assert _heads(restored) == {"001_initial"}
        _prepare(restored, module)
        assert _heads(restored) == {"mobile_schema_merge"}
        assert _users(sa, restored) == [("legacy-user", True, False)]
    finally:
        restored.dispose()


def test_incomplete_restore_is_detected_before_migration(pg):
    sa, engine, module = pg
    dump, psql = _client_tools()
    backup = _legacy_backup(sa, engine, dump).decode()
    # Drop the users data block, as a truncated or partial restore would.
    start = backup.index("COPY public.users ")
    end = backup.index("\\.\n", start) + len("\\.\n")
    restored = _restore_into_fresh_database(sa, engine, psql, (backup[:start] + backup[end:]).encode())
    try:
        with pytest.raises(AssertionError):
            verify_restore(sa, dump, engine, restored)
        # Migrating first would still reach the merge head, which is why the
        # verification has to run before any migration.
        _prepare(restored, module)
        assert _heads(restored) == {"mobile_schema_merge"}
        assert _users(sa, restored) == []
    finally:
        restored.dispose()
