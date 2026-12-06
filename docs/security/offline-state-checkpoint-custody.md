# Independent checkpoint and recovery key custody

Production activation requires a separate owner-approved ceremony. Keep orders disabled and retain
the current deployment hold throughout preflight and recovery. Use the existing restricted off-host
archive only if its login, write permissions, retention and restore access are independent of Render,
the hosted Redis-compatible store, and deployment automation. The two people are the NIJA owner
and an independently authenticated backup custodian assigned by the owner.

## Key generation and backup

1. Use a reviewed checkout and a verified offline Python environment with the pinned cryptography
   dependency. The key tools write raw private bytes to exclusive 0600 files. Generate them directly on
   encrypted removable storage. Use a different Ed25519 key for checkpoints and recovery tokens.
2. Run `NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -m scripts.state_checkpoint keygen --output <encrypted-checkpoint-key-file>`
   and `NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -m scripts.state_hwm_recovery keygen --private-key-out <encrypted-recovery-key-file>`.
   Verify the public keys by exchanging fingerprints through a second channel. Record which key serves
   each purpose. Keep private bytes and temporary recovery tokens out of GitHub, Render, cloud chat,
   evidence bundles, terminal output and routine off-host publication.
3. Each custodian verifies an encrypted offline backup. Store the backups in separate physical
   locations with independent access. Record media IDs, public fingerprints, owners, date and readback
   result in the protected custody log. Require both people to attest generation, initial checkpoint,
   recovery authorization and rotation. Rehearse with disposable keys before using production keys.

## Checkpoint issuance and independent retention

- Enumerate every protected snapshot identity and schema from the reviewed release manifest. Match the
  committed envelope digest and sequence against the Redis mark and local anchor with
  `python -m scripts.state_checkpoint capture --path … --purpose … --schema … --context … --max-bytes …`.
  This command uses read-only verification. Its output contains the purpose, schema, hashed context,
  sequence and payload digest. Run the approved private bootstrap for imports on Render. A missing
  anchor or mark blocks normal capture. For first commissioning with a missing mark, the custodians
  must independently establish the exact tuple from verified off-host restore evidence, tied to the
  intended identity and reviewed release, before signing it. A host-provided header alone is insufficient.
- Enter the reviewed tuple as the candidate JSON on the offline machine. The checkpoint signer runs
  `python -m scripts.state_checkpoint sign --private-key … --candidate … --output … --first` for a first
  attestation. For each successor, replace `--first` with `--previous … --previous-public-key … --previous-digest …`
  using the last independently retained checkpoint and digest. The signer refuses the same sequence,
  a lower sequence, another state identity or a different signing key.
- Retain each exact signed record as a new immutable/versioned item in the existing independent
  archive, with readback by the second custodian. Record its SHA-256, sequence, identity,
  rollback boundary and release context in the separately controlled custody log. Advance the
  authoritative latest digest only after the new record can be read back. The verifier takes the
  trusted digest and public key from that log. Use the latest recorded digest even when an older
  checkpoint still has a valid signature.
- Refresh after an approved snapshot advance before the next controlled recovery or restart.
  Checkpoint verification is exact and will hold a newer snapshot until the custodians attest it.
  The checkpoint is an operator preflight for controlled recovery and restart. The normal live
  snapshot read path still relies on the disk anchor and Redis between offline attestations.

## Verification and recovery

1. From the independent custody log, obtain the latest signed checkpoint, its digest and its public
   key. Before a controlled restart, run `python -m scripts.state_checkpoint verify` with the same
   identity arguments as capture and `--checkpoint … --checkpoint-public-key … --checkpoint-digest …`.
   A matching rollback of disk and Redis fails this preflight. If the checkpoint is unavailable,
   the digest differs or the state is ahead of it, hold the restart for independent verification.
2. For separately authorized missing-mark recovery, compare the recovered authenticated tuple with
   the independently pinned checkpoint first. Obtain the normal short-lived token signed with the
   separate recovery key. The existing `scripts.state_hwm_recovery apply` now also requires the three
   checkpoint flags above. It verifies the signed tuple against the authenticated envelope while
   holding the snapshot lock and before attempting to recreate the mark. A matching committed local
   anchor is required. A present mark still causes the compare-and-set to refuse recovery.
3. Capture and independently review the value-free verification output after recovery. Treat loss
   of both the state and mark, or stale/missing checkpoint evidence, as a restore incident. Preserve
   old media and logs. Restore only the separately authorized state that matches the custody record.

## Loss, compromise and rotation

- Stop controlled recovery and commissioning on loss of a key, a suspected disclosure, or loss of
  the independently retained latest digest. Record and revoke the affected fingerprint in the
  custody log and preserve historical public keys for evidence. Test both encrypted backups and
  compare retained checkpoint records using the independently recorded latest digest.
- When rotating the checkpoint key, both custodians sign off on the previous pinned checkpoint and
  the equal or higher tuple to hand over. Create the first record under the replacement key through
  a new ceremony. Update the accepted public fingerprint and latest digest together after readback.
  Keep old records as historical evidence, and use only the current trust inputs for new verification.
- Recovery public key changes require a separate production approval and a reviewed Render change.
  Rehearse recovery with disposable credentials after any rotation. Rehearse restoring backup media
  and verifying the archive before relying on it for production.

## Exact Alpine artifacts

The existing Alpine candidate workflow builds the main image and adds a matrix for api, dashboard and
gateway. Each matrix run retains the archive, the build config and manifest digests, the checked-out
merge commit and PR head, scanner reports, SBOM and installed SQLite package evidence. On an approved
isolated Docker runner, restore the exact archive and validate a separate draft against each digest
with the existing `bind_vex_to_image.py` and `validate_vex_image_binding.py`. Retain the resulting
binding reports alongside the archives. Any owner decision refers to one digest. Keep scanner
thresholds and their original results.

Manual dispatch defaults to GitHub runner logs only. Enable artifact retention after confirming
the included storage budget. Archive readback is still required to certify an image.

To verify the production frozen model, use a reviewed offline copy of the authenticated envelope, its
matching state and Redis continuity evidence in a disposable environment, and a reference generated
on the known-good runtime. The reference schema is the same one the existing cross-check emits. Check
the exact Alpine image digest and mount the two input files read-only. Run
`xgboost_frozen_crosscheck.py verify --dir … --expected-model-sha256 … --expected-reference-sha256 …`
with both digests independently attested. Confirm equal labels and both margins and probabilities
within the declared tolerance. The synthetic fixture reports compatibility separately.


## Startup and recovery custody index

The custody system supplies an expiring JSON object with integer Unix time
`expires_at` and a `states` object. Include `live_rl`, `meta_optimizer`, and
`trade_quality_model`. Each entry names the absolute runtime snapshot `path`,
exact runtime `context`, canonical signed JSON `record` as a string, and its
lowercase SHA-256 `digest`. Pin the exact index bytes using
`NIJA_CHECKPOINT_INDEX_SHA256` and the offline checkpoint public key using
`NIJA_CHECKPOINT_PUBLIC_KEY_HEX` in the independent control plane. Publish
the matching regular file at `/etc/secrets/nija-checkpoint-index.json`.
The commit provisions no keys, pins, records or expiration policy. Custodians
must authorize each updated index and independently check the latest digest
before restoring a host. Changes to authenticated state require a new current
attestation before readiness can pass again. The index and its trust pins
must remain outside both snapshot and Redis backups.

The repository bootstrap uses an isolated interpreter to verify the index.
A denied trading launcher exits before writer acquisition. The
collector installer and pretrade paths verify custody in the runtime process.
A recovery token and a caller-supplied record must match the current custody
inventory before a missing mark can be restored.
