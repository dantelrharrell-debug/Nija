"""Adversarial tests for bot/authenticated_snapshot.py and its callers (independent review of PR #4394).

Covers: authentication bypass, protected-mode key/anchor/context requirements, verify-then-load
races, replay, key rotation, interrupted writes (crash recovery) and cross-account substitution.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading

import numpy  # noqa: F401  (import before anything patches sys.modules)
import pandas  # noqa: F401
import pytest

from bot import authenticated_snapshot as snap
from bot.live_rl_feedback import LiveRLFeedbackLoop
from bot.meta_optimizer import MetaLearningOptimizer

K1 = "key-one-" + "A1b2C3d4" * 6
K2 = "key-two-" + "Z9y8X7w6" * 6
K3 = "key-three-" + "Q1w2E3r4" * 6
ACCT_A, ACCT_B = "account=kraken-platform", "account=kraken-retail"


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    logging.disable(logging.CRITICAL)
    for name in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
                 snap.ANCHOR_ENV, snap.CONTEXT_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(name, raising=False)
    snap.reset_process_state_for_tests()
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    global ANCHORS
    ANCHORS = str(anchors)
    monkeypatch.setenv(snap.MODE_ENV, "standard")  # explicit migration mode; individual tests opt in to protected
    yield
    logging.disable(logging.NOTSET)


ANCHORS = ""


def protect(monkeypatch, key=K1, context=ACCT_A, anchor=True, prev=None):
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, key)
    monkeypatch.setenv(snap.CONTEXT_ENV, context)
    if anchor:
        monkeypatch.setenv(snap.ANCHOR_ENV, ANCHORS)
    if prev:
        monkeypatch.setenv(snap.PREV_KEY_ENV, prev)
    else:
        monkeypatch.delenv(snap.PREV_KEY_ENV, raising=False)


def rotate_to(monkeypatch, new, old):
    monkeypatch.setenv(snap.KEY_ENV, new)
    monkeypatch.setenv(snap.PREV_KEY_ENV, old)


def opt(best=0.3):
    o = MetaLearningOptimizer()
    o.best_parameters = {"threshold": 0.2}
    o.best_performance_score = best
    return o


def score_of(path):
    o = MetaLearningOptimizer()
    assert o.load_state(str(path)) is True
    return o.best_performance_score


def refused(path, **kw):
    o = MetaLearningOptimizer()
    o.best_performance_score = -123.0
    assert o.load_state(str(path)) is False
    assert o.best_performance_score == -123.0  # live state untouched
    return True


def reason(path, purpose="meta_optimizer", schema=1, context=ACCT_A):
    with pytest.raises(snap.SnapshotError) as info:
        snap.read_state(str(path), purpose, schema, context, 1 << 20)
    return info.value.reason


# ------------------------------------------------------------------ protected-mode configuration
def test_protected_requires_key_anchor_and_context(monkeypatch, tmp_path):
    p = tmp_path / "s.json"
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    assert reason(p) == "key_required"
    with pytest.raises(snap.SnapshotError) as e:
        snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    assert e.value.reason == "key_required" and not p.exists()
    monkeypatch.setenv(snap.KEY_ENV, K1)
    assert reason(p) == "anchor_required"
    monkeypatch.setenv(snap.ANCHOR_ENV, ANCHORS)
    assert reason(p, context="") == "context_required"
    with pytest.raises(OSError):  # everything configured: only the missing file remains
        snap.read_state(str(p), "meta_optimizer", 1, ACCT_A, 100)


@pytest.mark.parametrize("bad,why", [("short" * 3, "key_too_short"), ("a" * 40, "key_malformed"),
                                      (" " * 40, "key_malformed")])
def test_missing_short_or_malformed_keys_fail_closed(monkeypatch, tmp_path, bad, why):
    protect(monkeypatch)
    monkeypatch.setenv(snap.KEY_ENV, bad)
    p = tmp_path / "s.json"
    assert reason(p) == why
    with pytest.raises(snap.SnapshotError):
        snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    assert not p.exists()
    # a configured-but-invalid key is an error even in standard mode (never silently unsigned)
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    with pytest.raises(snap.SnapshotError):
        snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    assert not p.exists()


def test_key_file_hygiene(monkeypatch, tmp_path):
    protect(monkeypatch)
    monkeypatch.delenv(snap.KEY_ENV)
    kf = tmp_path / "k"
    kf.write_text(K1 + "\n")
    os.chmod(kf, 0o644)
    monkeypatch.setenv(snap.KEY_FILE_ENV, str(kf))
    assert reason(tmp_path / "s.json") == "key_file_permissions"
    os.chmod(kf, 0o600)
    link = tmp_path / "klink"
    link.symlink_to(kf)
    monkeypatch.setenv(snap.KEY_FILE_ENV, str(link))
    assert reason(tmp_path / "s.json") == "key_unreadable"
    monkeypatch.setenv(snap.KEY_FILE_ENV, str(kf))
    monkeypatch.setenv(snap.KEY_ENV, K1)
    assert reason(tmp_path / "s.json") == "key_ambiguous"


def test_unknown_mode_and_production_force_protected(monkeypatch, tmp_path):
    monkeypatch.setenv(snap.MODE_ENV, "lenient")
    assert snap.is_protected()
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    assert not snap.is_protected()
    monkeypatch.setenv("NIJA_ENV", "production")
    assert snap.is_protected()  # explicit "standard" cannot weaken production


def test_rotation_config_errors(monkeypatch, tmp_path):
    protect(monkeypatch, prev=K1)
    assert reason(tmp_path / "s.json") == "key_rotation_invalid"  # previous == current
    monkeypatch.delenv(snap.KEY_ENV)
    assert reason(tmp_path / "s.json") == "key_rotation_invalid"  # previous without current


# ------------------------------------------------------------------ authentication bypass
def test_roundtrip_every_entry_point_protected(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.77).save_state(str(p))
    assert p.read_bytes().startswith(snap.MAGIC)
    assert score_of(p) == 0.77
    live = LiveRLFeedbackLoop(2)
    lp = tmp_path / "l.json"
    live.save_state(str(lp))
    assert lp.read_bytes().startswith(snap.MAGIC)
    assert LiveRLFeedbackLoop(2).load_state(str(lp)) is True


def test_unsigned_and_legacy_state_refused_by_all_loaders_in_protected_mode(monkeypatch, tmp_path):
    standard = tmp_path / "plain.json"
    opt(0.5).save_state(str(standard))  # standard mode, no key: unsigned strict JSON as before
    assert not standard.read_bytes().startswith(snap.MAGIC)
    live_plain = tmp_path / "plain_live.json"
    LiveRLFeedbackLoop(2).save_state(str(live_plain))
    protect(monkeypatch)
    assert refused(standard)
    assert LiveRLFeedbackLoop(2).load_state(str(live_plain)) is False
    assert reason(standard) == "unsigned_refused"


def test_standard_mode_migration_path_accepts_unsigned_then_blocks_downgrade(monkeypatch, tmp_path):
    p = tmp_path / "m.json"
    opt(0.4).save_state(str(p))
    assert score_of(p) == 0.4  # migration window: unsigned accepted (logged)
    plain = p.read_bytes()
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.setenv(snap.ANCHOR_ENV, ANCHORS)
    opt(0.9).save_state(str(p))
    assert score_of(p) == 0.9
    p.write_bytes(plain)  # attacker restores the unsigned file to dodge authentication
    assert reason(p, context="") == "downgrade_refused"
    snap.reset_process_state_for_tests()  # still refused after a restart: the anchor remembers
    assert reason(p, context="") == "downgrade_refused"


@pytest.mark.parametrize("mutate", [
    lambda b: b.replace(b'"seq":1', b'"seq":9'),
    lambda b: b.replace(b'"purpose":"meta_optimizer"', b'"purpose":"live_rl"'),
    lambda b: b.replace(b'"schema":1', b'"schema":2'),
    lambda b: b[:-5],
    lambda b: b + b" ",
    lambda b: b.replace(b"{", b"[", 2),
    lambda b: snap.MAGIC + b"not json\n{}",
    lambda b: snap.MAGIC,
    lambda b: snap.MAGIC + b"x" * 5000,
    lambda b: b.replace(b'"v":1', b'"v":1,"v":1'),
    lambda b: b.replace(b'"mac":"', b'"mac":"0'),
    lambda b: b.replace(b'"kid":"', b'"kid":"ff'),
], ids=range(12))
def test_forged_or_malformed_envelopes_refused(monkeypatch, tmp_path, mutate):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt().save_state(str(p))
    p.write_bytes(mutate(p.read_bytes()))
    assert refused(p)


def test_symlink_fifo_and_oversize_refused(monkeypatch, tmp_path):
    protect(monkeypatch)
    real = tmp_path / "real.json"
    opt().save_state(str(real))
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert refused(link)
    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)
    assert refused(fifo)  # must return, not block
    big = tmp_path / "big.json"
    big.write_bytes(snap.MAGIC + b"x" * (1 << 20))
    with pytest.raises(snap.SnapshotError) as e:
        snap.read_state(str(big), "meta_optimizer", 1, ACCT_A, 1000)
    assert e.value.reason == "too_large"


# ------------------------------------------------------------------ verify-then-load race
def test_same_bytes_are_authenticated_and_parsed_even_if_file_is_swapped(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.11).save_state(str(p))
    evil = tmp_path / "evil.json"
    evil.write_text(json.dumps({"schema_version": 1, "evil": True}))
    seen = {}
    real_parse = snap._parse_envelope

    def swap_after_verification(*a, **k):
        result = real_parse(*a, **k)
        shutil.copyfile(evil, p)  # attacker replaces the file right after verification
        return result

    monkeypatch.setattr(snap, "_parse_envelope", swap_after_verification)
    o = MetaLearningOptimizer()
    original = o.load_state_bytes

    def spy(raw):
        seen["raw"] = raw
        return original(raw)

    o.load_state_bytes = spy
    assert o.load_state(str(p)) is True
    assert o.best_performance_score == 0.11  # verified payload, not the swapped file
    assert b"evil" not in seen["raw"]


def test_loader_never_reopens_the_path_after_authentication(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.21).save_state(str(p))
    opened = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, *a, **k: (opened.append(str(path)), real_open(path, *a, **k))[1])
    assert score_of(p) == 0.21
    assert opened.count(str(p)) == 1


def test_concurrent_replacement_storm_never_yields_forged_state(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.5).save_state(str(p))
    good = p.read_bytes()
    forged = good.replace(b"0.5", b"9.9")
    stop = threading.Event()

    def attacker():
        n = 0
        while not stop.is_set():
            tmp = tmp_path / f"x{n % 2}"
            tmp.write_bytes(forged if n % 2 else good)
            os.replace(tmp, p)
            n += 1

    t = threading.Thread(target=attacker)
    t.start()
    try:
        outcomes = set()
        for _ in range(300):
            o = MetaLearningOptimizer()
            o.best_performance_score = -1.0
            ok = o.load_state(str(p))
            outcomes.add(o.best_performance_score if ok else None)
    finally:
        stop.set()
        t.join()
    assert 9.9 not in outcomes
    assert outcomes <= {0.5, None}


# ------------------------------------------------------------------ replay
def test_older_snapshot_replay_refused_including_after_restart(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    old = p.read_bytes()
    opt(0.2).save_state(str(p))
    p.write_bytes(old)
    assert reason(p) == "replay"
    snap.reset_process_state_for_tests()  # new process: only the durable anchor remembers
    assert reason(p) == "replay"


def test_same_sequence_different_content_refused(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    key = K1.encode()
    header_end = p.read_bytes().index(b"\n", len(snap.MAGIC))
    # Attacker with a copy of the key forges seq 1 with other content: the anchor's digest disagrees.
    payload = p.read_bytes()[header_end + 1:].replace(b"0.1", b"7.7")
    import hashlib

    hdr = json.loads(p.read_bytes()[len(snap.MAGIC):header_end])
    hdr.update(sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    hdr.pop("mac")
    hdr["mac"] = snap._mac(key, snap._HEADER_DOMAIN, hdr)
    p.write_bytes(snap.MAGIC + snap._canon(hdr) + b"\n" + payload)
    assert reason(p) == "replay"


def _anchor_logs():
    return sorted(e.path for e in os.scandir(ANCHORS) if e.name.endswith(".log"))


def test_anchor_deletion_state_deletion_and_anchor_tamper(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    (log,) = _anchor_logs()
    saved = open(log, "rb").read()
    os.unlink(log)
    snap.reset_process_state_for_tests()
    assert reason(p) == "anchor_missing"  # rollback via anchor deletion is refused, not silently reset
    open(log, "wb").write(saved.replace(b'"seq":1', b'"seq":0'))
    assert reason(p) == "anchor_invalid"
    open(log, "wb").write(saved)
    os.unlink(p)
    assert reason(p) == "state_missing_after_commit"


def test_in_process_replay_guard_without_anchor_dir_in_standard_mode(monkeypatch, tmp_path):
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.setenv(snap.KEY_ENV, K1)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    old = p.read_bytes()
    opt(0.2).save_state(str(p))
    p.write_bytes(old)
    assert reason(p, context="") == "replay"


# ------------------------------------------------------------------ key rotation
def test_rotation_accepts_previous_key_reseals_and_retires_it(monkeypatch, tmp_path):
    protect(monkeypatch, key=K1)
    p = tmp_path / "m.json"
    opt(0.31).save_state(str(p))
    kid1 = json.loads(p.read_bytes()[len(snap.MAGIC):].split(b"\n")[0])["kid"]
    rotate_to(monkeypatch, K2, K1)
    assert score_of(p) == 0.31  # accepted via the previous key...
    kid2 = json.loads(p.read_bytes()[len(snap.MAGIC):].split(b"\n")[0])["kid"]
    assert kid2 != kid1  # ...and automatically re-sealed under the new current key
    protect(monkeypatch, key=K2)  # previous key removed: retirement complete
    assert score_of(p) == 0.31
    protect(monkeypatch, key=K1)
    assert reason(p) in ("unknown_key", "anchor_invalid")  # retired key authenticates nothing, anchor included


def test_retired_key_cannot_replay_or_forge_after_rotation(monkeypatch, tmp_path):
    protect(monkeypatch, key=K1)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    stale = p.read_bytes()
    rotate_to(monkeypatch, K2, K1)
    assert score_of(p) == 0.1
    p.write_bytes(stale)  # old K1-sealed copy, still previous-key valid, but older than committed
    assert reason(p) == "replay"
    protect(monkeypatch, key=K2)
    assert reason(p) in ("unknown_key", "replay")


def test_snapshot_sealed_with_unrelated_key_refused(monkeypatch, tmp_path):
    protect(monkeypatch, key=K3)
    p = tmp_path / "m.json"
    opt().save_state(str(p))
    protect(monkeypatch, key=K1, prev=K2)
    assert reason(p) in ("unknown_key", "anchor_invalid")


# ------------------------------------------------------------------ interrupted writes
def test_crash_before_replace_leaves_old_state_and_no_temp_files(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    before = p.read_bytes()
    real = os.replace

    def boom(src, dst):
        if str(dst) == str(p):
            raise OSError("simulated crash")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        opt(0.2).save_state(str(p))
    monkeypatch.setattr(os, "replace", real)
    assert p.read_bytes() == before
    assert [n for n in os.listdir(tmp_path) if n.endswith(".tmp")] == []
    assert score_of(p) == 0.1
    opt(0.3).save_state(str(p))  # the pending anchor entry from the crashed write does not wedge later saves
    assert score_of(p) == 0.3


def test_crash_after_replace_before_anchor_commit_recovers_and_stays_replay_safe(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    first = p.read_bytes()
    calls = {"n": 0}
    real = snap._anchor_append

    def crash_on_commit(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:  # 1 = pending, 2 = commit
            raise OSError("simulated crash before commit")
        return real(*a, **k)

    monkeypatch.setattr(snap, "_anchor_append", crash_on_commit)
    with pytest.raises(OSError):
        opt(0.2).save_state(str(p))
    monkeypatch.setattr(snap, "_anchor_append", real)
    snap.reset_process_state_for_tests()
    assert score_of(p) == 0.2  # new snapshot is loadable and completes the interrupted commit
    p.write_bytes(first)
    assert reason(p) == "replay"


def test_torn_and_truncated_snapshots_refused_and_stray_temp_files_ignored(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    full = p.read_bytes()
    (tmp_path / ".m.json.stray.tmp").write_bytes(b"half-written garbage")
    assert score_of(p) == 0.1
    for cut in (len(snap.MAGIC) + 10, len(full) // 2, len(full) - 1):
        p.write_bytes(full[:cut])
        assert refused(p)


def test_failed_write_never_corrupts_when_disk_fails_mid_write(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    before = p.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        opt(0.2).save_state(str(p))
    monkeypatch.undo()
    assert p.read_bytes() == before


def test_concurrent_writers_get_unique_increasing_sequences(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    seqs, errors = [], []

    def work(i):
        try:
            for _ in range(10):
                seqs.append(snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and sorted(seqs) == list(range(1, 41))
    assert snap.read_state(str(p), "meta_optimizer", 1, ACCT_A, 100).seq == 40


# ------------------------------------------------------------------ cross-account / cross-purpose substitution
def test_cross_account_snapshot_substitution_refused(monkeypatch, tmp_path):
    protect(monkeypatch, context=ACCT_A)
    a = tmp_path / "a.json"
    opt(0.9).save_state(str(a))
    protect(monkeypatch, context=ACCT_B)
    b = tmp_path / "b.json"
    shutil.copyfile(a, b)  # account A's validly sealed state dropped into account B's directory
    assert refused(b)
    assert reason(b, context=ACCT_B) == "context_mismatch" or reason(b, context=ACCT_B) == "anchor_missing"


def test_cross_account_live_strategy_count_and_purpose_substitution_refused(monkeypatch, tmp_path):
    protect(monkeypatch)
    m, lv = tmp_path / "m.json", tmp_path / "l.json"
    opt().save_state(str(m))
    LiveRLFeedbackLoop(2).save_state(str(lv))
    assert LiveRLFeedbackLoop(3).load_state(str(lv)) is False  # strategy context differs
    swapped = tmp_path / "swapped.json"
    shutil.copyfile(m, swapped)
    assert LiveRLFeedbackLoop(2).load_state(str(swapped)) is False  # meta snapshot offered as live_rl
    shutil.copyfile(lv, swapped)
    assert refused(swapped)  # live snapshot offered as meta_optimizer


def test_schema_version_binding(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    assert reason(p, schema=2) == "schema_mismatch"


# ------------------------------------------------------------------ legacy pickle and loaders
def _hostile_pickle(marker):
    """Protocol-0 pickle that calls ``os.mkdir(marker)`` when loaded."""
    return b"cos\nmkdir\n(V" + marker.encode("raw_unicode_escape") + b"\ntR."


def test_legacy_pickle_never_deserialized_by_god_mode_even_when_protected(monkeypatch, tmp_path):
    from bot.god_mode_engine import GodModeConfig, GodModeEngine

    protect(monkeypatch)
    marker = str(tmp_path / "pwned")
    state = tmp_path / "state"
    state.mkdir()
    for name in ("meta_optimizer.pkl", "live_rl.pkl"):
        (state / name).write_bytes(_hostile_pickle(marker))
    cfg = GodModeConfig(state_dir=str(state))
    engine = GodModeEngine(cfg)
    engine.load_state()
    assert not os.path.exists(marker)
    assert sorted(os.listdir(state)) == ["live_rl.pkl", "meta_optimizer.pkl"]  # untouched, not converted


def test_god_mode_protected_roundtrip_and_refusal(monkeypatch, tmp_path):
    from bot.god_mode_engine import GodModeConfig, GodModeEngine

    protect(monkeypatch)
    state = tmp_path / "s"
    state.mkdir()
    eng = GodModeEngine(GodModeConfig(state_dir=str(state)))
    eng.meta_optimizer.best_performance_score = 0.66
    # Explicit offline fixture preparation, not the runtime writer.
    eng.meta_optimizer.save_state(str(state / "meta_optimizer.json"))
    eng.live_rl.save_state(str(state / "live_rl.json"))
    before = {path.name: path.read_bytes() for path in state.iterdir()}
    eng.save_state()
    assert before == {path.name: path.read_bytes() for path in state.iterdir()}
    assert (state / "meta_optimizer.json").read_bytes().startswith(snap.MAGIC)
    eng2 = GodModeEngine(GodModeConfig(state_dir=str(state)))
    eng2.load_state()
    assert eng2.meta_optimizer.best_performance_score == 0.66
    data = (state / "meta_optimizer.json").read_bytes()
    (state / "meta_optimizer.json").write_bytes(data.replace(b"0.66", b"9.99"))
    eng3 = GodModeEngine(GodModeConfig(state_dir=str(state)))
    eng3.meta_optimizer.best_performance_score = -5.0
    eng3.load_state()
    assert eng3.meta_optimizer.best_performance_score == -5.0


def test_no_unsafe_deserialisation_primitives_in_state_modules():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("bot/meta_optimizer.py", "bot/live_rl_feedback.py", "bot/god_mode_engine.py",
                "bot/ai_trade_quality_filter.py", "bot/authenticated_snapshot.py"):
        text = open(os.path.join(root, rel), encoding="utf-8").read()
        for needle in ("pickle.load", "joblib", "import pickle", "marshal.load", "yaml.load", "shelve"):
            assert needle not in text, (rel, needle)


def test_context_and_purpose_checks_are_enforced_independently_of_the_anchor(monkeypatch, tmp_path):
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.setenv(snap.KEY_ENV, K1)  # no anchor dir: only the envelope binding can stop these
    p = tmp_path / "s.json"
    snap.write_state(str(p), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    for kw, why in (({"context": ACCT_B}, "context_mismatch"), ({"purpose": "live_rl"}, "purpose_mismatch"),
                    ({"schema": 2}, "schema_mismatch")):
        snap.reset_process_state_for_tests()
        assert reason(p, **kw) == why


def test_file_contents_and_directory_are_fsynced(monkeypatch, tmp_path):
    protect(monkeypatch)
    calls = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    snap.write_state(str(tmp_path / "s.json"), "meta_optimizer", 1, ACCT_A, b"{}", 100)
    assert len(calls) >= 5  # snapshot+dir, anchor create (file+dir) and commit append


# ------------------------------------------------------------------ production cannot be disabled by missing configuration
@pytest.mark.parametrize("value", [None, "", "  ", "lenient", "off", "false", "0", "Standardd"])
def test_unset_empty_or_unrecognised_mode_is_protected(monkeypatch, tmp_path, value):
    if value is None:
        monkeypatch.delenv(snap.MODE_ENV)
    else:
        monkeypatch.setenv(snap.MODE_ENV, value)
    assert snap.is_protected()
    p = tmp_path / "m.json"
    with pytest.raises(snap.SnapshotError):
        opt().save_state(str(p))  # no key/anchor/context configured: nothing is written
    assert not p.exists()
    assert MetaLearningOptimizer().load_state(str(p)) is False


@pytest.mark.parametrize("name,value", [("NIJA_ENV", "production"), ("APP_ENV", "prod"), ("ENVIRONMENT", "Production"),
                                        ("RENDER", "true"), ("LIVE_CAPITAL_VERIFIED", "true")])
def test_explicit_standard_is_ignored_on_any_production_signal(monkeypatch, name, value):
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    assert not snap.is_protected()
    monkeypatch.setenv(name, value)
    assert snap.is_protected()


def test_removing_environment_variables_can_only_tighten(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.5).save_state(str(p))
    assert score_of(p) == 0.5
    for name in (snap.KEY_ENV, snap.ANCHOR_ENV, snap.CONTEXT_ENV):
        monkeypatch.delenv(name)
        assert refused(p)  # each removal makes loading refuse; none makes it accept unsigned state
        monkeypatch.undo()
        protect(monkeypatch)
    plain = tmp_path / "plain.json"
    snap.reset_process_state_for_tests()  # attacker/unsigned file produced by another process
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.delenv(snap.KEY_ENV)
    monkeypatch.delenv(snap.ANCHOR_ENV)
    opt(0.9).save_state(str(plain))  # an unsigned file exists (e.g. attacker-written)
    protect(monkeypatch)
    monkeypatch.delenv(snap.MODE_ENV)
    assert snap.is_protected()  # deleting the mode variable keeps (not relaxes) protection
    assert refused(plain)


# ------------------------------------------------------------------ anchor cannot be rolled back by this code
def test_anchor_is_only_ever_opened_append_only_and_never_removed(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    flags_seen, removed = [], []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, flags, *a, **k: (flags_seen.append((str(path), flags)) if str(path).startswith(ANCHORS) and os.path.isfile(str(path)) or str(path).endswith(".log") else None, real_open(path, flags, *a, **k))[1])
    for name in ("unlink", "remove", "rename", "truncate", "ftruncate", "rmdir"):
        monkeypatch.setattr(os, name, lambda *a, _n=name, **k: removed.append(_n), raising=False)
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (removed.append("replace:" + str(dst))
                                                         if str(dst).startswith(ANCHORS) else None, real_replace(src, dst))[1])
    for i in range(5):
        opt(i).save_state(str(p))
        assert score_of(p) == i
    logs = [(path, fl) for path, fl in flags_seen if path.endswith(".log")]
    assert logs
    for path, fl in logs:
        if fl & (os.O_WRONLY | os.O_RDWR):
            assert fl & os.O_APPEND and not fl & os.O_TRUNC, (path, fl)
    assert not [r for r in removed if not r.startswith("replace:") or ANCHORS in r] or all(r.startswith("replace:") and ANCHORS not in r for r in removed)


def test_truncating_the_anchor_alone_is_detected(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    opt(0.2).save_state(str(p))
    (log,) = _anchor_logs()
    lines = open(log, "rb").read().splitlines(keepends=True)
    assert len(lines) == 4  # pending/commit x2
    snap.reset_process_state_for_tests()
    open(log, "wb").write(b"".join(lines[:2]))  # roll the anchor back to the first save
    assert reason(p) == "anchor_mismatch"  # the snapshot on disk is ahead of what the anchor allows
    open(log, "wb").write(b"".join(lines[:1]))
    assert reason(p) == "anchor_mismatch"


def test_anchor_chain_mac_and_regression_tampering_fail_closed(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    for i in range(3):
        opt(i).save_state(str(p))
    (log,) = _anchor_logs()
    good = open(log, "rb").read()
    lines = good.splitlines(keepends=True)
    for bad in (b"".join(lines[:2] + lines[3:]),           # a record removed from the middle: chain breaks
                b"".join(lines[:-1] + [lines[-1].replace(b'"seq":3', b'"seq":2')]),  # MAC breaks
                b"".join(lines[:1] + lines[:1] + lines[1:])):  # duplicated record: index/chain breaks
        open(log, "wb").write(bad)
        snap.reset_process_state_for_tests()
        assert reason(p) == "anchor_invalid"
    open(log, "wb").write(good)
    snap.reset_process_state_for_tests()
    assert score_of(p) == 2


def test_properly_signed_regressing_record_cannot_lower_the_floor(monkeypatch, tmp_path):
    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    opt(0.2).save_state(str(p))
    _, accepted = snap._keys()
    cur = snap._keys()[0]
    st = snap._anchor_load(ANCHORS, "meta_optimizer", ACCT_A, accepted, cur[0])
    assert st.seq == 2
    # A buggy/compromised writer holding the key appends a validly MAC'd commit for seq 1.
    snap._anchor_append(ANCHORS, "meta_optimizer", ACCT_A, cur, st, "commit", 1, "0" * 64)
    snap.reset_process_state_for_tests()
    assert reason(p) == "anchor_invalid"  # fail closed; the sequence floor never goes down


def test_anchor_generations_roll_over_and_keep_replay_protection(monkeypatch, tmp_path):
    protect(monkeypatch)
    monkeypatch.setattr(snap, "_ANCHOR_MAX_BYTES", 1200)
    p = tmp_path / "m.json"
    saved = []
    for i in range(12):
        opt(i).save_state(str(p))
        saved.append(p.read_bytes())
    assert len(_anchor_logs()) > 1
    snap.reset_process_state_for_tests()
    assert score_of(p) == 11
    p.write_bytes(saved[3])
    assert reason(p) == "replay"


def test_key_rotation_checkpoint_lets_the_previous_key_be_retired(monkeypatch, tmp_path):
    protect(monkeypatch, key=K1)
    p = tmp_path / "m.json"
    opt(0.3).save_state(str(p))
    rotate_to(monkeypatch, K2, K1)
    assert score_of(p) == 0.3  # re-seal + anchor checkpoint under K2
    protect(monkeypatch, key=K2)  # previous key retired
    snap.reset_process_state_for_tests()
    assert score_of(p) == 0.3
    opt(0.4).save_state(str(p))
    assert score_of(p) == 0.4


def test_os_append_only_attribute_blocks_truncation_when_available(monkeypatch, tmp_path):
    import array
    import fcntl

    fs_ioc_getflags, fs_ioc_setflags, fs_append_fl = 0x80086601, 0x40086602, 0x20

    def set_append_only(path, enable):
        fd = os.open(str(path), os.O_RDONLY)
        try:
            flags = array.array("i", [0])
            fcntl.ioctl(fd, fs_ioc_getflags, flags, True)
            flags[0] = flags[0] | fs_append_fl if enable else flags[0] & ~fs_append_fl
            fcntl.ioctl(fd, fs_ioc_setflags, flags)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    protect(monkeypatch)
    p = tmp_path / "m.json"
    opt(0.1).save_state(str(p))
    (log,) = _anchor_logs()
    probe = tmp_path / "append-only-probe"
    probe.write_bytes(b"x")
    if not set_append_only(probe, True):
        pytest.skip("filesystem/privileges do not support the append-only attribute")
    try:
        with open(probe, "wb"):
            enforced = False
    except OSError:
        enforced = True
    finally:
        set_append_only(probe, False)
    if not enforced:
        pytest.skip("append-only attribute is not enforced here (e.g. CAP_LINUX_IMMUTABLE dropped)")
    if not set_append_only(log, True):
        pytest.skip("filesystem/privileges do not support the append-only attribute")
    try:
        opt(0.2).save_state(str(p))  # appending still works for the bot
        assert score_of(p) == 0.2
        with pytest.raises(OSError):
            open(log, "wb")  # truncation / rewrite is denied by the OS
        with pytest.raises(OSError):
            os.unlink(log)
    finally:
        set_append_only(log, False)
