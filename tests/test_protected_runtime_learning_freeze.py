"""Checkpoint slot writers must stay frozen while runtime admission is protected."""
from types import SimpleNamespace
from unittest.mock import Mock

from bot import authenticated_snapshot as snap
from bot.ai_trade_quality_filter import AITradeQualityFilter
from bot.god_mode_engine import GodModeEngine
from bot.live_rl_feedback import LiveRLFeedbackLoop
from bot.meta_optimizer import MetaLearningOptimizer


def _god(tmp_path):
    obj = GodModeEngine.__new__(GodModeEngine)
    obj.config = SimpleNamespace(auto_save=True, state_dir=str(tmp_path))
    obj.live_rl = Mock()
    obj.meta_optimizer = Mock()
    obj._create_market_state = Mock(side_effect=AssertionError("feedback should be frozen"))
    return obj


def test_canonical_protected_runtime_never_saves_or_mutates_learning(tmp_path, monkeypatch):
    # A service ID suffices even when an explicit standard-mode value is present.
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-isolated-fixture")
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    god = _god(tmp_path)
    god.save_state()
    god.record_trade_entry("fixture", None, {}, 0, 1.0, {})
    god.record_trade_exit("fixture", None, {}, 1.0, 0.0, {})
    assert god.live_rl.mock_calls == []
    assert god.meta_optimizer.mock_calls == []
    assert not list(tmp_path.iterdir())

    quality = AITradeQualityFilter.__new__(AITradeQualityFilter)
    quality.model_path = tmp_path / "unexpected" / "model.json"
    quality.model = object()
    before = quality.model
    quality.training_data = []
    quality.add_trade_outcome(None, True)
    quality.train()
    quality.save_model()
    assert quality.training_data == []
    assert quality.model is before
    assert not quality.model_path.parent.exists()


def test_runtime_load_does_not_reseal_either_learning_slot(tmp_path, monkeypatch):
    monkeypatch.setenv(snap.MODE_ENV, "protected")
    monkeypatch.setattr(snap, "read_state", Mock(return_value=SimpleNamespace(payload=b"sealed", rotate=True)))
    god = _god(tmp_path)
    god.live_rl = LiveRLFeedbackLoop.__new__(LiveRLFeedbackLoop)
    god.live_rl.num_strategies = 4
    god.meta_optimizer = MetaLearningOptimizer.__new__(MetaLearningOptimizer)
    for obj, name in ((god.live_rl, "live_rl.json"), (god.meta_optimizer, "meta_optimizer.json")):
        obj.load_state_bytes = Mock(return_value=True)
        obj.save_state = Mock(side_effect=AssertionError("runtime cannot reseal a checkpoint slot"))
        (tmp_path / name).touch()

    god.load_state()
    for obj in (god.live_rl, god.meta_optimizer):
        obj.load_state_bytes.assert_called_once_with(b"sealed")
        obj.save_state.assert_not_called()


def test_explicit_standard_non_render_runtime_still_saves(tmp_path, monkeypatch):
    for key in ("RENDER", "RENDER_SERVICE_ID", "LIVE_CAPITAL_VERIFIED", *snap._PRODUCTION_ENVS):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(snap.MODE_ENV, "standard")
    god = _god(tmp_path)
    god.save_state()
    god.live_rl.save_state.assert_called_once_with(str(tmp_path / "live_rl.json"))
    god.meta_optimizer.save_state.assert_called_once_with(str(tmp_path / "meta_optimizer.json"))
