"""joblib.load replacement and migration-tool tests on the authenticated envelope."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import pickle
import shutil
import warnings

import numpy as np
import pandas  # noqa: F401
import pytest

from bot import authenticated_snapshot as snap
from bot import safe_model_io as smio
from bot.live_rl_feedback import LiveRLFeedbackLoop
from bot.meta_optimizer import MetaLearningOptimizer

K1 = "mdl-key-" + "E5f6G7h8" * 6
CTX = "account=kraken-platform"


class _Evil:
    def __init__(self, marker):
        self.marker = marker

    def __reduce__(self):
        return (os.mkdir, (self.marker,))


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    for n in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
              snap.ANCHOR_ENV, snap.CONTEXT_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(n, raising=False)
    snap.reset_process_state_for_tests()
    (tmp_path / "anchors").mkdir()
    monkeypatch.setattr(smio, "__doc__", smio.__doc__)
    yield tmp_path
    logging.disable(logging.NOTSET)


def protect(monkeypatch, tmp_path, ctx=CTX):
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.setenv(snap.CONTEXT_ENV, ctx)
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "anchors"))


def _fitted():
    from sklearn.ensemble import GradientBoostingClassifier
    from sklearn.preprocessing import StandardScaler

    X = np.random.RandomState(1).rand(120, 5)
    y = (X[:, 0] + X[:, 1] > 1).astype(int)
    sc = StandardScaler().fit(X)
    m = GradientBoostingClassifier(n_estimators=8, random_state=0).fit(sc.transform(X), y)
    return {"model": m, "scaler": sc, "accuracy": 0.9, "training_samples": 120}, X


def test_real_model_roundtrip_in_protected_mode(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    data, X = _fitted()
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    assert open(p, "rb").read().startswith(snap.MAGIC)
    back = smio.load_model(p)
    assert np.allclose(data["model"].predict_proba(data["scaler"].transform(X)),
                       back["model"].predict_proba(back["scaler"].transform(X)))


def test_hostile_pickle_never_executes_even_when_authenticated(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    marker = str(tmp_path / "pwned")
    p = str(tmp_path / "m.pkl")
    # Attacker holding the key writes an authenticated envelope around a hostile pickle.
    snap.write_state(p, smio.PURPOSE, smio.SCHEMA, CTX, smio.MAGIC + pickle.dumps(_Evil(marker), protocol=4), smio.MAX_BYTES)
    with pytest.raises(smio.ModelIntegrityError, match="forbidden_class"):
        smio.load_model(p)
    assert not os.path.exists(marker)


def test_legacy_joblib_file_is_never_unpickled_in_any_mode(monkeypatch, tmp_path):
    import joblib

    marker = str(tmp_path / "pwned")
    p = tmp_path / "trade_quality_filter.pkl"
    joblib.dump({"model": _Evil(marker)}, p)
    protect(monkeypatch, tmp_path)
    with pytest.raises(smio.ModelIntegrityError, match="unsigned_refused"):
        smio.load_model(str(p))
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.delenv(snap.KEY_ENV)
    with pytest.raises(smio.ModelIntegrityError, match="legacy_or_unknown_format"):
        smio.load_model(str(p))
    assert not os.path.exists(marker)


def test_model_replay_tamper_wrong_key_and_cross_account(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    data, _ = _fitted()
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    old = open(p, "rb").read()
    smio.save_model(data, p)
    open(p, "wb").write(old)
    with pytest.raises(smio.ModelIntegrityError, match="replay"):
        smio.load_model(p)
    smio.save_model(data, p)
    blob = open(p, "rb").read()
    open(p, "wb").write(blob[:-1] + bytes([blob[-1] ^ 1]))
    with pytest.raises(smio.ModelIntegrityError):
        smio.load_model(p)
    smio.save_model(data, p)
    with pytest.raises(smio.ModelIntegrityError, match="context_mismatch|anchor"):
        smio.load_model(p, context="account=other")
    monkeypatch.setenv(snap.KEY_ENV, "wrong-" + "F1g2H3i4" * 6)
    with pytest.raises(smio.ModelIntegrityError):
        smio.load_model(p)


def test_protected_mode_without_key_context_or_anchor_will_not_save(monkeypatch, tmp_path):
    data, _ = _fitted()
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    with pytest.raises(smio.ModelIntegrityError, match="context_required"):
        smio.save_model(data, str(tmp_path / "m.pkl"))
    monkeypatch.setenv(snap.CONTEXT_ENV, CTX)
    with pytest.raises(smio.ModelIntegrityError, match="key_required"):
        smio.save_model(data, str(tmp_path / "m.pkl"))
    monkeypatch.setenv(snap.KEY_ENV, K1)
    with pytest.raises(smio.ModelIntegrityError, match="anchor_required"):
        smio.save_model(data, str(tmp_path / "m.pkl"))
    assert [n for n in os.listdir(tmp_path) if n != "anchors"] == []


def test_non_allowlisted_model_type_is_not_persisted(tmp_path):
    with pytest.raises(smio.ModelIntegrityError):  # _Evil stands in for e.g. an XGBoost estimator
        smio.save_model({"model": _Evil(str(tmp_path / "x"))}, str(tmp_path / "m.pkl"))
    assert os.listdir(tmp_path) == ["anchors"]


def test_filter_refuses_hostile_file_and_has_no_joblib():
    import bot.ai_trade_quality_filter as f

    text = open(f.__file__, encoding="utf-8").read()
    for needle in ("joblib", "import pickle", "pickle.load"):
        assert needle not in text


def test_filter_does_not_load_hostile_legacy_file(tmp_path):
    import bot.ai_trade_quality_filter as f

    marker = str(tmp_path / "pwned")
    path = tmp_path / "m" / "trade_quality_filter.pkl"
    path.parent.mkdir()
    path.write_bytes(pickle.dumps(_Evil(marker)))
    flt = f.AITradeQualityFilter(model_path=str(path))
    assert not os.path.exists(marker) and flt.is_trained is False


# ------------------------------------------------------------------ migration tool
def _tool():
    spec = importlib.util.spec_from_file_location("seal_tool", os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "seal_learning_state.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _unsigned_state(d):
    m = MetaLearningOptimizer()
    m.best_performance_score = 0.42
    m.save_state(str(d / "meta_optimizer.json"))
    LiveRLFeedbackLoop(2).save_state(str(d / "live_rl.json"))


def test_migration_dry_run_changes_nothing_and_apply_needs_confirmation(monkeypatch, tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    _unsigned_state(d)
    before = {n: (d / n).read_bytes() for n in os.listdir(d)}
    lines = []
    tool = _tool()
    assert tool.run(str(d), False, False, False, CTX, lines.append) == 0
    assert any("dry run" in l for l in lines)
    assert tool.run(str(d), True, False, False, CTX, lines.append) == 2
    assert {n: (d / n).read_bytes() for n in os.listdir(d)} == before


def test_migration_apply_authenticates_backs_up_and_is_loadable(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    d = tmp_path / "state"
    d.mkdir()
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.delenv(snap.KEY_ENV)
    _unsigned_state(d)
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    marker = str(tmp_path / "pwned")
    (d / "meta_optimizer.pkl").write_bytes(pickle.dumps(_Evil(marker)))
    lines = []
    assert _tool().run(str(d), True, True, False, CTX, lines.append) == 0
    assert (d / "meta_optimizer.json").read_bytes().startswith(snap.MAGIC)
    assert (d / "meta_optimizer.json.unsigned.bak").exists()
    assert not os.path.exists(marker) and (d / "meta_optimizer.pkl").exists()
    o = MetaLearningOptimizer()
    assert o.load_state(str(d / "meta_optimizer.json")) and o.best_performance_score == 0.42
    assert LiveRLFeedbackLoop(2).load_state(str(d / "live_rl.json"))
    # idempotent: a second run leaves authenticated files alone
    assert _tool().run(str(d), True, True, False, CTX, lines.append) == 0
    assert any("already authenticated" in l for l in lines)


def test_migration_refuses_invalid_symlink_and_missing_requirements(monkeypatch, tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    (d / "meta_optimizer.json").write_text('{"schema_version": 1, "oops": 1}')
    real = tmp_path / "real.json"
    LiveRLFeedbackLoop(2).save_state(str(real))
    (d / "live_rl.json").symlink_to(real)
    protect(monkeypatch, tmp_path)
    lines = []
    assert _tool().run(str(d), True, True, False, CTX, lines.append) == 1
    assert (d / "meta_optimizer.json").read_text().startswith('{"schema_version": 1, "oops"')
    assert any("symbolic link" in l for l in lines)
    monkeypatch.delenv(snap.KEY_ENV)
    assert _tool().run(str(d), True, True, False, CTX, lambda *_: None) == 2
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.delenv(snap.ANCHOR_ENV)
    assert _tool().run(str(d), True, True, False, CTX, lambda *_: None) == 2
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "anchors"))
    monkeypatch.delenv(snap.CONTEXT_ENV)
    assert _tool().run(str(d), True, True, False, "", lambda *_: None) == 2


def test_resign_after_rotation_and_anchor_bootstrap(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    d = tmp_path / "state"
    d.mkdir()
    MetaLearningOptimizer().save_state(str(d / "meta_optimizer.json"))
    kid1 = json.loads((d / "meta_optimizer.json").read_bytes()[len(snap.MAGIC):].split(b"\n")[0])["kid"]
    K2 = "mdl-key2-" + "L1m2N3o4" * 6
    monkeypatch.setenv(snap.KEY_ENV, K2)
    monkeypatch.setenv(snap.PREV_KEY_ENV, K1)
    shutil.rmtree(tmp_path / "anchors")  # restored backup: no anchor, load refuses...
    (tmp_path / "anchors").mkdir()
    o = MetaLearningOptimizer()
    assert o.load_state(str(d / "meta_optimizer.json")) is False
    assert _tool().run(str(d), True, True, True, CTX, lambda *_: None) == 0  # ...operator re-seals and initialises the anchor
    kid2 = json.loads((d / "meta_optimizer.json").read_bytes()[len(snap.MAGIC):].split(b"\n")[0])["kid"]
    assert kid2 != kid1
    monkeypatch.delenv(snap.PREV_KEY_ENV)
    assert MetaLearningOptimizer().load_state(str(d / "meta_optimizer.json")) is True
