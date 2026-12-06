"""
NIJA Live Reinforcement Learning Feedback Loop
===============================================

Real-time reinforcement learning system that learns from live trading:
- Observes market states and trading decisions
- Receives rewards based on trade outcomes
- Updates Q-values to improve future decisions
- Adapts strategy selection based on performance

This creates a continuous learning loop where the bot improves
over time based on real market feedback.

Key Components:
- State representation (market conditions)
- Action selection (which strategy to use)
- Reward calculation (trade performance)
- Q-learning update (policy improvement)

Author: NIJA Trading Systems
Version: 1.0 - God Mode Edition
Date: January 29, 2026
"""

import numpy as np
import pandas as pd
from typing import Dict, List, Tuple, Optional, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from collections import deque
import json
import logging
import math
from pathlib import Path

from bot.report_json import write_report_json
from bot import authenticated_snapshot

# Import RL components
try:
    from bot.meta_ai.reinforcement_learning import (
        RLStrategySelector,
        MarketState,
        Experience,
    )
except ImportError:
    try:
        from meta_ai.reinforcement_learning import (
            RLStrategySelector,
            MarketState,
            Experience,
        )
    except ImportError:
        raise ImportError("Reinforcement learning module not found")

logger = logging.getLogger("nija.live_rl")


@dataclass
class LiveTradeExperience:
    """Experience from a live trade"""
    entry_state: MarketState
    strategy_used: int  # Strategy index
    entry_time: datetime
    entry_price: float
    
    # Exit info (filled when trade closes)
    exit_state: Optional[MarketState] = None
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    
    # Performance
    profit_loss: float = 0.0
    return_pct: float = 0.0
    reward: float = 0.0
    
    # Status
    is_closed: bool = False


@dataclass
class RLFeedbackResult:
    """Result from RL feedback loop"""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    
    # Current state
    current_state: Optional[MarketState] = None
    recommended_strategy: int = 0
    confidence: float = 0.0
    
    # Learning metrics
    total_experiences: int = 0
    avg_reward: float = 0.0
    exploration_rate: float = 0.1
    
    # Q-value statistics
    avg_q_value: float = 0.0
    max_q_value: float = 0.0
    
    # Summary
    summary: str = ""


class LiveRLFeedbackLoop:
    """
    Live reinforcement learning feedback system
    
    Continuously learns from live trading by:
    1. Observing market state when entering trades
    2. Recording which strategy was used
    3. Calculating rewards when trades close
    4. Updating Q-values to improve future decisions
    5. Selecting strategies that maximize expected reward
    """
    
    def __init__(self, num_strategies: int, config: Dict = None):
        """
        Initialize Live RL Feedback Loop
        
        Args:
            num_strategies: Number of available trading strategies
            config: Optional configuration dictionary
        """
        self.config = config or {}
        self.num_strategies = num_strategies
        
        # Initialize RL strategy selector
        rl_config = self.config.get('rl_config', {})
        self.rl_selector = RLStrategySelector(num_strategies, rl_config)
        
        # Experience tracking
        self.open_trades: Dict[str, LiveTradeExperience] = {}
        self.closed_trades: deque = deque(maxlen=1000)
        
        # Reward calculation parameters
        self.reward_scale = self.config.get('reward_scale', 1.0)
        self.penalty_per_day = self.config.get('penalty_per_day', 0.001)  # Small penalty for holding time
        self.min_reward = self.config.get('min_reward', -1.0)
        self.max_reward = self.config.get('max_reward', 1.0)
        
        # Learning parameters
        self.update_frequency = self.config.get('update_frequency', 1)  # Update every N trades
        self.batch_size = self.config.get('batch_size', 10)  # Batch learning
        
        # Performance tracking
        self.total_updates = 0
        self.cumulative_reward = 0.0
        
        # Strategy performance
        self.strategy_stats = {
            i: {'trades': 0, 'total_reward': 0.0, 'avg_reward': 0.0}
            for i in range(num_strategies)
        }
        
        logger.info("🤖 Live RL Feedback Loop initialized (God Mode)")
        logger.info(f"   Number of strategies: {num_strategies}")
        logger.info(f"   Reward scale: {self.reward_scale}")
        logger.info(f"   Update frequency: every {self.update_frequency} trades")
    
    def select_strategy(
        self,
        market_state: MarketState,
        force_exploration: bool = False,
    ) -> Tuple[int, float]:
        """
        Select best strategy for current market state
        
        Args:
            market_state: Current market state
            force_exploration: Force exploratory action
        
        Returns:
            (strategy_index, confidence)
        """
        # Get Q-values for this state
        q_values = self.rl_selector.get_q_values(market_state)
        
        # Select action (strategy)
        if force_exploration or np.random.random() < self.rl_selector.epsilon:
            # Explore: Random strategy
            strategy_idx = np.random.randint(0, self.num_strategies)
            confidence = 0.0
            logger.debug(f"🎲 Exploring: selected strategy {strategy_idx}")
        else:
            # Exploit: Best strategy
            strategy_idx = np.argmax(q_values)
            
            # Confidence = how much better best strategy is vs average
            max_q = q_values[strategy_idx]
            avg_q = np.mean(q_values)
            confidence = (max_q - avg_q) / (abs(avg_q) + 1e-6) if avg_q != 0 else 0.0
            confidence = np.clip(confidence, 0.0, 1.0)
            
            logger.debug(
                f"🎯 Exploiting: selected strategy {strategy_idx} "
                f"(Q={max_q:.4f}, confidence={confidence:.2%})"
            )
        
        return strategy_idx, confidence
    
    def record_trade_entry(
        self,
        trade_id: str,
        market_state: MarketState,
        strategy_used: int,
        entry_price: float,
    ):
        """
        Record trade entry for later reward calculation
        
        Args:
            trade_id: Unique trade identifier
            market_state: Market state at entry
            strategy_used: Strategy index used for this trade
            entry_price: Entry price
        """
        experience = LiveTradeExperience(
            entry_state=market_state,
            strategy_used=strategy_used,
            entry_time=datetime.utcnow(),
            entry_price=entry_price,
        )
        
        self.open_trades[trade_id] = experience
        
        logger.debug(
            f"📝 Recorded trade entry: {trade_id} "
            f"(strategy={strategy_used}, price={entry_price:.4f})"
        )
    
    def record_trade_exit(
        self,
        trade_id: str,
        market_state: MarketState,
        exit_price: float,
        profit_loss: float,
    ):
        """
        Record trade exit and calculate reward
        
        Args:
            trade_id: Unique trade identifier
            market_state: Market state at exit
            exit_price: Exit price
            profit_loss: Profit/loss in dollars
        """
        if trade_id not in self.open_trades:
            logger.warning(f"Trade {trade_id} not found in open trades")
            return
        
        experience = self.open_trades[trade_id]
        
        # Fill in exit information
        experience.exit_state = market_state
        experience.exit_time = datetime.utcnow()
        experience.exit_price = exit_price
        experience.profit_loss = profit_loss
        
        # Calculate return percentage
        if experience.entry_price > 0:
            experience.return_pct = (exit_price - experience.entry_price) / experience.entry_price
        else:
            experience.return_pct = 0.0
        
        # Calculate reward
        experience.reward = self._calculate_reward(experience)
        experience.is_closed = True
        
        # Update RL model
        self._update_rl_model(experience)
        
        # Move to closed trades
        self.closed_trades.append(experience)
        del self.open_trades[trade_id]
        
        # Update strategy stats
        strategy_idx = experience.strategy_used
        self.strategy_stats[strategy_idx]['trades'] += 1
        self.strategy_stats[strategy_idx]['total_reward'] += experience.reward
        self.strategy_stats[strategy_idx]['avg_reward'] = (
            self.strategy_stats[strategy_idx]['total_reward'] /
            self.strategy_stats[strategy_idx]['trades']
        )
        
        logger.info(
            f"✅ Trade closed: {trade_id} "
            f"(return={experience.return_pct:.2%}, reward={experience.reward:.4f}, "
            f"strategy={strategy_idx})"
        )
    
    def _calculate_reward(self, experience: LiveTradeExperience) -> float:
        """
        Calculate reward from trade experience
        
        Reward function:
        - Positive for profitable trades (scaled by return %)
        - Negative for losing trades
        - Small penalty for holding time (opportunity cost)
        
        Args:
            experience: Trade experience
        
        Returns:
            Reward value (typically -1 to +1)
        """
        # Base reward from return percentage
        reward = experience.return_pct * self.reward_scale
        
        # Time penalty (small penalty per day held)
        if experience.exit_time and experience.entry_time:
            holding_days = (experience.exit_time - experience.entry_time).total_seconds() / 86400
            time_penalty = holding_days * self.penalty_per_day
            reward -= time_penalty
        
        # Clip reward to bounds
        reward = np.clip(reward, self.min_reward, self.max_reward)
        
        return reward
    
    def _update_rl_model(self, experience: LiveTradeExperience):
        """
        Update RL model with trade experience
        
        Args:
            experience: Completed trade experience
        """
        transition = {
            "state": experience.entry_state,
            "action": experience.strategy_used,
            "reward": experience.reward,
            "next_state": experience.exit_state,
            "done": True,
        }
        self.rl_selector.update_q_value(**transition)
        self.rl_selector.add_experience(**transition)

        # Track updates
        self.total_updates += 1
        self.cumulative_reward += experience.reward
        
        # Batch learning (update multiple times every N trades)
        if self.total_updates % self.update_frequency == 0:
            logger.info(
                f"🔄 RL model updated (update #{self.total_updates}, "
                f"avg reward={self.cumulative_reward / self.total_updates:.4f})"
            )
            
            # Decay exploration rate
            self.rl_selector.end_episode()
    
    def get_status(self, market_state: Optional[MarketState] = None) -> RLFeedbackResult:
        """
        Get current status of RL feedback loop
        
        Args:
            market_state: Optional current market state
        
        Returns:
            RLFeedbackResult with current status
        """
        # Get recommended strategy if market state provided
        recommended_strategy = 0
        confidence = 0.0
        if market_state is not None:
            recommended_strategy, confidence = self.select_strategy(market_state)
        
        # Calculate average reward
        total_closed = len(self.closed_trades)
        avg_reward = (
            sum(exp.reward for exp in self.closed_trades) / total_closed
            if total_closed > 0 else 0.0
        )
        
        # Q-value statistics (sample from Q-table)
        q_values = []
        if market_state is not None:
            q_values = self.rl_selector.get_q_values(market_state)
        
        result = RLFeedbackResult(
            current_state=market_state,
            recommended_strategy=recommended_strategy,
            confidence=confidence,
            total_experiences=total_closed,
            avg_reward=avg_reward,
            exploration_rate=self.rl_selector.epsilon,
            avg_q_value=np.mean(q_values) if q_values else 0.0,
            max_q_value=np.max(q_values) if q_values else 0.0,
        )
        
        # Generate summary
        result.summary = self._generate_summary(result)
        
        return result
    
    def _generate_summary(self, result: RLFeedbackResult) -> str:
        """Generate human-readable summary"""
        lines = [
            "Live RL Feedback Loop Status:",
            f"  Total experiences: {result.total_experiences}",
            f"  Average reward: {result.avg_reward:.4f}",
            f"  Exploration rate: {result.exploration_rate:.2%}",
            f"  Current recommended strategy: {result.recommended_strategy}",
            f"  Confidence: {result.confidence:.2%}",
            "",
            "Strategy Performance:",
        ]
        
        for idx, stats in self.strategy_stats.items():
            if stats['trades'] > 0:
                lines.append(
                    f"  Strategy {idx}: "
                    f"{stats['trades']} trades, "
                    f"avg reward={stats['avg_reward']:.4f}"
                )
        
        return "\n".join(lines)
    
    def save_state(self, filepath: str):
        """Write only bounded, versioned data; never serialize executable objects."""
        learner = self.rl_selector
        state = {
            "schema_version": 2,
            "num_strategies": self.num_strategies,
            "q_table": [[list(key), list(values)] for key, values in sorted(learner.q_table.items())],
            "replay": [{**asdict(row), "timestamp": row.timestamp.isoformat()}
                       for row in learner.replay_buffer],
            "open_trades": [
                {"trade_id": trade_id, "entry_state": asdict(row.entry_state),
                 "entry_time": row.entry_time.isoformat(), "entry_price": row.entry_price,
                 "strategy_used": row.strategy_used}
                for trade_id, row in sorted(self.open_trades.items())
            ],
            "closed_trades": [{**asdict(row), "entry_time": row.entry_time.isoformat(),
                               "exit_time": row.exit_time.isoformat()} for row in self.closed_trades],
            "strategy_stats": [self.strategy_stats[index] for index in range(self.num_strategies)],
            "total_updates": self.total_updates,
            "cumulative_reward": self.cumulative_reward,
            "selector_stats": {key: getattr(learner, key) for key in _SELECTOR_STATS},
        }
        encoded = json.dumps(state, default=_array_scalar, indent=2, allow_nan=False) + "\n"
        if len(encoded.encode("utf-8")) > _SNAPSHOT_BYTES:
            raise ValueError("feedback_state_too_large")
        portable = json.loads(encoded)
        self._prepare_restore(portable)
        # Authenticated atomic envelope when a key is configured (always, in protected mode);
        # otherwise the unchanged strict-JSON file written by Devin's implementation.
        authenticated_snapshot.write_state(str(filepath), _STATE_PURPOSE, _STATE_SCHEMA, self._state_context(),
                                           encoded.encode("utf-8"), _SNAPSHOT_BYTES)
        logger.info("Saved live-learning feedback state")

    def _state_context(self) -> str:
        base = getattr(self, "state_context", None) or authenticated_snapshot.default_context()
        return f"{base}|strategies={self.num_strategies}" if base else ""

    def load_state(self, filepath: str, *, allow_reseal: bool = True) -> bool:
        """Authenticate and parse ONE bounded byte string; refuse anything unauthenticated in protected mode."""
        try:
            loaded = authenticated_snapshot.read_state(str(filepath), _STATE_PURPOSE, _STATE_SCHEMA,
                                                       self._state_context(), _SNAPSHOT_BYTES)
        except FileNotFoundError:
            logger.warning("Live-learning snapshot rejected; keeping current state")
            return False
        except authenticated_snapshot.SnapshotError as exc:
            logger.error("Live-learning snapshot refused by integrity check (%s); keeping current state", exc.reason)
            return False
        if not self.load_state_bytes(loaded.payload):
            return False
        if loaded.rotate and allow_reseal:  # only re-seal a snapshot outside frozen runtime
            try:
                self.save_state(filepath)
            except (OSError, ValueError, authenticated_snapshot.SnapshotError):
                logger.error("Live-learning snapshot could not be re-sealed after key rotation")
        return True

    def load_state_bytes(self, raw: bytes) -> bool:
        """Reject a malformed or incompatible snapshot without replacing active state."""
        try:
            if len(raw) > _SNAPSHOT_BYTES:
                raise ValueError("feedback_state_too_large")
            state = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_finite,
                               parse_float=lambda token: _finite(float(token)))
            learner, pending, closed, stats, updates, reward = self._prepare_restore(state)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            logger.warning("Live-learning snapshot rejected; keeping current state")
            return False
        self.rl_selector = learner
        self.open_trades = pending
        self.closed_trades = closed
        self.strategy_stats = stats
        self.total_updates = updates
        self.cumulative_reward = reward
        logger.info("Restored live-learning feedback state")
        return True

    def _prepare_restore(self, state):
        _fields(state, {"schema_version", "num_strategies", "q_table", "replay", "open_trades", "closed_trades",
                        "strategy_stats", "total_updates", "cumulative_reward", "selector_stats"})
        if type(state["schema_version"]) is not int or state["schema_version"] != 2:
            raise ValueError("feedback_state_version")
        if _integer(state["num_strategies"]) != self.num_strategies:
            raise ValueError("feedback_strategy_count")
        # Use the active reviewed configuration, never configuration from storage.
        learner = RLStrategySelector(self.num_strategies, self.rl_selector.config)
        limits = (5, 5, 3, 5, 23, 6)
        for pair in _rows(state["q_table"], math.prod(limit + 1 for limit in limits)):
            if len(_rows(pair, 2)) != 2:
                raise ValueError("feedback_state_q_pair")
            key, values = pair
            if len(_rows(key, len(limits))) != len(limits) or len(
                _rows(values, self.num_strategies)
            ) != self.num_strategies:
                raise ValueError("feedback_state_q_shape")
            key = tuple(_integer(value, limit) for value, limit in zip(key, limits))
            if key in learner.q_table:
                raise ValueError("feedback_state_duplicate_bucket")
            learner.q_table[key] = np.array([_finite(value) for value in values], dtype=float)
        selector = state["selector_stats"]
        _fields(selector, set(_SELECTOR_STATS))
        learner.epsilon = _finite(selector["epsilon"])
        if not 0 <= learner.epsilon <= 1:
            raise ValueError("feedback_state_epsilon")
        learner.episodes = _integer(selector["episodes"])
        learner.total_steps = _integer(selector["total_steps"])
        learner.cumulative_reward = _finite(selector["cumulative_reward"])
        learner.episode_rewards = [_finite(r) for r in _rows(selector["episode_rewards"], 1_000_000)]
        for row in _rows(state["replay"], learner.replay_buffer.maxlen):
            _fields(row, {"state", "action", "reward", "next_state", "done", "timestamp"})
            if type(row["done"]) is not bool:
                raise ValueError("feedback_state_done")
            learner.replay_buffer.append(Experience(
                state=_market(row["state"]), action=_integer(row["action"], self.num_strategies - 1),
                reward=_finite(row["reward"]), next_state=_market(row["next_state"]),
                done=row["done"], timestamp=datetime.fromisoformat(row["timestamp"]),
            ))
        pending = {}
        for row in _rows(state["open_trades"], _MAX_PENDING_ENTRIES):
            _fields(row, {"trade_id", "entry_state", "entry_time", "entry_price", "strategy_used"})
            trade_id = row["trade_id"]
            if (type(trade_id) is not str or not 1 <= len(trade_id) <= 256
                    or not trade_id.isprintable() or trade_id in pending):
                raise ValueError("feedback_state_pending_id")
            entered = datetime.fromisoformat(row["entry_time"])
            price = _finite(row["entry_price"])
            # Entry timestamps use the learner's existing naive-UTC convention.
            if entered.tzinfo is not None or price <= 0:
                raise ValueError("feedback_state_pending_entry")
            pending[trade_id] = LiveTradeExperience(
                entry_state=_market(row["entry_state"]), entry_time=entered, entry_price=price,
                strategy_used=_integer(row["strategy_used"], self.num_strategies - 1),
            )
        closed = deque(maxlen=1000)
        metrics = {"entry_price", "exit_price", "profit_loss", "return_pct", "reward"}
        for row in _rows(state["closed_trades"], closed.maxlen):
            _fields(row, metrics | {"entry_state", "exit_state", "entry_time", "exit_time",
                                    "strategy_used", "is_closed"})
            if row["is_closed"] is not True:
                raise ValueError("feedback_state_open_trade")
            entered, exited = map(datetime.fromisoformat, (row["entry_time"], row["exit_time"]))
            if entered > exited:
                raise ValueError("feedback_state_trade_time")
            closed.append(LiveTradeExperience(
                entry_state=_market(row["entry_state"]), exit_state=_market(row["exit_state"]),
                entry_time=entered, exit_time=exited, is_closed=True,
                strategy_used=_integer(row["strategy_used"], self.num_strategies - 1),
                **{key: _finite(row[key]) for key in metrics},
            ))
        stats = {}
        rows = _rows(state["strategy_stats"], self.num_strategies)
        if len(rows) != self.num_strategies:
            raise ValueError("feedback_state_stats_shape")
        for index, row in enumerate(rows):
            _fields(row, {"trades", "total_reward", "avg_reward"})
            stats[index] = {"trades": _integer(row["trades"]), "total_reward": _finite(row["total_reward"]),
                            "avg_reward": _finite(row["avg_reward"])}
        return learner, pending, closed, stats, _integer(state["total_updates"]), _finite(state["cumulative_reward"])


_SNAPSHOT_BYTES = 32 * 1024 * 1024
_STATE_PURPOSE = "live_rl"
_STATE_SCHEMA = 2
_MAX_PENDING_ENTRIES = 10_000
_SELECTOR_STATS = ("epsilon", "episodes", "total_steps", "cumulative_reward", "episode_rewards")


def _fields(value, required):
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("feedback_state_fields")


def _rows(value, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("feedback_state_list")
    return value


def _array_scalar(value):
    if isinstance(value, (np.integer, np.floating)):
        return value.item()
    raise TypeError("feedback_state_value")


def _finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("feedback_state_nonfinite")
    return value


def _integer(value, maximum=None):
    if type(value) is not int or not 0 <= value or (maximum is not None and value > maximum):
        raise ValueError("feedback_state_integer")
    return value


def _unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("feedback_state_duplicate_field")
        result[name] = value
    return result


def _market(row):
    limits = {"volatility": (0, 1), "trend_strength": (0, 1), "volume_regime": (0, 1), "momentum": (-1, 1)}
    _fields(row, set(limits) | {"time_of_day", "day_of_week"})
    values = {key: _finite(row[key]) for key in limits}
    if any(not lo <= values[key] <= hi for key, (lo, hi) in limits.items()):
        raise ValueError("feedback_state_market")
    return MarketState(**values, time_of_day=_integer(row["time_of_day"], 23),
                       day_of_week=_integer(row["day_of_week"], 6))
