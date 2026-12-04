"""Prepare the mobile API schema without adopting unverified revision history."""
from pathlib import Path
import sys

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Boolean, create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.db_connection import get_database_url
from database.models import Base

INITIAL = "001_initial"
EDUCATION = "add_education_mode"
MERGED = "mobile_schema_merge"
BASE_TABLES = frozenset({
    "users", "broker_credentials", "user_permissions", "trading_instances",
    "positions", "trades", "daily_statistics",
})
EDUCATION_COLUMNS = {"education_mode": "true", "consented_to_live_trading": "false"}


class SchemaReviewRequired(RuntimeError):
    """The database does not match a supported starting state."""


def upgrade_plan(heads, has_app_objects):
    """Select explicit targets; never stamp a schema that already has objects."""
    if not heads and not has_app_objects:
        return (INITIAL, EDUCATION, MERGED)
    if heads == {INITIAL}:
        return (EDUCATION, MERGED)
    if heads == {INITIAL, EDUCATION}:
        return (MERGED,)
    if heads == {MERGED}:
        return ()
    raise SchemaReviewRequired("Database revision history requires explicit schema review.")


def prepare_schema(connection):
    if connection.dialect.name != "postgresql":
        raise SchemaReviewRequired("Mobile schema preparation requires PostgreSQL.")

    # Only one app process can plan or apply schema changes at a time.
    connection.execute(text("SET LOCAL lock_timeout = '10s'"))
    connection.execute(text("SET LOCAL statement_timeout = '60s'"))
    connection.execute(text("SELECT pg_advisory_xact_lock(1313425985, 5063)"))
    inspector = inspect(connection)
    tables = set(inspector.get_table_names()) - {"alembic_version"}
    heads = frozenset(MigrationContext.configure(connection).get_current_heads())
    has_objects = bool(tables or inspector.get_view_names() or inspector.get_sequence_names())
    plan = upgrade_plan(heads, has_objects)
    if heads and not BASE_TABLES <= tables:
        raise SchemaReviewRequired("Versioned database is missing expected base tables.")

    config = Config(str(ROOT / "alembic.ini"), attributes={"connection": connection})
    config.set_main_option("script_location", str(ROOT / "alembic"))
    for target in plan:
        command.upgrade(config, target)

    Base.metadata.create_all(connection)
    inspector = inspect(connection)
    for table in Base.metadata.sorted_tables:
        observed = {column["name"] for column in inspector.get_columns(table.name)}
        if not set(table.columns.keys()) <= observed:
            raise SchemaReviewRequired("Database is missing expected application columns.")
    columns = {column["name"]: column for column in inspector.get_columns("users")}
    for name, expected in EDUCATION_COLUMNS.items():
        column = columns[name]
        if column["nullable"] or not isinstance(column["type"], Boolean) or column["default"] != expected:
            raise SchemaReviewRequired("Database education and consent schema requires review.")
    if MigrationContext.configure(connection).get_current_heads() != (MERGED,):
        raise SchemaReviewRequired("Database did not reach the expected revision.")


def main():
    engine = None
    try:
        engine = create_engine(get_database_url(), connect_args={"connect_timeout": 10})
        with engine.begin() as connection:
            prepare_schema(connection)
    except SchemaReviewRequired as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        # Driver diagnostics can contain credentials or customer data.
        print(f"Mobile database preparation failed ({type(exc).__name__}); no schema changes committed.", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
