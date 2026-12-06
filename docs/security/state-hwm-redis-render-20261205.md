# Authenticated `/data` state with an independent Redis high-water mark

Status: implemented and tested in isolation on PR #4394 (protected mode now requires the mark). **Not deployed.** The production configuration
below needs separate owner approval. `allow_new_orders=false` and `READ_ONLY_RECOVERY` are unchanged.

## What changed

- `bot/state_hwm.py`: independent high-water mark. One Redis key per snapshot identity,
  `nija:state-hwm:v1:<purpose>:<sha256(context)[:32]>` (no account label stored). The value is
  `{seq, sha256, kid}` sealed with HMAC-SHA256 under the snapshot key and a separate domain tag. Updates
  use a Lua compare-and-set. Socket timeouts are 3 s, no retry. URL: `NIJA_STATE_HWM_REDIS_URL`, else `REDIS_URL`.
- **Protected mode requires it.** `NIJA_STATE_HWM_BACKEND` unset, empty, `off` or `none` → every protected
  read and write refuses (`hwm_required`); any other value except `redis` → `hwm_config_invalid`. A production
  signal (`RENDER=true`, `NIJA_ENV=production`, …) keeps protected mode even if `standard` is set, so removing
  configuration cannot switch replay protection off. Standard (migration) mode uses the mark only if configured.
- **A lost mark is never re-created implicitly.** Only the very first write of an identity (no sealed file, no
  anchor, nothing seen in this process) creates it. After a delete, flush, eviction or a Redis restore that
  lost the key, reads, `allow_anchor_bootstrap=True` reads and writes all refuse (`hwm_missing`).
- **Authorized recovery** (`recover_hwm()`, `scripts/state_hwm_recovery.py`): an Ed25519 authorization
  signed offline for the exact `(purpose, context, seq, sha256)` on disk, valid for at most 15 minutes. The
  service holds only the public key (`NIJA_STATE_HWM_RECOVERY_PUBKEY`). Recovery refuses if a mark exists
  (compare-and-set from absent), if the envelope or local anchor fails, or if the authorization is expired,
  for another identity or for other content.
- `read_state()` checks the mark after the envelope and local anchor verify: lower sequence → `hwm_rollback`;
  same sequence, other content → `hwm_mismatch`; a genuine newer envelope rolls the mark forward (crash between
  file commit and mark update). `write_state()` refuses a local sequence below the mark and advances the mark
  by compare-and-set after the anchor commit (`hwm_conflict` on a lost race).
- Redis errors, a missing `redis` module (e.g. `python -S` without site-packages), bad MAC, unknown key ID,
  wrong identity or malformed record → `hwm_unavailable` / `hwm_invalid`. Nothing is loaded or written.
- The Redis writer lock, nonce keys, heartbeat and kill switch are not touched; the mark has its own prefix.

## What is and is not protected (demonstrated, not claimed)

| Scenario | Result | Evidence |
|---|---|---|
| Restart, fresh process; 15 SIGKILLs mid-write | reads current state; seq never regresses | sim, tests |
| Whole-`/data` rollback (stale backup), Redis current | refused (`hwm_rollback`) on read and write | sim, tests (memory + real Redis 5.0.1 client) |
| Redis key deleted / flushed / evicted | read, bootstrap read and write refused (`hwm_missing`); key stays absent | sim, tests |
| **`/data` rollback + Redis flush** | refused (`hwm_missing`); recovery for the real newer state does not match the old disk | sim, tests |
| Recovery: unknown key, expired, >15 min, other seq/content/identity, tampered, malformed, no public key | refused (`hwm_recovery_refused`) | sim, tests |
| Recovery token reused while a mark exists | refused | sim, tests |
| Backend setting removed / `off` / `none`, including under `RENDER=true` with `standard` | refused (`hwm_required`) | sim, tests |
| Redis refused / black-holed / no URL / bad value / `redis` not importable | refused, file unchanged | sim, tests |
| Redis record forged, foreign context or unknown key; same seq other content | refused | sim, tests |
| Split-brain writer on a cloned or empty disk | refused once the shared mark is ahead (`hwm_rollback`) | tests |
| 4 concurrent writers on one disk | serialised; sequences contiguous; mark equals final state | tests |
| Older Redis backup alone, newer disk | mark rolls forward | tests |
| **Disk rolled back AND the matching older signed record restored into Redis** | **not detected** | tests document the limit |

This is **not complete rollback protection**: an actor who can write both `/data` and Redis can restore an
older self-consistent pair. An operator who signs a recovery for an older state authorizes a rollback; the
procedure requires comparing `inspect` output with independently retained evidence first. A recovery
authorization can be replayed inside its 15-minute window if the mark is lost again in that window.

## Render stand-in results (local, `python -S`, uid 1000, read-only root fs, one `/data` volume)

`scripts/render_state_hwm_stand_in.py`: **33/33 passed** (log below). Local stand-in only;
the live service `srv-d98dsr5aeets73fpbaqg` was not accessed.

- **`/data` ownership.** A freshly created Docker volume is `root:root 0755`: uid 1000 cannot create
  `/data/nija`, and protected writes refuse (`anchor_dir_invalid`). With `/data` owned `1000:103`, mode
  0700, everything works. **The live Render `/data` owner and mode are unverified.**
- **`python -S` dependencies.** `scripts/check_state_storage.py` run as `python -S` in the Alpine main image
  reports `site_packages_on_path: []` and `redis`/`cryptography` **not importable**. Without `-S` the image's
  `.pth` hooks start runtime patches, so the plain interpreter is not a safe probe either. The private
  `/etc/secrets/.render-ledger-bootstrap.py` is not in the repository and was not read; whether it adds
  site-packages before `bot` is imported is **unverified**. If it does not, protected state access refuses
  (`hwm_unavailable`); it never skips the check.

## Read-only storage diagnostic (stand-in result)

`python -S scripts/check_state_storage.py --redis-readonly` as uid 1000 on the Alpine main image, `/data` a named
volume, Redis 7 on a separate container (prints names, owners, booleans and versions only):

| Check | plain `python -S` | `python -S` with site-packages restored (what the bootstrap must do) |
|---|---|---|
| `/data` mount | dedicated `ext4` mount, read-write | same |
| `/data/nija/{state,anchors}` | present, owner 1000, 0700 | same |
| `import redis` / `cryptography` | `ModuleNotFoundError` | 5.0.1 / 50.0.0 |
| Redis PING, off-host | not reachable (no client) | PING ok, `off_host=true` |
| Redis persistence / eviction | — | RDB last save ok, AOF off, `maxmemory-policy noeviction` |
| `nija:state-hwm:v1:*` marks | — | 1 (count only, no values) |

The off-host check refuses a loopback or Unix-socket Redis: the independent mark must not live on the
host whose disk it protects. The live Render result has not been collected.

## Proposed production configuration (for separate approval — not applied)

Read-only checks first, from a Render shell during an approved window (prints names, owners and booleans only):

```sh
python -S scripts/check_state_storage.py            # as the bootstrap starts Python
python -S scripts/check_state_storage.py --redis-readonly   # PING, INFO persistence/memory/eviction, SCAN count
python -S scripts/check_state_storage.py --redis-readonly --verify-mark live_rl:2:33554432:/data/nija/state/<file>
python -S scripts/check_state_storage.py --write-probe   # only with approval: creates /data/nija/{state,anchors}
```

`--verify-mark PURPOSE:SCHEMA:MAX_BYTES:PATH[:CONTEXT]` (CONTEXT defaults to `NIJA_STATE_CONTEXT`; the
live-learning context carries the `|strategies=N` suffix) calls `authenticated_snapshot.verify_readonly`, which
reuses `_parse_envelope`: header MAC and key ID, purpose, schema, context, sequence, size and payload SHA-256
are verified before the local anchor and the independent mark (one GET) are compared with it. It takes no lock
file, never appends to the anchor, never touches the mark and does not change process state. `matches_disk`
is `true` only for an authentic envelope whose mark equals it; `marks_valid_and_current` also requires the
anchor to match. Known purposes: `live_rl:2:33554432`, `meta_optimizer:1:16777216`,
`trade_quality_model:2:67108864`. Errors are stable categories (`bad_signature`, `digest_mismatch`,
`redis_unreachable`, `redis_auth_failed`, …); exception messages are never printed.

Redis requirements are strict: `maxmemory-policy` must be exactly `noeviction` (volatile policies can evict the
fencing, nonce and heartbeat keys that share this Redis), and persistence must be configured — AOF enabled with
a healthy last write, or an RDB `save` schedule (CONFIG GET) with a healthy last save. If CONFIG is disabled
and AOF is off, persistence is reported unverifiable and the requirement fails.

Real-Redis tests (redis 5.0.1 client): valid snapshot → `matches_disk=true`; altered payload →
`digest_mismatch`; replaced body (same size) → `digest_mismatch`; replaced body (other size) →
`size_mismatch`; zeroed MAC and forged seq/digest → `bad_signature`; unknown key → `unknown_key`; wrong
schema/context/purpose → refused; stale restored mark → `false`; deleted mark → `mark_present=false`;
`volatile-lru`/`volatile-ttl`/`allkeys-lru` refused; `save ""` with AOF off refused. During a full
`--redis-readonly --verify-mark` run, Redis `rdb_changes_since_last_save`, every key, value and TTL, and every
file's inode, size, mtime and mode under the test root are unchanged; the commands issued are only PING, INFO,
CONFIG GET, SCAN, GET, SELECT and CLIENT SETINFO. In the Alpine main image as uid 1000 with a read-only root,
plain `python -S` reports `hwm_unavailable` (no `redis`), and `python -S` with site-packages on `sys.path`
reports the full envelope, anchor and mark as current. This supersedes Claude's suggested stdlib
re-implementation of the envelope check (same cases covered, no duplicated MAC logic).

`/data` for uid 1000 (gid 103), choose one with the owner:

1. If Render already mounts `/data` writable by the service user: pre-create `/data/nija/state` and
   `/data/nija/anchors` with mode 0700 (`--write-probe` does exactly this) and stop.
2. If `/data` is root-owned: the service cannot change it as uid 1000. A one-time root step is needed
   (e.g. a reviewed image change whose entrypoint runs `install -d -o 1000 -g 103 -m 0700 /data/nija
   /data/nija/state /data/nija/anchors` as root, then drops to uid 1000). That is a startup change and needs
   separate review; it is not in this PR.

Then, only after approval:

| Variable | Value | Note |
|---|---|---|
| `NIJA_STATE_HMAC_KEY` | 32+ random bytes, Render **secret env var** | a Render secret *file* is refused (mode too open) |
| `NIJA_STATE_CONTEXT` | e.g. `account=kraken-platform` | must never change for the same state |
| `NIJA_STATE_ANCHOR_DIR` | `/data/nija/anchors` | owner = service uid, mode 0700 |
| state files | `/data/nija/state/` | same owner, mode 0700 |
| `NIJA_STATE_HWM_BACKEND` | `redis` | **mandatory** in protected mode |
| `NIJA_STATE_HWM_REDIS_URL` | the existing Redis URL (or unset to use `REDIS_URL`) | no new service |
| `NIJA_STATE_HWM_RECOVERY_PUBKEY` | public half of the offline recovery key | not secret; private half stays offline |
| `ALLOW_NEW_ORDERS` / `allow_new_orders` | `false` | unchanged |
| mode | `READ_ONLY_RECOVERY` | unchanged |

Redis before enabling: persistence on (AOF or RDB) and an eviction policy that cannot evict keys without a
TTL (`noeviction` or `volatile-*`); otherwise a restart or eviction produces `hwm_missing` and learning state
stays unloaded until an authorized recovery. Existing sealed state from before this change has no mark, so
first enablement is an authorized recovery per identity: `inspect`, compare with retained evidence, `sign`
offline, `apply`.

Rollback never disables the mark: keep `NIJA_STATE_HWM_BACKEND=redis` and redeploy the previously approved
image. If the mark itself blocks loading, learning state stays unloaded (rule-based fallback, orders still
disabled) until an authorized recovery; do not unset the backend or restore older `/data` or Redis copies.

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
PASS Redis key deleted: read refused [hwm_missing: no independent high-water mark; it is only re-created by an offline-signed recovery authorization]
PASS Redis key deleted: write refused (no silent re-creation) [hwm_missing: established state has no independent mark; refusing to re-create it without an offline-signed recovery authorization]
PASS anchor bootstrap flag cannot re-create the mark [hwm_missing: no independent high-water mark; it is only re-created by an offline-signed recovery authorization]
PASS recovery signed by an unknown key refused [hwm_recovery_refused: authorization was not signed by the recovery key]
PASS recovery for other state refused [hwm_recovery_refused: authorization does not match the authenticated state on disk]
PASS offline-signed recovery re-creates the exact mark [1]
PASS recovery token cannot overwrite an existing mark [hwm_recovery_refused: a mark exists; recovery only re-creates a missing mark]
PASS read after recovery [{"v":10} 1]
PASS combined /data rollback + Redis flush: read refused [hwm_missing: no independent high-water mark; it is only re-created by an offline-signed recovery authorization]
PASS combined /data rollback + Redis flush: write refused [hwm_missing: established state has no independent mark; refusing to re-create it without an offline-signed recovery authorization]
PASS recovery for the real (newer) state does not match the rolled-back disk [hwm_recovery_refused: authorization does not match the authenticated state on disk]
PASS protected mode with NIJA_STATE_HWM_BACKEND='' refused [hwm_required: protected mode requires NIJA_STATE_HWM_BACKEND=redis for independent replay protection]
PASS protected mode with NIJA_STATE_HWM_BACKEND='off' refused [hwm_required: protected mode requires NIJA_STATE_HWM_BACKEND=redis for independent replay protection]
PASS Redis refused connection: write fails closed [hwm_unavailable: ConnectionError 1.2s]
PASS Redis black-holed: read fails closed within timeout [hwm_unavailable: TimeoutError 4.2s]
PASS no file change while Redis unavailable
PASS unknown backend value fails closed [hwm_config_invalid: NIJA_STATE_HWM_BACKEND must be 'redis']
PASS backend enabled without URL fails closed [hwm_config_invalid: NIJA_STATE_HWM_REDIS_URL or REDIS_URL is required]
PASS 15 SIGKILLs mid-write: every restart authenticates, mark rolls forward, seq never regresses [{"v":20} 301]
SUMMARY 33/33 passed
```

Pinned Python 3.11 (`xgboost 2.0.3`, `redis 5.0.1`, `cryptography 50.0.0`) against a real Redis 7 server: HWM, storage-tool, snapshot, rollback, model I/O, XGBoost, meta-optimizer and Alpine candidate suites: see the PR comment for the exact count on the pushed commit.
