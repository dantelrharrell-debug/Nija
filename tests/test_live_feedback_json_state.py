"""Data-only snapshot round-trip and fail-closed restore for live feedback."""
import importlib
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


class LiveFeedbackJsonStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(__file__).resolve().parents[1] / "bot"
        package = types.ModuleType("bot")
        package.__path__ = [str(base)]
        subpackage = types.ModuleType("bot.meta_ai")
        subpackage.__path__ = [str(base / "meta_ai")]
        with patch.dict(sys.modules, {"bot": package, "bot.meta_ai": subpackage}):
            cls.module = importlib.import_module("bot.live_rl_feedback")

    def test_synthetic_close_updates_selector_once_and_survives_restore(self):
        m = self.module
        config = {"update_frequency": 2}
        model = m.LiveRLFeedbackLoop(2, config)
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        later = m.MarketState(0.6, 0.3, 0.4, -0.1, 5, 6)
        model.rl_selector.get_q_values(state)[:] = [0, 0]
        model.rl_selector.get_q_values(later)[:] = [100, 100]
        epsilon = model.rl_selector.epsilon

        def close(trade_id, price):
            model.record_trade_entry(trade_id, state, 1, 100.0)
            model.record_trade_exit(trade_id, later, price, price - 100.0,
                                    realized_net_return=(price - 100.0) / 100.0)

        close("synthetic-profit", 110.0)
        first = model.closed_trades[-1]
        self.assertAlmostEqual(model.rl_selector.get_q_values(state)[1],
                               model.rl_selector.learning_rate * first.reward)
        model.record_trade_exit("synthetic-profit", later, 110.0, 10.0, realized_net_return=0.1)
        self.assertEqual(model.total_updates, 1)
        self.assertEqual(model.rl_selector.episodes, 0)
        self.assertEqual(model.rl_selector.epsilon, epsilon)
        close("synthetic-loss", 90.0)
        self.assertEqual(model.total_updates, 2)
        self.assertEqual(model.rl_selector.total_steps, 2)
        self.assertEqual(len(model.rl_selector.replay_buffer), 2)
        self.assertTrue(all(exp.done for exp in model.rl_selector.replay_buffer))
        self.assertEqual(model.rl_selector.episodes, 1)
        self.assertLess(model.rl_selector.epsilon, epsilon)
        self.assertEqual(model.strategy_stats[1]["trades"], 2)
        self.assertFalse(model.open_trades)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "close.json"
            model.save_state(str(path))
            fresh = m.LiveRLFeedbackLoop(2, config)
            self.assertTrue(fresh.load_state(str(path)))
            self.assertEqual(fresh.strategy_stats, model.strategy_stats)
            self.assertEqual(fresh.rl_selector.episodes, 1)
            self.assertEqual(fresh.rl_selector.total_steps, 2)

    def test_restart_between_entry_and_close_retains_learning_context(self):
        m = self.module
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        old = m.LiveRLFeedbackLoop(2)
        old.record_trade_entry("pending", state, 1, 100.0)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            old.save_state(str(path))
            fresh = m.LiveRLFeedbackLoop(2)
            self.assertTrue(fresh.load_state(str(path)))
            self.assertEqual(fresh.open_trades["pending"], old.open_trades["pending"])
            self.assertEqual(fresh.total_updates, 0)
            fresh.record_trade_exit("pending", state, 95.0, 5.0, realized_net_return=0.05)
            fresh.save_state(str(path))
            later = m.LiveRLFeedbackLoop(2)
            self.assertTrue(later.load_state(str(path)))
            later.record_trade_exit("pending", state, 95.0, 5.0, realized_net_return=0.05)
            self.assertEqual(later.total_updates, 1)
            self.assertFalse(later.open_trades)

    def test_duplicate_pending_ids_leave_existing_state_unchanged(self):
        m = self.module
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        old = m.LiveRLFeedbackLoop(2)
        old.record_trade_entry("pending", state, 1, 100.0)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            old.save_state(str(path))
            snapshot = json.loads(path.read_text())
            snapshot["open_trades"].append(snapshot["open_trades"][0])
            path.write_text(json.dumps(snapshot))
            fresh = m.LiveRLFeedbackLoop(2)
            fresh.record_trade_entry("keep", state, 0, 50.0)
            self.assertFalse(fresh.load_state(str(path)))
            self.assertEqual(set(fresh.open_trades), {"keep"})

    def test_short_and_fee_adjusted_outcomes_follow_realized_net_return(self):
        m = self.module
        model = m.LiveRLFeedbackLoop(2, {"penalty_per_day": 0})
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        model.record_trade_entry("short", state, 0, 100.0)
        model.record_trade_exit("short", state, 90.0, 19.0, realized_net_return=0.095)
        model.record_trade_entry("fee-loss", state, 1, 100.0)
        model.record_trade_exit("fee-loss", state, 101.0, -1.0, realized_net_return=-0.01)
        self.assertAlmostEqual(model.closed_trades[0].reward, 0.095)
        self.assertAlmostEqual(model.closed_trades[1].reward, -0.01)
        self.assertEqual(model.total_updates, 2)

    def test_missing_or_invalid_outcome_is_not_used_to_train(self):
        m = self.module
        model = m.LiveRLFeedbackLoop(2)
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        for i, value in enumerate((None, float("nan"), float("inf"), -0.1, True)):
            trade_id = f"unusable-{i}"
            model.record_trade_entry(trade_id, state, 0, 100.0)
            model.record_trade_exit(trade_id, state, 90.0, 19.0, realized_net_return=value)
        self.assertEqual(model.total_updates, 0)
        self.assertFalse(model.rl_selector.q_table)
        self.assertFalse(model.rl_selector.replay_buffer)
        self.assertFalse(model.closed_trades)

    def test_rejects_invalid_update_frequency_before_recording_trades(self):
        for invalid in (0, -1, True, 1.5, "2"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.module.LiveRLFeedbackLoop(2, {"update_frequency": invalid})

    def test_snapshot_preserves_q_table_replay_closed_trades_and_stats(self):
        m = self.module
        model = m.LiveRLFeedbackLoop(2)
        state = m.MarketState(0.2, 0.3, 0.4, -0.1, 5, 6)
        timestamp = datetime(2026, 1, 2)
        model.rl_selector.get_q_values(state)[:] = [0.1, 0.8]
        model.rl_selector.replay_buffer.append(m.Experience(state, 1, 0.2, state, True, timestamp))
        model.rl_selector.epsilon = 0.14
        model.rl_selector.total_steps = 2
        model.rl_selector.episodes = 1
        model.rl_selector.cumulative_reward = 0.2
        model.rl_selector.episode_rewards = [0.2]
        model.strategy_stats[1].update(trades=1, total_reward=0.2, avg_reward=0.2)
        model.closed_trades.append(m.LiveTradeExperience(
            state, 1, timestamp, 1.0, state, timestamp, 1.2,
            profit_loss=0.2, return_pct=0.2, reward=0.2, is_closed=True,
        ))
        model.total_updates, model.cumulative_reward = 1, 0.2
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            model.save_state(str(path))
            fresh = m.LiveRLFeedbackLoop(2)
            self.assertTrue(fresh.load_state(str(path)))
            self.assertEqual(fresh.rl_selector.get_q_values(state).tolist(), [0.1, 0.8])
            self.assertEqual(list(fresh.rl_selector.replay_buffer), list(model.rl_selector.replay_buffer))
            self.assertEqual(list(fresh.closed_trades), list(model.closed_trades))
            self.assertEqual(fresh.strategy_stats, model.strategy_stats)
            self.assertEqual(fresh.rl_selector.epsilon, model.rl_selector.epsilon)
            self.assertEqual(fresh.rl_selector.episode_rewards, model.rl_selector.episode_rewards)
            self.assertEqual(fresh.total_updates, 1)
            self.assertEqual(fresh.cumulative_reward, 0.2)
            second = Path(temp) / "second.json"
            fresh.save_state(str(second))
            self.assertEqual(path.read_bytes(), second.read_bytes())

    def test_invalid_legacy_and_incompatible_snapshots_leave_live_objects_untouched(self):
        m = self.module
        model = m.LiveRLFeedbackLoop(2)
        model.total_updates = 3
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            model.save_state(str(path))
            original = path.read_bytes()
            selector = model.rl_selector
            for raw in (bytes((128, 4, 78, 46)), b'{}',
                        original.replace(b'"num_strategies": 2', b'"num_strategies": 9'),
                        original.replace(b'"total_updates": 3', b'"total_updates": 3, "total_updates": 4'),
                        original.replace(b'"cumulative_reward": 0.0', b'"cumulative_reward": 1e999')):
                path.write_bytes(raw)
                self.assertFalse(model.load_state(str(path)))
                self.assertIs(model.rl_selector, selector)
                self.assertEqual(model.total_updates, 3)
                self.assertEqual(path.read_bytes(), raw)
            path.write_bytes(original)
            with patch.object(m, "_SNAPSHOT_BYTES", 8):
                self.assertFalse(model.load_state(str(path)))
            self.assertIs(model.rl_selector, selector)

    def test_bad_q_row_is_rejected_and_bad_save_preserves_previous_file(self):
        m = self.module
        model = m.LiveRLFeedbackLoop(2)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            model.save_state(str(path))
            original = path.read_bytes()
            bad = json.loads(original)
            bad["q_table"] = [[[0, 0, 0, 0, 0, 0], [0.1]]]
            path.write_text(json.dumps(bad))
            self.assertFalse(model.load_state(str(path)))
            self.assertEqual(model.rl_selector.q_table, {})
            path.write_bytes(original)
            model.cumulative_reward = float("nan")
            with self.assertRaises(ValueError):
                model.save_state(str(path))
            self.assertEqual(path.read_bytes(), original)
