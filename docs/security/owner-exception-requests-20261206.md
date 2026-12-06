# Owner exception requests and remaining scanner dispositions (2026-12-06)

Status: requests only. Nothing here is applied: no `.gitleaksignore`, no `# nosec`, no GuardDog
exception list, no VEX passed to any scanner. Every gate keeps its current threshold and keeps failing
until the owner approves an exact row and an independent reviewer attests it.

## 1. Bandit: one introduced finding

| Row | Finding | Status |
|---|---|---|
| B1 | `scripts/run_precommit_validation.py` B603 (LOW) in `git_paths` | Request |

The PR added two `git` queries to the pre-commit report helper. They now share one call site that runs
the absolute path from `shutil.which("git")` with a fixed argv (`diff --name-only --no-renames -z --` or
`ls-files -z --`), `shell=False`, stdin closed, a 15 s timeout and no caller-supplied argument; if git is
missing or fails, the report omits paths. That removed the B607 partial-path findings and one of the two
B603 calls. B404 (import) and the B603 on `run()` exist at the base commit `37ec0548` and are unchanged.
Requested exception: B603 on this single line only, with no rule-wide or file-wide skip.
Full unfiltered Bandit output and the per-finding list of everything introduced since base `37ec0548` are in
`docs/security/pr4394-certification-20261206.md` section 2; the only MEDIUM finding in non-test code
(B108 in `scripts/render_state_hwm_stand_in.py`) is fixed rather than requested.

## 2. Gitleaks: 16 working-tree findings (hook runs `--no-git`)

All 16 already existed at base `37ec0548`. Per-finding rationale is in
`docs/security/gitleaks-findings-review-20261205.md`: function assignments (3), a PEM help text with a
`<base64>` placeholder (1), a demo placeholder hash (1), a Render env var name (1), synthetic Stripe
values used to test rejection (4), and SHA-256 digests of approved source files (6).
If approved, only these exact fingerprints would go into `.gitleaksignore`, with no path or rule allowlist:

| Proposed `.gitleaksignore` line |
|---|
| `bot/failure_mode_auth_classification_v218_patch.py:generic-api-key:110` |
| `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:246` |
| `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:251` |
| `bot/startup_validation.py:private-ssh-key:468` |
| `examples/platform_integration_demo.py:hashicorp-tf-password:60` |
| `web/trading-challenge/render.tiq12-education.yaml:generic-api-key:23` |
| `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:generic-api-key:11` |
| `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:stripe-access-token:21` |
| `web/trading-challenge/tests/tiq12-upgrade6-stripe.test.mjs:stripe-access-token:5` |
| `web/trading-challenge/tests/tiq12-upgrade6-service.test.mjs:generic-api-key:7` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:28` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:32` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:39` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:40` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:42` |
| `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:48` |

**Not requested:** the Alpaca paper-trading key pair in history (`40926b034`, the
`nija-equity-market-commits.patch` and `.env.example` rows). On 2026-12-05 a read-only
`GET /v2/account` with that pair returned 200 on the paper API and 401 on the live API, so it is an
active, unrevoked credential. It must be revoked in Alpaca; it will not be allowlisted.

## 3. GuardDog

Row-by-row evidence is in `docs/security/guarddog-findings-table-20261205.md` (every flagged line
compared with the installed Linux wheel, checked against PyPI SHA-256) and
`docs/security/guarddog-exception-proposal-sqlalchemy-2.0.58.md`. Rechecked on `70ba242d`
(run 47598476907): the trading, billing and member-broker reports contain the same packages, versions,
rules and locations as that table. The installed wheel
`sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl`
has SHA-256 `3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`, which equals the file
PyPI published on 2026-11-16. The notebooks report (`requirements-notebooks.txt`, not in any production
image) is reviewed separately in `docs/security/rfc3986-validator-investigation-20261205.md`.

Exact-row requests for every production finding (208 rows across the three requirement files, each with
package, version, installed wheel, PyPI-verified wheel SHA-256, rule and file:line) are in
`docs/security/guarddog-exact-row-requests-20261206.tsv`. For the 35 threat-class rows (14 packages) the flagged
line was also found identical in the PyPI sdist. Approval would be per row; no package- or rule-wide entry is
requested, and the checker still consumes no exception list.

## 4. Debian images: remediation, not exceptions

On `70ba242d`, Trivy reports 48 HIGH (main) and 47 HIGH (api, dashboard, gateway), 0 CRITICAL. None of
the 48 has a Debian fixed version (util-linux family, libsqlite3-0, perl-base, ncurses, systemd).
No exception is requested; the remediation is the Alpine migration below. The retirement and rollback plan is in
`docs/security/debian-retirement-alpine-migration-plan-20261206.md` (not executed).

## 5. Alpine images and CVE-2026-119586

All four Alpine images ship `sqlite-libs 3.54.1-r100`. The vendor patch's database-level hardening is
present (the hostile-schema test rejects as Amazon's patched build does). The vulnerable `.recover`
shell code is absent: no `sqlite3` CLI entry and no recover code in the library
(`docs/security/alpine-four-image-compat-cve-2026-119586-20261205.md`). Grype still matches by version.

`scripts/bind_vex_to_image.py` replaces only the product digest of the reviewed OpenVEX template with
the scanned image ID. CI now writes `vex-build-bound-draft.openvex.json` for the exact image Grype scans,
validates it against that image's filesystem, and keeps the image as artifact
`isolated-alpine-image-<sha>` (30 days). Locally the four retained images all validate (binding_valid=true):

| Image | Image ID |
|---|---|
| main | `sha256:b0040395b494888c4a212535c4cd601f9049ccb9cfa3c7ec28113a533ae0256a` |
| api | `sha256:7f73dd11dac9e9312760cedff583bcdd2b9755396dd004b51b6d20a5fba9047e` |
| dashboard | `sha256:f37ae56fccf0583ae99667510d6f242292e86c0c1a5eaa867b4c8396a70ad1f9` |
| gateway | `sha256:9b1b51e2b9e6ad10d505fdb9bb95ab294b11db2726253da29db44d2cc7264215` |

Request V1: approve the draft for one exact image ID as a `not_affected` disposition. Until then
the Grype gate stays red. Retained archives, SBOMs, file lists and per-image binding results for all four images
and for the CI-scanned image are listed in `docs/security/pr4394-certification-20261206.md` section 3. The
workflow guard that keeps the draft away from scanners is now YAML-aware and per step (same document, section 1).

## 6. CI merge reference

`057b7297` is GitHub's earlier test merge of base `37ec0548` with the previous head `38e2eeb0`.
The runs on `70ba242d` checked out `0bb25133` = base `37ec0548` + head `70ba242d`, which is the PR's
current `merge_commit_sha`. There is no discrepancy.
