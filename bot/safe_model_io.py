"""Authenticated, allowlisted persistence for the trade-quality sklearn model.

Replaces ``joblib.dump`` / ``joblib.load`` (pickle underneath, arbitrary code execution
on load). Controls, in order, on load:

1. ``bot.authenticated_snapshot`` returns the model bytes only if the single-file HMAC envelope
   verifies (purpose, schema, account context, sequence, key id, digest); the SAME bytes are
   then unpickled, so a file swapped after verification is never loaded. Protected mode refuses
   unsigned, forged, replayed, wrong-key and legacy files and requires key + anchor + context.
2. A fixed magic header must be present. Legacy joblib files do not have it and are
   therefore never handed to any unpickler.
3. The payload is unpickled with a restricted ``Unpickler`` that resolves only the exact
   classes below (the fitted GradientBoosting / RandomForest / StandardScaler objects and
   the numpy helpers they need). Anything else raises ``ModelIntegrityError``.

Honest limit: a sealed file is trusted as much as the signing key. Allowlisting prevents
arbitrary-callable gadgets, but sklearn objects are still pickled estimator state; a key
holder can ship a poisoned model. Keep the key out of the state/model directory.
"""

from __future__ import annotations

import io
import pickle
from typing import Any, FrozenSet, Tuple

from bot import authenticated_snapshot as snap

MAGIC = b"NIJAMODEL1\n"
PURPOSE = "trade_quality_model"
SCHEMA = 1
MAX_BYTES = 256 * 1024 * 1024


class ModelIntegrityError(Exception):
    """Model file is unsigned, forged, replayed, legacy-format or references a forbidden class."""


ALLOWED: FrozenSet[Tuple[str, str]] = frozenset({
    ("datetime", "datetime"),
    ("numpy", "dtype"),
    ("numpy", "ndarray"),
    ("numpy.core.multiarray", "_reconstruct"),
    ("numpy.core.multiarray", "scalar"),
    ("numpy._core.multiarray", "_reconstruct"),
    ("numpy._core.multiarray", "scalar"),
    ("numpy.random._mt19937", "MT19937"),
    ("numpy.random._pickle", "__bit_generator_ctor"),
    ("numpy.random._pickle", "__randomstate_ctor"),
    ("sklearn._loss._loss", "CyHalfBinomialLoss"),
    ("sklearn._loss.link", "Interval"),
    ("sklearn._loss.link", "LogitLink"),
    ("sklearn._loss.loss", "HalfBinomialLoss"),
    ("sklearn.dummy", "DummyClassifier"),
    ("sklearn.ensemble._forest", "RandomForestClassifier"),
    ("sklearn.ensemble._gb", "GradientBoostingClassifier"),
    ("sklearn.preprocessing._data", "StandardScaler"),
    ("sklearn.tree._classes", "DecisionTreeClassifier"),
    ("sklearn.tree._classes", "DecisionTreeRegressor"),
    ("sklearn.tree._tree", "Tree"),
})


class _Restricted(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in ALLOWED:
            raise ModelIntegrityError(f"forbidden_class:{module}.{name}")
        return super().find_class(module, name)


def save_model(obj: Any, path: str, context: str = "") -> None:
    """Persist atomically as an authenticated envelope (unsigned only in standard mode without a key)."""
    blob = MAGIC + pickle.dumps(obj, protocol=4)
    if len(blob) > MAX_BYTES:
        raise ModelIntegrityError("model_too_large")
    # Refuse to persist anything this loader would later refuse (e.g. an XGBoost model),
    # so a saved file is always loadable and never silently useless.
    try:
        _Restricted(io.BytesIO(blob[len(MAGIC):])).load()
    except ModelIntegrityError as exc:
        raise ModelIntegrityError(f"model type is not persistable: {exc}")
    try:
        snap.write_state(path, PURPOSE, SCHEMA, context or snap.default_context(), blob, MAX_BYTES)
    except snap.SnapshotError as exc:
        raise ModelIntegrityError(f"integrity:{exc.reason}")


def load_model(path: str, context: str = "") -> Any:
    """Return the model object or raise ModelIntegrityError; never executes arbitrary code."""
    try:
        loaded = snap.read_state(path, PURPOSE, SCHEMA, context or snap.default_context(), MAX_BYTES)
    except snap.SnapshotError as exc:
        raise ModelIntegrityError(f"integrity:{exc.reason}")
    blob = loaded.payload
    if not blob.startswith(MAGIC):
        raise ModelIntegrityError("legacy_or_unknown_format")
    return _Restricted(io.BytesIO(blob[len(MAGIC):])).load()
