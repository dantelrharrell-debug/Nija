# Authenticated `/data` state with an independent Redis high-water mark

Status: implemented and tested in isolation on PR #4394. **Not deployed.** The production configuration
below needs separate owner approval. `allow_new_orders=false` and `READ_ONLY_RECOVERY` are unchanged.

## What changed

- `bot/state_hwm.py` (new): optional independent high-water mark. Enabled only by
  `NIJA_STATE_HWM_BACKEND=redis`; the URL comes from `NIJA_STATE_HWM_REDIS_URL`, else `REDIS_URL`.
  One Redis key per snapshot identity, `nija:state-hwm:v1:<purpose>:<sha256(context)[:32]>`, so no account
  label is stored. The value is `{seq, sha256, kid}` sealed with HMAC-SHA256 under the snapshot key and a
  separate domain tag. Updates use a Lua compare-and-set. Socket timeouts are 3 s, no retry.
- `bot/authenticated_snapshot.py`: when the backend is enabled,
  - `read_state()` checks the mark **after** the envelope and the local anchor have verified. Lower
    sequence → `hwm_rollback`; same sequence, different content → `hwm_mismatch`; missing record →
    `hwm_missing` unless the operator passes `allow_anchor_bootstrap=True`; a genuine newer envelope rolls
    the mark forward (crash between the file commit and the mark update).
  - `write_state()` refuses when the local sequence is below the mark, and advances the mark by
    compare-and-set after the anchor commit. A lost race → `hwm_conflict`.
  - Any Redis error, bad MAC, unknown key ID, wrong identity, malformed record or invalid backend
    value → `hwm_unavailable` / `hwm_invalid` / `hwm_config_invalid`. Nothing is loaded or written.
- The Redis writer lock, nonce keys, heartbeat and kill switch are not touched; the mark uses its own prefix.

## What is and is not protected (demonstrated, not claimed)

| Scenario | Result | Evidence |
|---|---|---|
| Restart, fresh process | reads current state | sim, tests |
| Snapshot file replayed (anchor current) | refused (`replay`) | existing anchor tests |
| **Whole-`/data` rollback (state + anchor together), Redis current** | **refused (`hwm_rollback`) on read and write** | sim, tests (memory + real Redis) |
| Redis record forged without the key | refused (`hwm_invalid`) | sim, tests |
| Redis record from another context / unknown key | refused (`hwm_invalid`) | tests |
| Same sequence, different content | refused (`hwm_mismatch`) | tests |
| Redis refused / black-holed / no URL / bad backend value | refused, file unchanged | sim, tests |
| Redis flushed, evicted or replaced | reads refused (`hwm_missing`) until operator bootstrap | sim, tests |
| Concurrent mark change | refused (`hwm_conflict`) | tests |
| 15 SIGKILLs mid-write (real Redis, `python -S`) | every restart authenticates, mark rolls forward, seq never regresses | sim |
| Key rotation (`NIJA_STATE_HMAC_KEY_PREVIOUS`) | old-key mark accepted, resealed on next write | tests |
| **Disk rolled back AND an older signed record restored into Redis** | **not detected** | test documents the limit |

So this is **not complete rollback protection**: an actor who can write both `/data` and Redis (or an
operator restoring matching backups of both) can restore an older, self-consistent state. Restoring an
older Redis backup alone is safe (the newer envelope rolls the mark forward).

## Render stand-in results (local, `python -S`, uid 1000, read-only root fs, one `/data` volume)

`scripts/render_state_hwm_stand_in.py`: **22/22 passed** (log below). Local stand-in only;
the live service `srv-d98dsr5aeets73fpbaqg` was not accessed.

- A freshly created volume is `root:root 0755`; the `nija` user (uid 1000, gid 103) cannot create
  `/data/nija`, and `write_state()` refuses (`anchor_dir_invalid`). After `chown 1000:103 /data`
  (mode 0700) everything works. **The live `/data` owner and mode have not been verified.**
- Under `python -S`, `site-packages` is not on `sys.path`; the sim added it explicitly. The private
  `/etc/secrets/.render-ledger-bootstrap.py` is not in the repository, so whether it restores
  `site-packages` before importing `bot` (and therefore `redis`) is **unverified**. With the backend
  enabled and `redis` not importable, state access refuses (`hwm_unavailable`).
- Created paths: `/data/nija/state` and `/data/nija/anchors` are 0700, state files 0600.

## Proposed production configuration (for separate approval — not applied)

Read-only checks first, from a Render shell during an approved window:

```sh
id; stat -c '%u:%g %a' /data; df -h /data
python -S -c "import sys; print(sys.path)"   # what the bootstrap starts with
```

Then, only after approval:

| Variable | Value | Note |
|---|---|---|
| `NIJA_STATE_HMAC_KEY` | 32+ random bytes, Render **secret env var** | a Render secret *file* is refused (mode too open) |
| `NIJA_STATE_CONTEXT` | e.g. `account=kraken-platform` | must never change for the same state |
| `NIJA_STATE_ANCHOR_DIR` | `/data/nija/anchors` | pre-create, owner = service uid, mode 0700 |
| state files | `/data/nija/state/` | same owner, mode 0700 |
| `NIJA_STATE_HWM_BACKEND` | `redis` | |
| `NIJA_STATE_HWM_REDIS_URL` | the existing Redis URL (or unset to use `REDIS_URL`) | no new service |
| `ALLOW_NEW_ORDERS` / `allow_new_orders` | `false` | unchanged |
| mode | `READ_ONLY_RECOVERY` | unchanged |

Redis requirements before enabling: persistence on (AOF or RDB) and an eviction policy that cannot
evict keys without a TTL (`noeviction` or `volatile-*`). Otherwise a restart or eviction produces
`hwm_missing` and learning state stays unloaded until an operator re-runs the bootstrap read. First
enablement: one read with `allow_anchor_bootstrap=True` per snapshot identity, after confirming the
current files are the intended ones.

Rollback: unset `NIJA_STATE_HWM_BACKEND` (the anchor-only protection remains) and redeploy the previous
approved image. No state migration is needed; the mark is advisory data under its own key prefix.

## Stand-in log

Run: `nija-alpine-main:local` (`sha256:b0040395…`), uid 1000, `--read-only --tmpfs /tmp`, each step in a fresh `multiprocessing` spawn interpreter (inherits `-S`), named volume on `/data`, `redis:7-alpine` on an internal network.

```text
PASS uid is non-root [uid=1000 gid=103]
PASS root filesystem read-only
PASS /data writable by service user [/data owner=1000:103 mode=0o700]
PASS bootstrap of python -S path imports bot + redis
PASS first write seq1 establishes the mark [1]
PASS write seq2 [2]
PASS restart: fresh process reads seq2 [{"v":2} 2]
PASS state/anchor paths are not group/world accessible [{'/data/nija/state': '0o700', '/data/nija/anchors': '0o700', '/data/nija/state/live_rl_feedback.json': '0o600'}]
PASS whole-/data rollback (state+anchor) refused on read [hwm_rollback: seq 1 is older than the independent mark 2]
PASS whole-/data rollback refused on write [hwm_rollback: local state 1 is older than the independent mark 2]
PASS clean re-initialisation after wipe [1]
PASS one Redis record, context hashed (no account label in key) [nija:state-hwm:v1:live_rl_feedback:035919c3dc7cde50d7ae523d76c59bb3]
PASS unauthorized Redis write (no key) refused [hwm_invalid: bad record signature]
PASS garbage Redis record refuses writes [hwm_invalid: record fields]
PASS Redis flush: read refused until operator bootstrap [hwm_missing: no independent high-water mark; operator must initialise it]
PASS explicit operator bootstrap re-initialises the mark [{"v":10} 1]
PASS Redis refused connection: write fails closed [hwm_unavailable: ConnectionError 0.9s]
PASS Redis black-holed: read fails closed within timeout [hwm_unavailable: TimeoutError 4.0s]
PASS no file change while Redis unavailable
PASS unknown backend value fails closed [hwm_config_invalid: NIJA_STATE_HWM_BACKEND must be 'redis' or unset]
PASS backend enabled without URL fails closed [hwm_config_invalid: NIJA_STATE_HWM_REDIS_URL or REDIS_URL is required]
PASS 15 SIGKILLs mid-write: every restart authenticates, mark rolls forward, seq never regresses [{"v":20} 414]
SUMMARY 22/22 passed
```

Pinned Python 3.11 (`xgboost 2.0.3`, `redis 5.0.1`): `tests/test_state_hwm_redis.py` 25 passed, 3 skipped (each variant-only test skips on the other backend); with the snapshot, rollback, XGBoost, meta-optimizer and Alpine candidate suites: 199 passed, 4 skipped.
