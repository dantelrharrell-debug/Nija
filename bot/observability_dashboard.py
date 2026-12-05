"""
NIJA Observability Dashboard
=============================

Central observability dashboard that aggregates metrics from all NIJA
subsystems and exposes them through:

  1. A Flask JSON API  (``/api/v1/…``)
  2. A lightweight HTML dashboard (``/dashboard``)
  3. Server-Sent Events stream (``/api/v1/stream``) for real-time updates

Metrics aggregated
------------------
- Global risk engine: exposure, drawdown, position limits
- Kill-switch status
- Strategy health scores
- Capital recycling pool
- Profit lock state
- Stress-test survival rates (last run)
- Broker health (error rates, latency)
- Alert counters

Usage (standalone)
------------------
    python bot/observability_dashboard.py            # starts on port 9090
    python bot/observability_dashboard.py --port 8080

Usage (embedded in existing Flask app)
---------------------------------------
    from bot.observability_dashboard import get_observability_dashboard
    dashboard = get_observability_dashboard()
    app.register_blueprint(dashboard.blueprint)

Environment variables
---------------------
    OBS_DASHBOARD_PORT : TCP port (default 9090)
    OBS_DASHBOARD_HOST : bind host (default 0.0.0.0)
    OBS_ALERT_WEBHOOK  : optional Slack/Discord webhook URL for critical alerts

Author: NIJA Trading Systems
Version: 1.0
Date: March 2026
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Generator, List, Optional
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

logger = logging.getLogger("nija.observability_dashboard")


class _NoAlertRedirect(HTTPRedirectHandler):
    """Do not redirect critical alert traffic to a second destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        return None


# ---------------------------------------------------------------------------
# Metric collector
# ---------------------------------------------------------------------------

class MetricCollector:
    """
    Periodically polls all available NIJA singletons and builds a consolidated
    metrics snapshot.  Missing/unavailable modules are silently skipped so the
    dashboard works even in a partially configured environment.
    """

    def __init__(self, poll_interval_sec: float = 5.0) -> None:
        self._interval = poll_interval_sec
        self._snapshot: Dict[str, Any] = {}
        self._lock = threading.RLock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._alert_queue: queue.Queue = queue.Queue(maxsize=500)

    # ------------------------------------------------------------------
    # Background poller
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="obs-collector")
        self._thread.start()
        logger.info("[ObsDashboard] Metric collector started (interval=%.1fs)", self._interval)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=10)

    def _poll_loop(self) -> None:
        while self._running:
            try:
                snapshot = self._collect()
                with self._lock:
                    self._snapshot = snapshot
                self._check_alerts(snapshot)
            except Exception as exc:
                logger.error("[ObsDashboard] Poll error: %s", exc)
            time.sleep(self._interval)

    # ------------------------------------------------------------------
    # Public snapshot access
    # ------------------------------------------------------------------

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._snapshot)

    def get_alerts(self, limit: int = 50) -> List[Dict]:
        alerts = []
        while not self._alert_queue.empty() and len(alerts) < limit:
            try:
                alerts.append(self._alert_queue.get_nowait())
            except queue.Empty:
                break
        return alerts

    # ------------------------------------------------------------------
    # Metric collection
    # ------------------------------------------------------------------

    def _collect(self) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        snap: Dict[str, Any] = {
            "collected_at": now,
            "modules": {},
        }

        # 1. Global Risk Engine
        snap["modules"]["global_risk_engine"] = self._collect_global_risk()

        # 2. Kill Switch
        snap["modules"]["kill_switch"] = self._collect_kill_switch()

        # 3. Strategy Health Monitor
        snap["modules"]["strategy_health"] = self._collect_strategy_health()

        # 4. Capital Recycling Engine
        snap["modules"]["capital_recycling"] = self._collect_capital_recycling()

        # 5. Profit Lock Engine
        snap["modules"]["profit_lock"] = self._collect_profit_lock()

        # 6. Exchange Kill Switch
        snap["modules"]["exchange_kill_switch"] = self._collect_exchange_kill_switch()

        # 7. Correlation Risk Engine
        snap["modules"]["correlation_risk"] = self._collect_correlation_risk()

        # 8. Volatility Shock Detector
        snap["modules"]["volatility_shock"] = self._collect_volatility_shock()

        # 9. Global Risk Governor
        snap["modules"]["global_risk_governor"] = self._collect_risk_governor()

        # 10. Multi-Asset Executor
        snap["modules"]["multi_asset_executor"] = self._collect_multi_asset()

        # 11. Broker health (from multi_account_broker_manager if available)
        snap["modules"]["broker_health"] = self._collect_broker_health()

        # 12. Capital Growth Throttle (drawdown/size-multiplier)
        snap["modules"]["capital_throttle"] = self._collect_capital_throttle()

        # 13. Execution Trace Viewer (signal -> fill stage traces)
        snap["modules"]["execution_trace"] = self._collect_execution_trace()

        # 14. Execution Intelligence Layer v2
        snap["modules"]["eil_v2"] = self._collect_eil_v2()

        # 15. Control Compiler Layer
        snap["modules"]["control_compiler"] = self._collect_control_compiler()

        # 16. Pipeline Funnel Counter (5-stage choke-point finder)
        snap["modules"]["pipeline_funnel"] = self._collect_pipeline_funnel()

        # 17. Live dispatch triage (activation -> authority -> signal -> broker)
        snap["modules"]["live_dispatch_triage"] = self._collect_live_dispatch_triage()

        # 18. Rejection Histogram (per-stage/reason rejection counters)
        snap["modules"]["rejection_histogram"] = self._collect_rejection_histogram()

        # 19. Scanner Funnel Tracker (per-cycle candidates baseline + scarcity classifier)
        snap["modules"]["scanner_funnel"] = self._collect_scanner_funnel()

        # Derived top-level fields for quick status bar
        snap["status"] = self._compute_top_level_status(snap["modules"])

        return snap

    # ------------------------------------------------------------------
    # Per-module collectors
    # ------------------------------------------------------------------

    def _collect_global_risk(self) -> Dict:
        try:
            from bot.global_risk_engine import get_global_risk_engine
            engine = get_global_risk_engine()
            exposure = engine.get_portfolio_exposure() if hasattr(engine, "get_portfolio_exposure") else {}
            return {"available": True, "exposure": exposure}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_kill_switch(self) -> Dict:
        try:
            from bot.kill_switch import get_kill_switch  # type: ignore
            ks = get_kill_switch()
            return {
                "available": True,
                "is_triggered": getattr(ks, "is_triggered", False),
                "reason": getattr(ks, "trigger_reason", None),
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_strategy_health(self) -> Dict:
        try:
            from bot.strategy_health_monitor import get_strategy_health_monitor
            monitor = get_strategy_health_monitor()
            all_health = {}
            if hasattr(monitor, "_strategies"):
                for name in monitor._strategies:
                    h = monitor.get_health(name)
                    all_health[name] = {
                        "level": h.level.value if hasattr(h, "level") else str(h),
                        "score": getattr(h, "composite_score", None),
                    }
            return {"available": True, "strategies": all_health}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_capital_recycling(self) -> Dict:
        try:
            from bot.capital_recycling_engine import get_capital_recycling_engine
            engine = get_capital_recycling_engine()
            status = engine.get_status()
            return {
                "available": True,
                "pool_usd": status.get("pool_usd"),
                "allocation_pcts": status.get("allocation_pcts", {}),
                "last_allocations": status.get("last_allocations", {}),
                "last_allocation_regime": status.get("last_allocation_regime", ""),
                "last_allocation_ts": status.get("last_allocation_ts", ""),
                "rebalance_interval_hours": status.get("rebalance_interval_hours"),
                "weights_computed_at": status.get("weights_computed_at", ""),
                "next_rebalance_ts": status.get("next_rebalance_ts", ""),
                "throttle_multiplier": status.get("throttle_multiplier", 1.0),
                "throttle_label": status.get("throttle_label", "UNRESTRICTED"),
                "throttle_drawdown_pct": status.get("throttle_drawdown_pct", 0.0),
                "strategy_health_factors": status.get("strategy_health_factors", {}),
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_capital_throttle(self) -> Dict:
        try:
            from bot.capital_growth_throttle import get_capital_growth_throttle
            throttle = get_capital_growth_throttle()
            # Use get_status() if available (growth-velocity implementation)
            if hasattr(throttle, "get_status"):
                status = throttle.get_status()
                return {"available": True, **status}
            # Fallback for drawdown-based implementation
            state = throttle.state
            return {
                "available": True,
                "throttle_level": getattr(state, "label", "UNKNOWN"),
                "current_multiplier": getattr(state, "multiplier", 1.0),
                "short_growth_pct": getattr(state, "drawdown_pct", 0.0),
                "long_growth_pct": 0.0,
                "throttle_reason": getattr(state, "label", ""),
                "last_updated": state.last_updated.isoformat() if state.last_updated else None,
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_execution_trace(self) -> Dict:
        try:
            from bot.signal_funnel_diagnostics import get_signal_funnel
        except ImportError:
            try:
                from signal_funnel_diagnostics import get_signal_funnel  # type: ignore[import]
            except ImportError:
                return {"available": False, "error": "signal_funnel_diagnostics unavailable"}

        try:
            funnel = get_signal_funnel()
            traces = funnel.get_execution_traces(limit=25) if hasattr(funnel, "get_execution_traces") else []
            return {
                "available": True,
                "count": len(traces),
                "latest": traces[0] if traces else None,
                "traces": traces,
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_eil_v2(self) -> Dict:
        try:
            from bot.eil_v2_dashboard_routes import collect_eil_v2_snapshot
        except ImportError:
            try:
                from eil_v2_dashboard_routes import collect_eil_v2_snapshot  # type: ignore[import]
            except ImportError:
                return {"available": False, "error": "eil_v2_dashboard_routes unavailable"}
        try:
            return collect_eil_v2_snapshot()
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_control_compiler(self) -> Dict:
        try:
            from bot.control_compiler import get_control_compiler
        except ImportError:
            try:
                from control_compiler import get_control_compiler  # type: ignore[import]
            except ImportError:
                return {"available": False, "error": "control_compiler unavailable"}
        try:
            return get_control_compiler().get_health()
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_pipeline_funnel(self) -> Dict:
        try:
            from bot.pipeline_funnel import get_pipeline_funnel
        except ImportError:
            try:
                from pipeline_funnel import get_pipeline_funnel  # type: ignore[import]
            except ImportError:
                return {"available": False, "error": "pipeline_funnel unavailable"}
        try:
            summary = get_pipeline_funnel().get_summary()
            return {"available": True, **summary}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_rejection_histogram(self) -> Dict:
        """Return rejection histogram summary for the observability snapshot."""
        try:
            from bot.rejection_histogram import get_rejection_histogram
        except ImportError:
            try:
                from rejection_histogram import get_rejection_histogram  # type: ignore[import]
            except ImportError:
                return {"available": False, "error": "rejection_histogram unavailable"}
        try:
            summary = get_rejection_histogram().get_summary(top_n=20)
            return {"available": True, **summary}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_scanner_funnel(self) -> Dict:
        """Return scanner funnel tracker summary and rollback-signal status."""
        try:
            try:
                from bot.scanner_funnel_tracker import get_scanner_funnel_tracker
            except ImportError:
                from scanner_funnel_tracker import get_scanner_funnel_tracker  # type: ignore[import]
        except ImportError:
            return {"available": False, "error": "scanner_funnel_tracker unavailable"}
        try:
            tracker = get_scanner_funnel_tracker()
            summary = tracker.get_summary()
            rollback = tracker.check_rollback_signal()
            return {
                "available": True,
                **summary,
                "rollback_signal": rollback,
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    @staticmethod
    def _count_metric(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _classify_gate_reason(cls, reason: str) -> Optional[str]:
        if not reason:
            return None
        low = str(reason).strip().lower()
        if not low:
            return None

        if any(
            token in low
            for token in (
                "shadow-only",
                "shadow_only",
                "no_execution_authority",
                "nija_exp_live_mode",
                "exploration_live_mode",
            )
        ):
            return "exploration_shadow_mode"
        if any(token in low for token in ("below minimum", "min_balance_to_trade", "minimum balance to trade")):
            return "capital_minimum_balance"
        if any(token in low for token in ("confidence", "k_confidence")):
            return "signal_confidence_thresholds"
        if any(token in low for token in ("adx", "volatility_explosion", "regime_gate")):
            return "adx_volatility_gating"
        if any(token in low for token in ("cooldown", "recovery_controller")):
            return "cooldown_windows"
        if any(token in low for token in ("throttle", "rate_limit", "rate-limit", "ack_timeout")):
            return "execution_throttles"
        if any(token in low for token in ("position_limit", "position limit", "max_position", "atomic_position_cap")):
            return "position_limits"
        if any(token in low for token in ("trade_per_hour", "trades_per_hour", "hour_cap", "hf_cap", "hft_cap")):
            return "hf_trade_per_hour_cap"
        if any(token in low for token in ("liquidity", "spread", "slippage", "orderbook", "market_quality")):
            return "orderbook_liquidity_filters"
        if any(token in low for token in ("no_trade", "no-trade", "hold", "scan_complete_no_signal")):
            return "strategy_no_trade_conditions"
        return None

    @classmethod
    def _infer_signal_gate_blocker(cls, signal_payload: Dict[str, Any], compiler_payload: Dict[str, Any]) -> Optional[str]:
        rejection_reasons = compiler_payload.get("rejection_reasons", {}) if isinstance(compiler_payload, dict) else {}
        if isinstance(rejection_reasons, dict):
            for reason_key, count in rejection_reasons.items():
                if cls._count_metric(count) <= 0:
                    continue
                inferred = cls._classify_gate_reason(str(reason_key))
                if inferred is not None:
                    return inferred

        aggregate = signal_payload.get("aggregate", {}) if isinstance(signal_payload, dict) else {}
        seen = cls._count_metric(aggregate.get("signals_seen"))
        conf_pass = cls._count_metric(aggregate.get("confidence_pass"))
        adx_pass = cls._count_metric(aggregate.get("adx_pass"))
        volume_pass = cls._count_metric(aggregate.get("volume_pass"))
        ai_gate_pass = cls._count_metric(aggregate.get("ai_gate_pass"))

        if seen > 0 and conf_pass <= 0:
            return "signal_confidence_thresholds"
        if conf_pass > 0 and adx_pass <= 0:
            return "adx_volatility_gating"
        if adx_pass > 0 and volume_pass <= 0:
            return "orderbook_liquidity_filters"
        if volume_pass > 0 and ai_gate_pass <= 0:
            return "strategy_no_trade_conditions"
        return None

    @classmethod
    def _infer_trace_gate_blocker(cls, traces: List[Dict[str, Any]]) -> Optional[str]:
        if not traces:
            return None
        for trace in traces:
            if str(trace.get("status") or "").lower() != "rejected":
                continue
            terminal_reason = str(trace.get("terminal_reason") or "")
            inferred = cls._classify_gate_reason(terminal_reason)
            if inferred is not None:
                return inferred
            stages = trace.get("stages", {}) if isinstance(trace.get("stages"), dict) else {}
            for stage_name in ("ecel", "broker", "ai_gate", "signal"):
                stage = stages.get(stage_name) if isinstance(stages, dict) else None
                if not isinstance(stage, dict):
                    continue
                stage_reason = str(stage.get("reason") or "")
                inferred = cls._classify_gate_reason(stage_reason)
                if inferred is not None:
                    return inferred
        return None

    @classmethod
    def _resolve_first_blocking_gate(
        cls,
        *,
        lifecycle_phase: str,
        runtime_state_payload: Dict[str, Any],
        readiness_proof_payload: Dict[str, Any],
        decision_payload: Dict[str, Any],
        validator_trace_payload: Dict[str, Any],
        pipeline_payload: Dict[str, Any],
        inferred_signal_gate: Optional[str],
        inferred_execution_gate: Optional[str],
    ) -> str:
        first_blocker: Optional[str] = None

        if readiness_proof_payload.get("available"):
            readiness_gate = str(readiness_proof_payload.get("first_blocking_gate") or "").strip()
            if readiness_gate and readiness_gate.lower() != "none":
                first_blocker = readiness_gate

        if first_blocker is None and runtime_state_payload.get("available"):
            trading_state = str(runtime_state_payload.get("trading_state") or "").strip().upper()
            activation_committed = runtime_state_payload.get("activation_committed")
            if lifecycle_phase == "WARM" and (
                trading_state == "LIVE_PENDING_CONFIRMATION" or activation_committed is False
            ):
                first_blocker = "fsm.activation_completion"

        if first_blocker is None and decision_payload.get("available") and not decision_payload.get("allowed", False):
            gate = decision_payload.get("first_failed_gate") or "unknown"
            reason = (
                decision_payload.get("decision", {}).get("reason")
                if isinstance(decision_payload.get("decision"), dict)
                else ""
            )
            first_blocker = f"{lifecycle_phase}:can_execute:{gate}:{reason or 'blocked'}"

        if (
            first_blocker is None
            and validator_trace_payload.get("available")
            and isinstance(validator_trace_payload.get("latest"), dict)
        ):
            latest = validator_trace_payload.get("latest", {})
            if str(latest.get("decision") or "").upper() == "BLOCK":
                gate = str(latest.get("first_failed_gate") or "").strip() or "unknown"
                reason = str(latest.get("reason_code") or latest.get("reason_detail") or "").strip() or "blocked"
                first_blocker = f"{lifecycle_phase}:validator:{gate}:{reason}"

        if first_blocker is None and pipeline_payload.get("available"):
            counts = pipeline_payload.get("stage_counts", {})
            generated = cls._count_metric(counts.get("signals_generated"))
            approved = cls._count_metric(counts.get("signals_approved"))
            risk_passed = cls._count_metric(counts.get("risk_passed"))
            attempted = cls._count_metric(counts.get("execution_attempted"))
            routed = cls._count_metric(counts.get("orders_routed"))
            if generated <= 0:
                first_blocker = f"{lifecycle_phase}:strategy:no_signals_generated"
            elif approved <= 0:
                blocker = inferred_signal_gate or "signals_rejected_before_approval"
                first_blocker = f"{lifecycle_phase}:strategy:{blocker}"
            elif risk_passed <= 0:
                blocker = inferred_execution_gate or "blocked_before_risk_passed"
                first_blocker = f"{lifecycle_phase}:risk:{blocker}"
            elif attempted <= 0:
                first_blocker = f"{lifecycle_phase}:execution:dispatch_not_attempted"
            elif routed <= 0:
                first_blocker = f"{lifecycle_phase}:broker:no_ack_or_order_route"

        return first_blocker or "none_detected"

    def _collect_live_dispatch_triage(self) -> Dict:
        """Collect a consolidated live-dispatch triage snapshot."""
        triage: Dict[str, Any] = {
            "available": True,
            "key_log_markers": [
                "[AUTO_ACTIVATE BLOCKED]",
                "COMMIT_ACTIVATION_INVARIANT",
                "ExecutionDecision(stage=",
                "ENTRY REJECTED",
                "ExecutionAuthority reject",
                "ExecutionPipeline: ACK timeout",
                "[HeartbeatTrade] submit=",
            ],
        }

        def _coerce_bool(value: Any) -> bool:
            return bool(value)

        def _first_gate_failure(decision_payload: Dict[str, Any]) -> Optional[str]:
            gate_order = [
                ("lifecycle.phase", "lifecycle_phase"),
                ("state.live_active", "state_live_active"),
                ("lease.valid", "lease_valid"),
                ("lease.generation_current", "lease_generation_current"),
                ("nonce.authority", "nonce_ready"),
                ("heartbeat.fresh", "heartbeat_fresh"),
                ("heartbeat.stage_sufficient", "heartbeat_stage_sufficient"),
                ("broker.health_ok", "broker_health_ok"),
                ("circuit_breaker.closed", "circuit_breaker_closed"),
                ("dispatch.enabled", "dispatch_enabled"),
                ("stability.allowed", "stability_allowed"),
            ]
            for gate_name, field_name in gate_order:
                if field_name == "lifecycle_phase":
                    # lifecycle_phase blocks when its value is not "LIVE"
                    phase_val = decision_payload.get("lifecycle_phase", "BOOT")
                    if phase_val != "LIVE":
                        return gate_name
                    continue
                if field_name in decision_payload and not _coerce_bool(decision_payload.get(field_name)):
                    return gate_name
            return None

        def _stage_count(summary: Dict[str, Any], stage_name: str) -> int:
            stages = summary.get("stages", []) if isinstance(summary, dict) else []
            for stage in stages:
                if str(stage.get("stage")) == stage_name:
                    try:
                        return int(stage.get("count", 0) or 0)
                    except (TypeError, ValueError):
                        return 0
            return 0

        state_payload: Dict[str, Any] = {"available": False}
        lifecycle_phase = "BOOT"
        try:
            from bot.trading_state_machine import (
                _collect_live_gate_status,
                _heartbeat_verification_status,
                get_trading_state_machine,
            )

            sm = get_trading_state_machine()
            state_obj = sm.get_current_state() if hasattr(sm, "get_current_state") else None
            current_state = getattr(state_obj, "value", str(state_obj or "UNKNOWN"))
            activation_committed = bool(sm.activation_committed()) if hasattr(sm, "activation_committed") else None
            authority_snapshot = (
                sm.get_execution_authority_snapshot()
                if hasattr(sm, "get_execution_authority_snapshot")
                else {}
            )
            heartbeat_ok, heartbeat_err, heartbeat_meta = _heartbeat_verification_status()
            live_gate_status = _collect_live_gate_status()
            runtime_lifecycle_phase = str(
                (
                    authority_snapshot.get("runtime_lifecycle_phase")
                    if isinstance(authority_snapshot, dict)
                    else ""
                )
                or "BOOT"
            ).strip().upper()
            if runtime_lifecycle_phase in {"BOOT", "WARM", "LIVE"}:
                lifecycle_phase = runtime_lifecycle_phase
            state_payload = {
                "available": True,
                "trading_state": current_state,
                "activation_committed": activation_committed,
                "lifecycle_phase": lifecycle_phase,
                "execution_authority_snapshot": authority_snapshot,
                "heartbeat_verification": {
                    "ok": heartbeat_ok,
                    "error": heartbeat_err,
                    "meta": heartbeat_meta,
                },
                "live_gate_status": live_gate_status,
            }
        except Exception as exc:
            state_payload = {"available": False, "error": str(exc)}
        triage["runtime_state"] = state_payload
        triage["lifecycle_phase"] = lifecycle_phase

        readiness_proof_payload: Dict[str, Any] = {"available": False}
        try:
            try:
                from bot.startup_coordinator import get_startup_coordinator
            except ImportError:
                from startup_coordinator import get_startup_coordinator  # type: ignore[import]
            try:
                from bot.runtime_mode import resolve_runtime_mode
            except ImportError:
                from runtime_mode import resolve_runtime_mode  # type: ignore[import]
            runtime_mode = resolve_runtime_mode()
            activation_intent = bool(getattr(runtime_mode, "is_live", False))
            trading_state_for_proof = "UNKNOWN"
            if isinstance(state_payload, dict) and state_payload.get("available"):
                trading_state_for_proof = str(state_payload.get("trading_state") or "UNKNOWN")
            startup_coordinator = get_startup_coordinator()
            startup_snapshot = startup_coordinator.build_snapshot(
                trading_state=trading_state_for_proof,
                activation_intent=activation_intent,
            )
            readiness_proof = startup_coordinator.evaluate_system_readiness_proof(startup_snapshot)
            readiness_proof_payload = {
                "available": True,
                "proof": readiness_proof.as_dict(),
                "first_blocking_gate": readiness_proof.first_blocking_gate,
                "passed": bool(readiness_proof.passed),
                "snapshot_version": int(startup_snapshot.snapshot_version),
                "global_epoch": int(startup_snapshot.global_epoch),
            }
        except Exception as exc:
            readiness_proof_payload = {"available": False, "error": str(exc)}
        triage["system_readiness_proof"] = readiness_proof_payload

        decision_payload: Dict[str, Any] = {"available": False}
        try:
            from bot.execution_authority_context import can_execute

            decision = can_execute()
            if hasattr(decision, "__dataclass_fields__"):
                decision_data = {
                    key: getattr(decision, key)
                    for key in getattr(decision, "__dataclass_fields__", {}).keys()
                }
            else:
                decision_data = dict(getattr(decision, "__dict__", {}))
            gate_failure = _first_gate_failure(decision_data)
            decision_payload = {
                "available": True,
                "decision": decision_data,
                "first_failed_gate": gate_failure,
                "allowed": bool(decision_data.get("allowed")),
            }
        except Exception as exc:
            decision_payload = {"available": False, "error": str(exc)}
        triage["can_execute"] = decision_payload

        validator_trace_payload: Dict[str, Any] = {"available": False}
        try:
            from bot.execution_authority_context import get_pretrade_execution_validator_traces

            validator_rows = get_pretrade_execution_validator_traces(limit=25)
            validator_trace_payload = {
                "available": True,
                "count": len(validator_rows),
                "latest": validator_rows[0] if validator_rows else None,
            }
        except Exception as exc:
            validator_trace_payload = {"available": False, "error": str(exc)}
        triage["pretrade_validator_trace"] = validator_trace_payload

        compiler_payload: Dict[str, Any] = {"available": False}
        try:
            from bot.control_compiler import get_control_compiler

            health = get_control_compiler().get_health()
            compiler_payload = {
                "available": True,
                "accepted": health.get("accepted"),
                "rejected": health.get("rejected"),
                "rejection_reasons": health.get("rejection_reasons", {}),
                "execution_drop_counts": health.get("execution_drop_counts", {}),
                "bootstrap_pass": health.get("bootstrap_pass", {}),
            }
        except Exception as exc:
            compiler_payload = {"available": False, "error": str(exc)}
        triage["control_compiler"] = compiler_payload

        signal_payload: Dict[str, Any] = {"available": False}
        try:
            from bot.signal_funnel_diagnostics import get_signal_funnel

            stats = get_signal_funnel().get_all_stats()
            aggregate = {
                "pairs_tracked": len(stats),
                "signals_seen": sum(int(getattr(s, "signals_seen", 0) or 0) for s in stats),
                "confidence_pass": sum(int(getattr(s, "confidence_pass", 0) or 0) for s in stats),
                "adx_pass": sum(int(getattr(s, "adx_pass", 0) or 0) for s in stats),
                "volume_pass": sum(int(getattr(s, "volume_pass", 0) or 0) for s in stats),
                "ai_gate_pass": sum(int(getattr(s, "ai_gate_pass", 0) or 0) for s in stats),
                "execution_pass": sum(int(getattr(s, "execution_pass", 0) or 0) for s in stats),
            }
            signal_payload = {"available": True, "aggregate": aggregate}
        except Exception as exc:
            signal_payload = {"available": False, "error": str(exc)}
        triage["signal_funnel"] = signal_payload

        pipeline_payload: Dict[str, Any] = {"available": False}
        traces_payload: Dict[str, Any] = {"available": False}
        trace_rows: List[Dict[str, Any]] = []
        try:
            from bot.pipeline_funnel import get_pipeline_funnel

            summary = get_pipeline_funnel().get_summary()
            generated = _stage_count(summary, "signals_generated")
            approved = _stage_count(summary, "signals_approved")
            risk_passed = _stage_count(summary, "risk_passed")
            attempted = _stage_count(summary, "execution_attempted")
            routed = _stage_count(summary, "orders_routed")
            ack_rate_pct = round((routed / attempted) * 100.0, 2) if attempted > 0 else None
            pipeline_payload = {
                "available": True,
                "summary": summary,
                "stage_counts": {
                    "signals_generated": generated,
                    "signals_approved": approved,
                    "risk_passed": risk_passed,
                    "execution_attempted": attempted,
                    "orders_routed": routed,
                },
                "ack_rate_pct": ack_rate_pct,
            }
        except Exception as exc:
            pipeline_payload = {"available": False, "error": str(exc)}
        triage["pipeline_funnel"] = pipeline_payload

        try:
            from bot.signal_funnel_diagnostics import get_signal_funnel

            traces = get_signal_funnel().get_execution_traces(limit=25)
            trace_rows = list(traces or [])
            broker_stage_outcomes: Dict[str, int] = {}
            for trace in traces:
                stages = trace.get("stages", {}) if isinstance(trace, dict) else {}
                broker = stages.get("broker", {}) if isinstance(stages, dict) else {}
                outcome = str((broker or {}).get("outcome") or "").strip().lower()
                if outcome:
                    broker_stage_outcomes[outcome] = broker_stage_outcomes.get(outcome, 0) + 1
            traces_payload = {
                "available": True,
                "count": len(traces),
                "latest": traces[0] if traces else None,
                "broker_stage_outcomes": broker_stage_outcomes,
            }
        except Exception as exc:
            traces_payload = {"available": False, "error": str(exc)}
        triage["execution_trace"] = traces_payload

        inferred_signal_gate = self._infer_signal_gate_blocker(signal_payload, compiler_payload)
        inferred_execution_gate = self._infer_trace_gate_blocker(trace_rows)
        likely_gates: List[str] = []
        for gate in (inferred_signal_gate, inferred_execution_gate):
            if gate and gate not in likely_gates:
                likely_gates.append(gate)
        triage["likely_execution_gates"] = likely_gates

        triage["first_blocking_gate"] = self._resolve_first_blocking_gate(
            lifecycle_phase=lifecycle_phase,
            runtime_state_payload=state_payload,
            readiness_proof_payload=readiness_proof_payload,
            decision_payload=decision_payload,
            validator_trace_payload=validator_trace_payload,
            pipeline_payload=pipeline_payload,
            inferred_signal_gate=inferred_signal_gate,
            inferred_execution_gate=inferred_execution_gate,
        )
        return triage

    def _collect_profit_lock(self) -> Dict:
        try:
            from bot.profit_lock_engine import get_profit_lock_engine
            engine = get_profit_lock_engine()
            positions = getattr(engine, "_positions", {})
            return {
                "available": True,
                "tracked_positions": len(positions),
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_exchange_kill_switch(self) -> Dict:
        try:
            from bot.exchange_kill_switch import get_exchange_kill_switch_protector
            eks = get_exchange_kill_switch_protector()
            gates = {}
            if hasattr(eks, "_gates"):
                for name, gate in eks._gates.items():
                    gates[name] = {
                        "status": getattr(gate, "status", "unknown"),
                        "value": getattr(gate, "current_value", None),
                    }
            return {"available": True, "gates": gates}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_correlation_risk(self) -> Dict:
        try:
            from bot.correlation_risk_engine import get_correlation_risk_engine
            engine = get_correlation_risk_engine()
            clusters = len(getattr(engine, "_clusters", {}))
            return {"available": True, "active_clusters": clusters}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_volatility_shock(self) -> Dict:
        try:
            from bot.volatility_shock_detector import get_volatility_shock_detector
            detector = get_volatility_shock_detector()
            shock = detector.get_portfolio_shock() if hasattr(detector, "get_portfolio_shock") else {}
            return {"available": True, "portfolio_shock": shock}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_risk_governor(self) -> Dict:
        try:
            from bot.global_risk_governor import get_global_risk_governor
            gov = get_global_risk_governor()
            # Use public approve_entry API with a neutral probe signal to check gate status.
            # Falls back to private _check_all_gates if the public method is unavailable.
            if hasattr(gov, "approve_entry"):
                try:
                    probe_result = gov.approve_entry({"symbol": "_probe", "size_usd": 0.0})
                    gates_ok = bool(probe_result)
                except Exception:
                    gates_ok = None
            elif hasattr(gov, "_check_all_gates"):
                gates_ok = gov._check_all_gates()
            else:
                gates_ok = None
            return {
                "available": True,
                "all_gates_ok": gates_ok,
                "daily_loss": getattr(gov, "_daily_loss", None),
            }
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_multi_asset(self) -> Dict:
        try:
            from bot.multi_asset_executor import get_multi_asset_executor
            executor = get_multi_asset_executor()
            snap = executor.portfolio_snapshot()
            return {"available": True, **snap}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def _collect_broker_health(self) -> Dict:
        try:
            from bot.multi_account_broker_manager import multi_account_broker_manager as mgr
            result = mgr.verify_account_hierarchy() if hasattr(mgr, "verify_account_hierarchy") else {}
            return {"available": True, "hierarchy": result}
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Alert logic
    # ------------------------------------------------------------------

    def _compute_top_level_status(self, modules: Dict) -> Dict:
        kill_triggered = modules.get("kill_switch", {}).get("is_triggered", False)
        all_gates = modules.get("global_risk_governor", {}).get("all_gates_ok")

        if kill_triggered:
            level = "CRITICAL"
            message = "Kill switch is ACTIVE — trading halted"
        elif all_gates is False:
            level = "WARNING"
            message = "Risk governor gate(s) tripped"
        else:
            level = "OK"
            message = "All systems nominal"

        return {
            "level": level,
            "message": message,
            "kill_switch_active": kill_triggered,
            "risk_gates_ok": all_gates,
        }

    def _check_alerts(self, snapshot: Dict) -> None:
        status = snapshot.get("status", {})
        level = status.get("level", "OK")

        if level in ("CRITICAL", "WARNING"):
            alert = {
                "timestamp": snapshot.get("collected_at"),
                "level": level,
                "message": status.get("message", ""),
            }
            try:
                self._alert_queue.put_nowait(alert)
            except queue.Full:
                pass

            if level == "CRITICAL":
                self._send_webhook_alert(alert)

    def _send_webhook_alert(self, alert: Dict) -> None:
        url = os.getenv("OBS_ALERT_WEBHOOK", "")
        if not url:
            return
        try:
            destination = urlsplit(url)
            if (
                destination.scheme != "https" or not destination.hostname
                or destination.username is not None or destination.password is not None
                or destination.fragment or any(ord(char) < 33 or ord(char) == 127 for char in url)
            ):
                logger.warning("[ObsDashboard] Webhook destination refused")
                return
            payload = json.dumps({
                "text": f"🚨 NIJA CRITICAL: {alert['message']} at {alert['timestamp']}"
            }).encode()
            req = Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with build_opener(_NoAlertRedirect()).open(req, timeout=5):
                pass
        except Exception:
            # Webhook URLs and provider errors may carry authentication material.
            logger.warning("[ObsDashboard] Webhook delivery failed")


# ---------------------------------------------------------------------------
# Flask Blueprint
# ---------------------------------------------------------------------------

_DASHBOARD_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NIJA Observability Dashboard</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Segoe UI', system-ui, sans-serif; background: #0d1117; color: #c9d1d9; min-height: 100vh; }
  header { background: #161b22; border-bottom: 1px solid #30363d; padding: 16px 24px;
           display: flex; align-items: center; gap: 12px; }
  header h1 { font-size: 1.3rem; font-weight: 700; color: #58a6ff; }
  #status-banner { padding: 10px 24px; font-weight: 600; font-size: 0.9rem; text-align: center; }
  .ok     { background: #1a4a2e; color: #3fb950; }
  .warn   { background: #4a3800; color: #d29922; }
  .crit   { background: #4a1a1a; color: #f85149; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; padding: 20px 24px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; }
  .card h2 { font-size: 0.85rem; color: #8b949e; text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 10px; }
  .metric { display: flex; justify-content: space-between; margin: 6px 0; font-size: 0.9rem; }
  .metric .label { color: #8b949e; }
  .metric .value { color: #e6edf3; font-family: monospace; }
  .badge { display: inline-block; border-radius: 4px; padding: 2px 8px; font-size: 0.78rem; font-weight: 600; }
  .badge-ok   { background: #1a4a2e; color: #3fb950; }
  .badge-warn { background: #4a3800; color: #d29922; }
  .badge-crit { background: #4a1a1a; color: #f85149; }
  .badge-na   { background: #1c2128; color: #6e7681; }
  #last-updated { color: #6e7681; font-size: 0.78rem; margin-left: auto; }
  #alerts-section { padding: 0 24px 24px; }
  #alerts-list { background: #161b22; border: 1px solid #30363d; border-radius: 8px;
                 max-height: 200px; overflow-y: auto; }
  .alert-row { padding: 8px 12px; border-bottom: 1px solid #21262d; font-size: 0.85rem; }
  .alert-row:last-child { border-bottom: none; }
  .alert-crit { color: #f85149; } .alert-warn { color: #d29922; }
</style>
</head>
<body>
<header>
  <h1>🚀 NIJA Observability Dashboard</h1>
  <span id="last-updated">loading…</span>
</header>
<div id="status-banner" class="ok">⟳ Loading metrics…</div>
<div class="grid" id="cards-container"></div>
<div id="alerts-section">
  <h2 style="color:#8b949e;font-size:0.85rem;text-transform:uppercase;letter-spacing:.08em;margin-bottom:8px;">
    Recent Alerts
  </h2>
  <div id="alerts-list"><div class="alert-row" style="color:#6e7681">No alerts yet.</div></div>
</div>

<script>
const API = '/api/v1';
let alertBuffer = [];

function badge(val, ok_val='OK', warn_val='WARNING', na_val='N/A') {
  if (val === null || val === undefined) return `<span class="badge badge-na">${na_val}</span>`;
  const s = String(val).toUpperCase();
  if (s === ok_val.toUpperCase() || s === 'TRUE' || s === 'OK' || s === 'HEALTHY')
    return `<span class="badge badge-ok">${val}</span>`;
  if (s === warn_val.toUpperCase() || s === 'WARNING' || s === 'WATCHING')
    return `<span class="badge badge-warn">${val}</span>`;
  return `<span class="badge badge-crit">${val}</span>`;
}

function metricRow(label, value) {
  return `<div class="metric"><span class="label">${label}</span><span class="value">${value ?? '—'}</span></div>`;
}

function buildCard(title, rows) {
  return `<div class="card"><h2>${title}</h2>${rows.join('')}</div>`;
}

async function refresh() {
  try {
    const [snapResp, alertResp] = await Promise.all([
      fetch(API + '/metrics'),
      fetch(API + '/alerts'),
    ]);
    const snap = await snapResp.json();
    const alerts = await alertResp.json();

    // Status banner
    const st = snap.status || {};
    const banner = document.getElementById('status-banner');
    banner.textContent = st.message || 'Unknown';
    banner.className = '';
    if (st.level === 'CRITICAL') banner.classList.add('crit');
    else if (st.level === 'WARNING') banner.classList.add('warn');
    else banner.classList.add('ok');

    // Last updated
    document.getElementById('last-updated').textContent =
      'Updated: ' + new Date(snap.collected_at).toLocaleTimeString();

    const mods = snap.modules || {};
    const cards = [];

    // Global Risk Engine
    const gre = mods.global_risk_engine || {};
    if (gre.available) {
      const exp = gre.exposure || {};
      cards.push(buildCard('Global Risk Engine', [
        metricRow('Status', badge(gre.available ? 'OK' : 'ERROR')),
        metricRow('Total Exposure', exp.total_exposure_usd != null ? '$' + exp.total_exposure_usd.toLocaleString() : '—'),
        metricRow('Net Exposure', exp.net_exposure_usd != null ? '$' + exp.net_exposure_usd.toLocaleString() : '—'),
      ]));
    }

    // Kill Switch
    const ks = mods.kill_switch || {};
    cards.push(buildCard('Kill Switch', [
      metricRow('Available', badge(ks.available ? 'OK' : null)),
      metricRow('Triggered', ks.is_triggered
        ? `<span class="badge badge-crit">YES — ${ks.reason || 'unknown'}</span>`
        : `<span class="badge badge-ok">NO</span>`),
    ]));

    // Strategy Health
    const sh = mods.strategy_health || {};
    const stratRows = [];
    for (const [name, info] of Object.entries(sh.strategies || {})) {
      stratRows.push(metricRow(name, badge(info.level)));
    }
    if (stratRows.length === 0) stratRows.push(metricRow('No strategies tracked', '—'));
    cards.push(buildCard('Strategy Health', stratRows));

    // Capital Recycling — allocation plan + throttle
    const cr = mods.capital_recycling || {};
    if (cr.available) {
      const crRows = [
        metricRow('Pool (USD)', cr.pool_usd != null ? '$' + cr.pool_usd.toLocaleString() : '—'),
        metricRow('Throttle', badge(cr.throttle_label, 'UNRESTRICTED', 'CONSERVATIVE', 'N/A')),
        metricRow('Drawdown', cr.throttle_drawdown_pct != null ? cr.throttle_drawdown_pct.toFixed(2) + ' %' : '—'),
        metricRow('Size Multiplier', cr.throttle_multiplier != null ? (cr.throttle_multiplier * 100).toFixed(0) + ' %' : '—'),
        metricRow('Last Regime', cr.last_allocation_regime || '—'),
        metricRow('Next Rebalance', cr.next_rebalance_ts ? new Date(cr.next_rebalance_ts).toLocaleTimeString() : '—'),
      ];
      // Strategy allocation plan
      const pcts = cr.allocation_pcts || {};
      const hfs = cr.strategy_health_factors || {};
      for (const [strat, pct] of Object.entries(pcts).sort((a, b) => b[1] - a[1])) {
        const hf = hfs[strat] ?? 1.0;
        const hfStr = hf < 1.0 ? ` <span class="badge badge-warn">health ${(hf*100).toFixed(0)}%</span>` : '';
        crRows.push(`<div class="metric"><span class="label" style="font-size:0.82rem">${strat}</span><span class="value">${Number(pct).toFixed(1)} %${hfStr}</span></div>`);
      }
      cards.push(buildCard('Capital Recycling & Allocation Plan', crRows));
    } else {
      cards.push(buildCard('Capital Recycling', [
        metricRow('Available', badge(null)),
      ]));
    }

    // Capital Growth Throttle (standalone card)
    const ct = mods.capital_throttle || {};
    if (ct.available) {
      cards.push(buildCard('Capital Growth Throttle', [
        metricRow('Throttle Level', badge(ct.throttle_level, 'FREE', 'CAUTION', 'N/A')),
        metricRow('Size Multiplier', ct.current_multiplier != null ? (ct.current_multiplier * 100).toFixed(0) + ' %' : '—'),
        metricRow('7d Growth', ct.short_growth_pct != null ? ct.short_growth_pct.toFixed(2) + ' %' : '—'),
        metricRow('30d Growth', ct.long_growth_pct != null ? ct.long_growth_pct.toFixed(2) + ' %' : '—'),
        metricRow('Reason', ct.throttle_reason || '—'),
      ]));
    }

    // Multi-Asset Executor
    const mae = mods.multi_asset_executor || {};
    cards.push(buildCard('Multi-Asset Executor', [
      metricRow('Available', badge(mae.available ? 'OK' : null)),
      metricRow('Open Positions', mae.open_positions ?? '—'),
      metricRow('Deployed USD', mae.total_deployed_usd != null ? '$' + mae.total_deployed_usd.toLocaleString() : '—'),
      metricRow('Cash USD', mae.cash_usd != null ? '$' + mae.cash_usd.toLocaleString() : '—'),
      metricRow('Unrealised PnL', mae.total_unrealised_pnl != null ? '$' + mae.total_unrealised_pnl.toLocaleString() : '—'),
    ]));

    // Exchange Kill Switch
    const eks = mods.exchange_kill_switch || {};
    const gateRows = [];
    for (const [name, gate] of Object.entries(eks.gates || {})) {
      const st_val = (gate.status || '').toUpperCase();
      const cls = st_val === 'GREEN' ? 'badge-ok' : st_val === 'YELLOW' ? 'badge-warn' : 'badge-crit';
      gateRows.push(`<div class="metric"><span class="label">${name}</span>
        <span class="badge ${cls}">${gate.status}</span></div>`);
    }
    if (gateRows.length === 0) gateRows.push(metricRow('—', '—'));
    cards.push(buildCard('Exchange Kill Switch Gates', gateRows));

    // Volatility Shock
    const vs = mods.volatility_shock || {};
    const shock = vs.portfolio_shock || {};
    cards.push(buildCard('Volatility Shock Detector', [
      metricRow('Available', badge(vs.available ? 'OK' : null)),
      metricRow('Severity', badge(shock.severity || '—')),
      metricRow('Size Scale', shock.size_scale ?? '—'),
    ]));

    // Risk Governor
    const rg = mods.global_risk_governor || {};
    cards.push(buildCard('Risk Governor', [
      metricRow('Available', badge(rg.available ? 'OK' : null)),
      metricRow('All Gates OK', rg.all_gates_ok != null
        ? badge(rg.all_gates_ok ? 'OK' : 'TRIPPED', 'OK', 'TRIPPED', 'UNKNOWN')
        : '—'),
      metricRow('Daily Loss', rg.daily_loss != null ? '$' + rg.daily_loss.toLocaleString() : '—'),
    ]));

    // Execution Trace Viewer
    const et = mods.execution_trace || {};
    const latest = et.latest || {};
    cards.push(buildCard('Execution Trace Viewer', [
      metricRow('Available', badge(et.available ? 'OK' : null)),
      metricRow('Tracked Attempts', et.count ?? 0),
      metricRow('Latest Pair', latest.pair || '—'),
      metricRow('Latest Side', latest.side || '—'),
      metricRow('Latest Status', latest.status
        ? badge(latest.status, 'FILLED', 'IN_PROGRESS', 'N/A')
        : '—'),
      metricRow('Last Stage', latest.last_stage || '—'),
      metricRow('Terminal Reason', latest.terminal_reason || '—'),
    ]));

    // Pipeline Funnel (5-stage choke-point finder)
    const pf = mods.pipeline_funnel || {};
    if (pf.available) {
      const pfRows = [];
      const stages = pf.stages || [];
      for (const s of stages) {
        const dropStr = s.drop_off_pct != null ? ` <span style="color:#d29922;font-size:0.78rem">▼ ${s.drop_off_pct}%</span>` : '';
        pfRows.push(`<div class="metric">
          <span class="label">${s.stage.replace(/_/g,' ')}</span>
          <span class="value">${s.count.toLocaleString()}${dropStr}</span>
        </div>`);
      }
      if (pf.choke_point) {
        pfRows.push(`<div class="metric">
          <span class="label" style="color:#f85149;font-weight:600">⚡ Choke Point</span>
          <span class="value" style="color:#f85149">${pf.choke_point.replace(/_/g,' ')} (▼ ${pf.choke_drop_pct}%)</span>
        </div>`);
      }
      if (pf.conversion_rate_pct != null) {
        pfRows.push(metricRow('Conversion Rate', pf.conversion_rate_pct + ' %'));
      }
      pfRows.push(metricRow('Window', pf.window_seconds != null ? Math.floor(pf.window_seconds / 60) + ' min' : '—'));
      cards.push(buildCard('Pipeline Funnel', pfRows));
    } else {
      cards.push(buildCard('Pipeline Funnel', [metricRow('Available', badge(null))]));
    }

    // Scanner Funnel Tracker (per-cycle alpha-generation baseline + scarcity)
    const sf = mods.scanner_funnel || {};
    if (sf.available) {
      const scarcityColor = sf.scarcity_type === 'generation' ? '#d29922'
                          : sf.scarcity_type === 'filter'     ? '#f85149'
                          : '#3fb950';
      const rb = sf.rollback_signal || {};
      const rbLevel = (rb.level || 'ok').toLowerCase();
      const rbColor = rbLevel === 'critical' ? '#f85149'
                    : rbLevel === 'warning'  ? '#d29922'
                    : '#3fb950';
      const sfRows = [
        metricRow('Recorded Cycles', sf.recorded_cycles ?? '—'),
        metricRow('Window Cycles', sf.window_cycles ?? '—'),
        metricRow('Median Candidates', sf.median_candidates != null ? sf.median_candidates.toFixed(1) : '—'),
        metricRow('P25 / P75', (sf.p25_candidates != null && sf.p75_candidates != null)
          ? sf.p25_candidates.toFixed(1) + ' / ' + sf.p75_candidates.toFixed(1) : '—'),
        metricRow('Zero-Candidate %', sf.zero_pct != null ? sf.zero_pct.toFixed(1) + ' %' : '—'),
        metricRow('Avg Symbols Scored', sf.mean_symbols_scored != null ? sf.mean_symbols_scored.toFixed(0) : '—'),
        `<div class="metric"><span class="label">Scarcity Type</span>
          <span class="value" style="color:${scarcityColor};font-weight:600">${(sf.scarcity_type || '—').toUpperCase()}</span></div>`,
        `<div class="metric"><span class="label">Rollback Signal</span>
          <span class="value" style="color:${rbColor};font-weight:600">${(rb.level || 'ok').toUpperCase()}</span></div>`,
        rb.drawdown_risk_pct != null
          ? metricRow('Drawdown Risk Rej%', rb.drawdown_risk_pct.toFixed(1) + ' %')
          : '',
      ].filter(Boolean);
      cards.push(buildCard('Scanner Funnel Baseline', sfRows));
    } else {
      cards.push(buildCard('Scanner Funnel Baseline', [metricRow('Available', badge(null))]));
    }

    document.getElementById('cards-container').innerHTML = cards.join('');

    // Alerts
    alertBuffer = [...(alerts.alerts || []), ...alertBuffer].slice(0, 100);
    const alertsEl = document.getElementById('alerts-list');
    if (alertBuffer.length === 0) {
      alertsEl.innerHTML = '<div class="alert-row" style="color:#6e7681">No alerts.</div>';
    } else {
      alertsEl.innerHTML = alertBuffer.map(a =>
        `<div class="alert-row alert-${a.level === 'CRITICAL' ? 'crit' : 'warn'}">
          [${a.level}] ${new Date(a.timestamp).toLocaleString()} — ${a.message}
        </div>`
      ).join('');
    }

  } catch(e) {
    console.error('Dashboard refresh error:', e);
  }
}

// Refresh every 5 seconds
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


class ObservabilityDashboard:
    """
    Central observability dashboard.  Wraps a MetricCollector and exposes
    a Flask Blueprint with JSON API routes and an HTML UI.
    """

    def __init__(self, poll_interval_sec: float = 5.0) -> None:
        self._collector = MetricCollector(poll_interval_sec=poll_interval_sec)
        self._collector.start()
        self._blueprint = self._build_blueprint()

    @property
    def blueprint(self):
        return self._blueprint

    def get_snapshot(self) -> Dict:
        return self._collector.get_snapshot()

    def _build_blueprint(self):
        try:
            from flask import Blueprint, Response, jsonify, stream_with_context
        except ImportError:
            logger.warning("[ObsDashboard] Flask not installed — blueprint unavailable")
            return None

        bp = Blueprint("observability", __name__, url_prefix="")

        @bp.route("/dashboard")
        def dashboard_ui():
            return Response(_DASHBOARD_HTML, mimetype="text/html")

        @bp.route("/api/v1/metrics")
        def metrics():
            return jsonify(self._collector.get_snapshot())

        @bp.route("/api/v1/alerts")
        def alerts():
            return jsonify({"alerts": self._collector.get_alerts(limit=100)})

        @bp.route("/api/v1/execution-trace")
        def execution_trace():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("execution_trace", {})
            return jsonify(mod)

        @bp.route("/api/v1/failure-clusters")
        def failure_clusters():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("eil_v2", {})
            clusters = (mod.get("failure_clusters", {}) or {}).get("patterns", [])
            return jsonify({"available": True, "patterns": clusters})

        @bp.route("/api/v1/eil-v2")
        def eil_v2():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("eil_v2", {})
            return jsonify(mod)

        @bp.route("/api/v1/control-compiler")
        def control_compiler():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("control_compiler", {})
            return jsonify(mod)

        @bp.route("/api/v1/pipeline-funnel")
        def pipeline_funnel():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("pipeline_funnel", {})
            return jsonify(mod)

        @bp.route("/api/v1/scanner-funnel")
        def scanner_funnel():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("scanner_funnel", {})
            return jsonify(mod)

        @bp.route("/api/v1/live-dispatch")
        def live_dispatch():
            snap = self._collector.get_snapshot()
            mod = (snap.get("modules", {}) or {}).get("live_dispatch_triage", {})
            return jsonify(mod)

        @bp.route("/api/v1/health")
        def health():
            snap = self._collector.get_snapshot()
            status = snap.get("status", {})
            return jsonify({
                "healthy": status.get("level") not in ("CRITICAL",),
                "level": status.get("level", "UNKNOWN"),
                "message": status.get("message", ""),
                "collected_at": snap.get("collected_at"),
            })

        @bp.route("/api/v1/stream")
        def stream():
            """Server-Sent Events endpoint for real-time metric streaming."""
            def _generate() -> Generator:
                while True:
                    snap = self._collector.get_snapshot()
                    data = json.dumps(snap)
                    yield f"data: {data}\n\n"
                    time.sleep(5)

            return Response(
                stream_with_context(_generate()),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        return bp


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_dashboard_instance: Optional[ObservabilityDashboard] = None
_dashboard_lock = threading.Lock()


def get_observability_dashboard(poll_interval_sec: float = 5.0) -> ObservabilityDashboard:
    """Return module-level singleton ObservabilityDashboard."""
    global _dashboard_instance
    with _dashboard_lock:
        if _dashboard_instance is None:
            _dashboard_instance = ObservabilityDashboard(poll_interval_sec=poll_interval_sec)
    return _dashboard_instance


# ---------------------------------------------------------------------------
# Standalone server entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s  %(message)s",
    )

    parser = argparse.ArgumentParser(description="NIJA Observability Dashboard")
    parser.add_argument("--port", type=int, default=int(os.getenv("OBS_DASHBOARD_PORT", "9090")))
    parser.add_argument("--host", default=os.getenv("OBS_DASHBOARD_HOST", "0.0.0.0"))
    parser.add_argument("--interval", type=float, default=5.0, help="Metric poll interval (seconds)")
    args = parser.parse_args()

    try:
        from flask import Flask
    except ImportError:
        print("Flask is required: pip install flask", file=sys.stderr)
        sys.exit(1)

    app = Flask(__name__)
    dashboard = get_observability_dashboard(poll_interval_sec=args.interval)
    app.register_blueprint(dashboard.blueprint)

    print(f"\n🚀 NIJA Observability Dashboard")
    print(f"   URL  : http://{args.host}:{args.port}/dashboard")
    print(f"   API  : http://{args.host}:{args.port}/api/v1/metrics")
    print(f"   SSE  : http://{args.host}:{args.port}/api/v1/stream")
    print(f"   Poll : {args.interval}s\n")

    app.run(host=args.host, port=args.port, threaded=True)
