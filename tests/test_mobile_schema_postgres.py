"""Run mobile schema migrations against a real, isolated PostgreSQL database.

Set NIJA_MIGRATION_TEST_DATABASE_URL to a disposable database whose name
contains "test"; every scenario drops and recreates its public schema. For
backup/restore, NIJA_PG_DUMP and NIJA_PSQL may name client commands (default
``pg_dump``/``psql``); a ``<db>_restore`` database is created next to it.
"""
from __future__ import annotations

import os
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

URL = os.environ.get("NIJA_MIGRATION_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="isolated PostgreSQL not configured")

ROOT = Path(__file__).resolve().parents[1]
EDUCATION = {"education_mode", "consented_to_live_trading"}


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
    sa = pytest.importorskip("sqlalchemy")
    _import_installed_alembic()
    url = sa.engine.make_url(URL)
    if url.get_backend_name() != "postgresql" or "test" not in (url.database or ""):
        pytest.fail("refusing to migrate a database whose name lacks 'test'")
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = URL  # alembic/env.py resolves its own URL
    engine = sa.create_engine(url)
    try:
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


def test_backup_restores_into_fresh_database_at_merge(pg):
    sa, engine, module = pg
    dump = shlex.split(os.environ.get("NIJA_PG_DUMP", "pg_dump"))
    psql = shlex.split(os.environ.get("NIJA_PSQL", "psql"))
    if not shutil.which(dump[0]) or not shutil.which(psql[0]):
        pytest.skip("PostgreSQL client tools unavailable")
    _reset(sa, engine)
    _upgrade(engine, "001_initial")
    _add_user(sa, engine)
    _prepare(engine, module)
    url = engine.url
    restore_name = f"{url.database}_restore"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{restore_name}"'))
        conn.execute(sa.text(f'CREATE DATABASE "{restore_name}"'))
    backup = subprocess.run([*dump, "--no-owner", "-d", url.database], check=True,
                            capture_output=True, timeout=120).stdout
    subprocess.run([*psql, "-v", "ON_ERROR_STOP=1", "-q", "-d", restore_name],
                   input=backup, check=True, capture_output=True, timeout=120)
    restored = sa.create_engine(url.set(database=restore_name))
    try:
        _prepare(restored, module)
        assert _heads(restored) == {"mobile_schema_merge"}
        assert _users(sa, restored) == [("legacy-user", True, False)]
    finally:
        restored.dispose()
