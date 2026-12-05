# CodeQL review: nonce-scope hashing and key-id logging

Status: evidence for owner review. No alert is dismissed and no code is changed
by this document. Every alert below is open on `refs/heads/main` and on the PR
base `release/justcall-handoff-only-20261017`; none is introduced by PR #4394.
The PR's CodeQL check reports the first four as "new" only because the PR
edits other lines in those files.

| Alert | Rule | Location | Fails PR check |
|---|---|---|---|
| 19526 | `py/weak-sensitive-data-hashing` | `kraken_private_nonce.py:18` | yes |
| 5809 | `py/weak-sensitive-data-hashing` | `bot/distributed_nonce_manager.py:479` | yes |
| 5625 | `py/clear-text-logging-sensitive-data` | `validate_all_env_vars.py:63` | yes |
| 5626 | `py/clear-text-logging-sensitive-data` | `validate_all_env_vars.py:67` | yes |
| 8793 | `py/clear-text-logging-sensitive-data` | `bot/distributed_nonce_manager.py:1099` | no |

## 19526 — SHA-256 of the Kraken API key in `_request_locks`

- The digest is an in-process lock-table key, not stored credential material.
  It never leaves the process and is not persisted or logged.
- It must equal the scope key computed by
  `bot/runtime_kraken_credential_lock_scope_v293_patch.py` (`hashlib.sha256(material).hexdigest()`),
  because `_scoped_lock(scope_key)` returns the shared `RLock` for that credential.
  Any other derivation (PBKDF2, scrypt, HMAC, salted hash) yields a different
  key, so auxiliary requests and `broker_manager` requests would take
  different locks and could allocate or transmit nonces concurrently. That
  re-opens the duplicate/out-of-order nonce path this module exists to close.
- The CodeQL rule targets password storage, where a low-entropy secret can be
  brute-forced from a fast hash. A Kraken API key is a server-generated random
  token, so pre-image search over a SHA-256 digest is not practical, and an
  attacker who can read process memory already has the key itself.

Assessment: false positive for this use. Changing the hash would weaken nonce
authority. Recommended action: dismiss as "false positive" with a link to this
file, by the owner.

## 5809 — `make_api_key_id()` SHA-256 prefix

`make_api_key_id(raw_api_key)` returns `sha256(raw_api_key).hexdigest()[:16]`.
The value is the Redis namespace for the per-key nonce lease and high-water
mark (`nija:kraken:nonce:<key_id>` and lease keys), not stored credential material. The same
password-storage reasoning as 19526 applies: the input is a random
server-issued token, not a guessable password. Replacing the derivation would
move every key's high-water mark to a new Redis key, so the next process would
start below the nonce Kraken last accepted and could send rejected or
out-of-order nonces.

Assessment: false positive for this use. Changing the hash would weaken nonce
monotonicity. Recommended action: owner dismissal as "false positive".

## 5625 / 5626 — `_ok()` / `_fail()` in `validate_all_env_vars.py`

The credential callers pass a fixed label plus the display value from `_check_var()`,
which is one of `(not set)`, `(placeholder)` or `_mask(value)` =
`<N chars>`. No secret value or substring reaches `print`. The flagged flow is
CodeQL's name heuristic: the variable `secret_name` holds the environment
variable *name* (for example `KRAKEN_API_SECRET`), and the heuristic treats any
identifier containing `secret` as sensitive. This is a manual diagnostic
script, not part of the runtime path.

Assessment: false positive. Renaming variables only to avoid the heuristic is
not proposed. Recommended action: owner dismissal as "false positive".

## 8793 — `KRAKEN_NONCE_LEASE_CANONICAL_HANDOFF` log line

The logged values are:

- `key_id`: `make_api_key_id(raw_key)` = first 16 hex characters (64 bits) of
  `sha256(raw_key)`. It is the Redis namespace for the per-key nonce lease and
  high-water mark, and is documented as safe to log. It cannot be reversed to
  the key. Changing it would move the nonce high-water mark to a new Redis key,
  which can regress nonces after deployment.
- `lease_version`: integer fencing counter.
- `previous_owner`: the lease holder's owner id (`uuid4` or host/pid string),
  not credential material.

CodeQL taints `key_id` because it is derived from the API key. No secret,
partial secret, or reversible encoding is logged.

Assessment: false positive. Recommended action: dismiss as "false positive"
with a link to this file, by the owner.

## Verification commands

```bash
grep -n "hashlib.sha256" kraken_private_nonce.py \
  bot/runtime_kraken_credential_lock_scope_v293_patch.py
sed -n 471,479p bot/distributed_nonce_manager.py
sed -n 102,135p validate_all_env_vars.py
gh api "repos/dantelrharrell-debug/Nija/code-scanning/alerts?ref=refs/heads/release/justcall-handoff-only-20261017&tool_name=CodeQL&per_page=100" \
  --paginate --jq '.[] | select(.number|IN(19526,5809,5625,5626,8793)) | [.number,.state]'
sed -n 1094,1102p bot/distributed_nonce_manager.py
```
