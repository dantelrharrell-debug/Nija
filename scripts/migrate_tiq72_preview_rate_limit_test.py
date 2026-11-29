#!/usr/bin/env python3
"""Install only the reviewed shared rate-limit table on the existing TIQ72 TEST database."""

import argparse
import hashlib
import os
import re
from pathlib import Path

from migrate_tiq72_upgrade6_isolated import (
    DB, HOST, TABLES, USER, MigrationDenied, schema_contract_verified, verify_private_url,
)

SCHEMA = (
    Path(__file__).resolve().parents[1] / "web/trading-challenge/v515/server/sql"
    / "tiq72-v515-preview-rate-limit-test.sql"
)
# Public fingerprint of the reviewed SQL. The algorithm tag is part of the approval.
SCHEMA_DIGEST = "sha256:1b40b7d80813dc262b8c7ccc92f8e4b25a21b19f9b051a6c9b795f34fac2f577"
LIMITER_TABLE = "tiq72_v515_preview_rate_limits"
REVIEW_TABLE = "tiq72_v515_manual_adult_reviews"
TARGET = "srv-dbqeqgqfngtc73fcphhg"
TABLE_QUERY = """
SELECT schemaname, tablename FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog','information_schema')
AND schemaname NOT LIKE 'pg_toast%'
"""


def verify_limiter_contract(cursor):
    cursor.execute(
        "SELECT column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
        (LIMITER_TABLE,),
    )
    if set(cursor.fetchall()) != {
        ("lane", "text", "NO", None), ("window_epoch", "bigint", "NO", None),
        ("hits", "smallint", "NO", None),
    }:
        raise MigrationDenied("limiter_columns_mismatch")
    cursor.execute(
        "SELECT contype::text, convalidated, pg_get_constraintdef(oid) "
        "FROM pg_catalog.pg_constraint "
        "WHERE conrelid=to_regclass(%s) AND contype IN ('p','c')",
        (f"public.{LIMITER_TABLE}",),
    )
    constraints = cursor.fetchall()
    expected = {
        ("p", True, "primarykey(lane)"), ("c", True, "check((window_epoch>=0))"),
        ("c", True, "check((((lane='authenticated_commerce'::text)and((hits>=1)and(hits<=30)))"
                    "or((lane='owner_review'::text)and((hits>=1)and(hits<=8)))))"),
    }
    normalized = {
        (kind, valid, re.sub(r"\s", "", ddl.lower()))
        for kind, valid, ddl in constraints
    }
    if len(constraints) != len(expected) or normalized != expected:
        raise MigrationDenied("limiter_constraints_mismatch")
    cursor.execute(
        "SELECT has_table_privilege(current_user, %s, 'SELECT') "
        "AND has_table_privilege(current_user, %s, 'INSERT') "
        "AND has_table_privilege(current_user, %s, 'UPDATE')",
        (f"public.{LIMITER_TABLE}",) * 3,
    )
    if tuple(cursor.fetchone()) != (True,):
        raise MigrationDenied("limiter_runtime_privileges_not_verified")


def verify_review_companion(cursor):
    """Recognize only the separately reviewed, append-only TEST table."""
    cursor.execute(
        "SELECT column_name, data_type, is_nullable, is_identity, identity_generation "
        "FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
        (REVIEW_TABLE,),
    )
    if set(cursor.fetchall()) != {
        ("review_id", "bigint", "NO", "YES", "ALWAYS"),
        ("buyer_id", "text", "NO", "NO", None), ("reviewer_id", "text", "NO", "NO", None),
        ("decision", "text", "NO", "NO", None), ("decided_at_ms", "bigint", "NO", "NO", None),
        ("expires_at_ms", "bigint", "YES", "NO", None),
    }:
        raise MigrationDenied("review_companion_columns_mismatch")
    relation = f"public.{REVIEW_TABLE}"
    cursor.execute(
        "SELECT convalidated, pg_get_constraintdef(oid) FROM pg_catalog.pg_constraint "
        "WHERE conrelid=to_regclass(%s) AND contype NOT IN ('n')",
        (relation,),
    )
    expected = {
        "CHECK ((buyer_id ~ '^[A-Za-z0-9_.-]{1,160}$'::text))",
        "CHECK ((reviewer_id ~ '^[A-Za-z0-9_.-]{1,160}$'::text))",
        "CHECK ((buyer_id <> reviewer_id))",
        "CHECK ((decided_at_ms >= 0))",
        "CHECK ((decision = ANY (ARRAY['approve'::text, 'revoke'::text])))",
        "CHECK ((((decision = 'revoke'::text) AND (expires_at_ms IS NULL)) OR "
        "((decision = 'approve'::text) AND (expires_at_ms IS NOT NULL) AND "
        "(expires_at_ms > decided_at_ms) AND ((expires_at_ms - decided_at_ms) <= '15552000000'::bigint))))",
        "PRIMARY KEY (review_id)",
    }
    rows = cursor.fetchall()
    if len(rows) != len(expected) or set(rows) != {(True, value) for value in expected}:
        raise MigrationDenied("review_companion_constraints_mismatch")
    cursor.execute(
        "SELECT indexdef FROM pg_indexes p JOIN pg_catalog.pg_class c ON c.relname=p.indexname "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace AND n.nspname=p.schemaname "
        "JOIN pg_catalog.pg_index i ON i.indexrelid=c.oid "
        "WHERE p.schemaname='public' AND p.tablename=%s AND i.indisvalid AND i.indisready",
        (REVIEW_TABLE,),
    )
    if set(cursor.fetchall()) != {
        (f"CREATE UNIQUE INDEX {REVIEW_TABLE}_pkey ON {relation} USING btree (review_id)",),
        (f"CREATE INDEX tiq72_v515_manual_review_latest ON {relation} USING btree (buyer_id, review_id DESC)",),
    }:
        raise MigrationDenied("review_companion_indexes_mismatch")
    cursor.execute(
        "SELECT has_table_privilege(current_user, p.rel, 'SELECT') "
        "AND has_table_privilege(current_user, p.rel, 'INSERT') "
        "AND NOT has_table_privilege(current_user, p.rel, 'UPDATE,DELETE,TRUNCATE,TRIGGER') "
        "AND has_sequence_privilege(current_user, pg_get_serial_sequence(p.rel,'review_id'), 'USAGE') "
        "AND r.rolname <> current_user "
        "FROM (SELECT %s::text AS rel) p "
        "JOIN pg_catalog.pg_class c ON c.oid=to_regclass(p.rel) "
        "JOIN pg_catalog.pg_roles r ON r.oid=c.relowner",
        (relation,),
    )
    if cursor.fetchone() != (True,):
        raise MigrationDenied("review_companion_append_only_grants_unverified")


def migrate(env=None, *, apply=False, connect=None):
    env = os.environ if env is None else env
    if (
        env.get("RENDER_SERVICE_ID") != TARGET
        or env.get("STRIPE_LIVE_MODE") != "false"
        or env.get("TIQ72_LIVE_PAYMENTS_ENABLED") != "false"
    ):
        raise MigrationDenied("isolated_service_scope_required")
    url = env.get("TIQ72_TEST_DATABASE_URL", "")
    verify_private_url(url)
    if apply and (
        env.get("NIJA_TIQ72_ISOLATED_BACKUP_RESTORE_VERIFIED") != "APPROVED"
        or env.get("NIJA_TIQ72_PREVIEW_RATE_LIMIT_SCHEMA_APPROVAL") != SCHEMA_DIGEST
    ):
        raise MigrationDenied("exact_migration_and_restore_approval_required")

    raw = SCHEMA.read_bytes()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != SCHEMA_DIGEST:
        raise MigrationDenied("reviewed_schema_digest_mismatch")
    _, body = raw.decode().split("\nBEGIN;\n", 1)
    commands, ending = body.rsplit("\nCOMMIT;", 1)
    if ending.strip():
        raise MigrationDenied("reviewed_schema_transaction_boundary_invalid")
    if connect is None:
        from psycopg2 import connect
    try:
        db = connect(url, connect_timeout=8, sslmode="require")
        try:
            db.set_session(readonly=not apply, autocommit=False)
            with db.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '8000ms'")
                cursor.execute("SET LOCAL lock_timeout = '3000ms'")
                cursor.execute("SELECT current_database(), current_user, current_schema()")
                if tuple(cursor.fetchone()) != (DB, USER, "public"):
                    raise MigrationDenied("connected_identity_mismatch")
                if apply:
                    # Serialize this exact migration; CREATE TABLE retains its own lock.
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (515072,))
                cursor.execute(TABLE_QUERY)
                inventory = set(cursor.fetchall())
                expected_core = {("public", table) for table in TABLES}
                limiter = {("public", LIMITER_TABLE)}
                companion = {("public", REVIEW_TABLE)}
                if not expected_core.issubset(inventory) or inventory - expected_core - limiter - companion:
                    raise MigrationDenied("expected_isolated_inventory_required")
                if companion.issubset(inventory):
                    verify_review_companion(cursor)
                installed_inventory = inventory | limiter
                if not schema_contract_verified(cursor):
                    raise MigrationDenied("core_contract_not_verified")
                if inventory == installed_inventory:
                    verify_limiter_contract(cursor)
                    db.rollback()
                    return "isolated_preview_rate_limit_already_verified"
                if not apply:
                    db.rollback()
                    return "core_ready_no_changes"
                cursor.execute(commands)
                cursor.execute(TABLE_QUERY)
                if set(cursor.fetchall()) != installed_inventory:
                    raise MigrationDenied("limiter_inventory_postcondition_failed")
                verify_limiter_contract(cursor)
            db.commit()
            return "isolated_preview_rate_limit_installed"
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except MigrationDenied:
        raise
    except Exception:
        raise MigrationDenied("private_database_operation_failed") from None


def main():
    parser = argparse.ArgumentParser(description=f"TIQ72 TEST migration on private host {HOST}")
    parser.add_argument("--apply", action="store_true")
    try:
        result = migrate(apply=parser.parse_args().apply)
    except (MigrationDenied, OSError):
        print("TIQ72 preview limiter migration denied; no credentials disclosed")
        return 2
    print(f"TIQ72: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
