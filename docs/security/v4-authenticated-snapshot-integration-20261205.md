# Claude v4 authenticated snapshots: integration and isolated verification (2026-12-05)

Status: evidence for independent review. Changes no gate, scanner setting, risk control or order path.
`allow_new_orders=false` and `READ_ONLY_RECOVERY` are untouched.

## Integration

| Item | Value |
|---|---|
| Patch | `0001-consolidated-authenticated-snapshots-on-5817203.patch`, SHA-256 `4934432541cabc14bacf47095134da5296588dc115fe16d6ceb20e6a50e0eb51` (matches the handoff) |
| PR head before | `a7f8fced8677d1459a9da8f07903511adb4e82cb` (docs-only on top of the patch base `5817203d1`) |
| Applied | `git am --3way`, no conflicts; commits `a2aa9f015`, `0aad78316` |
| Overlap | None: `a7f8fced8` touched only `docs/`; the patch touches 11 code/test files |
| Added here | `5f8a37445`: certified XGBoost persistence (below); absolute `chattr` path in one test (Bandit B607 x2) |

## Tests (pinned Python 3.11, genuine SDKs, no stubs)

Image `nija-py311-test` (Python 3.11) with the hash-checked `requirements.txt` virtualenv (numpy 1.26.3,
scikit-learn 1.5.2, xgboost 2.0.3, krakenex 2.2.2, pykrakenapi 0.3.2), `--network none`.

| Set | Result |
|---|---|
| Selected regression set (Kraken recovery, startup ordering, liveness, alias audit, nonce, writer epoch, JSON state, v4 suites) | 1516 passed, 1 skipped, 0 failed |
| v4 suites + JSON state (4 files) | 151 passed, 1 skipped |
| Skipped test | `test_os_append_only_attribute_blocks_truncation_when_available` (needs `chattr`); run separately as root with `CAP_LINUX_IMMUTABLE` on ext4: passed |

## XGBoost persistence

The filter trains `xgboost.XGBClassifier` whenever xgboost is installed, so the v4 refusal would have left the
production filter permanently untrained. `bot/safe_model_io.py` now freezes exactly one shape:
`binary:logistic` + `gbtree`, one target, no categorical splits, no early-stopping truncation.

- Stored as JSON inside the existing authenticated envelope (`nija-frozen-xgb-v1`); no pickle/joblib/UBJ.
- Inference is NumPy only: float32 inputs, strict `<` splits, XGBoost `default_left` for NaN, float32 sum.
- Before writing, the frozen copy is compared with `model.predict(output_margin=True)` on a deterministic probe
  (including NaN rows); any difference above 1e-5 refuses the save. Tampered documents fail structural checks.
- Anything else (other objectives, `gblinear`/`dart`, regressors, other estimators) is refused, not degraded.
- Tests: round-trip probabilities within 1e-6 and identical labels on 900 rows; float32 split-boundary rows;
  refused objective/booster; unfaithful copy never persisted; five tamper mutations refused.
- A refused or missing model keeps the filter untrained; it then uses its existing rule-based fallback and logs
  `Model refused (...)` at ERROR. No silent fallback.

## Key storage, anchors, rotation and crash recovery (isolated)

Run in the Python 3.11 image as uid 10001, read-only root filesystem, `--network none`, separate tmpfs mounts
for state, anchors and keys, ephemeral random keys (never printed). Result: 16/16 passed.

| Check | Result |
|---|---|
| Write/read across fresh processes with an env key | pass |
| Older snapshot replayed after restart | refused: `replay: seq 1 is older than committed 2` |
| Anchor directory separate from state directory | pass |
| Key file mode 0444 | refused: `key_file_permissions`; 0400 accepted |
| Rotation: previous key accepted with `rotate=True`, resealed, previous key retired | pass |
| Retired key afterwards | refused: `anchor_invalid` |
| 20 SIGKILLs during continuous writes | state authenticates, no regression; next write succeeds |
| Missing key / missing anchor directory | refused: `key_required` / `anchor_required` |

Render notes (not verified on Render itself; no Render access was used):
- Use a secret **environment variable** for `NIJA_STATE_HMAC_KEY`. A Render secret file is refused unless its
  mode excludes group/other access; that check is not relaxed.
- A Render service has one persistent disk. A separate directory on it stops casual state/anchor mix-ups but
  not a whole-disk snapshot rollback. Truly independent anchor storage needs a second volume or service.
- `chattr +a` needs `CAP_LINUX_IMMUTABLE`, which Render does not grant; the code still opens anchors
  append-only and MAC-chains them, and truncation alone is detected.

Harness (SHA-256 `4b62cbfd83e91bd85990e16539b6b890b91df160b7591f0724c7576f6d7c7ed4`):

```python
"""Isolated Render-like check of authenticated snapshots: env/file keys, separate anchor volume, rotation, restart, crash."""
import os, shutil, signal, subprocess, sys, time
sys.path.insert(0, "/src")
from bot import authenticated_snapshot as snap

STATE, ANCH, KEYS = "/var/data/state", "/var/anchors", "/var/keys"
P = os.path.join(STATE, "meta.json")
PUR, SCH, MAX = "meta_optimizer", 1, 1 << 20
k1, k2 = os.urandom(32).hex(), os.urandom(32).hex()
base = {"NIJA_STATE_INTEGRITY_MODE": "protected", "NIJA_STATE_ANCHOR_DIR": ANCH, "NIJA_STATE_CONTEXT": "account=sim"}
res = []

def run(code, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("NIJA_STATE")}
    e.update(base); e.update(env)
    pre = "import sys;sys.path.insert(0,'/src');from bot import authenticated_snapshot as s\n"
    r = subprocess.run([sys.executable, "-c", pre + code], env=e, capture_output=True, text=True)
    out = [l[7:] for l in r.stdout.splitlines() if l.startswith("RESULT ")]
    err = [l for l in r.stderr.splitlines() if "Error" in l][-1:]
    return r.returncode, (out or err or [""])

W = "print('RESULT', s.write_state(%r,%r,%d,'account=sim',b%r,%d))"
R = "l=s.read_state(%r,%r,%d,'account=sim',%d);print('RESULT '+l.payload.decode(),l.rotate)"
def check(name, ok): res.append((name, bool(ok))); print(("PASS " if ok else "FAIL ") + name)

check("uid is non-root", os.getuid() != 0)
check("root filesystem read-only", not os.access("/usr", os.W_OK))
check("write seq1 with env key", run(W % (P, PUR, SCH, '{"v":1}', MAX), NIJA_STATE_HMAC_KEY=k1)[0] == 0)
shutil.copy(P, "/tmp/old.json")
check("write seq2", run(W % (P, PUR, SCH, '{"v":2}', MAX), NIJA_STATE_HMAC_KEY=k1)[0] == 0)
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY=k1)
check("fresh process reads seq2", c == 0 and o and o[0].startswith('{"v":2}'))
shutil.copy("/tmp/old.json", P)
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY=k1)
check("replayed older snapshot refused after restart: %s" % o, c != 0)
run(W % (P, PUR, SCH, '{"v":3}', MAX), NIJA_STATE_HMAC_KEY=k1)
check("anchor dir is separate from state dir", os.listdir(ANCH) and not set(os.listdir(ANCH)) & set(os.listdir(STATE)))
# key file modes
kf = os.path.join(KEYS, "k2")
with open(kf, "w") as f: f.write(k2 + "\n")
os.chmod(kf, 0o444)
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY_FILE=kf, NIJA_STATE_HMAC_KEY_PREVIOUS=k1)
check("0444 key file refused: %s" % o, c != 0 and "key_file_permissions" in o[0])
os.chmod(kf, 0o400)
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY_FILE=kf, NIJA_STATE_HMAC_KEY_PREVIOUS=k1)
check("rotation: previous key accepted, rotate flagged", c == 0 and o[0].endswith("True"))
check("rotation: reseal under current key", run(W % (P, PUR, SCH, '{"v":4}', MAX), NIJA_STATE_HMAC_KEY_FILE=kf, NIJA_STATE_HMAC_KEY_PREVIOUS=k1)[0] == 0)
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY_FILE=kf)
check("previous key retired, state still readable", c == 0 and o[0].startswith('{"v":4}'))
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY=k1)
check("retired key refused: %s" % o, c != 0)
# crash: SIGKILL writer loops repeatedly, then state must authenticate and never regress
for i in range(20):
    loop = "i=0\nwhile True:\n i+=1\n s.write_state(%r,%r,%d,'account=sim',b'{\"v\":5}',%d)" % (P, PUR, SCH, MAX)
    e = dict(os.environ, **base, NIJA_STATE_HMAC_KEY_FILE=kf)
    pr = subprocess.Popen([sys.executable, "-c", "import sys;sys.path.insert(0,'/src');from bot import authenticated_snapshot as s\n" + loop], env=e)
    time.sleep(1.2 + i * 0.037); pr.send_signal(signal.SIGKILL); pr.wait()
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY_FILE=kf)
check("after 20 SIGKILLs mid-write state authenticates: %s" % o, c == 0 and o[0].startswith('{"v":5}'))
check("post-crash write succeeds", run(W % (P, PUR, SCH, '{"v":6}', MAX), NIJA_STATE_HMAC_KEY_FILE=kf)[0] == 0)
c, o = run(R % (P, PUR, SCH, MAX))
check("missing key refuses load: %s" % o, c != 0 and "key_required" in o[0])
c, o = run(R % (P, PUR, SCH, MAX), NIJA_STATE_HMAC_KEY_FILE=kf, NIJA_STATE_ANCHOR_DIR="")
check("missing anchor dir refuses load: %s" % o, c != 0)
print("SUMMARY %d/%d passed" % (sum(ok for _, ok in res), len(res)))
sys.exit(0 if all(ok for _, ok in res) else 1)
```

## Alpine candidates (isolated, not production)

Built from the reviewed Alpine dependency stage; production Dockerfiles unchanged. Image IDs are the local
config digests; the saved `docker save | gzip` archives are retained on the review VM.

| Image | Image ID | Archive SHA-256 | Grype matches | HIGH/CRITICAL |
|---|---|---|---|---|
| main | `sha256:b0040395b494888c4a212535c4cd601f9049ccb9cfa3c7ec28113a533ae0256a` | `d87a548a…76d5` | 32 | 1: CVE-2026-119586 (sqlite-libs 3.54.1-r100) |
| api | `sha256:36c391e4a6bcfeddab7489789af931bc7ab3faf4c0a309370897298795d4395b` | `dd28b5b6…cb84` | 29 | 4 SQLite |
| dashboard | `sha256:37aa01002c1fbdd2e3cda6784e40105dca8b7d000961d421be7405c0c9df6313` | `3692818a…e6ab` | 29 | 4 SQLite |
| gateway | `sha256:cc1e3fde4dae9f43d4ecdaaa1165b63234fc26e45b8965481089fb8e604c73dd` | `af09dfe0…8612` | 29 | 4 SQLite |

Start-up smoke (`--network none`, no secrets): api waits for PostgreSQL then exits 1; dashboard exits 1 on
missing `POSTGRES_PASSWORD`; gateway exits 1 on missing `JWT_SECRET_KEY`. All are the services' own
fail-closed configuration checks, not musl or import failures. The main (trading) image was not started.

Open: the service candidates still carry 3 more SQLite HIGH findings than main, and CVE-2026-119586 has no
upstream fix. No VEX is applied; any VEX must bind to one of the image IDs above.

## Scanners on the changed files

- Gitleaks (pinned hook): 16 findings, the same 16 already reviewed; none in v4 files.
- detect-secrets 1.5.0: passed; `.secrets.baseline` unchanged.
- Bandit (config unchanged, no `# nosec`): 6 new LOW findings, all in v4 tests that build hostile pickles to
  prove they are never loaded (B403 x3) or toggle `chattr` (B404, B603 x2). No finding in runtime code.
