# Production collector installation and 13-observation certification procedure

Status: procedure only. Not deployed, not run. `allow_new_orders=false` and READ_ONLY_RECOVERY stay in force throughout.
Running any step in production requires separate owner authorization for the exact release commit and image digest.

## Release architecture

The running production baseline at 37ec0548 is Debian (pinned Trixie Python 3.11).
Preserve it unchanged. The proposed replacement under this certification is the
**isolated Alpine candidate** (main, API, dashboard, gateway); no Alpine image
has been approved for production and none of the four existing Grype failures
is cleared. Do not inherit a disposition across image digests or fall back to
an uncertified Debian rebuild to pass the gate.

## Preconditions (all required, verified by the owner before step 1)

1. Exact release commit and image digest passed all mandatory checks. Record engineering review separately from the independent, role-bound signed release evidence. An AI review or owner approval alone is not a signed recovery receipt.
2. Four source pins unchanged: preflight `c0bbb6cb…`, history `e3942b8a…`, broker manager `46c0fe44…`, `start.sh` `7168ea13…`.
3. Render auto-deploy off (service setting checked, not just `render.yaml`); manual deploy approved by the owner.
4. Verified backup and isolated restore rehearsal (see `docs/production_commissioning_checklist.md`).
5. Kraken keys: query/trade only, withdrawals disabled, provisioned only through the owner secret store.
   `scripts/kraken_customer_credential_alias_audit.py` reports `complete` for each customer (names only, no values).
6. Watchdog (`NIJA_KRAKEN_BALANCE_WATCHDOG_ENABLED`) and Balance priority (`NIJA_KRAKEN_BALANCE_PRIORITY_ENABLED`) unset.
7. Verify the [protected startup rollout and trading separation](kraken-production-connection-verification-20261112.md#required-rollout-and-trading-separation): exact approved resolver bytes, canonical broker and state bindings, valid trust roots, and genuine role-bound `independent_review`, `backup_restore`, and `broker_ledger_exits` release receipts as required by the approved startup contract. Verify source, deployment, account scope, and expiry bindings. An owner-only diagnostic receipt is not release evidence.
8. Record the previously approved image and privately retain the existing protected-file state and current durable recovery evidence under the [no-replay rollback procedure](production_commissioning_checklist.md#rollback-without-replay).
9. Before any controlled restart, require an independently custodian-attested
   first checkpoint for every protected state identity, or the independently
   retained latest successor for each identity. The owner and distinct
   custodian confirm the signed records, independently held digest, approved
   service/release policy and readback via the independent custody log. Distinct
   checkpoint and recovery signing keys stay offline. Use the [checkpoint
   policy](security/protected-startup-checkpoint-policy.md) and [dual-custodian procedure](security/independent-checkpoint-custody-followup.md) and Work's custody
   runbook. Generate no production keys, trust records, or marks under this procedure.


### Learning and model state continuity

- Verify the exact release's protected snapshot mode, service/account context (`NIJA_STATE_CONTEXT`), and pre-existing authorized key custody (`NIJA_STATE_HMAC_KEY` or the reviewed key-file configuration). Keep key material out of the state, model, and anchor directories and out of evidence. Verify that the protected anchor directory (`NIJA_STATE_ANCHOR_DIR`) is separate from the state directory and that the chosen storage survives a normal service restart.
- Inventory supported JSON snapshots and legacy state/model file presence using read-only metadata. Do not open, convert, move, or delete legacy pickle/joblib files. `scripts/seal_learning_state.py` seals or reseals the two supported JSON learner/optimizer snapshots; it does not migrate pickle/joblib files or certify model storage. A “no snapshot, nothing to do” result, even with exit zero, is not a continuity pass.
- If the only prior state/model is in a legacy format, preserve its bytes, record the continuity gap, and withhold continuity certification. A rule-based fallback, empty state, or load refusal is not proof the prior state was preserved and reused.
- In the authorized isolated rehearsal, demonstrate successful authenticated readback of the expected learner, optimizer, and supported model state after a fresh process restart. Verify identity/context, expected state continuity, and the absence of fallback. Retain value-free evidence. Isolated test results do not certify the production state.
- Distinguish a code rollback from whole-disk restoration. A separate anchor directory on the same persistent `/data` disk may survive a service restart but can roll back together with state when the entire disk is restored. Do not claim independent replay protection against whole-disk restoration from same-disk directory separation or separate temporary mounts in the harness. Do not roll back the live disk or modify key custody under this procedure.

- A Redis mark detects rollback while Redis is current but cannot alone detect
  a matching restore of disk and Redis. The independently pinned checkpoint
  policy now requires all three stores to agree at protected startup before
  writer acquisition and again before collector/core. Production mark recovery
  must use the same pinned evidence plus the separately signed short-lived token.
  Do not disable the backend or clear marks as a rollback step.

### Mandatory controlled-restart proof (orders remain disabled)

1. Before any restart, confirm custody attestation, independently retained
   first/latest digest, exact image/release, and complete authenticated state,
   local anchor and Redis evidence for each of the three slots. A missing mark
   or file blocks restart; it cannot be created by this preflight. Any
   commissioning recovery needs a separate exact-state authorization.
2. In the separately authorized read-only runtime or approved exact restoration
   context, with the candidate checkout and verified final interpreter package
   path, run:

   ```sh
   NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -B -m bot.checkpoint_gate
   ```

   Require exit 0 and `status=verified_read_only`, `authorizes_orders=false`.
   The explicit command refuses a missing service/policy pin even if normal
   startup dispatch would be out of scope. Verify the archived result against
   the approved custody record and all three identities. The old deployed
   Debian baseline does not contain this candidate command.
3. If the check is unavailable, stale, out of scope or denied, stop without a
   restart. After any later approved restart the mandatory runtime check still
   runs independently. Do not use a hand-run check to bypass it.


## Installation (orders disabled)

1. Following exact-artifact provisioning approval, use the existing Render private secret-file workflow for the approved `/etc/secrets/.render-kraken-startup-root.py` and `/etc/secrets/.render-kraken-startup-binding.json`. Keep the existing ledger bootstrap and recovery files unchanged. Do not copy secret-file values into logs or review artifacts.
2. Following separate exact-release deployment approval, deploy the approved digest manually with auto-deploy off. Verify the running release, writer lease, kill-switch readback, `READ_ONLY_RECOVERY`, and `allow_new_orders=false`.
3. In that deployment's final Python interpreter, require both startup outcomes in order: `KRAKEN_PROTECTED_STARTUP_ROOT status=protected_startup_factory_registered`, then `KRAKEN_STARTUP_EVIDENCE status=diagnostic_collector_installed authorizes_orders=false`. Read back `collector_installed=true`. A registration message alone, diagnostic-only registration, or missing/denied binding is not installation.
4. Only then assess the 13 observations. Use `collect_from_existing_broker` in the v441 history reader only for supporting authenticated history/reconciliation, not for installing or certifying the collector.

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
- Review the export against the authenticated registry and signed evidence for this deployment, account and release. Certify only after verified installation and 13/13 fresh production observations pass. Engineering review and a manually prepared export are supporting evidence, not replacements for independent signed recovery evidence.
- Certification does not enable orders. Enabling orders needs a separate, explicit owner approval.

## Abort / rollback

On any blocked observation, required startup marker missing, lease loss or unexpected order activity, stop the rollout, keep orders disabled, and preserve logs and durable state. Follow [Rollback without replay](production_commissioning_checklist.md#rollback-without-replay). Revert only the approved protected-file change and release under the exact rollback plan. A Render deployment rollback does not roll back the persistent disk. Before considering recovery restored, verify the live image, protected-file state, current disk/ledger/journal and consumed reservations, broker visibility, and the orders-disabled readback. Do not replay history or restore an older production disk in place as a shortcut.
