"""Non-executable, authenticated persistence for the trade-quality model.

Replaces ``joblib.dump`` / ``joblib.load`` (pickle underneath: arbitrary code execution on load).
No pickle, joblib, marshal or other object deserialiser is used anywhere in this module:

* A fitted ``GradientBoostingClassifier`` (binary, log-loss) and ``StandardScaler`` are *frozen*
  into plain data (tree arrays, thresholds, leaf values, scaler mean/scale) stored as strict JSON.
* Loading parses that JSON with duplicate-key, NaN/Infinity, size and structure validation and
  rebuilds small numpy-only ``Frozen*`` classes. Nothing in the file can name a class or callable.
* Before a model is written, the frozen copy is compared with scikit-learn's own predictions on a
  probe set; anything that does not match to 1e-9 is refused, so a persisted model is faithful.
* The JSON is wrapped in ``bot.authenticated_snapshot`` (HMAC-SHA256 envelope bound to purpose,
  schema, account context, sequence and key id; replay-protected, atomic). Protected mode refuses
  unsigned, forged, replayed, wrong-key and legacy files.
* A fitted binary ``xgboost.XGBClassifier`` (gbtree, ``binary:logistic``, numeric splits) is frozen
  from the booster's own JSON model document into the same kind of plain tree arrays and rebuilt
  as numpy-only inference (float32 ``<`` splits, default direction for missing values). Before it is
  written, the frozen copy must match ``Booster.predict(output_margin=True)`` on a probe set.
  Every other estimator type is refused at save time and the filter stays untrained after a restart.

Legacy joblib/pickle files do not parse as this format, so they are refused without ever being
handed to a deserialiser. A key holder can still ship a *wrong but well-formed* model; the key must
be kept out of the model and state directories.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List

import numpy as np

from bot import authenticated_snapshot as snap

FORMAT = "nija-frozen-gb-v1"
XGB_FORMAT = "nija-frozen-xgb-v1"
PURPOSE = "trade_quality_model"
SCHEMA = 2
MAX_BYTES = 64 * 1024 * 1024
_MAX_FEATURES = 1000
_MAX_TREES = 5000
_MAX_NODES = 2_000_000
_PROBE_TOLERANCE = 1e-9
_XGB_PROBE_TOLERANCE = 1e-5


class ModelIntegrityError(Exception):
    """Model file is unsigned, forged, replayed, legacy-format, unsupported or malformed."""


class FrozenScaler:
    def __init__(self, mean: np.ndarray, scale: np.ndarray):
        self.mean_, self.scale_ = mean, scale

    def transform(self, X):
        X = np.asarray(X, dtype=np.float64)
        if X.ndim != 2 or X.shape[1] != self.mean_.shape[0]:
            raise ValueError("feature_count_mismatch")
        return (X - self.mean_) / self.scale_


class FrozenGradientBoosting:
    """Binary log-loss gradient boosting inference with no scikit-learn dependency."""

    classes_ = np.array([0, 1])

    def __init__(self, n_features: int, init_raw: float, learning_rate: float, trees: List[Dict[str, np.ndarray]]):
        self.n_features_in_, self.init_raw, self.learning_rate, self.trees = n_features, init_raw, learning_rate, trees

    def decision_function(self, X) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        if X.ndim != 2 or X.shape[1] != self.n_features_in_:
            raise ValueError("feature_count_mismatch")
        x32 = X.astype(np.float32)  # scikit-learn trees compare float32 inputs with float64 thresholds
        rows = np.arange(x32.shape[0])
        raw = np.full(x32.shape[0], self.init_raw, dtype=np.float64)
        for tree in self.trees:
            node = np.zeros(x32.shape[0], dtype=np.int64)
            active = tree["left"][node] != -1
            while active.any():
                idx = node[active]
                go_left = x32[rows[active], tree["feature"][idx]] <= tree["threshold"][idx]
                node[active] = np.where(go_left, tree["left"][idx], tree["right"][idx])
                active = tree["left"][node] != -1
            raw += self.learning_rate * tree["value"][node]
        return raw

    def predict_proba(self, X) -> np.ndarray:
        p1 = 1.0 / (1.0 + np.exp(-np.clip(self.decision_function(X), -700.0, 700.0)))
        return np.column_stack([1.0 - p1, p1])

    def predict(self, X) -> np.ndarray:
        return (self.predict_proba(X)[:, 1] > 0.5).astype(int)


class FrozenXGBoost:
    """Binary ``binary:logistic`` gbtree inference matching XGBoost's float32 split semantics."""

    classes_ = np.array([0, 1])

    def __init__(self, n_features: int, base_margin: float, trees: List[Dict[str, np.ndarray]]):
        self.n_features_in_, self.base_margin, self.trees = n_features, base_margin, trees

    def decision_function(self, X) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        if X.ndim != 2 or X.shape[1] != self.n_features_in_:
            raise ValueError("feature_count_mismatch")
        x32 = X.astype(np.float32)
        rows = np.arange(x32.shape[0])
        raw = np.full(x32.shape[0], self.base_margin, dtype=np.float32)
        for tree in self.trees:
            node = np.zeros(x32.shape[0], dtype=np.int64)
            active = tree["left"][node] != -1
            while active.any():
                idx = node[active]
                value = x32[rows[active], tree["feature"][idx]]
                go_left = np.where(np.isnan(value), tree["default_left"][idx], value < tree["threshold"][idx])
                node[active] = np.where(go_left, tree["left"][idx], tree["right"][idx])
                active = tree["left"][node] != -1
            raw = (raw + tree["threshold"][node]).astype(np.float32)
        return raw.astype(np.float64)

    def predict_proba(self, X) -> np.ndarray:
        p1 = 1.0 / (1.0 + np.exp(-np.clip(self.decision_function(X), -700.0, 700.0)))
        return np.column_stack([1.0 - p1, p1])

    def predict(self, X) -> np.ndarray:
        return (self.predict_proba(X)[:, 1] > 0.5).astype(int)


# ----------------------------------------------------------------------------- freezing
def _floats(values) -> List[float]:
    out = [float(v) for v in values]
    if not all(math.isfinite(v) for v in out):
        raise ModelIntegrityError("non_finite_model_value")
    return out


def _freeze(model_data: Any) -> bytes:
    if not isinstance(model_data, dict) or "model" not in model_data or "scaler" not in model_data:
        raise ModelIntegrityError("unsupported_model_container")
    model, scaler = model_data["model"], model_data["scaler"]
    kind = f"{type(model).__module__}.{type(model).__qualname__}"
    if kind not in ("sklearn.ensemble._gb.GradientBoostingClassifier", "xgboost.sklearn.XGBClassifier"):
        raise ModelIntegrityError(f"unsupported_model_type:{kind}")
    if f"{type(scaler).__module__}.{type(scaler).__qualname__}" != "sklearn.preprocessing._data.StandardScaler":
        raise ModelIntegrityError("unsupported_scaler_type")
    if not (scaler.with_mean and scaler.with_std):
        raise ModelIntegrityError("unsupported_scaler_options")
    if kind == "xgboost.sklearn.XGBClassifier":
        return _freeze_xgboost(model_data, model, scaler)
    if list(model.classes_) != [0, 1] or model.estimators_.shape[1] != 1 or getattr(model, "loss", "log_loss") != "log_loss":
        raise ModelIntegrityError("unsupported_model_shape")
    if model.init is not None:
        raise ModelIntegrityError("unsupported_custom_init")
    prior = float(model.init_.class_prior_[1])
    if not 0.0 < prior < 1.0:
        raise ModelIntegrityError("unsupported_degenerate_prior")
    n_features = int(model.n_features_in_)
    trees = []
    for row in model.estimators_:
        t = row[0].tree_
        trees.append({"left": [int(v) for v in t.children_left], "right": [int(v) for v in t.children_right],
                      "feature": [int(v) for v in t.feature], "threshold": _floats(t.threshold),
                      "value": _floats(t.value[:, 0, 0])})
    doc = {"format": FORMAT, "n_features": n_features, "learning_rate": float(model.learning_rate),
           "init_raw": math.log(prior / (1.0 - prior)),
           "scaler": {"mean": _floats(scaler.mean_), "scale": _floats(scaler.scale_)},
           "trees": trees, "accuracy": float(model_data.get("accuracy", 0.0)),
           "training_samples": int(model_data.get("training_samples", 0))}
    payload = json.dumps(doc, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ModelIntegrityError("model_too_large")
    frozen = _build(doc)
    probe = np.random.RandomState(20261205).normal(size=(256, n_features)) * 2.0
    raw = model.decision_function(probe)
    if not np.allclose(frozen["model"].decision_function(probe), raw, rtol=0, atol=_PROBE_TOLERANCE):
        raise ModelIntegrityError("frozen_model_does_not_match_original")
    return payload


def _xgb_param(doc: dict, *path: str) -> Any:
    for key in path:
        if not isinstance(doc, dict) or key not in doc:
            raise ModelIntegrityError("unsupported_xgboost_document")
        doc = doc[key]
    return doc


def _freeze_xgboost(model_data: dict, model: Any, scaler: Any) -> bytes:
    if list(getattr(model, "classes_", [])) != [0, 1]:
        raise ModelIntegrityError("unsupported_model_shape")
    booster = model.get_booster()
    try:
        source = json.loads(bytes(booster.save_raw("json")).decode("utf-8"),
                            object_pairs_hook=_unique, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ModelIntegrityError("unsupported_xgboost_document")
    learner = _xgb_param(source, "learner")
    params = _xgb_param(learner, "learner_model_param")
    if (_xgb_param(learner, "objective", "name") != "binary:logistic"
            or _xgb_param(learner, "gradient_booster", "name") != "gbtree"
            or params.get("num_class") != "0" or params.get("num_target", "1") != "1"):
        raise ModelIntegrityError("unsupported_xgboost_objective")
    if booster.attr("best_iteration") is not None:
        raise ModelIntegrityError("unsupported_xgboost_early_stopping")
    n_features = int(params["num_feature"])
    if n_features != int(model.n_features_in_):
        raise ModelIntegrityError("unsupported_model_shape")
    base_score = float(params["base_score"])
    if not 0.0 < base_score < 1.0:
        raise ModelIntegrityError("unsupported_degenerate_prior")
    gbmodel = _xgb_param(learner, "gradient_booster", "model")
    source_trees = _xgb_param(gbmodel, "trees")
    if not isinstance(source_trees, list) or any(v != 0 for v in _xgb_param(gbmodel, "tree_info")):
        raise ModelIntegrityError("unsupported_xgboost_trees")
    trees = []
    for t in source_trees:
        tp = _xgb_param(t, "tree_param")
        if tp.get("num_deleted") != "0" or tp.get("size_leaf_vector", "1") not in ("0", "1"):
            raise ModelIntegrityError("unsupported_xgboost_trees")
        if any(v != 0 for v in t.get("split_type", [])) or t.get("categories"):
            raise ModelIntegrityError("unsupported_xgboost_categorical")
        trees.append({"left": [int(v) for v in t["left_children"]], "right": [int(v) for v in t["right_children"]],
                      "feature": [int(v) for v in t["split_indices"]], "threshold": _floats(t["split_conditions"]),
                      "default_left": [bool(v) for v in t["default_left"]]})
    doc = {"format": XGB_FORMAT, "n_features": n_features,
           "base_margin": float(np.float32(math.log(base_score / (1.0 - base_score)))),
           "scaler": {"mean": _floats(scaler.mean_), "scale": _floats(scaler.scale_)},
           "trees": trees, "accuracy": float(model_data.get("accuracy", 0.0)),
           "training_samples": int(model_data.get("training_samples", 0))}
    payload = json.dumps(doc, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ModelIntegrityError("model_too_large")
    frozen = _build(doc)
    probe = np.random.RandomState(20261205).normal(size=(256, n_features)) * 2.0
    probe[::17, ::3] = np.nan
    raw = np.asarray(model.predict(probe, output_margin=True), dtype=np.float64)
    if not np.allclose(frozen["model"].decision_function(probe), raw, rtol=0, atol=_XGB_PROBE_TOLERANCE):
        raise ModelIntegrityError("frozen_model_does_not_match_original")
    return payload


# ----------------------------------------------------------------------------- strict loading
def _unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate_field")
        out[k] = v
    return out


def _reject_constant(_name):
    raise ValueError("non_finite_number")


def _array(values, dtype, limit, name):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError(name)
    if dtype is float:
        if not all(type(v) in (int, float) and math.isfinite(v) for v in values):
            raise ValueError(name)
    elif not all(type(v) is int for v in values):
        raise ValueError(name)
    return np.array(values, dtype=np.float64 if dtype is float else np.int64)


def _build(doc: dict) -> Dict[str, Any]:
    xgb_format = doc.get("format") == XGB_FORMAT
    tree_keys = {"left", "right", "feature", "threshold"} | ({"default_left"} if xgb_format else {"value"})
    if xgb_format:
        if set(doc) != {"format", "n_features", "base_margin", "scaler", "trees", "accuracy", "training_samples"}:
            raise ValueError("fields")
    elif set(doc) != {"format", "n_features", "learning_rate", "init_raw", "scaler", "trees", "accuracy", "training_samples"}:
        raise ValueError("fields")
    if doc["format"] not in (FORMAT, XGB_FORMAT):
        raise ValueError("format")
    n = doc["n_features"]
    if type(n) is not int or not 1 <= n <= _MAX_FEATURES:
        raise ValueError("n_features")
    for name in (("base_margin", "accuracy") if xgb_format else ("learning_rate", "init_raw", "accuracy")):
        if type(doc[name]) not in (int, float) or not math.isfinite(doc[name]):
            raise ValueError(name)
    if type(doc["training_samples"]) is not int or doc["training_samples"] < 0:
        raise ValueError("training_samples")
    sc = doc["scaler"]
    if not isinstance(sc, dict) or set(sc) != {"mean", "scale"}:
        raise ValueError("scaler")
    mean, scale = _array(sc["mean"], float, n, "mean"), _array(sc["scale"], float, n, "scale")
    if mean.shape != (n,) or scale.shape != (n,) or (scale == 0).any():
        raise ValueError("scaler_shape")
    if not isinstance(doc["trees"], list) or not 1 <= len(doc["trees"]) <= _MAX_TREES:
        raise ValueError("trees")
    total, trees = 0, []
    for item in doc["trees"]:
        if not isinstance(item, dict) or set(item) != tree_keys:
            raise ValueError("tree_fields")
        left, right = _array(item["left"], int, _MAX_NODES, "left"), _array(item["right"], int, _MAX_NODES, "right")
        feature = _array(item["feature"], int, _MAX_NODES, "feature")
        threshold = _array(item["threshold"], float, _MAX_NODES, "threshold")
        if xgb_format:
            flags = item["default_left"]
            if not isinstance(flags, list) or len(flags) > _MAX_NODES or not all(type(v) is bool for v in flags):
                raise ValueError("default_left")
            value = np.array(flags, dtype=bool)
            threshold = threshold.astype(np.float32)
        else:
            value = _array(item["value"], float, _MAX_NODES, "value")
        size = left.shape[0]
        total += size
        if size < 1 or total > _MAX_NODES or not (right.shape == feature.shape == threshold.shape == value.shape == left.shape):
            raise ValueError("tree_shape")
        index = np.arange(size)
        leaf = left == -1
        if not np.array_equal(leaf, right == -1):
            raise ValueError("tree_leaf")
        inner = ~leaf
        # children must come strictly after their parent: guarantees traversal terminates
        if inner.any() and not (
            ((left[inner] > index[inner]) & (left[inner] < size) & (right[inner] > index[inner]) & (right[inner] < size)).all()
            and ((feature[inner] >= 0) & (feature[inner] < n)).all()
        ):
            raise ValueError("tree_links")
        feature = np.where(leaf, 0, feature)
        tree = {"left": left, "right": right, "feature": feature, "threshold": threshold}
        tree["default_left" if xgb_format else "value"] = value
        trees.append(tree)
    model = (FrozenXGBoost(n, float(np.float32(doc["base_margin"])), trees) if xgb_format
             else FrozenGradientBoosting(n, float(doc["init_raw"]), float(doc["learning_rate"]), trees))
    return {"model": model,
            "scaler": FrozenScaler(mean, scale), "accuracy": float(doc["accuracy"]),
            "training_samples": doc["training_samples"]}


def save_model(obj: Any, path: str, context: str = "") -> None:
    """Freeze, verify against the original, and persist atomically (authenticated per mode)."""
    payload = _freeze(obj)
    try:
        snap.write_state(path, PURPOSE, SCHEMA, context or snap.default_context(), payload, MAX_BYTES)
    except snap.SnapshotError as exc:
        raise ModelIntegrityError(f"integrity:{exc.reason}")


def load_model(path: str, context: str = "") -> Dict[str, Any]:
    """Return {'model','scaler','accuracy','training_samples'}; never executes file content."""
    try:
        loaded = snap.read_state(path, PURPOSE, SCHEMA, context or snap.default_context(), MAX_BYTES)
    except snap.SnapshotError as exc:
        raise ModelIntegrityError(f"integrity:{exc.reason}")
    try:
        doc = json.loads(loaded.payload.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ModelIntegrityError("legacy_or_unknown_format")
    if not isinstance(doc, dict):
        raise ModelIntegrityError("legacy_or_unknown_format")
    try:
        return _build(doc)
    except (ValueError, TypeError, KeyError, OverflowError, MemoryError):
        raise ModelIntegrityError("malformed_model")
