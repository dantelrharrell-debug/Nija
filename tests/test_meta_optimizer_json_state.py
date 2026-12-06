"""Only data is read from the meta-optimizer's local snapshot."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest.mock import patch


class MetaOptimizerJsonStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(__file__).resolve().parents[1] / "bot"
        package = types.ModuleType("bot")
        package.__path__ = [str(base)]
        spec = importlib.util.spec_from_file_location("meta_optimizer_state_fixture", base / "meta_optimizer.py")
        cls.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"bot": package, spec.name: cls.module}):
            spec.loader.exec_module(cls.module)

    def test_learning_state_round_trip(self):
        optimizer = self.module.MetaLearningOptimizer()
        date = datetime(2026, 1, 5, 4, 3)
        params = {"threshold": 0.2}
        identity = optimizer._parameter_id(params)
        row = self.module.ParameterPerformance(identity, params, last_updated=date)
        optimizer.parameter_performance[identity] = row
        optimizer.performance_history.append({
            "parameter_id": identity, "parameters": params,
            "trade_result": {"profit": 1}, "performance_score": 0.3, "timestamp": date,
        })
        optimizer.best_parameters = {"threshold": 0.2}
        optimizer.best_performance_score = 0.3
        optimizer.ensemble_parameters = {"threshold": 0.25}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "optimizer.json"
            optimizer.save_state(str(path))
            fresh = self.module.MetaLearningOptimizer()
            self.assertTrue(fresh.load_state(str(path)))
            self.assertEqual(fresh.parameter_performance, optimizer.parameter_performance)
            self.assertEqual(fresh.performance_history, optimizer.performance_history)
            self.assertEqual(fresh.best_parameters, optimizer.best_parameters)
            self.assertEqual(fresh.ensemble_parameters, optimizer.ensemble_parameters)
            self.assertEqual(fresh.best_performance_score, optimizer.best_performance_score)

    def test_restart_reuses_tracker_with_a_different_hash_seed(self):
        code = """
import json, sys, types
package = types.ModuleType("bot")
package.__path__ = [sys.argv[1]]
sys.modules["bot"] = package
from bot.meta_optimizer import MetaLearningOptimizer
model = MetaLearningOptimizer()
path, step = sys.argv[2:]
if step == "restore":
    if not model.load_state(path):
        raise RuntimeError("fixture restore failed")
model.update_performance({"threshold": 0.2}, {"profit": 1, "return_pct": 0.01})
if step == "save":
    model.save_state(path)
print(json.dumps(sorted(row.total_trades for row in model.parameter_performance.values())))
"""
        package_path = Path(__file__).resolve().parents[1] / "bot"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "optimizer.json"
            paths = tuple(str(Path(p).resolve()) for p in sys.path
                          if p and "site-packages" in Path(p).parts)
            for step, seed, expected in (("save", "17", [1]), ("restore", "31", [2])):
                result = subprocess.run(
                    [sys.executable, "-BS", "-c", code, str(package_path), str(path), step],
                    cwd=tmp, capture_output=True, text=True, check=True, timeout=15,
                    env={"PATH": os.defpath, "PYTHONPATH": os.pathsep.join(paths), "PYTHONHASHSEED": seed,
                         "NIJA_DEFER_RUNTIME_SITE_HOOKS": "1", "LIVE_TRADING": "false",
                         "NIJA_RUNTIME_EXECUTION_AUTHORITY": "0", "NIJA_RUNTIME_TRADING_STATE": "OFF",
                         # unsigned fixture: explicit migration mode (the loaders default to protected)
                         "NIJA_STATE_INTEGRITY_MODE": "standard"},
                )
                self.assertEqual(json.loads(result.stdout), expected)

    def test_bad_or_legacy_format_does_not_mutate_existing_optimizer(self):
        optimizer = self.module.MetaLearningOptimizer()
        optimizer.best_performance_score = 0.2
        optimizer.best_parameters = {"safe": 0.3}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "optimizer.json"
            optimizer.save_state(str(path))
            valid = path.read_bytes()
            cases = (
                bytes((128, 4, 78, 46)),
                valid.replace(b'"schema_version": 1', b'"schema_version": 2'),
                valid.replace(b'"learning_rate": 0.1', b'"learning_rate": 1e999'),
                valid.replace(b'"learning_rate": 0.1', b'"learning_rate": 0.1, "learning_rate": 0.2'),
                json.dumps({"schema_version": 1}).encode(),
            )
            for payload in cases:
                path.write_bytes(payload)
                self.assertFalse(optimizer.load_state(str(path)))
                self.assertEqual(optimizer.best_parameters, {"safe": 0.3})
                self.assertEqual(optimizer.best_performance_score, 0.2)
                self.assertEqual(path.read_bytes(), payload)

    def test_invalid_save_preserves_previous_snapshot(self):
        optimizer = self.module.MetaLearningOptimizer()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "optimizer.json"
            optimizer.save_state(str(path))
            previous = path.read_bytes()
            optimizer.best_performance_score = float("nan")
            with self.assertRaises(ValueError):
                optimizer.save_state(str(path))
            self.assertEqual(path.read_bytes(), previous)
