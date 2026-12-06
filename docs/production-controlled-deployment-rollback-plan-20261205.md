# Controlled production deployment and rollback plan (prepared, not executed)

Status: plan only. Nothing here is deployed or authorizes deployment, orders or a waiver. Each step needs separate
owner approval for the exact release commit and image digest. `allow_new_orders=false` and `READ_ONLY_RECOVERY`
stay in force throughout.

Target: Render service `srv-d98dsr5aeets73fpbaqg` (currently `37ec05484334dee23baa3b3b689d9bcf8cecf1fa`),
persistent disk `/data` (1 GB), start command `python -S /etc/secrets/.render-ledger-bootstrap.py`, health `/healthz`,
auto-deploy off. These values were supplied by the owner; the live service was not accessed while preparing this plan.

## Gates before any deploy

1. Exact release commit and image digest pass every mandatory check. No VEX, ignore file or threshold change unless
   separately approved. Today the four Docker scans, the Alpine `candidate`, Pre-Commit and the package scans fail.
2. Independent review of that exact commit and digest, plus the role-bound release receipts named in
   `production-13-observation-certification-procedure-20261205.md` preconditions 1-8.
3. Backup of `/data` and Redis and an isolated restore rehearsal (`production_commissioning_checklist.md`).
4. Render auto-deploy confirmed off in the live service settings.

## Configuration changes (for separate approval; not applied)

| Change | Purpose | Prerequisite |
|---|---|---|
| `NIJA_STATE_HMAC_KEY` (Render secret env var) | Protected snapshot key | Generated in the owner secret store; never in chat or logs |
| `NIJA_STATE_CONTEXT` | Binds snapshots to service/account | Value-free, e.g. service + account alias |
| `NIJA_STATE_ANCHOR_DIR=/data/nija/anchors` and state paths under `/data/nija/state` | Anchors and state on the existing disk | `/data` owned by the service user, mode 0700 |
| `NIJA_STATE_HWM_BACKEND=redis`, `NIJA_STATE_HWM_REDIS_URL` (mandatory in protected mode) | Independent high-water mark in existing Redis | Redis persistence on, `maxmemory-policy noeviction`; bootstrap restores `site-packages` under `python -S` |
| `NIJA_STATE_HWM_RECOVERY_PUBKEY` | Verifies offline-signed mark recovery | Private key generated and kept offline by the owner |
| `ALLOW_NEW_ORDERS=false`, `READ_ONLY_RECOVERY` | Unchanged | — |

Verify the live `/data` owner and mode and the bootstrap's `sys.path` read-only first with
`python -S scripts/check_state_storage.py` (both unverified; see `security/state-hwm-redis-render-20261205.md`).

## Deploy (orders disabled)

1. Record the current image, env var names (not values), `/data` listing (metadata only) and Redis key count for
   `nija:state-hwm:v1:*`.
2. Apply the approved configuration. Manually deploy the approved digest.
3. Existing sealed state has no mark yet: for each snapshot identity run `scripts/state_hwm_recovery.py inspect`,
   compare with retained evidence, `sign` offline (15-minute validity), then `apply`. Until then state access refuses
   with `hwm_missing` and the learners stay on their rule-based fallback.
4. Read back: `/healthz` 200, running digest, writer lease, kill-switch state, `READ_ONLY_RECOVERY`,
   `allow_new_orders=false`, authenticated snapshot readback after a restart.
5. Then follow the 13-observation procedure. Certification does not enable orders.

## Rollback

Triggers: failed readback, any `hwm_*` or snapshot refusal not explained by the plan, stale or blocked observation,
lease loss, EAPI error, unexpected order activity.

1. Keep orders disabled. Preserve logs, `/data` and Redis as they are.
2. Never unset or change `NIJA_STATE_HWM_BACKEND`, the anchor directory or the snapshot key: protected mode refuses
   all state access without them. If the mark blocks loading (`hwm_missing`, `hwm_rollback`), learning state stays
   unloaded and orders stay disabled; recover only through the offline-signed procedure after comparing the
   on-disk header with retained evidence.
3. Redeploy the previously recorded image manually. A Render rollback does not roll back `/data`.
4. Do not restore an older `/data` or Redis in place. With the HWM enabled, an older disk is refused (`hwm_rollback`)
   by design; restoring both to matching older state would not be detected, so it is never a shortcut.
5. Follow `production_commissioning_checklist.md#rollback-without-replay` and re-run the readback in Deploy step 4.
