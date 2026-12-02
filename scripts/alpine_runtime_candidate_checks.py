#!/usr/bin/env python3
"""Check an isolated candidate's dependencies and native runtime without trading."""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import ssl
import sys
import sysconfig
import tempfile
from urllib.parse import urlsplit


# Original PyPI source distributions for the unchanged musl source-build pins.
SOURCE_ARCHIVES = {
    "coinbase": ("2.1.0", "65ced674f3ecc0b51db1fdad83d7574c35fb82787ebae81479dc7fb6f40fdb54"),
    "psutil": ("7.1.3", "6c86281738d77335af7aec228328e944b30930899ea760ecf33a4dba66be5e74"),
    "krakenex": ("2.2.2", "3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a"),
    "pykrakenapi": ("0.3.2", "2b5eca65397902769a2b9a95c549d0a061f1cd6ce0e012e034b719a805f7c5b6"),
    "scikit-learn": ("1.5.2", "b4237ed7b3fdd0a4882792e68ef2545d5baa50aca3bb45aa7df468138ad8f94d"),
    "xgboost": ("2.0.3", "505955b5d770f8217a049beecce79e04a93787371c06dfb4b2414fec9d496bf3"),
}
SOURCE_URLS = {
    "coinbase": "https://files.pythonhosted.org/packages/5d/1f/d38b33ad501073b45a1735329c015c45d6ba8ddd16ab260d13cb7bd4b551/coinbase-2.1.0.tar.gz",
    "psutil": "https://files.pythonhosted.org/packages/e1/88/bdd0a41e5857d5d703287598cbf08dad90aed56774ea52ae071bae9071b6/psutil-7.1.3.tar.gz",
    "krakenex": "https://files.pythonhosted.org/packages/9a/b3/3e5edae73c8438602be16c2faa1126d720136e83af9980a4e73e1f0b4480/krakenex-2.2.2.tar.gz",
    "pykrakenapi": "https://files.pythonhosted.org/packages/3b/00/8701c99d0e936cc9389a241cb72ebf7cd429ceea00504860fff220408e9e/pykrakenapi-0.3.2.tar.gz",
    "scikit-learn": "https://files.pythonhosted.org/packages/37/59/44985a2bdc95c74e34fef3d10cb5d93ce13b0e2a7baefffe1b53853b502d/scikit_learn-1.5.2.tar.gz",
    "xgboost": "https://files.pythonhosted.org/packages/53/4a/316018e4d5d47f2a671d89e2ee5a8b6686689e7576258929b222b07aa097/xgboost-2.0.3.tar.gz",
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _site_packages() -> None:
    """Expose packages without executing site hooks or importing the trading app."""
    for name in ("purelib", "platlib"):
        path = sysconfig.get_paths()[name]
        if path not in sys.path:
            sys.path.append(path)


def verify_pins(requirements: Path) -> dict[str, str]:
    """Verify every direct runtime pin is present at its unchanged version."""
    installed = {}
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^\s]+)", line)
        _require(match is not None, "runtime requirement is not an exact pin")
        name, expected = match.groups()
        actual = importlib.metadata.version(name)
        _require(actual == expected, "installed runtime dependency differs from its pin: " + name)
        installed[_canonical(name)] = actual
    _require(bool(installed), "runtime pin inventory is empty")
    return installed


def write_source_constraints(output: Path) -> None:
    """Make pip verify known source bytes before running any source build code."""
    _require(set(SOURCE_ARCHIVES) == set(SOURCE_URLS), "source URL coverage is incomplete")
    lines = []
    for name, (version, digest) in SOURCE_ARCHIVES.items():
        url = SOURCE_URLS[name]
        location = urlsplit(url)
        _require(location.scheme == "https" and location.netloc == "files.pythonhosted.org"
                 and not location.query and not location.fragment,
                 "source distribution URL is not the reviewed PyPI location")
        _require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None,
                 "source distribution SHA256 is invalid")
        _require(location.path.endswith("-" + version + ".tar.gz"), "source archive version changed")
        lines.append(name + " @ " + url + "#sha256=" + digest)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify_source_archives(report: dict) -> dict[str, dict[str, str]]:
    """Bind actual source installs to original, hash-checked PyPI distributions."""
    rows = report.get("install")
    _require(isinstance(rows, list) and bool(rows), "pip installation report is empty")
    verified = {}
    for row in rows:
        name = _canonical(row["metadata"]["name"])
        download = row["download_info"]
        location = urlsplit(download["url"])
        digest = download.get("archive_info", {}).get("hashes", {}).get("sha256", "")
        _require(
            location.scheme == "https" and location.hostname == "files.pythonhosted.org"
            and location.username is None and location.password is None
            and re.fullmatch(r"[0-9a-f]{64}", digest) is not None,
            "dependency acquisition lacks the expected public PyPI archive hash",
        )
        if name not in SOURCE_ARCHIVES:
            continue
        version, expected = SOURCE_ARCHIVES[name]
        _require(name not in verified, "duplicate source distribution installation")
        _require(row["metadata"]["version"] == version and digest == expected,
                 "native source distribution differs from its reviewed pin: " + name)
        _require(download["url"].split("#", 1)[0] == SOURCE_URLS[name],
                 "native source distribution URL differs from its constraint: " + name)
        verified[name] = {"version": version, "sha256": digest, "url": download["url"]}
    _require(set(verified) == set(SOURCE_ARCHIVES), "source-build coverage is incomplete")
    return verified


def verify_build() -> None:
    """Retain the dependency/source checks from the intermediate build stage."""
    _site_packages()
    requirements = Path("/app/requirements.txt")
    report_path = Path("/opt/nija-pip-install.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    result = {
        "runtime_pins": verify_pins(requirements),
        "verified_source_archives": verify_source_archives(report),
        "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
        "pip_report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "production_certification": False,
    }
    Path("/opt/nija-source-build-verification.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8",
    )


def prepare_startup_probe(output: Path) -> None:
    """Reuse the existing isolated shell-front-door test without new credentials."""
    root = Path(__file__).resolve().parents[1]
    source = root / "tests/test_render_container_startup.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and
              any(isinstance(target, ast.Name) and target.id == "CONTAINER_PROBE"
                  for target in node.targets)]
    _require(len(values) == 1 and isinstance(values[0], str), "existing isolated startup probe changed")
    output.write_text(values[0], encoding="utf-8")


def verify_system_openssl(version: tuple[int, ...]) -> None:
    """Accept only the reviewed, patched 3.5 branch, not a newer vulnerable branch."""
    _require(version[:2] == (3, 5) and version[2] >= 10,
             "reviewed OpenSSL 3.5 security update is absent or its branch changed")


def verify_runtime() -> dict:
    """Exercise native libraries and synthetic local durability without a broker."""
    _require(os.getuid() == 1000 and 1000 in os.getgroups(), "Render identity/group boundary changed")
    identity = pwd.getpwuid(os.getuid())
    _require(identity.pw_dir == "/home/nija" and identity.pw_shell == "/bin/bash", "Render shell identity changed")
    _require(sys.version_info[:3] == (3, 11, 18), "candidate interpreter changed")
    _require(Path(sys.executable).resolve() == Path("/usr/local/bin/python3.11"), "canonical interpreter path changed")
    verify_system_openssl(ssl.OPENSSL_VERSION_INFO)
    _require(not any(Path("/app").rglob(".render-*")), "protected artifact entered the candidate")
    _require(not Path("/opt/nija-build-tools").exists(), "build-tool environment entered the runtime")
    for binary in ("gcc", "g++", "cmake", "ninja", "git"):
        _require(shutil.which(binary) is None, "unneeded build/server binary entered the runtime: " + binary)
    _require(shutil.which("redis-cli") is not None, "Redis recovery diagnostic utility is absent")
    for flag, expected in (("NIJA_RUNTIME_EXECUTION_AUTHORITY", "0"),
                           ("NIJA_RUNTIME_TRADING_STATE", "OFF"),
                           ("LIVE_TRADING", "false")):
        _require(os.environ.get(flag) == expected, "isolated execution boundary is absent")
    for variable in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET", "COINBASE_API_KEY", "COINBASE_API_SECRET",
                     "KRAKEN_PLATFORM_API_KEY", "KRAKEN_PLATFORM_API_SECRET", "REDIS_URL"):
        _require(not os.environ.get(variable), "production credential was supplied to an isolated probe")
    _site_packages()
    pins = verify_pins(Path("/app/requirements.txt"))

    import numpy as np
    import pandas as pd
    import psycopg2
    import redis
    from cryptography.hazmat.backends.openssl.backend import backend
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sklearn.linear_model import LogisticRegression
    import xgboost as xgb

    matrix = np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]])
    targets = np.array([0, 0, 1, 1])
    _require(pd.DataFrame(matrix).shape == (4, 2), "pandas native compatibility failed")
    _require(np.allclose(np.linalg.solve(np.eye(2), np.ones(2)), np.ones(2)), "NumPy linear algebra failed")
    regression = LogisticRegression(random_state=0).fit(matrix, targets)
    _require(np.isfinite(regression.predict_proba(matrix)).all(), "scikit-learn native execution failed")
    data = xgb.DMatrix(matrix, label=targets)
    model = xgb.train({"objective": "binary:logistic", "max_depth": 1, "nthread": 1, "seed": 0},
                      data, num_boost_round=2)
    _require(np.isfinite(model.predict(data)).all(), "XGBoost native execution failed")
    key = Ed25519PrivateKey.generate()
    message = b"isolated-native-library-compatibility"
    key.public_key().verify(key.sign(message), message)
    context = ssl.create_default_context()
    _require(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname, "default TLS verification changed")
    _require(callable(redis.Redis) and bool(psycopg2.__version__), "broker/ledger client imports failed")

    with tempfile.TemporaryDirectory(prefix="nija-sqlite-compat-") as directory:
        path = Path(directory) / "synthetic.db"
        with sqlite3.connect(path) as db:
            _require(db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal", "SQLite WAL unavailable")
            db.execute("CREATE TABLE pending_intents (order_id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("INSERT INTO pending_intents VALUES (?, ?)", ("synthetic-order", "pending"))
        with sqlite3.connect(path) as reopened:
            _require(reopened.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity failed")
            _require(reopened.execute("SELECT state FROM pending_intents WHERE order_id = ?",
                                      ("synthetic-order",)).fetchone() == ("pending",), "SQLite reopening lost data")
            try:
                reopened.execute("INSERT INTO pending_intents VALUES (?, ?)", ("synthetic-order", "duplicate"))
            except sqlite3.IntegrityError:
                pass
            else:
                raise RuntimeError("SQLite duplicate-key constraint failed")
    return {
        "scope": "isolated native-library, identity, TLS and synthetic SQLite compatibility",
        "python": sys.version,
        "openssl": ssl.OPENSSL_VERSION,
        "cryptography_openssl": backend.openssl_version_text(),
        "sqlite": sqlite3.sqlite_version,
        "runtime_pin_count": len(pins),
        "requirements_sha256": hashlib.sha256(Path("/app/requirements.txt").read_bytes()).hexdigest(),
        "native_model_tests": "passed with synthetic arrays; no strategy or exchange invoked",
        "sqlite_reopen_and_unique_constraint": "passed using temporary synthetic data",
        "live_orders_enabled": False,
        "production_observations_certified": False,
        "vulnerability_gates_evaluated": False,
    }


def main() -> None:
    """Run only the explicitly requested offline build or runtime verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "runtime", "startup-probe", "source-constraints"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.mode == "build":
        verify_build()
    elif args.mode in ("startup-probe", "source-constraints"):
        if args.output is None:
            parser.error(args.mode + " needs --output")
        if args.mode == "startup-probe":
            prepare_startup_probe(args.output)
        else:
            write_source_constraints(args.output)
    else:
        print(json.dumps(verify_runtime(), indent=2))


if __name__ == "__main__":
    main()
