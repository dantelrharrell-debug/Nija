"""
NIJA Meta-Learning Parameter Optimizer
=======================================

Self-tuning parameter optimization system that learns which parameters
work best over time and automatically adjusts them based on performance.

Features:
- Performance tracking for each parameter set
- Bayesian optimization for parameter search
- Automatic parameter adjustment based on results
- Performance-weighted parameter ensembles
- Adaptive learning rates

This is "meta-learning" because the system learns how to optimize itself,
rather than requiring manual parameter tuning.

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
import hashlib
import json
import logging
import math
from pathlib import Path

from bot.report_json import write_report_json
from bot import authenticated_snapshot

logger = logging.getLogger("nija.meta_optimizer")


@dataclass
class ParameterPerformance:
    """Performance record for a parameter set"""
    parameter_id: str
    parameters: Dict[str, float]
    
    # Performance metrics
    total_trades: int = 0
    win_rate: float = 0.0
    profit_factor: float = 1.0
    sharpe_ratio: float = 0.0
    max_drawdown: float = 0.0
    total_return: float = 0.0
    
    # Meta metrics
    performance_score: float = 0.0
    confidence: float = 0.0  # Based on sample size
    last_updated: datetime = field(default_factory=datetime.utcnow)
    
    def update_metrics(self, trade_result: Dict):
        """Update performance metrics with new trade result"""
        self.total_trades += 1
        
        # Update win rate
        if trade_result.get('profit', 0) > 0:
            self.win_rate = (self.win_rate * (self.total_trades - 1) + 1.0) / self.total_trades
        else:
            self.win_rate = (self.win_rate * (self.total_trades - 1)) / self.total_trades
        
        # Update other metrics (simplified - would be more complex in practice)
        self.total_return += trade_result.get('return_pct', 0.0)
        self.last_updated = datetime.utcnow()
        
        # Update confidence (increases with more trades, up to 1.0)
        self.confidence = min(1.0, self.total_trades / 100.0)
    
    def calculate_performance_score(self) -> float:
        """Calculate overall performance score"""
        # Weighted combination of metrics
        score = (
            self.sharpe_ratio * 0.30 +
            self.profit_factor * 0.25 +
            self.win_rate * 0.20 +
            (1.0 - min(abs(self.max_drawdown), 1.0)) * 0.15 +
            min(self.total_return, 1.0) * 0.10
        )
        
        # Weight by confidence
        score *= self.confidence
        
        self.performance_score = max(score, 0.0)
        return self.performance_score


@dataclass
class MetaOptimizerResult:
    """Result from meta-optimizer"""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    
    # Current best parameters
    best_parameters: Dict[str, float] = field(default_factory=dict)
    ensemble_parameters: Dict[str, float] = field(default_factory=dict)
    
    # Performance tracking
    tracked_parameter_sets: int = 0
    best_performance_score: float = 0.0
    
    # Learning status
    learning_rate: float = 0.1
    exploration_rate: float = 0.2
    
    # Summary
    summary: str = ""


class MetaLearningOptimizer:
    """
    Meta-learning parameter optimization system
    
    Automatically tunes strategy parameters by:
    1. Tracking performance of different parameter sets
    2. Learning which parameters work best
    3. Adapting parameters based on recent performance
    4. Balancing exploration (trying new params) vs exploitation (using best params)
    """
    
    def __init__(self, config: Dict = None):
        """
        Initialize Meta-Learning Optimizer
        
        Args:
            config: Optional configuration dictionary
        """
        self.config = config or {}
        
        # Learning parameters
        self.learning_rate = self.config.get('learning_rate', 0.10)
        self.exploration_rate = self.config.get('exploration_rate', 0.20)
        self.min_confidence_threshold = self.config.get('min_confidence', 0.30)
        
        # Decay rates
        self.exploration_decay = self.config.get('exploration_decay', 0.95)
        self.learning_rate_decay = self.config.get('learning_rate_decay', 0.98)
        
        # Performance tracking
        self.parameter_performance: Dict[str, ParameterPerformance] = {}
        self.performance_history = deque(maxlen=1000)
        
        # Current best
        self.best_parameters: Optional[Dict[str, float]] = None
        self.best_performance_score: float = 0.0
        
        # Parameter search space (from genetic config)
        try:
            from bot.meta_ai.evolution_config import PARAMETER_SEARCH_SPACE
            self.search_space = PARAMETER_SEARCH_SPACE
        except ImportError:
            try:
                from meta_ai.evolution_config import PARAMETER_SEARCH_SPACE
                self.search_space = PARAMETER_SEARCH_SPACE
            except ImportError:
                logger.warning("Evolution config not found, using default search space")
                self.search_space = self._get_default_search_space()
        
        # Ensemble parameters (weighted average of top performers)
        self.ensemble_parameters: Optional[Dict[str, float]] = None
        self.ensemble_size = self.config.get('ensemble_size', 5)
        
        logger.info("🧠 Meta-Learning Optimizer initialized (God Mode)")
        logger.info(f"   Learning rate: {self.learning_rate:.2%}")
        logger.info(f"   Exploration rate: {self.exploration_rate:.2%}")
        logger.info(f"   Ensemble size: {self.ensemble_size}")
    
    def get_parameters(self, use_ensemble: bool = False) -> Dict[str, float]:
        """
        Get current best parameters or ensemble parameters
        
        Args:
            use_ensemble: If True, return ensemble parameters
        
        Returns:
            Parameter dictionary
        """
        # Decide whether to explore or exploit
        if np.random.random() < self.exploration_rate:
            # Explore: Generate new parameters
            params = self._generate_exploration_parameters()
            logger.debug(f"🔍 Exploring new parameters (exploration_rate={self.exploration_rate:.2%})")
        else:
            # Exploit: Use best known parameters
            if use_ensemble and self.ensemble_parameters is not None:
                params = self.ensemble_parameters
                logger.debug("🎯 Using ensemble parameters")
            elif self.best_parameters is not None:
                params = self.best_parameters
                logger.debug("🎯 Using best parameters")
            else:
                # No history yet, generate random
                params = self._generate_random_parameters()
                logger.debug("🎲 No history, using random parameters")
        
        return params
    
    def update_performance(
        self,
        parameters: Dict[str, float],
        trade_result: Dict,
    ):
        """
        Update performance tracking with trade result
        
        Args:
            parameters: Parameter set used for this trade
            trade_result: Trade result dictionary
        """
        # Create parameter ID (hash of parameter values)
        param_id = self._parameter_id(parameters)
        
        # Get or create performance tracker
        if param_id not in self.parameter_performance:
            self.parameter_performance[param_id] = ParameterPerformance(
                parameter_id=param_id,
                parameters=parameters.copy(),
            )
        
        perf = self.parameter_performance[param_id]
        
        # Update metrics
        perf.update_metrics(trade_result)
        perf.calculate_performance_score()
        
        # Add to history
        self.performance_history.append({
            'parameter_id': param_id,
            'parameters': parameters,
            'trade_result': trade_result,
            'performance_score': perf.performance_score,
            'timestamp': datetime.utcnow(),
        })
        
        # Update best parameters if this is better
        if perf.performance_score > self.best_performance_score and perf.confidence >= self.min_confidence_threshold:
            self.best_parameters = parameters.copy()
            self.best_performance_score = perf.performance_score
            logger.info(
                f"✨ New best parameters found! Score: {perf.performance_score:.4f} "
                f"(confidence: {perf.confidence:.2%})"
            )
        
        # Update ensemble parameters
        self._update_ensemble_parameters()
        
        # Decay exploration rate (gradually shift from exploration to exploitation)
        self.exploration_rate *= self.exploration_decay
        self.exploration_rate = max(self.exploration_rate, 0.05)  # Keep at least 5%
        
        logger.debug(
            f"📊 Updated performance for parameter set {param_id[:8]}: "
            f"score={perf.performance_score:.4f}, "
            f"trades={perf.total_trades}, "
            f"confidence={perf.confidence:.2%}"
        )
    
    def _update_ensemble_parameters(self):
        """Update ensemble parameters from top performers"""
        # Get top performers (by performance score)
        performers = [
            perf for perf in self.parameter_performance.values()
            if perf.confidence >= self.min_confidence_threshold
        ]
        
        if not performers:
            return
        
        # Sort by performance score
        performers.sort(key=lambda p: p.performance_score, reverse=True)
        
        # Take top N
        top_performers = performers[:self.ensemble_size]
        
        # Calculate weighted average (weighted by performance score)
        total_weight = sum(p.performance_score for p in top_performers)
        
        if total_weight == 0:
            return
        
        # Get all parameter keys
        param_keys = list(top_performers[0].parameters.keys())
        
        # Calculate weighted average for each parameter
        ensemble = {}
        for key in param_keys:
            weighted_sum = sum(
                p.parameters[key] * p.performance_score
                for p in top_performers
            )
            ensemble[key] = weighted_sum / total_weight
        
        self.ensemble_parameters = ensemble
        
        logger.debug(
            f"📊 Ensemble updated from {len(top_performers)} top performers "
            f"(avg score: {np.mean([p.performance_score for p in top_performers]):.4f})"
        )
    
    def _generate_exploration_parameters(self) -> Dict[str, float]:
        """
        Generate parameters for exploration
        
        Strategy: Perturb best known parameters or generate random
        """
        if self.best_parameters is not None:
            # Perturb best parameters
            params = {}
            for key, value in self.best_parameters.items():
                if key not in self.search_space:
                    params[key] = value
                    continue
                
                # Get search space bounds
                min_val, max_val = self.search_space[key]
                
                # Add Gaussian noise scaled by learning rate
                noise_scale = (max_val - min_val) * self.learning_rate
                perturbed = value + np.random.normal(0, noise_scale)
                
                # Clip to bounds
                params[key] = np.clip(perturbed, min_val, max_val)
            
            return params
        else:
            # No best parameters yet, generate random
            return self._generate_random_parameters()
    
    def _generate_random_parameters(self) -> Dict[str, float]:
        """Generate random parameters from search space"""
        params = {}
        for key, (min_val, max_val) in self.search_space.items():
            params[key] = np.random.uniform(min_val, max_val)
        return params
    
    def _parameter_id(self, parameters: Dict[str, float]) -> str:
        """Keep the same tracker across process restarts."""
        return _stable_parameter_id(parameters)

    def _get_default_search_space(self) -> Dict[str, Tuple[float, float]]:
        """Default parameter search space"""
        return {
            'min_signal_score': (2.0, 5.0),
            'min_adx': (15.0, 30.0),
            'volume_threshold': (0.3, 0.7),
            'atr_stop_multiplier': (1.0, 2.5),
            'min_position_pct': (0.01, 0.05),
            'max_position_pct': (0.03, 0.10),
        }
    
    def get_status(self) -> MetaOptimizerResult:
        """Get current optimizer status"""
        result = MetaOptimizerResult(
            best_parameters=self.best_parameters or {},
            ensemble_parameters=self.ensemble_parameters or {},
            tracked_parameter_sets=len(self.parameter_performance),
            best_performance_score=self.best_performance_score,
            learning_rate=self.learning_rate,
            exploration_rate=self.exploration_rate,
        )
        
        # Generate summary
        result.summary = self._generate_summary(result)
        
        return result
    
    def _generate_summary(self, result: MetaOptimizerResult) -> str:
        """Generate human-readable summary"""
        lines = [
            "Meta-Learning Optimizer Status:",
            f"  Tracked parameter sets: {result.tracked_parameter_sets}",
            f"  Best performance score: {result.best_performance_score:.4f}",
            f"  Learning rate: {result.learning_rate:.2%}",
            f"  Exploration rate: {result.exploration_rate:.2%}",
            "",
        ]
        
        if result.best_parameters:
            lines.append("Best Parameters:")
            for key, value in result.best_parameters.items():
                lines.append(f"  {key}: {value:.4f}")
        
        return "\n".join(lines)
    
    def save_state(self, filepath: str):
        """Save versioned data without an executable serialization format."""
        rows = {key: {**asdict(record), "last_updated": record.last_updated.isoformat()}
                for key, record in self.parameter_performance.items()}
        history = [{**row, "timestamp": row["timestamp"].isoformat()} for row in self.performance_history]
        snapshot = {
            "schema_version": 1,
            "parameter_performance": rows,
            "performance_history": history,
            "best_parameters": self.best_parameters,
            "best_performance_score": self.best_performance_score,
            "ensemble_parameters": self.ensemble_parameters,
            "exploration_rate": self.exploration_rate,
            "learning_rate": self.learning_rate,
        }
        encoded = json.dumps(snapshot, allow_nan=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > _STATE_MAX_BYTES:
            raise ValueError("optimizer_state_too_large")
        _validated_state(json.loads(encoded))
        # Authenticated atomic envelope when a key is configured (always, in protected mode);
        # otherwise the unchanged strict-JSON file written by Devin's implementation.
        authenticated_snapshot.write_state(str(filepath), _STATE_PURPOSE, _STATE_SCHEMA, self._state_context(),
                                           encoded.encode("utf-8"), _STATE_MAX_BYTES)
        logger.info("Saved meta-optimizer state")

    def _state_context(self) -> str:
        return getattr(self, "state_context", None) or authenticated_snapshot.default_context()

    def load_state(self, filepath: str, *, allow_reseal: bool = True) -> bool:
        """Authenticate and parse ONE bounded byte string; refuse anything unauthenticated in protected mode."""
        try:
            loaded = authenticated_snapshot.read_state(str(filepath), _STATE_PURPOSE, _STATE_SCHEMA,
                                                       self._state_context(), _STATE_MAX_BYTES)
        except FileNotFoundError:
            logger.warning("Meta-optimizer state rejected; keeping current state")
            return False
        except authenticated_snapshot.SnapshotError as exc:
            logger.error("Meta-optimizer snapshot refused by integrity check (%s); keeping current state", exc.reason)
            return False
        if not self.load_state_bytes(loaded.payload):
            return False
        if loaded.rotate and allow_reseal:  # only re-seal a snapshot outside frozen runtime
            try:
                self.save_state(filepath)
            except (OSError, ValueError, authenticated_snapshot.SnapshotError):
                logger.error("Meta-optimizer snapshot could not be re-sealed after key rotation")
        return True

    def load_state_bytes(self, raw: bytes) -> bool:
        """Validate a complete snapshot before replacing any active state."""
        try:
            if len(raw) > _STATE_MAX_BYTES:
                raise ValueError("optimizer_state_too_large")
            state = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_finite_number,
                               parse_float=lambda value: _finite_number(float(value)))
            records, history, best, score, ensemble, exploration, learning = _validated_state(state)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            logger.warning("Meta-optimizer state rejected; keeping current state")
            return False
        self.parameter_performance = records
        self.performance_history = history
        self.best_parameters = best
        self.best_performance_score = score
        self.ensemble_parameters = ensemble
        self.exploration_rate = exploration
        self.learning_rate = learning
        logger.info("Restored meta-optimizer state")
        return True


_STATE_MAX_BYTES = 16 * 1024 * 1024
_STATE_PURPOSE = "meta_optimizer"
_STATE_SCHEMA = 1
_METRICS = ("win_rate", "profit_factor", "sharpe_ratio", "max_drawdown", "total_return",
            "performance_score", "confidence")


def _finite_number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid_optimizer_number")
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_optimizer_field")
        result[key] = value
    return result


def _parameters(value):
    if not isinstance(value, dict):
        raise ValueError("invalid_optimizer_parameters")
    return {name: _finite_number(number) for name, number in value.items()}


def _stable_parameter_id(parameters):
    # Retain the existing six-decimal grouping, with unambiguous framing.
    canonical = json.dumps([(key, f"{value:.6f}") for key, value in sorted(parameters.items())],
                           ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validated_state(state):
    if not isinstance(state, dict) or set(state) != {
        "schema_version", "parameter_performance", "performance_history", "best_parameters",
        "best_performance_score", "ensemble_parameters", "exploration_rate", "learning_rate",
    } or type(state["schema_version"]) is not int or state["schema_version"] != 1:
        raise ValueError("invalid_optimizer_schema")
    if not isinstance(state["parameter_performance"], dict):
        raise ValueError("invalid_optimizer_records")
    records = {}
    for key, record in state["parameter_performance"].items():
        if not isinstance(record, dict) or set(record) != {
            "parameter_id", "parameters", "total_trades", "last_updated", *_METRICS,
        } or record["parameter_id"] != key or type(record["total_trades"]) is not int or record["total_trades"] < 0:
            raise ValueError("invalid_optimizer_record")
        params = _parameters(record["parameters"])
        if _stable_parameter_id(params) != key:
            raise ValueError("optimizer_tracker_identity_mismatch")
        records[key] = ParameterPerformance(
            parameter_id=key, parameters=params,
            total_trades=record["total_trades"], last_updated=datetime.fromisoformat(record["last_updated"]),
            **{name: _finite_number(record[name]) for name in _METRICS},
        )
    history = state["performance_history"]
    if not isinstance(history, list) or len(history) > 1000:
        raise ValueError("invalid_optimizer_history")
    validated_history = deque(maxlen=1000)
    for row in history:
        if not isinstance(row, dict) or set(row) != {
            "parameter_id", "parameters", "trade_result", "performance_score", "timestamp",
        } or not isinstance(row["parameter_id"], str) or not isinstance(row["trade_result"], dict):
            raise ValueError("invalid_optimizer_history_row")
        params = _parameters(row["parameters"])
        if _stable_parameter_id(params) != row["parameter_id"] or row["parameter_id"] not in records:
            raise ValueError("optimizer_observation_identity_mismatch")
        validated_history.append({
            **row, "parameters": params,
            "performance_score": _finite_number(row["performance_score"]),
            "timestamp": datetime.fromisoformat(row["timestamp"]),
        })
    best, ensemble = state["best_parameters"], state["ensemble_parameters"]
    score = _finite_number(state["best_performance_score"])
    exploration, learning = map(_finite_number, (state["exploration_rate"], state["learning_rate"]))
    if not 0 <= exploration <= 1 or not 0 <= learning <= 1:
        raise ValueError("invalid_optimizer_rate")
    return (records, validated_history, None if best is None else _parameters(best), score,
            None if ensemble is None else _parameters(ensemble), exploration, learning)
