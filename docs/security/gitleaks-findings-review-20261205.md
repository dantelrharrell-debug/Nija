# Gitleaks findings review (2026-12-05)

Status: evidence for owner review. Nothing here is applied to `.gitleaks.toml`;
the Gitleaks pre-commit hook keeps failing until the owner decides.

Scanner: the pre-commit hook's Gitleaks v8.18.1 with the repository
`.gitleaks.toml`, `gitleaks detect --no-git --redact`. 19 findings in 11 files.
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
