"""Independent-review adversarial tests for the JSON learning-state snapshots (PR #4394, ce01950).

Claims verified:
1. A legacy / hostile pickle is never deserialized by either loader, whatever the file name.
2. GodModeEngine never loads or rewrites a legacy ``.pkl``; there is no auto-migration.
3. Every tampered or malformed snapshot is rejected (``False``) and leaves live state untouched.

Each hostile payload would create a marker directory if it were ever unpickled.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pickle
import stat
from datetime import datetime

import numpy  # noqa: F401  (import before any sys.modules patching elsewhere)
import pandas  # noqa: F401
import pytest

from bot.live_rl_feedback import LiveRLFeedbackLoop, LiveTradeExperience
from bot.meta_ai.reinforcement_learning import MarketState
from bot.meta_optimizer import MetaLearningOptimizer


class _Evil:
    def __init__(self, marker: str) -> None:
        self.marker = marker

    def __reduce__(self):
        return (os.mkdir, (self.marker,))


@pytest.fixture(autouse=True)
def _quiet():
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def _live_fingerprint(loop):
    return (
        loop.total_updates,
        loop.cumulative_reward,
        len(loop.closed_trades),
        sorted(loop.open_trades),
        loop.rl_selector.epsilon,
        sorted((k, tuple(v)) for k, v in loop.rl_selector.q_table.items()),
    )


def _meta_fingerprint(opt):
    return (
        sorted(opt.parameter_performance),
        len(opt.performance_history),
        opt.best_performance_score,
        opt.exploration_rate,
        opt.learning_rate,
    )


def _populated_live():
    s0 = MarketState(0.4, 0.6, 0.5, 0.1, 10, 2)
    s1 = MarketState(0.5, 0.7, 0.5, 0.2, 11, 2)
    loop = LiveRLFeedbackLoop(3)
    loop.rl_selector.update_q_value(s0, 1, 0.5, s1)
    loop.rl_selector.add_experience(s0, 1, 0.5, s1)
    loop.total_updates = 4
    return loop


def _populated_meta():
    opt = MetaLearningOptimizer()
    opt.update_performance(opt.get_parameters(), {"profit": 5.0, "return_pct": 0.02})
    return opt


# ---------------------------------------------------------------- legacy pickle

@pytest.mark.parametrize("suffix", [".pkl", ".json", ".state", ""])
def test_live_loader_never_unpickles_hostile_file(tmp_path, suffix):
    marker = str(tmp_path / "pwned")
    path = tmp_path / ("live_rl" + suffix)
    path.write_bytes(pickle.dumps(_Evil(marker)))
    loop = _populated_live()
    before = _live_fingerprint(loop)
    assert loop.load_state(str(path)) is False
    assert not os.path.exists(marker)
    assert _live_fingerprint(loop) == before


@pytest.mark.parametrize("suffix", [".pkl", ".json", ".state", ""])
def test_meta_loader_never_unpickles_hostile_file(tmp_path, suffix):
    marker = str(tmp_path / "pwned")
    path = tmp_path / ("meta" + suffix)
    path.write_bytes(pickle.dumps(_Evil(marker)))
    opt = _populated_meta()
    before = _meta_fingerprint(opt)
    assert opt.load_state(str(path)) is False
    assert not os.path.exists(marker)
    assert _meta_fingerprint(opt) == before


def test_real_legacy_pickle_of_valid_state_is_also_rejected(tmp_path):
    """Even a *benign* legacy pickle is refused: there is no pickle read path at all."""
    path = tmp_path / "live_rl.pkl"
    path.write_bytes(pickle.dumps({"total_updates": 3, "cumulative_reward": 1.0}))
    assert LiveRLFeedbackLoop(3).load_state(str(path)) is False


def test_no_pickle_read_path_in_runtime_state_modules():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("bot/live_rl_feedback.py", "bot/meta_optimizer.py", "bot/god_mode_engine.py"):
        text = open(os.path.join(root, rel), encoding="utf-8").read()
        for needle in ("import pickle", "pickle.load", "pickle.loads", "Unpickler", "joblib.load", "marshal.load"):
            assert needle not in text, (rel, needle)


# ---------------------------------------------------------------- god mode path

def _engine(tmp_path):
    from bot.god_mode_engine import GodModeConfig, GodModeEngine

    cfg = GodModeConfig(state_dir=str(tmp_path))
    return GodModeEngine(cfg)


def test_god_mode_leaves_legacy_pickle_untouched_and_unmigrated(tmp_path):
    marker = str(tmp_path / "pwned")
    legacy = {
        "meta_optimizer.pkl": pickle.dumps(_Evil(marker + "_m")),
        "live_rl.pkl": pickle.dumps(_Evil(marker + "_r")),
    }
    for name, blob in legacy.items():
        (tmp_path / name).write_bytes(blob)
    digests = {n: hashlib.sha256(b).hexdigest() for n, b in legacy.items()}

    engine = _engine(tmp_path)
    engine.load_state()

    assert not [p for p in os.listdir(tmp_path) if p.startswith("pwned")]
    for name in legacy:
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digests[name]
    assert not (tmp_path / "meta_optimizer.json").exists()
    assert not (tmp_path / "live_rl.json").exists()


# ---------------------------------------------------------------- tamper matrix

def _mut(fn):
    def apply(raw: bytes) -> bytes:
        data = json.loads(raw)
        out = fn(data)
        return json.dumps(out if out is not None else data).encode()

    return apply


LIVE_TAMPERS = {
    "truncated": lambda raw: raw[: len(raw) // 2],
    "empty": lambda raw: b"",
    "not_json": lambda raw: b"\x80\x04\x95not json",
    "duplicate_key": lambda raw: raw.replace(b'"schema_version"', b'"schema_version": 2, "schema_version"', 1),
    "nan_literal": lambda raw: raw.replace(b'"total_updates": 4', b'"total_updates": NaN', 1),
    "infinity_literal": lambda raw: raw.replace(b'"cumulative_reward": 0.0', b'"cumulative_reward": Infinity', 1),
    "extra_field": _mut(lambda d: d.update({"__reduce__": "os.system"})),
    "missing_field": _mut(lambda d: d.pop("replay")),
    "wrong_version": _mut(lambda d: d.update(schema_version=99)),
    "bool_as_int_version": _mut(lambda d: d.update(schema_version=True)),
    "wrong_strategy_count": _mut(lambda d: d.update(num_strategies=7)),
    "epsilon_out_of_range": _mut(lambda d: d["selector_stats"].update(epsilon=5.0)),
    "negative_updates": _mut(lambda d: d.update(total_updates=-1)),
    "string_number": _mut(lambda d: d.update(cumulative_reward="1e999")),
    "q_row_wrong_width": _mut(lambda d: d["q_table"].append([[0, 0, 0, 0, 0, 0], [1.0]])),
    "q_bucket_out_of_range": _mut(lambda d: d["q_table"].append([[99, 0, 0, 0, 0, 0], [0.0, 0.0, 0.0]])),
    "list_where_object": _mut(lambda d: d.update(selector_stats=[])),
    "deep_nesting": lambda raw: b"[" * 100000 + b"]" * 100000,
    "oversized": lambda raw: raw + b" " * (33 * 1024 * 1024),
}


@pytest.mark.parametrize("name", sorted(LIVE_TAMPERS))
def test_live_tamper_fails_closed_and_keeps_state(tmp_path, name):
    loop = _populated_live()
    path = tmp_path / "live_rl.json"
    loop.save_state(str(path))
    raw = path.read_bytes()
    tampered = LIVE_TAMPERS[name](raw)
    assert tampered != raw, "tamper did not change the file; fix the test"
    path.write_bytes(tampered)

    target = _populated_live()
    target.total_updates = 123  # distinguishable from the snapshot
    before = _live_fingerprint(target)
    assert target.load_state(str(path)) is False
    assert _live_fingerprint(target) == before


META_TAMPERS = {
    "truncated": lambda raw: raw[: len(raw) // 2],
    "duplicate_key": lambda raw: raw.replace(b'"schema_version"', b'"schema_version": 1, "schema_version"', 1),
    "nan_literal": lambda raw: raw.replace(b'"learning_rate"', b'"learning_rate": NaN, "x"', 1),
    "extra_field": _mut(lambda d: d.update(evil=1)),
    "wrong_version": _mut(lambda d: d.update(schema_version=2)),
    "rate_out_of_range": _mut(lambda d: d.update(exploration_rate=9.0)),
    "record_key_mismatch": _mut(lambda d: d["parameter_performance"].update(
        {"deadbeef": d["parameter_performance"].pop(next(iter(d["parameter_performance"])))})),
    "parameters_changed_identity_mismatch": _mut(lambda d: next(iter(d["parameter_performance"].values()))["parameters"].update(
        {next(iter(next(iter(d["parameter_performance"].values()))["parameters"])): 12345.678})),
    "history_unknown_record": _mut(lambda d: d["performance_history"].append(
        {"parameter_id": "nope", "parameters": {}, "trade_result": {}, "performance_score": 0.0,
         "timestamp": "2026-01-01T00:00:00"})),
    "negative_trades": _mut(lambda d: next(iter(d["parameter_performance"].values())).update(total_trades=-5)),
    "history_too_long": _mut(lambda d: d.update(performance_history=d["performance_history"] * 2000)),
}


@pytest.mark.parametrize("name", sorted(META_TAMPERS))
def test_meta_tamper_fails_closed_and_keeps_state(tmp_path, name):
    opt = _populated_meta()
    path = tmp_path / "meta.json"
    opt.save_state(str(path))
    raw = path.read_bytes()
    tampered = META_TAMPERS[name](raw)
    assert tampered != raw, "tamper did not change the file; fix the test"
    path.write_bytes(tampered)

    target = _populated_meta()
    target.exploration_rate = 0.123
    before = _meta_fingerprint(target)
    assert target.load_state(str(path)) is False
    assert _meta_fingerprint(target) == before


# ---------------------------------------------------------------- write safety

def test_snapshots_are_private_and_atomic(tmp_path):
    p = tmp_path / "live_rl.json"
    _populated_live().save_state(str(p))
    assert stat.S_IMODE(os.stat(p).st_mode) & 0o077 == 0, "snapshot must not be group/world accessible"
    assert [f for f in os.listdir(tmp_path) if f != "live_rl.json"] == []  # no temp residue
    json.loads(p.read_text())  # strict, finite JSON


def test_failed_save_preserves_previous_snapshot(tmp_path):
    p = tmp_path / "live_rl.json"
    loop = _populated_live()
    loop.save_state(str(p))
    good = p.read_bytes()
    loop.cumulative_reward = float("nan")
    with pytest.raises(Exception):
        loop.save_state(str(p))
    assert p.read_bytes() == good
    assert [f for f in os.listdir(tmp_path) if f != "live_rl.json"] == []
