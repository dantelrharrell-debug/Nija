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

`tests/test_mobile_schema_postgres.py` runs against a disposable database
whose name contains `test`:

```bash
# Credentials come from the standard libpq PGUSER/PGPASSWORD variables.
NIJA_MIGRATION_TEST_DATABASE_URL=postgresql://localhost:5432/nija_migration_test \
  python -m pytest tests/test_mobile_schema_postgres.py
```

It covers these scenarios:

- an empty database through `prepare_mobile_schema.py`;
- both root orders: `001_initial` first, and `add_education_mode` first;
- legacy `{001_initial}` and `{001_initial, add_education_mode}` databases,
  keeping existing rows;
- refusal of an unversioned `init.sql` schema;
- `pg_dump` and restore into a new database that stays at
  `mobile_schema_merge`.

Set `NIJA_PG_DUMP` and `NIJA_PSQL` to override the client commands.
