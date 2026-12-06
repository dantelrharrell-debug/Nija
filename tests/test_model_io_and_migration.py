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
    monkeypatch.setenv(snap.MODE_ENV, "standard")  # explicit migration mode; tests opt in to protected
    (tmp_path / "anchors").mkdir()
    monkeypatch.setattr(smio, "__doc__", smio.__doc__)
    yield tmp_path
    logging.disable(logging.NOTSET)


def protect(monkeypatch, tmp_path, ctx=CTX):
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.setenv(snap.CONTEXT_ENV, ctx)
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "anchors"))


def _fitted(n_features=5, trees=12, depth=3, seed=1):
    from sklearn.ensemble import GradientBoostingClassifier
    from sklearn.preprocessing import StandardScaler

    rs = np.random.RandomState(seed)
    X = rs.rand(200, n_features) * 10
    y = (X[:, 0] + X[:, 1] > 10).astype(int)
    sc = StandardScaler().fit(X)
    m = GradientBoostingClassifier(n_estimators=trees, max_depth=depth, random_state=0).fit(sc.transform(X), y)
    return {"model": m, "scaler": sc, "accuracy": 0.9, "training_samples": 200}, X


def _payload(**overrides):
    data, _ = _fitted()
    doc = json.loads(smio._freeze(data))
    doc.update(overrides)
    return json.dumps(doc).encode()


def _write(tmp_path, payload, ctx=CTX):
    p = str(tmp_path / "m.json")
    snap.write_state(p, smio.PURPOSE, smio.SCHEMA, ctx, payload, smio.MAX_BYTES)
    return p


def test_frozen_model_matches_scikit_learn_exactly(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    data, X = _fitted()
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    assert open(p, "rb").read().startswith(snap.MAGIC)
    back = smio.load_model(p)
    rs = np.random.RandomState(9)
    probes = [rs.rand(400, 5) * 12 - 1, X, np.round(X, 0)]  # includes values sitting on split thresholds
    for Z in probes:
        a = data["model"].predict_proba(data["scaler"].transform(Z))
        b = back["model"].predict_proba(back["scaler"].transform(Z))
        assert np.allclose(a, b, rtol=0, atol=1e-12)
        assert (data["model"].predict(data["scaler"].transform(Z)) == back["model"].predict(back["scaler"].transform(Z))).all()
    assert back["accuracy"] == 0.9 and back["training_samples"] == 200
    assert type(back["model"]).__module__ == "bot.safe_model_io"  # no scikit-learn object is ever rebuilt


def test_split_threshold_boundaries_match_scikit_learn_float32_semantics(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    data, X = _fitted(n_features=4, trees=20, depth=4, seed=3)
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    back = smio.load_model(p)["model"]
    base = np.random.RandomState(4).normal(size=4)
    probes = []
    for row in data["model"].estimators_:
        t = row[0].tree_
        for node in range(t.node_count):
            if t.children_left[node] != -1:
                for value in (t.threshold[node], np.nextafter(t.threshold[node], np.inf), np.nextafter(t.threshold[node], -np.inf),
                              float(np.float32(t.threshold[node]))):
                    x = base.copy()
                    x[t.feature[node]] = value
                    probes.append(x)
    probes = np.array(probes)
    assert len(probes) > 100
    assert np.allclose(data["model"].decision_function(probes), back.decision_function(probes), rtol=0, atol=1e-12)


def test_module_has_no_deserialiser_or_sklearn_import_on_the_load_path():
    import ast

    tree = ast.parse(open(smio.__file__, encoding="utf-8").read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "json", "math", "typing", "numpy", "bot"}, imported
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"pickle", "joblib", "marshal", "Unpickler", "find_class", "eval", "exec", "load_pickle", "dill"}


def test_hostile_pickle_even_inside_a_valid_envelope_is_never_executed(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    marker = str(tmp_path / "pwned")
    p = _write(tmp_path, pickle.dumps(_Evil(marker), protocol=4))
    with pytest.raises(smio.ModelIntegrityError, match="legacy_or_unknown_format"):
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


@pytest.mark.parametrize("mutate,expected", [
    (lambda d: d.update(format="other"), "malformed_model"),
    (lambda d: d.update(extra=1), "malformed_model"),
    (lambda d: d.update(n_features=10**9), "malformed_model"),
    (lambda d: d.update(learning_rate="0.1"), "malformed_model"),
    (lambda d: d["trees"][0].update(left=[1, 0] + d["trees"][0]["left"][2:]), "malformed_model"),   # back-edge (cycle)
    (lambda d: d["trees"][0].update(feature=[99] * len(d["trees"][0]["feature"])), "malformed_model"),
    (lambda d: d["trees"][0].update(value=d["trees"][0]["value"][:-1]), "malformed_model"),
    (lambda d: d["trees"][0].update(left=[-1] + d["trees"][0]["left"][1:]), "malformed_model"),
    (lambda d: d["scaler"].update(scale=[0.0] * len(d["scaler"]["scale"])), "malformed_model"),
    (lambda d: d.update(trees=[]), "malformed_model"),
    (lambda d: d["trees"][0].update(threshold=[True] + d["trees"][0]["threshold"][1:]), "malformed_model"),
])
def test_authenticated_but_malformed_model_is_refused_without_hanging(monkeypatch, tmp_path, mutate, expected):
    protect(monkeypatch, tmp_path)
    data, _ = _fitted()
    doc = json.loads(smio._freeze(data))
    mutate(doc)
    p = _write(tmp_path, json.dumps(doc).encode())
    with pytest.raises(smio.ModelIntegrityError, match=expected):
        smio.load_model(p)


@pytest.mark.parametrize("raw", [b'{"format":"x","format":"y"}', b'{"a": NaN}', b'{"a": Infinity}', b"[]", b"\xff\xfe", b"{" * 100000])
def test_non_strict_json_model_payloads_are_refused(monkeypatch, tmp_path, raw):
    protect(monkeypatch, tmp_path)
    with pytest.raises(smio.ModelIntegrityError):
        smio.load_model(_write(tmp_path, raw))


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
    open(p, "wb").write(blob[:-3] + b"0.5"[: 3] if blob[-3:] != b"0.5" else blob[:-3] + b"0.6")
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


def test_other_estimators_are_not_supported(tmp_path):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.preprocessing import StandardScaler

    FakeXGB = type("XGBRegressor", (), {"__module__": "xgboost.sklearn"})
    with pytest.raises(smio.ModelIntegrityError, match="unsupported_model_type"):
        smio.save_model({"model": FakeXGB(), "scaler": StandardScaler()}, str(tmp_path / "m.pkl"))
    rf = RandomForestClassifier(n_estimators=3).fit(np.random.rand(30, 3), np.arange(30) % 2)
    with pytest.raises(smio.ModelIntegrityError, match="unsupported_model_type"):
        smio.save_model({"model": rf, "scaler": StandardScaler()}, str(tmp_path / "m.pkl"))
    assert os.listdir(tmp_path) == ["anchors"]


def _fitted_xgb(n_features=6, seed=3, **params):
    xgb = pytest.importorskip("xgboost")
    from sklearn.preprocessing import StandardScaler

    rs = np.random.RandomState(seed)
    X = rs.normal(size=(400, n_features))
    y = ((X[:, 0] + X[:, 1] * X[:, 2] - 0.3 * X[:, 3]) > 0).astype(int)
    scaler = StandardScaler().fit(X)
    options = dict(n_estimators=100, max_depth=5, learning_rate=0.1, random_state=42, eval_metric="logloss")
    options.update(params)
    model = xgb.XGBClassifier(**options).fit(scaler.transform(X), y)
    return {"model": model, "scaler": scaler, "accuracy": 0.7, "training_samples": 400}, X


def test_xgboost_filter_model_roundtrip_matches_original(tmp_path):
    data, X = _fitted_xgb()
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    blob = open(p, "rb").read()
    assert b"xgboost" not in blob.lower() and b"\x80" not in blob[:2]
    loaded = smio.load_model(p)
    assert isinstance(loaded["model"], smio.FrozenXGBoost)
    probe = np.vstack([X, np.random.RandomState(9).normal(size=(500, X.shape[1])) * 3.0])
    probe[::11, 1] = np.nan
    scaled = loaded["scaler"].transform(probe)
    np.testing.assert_allclose(scaled, data["scaler"].transform(probe), rtol=0, atol=1e-12)
    np.testing.assert_allclose(loaded["model"].predict_proba(scaled), data["model"].predict_proba(scaled),
                               rtol=0, atol=1e-6)
    assert (loaded["model"].predict(scaled) == data["model"].predict(scaled)).all()


def test_xgboost_split_boundary_uses_strict_float32_less_than(tmp_path):
    data, _ = _fitted_xgb(n_estimators=5, max_depth=2)
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    frozen = smio.load_model(p)["model"]
    tree = frozen.trees[0]
    feature, threshold = int(tree["feature"][0]), np.float32(tree["threshold"][0])
    rows = np.zeros((3, frozen.n_features_in_))
    rows[:, feature] = [np.nextafter(threshold, np.float32(-np.inf)), threshold, np.nextafter(threshold, np.float32(np.inf))]
    np.testing.assert_allclose(frozen.decision_function(rows), data["model"].predict(rows, output_margin=True),
                               rtol=0, atol=1e-6)


def test_xgboost_unsupported_configurations_are_refused(tmp_path):
    p = str(tmp_path / "m.pkl")
    data, _ = _fitted_xgb(n_estimators=5, objective="binary:logitraw")
    with pytest.raises(smio.ModelIntegrityError, match="unsupported_xgboost_objective"):
        smio.save_model(data, p)
    data, _ = _fitted_xgb(n_estimators=5, booster="gblinear")
    with pytest.raises(smio.ModelIntegrityError, match="unsupported_xgboost_objective"):
        smio.save_model(data, p)
    assert os.listdir(tmp_path) == ["anchors"]


def test_unfaithful_frozen_xgboost_copy_is_never_persisted(monkeypatch, tmp_path):
    data, _ = _fitted_xgb(n_estimators=10)
    real = smio.FrozenXGBoost.decision_function
    monkeypatch.setattr(smio.FrozenXGBoost, "decision_function", lambda self, X: real(self, X) + 1e-4)
    with pytest.raises(smio.ModelIntegrityError, match="frozen_model_does_not_match_original"):
        smio.save_model(data, str(tmp_path / "m.pkl"))
    assert os.listdir(tmp_path) == ["anchors"]


def test_tampered_xgboost_document_is_refused(monkeypatch, tmp_path):
    data, _ = _fitted_xgb(n_estimators=5)
    p = str(tmp_path / "m.pkl")
    smio.save_model(data, p)
    doc = json.loads(snap.read_state(p, smio.PURPOSE, smio.SCHEMA, snap.default_context(), smio.MAX_BYTES).payload)
    for mutate in (lambda d: d["trees"][0]["default_left"].__setitem__(0, 1),
                   lambda d: d["trees"][0].__setitem__("value", [0.0]),
                   lambda d: d["trees"][0]["left"].__setitem__(0, 0),
                   lambda d: d["trees"][0]["feature"].__setitem__(0, 999),
                   lambda d: d.__setitem__("base_margin", "0")):
        bad = json.loads(json.dumps(doc))
        mutate(bad)
        with pytest.raises(ValueError):
            smio._build(bad)


def test_unfaithful_frozen_copy_is_never_persisted(monkeypatch, tmp_path):
    data, _ = _fitted()
    real = smio.FrozenGradientBoosting.decision_function
    monkeypatch.setattr(smio.FrozenGradientBoosting, "decision_function", lambda self, X: real(self, X) + 1e-6)
    with pytest.raises(smio.ModelIntegrityError, match="frozen_model_does_not_match_original"):
        smio.save_model(data, str(tmp_path / "m.pkl"))
    assert os.listdir(tmp_path) == ["anchors"]


def test_filter_roundtrip_uses_frozen_model_and_has_no_joblib(monkeypatch, tmp_path):
    import bot.ai_trade_quality_filter as f

    text = open(f.__file__, encoding="utf-8").read()
    for needle in ("joblib", "import pickle", "pickle.load"):
        assert needle not in text
    protect(monkeypatch, tmp_path)
    data, X = _fitted()
    path = tmp_path / "models" / "trade_quality_filter.pkl"
    a = f.AITradeQualityFilter(model_path=str(path))
    a.model, a.scaler, a.is_trained, a.model_accuracy = data["model"], data["scaler"], True, 0.9
    a.save_model()
    assert not path.parent.exists()  # Protected runtime must never install a model.
    # Stage synthetic authenticated bytes through the explicit offline codec.
    path.parent.mkdir()
    smio.save_model(data, str(path))
    sealed = path.read_bytes()
    assert sealed.startswith(snap.MAGIC)
    b = f.AITradeQualityFilter(model_path=str(path))
    b.save_model()
    assert path.read_bytes() == sealed
    assert b.is_trained is True
    Z = X[:20]
    assert np.allclose(a.model.predict_proba(a.scaler.transform(Z)), b.model.predict_proba(b.scaler.transform(Z)), atol=1e-12)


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


def test_unseal_exports_verified_plain_json_for_rollback_and_never_overwrites(monkeypatch, tmp_path):
    protect(monkeypatch, tmp_path)
    d = tmp_path / "state"
    d.mkdir()
    m = MetaLearningOptimizer()
    m.best_performance_score = 0.7
    m.save_state(str(d / "meta_optimizer.json"))
    LiveRLFeedbackLoop(2).save_state(str(d / "live_rl.json"))
    before = (d / "meta_optimizer.json").read_bytes()
    lines = []
    assert _tool().run(str(d), False, False, False, CTX, lines.append, unseal=True) == 0
    assert not (d / "meta_optimizer.json.unsealed").exists()  # dry run writes nothing
    assert _tool().run(str(d), True, True, False, CTX, lines.append, unseal=True) == 0
    plain = (d / "meta_optimizer.json.unsealed").read_bytes()
    assert not plain.startswith(snap.MAGIC) and json.loads(plain)["best_performance_score"] == 0.7
    assert (d / "meta_optimizer.json").read_bytes() == before
    assert oct((d / "meta_optimizer.json.unsealed").stat().st_mode & 0o777) == "0o600"
    # the exported file is what the pre-authentication (standard mode) loader reads
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    monkeypatch.delenv(snap.KEY_ENV)
    monkeypatch.delenv(snap.ANCHOR_ENV)  # the old loaders know nothing of anchors (rolled-back code)
    snap.reset_process_state_for_tests()
    o = MetaLearningOptimizer()
    assert o.load_state(str(d / "meta_optimizer.json.unsealed")) and o.best_performance_score == 0.7
    monkeypatch.setenv(snap.KEY_ENV, K1)
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "anchors"))
    assert _tool().run(str(d), True, True, False, CTX, lines.append, unseal=True) == 1  # refuses to overwrite
    # tampered sealed file: nothing is exported
    (d / "meta_optimizer.json.unsealed").unlink()
    (d / "meta_optimizer.json").write_bytes(before.replace(b"0.7", b"9.9"))
    assert _tool().run(str(d), True, True, False, CTX, lambda *_: None, unseal=True) == 1
    assert not (d / "meta_optimizer.json.unsealed").exists()
