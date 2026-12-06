"""Synthetic custody fixtures only; no production keys, state or network."""
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from bot import checkpoint_custody as custody, state_checkpoint as slot
from bot import checkpoint_gate as gate
from scripts import verify_checkpoint_custody as cli

RELEASE = "a" * 40
IMAGE = "b" * 64
EVIDENCE = b"synthetic evidence inventory"
APPROVAL = hashlib.sha256(EVIDENCE).hexdigest()
NOW = 1910000000


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def records():
    keys = tuple(Ed25519PrivateKey.generate() for _ in range(3))
    trust = custody.Trust(*(k.public_key().public_bytes_raw() for k in keys))

    def make(*, gen=1, parent=None, seq=3, value="later", context="qa", when=NOW - 10,
             expiry=NOW + 30, service=gate.SERVICE, release=RELEASE, image=IMAGE, modify=None):
        policy = {"version": 1, "service": service, "release": release, "issued_at": when,
                  "expires_at": expiry, "public_key": trust.checkpoint_key.hex(), "slots": {}}
        for purpose, (_, schema, _) in gate.SLOTS.items():
            cp = slot.Checkpoint.for_snapshot(purpose, schema, context, seq, digest(value.encode()))
            signed = slot.sign(cp, keys[0].private_bytes_raw())
            policy["slots"][purpose] = {"context": context, "record": signed.decode(),
                                        "record_sha256": digest(signed)}
        policy_raw = custody.canonical(policy)
        stmt = {"version": 1, "service": service, "release": release, "image_sha256": image,
                "issued_at": when, "expires_at": expiry, "generation": gen, "previous_sha256": parent,
                "policy_sha256": digest(policy_raw), "evidence_sha256": APPROVAL,
                "recovery_public_key": trust.recovery_key.hex()}
        if modify:
            modify(stmt)
        raw = custody.canonical({"statement": stmt, "signatures": {
            role: key.sign(custody.signing_bytes(role, stmt)).hex()
            for role, key in zip(("checkpoint", "witness"), keys)
        }})
        return raw, policy_raw, digest(raw)

    return trust, make


def verify(trust, evidence, **extra):
    return custody.verify_transition(evidence[0], evidence[1], trust, evidence[2], now=NOW,
                                     service=gate.SERVICE, release=RELEASE, image=IMAGE, **extra)


def test_first_requires_separate_authorization(records):
    trust, make = records
    first = make()
    with pytest.raises(custody.CustodyError, match="genesis"):
        verify(trust, first)
    with pytest.raises(custody.CustodyError, match="genesis"):
        verify(trust, first, genesis_evidence_sha256="e" * 64)
    assert verify(trust, first, genesis_evidence_sha256=APPROVAL).statement["generation"] == 1
    with pytest.raises(custody.CustodyError, match="cannot_reset"):
        verify(trust, first, previous=first, genesis_evidence_sha256=APPROVAL)


@pytest.mark.parametrize("seq,value", [(3, "later"), (4, "new")])
def test_renew_with_expired_parent_and_unchanged_or_advanced_state(records, seq, value):
    trust, make = records
    old = make(when=NOW - 100, expiry=NOW - 1)
    with pytest.raises(custody.CustodyError, match="stale"):
        verify(trust, old, genesis_evidence_sha256=APPROVAL)
    new = make(gen=2, parent=old[2], seq=seq, value=value)
    head = verify(trust, new, previous=old)
    assert head.slots["live_rl"].seq == seq
    assert head.statement["generation"] == 2


def test_release_change_requires_exact_new_target(records):
    trust, make = records
    old = make(when=NOW - 100, expiry=NOW - 1, release="d" * 40, image="e" * 64)
    new = make(gen=2, parent=old[2])
    assert verify(trust, new, previous=old).statement["release"] == RELEASE
    with pytest.raises(custody.CustodyError, match="target"):
        custody.verify_current(new[0], new[1], trust, new[2], now=NOW, service=gate.SERVICE,
                               release="d" * 40, image="e" * 64)


@pytest.mark.parametrize("kwargs,reason", [
    ({"seq": 2}, "rollback"),
    ({"value": "same_sequence_different_bytes"}, "equivocation"),
    ({"context": "other"}, "rollback"),
    ({"gen": 3}, "monotonic"),
    ({"parent": "2" * 64}, "monotonic"),
    ({"when": NOW - 100}, "monotonic"),
    ({"expiry": NOW - 1}, "stale"),
    ({"when": NOW + 1}, "future"),
    ({"expiry": NOW + 90000}, "stale"),
    ({"image": "1" * 64}, "target"),
    ({"release": "f" * 40}, "target"),
    ({"service": "other"}, "target"),
])
def test_transition_refuses_invalid_advance(records, kwargs, reason):
    trust, make = records
    old = make(when=NOW - 100, expiry=NOW - 1)
    fields = {"gen": 2, "parent": old[2]} | kwargs
    with pytest.raises(custody.CustodyError, match=reason):
        verify(trust, make(**fields), previous=old)


@pytest.mark.parametrize("mode", ["missing_witness", "one_signature_twice", "same_keys", "recovery_equals_witness",
                                  "mutable_target", "replay_digest", "other_policy", "duplicate_json"])
def test_independent_signatures_and_binding_are_mandatory(records, mode):
    trust, make = records
    raw, policy, pin = make()
    doc = json.loads(raw)
    if mode == "missing_witness":
        del doc["signatures"]["witness"]
    elif mode == "one_signature_twice":
        doc["signatures"]["witness"] = doc["signatures"]["checkpoint"]
    elif mode == "same_keys":
        trust = custody.Trust(trust.checkpoint_key, trust.checkpoint_key, trust.recovery_key)
    elif mode == "recovery_equals_witness":
        trust = custody.Trust(trust.checkpoint_key, trust.witness_key, trust.witness_key)
    elif mode == "mutable_target":
        doc["statement"]["expires_at"] += 10
    elif mode == "other_policy":
        policy = custody.canonical(json.loads(policy) | {"issued_at": NOW - 20})
    raw = custody.canonical(doc)
    if mode == "duplicate_json":
        raw = b'{"statement":null,' + raw[1:]
    if mode != "replay_digest":
        pin = digest(raw)
    else:
        pin = "0" * 64
    with pytest.raises(custody.CustodyError):
        verify(trust, (raw, policy, pin), genesis_evidence_sha256=APPROVAL)


@pytest.mark.parametrize("service", [None, "", "wrong"])
def test_protected_entry_always_refuses_incomplete_identity(monkeypatch, service):
    if service is None:
        monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    else:
        monkeypatch.setenv("RENDER_SERVICE_ID", service)
    monkeypatch.setenv("RENDER_GIT_COMMIT", RELEASE)
    monkeypatch.setenv(gate.POLICY_SHA_ENV, "1" * 64)
    with pytest.raises(gate.GateDenied, match="pin_required"):
        gate.require_current()


def test_off_host_cli_no_runtime_keys_or_side_effects(records, tmp_path, capsys, monkeypatch):
    trust, make = records
    raw, policy, pin = make()
    p, r, e = tmp_path / "policy", tmp_path / "record", tmp_path / "evidence"
    p.write_bytes(policy)
    r.write_bytes(raw)
    e.write_bytes(EVIDENCE)
    monkeypatch.setattr(cli.time, "time", lambda: NOW)
    args = ["--policy", str(p), "--record", str(r), "--evidence-manifest", str(e), "--record-sha256", pin,
            "--checkpoint-public-key", trust.checkpoint_key.hex(), "--witness-public-key",
            trust.witness_key.hex(), "--recovery-public-key", trust.recovery_key.hex(),
            "--release", RELEASE, "--image-sha256", IMAGE]
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "denied", "authorizes_orders": False}
    assert cli.main(args + ["--genesis-evidence-sha256", APPROVAL]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["head_sha256"] == pin and not result["authorizes_orders"]
    assert p.read_bytes() == policy and r.read_bytes() == raw

    e.write_bytes(b"not the independently reviewed evidence")
    assert cli.main(args + ["--genesis-evidence-sha256", APPROVAL]) == 2


def test_real_canonical_launcher_refuses_unprovisioned_custody():
    """Run the shipped launcher in a fresh process; no broker or writer is reached."""
    import os
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    env = {"PATH": os.defpath, "NIJA_DEFER_RUNTIME_SITE_HOOKS": "1", "ALLOW_NEW_ORDERS": "false",
           "RENDER_SERVICE_ID": gate.SERVICE, "RENDER_GIT_COMMIT": RELEASE}
    result = subprocess.run(
        [sys.executable, "-B", str(root / "scripts/canonical_runtime_launcher_v26.py")],
        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == 78, (result.returncode, result.stderr)
    assert b"independent_checkpoint_unverified allow_new_orders=false" in result.stderr


@pytest.fixture
def renewal(records):
    from bot import checkpoint_lifecycle as lifecycle

    trust, make = records
    old = make(when=NOW - 100, expiry=NOW - 1)
    new = make(gen=2, parent=old[2], seq=4, value="advanced")
    head = verify(trust, new, previous=old)
    signer = Ed25519PrivateKey.generate()
    challenge = lifecycle.new_challenge()
    statement = {
        "version": 1, "nonce": challenge, "service": gate.SERVICE, "release": RELEASE,
        "image_sha256": IMAGE, "head_sha256": new[2], "generation": 2,
        "issued_at": NOW - 1, "expires_at": NOW + 1,
    }

    def signed(modify=None):
        payload = statement | (modify or {})
        signature = signer.sign(lifecycle.freshness_signing_bytes(payload)).hex()
        return custody.canonical({"statement": payload, "signature": signature})

    args = {
        "candidate": new, "previous": old, "observed": head.slots, "trust": trust,
        "freshness_key": signer.public_key().public_bytes_raw(), "attestation": signed(),
        "challenge": challenge, "now": NOW, "service": gate.SERVICE, "release": RELEASE,
        "image": IMAGE,
    }
    return lifecycle.verify_renewal, args, signed


def test_renewal_accepts_exact_coherent_progression(renewal):
    check, args, _ = renewal
    assert check(**args).slots["live_rl"].seq == 4


@pytest.mark.parametrize("field,value", [
    ("nonce", "a" * 64), ("service", "wrong"), ("generation", True),
    ("head_sha256", "c" * 64), ("image_sha256", "d" * 64), ("release", "e" * 40),
    ("version", True),
])
def test_latest_head_cannot_be_replayed_or_retargeted(renewal, field, value):
    check, args, signed = renewal
    with pytest.raises(custody.CustodyError, match="binding"):
        check(**(args | {"attestation": signed({field: value})}))


@pytest.mark.parametrize("time_fields", [
    {"issued_at": NOW + 1}, {"expires_at": NOW},
    {"expires_at": NOW + 20}, {"issued_at": NOW - 20},
])
def test_renewal_rejects_expired_future_or_long_lived_proof(renewal, time_fields):
    check, args, signed = renewal
    with pytest.raises(custody.CustodyError, match="expired_or_future"):
        check(**(args | {"attestation": signed(time_fields)}))


def test_renewal_requires_external_predecessor_and_separate_key(renewal):
    check, args, _ = renewal
    with pytest.raises(custody.CustodyError, match="predecessor"):
        check(**(args | {"previous": None}))
    for field in ("checkpoint_key", "witness_key", "recovery_key"):
        with pytest.raises(custody.CustodyError, match="separate"):
            check(**(args | {"freshness_key": getattr(args["trust"], field)}))


def test_renewal_denies_partial_or_rolled_back_state(renewal):
    check, args, _ = renewal
    observed = dict(args["observed"])
    state = observed.pop("meta_optimizer")
    for row in (
        observed,
        observed | {"meta_optimizer": slot.Checkpoint(
            state.purpose, state.schema, state.context_sha256, state.seq - 1, state.sha256)},
    ):
        with pytest.raises(custody.CustodyError, match="state_mismatch"):
            check(**(args | {"observed": row}))


def test_renewal_rejects_wrong_signature_and_wrong_parent(renewal):
    check, args, _ = renewal
    wrong = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(custody.CustodyError, match="signature"):
        check(**(args | {"freshness_key": wrong}))
    with pytest.raises(custody.CustodyError, match="latest_digest_mismatch"):
        check(**(args | {"previous": (*args["previous"][:2], "a" * 64)}))


def test_cross_release_successor_is_not_an_ordinary_renewal(records, renewal):
    trust, make = records
    check, args, _ = renewal
    old = make(when=NOW - 100, expiry=NOW - 1, release="d" * 40, image="e" * 64)
    new = make(gen=2, parent=old[2], seq=4, value="advanced")
    assert verify(trust, new, previous=old).digest == new[2]
    with pytest.raises(custody.CustodyError, match="release_change_denied"):
        check(**(args | {"candidate": new, "previous": old}))
