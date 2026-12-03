"""Only data is read from the meta-optimizer's local snapshot."""
import importlib.util
import json
from pathlib import Path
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
        row = self.module.ParameterPerformance("example", {"threshold": 0.2}, last_updated=date)
        optimizer.parameter_performance["example"] = row
        optimizer.performance_history.append({
            "parameter_id": "example", "parameters": {"threshold": 0.2},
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
