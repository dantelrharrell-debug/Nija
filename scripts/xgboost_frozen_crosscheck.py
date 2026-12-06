#!/usr/bin/env python3
"""Cross-environment check of one sealed frozen XGBoost 2.0.3 filter model (no broker access, no orders).

``seal``    (pinned Debian Python 3.11 stack): train a deterministic model, persist it through the production
            ``bot.safe_model_io.save_model`` path (authenticated snapshot + Redis high-water mark), and record the
            real ``xgboost`` margins/probabilities and the frozen evaluator's output on a fixed fixture.
``verify``  (another image, fresh process): load the same sealed file through ``load_model`` and compare.
``rollback``(fresh process): seal a newer version, restore the older file and require the load to be refused.

Output is JSON with sequences, booleans, hashes and error categories only; no key or URL is printed.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import shutil
import sys
import sysconfig
from pathlib import Path

executable_root = Path(sys.executable).parent.parent
library_paths = sysconfig.get_paths()
if (executable_root / "pyvenv.cfg").is_file():
    library_paths = sysconfig.get_paths(vars={"base": str(executable_root), "platbase": str(executable_root)})
for extra in (library_paths["purelib"], library_paths["platlib"], "/app",
              str(Path(__file__).resolve().parents[1])):
    if extra not in sys.path:
        sys.path.append(extra)

import numpy as np  # noqa: E402

ATOL = 1e-5


def _fixture() -> np.ndarray:
    rs = np.random.RandomState(20261206)
    X = rs.normal(size=(4000, 6)) * 3.0
    X[::7, 0] = np.nan
    X[::13, :] = np.nan
    X[5::19, -1] = 0.0
    X[3::23, 2] = 1e30
    X[4::29, 3] = -1e30
    return X


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def seal(directory: Path) -> dict:
    """Train, seal through the production path, and write the reference outputs."""
    import xgboost as xgb
    from sklearn.preprocessing import StandardScaler

    from bot import safe_model_io as smio

    rs = np.random.RandomState(3)
    X = rs.normal(size=(800, 6))
    y = ((X[:, 0] + X[:, 1] * X[:, 2] - 0.3 * X[:, 3]) > 0).astype(int)
    scaler = StandardScaler().fit(X)
    model = xgb.XGBClassifier(n_estimators=80, max_depth=5, learning_rate=0.1, random_state=42,
                              eval_metric="logloss", num_parallel_tree=2, subsample=0.8,
                              colsample_bynode=0.7, n_jobs=4).fit(scaler.transform(X), y)
    path = directory / "trade_quality_filter.json"
    smio.save_model({"model": model, "scaler": scaler, "accuracy": 0.7, "training_samples": len(X)}, str(path))
    probe = _fixture()
    scaled = np.vstack([scaler.transform(X), probe])
    ref = {"xgboost_version": xgb.__version__, "python": sys.version.split()[0],
           "margin": model.predict(scaled, output_margin=True).astype(float).tolist(),
           "proba": model.predict_proba(scaled)[:, 1].astype(float).tolist(),
           "label": model.predict(scaled).astype(int).tolist(), "scaled_rows": scaled.tolist()}
    frozen = smio.load_model(str(path))["model"]
    ref["frozen_proba"] = frozen.predict_proba(scaled)[:, 1].astype(float).tolist()
    (directory / "reference.json").write_text(json.dumps(ref, allow_nan=True))
    return {"stage": "seal", "sealed_sha256": _sha(path), "trees": len(frozen.trees),
            "xgboost_version": xgb.__version__, "python": ref["python"],
            "frozen_matches_xgboost_in_process": bool(np.allclose(ref["frozen_proba"], ref["proba"], atol=ATOL,
                                                                  rtol=0))}


def verify(directory: Path, model_digest: str | None = None, reference_digest: str | None = None) -> dict:
    """Fresh-process load of the sealed file and comparison with the reference outputs."""
    from bot import safe_model_io as smio

    path = directory / "trade_quality_filter.json"
    reference = directory / "reference.json"
    if model_digest is not None and not hmac.compare_digest(_sha(path), model_digest):
        raise ValueError("sealed model digest differs from independent manifest")
    with reference.open("rb") as stream:
        reference_bytes = stream.read((16 << 20) + 1)
    if len(reference_bytes) > 16 << 20:
        raise ValueError("reference exceeds the cross-check size limit")
    if reference_digest is not None and not hmac.compare_digest(
        hashlib.sha256(reference_bytes).hexdigest(), reference_digest
    ):
        raise ValueError("reference digest differs from independent manifest")
    ref = json.loads(reference_bytes)
    loaded = smio.load_model(str(path))
    frozen = loaded["model"]
    scaled = np.asarray(ref["scaled_rows"], dtype=np.float64)
    proba = frozen.predict_proba(scaled)[:, 1]
    margin = frozen.decision_function(scaled)
    label = frozen.predict(scaled)
    try:
        import xgboost as xgb
        xgb_version = xgb.__version__
    except ImportError:
        xgb_version = None
    return {"stage": "verify", "independent_input_digests_checked": model_digest is not None and reference_digest is not None,
            "python": sys.version.split()[0], "xgboost_in_image": xgb_version,
            "sealed_sha256": _sha(path), "rows": int(scaled.shape[0]), "trees": len(frozen.trees),
            "max_abs_proba_diff_vs_xgboost": float(np.max(np.abs(proba - np.asarray(ref["proba"])))),
            "max_abs_margin_diff_vs_xgboost": float(np.max(np.abs(margin - np.asarray(ref["margin"])))),
            "bitwise_equal_to_reference_frozen": bool(np.array_equal(proba, np.asarray(ref["frozen_proba"]))),
            "labels_equal": bool((label == np.asarray(ref["label"])).all()),
            "equivalent": bool(np.allclose(proba, ref["proba"], atol=ATOL, rtol=0)
                               and np.allclose(margin, ref["margin"], atol=ATOL, rtol=0)
                               and (label == np.asarray(ref["label"])).all())}


def rollback(directory: Path) -> dict:
    """Seal a newer version from the loaded model, restore the older file, and require refusal."""
    from bot import authenticated_snapshot as snap
    from bot import safe_model_io as smio

    path = directory / "trade_quality_filter.json"
    old = directory / "trade_quality_filter.older"
    shutil.copy2(path, old)
    ctx = snap.default_context()
    current = snap.read_state(str(path), smio.PURPOSE, smio.SCHEMA, ctx, smio.MAX_BYTES)
    snap.write_state(str(path), smio.PURPOSE, smio.SCHEMA, ctx, current.payload, smio.MAX_BYTES)
    newer = snap.read_state(str(path), smio.PURPOSE, smio.SCHEMA, ctx, smio.MAX_BYTES)
    newer_ok = smio.load_model(str(path))["model"] is not None and newer.seq == current.seq + 1
    shutil.copy2(old, path)
    try:
        smio.load_model(str(path))
        refused, category = False, None
    except smio.ModelIntegrityError as exc:
        refused, category = True, str(exc)
    return {"stage": "rollback", "older_seq": current.seq, "newer_seq": newer.seq, "newer_version_loaded": newer_ok, "older_file_restored": True,
            "rollback_refused": refused, "refusal_category": category}


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=("seal", "verify", "rollback"))
    parser.add_argument("--dir", required=True)
    parser.add_argument("--expected-model-sha256")
    parser.add_argument("--expected-reference-sha256")
    args = parser.parse_args(argv)
    digests = (args.expected_model_sha256, args.expected_reference_sha256)
    if any(digests) and (args.stage != "verify" or not all(
        value and len(value) == 64 and all(c in "0123456789abcdef" for c in value) for value in digests
    )):
        parser.error("supply both lowercase SHA-256 digests to verify")
    try:
        if args.stage == "verify":
            result = verify(Path(args.dir), *digests)
        else:
            result = {"seal": seal, "rollback": rollback}[args.stage](Path(args.dir))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"stage": args.stage, "result": "refused", "error_type": type(exc).__name__}))
        return 1
    print(json.dumps(result, indent=2))
    ok = {"seal": result.get("frozen_matches_xgboost_in_process"), "verify": result.get("equivalent"),
          "rollback": result.get("rollback_refused")}[args.stage]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
