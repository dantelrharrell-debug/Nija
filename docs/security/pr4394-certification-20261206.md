# PR #4394 security remediation and certification evidence (2026-12-06)

Scope: corrections requested in the independent review of `3a002879` (W1, Bandit/CodeQL reports, retained
images, frozen-model check, pinned/real-Redis runs, GuardDog rows, Debian plan). Nothing here applies an
exception, passes a VEX document to a scanner, deploys, initializes a recovery mark, or touches trading.
`allow_new_orders=false` and disabled auto-merge are unchanged.

## 1. W1: scanner/VEX isolation guard (fixed)

`scripts/check_vex_scanner_isolation.py` replaces the line-based allowlist in
`tests/test_sqlite_cli_absent_for_vex.py`. It parses every workflow and composite action as YAML (duplicate keys
refused, aliases expanded) and checks each step as a whole, so `run` continuation lines, folded scalars, `with:`
inputs, step/job/workflow `env` and top-level anchors are all seen together.

- Only the two named evidence steps in `kraken-alpine-runtime-candidate.yml` may mention VEX. They must equal the
  reviewed copies in `docs/security/vex/pinned-candidate-workflow-steps.json` (parsed-YAML comparison), may contain only `name/id/if/env/run`, may not reference a scanner, write
  `GITHUB_ENV`/`GITHUB_PATH`/`GITHUB_OUTPUT`, copy/move/link/tee files, run `docker push/tag/build/cp/load`, or
  redirect output other than to `/dev/null`; every VEX command must fully match the binder or validator invocation.
- The candidate workflow's Trivy, Grype and SBOM steps are pinned the same way; any other scanner step in that
  workflow is refused. Every `anchore/scan-action` step must keep `fail-build: true`, a cutoff no higher than
  `high` and only reviewed inputs.
- Implicitly loaded configs (`.grype.yaml`, `.grype/config.yaml`, `trivy.yaml`, `.trivyignore*`) may not mention
  VEX or the CVE; VEX-like documents outside `docs/security/vex/` and scanner wrappers mentioning VEX are refused.
- `tests/test_vex_scanner_isolation.py` (24 tests) includes the exact reviewer bypass (a Grype step with `--vex` on
  its own continuation line), `vex:` action input, `GRYPE_VEX_DOCUMENTS`/`TRIVY_VEX` at step, job and workflow level,
  a YAML alias, a duplicate `run:` key, a folded scalar, `GITHUB_ENV` export, copying the draft to `.grype.yaml`,
  renaming a scanner step to an evidence name, lowering the cutoff, disabling fail-build, composite actions,
  wrapper scripts and stray documents. All fail the guard; the repository passes.
- Limit: a string-level guard, not a shell interpreter. Deliberately obfuscated indirection in some other step is
  outside what it proves; the pinned copies make any change to the scanner and evidence steps an explicit review event.

## 2. Bandit and CodeQL (per finding)

**Why CI Bandit had empty `results`:** `security-scan.yml` runs `bandit ... -lll -iii`, which keeps only
HIGH-severity/HIGH-confidence results (there are none) while `metrics._totals` still counts everything.
Full unfiltered JSON is in the archive (`bandit/bandit-full-head.json`, `bandit-full-base.json`, per-finding TSVs).

**The +11 LOW between `70ba242d` and `3a002879`:** the 7 changed files went from 17 to 28 LOW: +14 B101 asserts in
the new `tests/test_bind_vex_to_image.py`, -2 B607 and -1 B603 removed from `scripts/run_precommit_validation.py`.

**Introduced vs base `37ec0548`** (matched on file, test and flagged line): 808 B101 asserts in test files and
20 others (`bandit/bandit-introduced-summary.txt`):

| Finding | Disposition |
|---|---|
| B108 MEDIUM x3 `scripts/render_state_hwm_stand_in.py` fixed `/tmp/{tag}` backups | **Fixed**: private `tempfile.mkdtemp()` directory |
| B108 MEDIUM x2 `tests/test_alpine_runtime_candidate.py:396,665` | String literals in assertions / a synthetic symlink target in a tar fixture; nothing is written to `/tmp` |
| B103 MEDIUM `tests/test_state_storage_tools.py:83` | Test deliberately loosens a temp dir to 0755 to prove the checker reports `state_private=false` |
| B603/B404 `scripts/run_precommit_validation.py` | Request B1 (single B603 line); fixed argv, absolute `git`, no shell |
| B603/B404 in tests (`test_deep_multi_exchange`, `test_meta_optimizer_json_state`, others) | `sys.executable` with fixed argv, no shell, test-only |
| B403 `import pickle` in two tests | Tests build legacy pickle files to prove the loaders refuse them |
| B105 LOW `scripts/prepare_alpine_runtime_candidate.py:35` | Constant naming a file, not a password |

No HIGH finding exists at head or base. The mandatory Bandit job threshold is unchanged.

**CodeQL:** 362 open CodeQL alerts on `refs/pull/4394/merge`; every one is also open on `main` (0 PR-only). 107 sit
in files this PR touches (`bot/global_kraken_nonce.py` 32, `api_server.py` 30, `bot/distributed_nonce_manager.py`
27, `control_center_api.py` 12, `bot/multi_account_broker_manager.py` 4, `validate_all_env_vars.py` 2), all created
on or before 2026-08-10. Per-alert export: `codeql/codeql-alerts-per-finding.tsv`. Actionable historical groups for a
separate PR: 176 `py/stack-trace-exposure` (return generic errors from Flask handlers), 114
`py/clear-text-logging-sensitive-data` (nonce/key-adjacent logging), 35 `py/path-injection`, 21
`py/weak-sensitive-data-hashing`, 9 `py/incomplete-url-substring-sanitization`, 4 `py/insecure-temporary-file`.
None was introduced by this PR, and fixing 360 alerts in trading paths is out of this PR's scope.

## 3. Retained images, SBOMs and SQLite applicability (all four images)

Per-image evidence in the archive under `images/<name>/`: `docker-inspect.json`, flattened rootfs SHA-256 and
full file list, `bin-listing.txt`, `sqlite-files.txt`, the apk database entry for `sqlite-libs`, CycloneDX SBOM,
Trivy HIGH/CRITICAL JSON, Grype JSON, and the VEX binding result for that image's own draft. `main-ci` is the image
CI scanned for `3a002879` (archive `candidate-image.tar.gz`, SHA-256 `9823e025…5588`, delivered with this package).

| Image | Image ID | Archive SHA-256 | Grype HIGH+ | Trivy HIGH/CRIT | sqlite3 CLI files | VEX binding (6 checks) |
|---|---|---|---|---|---|---|
| main-ci | `sha256:b0baccbae8067efa324f50bc30c609c6d7dcf467659456498b7c4c2c590f6079 (config) / sha256:5a4dc668c8a57f0ea75110cd04a3eaaea18448a2460225d864659d39a4e66136 (archive manifest)` | `9823e025c414daab95c316a3da5a5fe89b64116663caf30bb31f9287287c5588 (CI artifact)` | 1: CVE-2026-119586 sqlite-libs 3.54.1-r100 | 0 | 0 | True (6/6) |
| main | `sha256:b0040395b494888c4a212535c4cd601f9049ccb9cfa3c7ec28113a533ae0256a` | `dc4218b4635b2845e05173e2b1d6d115a793f7b21794e10ce149f490ecb6193f (local docker save)` | 1: CVE-2026-119586 sqlite-libs 3.54.1-r100 | 0 | 0 | True (6/6) |
| api | `sha256:7f73dd11dac9e9312760cedff583bcdd2b9755396dd004b51b6d20a5fba9047e` | `b190b701ec492ad848f1418987bc5e263eb229fc5024ba7192b62e8b45ff7028 (local docker save)` | 1: CVE-2026-119586 sqlite-libs 3.54.1-r100 | 0 | 0 | True (6/6) |
| dashboard | `sha256:f37ae56fccf0583ae99667510d6f242292e86c0c1a5eaa867b4c8396a70ad1f9` | `fa7dd2eef25e5c475b1f26f563ec85a94ed95a9530b7183a9bc559699b0def3e (local docker save)` | 1: CVE-2026-119586 sqlite-libs 3.54.1-r100 | 0 | 0 | True (6/6) |
| gateway | `sha256:9b1b51e2b9e6ad10d505fdb9bb95ab294b11db2726253da29db44d2cc7264215` | `4d92dc013115937676e928bb150abd68a6cf47af01acb65dbd653185a10e3c8a (local docker save)` | 1: CVE-2026-119586 sqlite-libs 3.54.1-r100 | 0 | 0 | True (6/6) |

Applicability (each image independently): the CVE is in the `sqlite3` shell's `.recover` output. Every image
installs `sqlite-libs` only; no `sqlite3` CLI file exists anywhere in the file list, the library contains no recover
code strings, and the library hash equals the reviewed package. That supports `not_affected /
vulnerable_code_not_present` per image. It is not a fix; Grype still matches by version and stays red.

## 4. Frozen XGBoost 2.0.3 model across environments

`scripts/xgboost_frozen_crosscheck.py`: a deterministic 160-tree model (`num_parallel_tree=2`) was sealed through
the production `save_model` path on the pinned Debian Python 3.11.18 stack with a real Redis 7.4.12 high-water mark
(sealed file SHA-256 `cea28066…8dd6`). In fresh processes on the CI-scanned Alpine image (`--read-only`,
`--cap-drop ALL`, uid 1000, `python -I -S`):

| Stage | Result |
|---|---|
| load + predict, 4,800 rows incl. NaN, 0 and ±1e30 | max |proba − xgboost| 9.4e-8, max |margin − xgboost| 9.5e-7, labels equal, bitwise equal to the reference frozen output |
| restart (second fresh process) | identical |
| re-seal to seq 2, restore the seq-1 file | refused: `integrity:replay` |

## 5. GuardDog (14 threat-flagged packages)

At `3a002879` the trading, billing and member-broker reports contain exactly the 200 unique package/version/rule/
location rows in `docs/security/guarddog-findings-table-20261205.md` (only `-`/`_` name spelling differs).
`docs/security/guarddog-exact-row-requests-20261206.tsv` lists all 208 rows (per requirements file) with the
installed wheel, its PyPI-verified SHA-256 and the per-finding reading. For the 35 threat-class rows in alembic,
botocore, flask, hvac, idna, numpy, pandas, psutil, pycryptodome, python-dotenv, pyyaml, setuptools, sqlalchemy and
werkzeug, the wheel and the PyPI sdist (upstream source release) were downloaded and hash-checked again: the
flagged line is identical in the sdist for 35 of 35. No genuine finding was identified, so nothing is remediated;
every row is an exact-row request awaiting approval. `rfc3986-validator` (notebooks only) stays red; options are in
`docs/security/rfc3986-validator-investigation-20261205.md`.

## 6. Gitleaks and the Alpaca key

The working-tree scan still reports the same 16 findings in 9 files; the new files add none. The 16 exact
fingerprints in `owner-exception-requests-20261206.md` are unchanged. The Alpaca paper key pair in history is not
requested and not allowlisted; no further calls were made with it.

## 7. Tests on this change set

| Run | Result |
|---|---|
| Real Redis 7.4.12 (redis 5.0.1), 3 files | 71 passed, 4 skipped (real-outage and run-once cases, listed with reasons in the log); server fingerprint kept |
| Pinned selected suite (Python 3.11.18, xgboost 2.0.3), 32 files | 456 passed, 5 skipped |
| Full `tests/` on the pinned stack vs the same run at base `37ec0548` | head: 5,529 passed, 50 failed, 76 errors; base: 4,400 passed, 58 failed, 76 errors. 0 tests fail at head that do not also fail at base (the 126 are missing optional modules such as `detect_secrets`/`playwright`, git and network access in the offline container) |

CI re-runs the real-Redis and pinned suites in the new `state-protection-certification.yml` workflow and keeps the
Redis `INFO server` output, raw logs, JUnit and `SHA256SUMS.txt`.

## 8. Remaining production storage and trust-anchor requirements (none performed)

- `/data` on Render must be owned by uid 1000 with `state/` and `anchors/` at 0700 (the Dockerfile does not chown
  `/data`); verify with `python -S scripts/check_state_storage.py --redis-readonly` (no `--write-probe`).
- `redis` and `cryptography` must import under the private `python -S` bootstrap.
- Redis must be off-host, `noeviction`, with configured persistence; acceptable evidence is needed if `CONFIG GET save`
  is blocked on Render.
- Recovery public key configured; the offline private key and last-known-good `(seq, sha256)` checkpoints held outside
  Render. A matching rollback of both `/data` and Redis is not detectable without that third anchor.
- One offline-signed recovery per existing snapshot at first enablement, then `--verify-mark` all true.
