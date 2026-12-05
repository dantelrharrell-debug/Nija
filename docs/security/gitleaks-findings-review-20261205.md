# Gitleaks findings review (2026-12-05)

Status: evidence for owner review. Nothing here is applied to `.gitleaks.toml`;
the Gitleaks pre-commit hook keeps failing until the owner decides.

Scanner: the pre-commit hook's Gitleaks v8.18.1 with the repository
`.gitleaks.toml`, `gitleaks detect --no-git --redact`. 19 findings in 11 files
before the Alpaca redaction; 17 findings at `788eadd2b`; **16 findings in 9 files at `1d62dfda0`**
(see "Exact-head result" below).
Every file is byte-identical on the PR base
`release/justcall-handoff-only-20261017`; PR #4394 introduces none of them.

## Possible real credential (owner action required)

| File:line | Rule | Finding |
|---|---|---|
| `nija-equity-market-commits.patch:1732-1733` | generic-api-key, alpaca-api-secret | A removed `.env.example` line in the patch holds an Alpaca key ID with the paper-trading `PK` prefix and a 44-character secret, introduced in commit `40926b034` (2026-01-11). |

The values look like a real Alpaca paper-trading key pair, not placeholders.
They are in Git history regardless of the current file, so removing them from
the patch does not end the exposure. Recommended: revoke the key pair in Alpaca,
then redact the two lines in the patch (a reviewed-source digest change). It
must not be allowlisted.

Redaction status: lines 1732-1733 now hold placeholders; the digest change is
recorded in `secret-baseline-refresh-20261205.json`. The key pair remains in Git
history (first added 2026-01-10, e.g. `e50a8c3a3`, `40926b034`, `b6afe232b`,
`363fadd45`), so revocation in Alpaca is still required. History rewriting is
not authorized.

## Reviewed false positives (proposed exact-literal exceptions)

| File:line | Rule | Value is |
|---|---|---|
| `api_server.py:399` | hashicorp-tf-password | Docstring request example; the value is the literal placeholder word for a sample password |
| `examples/platform_integration_demo.py:60` | hashicorp-tf-password | Placeholder hash value in demo code (the literal text "hashed ... here") |
| `bot/failure_mode_auth_classification_v218_patch.py:110` | generic-api-key | Assignment of function `handle_api_failure_v218` |
| `bot/readiness_proof_convergence_v134_patch.py:246,251` | generic-api-key | Assignment of function `observational_gate_v134` |
| `bot/startup_validation.py:468` | private-ssh-key | Help text with a `<base64>` placeholder between PEM markers |
| `web/trading-challenge/render.tiq12-education.yaml:23` | generic-api-key | Render env var name `NIJA_TIQ12_ENABLED` |
| `web/trading-challenge/tests/tiq12-upgrade6-*.test.mjs` (4) | stripe-access-token, generic-api-key | Synthetic `sk_live_abcdefgh1234`, `sk_test_abcdefgh1234`, `whsec_abcdefgh1234` used to test rejection |
| `web/trading-challenge/v515/approved-source-hashes.json` (6) | generic-api-key | SHA-256 digests of approved source files |

The runtime patch modules are byte-pinned by runtime patchers and source
reviews, so inline `gitleaks:allow` comments are not proposed. If approved,
add one `[[allowlist]]`-scoped regex per exact literal above (anchored with
`^...$` and `regexTarget = "secret"`), never a path or rule-wide allowlist.

## Reconciliation at `788eadd2b106ceee8d0c9fc58dc701ee60026f38`

One number: **17 findings, all 17 proposed exact-literal false positives.**
19 = 17 + the 2 Alpaca findings (`generic-api-key` and `alpaca-api-secret`)
on `nija-equity-market-commits.patch:1732-1733`. Those two lines were
redacted to placeholders in `04d60f86d`, so Gitleaks no longer reports them
in the tree. The "18" in an earlier Devin comment was a counting error.

The two Alpaca findings must never be allowlisted: the key pair remains in Git
history, and revocation in Alpaca is unverified. Nothing in this file is applied
to `.gitleaks.toml`; the hook stays red until the owner approves exact entries
after independent verification.

Exact run (same command as the hook, working tree at the commit above,
`--report-format json`), Gitleaks fingerprints:

| # | Fingerprint (file:rule:line) |
|---|---|
| 1 | `api_server.py:hashicorp-tf-password:399` |
| 2 | `bot/failure_mode_auth_classification_v218_patch.py:generic-api-key:110` |
| 3 | `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:246` |
| 4 | `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:251` |
| 5 | `bot/startup_validation.py:private-ssh-key:468` |
| 6 | `examples/platform_integration_demo.py:hashicorp-tf-password:60` |
| 7 | `web/trading-challenge/render.tiq12-education.yaml:generic-api-key:23` |
| 8 | `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:generic-api-key:11` |
| 9 | `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:stripe-access-token:21` |
| 10 | `web/trading-challenge/tests/tiq12-upgrade6-stripe.test.mjs:stripe-access-token:5` |
| 11 | `web/trading-challenge/tests/tiq12-upgrade6-service.test.mjs:generic-api-key:7` |
| 12 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:28` |
| 13 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:32` |
| 14 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:39` |
| 15 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:40` |
| 16 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:42` |
| 17 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:48` |

Reproduce: `gitleaks detect --no-git --redact --config .gitleaks.toml
--report-format json --report-path gitleaks.json` at the commit, then compare
`Fingerprint` values.

## Exact-head result at `1d62dfda072405fc146d90648c6f654f0804304e`

Same command as the hook (Gitleaks v8.18.1, `.gitleaks.toml`, `--no-git --redact`): **16 findings**.

- Removed: #1 `api_server.py:hashicorp-tf-password:399` (owner commit `ba8662f3f` rewrote the docstring).
- Still present: #6 `examples/platform_integration_demo.py:hashicorp-tf-password:60`. Owner commit
  `1d62dfda0` restored the original demo so the reviewed `.secrets.baseline` stays valid; changing it
  needs a reviewed baseline refresh first.
- Not edited: `bot/startup_validation.py` and the three `tiq12-upgrade6-*.test.mjs` files are byte-pinned
  in `docs/security/exact-source-secret-review-20261117.json`; editing them fails the reviewed-context
  secret scan. They stay as findings for owner decision.
- Alpaca: the two findings (`generic-api-key`, `alpaca-api-secret`, `nija-equity-market-commits.patch:1732-1733`)
  do not fire in the tree (redacted in `04d60f86d`) but remain in Git history. **Never allowlisted**;
  revocation unverified.

Remaining 16 (redacted evidence is Gitleaks' own `--redact` output):

| # | Fingerprint | Redacted match | Classification |
|---|---|---|---|
| 1 | `bot/failure_mode_auth_classification_v218_patch.py:generic-api-key:110` | `api_failure = REDACTED` | False positive: assigns the function object `handle_api_failure_v218`. |
| 2 | `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:246` | `apital_readiness_gate = REDACTED` | False positive: assigns function `observational_gate_v134`. |
| 3 | `bot/readiness_proof_convergence_v134_patch.py:generic-api-key:251` | `apital_readiness_gate = REDACTED` | Same as 2. |
| 4 | `bot/startup_validation.py:private-ssh-key:468` | `-----BEGIN REDACTED PRIVATE KEY-----` | False positive: operator help text showing PEM framing with a `<base64>` body; no key material. |
| 5 | `examples/platform_integration_demo.py:hashicorp-tf-password:60` | `password_hash=REDACTED` | False positive: literal placeholder `hashed_password_here` in a demo. |
| 6 | `web/trading-challenge/render.tiq12-education.yaml:generic-api-key:23` | `key: REDACTED` | False positive: env var name `NIJA_TIQ12_ENABLED`. |
| 7 | `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:generic-api-key:11` | object property ending in `Secret`, value REDACTED | False positive: synthetic `sk_test_` fixture in a unit test. |
| 8 | `web/trading-challenge/tests/tiq12-upgrade6-security.test.mjs:stripe-access-token:21` | `REDACTED` | False positive: synthetic `sk_live_` fixture used to assert live keys are rejected. |
| 9 | `web/trading-challenge/tests/tiq12-upgrade6-stripe.test.mjs:stripe-access-token:5` | `REDACTED` | Same as 8. |
| 10 | `web/trading-challenge/tests/tiq12-upgrade6-service.test.mjs:generic-api-key:7` | object property ending in `Secret`, value REDACTED | Same as 7. |
| 11-16 | `web/trading-challenge/v515/approved-source-hashes.json:generic-api-key:{28,32,39,40,42,48}` | `<file>": "REDACTED"` | False positive: SHA-256 digests of approved source files. |

All 16 need owner-approved exact-literal entries after independent verification before the hook can pass.
Nothing is applied to `.gitleaks.toml`.

## Exact-head reconfirmation at `be0cd491197f5dc306c38e054d03ae83cf674d31`

Pre-commit Gitleaks hook (v8.18.1, `.gitleaks.toml`, `--no-git --redact`) on the
clean tree: **16 findings**, the same 16 fingerprints as the table above, no new
file, rule or line. Both Alpaca findings remain absent from the tree, remain in
Git history and are **not allowlisted**; revocation is still unverified. Each
row above is a separate exception request; none is applied to `.gitleaks.toml`.
