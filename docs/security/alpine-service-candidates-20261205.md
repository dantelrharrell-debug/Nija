# Isolated Alpine candidates: API, dashboard, gateway (2026-12-05)

Status: evidence only. Production Dockerfiles are unchanged and still use the
reviewed Debian base. Nothing here authorizes deployment.

`scripts/prepare_alpine_service_candidates.py` derives `Dockerfile.{api,dashboard,gateway}.alpine`
from the production recipes. Each candidate reuses, verbatim, the reviewed
`alpine-dependencies` stage of the primary candidate
(`scripts/prepare_alpine_runtime_candidate.py`) and fails on any recipe drift
(`tests/test_alpine_service_candidates.py`).

## Local results (base `python:3.11.18-alpine3.24@sha256:7fbad8e4…`)

| Image | Build | Trivy 0.70.0 HIGH/CRIT | Grype 0.110.0 HIGH/CRIT | Startup / health |
|---|---|---|---|---|
| api | pass | 0 | 4 (sqlite-libs 3.53.4-r0) | healthy; `/health` 200; schema prepared to `mobile_schema_merge` on disposable PostgreSQL 15 |
| dashboard | pass | 0 | 4 (sqlite-libs 3.53.4-r0) | exits: `ModuleNotFoundError: cache` (see below) |
| gateway | pass | 0 | 4 (sqlite-libs 3.53.4-r0) | `/health` 200 with Redis; runs as uid 10001; `/data/auth` volume writable |

Grype findings: CVE-2026-119373, CVE-2026-119374, CVE-2026-119379 (no fix
state) and CVE-2026-119586 (SQLite CLI `.recover`; no `sqlite3` CLI present).
The primary candidate's SQLite 3.54.1 backport removes the first three; it
needs the CI build-origin signing key and was not added to these candidates.

No broker credentials were provided; trading stayed disabled
(`ALLOW_NEW_ORDERS=false`) and no exchange connection was attempted.

## Pre-existing dashboard defect (also affects the Debian image)

`.dockerignore` excludes `cache/`, but `founder_dashboard.py` imports
`cache.redis_client`. The production dashboard image built from the same
context cannot start. Changing `.dockerignore` alters the primary image's
build context, so it is left for owner review.
