"""XGBoost 2.0.3 compatibility certification for the non-executable frozen filter model.

Every check runs against the real pinned ``xgboost`` package. Unsupported configurations must be refused
before anything is written, so the trade-quality filter can never run a model that differs from the trained one.
"""

from __future__ import annotations

import json
import logging
import os
import warnings

import numpy as np
import pytest

from bot import authenticated_snapshot as snap
from bot import safe_model_io as smio

xgb = pytest.importorskip("xgboost")

KEY = "xgb-compat-" + "Q1w2E3r4" * 6
CTX = "account=kraken-platform"
ATOL = 1e-5


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    for n in (snap.MODE_ENV, snap.KEY_ENV, snap.KEY_FILE_ENV, snap.PREV_KEY_ENV, snap.PREV_KEY_FILE_ENV,
              snap.ANCHOR_ENV, snap.CONTEXT_ENV, *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(n, raising=False)
    snap.reset_process_state_for_tests()
    (tmp_path / "anchors").mkdir()
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.CONTEXT_ENV, CTX)
    monkeypatch.setenv(snap.ANCHOR_ENV, str(tmp_path / "anchors"))
    yield tmp_path
    logging.disable(logging.NOTSET)


def _data(n_features=6, seed=3, rows=600):
    rs = np.random.RandomState(seed)
    X = rs.normal(size=(rows, n_features))
    y = ((X[:, 0] + X[:, 1] * X[:, 2] - 0.3 * X[:, 3]) > 0).astype(int)
    return X, y


def _fit(n_features=6, seed=3, **params):
    from sklearn.preprocessing import StandardScaler

    X, y = _data(n_features, seed)
    scaler = StandardScaler().fit(X)
    options = dict(n_estimators=60, max_depth=5, learning_rate=0.1, random_state=42, eval_metric="logloss")
    options.update(params)
    model = xgb.XGBClassifier(**options).fit(scaler.transform(X), y)
    return {"model": model, "scaler": scaler, "accuracy": 0.7, "training_samples": len(X)}, X


def _roundtrip(tmp_path, data):
    path = str(tmp_path / "filter.json")
    smio.save_model(data, path)
    snap.reset_process_state_for_tests()
    loaded = smio.load_model(path)
    assert isinstance(loaded["model"], smio.FrozenXGBoost)
    return loaded["model"], path


def _probe(n_features, rows=5000, seed=11):
    rs = np.random.RandomState(seed)
    probe = rs.normal(size=(rows, n_features)) * 3.0
    probe[::7, 0] = np.nan
    probe[::13, :] = np.nan
    probe[5::19, -1] = 0.0
    return probe


def _assert_equivalent(frozen, model, X):
    margin = np.asarray(model.predict(X, output_margin=True), dtype=np.float64)
    np.testing.assert_allclose(frozen.decision_function(X), margin, rtol=0, atol=ATOL)
    np.testing.assert_allclose(frozen.predict_proba(X), model.predict_proba(X), rtol=0, atol=ATOL)
    assert (frozen.predict(X) == model.predict(X)).all()


@pytest.mark.parametrize("params", [
    {},
    {"max_depth": 8, "n_estimators": 150},
    {"base_score": 0.2},
    {"base_score": 0.85, "scale_pos_weight": 3.0},
    {"reg_lambda": 5.0, "reg_alpha": 0.5, "gamma": 0.3, "min_child_weight": 4},
    {"subsample": 0.7, "colsample_bytree": 0.6, "colsample_bylevel": 0.8},
    {"tree_method": "exact"},
    {"tree_method": "approx"},
    {"grow_policy": "lossguide", "max_leaves": 12, "max_depth": 0},
    {"max_bin": 16},
])
def test_numerical_equivalence_across_supported_gbtree_settings(tmp_path, params):
    data, X = _fit(**params)
    frozen, _ = _roundtrip(tmp_path, data)
    _assert_equivalent(frozen, data["model"], np.vstack([data["scaler"].transform(X), _probe(X.shape[1])]))


@pytest.mark.parametrize("parallel", [2, 4])
def test_parallel_trees_match_xgboost(tmp_path, parallel):
    data, X = _fit(num_parallel_tree=parallel, subsample=0.8, colsample_bynode=0.7, n_estimators=25)
    frozen, _ = _roundtrip(tmp_path, data)
    assert len(frozen.trees) == 25 * parallel
    _assert_equivalent(frozen, data["model"], np.vstack([data["scaler"].transform(X), _probe(X.shape[1])]))


def test_random_forest_mode_matches_xgboost(tmp_path):
    data, X = _fit(n_estimators=1, num_parallel_tree=30, learning_rate=1.0, subsample=0.8, colsample_bynode=0.8)
    frozen, _ = _roundtrip(tmp_path, data)
    _assert_equivalent(frozen, data["model"], _probe(X.shape[1]))


def test_every_split_threshold_boundary_matches_xgboost(tmp_path):
    data, X = _fit(n_estimators=30, max_depth=4)
    frozen, _ = _roundtrip(tmp_path, data)
    rs = np.random.RandomState(5)
    rows = []
    for tree in frozen.trees:
        for node in np.flatnonzero(tree["left"] != -1):
            feature, threshold = int(tree["feature"][node]), np.float32(tree["threshold"][node])
            base = rs.normal(size=X.shape[1])
            for value in (np.nextafter(threshold, np.float32(-np.inf)), threshold,
                          np.nextafter(threshold, np.float32(np.inf)), np.nan):
                row = base.copy()
                row[feature] = value
                rows.append(row)
    rows = np.asarray(rows)
    assert len(rows) > 400
    _assert_equivalent(frozen, data["model"], rows)


def test_float64_inputs_round_to_float32_like_xgboost(tmp_path):
    data, X = _fit(n_estimators=20, max_depth=3)
    frozen, _ = _roundtrip(tmp_path, data)
    tree = frozen.trees[0]
    feature, threshold = int(tree["feature"][0]), float(np.float32(tree["threshold"][0]))
    rows = np.zeros((4, X.shape[1]))
    rows[:, feature] = [threshold - 1e-12, threshold + 1e-12, np.nextafter(threshold, -np.inf),
                        np.nextafter(threshold, np.inf)]
    _assert_equivalent(frozen, data["model"], rows)


def test_extreme_finite_values_match_xgboost(tmp_path):
    data, X = _fit(n_estimators=20)
    frozen, _ = _roundtrip(tmp_path, data)
    rows = np.array([[v] * X.shape[1] for v in (-1e30, -3.4e38, 3.4e38, 1e30, -1e-30, 1e-30, 0.0, -0.0)])
    _assert_equivalent(frozen, data["model"], rows)


def test_large_batch_predictions_are_identical(tmp_path):
    data, X = _fit(n_estimators=100)
    frozen, _ = _roundtrip(tmp_path, data)
    _assert_equivalent(frozen, data["model"], _probe(X.shape[1], rows=50000, seed=21))


def test_feature_count_mismatch_is_refused(tmp_path):
    data, X = _fit(n_estimators=5)
    frozen, _ = _roundtrip(tmp_path, data)
    with pytest.raises(ValueError, match="feature_count_mismatch"):
        frozen.decision_function(np.zeros((2, X.shape[1] + 1)))


def test_authenticated_persistence_rejects_tamper_wrong_key_and_context(tmp_path, monkeypatch):
    data, X = _fit(n_estimators=10)
    _, path = _roundtrip(tmp_path, data)
    raw = open(path, "rb").read()
    assert b"pickle" not in raw.lower() and b"xgboost" not in raw.lower()

    flipped = bytearray(raw)
    idx = raw.index(b"threshold")
    flipped[idx + 20] = ord("7") if flipped[idx + 20] != ord("7") else ord("8")
    with open(path, "wb") as fh:
        fh.write(bytes(flipped))
    snap.reset_process_state_for_tests()
    with pytest.raises(Exception):
        smio.load_model(path)

    with open(path, "wb") as fh:
        fh.write(raw)
    monkeypatch.setenv(snap.KEY_ENV, "other-" + "Z9y8X7w6" * 6)
    snap.reset_process_state_for_tests()
    with pytest.raises(Exception):
        smio.load_model(path)

    monkeypatch.setenv(snap.KEY_ENV, KEY)
    monkeypatch.setenv(snap.CONTEXT_ENV, "account=customer-a")
    snap.reset_process_state_for_tests()
    with pytest.raises(Exception):
        smio.load_model(path)


def test_replaced_older_model_is_refused_after_restart(tmp_path):
    first, _ = _fit(n_estimators=5, seed=3)
    second, _ = _fit(n_estimators=6, seed=4)
    path = str(tmp_path / "filter.json")
    smio.save_model(first, path)
    old = open(path, "rb").read()
    smio.save_model(second, path)
    with open(path, "wb") as fh:
        fh.write(old)
    snap.reset_process_state_for_tests()
    with pytest.raises(Exception):
        smio.load_model(path)


def _refused(tmp_path, data, reason):
    path = str(tmp_path / "filter.json")
    with pytest.raises(smio.ModelIntegrityError, match=reason):
        smio.save_model(data, path)
    assert sorted(os.listdir(tmp_path)) == ["anchors"]


@pytest.mark.parametrize("params,reason", [
    ({"objective": "binary:logitraw"}, "unsupported_xgboost_objective"),
    ({"objective": "binary:hinge"}, "unsupported_xgboost_objective"),
    ({"booster": "gblinear"}, "unsupported_xgboost_objective"),
    ({"booster": "dart", "rate_drop": 0.1}, "unsupported_xgboost_objective"),
])
def test_unsupported_objectives_and_boosters_are_refused(tmp_path, params, reason):
    data, _ = _fit(n_estimators=5, **params)
    _refused(tmp_path, data, reason)


def test_multiclass_model_is_refused(tmp_path):
    from sklearn.preprocessing import StandardScaler

    X, _ = _data()
    y = (np.digitize(X[:, 0], [-0.5, 0.5])).astype(int)
    scaler = StandardScaler().fit(X)
    model = xgb.XGBClassifier(n_estimators=5, max_depth=3).fit(scaler.transform(X), y)
    _refused(tmp_path, {"model": model, "scaler": scaler}, "unsupported_model_shape")


def test_early_stopped_model_is_refused(tmp_path):
    from sklearn.preprocessing import StandardScaler

    X, y = _data()
    scaler = StandardScaler().fit(X)
    Xs = scaler.transform(X)
    model = xgb.XGBClassifier(n_estimators=50, max_depth=3, early_stopping_rounds=3, eval_metric="logloss")
    model.fit(Xs[:400], y[:400], eval_set=[(Xs[400:], y[400:])], verbose=False)
    _refused(tmp_path, {"model": model, "scaler": scaler}, "unsupported_xgboost_early_stopping")


def test_categorical_model_is_refused(tmp_path):
    pd = pytest.importorskip("pandas")
    from sklearn.preprocessing import StandardScaler

    X, y = _data(n_features=4)
    frame = pd.DataFrame(X, columns=["a", "b", "c", "d"])
    frame["d"] = pd.Categorical(np.where(X[:, 3] > 0, "hi", "lo"))
    model = xgb.XGBClassifier(n_estimators=5, max_depth=3, tree_method="hist", enable_categorical=True)
    model.fit(frame, y)
    scaler = StandardScaler().fit(X)
    with pytest.raises(smio.ModelIntegrityError):
        smio.save_model({"model": model, "scaler": scaler}, str(tmp_path / "filter.json"))
    assert sorted(os.listdir(tmp_path)) == ["anchors"]


def test_malformed_frozen_documents_are_refused(tmp_path):
    data, _ = _fit(n_estimators=4, max_depth=3)
    doc = json.loads(smio._freeze(data))
    mutations = [
        lambda d: d.__setitem__("format", "nija-frozen-xgb-v2"),
        lambda d: d.__setitem__("n_features", 0),
        lambda d: d["trees"][0]["threshold"].__setitem__(0, float("nan")),
        lambda d: d["trees"][0]["right"].__setitem__(0, len(d["trees"][0]["right"]) + 5),
        lambda d: d["trees"][0].__setitem__("left", d["trees"][0]["left"][:-1]),
        lambda d: d.__setitem__("trees", []),
        lambda d: d["scaler"].__setitem__("scale", [0.0] * len(d["scaler"]["scale"])),
    ]
    for mutate in mutations:
        bad = json.loads(json.dumps(doc))
        try:
            mutate(bad)
        except ValueError:
            continue
        with pytest.raises((ValueError, TypeError, KeyError)):
            smio._build(bad)
