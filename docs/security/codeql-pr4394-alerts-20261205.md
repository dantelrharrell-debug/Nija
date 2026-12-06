# CodeQL alerts reported on PR #4394 (2026-12-05)

Source: CodeQL check run 145802619068 (head `f8bb3d63f`), 38 annotations. Comparison: open alerts on `main`
(code-scanning API, same rule and file). The PR base is `release/justcall-handoff-only-20261017`, an old branch,
so CodeQL treats every file that differs from it as changed by the PR. No alert-bearing file was modified by
commits `f8bb3d63f` or `5817203d1`.

| # | File:line | Rule | Open on `main` (same rule+file) | Classification |
|---|---|---|---|---|
| 1 | `validate_all_env_vars.py:67` | `py/clear-text-logging-sensitive-data` | 2 | Existing finding (also open on main); not introduced here |
| 2 | `validate_all_env_vars.py:63` | `py/clear-text-logging-sensitive-data` | 2 | Existing finding (also open on main); not introduced here |
| 3 | `kraken_private_nonce.py:18` | `py/weak-sensitive-data-hashing` | 1 | Existing finding (also open on main); not introduced here |
| 4 | `bot/multi_account_broker_manager.py:5540` | `py/clear-text-logging-sensitive-data` | 4 | Existing finding (also open on main); not introduced here |
| 5 | `bot/multi_account_broker_manager.py:5534` | `py/clear-text-logging-sensitive-data` | 4 | Existing finding (also open on main); not introduced here |
| 6 | `bot/multi_account_broker_manager.py:5523` | `py/clear-text-logging-sensitive-data` | 4 | Existing finding (also open on main); not introduced here |
| 7 | `bot/multi_account_broker_manager.py:5437` | `py/clear-text-logging-sensitive-data` | 4 | Existing finding (also open on main); not introduced here |
| 8 | `bot/global_kraken_nonce.py:2599` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 9 | `bot/global_kraken_nonce.py:2598` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 10 | `bot/global_kraken_nonce.py:2592` | `py/clear-text-storage-sensitive-data` | 1 | Existing finding (also open on main); not introduced here |
| 11 | `bot/global_kraken_nonce.py:2573` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 12 | `bot/global_kraken_nonce.py:2557` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 13 | `bot/global_kraken_nonce.py:2518` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 14 | `bot/distributed_nonce_manager.py:479` | `py/weak-sensitive-data-hashing` | 1 | Existing finding (also open on main); not introduced here |
| 15 | `bot/distributed_nonce_manager.py:1037` | `py/clear-text-logging-sensitive-data` | 26 | Existing finding (also open on main); not introduced here |
| 16 | `bot/distributed_nonce_manager.py:1637` | `py/clear-text-logging-sensitive-data` | 26 | Existing finding (also open on main); not introduced here |
| 17 | `bot/distributed_nonce_manager.py:1647` | `py/clear-text-logging-sensitive-data` | 26 | Existing finding (also open on main); not introduced here |
| 18 | `bot/global_kraken_nonce.py:1204` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 19 | `bot/global_kraken_nonce.py:1217` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 20 | `bot/global_kraken_nonce.py:2425` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 21 | `bot/global_kraken_nonce.py:2384` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 22 | `bot/global_kraken_nonce.py:2316` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 23 | `bot/global_kraken_nonce.py:2307` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 24 | `bot/global_kraken_nonce.py:1307` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 25 | `bot/global_kraken_nonce.py:1303` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 26 | `bot/global_kraken_nonce.py:1240` | `py/clear-text-logging-sensitive-data` | 15 | Existing finding (also open on main); not introduced here |
| 27 | `control_center_api.py:244` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 28 | `control_center_api.py:317` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 29 | `control_center_api.py:333` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 30 | `control_center_api.py:354` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 31 | `control_center_api.py:370` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 32 | `control_center_api.py:383` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 33 | `control_center_api.py:416` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 34 | `control_center_api.py:451` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 35 | `control_center_api.py:490` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 36 | `control_center_api.py:516` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 37 | `control_center_api.py:541` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |
| 38 | `control_center_api.py:566` | `py/stack-trace-exposure` | 14 | Existing finding (also open on main); not introduced here |

Result: 38 of 38 match alerts already open on `main`; 0 do not.
