# Bandit pre-commit findings (2026-12-05)

The required **Python Security Linting (Bandit)** check passes (HIGH only). The pre-commit `bandit` hook
runs Bandit 1.7.5 with `.bandit.yml` on every tracked `.py` file except `archive/`, `venv/`, `mobile/`,
`frontend/` and top-level `test_*.py`, and fails on any finding. Scanner settings are unchanged.

Local run with the hook's own Bandit 1.7.5 environment, `.bandit.yml` and exclude list at the candidate commit: **467 findings** (429 LOW, 38 MEDIUM, 0 HIGH). Base `285940d70`: 471 (429 LOW, 42 MEDIUM). The only 2 findings new versus base (B404/B603 LOW in `tests/test_dashboard_dockerignore.py`) were removed by calling the script in-process. Per-finding rows (test_id, severity, confidence, file, line): `bandit-precommit-findings-20261205.json`. Config and hook arguments are unchanged versus base.

## LOW findings by test

| Test | Runtime files | Test files | Meaning |
|---|---|---|---|
| B311 | 184 | 5 | `random` used for jitter, simulation or sampling (not cryptography) |
| B403 | 5 | 0 | `import pickle` |
| B404 | 19 | 50 | `import subprocess` |
| B603 | 27 | 83 | subprocess without shell |
| B605 | 2 | 0 | `os.system` with a fixed string (demo script) |
| B606 | 1 | 0 | `os.exec*` without shell (emergency reset re-exec) |
| B607 | 20 | 35 | subprocess with a bare executable name |

B311 appears in strategy, ML and simulation modules (for example `nija_apex_strategy_v71.py`,
`genetic_strategy_factory.py`). Marking those lines edits live-trading strategy files, which needs a backtest
and owner approval under the repository rules, and `bot/broker_manager.py` is a pinned recovery source.
So no LOW finding is suppressed in this change.

## MEDIUM findings, individually

| Test | File:line | Classification |
|---|---|---|
| B608 | `auth/user_database.py:406` | Column names come from a fixed allowlist in the function; values are bound with `?`. False positive. |
| B608 | `bot.py:3667` | Log/help text containing SQL-like words; no query. False positive. |
| B608 | `bot/broker_manager.py:369` | Quarantine log banner text; no query. False positive. File is a pinned recovery source (`46c0fe44…`); not edited. |
| B608 | `bot/broker_manager.py:369` | Quarantine log banner text; no query. False positive. File is a pinned recovery source (`46c0fe44…`); not edited. |
| B608 | `bot/broker_manager.py:369` | Quarantine log banner text; no query. False positive. File is a pinned recovery source (`46c0fe44…`); not edited. |
| B608 | `bot/broker_manager.py:382` | Quarantine log banner text; no query. False positive. File is a pinned recovery source (`46c0fe44…`); not edited. |
| B301 | `bot/live_rl_feedback.py:441` | `pickle.load` of the bot's own RL state file. Real risk if that path is writable by another principal; recommend JSON or an HMAC'd file. Runtime strategy code: not changed without owner approval and a backtest. |
| B301 | `bot/meta_optimizer.py:418` | Same as above for optimizer state. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:182` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:187` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:411` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:421` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:480` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:482` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_kraken_ledger_evidence.py:872` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/tests/test_pending_kraken_close_audit_v434.py:206` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B310 | `bot/tests/test_render_liveness_launcher.py:72` | Test code using a test-controlled table name or a local test server URL. False positive. |
| B608 | `bot/trade_ledger_db.py:876` | Table name passes through `safe_table` allowlisting; filters are parameterised. False positive at 876; 918/935 interpolate only fixed fragments. Ledger code not edited. |
| B608 | `bot/trade_ledger_db.py:918` | Table name passes through `safe_table` allowlisting; filters are parameterised. False positive at 876; 918/935 interpolate only fixed fragments. Ledger code not edited. |
| B608 | `bot/trade_ledger_db.py:935` | Table name passes through `safe_table` allowlisting; filters are parameterised. False positive at 876; 918/935 interpolate only fixed fragments. Ledger code not edited. |
| B608 | `founding_onboarding_mail.py:268` | `recipient_filter` is a fixed fragment; values are bound. False positive. |
| B310 | `render_apollo_feeder.py:180` | `urlopen` of a fixed HTTPS API base; no `file:` scheme reachable. Low risk. |
| B310 | `render_apollo_feeder.py:658` | `urlopen` of a fixed HTTPS API base; no `file:` scheme reachable. Low risk. |
| B310 | `render_lead_crm_sync.py:415` | Same (fixed HTTPS endpoint). |
| B310 | `render_outreach_extension.py:271` | Same (fixed HTTPS endpoint). |
| B310 | `render_outreach_routes.py:102` | Same (fixed HTTPS endpoint). |
| B310 | `scripts/nija_apollo_readonly_probe.py:39` | Same (fixed HTTPS endpoint). |
| B608 | `scripts/nija_lead_protected_snapshot.py:104` | Table names come from `sqlite_master` of a local snapshot; quoted. Low risk. |
| B608 | `scripts/nija_lead_storage_preflight.py:77` | Table name from a fixed list. False positive. |
| B608 | `scripts/nija_protective_mapping_rehearsal.py:72` | Identifiers quoted by `_quoted` from schema introspection. Low risk. |
| B608 | `scripts/nija_protective_mapping_rehearsal.py:159` | Identifiers quoted by `_quoted` from schema introspection. Low risk. |
| B608 | `scripts/nija_trade_ledger_snapshot_v436.py:69` | `safe_name` allowlisted. False positive. |
| B310 | `scripts/tiq72_update_isolated_render_build.py:90` | Same (Render API HTTPS endpoint). |
| B608 | `scripts/verify_game_sandbox_container.py:67` | Fixed SQL inside a sandbox probe string. False positive. |
| B608 | `scripts/verify_game_sandbox_container.py:72` | Fixed SQL inside a sandbox probe string. False positive. |
| B608 | `scripts/verify_nija_lead_storage_readonly.py:131` | Fixed table names, quoted. False positive. |
| B608 | `scripts/verify_nija_lead_storage_readonly.py:147` | Fixed table names, quoted. False positive. |
| B608 | `tests/test_nija_lead_protected_snapshot.py:61` | Test code using a test-controlled table name or a local test server URL. False positive. |

## Outcome

- Real issues worth fixing: the two `pickle.load` state files (B301). They are runtime strategy modules, so
  the fix (JSON state or an integrity check) needs owner approval and a backtest.
- Everything else is a false positive or a low-risk fixed-endpoint/fixed-identifier pattern.
- The hook can only pass by changing many runtime and pinned files (inline `# nosec`) or by changing the
  hook's scope or severity. Both need an owner decision; neither is done here.
