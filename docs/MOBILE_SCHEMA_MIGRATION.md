# Mobile API schema: Compose startup and migrations

`scripts/prepare_mobile_schema.py` upgrades only these database states:
an empty database, `{001_initial}`, `{001_initial, add_education_mode}` and
`{mobile_schema_merge}`. Any other state is refused, including a non-empty
schema that has no Alembic history. Downgrades are restore-only: never run
`alembic downgrade` on production data.

## Fresh Compose volumes

`docker-compose.yml` no longer mounts `init.sql`. A new `postgres_data` volume
starts empty and the API container creates the schema through Alembic.

## Existing volumes created from `init.sql`

A volume that `init.sql` initialised has tables but no `alembic_version`.
The API refuses to start on it (fail closed). Do not run a blind
`alembic stamp`. Use one of these paths:

1. **Back up and reset.** Run `pg_dump`, restore the dump into a disposable
   database to prove it is usable, then recreate the volume and let the API
   build the schema. Reload only the application rows you need.
2. **Reviewed stamp.** Compare the live schema with `001_initial` table by
   table and column by column, and record the comparison. Only then
   `alembic stamp 001_initial` and start the API, which applies
   `add_education_mode` and `mobile_schema_merge`. Take a backup first.

## Objects that `init.sql` created and Alembic does not

`init.sql` also defined the `update_updated_at_column()` function and
`BEFORE UPDATE` triggers on `users`, `broker_credentials` and
`user_permissions`. The Alembic revisions do not create them. In
Alembic-managed databases, `updated_at` changes only through ORM `onupdate`.
Raw SQL updates leave it unchanged. Adding these objects would need a new,
separately reviewed revision.

## Verification against PostgreSQL

`tests/test_mobile_schema_postgres.py` runs against a disposable loopback
database whose name ends in `_test`. CI runs it in
`.github/workflows/mobile-schema-postgres.yml` against a pinned
`postgres:15-alpine` container with `NIJA_REQUIRE_MIGRATION_DB=1`, so a
missing database or client tool fails the job instead of skipping tests:

```bash
# Credentials come from the standard libpq PGUSER/PGPASSWORD variables.
NIJA_REQUIRE_MIGRATION_DB=1 \
NIJA_MIGRATION_TEST_DATABASE_URL=postgresql://localhost:5432/nija_migration_test \
  python -m pytest tests/test_mobile_schema_postgres.py
```

Before resetting anything, the tests refuse a target unless it is
PostgreSQL on a loopback host, its name matches `[a-z][a-z0-9_]*_test`,
`DATABASE_URL`/`POSTGRES_URL`/`DATABASE_PRIVATE_URL` do not point at another
database, the server reports the same `current_database()`, and the database
holds no tables outside the mobile schema.

It covers these scenarios:

- an empty database through `prepare_mobile_schema.py`;
- both root orders: `001_initial` first, and `add_education_mode` first;
- legacy `{001_initial}` and `{001_initial, add_education_mode}` databases,
  keeping existing rows;
- refusal of an unversioned `init.sql` schema;
- `pg_dump` of a legacy `001_initial` database restored with
  `--single-transaction` into a new database. The restore is verified first
  (revision, tables, per-table row counts and schema dump must match the
  source); only then is the restored copy migrated to `mobile_schema_merge`;
- a restore missing the `users` rows is detected by that verification. The
  same copy would still migrate to the merge head, which is why verification
  runs before migration.

Set `NIJA_PG_DUMP` and `NIJA_PSQL` to override the client commands.
