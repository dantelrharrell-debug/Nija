# Exact source review refresh — December 1, 2026

Review date: December 1, 2026, America/Los_Angeles. Some collection and execution
timestamps are December 2 in UTC. Existing capture names and historical evidence
references retain their original dates.

Reviewer: ChatGPT, AI-assisted static source inspection, with a separate AI
review of the classifications and enforcement. This records engineering evidence.
Dante remains the decision-maker for any protected merge or production action;
this record contains no owner approval, signing identity, or release certificate.

## Source and scope

The initial source review uses commit
[1112728f](https://github.com/dantelrharrell-debug/Nija/commit/1112728f10a2b53be2d3cdd9f85f9204f7f459af).
The thirteen originally affected files are byte-identical to those at
[68e4c6b](https://github.com/dantelrharrell-debug/Nija/commit/68e4c6b8598874fe17fb06b86e2c8995bf2e477b).
Their complete contents, 2,324 lines, were read. A later historical-regression
failure exposed eight unchanged asset-digest coordinates in `course_portal.py`;
the separate reviewer also read that complete 1,031-line file. Its exact digest
values, scanner identities, audit fields and coordinates were independently
compared with the historical source and baseline.

The companion [versioned review](exact-source-secret-refresh-20261201.json)
initially contained fifteen complete-file SHA-256 pins: these fourteen source
files and the unapproved recovery template. The full-scan follow-up below adds
ten complete-file pins, for twenty-five total. Three additional recovery source files are
hashed as the inputs to public digest replacements; that checksum verification
does not claim a complete security audit of those three runtime files.

| Source | Reviewed finding and current disposition |
|---|---|
| `ops/recovery/nija_current_instance_backup_capture_v4.sh` | The existing status finding remains a non-authorizing public status message. Three added findings are public Git commit/blob identifiers. Service, source, checksum and authorization checks remain present. |
| `ops/recovery/nija_offhost_backup_verify_v4.sh` | The existing status finding remains public output. Three added findings are the same public Git references. The source seal, exact bundle members, checksums, pinned verifier bytes and false authorization fields are still checked. |
| `tests/test_course_complete_delivery.py` | The webhook fixture is synthetic, with temporary SQLite storage and mocked Stripe and mail transports. The change adds captured-charge fields to the mock response. |
| `tests/test_course_sandbox_isolation.py` | The existing synthetic webhook assertion remains; new origin cases use mocked mail transport. Its actual detector coordinate is now 214. |
| `tests/test_profit_optimization_env_template_guard.py` | The placeholder and rejection sentinel remain synthetic. The committed PEM-marker fixture was removed; a fresh test key is generated at runtime in a temporary directory. The removed marker is absent from the current scanner baseline. |
| `tests/test_render_lead_crm_sync.py` | The Basic Auth finding is an isolated Redis diagnostic fixture, with unavailable/fake Redis transports and redaction assertions. Changed Apollo mocks now target the dedicated request wrapper. |
| `tests/test_tiq72_commerce_integration.py` | The credential-shaped value is a synthetic fixture. Storage is in-memory SQLite and Stripe is a fake object; the added webhook acceptance is mocked. |
| `web/trading-challenge/server/tiq72-isolated-v515-runtime.mjs` | The former public Price literal is absent after conversion to an import. Runtime credentials are parameters/environment inputs, with test-mode and isolation checks. |
| `web/trading-challenge/server/tiq72-stripe-test-readonly-preflight.mjs` | The former public Price literal is absent after conversion to an import. The implementation uses an injected/environment credential for a bounded Price GET and returns fixed status fields. No provider call was made for this source review. |
| `web/trading-challenge/server/tiq72-v515-auth-adapter.mjs` | The finding is the JavaScript `typeof` comparison literal, not a webhook-secret value. The handler still requires a signing key, limiter, store, Stripe adapter and trusted origin. |
| `web/trading-challenge/v515/approved-source-hashes.json` | The changed finding is the SHA-256 of `src/lib/seo.js`. All 56 catalog digests were recomputed against the current source and matched. |
| `web/trading-challenge/v515/server/v515-sandbox-http-adapter.mjs` | The finding remains a language type comparison. Authenticated ownership, rate limiting, bounded bodies, origin and CSRF checks remain present in the inspected file. |
| `web/trading-challenge/v515/server/verified-report-service.mjs` | The accepted offer is now imported. The added public Price ID is explicitly a rejected historical TEST-offer fixture; `resolveTestOffer` accepts only the imported current offer. This classification makes no fresh provider-ownership or availability claim. |
| `course_portal.py` | Eight existing findings are asset SHA-256 values in `ALLOWED`. The dictionary values and detector/audit identities match the original reviewed source; only exact line coordinates are corrected. |

The seven historical-review file pins, plus three supplemental file pins, were
matched to source bytes at
[a74ac61c](https://github.com/dantelrharrell-debug/Nija/commit/a74ac61c94525b8bcb81a63a787f477ed2aa347f)
before inspecting their diffs. The three newer supplemental server modules
were reviewed in full against their recorded historical finding descriptions;
this record does not claim an unavailable earlier complete-source comparison
for those three modules.

## Exact scanner delta

Using detect-secrets 1.5.0 and the existing detector/filter configuration, the
targeted source inventory found the following bounded changes. A network guard
was present during the inventory; no verification request was attempted.

- **Eight additions:** three public Git references in each backup script, one
  recomputed source digest in the TIQ72 catalog, and one public negative-test
  Price identifier in the report service. Each receives `is_secret=false` and
  `is_verified=false`; neither flag represents successful provider authentication.
- **Five removals:** the absent PEM marker, two absent inlined Price identifiers,
  the replaced report-service Price identifier, and the replaced catalog digest.
  The old findings remain in historical review evidence, but are removed from
  the current scanner baseline.
- **Eight line moves:** four existing backup-source blob identifiers, both
  backup status findings, the sandbox webhook fixture and the profit-template
  rejection sentinel. Existing audit fields are preserved.
- **Three recovery digest replacements:** the exact current public source
  digests for `bot/kraken_live_history_recovery.py`, `bot/broker_manager.py` and
  `start.sh`, together with their corresponding detector identities in the
  committed recovery template. Existing audit fields are preserved.
- **Eight separately recorded historical coordinate corrections:** the course
  asset findings were at historical source/baseline lines 32–39; the prior
  baseline had already moved them to stale lines 35–42; the current source and
  detector put them at lines 38–45. The values and audit fields are unchanged.

Both backup release identifiers resolve to real Git commit objects. In each,
`scripts/nija_trade_ledger_snapshot_v436.py` resolves to the exact selected
snapshot-verifier blob. This establishes that the six added Git findings are
public source references; it does not establish backup restoration.

The sandbox fixture also had an older coordinate discrepancy: its historical
source/review coordinate was 160, the prior baseline said 161, and the current
source/detector coordinate is 214. All three numbers are recorded explicitly.

## Full tracked scan follow-up

The separate pinned detect-secrets 1.5.0 hook scanned all **4,340 tracked files**,
with **zero missing tracked paths**, at the original candidate index tree
`cba1e596…`. The reviewed context was valid. The hook returned exit 1 with
**36 unbaselined findings**: 32 hexadecimal findings, two Base64 findings, one
Basic Auth finding and one Secret Keyword finding. It requested no baseline
refresh: the existing 461 locations stayed at 461, with no coordinate or other
metadata changes. This was an uncommitted candidate hook result, not a clean
commit wrapper certificate.

All ten complete files behind those findings were then read: 1,330 candidate
script lines and 1,178 other source/test lines, **2,508 lines total**. The final
complete-file pins bind reconciled candidate tree `a5170802…`, based on
[7e0199d](https://github.com/dantelrharrell-debug/Nija/commit/7e0199d364c411e822a3ec0965d0ce19cc749953)
with the current candidate patches. The JSON records both complete tree IDs.
Among these ten reviewed files, only the SQLite inspector differs between these
two snapshots; its
final reconciled bytes were read and its eight detector locations were
rechecked unchanged. All 36 detected literal values already existed at the
initial `1112728f` commit. This does not imply that the complete candidate
scripts are byte-identical to that earlier commit.

| Complete source | Findings | Classification and evidence |
|---|---:|---|
| `scripts/alpine_runtime_candidate_checks.py` | 18 | Public package archive, source-member and derived-artifact digests, plus an upstream Git commit. The package URLs/digests match public PyPI metadata and retained build evidence. Retained XGBoost source and its deterministic patch/archive were rehashed; the upstream change was inspected. |
| `scripts/prepare_alpine_runtime_candidate.py` | 1 | Public official Python container-image index digest, matched to authenticated retained BuildKit material. The registry manifest was not fetched again for this review. |
| `scripts/sqlite_backport_candidate.py` | 8 | Public Alpine Git commit, recipe digest, and two source-archive digests under three algorithms. The public recipe and retained original source archives independently support the values. |
| `bot/kraken_identity_read_timing.py` | 1 | A dictionary field-name alias used to normalize an existing identity response. It is not an API-key value. |
| `bot/tests/test_offhost_ledger_evidence_report_v448.py` | 2 | Public deployment Git commit fixtures. Both resolve locally to the expected snapshot-verifier blob. Tests use deliberately invalid synthetic archives and deny successful restore and production authorization. |
| `founding_trial_sandbox_receipt.py` | 1 | A public Stripe Price resource identifier used for equality checks against supplied sandbox evidence. It supplies no authentication. |
| `scripts/migrate_tiq72_upgrade6_isolated.py` | 1 | Public schema SHA-256, recomputed from the current SQL after only CRLF-to-LF normalization and from its cited local Git blob. No migration was run. |
| `tests/test_render_runtime_build_sources.py` | 2 | Public Git commit fixtures used to select historical source with expected input/output digest checks. Commit objects and tree references resolve locally; historical broker blob bytes were unavailable without lazy fetch, so this review does not claim fresh historical output reproduction. |
| `tests/test_tiq72_real_postgres18_schema_ci.py` | 1 | Explicit synthetic loopback DSN in a rollback test. An injected connect function returns an existing disposable transaction; the literal does not authenticate a connection. The class restricts execution to GitHub Actions, loopback and exact scratch database/role/port. Its actual disposable CI password is an environment input. |
| `web/trading-challenge/v515/server/tiq72-test-offer.mjs` | 1 | Public TEST-only Price resource identifier moved into a shared offer module. The detector identity matches three historical supplemental entries; their provider checks remain historical. |

The candidate provenance review used the retained
`candidate-scan-46824442989.zip` evidence, public PyPI version metadata and the
exact public XGBoost and Alpine source references. These checks establish the
roles of the detected literals; they do not certify dependency safety. No
credential verification or provider-ownership/availability check was performed
for the nine other findings. The alias and synthetic DSN classifications were
also independently checked by the parent reviewer. No ambiguous credential
value was found in this bounded review.

The new `full_scan_additions` group contains exactly these **36** identities,
coordinates, classifications and reasons. It is separate from the original
eight-addition group. Each new baseline row has `is_secret=false` and
`is_verified=false`; the 461 existing rows retain their identities, coordinates
and audit metadata, giving **497 rows**. The historical 142/six ledgers and all
earlier 8/5/8/3/8 delta groups remain unchanged. The guard pins the exact new
review bytes, requires the fixed ten additional complete-source files, and
checks every new baseline identity, line and audit flag. Historical comparison
removes only these enumerated additions in its copy, alongside the original
eight additions.

## Hosted merge coordinate follow-up

The hosted [Security Scanning run](https://github.com/dantelrharrell-debug/Nija/actions/runs/46831334098)
associated with published head `cbc60cbbc08c827aa0c278a8556739d21ccd406a`
tested PR merge `647468e3b234fcdb492fd63c8385103275af6fe7`. Its own checkout log and
commit metadata bind that result to merge tree `5742670a705495635958d6e9ddc696174239812b`.
The 189 reporting regressions, PR Gitleaks and TruffleHog checks passed. The full
baseline-aware hook reported **baseline_refresh_required, zero unbaselined
candidates, exit 3**. This was a failing gate.

The merge changed three files relative to the published head. Only
`tests/test_nija_offhost_backup_verify_deployment_pin.py` had baseline entries:
two existing public deployment Git fixtures moved from lines **43/44 to 42/43**.
The complete literal lines and detector identities are unchanged. The complete
138-line test was read. It uses deliberately invalid synthetic archives and
false authorization fields, and its assertions require the restore check to fail.

This follow-up copies the exact upstream test blob and its related CI workflow
change into the branch, and changes only those two existing baseline coordinates.
The CI change fetches the test's fixed historical deployment commit alongside the
existing historical fixture, which is required by shallow standalone checkouts.
The unrelated upstream README change is outside this follow-up. The current review now has
**26 complete-file pins** and a separate fixed two-row coordinate group.
All 497 detector identities and audit fields remain unchanged. Historical
comparison reverses only these two coordinates in its copy. Updating the
baseline alone against the older branch source would have been inconsistent.

The temporary mutated scanner baseline and artifact JSON were not read.
These are two proven coordinate discrepancies, not a claim that an inspected
before/after artifact proved the complete refresh delta. The execution
environment was unavailable during this follow-up; four new focused regression
cases are added for hosted validation, and no local execution result is claimed.
A fresh complete hosted scan remains necessary.

## Preserved evidence and enforcement

The original 142-entry/78-file historical ledger and six-entry/six-file
supplemental ledger retain their entries and artifact references. Only the
thirteen justified complete-source pins change in those two historical
manifests. Their old artifact IDs, source URLs, findings and prior review
narratives remain historical evidence.

The current baseline binds to the new versioned review. The checker pins that
review's exact bytes, checks its fixed file set and bounded delta groups, and
validates the actual supplied baseline. It checks current finding locations,
exact identities, strict audit flags, removed-identity absence, safe file types,
complete source hashes and the three recomputed recovery digests. All three
review bindings are mandatory; deleting both newer bindings still denies.

Historical regression comparisons reverse only the enumerated delta in a copy.
They restore historical absent findings only in that comparison, preserve
unrelated rows and metadata, and retain the original 142/six assertions. The
on-disk baseline contains current detections. No detector threshold, hook
exclusion or wildcard exception changes.

The recovery template remains `operator_approved=false`, with null
`approval_reference`, `deployment_id` and `commit`. The additional v488
preflight-source pin remains unchanged: the deployed-template target is a
separate contract and was not silently advanced to the control checkout.

## Validation and limits

- Before the repair, the exact-source suite reproduced **2 failures and 20
  passes**, identifying the stale historical and recovery bindings.
- After the initial repair, the exact-source and recovery-pin regression suites report
  **49 passed**. They cover absent bindings, duplicate/substituted identities,
  restored removals, invalid line/audit types, altered or symlinked source,
  template self-approval, coordinated review/baseline substitution, and pure
  comparison normalization.
- After the full-scan extension, the same suites report **68 passed**. Added
  cases enforce the separate fixed 36-entry group, reject eight forms of
  baseline tampering, and reject complete-source drift in each of its ten files.
- The standalone reviewed-context checker passes. Syntax compilation and
  `git diff --check` pass.
- A separate AI review independently exercised **66 adversarial checks** of the
  initial review bindings, complete source pins, identities and normalization.

The wrapper regression includes all required source-pin inputs and explicitly
tracks only its five-file subject fixture. Its clean control and changed-source
denial demonstrate that invariant; they are not a full-repository clean scan.
A larger earlier local fixture reported `baseline_refresh_required`; that
fixture result was a failure. The subsequent complete 4,340-file hook result is
recorded above with its actual exit-1 outcome and unchanged baseline metadata.
A fresh complete tracked scan after the 36 reviewed additions must be reported
separately before claiming repository-wide scanner success. This note does not
relabel either earlier failure as a passing scan.

This static review contains no production credential verification, backup
decryption result, signed startup receipt, deployment approval or live-order
authorization.


## Observed full-scan metadata correction

The diagnostic added in `8928acf` ran on [PR merge
`164826f`](https://github.com/dantelrharrell-debug/Nija/commit/164826f7bba28cfccfa14e37100d9e23af979c11).
[Secret job 143304784762](https://github.com/dantelrharrell-debug/Nija/actions/runs/46836092143/job/143304784762)
passed 196 regressions, then reported zero new candidates, exit 3,
497 prior rows, 493 refreshed rows, and no row audit-metadata changes.
Its value-free before/after diagnostic identifies exactly four removals and
eight coordinate moves across nine files. None of these source paths differs
between the published head and that PR merge.

| Source | Observed correction | Reviewed context |
|---|---|---|
| `api_server.py` | Remove old keyword row 308 | Registration example credential was removed upstream; the old literal is absent from the complete current file. |
| `bot/broker_manager.py` | 10044 to 10047 | Existing noncredential connection-status diagnostic; the rejection branch logs a status and returns false. |
| `bot/tests/test_offhost_ledger_evidence_report_v448.py` | Remove old hex row 72; move 73 to 97 | Obsolete deployment fixture is absent; the other existing fixture still drives source-mismatch rejection. Distinct additions at 95/96 remain unchanged. |
| `database/db_connection.py` | Remove old Basic Auth row 59 | Generic password component occurred in removed example URI comments/errors. Current URL construction is parameterized; operator credentials remain external. |
| `game_sandbox/test_v515.py` | Remove old keyword row 89 | Direct keyword context became an indirect reference to a named public placeholder. Its value remains in a public constant; provider transport is mocked. |
| `render.yaml` | 299 to 301 | Existing public Stripe Price resource identifier. |
| `scripts/nija_apollo_readonly_probe.py` | 18 to 21 | Existing workspace/team comparison identifier; authentication remains environment-supplied. |
| `scripts/nija_kraken_instance_diagnostic.py` | 39 to 38; 44 to 43; 46 to 45 | Existing request identifier and two consumer-source pins; explicit publication and replay controls remain intact. |
| `tests/test_kraken_instance_diagnostic.py` | 225 to 263 | Existing assertion for the diagnostic request identifier in mocked tests. |

The correction removes four obsolete allowances and changes only the eight
observed coordinates. All 493 surviving identities and their audit flags are
preserved, including the absence of an `is_secret` field where it was absent.
Detector settings, thresholds, exclusions and top-level baseline metadata
remain unchanged. One diagnostic consumer pin had already changed before this
follow-up; this review preserves its actual prior baseline identity and makes
no claim that it equals the older initial source's pin.

### December 3 test-fixture coordinate refresh

Commit `b9b1078bee7d74c8e64653536e92657b90e28aad` adds assertions and an
incomplete-proof case to `bot/tests/test_offhost_ledger_evidence_report_v448.py`.
The complete file and its diff from the previously pinned bytes were inspected.
The three existing public Git identifiers are unchanged; their detector lines
move from 95–97 to 98–100. The baseline and source pin reflect those bytes;
no detector identity, audit flag, or scanner exclusion was added.

The current manifest now binds 34 complete file byte sequences. For this
nine-file follow-up, eight complete files were read (4,406 source lines), and
the complete affected `KrakenBroker.connect` function was read (1,418 lines,
9771 through 11188). The broker module's other lines are not claimed as a new
whole-module security audit. Complete bytes of all nine files were hashed;
each reconstructed Git blob matched the repository object. These were AI
source reviews, without provider verification or human release approval.

The four removals and eight moves have separate fixed manifest groups. The
checker pins the manifest, requires the exact nine source paths, rejects
restored obsolete identities and stale coordinates, and reverses only the
enumerated delta in an in-memory historical-comparison copy. Existing
historical review ledgers remain unchanged. Twenty-two focused adversarial
cases cover the bounded correction and full-file source drift.

Earlier exit-1 scan evidence must not be read as proof that older coordinates
were current: pinned detect-secrets returns before trim when new candidates
exist. This follow-up uses the actual observed temporary result-row delta.
Local execution remains unavailable; no local execution result is claimed for
this patch. Fresh hosted regressions and the complete tracked scan are still
required. No raw image finding, precommit failure, deployment hold or startup
approval is waived.
