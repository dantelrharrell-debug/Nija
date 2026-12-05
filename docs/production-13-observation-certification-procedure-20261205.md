# Production collector installation and 13-observation certification procedure

Status: procedure only. Not deployed, not run. `allow_new_orders=false` and READ_ONLY_RECOVERY stay in force throughout.
Running any step in production requires separate owner authorization for the exact release commit and image digest.

## Preconditions (all required, verified by the owner before step 1)

1. Exact release commit and image digest passed all mandatory checks; independent (Claude) review recorded.
2. Four source pins unchanged: preflight `c0bbb6cb…`, history `e3942b8a…`, broker manager `46c0fe44…`, `start.sh` `7168ea13…`.
3. Render auto-deploy off (service setting checked, not just `render.yaml`); manual deploy approved by the owner.
4. Verified backup and isolated restore rehearsal (see `docs/production_commissioning_checklist.md`).
5. Kraken keys: query/trade only, withdrawals disabled, provisioned only through the owner secret store.
   `scripts/kraken_customer_credential_alias_audit.py` reports `complete` for each customer (names only, no values).
6. Watchdog (`NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED`) and Balance priority (`NIJA_KRAKEN_BALANCE_PRIORITY_ENABLED`) unset.
7. Learning-state integrity (protected mode is forced in production): `NIJA_STATE_HMAC_KEY` set as a Render
   secret environment variable (>= 32 bytes, never in the state, model or anchor directories),
   `NIJA_STATE_CONTEXT` set to the service identity, and `NIJA_STATE_ANCHOR_DIR` an existing directory
   outside the state directory. Without all three, learning state and the quality-filter model are not
   loaded or saved and the filter uses its logged rule-based fallback. Legacy `.pkl`/joblib files are
   refused, never deserialized; migrate them offline with `scripts/seal_learning_state.py`.

## Installation (read-only)

1. Owner deploys the approved digest manually. No env var that enables orders or bypasses a gate is set.
2. Confirm startup logs show writer lease acquired, kill switch state readable, and `allow_new_orders=false`.
3. The collector reads only through the existing authenticated broker
   (`scripts/nija_kraken_readonly_history_collector_v441.py`, `collect_from_existing_broker`), so it adds no
   nonce stream, uses the existing rate pacing, and never calls an order endpoint.

## The 13 observations (`bot/kraken_activation_status_v1.py`, `REQUIRED_OBSERVATIONS`)

Each observation must be fresh (Balance snapshot ≤ 90 s), bound to the release commit and account scope, and
recorded with UTC time and source. Any failure, stale value or missing field = BLOCKED; no retry with relaxed limits.

| # | Observation | Pass evidence |
|---|---|---|
| 1 | account_permissions | Key permissions read back: query + trade, withdraw absent |
| 2 | account_identity | Authenticated account identity matches the configured scope |
| 3 | broker_balances | Authenticated Balance published by v286, age ≤ 90 s, failure serial current |
| 4 | position_ledger_reconciliation | Positions reconcile with the ledger history window, zero unexplained deltas |
| 5 | protective_exit_readback | Every open position has a protective exit read back from Kraken |
| 6 | open_order_reconciliation | Open orders on Kraken = orders known to NIJA |
| 7 | duplicate_order_fence | Fence state present; no duplicate client IDs |
| 8 | writer_lease | Single Redis writer lease, current generation and fencing token |
| 9 | nonce_sequence | Nonces strictly increasing; zero `EAPI:Invalid nonce` in the window |
| 10 | operator_authorization | Signed owner authorization record for this exact release |
| 11 | kill_switch_clear | Durable kill-switch record read; cleared only by the owner, never by the procedure |
| 12 | risk_limits | Configured limits read back and unchanged from the approved values |
| 13 | position_sync | Position sync complete within 30 s with authoritative Balance |

## Certification

- Collect all 13 in one window; export them with the release commit, image digest and SHA-256 of the evidence file.
- Claude reviews the export independently. Certification = all 13 PASS plus that review.
- Certification does not enable orders. Enabling orders needs a separate, explicit owner approval.

## Abort / rollback

Any BLOCKED observation, EAPI error, lease loss or unexpected order activity: stop the collector, leave
`allow_new_orders=false`, and redeploy the previously approved digest manually (`docs/production_commissioning_checklist.md`, "Rollback without replay").
