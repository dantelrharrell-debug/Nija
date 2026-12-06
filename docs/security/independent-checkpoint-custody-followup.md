# NIJA independent checkpoint custody — isolated follow-up candidate

This is not a release authorization or a provisioned custody service. Keep Debian
production untouched, in READ_ONLY_RECOVERY with new orders disabled. O12 still
runs before writer acquisition and again before collector/core; use the same
strict policy at protected mark recovery. No CLI here can initialize production
keys, marks, directories or grant order authority.

## Where trust lives

Keep the two existing, separately controlled offline custody locations, if the
owner confirms they exist and are truly separate. Each holder retains the latest
accepted head digest, predecessor, exact policy and statement, signatures,
release/image digest, and private evidence manifest (and immutable referenced
evidence). Neither archive is a Render Secret File, disk, Redis backup, or a
folder writable by one shared account. Compare independently acquired head
copies through an agreed out-of-band channel. If either copy is unavailable,
disagrees, or can be replaced by the same principal, stop. No new service or
paid trust system has been purchased or provisioned.

Use three distinct Ed25519 keys: (1) checkpoint creator, who signs slot proofs
and the role-tagged head; (2) independent witness, who signs the same head under
a different role; (3) recovery-token holder, whose key is not accepted in either
checkpoint role. Keys stay offline in separately governed, existing secure
signers (no plaintext export to Render, GitHub, chat or the evidence ZIP).
Runtime enforces signature separation; distinct keys alone do not prove distinct
people. Name the holders, prove separate access and revocation, and independently
review the custody records before real use. If separate holders cannot be
established, no production enrollment. The existing legacy slot tool's --first
is not production genesis or a means to reset this outer chain. Do not run its
raw-key generation/signing commands for production. Integrating the actual
approved offline signer is a separate unmet prerequisite.

The off-host head verifier takes trust roots and latest/previous pins from the
custody record, never from the Render proposal itself. It verifies both
role-tagged Ed25519 signatures over the exact canonical statement: service,
release, image manifest SHA-256 (without the sha256: prefix), times, generation,
parent digest, policy digest, evidence-manifest digest, and recovery public key.
The policy digest covers the full signed slot inventory and therefore binds
the slot evidence to the release and times without re-encoding Work's slot format.
In a confidential workspace, verify every referenced evidence file against the
manifest; the CLI verifies the manifest's own digest, not its contents' claims.

Render consumes *copies* of the policy, head, public keys and exact pins. The
candidate gate does not accept merely editing its local pin to match new bytes:
both signatures and all identity bindings must verify. Independent custody
provides a verification and release-control boundary outside Render. It does
**not** let Python on a compromised Render control plane enforce its own code
or trust roots, prevent wholesale substitution of local code, clock, roots and
pins, or prove the claimed environment digest is the running image. Do not claim
this threat is solved. Require a genuinely independent runtime measurement and
release or broker enforcement mechanism before claiming that stronger property.
The independent keeper must verify release, exact manifest digest and trusted
UTC before authorizing; gate time is additional local checking. Retain all
accepted heads outside Render and compare actual deploy metadata before restart.

## First, renew, recover, or stop

1. **Before the first checkpoint:** Independently establish that no accepted
   production head exists for the protected identities. Confirm exact release,
   image, service, complete slot identities/paths and independent keys. Certify
   baseline input provenance, approved model and startup binding, and custody
   separation. Capture from a quiesced, orders-disabled candidate with every
   authenticated sealed snapshot matching its local anchor and Redis/Valkey.
   Bind the separate genesis authorization and evidence inventory into the
   evidence-manifest digest. Both custodians must validate and sign generation 1,
   with no predecessor. A missing log is not proof there was no earlier head.
2. **Advancement and planned renewal:** Assign both custodians coverage, plan
   renewal by hour 20 and escalate by hour 22, leaving time before the hard
   24-hour maximum. Rehearse stopping state advancement in isolation; no restart
   with concurrent writes. Start with the same accepted off-host predecessor
   in both custody records. Freeze candidate writes and capture all three
   coherent stores. Any advanced slot must have an increased sequence and
   independently reconciled progression; unchanged slots can keep the exact
   same sequence and digest. Equal-sequence/different-bytes, decreases and
   context changes are refused. Sign generation n+1 naming the exact prior
   digest, with later issue and expiry times. Only one custodian may act as the
   publisher, and both holders must compare against the same current head and
   jointly serialize acceptance before distributing any new pin. If two pending
   proposals exist for the same head, stop and resolve them before accepting
   either. Retain the acceptance in both external logs. Verify all exact copies
   in the target image and run the O12 read-only check before requesting
   authorization for any controlled restart. Never refresh a pin from a local
   hash alone. A legitimately unchanged but expired head serves only as lineage
   for a fresh endorsement; it cannot authorize startup or recovery.
3. **Crash or store inconsistency:** Fail closed; do not sign whichever store
   happens to be responsive. Compare the independently retained head and witness
   evidence before recovery. If only the Redis mark is absent and the exact
   attested snapshot and committed local anchor still match, the approved
   separate recovery-token/absent-mark CAS procedure is the only restoration
   path. This follow-up does not run or authorize that procedure. If custody
   validity lapsed, the old head cannot be used as current recovery authority:
   stop for independent review of exact prior state and fresh attestation; do
   not label a missing mark as a normal three-store capture. Unexplained advances,
   partial commits, missing anchors/model or mismatched history require
   separately reviewed restore and journal reconciliation; no independent
   renewal on ambiguous evidence. Capture and review again before restart.
4. **Lost chain, compromised key or identity change:** No automatic reset,
   sequence lowering, new genesis, or silent re-key. Recover both external
   custody copies; if impossible, keep the release held. An independently
   approved re-enrollment protocol must establish the old boundary and record a
   witnessed revocation/continuity link before any new chain is used. This
   candidate has deliberately no chain-reset or key-rotation bypass.
5. **Protected runtime: frozen checkpoint slots.** Startup, recovery,
   pretrade and each order admission continue to check the exact current
   checkpoint. The live God Mode callbacks do not mutate or autosave the two
   learning snapshots and refuse automatic resealing when loading them. The
   trade-quality filter does not record training outcomes, retrain or save a
   replacement model in protected runtime. These controls do not freeze the
   order journal, broker reconciliation, exit controls, or unrelated state.
   Expiry still denies admission; contact both custodians before expiration
   and plan a hold during the controlled handoff. An expired head is only a
   predecessor, never a live authorization.
6. **Explicit offline renewal and maintenance only.** Keep orders off and
   stop the active writer before staging any approved model/key/state
   replacement. Use isolated copies and verify exact payload, disk anchor,
   and Redis mark. The two independent roles endorse the successor; verify
   its retained predecessor and the independently committed head. The
   existing rolling-checkpoint verifier is an offline reference, not a hot
   reload, a bypass flag, or authority to change the deployment. Validate
   the new exact pins before any separately approved restart. When only
   the validity window changes, renew the same artifact digests. Neither
   runtime nor operator may accept a partial snapshot set or presumed
   latest head. This can pause operation; no automatic cutover is claimed.

## Exact review interfaces and installation prerequisites

Signers receive `bot.checkpoint_custody.signing_bytes(role, statement)` for the
approved record; the record is canonical JSON with `statement` and
`signatures: {checkpoint, witness}` (128 lowercase hex characters per signature).
The module has no raw-key reader or generator. Assemble and compare the exact
bytes outside Render. Use the verified target candidate on a trusted custody
machine, not in the Render shell:

```sh
NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -B -m scripts.verify_checkpoint_custody \
  --policy PROPOSED_POLICY --record PROPOSED_HEAD --evidence-manifest EVIDENCE_MANIFEST \
  --record-sha256 EXPECTED_HEAD_SHA --checkpoint-public-key CHECKPOINT_PUBLIC_HEX \
  --witness-public-key WITNESS_PUBLIC_HEX --recovery-public-key RECOVERY_PUBLIC_HEX \
  --release EXACT_COMMIT --image-sha256 EXACT_IMAGE_MANIFEST_SHA \
  --previous-policy PRIOR_POLICY --previous-record PRIOR_HEAD --previous-sha256 TRUSTED_PRIOR_HEAD_SHA
```

For genuine pre-authorized genesis only, replace the three --previous flags
with --genesis-evidence-sha256 independently approved out of band. All values
above are placeholders, not credentials or ready-to-run production instructions.
Exit 0 is `verified_off_host`, never authorization to trade. Exit 2 means stop.
This does not itself publish or make the independent custody log append-only.

After separate release approval and exact-image verification, provision the
reviewed policy and detached custody record in the private protected path with
approved ownership/modes. Production custody record name:
`.render-nija-checkpoint-custody.json`. Import exact custody head SHA
(`NIJA_PROTECTED_CHECKPOINT_CUSTODY_SHA256`), policy SHA
(`NIJA_PROTECTED_CHECKPOINT_POLICY_SHA256`), distinct checkpoint/witness public
keys (hex, `NIJA_CHECKPOINT_PUBLIC_KEY_HEX` and
`NIJA_CHECKPOINT_WITNESS_PUBLIC_KEY`), existing recovery public key and exact
image SHA (`NIJA_PROTECTED_IMAGE_SHA256`). The canonical startup and recovery entry points run verification unconditionally.
The final launcher must provide actual `RENDER_SERVICE_ID` and `RENDER_GIT_COMMIT`;
missing, wrong or blank identity is denied. Verify the final interpreter and
immutable image by isolated rehearsal and separately approved read-only
production evidence. Do not infer identity from missing signals.

Before any restart, repeat existing O12 command on the approved target with all
runtime inputs: `NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -B -m bot.checkpoint_gate`.
Require exit 0 and `verified_read_only`, never on the old deployed Debian bytes.
After a failed check hold release; rollback approved release/config only,
never rewind the custody head, disk or Redis. Preserve authentic originals
and all log history. The model and startup-binding provenance gaps and owner
decisions are tracked in the companion register.

References: [cryptography Ed25519 API](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/);
[TUF specification: threshold signatures, expiry and rollback concepts](https://theupdateframework.github.io/specification/latest/).
This implementation is not a TUF implementation.
