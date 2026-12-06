# Debian image retirement and four-image Alpine migration plan (2026-12-06)

Status: prepared, not executed. Production (Render `srv-d98dsr5aeets73fpbaqg`, commit `37ec0548`, auto-deploy
off) is unchanged. No Dockerfile used by production is modified by this PR. The Alpine images are built only by
the isolated candidate workflow and by the generated recipes under `docs/security/alpine-r100/`.

## Why

Trivy on the current Debian images: 48 HIGH (main) and 47 HIGH (api, dashboard, gateway), 0 CRITICAL, none with a
Debian fixed version. No exception is requested for them. The Alpine images built from the same requirements
report Trivy HIGH/CRITICAL 0 and one Grype HIGH (CVE-2026-119586, `sqlite-libs 3.54.1-r100`, see the VEX request).

## What is already verified on the retained Alpine images (no network, no credentials, orders off)

| Area | Evidence |
|---|---|
| Brokerage SDKs | `coinbase` 2.1.0, `coinbase.rest` (advanced-py 1.8.2), `krakenex` 2.2.2, `pykrakenapi` 0.3.2, `alpaca` 0.36.0 import under `python -I -S` with `--network none` on the CI-scanned main image |
| Native dependencies | numpy 1.26.3, pandas 2.1.1, scikit-learn 1.5.2, xgboost 2.0.3, cryptography 50.0.0, psycopg2 2.9.13, redis 5.0.1; SQLite runtime 3.54.1 round-trip on all four images |
| Startup | main: health 503 `awaiting_configuration` without Kraken keys, `orders_submitted=false`; api `/health` 200; dashboard `/api/health` 200; gateway `/health` 200 (2026-12-05 compat doc) |
| Database | api ran Alembic to `mobile_schema_merge` (14 tables) on disposable PostgreSQL 15; dashboard serves after migration |
| Authenticated state | frozen XGBoost model sealed on the pinned Debian stack loads on the CI-scanned Alpine image, equivalent within 1e-5 (bitwise equal to the frozen reference), survives a restart, and an older sealed file restored after a newer seal is refused (`integrity:replay`) with a real Redis high-water mark |

## Migration steps (each needs separate owner approval; none performed)

1. Approve the base-image decision (Alpine with a locally patched XGBoost 2.0.3 wheel and `sqlite-libs 3.54.1-r100`)
   and decide CVE-2026-119586 (VEX V1 or keep the gate red).
2. Replace `Dockerfile`, `Dockerfile.api`, `Dockerfile.dashboard`, `Dockerfile.gateway` with the reviewed Alpine
   recipes in one PR; re-pin `DOCKER_SHA256`/baseline entries that reference those files in the same PR.
3. CI on that PR: all four Docker scans, the Alpine candidate workflow, package scans, pinned suite, real-Redis suite.
   Retain each scanned image archive and record its digest.
4. Build the exact release image once; deploy that digest manually to Render with trading disabled
   (`allow_new_orders=false`) and auto-deploy still off.
5. Observe `/healthz`, the read-only `check_state_storage.py --redis-readonly` output and the 13 observations;
   only then decide on enabling anything else.

## Rollback (never disables replay protection)

- Image rollback: redeploy the previous Debian image digest recorded before step 4 (manual deploy, same env).
  `NIJA_STATE_HWM_BACKEND=redis` and the Redis URL stay set; the `/data` disk and Redis marks are untouched, so the
  previous image reads the same sealed state and the same marks.
- Source rollback: `git revert` of the migration PR, then step 3 again before any redeploy.
- Do not restore `/data` or Redis from backups as part of an image rollback; that is a separate authorized recovery
  (`scripts/state_hwm_recovery.py` with an offline-signed token).

## Retiring the Debian images

After the Alpine release image has run with orders disabled for the agreed observation window and the owner signs
off, remove the Debian Dockerfiles' base references and delete the Debian image tags from the registry. Until then
the Debian digest stays available as the rollback target.
