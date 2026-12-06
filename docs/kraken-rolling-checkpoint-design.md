# Kraken checkpoint lifecycle: frozen production model, isolated renewal reference

## What D1 actually does

The custody policy attests the exact sequence and SHA-256 of all three
protected snapshots. The admitted release calls the same gate at startup,
before core startup, and during order admission. A normal signed state write
advances the on-disk envelope, disk anchor and Redis high-water mark; it cannot
advance the independently attested checkpoint. The next order therefore
correctly denies. Expiry is also a valid denial, even without state changes.

The regression uses the existing authenticated snapshot writer and read-only
probe. It checks denial after a coherent write with old pins, verifies a
dual-signed successor with a fresh independent witness response, rehearses
installing the exact successor pins in temporary fixtures, and checks denial
after a coordinated rollback. The new module is a pure verifier used only in
tests; it adds no production transport, write, recovery, or order path. The
current fail-closed checks are unchanged.

## Trust model and controlled lifecycle

- Bootstrap/release trust: retain outside Render the independently signed
  service and release identity, exact platform OCI manifest/config digests,
  verification keys, approved evidence manifest, and the committed custody
  head. No environment value on Render is itself a trust root. A change in
  release or image requires independent release approval; ordinary renewal
  rejects it. A separate recovery key cannot sign custody or freshness.
- Normal advance: use an independently operated, durable compare-and-swap
  store that never accepts a caller-supplied prior head as authoritative. Read
  the real current head; reconcile and freeze the complete state inventory
  under the canonical writer/lease protocol. Check exact state digests, same
  account and context, prior sequence, and both distinct custody signatures
  before atomically committing the next head. A freshness-only fourth key
  can sign a nonce-bound, maximum-ten-second receipt for the actually
  committed latest head. It cannot endorse state or initialize recovery.
  Unchanged data can be re-endorsed before expiry; an expired head can be a
  historical parent, not an active admission proof.
- Integration requirement: before use, independently establish a renewable
  runtime policy channel that makes the independent head authoritative in
  the final interpreter; no environment-only switch and no discretionary
  fallback. Verify a fresh nonce for every protected admission, and use the
  same fencing boundary to consume it and ensure no competing transition is
  in flight. Both the state observation and acquisition of a monotonic head
  need defined concurrency semantics. Reading asynchronously without a lock,
  or checking a token and then releasing the fence before commitment, does
  not prove this property. The reference verifier does not supply transport,
  implement compare-and-swap, or attest the process reading the inputs.
- Crash handling: incomplete staging, disk/anchor/Redis disagreement,
  uncertainty about a witness commit, a witnessed head unavailable locally,
  or clock/witness failures deny admission. Re-read the committed head with
  a new nonce and verify the independently retained predecessor. Never
  roll back the witness store to heal a local mismatch, never infer recovery
  authorization from a freshness token, and never reinitialize a lost mark
  from a locally rolled-back snapshot. Recovery stays on the independent
  approval path. A crash after publication but before local verification is
  treated as incomplete, not as evidence of a successful cutover.
- Availability policy: keep protected writer freeze; plan a hold at expiry
  or signed maintenance cutover. Do not use a time-window extension,
  live learning, or a new runtime channel on this release. A future
  continuous-advancement architecture needs an independent authority,
  verified fencing and separate source/deployment approval; it is not
  an alternative runtime configuration of this candidate.

## Image and runtime identity

Render documents deploy-by-digest for **image-backed** services, and GitHub
can attest the image subject and SBOM against a source/build identity. A future
independent review should compare approved platform manifest, config and layer
digests to registry readback and the deployment record. See
[Render image deployment](https://render.com/docs/deploying-an-image) and
[GitHub provenance](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations).
Neither citation nor the existing Git-backed production deployment proves
that an in-process environment string identifies the running image. Even a
provider deploy record does not independently attest a compromised host.
Independent enforcement requires a provider-backed workload measurement or a
separately controlled authorization boundary that the Render control plane
cannot bypass. None has been provisioned or verified here.

## Release disposition

No change to startup, recovery, admission, Render, credentials, orders or
scanner thresholds. Do not use this reference to approve production or
replace the definitive independent review. Besides the isolation boundary,
remaining sign-off requires the full D2/D3 report, security gate results,
exact Alpine image evidence and authentic production prerequisites.
