# Regression test IDs: candidate vs base (2026-12-05)

Same command for both trees (`pytest -q -rfE -p no:cacheprovider`, Python 3.11 venv with hash-pinned redis, async-timeout, krakenex, pykrakenapi, pandas stack): every `test_*.py` under `tests/` and `bot/tests/` that references v286, v287, platform_position_sync_v108, kraken_user_connection_convergence_v90 or multi_account_broker_manager, plus the GuardDog, release-workflow, Alpine, dockerignore, credential-audit, VEX, public-market and OHLC suites that exist in each tree.

| Tree | Commit | Result | Errors |
|---|---|---|---|
| Candidate | `1d62dfda0` + this commit | 12 failed, 1317 passed | 0 |
| Base | `285940d70` | 16 failed, 674 passed | 0 |

The earlier 24 errors were collection errors from missing `pykrakenapi` (not `redis`); they disappear once the pinned dependencies are installed. Candidate-only failures: **none**. All 12 candidate failures also fail on base; base has 4 more that the candidate fixes.

## Failing on both (12)

- `bot/tests/test_activation_pending_startup_order.py::test_activation_monitor_observes_runtime_without_importing_it`
- `bot/tests/test_activation_pending_startup_order.py::test_broker_manager_snapshot_accepts_coinbase_without_multi_account_manager`
- `bot/tests/test_all_account_connectivity_truth_v266.py::AllAccountConnectivityTruthV266Tests::test_wrapper_observes_existing_reconcile_without_extra_call_or_state_mutation`
- `bot/tests/test_all_account_connectivity_truth_v266.py::AllAccountConnectivityTruthV266Tests::test_wrapper_resolves_canonical_manager_only_when_caller_omits_manager`
- `bot/tests/test_deep_multi_exchange.py::test_config_files_contain_both_kraken_users`
- `bot/tests/test_kraken_authenticated_handoff_publication_v286.py::HandoffPublicationTests::test_publication_failure_fails_closed`
- `bot/tests/test_kraken_authenticated_handoff_publication_v286.py::HandoffPublicationTests::test_v312_publishes_once_before_handoff_returns`
- `bot/tests/test_position_sync_dispatch_authority_v96.py::PositionSyncDispatchAuthorityV96Tests::test_installer_replay_does_not_republish_artificial_fail_closed_state`
- `bot/tests/test_universal_exit_fill_reconciliation_v67.py::UniversalExitFillReconciliationV67Tests::test_registry_discovery_is_capability_based_not_class_name`
- `tests/test_kraken_authenticated_recovery.py::test_kraken_permission_retry_reenables_detailed_logging`
- `tests/test_runtime_kraken_precore_liveness_v318.py::test_v318_precore_path_is_patch_only_and_has_no_direct_broker_io_calls`
- `tests/test_runtime_kraken_startup_phase_handoff_v306.py::test_v305_chains_v306`

## Failing on base only (4)

- `bot/tests/test_ecel_invalid_order_fail_closed_patch.py::test_execute_ecel_failure_returns_rejected_pipeline_result`
- `bot/tests/test_ohlc_worker_pool.py::TestWorkerPatchSingletons::test_trailing_stop_singleton`
- `bot/tests/test_production_security_workflows.py::ReleaseWorkflowTests::test_python_audits_enforce_findings`
- `tests/test_runtime_kraken_balance_epoch_handoff_v312_failure_semantics.py::test_failed_timeout_handoff_preserves_original_timeout`
